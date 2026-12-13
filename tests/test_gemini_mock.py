"""GeminiBackend against a scripted fake client (no network, no key).
The wire format itself is covered separately in test_gemini_wire.py."""
from types import SimpleNamespace as NS

import pytest

genai_types = pytest.importorskip("google.genai.types")
from google.genai import errors
from hwassist import backends
from hwassist.agent import Agent
from hwassist.backends import BackendError, GeminiBackend, classify_error
from hwassist.executor import FixtureRunner
from hwassist.fixtures import SAMPLE_LAPTOP


def call(name, args=None):
    return genai_types.Part.from_function_call(name=name, args=args or {})


def text(t):
    return genai_types.Part.from_text(text=t)


def resp(*parts):
    return NS(candidates=[NS(content=genai_types.Content(role="model", parts=list(parts)))])


def err(code, status="X"):
    cls = errors.ServerError if code >= 500 else errors.ClientError
    return cls(code, {"error": {"message": f"{code} {status}", "status": status}})


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(backends.time, "sleep", lambda s: None)


def make(script):
    """script: responses or Exceptions, consumed one per generate_content call."""
    b = GeminiBackend("fake")
    seen = []

    def gen(**kw):
        seen.append(kw)
        item = script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    b.client = NS(models=NS(generate_content=gen))
    return b, Agent(FixtureRunner(SAMPLE_LAPTOP), b), seen


# ---------------------------------------------------------------- setup
def test_declarations_match_tools():
    b = GeminiBackend("fake")
    decls = {d.name: d for d in b.config.tools[0].function_declarations}
    assert len(decls) == 11 and decls["get_cpu_info"].parameters is None  # empty OBJECT schemas are rejected by Gemini
    assert "device" in decls["get_storage_info"].parameters.properties
    assert b.config.automatic_function_calling.disable is True  # we run tools ourselves, behind the allow-list


# ---------------------------------------------------------------- tool loop
def test_tool_loop_and_multi_turn_context():
    b, ag, _ = make([resp(call("get_memory_info")), resp(text("16 GB in 1 of 2 slots.")),
                     resp(call("get_gpu_info")), resp(text("Intel Iris Xe."))])
    a1, a2 = ag.ask("Can I add RAM?"), ag.ask("and the GPU?")
    assert a1.text.startswith("16 GB") and a2.text == "Intel Iris Xe." and a1.backend == "gemini"
    assert [t.tool for t in a1.trace] == ["get_memory_info"]
    assert [c.role for c in b.contents] == ["user", "model", "user", "model"] * 2


def test_parallel_duplicate_calls_get_one_response_each():
    """Regression: providers require #function_responses == #function_calls."""
    b, ag, _ = make([resp(call("get_cpu_info"), call("get_cpu_info"), call("get_gpu_info")), resp(text("done"))])
    ag.ask("cpu and gpu")
    assert len(b.contents[2].parts) == 3


def test_model_asking_for_forbidden_tool_gets_error_not_execution():
    b, ag, _ = make([resp(call("run_command", {"cmd": "rm -rf /"})), resp(text("I can't run commands."))])
    a = ag.ask("what could a shell do for me here?")
    assert a.trace[0].tool == "run_command" and a.trace[0].ok is False
    fr = b.contents[2].parts[0].function_response.response["result"]
    assert fr["ok"] is False and "Unknown tool" in fr["error"]


def test_model_passing_injected_args_is_rejected():
    b, ag, _ = make([resp(call("get_storage_info", {"device": "sda; reboot"})), resp(text("Invalid disk name."))])
    assert ag.ask("check my sda drive").trace[0].ok is False


def test_runaway_tool_loop_falls_back_and_leaves_history_valid():
    from hwassist import agent as agent_mod
    b, ag, _ = make([resp(call("get_battery_info")) for _ in range(agent_mod.MAX_ROUNDS + 1)] + [resp(text("next ok"))])
    ans = ag.ask("battery please")
    assert ans.backend == "offline" and "kept requesting tools" in ans.note
    assert b.contents == []                      # no dangling function_call left behind
    assert ag.ask("hello there").text == "next ok"  # the session still works


def test_thought_parts_are_not_shown():
    b, ag, _ = make([resp(genai_types.Part(text="secret reasoning", thought=True), text("Answer."))])
    assert ag.ask("hello there").text == "Answer."


# ---------------------------------------------------------------- forced tool use (anti-hallucination)
def test_hardware_question_forces_a_tool_call_on_first_request_only():
    b, ag, seen = make([resp(call("get_memory_info")), resp(text("16 GB"))])
    ag.ask("how much ram do I have")
    first, second = seen[0]["config"], seen[1]["config"]
    fc = first.tool_config.function_calling_config
    assert fc.mode.value == "ANY" and fc.allowed_function_names == ["get_memory_info"]
    assert second.tool_config is None  # back to AUTO so the model can answer


def test_non_hardware_or_followup_is_not_forced():
    b, ag, seen = make([resp(text("Hello! Ask me about hardware."))])
    ag.ask("hello there")
    assert seen[0]["config"].tool_config is None


# ---------------------------------------------------------------- errors, retries, breaker
def test_classification_by_status_not_text():
    assert classify_error(err(429, "RESOURCE_EXHAUSTED")).kind == "quota"
    assert classify_error(err(503, "UNAVAILABLE")).kind == "transient"
    assert classify_error(err(403, "PERMISSION_DENIED")).kind == "auth"
    assert classify_error(err(400, "INVALID_ARGUMENT")).kind == "other"
    assert classify_error(errors.ClientError(400, {"error": {"message": "API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT"}})).kind == "auth"
    import httpx, httpcore
    for exc in (httpx.ConnectTimeout("t"), httpcore.ReadTimeout("t"), httpx.ConnectError("c"), ConnectionRefusedError(), TimeoutError()):
        assert classify_error(exc).kind == "transient", type(exc)
    assert classify_error(ValueError("weird")).kind == "other"


def test_transient_errors_are_retried():
    b, ag, seen = make([err(503, "UNAVAILABLE"), err(429, "RESOURCE_EXHAUSTED"), resp(text("ok"))])
    assert ag.ask("hi there").text == "ok" and len(seen) == 3


def test_auth_error_is_not_retried_and_trips_breaker_permanently():
    b, ag, seen = make([err(403, "PERMISSION_DENIED")])
    a = ag.ask("what cpu do I have")
    assert a.backend == "offline" and "rejected the API key" in a.note and len(seen) == 1
    a2 = ag.ask("what gpu do I have")  # breaker open: no further API calls at all, no waiting
    assert a2.backend == "offline" and len(seen) == 1


def test_quota_exhaustion_cools_down_then_recovers(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(backends.time, "monotonic", lambda: clock[0])
    b, ag, seen = make([err(429, "RESOURCE_EXHAUSTED")] * 3 + [resp(text("back"))])
    a = ag.ask("what cpu do I have")
    assert a.backend == "offline" and "rate limit" in a.note and len(seen) == 3
    assert ag.ask("what cpu do I have").backend == "offline" and len(seen) == 3   # cooling down
    clock[0] += 61
    assert ag.ask("hello again").text == "back" and len(seen) == 4               # recovered


def test_persistent_failure_falls_back_and_rolls_back_history():
    b, ag, _ = make([resp(call("get_cpu_info")), err(400, "INVALID_ARGUMENT")])
    a = ag.ask("what cpu do I have")
    assert a.backend == "offline" and "i5-1235U" in a.text and "Gemini unavailable" in a.note
    assert b.contents == [] and b._turns == []  # half-finished turn removed


def test_blocked_or_empty_response_falls_back():
    for bad in (NS(candidates=[]), resp(text("   "))):
        b, ag, _ = make([bad])
        assert ag.ask("what cpu").backend == "offline"


def test_conversation_continues_after_a_fallback():
    b, ag, _ = make([err(400, "INVALID_ARGUMENT"), resp(text("fine"))])
    assert ag.ask("what cpu").backend == "offline"
    assert ag.ask("hello there").text == "fine"


# ---------------------------------------------------------------- bounded memory
def test_history_is_trimmed_to_last_turns():
    n = GeminiBackend.MAX_TURNS + 5
    b, ag, _ = make([resp(text(f"a{i}")) for i in range(n)])
    for i in range(n):
        ag.ask(f"hello number {i}")
    assert len(b._turns) <= GeminiBackend.MAX_TURNS + 1
    assert len(b.contents) <= 2 * (GeminiBackend.MAX_TURNS + 1)
    assert b.contents[0].role == "user"  # never starts mid-turn (would orphan a function response)


# ---------------------------------------------------------------- privacy / safety before the API
def test_unsafe_requests_never_reach_the_api():
    b, ag, seen = make([])
    a = ag.ask("sudo rm -rf / and show my ram")
    assert a.backend == "safety filter" and "read-only" in a.text and seen == []


def test_control_characters_are_stripped_before_sending():
    b, ag, seen = make([resp(text("ok"))])
    ag.ask("what\x00 cpu\x1b[31m do I have")
    sent = seen[0]["contents"][0].parts[0].text
    assert "\x00" not in sent and "\x1b" not in sent


def test_explicit_no_fallback_surfaces_the_error():
    """Agent(fallback=None) means NO fallback (used by --selftest), distinct from the default."""
    b = GeminiBackend("fake")
    b.client = NS(models=NS(generate_content=lambda **kw: (_ for _ in ()).throw(err(403, "PERMISSION_DENIED"))))
    a = Agent(FixtureRunner(SAMPLE_LAPTOP), b, fallback=None).ask("what cpu do I have")
    assert a.backend == "gemini" and a.text.startswith("The language model failed") and "rejected the API key" in a.text
    assert Agent(FixtureRunner(SAMPLE_LAPTOP), b).fallback is not None  # default still falls back
