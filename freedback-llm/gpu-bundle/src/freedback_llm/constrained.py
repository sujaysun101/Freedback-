"""Schema-constrained decoding for the Freedback translate contract.

Tranche 3's diagnosis: the model spreads probability well (loss fell)
but greedy generation still breaks the JSON format, because nothing
stops it from emitting a structurally impossible token. This module is
the fix at the decoding layer. It is a byte-level automaton for exactly
the output grammar that :mod:`freedback_llm.schema` validates and that
:func:`freedback_llm.data.completion_text` serializes:

    {"summary": STR+, "intent": STR+, "confidence": NUM(0..1),
     "tasks": [TASK, ...at least one],
     "missing_information": [STR*, ...],
     "suggested_client_reply": STR+}

    TASK = {"title": STR+, "description": STR+, "type": STR+,
            "priority": "low"|"medium"|"high"|"urgent",
            "acceptance_criteria": [STR*, ...],
            "clarifying_questions": [STR*, ...]}

(STR+ = non-empty JSON string, STR* = possibly empty list of non-empty
strings, keys always in this order, separators exactly "," and ":".)

The machine consumes one byte at a time. ``feed`` returns False the
moment a byte cannot extend any valid document, so a decoder can mask
every token whose bytes would kill the machine: malformed structure
becomes un-emittable by construction. The machine constrains FORMAT
only. It never chooses, inserts, or repairs content: string contents,
numbers within range, task counts, and every word are still the
model's. An output produced under the constraint can still be wrong,
vague, or useless; it just cannot be malformed.

The machine works on bytes, not characters, so it is tokenizer
agnostic: any byte-level tokenizer (this project's BPE included) can
be masked with it, and multi-byte UTF-8 inside strings is handled
exactly, because UTF-8 continuation and lead bytes are all >= 0x20 and
never collide with the ASCII structural bytes.
"""

from __future__ import annotations

from typing import List, Optional, Sequence

from .schema import PRIORITIES

__all__ = ["SchemaConstraint", "allowed_token_ids", "constrain_logits"]

_QUOTE = 0x22        # "
_BACKSLASH = 0x5C    # \
_COMMA = 0x2C        # ,
_LBRACKET = 0x5B     # [
_RBRACKET = 0x5D     # ]
_LBRACE = 0x7B       # {
_RBRACE = 0x7D       # }
_ESCAPES = frozenset(b'"\\/bfnrt')
_HEX = frozenset(b"0123456789abcdefABCDEF")


def _lit(text: str) -> list:
    return ["lit", text.encode("utf-8"), 0]


def _string(min_len: int = 1, enum: Optional[Sequence[str]] = None) -> list:
    # phase: 0 = expect opening quote, 1 = content, 2 = escape, 3 = \u hex
    return ["str", min_len,
            tuple(e.encode("utf-8") for e in enum) if enum else None,
            0, bytearray(), 0, 0]


def _number() -> list:
    return ["num", 0]


def _string_array() -> list:
    # phase: 0 = expect '[', 1 = expect item or ']', 2 = after item,
    #        3 = expect item (after comma)
    return ["strarray", 0]


def _tasks_array() -> list:
    # phase: 0 = expect '[', 1 = expect first task, 2 = after a task,
    #        3 = expect another task (after comma)
    return ["tasks", 0]


def _task_frames() -> List[list]:
    """Frames for one task object, top of stack first."""
    return [
        _lit('{"title":'),
        _string(1),
        _lit(',"description":'),
        _string(1),
        _lit(',"type":'),
        _string(1),
        _lit(',"priority":'),
        _string(1, enum=PRIORITIES),
        _lit(',"acceptance_criteria":'),
        _string_array(),
        _lit(',"clarifying_questions":'),
        _string_array(),
        _lit("}"),
    ]


def _root_frames() -> List[list]:
    """Frames for the whole document, top of stack first."""
    return [
        _lit('{"summary":'),
        _string(1),
        _lit(',"intent":'),
        _string(1),
        _lit(',"confidence":'),
        _number(),
        _lit(',"tasks":'),
        _tasks_array(),
        _lit(',"missing_information":'),
        _string_array(),
        _lit(',"suggested_client_reply":'),
        _string(1),
        _lit("}"),
    ]


class SchemaConstraint:
    """Incremental byte automaton for the translate output grammar.

    Feed bytes with :meth:`feed_bytes`. A return of False means the
    text is dead: no completion of it can validate. :meth:`is_complete`
    is True exactly when a full document has been fed and generation
    should stop (the model's next token must be <eos>).
    """

    def __init__(self) -> None:
        self._stack: List[list] = list(reversed(_root_frames()))

    # -- state handling ------------------------------------------------
    def clone(self) -> "SchemaConstraint":
        other = SchemaConstraint.__new__(SchemaConstraint)
        stack = []
        for frame in self._stack:
            copied = list(frame)
            if frame[0] == "str":
                copied[4] = bytearray(frame[4])
            stack.append(copied)
        other._stack = stack
        return other

    def is_complete(self) -> bool:
        return not self._stack

    # -- feeding --------------------------------------------------------
    def feed_bytes(self, data: bytes) -> bool:
        for byte in data:
            if not self._feed_byte(byte):
                return False
        return True

    def feed_text(self, text: str) -> bool:
        return self.feed_bytes(text.encode("utf-8"))

    def _feed_byte(self, byte: int) -> bool:
        # Frames may transform the stack without consuming the byte
        # (arrays pushing an item frame, the number frame popping so
        # the following literal can take its comma). Loop until some
        # frame consumes the byte or the byte proves impossible.
        while True:
            if not self._stack:
                return False
            frame = self._stack[-1]
            kind = frame[0]
            if kind == "lit":
                if byte != frame[1][frame[2]]:
                    return False
                frame[2] += 1
                if frame[2] == len(frame[1]):
                    self._stack.pop()
                return True
            if kind == "str":
                return self._feed_string(frame, byte)
            if kind == "num":
                if self._feed_number(frame, byte):
                    return True
                # The number ended before this byte: pop and let the
                # next frame (the `,"tasks":` literal) try to take it.
                self._stack.pop()
                continue
            if kind == "strarray":
                phase = frame[1]
                if phase == 0:
                    if byte != _LBRACKET:
                        return False
                    frame[1] = 1
                    return True
                if phase == 1:
                    if byte == _RBRACKET:
                        self._stack.pop()
                        return True
                    if byte == _QUOTE:
                        frame[1] = 2
                        self._stack.append(_string(1))
                        continue
                    return False
                if phase == 2:
                    if byte == _COMMA:
                        frame[1] = 3
                        return True
                    if byte == _RBRACKET:
                        self._stack.pop()
                        return True
                    return False
                # phase 3: an item must follow a comma
                if byte == _QUOTE:
                    frame[1] = 2
                    self._stack.append(_string(1))
                    continue
                return False
            if kind == "tasks":
                phase = frame[1]
                if phase == 0:
                    if byte != _LBRACKET:
                        return False
                    frame[1] = 1
                    return True
                if phase == 1 or phase == 3:
                    if byte == _LBRACE:
                        frame[1] = 2
                        self._stack.extend(reversed(_task_frames()))
                        continue
                    return False
                # phase 2: after a task, comma or closing bracket
                if byte == _COMMA:
                    frame[1] = 3
                    return True
                if byte == _RBRACKET:
                    self._stack.pop()
                    return True
                return False
            raise AssertionError(f"unknown frame kind {kind!r}")

    def _feed_string(self, frame: list, byte: int) -> bool:
        # frame: ["str", min_len, enum, phase, buf, length, hex_left]
        phase = frame[3]
        if phase == 0:
            if byte != _QUOTE:
                return False
            frame[3] = 1
            return True
        if phase == 2:  # just saw a backslash
            if byte in _ESCAPES:
                frame[3] = 1
                frame[5] += 1
                if frame[2] is not None:
                    frame[4].append(byte)
                    if not self._enum_alive(frame):
                        return False
                return True
            if byte == 0x75:  # 'u'
                frame[3] = 3
                frame[6] = 4
                frame[5] += 1
                if frame[2] is not None:
                    frame[4].append(byte)
                    if not self._enum_alive(frame):
                        return False
                return True
            return False
        if phase == 3:  # inside \uXXXX
            if byte not in _HEX:
                return False
            frame[6] -= 1
            frame[5] += 1
            if frame[2] is not None:
                frame[4].append(byte)
                if not self._enum_alive(frame):
                    return False
            if frame[6] == 0:
                frame[3] = 1
            return True
        # phase 1: ordinary content
        if byte == _BACKSLASH:
            frame[3] = 2
            if frame[2] is not None:
                frame[4].append(byte)
                if not self._enum_alive(frame):
                    return False
            return True
        if byte == _QUOTE:
            if frame[5] < frame[1]:
                return False  # string would be empty where content is required
            if frame[2] is not None and bytes(frame[4]) not in frame[2]:
                return False  # enum string must match an option exactly
            self._stack.pop()
            return True
        if byte < 0x20:
            return False  # raw control bytes are not valid JSON string content
        frame[5] += 1
        if frame[2] is not None:
            frame[4].append(byte)
            if not self._enum_alive(frame):
                return False
        return True

    @staticmethod
    def _enum_alive(frame: list) -> bool:
        content = bytes(frame[4])
        return any(option.startswith(content) for option in frame[2])

    def _feed_number(self, frame: list, byte: int) -> bool:
        """Confidence grammar: 0 | 0.<digits> | 1 | 1.<zeros>.

        Returns True when the byte was consumed by the number. Returns
        False when the number is finished and the byte belongs to the
        following frame; the caller pops and re-dispatches. A byte that
        is neither a valid continuation nor the terminator also returns
        False here, and the re-dispatch then fails on the literal,
        which is what makes it dead overall.
        """
        state = frame[1]
        digit = 0x30 <= byte <= 0x39
        if state == 0:
            if byte == 0x30:  # 0
                frame[1] = 1
                return True
            if byte == 0x31:  # 1
                frame[1] = 4
                return True
            return False
        if state == 1:  # after 0
            if byte == 0x2E:  # .
                frame[1] = 2
                return True
            return False
        if state == 2:  # after 0.
            if digit:
                frame[1] = 3
                return True
            return False
        if state == 3:  # fraction digits of 0.xxx
            if digit:
                return True
            return False
        if state == 4:  # after 1
            if byte == 0x2E:
                frame[1] = 5
                return True
            return False
        if state == 5:  # after 1.
            if byte == 0x30:
                frame[1] = 6
                return True
            return False
        # state 6: zeros of 1.000
        if byte == 0x30:
            return True
        return False


def allowed_first_bytes(machine: SchemaConstraint) -> set:
    """Bytes that can legally come next, by single-byte probing."""
    allowed = set()
    for byte in range(256):
        probe = machine.clone()
        if probe._feed_byte(byte):
            allowed.add(byte)
    return allowed


def allowed_token_ids(machine: SchemaConstraint, token_bytes: Sequence[bytes],
                      first_byte: int = 0) -> List[int]:
    """Ids (offset by ``first_byte``) whose bytes keep the machine alive.

    ``token_bytes[i]`` is the byte string of token id ``first_byte + i``.
    Two-stage: a token whose first byte cannot come next is rejected
    without a full feed, which keeps structural positions fast even at
    a 16k vocabulary.
    """
    allowed_first = allowed_first_bytes(machine)
    allowed: List[int] = []
    for offset, data in enumerate(token_bytes):
        if not data or data[0] not in allowed_first:
            continue
        probe = machine.clone()
        if probe.feed_bytes(data):
            allowed.append(first_byte + offset)
    return allowed


def constrain_logits(logits, machine: SchemaConstraint, token_bytes: Sequence[bytes],
                     first_byte: int = 0, floor: float = -1e9):
    """Return a masked copy of a 1-D logits array (NumPy or torch).

    Every token that would kill the machine is set to ``floor``. The
    caller keeps control of sampling; this only removes the impossible.
    Works on anything with NumPy-style fancy indexing semantics for the
    NumPy path; the torch path passes a tensor and gets a tensor back
    (handled by duck typing on ``clone``/index assignment).
    """
    allowed = allowed_token_ids(machine, token_bytes, first_byte)
    if hasattr(logits, "clone"):  # torch tensor
        masked = logits.clone()
        mask = _mask_for(masked, allowed, first_byte, len(token_bytes))
        masked[mask] = floor
        return masked
    import numpy as np

    masked = np.array(logits, copy=True)
    keep = np.zeros(len(token_bytes), dtype=bool)
    for token_id in allowed:
        keep[token_id - first_byte] = True
    masked[first_byte:first_byte + len(token_bytes)] = np.where(
        keep, masked[first_byte:first_byte + len(token_bytes)], floor
    )
    return masked


def _mask_for(tensor, allowed: List[int], first_byte: int, width: int):
    import torch

    mask = torch.ones(width, dtype=torch.bool, device=tensor.device)
    if allowed:
        idx = torch.tensor([a - first_byte for a in allowed], dtype=torch.long,
                           device=tensor.device)
        mask[idx] = False
    full = torch.zeros(tensor.shape[0], dtype=torch.bool, device=tensor.device)
    full[first_byte:first_byte + width] = mask
    return full
