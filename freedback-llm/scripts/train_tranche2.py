#!/usr/bin/env python3
"""Train tranche 2: seed train plus synthetic_v2 train, fresh smoke model.

The original 12 seed held-out examples are never trained on and never
seen by the tokenizer. The tokenizer trains on a deterministic sample of
training rows only, because the naive BPE trainer scans the whole corpus
per merge and 3,660 rows would take far longer than the training itself.
Synthetic held-out rows are also never trained on; they exist only for a
separately labeled synthetic-on-synthetic eval.

Steps are planned from a measured step time against a CPU time budget,
then training runs in 50 step chunks with checkpointing and a seed
held-out loss check every 100 steps, so a time budget stop never loses
work and the loss curve is real.

Example:
    PYTHONPATH=src python3 scripts/train_tranche2.py \
        --config configs/tranche2.json --out artifacts/tranche2 \
        --time-budget-seconds 3000
"""

from __future__ import annotations

import argparse
import json
import platform
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import numpy as np  # noqa: E402

from freedback_llm.config import load_configs  # noqa: E402
from freedback_llm.data import completion_text, encode_example, load_dataset, split_rows  # noqa: E402
from freedback_llm.model import FreedbackLM  # noqa: E402
from freedback_llm.tokenizer import ByteBPETokenizer  # noqa: E402
from freedback_llm.training import batch_loss, evaluate_loss, train  # noqa: E402
from freedback_llm.data import collate  # noqa: E402


def encode_rows(tokenizer, rows, context):
    examples, excluded = [], []
    for row in rows:
        try:
            examples.append(encode_example(tokenizer, row, context))
        except ValueError:
            excluded.append(row["id"])
    return examples, excluded


def loss_sets(model, pad, sets):
    return {name: evaluate_loss(model, examples, pad, batch_size=8)
            for name, examples in sets.items()}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="configs/tranche2.json")
    parser.add_argument("--seed-data", default="data/seed_sft.jsonl")
    parser.add_argument("--synthetic-data", default="data/synthetic_v2.jsonl")
    parser.add_argument("--out", default="artifacts/tranche2")
    parser.add_argument("--time-budget-seconds", type=float, default=3000.0)
    parser.add_argument("--tokenizer-sample-rows", type=int, default=500)
    parser.add_argument("--steps", type=int, default=None,
                        help="override planned total steps")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    started_all = time.time()
    model_config, train_config = load_configs(args.config)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    seed_rows = load_dataset(args.seed_data)
    synth_rows = load_dataset(args.synthetic_data)
    seed_train, seed_heldout = split_rows(seed_rows, "train"), split_rows(seed_rows, "heldout")
    synth_train, synth_heldout = split_rows(synth_rows, "train"), split_rows(synth_rows, "heldout")
    train_rows = seed_train + synth_train
    print(f"seed train {len(seed_train)} heldout {len(seed_heldout)}; "
          f"synthetic train {len(synth_train)} heldout {len(synth_heldout)}", flush=True)

    tokenizer_path = out / "tokenizer.json"
    if args.resume and tokenizer_path.exists():
        tokenizer = ByteBPETokenizer.load(tokenizer_path)
        tokenizer_sample = None
    else:
        rng = random.Random(train_config.seed)
        sample = list(seed_train)
        sample += rng.sample(synth_train, min(len(synth_train),
                                               args.tokenizer_sample_rows - len(seed_train)))
        tokenizer_sample = len(sample)
        texts = []
        for row in sample:  # training rows only, held out stays held out
            texts += [row["input"]["feedback"], row["input"]["project_context"],
                      row["input"]["source"], completion_text(row["output"])]
        t0 = time.time()
        tokenizer = ByteBPETokenizer.train(texts, vocab_size=model_config.vocab_size)
        tokenizer.save(tokenizer_path)
        print(f"tokenizer vocab {tokenizer.vocab_size} from {tokenizer_sample} "
              f"training rows in {time.time() - t0:.1f}s", flush=True)
    if tokenizer.vocab_size != model_config.vocab_size:
        model_config.vocab_size = tokenizer.vocab_size

    context = model_config.context_length
    t0 = time.time()
    train_examples, excluded_train = encode_rows(tokenizer, train_rows, context)
    seed_train_examples, _ = encode_rows(tokenizer, seed_train, context)
    seed_heldout_examples, excluded_seed_heldout = encode_rows(tokenizer, seed_heldout, context)
    synth_heldout_examples, excluded_synth_heldout = encode_rows(tokenizer, synth_heldout, context)
    if excluded_seed_heldout:
        raise RuntimeError(f"seed heldout rows over context: {excluded_seed_heldout}")
    rng = random.Random(train_config.seed + 1)
    synth_train_sample = [train_examples[i] for i in rng.sample(
        range(len(seed_train), len(train_examples)), 100)]
    synth_heldout_sample = rng.sample(synth_heldout_examples, 100)
    print(f"encoded {len(train_examples)} train examples in {time.time() - t0:.1f}s; "
          f"excluded over context: train {len(excluded_train)}, "
          f"synthetic heldout {len(excluded_synth_heldout)}", flush=True)

    model = FreedbackLM(model_config, seed=train_config.seed)
    pad = tokenizer.special("<pad>")
    sets = {
        "seed_train": seed_train_examples,
        "seed_heldout": seed_heldout_examples,
        "synthetic_train_sample100": synth_train_sample,
        "synthetic_heldout_sample100": synth_heldout_sample,
    }

    start_step = 0
    if args.resume and (out / "checkpoint.json").exists():
        start_step = int(json.loads((out / "checkpoint.json").read_text())["step"])

    initial = None
    benchmark = None
    if not args.resume:
        initial = loss_sets(model, pad, sets)
        print("initial loss", json.dumps({k: round(v["loss"], 4) for k, v in initial.items()}), flush=True)
        # Measure real step time on real batches, weights untouched.
        bench_rng = np.random.default_rng(train_config.seed)
        times = []
        for _ in range(4):
            idx = bench_rng.choice(len(train_examples), size=train_config.batch_size, replace=False)
            batch = collate([train_examples[int(i)] for i in idx], pad)
            t0 = time.time()
            loss = batch_loss(model, batch)
            loss.backward()
            times.append(time.time() - t0)
            model.zero_grad()
        sec_per_step = float(np.median(times))
        benchmark = {"step_seconds_samples": times, "median": sec_per_step}
        print(f"benchmark median step {sec_per_step:.2f}s", flush=True)
        if args.steps:
            planned_steps = args.steps
        else:
            planned_steps = int(args.time_budget_seconds / sec_per_step)
            planned_steps = max(200, min(2000, planned_steps))
            planned_steps = (planned_steps // 50) * 50
    else:
        planned_steps = args.steps or train_config.steps
    train_config.steps = planned_steps
    print(f"planned steps {planned_steps} from step {start_step}", flush=True)

    metadata = {
        "training_stage": "synthetic_sft_tranche2",
        "production_ready": False,
        "honesty_note": (
            "Fresh smoke-size model trained on 60 seed examples plus synthetic "
            "template data. Synthetic data teaches format, not real-world "
            "generalization. Not a useful production LLM yet; no fallback is served."
        ),
        "dataset": f"{args.seed_data} train + {args.synthetic_data} train",
        "train_examples": len(train_examples),
        "seed_heldout_examples": len(seed_heldout),
        "synthetic_heldout_examples": len(synth_heldout),
    }

    history = []
    curve = []
    train_started = time.time()
    step = start_step
    stopped_for_budget = False
    while step < planned_steps:
        chunk_end = min(step + 50, planned_steps)
        result = train(
            model, train_examples, pad, train_config,
            checkpoint_dir=out, resume=(step > 0), metadata=metadata,
            stop_step=chunk_end,
        )
        elapsed = time.time() - train_started
        for record in result["history"]:
            record = dict(record)
            record["elapsed_seconds"] = elapsed - (result["wall_seconds"] - record["elapsed_seconds"])
            history.append(record)
        step = chunk_end
        if step % 100 == 0 or step == planned_steps:
            held = evaluate_loss(model, seed_heldout_examples, pad, batch_size=8)
            curve.append({"step": step, "seed_heldout_loss": held["loss"],
                          "seed_heldout_perplexity": held["perplexity"],
                          "train_batch_loss": history[-1]["loss"],
                          "elapsed_seconds": elapsed})
            print(f"step {step}/{planned_steps} train batch loss "
                  f"{history[-1]['loss']:.4f} seed heldout loss {held['loss']:.4f} "
                  f"elapsed {elapsed:.0f}s", flush=True)
        if elapsed > args.time_budget_seconds and step < planned_steps:
            stopped_for_budget = True
            print(f"time budget reached at step {step}, stopping with checkpoint saved", flush=True)
            break
    train_wall = time.time() - train_started

    final = loss_sets(model, pad, sets)
    print("final loss", json.dumps({k: round(v["loss"], 4) for k, v in final.items()}), flush=True)
    log = {
        "config_path": str(args.config),
        "model_config": model_config.to_dict(),
        "train_config": train_config.to_dict(),
        "parameter_count": model.parameter_count(),
        "tokenizer_vocab_size": tokenizer.vocab_size,
        "tokenizer_sample_rows": tokenizer_sample,
        "train_examples": len(train_examples),
        "seed_train_examples": len(seed_train),
        "synthetic_train_examples": len(synth_train),
        "seed_heldout_examples": len(seed_heldout),
        "synthetic_heldout_examples": len(synth_heldout),
        "excluded_over_context": {
            "train_ids": excluded_train,
            "synthetic_heldout_ids": excluded_synth_heldout,
        },
        "sequence_tokens": {
            "train_max": max(len(e["input_ids"]) for e in train_examples),
            "train_mean": float(np.mean([len(e["input_ids"]) for e in train_examples])),
            "seed_heldout_max": max(len(e["input_ids"]) for e in seed_heldout_examples),
            "train_supervised": int(sum(sum(e["weights"]) for e in train_examples)),
        },
        "benchmark": benchmark,
        "planned_steps": planned_steps,
        "start_step": start_step,
        "end_step": step,
        "stopped_for_budget": stopped_for_budget,
        "time_budget_seconds": args.time_budget_seconds,
        "initial_loss": initial,
        "final_loss": final,
        "heldout_curve": curve,
        "history": history,
        "train_wall_seconds": train_wall,
        "total_wall_seconds": time.time() - started_all,
        "examples_seen": (step - start_step) * train_config.batch_size,
        "environment": {
            "python": platform.python_version(),
            "numpy": np.__version__,
            "platform": platform.platform(),
            "backend": "numpy-autograd-cpu",
        },
    }
    (out / "training_log.json").write_text(json.dumps(log, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"parameter_count": log["parameter_count"], "end_step": step,
                      "train_wall_seconds": round(train_wall, 1),
                      "final_loss": {k: round(v["loss"], 4) for k, v in final.items()}}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
