#!/usr/bin/env python3
"""Rubric quality eval: score generations on task quality, not just schema.

Runs greedy generation (one attempt, no agent retries, so the model
gets no help) on a dataset split, scores every output with
freedback_llm.quality, and writes:
- a JSON file with aggregates and per-example scores plus raw outputs
- a human review markdown with the rubric, the aggregates, and the
  raw outputs side by side with the gold answers, so a person can
  check the scores instead of trusting them.

The rubric is an automated proxy. The review file is the artifact a
human actually reads; nothing here claims a human scored these yet.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from freedback_llm.data import load_dataset, split_rows  # noqa: E402
from freedback_llm.generation import FreedbackInference  # noqa: E402
from freedback_llm.quality import band, score_raw  # noqa: E402

RUBRIC_MD = """Rubric, 0-2 per dimension, 10 total. An output that does not parse or does not validate scores 0.

- intent_fit: 2 exact gold intent, 1 neighbouring intent family, 0 otherwise.
- task_coverage: recall of the gold task text content words in the generated task text. 2 at 0.35 or more, 1 at 0.18 or more.
- actionability: share of generated tasks with at least two acceptance criteria and a description of at least 80 characters. 2 at 0.75 or more, 1 at 0.40 or more.
- clarification_handling: when the gold output needs missing information, the generation must ask for it. When the gold needs nothing, asking anyway costs 1.
- grounding: recall of the client feedback content words in the generated summary plus tasks, so generic filler scores low. 2 at 0.25 or more, 1 at 0.12 or more.

Bands: 8-10 good, 5-7 partial, 0-4 poor. This is an automated proxy rubric, not a human judgment. Read the raw outputs below and check the scores."""


def run(inference, rows, limit=None):
    rows = list(rows[:limit] if limit else rows)
    records = []
    for row in rows:
        raw = inference.generate(row["input"], attempt=0)
        scores = score_raw(row["input"]["feedback"], row["output"], raw)
        records.append({"id": row["id"], "feedback": row["input"]["feedback"],
                        "gold": row["output"], "raw_output": raw, "scores": scores,
                        "band": band(scores["total"])})
    n = len(records) or 1
    totals = [r["scores"]["total"] for r in records]
    dims = ("intent_fit", "task_coverage", "actionability", "clarification_handling", "grounding")
    return {
        "examples": len(records),
        "mean_total": sum(totals) / n,
        "mean_by_dimension": {d: sum(r["scores"][d] for r in records) / n for d in dims},
        "bands": dict(Counter(r["band"] for r in records)),
        "records": records,
    }


def review_markdown(title, result):
    lines = [f"# {title}", "", RUBRIC_MD, "",
             f"Examples: {result['examples']}. Mean total: {result['mean_total']:.2f} of 10. "
             f"Bands: {result['bands']}.", ""]
    for r in result["records"]:
        s = r["scores"]
        lines += [f"## {r['id']} - total {s['total']}/10 ({r['band']})",
                  f"Feedback: {r['feedback']}",
                  f"Gold intent: {r['gold']['intent']}. Gold tasks: "
                  + "; ".join(t["title"] for t in r["gold"]["tasks"]),
                  f"Scores: intent {s['intent_fit']}, coverage {s['task_coverage']}, "
                  f"actionability {s['actionability']}, clarification {s['clarification_handling']}, "
                  f"grounding {s['grounding']}.",
                  "Raw model output:", "```", r["raw_output"][:1500], "```", ""]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--out-prefix", required=True, help="writes <prefix>.json and <prefix>.md")
    parser.add_argument("--max-new-tokens", type=int, default=192)
    args = parser.parse_args()
    inference = FreedbackInference(args.checkpoint, max_new_tokens=args.max_new_tokens)

    seed_rows = load_dataset("data/seed_sft.jsonl")
    corpus_rows = load_dataset("data/corpus_v3.jsonl")
    dev_rows = load_dataset("data/corpus_v3_dev.jsonl")
    seed_result = run(inference, split_rows(seed_rows, "heldout"))
    corpus_result = run(inference, split_rows(corpus_rows, "heldout"), limit=48)
    dev_result = run(inference, dev_rows, limit=24)

    payload = {"checkpoint": str(args.checkpoint), "health": inference.health(),
               "seed_heldout": seed_result, "corpus_heldout_sample48": corpus_result,
               "corpus_dev_sample24": dev_result,
               "note": "Automated proxy rubric. No human has scored these outputs yet; "
                       "the review markdown exists so one can."}
    prefix = Path(args.out_prefix)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    prefix.with_suffix(".json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    md = ("# Freedback LLM quality review\n\n"
          + review_markdown("Original seed held out (12)", seed_result)
          + "\n" + review_markdown("Corpus v3 held out (sample 48)", corpus_result)
          + "\n" + review_markdown("Corpus v3 dev (sample 24)", dev_result))
    prefix.with_suffix(".md").write_text(md, encoding="utf-8")
    print(json.dumps({k: {"examples": v["examples"], "mean_total": round(v["mean_total"], 3),
                           "bands": v["bands"]}
                      for k, v in (("seed_heldout", seed_result),
                                   ("corpus_heldout_sample48", corpus_result),
                                   ("corpus_dev_sample24", dev_result))}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
