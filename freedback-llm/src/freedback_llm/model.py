"""Decoder-only transformer (modern GPT/Llama shape), from scratch.

RMSNorm, rotary position embeddings (half-split formulation), causal
multi-head self-attention, SwiGLU feed-forward, tied token embedding and
output head by default.  No pretrained weights anywhere: every parameter
is randomly initialised here and trained by ``training.py``.
"""

from __future__ import annotations

import math
from typing import Dict, List

import numpy as np

from .autograd import Tensor, concat
from .config import ModelConfig


class FreedbackLM:
    def __init__(self, config: ModelConfig, seed: int = 20261216):
        self.config = config
        rng = np.random.default_rng(seed)
        d, ff = config.d_model, config.d_ff
        residual_std = 0.02 / math.sqrt(2 * config.n_layer)

        def weight(name: str, shape, std: float = 0.02) -> Tensor:
            return Tensor(
                rng.normal(0.0, std, size=shape).astype(np.float32),
                requires_grad=True,
                name=name,
            )

        def ones(name: str, shape) -> Tensor:
            return Tensor(np.ones(shape, dtype=np.float32), requires_grad=True, name=name)

        p: Dict[str, Tensor] = {"token_embedding": weight("token_embedding", (config.vocab_size, d))}
        for i in range(config.n_layer):
            s = f"layers.{i}."
            p[s + "attn_norm"] = ones(s + "attn_norm", (d,))
            for proj in ("q", "k", "v"):
                p[s + f"attn.{proj}"] = weight(s + f"attn.{proj}", (d, d))
            p[s + "attn.o"] = weight(s + "attn.o", (d, d), residual_std)
            p[s + "mlp_norm"] = ones(s + "mlp_norm", (d,))
            p[s + "mlp.gate"] = weight(s + "mlp.gate", (d, ff))
            p[s + "mlp.up"] = weight(s + "mlp.up", (d, ff))
            p[s + "mlp.down"] = weight(s + "mlp.down", (ff, d), residual_std)
        p["final_norm"] = ones("final_norm", (d,))
        if not config.tie_embeddings:
            p["output_head"] = weight("output_head", (d, config.vocab_size))
        self.params: Dict[str, Tensor] = p

        # RoPE buffers (not parameters).
        half = config.head_dim // 2
        freqs = 1.0 / (config.rope_theta ** (np.arange(half, dtype=np.float64) / half))
        angles = np.outer(np.arange(config.context_length, dtype=np.float64), freqs)
        self._rope_cos = np.cos(angles).astype(np.float32)
        self._rope_sin = np.sin(angles).astype(np.float32)

    # -- parameter access ------------------------------------------------
    def parameters(self) -> List[Tensor]:
        return list(self.params.values())

    def parameter_count(self) -> int:
        return int(sum(p.data.size for p in self.params.values()))

    def zero_grad(self) -> None:
        for p in self.params.values():
            p.zero_grad()

    def state_dict(self) -> Dict[str, np.ndarray]:
        return {name: p.data.copy() for name, p in self.params.items()}

    def load_state_dict(self, state: Dict[str, np.ndarray]) -> None:
        missing = set(self.params) - set(state)
        extra = set(state) - set(self.params)
        if missing or extra:
            raise ValueError(f"checkpoint mismatch, missing={sorted(missing)} extra={sorted(extra)}")
        for name, param in self.params.items():
            value = np.asarray(state[name])
            if value.shape != param.shape:
                raise ValueError(f"shape mismatch for {name}: {value.shape} != {param.shape}")
            param.data = value.astype(np.float32).copy()
            param.grad = None

    # -- blocks ----------------------------------------------------------
    def _rms_norm(self, x: Tensor, weight: Tensor) -> Tensor:
        mean_square = (x * x).mean(axis=-1, keepdims=True)
        return x * (mean_square + self.config.norm_eps).rsqrt() * weight

    def _apply_rope(self, x: Tensor, seq_len: int) -> Tensor:
        # x: (batch, heads, time, head_dim), half-split rotary embedding.
        half = self.config.head_dim // 2
        cos = Tensor(self._rope_cos[:seq_len][None, None, :, :])
        sin = Tensor(self._rope_sin[:seq_len][None, None, :, :])
        x1 = x[:, :, :, :half]
        x2 = x[:, :, :, half:]
        return concat([x1 * cos - x2 * sin, x2 * cos + x1 * sin], axis=-1)

    def _attention(self, x: Tensor, prefix: str) -> Tensor:
        cfg = self.config
        batch, seq_len, _ = x.shape

        def heads(proj: str) -> Tensor:
            y = x @ self.params[prefix + proj]
            return y.reshape(batch, seq_len, cfg.n_head, cfg.head_dim).transpose(0, 2, 1, 3)

        q = self._apply_rope(heads("attn.q"), seq_len)
        k = self._apply_rope(heads("attn.k"), seq_len)
        v = heads("attn.v")
        scores = (q @ k.transpose(0, 1, 3, 2)) * (1.0 / math.sqrt(cfg.head_dim))
        mask = np.triu(np.full((seq_len, seq_len), -1e9, dtype=np.float32), k=1)
        weights = (scores + Tensor(mask)).softmax(axis=-1)
        attended = (weights @ v).transpose(0, 2, 1, 3).reshape(batch, seq_len, cfg.d_model)
        return attended @ self.params[prefix + "attn.o"]

    def _mlp(self, x: Tensor, prefix: str) -> Tensor:
        gate = (x @ self.params[prefix + "mlp.gate"]).silu()
        up = x @ self.params[prefix + "mlp.up"]
        return (gate * up) @ self.params[prefix + "mlp.down"]

    # -- forward ---------------------------------------------------------
    def forward(self, token_ids: np.ndarray) -> Tensor:
        token_ids = np.asarray(token_ids)
        if token_ids.ndim != 2:
            raise ValueError("token_ids must have shape (batch, time)")
        if token_ids.shape[1] > self.config.context_length:
            raise ValueError(
                f"sequence length {token_ids.shape[1]} exceeds context_length "
                f"{self.config.context_length}"
            )
        if token_ids.size and (token_ids.min() < 0 or token_ids.max() >= self.config.vocab_size):
            raise ValueError("token id out of vocabulary range")
        x = self.params["token_embedding"].embedding(token_ids)
        for i in range(self.config.n_layer):
            s = f"layers.{i}."
            x = x + self._attention(self._rms_norm(x, self.params[s + "attn_norm"]), s)
            x = x + self._mlp(self._rms_norm(x, self.params[s + "mlp_norm"]), s)
        x = self._rms_norm(x, self.params["final_norm"])
        if self.config.tie_embeddings:
            return x @ self.params["token_embedding"].T
        return x @ self.params["output_head"]

    __call__ = forward
