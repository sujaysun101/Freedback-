"""Task-quality rubric scoring for generated Freedback outputs.

Schema validity says the JSON is shaped right. It says nothing about
whether the tasks are any good. This module scores a generated output
against the gold output for the same feedback on five 0-2 dimensions
(total 10), using deterministic text signals only:

- intent_fit: 2 for the exact gold intent, 1 for a neighbouring intent
  family, 0 otherwise.
- task_coverage: recall of the gold task text's content words in the
  generated task text. 2 at >= 0.35, 1 at >= 0.18.
- actionability: share of generated tasks carrying at least two
  acceptance criteria and a description of at least 80 characters.
  2 at >= 0.75, 1 at >= 0.40.
- clarification_handling: if the gold output asks for missing
  information, the generation must also ask (2 when it asks in both
  missing_information and task questions, 1 when it asks somewhere).
  If the gold asks for nothing, 2 when the generation also asks for
  nothing, 1 when it asks anyway.
- grounding: recall of the client's feedback content words in the
  generated summary plus task text, so generic filler scores low.
  2 at >= 0.25, 1 at >= 0.12.

An output that does not parse or does not validate scores 0 overall.
This is an automated proxy rubric, not a human judgment. Its purpose
is comparability across checkpoints and a review artifact a human can
inspect; the raw outputs are always saved next to the scores.
"""

from __future__ import annotations

import re
from typing import Optional

from .schema import ValidationError, extract_json_object, validate_translate_output

_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    "the a an and or to of for in on is are it its this that with as at by from be can not no do does have has".split()
)

_INTENT_FAMILIES = (
    frozenset({"bug_report"}),
    frozenset({"feature_request", "ux_improvement"}),
    frozenset({"design_change", "content_update"}),
    frozenset({"performance"}),
    frozenset({"accessibility"}),
    frozenset({"integration"}),
)


def _words(text: str) -> set:
    return {w for w in _WORD.findall(text.lower()) if len(w) > 2 and w not in _STOP}


def _recall(reference: set, candidate: set) -> float:
    """Share of the reference words that appear in the candidate."""
    if not reference or not candidate:
        return 0.0
    return len(reference & candidate) / len(reference)


def _task_text(output: dict) -> str:
    parts = []
    for task in output.get("tasks", []):
        parts += [task.get("title", ""), task.get("description", "")]
        parts += task.get("acceptance_criteria", [])
    return " ".join(parts)


def score_output(feedback: str, gold: dict, generated: Optional[dict]) -> dict:
    """Score one validated generated output against its gold output."""
    if generated is None:
        return {"total": 0, "intent_fit": 0, "task_coverage": 0, "actionability": 0,
                "clarification_handling": 0, "grounding": 0, "valid": False}

    if generated["intent"] == gold["intent"]:
        intent_fit = 2
    else:
        intent_fit = 1 if any(
            generated["intent"] in fam and gold["intent"] in fam for fam in _INTENT_FAMILIES
        ) else 0

    coverage = _recall(_words(_task_text(gold)), _words(_task_text(generated)))
    task_coverage = 2 if coverage >= 0.35 else (1 if coverage >= 0.18 else 0)

    tasks = generated["tasks"]
    actionable = sum(
        1 for t in tasks
        if len(t.get("acceptance_criteria", [])) >= 2 and len(t.get("description", "")) >= 80
    )
    share = actionable / max(1, len(tasks))
    actionability = 2 if share >= 0.75 else (1 if share >= 0.40 else 0)

    gold_asks = bool(gold.get("missing_information")) or any(
        t.get("clarifying_questions") for t in gold["tasks"]
    )
    gen_missing = bool(generated.get("missing_information"))
    gen_questions = any(t.get("clarifying_questions") for t in generated["tasks"])
    if gold_asks:
        clarification = 2 if (gen_missing and gen_questions) else (1 if (gen_missing or gen_questions) else 0)
    else:
        clarification = 1 if (gen_missing or gen_questions) else 2

    grounding_words = _words(generated.get("summary", "") + " " + _task_text(generated))
    grounding_score = _recall(_words(feedback), grounding_words)
    grounding = 2 if grounding_score >= 0.25 else (1 if grounding_score >= 0.12 else 0)

    total = intent_fit + task_coverage + actionability + clarification + grounding
    return {"total": total, "intent_fit": intent_fit, "task_coverage": task_coverage,
            "actionability": actionability, "clarification_handling": clarification,
            "grounding": grounding, "valid": True,
            "coverage_overlap": round(coverage, 4), "grounding_overlap": round(grounding_score, 4)}


def score_raw(feedback: str, gold: dict, raw: str) -> dict:
    """Parse, validate, then rubric-score one raw generation."""
    try:
        parsed = extract_json_object(raw)
        output = validate_translate_output(parsed)
    except ValidationError:
        return score_output(feedback, gold, None)
    return score_output(feedback, gold, output)


def band(total: int) -> str:
    if total >= 8:
        return "good"
    if total >= 5:
        return "partial"
    return "poor"
