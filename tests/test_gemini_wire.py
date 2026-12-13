"""Real google-genai SDK -> real HTTP -> local fake Gemini REST server.

Verifies request serialization (tools, systemInstruction, toolConfig, functionResponse),
response parsing, and error/timeout handling over actual HTTP. It cannot prove that Google
accepts the request; `python -m hwassist --selftest` does that with a real key.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip("google.genai")
from hwassist import backends
from hwassist.agent import Agent
from hwassist.backends import GeminiBackend
from hwassist.executor import FixtureRunner
from hwassist.fixtures import SAMPLE_LAPTOP


class Fake:
    def __init__(self):
        self.script, self.requests, self.headers = [], [], []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append({"path": self.path, "body": body})
                outer.headers.append(dict(self.headers))
                item = outer.script.pop(0)
                if callable(item):
                    item = item()
                status, payload = item if isinstance(item, tuple) else (200, item)
                raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


def cand(*parts):
    return {"candidates": [{"content": {"role": "model", "parts": list(parts)}, "finishReason": "STOP"}]}


def fcall(name, args=None):
    return cand({"functionCall": {"name": name, "args": args or {}}})


def txt(t):
    return cand({"text": t})


def gerr(code, status, msg="x"):
    return (code, {"error": {"code": code, "message": msg, "status": status}})


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(backends.time, "sleep", lambda s: None)
    f = Fake()
    yield f
    f.srv.shutdown()


def agent(fake):
    b = GeminiBackend("test-key-123", base_url=fake.url)
    return Agent(FixtureRunner(SAMPLE_LAPTOP), b), b


def test_full_tool_calling_round_trip_over_http(fake):
    fake.script = [fcall("get_memory_info"), txt("You have 16 GB in 1 of 2 slots; max 64 GB.")]
    ag, _ = agent(fake)
    ans = ag.ask("Can I add more RAM?")
    assert ans.backend == "gemini" and "64 GB" in ans.text and [t.tool for t in ans.trace] == ["get_memory_info"]

    r1, r2 = fake.requests[0]["body"], fake.requests[1]["body"]
    assert ":generateContent" in fake.requests[0]["path"] and "gemini-2.5-flash" in fake.requests[0]["path"]
    assert fake.headers[0].get("x-goog-api-key") == "test-key-123"
    # request 1: system prompt, 7 read-only tools, forced tool use, user text
    assert "read-only" in r1["systemInstruction"]["parts"][0]["text"] and "Environment" not in r1["systemInstruction"]["parts"][0]["text"]
    names = [d["name"] for d in r1["tools"][0]["functionDeclarations"]]
    assert len(names) == 11 and all(n.startswith("get_") for n in names)
    storage = next(d for d in r1["tools"][0]["functionDeclarations"] if d["name"] == "get_storage_info")
    assert storage["parameters"]["properties"]["device"]["type"] == "STRING"
    assert "parameters" not in next(d for d in r1["tools"][0]["functionDeclarations"] if d["name"] == "get_cpu_info")
    fcc = r1["toolConfig"]["functionCallingConfig"]
    assert fcc["mode"] == "ANY" and fcc["allowedFunctionNames"] == ["get_memory_info"]
    assert r1["generationConfig"]["temperature"] == 0.1 and r1["generationConfig"]["maxOutputTokens"] == 800
    assert r1["contents"] == [{"role": "user", "parts": [{"text": "Can I add more RAM?"}]}]
    # request 2: model's function call echoed back + our function response, no forced mode
    c = r2["contents"]
    assert [x["role"] for x in c] == ["user", "model", "user"]
    assert c[1]["parts"][0]["functionCall"]["name"] == "get_memory_info"
    fr = c[2]["parts"][0]["functionResponse"]
    assert fr["name"] == "get_memory_info" and fr["response"]["result"]["ok"] is True
    assert fr["response"]["result"]["data"]["upgrade"]["board_max_human"] == "64 GB"
    assert "toolConfig" not in r2 or r2["toolConfig"].get("functionCallingConfig", {}).get("mode") != "ANY"


def test_multi_turn_history_is_sent(fake):
    fake.script = [fcall("get_memory_info"), txt("16 GB."), fcall("get_gpu_info"), txt("Iris Xe.")]
    ag, _ = agent(fake)
    ag.ask("how much ram")
    ag.ask("and what about the GPU?")
    roles = [x["role"] for x in fake.requests[2]["body"]["contents"]]
    assert roles == ["user", "model", "user", "model", "user"]  # whole conversation, incl. tool turns


def test_parallel_calls_and_args_over_http(fake):
    fake.script = [cand({"functionCall": {"name": "get_storage_info", "args": {"device": "nvme0n1"}}},
                        {"functionCall": {"name": "get_cpu_info", "args": {}}}), txt("done")]
    ag, _ = agent(fake)
    ans = ag.ask("tell me about nvme0n1 and the cpu")
    assert [t.ok for t in ans.trace] == [True, True] and ans.trace[0].args == {"device": "nvme0n1"}
    assert len(fake.requests[1]["body"]["contents"][-1]["parts"]) == 2


def test_thinking_parts_never_reach_the_user(fake):
    fake.script = [cand({"text": "internal chain of thought", "thought": True}, {"text": "The answer."})]
    assert agent(fake)[0].ask("hello there").text == "The answer."


def test_429_then_success_is_retried_over_http(fake):
    fake.script = [gerr(429, "RESOURCE_EXHAUSTED"), gerr(503, "UNAVAILABLE"), txt("ok")]
    ans = agent(fake)[0].ask("hello there")
    assert ans.text == "ok" and ans.backend == "gemini" and len(fake.requests) == 3


def test_invalid_api_key_falls_back_immediately_and_stops_calling(fake):
    fake.script = [gerr(400, "INVALID_ARGUMENT", "API key not valid. Please pass a valid API key.")]
    ag, _ = agent(fake)
    a = ag.ask("what cpu do I have")
    assert a.backend == "offline" and "rejected the API key" in a.note and len(fake.requests) == 1
    assert ag.ask("what gpu do I have").backend == "offline" and len(fake.requests) == 1


def test_server_timeout_falls_back(fake, monkeypatch):
    monkeypatch.setattr(GeminiBackend, "TIMEOUT_MS", 300)
    monkeypatch.setattr(GeminiBackend, "ATTEMPTS", 1)
    fake.script = [lambda: (threading.Event().wait(1.0), txt("too late"))[1]]  # not time.sleep: the fixture stubs it
    a = agent(fake)[0].ask("what cpu do I have")
    assert a.backend == "offline" and "i5-1235U" in a.text and "network or timeout" in a.note


def test_garbage_200_response_falls_back(fake):
    fake.script = [(200, b"<html>captive portal</html>")]
    a = agent(fake)[0].ask("what cpu do I have")
    assert a.backend == "offline" and "i5-1235U" in a.text


def test_safety_blocked_prompt_falls_back(fake):
    fake.script = [{"promptFeedback": {"blockReason": "SAFETY"}}]
    assert agent(fake)[0].ask("what cpu do I have").backend == "offline"


# ---------------------------------------------------------------- the user-facing `--selftest` command
def run_selftest(fake, monkeypatch, capsys):
    from hwassist import cli
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("GEMINI_BASE_URL", fake.url)
    code = cli.selftest()
    return code, capsys.readouterr().out


def test_selftest_passes_with_working_gemini(fake, monkeypatch, capsys):
    fake.script = [fcall("get_cpu_info"), txt("An Intel CPU."), fcall("get_memory_info"), txt("3.7 GB free.")]
    code, out = run_selftest(fake, monkeypatch, capsys)
    assert out.count("PASS  'What CPU") == 1 and out.count("PASS  'And how much RAM") == 1
    assert fake.requests[1]["body"]["contents"][-1]["parts"][0]["functionResponse"]["name"] == "get_cpu_info"
    assert len(fake.requests[2]["body"]["contents"]) == 5  # second question carried the first one's context


def test_selftest_fails_loudly_on_rejected_key(fake, monkeypatch, capsys):
    fake.script = [gerr(403, "PERMISSION_DENIED", "API key not valid")] * 2
    code, out = run_selftest(fake, monkeypatch, capsys)
    assert code == 1 and "FAIL" in out and "rejected the API key" in out
