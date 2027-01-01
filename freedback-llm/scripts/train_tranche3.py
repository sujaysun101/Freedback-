#!/usr/bin/env python3
"""Train tranche 3: corpus_v3 plus upweighted seed, early stopping.

What changed from tranche 2, and why:
- The training corpus is data/corpus_v3.jsonl, a diverse seed-style
  corpus built to break tranche 2's template saturation, not the
  tranche 2 synthetic templates.
- The original 60 seed train rows are upweighted by repetition
  (--seed-repeat, default 10 copies in the sampling pool), so the
  real hand-authored examples are not drowned out.
- Early stopping is keyed to the original 12-example seed held-out
  loss, evaluated every --eval-every steps. The best checkpoint is
  snapshotted to <out>/best/ the moment it improves; training stops
  after --patience-evals consecutive non-improving evals (past
  --min-steps). The deliverable checkpoint is the best one, not the
  last one. Tranche 2's curve (best at step 100, worse by step 500)
  is exactly the failure this prevents.
- The original seed held-out rows are never trained on and never
  seen by the tokenizer. Corpus dev and held-out splits are never
  trained on either.

Example:
    PYTHONPATH=src python3 scripts/train_tranche3.py \
        --config configs/tranche3.json --out artifacts/tranche3 \
        --time-budget-seconds 3600
"""

from __future__ import annotations

import argparse
import json
import platform
import random
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import numpy as np  # noqa: E402

from freedback_llm.checkpoint import load_checkpoint  # noqa: E402
from freedback_llm.config import load_configs  # noqa: E402
from freedback_llm.data import collate, completion_text, encode_example, load_dataset, split_rows  # noqa: E402
from freedback_llm.model import FreedbackLM  # noqa: E402
from freedback_llm.tokenizer import ByteBPETokenizer  # noqa: E402
from freedback_llm.training import batch_loss, evaluate_loss, train  # noqa: E402


def encode_rows(tokenizer, rows, context):
    examples, excluded = [], []
    for row in rows:
        try:
            examples.append(encode_example(tokenizer, row, context))
        except ValueError:
            excluded.append(row["id"])
    return examples, excluded


def snapshot_best(out: Path, tokenizer_path: Path) -> Path:
    best = out / "best"
    best.mkdir(parents=True, exist_ok=True)
    for name in ("checkpoint.npz", "checkpoint.json"):
        shutil.copy2(out / name, best / name)
    shutil.copy2(tokenizer_path, best / "tokenizer.json")
    return best


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="configs/tranche3.json")
    parser.add_argument("--seed-data", default="data/seed_sft.jsonl")
    parser.add_argument("--corpus-data", default="data/corpus_v3.jsonl")
    parser.add_argument("--dev-data", default="data/corpus_v3_dev.jsonl")
    parser.add_argument("--out", default="artifacts/tranche3")
    parser.add_argument("--time-budget-seconds", type=float, default=3600.0)
    parser.add_argument("--tokenizer-sample-rows", type=int, default=600)
    parser.add_argument("--seed-repeat", type=int, default=10)
    parser.add_argument("--eval-every", type=int, default=50)
    parser.add_argument("--patience-evals", type=int, default=4)
    parser.add_argument("--min-steps", type=int, default=200)
    parser.add_argument("--max-steps", type=int, default=800)
    parser.add_argument("--steps", type=int, default=None, help="override planned max steps")
    args = parser.parse_args()

    started_all = time.time()
    model_config, train_config = load_configs(args.config)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    seed_rows = load_dataset(args.seed_data)
    corpus_rows = load_dataset(args.corpus_data)
    seed_train = split_rows(seed_rows, "train")
    seed_heldout = split_rows(seed_rows, "heldout")
    corpus_train = split_rows(corpus_rows, "train")
    corpus_dev = load_dataset(args.dev_data) if args.dev_data else []
    corpus_heldout = split_rows(corpus_rows, "heldout")
    print(f"seed train {len(seed_train)} heldout {len(seed_heldout)}; corpus train "
          f"{len(corpus_train)} dev {len(corpus_dev)} heldout {len(corpus_heldout)}", flush=True)

    tokenizer_path = out / "tokenizer.json"
    rng = random.Random(train_config.seed)
    sample = list(seed_train) + rng.sample(
        corpus_train, min(len(corpus_train), args.tokenizer_sample_rows - len(seed_train)))
    texts = []
    for row in sample:  # training rows only; dev and held out stay unseen
        texts += [row["input"]["feedback"], row["input"]["project_context"],
                  row["input"]["source"], completion_text(row["output"])]
    t0 = time.time()
    tokenizer = ByteBPETokenizer.train(texts, vocab_size=model_config.vocab_size)
    tokenizer.save(tokenizer_path)
    print(f"tokenizer vocab {tokenizer.vocab_size} from {len(sample)} training rows "
          f"in {time.time() - t0:.1f}s", flush=True)
    if tokenizer.vocab_size != model_config.vocab_size:
        model_config.vocab_size = tokenizer.vocab_size

    context = model_config.context_length
    t0 = time.time()
    corpus_train_ex, excluded_corpus_train = encode_rows(tokenizer, corpus_train, context)
    seed_train_ex, _ = encode_rows(tokenizer, seed_train, context)
    seed_heldout_ex, excluded_seed_heldout = encode_rows(tokenizer, seed_heldout, context)
    if excluded_seed_heldout:
        raise RuntimeError(f"seed heldout rows over context: {excluded_seed_heldout}")
    corpus_dev_ex, excluded_corpus_dev = encode_rows(tokenizer, corpus_dev, context)
    corpus_heldout_ex, excluded_corpus_heldout = encode_rows(tokenizer, corpus_heldout, context)
    # Upweighting: the seed train examples enter the sampling pool
    # seed_repeat times. The pool holds references, so this costs no
    # extra encoding.
    pool = list(corpus_train_ex)
    for _ in range(args.seed_repeat):
        pool.extend(seed_train_ex)
    sample_rng = random.Random(train_config.seed + 1)
    dev_sample = sample_rng.sample(corpus_dev_ex, min(100, len(corpus_dev_ex)))
    heldout_sample = sample_rng.sample(corpus_heldout_ex, min(100, len(corpus_heldout_ex)))
    print(f"encoded pool {len(pool)} ({len(corpus_train_ex)} corpus + "
          f"{args.seed_repeat}x{len(seed_train_ex)} seed) in {time.time() - t0:.1f}s; "
          f"excluded over context: corpus train {len(excluded_corpus_train)}, "
          f"dev {len(excluded_corpus_dev)}, corpus heldout {len(excluded_corpus_heldout)}", flush=True)

    model = FreedbackLM(model_config, seed=train_config.seed)
    pad = tokenizer.special("<pad>")
    sets = {"seed_train": seed_train_ex, "seed_heldout": seed_heldout_ex,
            "corpus_dev_sample100": dev_sample, "corpus_heldout_sample100": heldout_sample}
    initial = {name: evaluate_loss(model, ex, pad, batch_size=8) for name, ex in sets.items()}
    print("initial loss", json.dumps({k: round(v["loss"], 4) for k, v in initial.items()}), flush=True)

    bench_rng = np.random.default_rng(train_config.seed)
    times = []
    for _ in range(4):
        idx = bench_rng.choice(len(pool), size=train_config.batch_size, replace=False)
        batch = collate([pool[int(i)] for i in idx], pad)
        t0 = time.time()
        loss = batch_loss(model, batch)
        loss.backward()
        times.append(time.time() - t0)
        model.zero_grad()
    sec_per_step = float(np.median(times))
    print(f"benchmark median step {sec_per_step:.2f}s", flush=True)
    if args.steps:
        planned_steps = args.steps
    else:
        planned_steps = int(args.time_budget_seconds * 0.92 / sec_per_step)
        planned_steps = max(args.min_steps, min(args.max_steps, planned_steps))
        planned_steps = (planned_steps // args.eval_every) * args.eval_every
    train_config.steps = planned_steps
    train_config.checkpoint_every = args.eval_every
    print(f"planned max steps {planned_steps}", flush=True)

    metadata = {
        "training_stage": "seed_style_corpus_sft_tranche3",
        "production_ready": False,
        "honesty_note": (
            "Fresh smoke-size model trained on a diverse synthetic seed-style "
            "corpus plus the 60 hand-authored seed train rows upweighted. "
            "Checkpoint selected by early stopping on the original seed "
            "held-out loss. Still not a useful production LLM; no fallback "
            "is served."
        ),
        "dataset": f"{args.corpus_data} train + {args.seed_data} train x{args.seed_repeat}",
        "train_pool_examples": len(pool),
        "seed_heldout_examples": len(seed_heldout),
        "corpus_dev_examples": len(corpus_dev),
        "corpus_heldout_examples": len(corpus_heldout),
    }

    history, curve = [], []
    best_loss, best_step, bad_evals = float("inf"), None, 0
    step, stopped_reason = 0, "max_steps"
    train_started = time.time()
    while step < planned_steps:
        chunk_end = min(step + args.eval_every, planned_steps)
        result = train(model, pool, pad, train_config, checkpoint_dir=out,
                       resume=(step > 0), metadata=metadata, stop_step=chunk_end)
        history.extend(result["history"])
        step = chunk_end
        held = evaluate_loss(model, seed_heldout_ex, pad, batch_size=8)
        record = {"step": step, "seed_heldout_loss": held["loss"],
                  "seed_heldout_perplexity": held["perplexity"],
                  "train_batch_loss": history[-1]["loss"],
                  "elapsed_seconds": time.time() - train_started}
        if step % 100 == 0 or step == planned_steps:
            dev = evaluate_loss(model, dev_sample, pad, batch_size=8)
            record["corpus_dev_sample100_loss"] = dev["loss"]
        curve.append(record)
        print(f"step {step}/{planned_steps} train batch loss {history[-1]['loss']:.4f} "
              f"seed heldout loss {held['loss']:.4f} best {best_loss:.4f}@{best_step}", flush=True)
        if held["loss"] < best_loss - 0.005:
            best_loss, best_step, bad_evals = held["loss"], step, 0
            snapshot_best(out, tokenizer_path)
            print(f"  new best at step {step}: seed heldout loss {best_loss:.4f}", flush=True)
        else:
            bad_evals += 1
        elapsed = time.time() - train_started
        if step >= args.min_steps and bad_evals >= args.patience_evals:
            stopped_reason = f"early_stopping_patience_{args.patience_evals}"
            break
        if elapsed > args.time_budget_seconds and step < planned_steps:
            stopped_reason = "time_budget"
            break
    train_wall = time.time() - train_started

    best_dir = out / "best"
    best_model, _, best_meta = load_checkpoint(best_dir)
    final_sets = {"seed_train": seed_train_ex, "seed_heldout": seed_heldout_ex,
                  "corpus_dev_sample100": dev_sample, "corpus_heldout_sample100": heldout_sample}
    best_final = {name: evaluate_loss(best_model, ex, pad, batch_size=8)
                  for name, ex in final_sets.items()}
    last_final = {name: evaluate_loss(model, ex, pad, batch_size=8)
                  for name, ex in final_sets.items()}
    print("best checkpoint loss", json.dumps({k: round(v["loss"], 4) for k, v in best_final.items()}), flush=True)

    log = {
        "config_path": str(args.config),
        "model_config": model_config.to_dict(),
        "train_config": train_config.to_dict(),
        "parameter_count": model.parameter_count(),
        "tokenizer_vocab_size": tokenizer.vocab_size,
        "tokenizer_sample_rows": len(sample),
        "corpus_train_rows": len(corpus_train),
        "corpus_dev_rows": len(corpus_dev),
        "corpus_heldout_rows": len(corpus_heldout),
        "seed_train_rows": len(seed_train),
        "seed_repeat": args.seed_repeat,
        "train_pool_examples": len(pool),
        "excluded_over_context": {"corpus_train_ids": excluded_corpus_train,
                                  "corpus_dev_ids": excluded_corpus_dev,
                                  "corpus_heldout_ids": excluded_corpus_heldout},
        "sequence_tokens": {
            "pool_max": max(len(e["input_ids"]) for e in corpus_train_ex + seed_train_ex),
            "pool_mean": float(np.mean([len(e["input_ids"]) for e in corpus_train_ex + seed_train_ex])),
            "pool_supervised_unique": int(sum(sum(e["weights"]) for e in corpus_train_ex + seed_train_ex)),
        },
        "benchmark": {"step_seconds_samples": times, "median": sec_per_step},
        "planned_max_steps": planned_steps,
        "end_step": step,
        "stopped_reason": stopped_reason,
        "best_step": best_step,
        "best_seed_heldout_loss": best_loss,
        "best_checkpoint_dir": str(best_dir),
        "best_checkpoint_meta_step": best_meta.get("step"),
        "time_budget_seconds": args.time_budget_seconds,
        "initial_loss": initial,
        "best_final_loss": best_final,
        "last_final_loss": last_final,
        "heldout_curve": curve,
        "history": history,
        "train_wall_seconds": train_wall,
        "total_wall_seconds": time.time() - started_all,
        "examples_seen": step * train_config.batch_size,
        "environment": {"python": platform.python_version(), "numpy": np.__version__,
                        "platform": platform.platform(), "backend": "numpy-autograd-cpu"},
    }
    (out / "training_log.json").write_text(json.dumps(log, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"parameter_count": log["parameter_count"], "end_step": step,
                      "best_step": best_step, "best_seed_heldout_loss": best_loss,
                      "stopped_reason": stopped_reason,
                      "train_wall_seconds": round(train_wall, 1)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
