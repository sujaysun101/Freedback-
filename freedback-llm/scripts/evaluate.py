#!/usr/bin/env python3
"""Evaluate a checkpoint on the held-out split and write eval.json."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from freedback_llm.data import load_dataset, split_rows  # noqa: E402
from freedback_llm.evals import evaluate  # noqa: E402
from freedback_llm.generation import FreedbackInference  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--data", default="data/seed_sft.jsonl")
    parser.add_argument("--generation-limit", type=int, default=None)
    parser.add_argument("--max-new-tokens", type=int, default=256)
    args = parser.parse_args()
    rows = load_dataset(args.data)
    inference = FreedbackInference(args.checkpoint, max_new_tokens=args.max_new_tokens)
    result = evaluate(
        inference,
        split_rows(rows, "train"),
        split_rows(rows, "heldout"),
        generation_limit=args.generation_limit,
    )
    result["checkpoint"] = str(args.checkpoint)
    result["health"] = inference.health()
    out = Path(args.checkpoint) / "eval.json"
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    summary = {k: result[k] for k in ("train", "heldout")}
    summary["generation"] = {k: v for k, v in result["generation"].items() if k != "records"}
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
