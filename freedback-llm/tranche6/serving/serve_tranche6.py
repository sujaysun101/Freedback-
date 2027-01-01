#!/usr/bin/env python3
"""Tranche 6 serving entry: best checkpoint, single-flight, adaptive.

    # NumPy backend (system python), select from a run directory:
    PYTHONPATH=src:tranche6 python3 tranche6/serving/serve_tranche6.py \
        --root artifacts/tranche3 --port 8080

    # Torch backend (venv python), same selection rule:
    PYTHONPATH=src:tranche6 .venv-torch/bin/python \
        tranche6/serving/serve_tranche6.py \
        --root artifacts/tranche4/smoke_torch --backend torch --port 8080

What it does differently from scripts/serve.py and
pytorch_port/verify_torch.py:

- With ``--root``, the checkpoint is SELECTED by recorded seed
  held-out loss (see checkpoint_select.py), never assumed to be the
  last one written. ``--checkpoint`` skips selection for an explicit
  directory. The candidate table is printed either way when a root
  is given, so the choice is auditable from the log.
- Generation is schema-constrained with an adaptive budget
  (``freedback_llm.adaptive``): starts at ``--adaptive-initial``
  tokens, grows while the document is incomplete, hard cap
  ``--adaptive-cap``. A generation that hits the cap raises and the
  request fails honestly through the agent's normal retry/502 path.
- Generation is single-flight behind a lock, and /health reports the
  busy state and measured latencies (locked_inference.py).
- /health still reports ``production_ready`` from the checkpoint
  metadata. Every checkpoint that exists today says false, and this
  entry does not override it.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tranche6"))

from freedback_llm.adaptive import AdaptiveBudget  # noqa: E402
from freedback_llm.service import serve  # noqa: E402
from serving.checkpoint_select import list_candidates, select_best_checkpoint  # noqa: E402
from serving.locked_inference import LockedInference  # noqa: E402


def _load_inference(backend: str, checkpoint: Path, adaptive: AdaptiveBudget):
    if backend == "torch":
        sys.path.insert(0, str(ROOT / "pytorch_port"))
        from inference_torch import TorchInference

        return TorchInference(checkpoint, adaptive_budget=adaptive)
    from freedback_llm.generation import FreedbackInference

    return FreedbackInference(checkpoint, adaptive_budget=adaptive)


def main() -> int:
    parser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--root", default=None,
                        help="run directory; the best checkpoint under it is selected by held-out loss")
    source.add_argument("--checkpoint", default=None,
                        help="explicit checkpoint directory (selection skipped)")
    parser.add_argument("--backend", choices=["numpy", "torch"], default="numpy")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--adaptive-initial", type=int, default=192)
    parser.add_argument("--adaptive-cap", type=int, default=1024)
    args = parser.parse_args()

    if args.root:
        root = Path(args.root)
        print("checkpoint candidates:")
        for candidate in list_candidates(root):
            print(f"  {candidate.describe()}")
        chosen = select_best_checkpoint(root)
        checkpoint = chosen.path
        print(f"selected: {chosen.describe()} via {chosen.loss_source}")
    else:
        checkpoint = Path(args.checkpoint)

    adaptive = AdaptiveBudget(
        initial_tokens=args.adaptive_initial, hard_cap_tokens=args.adaptive_cap
    )
    inference = _load_inference(args.backend, checkpoint, adaptive)
    locked = LockedInference(inference)

    def generate_fn(request, attempt):
        return locked.generate(request, attempt=attempt, constrained=True)

    print(json.dumps(locked.health(), indent=2))
    print(f"listening on http://{args.host}:{args.port}")
    serve(args.host, args.port, generate_fn, locked.health)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
