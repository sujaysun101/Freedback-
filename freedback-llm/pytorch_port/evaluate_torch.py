"""Evaluation for torch checkpoints (tranche 4).

Same headline discipline as the NumPy evals: greedy generation, one
attempt, no agent retries, metrics on raw model text. Reports, for a
torch checkpoint:

- token-weighted loss on seed train / seed held out / corpus held out /
  corpus dev (encoded subsets as noted);
- generation metrics (JSON parseable, schema valid, intent exact,
  task count exact) on the original 12 seed held out with constrained
  decoding OFF and ON, and on corpus held-out and dev samples with it
  ON (the serving configuration);
- the tranche 3 quality rubric on the constrained generations, with a
  human review markdown holding raw outputs next to gold answers.

Usage:
    .venv-torch/bin/python pytorch_port/evaluate_torch.py \
        --checkpoint artifacts/tranche4/smoke_torch/best \
        --out-prefix artifacts/tranche4/smoke_torch/eval
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "pytorch_port"))
sys.path.insert(0, str(ROOT / "scripts"))

import torch  # noqa: E402

from common import evaluate_loss_torch  # noqa: E402
from evaluate_quality import review_markdown  # noqa: E402
from freedback_llm.data import encode_example, load_dataset, split_rows  # noqa: E402
from freedback_llm.quality import band, score_raw  # noqa: E402
from freedback_llm.schema import (  # noqa: E402
    ValidationError,
    extract_json_object,
    validate_translate_output,
)
from inference_torch import TorchInference  # noqa: E402


def generation_metrics(inference: TorchInference, rows, constrained: bool):
    records = []
    parseable = schema_valid = intent_exact = task_count_exact = 0
    quality = []
    for row in rows:
        raw = inference.generate(row["input"], attempt=0, constrained=constrained)
        record = {"id": row["id"], "raw_output": raw,
                  "json_parseable": False, "schema_valid": False}
        try:
            parsed = extract_json_object(raw)
            record["json_parseable"] = True
            parseable += 1
            output = validate_translate_output(parsed)
            record["schema_valid"] = True
            schema_valid += 1
            record["intent_exact"] = output["intent"] == row["output"]["intent"]
            record["task_count_exact"] = (
                len(output["tasks"]) == len(row["output"]["tasks"]))
            intent_exact += int(record["intent_exact"])
            task_count_exact += int(record["task_count_exact"])
        except ValidationError as exc:
            record["error"] = "; ".join(exc.errors)
        records.append(record)
        scores = score_raw(row["input"]["feedback"], row["output"], raw)
        quality.append({"id": row["id"], "feedback": row["input"]["feedback"],
                        "gold": row["output"], "raw_output": raw,
                        "scores": scores, "band": band(scores["total"])})
    n = len(rows) or 1
    totals = [q["scores"]["total"] for q in quality]
    return {
        "examples": len(rows),
        "json_parseable_rate": parseable / n,
        "schema_valid_rate": schema_valid / n,
        "intent_exact_rate_over_all": intent_exact / n,
        "task_count_exact_rate_over_all": task_count_exact / n,
        "records": records,
        "quality": {
            "mean_total": sum(totals) / n,
            "records": quality,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--out-prefix", required=True)
    parser.add_argument("--seed-data", default="data/seed_sft.jsonl")
    parser.add_argument("--corpus-data", default="data/corpus_v31.jsonl")
    parser.add_argument("--dev-data", default="data/corpus_v31_dev.jsonl")
    parser.add_argument("--max-new-tokens", type=int, default=192)
    parser.add_argument("--corpus-sample", type=int, default=48)
    parser.add_argument("--dev-sample", type=int, default=24)
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    torch.set_num_threads(args.threads)
    started = time.time()

    inference = TorchInference(args.checkpoint, max_new_tokens=args.max_new_tokens)
    tokenizer, model = inference.tokenizer, inference.model
    pad = tokenizer.special("<pad>")
    context = model.config.context_length

    seed_rows = load_dataset(args.seed_data)
    corpus_rows = load_dataset(args.corpus_data)
    dev_rows = load_dataset(args.dev_data)
    seed_train = split_rows(seed_rows, "train")
    seed_heldout = split_rows(seed_rows, "heldout")
    corpus_heldout = split_rows(corpus_rows, "heldout")

    def encode(rows):
        out, excluded = [], 0
        for row in rows:
            try:
                out.append(encode_example(tokenizer, row, context))
            except ValueError:
                excluded += 1
        return out, excluded

    losses = {}
    for name, rows in (("seed_train", seed_train), ("seed_heldout", seed_heldout),
                       ("corpus_heldout_sample100", corpus_heldout[:100]),
                       ("corpus_dev_sample100", dev_rows[:100])):
        examples, excluded = encode(rows)
        losses[name] = {**evaluate_loss_torch(model, examples, pad, batch_size=4),
                        "rows": len(rows), "excluded_over_context": excluded}
        print(f"loss {name}: {losses[name]['loss']:.4f}", flush=True)

    seed_off = generation_metrics(inference, seed_heldout, constrained=False)
    print(f"seed12 unconstrained: parseable {seed_off['json_parseable_rate']:.3f} "
          f"schema {seed_off['schema_valid_rate']:.3f}", flush=True)
    seed_on = generation_metrics(inference, seed_heldout, constrained=True)
    print(f"seed12 constrained: parseable {seed_on['json_parseable_rate']:.3f} "
          f"schema {seed_on['schema_valid_rate']:.3f}", flush=True)
    corpus_on = generation_metrics(
        inference, corpus_heldout[: args.corpus_sample], constrained=True)
    print(f"corpus heldout constrained: schema {corpus_on['schema_valid_rate']:.3f}",
          flush=True)
    dev_on = generation_metrics(inference, dev_rows[: args.dev_sample], constrained=True)
    print(f"dev constrained: schema {dev_on['schema_valid_rate']:.3f}", flush=True)

    payload = {
        "checkpoint": str(args.checkpoint),
        "health": inference.health(),
        "loss": losses,
        "seed_heldout_generation_unconstrained": seed_off,
        "seed_heldout_generation_constrained": seed_on,
        "corpus_heldout_generation_constrained": corpus_on,
        "corpus_dev_generation_constrained": dev_on,
        "max_new_tokens": args.max_new_tokens,
        "wall_seconds": round(time.time() - started, 1),
        "note": "Greedy, one attempt, no agent retries. Quality rubric is an "
                "automated proxy; no human has scored these outputs.",
    }
    prefix = Path(args.out_prefix)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    prefix.with_suffix(".json").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    from collections import Counter

    def bands_of(result):
        return dict(Counter(q["band"] for q in result["quality"]["records"]))

    md = ("# Freedback LLM quality review (torch checkpoint, constrained decoding)\n\n"
          + review_markdown("Original seed held out (12), constrained", {
              "examples": seed_on["examples"],
              "mean_total": seed_on["quality"]["mean_total"],
              "bands": bands_of(seed_on), "records": seed_on["quality"]["records"]})
          + "\n" + review_markdown("Corpus v3.1 held out (sample), constrained", {
              "examples": corpus_on["examples"],
              "mean_total": corpus_on["quality"]["mean_total"],
              "bands": bands_of(corpus_on), "records": corpus_on["quality"]["records"]}))
    prefix.with_suffix(".md").write_text(md, encoding="utf-8")
    summary = {
        "seed_heldout_loss": losses["seed_heldout"]["loss"],
        "seed12_unconstrained": {k: seed_off[k] for k in
                                 ("json_parseable_rate", "schema_valid_rate",
                                  "intent_exact_rate_over_all",
                                  "task_count_exact_rate_over_all")},
        "seed12_constrained": {k: seed_on[k] for k in
                               ("json_parseable_rate", "schema_valid_rate",
                                "intent_exact_rate_over_all",
                                "task_count_exact_rate_over_all")},
        "seed12_constrained_quality_mean": seed_on["quality"]["mean_total"],
        "corpus_constrained_schema": corpus_on["schema_valid_rate"],
        "dev_constrained_schema": dev_on["schema_valid_rate"],
        "wall_seconds": payload["wall_seconds"],
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
