"""SFT data formatting: one prompt format for training and inference.

    <bos><feedback>...<project_context>...<source>...<assistant>{json}<eos>

Role markers are inserted as special token ids, never parsed out of user
text.  Loss is computed on the completion and <eos> only, so the model is
trained to produce the structured answer, not to imitate client feedback.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Sequence

import numpy as np

from .tokenizer import ByteBPETokenizer


def load_dataset(path: str | Path) -> List[dict]:
    from .schema import validate_translate_output, validate_translate_request

    rows = []
    for line_number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        if set(row) != {"id", "split", "input", "output"}:
            raise ValueError(f"{path}:{line_number}: expected id/split/input/output, got {sorted(row)}")
        if row["split"] not in ("train", "dev", "heldout"):
            raise ValueError(f"{path}:{line_number}: bad split {row['split']!r}")
        row["input"] = validate_translate_request(row["input"])
        row["output"] = validate_translate_output(row["output"])
        rows.append(row)
    ids = [r["id"] for r in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate dataset ids")
    return rows


def split_rows(rows: Sequence[dict], split: str) -> List[dict]:
    return [r for r in rows if r["split"] == split]


def prompt_ids(tokenizer: ByteBPETokenizer, request: Dict[str, str]) -> List[int]:
    ids = [tokenizer.special("<bos>"), tokenizer.special("<feedback>")]
    ids += tokenizer.encode(request["feedback"])
    ids.append(tokenizer.special("<project_context>"))
    ids += tokenizer.encode(request.get("project_context", ""))
    ids.append(tokenizer.special("<source>"))
    ids += tokenizer.encode(request.get("source", ""))
    ids.append(tokenizer.special("<assistant>"))
    return ids


def completion_text(output: dict) -> str:
    return json.dumps(output, ensure_ascii=False, separators=(",", ":"))


def encode_example(tokenizer: ByteBPETokenizer, row: dict, context_length: int) -> dict:
    prompt = prompt_ids(tokenizer, row["input"])
    completion = tokenizer.encode(completion_text(row["output"])) + [tokenizer.special("<eos>")]
    ids = prompt + completion
    if len(ids) - 1 > context_length:
        raise ValueError(
            f"example {row['id']} is {len(ids) - 1} tokens, over context_length {context_length}; "
            "raise the context or shorten the example, silent truncation would teach broken JSON"
        )
    # targets[i] is ids[i+1]; it is supervised when ids[i+1] is completion.
    weights = [1.0 if (i + 1) >= len(prompt) else 0.0 for i in range(len(ids) - 1)]
    return {
        "id": row["id"],
        "input_ids": ids[:-1],
        "targets": ids[1:],
        "weights": weights,
        "prompt_length": len(prompt),
        "completion_length": len(completion),
    }


def collate(examples: Sequence[dict], pad_id: int) -> Dict[str, np.ndarray]:
    width = max(len(e["input_ids"]) for e in examples)
    batch = len(examples)
    input_ids = np.full((batch, width), pad_id, dtype=np.int64)
    targets = np.full((batch, width), pad_id, dtype=np.int64)
    weights = np.zeros((batch, width), dtype=np.float32)
    for i, example in enumerate(examples):
        n = len(example["input_ids"])
        input_ids[i, :n] = example["input_ids"]
        targets[i, :n] = example["targets"]
        weights[i, :n] = example["weights"]
    return {"input_ids": input_ids, "targets": targets, "weights": weights}
