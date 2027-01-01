"""Translation agent: run the injected model until its output validates.

The model is injected as a callable::

    generate_fn(request: dict, attempt: int) -> str

where ``request`` is the validated request dict (see
:func:`freedback_llm.schema.validate_translate_request`), ``attempt`` is
1-based, and the return value is the model's raw text.

There is no rule-based or template fallback, ever. If the model never
produces output that meets the contract, this module raises
:class:`ModelOutputError` with the trace instead of fabricating tasks.
The only repair applied to raw text is the syntactic JSON extraction in
:func:`freedback_llm.schema.extract_json_object`.

Traces never contain raw feedback or raw model text: the request is
identified by its SHA-256 hash, and each attempt records only timing,
the output character count, and field-level error strings.
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Callable

from .schema import (
    ValidationError,
    extract_json_object,
    validate_translate_output,
    validate_translate_request,
)

__all__ = [
    "ModelOutputError",
    "run_translation",
    "CLARIFICATION_CONFIDENCE_THRESHOLD",
]

GenerateFn = Callable[[dict, int], str]
TraceSink = Callable[[dict], None]

# Below this confidence, a translation is flagged as needing
# clarification even when the model listed no questions of its own.
CLARIFICATION_CONFIDENCE_THRESHOLD = 0.5


class ModelOutputError(Exception):
    """The model never produced contract-valid output.

    ``trace`` is the full trace dict for the run; ``traces`` is its
    per-attempt list. Neither contains raw feedback or raw model text.
    """

    def __init__(self, message: str, trace: dict):
        super().__init__(message)
        self.trace = trace
        self.traces = trace.get("attempts", [])


def _request_sha256(request: dict) -> str:
    canonical = json.dumps(request, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _clarification_needed(output: dict) -> bool:
    if output["missing_information"]:
        return True
    if any(task["clarifying_questions"] for task in output["tasks"]):
        return True
    return output["confidence"] < CLARIFICATION_CONFIDENCE_THRESHOLD


def _emit_trace(trace: dict, trace_sink: TraceSink | None) -> None:
    if trace_sink is None:
        return
    try:
        trace_sink(trace)
    except Exception as exc:  # observability must not break the request
        trace["trace_sink_error"] = type(exc).__name__


def run_translation(
    request,
    generate_fn: GenerateFn,
    max_attempts: int = 3,
    trace_sink: TraceSink | None = None,
) -> tuple[dict, dict]:
    """Translate one request, retrying raw generation on failure.

    The request is validated first; a bad request raises
    :class:`~freedback_llm.schema.ValidationError` immediately, without
    calling the model. Each attempt calls ``generate_fn`` with a fresh
    copy of the validated request and the 1-based attempt number, then
    extracts and validates the JSON object in the raw text. Parse and
    schema failures (and exceptions raised by ``generate_fn`` itself,
    recorded by type name only) consume an attempt and generation is
    retried from scratch; output is never patched up or replaced.

    On success returns ``(output_dict, trace_dict)`` where the output is
    exactly the contract in
    :func:`~freedback_llm.schema.validate_translate_output`. On final
    failure raises :class:`ModelOutputError` carrying the trace.

    Trace shape::

        {
            "request_sha256": str,        # hash, never the raw feedback
            "success": bool,
            "clarification_needed": bool, # False when the run failed
            "attempt_count": int,
            "max_attempts": int,
            "duration_ms": float,
            "attempts": [
                {
                    "attempt": int,             # 1-based
                    "success": bool,
                    "duration_ms": float,
                    "output_chars": int | None, # None if generation raised
                    "errors": [str],
                }
            ],
        }

    ``clarification_needed`` is derived from the validated output: any
    ``missing_information``, any task ``clarifying_questions``, or a
    confidence below :data:`CLARIFICATION_CONFIDENCE_THRESHOLD`.

    If ``trace_sink`` is given it is called once with the finished trace,
    on success and on failure alike. A sink that raises does not break
    the request; the exception type name is recorded in the trace under
    ``trace_sink_error``.
    """
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int):
        raise ValueError("max_attempts must be an integer of at least 1")
    if max_attempts < 1:
        raise ValueError("max_attempts must be an integer of at least 1")
    if not callable(generate_fn):
        raise TypeError("generate_fn must be callable")

    validated = validate_translate_request(request)

    trace: dict = {
        "request_sha256": _request_sha256(validated),
        "success": False,
        "clarification_needed": False,
        "attempt_count": 0,
        "max_attempts": max_attempts,
        "duration_ms": 0.0,
        "attempts": [],
    }

    run_start = time.perf_counter()
    output: dict | None = None

    for attempt in range(1, max_attempts + 1):
        record: dict = {
            "attempt": attempt,
            "success": False,
            "duration_ms": 0.0,
            "output_chars": None,
            "errors": [],
        }
        attempt_start = time.perf_counter()
        try:
            raw = generate_fn(dict(validated), attempt)
        except Exception as exc:
            # Type name only: an exception message from model code could
            # embed the feedback, and traces must never carry it.
            record["errors"] = [f"generation raised {type(exc).__name__}"]
        else:
            if not isinstance(raw, str):
                record["errors"] = ["model output: must be text"]
            else:
                record["output_chars"] = len(raw)
                try:
                    output = validate_translate_output(extract_json_object(raw))
                except ValidationError as exc:
                    output = None
                    record["errors"] = list(exc.errors)
                else:
                    record["success"] = True
        record["duration_ms"] = round((time.perf_counter() - attempt_start) * 1000, 3)
        trace["attempts"].append(record)
        if record["success"]:
            break

    trace["attempt_count"] = len(trace["attempts"])
    trace["duration_ms"] = round((time.perf_counter() - run_start) * 1000, 3)
    trace["success"] = output is not None
    if output is not None:
        trace["clarification_needed"] = _clarification_needed(output)

    _emit_trace(trace, trace_sink)

    if output is None:
        raise ModelOutputError(
            f"model output did not meet the contract after "
            f"{trace['attempt_count']} attempt(s)",
            trace,
        )
    return output, trace
