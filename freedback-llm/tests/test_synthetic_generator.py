"""Tests for the tranche 2 synthetic generator and chunked training."""

import importlib.util
import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

import numpy as np

from freedback_llm.config import ModelConfig, TrainConfig
from freedback_llm.data import load_dataset
from freedback_llm.model import FreedbackLM
from freedback_llm.schema import validate_translate_output, validate_translate_request
from freedback_llm.training import train

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "generate_synthetic", ROOT / "scripts" / "generate_synthetic.py")
generator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generator)


class SyntheticGeneratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        seed_rows = load_dataset(ROOT / "data" / "seed_sft.jsonl")
        cls.seed_feedback = {
            generator._normalize(r["input"]["feedback"]) for r in seed_rows}
        cls.rows = generator.generate(600, 60, 12345, cls.seed_feedback)

    def test_rows_validate_and_are_labeled_synthetic(self):
        for row in self.rows:
            validate_translate_request(row["input"])
            validate_translate_output(row["output"])
            self.assertTrue(row["input"]["source"].startswith("synthetic_"))

    def test_unique_and_disjoint_from_seed(self):
        keys = [generator._normalize(r["input"]["feedback"]) for r in self.rows]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertFalse(set(keys) & self.seed_feedback)

    def test_no_heldout_scenario_vocabulary(self):
        for row in self.rows:
            text = (row["input"]["feedback"] + " " +
                    row["input"]["project_context"]).lower()
            for word in generator.HELDOUT_BLOCKLIST:
                self.assertIsNone(
                    generator.re.search(r"\b" + generator.re.escape(word) + r"\b", text),
                    f"{word!r} in {text!r}")

    def test_vocabulary_and_task_counts(self):
        counts = Counter(len(r["output"]["tasks"]) for r in self.rows)
        self.assertEqual(set(counts), {1, 2, 3})
        self.assertGreater(counts[2] + counts[3], counts[1] * 0.8)
        for row in self.rows:
            self.assertIn(row["output"]["intent"], generator.INTENTS)
            self.assertTrue(0.5 <= row["output"]["confidence"] <= 0.97)
            for task in row["output"]["tasks"]:
                self.assertIn(task["type"], generator.TASK_TYPES)
                self.assertIn(task["priority"], generator.PRIORITIES)
                self.assertTrue(2 <= len(task["acceptance_criteria"]) <= 3)
                self.assertTrue(len(task["clarifying_questions"]) <= 2)
            self.assertTrue(len(row["output"]["missing_information"]) <= 2)

    def test_all_intents_present_and_optional_fields_vary(self):
        intents = {r["output"]["intent"] for r in self.rows}
        self.assertEqual(intents, set(generator.INTENTS))
        with_q = [r for r in self.rows
                  if any(t["clarifying_questions"] for t in r["output"]["tasks"])]
        without_q = [r for r in self.rows
                     if not any(t["clarifying_questions"] for t in r["output"]["tasks"])]
        self.assertTrue(with_q and without_q)
        self.assertTrue(any(r["output"]["missing_information"] for r in self.rows))
        self.assertTrue(any(not r["output"]["missing_information"] for r in self.rows))

    def test_deterministic_for_fixed_seed(self):
        again = generator.generate(600, 60, 12345, self.seed_feedback)
        self.assertEqual(
            [r["input"]["feedback"] for r in self.rows],
            [r["input"]["feedback"] for r in again])

    def test_split_sizes(self):
        counts = Counter(r["split"] for r in self.rows)
        self.assertEqual(counts, {"train": 540, "heldout": 60})

    def test_shipped_synthetic_file_matches_contract(self):
        path = ROOT / "data" / "synthetic_v2.jsonl"
        if not path.exists():
            self.skipTest("synthetic_v2.jsonl not generated yet")
        rows = load_dataset(path)
        self.assertTrue(2000 <= len(rows) <= 5000)
        seed = load_dataset(ROOT / "data" / "seed_sft.jsonl")
        self.assertFalse(
            {r["input"]["feedback"] for r in rows}
            & {r["input"]["feedback"] for r in seed})
        self.assertTrue(all(r["input"]["source"].startswith("synthetic_")
                            for r in rows))


class ChunkedTrainingTests(unittest.TestCase):
    def test_stop_step_checkpoint_and_resume(self):
        config = ModelConfig(vocab_size=300, context_length=64, d_model=32,
                             n_layer=2, n_head=4, d_ff=96)
        example = {"id": "tiny", "input_ids": list(range(10, 30)),
                   "targets": list(range(11, 31)),
                   "weights": [0.0] * 5 + [1.0] * 15}
        model = FreedbackLM(config, seed=7)
        train_config = TrainConfig(steps=6, batch_size=1, warmup_steps=1,
                                   checkpoint_every=50)
        with tempfile.TemporaryDirectory() as tmp:
            first = train(model, [example], 0, train_config,
                          checkpoint_dir=tmp, stop_step=2)
            self.assertEqual((first["start_step"], first["end_step"]), (0, 2))
            meta = json.loads((Path(tmp) / "checkpoint.json").read_text())
            self.assertEqual(meta["step"], 2)
            second = train(model, [example], 0, train_config,
                           checkpoint_dir=tmp, resume=True, stop_step=6)
            self.assertEqual((second["start_step"], second["end_step"]), (2, 6))
            self.assertTrue(np.isfinite(second["history"][-1]["loss"]))


if __name__ == "__main__":
    unittest.main()
