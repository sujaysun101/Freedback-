"""Weight-level parity check: NumPy checkpoint vs the PyTorch port.

Loads a NumPy checkpoint, maps its weights into the torch model with
:func:`common.numpy_to_torch_state`, and compares logits on a fixed
seeded batch of token ids. This is the check tranche 3's port was
missing: parameter-count parity alone does not prove the two models
compute the same function.

Usage (from the project root, inside .venv-torch):
    .venv-torch/bin/python pytorch_port/parity_check.py \
        --numpy-checkpoint artifacts/tranche3/best \
        --out artifacts/tranche4/parity.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "pytorch_port"))

from common import numpy_to_torch_state  # noqa: E402
from freedback_llm.checkpoint import load_checkpoint  # noqa: E402
from model_torch import FreedbackLMTorch  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--numpy-checkpoint", default="artifacts/tranche3/best")
    parser.add_argument("--out", default="artifacts/tranche4/parity.json")
    parser.add_argument("--seq-len", type=int, default=48)
    args = parser.parse_args()

    numpy_model, _, meta = load_checkpoint(args.numpy_checkpoint)
    config = numpy_model.config
    torch_model = FreedbackLMTorch(config, seed=1)
    state = numpy_to_torch_state(numpy_model.state_dict())
    missing, unexpected = torch_model.load_state_dict(state, strict=False), None
    own = set(torch_model.state_dict())
    mapped = set(state)
    result = {
        "numpy_checkpoint": str(args.numpy_checkpoint),
        "numpy_step": meta.get("step"),
        "parameter_count_numpy": numpy_model.parameter_count(),
        "parameter_count_torch": torch_model.parameter_count(),
        "parameter_names_match": own == mapped,
        "names_only_in_torch": sorted(own - mapped),
        "names_only_in_numpy_map": sorted(mapped - own),
    }
    if own != mapped:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, indent=2))
        return 1

    rng = np.random.default_rng(20261220)
    ids = rng.integers(0, config.vocab_size, size=(2, args.seq_len)).astype(np.int64)
    with np.errstate(all="ignore"):
        from freedback_llm.autograd import no_grad

        with no_grad():
            numpy_logits = numpy_model(ids).data
    torch_model.eval()
    with torch.no_grad():
        torch_logits = torch_model(torch.from_numpy(ids)).numpy()
    diff = np.abs(numpy_logits - torch_logits)
    result.update({
        "batch_shape": list(ids.shape),
        "logits_max_abs_diff": float(diff.max()),
        "logits_mean_abs_diff": float(diff.mean()),
        "numpy_logits_mean": float(numpy_logits.mean()),
        "torch_logits_mean": float(torch_logits.mean()),
        "argmax_agreement_rate": float(
            (numpy_logits.argmax(-1) == torch_logits.argmax(-1)).mean()
        ),
    })
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
