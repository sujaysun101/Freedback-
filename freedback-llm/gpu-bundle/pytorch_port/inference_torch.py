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
                       seed=20261216, constrained=False):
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
    model.eval()
    for _ in range(max_new_tokens):
        if len(ids) >= config.context_length:
            break
        logits = model(torch.tensor([ids], dtype=torch.long))[0, -1].clone()
        logits[banned] = -1e9
        if machine is not None:
            if machine.is_complete():
                break
            keep = torch.zeros(tokenizer.vocab_size, dtype=torch.bool)
            for token_id in allowed_token_ids(machine, token_bytes,
                                              tokenizer.byte_offset):
                keep[token_id] = True
            logits = torch.where(keep, logits, torch.full_like(logits, -1e9))
        next_id = _sample_torch(logits, temperature, top_k, top_p, rng)
        if next_id == eos:
            break
        if machine is not None:
            if not machine.feed_bytes(tokenizer.id_to_bytes[next_id]):
                raise AssertionError("constrained decoding emitted a dead token")
        generated.append(next_id)
        ids.append(next_id)
        if machine is not None and machine.is_complete():
            break
    return generated


class TorchInference:
    """Loads a torch checkpoint and serves raw model text."""

    def __init__(self, artifact_dir, max_new_tokens: int = 256):
        self.artifact_dir = Path(artifact_dir)
        self.tokenizer = ByteBPETokenizer.load(self.artifact_dir / "tokenizer.json")
        self.model, _, self.metadata = load_torch_checkpoint(self.artifact_dir)
        if self.tokenizer.vocab_size != self.model.config.vocab_size:
            raise ValueError("tokenizer and checkpoint vocabularies disagree")
        self.max_new_tokens = max_new_tokens
        self.loaded_at = time.time()

    def generate(self, request: dict, attempt: int = 0, constrained: bool = False) -> str:
        prompt = prompt_ids(self.tokenizer, request)
        temperature = 0.0 if attempt <= 1 else 0.7
        ids = generate_ids_torch(
            self.model, self.tokenizer, prompt,
            max_new_tokens=self.max_new_tokens,
            temperature=temperature,
            seed=20261216 + attempt,
            constrained=constrained,
        )
        return self.tokenizer.decode(ids)

    def health(self) -> dict:
        return {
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
