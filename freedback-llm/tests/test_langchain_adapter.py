"""Tests for the LangChain adapter and LangSmith hooks (tranche 4).

Run inside the port venv (system python has no langchain):
    PYTHONPATH=src:integrations .venv-torch/bin/python -m unittest \
        tests.test_langchain_adapter

The adapter is tested against a local stub server implementing the
Freedback service contract. The stub is a test double in the same
sense as the model doubles in the existing suite: it exists only in
tests, never in a serving path.

The tracing tests prove the default-off guarantee: with the flags off
or no key present, the hooks return inert values, no LangSmith client
is constructed (construction is rigged to raise), and the adapter's
behavior is unchanged.
"""

from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

try:
    import langchain_core  # noqa: F401
    HAS_LANGCHAIN = True
except ImportError:
    HAS_LANGCHAIN = False

GOOD_OUTPUT = {
    "summary": "The export button does nothing.",
    "intent": "bug_report",
    "confidence": 0.9,
    "tasks": [{
        "title": "Fix the export button",
        "description": "The export button on the reports page does not respond to clicks.",
        "type": "frontend",
        "priority": "high",
        "acceptance_criteria": ["Clicking export starts a download"],
        "clarifying_questions": [],
    }],
    "missing_information": [],
    "suggested_client_reply": "Thanks, we are on it.",
}


class _StubHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence
        return

    def _send(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self._send(200, {"status": "ok", "backend": "stub"})
        else:
            self._send(404, {"error": {"code": "not_found", "message": "no"}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        data = json.loads(self.rfile.read(length) or b"{}")
        if self.path != "/v1/translate":
            self._send(404, {"error": {"code": "not_found", "message": "no"}})
            return
        if data.get("feedback") == "MAKE_IT_FAIL":
            self._send(502, {"error": {
                "code": "model_output_invalid",
                "message": "the model did not produce output that meets the contract",
            }})
            return
        self.server.last_request = data
        self._send(200, GOOD_OUTPUT)


@unittest.skipUnless(HAS_LANGCHAIN, "langchain not installed in this interpreter")
class TestAdapter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
        cls.server.last_request = None
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_health(self):
        from integrations.langchain.freedback_langchain import check_service_health

        self.assertEqual(check_service_health(self.base_url)["status"], "ok")

    def test_chat_model_invoke(self):
        from langchain_core.messages import HumanMessage, SystemMessage

        from integrations.langchain.freedback_langchain import FreedbackChatModel

        model = FreedbackChatModel(base_url=self.base_url)
        result = model.invoke([
            SystemMessage(content="Reports page of a SaaS app."),
            HumanMessage(content="The export button does nothing."),
        ])
        output = json.loads(result.content)
        self.assertEqual(output, GOOD_OUTPUT)
        self.assertEqual(result.response_metadata["freedback_output"], GOOD_OUTPUT)
        sent = self.server.last_request
        self.assertEqual(sent["feedback"], "The export button does nothing.")
        self.assertEqual(sent["project_context"], "Reports page of a SaaS app.")
        self.assertEqual(sent["source"], "langchain")

    def test_chain_parses_contract(self):
        from integrations.langchain.freedback_langchain import build_translate_chain

        chain = build_translate_chain(self.base_url)
        output = chain.invoke({"feedback": "The export button does nothing."})
        self.assertEqual(output["intent"], "bug_report")
        self.assertEqual(len(output["tasks"]), 1)

    def test_service_502_raises_not_fallback(self):
        from langchain_core.messages import HumanMessage

        from integrations.langchain.freedback_langchain import (
            FreedbackChatModel,
            FreedbackServiceError,
        )

        model = FreedbackChatModel(base_url=self.base_url)
        with self.assertRaises(FreedbackServiceError) as caught:
            model.invoke([HumanMessage(content="MAKE_IT_FAIL")])
        self.assertEqual(caught.exception.status, 502)
        self.assertEqual(caught.exception.code, "model_output_invalid")


@unittest.skipUnless(HAS_LANGCHAIN, "langchain not installed in this interpreter")
class TestTracingOffByDefault(unittest.TestCase):
    def test_env_matrix(self):
        from integrations.langchain.tracing import tracing_is_enabled

        self.assertFalse(tracing_is_enabled({}))
        self.assertFalse(tracing_is_enabled({"LANGSMITH_TRACING": "true"}))
        self.assertFalse(tracing_is_enabled({"LANGCHAIN_TRACING_V2": "true"}))
        self.assertFalse(tracing_is_enabled({"LANGSMITH_API_KEY": "present"}))
        self.assertFalse(tracing_is_enabled(
            {"LANGSMITH_TRACING": "false", "LANGSMITH_API_KEY": "present"}))
        self.assertTrue(tracing_is_enabled(
            {"LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": "present"}))
        self.assertTrue(tracing_is_enabled(
            {"LANGCHAIN_TRACING_V2": "true", "LANGCHAIN_API_KEY": "present"}))

    def test_no_client_sink_or_wrap_when_disabled(self):
        import langsmith

        from integrations.langchain import tracing

        class Boom:
            def __init__(self, *a, **k):
                raise AssertionError("LangSmith client constructed while disabled")

        original = langsmith.Client
        langsmith.Client = Boom
        try:
            self.assertIsNone(tracing.get_client({}))
            self.assertIsNone(tracing.make_trace_sink({}))
            self.assertIsNone(tracing.run_langsmith_eval(
                [], lambda r: {}, dataset_name="x", env={}))

            def fn(x):
                return x + 1

            self.assertIs(tracing.maybe_traceable(fn, env={}), fn)
            self.assertEqual(fn(1), 2)
        finally:
            langsmith.Client = original

    def test_real_environ_is_off_in_this_environment(self):
        # This suite runs with no LangSmith key configured; the hooks
        # must agree with that reality rather than assuming it.
        import os

        from integrations.langchain.tracing import tracing_is_enabled

        if not any(os.environ.get(k) for k in
                   ("LANGSMITH_API_KEY", "LANGCHAIN_API_KEY")):
            self.assertFalse(tracing_is_enabled())

    def test_settings_carry_sujays_exact_values(self):
        # Dec 20, 2026: endpoint, agent id, and environment are his
        # configured values; the key is never part of the settings.
        from integrations.langchain.tracing import langsmith_settings

        settings = langsmith_settings({})
        self.assertEqual(settings["endpoint"], "https://aws.api.smith.langchain.com")
        self.assertEqual(settings["agent_id"], "freedback")
        self.assertEqual(settings["agent_environment"], "local")
        self.assertNotIn("api_key", settings)

    def test_enabled_client_uses_configured_endpoint(self):
        import langsmith

        from integrations.langchain import tracing

        captured = {}

        class Recorder:
            def __init__(self, **kwargs):
                captured.update(kwargs)

        original = langsmith.Client
        langsmith.Client = Recorder
        try:
            env = {"LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": "present"}
            client = tracing.get_client(env)
            self.assertIsInstance(client, Recorder)
            self.assertEqual(captured.get("api_url"),
                             "https://aws.api.smith.langchain.com")
            sink = tracing.make_trace_sink(env)
            self.assertIsNotNone(sink)
        finally:
            langsmith.Client = original

    def test_load_project_env_fills_gaps_only(self):
        import tempfile

        from integrations.langchain.tracing import load_project_env

        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "LANGSMITH_AGENT_ID=freedback\n# a comment\n"
                "LANGSMITH_TRACING=true\nBAD LINE\n",
                encoding="utf-8",
            )
            target = {"LANGSMITH_TRACING": "false"}
            applied = load_project_env(env_file, env=target)
            self.assertEqual(applied, {"LANGSMITH_AGENT_ID": "freedback"})
            self.assertEqual(target["LANGSMITH_TRACING"], "false")
        self.assertEqual(load_project_env(Path(tmp) / "missing.env", env={}), {})


if __name__ == "__main__":
    unittest.main()
