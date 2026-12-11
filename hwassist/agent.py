"""Conversation orchestration: LLM <-> allow-listed tools, with caching, tracing and fallback."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .backends import BackendError, OfflineBackend
from .tools import TOOL_MAP, TOOLS, execute_tool

MAX_ROUNDS = 5


def capability_summary(runner) -> str:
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
    def __init__(self, runner, backend, fallback: Optional[OfflineBackend] = None):
        self.runner, self.backend = runner, backend
        self.fallback = fallback if fallback is not None else (OfflineBackend() if backend.name != "offline" else None)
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
            return {t.name: self._run_tool(t.name, {}, trace) for t in TOOLS}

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
        reply = backend.start_turn(text)
        for _ in range(MAX_ROUNDS):
            if not reply.tool_calls:
                return reply.text or "I couldn't produce an answer."
            seen, results = set(), []
            for name, args in reply.tool_calls:
                k = (name, repr(sorted(args.items())))
                if k not in seen:  # model sometimes repeats a call within a turn
                    seen.add(k)
                    results.append((name, self._run_tool(name, args, trace)))
            reply = backend.submit_tool_results(results)
        return reply.text or "I needed too many lookups to answer that; try a narrower question."

    def ask(self, text: str) -> Answer:
        with self._lock:
            t0 = time.perf_counter()
            text = text.strip()[:500]
            trace: List[TraceEntry] = []
            try:
                ans = Answer(self._turn(self.backend, text, trace), trace, self.backend.name)
            except BackendError as e:
                self.backend.rollback()
                if not self.fallback:
                    return Answer(f"The language model failed: {e}", trace, self.backend.name)
                trace.clear()
                reason = str(e)[:80]
                ans = Answer(self._turn(self.fallback, text, trace), trace, "offline",
                             note=f"{self.backend.name} unavailable ({reason}); answered with the offline engine.")
            ans.elapsed_ms = round((time.perf_counter() - t0) * 1000)
            return ans
