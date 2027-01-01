#!/usr/bin/env python3
"""Train or resume the Freedback LLM from a config file.

Example:
    PYTHONPATH=src python3 scripts/train.py --config configs/smoke.json \
        --data data/seed_sft.jsonl --out artifacts/smoke
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import numpy as np  # noqa: E402

from freedback_llm.config import load_configs  # noqa: E402
from freedback_llm.data import completion_text, encode_example, load_dataset, split_rows  # noqa: E402
from freedback_llm.model import FreedbackLM  # noqa: E402
from freedback_llm.tokenizer import ByteBPETokenizer  # noqa: E402
from freedback_llm.training import evaluate_loss, train  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--data", default="data/seed_sft.jsonl")
    parser.add_argument("--out", required=True)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--steps", type=int, default=None, help="override total steps")
    args = parser.parse_args()

    model_config, train_config = load_configs(args.config)
    if args.steps:
        train_config.steps = args.steps
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = load_dataset(args.data)
    train_rows, heldout_rows = split_rows(rows, "train"), split_rows(rows, "heldout")

    tokenizer_path = out / "tokenizer.json"
    if args.resume and tokenizer_path.exists():
        tokenizer = ByteBPETokenizer.load(tokenizer_path)
    else:
        texts = []
        for row in train_rows:  # train split only: heldout stays held out
            texts += [
                row["input"]["feedback"],
                row["input"]["project_context"],
                row["input"]["source"],
                completion_text(row["output"]),
            ]
        tokenizer = ByteBPETokenizer.train(texts, vocab_size=model_config.vocab_size)
        tokenizer.save(tokenizer_path)
    if tokenizer.vocab_size != model_config.vocab_size:
        print(
            f"tokenizer reached vocab {tokenizer.vocab_size}, config asked "
            f"{model_config.vocab_size}; using the real tokenizer size",
            file=sys.stderr,
        )
        model_config.vocab_size = tokenizer.vocab_size

    context = model_config.context_length
    train_examples = [encode_example(tokenizer, r, context) for r in train_rows]
    heldout_examples = [encode_example(tokenizer, r, context) for r in heldout_rows]
    model = FreedbackLM(model_config, seed=train_config.seed)
    pad = tokenizer.special("<pad>")
    initial = {
        "train": evaluate_loss(model, train_examples, pad),
        "heldout": evaluate_loss(model, heldout_examples, pad),
    } if not args.resume else None

    started = time.time()
    result = train(
        model,
        train_examples,
        pad,
        train_config,
        checkpoint_dir=out,
        resume=args.resume,
        metadata={
            "training_stage": "smoke_sft_seed",
            "production_ready": False,
            "honesty_note": (
                "Smoke-trained from scratch on a small curated seed set. "
                "Not a useful production LLM yet; no fallback is served."
            ),
            "dataset": str(args.data),
            "train_examples": len(train_rows),
            "heldout_examples": len(heldout_rows),
        },
    )
    final = {
        "train": evaluate_loss(model, train_examples, pad),
        "heldout": evaluate_loss(model, heldout_examples, pad),
    }
    log = {
        "config_path": str(args.config),
        "model_config": model_config.to_dict(),
        "train_config": train_config.to_dict(),
        "parameter_count": model.parameter_count(),
        "tokenizer_vocab_size": tokenizer.vocab_size,
        "train_examples": len(train_rows),
        "heldout_examples": len(heldout_rows),
        "sequence_tokens": {
            "train_max": max(len(e["input_ids"]) for e in train_examples),
            "heldout_max": max(len(e["input_ids"]) for e in heldout_examples),
            "train_supervised": int(sum(sum(e["weights"]) for e in train_examples)),
        },
        "initial_loss": initial,
        "final_loss": final,
        "resumed": bool(args.resume),
        "start_step": result["start_step"],
        "end_step": result["end_step"],
        "history": result["history"],
        "wall_seconds_including_eval": time.time() - started,
        "environment": {
            "python": platform.python_version(),
            "numpy": np.__version__,
            "platform": platform.platform(),
            "backend": "numpy-autograd-cpu",
        },
    }
    (out / "training_log.json").write_text(json.dumps(log, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: log[k] for k in ("parameter_count", "end_step", "initial_loss", "final_loss")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
