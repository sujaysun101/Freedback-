#!/usr/bin/env python3
"""Tranche 5 GPU trainer for the Freedback LLM dev config.

This is the bundle's training entry point. It runs the exact tranche 4
dev-config training discipline from ``pytorch_port/train_torch.py``
(same config file, same tokenizer, same data pool construction, same
per-step batch RNG, same AdamW hyperparameters, same cosine schedule,
same early stopping keyed to the original seed held-out loss) and adds
the four things the repo trainer does not have, because the repo
trainer is CPU-only:

- device selection: ``--device auto`` (default) uses CUDA when
  ``torch.cuda.is_available()``, else CPU; ``--device cuda`` refuses
  to start when no GPU is present instead of silently training on CPU;
- mixed precision on CUDA: ``--amp auto`` (default) uses fp16
  autocast with a GradScaler, the fast path on a Colab T4; the loss
  itself is still computed in float32, exactly as
  ``common.weighted_loss`` computes it. ``--amp bf16`` and
  ``--amp off`` are available. AMP is always off on CPU;
- periodic checkpoints: every ``--checkpoint-every`` steps the full
  training state (model, optimizer, scaler, step, early-stopping
  state, history) is written to ``<out>/last``;
- resume: ``--resume`` (default on) continues from ``<out>/last``
  when it exists. Batch sampling is seeded per step
  (``default_rng([seed, step, 0])``, same as the repo trainer), so a
  resumed run draws the same batches an uninterrupted run would have
  drawn at those steps.

Two deliberate differences from the repo trainer, both documented in
the bundle README:

- the ``best`` snapshot is saved WITHOUT optimizer state (it exists
  for eval and serving, and it halves the size of the folder that has
  to come back from Colab); ``last`` carries the optimizer state and
  is the resume point;
- checkpoints are saved with tensors on CPU so the repo's existing
  loader (``pytorch_port/common.py``) reads them unchanged. The
  checkpoint.json ``backend`` field keeps the format tag the loader
  requires; the device the run actually trained on is recorded in the
  checkpoint metadata (``trained_on``) and in the training log.

All paths resolve relative to this file's directory (the bundle
root), never the caller's working directory, so the bundle runs from
anywhere.

Usage (from the bundle root):
    python3 run_training.py --out outputs/tranche5_dev
    python3 run_training.py --out outputs/tranche5_dev --steps 20000 \
        --time-budget-seconds 12600 --checkpoint-every 250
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
import torch.nn.functional as F

BUNDLE = Path(__file__).resolve().parent
sys.path.insert(0, str(BUNDLE / "src"))
sys.path.insert(0, str(BUNDLE / "pytorch_port"))

from common import encode_fast  # noqa: E402
from freedback_llm.config import load_configs  # noqa: E402
from freedback_llm.data import collate, encode_example, load_dataset, split_rows  # noqa: E402
from freedback_llm.tokenizer import ByteBPETokenizer  # noqa: E402
from freedback_llm.training import learning_rate_at  # noqa: E402
from model_torch import FreedbackLMTorch  # noqa: E402

FORMAT_VERSION = 2  # matches pytorch_port/common.py


class _FastTokenizer:
    """Same shim as train_torch.py: heap BPE encode, token-identical."""

    def __init__(self, inner):
        self._inner = inner

    def encode(self, text):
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


def weighted_loss_device(model, batch, device):
    """common.weighted_loss with tensors moved to ``device``.

    Identical math: float32 log-softmax, gather, weight-normalized
    mean over supervised tokens.
    """
    input_ids = torch.from_numpy(batch["input_ids"]).to(device)
    targets = torch.from_numpy(batch["targets"]).to(device)
    weights = torch.from_numpy(batch["weights"]).to(device)
    logits = model(input_ids)
    log_probs = F.log_softmax(logits.float(), dim=-1)
    picked = log_probs.gather(-1, targets.unsqueeze(-1)).squeeze(-1)
    return -(picked * weights).sum() / weights.sum()


@torch.no_grad()
def evaluate_loss_device(model, examples, pad_id, device, batch_size=4):
    """common.evaluate_loss_torch on ``device``: token-weighted loss."""
    if not examples:
        return {"loss": float("nan"), "perplexity": float("nan"), "supervised_tokens": 0}
    was_training = model.training
    model.eval()
    total_loss, total_tokens = 0.0, 0.0
    for start in range(0, len(examples), batch_size):
        batch = collate(examples[start:start + batch_size], pad_id)
        tokens = float(batch["weights"].sum())
        total_loss += float(weighted_loss_device(model, batch, device).item()) * tokens
        total_tokens += tokens
    if was_training:
        model.train()
    loss = total_loss / total_tokens
    return {"loss": loss, "perplexity": float(math.exp(min(loss, 50))),
            "supervised_tokens": int(total_tokens)}


def _cpu_state_dict(module):
    return {k: v.detach().cpu() for k, v in module.state_dict().items()}


def _cpu_optimizer_state(optimizer):
    state = optimizer.state_dict()
    for param_state in state["state"].values():
        for key, value in param_state.items():
            if torch.is_tensor(value):
                param_state[key] = value.detach().cpu()
    return state


def save_checkpoint_dir(directory, model, optimizer, step, metadata, scaler=None):
    """Write a checkpoint the repo loader accepts, tensors on CPU.

    Same on-disk shape as common.save_torch_checkpoint (checkpoint.pt
    plus checkpoint.json, format_version 2). The ``backend`` field
    keeps the format tag pytorch_port/common.py requires; the real
    training device is in ``metadata``.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "state_dict": _cpu_state_dict(model),
        "optimizer": _cpu_optimizer_state(optimizer) if optimizer is not None else None,
        "step": int(step),
    }
    if scaler is not None:
        payload["scaler"] = scaler.state_dict()
    tmp = directory / "checkpoint.tmp.pt"
    torch.save(payload, tmp)
    tmp.replace(directory / "checkpoint.pt")
    meta = {
        "format_version": FORMAT_VERSION,
        "backend": "torch-cpu",
        "step": int(step),
        "model_config": model.config.to_dict(),
        "parameter_count": model.parameter_count(),
        "optimizer_step": int(step) if optimizer is not None else None,
        **metadata,
    }
    tmp_json = directory / "checkpoint.tmp.json"
    tmp_json.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    tmp_json.replace(directory / "checkpoint.json")
    return directory


def load_resume(directory, model, device):
    """Load model weights from a bundle/repo checkpoint dir."""
    directory = Path(directory)
    meta = json.loads((directory / "checkpoint.json").read_text(encoding="utf-8"))
    if meta.get("format_version") != FORMAT_VERSION:
        raise ValueError(f"unsupported checkpoint format in {directory}")
    payload = torch.load(directory / "checkpoint.pt", map_location="cpu",
                         weights_only=False)
    model.load_state_dict(payload["state_dict"])
    model.to(device)
    return payload, meta


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(BUNDLE / "configs" / "tranche4_dev_torch.json"))
    parser.add_argument("--out", default=str(BUNDLE / "outputs" / "tranche5_dev"))
    parser.add_argument("--tokenizer", default=str(BUNDLE / "tokenizer" / "dev_tokenizer16k.json"))
    parser.add_argument("--seed-data", default=str(BUNDLE / "data" / "seed_sft.jsonl"))
    parser.add_argument("--corpus-data", default=str(BUNDLE / "data" / "corpus_v31.jsonl"))
    parser.add_argument("--dev-data", default=str(BUNDLE / "data" / "corpus_v31_dev.jsonl"))
    parser.add_argument("--steps", type=int, default=None, help="planned max steps (config default)")
    parser.add_argument("--batch-size", type=int, default=None)
    parser.add_argument("--learning-rate", type=float, default=None)
    parser.add_argument("--warmup-steps", type=int, default=None)
    parser.add_argument("--seed-repeat", type=int, default=10)
    parser.add_argument("--thin-intent-threshold", type=int, default=700)
    parser.add_argument("--thin-intent-repeat", type=int, default=1)
    parser.add_argument("--eval-every", type=int, default=25)
    parser.add_argument("--patience-evals", type=int, default=6)
    parser.add_argument("--min-steps", type=int, default=50)
    parser.add_argument("--checkpoint-every", type=int, default=None,
                        help="periodic resume checkpoint interval (config default)")
    parser.add_argument("--time-budget-seconds", type=float, default=0.0,
                        help="0 means no budget; the run then ends on steps or early stopping")
    parser.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    parser.add_argument("--amp", choices=("auto", "off", "fp16", "bf16"), default="auto",
                        help="auto means fp16 autocast plus GradScaler on CUDA, off on CPU")
    parser.add_argument("--threads", type=int, default=4, help="CPU threads (CPU device only)")
    parser.add_argument("--resume", action=argparse.BooleanOptionalAction, default=True,
                        help="resume from <out>/last when it exists")
    parser.add_argument("--training-stage", default="torch_sft_tranche5_gpu")
    args = parser.parse_args()

    if args.device == "cuda" and not torch.cuda.is_available():
        print("ERROR: --device cuda but torch.cuda.is_available() is False. "
              "Refusing to fall back to CPU silently.", flush=True)
        return 2
    if args.device == "auto":
        device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    else:
        device = torch.device(args.device)
    on_cuda = device.type == "cuda"
    gpu_name = torch.cuda.get_device_name(0) if on_cuda else None
    if not on_cuda:
        torch.set_num_threads(args.threads)
    amp_dtype = None
    if on_cuda and args.amp != "off":
        amp_dtype = torch.bfloat16 if args.amp == "bf16" else torch.float16
    scaler = None
    if amp_dtype is torch.float16:
        try:
            scaler = torch.amp.GradScaler("cuda")
        except (AttributeError, TypeError):
            scaler = torch.cuda.amp.GradScaler()
    print(f"device {device}" + (f" ({gpu_name})" if gpu_name else "")
          + f"; amp {amp_dtype}; torch {torch.__version__}", flush=True)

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
    checkpoint_every = args.checkpoint_every or train_config.checkpoint_every
    planned_steps = train_config.steps
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    eval_batch = 8 if on_cuda else 4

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
    fast_tokenizer = _FastTokenizer(tokenizer)
    corpus_train_ex, excluded_corpus = encode_rows(fast_tokenizer, corpus_train, context)
    seed_train_ex, _ = encode_rows(fast_tokenizer, seed_train, context)
    seed_heldout_ex, excluded_seed_heldout = encode_rows(fast_tokenizer, seed_heldout, context)
    if excluded_seed_heldout:
        raise RuntimeError(f"seed heldout rows over context: {excluded_seed_heldout}")
    corpus_dev_ex, _ = encode_rows(fast_tokenizer, corpus_dev, context)
    corpus_heldout_ex, _ = encode_rows(fast_tokenizer, corpus_heldout, context)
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
    model = FreedbackLMTorch(model_config, seed=train_config.seed).to(device)
    optimizer = torch.optim.AdamW(
        model.parameters(), lr=train_config.learning_rate,
        betas=(train_config.beta1, train_config.beta2),
        weight_decay=train_config.weight_decay,
    )
    pad = tokenizer.special("<pad>")
    device_label = f"torch-{device.type}" + (f" ({gpu_name})" if gpu_name else "")
    metadata = {
        "training_stage": args.training_stage,
        "production_ready": False,
        "init_seed": train_config.seed,
        "trained_on": device_label,
        "amp": str(amp_dtype),
        "honesty_note": (
            "Trained on the PyTorch backend from the tranche 5 GPU bundle "
            f"({device_label}). Checkpoint selected by early stopping on the "
            "original seed held-out loss. Not a useful production LLM until "
            "evals say so; no fallback is served."
        ),
        "dataset": "corpus_v31 train + seed_sft train x"
                   f"{args.seed_repeat} (bundle-relative paths)",
        "train_pool_examples": len(pool),
    }

    def snapshot_best(step_now):
        best = out / "best"
        save_checkpoint_dir(best, model, None, step_now, metadata)
        shutil.copy2(args.tokenizer, best / "tokenizer.json")

    def snapshot_last(step_now, state):
        last = out / "last"
        save_checkpoint_dir(last, model, optimizer, step_now, metadata, scaler=scaler)
        shutil.copy2(args.tokenizer, last / "tokenizer.json")
        (last / "train_state.json").write_text(
            json.dumps(state, indent=2) + "\n", encoding="utf-8")

    sets = {"seed_heldout": seed_heldout_ex, "corpus_dev_sample100": dev_sample,
            "corpus_heldout_sample100": heldout_sample}

    history, curve = [], []
    best_loss, best_step, bad_evals = float("inf"), None, 0
    step, stopped_reason = 0, "max_steps"
    resumed_from = None
    last_dir = out / "last"
    if args.resume and (last_dir / "checkpoint.pt").exists():
        payload, _meta = load_resume(last_dir, model, device)
        if payload.get("optimizer") is not None:
            optimizer.load_state_dict(payload["optimizer"])
        if scaler is not None and payload.get("scaler") is not None:
            scaler.load_state_dict(payload["scaler"])
        step = int(payload.get("step", 0))
        resumed_from = step
        state_path = last_dir / "train_state.json"
        if state_path.exists():
            state = json.loads(state_path.read_text(encoding="utf-8"))
            best_loss = state.get("best_loss", best_loss)
            best_step = state.get("best_step", best_step)
            bad_evals = state.get("bad_evals", 0)
            history = state.get("history", [])
            curve = state.get("curve", [])
        print(f"resumed from {last_dir} at step {step} "
              f"(best {best_loss}@{best_step})", flush=True)

    if resumed_from is None:
        initial = {name: evaluate_loss_device(model, ex, pad, device, batch_size=eval_batch)
                   for name, ex in sets.items()}
        print("initial loss", json.dumps(
            {k: round(v["loss"], 4) for k, v in initial.items()}), flush=True)
    else:
        initial = None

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
            optimizer.zero_grad()
            if amp_dtype is not None:
                with torch.autocast(device_type="cuda", dtype=amp_dtype):
                    loss = weighted_loss_device(model, batch, device)
            else:
                loss = weighted_loss_device(model, batch, device)
            if scaler is not None:
                scaler.scale(loss).backward()
                scaler.unscale_(optimizer)
                grad_norm = torch.nn.utils.clip_grad_norm_(
                    model.parameters(), train_config.grad_clip)
                scaler.step(optimizer)
                scaler.update()
            else:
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
                      f"median step {float(np.median(step_times[-10:])):.3f}s", flush=True)
            if checkpoint_every and step % checkpoint_every == 0 and step < planned_steps:
                snapshot_last(step, {"best_loss": best_loss, "best_step": best_step,
                                     "bad_evals": bad_evals, "history": history,
                                     "curve": curve})
                print(f"  resume checkpoint saved at step {step}", flush=True)
        model.eval()
        held = evaluate_loss_device(model, seed_heldout_ex, pad, device,
                                    batch_size=eval_batch)
        record = {"step": step, "seed_heldout_loss": held["loss"],
                  "train_batch_loss": history[-1]["loss"],
                  "elapsed_seconds": time.time() - train_started}
        if step % 100 == 0 or step == planned_steps:
            record["corpus_dev_sample100_loss"] = evaluate_loss_device(
                model, dev_sample, pad, device, batch_size=eval_batch)["loss"]
        curve.append(record)
        print(f"eval step {step} seed heldout loss {held['loss']:.4f} "
              f"best {best_loss:.4f}@{best_step}", flush=True)
        if held["loss"] < best_loss - 0.005:
            best_loss, best_step, bad_evals = held["loss"], step, 0
            snapshot_best(step)
            print(f"  new best at step {step}", flush=True)
        else:
            bad_evals += 1
        snapshot_last(step, {"best_loss": best_loss, "best_step": best_step,
                             "bad_evals": bad_evals, "history": history,
                             "curve": curve})
        model.train()
        elapsed = time.time() - train_started
        if step >= args.min_steps and bad_evals >= args.patience_evals:
            stopped_reason = f"early_stopping_patience_{args.patience_evals}"
            break
        if args.time_budget_seconds and elapsed > args.time_budget_seconds \
                and step < planned_steps:
            stopped_reason = "time_budget"
            break
    train_wall = time.time() - train_started

    # Final losses for the best checkpoint, reloaded from disk (CPU load,
    # the same loader path the repo uses, then moved to the device).
    best_model, _, best_meta = _load_best(out / "best", device)
    best_final = {name: evaluate_loss_device(best_model, ex, pad, device,
                                             batch_size=eval_batch)
                  for name, ex in sets.items()}
    supervised_unique = int(sum(sum(e["weights"]) for e in corpus_train_ex + seed_train_ex))
    peak_gpu_mb = None
    if on_cuda:
        peak_gpu_mb = round(torch.cuda.max_memory_allocated() / 1e6, 1)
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
        "resumed_from_step": resumed_from,
        "initial_loss": initial,
        "best_final_loss": best_final,
        "heldout_curve": curve,
        "history_tail": history[-20:],
        "train_wall_seconds": train_wall,
        "total_wall_seconds": time.time() - started_all,
        "examples_seen_this_session": (step - (resumed_from or 0)) * train_config.batch_size,
        "median_step_seconds": float(np.median(step_times)) if step_times else None,
        "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
        "peak_gpu_memory_mb": peak_gpu_mb,
        "environment": {"python": platform.python_version(),
                        "torch": torch.__version__, "device": str(device),
                        "gpu": gpu_name, "amp": str(amp_dtype),
                        "platform": platform.platform(),
                        "backend": f"torch-{device.type}"},
    }
    (out / "training_log.json").write_text(json.dumps(log, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: log[k] for k in ("parameter_count", "end_step", "best_step",
                                          "best_seed_heldout_loss", "stopped_reason",
                                          "train_wall_seconds", "median_step_seconds",
                                          "peak_rss_mb", "peak_gpu_memory_mb")}, indent=2))
    return 0


def _load_best(best_dir, device):
    """Load <out>/best through the repo-format loader, model to device."""
    from common import load_torch_checkpoint

    model, optimizer_payload, meta = load_torch_checkpoint(best_dir)
    model.to(device)
    return model, optimizer_payload, meta


if __name__ == "__main__":
    raise SystemExit(main())
