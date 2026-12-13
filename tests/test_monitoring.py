"""Tests for Live Hardware Monitoring (/api/live, trend detection, AI & Offline responses)."""
from fastapi.testclient import TestClient

from hwassist import web
from hwassist.agent import Agent
from hwassist.backends import OfflineBackend, route_topics
from hwassist.executor import FixtureRunner
from hwassist.fixtures import SAMPLE_LAPTOP
from hwassist.insights import extract_live_metrics, get_ram_trend, record_live_sample


def test_extract_live_metrics_and_unsupported_sensors():
    m = extract_live_metrics({
        "get_cpu_info": {"ok": True, "data": {"usage_percent": 34.5, "temperature_c": None}},
        "get_memory_info": {"ok": True, "data": {"usage": {"used_percent": 62, "available_human": "6.1 GB"}}},
        "get_storage_info": {"ok": True, "data": {"disks": [{"partitions": [{"name": "C:", "used_percent": 90, "free_human": "15 GB"}]}]}},
        "get_gpu_info": {"ok": True, "data": {"adapters": [{"vendor": "Intel", "model": "UHD 620"}]}},
        "get_battery_info": {"ok": True, "data": {"battery_present": True, "batteries": [{"charge_percent": 85, "status": "Charging"}]}},
    })
    assert m["cpu_usage_percent"] == 34.5
    assert m["cpu_temp_c"] is None
    assert m["ram_used_percent"] == 62
    assert m["storage_worst_percent"] == 90
    assert m["gpu_usage_percent"] is None
    assert m["battery_percent"] == 85 and m["battery_status"] == "Charging"


def test_ram_trend_detection():
    record_live_sample("test_trend", {"ram_used_percent": 50})
    assert get_ram_trend("test_trend") is None
    record_live_sample("test_trend", {"ram_used_percent": 56})
    t = get_ram_trend("test_trend")
    assert t and "increasing" in t


def test_live_endpoint_and_ai_questions():
    c = TestClient(web.app)
    r = c.get("/api/live", params={"source": "demo"})
    assert r.status_code == 200
    d = r.json()
    assert d["is_live"] is False
    assert d["metrics"]["ram_used_percent"] is not None
    assert "generated_at" in d

    assert "get_cpu_info" in route_topics("What is my current CPU usage?")
    assert "get_memory_info" in route_topics("Is my RAM usage increasing?")
    status_tools = route_topics("Explain my current hardware status.")
    assert "get_cpu_info" in status_tools and "get_memory_info" in status_tools and "get_storage_info" in status_tools

    ag = Agent(FixtureRunner(SAMPLE_LAPTOP, privileged=True), OfflineBackend())
    a1 = ag.ask("What is my current CPU usage?")
    assert a1.backend == "offline"
    a2 = ag.ask("Is my RAM usage increasing?")
    assert a2.backend == "offline" and ("snapshot" in a2.text.lower() or "monitoring" in a2.text.lower() or "in use" in a2.text.lower())
    a3 = ag.ask("Explain my current hardware status.")
    assert a3.backend == "offline" and "CPU" in a3.text
