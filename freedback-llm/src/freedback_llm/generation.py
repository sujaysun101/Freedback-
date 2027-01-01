"""Autoregressive generation and the checkpoint-backed inference wrapper.

No KV cache yet: each new token recomputes the full sequence.  That is a
known, listed limitation, not hidden.  Decoding masks role/pad special
tokens (the model may still emit <eos>).  Tranche 4 adds optional
schema-constrained decoding (see :mod:`freedback_llm.constrained`):
with ``constrained=True`` every token that would break the output
JSON grammar is masked before sampling, so malformed structure cannot
be emitted.  The constraint touches format only, never content, and
there is still no template and no rule-based fallback in this path.

Tranche 6 adds optional adaptive budgets for constrained generation
(see :mod:`freedback_llm.adaptive`): the token budget grows while the
schema automaton is incomplete, up to a hard cap, instead of silently
returning a truncated prefix at a fixed budget.  With no policy passed,
generation behaves exactly as it always has.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import List, Optional

import numpy as np

from .adaptive import AdaptiveBudget, GenerationBudgetExceeded, GenerationOutcome
from .autograd import no_grad
from .checkpoint import load_checkpoint
from .constrained import SchemaConstraint, allowed_token_ids
from .data import prompt_ids
from .model import FreedbackLM
from .tokenizer import ByteBPETokenizer


def _sample(logits: np.ndarray, temperature: float, top_k: int, top_p: float, rng) -> int:
    if temperature <= 0:
        return int(np.argmax(logits))
    logits = logits.astype(np.float64) / temperature
    order = np.argsort(-logits)
    if top_k and top_k < len(order):
        logits[order[top_k:]] = -np.inf
    probs = np.exp(logits - logits.max())
    probs /= probs.sum()
    if top_p and top_p < 1.0:
        ranked = np.argsort(-probs)
        cumulative = np.cumsum(probs[ranked])
        keep = ranked[cumulative - probs[ranked] < top_p]
        mask = np.zeros_like(probs)
        mask[keep] = 1.0
        probs = probs * mask
        probs /= probs.sum()
    return int(rng.choice(len(probs), p=probs))


def generate_ids(
    model: FreedbackLM,
    tokenizer: ByteBPETokenizer,
    prompt: List[int],
    max_new_tokens: int = 256,
    temperature: float = 0.0,
    top_k: int = 40,
    top_p: float = 0.95,
    seed: int = 20261216,
    constrained: bool = False,
    adaptive_budget: Optional[AdaptiveBudget] = None,
) -> List[int]:
    """Generate token ids; see :func:`generate_ids_outcome` for details."""
    outcome = generate_ids_outcome(
        model,
        tokenizer,
        prompt,
        max_new_tokens=max_new_tokens,
        temperature=temperature,
        top_k=top_k,
        top_p=top_p,
        seed=seed,
        constrained=constrained,
        adaptive_budget=adaptive_budget,
    )
    return outcome.ids


def generate_ids_outcome(
    model: FreedbackLM,
    tokenizer: ByteBPETokenizer,
    prompt: List[int],
    max_new_tokens: int = 256,
    temperature: float = 0.0,
    top_k: int = 40,
    top_p: float = 0.95,
    seed: int = 20261216,
    constrained: bool = False,
    adaptive_budget: Optional[AdaptiveBudget] = None,
) -> GenerationOutcome:
    """Generate and report how generation stopped.

    With ``adaptive_budget=None`` this is the historical behavior: at
    most ``max_new_tokens`` tokens, stopping early on <eos>, context
    exhaustion, or (constrained) schema completion, and the outcome's
    ``stop_reason`` says which.  With a policy, constrained generation
    starts at the policy's ``initial_tokens`` (``max_new_tokens`` is
    superseded) and the budget grows while the schema automaton is
    incomplete, up to the policy's hard cap; hitting the cap incomplete
    reports ``stop_reason == "hard_cap"`` instead of quietly returning
    the truncated prefix as if it were a finished answer.
    """
    if adaptive_budget is not None and not constrained:
        raise ValueError("adaptive budgets apply only to constrained generation")
    if len(prompt) >= model.config.context_length:
        raise ValueError(
            f"prompt is {len(prompt)} tokens, context_length is {model.config.context_length}"
        )
    rng = np.random.default_rng(seed)
    ids = list(prompt)
    generated: List[int] = []
    eos = tokenizer.special("<eos>")
    banned = [i for i in range(tokenizer.byte_offset) if i != eos]
    machine = SchemaConstraint() if constrained else None
    token_bytes = None
    if machine is not None:
        token_bytes = [
            tokenizer.id_to_bytes[i] for i in range(tokenizer.byte_offset, tokenizer.vocab_size)
        ]
    budget = adaptive_budget.initial_tokens if adaptive_budget is not None else max_new_tokens
    outcome = GenerationOutcome(budgets_tried=[budget])
    with no_grad():
        while True:
            if len(ids) >= model.config.context_length:
                outcome.stop_reason = "context"
                break
            if machine is not None and machine.is_complete():
                outcome.stop_reason = "schema_complete"
                break
            if len(generated) >= budget:
                if machine is not None and adaptive_budget is not None:
                    grown = adaptive_budget.next_after(budget)
                    if grown is not None:
                        budget = grown
                        outcome.budgets_tried.append(budget)
                        continue
                    outcome.stop_reason = "hard_cap"
                    outcome.cap_tokens = adaptive_budget.hard_cap_tokens
                else:
                    outcome.stop_reason = "budget"
                break
            logits = model(np.asarray([ids], dtype=np.int64)).data[0, -1].copy()
            logits[banned] = -1e9
            if machine is not None:
                keep = np.zeros(tokenizer.vocab_size, dtype=bool)
                keep[eos] = False  # <eos> only ends a complete document
                for token_id in allowed_token_ids(machine, token_bytes, tokenizer.byte_offset):
                    keep[token_id] = True
                logits = np.where(keep, logits, -1e9)
            next_id = _sample(logits, temperature, top_k, top_p, rng)
            if next_id == eos:
                outcome.stop_reason = "eos"
                break
            if machine is not None:
                fed = machine.feed_bytes(tokenizer.id_to_bytes[next_id])
                if not fed:  # masking guarantees this cannot happen
                    raise AssertionError("constrained decoding emitted a dead token")
            generated.append(next_id)
            ids.append(next_id)
            if machine is not None and machine.is_complete():
                outcome.stop_reason = "schema_complete"
                break
    outcome.ids = generated
    return outcome


class FreedbackInference:
    """Loads a real checkpoint and serves raw model text to the agent layer."""

    def __init__(
        self,
        artifact_dir: str | Path,
        max_new_tokens: int = 256,
        adaptive_budget: Optional[AdaptiveBudget] = None,
    ):
        self.artifact_dir = Path(artifact_dir)
        self.tokenizer = ByteBPETokenizer.load(self.artifact_dir / "tokenizer.json")
        self.model, _, self.metadata = load_checkpoint(self.artifact_dir)
        if self.tokenizer.vocab_size != self.model.config.vocab_size:
            raise ValueError("tokenizer and checkpoint vocabularies disagree")
        self.max_new_tokens = max_new_tokens
        self.adaptive_budget = adaptive_budget
        self.last_outcome: Optional[GenerationOutcome] = None
        self.loaded_at = time.time()

    def generate(self, request: dict, attempt: int = 0, constrained: bool = False) -> str:
        prompt = prompt_ids(self.tokenizer, request)
        # First attempt greedy; retries sample, so a schema failure gets a
        # genuinely different model output instead of the same string.
        # The agent layer numbers attempts from 1; direct calls default to 0.
        temperature = 0.0 if attempt <= 1 else 0.7
        outcome = generate_ids_outcome(
            self.model,
            self.tokenizer,
            prompt,
            max_new_tokens=self.max_new_tokens,
            temperature=temperature,
            seed=20261216 + attempt,
            constrained=constrained,
            adaptive_budget=self.adaptive_budget,
        )
        self.last_outcome = outcome
        if outcome.stop_reason == "hard_cap":
            # Honest failure with the cap named, instead of returning a
            # truncated prefix that downstream code would misread as a
            # malformed answer. The agent layer records the raise and
            # retries; nothing is substituted.
            raise GenerationBudgetExceeded(
                outcome.cap_tokens or self.adaptive_budget.hard_cap_tokens,
                outcome.tokens_used,
            )
        return self.tokenizer.decode(outcome.ids)

    def health(self) -> dict:
        health = {
            "status": "ok",
            "model": "freedback-llm-from-scratch",
            "backend": "numpy-autograd-cpu",
            "checkpoint": str(self.artifact_dir),
            "checkpoint_step": self.metadata.get("step"),
            "parameter_count": self.model.parameter_count(),
            "vocab_size": self.tokenizer.vocab_size,
            "context_length": self.model.config.context_length,
            "training_stage": self.metadata.get("training_stage", "unknown"),
            "production_ready": bool(self.metadata.get("production_ready", False)),
            "note": self.metadata.get(
                "honesty_note",
                "Checkpoint quality is whatever the eval report says; no fallback is served.",
            ),
        }
        if self.adaptive_budget is not None:
            health["generation_budget"] = {
                "mode": "adaptive",
                "initial_tokens": self.adaptive_budget.initial_tokens,
                "growth_factor": self.adaptive_budget.growth_factor,
                "hard_cap_tokens": self.adaptive_budget.hard_cap_tokens,
            }
        return health
