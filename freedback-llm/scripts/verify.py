#!/usr/bin/env python3
"""End-to-end check of a trained checkpoint against the real HTTP service.

Loads the checkpoint, starts the service on an ephemeral local port, calls
GET /health, generates raw model text for one held-out example, and posts
to /v1/translate.  A 502 from translate is a legitimate, honestly reported
outcome for a smoke checkpoint whose output does not validate yet; this
script never papers over it with a fallback.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from freedback_llm.data import load_dataset, split_rows  # noqa: E402
from freedback_llm.generation import FreedbackInference  # noqa: E402
from freedback_llm.service import create_server  # noqa: E402


def _call(method: str, url: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--data", default="data/seed_sft.jsonl")
    parser.add_argument("--max-new-tokens", type=int, default=192)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    inference = FreedbackInference(args.checkpoint, max_new_tokens=args.max_new_tokens)
    heldout = split_rows(load_dataset(args.data), "heldout")
    example = heldout[0]
    server = create_server("127.0.0.1", 0, inference.generate, inference.health)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        health_status, health = _call("GET", base + "/health")
        raw = inference.generate(example["input"], attempt=0)
        translate_status, translate = _call("POST", base + "/v1/translate", example["input"])
        bad_status, bad = _call("POST", base + "/v1/translate", {"feedback": ""})
    finally:
        server.shutdown()
        server.server_close()
    result = {
        "checkpoint_loaded": True,
        "health_status": health_status,
        "health": health,
        "heldout_example_id": example["id"],
        "raw_model_output": raw,
        "translate_status": translate_status,
        "translate_response": translate,
        "bad_request_status": bad_status,
        "bad_request_response": bad,
    }
    text = json.dumps(result, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
