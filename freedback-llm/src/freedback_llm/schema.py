"""Request and output contracts for Freedback translation.

Standard library only. Validation is strict: unknown and missing keys are
rejected, types are checked exactly, and no field is ever invented or
filled in on behalf of the model. The only defaults applied anywhere are
the documented optional request fields (``project_context`` and
``source``), which default to ``""``.

Error messages name fields, never values, so a validation error can be
logged or returned without leaking raw client feedback.
"""

from __future__ import annotations

import json
import re
from typing import Any

__all__ = [
    "ValidationError",
    "validate_translate_request",
    "validate_translate_output",
    "extract_json_object",
    "PRIORITIES",
]

PRIORITIES = ("low", "medium", "high", "urgent")

_REQUEST_KEYS = frozenset({"feedback", "project_context", "source"})
_OUTPUT_KEYS = frozenset(
    {
        "summary",
        "intent",
        "confidence",
        "tasks",
        "missing_information",
        "suggested_client_reply",
    }
)
_TASK_KEYS = frozenset(
    {
        "title",
        "description",
        "type",
        "priority",
        "acceptance_criteria",
        "clarifying_questions",
    }
)

# A fence line such as ``` or ```json, at the start of a line.
_FENCE_LINE = re.compile(r"^[ \t]*```[^\n]*$", re.MULTILINE)


class ValidationError(ValueError):
    """Raised when data does not meet a contract.

    ``errors`` holds every problem found, one string per problem, so a
    caller (or a model retry loop) can see all of them at once.
    """

    def __init__(self, errors: str | list[str]):
        if isinstance(errors, str):
            errors = [errors]
        self.errors: list[str] = list(errors)
        super().__init__("; ".join(self.errors))


def _check_keys(
    data: dict, allowed: frozenset, required: frozenset, where: str, errors: list[str]
) -> None:
    keys = set(data)
    non_string = [key for key in keys if not isinstance(key, str)]
    if non_string:
        errors.append(f"{where}: all keys must be strings")
    string_keys = {key for key in keys if isinstance(key, str)}
    for key in sorted(string_keys - allowed):
        errors.append(f"{where}: unknown key {key!r}")
    for key in sorted(required - string_keys):
        errors.append(f"{where}: missing required key {key!r}")


def _require_non_empty_str(value: Any, where: str, errors: list[str]) -> str | None:
    if not isinstance(value, str):
        errors.append(f"{where}: must be a string")
        return None
    if not value.strip():
        errors.append(f"{where}: must be a non-empty string")
        return None
    return value


def _require_str_list(value: Any, where: str, errors: list[str]) -> list[str] | None:
    if not isinstance(value, list):
        errors.append(f"{where}: must be a list of strings")
        return None
    items: list[str] = []
    ok = True
    for index, item in enumerate(value):
        checked = _require_non_empty_str(item, f"{where}[{index}]", errors)
        if checked is None:
            ok = False
        else:
            items.append(checked)
    return items if ok else None


def validate_translate_request(data: Any) -> dict:
    """Validate a translate request and return it with defaults applied.

    Contract::

        {
            "feedback": str,          # required, non-empty
            "project_context": str,   # optional, default ""
            "source": str,            # optional, default ""
        }

    Wrong types and unknown keys are rejected. Values are returned as
    supplied (not stripped or rewritten).
    """
    if not isinstance(data, dict):
        raise ValidationError("request: must be a JSON object")

    errors: list[str] = []
    _check_keys(data, _REQUEST_KEYS, frozenset({"feedback"}), "request", errors)

    feedback = None
    if "feedback" in data:
        feedback = _require_non_empty_str(data["feedback"], "request.feedback", errors)

    optional: dict[str, str] = {}
    for key in ("project_context", "source"):
        value = data.get(key, "")
        if not isinstance(value, str):
            errors.append(f"request.{key}: must be a string")
        else:
            optional[key] = value

    if errors:
        raise ValidationError(errors)
    return {
        "feedback": feedback,
        "project_context": optional["project_context"],
        "source": optional["source"],
    }


def _validate_task(data: Any, where: str, errors: list[str]) -> dict | None:
    if not isinstance(data, dict):
        errors.append(f"{where}: must be a JSON object")
        return None

    before = len(errors)
    _check_keys(data, _TASK_KEYS, _TASK_KEYS, where, errors)

    task: dict[str, Any] = {}
    for key in ("title", "description", "type"):
        if key in data:
            value = _require_non_empty_str(data[key], f"{where}.{key}", errors)
            if value is not None:
                task[key] = value

    if "priority" in data:
        priority = data["priority"]
        if priority not in PRIORITIES:
            errors.append(
                f"{where}.priority: must be one of "
                + ", ".join(repr(p) for p in PRIORITIES)
            )
        else:
            task["priority"] = priority

    for key in ("acceptance_criteria", "clarifying_questions"):
        if key in data:
            value = _require_str_list(data[key], f"{where}.{key}", errors)
            if value is not None:
                task[key] = value

    if len(errors) != before:
        return None
    # Fixed key order, exactly the contract keys.
    return {
        "title": task["title"],
        "description": task["description"],
        "type": task["type"],
        "priority": task["priority"],
        "acceptance_criteria": task["acceptance_criteria"],
        "clarifying_questions": task["clarifying_questions"],
    }


def validate_translate_output(data: Any) -> dict:
    """Validate model output against the exact output contract.

    Contract::

        {
            "summary": str,                  # non-empty
            "intent": str,                   # non-empty
            "confidence": number,            # 0..1 inclusive, not bool
            "tasks": [                       # at least one task
                {
                    "title": str,            # non-empty
                    "description": str,      # non-empty
                    "type": str,             # non-empty
                    "priority": "low" | "medium" | "high" | "urgent",
                    "acceptance_criteria": [str],
                    "clarifying_questions": [str],
                }
            ],
            "missing_information": [str],
            "suggested_client_reply": str,   # non-empty
        }

    Unknown and missing keys are rejected at every level. Nothing is
    filled in, coerced from strings, or repaired here: a model that did
    not produce the contract has failed, and the caller decides whether
    to retry generation. ``confidence`` is returned as a float; list
    items must be non-empty strings, though the lists themselves (other
    than ``tasks``) may be empty.
    """
    if not isinstance(data, dict):
        raise ValidationError("output: must be a JSON object")

    errors: list[str] = []
    _check_keys(data, _OUTPUT_KEYS, _OUTPUT_KEYS, "output", errors)

    strings: dict[str, str] = {}
    for key in ("summary", "intent", "suggested_client_reply"):
        if key in data:
            value = _require_non_empty_str(data[key], f"output.{key}", errors)
            if value is not None:
                strings[key] = value

    confidence: float | None = None
    if "confidence" in data:
        raw = data["confidence"]
        # bool is a subclass of int; True is not a confidence of 1.
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            errors.append("output.confidence: must be a number between 0 and 1")
        elif not 0 <= raw <= 1:
            # Also rejects NaN and the infinities: every comparison
            # against NaN is False, and inf is outside the range.
            errors.append("output.confidence: must be a number between 0 and 1")
        else:
            confidence = float(raw)

    tasks: list[dict] | None = None
    if "tasks" in data:
        raw_tasks = data["tasks"]
        if not isinstance(raw_tasks, list):
            errors.append("output.tasks: must be a list of task objects")
        elif not raw_tasks:
            errors.append("output.tasks: must contain at least one task")
        else:
            tasks = []
            for index, raw_task in enumerate(raw_tasks):
                task = _validate_task(raw_task, f"output.tasks[{index}]", errors)
                if task is not None:
                    tasks.append(task)

    missing_information: list[str] | None = None
    if "missing_information" in data:
        missing_information = _require_str_list(
            data["missing_information"], "output.missing_information", errors
        )

    if errors:
        raise ValidationError(errors)
    return {
        "summary": strings["summary"],
        "intent": strings["intent"],
        "confidence": confidence,
        "tasks": tasks,
        "missing_information": missing_information,
        "suggested_client_reply": strings["suggested_client_reply"],
    }


def _balanced_object_end(text: str, start: int) -> int | None:
    """Index just past the brace that balances ``text[start]``, or None.

    Braces inside JSON strings do not count, and backslash escapes inside
    strings are honoured.
    """
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
    return None


def extract_json_object(text: Any) -> dict:
    """Extract the first balanced JSON object from raw model text.

    This is syntactic repair ONLY: code-fence lines are stripped, any
    prose before or after the object is ignored, and the object itself is
    parsed with :func:`json.loads` exactly as written. Fields are never
    invented, filled, renamed, or coerced, trailing commas and single
    quotes are not fixed, and a truncated object is not completed. If a
    balanced brace block is not valid JSON, scanning continues at the
    next ``{``. Raises :class:`ValidationError` when no balanced, valid
    JSON object exists in the text.
    """
    if not isinstance(text, str):
        raise ValidationError("model output: must be text")
    if not text.strip():
        raise ValidationError("model output: is empty")

    unfenced = _FENCE_LINE.sub("", text)

    start = unfenced.find("{")
    while start != -1:
        end = _balanced_object_end(unfenced, start)
        if end is not None:
            try:
                parsed = json.loads(unfenced[start:end])
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                return parsed
        start = unfenced.find("{", start + 1)

    raise ValidationError("model output: no balanced JSON object found")
