#!/usr/bin/env python3
"""One-step tranche 5 run: train, evaluate, package the results.

Runs ``run_training.py`` and then ``run_eval.py`` as separate
processes (so GPU memory from training is fully released before the
eval loads the checkpoint), then writes ``tranche5_results.zip``
next to the output folder holding exactly what has to come back from
the GPU box:

- ``training_log.json`` from the training run;
- ``best/`` (the early-stopped best checkpoint, model weights only,
  plus its tokenizer);
- ``eval.json`` and ``eval.md`` from the eval suite.

The resume checkpoint under ``<out>/last`` is deliberately NOT in
the results zip: with optimizer state it is about 1.1 GB, and it only
matters if training will resume. Keep the whole output folder on
Google Drive (see the bundle README) or zip ``last`` separately
before a Colab session ends if you plan to resume after losing the
runtime.

Usage (from the bundle root):
    python3 run_all.py
    python3 run_all.py --steps 20000 --time-budget-seconds 12600 \
        --checkpoint-every 250
    python3 run_all.py --skip-train        # eval an existing run
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import zipfile
from pathlib import Path

BUNDLE = Path(__file__).resolve().parent


def run(cmd):
    print("+ " + " ".join(str(c) for c in cmd), flush=True)
    completed = subprocess.run([str(c) for c in cmd])
    if completed.returncode != 0:
        print(f"FAILED ({completed.returncode}): {' '.join(str(c) for c in cmd)}",
              flush=True)
        return completed.returncode
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(BUNDLE / "outputs" / "tranche5_dev"))
    parser.add_argument("--steps", type=int, default=None)
    parser.add_argument("--batch-size", type=int, default=None)
    parser.add_argument("--time-budget-seconds", type=float, default=0.0)
    parser.add_argument("--checkpoint-every", type=int, default=None)
    parser.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    parser.add_argument("--amp", choices=("auto", "off", "fp16", "bf16"), default="auto")
    parser.add_argument("--config", default=None)
    parser.add_argument("--tokenizer", default=None)
    parser.add_argument("--skip-train", action="store_true")
    parser.add_argument("--skip-eval", action="store_true")
    parser.add_argument("--no-langsmith", action="store_true")
    args = parser.parse_args()

    out = Path(args.out)
    python = sys.executable

    if not args.skip_train:
        cmd = [python, BUNDLE / "run_training.py", "--out", out,
               "--device", args.device, "--amp", args.amp,
               "--time-budget-seconds", args.time_budget_seconds]
        if args.steps is not None:
            cmd += ["--steps", args.steps]
        if args.batch_size is not None:
            cmd += ["--batch-size", args.batch_size]
        if args.checkpoint_every is not None:
            cmd += ["--checkpoint-every", args.checkpoint_every]
        if args.config:
            cmd += ["--config", args.config]
        if args.tokenizer:
            cmd += ["--tokenizer", args.tokenizer]
        rc = run(cmd)
        if rc != 0:
            return rc

    best = out / "best"
    if not (best / "checkpoint.pt").exists():
        print(f"ERROR: no best checkpoint at {best}; nothing to evaluate.",
              flush=True)
        return 1

    if not args.skip_eval:
        cmd = [python, BUNDLE / "run_eval.py", "--checkpoint", best,
               "--out-prefix", out / "eval", "--device", args.device]
        if args.no_langsmith:
            cmd += ["--no-langsmith"]
        rc = run(cmd)
        if rc != 0:
            return rc

    zip_path = out.parent / "tranche5_results.zip"
    members = []
    for candidate in (out / "training_log.json", out / "eval.json", out / "eval.md"):
        if candidate.exists():
            members.append(candidate)
    members += sorted(best.rglob("*"))
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in members:
            if path.is_file():
                archive.write(path, path.relative_to(out.parent))
    size_mb = zip_path.stat().st_size / 1e6
    print(f"results zip: {zip_path} ({size_mb:.1f} MB, {len(members)} entries)",
          flush=True)
    last = out / "last"
    if last.exists():
        last_mb = sum(p.stat().st_size for p in last.rglob("*") if p.is_file()) / 1e6
        print(f"note: resume state in {last} ({last_mb:.0f} MB) is not in the "
              "results zip. Keep the output folder on Drive, or zip last/ "
              "separately, if training may resume in a later session.",
              flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
