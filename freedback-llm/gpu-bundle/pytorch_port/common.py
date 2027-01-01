"""Shared PyTorch-backend plumbing: checkpoints, weight mapping, loss.

The torch checkpoint format lives next to the NumPy one and never
pretends to be it: a directory with ``checkpoint.pt`` (state dict,
optimizer state, step), ``checkpoint.json`` (metadata with
``format_version: 2`` and ``backend: "torch-cpu"``), and
``tokenizer.json``. The NumPy checkpoint loader refuses it, and this
loader refuses NumPy checkpoints, so a backend mix-up fails loudly
instead of silently loading wrong weights.

The module is config-driven on purpose: nothing here knows about
Freedback-specific sizes, so the same code trains any config the
project defines. That is the reusable-infrastructure point of the
exercise.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import torch
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "pytorch_port"))

from freedback_llm.config import ModelConfig  # noqa: E402
from model_torch import FreedbackLMTorch  # noqa: E402

FORMAT_VERSION = 2


def numpy_to_torch_state(numpy_state: dict) -> dict:
    """Map a NumPy FreedbackLM state_dict to torch parameter tensors.

    NumPy linear layers store weights as (in, out) and compute
    ``x @ W``; ``nn.Linear`` stores (out, in) and computes
    ``x @ W.T``. Every projection therefore transposes. Embeddings and
    norm weights share orientation and copy directly.
    """
    import numpy as np

    out: dict[str, torch.Tensor] = {}

    def put(torch_name: str, array, transpose: bool = False) -> None:
        value = np.asarray(array, dtype=np.float32)
        if transpose:
            value = value.T.copy()
        out[torch_name] = torch.from_numpy(value)

    for name, array in numpy_state.items():
        if name == "token_embedding":
            put("token_embedding.weight", array)
        elif name == "final_norm":
            put("final_norm.weight", array)
        elif name == "output_head":
            put("output_head.weight", array, transpose=True)
        elif name.startswith("layers."):
            _, index, rest = name.split(".", 2)
            prefix = f"layers.{index}."
            if rest == "attn_norm":
                put(prefix + "attn_norm.weight", array)
            elif rest == "mlp_norm":
                put(prefix + "mlp_norm.weight", array)
            elif rest.startswith("attn."):
                put(prefix + rest.split(".", 1)[1] + ".weight", array, transpose=True)
            elif rest.startswith("mlp."):
                put(prefix + rest.split(".", 1)[1] + ".weight", array, transpose=True)
            else:
                raise ValueError(f"unmapped NumPy parameter {name!r}")
        else:
            raise ValueError(f"unmapped NumPy parameter {name!r}")
    return out


def save_torch_checkpoint(directory, model: FreedbackLMTorch, optimizer, step: int,
                          metadata: dict) -> Path:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "state_dict": model.state_dict(),
        "optimizer": optimizer.state_dict() if optimizer is not None else None,
        "step": int(step),
    }
    tmp = directory / "checkpoint.tmp.pt"
    torch.save(payload, tmp)
    tmp.replace(directory / "checkpoint.pt")
    meta = {
        "format_version": FORMAT_VERSION,
        "backend": "torch-cpu",
        "step": int(step),
        "model_config": model.config.to_dict(),
        "parameter_count": model.parameter_count(),
        "optimizer_step": int(step) if optimizer is not None else None,
        **metadata,
    }
    tmp_json = directory / "checkpoint.tmp.json"
    tmp_json.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    tmp_json.replace(directory / "checkpoint.json")
    return directory


def load_torch_checkpoint(directory):
    """Return (model, optimizer_payload_or_None, metadata)."""
    directory = Path(directory)
    meta = json.loads((directory / "checkpoint.json").read_text(encoding="utf-8"))
    if meta.get("format_version") != FORMAT_VERSION or meta.get("backend") != "torch-cpu":
        raise ValueError(
            f"not a torch checkpoint: format_version={meta.get('format_version')!r} "
            f"backend={meta.get('backend')!r}"
        )
    payload = torch.load(directory / "checkpoint.pt", map_location="cpu", weights_only=False)
    model = FreedbackLMTorch(ModelConfig.from_dict(meta["model_config"]),
                             seed=int(meta.get("init_seed", 20261216)))
    model.load_state_dict(payload["state_dict"])
    model.eval()
    return model, payload.get("optimizer"), meta


def weighted_loss(model: FreedbackLMTorch, batch: dict) -> torch.Tensor:
    """Weighted completion-only CE, identical in form to the NumPy loss."""
    input_ids = torch.from_numpy(batch["input_ids"])
    targets = torch.from_numpy(batch["targets"])
    weights = torch.from_numpy(batch["weights"])
    logits = model(input_ids)
    log_probs = F.log_softmax(logits.float(), dim=-1)
    picked = log_probs.gather(-1, targets.unsqueeze(-1)).squeeze(-1)
    return -(picked * weights).sum() / weights.sum()


def encode_fast(tokenizer, text: str) -> list[int]:
    """BPE encode identical to ``ByteBPETokenizer.encode``, far faster.

    The reference encoder rescans every adjacent pair after each
    merge round: O(rounds x length) with heavy per-round allocation,
    which made bulk corpus encoding the bottleneck of dev-config
    training (the 6,953-row encode did not finish in 7 minutes). This
    version keeps the tokens in a doubly linked list and the candidate
    pairs in a heap keyed by merge rank: repeatedly merge the globally
    lowest-rank adjacent pair, which is exactly the reference
    algorithm's round order (merging one occurrence of the minimum
    pair cannot create another occurrence of that same pair, because
    pairs containing the merged token were all learned later). The
    test suite pins token-for-token equality with the reference
    encoder on real corpus rows.
    """
    import heapq

    data = text.encode("utf-8")
    if not data:
        return []
    ranks = tokenizer.merge_rank
    byte_offset = tokenizer.byte_offset
    n = len(data)
    token = [byte_offset + b for b in data]
    left = [i - 1 for i in range(n)]
    right = [i + 1 for i in range(n)]
    right[n - 1] = -1
    alive = [True] * n
    heap: list[tuple[int, int, int]] = []

    def push(i: int) -> None:
        j = right[i]
        if j != -1:
            rank = ranks.get((token[i], token[j]))
            if rank is not None:
                heapq.heappush(heap, (rank, i, j))

    for i in range(n - 1):
        push(i)
    while heap:
        rank, i, j = heapq.heappop(heap)
        if not alive[i] or not alive[j] or right[i] != j:
            continue
        if ranks.get((token[i], token[j])) != rank:
            continue
        token[i] = byte_offset + 256 + rank
        alive[j] = False
        nxt = right[j]
        right[i] = nxt
        if nxt != -1:
            left[nxt] = i
        if left[i] != -1:
            push(left[i])
        push(i)
    out: list[int] = []
    i = 0
    while i != -1:
        out.append(token[i])
        i = right[i]
    return out


@torch.no_grad()
def evaluate_loss_torch(model: FreedbackLMTorch, examples, pad_id: int,
                        batch_size: int = 4) -> dict:
    """Token-weighted supervised loss over encoded examples."""
    import math

    from freedback_llm.data import collate

    if not examples:
        return {"loss": float("nan"), "perplexity": float("nan"), "supervised_tokens": 0}
    model.eval()
    total_loss, total_tokens = 0.0, 0.0
    for start in range(0, len(examples), batch_size):
        batch = collate(examples[start:start + batch_size], pad_id)
        tokens = float(batch["weights"].sum())
        total_loss += float(weighted_loss(model, batch).item()) * tokens
        total_tokens += tokens
    loss = total_loss / total_tokens
    return {"loss": loss, "perplexity": float(math.exp(min(loss, 50))),
            "supervised_tokens": int(total_tokens)}
