"""Single-flight serving wrapper with truthful health reporting.

The model service generates on CPU with no KV cache, so one request
takes tens of seconds to minutes (measured Dec 20, 2026: about 96 to
275 seconds per translate call, most of it generation). The shared
HTTP service is threaded, so without a guard two callers generate at
once, split the same small CPU, and both get slower with no signal
about why. This wrapper serializes generation behind one lock (the
model is a single loaded object; parallel generation was never real
parallelism on this hardware) and reports the queue state honestly:

- ``serving.generation_in_flight``: whether any generation call is
  in the service right now (one generating, any others queued on the
  lock), so a caller can see the service is busy, not dead;
- ``serving.requests_served``: generation calls completed since
  startup, whether they returned text or raised;
- ``serving.last_generation_ms`` / ``mean_generation_ms``: full call
  latency measured from real requests, so the latency expectation on
  /health is a measurement, not a guess;
- ``serving.latency_note``: the standing expectation in words.

The wrapper passes the wrapped inference's health through unchanged
otherwise, including ``production_ready`` exactly as the checkpoint
metadata states it (false for every checkpoint that exists today).
"""

from __future__ import annotations

import threading
import time
from typing import Any

__all__ = ["LockedInference"]

LATENCY_NOTE = (
    "CPU generation with no KV cache: expect tens of seconds to "
    "minutes per request (measured Dec 20, 2026 at roughly 96 to 275 "
    "seconds per /v1/translate call, including retries). Generation "
    "is single-flight; a request that arrives while another is "
    "generating waits for the lock."
)


class LockedInference:
    """Serialize ``generate`` calls on a wrapped inference object."""

    def __init__(self, inference: Any):
        self._inference = inference
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._in_flight = 0
        self._requests_served = 0
        self._total_generation_ms = 0.0
        self._last_generation_ms: float | None = None

    @property
    def inference(self) -> Any:
        return self._inference

    def generate(self, request: dict, attempt: int = 0, constrained: bool = False) -> str:
        # Counted from entry, so health shows queued callers too: one
        # is generating, the rest are waiting on the lock, and the
        # measured latency is the full call a client experiences.
        with self._state_lock:
            self._in_flight += 1
        started = time.perf_counter()
        try:
            with self._lock:
                return self._inference.generate(
                    request, attempt=attempt, constrained=constrained
                )
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000
            with self._state_lock:
                self._in_flight -= 1
                self._requests_served += 1
                self._total_generation_ms += elapsed_ms
                self._last_generation_ms = round(elapsed_ms, 1)

    def health(self) -> dict:
        health = dict(self._inference.health())
        with self._state_lock:
            served = self._requests_served
            mean = (
                round(self._total_generation_ms / served, 1) if served else None
            )
            serving = {
                "generation_in_flight": self._in_flight > 0,
                "requests_served": served,
                "last_generation_ms": self._last_generation_ms,
                "mean_generation_ms": mean,
                "latency_note": LATENCY_NOTE,
            }
        health["serving"] = serving
        return health
