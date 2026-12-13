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


def test_health_score_healthy_system():
    from hwassist.insights import compute_health_score

    tools = {
        "get_cpu_info": {"ok": True, "data": {"usage_percent": 18.0, "temperature_c": 48.0}},
        "get_memory_info": {"ok": True, "data": {"usage": {"used_percent": 42, "total_bytes": 16 * 1024**3, "available_human": "9.3 GB"}}},
        "get_storage_info": {"ok": True, "data": {"disks": [{"name": "nvme0n1", "health_status": "Healthy", "partitions": [{"name": "C:", "used_percent": 50, "free_bytes": 250 * 1024**3, "free_human": "250 GB"}]}]}},
        "get_gpu_info": {"ok": True, "data": {"nvidia": [{"name": "RTX 4060", "usage_percent": 12, "temperature_c": 45}]}},
        "get_battery_info": {"ok": True, "data": {"battery_present": True, "batteries": [{"name": "BAT0", "health_percent_of_design_capacity": 96}]}},
    }
    hs = compute_health_score(tools)
    assert hs["sufficient_data"] is True
    assert hs["score"] >= 95
    assert hs["category"] == "Excellent"
    assert hs["negative_factors"] == []
    assert hs["positive_factors"]


def test_health_score_high_ram_and_low_storage_and_battery():
    from hwassist.insights import compute_health_score

    # High RAM usage
    ram_hs = compute_health_score({
        "get_cpu_info": {"ok": True, "data": {"usage_percent": 20.0}},
        "get_memory_info": {"ok": True, "data": {"usage": {"used_percent": 95, "total_bytes": 16 * 1024**3, "available_human": "0.8 GB"}}},
    })
    assert ram_hs["components"]["ram"]["score"] < 50
    assert any("memory pressure" in f.lower() for f in ram_hs["negative_factors"])

    # Low storage space
    st_hs = compute_health_score({
        "get_cpu_info": {"ok": True, "data": {"usage_percent": 20.0}},
        "get_storage_info": {"ok": True, "data": {"disks": [{"name": "disk0", "partitions": [{"name": "C:", "used_percent": 97, "free_bytes": 5 * 1024**3, "free_human": "5.0 GB"}]}]}},
    })
    assert st_hs["components"]["storage"]["score"] <= 30
    assert any("low space" in f.lower() for f in st_hs["negative_factors"])

    # Battery degradation
    bat_hs = compute_health_score({
        "get_cpu_info": {"ok": True, "data": {"usage_percent": 15.0}},
        "get_battery_info": {"ok": True, "data": {"battery_present": True, "batteries": [{"name": "BAT0", "health_percent_of_design_capacity": 52}]}},
    })
    assert bat_hs["components"]["battery"]["score"] == 52
    assert any("degraded battery" in f.lower() for f in bat_hs["negative_factors"])


def test_health_score_missing_metrics_not_penalized_and_insufficient_data():
    from hwassist.insights import compute_health_score

    # Missing GPU sensors, missing CPU temperature, no battery -> still 100 from measured CPU/RAM
    partial = compute_health_score({
        "get_cpu_info": {"ok": True, "data": {"usage_percent": 15.0, "temperature_c": None}},
        "get_memory_info": {"ok": True, "data": {"usage": {"used_percent": 40, "total_bytes": 16 * 1024**3, "available_human": "9.6 GB"}}},
        "get_gpu_info": {"ok": True, "data": {"adapters": [{"vendor": "Intel", "model": "UHD 620"}]}},
        "get_battery_info": {"ok": True, "data": {"battery_present": False, "batteries": []}},
    })
    assert partial["sufficient_data"] is True
    assert partial["score"] == 100
    assert partial["components"]["gpu"]["measured"] is False
    assert partial["components"]["battery"]["measured"] is False
    assert any("temperature" in l.lower() for l in partial["limitations"])

    # Insufficient data (< 0.30 active weight) -> score is None
    empty = compute_health_score({})
    assert empty["sufficient_data"] is False
    assert empty["score"] is None
    assert empty["category"] == "Insufficient Data"


def test_health_score_ai_routing_offline_and_api():
    from hwassist.backends import route_topics

    assert route_topics("Why is my hardware health score low?") == ["get_health_score"]
    assert route_topics("Which component needs attention?") == ["get_health_score"]
    assert route_topics("How can I improve my system health?") == ["get_health_score"]

    ag = Agent(FixtureRunner(SAMPLE_LAPTOP, privileged=True), OfflineBackend())
    ans = ag.ask("Why is my hardware health score low?")
    assert ans.backend == "offline"
    assert "/100" in ans.text
    assert any(t.tool == "get_health_score" and t.ok for t in ans.trace)

    c = TestClient(web.app)
    hw = c.get("/api/hardware", params={"source": "demo"}).json()
    assert "health_score" in hw and isinstance(hw["health_score"]["score"], int)
    al = c.get("/api/alerts", params={"source": "demo"}).json()
    assert "health_score" in al and al["health_score"]["score"] == hw["health_score"]["score"]


def test_root_cause_single_and_correlated_issues():
    from hwassist.insights import analyze_root_causes

    # High CPU + normal temp (conflicting thermal hypothesis ruled out)
    cpu_rca = analyze_root_causes({
        "get_cpu_info": {"ok": True, "data": {"usage_percent": 96.0, "temperature_c": 55.0}},
        "get_memory_info": {"ok": True, "data": {"usage": {"used_percent": 40, "total_bytes": 16 * 1024**3, "available_human": "9.6 GB"}}},
    })
    assert cpu_rca["status"] == "issues_found"
    assert cpu_rca["primary_issue"]["id"] == "cpu_saturation"
    assert any("normal" in m.lower() for m in cpu_rca["primary_issue"]["metrics"])

    # Simultaneous High RAM + Low Storage -> correlated paging/swap thrashing
    corr_rca = analyze_root_causes({
        "get_cpu_info": {"ok": True, "data": {"usage_percent": 30.0}},
        "get_memory_info": {"ok": True, "data": {"usage": {"used_percent": 93, "total_bytes": 16 * 1024**3, "available_human": "1.1 GB"}}},
        "get_storage_info": {"ok": True, "data": {"disks": [{"name": "disk0", "partitions": [{"name": "C:", "used_percent": 97, "free_bytes": 4 * 1024**3, "free_human": "4.0 GB", "size_human": "256 GB"}]}]}},
    })
    assert corr_rca["primary_issue"]["id"] == "ram_storage_paging"
    assert corr_rca["primary_issue"]["severity"] == "High"
    assert corr_rca["correlations"]
    assert len(corr_rca["causes"]) >= 2


def test_root_cause_insufficient_missing_and_ai_modes():
    from hwassist.backends import route_topics
    from hwassist.insights import analyze_root_causes

    insuff = analyze_root_causes({})
    assert insuff["status"] == "insufficient_data" and insuff["primary_issue"] is None

    assert route_topics("Why is my laptop slow?") == ["get_root_cause_analysis"]
    assert route_topics("Run a root cause analysis") == ["get_root_cause_analysis"]

    ag = Agent(FixtureRunner(SAMPLE_LAPTOP, privileged=True), OfflineBackend())
    ans = ag.ask("Why is my laptop slow?")
    assert ans.backend == "offline"
    assert any(t.tool == "get_root_cause_analysis" and t.ok for t in ans.trace)

    c = TestClient(web.app)
    hw = c.get("/api/hardware", params={"source": "demo"}).json()
    assert "root_cause" in hw and hw["root_cause"]["status"] == "issues_found"
    al = c.get("/api/alerts", params={"source": "demo"}).json()
    assert "root_cause" in al


def test_upgrade_advisor_scenarios():
    from hwassist.backends import route_topics
    from hwassist.insights import advise_upgrades

    # 1. Free RAM slot + NVMe SSD + Integrated laptop GPU
    adv = advise_upgrades({
        "get_memory_info": {
            "ok": True,
            "data": {
                "usage": {"total_human": "16 GB", "total_bytes": 16 * 1024**3, "used_percent": 75},
                "slots": [{"empty": False, "type": "DDR4", "speed": "2400 MT/s"}],
                "upgrade": {"total_slots": 2, "used_slots": 1, "free_slots": 1, "board_max_human": "32 GB", "can_add_ram_without_replacing": True, "soldered": False},
            },
        },
        "get_storage_info": {"ok": True, "data": {"disks": [{"name": "disk0", "model": "PM981", "type": "NVMe SSD", "interface": "NVMe", "size_human": "512 GB", "partitions": [{"used_percent": 95}]}]}},
        "get_gpu_info": {"ok": True, "data": {"adapters": [{"vendor": "Intel", "model": "UHD 620", "type": "integrated"}]}},
        "get_battery_info": {"ok": True, "data": {"battery_present": True}},
        "get_system_info": {"ok": True, "data": {"machine": {"vendor": "HP", "model": "EliteBook 840 G5"}}},
    })
    cats = {r["category"]: r for r in adv["recommendations"]}
    assert cats["storage"]["confidence"] == "High" and "NVMe" in cats["storage"]["suggested_upgrade"]
    assert cats["memory"]["confidence"] == "High" and "free slot" in cats["memory"]["suggested_upgrade"]
    assert cats["gpu"]["confidence"] == "High" and "not upgradable" in cats["gpu"]["suggested_upgrade"].lower()

    # 2. Missing motherboard/SMBIOS & unknown hardware -> marked Unverified, never invented
    unk = advise_upgrades({
        "get_memory_info": {"ok": True, "data": {"usage": {"total_human": "8 GB", "total_bytes": 8 * 1024**3, "used_percent": 50}, "slots": [], "upgrade": {}}},
        "get_storage_info": {"ok": True, "data": {"disks": [{"name": "sda", "type": "disk", "size_human": "256 GB", "partitions": []}]}},
    })
    ucats = {r["category"]: r for r in unk["recommendations"]}
    assert ucats["memory"]["confidence"] == "Unverified"
    assert ucats["storage"]["confidence"] == "Unverified"

    # 3. Soldered RAM + dedicated desktop GPU
    sold = advise_upgrades({
        "get_memory_info": {"ok": True, "data": {"usage": {"total_human": "16 GB"}, "slots": [], "upgrade": {"soldered": True}}},
        "get_gpu_info": {"ok": True, "data": {"adapters": [{"vendor": "NVIDIA", "model": "RTX 4070", "type": "dedicated"}]}},
        "get_battery_info": {"ok": True, "data": {"battery_present": False}},
    })
    scats = {r["category"]: r for r in sold["recommendations"]}
    assert "soldered" in scats["memory"]["suggested_upgrade"].lower()
    assert scats["gpu"]["confidence"] == "Unverified"

    # 4. Gemini routing + Offline Mode + API
    assert route_topics("Which SSD is compatible with my system?") == ["get_upgrade_recommendations"]
    assert route_topics("What hardware upgrade would benefit me most?") == ["get_upgrade_recommendations"]
    ag = Agent(FixtureRunner(SAMPLE_LAPTOP, privileged=True), OfflineBackend())
    ans = ag.ask("What hardware upgrade would benefit me most?")
    assert ans.backend == "offline"
    assert any(t.tool == "get_upgrade_recommendations" and t.ok for t in ans.trace)

    c = TestClient(web.app)
    hw = c.get("/api/hardware", params={"source": "demo"}).json()
    assert "upgrades" in hw and hw["upgrades"]["recommendations"]
