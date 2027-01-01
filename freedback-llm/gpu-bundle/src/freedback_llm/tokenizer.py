"""Trainable byte-level BPE tokenizer, written from scratch.

Byte-level means any UTF-8 text round-trips exactly, with no unknown
tokens.  Special tokens occupy the first ids and are never produced by
encoding ordinary user text, so feedback text cannot spoof a role marker;
prompt assembly inserts special ids explicitly (see ``data.py``).
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Dict, Iterable, List, Sequence, Tuple

SPECIAL_TOKENS = [
    "<pad>",
    "<bos>",
    "<eos>",
    "<feedback>",
    "<project_context>",
    "<source>",
    "<assistant>",
]


class ByteBPETokenizer:
    def __init__(self, merges: Sequence[Tuple[int, int]] = (), special_tokens=SPECIAL_TOKENS):
        self.special_tokens = list(special_tokens)
        self.special_id = {name: i for i, name in enumerate(self.special_tokens)}
        self.byte_offset = len(self.special_tokens)
        self.merges: List[Tuple[int, int]] = [tuple(m) for m in merges]  # type: ignore[assignment]
        self._rebuild()

    def _rebuild(self) -> None:
        self.id_to_bytes: Dict[int, bytes] = {
            self.byte_offset + b: bytes([b]) for b in range(256)
        }
        self.merge_rank: Dict[Tuple[int, int], int] = {}
        next_id = self.byte_offset + 256
        for rank, (a, b) in enumerate(self.merges):
            self.merge_rank[(a, b)] = rank
            self.id_to_bytes[next_id] = self.id_to_bytes[a] + self.id_to_bytes[b]
            next_id += 1
        self.vocab_size = next_id

    # -- training -------------------------------------------------------
    @classmethod
    def train(cls, texts: Iterable[str], vocab_size: int, min_pair_count: int = 2) -> "ByteBPETokenizer":
        tok = cls()
        if vocab_size < tok.vocab_size:
            raise ValueError(f"vocab_size must be at least {tok.vocab_size}")
        sequences = [[tok.byte_offset + b for b in text.encode("utf-8")] for text in texts if text]
        merges: List[Tuple[int, int]] = []
        next_id = tok.vocab_size
        while next_id < vocab_size:
            counts: Counter = Counter()
            for seq in sequences:
                counts.update(zip(seq, seq[1:]))
            if not counts:
                break
            # Deterministic: most frequent, then lowest pair on ties.
            pair, count = min(counts.items(), key=lambda kv: (-kv[1], kv[0]))
            if count < min_pair_count:
                break
            merges.append(pair)
            sequences = [cls._apply_merge(seq, pair, next_id) for seq in sequences]
            next_id += 1
        return cls(merges=merges)

    @staticmethod
    def _apply_merge(seq: List[int], pair: Tuple[int, int], new_id: int) -> List[int]:
        out: List[int] = []
        i = 0
        while i < len(seq):
            if i + 1 < len(seq) and (seq[i], seq[i + 1]) == pair:
                out.append(new_id)
                i += 2
            else:
                out.append(seq[i])
                i += 1
        return out

    # -- encode / decode ------------------------------------------------
    def encode(self, text: str) -> List[int]:
        """Encode ordinary text.  Special-token strings stay ordinary bytes."""
        ids = [self.byte_offset + b for b in text.encode("utf-8")]
        while len(ids) >= 2:
            ranked = [
                (self.merge_rank[pair], pair)
                for pair in zip(ids, ids[1:])
                if pair in self.merge_rank
            ]
            if not ranked:
                break
            rank, pair = min(ranked)
            ids = self._apply_merge(ids, pair, self.byte_offset + 256 + rank)
        return ids

    def decode(self, ids: Iterable[int], skip_special: bool = True) -> str:
        chunks: List[bytes] = []
        for token_id in ids:
            token_id = int(token_id)
            if token_id < self.byte_offset:
                if not skip_special:
                    chunks.append(self.special_tokens[token_id].encode("utf-8"))
                continue
            chunks.append(self.id_to_bytes.get(token_id, b""))
        return b"".join(chunks).decode("utf-8", errors="replace")

    def special(self, name: str) -> int:
        return self.special_id[name]

    # -- persistence ----------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "type": "byte_bpe",
            "special_tokens": self.special_tokens,
            "merges": [list(m) for m in self.merges],
            "vocab_size": self.vocab_size,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ByteBPETokenizer":
        tok = cls(merges=[tuple(m) for m in data["merges"]], special_tokens=data["special_tokens"])
        if "vocab_size" in data and data["vocab_size"] != tok.vocab_size:
            raise ValueError("tokenizer vocab_size does not match its merges")
        return tok

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "ByteBPETokenizer":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
