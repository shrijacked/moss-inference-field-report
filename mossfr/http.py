"""The single choke point for every HTTP call to Moss.

Every call made through MossHTTP.request():
  1. is checked against the budget before it is sent,
  2. is timed (headers, first event, first text delta, total, TCP and TLS when a connection opens),
  3. has the project id and key redacted from the response before anything else reads it,
  4. is written to results/raw/<phase>/NNNN-<label>.json (never with the Authorization header),
  5. is recorded in the ledger with an estimated cost.

No other module may open a connection to Moss.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from .config import BASE_URL, Config
from .ledger import Budget, Ledger, estimate_cost
from .redact import make_redactor

MISSING = object()

# Every event type the docs say a Responses stream can send.
# Source: https://docs.moss.dev/docs/api-reference/v1/inference/responses#streaming
RESPONSES_EVENT_TYPES = frozenset({
    "response.created", "response.in_progress",
    "response.output_item.added", "response.output_item.done",
    "response.content_part.added", "response.content_part.done",
    "response.output_text.delta", "response.output_text.done",
    "response.function_call_arguments.delta", "response.function_call_arguments.done",
    "response.mcp_call.in_progress", "response.mcp_call_arguments.done",
    "response.mcp_call.completed", "response.mcp_call.failed",
    "response.completed", "response.incomplete", "response.failed",
})
RESPONSES_TERMINAL = ("response.completed", "response.incomplete", "response.failed")
BILLABLE_PATHS = ("/v1/responses", "/v1/chat/completions")
MAX_LOGGED_REQUEST_CHARS = 20_000
MAX_LOGGED_RESPONSE_CHARS = 200_000


def lookup(obj: Any, path: str, default: Any = MISSING) -> Any:
    """Read a dotted path such as 'output.0.type' or 'usage.cost.total_usd'."""
    current = obj
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and re.fullmatch(r"-?\d+", part) and -len(current) <= int(part) < len(current):
            current = current[int(part)]
        else:
            return default
    return current


def text_of(body: Any) -> str:
    """The reply text of a Responses object or a chat.completion object."""
    if not isinstance(body, dict):
        return ""
    if isinstance(body.get("output"), list):
        parts = []
        for item in body["output"]:
            if isinstance(item, dict) and item.get("type") == "message":
                for part in item.get("content") or []:
                    if isinstance(part, dict) and part.get("type") == "output_text":
                        parts.append(part.get("text") or "")
        return "".join(parts)
    choices = body.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        return (choices[0].get("message") or {}).get("content") or ""
    return ""


@dataclass
class Result:
    status: int = 0                      # 0 means the call never got a response
    headers: dict[str, str] = field(default_factory=dict)   # lower-case names, redacted values
    final: Any = None                    # JSON body, or the response carried by a stream's last event
    text: str = ""                       # raw (redacted) body of a non-stream reply
    output_text: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)  # [{"t_ms", "type", optional "data"}]
    timings: dict[str, Any] = field(default_factory=dict)
    error: str | None = None             # transport error, redacted
    log_file: str | None = None
    est_cost_usd: float | None = None

    @property
    def request_id(self) -> str | None:
        return self.headers.get("x-moss-request-id")

    @property
    def usage(self) -> dict:
        return lookup(self.final, "usage", None) or {}

    def get(self, path: str, default: Any = MISSING) -> Any:
        return lookup(self.final, path, default)


class MossHTTP:
    def __init__(self, cfg: Config, ledger: Ledger, budget: Budget, raw_dir: Path, base_url: str = BASE_URL):
        self.cfg = cfg
        self.ledger = ledger
        self.budget = budget
        self.raw_dir = Path(raw_dir)
        self.base_url = base_url.rstrip("/")
        self.redact = make_redactor(cfg.project_id, cfg.project_key)
        self._lock = threading.Lock()
        self.client = self._new_client()

    @staticmethod
    def _new_client() -> httpx.Client:
        # keepalive_expiry is long on purpose: the latency study measures what an idle
        # connection costs, so the client must not close idle connections itself.
        limits = httpx.Limits(max_connections=32, max_keepalive_connections=32, keepalive_expiry=900.0)
        return httpx.Client(limits=limits, follow_redirects=False)

    def close(self) -> None:
        self.client.close()

    def _token(self, auth: str) -> str | None:
        pid, key = self.cfg.project_id, self.cfg.project_key
        tokens = {
            "valid": f"{pid}:{key}",
            "none": None,
            "bad_key": f"{pid}:00000000-0000-0000-0000-000000000000",
            "id_only": pid,
            "garbage": "not-a-real-token",
        }
        if auth not in tokens:
            raise ValueError(f"unknown auth mode {auth!r}; use one of {sorted(tokens)}")
        return tokens[auth]

    def request(
        self,
        method: str,
        path: str,
        *,
        phase: str,
        label: str,
        auth: str = "valid",
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        content: bytes | None = None,
        worst_case_usd: float = 0.01,
        new_connection: bool = False,
        timeout_s: float = 240.0,
        stop_after_first_delta: bool = False,
        record: bool = True,
    ) -> Result:
        """Send one request. Never raises on HTTP or transport errors: read Result.status and Result.error.

        worst_case_usd  the most this call could cost; checked against the budget first.
        new_connection  open a fresh connection (DNS + TCP + TLS) instead of reusing the pool.
        record          False skips the raw log and the ledger row (used for intermediate task polls).
        """
        self.budget.check(phase, worst_case_usd)
        send_headers: dict[str, str] = {}
        if json_body is not None:
            content = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            send_headers["content-type"] = "application/json"
        token = self._token(auth)
        if token is not None:
            send_headers["authorization"] = f"Bearer {token}"
        for name, value in (headers or {}).items():
            send_headers[name.lower()] = str(value)

        result = Result()
        trace: dict[str, float] = {}
        started = time.perf_counter()

        def ms() -> float:
            return round((time.perf_counter() - started) * 1000.0, 2)

        def on_trace(name: str, _info: dict) -> None:
            trace.setdefault(name, ms())

        client = self._new_client() if new_connection else self.client
        try:
            with client.stream(
                method, self.base_url + path, headers=send_headers, content=content,
                timeout=timeout_s, extensions={"trace": on_trace},
            ) as response:
                result.timings["t_headers_ms"] = ms()
                result.status = response.status_code
                result.headers = {k.lower(): self.redact(v) for k, v in response.headers.items()}
                if response.headers.get("content-type", "").startswith("text/event-stream"):
                    self._read_sse(response, result, ms, stop_after_first_delta)
                else:
                    result.text = self.redact(response.read().decode("utf-8", "replace"))
                    try:
                        result.final = json.loads(result.text)
                    except ValueError:
                        result.final = None
                    result.output_text = text_of(result.final)
        except httpx.HTTPError as exc:
            result.error = self.redact(f"{type(exc).__name__}: {exc}")
        finally:
            result.timings["t_total_ms"] = ms()
            if new_connection:
                client.close()

        def span(start: str, end: str) -> float | None:
            return round(trace[end] - trace[start], 2) if start in trace and end in trace else None

        result.timings["new_connection"] = "connection.connect_tcp.started" in trace
        result.timings["tcp_connect_ms"] = span("connection.connect_tcp.started", "connection.connect_tcp.complete")
        result.timings["tls_ms"] = span("connection.start_tls.started", "connection.start_tls.complete")
        result.timings["t_request_sent_ms"] = trace.get("http11.send_request_body.complete")

        flags: list[str] = []
        model = None
        retrievals = 0
        if result.status == 200 and path in BILLABLE_PATHS:
            body = result.final if isinstance(result.final, dict) else {}
            model = body.get("model") or (json_body or {}).get("model") or "moss/fastlane-1"
            retrievals = (1 if "x-moss-retrieve-ms" in result.headers else 0) + sum(
                1 for item in body.get("output") or []
                if isinstance(item, dict) and item.get("type") == "mcp_call" and item.get("server_label") == "moss"
            )
            if not body.get("usage"):
                flags.append("usage_missing")       # for example a stream closed early on purpose
                result.est_cost_usd = max(worst_case_usd, 0.001)
            else:
                cost = estimate_cost(model, body.get("usage"), retrievals)
                if cost is None:
                    flags.append("unpriced_model")
                    cost = max(worst_case_usd, 0.01)
                result.est_cost_usd = cost
        if record:
            self._write_log(result, phase, label, method, path, auth, send_headers, content)
            self.ledger.append({
                "kind": "call", "phase": phase, "label": label, "method": method, "path": path,
                "status": result.status, "request_id": result.request_id, "model": model,
                "usage": result.usage, "retrievals": retrievals,
                "est_cost_usd": result.est_cost_usd or 0.0, "flags": flags,
                "timings": result.timings, "error": result.error, "log_file": result.log_file,
            })
        return result

    def _read_sse(self, response: httpx.Response, result: Result, ms, stop_after_first_delta: bool) -> None:
        """Parse server-sent events, timing each one at the arrival of its first line."""
        text_parts: list[str] = []
        chat: dict[str, Any] = {}
        state: dict[str, Any] = {"name": None, "data": [], "t": None, "stop": False}

        def dispatch() -> None:
            raw = self.redact("\n".join(state["data"]))
            t_ms, name = state["t"], state["name"]
            state.update(name=None, data=[], t=None)
            result.timings.setdefault("t_first_event_ms", t_ms)
            if raw == "[DONE]":
                result.events.append({"t_ms": t_ms, "type": "[DONE]"})
                return
            try:
                obj = json.loads(raw)
            except ValueError:
                result.events.append({"t_ms": t_ms, "type": name or "unparsed", "data": raw[:500]})
                return
            if not isinstance(obj, dict):
                result.events.append({"t_ms": t_ms, "type": name or "unparsed", "data": raw[:500]})
                return
            etype = obj.get("type") or name or obj.get("object") or "unknown"
            event: dict[str, Any] = {"t_ms": t_ms, "type": etype}
            delta = ""
            if etype == "response.output_text.delta":
                delta = obj.get("delta") or ""
            elif etype in RESPONSES_TERMINAL:
                result.final = obj.get("response")
            elif obj.get("object") == "chat.completion.chunk":
                choices = obj.get("choices") or []
                chat.setdefault("model", obj.get("model"))
                chat["last_chunk_choices_len"] = len(choices)
                if choices and isinstance(choices[0], dict):
                    delta = (choices[0].get("delta") or {}).get("content") or ""
                    if choices[0].get("finish_reason"):
                        chat["finish_reason"] = choices[0]["finish_reason"]
                if obj.get("usage"):
                    chat["usage"] = obj["usage"]
            if "error" in obj or "mcp_call" in etype or etype == "moss_tool_step":
                event["data"] = obj
            if delta:
                text_parts.append(delta)
                result.timings.setdefault("t_first_delta_ms", t_ms)
                if stop_after_first_delta:
                    state["stop"] = True
            result.events.append(event)

        for line in response.iter_lines():
            if line == "":
                if state["data"]:
                    dispatch()
                    if state["stop"]:
                        break
                else:
                    state.update(name=None, t=None)
                continue
            if line.startswith(":"):
                continue
            if state["t"] is None:
                state["t"] = ms()
            field_name, _, value = line.partition(":")
            value = value[1:] if value.startswith(" ") else value
            if field_name == "event":
                state["name"] = value
            elif field_name == "data":
                state["data"].append(value)
        if state["data"] and not state["stop"]:
            dispatch()
        if result.final is None and chat:
            result.final = {"object": "chat.completion.stream", **chat}
        result.output_text = "".join(text_parts) or text_of(result.final)

    def _write_log(self, result: Result, phase: str, label: str, method: str, path: str, auth: str,
                   send_headers: dict[str, str], content: bytes | None) -> None:
        safe_headers = dict(send_headers)
        if "authorization" in safe_headers:
            safe_headers["authorization"] = f"Bearer <redacted:{auth}>"
        if "x-moss-provider-key" in safe_headers:
            safe_headers["x-moss-provider-key"] = "<redacted>"
        body_text = (content or b"").decode("utf-8", "replace")
        log = {
            "label": label, "phase": phase,
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "request": {
                "method": method, "path": path, "auth_mode": auth, "headers": safe_headers,
                "body": body_text[:MAX_LOGGED_REQUEST_CHARS],
                "body_bytes": len(content or b""),
                "body_sha256": hashlib.sha256(content or b"").hexdigest(),
            },
            "response": {
                "status": result.status, "headers": result.headers,
                "body": result.final if result.final is not None else result.text[:MAX_LOGGED_RESPONSE_CHARS],
            },
            "output_text": result.output_text,
            "events": result.events,
            "timings": result.timings,
            "est_cost_usd": result.est_cost_usd,
            "error": result.error,
        }
        text = self.redact(json.dumps(log, indent=1, ensure_ascii=False))
        if len(text) > MAX_LOGGED_RESPONSE_CHARS * 2:
            log["response"]["body"] = "<omitted: too large; see body_sha256 of the request and the status>"
            text = self.redact(json.dumps(log, indent=1, ensure_ascii=False))
        folder = self.raw_dir / phase
        safe_label = re.sub(r"[^A-Za-z0-9._-]+", "_", label)[:80]
        with self._lock:
            folder.mkdir(parents=True, exist_ok=True)
            number = len(list(folder.glob("*.json"))) + 1
            target = folder / f"{number:04d}-{safe_label}.json"
            target.write_text(text, encoding="utf-8")
        result.log_file = str(target.relative_to(self.raw_dir.parent.parent)) if self._inside_repo(target) else str(target)

    def _inside_repo(self, target: Path) -> bool:
        try:
            target.relative_to(self.raw_dir.parent.parent)
            return True
        except ValueError:
            return False
