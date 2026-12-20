"""Tests for Freedback model shadow mode.

Shadow mode is observational: the current translation path always serves
the answer, and the Freedback model service's output is only logged.
These tests use fake model clients; no model service is contacted.
"""

import asyncio
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.freedback_model_client import (  # noqa: E402
    ModelBadOutput,
    ModelTimeout,
    ModelUnavailable,
    validate_output,
)
from services import shadow_translate  # noqa: E402

GOOD = {
    "summary": "Logo feels small",
    "intent": "Increase prominence",
    "confidence": 0.8,
    "tasks": [
        {
            "title": "Enlarge logo",
            "description": "Increase hero logo size",
            "type": "design",
            "priority": "medium",
            "acceptance_criteria": ["Logo is visibly larger"],
            "clarifying_questions": [],
        }
    ],
    "missing_information": [],
    "suggested_client_reply": "We will make the logo more prominent.",
}

LONG_FEEDBACK = "The dashboard export is broken again. " + ("It fails every Monday. " * 20)


class GoodClient:
    def translate(self, feedback, project_context="", source=""):
        return validate_output(GOOD)


class BadOutputClient:
    def translate(self, feedback, project_context="", source=""):
        raise ModelBadOutput("model output keys do not match the contract")


class DownClient:
    def translate(self, feedback, project_context="", source=""):
        raise ModelUnavailable("model service returned HTTP 502")


class SlowClient:
    def translate(self, feedback, project_context="", source=""):
        raise ModelTimeout("model service timed out")


class BoomClient:
    def translate(self, feedback, project_context="", source=""):
        raise RuntimeError("unexpected boom")


class RunShadowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "shadow.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def read_records(self):
        return [json.loads(line) for line in self.log.read_text().splitlines() if line.strip()]

    def test_valid_model_output_is_logged_as_schema_valid(self):
        record = shadow_translate.run_shadow(
            "make the logo bigger", client=GoodClient(), log_path=self.log
        )
        self.assertTrue(record["schema_valid"])
        self.assertEqual(record["model_status"], "ok")
        self.assertEqual(record["model_output"], GOOD)
        self.assertEqual(record["served_by"], "current_path")
        records = self.read_records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0], record)

    def test_input_is_hashed_and_truncated_not_stored_in_full(self):
        shadow_translate.run_shadow(LONG_FEEDBACK, client=GoodClient(), log_path=self.log)
        line = self.log.read_text()
        self.assertNotIn(LONG_FEEDBACK, line)
        record = self.read_records()[0]
        self.assertEqual(
            record["input_sha256"], hashlib.sha256(LONG_FEEDBACK.encode()).hexdigest()
        )
        self.assertEqual(record["input_preview"], LONG_FEEDBACK[:120])
        self.assertEqual(record["input_chars"], len(LONG_FEEDBACK))

    def test_bad_output_is_logged_not_raised(self):
        record = shadow_translate.run_shadow("pop", client=BadOutputClient(), log_path=self.log)
        self.assertFalse(record["schema_valid"])
        self.assertEqual(record["model_status"], "bad_output")
        self.assertIsNone(record["model_output"])

    def test_model_down_is_logged_not_raised(self):
        record = shadow_translate.run_shadow("pop", client=DownClient(), log_path=self.log)
        self.assertFalse(record["schema_valid"])
        self.assertEqual(record["model_status"], "unavailable")

    def test_model_timeout_is_logged_not_raised(self):
        record = shadow_translate.run_shadow("pop", client=SlowClient(), log_path=self.log)
        self.assertFalse(record["schema_valid"])
        self.assertEqual(record["model_status"], "timeout")

    def test_unexpected_model_error_is_logged_not_raised(self):
        record = shadow_translate.run_shadow("pop", client=BoomClient(), log_path=self.log)
        self.assertFalse(record["schema_valid"])
        self.assertEqual(record["model_status"], "error")
        self.assertIn("RuntimeError", record["error"])

    def test_each_call_appends_one_record(self):
        shadow_translate.run_shadow("one", client=GoodClient(), log_path=self.log)
        shadow_translate.run_shadow("two", client=DownClient(), log_path=self.log)
        self.assertEqual(len(self.read_records()), 2)


class ScheduleShadowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "shadow.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def test_disabled_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FREEDBACK_SHADOW_ENABLED", None)
            self.assertIsNone(
                shadow_translate.schedule_shadow(
                    "pop", client_factory=GoodClient, log_path=self.log
                )
            )
        self.assertFalse(self.log.exists())

    def test_enabled_runs_in_background_and_logs(self):
        with mock.patch.dict(os.environ, {"FREEDBACK_SHADOW_ENABLED": "1"}):
            thread = shadow_translate.schedule_shadow(
                "pop", client_factory=GoodClient, log_path=self.log
            )
        self.assertIsNotNone(thread)
        thread.join(timeout=10)
        records = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(len(records), 1)
        self.assertTrue(records[0]["schema_valid"])


class ServedAnswerGuaranteeTests(unittest.TestCase):
    """The wrapper in the live translation path must always serve the
    current path's answer, even if shadow mode itself explodes."""

    def _load_translate_service(self):
        try:
            from services import translate_service
        except Exception as exc:  # e.g. openai not installed in this env
            self.skipTest(f"translate_service not importable here: {exc}")
        return translate_service

    def test_current_answer_served_when_shadow_raises(self):
        ts = self._load_translate_service()

        async def fake_current(text):
            return ["Current path task"]

        def exploding_shadow(*args, **kwargs):
            raise RuntimeError("shadow exploded")

        with mock.patch.object(ts, "_translate_feedback_current", fake_current), mock.patch.object(
            ts, "schedule_shadow", exploding_shadow
        ):
            result = asyncio.run(ts.translate_feedback("make it pop"))
        self.assertEqual(result, ["Current path task"])

    def test_current_answer_unchanged_and_shadow_scheduled(self):
        ts = self._load_translate_service()
        calls = []

        async def fake_current(text):
            return ["Current path task"]

        def recording_shadow(*args, **kwargs):
            calls.append((args, kwargs))
            return None

        with mock.patch.object(ts, "_translate_feedback_current", fake_current), mock.patch.object(
            ts, "schedule_shadow", recording_shadow
        ):
            result = asyncio.run(ts.translate_feedback("make it pop"))
        self.assertEqual(result, ["Current path task"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0][0], "make it pop")


if __name__ == "__main__":
    unittest.main()
