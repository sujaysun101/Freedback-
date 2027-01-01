#!/usr/bin/env python3
"""Build the human scoring sheet (CSV) from prompts and outputs.

    python3 tranche6/scoring/build_sheet.py \
        --outputs tranche6/scoring/outputs-tranche3-best-step200.json \
        --out tranche6/scoring/scoring-sheet.csv

The sheet always carries one block of rows per checkpoint label. The
tranche 5 block is emitted with empty output cells until a tranche 5
outputs file exists; pass it with ``--outputs`` (its label decides
which block it fills) once the GPU run returns, and rebuild.

Human score columns (faithfulness, usefulness, notes) are created
EMPTY and this script never writes into them. If a sheet already
exists at the output path, existing human scores are carried over by
(prompt_id, checkpoint_label) so rebuilding the sheet after the
tranche 5 outputs arrive does not erase scoring already done.
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROMPTS_FILE = HERE / "scoring-prompts.json"
TRANCHE5_LABEL = "tranche5-dev-gpu"

COLUMNS = [
    "prompt_id",
    "checkpoint_label",
    "feedback",
    "project_context",
    "source",
    "raw_model_output",
    "schema_valid_auto",
    "faithfulness_0_to_10",
    "usefulness_0_to_10",
    "notes",
]
HUMAN_COLUMNS = ["faithfulness_0_to_10", "usefulness_0_to_10", "notes"]


def _existing_human_scores(path: Path) -> dict:
    if not path.exists():
        return {}
    scores = {}
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            key = (row.get("prompt_id"), row.get("checkpoint_label"))
            scores[key] = {col: row.get(col, "") for col in HUMAN_COLUMNS}
    return scores


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--outputs", action="append", default=[],
                        help="an outputs JSON from generate_outputs.py; repeatable")
    parser.add_argument("--out", default=str(HERE / "scoring-sheet.csv"))
    args = parser.parse_args()

    prompts = json.loads(PROMPTS_FILE.read_text(encoding="utf-8"))["prompts"]
    by_label: dict[str, dict] = {}
    for outputs_path in args.outputs:
        document = json.loads(Path(outputs_path).read_text(encoding="utf-8"))
        by_label[document["label"]] = {
            output["id"]: output for output in document["outputs"]
        }
    labels = list(by_label.keys())
    if TRANCHE5_LABEL not in by_label:
        labels.append(TRANCHE5_LABEL)  # reserved slot, outputs pending

    out_path = Path(args.out)
    prior_scores = _existing_human_scores(out_path)

    rows = []
    for label in labels:
        outputs = by_label.get(label, {})
        for prompt in prompts:
            output = outputs.get(prompt["id"])
            row = {
                "prompt_id": prompt["id"],
                "checkpoint_label": label,
                "feedback": prompt["feedback"],
                "project_context": prompt["project_context"],
                "source": prompt["source"],
                "raw_model_output": output["raw_output"] if output else "",
                "schema_valid_auto": (
                    "" if output is None else ("yes" if output["schema_valid"] else "no")
                ),
            }
            row.update(prior_scores.get((prompt["id"], label),
                                         {col: "" for col in HUMAN_COLUMNS}))
            rows.append(row)

    with out_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"wrote {out_path}: {len(rows)} rows across {len(labels)} checkpoint block(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
