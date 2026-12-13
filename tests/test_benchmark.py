"""Tests for bounded CPU, Memory, and Storage benchmarks + AI/API integration."""
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from hwassist import web
from hwassist.agent import Agent
from hwassist.backends import OfflineBackend, route_topics
from hwassist.benchmark import (
    clear_latest_benchmark,
    run_benchmarks,
    run_cpu_benchmark,
    run_memory_benchmark,
    run_storage_benchmark,
    set_latest_benchmark,
)
from hwassist.executor import FixtureRunner
from hwassist.fixtures import SAMPLE_LAPTOP


def test_cpu_and_memory_benchmarks():
    cpu = run_cpu_benchmark(threads=2, duration_cap_s=0.1)
    assert cpu["ok"] is True
    assert cpu["throughput_mb_s"] > 0
    assert cpu["execution_time_ms"] >= 50
    assert "2 thread(s)" in cpu["conditions"]
    assert cpu["timestamp"].endswith("Z")

    mem = run_memory_benchmark(size_mb=4, passes=2)
    assert mem["ok"] is True
    assert mem["read_mb_s"] > 0 and mem["write_mb_s"] > 0
    assert "4 MB buffer" in mem["conditions"]


def test_memory_benchmark_handles_memory_error():
    with patch("builtins.bytearray", side_effect=MemoryError("oom")):
        mem = run_memory_benchmark(size_mb=4, passes=1)
    assert mem["ok"] is False
    assert "Insufficient memory" in mem["error"]


def test_storage_benchmark_read_write_and_cleanup():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        before = set(p.iterdir())
        st = run_storage_benchmark(size_mb=1, temp_dir=str(p))
        after = set(p.iterdir())
        assert st["ok"] is True
        assert st["read_only"] is False
        assert st["read_mb_s"] > 0 and st["write_mb_s"] > 0
        assert before == after  # temp directory and test file cleaned up


def test_storage_benchmark_permission_failure_falls_back_to_read_only():
    with patch("tempfile.TemporaryDirectory", side_effect=PermissionError("denied")):
        st = run_storage_benchmark(size_mb=1)
    assert st["ok"] is True
    assert st["read_only"] is True
    assert st["write_mb_s"] is None
    assert any("permission denied" in l.lower() for l in st["limitations"])


def test_benchmark_cancellation_and_timeout():
    ev = threading.Event()
    ev.set()
    cpu = run_cpu_benchmark(duration_cap_s=0.2, cancel_event=ev)
    assert cpu["ok"] is False and cpu["error"] == "Cancelled"

    def _slow(**_kw):
        time.sleep(0.5)
        return {"name": "CPU Benchmark", "ok": True}

    with patch("hwassist.benchmark.run_cpu_benchmark", side_effect=_slow):
        res = run_benchmarks(timeout_s=0.1)
    assert res["ok"] is False
    assert res["timed_out"] is True


def test_benchmark_api_and_ai_modes():
    clear_latest_benchmark()
    c = TestClient(web.app)
    # Demo mode must refuse running live host benchmarks
    r_demo = c.post("/api/benchmark", params={"source": "demo"})
    assert r_demo.status_code == 403

    assert route_topics("Explain my benchmark results") == ["get_benchmark_results"]
    assert route_topics("How is my CPU performing?") == ["get_benchmark_results"]
    assert route_topics("Is my storage performance reasonable?") == ["get_benchmark_results"]

    # Demo source explains benchmarks only run on live host hardware
    ag = Agent(FixtureRunner(SAMPLE_LAPTOP, privileged=True), OfflineBackend())
    ans_demo = ag.ask("Explain my benchmark results")
    assert ans_demo.backend == "offline"
    assert "live host" in ans_demo.text.lower()

    # Live source when no benchmark has been run yet explains clearly without inventing scores
    class _LiveStub(FixtureRunner):
        name = "live"

    ag_live = Agent(_LiveStub(SAMPLE_LAPTOP, privileged=True), OfflineBackend())
    ans0 = ag_live.ask("Explain my benchmark results")
    assert "no benchmark has been run" in ans0.text.lower()

    # When benchmark results are recorded for live, Offline Mode formats actual results
    set_latest_benchmark("live", run_benchmarks(cpu_duration_s=0.08, mem_size_mb=2, storage_size_mb=1))
    ag_live2 = Agent(_LiveStub(SAMPLE_LAPTOP, privileged=True), OfflineBackend())
    ans1 = ag_live2.ask("Explain my benchmark results")
    assert "CPU Benchmark:" in ans1.text and "Memory Benchmark:" in ans1.text and "Storage Benchmark:" in ans1.text
    clear_latest_benchmark()
