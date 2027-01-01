"""Adaptive generation budgets for schema-constrained decoding.

Tranche 4's honest limit: the schema constraint guarantees that a
*completed* generation is valid contract JSON, but it cannot guarantee
completion inside a fixed token budget. At the standard 192-token eval
budget the smoke model's constrained generations were valid prefixes
that rambled inside a string and hit the cap mid-document, so the
parseable rate read 0.0 even though the same generation completes at a
512-token budget (artifacts/tranche4/completion_probe.json). A fixed
budget conflates "the model cannot finish" with "the budget was too
small", and silently returning the truncated prefix makes the failure
look like a parse problem downstream.

This module is the budget policy for the fix, used by the generation
loops in :mod:`freedback_llm.generation` and
``pytorch_port/inference_torch.py``:

- Generation starts at ``initial_tokens``.
- When the budget is exhausted and a schema automaton is active and
  the document is not complete, the budget grows by ``growth_factor``
  (rounded up) and generation continues in the same loop, so the
  automaton state and the sampled prefix are preserved exactly.
- Growth stops at ``hard_cap_tokens``. If the document is still
  incomplete there, generation stops with ``stop_reason == "hard_cap"``
  and the inference layer raises :class:`GenerationBudgetExceeded`,
  whose message names the cap. Nothing truncated is ever dressed up as
  a completed answer, and no fallback output is substituted.

The policy applies only to constrained generation: the automaton's
terminal state is what "needs more room" means. Unconstrained
generation keeps the exact legacy fixed-budget behavior.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import List, Optional

__all__ = [
    "AdaptiveBudget",
    "GenerationBudgetExceeded",
    "GenerationOutcome",
]


class GenerationBudgetExceeded(Exception):
    """A constrained generation hit the adaptive hard cap incomplete.

    Carries the cap and the token count so callers and tests can name
    the limit that was hit instead of guessing from a truncated string.
    """

    def __init__(self, cap_tokens: int, tokens_used: int):
        self.cap_tokens = cap_tokens
        self.tokens_used = tokens_used
        super().__init__(
            f"constrained generation did not complete within the "
            f"adaptive budget hard cap of {cap_tokens} tokens "
            f"({tokens_used} tokens generated); no truncated output "
            f"was substituted"
        )


@dataclass(frozen=True)
class AdaptiveBudget:
    """Escalating token budget for one constrained generation.

    ``initial_tokens`` is where generation starts (the historical fixed
    budget, 192, is the default). Each exhaustion grows the budget by
    ``growth_factor``, never past ``hard_cap_tokens``.
    """

    initial_tokens: int = 192
    growth_factor: float = 2.0
    hard_cap_tokens: int = 1024

    def __post_init__(self) -> None:
        if self.initial_tokens < 1:
            raise ValueError("initial_tokens must be at least 1")
        if self.hard_cap_tokens < self.initial_tokens:
            raise ValueError("hard_cap_tokens must be >= initial_tokens")
        if self.growth_factor <= 1.0:
            raise ValueError("growth_factor must be greater than 1.0")

    def budgets(self) -> List[int]:
        """The full escalation sequence, ending at the hard cap."""
        sequence = [self.initial_tokens]
        while sequence[-1] < self.hard_cap_tokens:
            sequence.append(self.next_after(sequence[-1]))
        return sequence

    def next_after(self, current: int) -> Optional[int]:
        """The budget to grow to from ``current``, or None at the cap."""
        if current >= self.hard_cap_tokens:
            return None
        grown = int(math.ceil(current * self.growth_factor))
        return min(grown, self.hard_cap_tokens)


@dataclass
class GenerationOutcome:
    """What one generation did, including why it stopped.

    ``stop_reason`` is one of:

    - ``"schema_complete"``: the automaton reached its terminal state
      (only possible for constrained generation);
    - ``"eos"``: the model emitted <eos>;
    - ``"budget"``: the fixed budget ran out (legacy behavior, or an
      unconstrained generation under a policy);
    - ``"hard_cap"``: the adaptive hard cap ran out with the document
      still incomplete;
    - ``"context"``: the context window filled up.
    """

    ids: List[int] = field(default_factory=list)
    stop_reason: str = "budget"
    budgets_tried: List[int] = field(default_factory=list)
    cap_tokens: Optional[int] = None

    @property
    def tokens_used(self) -> int:
        return len(self.ids)

    @property
    def completed(self) -> bool:
        return self.stop_reason == "schema_complete"
