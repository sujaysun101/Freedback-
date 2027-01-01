"""encode_fast must equal ByteBPETokenizer.encode token for token.

Run inside the port venv:
    PYTHONPATH=src .venv-torch/bin/python -m unittest tests.test_encode_fast

The fast encoder exists because the reference encoder's rescan loop
made bulk corpus encoding the bottleneck of dev-config training. If
these two ever disagree, training data silently changes, so equality
is pinned on real corpus rows, the seed set, edge cases, and the
trained 16k dev tokenizer when it is present.
"""

from __future__ import annotations

import json
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "pytorch_port"))

try:
    import torch  # noqa: F401
    from common import encode_fast

    HAS_TORCH = True
except ImportError:
    HAS_TORCH = False

from freedback_llm.data import completion_text, load_dataset  # noqa: E402
from freedback_llm.tokenizer import ByteBPETokenizer  # noqa: E402


@unittest.skipUnless(HAS_TORCH, "torch venv required")
class TestEncodeFast(unittest.TestCase):
    def _check_tokenizer(self, tokenizer, texts):
        for text in texts:
            self.assertEqual(encode_fast(tokenizer, text), tokenizer.encode(text),
                             msg=f"mismatch on {text[:60]!r}")

    def test_edge_cases_byte_tokenizer(self):
        tokenizer = ByteBPETokenizer()
        self._check_tokenizer(tokenizer, ["", "a", "ab", "aaaa", "the the the",
                                          "héllo wörld", "{\"a\": 1}" * 20])

    def test_seed_rows_with_16k_tokenizer(self):
        path = ROOT / "artifacts/tranche4/dev_tokenizer16k.json"
        if not path.exists():
            self.skipTest("dev tokenizer artifact not present")
        tokenizer = ByteBPETokenizer.load(path)
        rows = load_dataset(ROOT / "data/seed_sft.jsonl")
        texts = []
        for row in rows:
            texts.append(row["input"]["feedback"])
            texts.append(row["input"].get("project_context", ""))
            texts.append(completion_text(row["output"]))
        self._check_tokenizer(tokenizer, texts)

    def test_corpus_rows_with_16k_tokenizer(self):
        path = ROOT / "artifacts/tranche4/dev_tokenizer16k.json"
        corpus = ROOT / "data/corpus_v31.jsonl"
        if not path.exists() or not corpus.exists():
            self.skipTest("dev tokenizer or corpus v3.1 not present")
        tokenizer = ByteBPETokenizer.load(path)
        rows = load_dataset(corpus)[:40]
        texts = [completion_text(r["output"]) for r in rows]
        self._check_tokenizer(tokenizer, texts)

    def test_fast_enough_for_bulk_encoding(self):
        path = ROOT / "artifacts/tranche4/dev_tokenizer16k.json"
        if not path.exists():
            self.skipTest("dev tokenizer artifact not present")
        tokenizer = ByteBPETokenizer.load(path)
        rows = load_dataset(ROOT / "data/seed_sft.jsonl")
        text = completion_text(rows[0]["output"])
        start = time.perf_counter()
        for _ in range(20):
            encode_fast(tokenizer, text)
        elapsed = time.perf_counter() - start
        # 20 encodes of a full completion must take well under the
        # reference encoder's per-row cost; the bound is generous on
        # purpose (throttled CI), it exists to catch a regression back
        # to rescan behavior, not to benchmark.
        self.assertLess(elapsed, 20.0)


if __name__ == "__main__":
    unittest.main()
