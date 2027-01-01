"""Model and training configuration, plus exact parameter counting."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class ModelConfig:
    vocab_size: int = 1024
    context_length: int = 512
    d_model: int = 128
    n_layer: int = 4
    n_head: int = 4
    d_ff: int = 384
    rope_theta: float = 10000.0
    norm_eps: float = 1e-5
    tie_embeddings: bool = True

    def __post_init__(self) -> None:
        if self.d_model % self.n_head:
            raise ValueError("d_model must be divisible by n_head")
        if (self.d_model // self.n_head) % 2:
            raise ValueError("head dimension must be even for RoPE")
        for name in ("vocab_size", "context_length", "d_model", "n_layer", "n_head", "d_ff"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")

    @property
    def head_dim(self) -> int:
        return self.d_model // self.n_head

    def parameter_count(self) -> int:
        """Exact trainable parameters for the architecture in model.py.

        Per layer: q/k/v/o projections (4 * d^2), SwiGLU gate/up/down
        (3 * d * d_ff), two RMSNorm weights (2d).  Plus token embedding,
        final RMSNorm, and an untied output head only when requested.
        RoPE tables and the causal mask are buffers, not parameters.
        """
        d, ff = self.d_model, self.d_ff
        per_layer = 4 * d * d + 3 * d * ff + 2 * d
        total = self.vocab_size * d + self.n_layer * per_layer + d
        if not self.tie_embeddings:
            total += self.vocab_size * d
        return int(total)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ModelConfig":
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})

    @classmethod
    def load(cls, path: str | Path) -> "ModelConfig":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8"))["model"])


@dataclass
class TrainConfig:
    steps: int = 60
    batch_size: int = 4
    grad_accum_steps: int = 1
    learning_rate: float = 3e-3
    min_lr_ratio: float = 0.1
    warmup_steps: int = 5
    weight_decay: float = 0.01
    beta1: float = 0.9
    beta2: float = 0.95
    grad_clip: float = 1.0
    seed: int = 20261216
    log_every: int = 5
    checkpoint_every: int = 20

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "TrainConfig":
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


def load_configs(path: str | Path) -> tuple[ModelConfig, TrainConfig]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return ModelConfig.from_dict(raw["model"]), TrainConfig.from_dict(raw.get("training", {}))
