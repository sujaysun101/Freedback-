"""CPU smoke training for the PyTorch port (tranche 3 attempt).

Loads configs/smoke.json, the existing tokenizer at
artifacts/smoke/tokenizer.json, and the train split of
data/seed_sft.jsonl (encoded with the project's own data.py, so prompt /
completion loss masking matches the NumPy backend). Runs a short AdamW run
with the smoke config's learning rate / warmup / cosine schedule and prints
per-step loss so a downward trend is visible.

Usage (from the project root, inside .venv-torch):
    .venv-torch/bin/python pytorch_port/train_smoke.py --steps 40

Prints a JSON summary line prefixed with SUMMARY: at the end.
No GPU is used or claimed; this runs on CPU only.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import torch
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "pytorch_port"))

from freedback_llm.config import load_configs  # noqa: E402
from freedback_llm.data import collate, encode_example, load_dataset, split_rows  # noqa: E402
from freedback_llm.tokenizer import ByteBPETokenizer  # noqa: E402
from freedback_llm.training import learning_rate_at  # noqa: E402  (pure schedule helper)
from model_torch import FreedbackLMTorch  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--steps", type=int, default=40)
    parser.add_argument("--config", default=str(ROOT / "configs" / "smoke.json"))
    parser.add_argument("--data", default=str(ROOT / "data" / "seed_sft.jsonl"))
    parser.add_argument("--tokenizer", default=str(ROOT / "artifacts" / "smoke" / "tokenizer.json"))
    args = parser.parse_args()

    torch.manual_seed(20261216)
    model_config, train_config = load_configs(args.config)
    # Honour the requested step count for the schedule as a bounded smoke run.
    train_config.steps = args.steps

    tokenizer = ByteBPETokenizer.load(args.tokenizer)
    rows = split_rows(load_dataset(args.data), "train")
    examples = [encode_example(tokenizer, row, model_config.context_length) for row in rows]
    pad_id = tokenizer.special("<pad>")

    model = FreedbackLMTorch(model_config, seed=train_config.seed)
    param_count = model.parameter_count()
    print(f"torch {torch.__version__} device=cpu params={param_count} train_examples={len(examples)}")

    optimizer = torch.optim.AdamW(
        model.parameters(),
        lr=train_config.learning_rate,
        betas=(train_config.beta1, train_config.beta2),
        weight_decay=train_config.weight_decay,
    )

    history = []
    started = time.time()
    for step in range(args.steps):
        # Same per-step seeded batch sampling as training.py's _step_batch.
        import numpy as np

        rng = np.random.default_rng([train_config.seed, step, 0])
        size = min(train_config.batch_size, len(examples))
        indices = rng.choice(len(examples), size=size, replace=False)
        batch = collate([examples[int(i)] for i in indices], pad_id)
        input_ids = torch.from_numpy(batch["input_ids"])
        targets = torch.from_numpy(batch["targets"])
        weights = torch.from_numpy(batch["weights"])

        lr = learning_rate_at(step, train_config)
        for group in optimizer.param_groups:
            group["lr"] = lr

        logits = model(input_ids)
        # Weighted CE identical in form to autograd.cross_entropy:
        # sum over supervised positions / number of supervised positions.
        log_probs = F.log_softmax(logits.float(), dim=-1)
        picked = log_probs.gather(-1, targets.unsqueeze(-1)).squeeze(-1)
        loss = -(picked * weights).sum() / weights.sum()

        optimizer.zero_grad()
        loss.backward()
        grad_norm = torch.nn.utils.clip_grad_norm_(model.parameters(), train_config.grad_clip)
        optimizer.step()

        record = {
            "step": step + 1,
            "loss": float(loss.item()),
            "learning_rate": lr,
            "grad_norm": float(grad_norm),
        }
        history.append(record)
        if (step + 1) % 5 == 0 or step == 0:
            print(f"step {step + 1:3d} loss {record['loss']:.4f} lr {lr:.5f} grad_norm {float(grad_norm):.3f}")

    wall = time.time() - started
    summary = {
        "torch_version": torch.__version__,
        "device": "cpu",
        "parameter_count": param_count,
        "steps": args.steps,
        "first_loss": history[0]["loss"],
        "last_loss": history[-1]["loss"],
        "min_loss": min(h["loss"] for h in history),
        "wall_seconds": wall,
        "history": history,
    }
    print("SUMMARY: " + json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
