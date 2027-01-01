"""Checkpoint-backed inference for the PyTorch backend.

Mirrors :class:`freedback_llm.generation.FreedbackInference` (same
``generate(request, attempt, constrained)`` and ``health()`` shape) so
the project's HTTP service can serve a torch checkpoint by injecting
these callables, exactly as it does for the NumPy backend. Generation
supports the same schema-constrained decoding: with
``constrained=True`` every token that would break the output grammar
is masked before sampling (see ``freedback_llm.constrained``). No KV
cache: each token recomputes the full sequence, same listed limitation
as the NumPy path.

Tranche 6 mirrors the NumPy path's adaptive budgets (see
``freedback_llm.adaptive``): with a policy, constrained generation
grows its token budget while the schema automaton is incomplete, up to
a hard cap, and raises :class:`GenerationBudgetExceeded` there instead
of returning a truncated prefix.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "pytorch_port"))

from common import load_torch_checkpoint  # noqa: E402
from freedback_llm.adaptive import (  # noqa: E402
    GenerationBudgetExceeded,
    GenerationOutcome,
)
from freedback_llm.constrained import SchemaConstraint, allowed_token_ids  # noqa: E402
from freedback_llm.data import prompt_ids  # noqa: E402
from freedback_llm.tokenizer import ByteBPETokenizer  # noqa: E402


def _sample_torch(logits: torch.Tensor, temperature: float, top_k: int,
                  top_p: float, rng: np.random.Generator) -> int:
    if temperature <= 0:
        return int(torch.argmax(logits).item())
    probs = torch.softmax(logits.float() / temperature, dim=-1)
    if top_k and top_k < probs.numel():
        values, _ = torch.topk(probs, top_k)
        probs = torch.where(probs >= values[-1], probs, torch.zeros_like(probs))
    if top_p and top_p < 1.0:
        sorted_probs, sorted_idx = torch.sort(probs, descending=True)
        cumulative = torch.cumsum(sorted_probs, dim=0)
        keep = cumulative - sorted_probs < top_p
        filtered = torch.zeros_like(probs)
        filtered[sorted_idx[keep]] = sorted_probs[keep]
        probs = filtered
    probs_np = probs.numpy()
    probs_np = probs_np / probs_np.sum()
    return int(rng.choice(len(probs_np), p=probs_np))


@torch.no_grad()
def generate_ids_torch(model, tokenizer, prompt, max_new_tokens=256,
                       temperature=0.0, top_k=40, top_p=0.95,
                       seed=20261216, constrained=False, adaptive_budget=None):
    """Generate token ids; see :func:`generate_ids_torch_outcome`."""
    outcome = generate_ids_torch_outcome(
        model, tokenizer, prompt,
        max_new_tokens=max_new_tokens,
        temperature=temperature, top_k=top_k, top_p=top_p,
        seed=seed, constrained=constrained, adaptive_budget=adaptive_budget,
    )
    return outcome.ids


@torch.no_grad()
def generate_ids_torch_outcome(model, tokenizer, prompt, max_new_tokens=256,
                               temperature=0.0, top_k=40, top_p=0.95,
                               seed=20261216, constrained=False,
                               adaptive_budget=None):
    """Torch twin of ``freedback_llm.generation.generate_ids_outcome``.

    Same contract: no policy means the historical fixed budget; a
    policy (constrained only) starts at its initial budget and grows
    while the schema automaton is incomplete, up to its hard cap,
    which is reported as ``stop_reason == "hard_cap"``.
    """
    if adaptive_budget is not None and not constrained:
        raise ValueError("adaptive budgets apply only to constrained generation")
    config = model.config
    if len(prompt) >= config.context_length:
        raise ValueError(
            f"prompt is {len(prompt)} tokens, context_length is {config.context_length}"
        )
    rng = np.random.default_rng(seed)
    ids = list(prompt)
    generated = []
    eos = tokenizer.special("<eos>")
    banned = [i for i in range(tokenizer.byte_offset) if i != eos]
    machine = SchemaConstraint() if constrained else None
    token_bytes = None
    if machine is not None:
        token_bytes = [
            tokenizer.id_to_bytes[i]
            for i in range(tokenizer.byte_offset, tokenizer.vocab_size)
        ]
    budget = adaptive_budget.initial_tokens if adaptive_budget is not None else max_new_tokens
    outcome = GenerationOutcome(budgets_tried=[budget])
    model.eval()
    while True:
        if len(ids) >= config.context_length:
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
        logits = model(torch.tensor([ids], dtype=torch.long))[0, -1].clone()
        logits[banned] = -1e9
        if machine is not None:
            keep = torch.zeros(tokenizer.vocab_size, dtype=torch.bool)
            for token_id in allowed_token_ids(machine, token_bytes,
                                              tokenizer.byte_offset):
                keep[token_id] = True
            logits = torch.where(keep, logits, torch.full_like(logits, -1e9))
        next_id = _sample_torch(logits, temperature, top_k, top_p, rng)
        if next_id == eos:
            outcome.stop_reason = "eos"
            break
        if machine is not None:
            if not machine.feed_bytes(tokenizer.id_to_bytes[next_id]):
                raise AssertionError("constrained decoding emitted a dead token")
        generated.append(next_id)
        ids.append(next_id)
        if machine is not None and machine.is_complete():
            outcome.stop_reason = "schema_complete"
            break
    outcome.ids = generated
    return outcome


class TorchInference:
    """Loads a torch checkpoint and serves raw model text."""

    def __init__(self, artifact_dir, max_new_tokens: int = 256, adaptive_budget=None):
        self.artifact_dir = Path(artifact_dir)
        self.tokenizer = ByteBPETokenizer.load(self.artifact_dir / "tokenizer.json")
        self.model, _, self.metadata = load_torch_checkpoint(self.artifact_dir)
        if self.tokenizer.vocab_size != self.model.config.vocab_size:
            raise ValueError("tokenizer and checkpoint vocabularies disagree")
        self.max_new_tokens = max_new_tokens
        self.adaptive_budget = adaptive_budget
        self.last_outcome = None
        self.loaded_at = time.time()

    def generate(self, request: dict, attempt: int = 0, constrained: bool = False) -> str:
        prompt = prompt_ids(self.tokenizer, request)
        temperature = 0.0 if attempt <= 1 else 0.7
        outcome = generate_ids_torch_outcome(
            self.model, self.tokenizer, prompt,
            max_new_tokens=self.max_new_tokens,
            temperature=temperature,
            seed=20261216 + attempt,
            constrained=constrained,
            adaptive_budget=self.adaptive_budget,
        )
        self.last_outcome = outcome
        if outcome.stop_reason == "hard_cap":
            raise GenerationBudgetExceeded(
                outcome.cap_tokens or self.adaptive_budget.hard_cap_tokens,
                outcome.tokens_used,
            )
        return self.tokenizer.decode(outcome.ids)

    def health(self) -> dict:
        health = {
            "status": "ok",
            "model": "freedback-llm-from-scratch",
            "backend": "torch-cpu",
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
