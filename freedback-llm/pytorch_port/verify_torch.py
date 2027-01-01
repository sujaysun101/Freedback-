"""End-to-end check of a torch checkpoint against the real HTTP service.

Same contract as scripts/verify.py, for torch checkpoints: the shared
service is built with the torch inference callables injected, in
constrained serving mode (the tranche 4 serving configuration), so
GET /health and POST /v1/translate run exactly the code a deployment
would run. A 502 is a legitimate, honestly reported outcome for a
checkpoint whose content does not validate; nothing is substituted.

Usage:
    .venv-torch/bin/python pytorch_port/verify_torch.py \
        --checkpoint artifacts/tranche4/smoke_torch/best \
        --out artifacts/tranche4/smoke_torch/verification.json
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "pytorch_port"))

from freedback_llm.data import load_dataset, split_rows  # noqa: E402
from freedback_llm.service import create_server  # noqa: E402
from inference_torch import TorchInference  # noqa: E402


def _call(method: str, url: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=1200) as response:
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

    inference = TorchInference(args.checkpoint, max_new_tokens=args.max_new_tokens)
    heldout = split_rows(load_dataset(args.data), "heldout")
    example = heldout[0]

    def generate_constrained(request, attempt):
        return inference.generate(request, attempt=attempt, constrained=True)

    server = create_server("127.0.0.1", 0, generate_constrained, inference.health)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        health_status, health = _call("GET", base + "/health")
        raw = inference.generate(example["input"], attempt=0, constrained=True)
        translate_status, translate = _call("POST", base + "/v1/translate",
                                            example["input"])
        bad_status, bad = _call("POST", base + "/v1/translate", {"feedback": ""})
    finally:
        server.shutdown()
        server.server_close()
    result = {
        "checkpoint_loaded": True,
        "serving_mode": "torch backend, schema-constrained decoding",
        "health_status": health_status,
        "health": health,
        "heldout_example_id": example["id"],
        "raw_model_output_constrained": raw,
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
