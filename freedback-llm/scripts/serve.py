#!/usr/bin/env python3
"""Serve a checkpoint: GET /health and POST /v1/translate.

    PYTHONPATH=src python3 scripts/serve.py --checkpoint artifacts/smoke --port 8080
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from freedback_llm.adaptive import AdaptiveBudget  # noqa: E402
from freedback_llm.generation import FreedbackInference  # noqa: E402
from freedback_llm.service import serve  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--max-new-tokens", type=int, default=256)
    parser.add_argument("--adaptive", action="store_true",
                        help="constrained serving with an adaptive token budget "
                             "(tranche 6): start at --adaptive-initial, grow while "
                             "the schema document is incomplete, hard cap "
                             "--adaptive-cap; a generation that hits the cap "
                             "fails honestly instead of returning a truncated prefix")
    parser.add_argument("--adaptive-initial", type=int, default=192)
    parser.add_argument("--adaptive-cap", type=int, default=1024)
    parser.add_argument("--trace-log", default=None, help="append JSON traces here (hashes, never raw feedback)")
    args = parser.parse_args()
    adaptive_budget = None
    if args.adaptive:
        adaptive_budget = AdaptiveBudget(
            initial_tokens=args.adaptive_initial,
            hard_cap_tokens=args.adaptive_cap,
        )
    inference = FreedbackInference(
        args.checkpoint,
        max_new_tokens=args.max_new_tokens,
        adaptive_budget=adaptive_budget,
    )

    sinks = []
    if args.trace_log:
        path = Path(args.trace_log)

        def file_sink(trace: dict) -> None:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(trace) + "\n")

        sinks.append(file_sink)

    # LangSmith sink, only when Sujay has enabled it in the
    # environment (flag on AND key present). The import is lazy and
    # optional: serving under the system interpreter, which has no
    # langsmith installed, must behave exactly as before. When
    # disabled, make_trace_sink returns None and nothing is built.
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from integrations.langchain.tracing import load_project_env, make_trace_sink

        load_project_env()
        langsmith_sink = make_trace_sink()
        if langsmith_sink is not None:
            sinks.append(langsmith_sink)
            print("LangSmith tracing enabled for agent runs")
    except ImportError:
        pass

    trace_sink = None
    if len(sinks) == 1:
        trace_sink = sinks[0]
    elif sinks:
        def trace_sink(trace: dict) -> None:  # noqa: F811
            for sink in sinks:
                sink(trace)

    generate_fn = inference.generate
    if adaptive_budget is not None:
        # Adaptive budgets are defined for constrained decoding (the
        # tranche 4 serving configuration): the schema automaton is
        # what decides whether more budget is needed.
        def generate_fn(request, attempt):  # noqa: F811
            return inference.generate(request, attempt=attempt, constrained=True)

    print(json.dumps(inference.health(), indent=2))
    print(f"listening on http://{args.host}:{args.port}")
    serve(args.host, args.port, generate_fn, inference.health, trace_sink=trace_sink)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
