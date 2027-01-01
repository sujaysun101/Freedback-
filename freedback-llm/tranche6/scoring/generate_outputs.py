#!/usr/bin/env python3
"""Generate raw outputs for the human scoring pack.

Runs one checkpoint over the fixed scoring prompt set (the original
12 held-out seed examples, scoring-prompts.json) with the headline
eval settings every tranche has used: greedy decoding (attempt 0),
192 new tokens, unconstrained. These are the model's raw words,
recorded exactly as produced, including the failures. Nothing is
repaired, filtered, or substituted; schema validity is computed and
recorded next to each output, never used to drop one.

    PYTHONPATH=src python3 tranche6/scoring/generate_outputs.py \
        --checkpoint artifacts/tranche3/best \
        --label tranche3-best-step200 \
        --out tranche6/scoring/outputs-tranche3-best-step200.json

When the tranche 5 GPU run returns, run this again against the
returned checkpoint with ``--label tranche5-dev-gpu`` and rebuild the
sheet; the sheet builder fills the reserved tranche 5 rows from that
file. Generation is CPU-slow (no KV cache); 12 prompts at 192 tokens
takes minutes.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from freedback_llm.generation import FreedbackInference  # noqa: E402
from freedback_llm.schema import (  # noqa: E402
    ValidationError,
    extract_json_object,
    validate_translate_output,
)

PROMPTS_FILE = Path(__file__).resolve().parent / "scoring-prompts.json"
MAX_NEW_TOKENS = 192  # the headline eval budget used since tranche 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--max-new-tokens", type=int, default=MAX_NEW_TOKENS)
    args = parser.parse_args()

    prompts = json.loads(PROMPTS_FILE.read_text(encoding="utf-8"))["prompts"]
    inference = FreedbackInference(args.checkpoint, max_new_tokens=args.max_new_tokens)
    health = inference.health()

    outputs = []
    for prompt in prompts:
        request = {
            "feedback": prompt["feedback"],
            "project_context": prompt["project_context"],
            "source": prompt["source"],
        }
        started = time.perf_counter()
        raw = inference.generate(request, attempt=0)
        record = {
            "id": prompt["id"],
            "raw_output": raw,
            "generation_seconds": round(time.perf_counter() - started, 1),
            "json_parseable": False,
            "schema_valid": False,
        }
        try:
            parsed = extract_json_object(raw)
            record["json_parseable"] = True
            validate_translate_output(parsed)
            record["schema_valid"] = True
        except ValidationError:
            pass
        outputs.append(record)
        print(f"{prompt['id']}: schema_valid={record['schema_valid']} "
              f"({record['generation_seconds']}s)", flush=True)

    document = {
        "label": args.label,
        "checkpoint": str(args.checkpoint),
        "checkpoint_step": health["checkpoint_step"],
        "backend": health["backend"],
        "production_ready": health["production_ready"],
        "settings": {
            "decoding": "greedy (attempt 0), unconstrained",
            "max_new_tokens": args.max_new_tokens,
            "prompt_set": "scoring-prompts.json (original 12 held-out seed examples)",
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "outputs": outputs,
    }
    out_path = Path(args.out)
    out_path.write_text(json.dumps(document, indent=2, ensure_ascii=False), encoding="utf-8")
    valid = sum(1 for o in outputs if o["schema_valid"])
    print(f"wrote {out_path}: {valid}/{len(outputs)} schema valid")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
