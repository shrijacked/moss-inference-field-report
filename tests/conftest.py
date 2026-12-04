"""A fake Moss on 127.0.0.1 so the harness is tested offline: no network, no credits spent."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from mossfr.config import Config
from mossfr.http import MossHTTP
from mossfr.ledger import Budget, Ledger

PROJECT_ID = "11111111-2222-3333-4444-555555555555"
PROJECT_KEY = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
VALID = f"Bearer {PROJECT_ID}:{PROJECT_KEY}"
TASK_ID = "task_" + "ab" * 16


class FakeMoss(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    state = {"task_polls": 0, "replies": {}}

    def log_message(self, *args):  # keep test output quiet
        pass

    def _json(self, status, body, headers=None):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Moss-Request-Id", "req_test_1")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _sse(self, frames, delay=0.05):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("X-Moss-Request-Id", "req_test_sse")
        self.send_header("X-Moss-Retrieve-Ms", "7")
        self.send_header("Connection", "close")
        self.end_headers()
        for frame in frames:
            time.sleep(delay)
            self.wfile.write(frame.encode())
            self.wfile.flush()

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}")

    def do_GET(self):
        if self.path == "/v1/models":
            return self._json(200, {"object": "list", "data": [{"id": "moss/fastlane-1"}]})
        if self.headers.get("Authorization") != VALID:
            return self._json(401, {"error": {"message": "Missing bearer token", "type": "authentication_error"}})
        if self.path == f"/v1/tasks/{TASK_ID}":
            self.state["task_polls"] += 1
            done = self.state["task_polls"] >= 3
            task = {"id": TASK_ID, "object": "task", "status": "completed" if done else "running"}
            if done:
                task["usage"] = {"cost": {"model_usd": 0.03, "browser_usd": 0.001, "traffic_usd": None, "total_usd": 0.031}}
                task["result"] = {"output_text": "opens 07:25", "output": None}
            return self._json(200, task)
        return self._json(404, {"error": {"message": "No such task", "type": "not_found_error", "code": "not_found_error"}})

    def do_POST(self):
        body = self._body()
        if self.headers.get("Authorization") != VALID:
            return self._json(401, {"error": {"message": "Missing bearer token", "type": "authentication_error",
                                              "code": "authentication_error"}})
        if self.path == "/v1/tasks":
            return self._json(202, {"id": TASK_ID, "object": "task", "status": "queued"})
        if self.path == "/v1/responses":
            if "previous_response_id" in body:
                return self._json(400, {"error": {"message": "previous_response_id is not supported.",
                                                  "type": "invalid_request_error", "code": "unsupported_parameter"}})
            if body.get("input") == "leak":
                return self._json(429, {"error": {"message": f"Rate limit reached for project {PROJECT_ID}",
                                                  "type": "requests", "code": "rate_limit_exceeded"}},
                                  {"Retry-After": "1"})
            response = {"id": "resp_1", "object": "response", "status": "completed", "model": "moss/fastlane-1",
                        "store": False,
                        "output": [{"type": "message", "content": [{"type": "output_text", "text": "Yes, we ship."}]}],
                        "usage": {"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 400}, "output_tokens": 100}}
            if not body.get("stream"):
                return self._json(200, response, {"X-Moss-Retrieve-Ms": "7"})
            frames = [
                'event: response.created\ndata: {"type": "response.created"}\n\n',
                'event: response.output_text.delta\ndata: {"type": "response.output_text.delta", "delta": "Yes, "}\n\n',
                'event: response.output_text.delta\ndata: {"type": "response.output_text.delta", "delta": "we ship."}\n\n',
                "event: response.completed\ndata: " + json.dumps({"type": "response.completed", "response": response}) + "\n\n",
            ]
            return self._sse(frames)
        if self.path == "/v1/chat/completions":
            frames = [
                'data: {"object": "chat.completion.chunk", "model": "moss/fastlane-1", "choices": [{"index": 0, "delta": {"role": "assistant", "content": "Yes"}, "finish_reason": null}]}\n\n',
                'data: {"object": "chat.completion.chunk", "model": "moss/fastlane-1", "choices": [{"index": 0, "delta": {"content": "."}, "finish_reason": "stop"}]}\n\n',
                'data: {"object": "chat.completion.chunk", "model": "moss/fastlane-1", "choices": [], "usage": {"prompt_tokens": 165, "completion_tokens": 7, "total_tokens": 172}}\n\n',
                "data: [DONE]\n\n",
            ]
            return self._sse(frames)
        return self._json(404, {"error": {"message": "not found", "type": "not_found_error"}})


@pytest.fixture()
def server():
    FakeMoss.state = {"task_polls": 0, "replies": {}}
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeMoss)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture()
def http(server, tmp_path):
    ledger = Ledger(tmp_path / "results" / "ledger.jsonl")
    budget = Budget(ledger, 1.00, {"smoke": 0.50, "claims-inference": 0.50, "claims-tasks": 0.50})
    client = MossHTTP(Config(PROJECT_ID, PROJECT_KEY), ledger, budget, tmp_path / "results" / "raw", base_url=server)
    yield client
    client.close()
