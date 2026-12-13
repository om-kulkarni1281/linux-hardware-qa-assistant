"""LLM-callable tools. Each is read-only, takes validated params, and returns structured
JSON that already contains human-readable values and pre-computed answers (e.g. the RAM
upgrade headroom), so the model never has to guess or do arithmetic.
"""
from __future__ import annotations

import os
import re
import shutil
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List

from . import parsers as P
from . import windows_hw as W
from .executor import ExecutionFailed, PermissionNeeded, ToolUnavailable

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class ToolError(Exception):
    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.hint = hint


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: Dict[str, Any]  # JSON-schema-ish: {"properties": {...}}
    func: Callable
    ttl: int  # seconds a cached result stays valid (live values expire quickly)


def _clean(obj: Any) -> Any:
    """Hardware strings (model names, labels) are untrusted: strip control chars, cap length."""
    if isinstance(obj, str):
        return _CTRL.sub("", obj)[:200]
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean(v) for v in obj]
    return obj


def _first(runner, attempts: List[Callable]):
    """Try data sources in order (fallback hierarchy). Returns (data, source) or raises."""
    errs = []
    for fn in attempts:
        try:
            return fn()
        except (ToolUnavailable, ExecutionFailed, ValueError, KeyError) as e:
            errs.append(str(e))
    raise ToolError("; ".join(errs) or "no data source available")


# ------------------------------------------------------------------ tools
_LINUX_PREV_STAT: Optional[Dict[str, tuple]] = None


def _linux_cpu_usage(runner) -> Dict[str, Any]:
    global _LINUX_PREV_STAT
    try:
        s1 = P.parse_proc_stat(runner.read("/proc/stat"))
    except ToolUnavailable:
        return {"usage_percent": None, "per_core_usage": None}
    if not s1:
        return {"usage_percent": None, "per_core_usage": None}
    if getattr(runner, "name", None) != "live":
        return {"usage_percent": None, "per_core_usage": None}
    prev = _LINUX_PREV_STAT
    if prev is None:
        time.sleep(0.12)
        try:
            s2 = P.parse_proc_stat(runner.read("/proc/stat"))
        except ToolUnavailable:
            return {"usage_percent": None, "per_core_usage": None}
        _LINUX_PREV_STAT = s2
        return P.compute_cpu_usage(s1, s2)
    _LINUX_PREV_STAT = s1
    return P.compute_cpu_usage(prev, s1)


def _linux_cpu_temp(runner) -> Optional[float]:
    try:
        zones = [z for z in runner.listdir("/sys/class/thermal") if re.fullmatch(r"thermal_zone\d{1,2}", z)]
    except ToolUnavailable:
        return None
    preferred = ("x86_pkg_temp", "k10temp", "coretemp", "cpu-thermal", "acpitz")
    best: Optional[float] = None
    best_rank = len(preferred) + 1
    for z in zones:
        try:
            ztype = runner.read(f"/sys/class/thermal/{z}/type").strip().lower()
            raw = int(runner.read(f"/sys/class/thermal/{z}/temp").strip())
        except (ToolUnavailable, ValueError):
            continue
        c = round(raw / 1000.0, 1)
        if not (-20.0 <= c <= 130.0):
            continue
        rank = next((i for i, p in enumerate(preferred) if p in ztype), len(preferred))
        if rank < best_rank:
            best, best_rank = c, rank
    return best


def cpu_info(runner, args):
    if getattr(runner, "platform_name", "linux") == "windows":
        return W.cpu_info(runner, args)
    data, src = _first(runner, [
        lambda: (P.parse_lscpu(runner.run("lscpu")), "lscpu"),
        lambda: (P.parse_cpuinfo(runner.read("/proc/cpuinfo")), "/proc/cpuinfo (limited: lscpu unavailable)"),
    ])
    for key, path in (("max_mhz", "cpuinfo_max_freq"), ("min_mhz", "cpuinfo_min_freq"), ("current_mhz", "scaling_cur_freq")):
        if data.get(key) is None:
            try:
                data[key] = round(int(runner.read(f"/sys/devices/system/cpu/cpu0/cpufreq/{path}").strip()) / 1000)
            except (ToolUnavailable, ValueError):
                pass
    usage = _linux_cpu_usage(runner)
    data.setdefault("current_mhz", None)
    data["usage_percent"] = usage["usage_percent"]
    data["per_core_usage"] = usage["per_core_usage"]
    data["temperature_c"] = _linux_cpu_temp(runner)
    return {**data, "source": src}


def _upgrade(phys: dict, installed_bytes: int) -> dict:
    mx, free = phys["maximum_capacity_bytes"], phys["free_slots"]
    if not mx:
        return {"can_determine": False, "reason": "BIOS did not report a maximum capacity"}
    headroom = max(mx - installed_bytes, 0)
    gib = 1024**3
    stick = None
    if free > 0 and headroom > 0:
        per_slot = headroom / free / gib
        stick = next((s for s in (128, 64, 32, 16, 8, 4, 2) if s <= per_slot), None)
    mod_types = {m["type"] for m in phys["modules"] if m["type"]}
    return {
        "can_determine": True,
        "board_max_human": P.human_bytes(mx),
        "installed_modules_human": P.human_bytes(installed_bytes),
        "additional_capacity_possible_human": P.human_bytes(headroom),
        "free_slots": free,
        "largest_single_stick_gb": stick,
        "memory_type_to_buy": ", ".join(sorted(mod_types)) or None,
        "can_add_ram_without_replacing": free > 0 and headroom > 0,
        "soldered_suspected": phys["soldered_suspected"],
        "caveat": "Maximum comes from BIOS/SMBIOS data; some vendors report it inaccurately, so check the vendor's spec sheet before buying.",
    }


def memory_info(runner, args):
    if getattr(runner, "platform_name", "linux") == "windows":
        return W.memory_info(runner, args, _upgrade)
    usage, notes = None, []
    try:
        usage, usrc = _first(runner, [
            lambda: (P.parse_free(runner.run("free")), "free -b"),
            lambda: (P.parse_meminfo(runner.read("/proc/meminfo")), "/proc/meminfo"),
        ])
        if usage and usage.get("committed_human") is None:
            try:
                mi = P.parse_meminfo(runner.read("/proc/meminfo"))
                for k in ("committed_human", "free_human", "cached_human"):
                    if usage.get(k) is None and mi.get(k) is not None:
                        usage[k] = mi[k]
            except ToolUnavailable:
                pass
    except ToolError:
        pass
    physical, upgrade, priv = None, None, "available"
    try:
        physical = P.parse_dmidecode_memory(runner.run("dmidecode_memory"))
        installed = sum(m["size_bytes"] for m in physical["modules"])
        if installed:
            physical["installed_human"] = P.human_bytes(installed)
        upgrade = _upgrade(physical, installed)
    except PermissionNeeded:
        priv = "unavailable: reading slot/maximum-capacity data needs root (run scripts/install_sudoers.sh once)"
    except ToolUnavailable as e:
        priv = f"unavailable: {e}"
    except (ExecutionFailed, ValueError) as e:
        priv = f"unavailable: dmidecode returned no usable data ({e})"
    if usage is None and physical is None:
        raise ToolError("no memory data source worked", "check that `free` or /proc/meminfo is readable")
    out: Dict[str, Any] = {"usage": usage, "slot_and_capacity_data": priv}
    if physical:
        out["physical"] = physical
        out["upgrade"] = upgrade
    else:
        out["hint"] = "Without root data I can report installed RAM, but not free slots or the board's maximum."
    return out


def storage_info(runner, args):
    if getattr(runner, "platform_name", "linux") == "windows":
        return W.storage_info(runner, args)
    disks = None
    for cmd in ("lsblk", "lsblk_basic"):  # second form works on older util-linux
        if not runner.available(cmd):
            continue
        try:
            disks = P.parse_lsblk(runner.run(cmd))
            break
        except (ExecutionFailed, ValueError, KeyError):
            continue
    if disks is None:
        raise ToolError("lsblk is not installed or could not be read", "install util-linux")
    dev = args.get("device")
    if dev:
        disks = [d for d in disks if d["name"] == dev]
        if not disks:
            raise ToolError(f"no disk named '{dev}'")
    if getattr(runner, "name", None) == "live":
        for d in disks:
            for p in d.get("partitions", []):
                mp = p.get("mountpoint")
                if mp and os.path.isdir(mp):
                    try:
                        du = shutil.disk_usage(mp)
                        p["free_bytes"] = du.free
                        p["free_human"] = P.human_bytes(du.free)
                        p["used_bytes"] = du.used
                        p["used_human"] = P.human_bytes(du.used)
                        pct = round(du.used / du.total * 100) if du.total else 0
                        p["used_percent"] = pct
                        p["low_space"] = bool(pct >= 90 or (du.free < 10 * 1024**3 and pct >= 85))
                    except OSError:
                        pass
    return {"disks": disks, "count": len(disks)}


def gpu_info(runner, args):
    if getattr(runner, "platform_name", "linux") == "windows":
        return W.gpu_info(runner, args)
    out: Dict[str, Any] = {"gpus": [], "sources": []}
    try:
        out["gpus"] = [
            {
                "vendor": d["vendor"],
                "device": d["device"],
                "kind": P.classify_gpu_kind(d["vendor"], d["device"]),
            }
            for d in P.pci_gpus(P.parse_lspci_mm(runner.run("lspci")))
        ]
        out["sources"].append("lspci")
    except (ToolUnavailable, ExecutionFailed):
        out["lspci"] = "unavailable (install pciutils for model names)"
        try:  # minimal installs: PCI vendor/device ids from sysfs, no names
            for card in sorted(n for n in runner.listdir("/sys/class/drm") if re.fullmatch(r"card\d{1,2}", n)):
                base = f"/sys/class/drm/{card}/device/"
                try:
                    out["gpus"].append(P.parse_drm_ids(runner.read(base + "vendor"), runner.read(base + "device")))
                except (ToolUnavailable, ValueError):
                    continue
            if out["gpus"]:
                out["sources"].append("/sys/class/drm (ids only)")
        except ToolUnavailable:
            pass
    try:
        out["nvidia"] = P.parse_nvidia_smi(runner.run("nvidia_smi"))
        out["sources"].append("nvidia-smi")
    except (ToolUnavailable, ExecutionFailed):
        out["nvidia"] = "nvidia-smi not available (normal if there is no NVIDIA driver)"
    if not out["sources"]:
        raise ToolError("neither lspci nor nvidia-smi is available", "install pciutils")
    return out


def network_info(runner, args):
    if getattr(runner, "platform_name", "linux") == "windows":
        return W.network_info(runner, args)
    try:
        devs = P.pci_network(P.parse_lspci_mm(runner.run("lspci")))
    except (ToolUnavailable, ExecutionFailed) as e:
        try:  # no pciutils: interface names only (never MAC addresses)
            names = [n for n in runner.listdir("/sys/class/net") if P.classify_iface(n)]
        except ToolUnavailable:
            raise ToolError(str(e), "install pciutils") from e
        return {"adapters": [{"type": P.classify_iface(n), "vendor": "unknown", "device": f"interface {n} (adapter model needs pciutils)"} for n in names],
                "note": "pciutils not installed: showing network interfaces only."}
    return {"adapters": [{"type": d["class"], "vendor": d["vendor"], "device": d["device"]} for d in devs]}


def system_info(runner, args):
    if getattr(runner, "platform_name", "linux") == "windows":
        return W.system_info(runner, args)
    def rd(p):
        try:
            return runner.read(p).strip() or None
        except ToolUnavailable:
            return None
    d = "/sys/class/dmi/id/"
    osr = {}
    for path in ("/etc/os-release", "/usr/lib/os-release"):
        try:
            osr = P.parse_os_release(runner.read(path))
            break
        except ToolUnavailable:
            continue
    os_name = (
        osr.get("PRETTY_NAME")
        or " ".join(x for x in (osr.get("NAME"), osr.get("VERSION") or osr.get("VERSION_ID")) if x)
        or osr.get("ID")
        or None
    )
    out = {
        "machine": {"vendor": rd(d + "sys_vendor"), "model": rd(d + "product_version") or rd(d + "product_name"),
                    "product_code": rd(d + "product_name"), "bios_version": rd(d + "bios_version"), "bios_date": rd(d + "bios_date")},
        "os": {
            "name": os_name,
            "distro": osr.get("ID"),
            "version": osr.get("VERSION_ID") or osr.get("VERSION"),
            "kernel": rd("/proc/sys/kernel/osrelease"),
        },
    }
    if not any(out["machine"].values()) and not any(out["os"].values()):
        raise ToolError("no system identification data readable")
    return out


def battery_info(runner, args):
    if getattr(runner, "platform_name", "linux") == "windows":
        return W.battery_info(runner, args)
    try:
        bats = [n for n in runner.listdir("/sys/class/power_supply") if n.startswith("BAT")]
    except ToolUnavailable as e:
        raise ToolError(str(e)) from e
    if not bats:
        return {"battery_present": False, "note": "No battery found (desktop or battery not exposed)."}
    out = []
    for b in bats:
        def rd(a, b=b):
            try:
                return runner.read(f"/sys/class/power_supply/{b}/{a}").strip()
            except ToolUnavailable:
                return None
        num = lambda v: int(v) if v and v.isdigit() else None  # noqa: E731
        e_full, e_design = num(rd("energy_full")), num(rd("energy_full_design"))
        c_full, c_design = num(rd("charge_full")), num(rd("charge_full_design"))
        full = e_full or c_full
        design = e_design or c_design
        design_mwh = round(e_design / 1000) if e_design and e_design > 0 else None
        full_mwh = round(e_full / 1000) if e_full and e_full > 0 else None
        health = P.battery_health(full, design)
        out.append({
            "name": b,
            "manufacturer": rd("manufacturer"),
            "charge_percent": num(rd("capacity")),
            "status": rd("status"),
            "technology": rd("technology"),
            "cycle_count": num(rd("cycle_count")),
            "design_capacity_mwh": design_mwh,
            "full_charge_capacity_mwh": full_mwh,
            "health_percent_of_design_capacity": health,
            "wear_level_percent": P.battery_wear(health),
        })
    return {"battery_present": True, "batteries": out}


def _hardware_snapshot(runner) -> Dict[str, dict]:
    """Collect the five core hardware categories once for score and root-cause tools."""
    def _safe(fn):
        try:
            return {"ok": True, "data": _clean(fn(runner, {}))}
        except ToolError as e:
            return {"ok": False, "error": str(e), "hint": e.hint}
        except PermissionNeeded as e:
            return {"ok": False, "error": str(e)}
        except (ToolUnavailable, ExecutionFailed) as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:
            return {"ok": False, "error": type(e).__name__}

    return {
        "get_cpu_info": _safe(cpu_info),
        "get_memory_info": _safe(memory_info),
        "get_storage_info": _safe(storage_info),
        "get_gpu_info": _safe(gpu_info),
        "get_battery_info": _safe(battery_info),
    }


def health_score_info(runner, _args: Dict[str, Any]) -> Dict[str, Any]:
    """Compute the Hardware Health Score (0-100) from the current runner's hardware metrics."""
    from .insights import compute_health_score
    return compute_health_score(_hardware_snapshot(runner))


def root_cause_info(runner, _args: Dict[str, Any]) -> Dict[str, Any]:
    """Run read-only Hardware Root Cause Analysis and metric correlation."""
    from .insights import analyze_root_causes
    return analyze_root_causes(_hardware_snapshot(runner))


def upgrade_advisor_info(runner, _args: Dict[str, Any]) -> Dict[str, Any]:
    """Analyze detected RAM, storage, GPU, and system details for compatible upgrades."""
    from .insights import advise_upgrades
    snap = _hardware_snapshot(runner)
    try:
        snap["get_system_info"] = {"ok": True, "data": _clean(system_info(runner, {}))}
    except Exception as e:
        snap["get_system_info"] = {"ok": False, "error": type(e).__name__}
    return advise_upgrades(snap)


def benchmark_results_info(runner, _args: Dict[str, Any]) -> Dict[str, Any]:
    """Return the latest recorded CPU, memory, and storage benchmark results (never invents data)."""
    from .benchmark import get_latest_benchmark
    source = getattr(runner, "name", "live")
    if source != "live":
        return {
            "available": False,
            "note": "Benchmarks only run on live host hardware (not on recorded sample data).",
        }
    latest = get_latest_benchmark(source)
    if not latest:
        return {
            "available": False,
            "note": "No benchmark has been run yet. Click 'Start Benchmark' in the Source panel to run a quick CPU, memory, and storage test.",
        }
    return {"available": True, **latest}


_NONE = {"properties": {}}
TOOLS: List[Tool] = [
    Tool("get_cpu_info", "CPU model, physical cores, logical CPUs/threads, live usage %, per-core usage, current/min/max clock speeds, temperature (if exposed), caches, architecture.", _NONE, cpu_info, 2),
    Tool("get_memory_info",
         "RAM: total/used/available/free, cached/committed memory, plus (if permitted) physical slots, free slots, installed module capacities/types/speeds, board maximum capacity and upgrade analysis. Use for any RAM or upgrade question.",
         _NONE, memory_info, 20),
    Tool("get_storage_info",
         "Disks and drive partitions: model, manufacturer, interface, SMART health (if exposed), total size, type (NVMe SSD / SATA SSD / HDD / eMMC / USB external), mountpoints/drive letters (e.g. C:, D:, /), filesystem, used/free space, usage %, and low-space warnings. Optionally filter to one disk or drive like 'nvme0n1', 'disk0', or 'C:'.",
         {"properties": {"device": {"type": "string", "description": "Optional disk or drive name, e.g. nvme0n1, disk0, or C:", "pattern": r"[A-Za-z0-9_:-]{1,32}"}}},
         storage_info, 30),
    Tool("get_gpu_info", "Graphics adapters (integrated/dedicated classification, vendor, model, driver version) and NVIDIA VRAM/usage/temperature/clock if available.", _NONE, gpu_info, 15),
    Tool("get_network_hardware", "Wi-Fi and Ethernet adapters (hardware models).", _NONE, network_info, 3600),
    Tool("get_system_info", "Laptop vendor/model, BIOS version/date, OS and kernel version.", _NONE, system_info, 3600),
    Tool("get_battery_info", "Battery charge, charging status, cycle count, design/full charge capacity (mWh), health percentage and wear level.", _NONE, battery_info, 20),
    Tool("get_health_score", "Overall Hardware Health Score (0-100), category (Excellent/Good/Fair/Needs Attention), per-component breakdown, positive/negative factors, and unmeasured metric limitations.", _NONE, health_score_info, 10),
    Tool("get_root_cause_analysis", "Correlated Hardware Root Cause Analysis: identifies bottlenecks (CPU, RAM, storage, GPU, battery, thermals), severity, confidence, confirmed vs possible causes, and recommendations.", _NONE, root_cause_info, 10),
    Tool("get_benchmark_results", "Latest measured CPU, memory, and storage benchmark throughput, execution time, test conditions, and limitations (if a benchmark has been run).", _NONE, benchmark_results_info, 2),
    Tool("get_upgrade_recommendations", "Compatible RAM, storage (NVMe/SATA), and GPU upgrade recommendations based on actual slots, interfaces, and device type.", _NONE, upgrade_advisor_info, 30),
]
TOOL_MAP = {t.name: t for t in TOOLS}


def _validate(tool: Tool, args: Any) -> Dict[str, Any]:
    if not isinstance(args, dict):
        raise ToolError("arguments must be an object")
    props = tool.parameters["properties"]
    extra = set(args) - set(props)
    if extra:
        raise ToolError(f"unknown parameter(s): {sorted(extra)}")
    for k, v in args.items():
        if props[k].get("type") == "string":
            if not isinstance(v, str) or not re.fullmatch(props[k].get("pattern", r".{0,64}"), v):
                raise ToolError(f"invalid value for '{k}'")
    return args


def execute_tool(runner, name: str, args: Any = None) -> Dict[str, Any]:
    """Single entry point used by the agent. Never raises; always returns {ok, data|error}."""
    tool = TOOL_MAP.get(name)
    if tool is None:
        return {"ok": False, "error": f"Unknown tool '{name}'. Only registered read-only tools can run."}
    t0 = time.perf_counter()
    try:
        data = tool.func(runner, _validate(tool, {} if args is None else args))
        return {"ok": True, "data": _clean(data), "ms": round((time.perf_counter() - t0) * 1000)}
    except ToolError as e:
        return {"ok": False, "error": str(e), "hint": e.hint}
    except PermissionNeeded as e:
        return {"ok": False, "error": str(e), "hint": "needs the scoped sudo rule (scripts/install_sudoers.sh)"}
    except (ToolUnavailable, ExecutionFailed) as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:  # parser surprise on exotic hardware must not crash the chat
        return {"ok": False, "error": f"unexpected parsing problem: {type(e).__name__}"}
