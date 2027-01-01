#!/usr/bin/env python3
"""Shadow-mode comparison report: JSONL shadow log in, markdown out.

Reads the shadow-mode log written by the Freedback integration's
shadow mode (``shadow_translate.py`` in the shadow pack: one JSON
record per call, served answer always from the current path, model
output logged only) and produces the side-by-side summary the cutover
decision needs:

- per call: what served the answer, what the shadow model did
  (output, or the failure kind), whether its output was schema valid,
  its latency, and the placeholder content-quality score from the
  shadow pack's own evaluator (``evaluate_output_quality`` in
  ``shadow_langsmith.py``, imported unchanged, never reimplemented
  here, so the report and the LangSmith experiment score identically);
- a summary header: record count, schema-valid rate, failure kinds,
  mean latency, mean quality.

Schema validity is reported next to the quality score on purpose:
the Dec 20, 2026 shadow smoke produced a schema-valid output whose
content was gibberish (quality 0.497, low_quality). Validity alone
must never read as readiness.

    python3 tranche6/shadow_report/shadow_report.py \
        --log ~/workspace/freedback-integration/shadow-smoke.jsonl \
        --out tranche6/shadow_report/shadow-smoke-report.md

This tool only reads a local log and writes a local file. It makes
no model calls, no network calls, and no LangSmith calls; the
evaluator it imports is a local heuristic.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
from typing import Any

DEFAULT_PACK_SERVICES = (
    Path(__file__).resolve().parents[3]
    / "freedback-integration" / "shadow-pack" / "backend" / "services"
)


def _load_pack_module(module_name: str, services_dir: Path):
    path = Path(services_dir) / f"{module_name}.py"
    if not path.is_file():
        raise FileNotFoundError(f"shadow pack module not found: {path}")
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_records(log_path: Path) -> list[dict[str, Any]]:
    path = Path(log_path)
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            records.append(json.loads(line))
    return records


def build_report(records: list[dict[str, Any]], log_label: str,
                 evaluate_output_quality) -> str:
    total = len(records)
    valid = sum(1 for r in records if r.get("schema_valid"))
    failures: dict[str, int] = {}
    qualities: list[float] = []
    latencies: list[float] = []
    rows = []
    for index, record in enumerate(records, start=1):
        status = record.get("model_status", "unknown")
        if status != "ok":
            failures[status] = failures.get(status, 0) + 1
        quality = evaluate_output_quality(record.get("model_output"))
        if record.get("model_output") is not None:
            qualities.append(quality["score"])
        if isinstance(record.get("latency_ms"), (int, float)):
            latencies.append(float(record["latency_ms"]))
        rows.append((index, record, quality))

    lines = [
        "# Shadow-mode comparison report",
        "",
        f"Source log: `{log_label}`",
        "",
        "The served answer always came from the current production path; "
        "the Freedback model ran in shadow and was never served. "
        "Schema validity is shown next to the placeholder content-quality "
        "score because a schema-valid output can still be gibberish.",
        "",
        "## Summary",
        "",
        f"- Records: {total}",
        f"- Served by: current path (shadow mode) for all records",
        f"- Model status ok: {sum(1 for r in records if r.get('model_status') == 'ok')}",
        f"- Schema valid: {valid} of {total}"
        + (f" ({valid / total:.0%})" if total else ""),
    ]
    if failures:
        kinds = ", ".join(f"{kind} {count}" for kind, count in sorted(failures.items()))
        lines.append(f"- Failure kinds: {kinds}")
    else:
        lines.append("- Failure kinds: none")
    if latencies:
        lines.append(f"- Mean model latency: {sum(latencies) / len(latencies):,.1f} ms")
    if qualities:
        lines.append(
            f"- Mean placeholder quality (records with output): "
            f"{sum(qualities) / len(qualities):.3f} of 1.0"
        )
    lines += ["", "## Calls", ""]

    for index, record, quality in rows:
        status = record.get("model_status", "unknown")
        lines.append(f"### Call {index}: {record.get('timestamp', 'no timestamp')}")
        lines.append("")
        lines.append(f"- Input: {record.get('input_preview', '')!r} "
                     f"({record.get('input_chars', '?')} chars, "
                     f"sha256 {str(record.get('input_sha256', ''))[:12]}...)")
        lines.append(f"- Source: {record.get('source', '')}")
        lines.append(f"- Served by: {record.get('served_by', 'current_path')} "
                     f"(the current path's answer was served; the model output below was not)")
        lines.append(f"- Model status: {status}")
        lines.append(f"- Schema valid: {'yes' if record.get('schema_valid') else 'no'}")
        lines.append(f"- Latency: {record.get('latency_ms', '?')} ms")
        if record.get("model_output") is not None:
            lines.append(f"- Placeholder quality: {quality['score']:.3f} ({quality['label']})")
            lines.append("")
            lines.append("Model output (shadow only, never served):")
            lines.append("")
            lines.append("```json")
            lines.append(json.dumps(record["model_output"], indent=2, ensure_ascii=False))
            lines.append("```")
        else:
            lines.append("- Placeholder quality: n/a (no model output)")
            lines.append(f"- Failure kind: {status}")
            if record.get("error"):
                lines.append(f"- Error: {record['error']}")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--pack-services", default=str(DEFAULT_PACK_SERVICES),
                        help="directory holding the shadow pack's services "
                             "(for shadow_langsmith.evaluate_output_quality)")
    args = parser.parse_args()

    pack = _load_pack_module("shadow_langsmith", Path(args.pack_services))
    records = load_records(Path(args.log))
    report = build_report(records, args.log, pack.evaluate_output_quality)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report, encoding="utf-8")
    valid = sum(1 for r in records if r.get("schema_valid"))
    print(f"wrote {out_path}: {len(records)} record(s), {valid} schema valid")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
