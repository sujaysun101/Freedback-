"""Tests for the tranche 3 corpus generator and shipped corpus files."""

import importlib.util
import json
import re
import unittest
from collections import Counter, defaultdict
from pathlib import Path

from freedback_llm.data import load_dataset
from freedback_llm.schema import validate_translate_output, validate_translate_request

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "generate_corpus_v3", ROOT / "scripts" / "generate_corpus_v3.py")
generator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generator)


def _read_jsonl(path):
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _scenario_key(row_id):
    # v3-<split>-<scenario_key>-r<variant>
    assert row_id.startswith("v3-")
    body = row_id[3:]
    _split, _, rest = body.partition("-")
    key, _, _variant = rest.rpartition("-r")
    return key


class CorpusV3GeneratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed_rows = _read_jsonl(ROOT / "data" / "seed_sft.jsonl")
        cls.seed_feedback = {r["input"]["feedback"] for r in cls.seed_rows}
        cls.grouped = generator.generate(cls.seed_feedback, seed=777,
                                         scenario_limit=160)
        cls.sample = (cls.grouped["train"] + cls.grouped["heldout"]
                      + cls.grouped["dev"])

    def test_generated_rows_validate(self):
        self.assertTrue(self.sample)
        for row in self.sample:
            self.assertEqual(set(row), {"id", "split", "input", "output",
                                        "_scenario", "_family", "_transform"})
            validate_translate_request(row["input"])
            validate_translate_output(row["output"])
            self.assertTrue(row["input"]["source"].startswith("synthetic_v3_"))
            self.assertIn(row["output"]["intent"], generator.INTENTS)
            for task in row["output"]["tasks"]:
                self.assertIn(task["type"], generator.TASK_TYPES)
                self.assertIn(task["priority"], generator.PRIORITIES)
                self.assertTrue(2 <= len(task["acceptance_criteria"]) <= 3)
                self.assertTrue(len(task["clarifying_questions"]) <= 2)
            self.assertTrue(len(row["output"]["missing_information"]) <= 2)
            self.assertTrue(1 <= len(row["output"]["tasks"]) <= 3)

    def test_generated_unique_and_disjoint_from_seed(self):
        fb = [r["input"]["feedback"] for r in self.sample]
        self.assertEqual(len(fb), len(set(fb)))
        norm = [generator._normalize(t) for t in fb]
        self.assertEqual(len(norm), len(set(norm)))
        seed_norm = {generator._normalize(t) for t in self.seed_feedback}
        self.assertFalse(set(norm) & seed_norm)

    def test_generated_no_blocklist(self):
        for row in self.sample:
            text = json.dumps(row["input"]).lower()
            for word in generator.HELDOUT_BLOCKLIST:
                self.assertIsNone(
                    re.search(r"\b" + re.escape(word) + r"\b", text),
                    f"{word!r} in {text!r}")

    def test_generated_scenario_disjoint_across_splits(self):
        seen = {}
        for row in self.sample:
            key = _scenario_key(row["id"])
            if key in seen:
                self.assertEqual(seen[key], row["split"])
            seen[key] = row["split"]

    def test_generated_ambiguous_rows(self):
        vague = [r for r in self.sample if r["_transform"] == "vague"]
        self.assertTrue(vague)
        for row in vague:
            self.assertTrue(row["output"]["missing_information"])
            self.assertTrue(any(t["clarifying_questions"]
                                for t in row["output"]["tasks"]))
            self.assertLessEqual(row["output"]["confidence"], 0.65)

    def test_generated_conflicting_rows_keep_both_tasks(self):
        conf = [r for r in self.sample if r["_transform"] == "conflicting"]
        if not conf:
            self.skipTest("no conflicting rows in this small sample")
        for row in conf:
            self.assertEqual(len(row["output"]["tasks"]), 2)
            self.assertTrue(any(t["clarifying_questions"]
                                for t in row["output"]["tasks"]))
            self.assertTrue(row["output"]["missing_information"])

    def test_deterministic_for_fixed_seed(self):
        again = generator.generate(self.seed_feedback, seed=777,
                                   scenario_limit=160)
        self.assertEqual(
            [r["input"]["feedback"] for r in self.sample],
            [r["input"]["feedback"] for g in
             (again["train"], again["heldout"], again["dev"]) for r in g])


class ShippedCorpusV3Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        main_path = ROOT / "data" / "corpus_v3.jsonl"
        dev_path = ROOT / "data" / "corpus_v3_dev.jsonl"
        if not main_path.exists():
            raise unittest.SkipTest("corpus_v3.jsonl not generated yet")
        # Main file must be loadable by the project's own loader, which
        # only accepts train/heldout.
        cls.main = load_dataset(main_path)
        cls.dev = _read_jsonl(dev_path) if dev_path.exists() else []
        cls.seed = _read_jsonl(ROOT / "data" / "seed_sft.jsonl")
        cls.all_rows = cls.main + cls.dev

    def test_split_counts_above_minimums(self):
        counts = Counter(r["split"] for r in self.all_rows)
        self.assertTrue(10000 <= len(self.all_rows) <= 14000, counts)
        self.assertGreaterEqual(counts["heldout"], 1000)
        self.assertGreaterEqual(counts["dev"], 800)
        self.assertEqual({r["split"] for r in self.main},
                         {"train", "heldout"})
        self.assertEqual({r["split"] for r in self.dev}, {"dev"})

    def test_sampled_rows_schema_valid(self):
        for row in self.all_rows[::37]:
            validate_translate_request(row["input"])
            validate_translate_output(row["output"])
            self.assertIn(row["output"]["intent"], generator.INTENTS)

    def test_feedback_unique_and_no_seed_overlap(self):
        fb = [r["input"]["feedback"] for r in self.all_rows]
        self.assertEqual(len(fb), len(set(fb)))
        seed_fb = {r["input"]["feedback"] for r in self.seed}
        self.assertFalse(set(fb) & seed_fb)
        norm = {generator._normalize(t) for t in fb}
        seed_norm = {generator._normalize(r["input"]["feedback"])
                     for r in self.seed}
        self.assertFalse(norm & seed_norm)
        ids = [r["id"] for r in self.all_rows]
        self.assertEqual(len(ids), len(set(ids)))

    def test_scenario_keys_disjoint_between_splits(self):
        by_key = defaultdict(set)
        for row in self.all_rows:
            by_key[_scenario_key(row["id"])].add(row["split"])
        self.assertTrue(all(len(v) == 1 for v in by_key.values()))
        self.assertGreater(len(by_key), 3000)

    def test_blocklist_absent_from_inputs(self):
        for row in self.all_rows[::13]:
            text = (row["input"]["feedback"] + " "
                    + row["input"]["project_context"]).lower()
            for word in generator.HELDOUT_BLOCKLIST:
                self.assertIsNone(
                    re.search(r"\b" + re.escape(word) + r"\b", text),
                    f"{word!r} in {text!r}")

    def test_ambiguous_rows_in_shipped_corpus(self):
        vague = [r for r in self.all_rows
                 if r["input"]["source"] == "synthetic_v3_vague"]
        self.assertGreaterEqual(len(vague), 500)
        for row in vague:
            self.assertTrue(row["output"]["missing_information"])
            self.assertTrue(any(t["clarifying_questions"]
                                for t in row["output"]["tasks"]))
            self.assertLessEqual(row["output"]["confidence"], 0.65)

    def test_multi_task_and_conflict_shares(self):
        multi = [r for r in self.all_rows if len(r["output"]["tasks"]) >= 2]
        self.assertGreater(len(multi) / len(self.all_rows), 0.25)
        conf = [r for r in self.all_rows
                if r["input"]["source"] == "synthetic_v3_conflicting"]
        self.assertGreaterEqual(len(conf), 300)
        for row in conf:
            self.assertEqual(len(row["output"]["tasks"]), 2)

    def test_stats_file_matches_corpus(self):
        stats_path = ROOT / "artifacts" / "tranche3" / "dataset_stats.json"
        if not stats_path.exists():
            self.skipTest("dataset_stats.json not generated yet")
        stats = json.loads(stats_path.read_text(encoding="utf-8"))
        self.assertEqual(stats["total_rows_all_files"], len(self.all_rows))
        self.assertEqual(stats["seed_feedback_overlap_exact"], 0)
        self.assertEqual(stats["seed_feedback_overlap_normalized"], 0)
        self.assertEqual(stats["scenario_key_overlap_between_splits"], 0)
        self.assertEqual(stats["unique_feedback"], len(self.all_rows))


if __name__ == "__main__":
    unittest.main()
