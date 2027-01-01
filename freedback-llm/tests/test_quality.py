import json
import tempfile
import unittest
from pathlib import Path

from freedback_llm.data import load_dataset
from freedback_llm.quality import band, score_output, score_raw
from freedback_llm.schema import validate_translate_output

GOLD = validate_translate_output({
    "summary": "Checkout totals are wrong.",
    "intent": "bug_report",
    "confidence": 0.9,
    "tasks": [{
        "title": "Fix checkout totals",
        "description": "Trace the checkout total calculation, fix the rounding mismatch, and add a regression test for the reported case.",
        "type": "bug_fix", "priority": "high",
        "acceptance_criteria": ["Totals match the line items", "A regression test covers the bad case"],
        "clarifying_questions": [],
    }],
    "missing_information": [],
    "suggested_client_reply": "We will fix the totals.",
})


class QualityRubricTests(unittest.TestCase):
    def test_identical_output_scores_full_marks(self):
        scores = score_output("Checkout totals are wrong on the invoice page.", GOLD, GOLD)
        self.assertEqual(scores["total"], 10)
        self.assertEqual(band(scores["total"]), "good")

    def test_invalid_raw_scores_zero(self):
        scores = score_raw("anything", GOLD, "not json at all")
        self.assertEqual(scores["total"], 0)
        self.assertFalse(scores["valid"])

    def test_wrong_intent_and_generic_text_scores_low(self):
        generic = validate_translate_output({
            "summary": "Something should be improved.",
            "intent": "design_change", "confidence": 0.5,
            "tasks": [{"title": "Improve the page", "description": "Make it better.",
                       "type": "ui_change", "priority": "low",
                       "acceptance_criteria": [], "clarifying_questions": []}],
            "missing_information": [], "suggested_client_reply": "We will look into it.",
        })
        scores = score_output("Checkout totals are wrong on the invoice page.", GOLD, generic)
        self.assertEqual(scores["intent_fit"], 0)
        self.assertLess(scores["total"], 5)
        self.assertEqual(band(scores["total"]), "poor")

    def test_missing_clarification_is_penalized(self):
        gold = json.loads(json.dumps(GOLD))
        gold["missing_information"] = ["Example wrong total"]
        gold["tasks"][0]["clarifying_questions"] = ["Can you share one wrong invoice?"]
        silent = score_output("Checkout totals are wrong.", gold, GOLD)
        self.assertEqual(silent["clarification_handling"], 0)
        asking = json.loads(json.dumps(GOLD))
        asking["missing_information"] = ["Example wrong total"]
        asking["tasks"][0]["clarifying_questions"] = ["Can you share one wrong invoice?"]
        self.assertEqual(score_output("Checkout totals are wrong.", gold, asking)["clarification_handling"], 2)

    def test_dev_split_is_loadable(self):
        row = {"id": "dev-1", "split": "dev",
               "input": {"feedback": "The page is slow.", "project_context": "", "source": "email"},
               "output": GOLD}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rows.jsonl"
            path.write_text(json.dumps(row) + "\n", encoding="utf-8")
            rows = load_dataset(path)
        self.assertEqual(rows[0]["split"], "dev")


if __name__ == "__main__":
    unittest.main()
