"""HTTP API + web UI.

Endpoints
  GET  /api/status    versions, engines, data sources
  GET  /api/hardware  every tool's result for the dashboard panel (?source=&fresh=)
  GET  /api/tools     the read-only tools the assistant may call
  POST /api/chat      ask a question (keeps per-session context)
  POST /api/reset     forget a conversation
  GET  /health

Data sources (chosen per conversation):
  live         the machine this server runs on (real commands, real files)
  demo         recorded sample laptop (for demos / machines without the tools)
  demo_noroot  same, but simulating "sudo rule not installed" (shows the fallback)
"""
from __future__ import annotations

import logging
import os
import platform
import sys
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path
from threading import Lock
from typing import Deque, Dict, Literal, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .agent import Agent
from .backends import OfflineBackend, ollama_status
from .benchmark import get_latest_benchmark, run_benchmarks, set_latest_benchmark
from .cli import build_agent
from .executor import FixtureRunner, LiveRunner, make_live_runner
from .fixtures import SAMPLE_LAPTOP
from .insights import advise_upgrades, analyze_hardware, analyze_root_causes, compute_health_score, extract_live_metrics, get_ram_trend, record_live_sample
from .tools import TOOLS, execute_tool

log = logging.getLogger("hwassist.web")
STATIC = Path(__file__).parent / "static"
IN_RENDER = os.environ.get("RENDER") == "true" or bool(os.environ.get("RENDER_SERVICE_ID"))
HOSTED = os.environ.get("HWA_HOSTED") == "1" or IN_RENDER
IS_LINUX = sys.platform.startswith("linux")
IS_WINDOWS = sys.platform == "win32"
IS_SUPPORTED_LIVE = IS_LINUX or IS_WINDOWS
ALLOW_LIVE = os.environ.get("HWA_ALLOW_LIVE", "0" if HOSTED else "1") == "1"  # a public site must not expose its own host
SESSION_TTL, MAX_SESSIONS, MAX_SESSIONS_PER_IP = 1800, 200, 8
FRESH_MIN_INTERVAL = 3.0  # seconds between forced re-reads of the same source
RATE_PER_MIN = int(os.environ.get("HWA_RATE_PER_MIN", "40"))
HW_RATE_PER_MIN = int(os.environ.get("HWA_HW_RATE_PER_MIN", "30"))

SourceId = Literal["live", "demo", "demo_noroot"]
SOURCES = {
    "live": {"label": "Server hardware (this host)" if HOSTED else "This laptop (live)",
             "description": "Runs the allow-listed read-only commands on the machine hosting this server.",
             "available": IS_SUPPORTED_LIVE and ALLOW_LIVE,
             "reason": None if IS_SUPPORTED_LIVE and ALLOW_LIVE else ("needs Linux or Windows" if not IS_SUPPORTED_LIVE else "disabled on this public server")},
    "demo": {"label": "Sample ThinkPad (recorded data)", "description": "Recorded output of a real laptop; sudo rule installed.", "available": True},
    "demo_noroot": {"label": "Sample ThinkPad, no sudo rule", "description": "Same laptop, simulating missing root permission to show the fallback.", "available": True},
}


def default_source() -> str:
    want = os.environ.get("HWA_DEFAULT_SOURCE", "live" if IS_SUPPORTED_LIVE and not HOSTED else "demo")
    return want if want in SOURCES and SOURCES[want]["available"] else "demo"


def _environment_info() -> dict:
    in_docker = Path("/.dockerenv").exists()
    rel = platform.release().lower() if IS_LINUX else ""
    in_wsl = IS_LINUX and ("microsoft" in rel or "wsl" in rel)
    if HOSTED:
        env_name = "hosted"
        note = None
    elif in_docker and in_wsl:
        env_name = "docker_wsl"
        note = ("Running inside Docker Desktop (WSL2 Linux VM): live mode sees virtualized "
                "VM hardware (Virtual Disk, Basic Render Driver, VM-capped RAM) rather than "
                "native physical laptop hardware. Run natively on Linux for full bare-metal detection.")
    elif in_docker:
        env_name = "docker"
        note = "Running inside a Docker container: live mode inspects the Linux container environment."
    elif in_wsl:
        env_name = "wsl"
        note = "Running inside WSL2: storage and GPU readings may reflect the WSL2 VM rather than Windows host hardware."
    elif IS_WINDOWS:
        env_name = "windows"
        note = None
    elif IS_LINUX:
        env_name = "linux"
        note = None
    else:
        env_name = sys.platform
        note = None
    return {
        "environment": env_name,
        "host_os": "windows" if IS_WINDOWS else ("linux" if IS_LINUX else sys.platform),
        "in_docker": in_docker,
        "in_wsl": in_wsl,
        "environment_note": note,
    }


def make_runner(source: str):
    if source == "live":
        return make_live_runner()
    return FixtureRunner(SAMPLE_LAPTOP, privileged=(source == "demo"))


class Session:
    def __init__(self, agent: Agent, source: str, engine: str, ip: str):
        self.agent, self.source, self.engine, self.ip, self.last_used = agent, source, engine, ip, time.time()


SESSIONS: Dict[str, Session] = {}
_OVERVIEW: Dict[str, Agent] = {}
_lock = Lock()
_hits: Dict[tuple, Deque[float]] = defaultdict(deque)
_last_fresh: Dict[str, float] = {}


def _new_agent(source: str, engine: str) -> Agent:
    mode = "local" if engine == "local" else ("offline" if engine == "offline" else "auto")
    return build_agent(make_runner(source), mode)


def _gc():
    now = time.time()
    for k in [k for k, s in SESSIONS.items() if now - s.last_used > SESSION_TTL]:
        del SESSIONS[k]
    while len(SESSIONS) >= MAX_SESSIONS:
        del SESSIONS[min(SESSIONS, key=lambda k: SESSIONS[k].last_used)]


def _evict_for_ip(ip: str):
    """One client can't push everybody else's conversations out: cap sessions per client."""
    mine = sorted((k for k, s in SESSIONS.items() if s.ip == ip), key=lambda k: SESSIONS[k].last_used)
    for k in mine[: max(len(mine) - MAX_SESSIONS_PER_IP + 1, 0)]:
        del SESSIONS[k]


def _ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def _rate_limit(request: Request, bucket: str = "chat", limit: Optional[int] = None):
    q, now = _hits[(bucket, _ip(request))], time.time()
    while q and q[0] < now - 60:
        q.popleft()
    if len(q) >= (limit or RATE_PER_MIN):
        raise HTTPException(429, "You're sending messages too quickly. Please wait a moment and try again.")
    q.append(now)


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    session_id: Optional[str] = Field(default=None, max_length=64)
    source: Optional[SourceId] = None
    engine: Literal["auto", "local", "offline"] = "auto"


class ResetIn(BaseModel):
    session_id: str = Field(max_length=64)


app = FastAPI(title="Linux Hardware Assistant", version=__version__, docs_url="/api/docs", redoc_url=None)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.exception_handler(HTTPException)
async def http_error(_: Request, exc: HTTPException):
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError):
    first = exc.errors()[0] if exc.errors() else {}
    field = (first.get("loc") or ["request"])[-1]
    msg = {"string_too_long": "That message is too long (500 characters maximum).",
           "string_too_short": "Type a question first."}.get(first.get("type", ""), f"Invalid value for '{field}'.")
    return JSONResponse({"error": msg}, status_code=422)


@app.exception_handler(Exception)
async def unexpected(_: Request, exc: Exception):
    log.exception("unhandled error")
    return JSONResponse({"error": "Something went wrong on the server. Please try again."}, status_code=500)


@app.get("/health")
def health():
    return {"ok": True, "version": __version__}


@app.get("/api/status")
def status():
    key = bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
    env_info = _environment_info()
    return {
        "version": __version__, "hosted": HOSTED, "default_source": default_source(),
        "model": os.environ.get("HWA_MODEL", "gemini-2.5-flash"), "gemini_configured": key,
        "max_message_chars": 500, "session_minutes": SESSION_TTL // 60,
        **env_info,
        "privacy": ("With the Gemini engine, your question and the hardware readings it needs are sent to Google. "
                    "Choose “Offline only” to keep everything on this machine." if key
                    else "No Gemini key is configured, so everything stays on this machine."),
        "sources": [{"id": k, **v} for k, v in SOURCES.items()],
        "engines": [
            {"id": "auto", "label": "Gemini, offline fallback" if key else "Offline (no Gemini key set)", "available": True},
            {"id": "local", "label": "Local LLM (Ollama)", "available": not HOSTED, "reason": "disabled on hosted demo" if HOSTED else None},
            {"id": "offline", "label": "Offline only (nothing leaves the machine)", "available": True},
        ],
        "local_llm": {"available": False, "reason": "disabled on hosted demo"} if HOSTED else ollama_status(),
    }


@app.get("/api/tools")
def tools():
    return [{"name": t.name, "description": t.description} for t in TOOLS]


@app.get("/api/hardware")
def hardware(request: Request, source: SourceId = "live", fresh: bool = False):
    _rate_limit(request, "hw", HW_RATE_PER_MIN)
    if not SOURCES[source]["available"]:
        raise HTTPException(403, f"Live hardware detection is unavailable here ({SOURCES[source]['reason']}). Choose the sample laptop.")
    now = time.time()
    if fresh and now - _last_fresh.get(source, 0) < FRESH_MIN_INTERVAL:
        fresh = False  # throttle: a refresh within a few seconds of the last one reuses it
    if fresh:
        _last_fresh[source] = now
    with _lock:
        ag = _OVERVIEW.get(source) or _OVERVIEW.setdefault(source, Agent(make_runner(source), OfflineBackend(), fallback=None))
    tools_out = ag.overview(fresh=fresh)
    return {
        "source": source,
        "label": SOURCES[source]["label"],
        "generated_at": int(time.time()),
        "tools": tools_out,
        "insights": analyze_hardware(tools_out),
        "health_score": compute_health_score(tools_out),
        "root_cause": analyze_root_causes(tools_out),
        "upgrades": advise_upgrades(tools_out),
        "benchmark": get_latest_benchmark(source),
    }


@app.post("/api/benchmark")
def benchmark(request: Request, source: SourceId = "live"):
    _rate_limit(request, "bench", 6)
    if source != "live" or not SOURCES[source]["available"]:
        raise HTTPException(403, "Benchmarks only run on live host hardware (unavailable on sample/hosted demo).")
    res = run_benchmarks()
    set_latest_benchmark(source, res)
    return {"source": source, "generated_at": int(time.time()), "benchmark": res}


@app.get("/api/alerts")
def alerts(request: Request, source: SourceId = "live"):
    _rate_limit(request, "hw", HW_RATE_PER_MIN)
    if not SOURCES[source]["available"]:
        raise HTTPException(403, f"Live hardware detection is unavailable here ({SOURCES[source]['reason']}). Choose the sample laptop.")
    with _lock:
        ag = _OVERVIEW.get(source) or _OVERVIEW.setdefault(source, Agent(make_runner(source), OfflineBackend(), fallback=None))
    tools_out = ag.overview()
    return {
        "source": source,
        "generated_at": int(time.time()),
        **analyze_hardware(tools_out),
        "health_score": compute_health_score(tools_out),
        "root_cause": analyze_root_causes(tools_out),
        "upgrades": advise_upgrades(tools_out),
        "benchmark": get_latest_benchmark(source),
    }


@app.post("/api/benchmark")
def benchmark(request: Request, source: SourceId = "live"):
    _rate_limit(request, "bench", 6)
    if source != "live" or not SOURCES[source]["available"]:
        raise HTTPException(403, "Benchmarks only run on live host hardware (unavailable on sample/hosted demo).")
    res = run_benchmarks()
    set_latest_benchmark(source, res)
    return {"source": source, "generated_at": int(time.time()), "benchmark": res}


@app.get("/api/cpu")
def cpu_live(request: Request, source: SourceId = "live"):
    _rate_limit(request, "cpu", max(HW_RATE_PER_MIN * 2, 60))
    if not SOURCES[source]["available"]:
        raise HTTPException(403, f"Live hardware detection is unavailable here ({SOURCES[source]['reason']}). Choose the sample laptop.")
    return {"source": source, "generated_at": int(time.time()), "cpu": execute_tool(make_runner(source), "get_cpu_info")}


@app.get("/api/live")
def live_metrics(request: Request, source: SourceId = "live"):
    _rate_limit(request, "live", max(HW_RATE_PER_MIN * 2, 60))
    if not SOURCES[source]["available"]:
        raise HTTPException(403, f"Live hardware detection is unavailable here ({SOURCES[source]['reason']}). Choose the sample laptop.")
    runner = make_runner(source)
    tools_out = {
        name: execute_tool(runner, name)
        for name in ("get_cpu_info", "get_memory_info", "get_storage_info", "get_gpu_info", "get_battery_info")
    }
    metrics = extract_live_metrics(tools_out)
    record_live_sample(source, metrics)
    return {
        "source": source,
        "label": SOURCES[source]["label"],
        "is_live": source == "live",
        "generated_at": int(time.time()),
        "metrics": metrics,
        "ram_trend": get_ram_trend(source),
        "cpu": tools_out["get_cpu_info"],
    }


@app.post("/api/chat")
def chat(body: ChatIn, request: Request):
    _rate_limit(request)
    message = body.message.strip()
    if not message:
        raise HTTPException(422, "Type a question first.")
    with _lock:
        _gc()
        sess, expired = SESSIONS.get(body.session_id or ""), False
        if sess is None:
            expired = bool(body.session_id)
            source = body.source or default_source()
            if not SOURCES[source]["available"]:
                raise HTTPException(403, f"Live hardware detection is unavailable here ({SOURCES[source]['reason']}). Choose the sample laptop.")
            if body.engine == "local" and HOSTED:
                raise HTTPException(403, "Local LLM (Ollama) is disabled on this public server.")
            _evict_for_ip(_ip(request))
            sess = Session(_new_agent(source, body.engine), source, body.engine, _ip(request))
            sid = uuid.uuid4().hex
            SESSIONS[sid] = sess
        else:
            sid = body.session_id
        sess.last_used = time.time()
    ans = sess.agent.ask(message)  # per-agent lock; slow LLM calls don't block other sessions
    return {
        "session_id": sid, "answer": ans.text, "engine": ans.backend, "source": sess.source, "note": ans.note,
        "session_expired": expired, "elapsed_ms": ans.elapsed_ms,
        "tools": [{"tool": t.tool, "args": t.args, "ok": t.ok, "cached": t.cached, "error": t.error, "ms": t.ms} for t in ans.trace],
    }


@app.post("/api/reset")
def reset(body: ResetIn):
    with _lock:
        existed = SESSIONS.pop(body.session_id, None) is not None
    return {"ok": True, "existed": existed}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
