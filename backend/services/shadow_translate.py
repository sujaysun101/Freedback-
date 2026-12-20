"""Shadow-mode evaluation for the Freedback model service.

When shadow mode is enabled, every feedback translation ALSO calls the
Freedback model service through :class:`FreedbackModelClient`, but the
caller is always served the current translation path's answer.  The model
service's result is only written to a structured JSON-lines log for
offline comparison:

- one record per call, appended to ``FREEDBACK_SHADOW_LOG``
  (default ``shadow_model_log.jsonl`` next to the working directory);
- the raw feedback is never stored in full: each record carries its
  SHA-256 hash and a short truncated preview;
- a record states plainly whether the model output passed the contract
  schema (``schema_valid``), the model output itself when it did, and the
  failure kind when it did not.

Shadow mode is OFF unless ``FREEDBACK_SHADOW_ENABLED`` is set to a truthy
value.  Nothing in this module ever raises into the request path: a model
service that is down, slow, or returning bad output is logged, never
served, and never breaks the current path.

Latency note: the model service can take far longer than the integration
client's default 30 second timeout (measured locally at ~140 seconds for
a full three-attempt failure).  Set ``FREEDBACK_MODEL_TIMEOUT_SECONDS``
accordingly, or shadow records will mostly be timeouts.  Shadow calls run
on a daemon thread so the served answer is not delayed by the model.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from services.freedback_model_client import (
    FreedbackModelClient,
    ModelBadOutput,
    ModelTimeout,
    ModelUnavailable,
)

__all__ = [
    "shadow_enabled",
    "shadow_log_path",
    "run_shadow",
    "schedule_shadow",
]

_TRUTHY = {"1", "true", "yes", "on"}
_PREVIEW_CHARS = 120


def shadow_enabled() -> bool:
    """True only when FREEDBACK_SHADOW_ENABLED is explicitly truthy."""
    return os.getenv("FREEDBACK_SHADOW_ENABLED", "").strip().lower() in _TRUTHY


def shadow_log_path() -> Path:
    return Path(os.getenv("FREEDBACK_SHADOW_LOG", "shadow_model_log.jsonl"))


def _base_record(feedback: str, project_context: str, source: str) -> dict[str, Any]:
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "mode": "shadow",
        "served_by": "current_path",
        "input_sha256": hashlib.sha256(feedback.encode("utf-8")).hexdigest(),
        "input_preview": feedback[:_PREVIEW_CHARS],
        "input_chars": len(feedback),
        "project_context_preview": project_context[:_PREVIEW_CHARS],
        "source": source,
    }


def run_shadow(
    feedback: str,
    project_context: str = "",
    source: str = "",
    *,
    client: Any = None,
    log_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Call the model service once and append the comparison record.

    Returns the record.  Never raises: every failure mode of the model
    service is captured in the record instead.
    """
    record = _base_record(feedback, project_context, source)
    started = time.monotonic()
    try:
        client = client if client is not None else FreedbackModelClient()
        translation = client.translate(feedback, project_context, source)
        record.update(
            {
                "model_status": "ok",
                "schema_valid": True,
                "model_output": translation.to_dict(),
                "error": None,
            }
        )
    except ModelBadOutput as exc:
        record.update(
            {"model_status": "bad_output", "schema_valid": False, "model_output": None, "error": str(exc)}
        )
    except ModelTimeout as exc:
        record.update(
            {"model_status": "timeout", "schema_valid": False, "model_output": None, "error": str(exc)}
        )
    except ModelUnavailable as exc:
        record.update(
            {"model_status": "unavailable", "schema_valid": False, "model_output": None, "error": str(exc)}
        )
    except Exception as exc:  # shadow must never break the request path
        record.update(
            {
                "model_status": "error",
                "schema_valid": False,
                "model_output": None,
                "error": f"{type(exc).__name__}: {exc}",
            }
        )
    record["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
    try:
        path = Path(log_path) if log_path is not None else shadow_log_path()
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        # A logging failure is recorded in the returned record only; it
        # must not take the request down with it.
        record["log_write_failed"] = True
    return record


def schedule_shadow(
    feedback: str,
    project_context: str = "",
    source: str = "",
    *,
    client_factory: Optional[Callable[[], Any]] = None,
    log_path: Optional[Path] = None,
) -> Optional[threading.Thread]:
    """Fire-and-forget shadow call on a daemon thread.

    Returns the started thread (tests may join it), or None when shadow
    mode is disabled.  The served answer never waits for the model.
    """
    if not shadow_enabled():
        return None

    def _target() -> None:
        client = client_factory() if client_factory is not None else None
        run_shadow(feedback, project_context, source, client=client, log_path=log_path)

    thread = threading.Thread(target=_target, name="freedback-shadow", daemon=True)
    thread.start()
    return thread
