"""Checkpoint selection by recorded held-out loss.

The Dec 20, 2026 end-to-end run found the trap this prevents: a
training run directory holds more than one checkpoint, and the obvious
pick (the last one written) is not the best one. Tranche 3's run
stopped at step 400, but early stopping had snapshotted step 200 with
seed held-out loss 4.756 against step 400's 5.023. Serving "last"
silently serves the worse model.

Selection rule: among checkpoint directories under a root, rank by the
held-out loss recorded in that checkpoint's eval file and pick the
lowest. Two eval file shapes are recognized, because the project has
two evaluators:

- NumPy evals (``scripts/evaluate.py``): ``{"heldout": {"loss": x}}``
  where heldout is the original seed held-out set;
- Torch evals (``pytorch_port/evaluate_torch.py`` and the tranche 5
  bundle's ``run_eval.py``): ``{"loss": {"seed_heldout": {"loss": x}}}``.

Placement differs too: the NumPy evaluator writes ``eval.json`` inside
the checkpoint directory, while the torch evaluator writes it beside
the checkpoint (in the run root). A beside-the-checkpoint eval file is
used only when its own ``checkpoint`` field names this checkpoint
directory; an eval file that names a different checkpoint is never
borrowed.

A checkpoint with no ``eval.json`` held-out loss is *unranked*: it is
listed, with the reason, and never selected. A training log's best
loss is deliberately NOT used as a ranking source: a run's
``training_log.json`` records the run's best loss, which belongs to
the best checkpoint, so reading it from a sibling directory (for
example the run root, which holds the final step's weights) would
attribute the best loss to the wrong checkpoint.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

__all__ = [
    "CheckpointCandidate",
    "NoRankedCheckpoint",
    "list_candidates",
    "read_heldout_loss",
    "select_best_checkpoint",
]


class NoRankedCheckpoint(Exception):
    """No checkpoint under the root has a recorded held-out loss."""


@dataclass
class CheckpointCandidate:
    path: Path
    step: Optional[int]
    heldout_loss: Optional[float]
    loss_source: Optional[str]  # eval.json key path the loss came from
    production_ready: bool = False

    @property
    def ranked(self) -> bool:
        return self.heldout_loss is not None

    def describe(self) -> str:
        loss = f"{self.heldout_loss:.4f}" if self.ranked else "unranked (no eval.json held-out loss)"
        return f"{self.path} step={self.step} seed_heldout_loss={loss}"


def _is_checkpoint_dir(path: Path) -> bool:
    return (path / "checkpoint.json").is_file() and (
        (path / "checkpoint.npz").is_file() or (path / "checkpoint.pt").is_file()
    )


def _loss_from_eval(data: dict) -> tuple[Optional[float], Optional[str]]:
    heldout = data.get("heldout")
    if isinstance(heldout, dict) and isinstance(heldout.get("loss"), (int, float)):
        return float(heldout["loss"]), "heldout.loss"
    losses = data.get("loss")
    if isinstance(losses, dict):
        seed = losses.get("seed_heldout")
        if isinstance(seed, dict) and isinstance(seed.get("loss"), (int, float)):
            return float(seed["loss"]), "loss.seed_heldout.loss"
    return None, None


def _load_json(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def read_heldout_loss(checkpoint_dir: Path) -> tuple[Optional[float], Optional[str]]:
    """The held-out loss recorded for one checkpoint, or (None, None).

    Looks first at ``<checkpoint>/eval.json``, then at the eval file
    beside the checkpoint (``<parent>/eval.json``), which is used only
    when its ``checkpoint`` field names this directory.
    """
    checkpoint_dir = Path(checkpoint_dir)
    own = checkpoint_dir / "eval.json"
    if own.is_file():
        data = _load_json(own)
        if data is not None:
            loss, key = _loss_from_eval(data)
            if loss is not None:
                return loss, f"eval.json:{key}"
    beside = checkpoint_dir.parent / "eval.json"
    if beside.is_file() and beside != own:
        data = _load_json(beside)
        if data is not None:
            named = data.get("checkpoint")
            if isinstance(named, str):
                named_path = Path(named)
                # The recorded path was written relative to wherever
                # the evaluator ran, so match on the trailing parts:
                # the checkpoint dir name, and its parent dir name
                # when the recorded path has one.
                if named_path.name == checkpoint_dir.name and (
                    named_path.parent.name in ("", checkpoint_dir.parent.name)
                ):
                    loss, key = _loss_from_eval(data)
                    if loss is not None:
                        return loss, f"parent eval.json:{key}"
    return None, None


def _candidate(path: Path) -> CheckpointCandidate:
    meta = {}
    try:
        meta = json.loads((path / "checkpoint.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass
    loss, source = read_heldout_loss(path)
    return CheckpointCandidate(
        path=path,
        step=meta.get("step"),
        heldout_loss=loss,
        loss_source=source,
        production_ready=bool(meta.get("production_ready", False)),
    )


def list_candidates(root: Path) -> List[CheckpointCandidate]:
    """All checkpoint directories at ``root`` or one level below it."""
    root = Path(root)
    found: List[CheckpointCandidate] = []
    if _is_checkpoint_dir(root):
        found.append(_candidate(root))
    if root.is_dir():
        for child in sorted(root.iterdir()):
            if child.is_dir() and _is_checkpoint_dir(child):
                found.append(_candidate(child))
    return found


def select_best_checkpoint(root: Path) -> CheckpointCandidate:
    """The ranked candidate with the lowest recorded held-out loss."""
    candidates = list_candidates(root)
    ranked = [c for c in candidates if c.ranked]
    if not ranked:
        listing = "; ".join(c.describe() for c in candidates) or "no checkpoint directories found"
        raise NoRankedCheckpoint(
            f"no checkpoint under {root} has a recorded held-out loss: {listing}"
        )
    return min(ranked, key=lambda c: c.heldout_loss)
