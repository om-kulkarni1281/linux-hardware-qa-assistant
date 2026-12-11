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
from .backends import OfflineBackend
from .cli import build_agent
from .executor import FixtureRunner, LiveRunner
from .fixtures import SAMPLE_LAPTOP
from .tools import TOOLS

log = logging.getLogger("hwassist.web")
STATIC = Path(__file__).parent / "static"
HOSTED = os.environ.get("HWA_HOSTED") == "1"
IS_LINUX = sys.platform.startswith("linux")
SESSION_TTL, MAX_SESSIONS = 1800, 200
RATE_PER_MIN = int(os.environ.get("HWA_RATE_PER_MIN", "40"))

SourceId = Literal["live", "demo", "demo_noroot"]
SOURCES = {
    "live": {"label": "Server hardware (this host)" if HOSTED else "This laptop (live)",
             "description": "Runs the allow-listed read-only commands on the machine hosting this server.",
             "available": IS_LINUX},
    "demo": {"label": "Sample ThinkPad (recorded data)", "description": "Recorded output of a real laptop; sudo rule installed.", "available": True},
    "demo_noroot": {"label": "Sample ThinkPad, no sudo rule", "description": "Same laptop, simulating missing root permission to show the fallback.", "available": True},
}


def default_source() -> str:
    want = os.environ.get("HWA_DEFAULT_SOURCE", "live" if IS_LINUX and not HOSTED else "demo")
    return want if want in SOURCES and SOURCES[want]["available"] else "demo"


def make_runner(source: str):
    if source == "live":
        return LiveRunner()
    return FixtureRunner(SAMPLE_LAPTOP, privileged=(source == "demo"))


class Session:
    def __init__(self, agent: Agent, source: str, engine: str):
        self.agent, self.source, self.engine, self.last_used = agent, source, engine, time.time()


SESSIONS: Dict[str, Session] = {}
_OVERVIEW: Dict[str, Agent] = {}
_lock = Lock()
_hits: Dict[str, Deque[float]] = defaultdict(deque)


def _new_agent(source: str, engine: str) -> Agent:
    return build_agent(make_runner(source), "offline" if engine == "offline" else "auto")


def _gc():
    now = time.time()
    for k in [k for k, s in SESSIONS.items() if now - s.last_used > SESSION_TTL]:
        del SESSIONS[k]
    while len(SESSIONS) >= MAX_SESSIONS:
        del SESSIONS[min(SESSIONS, key=lambda k: SESSIONS[k].last_used)]


def _rate_limit(request: Request):
    ip = request.client.host if request.client else "?"
    q, now = _hits[ip], time.time()
    while q and q[0] < now - 60:
        q.popleft()
    if len(q) >= RATE_PER_MIN:
        raise HTTPException(429, "You're sending messages too quickly. Please wait a moment and try again.")
    q.append(now)


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    session_id: Optional[str] = Field(default=None, max_length=64)
    source: Optional[SourceId] = None
    engine: Literal["auto", "offline"] = "auto"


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
    return {
        "version": __version__, "hosted": HOSTED, "default_source": default_source(),
        "model": os.environ.get("HWA_MODEL", "gemini-2.5-flash"), "gemini_configured": key,
        "sources": [{"id": k, **v} for k, v in SOURCES.items()],
        "engines": [
            {"id": "auto", "label": "Gemini, offline fallback" if key else "Offline (no Gemini key set)"},
            {"id": "offline", "label": "Offline only (nothing leaves the machine)"},
        ],
    }


@app.get("/api/tools")
def tools():
    return [{"name": t.name, "description": t.description} for t in TOOLS]


@app.get("/api/hardware")
def hardware(source: SourceId = "live", fresh: bool = False):
    if not SOURCES[source]["available"]:
        raise HTTPException(400, "Live hardware detection needs Linux; choose the sample laptop instead.")
    with _lock:
        ag = _OVERVIEW.get(source) or _OVERVIEW.setdefault(source, Agent(make_runner(source), OfflineBackend(), fallback=None))
    return {"source": source, "label": SOURCES[source]["label"], "generated_at": int(time.time()), "tools": ag.overview(fresh=fresh)}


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
                raise HTTPException(400, "Live hardware detection needs Linux; choose the sample laptop instead.")
            sess = Session(_new_agent(source, body.engine), source, body.engine)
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
