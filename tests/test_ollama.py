"""Tests for Local LLM (Ollama) integration over real local HTTP."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from hwassist import web
from hwassist.agent import Agent
from hwassist.backends import BackendError, OllamaBackend, ollama_status
from hwassist.executor import FixtureRunner
from hwassist.fixtures import SAMPLE_LAPTOP


class _FakeOllamaServer:
    def __init__(self, script):
        self.script = list(script)
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_GET(self):
                if self.path == "/api/tags":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"models": [{"name": "llama3.2:latest"}]}).encode())
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(n).decode())
                outer.requests.append(body)
                status, resp = outer.script.pop(0)
                if callable(resp):
                    resp = resp()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write((resp if isinstance(resp, str) else json.dumps(resp)).encode())

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self._t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self._t.start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def test_ollama_unreachable_and_status():
    st = ollama_status(base_url="http://127.0.0.1:1", timeout_s=0.3)
    assert st["available"] is False
    ag = Agent(FixtureRunner(SAMPLE_LAPTOP, privileged=True), OllamaBackend(base_url="http://127.0.0.1:1"), fallback=None)
    ans = ag.ask("What CPU do I have?")
    assert ans.backend == "ollama"
    assert "not reachable" in ans.text.lower() or "failed" in ans.text.lower()


def test_ollama_native_tool_calling_and_invalid_tool_rejected():
    fake = _FakeOllamaServer([
        (200, {"message": {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "get_cpu_info", "arguments": {}}}]}}),
        (200, {"message": {"role": "assistant", "content": "You have an Intel Core i5-1235U CPU."}}),
    ])
    try:
        st = ollama_status(base_url=fake.url)
        assert st["available"] is True and "llama3.2:latest" in st["models"]
        ag = Agent(FixtureRunner(SAMPLE_LAPTOP, privileged=True), OllamaBackend(model="llama3.2", base_url=fake.url), fallback=None)
        ans = ag.ask("What CPU do I have?")
        assert ans.backend == "ollama"
        assert "i5-1235U" in ans.text
        assert [t.tool for t in ans.trace] == ["get_cpu_info"]
    finally:
        fake.close()

    # Invalid/arbitrary tool requested by model must be rejected by execute_tool
    fake_bad = _FakeOllamaServer([
        (200, {"message": {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "run_shell", "arguments": {"cmd": "rm -rf /"}}}]}}),
        (200, {"message": {"role": "assistant", "content": "I cannot run shell commands."}}),
    ])
    try:
        ag = Agent(FixtureRunner(SAMPLE_LAPTOP, privileged=True), OllamaBackend(base_url=fake_bad.url), fallback=None)
        ans = ag.ask("What CPU do I have?")
        assert ans.trace[0].ok is False
        assert "Unknown tool" in (ans.trace[0].error or "")
    finally:
        fake_bad.close()


def test_ollama_structured_adapter_fallback_and_errors():
    # Model does not support native tools (HTTP 400) -> structured JSON adapter
    fake = _FakeOllamaServer([
        (400, {"error": "registry.ollama.ai/library/phi:latest does not support tools"}),
        (200, {"message": {"role": "assistant", "content": '{"tool_calls": [{"name": "get_memory_info", "args": {}}]}'}}),
        (400, {"error": "does not support tools"}),
        (200, {"message": {"role": "assistant", "content": "You have 16 GB of RAM installed."}}),
    ])
    try:
        ag = Agent(FixtureRunner(SAMPLE_LAPTOP, privileged=True), OllamaBackend(model="phi", base_url=fake.url), fallback=None)
        ans = ag.ask("How much RAM do I have?")
        assert "16 GB" in ans.text
        assert [t.tool for t in ans.trace] == ["get_memory_info"]
    finally:
        fake.close()

    # Missing model (HTTP 404)
    fake_404 = _FakeOllamaServer([(404, {"error": "model 'missing' not found"})])
    try:
        b = OllamaBackend(model="missing", base_url=fake_404.url)
        with pytest.raises(BackendError) as ei:
            b.start_turn("What CPU?")
        assert "not installed" in str(ei.value)
    finally:
        fake_404.close()

    # Timeout
    def _slow():
        time.sleep(0.4)
        return {"message": {"content": "late"}}

    fake_to = _FakeOllamaServer([(200, _slow)])
    try:
        b = OllamaBackend(base_url=fake_to.url)
        b.TIMEOUT_S = 0.05
        with pytest.raises(BackendError) as ei:
            b.start_turn("What CPU?")
        assert "timed out" in str(ei.value).lower()
    finally:
        fake_to.close()


def test_api_status_and_local_engine_option(monkeypatch):
    monkeypatch.setattr(web, "HOSTED", False)
    c = TestClient(web.app)
    s = c.get("/api/status").json()
    assert any(e["id"] == "local" for e in s["engines"])
