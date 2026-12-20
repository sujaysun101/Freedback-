"""Client for Sujay's Freedback model service. Standard library only.

This is product integration code, not a model. It never invents a
translation when the model is down or returns bad output.
"""
from __future__ import annotations
import json, os, socket, urllib.error, urllib.request
from dataclasses import dataclass
from typing import Any

PRIORITIES = {"low", "medium", "high", "urgent"}
OUTPUT_KEYS = {"summary","intent","confidence","tasks","missing_information","suggested_client_reply"}
TASK_KEYS = {"title","description","type","priority","acceptance_criteria","clarifying_questions"}

class ModelInputError(ValueError): pass
class ModelUnavailable(RuntimeError): pass
class ModelTimeout(ModelUnavailable): pass
class ModelBadOutput(RuntimeError): pass

@dataclass(frozen=True)
class ModelTask:
    title: str; description: str; type: str; priority: str
    acceptance_criteria: tuple[str, ...]; clarifying_questions: tuple[str, ...]

@dataclass(frozen=True)
class Translation:
    summary: str; intent: str; confidence: float; tasks: tuple[ModelTask, ...]
    missing_information: tuple[str, ...]; suggested_client_reply: str
    def to_dict(self) -> dict[str, Any]:
        return {"summary":self.summary,"intent":self.intent,"confidence":self.confidence,
          "tasks":[{"title":t.title,"description":t.description,"type":t.type,"priority":t.priority,
            "acceptance_criteria":list(t.acceptance_criteria),"clarifying_questions":list(t.clarifying_questions)} for t in self.tasks],
          "missing_information":list(self.missing_information),"suggested_client_reply":self.suggested_client_reply}

def _s(v: Any, name: str, err=ModelBadOutput) -> str:
    if not isinstance(v, str) or not v.strip(): raise err(f"{name} must be a non-empty string")
    return v
def _sl(v: Any, name: str) -> tuple[str, ...]:
    if not isinstance(v, list): raise ModelBadOutput(f"{name} must be a list")
    return tuple(_s(x, f"{name}[]") for x in v)

def validate_output(data: Any) -> Translation:
    if not isinstance(data, dict) or set(data) != OUTPUT_KEYS:
        raise ModelBadOutput("model output keys do not match the contract")
    c = data["confidence"]
    if isinstance(c, bool) or not isinstance(c, (int, float)) or not 0 <= c <= 1:
        raise ModelBadOutput("confidence must be a number from 0 to 1")
    if not isinstance(data["tasks"], list) or not data["tasks"]:
        raise ModelBadOutput("tasks must be a non-empty list")
    tasks = []
    for t in data["tasks"]:
        if not isinstance(t, dict) or set(t) != TASK_KEYS: raise ModelBadOutput("task keys do not match the contract")
        if t["priority"] not in PRIORITIES: raise ModelBadOutput("task priority is not allowed")
        tasks.append(ModelTask(_s(t["title"],"title"),_s(t["description"],"description"),_s(t["type"],"type"),
            t["priority"],_sl(t["acceptance_criteria"],"acceptance_criteria"),_sl(t["clarifying_questions"],"clarifying_questions")))
    return Translation(_s(data["summary"],"summary"),_s(data["intent"],"intent"),float(c),tuple(tasks),
        _sl(data["missing_information"],"missing_information"),_s(data["suggested_client_reply"],"suggested_client_reply"))

class FreedbackModelClient:
    def __init__(self, base_url: str | None = None, timeout: float | None = None):
        self.base_url = (base_url or os.getenv("FREEDBACK_MODEL_URL", "http://127.0.0.1:8765")).rstrip("/")
        self.timeout = float(timeout if timeout is not None else os.getenv("FREEDBACK_MODEL_TIMEOUT_SECONDS", "30"))
        if self.timeout <= 0: raise ModelInputError("timeout must be positive")
    def _request(self, method: str, path: str, payload: dict | None = None) -> Any:
        req = urllib.request.Request(self.base_url + path, method=method,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Content-Type":"application/json","Accept":"application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                body = r.read()
        except (TimeoutError, socket.timeout) as e: raise ModelTimeout("model service timed out") from e
        except urllib.error.HTTPError as e: raise ModelUnavailable(f"model service returned HTTP {e.code}") from e
        except urllib.error.URLError as e:
            if isinstance(e.reason, (TimeoutError, socket.timeout)): raise ModelTimeout("model service timed out") from e
            raise ModelUnavailable("model service is unavailable") from e
        try: return json.loads(body)
        except Exception as e: raise ModelBadOutput("model service returned invalid JSON") from e
    def health(self) -> dict[str, Any]:
        """Return the service health body as reported. Never fake healthy."""
        try: data = self._request("GET", "/health")
        except ModelUnavailable as e: return {"status":"unavailable","detail":str(e)}
        if not isinstance(data, dict) or "status" not in data:
            return {"status":"unavailable","detail":"health response did not match the contract"}
        return data
    def translate(self, feedback: str, project_context: str = "", source: str = "") -> Translation:
        _s(feedback, "feedback", ModelInputError)
        for n,v in (("project_context",project_context),("source",source)):
            if not isinstance(v,str): raise ModelInputError(f"{n} must be a string")
        if len(feedback) > 20000: raise ModelInputError("feedback is too long")
        return validate_output(self._request("POST","/v1/translate",
            {"feedback":feedback,"project_context":project_context,"source":source}))
