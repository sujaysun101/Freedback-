#!/usr/bin/env python3
"""Train the 16,384-vocab byte-BPE tokenizer for the dev config (tranche 4).

The project's BPE trainer is a naive full-corpus scan per merge, so
reaching 16,384 merges takes far longer than the 1,024-vocab smoke
tokenizer did. The sample is therefore capped: all 60 seed train rows
plus a deterministic sample of corpus v3.1 train rows. Training rows
only; dev and held-out rows are never seen by the tokenizer. Byte-level
fallback means text outside the sample still encodes exactly, just
with fewer merges.

Writes artifacts/tranche4/dev_tokenizer.json plus a small JSON log.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from freedback_llm.data import completion_text, load_dataset, split_rows  # noqa: E402
from freedback_llm.tokenizer import ByteBPETokenizer  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed-data", default="data/seed_sft.jsonl")
    parser.add_argument("--corpus-data", default="data/corpus_v31.jsonl")
    parser.add_argument("--out", default="artifacts/tranche4/dev_tokenizer.json")
    parser.add_argument("--vocab-size", type=int, default=16384)
    parser.add_argument("--corpus-sample-rows", type=int, default=170)
    parser.add_argument("--seed", type=int, default=20261220)
    args = parser.parse_args()

    seed_train = split_rows(load_dataset(args.seed_data), "train")
    corpus_train = split_rows(load_dataset(args.corpus_data), "train")
    rng = random.Random(args.seed)
    sample = list(seed_train) + rng.sample(
        corpus_train, min(len(corpus_train), args.corpus_sample_rows)
    )
    texts = []
    for row in sample:
        texts += [
            row["input"]["feedback"],
            row["input"]["project_context"],
            row["input"]["source"],
            completion_text(row["output"]),
        ]
    print(f"training tokenizer on {len(sample)} rows, {len(texts)} texts", flush=True)
    started = time.time()
    tokenizer = ByteBPETokenizer.train(texts, vocab_size=args.vocab_size)
    wall = time.time() - started
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tokenizer.save(out)
    log = {
        "vocab_size": tokenizer.vocab_size,
        "target_vocab_size": args.vocab_size,
        "sample_rows": len(sample),
        "seed_train_rows": len(seed_train),
        "corpus_sample_rows": len(sample) - len(seed_train),
        "wall_seconds": round(wall, 1),
        "out": str(out),
    }
    out.with_suffix(".log.json").write_text(json.dumps(log, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(log, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
