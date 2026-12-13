"""Conversation orchestration: LLM <-> allow-listed tools, with caching, tracing and fallback."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .backends import BackendError, OfflineBackend, route_topics
from .guard import REFUSAL, clean_input, is_unsafe
from .tools import TOOL_MAP, TOOLS, execute_tool

_DEFAULT = object()  # sentinel: Agent(fallback=None) must mean "no fallback", not "default fallback"
MAX_ROUNDS = 5
MAX_TOOL_CALLS = 12     # per question: a runaway model can't loop on commands
TURN_DEADLINE_S = 45   # whole question, across LLM rounds; then we fall back to offline


def capability_summary(runner) -> str:
    if getattr(runner, "platform_name", "linux") == "windows":
        cmds = ["win_cpu", "win_mem_dimm", "win_storage", "win_gpu", "win_network", "win_battery", "nvidia_smi"]
        have = [c for c in cmds if runner.available(c)]
        return f"Windows CIM sources present: {', '.join(have) or 'none'}."
    cmds = ["lscpu", "lsblk", "free", "lspci", "nvidia_smi", "dmidecode_memory"]
    have = [c for c in cmds if runner.available(c)]
    miss = [c for c in cmds if c not in have]
    return f"data sources present: {', '.join(have) or 'none'}; missing: {', '.join(miss) or 'none'}. (dmidecode needs a one-time sudo rule.)"


@dataclass
class TraceEntry:
    tool: str
    args: Dict[str, Any]
    ok: bool
    cached: bool
    ms: int
    error: Optional[str] = None


@dataclass
class Answer:
    text: str
    trace: List[TraceEntry] = field(default_factory=list)
    backend: str = ""
    note: Optional[str] = None
    elapsed_ms: int = 0


class Agent:
    def __init__(self, runner, backend, fallback=_DEFAULT):
        self.runner, self.backend = runner, backend
        if fallback is _DEFAULT:
            fallback = OfflineBackend() if backend.name != "offline" else None
        self.fallback = fallback
        self._lock = threading.RLock()  # web server calls us from a thread pool
        self._cache: Dict[str, tuple] = {}  # key -> (expires_at, result): follow-ups don't re-run commands

    def reset(self):
        with self._lock:
            self.backend.reset()
            self._cache.clear()

    def overview(self, fresh: bool = False) -> Dict[str, dict]:
        """Run every tool once (hardware dashboard). fresh=True bypasses the cache."""
        with self._lock:
            if fresh:
                self._cache.clear()
            trace: List[TraceEntry] = []
            return {t.name: self._run_tool(t.name, {}, trace) for t in TOOLS if t.name not in ("get_health_score", "get_root_cause_analysis", "get_benchmark_results", "get_upgrade_recommendations")}

    def _run_tool(self, name: str, args: dict, trace: List[TraceEntry]) -> dict:
        key = name + repr(sorted(args.items()))
        hit = self._cache.get(key)
        if hit and hit[0] > time.time():
            trace.append(TraceEntry(name, args, hit[1]["ok"], True, 0))
            return hit[1]
        res = execute_tool(self.runner, name, args)
        trace.append(TraceEntry(name, args, res["ok"], False, res.get("ms", 0), res.get("error")))
        if res["ok"]:
            self._cache[key] = (time.time() + TOOL_MAP[name].ttl, res)
        return res

    def _turn(self, backend, text: str, trace: List[TraceEntry]) -> str:
        deadline = time.monotonic() + TURN_DEADLINE_S
        hint = route_topics(text) if backend.name != "offline" else None
        reply = backend.start_turn(text, force_tools=hint or None)
        executed = 0
        for _ in range(MAX_ROUNDS):
            if not reply.tool_calls:
                return reply.text or "I couldn't produce an answer."
            if time.monotonic() > deadline:
                raise BackendError("the model took too long", "transient")
            done, results = {}, []
            for name, args in reply.tool_calls:  # one response per call: providers require the counts to match
                k = (name, repr(sorted(args.items())))
                if k not in done:
                    if executed >= MAX_TOOL_CALLS:
                        done[k] = {"ok": False, "error": "tool-call limit reached for this question"}
                    else:
                        executed += 1
                        done[k] = self._run_tool(name, args, trace)
                results.append((name, done[k]))
            reply = backend.submit_tool_results(results)
        # Gave up with an unanswered function call at the end of history: that would poison every later
        # request in this session, so signal failure -> caller rolls the turn back and falls back.
        raise BackendError("the model kept requesting tools without answering", "other")

    def ask(self, text: str) -> Answer:
        with self._lock:
            t0 = time.perf_counter()
            text = clean_input(text)
            trace: List[TraceEntry] = []
            if is_unsafe(text):  # refused locally: never reaches a tool or a third-party API
                return Answer(REFUSAL, trace, "safety filter", elapsed_ms=round((time.perf_counter() - t0) * 1000))
            try:
                ans = Answer(self._turn(self.backend, text, trace), trace, self.backend.name)
            except BackendError as e:
                self.backend.rollback()
                if not self.fallback:
                    return Answer(f"The language model failed: {e}", trace, self.backend.name)
                trace.clear()
                ans = Answer(self._turn(self.fallback, text, trace), trace, "offline",
                             note=f"{self.backend.name.capitalize()} unavailable ({str(e)[:90]}); answered with the offline engine.")
            ans.elapsed_ms = round((time.perf_counter() - t0) * 1000)
            return ans
