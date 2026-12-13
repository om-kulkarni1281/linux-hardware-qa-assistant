"""Command-line chat. Examples:
  python -m hwassist                      # real laptop, Gemini if GEMINI_API_KEY set
  python -m hwassist --backend offline    # no API key / no internet
  python -m hwassist --demo               # sample laptop (safe for recordings)
  python -m hwassist --ask "Can I add more RAM?"
  python -m hwassist serve                # web UI at http://localhost:8000
  python -m hwassist --selftest           # verify tools (+ Gemini key) on this machine
"""
from __future__ import annotations

import argparse
import os
import sys

from .agent import Agent, capability_summary
from .backends import BackendError, GeminiBackend, OfflineBackend, OllamaBackend
from .executor import FixtureRunner, LiveRunner, make_live_runner
from .fixtures import SAMPLE_LAPTOP
from .tools import TOOLS

try:  # arrow-key editing and history in the prompt (not available on every platform)
    import readline  # noqa: F401
except ImportError:
    pass

_COLOR = sys.stdout.isatty() and "NO_COLOR" not in os.environ
D, B, R = ("\033[2m", "\033[1m", "\033[0m") if _COLOR else ("", "", "")


def build_agent(runner, backend_choice="auto", model=None) -> Agent:
    caps = capability_summary(runner)
    if backend_choice == "local":
        return Agent(runner, OllamaBackend(model, caps), fallback=None)
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if backend_choice in ("auto", "gemini") and key:
        try:
            return Agent(runner, GeminiBackend(key, model or os.environ.get("HWA_MODEL", "gemini-2.5-flash"), caps,
                                               base_url=os.environ.get("GEMINI_BASE_URL")))  # base URL: tests / proxies only
        except BackendError as e:
            print(f"{D}Gemini unavailable ({e}); using offline engine.{R}", file=sys.stderr)
    elif backend_choice == "gemini":
        print(f"{D}No GEMINI_API_KEY set; using offline engine.{R}", file=sys.stderr)
    return Agent(runner, OfflineBackend(caps))


def show(ans, trace_on):
    if trace_on:
        for t in ans.trace:
            state = "cached" if t.cached else f"{t.ms}ms"
            print(f"{D}  tool {t.tool}({t.args or ''}) -> {'ok' if t.ok else 'FAILED: ' + str(t.error)} [{state}]{R}")
    if ans.note:
        print(f"{D}  note: {ans.note}{R}")
    print(f"{B}assistant>{R} {ans.text}\n")


def serve(argv) -> int:
    ap = argparse.ArgumentParser(prog="hwassist serve", description="Run the web UI + API.")
    ap.add_argument("--host", default="127.0.0.1", help="default 127.0.0.1 (local only)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    ap.add_argument("--demo", action="store_true", help="default to the recorded sample laptop")
    a = ap.parse_args(argv)
    if a.demo:
        os.environ["HWA_DEFAULT_SOURCE"] = "demo"
    if a.host not in ("127.0.0.1", "localhost", "::1") and os.environ.get("HWA_DEFAULT_SOURCE") != "demo":
        print("WARNING: listening on a non-local address exposes this machine's hardware details to your network.", file=sys.stderr)
    import uvicorn
    print(f"Open http://{'localhost' if a.host == '127.0.0.1' else a.host}:{a.port}")
    uvicorn.run("hwassist.web:app", host=a.host, port=a.port, log_level="warning")
    return 0


def selftest() -> int:
    """Checks this machine + (if a key is set) a real Gemini function-calling round trip."""
    from .tools import TOOLS, execute_tool
    ok_all = True
    runner = make_live_runner()
    print(f"{B}Hardware tools on this machine{R}")
    for t in TOOLS:
        r = execute_tool(runner, t.name)
        ok_all &= r["ok"] or t.name in ("get_gpu_info", "get_battery_info", "get_network_hardware")
        print(f"  {'PASS' if r['ok'] else 'WARN'}  {t.name}" + ("" if r["ok"] else f"  ({r['error']})"))
    mem = execute_tool(runner, "get_memory_info")
    if mem["ok"]:
        print(f"  {'PASS' if 'physical' in mem['data'] else 'WARN'}  RAM slot/max data: {mem['data']['slot_and_capacity_data']}")
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    print(f"{B}Gemini{R}")
    if not key:
        print("  SKIP  GEMINI_API_KEY not set (offline engine will be used)")
    else:
        try:
            g = GeminiBackend(key, os.environ.get("HWA_MODEL", "gemini-2.5-flash"), capability_summary(runner),
                              base_url=os.environ.get("GEMINI_BASE_URL"))
            ag = Agent(runner, g, fallback=None)
            for q, want in (("What CPU does this machine have?", "get_cpu_info"), ("And how much RAM is free right now?", "get_memory_info")):
                ans = ag.ask(q)  # second question also checks that conversation context works
                called = [t.tool for t in ans.trace]
                good = ans.backend == "gemini" and want in called and not ans.text.startswith("The language model failed")
                ok_all &= good
                print(f"  {'PASS' if good else 'FAIL'}  {q!r}: tools={called}\n        answer: {ans.text[:200]}")
        except Exception as e:  # report, don't crash
            ok_all = False
            print(f"  FAIL  {str(e)[:200]}")
    return 0 if ok_all else 1


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["serve"]:
        return serve(argv[1:])
    if "--selftest" in argv:
        return selftest()
    ap = argparse.ArgumentParser(prog="hwassist", description="Ask questions about this Linux laptop's hardware.")
    ap.add_argument("--backend", choices=["auto", "gemini", "offline"], default="auto")
    ap.add_argument("--model", help="Gemini model (default gemini-2.5-flash)")
    ap.add_argument("--demo", action="store_true", help="use a recorded sample laptop instead of this machine")
    ap.add_argument("--demo-unprivileged", action="store_true", help="demo, but pretend the sudo rule is not installed")
    ap.add_argument("--trace", action="store_true", help="show every tool call (audit view)")
    ap.add_argument("--ask", metavar="QUESTION", help="answer one question and exit")
    a = ap.parse_args(argv)

    runner = FixtureRunner(SAMPLE_LAPTOP, privileged=not a.demo_unprivileged) if (a.demo or a.demo_unprivileged) else make_live_runner()
    agent = build_agent(runner, a.backend, a.model)
    if a.ask:
        show(agent.ask(a.ask), a.trace)
        return 0

    mode = "demo data" if runner.name == "demo" else "this machine"
    print(f"{B}Linux Hardware Assistant{R}  [{agent.backend.name} engine, {mode}]")
    print(f"{D}Read-only. Ask about CPU, RAM, storage, GPU, battery... /help for commands.{R}\n")
    while True:
        try:
            q = input(f"{B}you>{R} ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not q:
            continue
        if q in ("/exit", "/quit"):
            return 0
        if q == "/help":
            print("  /tools  list what the assistant can inspect\n  /trace  toggle tool-call trace\n  /reset  forget the conversation\n  /exit   quit\n")
        elif q == "/tools":
            for t in TOOLS:
                print(f"  {t.name}: {t.description}")
            print()
        elif q == "/trace":
            a.trace = not a.trace
            print(f"  trace {'on' if a.trace else 'off'}\n")
        elif q == "/reset":
            agent.reset()
            print("  conversation cleared\n")
        else:
            try:
                show(agent.ask(q), a.trace)
            except KeyboardInterrupt:
                print(f"\n{D}  (cancelled){R}\n")
