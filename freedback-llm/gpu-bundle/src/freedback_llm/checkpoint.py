"""Checkpoint save/load: weights, AdamW state, step, and honest metadata."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, Optional, Tuple

import numpy as np

from .config import ModelConfig
from .model import FreedbackLM

FORMAT_VERSION = 1


def save_checkpoint(
    directory: str | Path,
    model: FreedbackLM,
    optimizer_state: Optional[dict],
    step: int,
    metadata: Optional[dict] = None,
) -> Path:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    arrays: Dict[str, np.ndarray] = {f"param::{k}": v for k, v in model.state_dict().items()}
    if optimizer_state:
        for name, value in optimizer_state.get("m", {}).items():
            arrays[f"adam_m::{name}"] = value
        for name, value in optimizer_state.get("v", {}).items():
            arrays[f"adam_v::{name}"] = value
    tmp = directory / "checkpoint.tmp.npz"
    np.savez(tmp, **arrays)
    os.replace(tmp, directory / "checkpoint.npz")
    meta = {
        "format_version": FORMAT_VERSION,
        "step": int(step),
        "model_config": model.config.to_dict(),
        "parameter_count": model.parameter_count(),
        "optimizer_step": int(optimizer_state["step"]) if optimizer_state else None,
        **(metadata or {}),
    }
    tmp_json = directory / "checkpoint.tmp.json"
    tmp_json.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_json, directory / "checkpoint.json")
    return directory


def load_checkpoint(directory: str | Path) -> Tuple[FreedbackLM, Optional[dict], dict]:
    directory = Path(directory)
    meta = json.loads((directory / "checkpoint.json").read_text(encoding="utf-8"))
    if meta.get("format_version") != FORMAT_VERSION:
        raise ValueError(f"unsupported checkpoint format {meta.get('format_version')!r}")
    model = FreedbackLM(ModelConfig.from_dict(meta["model_config"]))
    with np.load(directory / "checkpoint.npz") as archive:
        arrays = {key: archive[key] for key in archive.files}
    model.load_state_dict({k.split("::", 1)[1]: v for k, v in arrays.items() if k.startswith("param::")})
    optimizer_state = None
    if meta.get("optimizer_step") is not None:
        optimizer_state = {
            "step": int(meta["optimizer_step"]),
            "m": {k.split("::", 1)[1]: v for k, v in arrays.items() if k.startswith("adam_m::")},
            "v": {k.split("::", 1)[1]: v for k, v in arrays.items() if k.startswith("adam_v::")},
        }
    return model, optimizer_state, meta
