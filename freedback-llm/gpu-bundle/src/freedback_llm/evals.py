"""Held-out evaluation: loss plus raw-generation structural metrics.

Generation metrics are measured on the model's raw text with one greedy
attempt and no repair beyond JSON extraction, so the numbers cannot be
inflated by the agent layer's retries.
"""

from __future__ import annotations

from typing import Optional, Sequence

from .data import encode_example
from .generation import FreedbackInference
from .schema import ValidationError, extract_json_object, validate_translate_output
from .training import evaluate_loss


def evaluate(
    inference: FreedbackInference,
    train_rows: Sequence[dict],
    heldout_rows: Sequence[dict],
    generation_limit: Optional[int] = None,
) -> dict:
    tokenizer, model = inference.tokenizer, inference.model
    pad = tokenizer.special("<pad>")
    context = model.config.context_length
    train_examples = [encode_example(tokenizer, r, context) for r in train_rows]
    heldout_examples = [encode_example(tokenizer, r, context) for r in heldout_rows]

    rows = list(heldout_rows[:generation_limit] if generation_limit else heldout_rows)
    generations = []
    parseable = schema_valid = intent_exact = task_count_exact = 0
    for row in rows:
        raw = inference.generate(row["input"], attempt=0)
        record = {"id": row["id"], "raw_output": raw, "json_parseable": False, "schema_valid": False}
        try:
            parsed = extract_json_object(raw)
            record["json_parseable"] = True
            parseable += 1
            output = validate_translate_output(parsed)
            record["schema_valid"] = True
            schema_valid += 1
            record["intent_exact"] = output["intent"] == row["output"]["intent"]
            record["task_count_exact"] = len(output["tasks"]) == len(row["output"]["tasks"])
            intent_exact += int(record["intent_exact"])
            task_count_exact += int(record["task_count_exact"])
        except ValidationError as exc:
            record["error"] = "; ".join(exc.errors)
        generations.append(record)

    n = len(rows) or 1
    return {
        "train": evaluate_loss(model, train_examples, pad),
        "heldout": evaluate_loss(model, heldout_examples, pad),
        "generation": {
            "examples": len(rows),
            "heldout_total": len(heldout_rows),
            "json_parseable_rate": parseable / n,
            "schema_valid_rate": schema_valid / n,
            "intent_exact_rate_over_all": intent_exact / n,
            "task_count_exact_rate_over_all": task_count_exact / n,
            "records": generations,
        },
    }
