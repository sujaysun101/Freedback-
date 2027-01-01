"""LangChain adapter for Sujay's own Freedback model service.

Sujay's directive (Dec 20, 2026) is to use LangChain / LangSmith for
the agent work, with the model remaining his own: this adapter points
LangChain at the Freedback model service (``POST /v1/translate``,
``GET /health``) and nothing else. There is no OpenAI, Anthropic, or
Google class anywhere in this file, no API key for any model provider,
and no template that could route around his model to a third-party
LLM. If the service is down or the model output does not validate,
the adapter raises; it never substitutes another model's answer.

What is provided:

- :class:`FreedbackChatModel`, a LangChain ``BaseChatModel`` whose
  ``_generate`` calls the service. Message mapping: the last human
  message is the feedback; a system message, when present, becomes
  ``project_context``; the result is an ``AIMessage`` whose content is
  the contract JSON serialized, with the parsed contract also carried
  in ``response_metadata["freedback_output"]`` for typed consumers.
- :func:`build_translate_chain`, a small LCEL runnable
  (request dict -> chat model -> JSON parser) showing the intended
  composition style for future agent chains.
- :func:`check_service_health`, a thin ``GET /health`` wrapper.

LangSmith: LangChain's own callback system traces chat model runs to
LangSmith automatically when tracing is enabled (see
``integrations/langchain/tracing.py`` for the flag discipline and the
privacy note). This module does not enable, disable, or interfere
with callbacks; it just never passes ``disable`` anywhere.

HTTP uses the standard library on purpose: the adapter has no
transport dependency of its own, so it works anywhere the service
does.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Optional

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from pydantic import Field

__all__ = [
    "FreedbackServiceError",
    "FreedbackChatModel",
    "build_translate_chain",
    "check_service_health",
]

DEFAULT_BASE_URL = "http://127.0.0.1:8080"


class FreedbackServiceError(RuntimeError):
    """The Freedback service refused or failed a translate call.

    Carries the HTTP status and the service's own error code. A 502
    means the model never produced contract-valid output and no
    fallback was substituted, which is the service being honest, not
    an adapter failure to paper over.
    """

    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"Freedback service {status} {code}: {message}")
        self.status = status
        self.code = code


def _post_json(url: str, payload: dict, timeout: float) -> dict:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        body = exc.read()
        try:
            parsed = json.loads(body)
            error = parsed.get("error", {})
            code = error.get("code", "http_error")
            message = error.get("message", "")
        except (ValueError, AttributeError):
            code, message = "http_error", ""
        raise FreedbackServiceError(exc.code, code, message) from exc
    except urllib.error.URLError as exc:
        raise FreedbackServiceError(0, "service_unreachable", str(exc.reason)) from exc


def check_service_health(base_url: str = DEFAULT_BASE_URL, timeout: float = 10.0) -> dict:
    """GET /health from the Freedback service, as a dict."""
    request = urllib.request.Request(base_url.rstrip("/") + "/health", method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.URLError as exc:
        raise FreedbackServiceError(0, "service_unreachable", str(exc.reason)) from exc


def _messages_to_request(messages: list[BaseMessage]) -> dict:
    feedback: Optional[str] = None
    context = ""
    for message in messages:
        if isinstance(message, SystemMessage):
            context = str(message.content)
        elif isinstance(message, HumanMessage):
            feedback = str(message.content)
    if feedback is None:
        # A lone non-human message is treated as the feedback rather
        # than inventing a mapping the caller did not ask for.
        if messages:
            feedback = str(messages[-1].content)
        else:
            raise ValueError("at least one message is required")
    request: dict[str, Any] = {"feedback": feedback}
    if context:
        request["project_context"] = context
    return request


class FreedbackChatModel(BaseChatModel):
    """LangChain chat model backed by the Freedback translate service.

    The model's "reply" is the translate contract: the service only
    returns one when Sujay's own model produced output that validates,
    so an ``AIMessage`` from this class is always a real result of his
    model, never a stand-in.
    """

    base_url: str = DEFAULT_BASE_URL
    timeout: float = 120.0
    source: str = "langchain"

    @property
    def _llm_type(self) -> str:
        return "freedback-service"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: Optional[list[str]] = None,
        run_manager: Optional[CallbackManagerForLLMRun] = None,
        **kwargs: Any,
    ) -> ChatResult:
        request = _messages_to_request(messages)
        request.setdefault("source", self.source)
        output = _post_json(
            self.base_url.rstrip("/") + "/v1/translate", request, self.timeout
        )
        message = AIMessage(
            content=json.dumps(output, ensure_ascii=False),
            response_metadata={"freedback_output": output},
        )
        return ChatResult(generations=[ChatGeneration(message=message)])


def build_translate_chain(base_url: str = DEFAULT_BASE_URL):
    """LCEL chain: request dict -> FreedbackChatModel -> parsed dict.

    The parser is LangChain's standard JSON output parser applied to
    the AIMessage content, which is the service's contract JSON. The
    chain exists so agent work composes in the usual LangChain style
    while every model call still lands on Sujay's service.
    """
    from langchain_core.output_parsers import JsonOutputParser

    model = FreedbackChatModel(base_url=base_url)

    def to_messages(request: dict) -> list[BaseMessage]:
        messages: list[BaseMessage] = []
        if request.get("project_context"):
            messages.append(SystemMessage(content=request["project_context"]))
        messages.append(HumanMessage(content=request["feedback"]))
        return messages

    return RunnableLambda(to_messages) | model | JsonOutputParser()
