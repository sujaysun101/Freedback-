"""Training loop: AdamW, cosine schedule, clipping, resume, logging.

Batches are drawn from a per-step seeded RNG, so a resumed run sees the
same batches an uninterrupted run would have seen at those steps.
"""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import List, Optional, Sequence

import numpy as np

from .autograd import cross_entropy, no_grad
from .checkpoint import load_checkpoint, save_checkpoint
from .config import TrainConfig
from .data import collate
from .model import FreedbackLM


class AdamW:
    def __init__(self, model: FreedbackLM, config: TrainConfig):
        self.model = model
        self.config = config
        self.step_count = 0
        self.m = {n: np.zeros_like(p.data) for n, p in model.params.items()}
        self.v = {n: np.zeros_like(p.data) for n, p in model.params.items()}

    def state_dict(self) -> dict:
        return {"step": self.step_count, "m": self.m, "v": self.v}

    def load_state_dict(self, state: dict) -> None:
        self.step_count = int(state["step"])
        for name, param in self.model.params.items():
            for store, key in ((self.m, "m"), (self.v, "v")):
                value = np.asarray(state[key][name])
                if value.shape != param.shape:
                    raise ValueError(f"optimizer shape mismatch for {name}")
                store[name] = value.astype(np.float32).copy()

    def step(self, learning_rate: float) -> float:
        cfg = self.config
        grads = {n: (p.grad if p.grad is not None else np.zeros_like(p.data)) for n, p in self.model.params.items()}
        norm = math.sqrt(sum(float((g.astype(np.float64) ** 2).sum()) for g in grads.values()))
        scale = cfg.grad_clip / norm if cfg.grad_clip and norm > cfg.grad_clip else 1.0
        self.step_count += 1
        t = self.step_count
        for name, param in self.model.params.items():
            grad = grads[name] * scale
            self.m[name] = cfg.beta1 * self.m[name] + (1 - cfg.beta1) * grad
            self.v[name] = cfg.beta2 * self.v[name] + (1 - cfg.beta2) * (grad ** 2)
            m_hat = self.m[name] / (1 - cfg.beta1 ** t)
            v_hat = self.v[name] / (1 - cfg.beta2 ** t)
            update = m_hat / (np.sqrt(v_hat) + 1e-8)
            if param.ndim == 2:  # no decay on norm weights
                update = update + cfg.weight_decay * param.data
            param.data = (param.data - learning_rate * update).astype(np.float32)
        self.model.zero_grad()
        return norm


def learning_rate_at(step: int, config: TrainConfig) -> float:
    if step < config.warmup_steps:
        return config.learning_rate * (step + 1) / max(1, config.warmup_steps)
    progress = (step - config.warmup_steps) / max(1, config.steps - config.warmup_steps)
    progress = min(1.0, max(0.0, progress))
    cosine = 0.5 * (1 + math.cos(math.pi * progress))
    return config.learning_rate * (config.min_lr_ratio + (1 - config.min_lr_ratio) * cosine)


def batch_loss(model: FreedbackLM, batch: dict):
    logits = model(batch["input_ids"])
    return cross_entropy(logits, batch["targets"], batch["weights"])


def evaluate_loss(model: FreedbackLM, examples: Sequence[dict], pad_id: int, batch_size: int = 4) -> dict:
    """Token-weighted supervised loss; never updates weights."""
    total_loss, total_tokens = 0.0, 0.0
    with no_grad():
        for start in range(0, len(examples), batch_size):
            batch = collate(examples[start : start + batch_size], pad_id)
            tokens = float(batch["weights"].sum())
            total_loss += float(batch_loss(model, batch).data) * tokens
            total_tokens += tokens
    loss = total_loss / total_tokens
    return {"loss": loss, "perplexity": float(math.exp(min(loss, 50))), "supervised_tokens": int(total_tokens)}


def _step_batch(examples, step: int, micro: int, config: TrainConfig, pad_id: int) -> dict:
    rng = np.random.default_rng([config.seed, step, micro])
    size = min(config.batch_size, len(examples))
    indices = rng.choice(len(examples), size=size, replace=False)
    return collate([examples[int(i)] for i in indices], pad_id)


def train(
    model: FreedbackLM,
    examples: Sequence[dict],
    pad_id: int,
    config: TrainConfig,
    checkpoint_dir: Optional[str | Path] = None,
    resume: bool = False,
    metadata: Optional[dict] = None,
    stop_step: Optional[int] = None,
) -> dict:
    """Train to config.steps, or to stop_step for one chunk of a longer run.

    Chunked calls with resume=True see the same batches and learning rate
    schedule as one uninterrupted run, because both are keyed to the
    absolute step. A checkpoint is saved at stop_step so the caller can
    evaluate or stop on a time budget without losing work.
    """
    if not examples:
        raise ValueError("no training examples")
    optimizer = AdamW(model, config)
    start_step = 0
    if resume:
        if checkpoint_dir is None:
            raise ValueError("resume requires checkpoint_dir")
        restored, optimizer_state, meta = load_checkpoint(checkpoint_dir)
        if restored.config.to_dict() != model.config.to_dict():
            raise ValueError("resume checkpoint config does not match this model")
        model.load_state_dict(restored.state_dict())
        if optimizer_state is None:
            raise ValueError("checkpoint has no optimizer state to resume from")
        optimizer.load_state_dict(optimizer_state)
        start_step = int(meta["step"])
        if start_step >= config.steps:
            raise ValueError(f"checkpoint is already at step {start_step}, target is {config.steps}")

    end_step = config.steps if stop_step is None else min(stop_step, config.steps)
    if end_step <= start_step:
        raise ValueError(f"stop_step {end_step} is not past start step {start_step}")
    history: List[dict] = []
    started = time.time()
    for step in range(start_step, end_step):
        model.zero_grad()
        losses = []
        for micro in range(config.grad_accum_steps):
            batch = _step_batch(examples, step, micro, config, pad_id)
            loss = batch_loss(model, batch)
            (loss * (1.0 / config.grad_accum_steps)).backward()
            losses.append(float(loss.data))
        lr = learning_rate_at(step, config)
        grad_norm = optimizer.step(lr)
        record = {
            "step": step + 1,
            "loss": float(np.mean(losses)),
            "learning_rate": lr,
            "grad_norm": grad_norm,
            "elapsed_seconds": time.time() - started,
        }
        history.append(record)
        if checkpoint_dir and (
            (step + 1) % config.checkpoint_every == 0 or step + 1 == end_step
        ):
            save_checkpoint(
                checkpoint_dir,
                model,
                optimizer.state_dict(),
                step + 1,
                {**(metadata or {}), "last_train_loss": record["loss"]},
            )
    return {
        "start_step": start_step,
        "end_step": end_step,
        "history": history,
        "wall_seconds": time.time() - started,
    }
