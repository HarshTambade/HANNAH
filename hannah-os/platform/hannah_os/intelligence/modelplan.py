"""The model planner: an OpenAI-compatible chat-completions client.

The model is shown the broker's catalog (as tools and as a list in the
system prompt) and asked for a JSON plan:

    {"understood": "...", "capabilities": ["..."], "steps": [{"action": "...", "params": {...}, "why": "..."}]}

Every step is checked against the catalog: an action that doesn't exist or
parameters that don't match its schema are dropped with a note and never
run. Risk always comes from the catalog. A safety-critical step stays in the
plan only to be handed off to the Robots screen; the pipeline never runs it.

What is sent: the request text, the catalog, and (only to a local or private
model) a few relevant memories. Never inspection results, since planning
comes before inspection. In cloud and hybrid mode the request is redacted
first and the plan records where it went.
"""
from __future__ import annotations

import http.client
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, List, Optional, Tuple

from ..plan import Step
from .config import Endpoint
from .draft import Draft
from .link import Catalog
from .redact import Redactor

MAX_STEPS = 10
SYSTEM_PROMPT = """You plan operating-system tasks for HANNAH OS. You never run anything yourself.
Pick steps ONLY from the actions listed below, with parameters that match each action's JSON schema exactly.
Use read actions to look at the system before changing it. Never invent an action.
If the request is unclear, return no steps and say what you need to know in "understood".
Answer with one JSON object and nothing else:
{"understood": "<the request restated>", "capabilities": ["<category>", ...], "steps": [{"action": "<id>", "params": {...}, "why": "<one sentence>"}]}

Actions (id | risk | title | params schema):
"""


class ModelError(Exception):
    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status  # the HTTP status when the server answered with an error


def tool_name(action_id: str) -> str:
    return action_id.replace(".", "__")


def action_id(name: str) -> str:
    return name.replace("__", ".")


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._unix_path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._unix_path)
        self.sock = sock


def _request(endpoint: Endpoint, method: str, path: str, body: Optional[dict], timeout: float) -> Any:
    headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "hannah-os-intelligence"}
    if endpoint.token:
        headers["Authorization"] = f"Bearer {endpoint.token}"
    data = json.dumps(body).encode() if body is not None else None
    if endpoint.endpoint.startswith("unix:"):
        conn = _UnixHTTPConnection(endpoint.endpoint[len("unix:"):], timeout)
        try:
            conn.request(method, "/v1" + path, body=data, headers=headers)
            answer = conn.getresponse()
            raw = answer.read(4 << 20)
            if answer.status >= 400:
                raise ModelError(f"The model server answered {answer.status}.", answer.status)
        except OSError as error:
            raise ModelError(f"The model server couldn't be reached: {error}")
        finally:
            conn.close()
    else:
        request = urllib.request.Request(endpoint.endpoint + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as answer:
                raw = answer.read(4 << 20)
        except urllib.error.HTTPError as error:
            raise ModelError(f"The model server answered {error.code}.", error.code)
        except (urllib.error.URLError, OSError) as error:
            raise ModelError(f"The model server couldn't be reached: {getattr(error, 'reason', error)}")
    try:
        return json.loads(raw or b"{}")
    except ValueError:
        raise ModelError("The model server's answer isn't JSON.")


def reachable(endpoint: Endpoint, timeout: float = 2.0) -> bool:
    try:
        _request(endpoint, "GET", "/models", None, timeout)
        return True
    except ModelError:
        return False


def _catalog_lines(catalog: Catalog) -> Tuple[str, List[dict]]:
    lines, tools = [], []
    for entry in catalog.all():
        lines.append(f"{entry.id} | {entry.risk} | {entry.title} | {json.dumps(entry.params, separators=(',', ':'))}")
        tools.append({"type": "function", "function": {"name": tool_name(entry.id),
                                                      "description": f"[{entry.risk}] {entry.title}. {entry.description}"[:400],
                                                      "parameters": entry.params}})
    return "\n".join(lines), tools


def _json_from_text(text: str) -> Any:
    text = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except ValueError:
                pass
    raise ModelError("The model didn't answer with a JSON plan.")


class ModelPlanner:
    def __init__(self, endpoint: Endpoint, catalog: Catalog, redactor: Optional[Redactor] = None, redact_request: bool = False,
                 memories: Optional[List[str]] = None):
        self.endpoint = endpoint
        self.catalog = catalog
        self.redactor = redactor or Redactor.for_this_machine()
        self.redact_request = redact_request
        self.memories = memories or []

    @property
    def name(self) -> str:
        return f"model:{self.endpoint.model}@{self.endpoint.role}"

    def build_body(self, text: str, with_tools: bool = True) -> Tuple[dict, List[str]]:
        removed: List[str] = []
        if self.redact_request:
            text, removed = self.redactor.redact(text)
        listing, tools = _catalog_lines(self.catalog)
        system = SYSTEM_PROMPT + listing
        if self.memories:
            system += "\n\nWhat you know about this user (from their OS memory):\n" + "\n".join(f"- {m}" for m in self.memories[:8])
        body = {"model": self.endpoint.model, "temperature": 0, "stream": False,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}],
                "response_format": {"type": "json_object"}}
        if with_tools:
            body["tools"] = tools
        if self.endpoint.role == "private":
            # HANNAH's /v1 router: private mode never reaches a hosted provider (server/v1.js, server/router.js).
            body["hannah"] = {"routing": {"mode": "private"}}
        return body, removed

    def complete(self, text: str) -> Tuple[Any, List[str]]:
        body, removed = self.build_body(text, with_tools=True)
        try:
            answer = _request(self.endpoint, "POST", "/chat/completions", body, self.endpoint.timeout)
        except ModelError as error:
            if error.status is None or error.status in (401, 403):
                raise
            # Some local servers reject `tools`; the catalog is in the prompt either way.
            body, removed = self.build_body(text, with_tools=False)
            answer = _request(self.endpoint, "POST", "/chat/completions", body, self.endpoint.timeout)
        try:
            message = answer["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise ModelError("The model server's answer has no message.")
        calls = message.get("tool_calls") or []
        if calls:
            steps = []
            for call in calls:
                function = call.get("function") or {}
                try:
                    params = json.loads(function.get("arguments") or "{}")
                except ValueError:
                    params = function.get("arguments")
                steps.append({"action": action_id(function.get("name", "")), "params": params, "why": ""})
            content = {}
            if message.get("content"):
                try:
                    content = _json_from_text(message["content"])
                except ModelError:
                    content = {"understood": message["content"]}
            content = content if isinstance(content, dict) else {}
            content["steps"] = (content.get("steps") or []) + steps if isinstance(content.get("steps"), list) else steps
            return content, removed
        return _json_from_text(message.get("content") or ""), removed

    def plan(self, text: str) -> Tuple[Draft, List[str]]:
        """The validated draft, and the kinds of system data that were removed before sending."""
        raw, removed = self.complete(text)
        if not isinstance(raw, dict):
            raise ModelError("The model's plan isn't a JSON object.")
        draft = Draft(understood=str(raw.get("understood") or text)[:500])
        steps = raw.get("steps") if isinstance(raw.get("steps"), list) else []
        if len(steps) > MAX_STEPS:
            draft.notes.append(f"The model proposed {len(steps)} steps; only the first {MAX_STEPS} were considered.")
            steps = steps[:MAX_STEPS]
        categories = set()
        for index, item in enumerate(steps, 1):
            if not isinstance(item, dict) or not isinstance(item.get("action"), str):
                draft.notes.append(f"Step {index} from the model wasn't a step, so it was dropped.")
                continue
            entry = self.catalog.get(item["action"])
            if entry is None:
                draft.notes.append(f"The model proposed “{item['action'][:80]}”, which isn't an action this computer has, so it was dropped and nothing was run for it.")
                continue
            params = item.get("params") if item.get("params") is not None else {}
            errors = entry.check(params)
            if errors:
                draft.notes.append(f"The model's parameters for {entry.id} were invalid ({'; '.join(errors[:3])}), so that step was dropped.")
                continue
            draft.steps.append(Step(entry.id, params, str(item.get("why") or entry.title)[:300]))
            categories.add(entry.category)
        claimed = raw.get("capabilities") if isinstance(raw.get("capabilities"), list) else []
        known = set(self.catalog.categories())
        draft.capabilities = sorted(categories | {c for c in claimed if isinstance(c, str) and c in known})
        draft.matched = bool(draft.steps) or bool(raw.get("understood"))
        return draft, removed
