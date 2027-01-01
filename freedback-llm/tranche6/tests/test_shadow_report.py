"""Tests for the tranche 6 shadow comparison report tool.

Run:
    PYTHONPATH=src:tranche6 python3 -m unittest discover -s tranche6/tests

Covered: the report reproduces the real Dec 20, 2026 shadow smoke
record faithfully (served by the current path, schema valid, and the
placeholder quality score 0.497 with the low_quality label, the
standing proof that validity is not quality), and a fabricated log
with a plausible output and a timeout failure reports both records
with the right failure kind and summary counts.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tranche6"))

from shadow_report.shadow_report import build_report  # noqa: E402

PACK_SERVICES = (
    ROOT.parent / "freedback-integration" / "shadow-pack" / "backend" / "services"
)
SMOKE_LOG = ROOT.parent / "freedback-integration" / "shadow-smoke.jsonl"


def _evaluator():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "shadow_langsmith", PACK_SERVICES / "shadow_langsmith.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.evaluate_output_quality


@unittest.skipUnless(SMOKE_LOG.exists(), "shadow smoke log not present")
class TestShadowReportOnRealSmoke(unittest.TestCase):
    def test_smoke_record_reported_faithfully(self):
        records = [
            json.loads(line)
            for line in SMOKE_LOG.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(len(records), 1)
        report = build_report(records, str(SMOKE_LOG), _evaluator())
        self.assertIn("Records: 1", report)
        self.assertIn("Schema valid: 1 of 1", report)
        self.assertIn("Served by: current_path", report)
        self.assertIn("Model status: ok", report)
        self.assertIn("0.497 (low_quality)", report)
        self.assertIn("Mean model latency: 96,292.2 ms", report)


class TestShadowReportFabricated(unittest.TestCase):
    def test_plausible_and_failure_records(self):
        plausible = {
            "timestamp": "2026-12-21T00:00:00+00:00",
            "mode": "shadow",
            "served_by": "current_path",
            "input_sha256": "a" * 64,
            "input_preview": "The export button fails for large projects.",
            "input_chars": 44,
            "source": "test",
            "model_status": "ok",
            "schema_valid": True,
            "model_output": {
                "summary": "Fix the export button failure for large projects.",
                "intent": "bug_report",
                "confidence": 0.8,
                "tasks": [{
                    "title": "Fix export failure",
                    "description": "Investigate why the export button fails for "
                                   "large projects and fix the error so users "
                                   "can export their work.",
                    "type": "frontend",
                    "priority": "high",
                    "acceptance_criteria": ["Export works for large projects"],
                    "clarifying_questions": [],
                }],
                "missing_information": [],
                "suggested_client_reply": "Thanks for flagging that. We will "
                                          "investigate and fix it.",
            },
            "error": None,
            "latency_ms": 5000.0,
        }
        timeout = {
            "timestamp": "2026-12-21T00:01:00+00:00",
            "mode": "shadow",
            "served_by": "current_path",
            "input_sha256": "b" * 64,
            "input_preview": "The page is slow.",
            "input_chars": 17,
            "source": "test",
            "model_status": "timeout",
            "schema_valid": False,
            "model_output": None,
            "error": "model call timed out",
            "latency_ms": 30000.0,
        }
        report = build_report([plausible, timeout], "fabricated.jsonl", _evaluator())
        self.assertIn("Records: 2", report)
        self.assertIn("Schema valid: 1 of 2", report)
        self.assertIn("Failure kinds: timeout 1", report)
        self.assertIn("Failure kind: timeout", report)
        self.assertIn("model call timed out", report)
        self.assertIn("Placeholder quality: n/a (no model output)", report)


if __name__ == "__main__":
    unittest.main()
