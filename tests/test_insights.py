"""Tests for Smart Hardware Alerts & Recommendations engine."""
from fastapi.testclient import TestClient

from hwassist import web
from hwassist.agent import Agent
from hwassist.backends import OfflineBackend
from hwassist.executor import FixtureRunner
from hwassist.fixtures import SAMPLE_LAPTOP
from hwassist.insights import analyze_hardware


def test_healthy_system_has_no_alerts():
    tools = {
        "get_cpu_info": {"ok": True, "data": {"usage_percent": 18.0, "temperature_c": 48.0}},
        "get_memory_info": {"ok": True, "data": {"usage": {"used_percent": 42, "total_bytes": 16 * 1024**3, "available_human": "9.3 GB"}}},
        "get_storage_info": {"ok": True, "data": {"disks": [{"name": "disk0", "health_status": "Healthy", "partitions": [{"name": "C:", "used_percent": 50, "free_bytes": 80 * 1024**3, "free_human": "80 GB", "size_human": "160 GB"}]}]}},
        "get_battery_info": {"ok": True, "data": {"battery_present": True, "batteries": [{"name": "BAT0", "charge_percent": 85, "status": "Discharging", "health_percent_of_design_capacity": 92.0, "cycle_count": 120}]}},
        "get_gpu_info": {"ok": True, "data": {"gpus": [], "nvidia": [{"name": "RTX 4060", "vram": "8188 MiB", "vram_free": "6000 MiB", "usage_percent": 20.0, "temperature_c": 50.0}]}},
    }
    res = analyze_hardware(tools)
    assert res["status"] == "healthy" and res["alerts"] == []


def test_warning_and_critical_alerts_and_custom_thresholds():
    tools = {
        "get_cpu_info": {"ok": True, "data": {"usage_percent": 96.0, "temperature_c": 85.0}},
        "get_memory_info": {"ok": True, "data": {"usage": {"used_percent": 93, "total_bytes": 16 * 1024**3, "available_human": "1.1 GB"}, "upgrade": {"can_add_ram_without_replacing": True, "free_slots": 1, "board_max_human": "32 GB"}}},
        "get_storage_info": {"ok": True, "data": {"disks": [{"name": "disk0", "health_status": "Warning", "partitions": [{"name": "C:", "used_percent": 96, "free_bytes": 5 * 1024**3, "free_human": "5 GB", "size_human": "149 GB"}]}]}},
        "get_battery_info": {"ok": True, "data": {"battery_present": True, "batteries": [{"name": "BAT0", "charge_percent": 12, "status": "Discharging", "health_percent_of_design_capacity": 55.0}]}},
        "get_gpu_info": {"ok": True, "data": {"gpus": [], "nvidia": [{"name": "RTX", "vram": "8000 MiB", "vram_free": "800 MiB", "usage_percent": 90.0, "temperature_c": 91.0}]}},
    }
    res = analyze_hardware(tools)
    assert res["status"] == "critical"
    ids = [a["id"] for a in res["alerts"]]
    assert len(ids) == len(set(ids))
    assert "cpu_usage" in ids and "cpu_temp" in ids and "ram_pressure" in ids
    assert "part_space_C:" in ids and "disk_health_disk0" in ids
    assert "batt_low_BAT0" in ids and "batt_health_BAT0" in ids
    assert "gpu_use_0" in ids and "gpu_temp_0" in ids and "gpu_vram_0" in ids

    # Custom higher thresholds suppress CPU usage alert
    res_custom = analyze_hardware(tools, thresholds={"cpu_usage_warn": 99, "cpu_usage_crit": 100})
    assert not any(a["id"] == "cpu_usage" for a in res_custom["alerts"])


def test_missing_or_failed_metrics_never_trigger_false_alerts():
    tools = {
        "get_cpu_info": {"ok": False, "error": "unavailable"},
        "get_memory_info": {"ok": True, "data": {"usage": None}},
        "get_storage_info": {"ok": True, "data": {"disks": [{"name": "disk0", "health_status": None, "temperature_c": None, "partitions": []}]}},
        "get_battery_info": {"ok": True, "data": {"battery_present": False, "note": "No battery"}},
        "get_gpu_info": {"ok": True, "data": {"gpus": [{"vendor": "Intel", "device": "UHD 620"}], "nvidia": "not available"}},
    }
    res = analyze_hardware(tools)
    assert res["status"] == "healthy" and res["alerts"] == []


def test_alerts_endpoint_and_offline_chat():
    c = TestClient(web.app)
    r = c.get("/api/alerts", params={"source": "demo"})
    assert r.status_code == 200
    d = r.json()
    assert "alerts" in d and any(a["category"] == "battery" for a in d["alerts"])

    hw = c.get("/api/hardware", params={"source": "demo"}).json()
    assert "insights" in hw and hw["insights"]["alerts"]

    ag = Agent(FixtureRunner(SAMPLE_LAPTOP, privileged=True), OfflineBackend())
    ans = ag.ask("What hardware alerts or recommendations do I have?")
    assert ans.backend == "offline" and "battery" in ans.text.lower()
