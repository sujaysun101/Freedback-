"""Tests for the schema, agent, and HTTP service layers.

Run from the project root:

    PYTHONPATH=src python3 -m unittest tests.test_schema_agent_service -v

The ``generate_fn`` callables in this file are TEST DOUBLES ONLY. They
exist to exercise retry, validation, and HTTP behaviour without model
weights, they live nowhere in ``src/``, and nothing here is a fallback
the service can reach: the failure tests assert that when generation
never validates, the caller gets an error, never invented tasks.
"""

import http.client
import json
import threading
import unittest
from contextlib import contextmanager

from freedback_llm.agent import ModelOutputError, run_translation
from freedback_llm.schema import (
    ValidationError,
    extract_json_object,
    validate_translate_output,
    validate_translate_request,
)
from freedback_llm.service import create_server

FEEDBACK = "the checkout page feels slow and confusing, please fix it somehow"


def valid_output(**overrides):
    output = {
        "summary": "Checkout feels slow and confusing.",
        "intent": "Improve checkout performance and clarity.",
        "confidence": 0.82,
        "tasks": [
            {
                "title": "Profile checkout page load",
                "description": "Measure where checkout time goes and fix the slowest step.",
                "type": "performance",
                "priority": "high",
                "acceptance_criteria": ["Checkout loads in under two seconds"],
                "clarifying_questions": [],
            }
        ],
        "missing_information": [],
        "suggested_client_reply": "Thanks, we are looking into checkout speed now.",
    }
    output.update(overrides)
    return output


def valid_output_text(**overrides):
    return json.dumps(valid_output(**overrides))


class RequestSchemaTests(unittest.TestCase):
    def test_minimal_request_gets_documented_defaults(self):
        self.assertEqual(
            validate_translate_request({"feedback": FEEDBACK}),
            {"feedback": FEEDBACK, "project_context": "", "source": ""},
        )

    def test_full_request_is_returned_as_supplied(self):
        data = {"feedback": FEEDBACK, "project_context": "Shop rebuild", "source": "email"}
        self.assertEqual(validate_translate_request(data), data)

    def test_feedback_is_required_and_non_empty(self):
        for data in ({}, {"feedback": ""}, {"feedback": "   \n\t "}):
            with self.subTest(data=data):
                with self.assertRaises(ValidationError):
                    validate_translate_request(data)

    def test_wrong_types_are_rejected(self):
        for data in (
            {"feedback": 42},
            {"feedback": None},
            {"feedback": [FEEDBACK]},
            {"feedback": FEEDBACK, "project_context": 7},
            {"feedback": FEEDBACK, "source": {"channel": "email"}},
        ):
            with self.subTest(data=data):
                with self.assertRaises(ValidationError):
                    validate_translate_request(data)

    def test_unknown_keys_are_rejected_and_named(self):
        with self.assertRaises(ValidationError) as caught:
            validate_translate_request({"feedback": FEEDBACK, "temperature": 0.7})
        self.assertTrue(any("temperature" in e for e in caught.exception.errors))

    def test_non_object_is_rejected(self):
        for data in (FEEDBACK, [FEEDBACK], None, 3):
            with self.subTest(data=data):
                with self.assertRaises(ValidationError):
                    validate_translate_request(data)

    def test_errors_collect_every_problem_without_values(self):
        with self.assertRaises(ValidationError) as caught:
            validate_translate_request({"feedback": 42, "source": 9, "extra": "x"})
        self.assertGreaterEqual(len(caught.exception.errors), 3)
        self.assertIsInstance(caught.exception, ValueError)


class OutputSchemaTests(unittest.TestCase):
    def test_valid_output_passes_exactly(self):
        self.assertEqual(validate_translate_output(valid_output()), valid_output())

    def test_integer_confidence_is_returned_as_float(self):
        result = validate_translate_output(valid_output(confidence=1))
        self.assertEqual(result["confidence"], 1.0)
        self.assertIsInstance(result["confidence"], float)

    def test_confidence_bounds_and_bool(self):
        for bad in (True, False, -0.1, 1.1, "0.8", None, float("nan"), float("inf")):
            with self.subTest(confidence=bad):
                with self.assertRaises(ValidationError):
                    validate_translate_output(valid_output(confidence=bad))
        for good in (0, 0.0, 0.5, 1):
            validate_translate_output(valid_output(confidence=good))

    def test_at_least_one_task_is_required(self):
        with self.assertRaises(ValidationError):
            validate_translate_output(valid_output(tasks=[]))
        with self.assertRaises(ValidationError):
            validate_translate_output(valid_output(tasks="fix checkout"))

    def test_missing_and_unknown_keys_at_both_levels(self):
        output = valid_output()
        del output["intent"]
        with self.assertRaises(ValidationError):
            validate_translate_output(output)

        with self.assertRaises(ValidationError):
            validate_translate_output(valid_output(notes="extra"))

        output = valid_output()
        del output["tasks"][0]["priority"]
        with self.assertRaises(ValidationError):
            validate_translate_output(output)

        output = valid_output()
        output["tasks"][0]["estimate_hours"] = 4
        with self.assertRaises(ValidationError):
            validate_translate_output(output)

    def test_priority_must_be_in_the_enum(self):
        for priority in ("low", "medium", "high", "urgent"):
            output = valid_output()
            output["tasks"][0]["priority"] = priority
            validate_translate_output(output)
        for priority in ("critical", "HIGH", 1, None):
            output = valid_output()
            output["tasks"][0]["priority"] = priority
            with self.subTest(priority=priority):
                with self.assertRaises(ValidationError):
                    validate_translate_output(output)

    def test_key_strings_must_be_non_empty_strings(self):
        for key in ("summary", "intent", "suggested_client_reply"):
            for bad in ("", "  ", 5, None):
                with self.subTest(key=key, bad=bad):
                    with self.assertRaises(ValidationError):
                        validate_translate_output(valid_output(**{key: bad}))
        for key in ("title", "description", "type"):
            output = valid_output()
            output["tasks"][0][key] = ""
            with self.subTest(key=key):
                with self.assertRaises(ValidationError):
                    validate_translate_output(output)

    def test_string_lists_are_checked_item_by_item(self):
        with self.assertRaises(ValidationError):
            validate_translate_output(valid_output(missing_information="which page"))
        with self.assertRaises(ValidationError):
            validate_translate_output(valid_output(missing_information=["ok", ""]))
        output = valid_output()
        output["tasks"][0]["acceptance_criteria"] = [123]
        with self.assertRaises(ValidationError):
            validate_translate_output(output)
        # Empty lists are allowed where the contract allows them.
        output = valid_output(missing_information=[])
        output["tasks"][0]["acceptance_criteria"] = []
        output["tasks"][0]["clarifying_questions"] = []
        validate_translate_output(output)


class ExtractionTests(unittest.TestCase):
    def test_plain_fenced_and_prose_wrapped_objects(self):
        self.assertEqual(extract_json_object('{"a": 1}'), {"a": 1})
        self.assertEqual(
            extract_json_object('```json\n{"a": 1}\n```'), {"a": 1}
        )
        self.assertEqual(
            extract_json_object('Here is the result:\n{"a": 1}\nHope that helps.'),
            {"a": 1},
        )

    def test_nesting_braces_in_strings_and_escapes(self):
        text = r'prefix {"a": {"b": [1, {"c": 2}]}, "s": "} not the end \" {"} suffix'
        self.assertEqual(
            extract_json_object(text),
            {"a": {"b": [1, {"c": 2}]}, "s": '} not the end " {'},
        )

    def test_first_valid_object_wins(self):
        self.assertEqual(extract_json_object('{"a": 1} {"b": 2}'), {"a": 1})
        # A balanced block that is not JSON does not stop the scan.
        self.assertEqual(extract_json_object('{not json} then {"b": 2}'), {"b": 2})

    def test_extraction_never_invents_or_fills_fields(self):
        extracted = extract_json_object('{"summary": "only this"}')
        self.assertEqual(extracted, {"summary": "only this"})
        with self.assertRaises(ValidationError):
            validate_translate_output(extracted)

    def test_no_repair_beyond_syntax_location(self):
        for text in (
            '{"a": 1,}',          # trailing comma is not fixed
            "{'a': 1}",           # single quotes are not fixed
            '{"a": 1',            # truncated object is not completed
            '["a", 1]',           # a JSON array is not an object
            "no json here",
            "",
            "   ",
        ):
            with self.subTest(text=text):
                with self.assertRaises(ValidationError):
                    extract_json_object(text)
        with self.assertRaises(ValidationError):
            extract_json_object(None)
        with self.assertRaises(ValidationError):
            extract_json_object(42)


class AgentTests(unittest.TestCase):
    def test_retry_then_success_with_full_trace(self):
        calls = []
        replies = ["I cannot do that.", '{"summary": "incomplete"}', valid_output_text()]

        def test_double(request, attempt):  # test double only
            calls.append((dict(request), attempt))
            return replies[attempt - 1]

        sinks = []
        output, trace = run_translation(
            {"feedback": FEEDBACK}, test_double, trace_sink=sinks.append
        )

        self.assertEqual(output, valid_output())
        self.assertEqual([attempt for _, attempt in calls], [1, 2, 3])
        # The model saw the validated request, defaults included.
        self.assertEqual(
            calls[0][0], {"feedback": FEEDBACK, "project_context": "", "source": ""}
        )
        self.assertTrue(trace["success"])
        self.assertEqual(trace["attempt_count"], 3)
        self.assertEqual(trace["max_attempts"], 3)
        self.assertFalse(trace["clarification_needed"])
        self.assertEqual(len(trace["request_sha256"]), 64)
        self.assertNotIn(FEEDBACK, json.dumps(trace))
        for record, reply in zip(trace["attempts"], replies):
            self.assertEqual(record["output_chars"], len(reply))
            self.assertIsInstance(record["duration_ms"], float)
        self.assertTrue(trace["attempts"][0]["errors"])
        self.assertTrue(trace["attempts"][1]["errors"])
        self.assertEqual(trace["attempts"][2]["errors"], [])
        self.assertTrue(trace["attempts"][2]["success"])
        self.assertEqual(sinks, [trace])

    def test_final_failure_raises_with_trace_and_no_fallback(self):
        def test_double(request, attempt):  # test double only
            return "the page is bad, fix it"

        sinks = []
        with self.assertRaises(ModelOutputError) as caught:
            run_translation(
                {"feedback": FEEDBACK},
                test_double,
                max_attempts=2,
                trace_sink=sinks.append,
            )
        trace = caught.exception.trace
        self.assertFalse(trace["success"])
        self.assertEqual(trace["attempt_count"], 2)
        self.assertEqual(caught.exception.traces, trace["attempts"])
        self.assertEqual(sinks, [trace])
        # Nothing fabricated anywhere in the failure.
        rendered = json.dumps(trace)
        self.assertNotIn("tasks", rendered)
        self.assertNotIn(FEEDBACK, rendered)

    def test_clarification_flag_from_each_signal(self):
        cases = {
            "none": (valid_output(), False),
            "missing information": (
                valid_output(missing_information=["Which checkout step is slow?"]),
                True,
            ),
            "low confidence": (valid_output(confidence=0.4), True),
        }
        with_questions = valid_output()
        with_questions["tasks"][0]["clarifying_questions"] = ["Slow on mobile or desktop?"]
        cases["clarifying questions"] = (with_questions, True)

        for name, (model_output, expected) in cases.items():
            with self.subTest(case=name):
                def test_double(request, attempt, text=json.dumps(model_output)):
                    return text  # test double only

                _, trace = run_translation({"feedback": FEEDBACK}, test_double)
                self.assertIs(trace["clarification_needed"], expected)

    def test_bad_request_never_calls_the_model(self):
        calls = []

        def test_double(request, attempt):  # test double only
            calls.append(attempt)
            return valid_output_text()

        with self.assertRaises(ValidationError):
            run_translation({"feedback": ""}, test_double)
        self.assertEqual(calls, [])

    def test_generation_exception_is_retried_without_leaking_its_message(self):
        def test_double(request, attempt):  # test double only
            if attempt == 1:
                raise RuntimeError(f"boom while reading: {FEEDBACK}")
            return valid_output_text()

        output, trace = run_translation({"feedback": FEEDBACK}, test_double)
        self.assertEqual(output, valid_output())
        self.assertEqual(trace["attempts"][0]["errors"], ["generation raised RuntimeError"])
        self.assertIsNone(trace["attempts"][0]["output_chars"])
        self.assertNotIn(FEEDBACK, json.dumps(trace))

    def test_model_cannot_mutate_the_request_for_later_attempts(self):
        seen = []

        def test_double(request, attempt):  # test double only
            seen.append(request["feedback"])
            request["feedback"] = "mutated"
            return "garbage" if attempt == 1 else valid_output_text()

        run_translation({"feedback": FEEDBACK}, test_double)
        self.assertEqual(seen, [FEEDBACK, FEEDBACK])

    def test_max_attempts_must_be_a_positive_integer(self):
        for bad in (0, -1, 2.5, True, "3"):
            with self.subTest(max_attempts=bad):
                with self.assertRaises(ValueError):
                    run_translation(
                        {"feedback": FEEDBACK},
                        lambda request, attempt: valid_output_text(),
                        max_attempts=bad,
                    )


@contextmanager
def running_server(generate_fn, health_fn=None, **kwargs):
    server = create_server("127.0.0.1", 0, generate_fn, health_fn, **kwargs)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def request(port, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        raw = response.read()
        return response.status, dict(response.getheaders()), raw
    finally:
        connection.close()


class ServiceTests(unittest.TestCase):
    def test_health_returns_health_fn_dict(self):
        with running_server(
            lambda request_, attempt: valid_output_text(),  # test double only
            health_fn=lambda: {"status": "ok", "weights_loaded": True},
        ) as port:
            status, headers, raw = request(port, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers["Content-Type"])
        self.assertEqual(json.loads(raw), {"status": "ok", "weights_loaded": True})

    def test_successful_translate_returns_only_the_contract(self):
        def test_double(request_, attempt):  # test double only
            return "```json\n" + valid_output_text() + "\n```"

        with running_server(test_double) as port:
            status, headers, raw = request(
                port,
                "POST",
                "/v1/translate",
                body=json.dumps({"feedback": FEEDBACK, "source": "email"}),
                headers={"Content-Type": "application/json"},
            )
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers["Content-Type"])
        self.assertEqual(json.loads(raw), valid_output())

    def test_bad_json_and_bad_schema_are_400(self):
        with running_server(
            lambda request_, attempt: valid_output_text()  # test double only
        ) as port:
            status, _, raw = request(port, "POST", "/v1/translate", body="{not json")
            self.assertEqual(status, 400)
            self.assertEqual(json.loads(raw)["error"]["code"], "invalid_json")

            status, _, raw = request(
                port,
                "POST",
                "/v1/translate",
                body=json.dumps({"feedback": FEEDBACK, "temperature": 0.7}),
            )
            self.assertEqual(status, 400)
            payload = json.loads(raw)
            self.assertEqual(payload["error"]["code"], "invalid_request")
            self.assertTrue(any("temperature" in d for d in payload["error"]["details"]))

            status, _, _ = request(
                port, "POST", "/v1/translate", body=json.dumps({"source": "email"})
            )
            self.assertEqual(status, 400)

            status, _, _ = request(port, "POST", "/v1/translate", body=json.dumps([1, 2]))
            self.assertEqual(status, 400)

    def test_invalid_model_output_is_502_with_trace_summary_and_no_fallback(self):
        calls = []

        def test_double(request_, attempt):  # test double only
            calls.append(attempt)
            return "sure, I will fix the checkout page"

        with running_server(test_double, max_attempts=3) as port:
            status, headers, raw = request(
                port,
                "POST",
                "/v1/translate",
                body=json.dumps({"feedback": FEEDBACK}),
            )
        self.assertEqual(status, 502)
        self.assertIn("application/json", headers["Content-Type"])
        self.assertEqual(calls, [1, 2, 3])
        payload = json.loads(raw)
        self.assertEqual(payload["error"]["code"], "model_output_invalid")
        self.assertNotIn("tasks", payload)
        summary = payload["trace_summary"]
        self.assertFalse(summary["success"])
        self.assertEqual(summary["attempt_count"], 3)
        self.assertEqual(len(summary["request_sha256"]), 64)
        self.assertEqual(len(summary["attempts"]), 3)
        self.assertTrue(all(a["errors"] for a in summary["attempts"]))
        # Neither the raw feedback nor the model's raw text is echoed.
        self.assertNotIn(FEEDBACK, raw.decode("utf-8"))
        self.assertNotIn("sure, I will fix", raw.decode("utf-8"))

    def test_oversized_body_is_rejected_before_the_model(self):
        calls = []

        def test_double(request_, attempt):  # test double only
            calls.append(attempt)
            return valid_output_text()

        with running_server(test_double, max_body_bytes=32) as port:
            status, _, raw = request(
                port,
                "POST",
                "/v1/translate",
                body=json.dumps({"feedback": FEEDBACK}),
            )
        self.assertEqual(status, 413)
        self.assertEqual(json.loads(raw)["error"]["code"], "payload_too_large")
        self.assertEqual(calls, [])

    def test_unknown_route_404_and_wrong_method_405(self):
        with running_server(
            lambda request_, attempt: valid_output_text()  # test double only
        ) as port:
            status, _, raw = request(port, "GET", "/nope")
            self.assertEqual(status, 404)
            self.assertEqual(json.loads(raw)["error"]["code"], "not_found")

            status, headers, raw = request(port, "GET", "/v1/translate")
            self.assertEqual(status, 405)
            self.assertEqual(headers["Allow"], "POST")

            status, headers, _ = request(port, "POST", "/health", body="{}")
            self.assertEqual(status, 405)
            self.assertEqual(headers["Allow"], "GET")


if __name__ == "__main__":
    unittest.main()
