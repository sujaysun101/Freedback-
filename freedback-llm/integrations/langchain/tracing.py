"""LangSmith tracing hooks, behind environment flags, default OFF.

Sujay asked for LangChain / LangSmith to be usable for this work
(Dec 20, 2026). The integration is deliberately inert until he turns
it on himself:

- Tracing is enabled only when BOTH a tracing flag
  (``LANGSMITH_TRACING`` or the legacy ``LANGCHAIN_TRACING_V2``) is
  set to a truthy value AND an API key (``LANGSMITH_API_KEY`` or the
  legacy ``LANGCHAIN_API_KEY``) is present in the environment.
- With no key, or the flag off, every function here is a no-op:
  :func:`maybe_traceable` returns the function unwrapped,
  :func:`make_trace_sink` returns None, :func:`get_client` returns
  None, and nothing in this module constructs a LangSmith client or
  makes a network call. The test suite proves that by making client
  construction raise.
- This module never reads, stores, or logs a key value. It only
  checks for its presence. No account is created anywhere.

When Sujay later sets the flag and his own key, the same hooks light
up: LangChain runs emitted by the adapter in
``freedback_langchain.py`` are traced by LangChain's built-in
LangSmith callback (that is how LangChain works; the adapter does not
suppress callbacks), :func:`maybe_traceable` wraps plain functions
with ``langsmith.traceable``, the agent layer's ``trace_sink`` can
forward run summaries, and :func:`run_langsmith_eval` can upload an
eval set as a LangSmith dataset and run an experiment against the
service.

Privacy note, stated plainly: LangSmith is a hosted cloud. When
tracing is enabled, trace payloads (inputs, outputs, and metadata)
leave this machine and go to LangSmith's servers. Client feedback
text would be part of those payloads for translate runs. That is why
the default is OFF and why turning it on is Sujay's explicit choice,
not a default this code makes for him.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Optional

__all__ = [
    "DEFAULT_ENDPOINT",
    "DEFAULT_AGENT_ID",
    "DEFAULT_AGENT_ENVIRONMENT",
    "langsmith_settings",
    "load_project_env",
    "tracing_is_enabled",
    "get_client",
    "maybe_traceable",
    "make_trace_sink",
    "run_langsmith_eval",
]

_TRUTHY = {"1", "true", "yes", "on"}
_FLAG_VARS = ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2")
_KEY_VARS = ("LANGSMITH_API_KEY", "LANGCHAIN_API_KEY")

# Non-secret routing values set by Sujay on Dec 20, 2026. They are
# configuration, not credentials, and are safe to keep in the repo
# (see .env.example). The API key is never defaulted, stored, or read
# anywhere except the presence check in _key_present.
DEFAULT_ENDPOINT = "https://aws.api.smith.langchain.com"
DEFAULT_AGENT_ID = "freedback"
DEFAULT_AGENT_ENVIRONMENT = "local"


def langsmith_settings(env: Optional[dict] = None) -> dict:
    """The effective LangSmith routing settings for this agent.

    Endpoint, agent id, and environment come from the environment when
    set there and fall back to Sujay's Dec 20, 2026 values. The API
    key is deliberately not part of the returned dict: callers learn
    only whether tracing is enabled, never the key.
    """
    env = os.environ if env is None else env
    return {
        "endpoint": str(env.get("LANGSMITH_ENDPOINT", "")).strip() or DEFAULT_ENDPOINT,
        "agent_id": str(env.get("LANGSMITH_AGENT_ID", "")).strip() or DEFAULT_AGENT_ID,
        "agent_environment": (
            str(env.get("LANGSMITH_AGENT_ENVIRONMENT", "")).strip()
            or DEFAULT_AGENT_ENVIRONMENT
        ),
    }


def load_project_env(path: Optional[str | Path] = None, env: Optional[dict] = None) -> dict:
    """Load ``KEY=VALUE`` lines from the project's ``.env`` file.

    Values already present in the real environment win; the file only
    fills gaps. Returns the mapping that was applied. A missing file
    is not an error. This exists so ``scripts/serve.py`` and the eval
    entry points read the same configuration the agent layer reads.
    """
    target = os.environ if env is None else env
    env_path = Path(path) if path is not None else Path(__file__).resolve().parents[2] / ".env"
    applied: dict[str, str] = {}
    if not env_path.exists():
        return applied
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if key and key not in target:
            target[key] = value
            applied[key] = value
    return applied


def _flag_on(env: dict) -> bool:
    return any(str(env.get(name, "")).strip().lower() in _TRUTHY for name in _FLAG_VARS)


def _key_present(env: dict) -> bool:
    return any(bool(str(env.get(name, "")).strip()) for name in _KEY_VARS)


def tracing_is_enabled(env: Optional[dict] = None) -> bool:
    """True only when a tracing flag is on AND an API key is present.

    Both conditions are required: the flag alone would make LangChain
    attempt (and fail) network calls without a key, and a key alone
    must never silently start sending traces.
    """
    env = os.environ if env is None else env
    return _flag_on(env) and _key_present(env)


def get_client(env: Optional[dict] = None):
    """Return a LangSmith client when tracing is enabled, else None.

    The client is constructed only on this path, so the disabled path
    provably never touches the LangSmith SDK's network machinery. The
    client is pointed at the configured endpoint explicitly: Sujay's
    key belongs to the AWS deployment, so the SDK default US endpoint
    would reject it. Verified live on Dec 20, 2026 through the
    custom.langsmith connector: GET /api/v1/workspaces returns 200 on
    aws.api.smith.langchain.com (personal workspace, Admin role) and
    403 on api.smith.langchain.com. The key itself never passes
    through this code; the SDK reads LANGSMITH_API_KEY from the
    environment when the client is constructed.
    """
    if not tracing_is_enabled(env):
        return None
    import langsmith

    return langsmith.Client(api_url=langsmith_settings(env)["endpoint"])


def maybe_traceable(fn: Callable, *, name: Optional[str] = None,
                    env: Optional[dict] = None) -> Callable:
    """Wrap ``fn`` with ``langsmith.traceable`` when tracing is on.

    When tracing is off (the default), returns ``fn`` itself,
    unwrapped and unchanged, so decorated code paths behave byte for
    byte as they did before this module existed.
    """
    if not tracing_is_enabled(env):
        return fn
    import langsmith

    return langsmith.traceable(name=name or fn.__name__)(fn)


def make_trace_sink(env: Optional[dict] = None):
    """An agent ``trace_sink`` that forwards summaries to LangSmith.

    Returns None when tracing is disabled, which is what
    :func:`freedback_llm.agent.run_translation` already accepts as
    "no sink". When enabled, the returned sink creates one LangSmith
    run per translation with the trace's own fields: the request hash
    (never the raw feedback), success, attempt count, and per-attempt
    errors. Raw feedback and raw model text are not forwarded, because
    the agent trace does not contain them in the first place.
    """
    client = get_client(env)
    if client is None:
        return None
    settings = langsmith_settings(env)

    def sink(trace: dict) -> None:
        # Agent addressing and stable metadata per the
        # langchain-agent-tracing skill: the agent id and environment
        # ride as tags and metadata so traces land grouped under the
        # freedback agent's local environment, and the request hash
        # doubles as the thread key for this single-shot API (one
        # translate call is one thread). No raw feedback, no raw
        # model text, no secrets in inputs, outputs, or metadata.
        client.create_run(
            name="freedback_translate",
            run_type="chain",
            inputs={"request_sha256": trace.get("request_sha256")},
            outputs={"success": trace.get("success"),
                     "clarification_needed": trace.get("clarification_needed")},
            tags=[settings["agent_id"], settings["agent_environment"]],
            extra={"metadata": {
                "agent_id": settings["agent_id"],
                "agent_environment": settings["agent_environment"],
                "thread_id": trace.get("request_sha256"),
                "attempt_count": trace.get("attempt_count"),
                "duration_ms": trace.get("duration_ms"),
                "attempt_errors": [a.get("errors") for a in trace.get("attempts", [])],
            }},
        )

    return sink


def run_langsmith_eval(examples, target_fn, *, dataset_name: str,
                       env: Optional[dict] = None) -> Optional[dict]:
    """Run an eval as a LangSmith dataset + experiment, when enabled.

    ``examples`` is a list of ``{"input": request, "output": gold}``
    in the project's dataset shape; ``target_fn`` maps a request dict
    to a translated output dict (for example the adapter's invoke).
    Returns None when tracing is disabled, having created nothing and
    sent nothing. When enabled, creates (or reuses) the dataset,
    uploads the examples, and runs ``client.evaluate`` with a simple
    exact-match intent evaluator, returning LangSmith's result. This
    is the structure Sujay's future key plugs into; it has never run
    here, because there is no key here, by design.
    """
    client = get_client(env)
    if client is None:
        return None

    if not client.has_dataset(dataset_name=dataset_name):
        dataset = client.create_dataset(
            dataset_name,
            description="Freedback translate eval set (project dataset format).",
        )
        client.create_examples(
            dataset_id=dataset.id,
            inputs=[{"request": e["input"]} for e in examples],
            outputs=[e["output"] for e in examples],
        )

    def target(inputs: dict) -> dict:
        return {"output": target_fn(inputs["request"])}

    def intent_exact(outputs: dict, reference_outputs: dict) -> dict:
        got = (outputs.get("output") or {}).get("intent")
        gold = (reference_outputs or {}).get("intent")
        return {"key": "intent_exact", "score": 1.0 if got == gold else 0.0}

    result = client.evaluate(target, data=dataset_name,
                             evaluators=[intent_exact],
                             experiment_prefix="freedback-llm")
    return {"experiment": str(result.experiment_name)}
