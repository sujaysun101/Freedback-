"""Local HTTP service for Freedback translation, standard library only.

Routes:

- ``GET /health`` returns ``health_fn()`` as JSON with status 200.
- ``POST /v1/translate`` takes a JSON request body (see
  :func:`freedback_llm.schema.validate_translate_request`) and returns
  ONLY the contract output on success. A malformed body or a request
  that fails the schema is a 400; a body over the size limit is a 413;
  model output that never validates is a 502 with an honest error and a
  trace summary. There is no fallback output on any path.
- Anything else is a 404, and a known path with the wrong method is a
  405 with an ``Allow`` header.

Every response is JSON. Raw feedback is never logged: request logging is
suppressed entirely, and error responses carry field names, counts, and
the request hash, never the submitted text or the model's raw text.
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from typing import Callable
from urllib.parse import urlparse

from .agent import GenerateFn, ModelOutputError, TraceSink, run_translation
from .schema import ValidationError

__all__ = ["make_handler", "create_server", "serve", "MAX_BODY_BYTES"]

# Client feedback is text; 256 KiB is far more than any real submission
# and small enough that a bad client cannot make the server buffer much.
MAX_BODY_BYTES = 256 * 1024

_ROUTES = {"/health": ("GET",), "/v1/translate": ("POST",)}


def _default_health() -> dict:
    return {"status": "ok"}


def _trace_summary(trace: dict) -> dict:
    """The trace fields safe and useful to return to a caller.

    The trace itself already holds no raw feedback or model text; this
    keeps the wire shape explicit rather than echoing internals.
    """
    return {
        "request_sha256": trace.get("request_sha256"),
        "success": trace.get("success", False),
        "clarification_needed": trace.get("clarification_needed", False),
        "attempt_count": trace.get("attempt_count", 0),
        "max_attempts": trace.get("max_attempts"),
        "duration_ms": trace.get("duration_ms"),
        "attempts": [
            {
                "attempt": attempt.get("attempt"),
                "success": attempt.get("success", False),
                "duration_ms": attempt.get("duration_ms"),
                "output_chars": attempt.get("output_chars"),
                "errors": list(attempt.get("errors", [])),
            }
            for attempt in trace.get("attempts", [])
        ],
    }


def make_handler(
    generate_fn: GenerateFn,
    health_fn: Callable[[], dict] | None = None,
    *,
    max_attempts: int = 3,
    max_body_bytes: int = MAX_BODY_BYTES,
    trace_sink: TraceSink | None = None,
) -> type[BaseHTTPRequestHandler]:
    """Build a request-handler class bound to the injected model.

    ``generate_fn(request, attempt) -> str`` is the model, exactly as in
    :func:`freedback_llm.agent.run_translation`. ``health_fn() -> dict``
    supplies the ``GET /health`` body; it defaults to
    ``{"status": "ok"}`` and is where a real deployment reports things
    like whether weights are loaded.
    """
    if health_fn is None:
        health_fn = _default_health

    class FreedbackHandler(BaseHTTPRequestHandler):
        server_version = "FreedbackLLM/0.1"
        protocol_version = "HTTP/1.1"

        # -- plumbing -------------------------------------------------

        def log_message(self, format, *args):  # noqa: A002 - stdlib name
            # Deliberately silent. The default logger writes the request
            # line, and nothing about a submission belongs in a log here.
            return

        def _send_json(self, status: int, payload: dict, extra_headers=None) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            # One request per connection: inference dominates any
            # keep-alive saving, and an unread or oversized body can then
            # never be misparsed as the next request.
            self.close_connection = True
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            for name, value in (extra_headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _send_error(self, status: int, code: str, message: str, **extra) -> None:
            payload = {"error": {"code": code, "message": message}}
            details = extra.pop("details", None)
            if details is not None:
                payload["error"]["details"] = details
            headers = extra.pop("headers", None)
            payload.update(extra)
            self._send_json(status, payload, headers)

        # -- routes ---------------------------------------------------

        def _handle_health(self) -> None:
            try:
                health = health_fn()
            except Exception as exc:
                self._send_error(
                    500,
                    "health_check_failed",
                    f"health check raised {type(exc).__name__}",
                )
                return
            if not isinstance(health, dict):
                self._send_error(
                    500, "health_check_failed", "health check did not return an object"
                )
                return
            self._send_json(200, health)

        def _read_body(self) -> bytes | None:
            """Read the request body, or send the error and return None."""
            raw_length = self.headers.get("Content-Length")
            if raw_length is None:
                self._send_error(
                    400, "invalid_request", "Content-Length header is required"
                )
                return None
            try:
                length = int(raw_length)
            except ValueError:
                self._send_error(
                    400, "invalid_request", "Content-Length must be an integer"
                )
                return None
            if length < 0:
                self._send_error(
                    400, "invalid_request", "Content-Length must not be negative"
                )
                return None
            if length > max_body_bytes:
                # Do not read the oversized body; close the connection so
                # the unread bytes cannot be parsed as a next request.
                self.close_connection = True
                self._send_error(
                    413,
                    "payload_too_large",
                    f"request body exceeds {max_body_bytes} bytes",
                )
                return None
            return self.rfile.read(length) if length else b""

        def _handle_translate(self) -> None:
            body = self._read_body()
            if body is None:
                return
            try:
                data = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_error(
                    400, "invalid_json", "request body must be a JSON object"
                )
                return

            try:
                output, _trace = run_translation(
                    data,
                    generate_fn,
                    max_attempts=max_attempts,
                    trace_sink=trace_sink,
                )
            except ValidationError as exc:
                # run_translation only lets request validation escape;
                # output failures become ModelOutputError after retries.
                self._send_error(
                    400,
                    "invalid_request",
                    "request does not meet the translate contract",
                    details=list(exc.errors),
                )
                return
            except ModelOutputError as exc:
                self._send_error(
                    502,
                    "model_output_invalid",
                    "the model did not produce output that meets the "
                    "contract; no fallback result was substituted",
                    trace_summary=_trace_summary(exc.trace),
                )
                return

            # Success returns ONLY the contract output, nothing wrapped
            # around it. The trace goes to the trace sink, not the wire.
            self._send_json(200, output)

        def _dispatch(self) -> None:
            path = urlparse(self.path).path
            allowed = _ROUTES.get(path)
            try:
                if allowed is None:
                    self._send_error(404, "not_found", "no such route")
                elif self.command not in allowed:
                    self._send_error(
                        405,
                        "method_not_allowed",
                        f"{self.command} is not allowed on this route",
                        headers={"Allow": ", ".join(allowed)},
                    )
                elif path == "/health":
                    self._handle_health()
                else:
                    self._handle_translate()
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            except Exception as exc:
                # Last resort: an honest 500 naming only the exception
                # type, so no submission text can ride out in a message.
                try:
                    self._send_error(
                        500, "internal_error", f"internal error: {type(exc).__name__}"
                    )
                except Exception:
                    self.close_connection = True

        do_GET = _dispatch
        do_POST = _dispatch
        do_PUT = _dispatch
        do_PATCH = _dispatch
        do_DELETE = _dispatch
        do_HEAD = _dispatch
        do_OPTIONS = _dispatch

    return FreedbackHandler


def create_server(
    host: str,
    port: int,
    generate_fn: GenerateFn,
    health_fn: Callable[[], dict] | None = None,
    *,
    max_attempts: int = 3,
    max_body_bytes: int = MAX_BODY_BYTES,
    trace_sink: TraceSink | None = None,
) -> HTTPServer:
    """Create (but do not start) the HTTP server.

    Pass port 0 to get an ephemeral port, as the tests do; read the real
    port back from ``server.server_address[1]``. The caller owns
    ``serve_forever()`` / ``shutdown()`` / ``server_close()``.
    """
    handler = make_handler(
        generate_fn,
        health_fn,
        max_attempts=max_attempts,
        max_body_bytes=max_body_bytes,
        trace_sink=trace_sink,
    )
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def serve(
    host: str,
    port: int,
    generate_fn: GenerateFn,
    health_fn: Callable[[], dict] | None = None,
    *,
    max_attempts: int = 3,
    max_body_bytes: int = MAX_BODY_BYTES,
    trace_sink: TraceSink | None = None,
) -> None:
    """Serve until interrupted (Ctrl-C), then close the server."""
    server = create_server(
        host,
        port,
        generate_fn,
        health_fn,
        max_attempts=max_attempts,
        max_body_bytes=max_body_bytes,
        trace_sink=trace_sink,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
