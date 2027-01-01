"""Full training entry point for the PyTorch backend (tranche 4).

Config-driven and dataset-driven on purpose: any model config JSON and
any dataset files in the project format can be trained with the same
command, which is what makes this reusable infrastructure rather than
a Freedback one-off. It mirrors the NumPy tranche discipline exactly:

- training pool = corpus train rows + the original seed train rows
  repeated --seed-repeat times (upweighting), plus extra copies of
  thin-intent corpus rows (--thin-intent-repeat for intents under
  --thin-intent-threshold), all as pool references, files unchanged;
- early stopping keyed to the original seed held-out loss, evaluated
  every --eval-every steps; the best checkpoint is snapshotted to
  <out>/best the moment it improves;
- a hard --time-budget-seconds cap, checked between eval chunks;
- throughput measured on the first steps and reported, along with
  peak RSS, in the training log. Nothing about the run is claimed
  that the log does not show.

Usage (from the project root, inside .venv-torch):
    .venv-torch/bin/python pytorch_port/train_torch.py \
        --config configs/tranche4_smoke_torch.json \
        --tokenizer artifacts/tranche3/best/tokenizer.json \
        --out artifacts/tranche4/smoke_torch --time-budget-seconds 1500
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import random
import resource
import shutil
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "pytorch_port"))

from common import evaluate_loss_torch, save_torch_checkpoint, weighted_loss  # noqa: E402
from freedback_llm.config import load_configs  # noqa: E402
from freedback_llm.data import collate, encode_example, load_dataset, split_rows  # noqa: E402
from freedback_llm.tokenizer import ByteBPETokenizer  # noqa: E402
from freedback_llm.training import learning_rate_at  # noqa: E402
from model_torch import FreedbackLMTorch  # noqa: E402


class _FastTokenizer:
    """Tokenizer shim: identical tokens, heap-based BPE encode.

    Bulk corpus encoding with the reference encoder's rescan loop did
    not finish 6,953 rows in 7 minutes; encode_fast is pinned equal
    to it token for token by tests.test_encode_fast.
    """

    def __init__(self, inner):
        self._inner = inner

    def encode(self, text):
        from common import encode_fast

        return encode_fast(self._inner, text)

    def __getattr__(self, name):
        return getattr(self._inner, name)


def encode_rows(tokenizer, rows, context):
    examples, excluded = [], []
    for row in rows:
        try:
            examples.append(encode_example(tokenizer, row, context))
        except ValueError:
            excluded.append(row["id"])
    return examples, excluded


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--tokenizer", required=True)
    parser.add_argument("--seed-data", default="data/seed_sft.jsonl")
    parser.add_argument("--corpus-data", default="data/corpus_v31.jsonl")
    parser.add_argument("--dev-data", default="data/corpus_v31_dev.jsonl")
    parser.add_argument("--steps", type=int, default=None, help="planned max steps")
    parser.add_argument("--batch-size", type=int, default=None)
    parser.add_argument("--learning-rate", type=float, default=None)
    parser.add_argument("--warmup-steps", type=int, default=None)
    parser.add_argument("--seed-repeat", type=int, default=10)
    parser.add_argument("--thin-intent-threshold", type=int, default=700)
    parser.add_argument("--thin-intent-repeat", type=int, default=1,
                        help="extra pool copies for corpus rows under the threshold")
    parser.add_argument("--eval-every", type=int, default=25)
    parser.add_argument("--patience-evals", type=int, default=6)
    parser.add_argument("--min-steps", type=int, default=50)
    parser.add_argument("--time-budget-seconds", type=float, default=1500.0)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--training-stage", default="torch_sft_tranche4")
    args = parser.parse_args()

    torch.set_num_threads(args.threads)
    started_all = time.time()
    model_config, train_config = load_configs(args.config)
    if args.steps is not None:
        train_config.steps = args.steps
    if args.batch_size is not None:
        train_config.batch_size = args.batch_size
    if args.learning_rate is not None:
        train_config.learning_rate = args.learning_rate
    if args.warmup_steps is not None:
        train_config.warmup_steps = args.warmup_steps
    planned_steps = train_config.steps
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    tokenizer = ByteBPETokenizer.load(args.tokenizer)
    if tokenizer.vocab_size != model_config.vocab_size:
        raise ValueError(
            f"tokenizer vocab {tokenizer.vocab_size} != config vocab {model_config.vocab_size}"
        )
    seed_rows = load_dataset(args.seed_data)
    corpus_rows = load_dataset(args.corpus_data)
    seed_train = split_rows(seed_rows, "train")
    seed_heldout = split_rows(seed_rows, "heldout")
    corpus_train = split_rows(corpus_rows, "train")
    corpus_dev = load_dataset(args.dev_data) if args.dev_data else []
    corpus_heldout = split_rows(corpus_rows, "heldout")
    print(f"seed train {len(seed_train)} heldout {len(seed_heldout)}; corpus train "
          f"{len(corpus_train)} dev {len(corpus_dev)} heldout {len(corpus_heldout)}",
          flush=True)

    context = model_config.context_length
    tokenizer = _FastTokenizer(tokenizer)
    corpus_train_ex, excluded_corpus = encode_rows(tokenizer, corpus_train, context)
    seed_train_ex, _ = encode_rows(tokenizer, seed_train, context)
    seed_heldout_ex, excluded_seed_heldout = encode_rows(tokenizer, seed_heldout, context)
    if excluded_seed_heldout:
        raise RuntimeError(f"seed heldout rows over context: {excluded_seed_heldout}")
    corpus_dev_ex, _ = encode_rows(tokenizer, corpus_dev, context)
    corpus_heldout_ex, _ = encode_rows(tokenizer, corpus_heldout, context)
    intent_by_id = {row["id"]: row["output"]["intent"] for row in corpus_train}
    ex_intent = [intent_by_id[e["id"]] for e in corpus_train_ex]
    intent_counts = Counter(ex_intent)
    thin_intents = sorted(i for i, c in intent_counts.items()
                          if c < args.thin_intent_threshold)
    pool = list(corpus_train_ex)
    thin_extra = 0
    for _ in range(args.thin_intent_repeat):
        extra = [e for e, i in zip(corpus_train_ex, ex_intent) if i in thin_intents]
        pool.extend(extra)
        thin_extra += len(extra)
    for _ in range(args.seed_repeat):
        pool.extend(seed_train_ex)
    sample_rng = random.Random(train_config.seed + 1)
    dev_sample = sample_rng.sample(corpus_dev_ex, min(100, len(corpus_dev_ex)))
    heldout_sample = sample_rng.sample(corpus_heldout_ex, min(100, len(corpus_heldout_ex)))
    print(f"pool {len(pool)} ({len(corpus_train_ex)} corpus + {thin_extra} thin-intent "
          f"extra + {args.seed_repeat}x{len(seed_train_ex)} seed); thin intents "
          f"{thin_intents}; excluded over context {len(excluded_corpus)}", flush=True)

    torch.manual_seed(train_config.seed)
    model = FreedbackLMTorch(model_config, seed=train_config.seed)
    optimizer = torch.optim.AdamW(
        model.parameters(), lr=train_config.learning_rate,
        betas=(train_config.beta1, train_config.beta2),
        weight_decay=train_config.weight_decay,
    )
    pad = tokenizer.special("<pad>")
    metadata = {
        "training_stage": args.training_stage,
        "production_ready": False,
        "init_seed": train_config.seed,
        "honesty_note": (
            "Trained on the PyTorch CPU backend in this VM. Checkpoint "
            "selected by early stopping on the original seed held-out "
            "loss. Not a useful production LLM until evals say so; no "
            "fallback is served."
        ),
        "dataset": f"{args.corpus_data} train + {args.seed_data} train x{args.seed_repeat}",
        "train_pool_examples": len(pool),
    }

    def snapshot_best() -> None:
        best = out / "best"
        save_torch_checkpoint(best, model, optimizer, step, metadata)
        shutil.copy2(args.tokenizer, best / "tokenizer.json")

    sets = {"seed_heldout": seed_heldout_ex, "corpus_dev_sample100": dev_sample,
            "corpus_heldout_sample100": heldout_sample}
    initial = {name: evaluate_loss_torch(model, ex, pad, batch_size=4)
               for name, ex in sets.items()}
    print("initial loss", json.dumps({k: round(v["loss"], 4) for k, v in initial.items()}),
          flush=True)

    history, curve = [], []
    best_loss, best_step, bad_evals = float("inf"), None, 0
    step, stopped_reason = 0, "max_steps"
    train_started = time.time()
    step_times = []
    model.train()
    while step < planned_steps:
        chunk_end = min(step + args.eval_every, planned_steps)
        while step < chunk_end:
            rng = np.random.default_rng([train_config.seed, step, 0])
            size = min(train_config.batch_size, len(pool))
            indices = rng.choice(len(pool), size=size, replace=False)
            batch = collate([pool[int(i)] for i in indices], pad)
            lr = learning_rate_at(step, train_config)
            for group in optimizer.param_groups:
                group["lr"] = lr
            t0 = time.time()
            loss = weighted_loss(model, batch)
            optimizer.zero_grad()
            loss.backward()
            grad_norm = torch.nn.utils.clip_grad_norm_(
                model.parameters(), train_config.grad_clip)
            optimizer.step()
            step_times.append(time.time() - t0)
            step += 1
            history.append({"step": step, "loss": float(loss.item()),
                            "learning_rate": lr, "grad_norm": float(grad_norm),
                            "elapsed_seconds": time.time() - train_started})
            if step % 10 == 0 or step == 1:
                print(f"step {step} loss {float(loss.item()):.4f} "
                      f"median step {float(np.median(step_times[-10:])):.2f}s", flush=True)
        model.eval()
        held = evaluate_loss_torch(model, seed_heldout_ex, pad, batch_size=4)
        record = {"step": step, "seed_heldout_loss": held["loss"],
                  "train_batch_loss": history[-1]["loss"],
                  "elapsed_seconds": time.time() - train_started}
        if step % 100 == 0 or step == planned_steps:
            record["corpus_dev_sample100_loss"] = evaluate_loss_torch(
                model, dev_sample, pad, batch_size=4)["loss"]
        curve.append(record)
        print(f"eval step {step} seed heldout loss {held['loss']:.4f} "
              f"best {best_loss:.4f}@{best_step}", flush=True)
        if held["loss"] < best_loss - 0.005:
            best_loss, best_step, bad_evals = held["loss"], step, 0
            snapshot_best()
            print(f"  new best at step {step}", flush=True)
        else:
            bad_evals += 1
        model.train()
        elapsed = time.time() - train_started
        if step >= args.min_steps and bad_evals >= args.patience_evals:
            stopped_reason = f"early_stopping_patience_{args.patience_evals}"
            break
        if elapsed > args.time_budget_seconds and step < planned_steps:
            stopped_reason = "time_budget"
            break
    train_wall = time.time() - train_started

    # Final losses for the best checkpoint, reloaded from disk.
    from common import load_torch_checkpoint

    best_model, _, best_meta = load_torch_checkpoint(out / "best")
    best_final = {name: evaluate_loss_torch(best_model, ex, pad, batch_size=4)
                  for name, ex in sets.items()}
    supervised_unique = int(sum(sum(e["weights"]) for e in corpus_train_ex + seed_train_ex))
    log = {
        "config_path": str(args.config),
        "model_config": model_config.to_dict(),
        "train_config": train_config.to_dict(),
        "parameter_count": model.parameter_count(),
        "tokenizer": str(args.tokenizer),
        "tokenizer_vocab_size": tokenizer.vocab_size,
        "corpus_train_rows": len(corpus_train),
        "corpus_dev_rows": len(corpus_dev),
        "corpus_heldout_rows": len(corpus_heldout),
        "seed_train_rows": len(seed_train),
        "seed_repeat": args.seed_repeat,
        "thin_intents": thin_intents,
        "thin_intent_counts_in_corpus_train": {i: intent_counts[i] for i in thin_intents},
        "thin_intent_extra_pool_rows": thin_extra,
        "train_pool_examples": len(pool),
        "excluded_over_context": {"corpus_train_count": len(excluded_corpus)},
        "supervised_tokens_unique_rows": supervised_unique,
        "planned_max_steps": planned_steps,
        "end_step": step,
        "stopped_reason": stopped_reason,
        "best_step": best_step,
        "best_seed_heldout_loss": best_loss,
        "best_checkpoint_meta_step": best_meta.get("step"),
        "initial_loss": initial,
        "best_final_loss": best_final,
        "heldout_curve": curve,
        "history_tail": history[-20:],
        "train_wall_seconds": train_wall,
        "total_wall_seconds": time.time() - started_all,
        "examples_seen": step * train_config.batch_size,
        "median_step_seconds": float(np.median(step_times)) if step_times else None,
        "tokens_per_second_approx": (
            float(np.mean([sum(e["weights"]) for e in corpus_train_ex[:200]]))
            * train_config.batch_size / float(np.median(step_times))
            if step_times else None
        ),
        "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
        "environment": {"python": platform.python_version(),
                        "torch": torch.__version__, "threads": args.threads,
                        "platform": platform.platform(), "backend": "torch-cpu"},
    }
    (out / "training_log.json").write_text(json.dumps(log, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: log[k] for k in ("parameter_count", "end_step", "best_step",
                                          "best_seed_heldout_loss", "stopped_reason",
                                          "train_wall_seconds", "median_step_seconds",
                                          "peak_rss_mb")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
