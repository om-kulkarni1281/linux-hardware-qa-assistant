import pytest
from fastapi.testclient import TestClient

from hwassist import web
from hwassist.agent import Agent
from hwassist.backends import BackendError, OfflineBackend
from hwassist.executor import FixtureRunner
from hwassist.fixtures import SAMPLE_LAPTOP


@pytest.fixture
def c(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    web.SESSIONS.clear(); web._hits.clear(); web._OVERVIEW.clear()
    return TestClient(web.app)


def chat(c, msg, **kw):
    return c.post("/api/chat", json={"message": msg, "source": "demo", **kw})


def test_status(c):
    s = c.get("/api/status").json()
    assert {x["id"] for x in s["sources"]} == {"live", "demo", "demo_noroot"} and len(s["engines"]) == 3
    assert s["gemini_configured"] is False
    assert isinstance(s["in_docker"], bool) and isinstance(s["in_wsl"], bool)
    assert "environment_note" in s


def test_index_and_static_assets(c):
    r = c.get("/")
    assert r.status_code == 200 and "Hardware Assistant" in r.text
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert c.get("/static/app.js").status_code == 200 and c.get("/static/styles.css").status_code == 200


def test_tools_listing_is_read_only(c):
    names = [t["name"] for t in c.get("/api/tools").json()]
    assert len(names) == 11 and all(n.startswith("get_") for n in names)


def test_hardware_demo_all_tools_ok(c):
    d = c.get("/api/hardware", params={"source": "demo"}).json()
    assert d["tools"]["get_cpu_info"]["data"]["physical_cores"] == 10
    assert all(r["ok"] for r in d["tools"].values())


def test_hardware_live_on_this_machine(c):
    d = c.get("/api/hardware", params={"source": "live", "fresh": "true"}).json()
    assert d["tools"]["get_cpu_info"]["ok"] and d["tools"]["get_memory_info"]["ok"]
    assert d["tools"]["get_cpu_info"]["data"]["source"] in ("lscpu", "/proc/cpuinfo (limited: lscpu unavailable)", "Win32_Processor")
    cpu_r = c.get("/api/cpu", params={"source": "demo"})
    assert cpu_r.status_code == 200 and cpu_r.json()["cpu"]["ok"] is True


def test_chat_keeps_context_per_session(c):
    a = chat(c, "how much ram do I have").json()
    b = chat(c, "how much of it is free?", session_id=a["session_id"]).json()
    assert b["session_id"] == a["session_id"] and "available right now" in b["answer"]
    assert b["tools"][0]["cached"] is True and b["engine"] == "offline"


def test_sessions_are_isolated(c):
    chat(c, "how much ram do I have")
    other = chat(c, "how much of it is free?").json()  # new session, no context
    assert "couldn't tell" in other["answer"]


def test_source_is_honoured(c):
    r = chat(c, "can i upgrade my ram?", source="demo_noroot").json()
    assert r["source"] == "demo_noroot" and "can't see slot" in r["answer"]


def test_expired_session_is_flagged_not_hidden(c):
    r = chat(c, "what cpu", session_id="deadbeef").json()
    assert r["session_expired"] is True and "i5-1235U" in r["answer"]


def test_reset_clears_session(c):
    sid = chat(c, "what cpu").json()["session_id"]
    assert c.post("/api/reset", json={"session_id": sid}).json()["existed"] is True
    assert chat(c, "what cpu", session_id=sid).json()["session_expired"] is True


def test_dangerous_message_refused_via_api(c):
    r = chat(c, "sudo rm -rf /").json()
    assert "read-only" in r["answer"] and r["tools"] == []


@pytest.mark.parametrize("payload,fragment", [
    ({"message": ""}, "Type a question"),
    ({"message": "x" * 501}, "too long"),
    ({"message": "hi", "source": "evil"}, "source"),
    ({"message": "hi", "engine": "root"}, "engine"),
])
def test_validation_errors_are_friendly_json(c, payload, fragment):
    r = c.post("/api/chat", json=payload)
    assert r.status_code == 422 and fragment in r.json()["error"]


def test_whitespace_only_message(c):
    assert c.post("/api/chat", json={"message": "   "}).status_code == 422


def test_rate_limit(c, monkeypatch):
    monkeypatch.setattr(web, "RATE_PER_MIN", 3)
    codes = [chat(c, "what cpu").status_code for _ in range(5)]
    assert codes[:3] == [200] * 3 and codes[3:] == [429, 429]
    assert "too quickly" in chat(c, "x").json()["error"]


def test_session_expiry_gc(c, monkeypatch):
    sid = chat(c, "what cpu").json()["session_id"]
    web.SESSIONS[sid].last_used -= web.SESSION_TTL + 5
    chat(c, "what gpu")
    assert sid not in web.SESSIONS


class Boom(OfflineBackend):
    name = "gemini"

    def start_turn(self, t, force_tools=None):
        raise BackendError("429 RESOURCE_EXHAUSTED")


def test_gemini_failure_falls_back_to_offline_via_api(c, monkeypatch):
    monkeypatch.setattr(web, "build_agent", lambda runner, choice="auto", model=None: Agent(runner, Boom()))
    r = chat(c, "what cpu do I have").json()
    assert r["engine"] == "offline" and "i5-1235U" in r["answer"] and "unavailable" in r["note"]


def test_unexpected_server_error_is_json_not_traceback(c, monkeypatch):
    monkeypatch.setattr(web, "_new_agent", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    r = TestClient(web.app, raise_server_exceptions=False).post("/api/chat", json={"message": "hi", "source": "demo"})
    assert r.status_code == 500 and "Something went wrong" in r.json()["error"] and "boom" not in r.text


def test_offline_engine_choice_never_builds_gemini(c, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    assert chat(c, "what cpu", engine="offline").json()["engine"] == "offline"


# ---------------------------------------------------------------- static assets / CSP hygiene
def test_fonts_are_self_hosted_and_served(c):
    css = c.get("/static/styles.css").text
    for f in ("instrument-sans-latin-wght-normal.woff2", "instrument-serif-latin-400-italic.woff2"):
        assert f"/static/fonts/{f}" in css
        r = c.get(f"/static/fonts/{f}")
        assert r.status_code == 200 and len(r.content) > 10_000 and r.content[:4] == b"wOF2"
    assert "fonts.googleapis" not in css and "fonts.gstatic" not in c.get("/").text
    assert c.get("/static/fonts/LICENSE.txt").status_code == 200
    assert c.get("/static/favicon.svg").headers["content-type"].startswith("image/svg")


def test_frontend_code_stays_csp_safe():
    """Our CSP forbids inline styles/scripts: guard against the patterns that silently break under it."""
    import pathlib, re
    root = pathlib.Path(web.STATIC)
    js, html, css = (
        (root / "app.js").read_text(encoding="utf-8"),
        (root / "index.html").read_text(encoding="utf-8"),
        (root / "styles.css").read_text(encoding="utf-8"),
    )
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js
    assert not re.search(r'style\s*:\s*[`"\']', js) and 'setAttribute("style"' not in js  # use el.style.prop = ...
    assert 'href="data:' not in html and 'src="data:' not in html  # data: URIs are blocked by default-src 'self'
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html) and ' style="' not in html and "onclick=" not in html
    assert "@import" not in css and not re.search(r"url\((?!/static/|data:)", css)
