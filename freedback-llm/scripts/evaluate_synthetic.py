#!/usr/bin/env python3
"""Synthetic-on-synthetic eval, labeled so it is never confused with the
real seed held-out score. Loss on a deterministic 100 row sample of
synthetic held-out rows, greedy generation on 12 of them, same metrics
and 192 token cap as the seed held-out eval.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from freedback_llm.data import encode_example, load_dataset, split_rows  # noqa: E402
from freedback_llm.evals import evaluate  # noqa: E402
from freedback_llm.generation import FreedbackInference  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", default="artifacts/tranche2")
    parser.add_argument("--data", default="data/synthetic_v2.jsonl")
    parser.add_argument("--sample", type=int, default=100)
    parser.add_argument("--generation-limit", type=int, default=12)
    parser.add_argument("--max-new-tokens", type=int, default=192)
    args = parser.parse_args()

    rows = load_dataset(args.data)
    inference = FreedbackInference(args.checkpoint, max_new_tokens=args.max_new_tokens)
    # A few synthetic rows exceed the 512 token context and were excluded
    # from training too; the eval sample is drawn from encodable rows and
    # the excluded count is reported, never silently truncated.
    def encodable(split_rows_list):
        kept, excluded = [], 0
        for row in split_rows_list:
            try:
                encode_example(inference.tokenizer, row,
                               inference.model.config.context_length)
                kept.append(row)
            except ValueError:
                excluded += 1
        return kept, excluded
    train_pool, train_excluded = encodable(split_rows(rows, "train"))
    heldout_pool, heldout_excluded = encodable(split_rows(rows, "heldout"))
    rng = random.Random(20261219)
    train_sample = rng.sample(train_pool, args.sample)
    heldout_sample = rng.sample(heldout_pool, args.sample)
    result = evaluate(inference, train_sample, heldout_sample,
                      generation_limit=args.generation_limit)
    result["label"] = (
        "SYNTHETIC-ON-SYNTHETIC: synthetic template held-out rows only. "
        "This is not the real seed held-out score and not evidence of "
        "real-world generalization."
    )
    result["excluded_over_context"] = {
        "synthetic_train": train_excluded,
        "synthetic_heldout": heldout_excluded,
    }
    result["checkpoint"] = str(args.checkpoint)
    result["health"] = inference.health()
    out = Path(args.checkpoint) / "eval_synthetic.json"
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    summary = {k: result[k] for k in ("label", "train", "heldout")}
    summary["generation"] = {k: v for k, v in result["generation"].items() if k != "records"}
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
