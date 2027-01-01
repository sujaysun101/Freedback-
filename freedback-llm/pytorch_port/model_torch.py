"""PyTorch port of src/freedback_llm/model.py (tranche 3 attempt).

Same architecture as the NumPy FreedbackLM: decoder-only transformer with
RMSNorm, RoPE (half-split formulation, matching model.py), causal multi-head
self-attention, SwiGLU feed-forward, and tied token embedding / output head
by default. All projections are bias-free, exactly as in the NumPy model,
so the parameter count matches for the same config.

This is a port for parity / smoke training on CPU only. It does not replace
the NumPy backend.
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F

# Reuse the project's own config dataclass so configs cannot drift.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from freedback_llm.config import ModelConfig  # noqa: E402


class RMSNorm(nn.Module):
    def __init__(self, dim: int, eps: float = 1e-5):
        super().__init__()
        self.weight = nn.Parameter(torch.ones(dim))
        self.eps = eps

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # Match model.py: x * rsqrt(mean(x^2) + eps) * weight, in float32.
        mean_square = x.pow(2).mean(dim=-1, keepdim=True)
        return x * torch.rsqrt(mean_square + self.eps) * self.weight


class Block(nn.Module):
    def __init__(self, config: ModelConfig):
        super().__init__()
        self.config = config
        d = config.d_model
        self.attn_norm = RMSNorm(d, config.norm_eps)
        self.mlp_norm = RMSNorm(d, config.norm_eps)
        # Bias-free projections, shapes (in, out) via nn.Linear weight (out, in).
        self.q = nn.Linear(d, d, bias=False)
        self.k = nn.Linear(d, d, bias=False)
        self.v = nn.Linear(d, d, bias=False)
        self.o = nn.Linear(d, d, bias=False)
        self.gate = nn.Linear(d, config.d_ff, bias=False)
        self.up = nn.Linear(d, config.d_ff, bias=False)
        self.down = nn.Linear(config.d_ff, d, bias=False)

    def forward(self, x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
        cfg = self.config
        h = self.attn_norm(x)
        batch, seq_len, _ = h.shape

        def heads(proj: nn.Linear) -> torch.Tensor:
            return proj(h).view(batch, seq_len, cfg.n_head, cfg.head_dim).transpose(1, 2)

        q = apply_rope(heads(self.q), cos, sin)
        k = apply_rope(heads(self.k), cos, sin)
        v = heads(self.v)
        # SDPA with is_causal=True is the causal mask from model.py.
        attended = F.scaled_dot_product_attention(q, k, v, is_causal=True)
        attended = attended.transpose(1, 2).reshape(batch, seq_len, cfg.d_model)
        x = x + self.o(attended)
        h2 = self.mlp_norm(x)
        mlp = self.down(F.silu(self.gate(h2)) * self.up(h2))
        return x + mlp


def apply_rope(x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
    """Half-split RoPE, identical to FreedbackLM._apply_rope in model.py.

    x: (batch, heads, time, head_dim); cos/sin: (time, head_dim // 2)
    """
    half = x.shape[-1] // 2
    x1, x2 = x[..., :half], x[..., half:]
    c = cos[None, None, :, :]
    s = sin[None, None, :, :]
    return torch.cat([x1 * c - x2 * s, x2 * c + x1 * s], dim=-1)


class FreedbackLMTorch(nn.Module):
    def __init__(self, config: ModelConfig, seed: int = 20261216):
        super().__init__()
        self.config = config
        # Deterministic init mirroring model.py's scale choices:
        # 0.02 for most weights, residual projections scaled by 1/sqrt(2*n_layer).
        gen = torch.Generator().manual_seed(seed)
        residual_std = 0.02 / math.sqrt(2 * config.n_layer)

        def init(module: nn.Module, std: float = 0.02) -> None:
            if isinstance(module, nn.Linear):
                nn.init.normal_(module.weight, mean=0.0, std=std, generator=gen)

        self.token_embedding = nn.Embedding(config.vocab_size, config.d_model)
        nn.init.normal_(self.token_embedding.weight, mean=0.0, std=0.02, generator=gen)
        self.layers = nn.ModuleList([Block(config) for _ in range(config.n_layer)])
        for block in self.layers:
            for proj in (block.q, block.k, block.v, block.gate, block.up):
                init(proj)
            init(block.o, residual_std)
            init(block.down, residual_std)
        self.final_norm = RMSNorm(config.d_model, config.norm_eps)
        if not config.tie_embeddings:
            self.output_head = nn.Linear(config.d_model, config.vocab_size, bias=False)
            init(self.output_head)

        # RoPE buffers (not parameters), same construction as model.py.
        half = config.head_dim // 2
        freqs = 1.0 / (config.rope_theta ** (torch.arange(half, dtype=torch.float64) / half))
        angles = torch.outer(torch.arange(config.context_length, dtype=torch.float64), freqs)
        self.register_buffer("_rope_cos", torch.cos(angles).float(), persistent=False)
        self.register_buffer("_rope_sin", torch.sin(angles).float(), persistent=False)

    def forward(self, token_ids: torch.Tensor) -> torch.Tensor:
        if token_ids.ndim != 2:
            raise ValueError("token_ids must have shape (batch, time)")
        seq_len = token_ids.shape[1]
        if seq_len > self.config.context_length:
            raise ValueError(
                f"sequence length {seq_len} exceeds context_length {self.config.context_length}"
            )
        cos = self._rope_cos[:seq_len]
        sin = self._rope_sin[:seq_len]
        x = self.token_embedding(token_ids)
        for block in self.layers:
            x = block(x, cos, sin)
        x = self.final_norm(x)
        if self.config.tie_embeddings:
            return F.linear(x, self.token_embedding.weight)
        return self.output_head(x)

    def parameter_count(self) -> int:
        return int(sum(p.numel() for p in self.parameters() if p.requires_grad))
