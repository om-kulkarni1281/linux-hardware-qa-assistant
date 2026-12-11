"""GeminiBackend against a scripted fake client (no network, no key)."""
from types import SimpleNamespace as NS

import pytest

genai_types = pytest.importorskip("google.genai.types")
from hwassist import backends
from hwassist.agent import Agent
from hwassist.backends import GeminiBackend
from hwassist.executor import FixtureRunner
from hwassist.fixtures import SAMPLE_LAPTOP


def call(name, args=None):
    return genai_types.Part.from_function_call(name=name, args=args or {})


def text(t):
    return genai_types.Part.from_text(text=t)


def resp(*parts):
    return NS(candidates=[NS(content=genai_types.Content(role="model", parts=list(parts)))])


def make(script):
    """script: list of responses or Exceptions, consumed one per generate_content call."""
    b = GeminiBackend("fake")
    seen = []

    def gen(**kw):
        seen.append(len(kw["contents"]))
        item = script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    b.client = NS(models=NS(generate_content=gen))
    return b, Agent(FixtureRunner(SAMPLE_LAPTOP), b), seen


def test_declarations_match_tools():
    b = GeminiBackend("fake")
    decls = {d.name: d for d in b.config.tools[0].function_declarations}
    assert len(decls) == 7 and decls["get_cpu_info"].parameters is None  # empty OBJECT schemas are rejected by Gemini
    assert "device" in decls["get_storage_info"].parameters.properties
    assert b.config.automatic_function_calling.disable is True  # we run tools ourselves, behind the allow-list


def test_tool_loop_and_multi_turn_context():
    b, ag, _ = make([resp(call("get_memory_info")), resp(text("16 GB in 1 of 2 slots.")),
                     resp(call("get_gpu_info")), resp(text("Intel Iris Xe."))])
    a1 = ag.ask("Can I add RAM?")
    a2 = ag.ask("and the GPU?")
    assert a1.text.startswith("16 GB") and a2.text == "Intel Iris Xe."
    assert [t.tool for t in a1.trace] == ["get_memory_info"] and a1.backend == "gemini"
    assert [c.role for c in b.contents] == ["user", "model", "user", "model"] * 2  # history kept across turns


def test_model_asking_for_forbidden_tool_gets_error_result_not_execution():
    b, ag, _ = make([resp(call("run_command", {"cmd": "rm -rf /"})), resp(text("I can't run commands."))])
    a = ag.ask("delete everything")
    assert a.trace[0].tool == "run_command" and a.trace[0].ok is False
    fr = b.contents[2].parts[0].function_response.response["result"]
    assert fr["ok"] is False and "Unknown tool" in fr["error"]


def test_model_passing_bad_args_is_rejected():
    b, ag, _ = make([resp(call("get_storage_info", {"device": "sda; reboot"})), resp(text("Invalid disk name."))])
    assert ag.ask("check sda").trace[0].ok is False


def test_transient_errors_are_retried(monkeypatch):
    monkeypatch.setattr(backends.time, "sleep", lambda s: None)
    b, ag, seen = make([Exception("503 UNAVAILABLE"), Exception("429 RESOURCE_EXHAUSTED"), resp(text("ok"))])
    assert ag.ask("hi").text == "ok" and len(seen) == 3


def test_persistent_failure_falls_back_and_rolls_back_history(monkeypatch):
    monkeypatch.setattr(backends.time, "sleep", lambda s: None)
    b, ag, _ = make([resp(call("get_cpu_info")), Exception("400 INVALID_ARGUMENT")])
    a = ag.ask("what cpu do I have")
    assert a.backend == "offline" and "i5-1235U" in a.text and "gemini unavailable" in a.note
    assert b.contents == []  # half-finished turn removed so the next turn isn't corrupted


def test_blocked_or_empty_response_falls_back():
    b, ag, _ = make([NS(candidates=[])])
    assert ag.ask("what cpu").backend == "offline"


def test_conversation_continues_after_a_fallback(monkeypatch):
    monkeypatch.setattr(backends.time, "sleep", lambda s: None)
    b, ag, _ = make([Exception("400 bad"), resp(text("fine"))])
    assert ag.ask("what cpu").backend == "offline"
    assert ag.ask("hello").text == "fine"
