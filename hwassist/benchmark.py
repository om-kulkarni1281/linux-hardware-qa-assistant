"""Lightweight, bounded hardware performance benchmarks (CPU, Memory, Storage).

All benchmarks are strictly bounded in size and duration, use temporary
isolated storage only, clean up deterministically, and never invent scores.
"""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Dict, Optional

_LATEST_LOCK = Lock()
_LATEST_BENCHMARK: Dict[str, Dict[str, Any]] = {}


def get_latest_benchmark(source: str = "live") -> Optional[Dict[str, Any]]:
    with _LATEST_LOCK:
        return _LATEST_BENCHMARK.get(source)


def set_latest_benchmark(source: str, result: Dict[str, Any]) -> None:
    with _LATEST_LOCK:
        _LATEST_BENCHMARK[source] = result


def clear_latest_benchmark(source: Optional[str] = None) -> None:
    with _LATEST_LOCK:
        if source is None:
            _LATEST_BENCHMARK.clear()
        else:
            _LATEST_BENCHMARK.pop(source, None)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def run_cpu_benchmark(
    threads: Optional[int] = None,
    duration_cap_s: float = 0.35,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Run a short multi-threaded SHA-256 hashing workload (GIL-free in C)."""
    n_threads = max(1, min(threads or (os.cpu_count() or 1), 8))
    duration_cap_s = max(0.05, min(float(duration_cap_s), 2.0))
    block = b"hwassist-cpu-bench-" * 216  # ~4 KB
    deadline = time.perf_counter() + duration_cap_s

    def _worker() -> int:
        blocks = 0
        h = hashlib.sha256
        while time.perf_counter() < deadline:
            if cancel_event and cancel_event.is_set():
                break
            for _ in range(32):
                h(block).digest()
                blocks += 1
        return blocks

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=n_threads) as pool:
        counts = list(pool.map(lambda _: _worker(), range(n_threads)))
    elapsed = max(time.perf_counter() - t0, 1e-6)
    if cancel_event and cancel_event.is_set():
        return {
            "name": "CPU Benchmark",
            "ok": False,
            "error": "Cancelled",
            "execution_time_ms": round(elapsed * 1000, 1),
            "timestamp": _now_iso(),
        }
    total_blocks = sum(counts)
    total_mb = (total_blocks * len(block)) / (1024 * 1024)
    mb_s = round(total_mb / elapsed, 1)
    return {
        "name": "CPU Benchmark",
        "ok": True,
        "measured": f"{mb_s} MB/s",
        "throughput_mb_s": mb_s,
        "execution_time_ms": round(elapsed * 1000, 1),
        "conditions": f"{n_threads} thread(s), SHA-256 4 KB blocks",
        "timestamp": _now_iso(),
        "limitations": ["Measures integer/hashing throughput; does not stress GPU or thermal throttling."],
    }


def run_memory_benchmark(
    size_mb: int = 16,
    passes: int = 4,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Measure bounded sequential memory write and read throughput."""
    size_mb = max(1, min(int(size_mb), 64))
    passes = max(1, min(int(passes), 8))
    size_bytes = size_mb * 1024 * 1024
    try:
        t0 = time.perf_counter()
        buf = bytearray(size_bytes)
        pattern = b"\x5a" * 4096
        w0 = time.perf_counter()
        for _ in range(passes):
            if cancel_event and cancel_event.is_set():
                return {"name": "Memory Benchmark", "ok": False, "error": "Cancelled", "timestamp": _now_iso()}
            for off in range(0, size_bytes, 4096):
                buf[off : off + 4096] = pattern
        write_s = max(time.perf_counter() - w0, 1e-6)

        r0 = time.perf_counter()
        acc = 0
        for _ in range(passes):
            if cancel_event and cancel_event.is_set():
                return {"name": "Memory Benchmark", "ok": False, "error": "Cancelled", "timestamp": _now_iso()}
            acc ^= buf[0] ^ buf[-1]
            _ = memoryview(buf).tobytes()
        read_s = max(time.perf_counter() - r0, 1e-6)
        total_ms = round((time.perf_counter() - t0) * 1000, 1)
        total_mb = size_mb * passes
        w_mb_s = round(total_mb / write_s, 1)
        r_mb_s = round(total_mb / read_s, 1)
        return {
            "name": "Memory Benchmark",
            "ok": True,
            "measured": f"Read {r_mb_s} MB/s · Write {w_mb_s} MB/s",
            "read_mb_s": r_mb_s,
            "write_mb_s": w_mb_s,
            "execution_time_ms": total_ms,
            "conditions": f"{size_mb} MB buffer, {passes} pass(es)",
            "timestamp": _now_iso(),
            "limitations": ["Measured via Python bytearray/memoryview; reflects user-space copy bandwidth."],
        }
    except MemoryError:
        return {
            "name": "Memory Benchmark",
            "ok": False,
            "error": "Insufficient memory for benchmark buffer",
            "timestamp": _now_iso(),
        }


def run_storage_benchmark(
    size_mb: int = 8,
    temp_dir: Optional[str] = None,
    read_only: bool = False,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Measure sequential read/write on an isolated temp file, with read-only fallback."""
    size_mb = max(1, min(int(size_mb), 32))
    chunk = b"\xa5" * (1024 * 1024)  # 1 MB chunk

    def _read_only_fallback(note: str) -> Dict[str, Any]:
        probe = Path(__file__).resolve()
        try:
            t0 = time.perf_counter()
            data = probe.read_bytes()
            elapsed = max(time.perf_counter() - t0, 1e-6)
            mb_s = round((len(data) / (1024 * 1024)) / elapsed, 1)
            return {
                "name": "Storage Benchmark",
                "ok": True,
                "read_only": True,
                "measured": f"Read-only {mb_s} MB/s",
                "read_mb_s": mb_s,
                "write_mb_s": None,
                "execution_time_ms": round(elapsed * 1000, 1),
                "conditions": f"Read-only fallback ({len(data)} bytes)",
                "timestamp": _now_iso(),
                "limitations": [note, "OS page cache may inflate small sequential read speeds."],
            }
        except OSError as e:
            return {"name": "Storage Benchmark", "ok": False, "error": str(e), "timestamp": _now_iso()}

    if read_only:
        return _read_only_fallback("Write testing disabled (read-only mode).")

    try:
        with tempfile.TemporaryDirectory(prefix="hwassist_bench_", dir=temp_dir) as td:
            fpath = Path(td) / "seq_test.bin"
            t0 = time.perf_counter()
            with open(fpath, "wb") as f:
                for _ in range(size_mb):
                    if cancel_event and cancel_event.is_set():
                        return {"name": "Storage Benchmark", "ok": False, "error": "Cancelled", "timestamp": _now_iso()}
                    f.write(chunk)
                f.flush()
                os.fsync(f.fileno())
            write_s = max(time.perf_counter() - t0, 1e-6)

            r0 = time.perf_counter()
            with open(fpath, "rb") as f:
                while f.read(1024 * 1024):
                    if cancel_event and cancel_event.is_set():
                        return {"name": "Storage Benchmark", "ok": False, "error": "Cancelled", "timestamp": _now_iso()}
            read_s = max(time.perf_counter() - r0, 1e-6)
            total_ms = round((time.perf_counter() - t0) * 1000, 1)
            w_mb_s = round(size_mb / write_s, 1)
            r_mb_s = round(size_mb / read_s, 1)
            return {
                "name": "Storage Benchmark",
                "ok": True,
                "read_only": False,
                "measured": f"Read {r_mb_s} MB/s · Write {w_mb_s} MB/s",
                "read_mb_s": r_mb_s,
                "write_mb_s": w_mb_s,
                "execution_time_ms": total_ms,
                "conditions": f"{size_mb} MB temp file (fsync on write)",
                "timestamp": _now_iso(),
                "limitations": ["Sequential read of a small temp file may hit OS page cache."],
            }
    except PermissionError:
        return _read_only_fallback("Temp directory write permission denied; used read-only mode.")
    except OSError as e:
        return _read_only_fallback(f"Write test unavailable ({type(e).__name__}); used read-only mode.")


def run_benchmarks(
    timeout_s: float = 10.0,
    cancel_event: Optional[threading.Event] = None,
    cpu_duration_s: float = 0.35,
    mem_size_mb: int = 16,
    storage_size_mb: int = 8,
    temp_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute bounded CPU, Memory, and Storage benchmarks with timeout protection."""
    ev = cancel_event or threading.Event()
    t0 = time.perf_counter()
    results: Dict[str, Any] = {}

    def _run_all():
        results["cpu"] = run_cpu_benchmark(duration_cap_s=cpu_duration_s, cancel_event=ev)
        if not ev.is_set():
            results["memory"] = run_memory_benchmark(size_mb=mem_size_mb, cancel_event=ev)
        if not ev.is_set():
            results["storage"] = run_storage_benchmark(size_mb=storage_size_mb, temp_dir=temp_dir, cancel_event=ev)

    worker = threading.Thread(target=_run_all, daemon=True)
    worker.start()
    worker.join(timeout=timeout_s)
    if worker.is_alive():
        ev.set()
        worker.join(timeout=1.0)
        return {
            "ok": False,
            "timed_out": True,
            "error": f"Benchmark exceeded {timeout_s}s timeout and was stopped.",
            "timestamp": _now_iso(),
            "platform": sys.platform,
            "results": results,
        }

    return {
        "ok": all(r.get("ok") for r in results.values()) if results else False,
        "timed_out": False,
        "total_time_ms": round((time.perf_counter() - t0) * 1000, 1),
        "timestamp": _now_iso(),
        "platform": sys.platform,
        "results": results,
    }


def format_benchmark_text(data: Dict[str, Any]) -> str:
    """Format benchmark results deterministically for Offline Mode."""
    if not data or not data.get("available", True):
        return (data or {}).get("note") or "No benchmark has been run yet. Click 'Start Benchmark' in the Source panel."
    if data.get("timed_out"):
        return data.get("error") or "Benchmark timed out."
    res = data.get("results") or {}
    if not res:
        return "No benchmark results are available yet. Click 'Start Benchmark' to run one."
    lines = [f"Latest Benchmark ({data.get('timestamp', 'unknown time')}, total {data.get('total_time_ms', '?')} ms):"]
    for key in ("cpu", "memory", "storage"):
        r = res.get(key)
        if not r:
            continue
        if r.get("ok"):
            lines.append(f"- {r['name']}: {r['measured']} ({r.get('execution_time_ms')} ms; {r.get('conditions')})")
        else:
            lines.append(f"- {r['name']}: unavailable ({r.get('error', 'failed')})")
    return "\n".join(lines)
