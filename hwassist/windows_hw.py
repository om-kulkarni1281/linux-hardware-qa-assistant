"""Read-only Windows native hardware detection.

Uses fixed, allow-listed CIM/WMI queries via PowerShell (no user input ever
reaches a command line) and Windows kernel32 ctypes APIs for live memory/power
status. Returns the exact same canonical dict schema as the Linux tools.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import threading
import time
from ctypes import wintypes
from typing import Any, Dict, List, Optional, Tuple

from . import parsers as P
from .executor import ExecutionFailed, ToolUnavailable

_SMBIOS_MEM_TYPE = {
    20: "DDR",
    21: "DDR2",
    22: "DDR2 FB-DIMM",
    24: "DDR3",
    26: "DDR4",
    30: "LPDDR4",
    34: "DDR5",
    35: "LPDDR5",
}

_BATTERY_STATUS = {
    1: "Discharging",
    2: "AC / Charging",
    3: "Full",
    4: "Low",
    5: "Critical",
    6: "Charging",
    7: "Charging (High)",
    8: "Charging (Low)",
    9: "Charging (Critical)",
}

_BATTERY_CHEM = {
    1: "Other",
    2: "Unknown",
    3: "Lead Acid",
    4: "Nickel Cadmium",
    5: "Nickel Metal Hydride",
    6: "Lithium-ion",
    7: "Zinc air",
    8: "Lithium Polymer",
}


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


def _json_list(raw: str) -> List[Dict[str, Any]]:
    txt = (raw or "").strip()
    if not txt:
        return []
    val = json.loads(txt)
    if isinstance(val, dict):
        return [val]
    return [x for x in val if isinstance(x, dict)]


def _query_list(runner, cmd_id: str) -> List[Dict[str, Any]]:
    return _json_list(runner.run(cmd_id))


class _PERFORMANCE_INFO(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("CommitTotal", ctypes.c_size_t),
        ("CommitLimit", ctypes.c_size_t),
        ("CommitPeak", ctypes.c_size_t),
        ("PhysicalTotal", ctypes.c_size_t),
        ("PhysicalAvailable", ctypes.c_size_t),
        ("SystemCache", ctypes.c_size_t),
        ("KernelTotal", ctypes.c_size_t),
        ("KernelPaged", ctypes.c_size_t),
        ("KernelNonpaged", ctypes.c_size_t),
        ("PageSize", ctypes.c_size_t),
        ("HandleCount", wintypes.DWORD),
        ("ProcessCount", wintypes.DWORD),
        ("ThreadCount", wintypes.DWORD),
    ]


def _live_memory_usage() -> Optional[Dict[str, Any]]:
    try:
        st = _MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return None
        total = int(st.ullTotalPhys)
        avail = int(st.ullAvailPhys)
        used = max(total - avail, 0)
        swap_total = max(int(st.ullTotalPageFile) - total, 0)
        cached_human = None
        committed_human = None
        commit_limit_human = None
        try:
            pi = _PERFORMANCE_INFO()
            pi.cb = ctypes.sizeof(_PERFORMANCE_INFO)
            if ctypes.windll.kernel32.K32GetPerformanceInfo(ctypes.byref(pi), pi.cb) and pi.PageSize:
                ps = int(pi.PageSize)
                cached_human = P.human_bytes(int(pi.SystemCache) * ps)
                committed_human = P.human_bytes(int(pi.CommitTotal) * ps)
                commit_limit_human = P.human_bytes(int(pi.CommitLimit) * ps)
        except Exception:
            pass
        return {
            "used_percent": round(used / total * 100) if total else 0,
            "total_bytes": total,
            "total_human": P.human_bytes(total),
            "used_human": P.human_bytes(used),
            "available_human": P.human_bytes(avail),
            "free_human": None,  # Windows reports Standby+Free combined as PhysicalAvailable
            "cached_human": cached_human,
            "committed_human": committed_human,
            "commit_limit_human": commit_limit_human,
            "swap_total_human": P.human_bytes(swap_total) if swap_total else "0 B",
        }
    except Exception:
        return None


def _kb_human(kb: Any) -> Optional[str]:
    try:
        n = int(kb)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    return f"{n // 1024} MiB" if n >= 1024 and n % 1024 == 0 else f"{n} KiB"


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class _SYS_PROC_PERF(ctypes.Structure):
    _fields_ = [
        ("IdleTime", ctypes.c_longlong),
        ("KernelTime", ctypes.c_longlong),
        ("UserTime", ctypes.c_longlong),
        ("DpcTime", ctypes.c_longlong),
        ("InterruptTime", ctypes.c_longlong),
        ("InterruptCount", ctypes.c_ulong),
    ]


class _PROC_POWER_INFO(ctypes.Structure):
    _fields_ = [
        ("Number", ctypes.c_ulong),
        ("MaxMhz", ctypes.c_ulong),
        ("CurrentMhz", ctypes.c_ulong),
        ("MhzLimit", ctypes.c_ulong),
        ("MaxIdleState", ctypes.c_ulong),
        ("CurrentIdleState", ctypes.c_ulong),
    ]


_CPU_LOCK = threading.Lock()
_PREV_SYS_TIMES: Optional[Tuple[int, int]] = None
_PREV_PER_CORE: Optional[List[Tuple[int, int]]] = None


def _ft_int(ft: _FILETIME) -> int:
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime


def _read_sys_times() -> Optional[Tuple[int, int]]:
    try:
        i, k, u = _FILETIME(), _FILETIME(), _FILETIME()
        if ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u)):
            return _ft_int(i), _ft_int(k) + _ft_int(u)
    except Exception:
        pass
    return None


def _read_per_core_times(ncpu: int) -> Optional[List[Tuple[int, int]]]:
    if ncpu <= 0:
        return None
    try:
        arr = (_SYS_PROC_PERF * ncpu)()
        ret_len = ctypes.c_ulong(0)
        rc = ctypes.windll.ntdll.NtQuerySystemInformation(8, arr, ctypes.sizeof(arr), ctypes.byref(ret_len))
        if rc == 0:
            return [(arr[idx].IdleTime, arr[idx].KernelTime + arr[idx].UserTime) for idx in range(ncpu)]
    except Exception:
        pass
    return None


def _sample_cpu_usage(logical_cpus: Optional[int]) -> Tuple[Optional[float], Optional[List[float]]]:
    global _PREV_SYS_TIMES, _PREV_PER_CORE
    ncpu = logical_cpus or os.cpu_count() or 1
    with _CPU_LOCK:
        s1 = _PREV_SYS_TIMES
        p1 = _PREV_PER_CORE
        if s1 is None:
            s1 = _read_sys_times()
            p1 = _read_per_core_times(ncpu)
            if s1 is None:
                return None, None
            time.sleep(0.12)
        s2 = _read_sys_times()
        p2 = _read_per_core_times(ncpu)
        if s2 is None:
            return None, None
        _PREV_SYS_TIMES = s2
        _PREV_PER_CORE = p2

    overall = None
    di, dt = s2[0] - s1[0], s2[1] - s1[1]
    if dt > 0:
        overall = max(0.0, min(100.0, round(100.0 * (dt - di) / dt, 1)))
    per_core = None
    if p1 and p2 and len(p1) == len(p2):
        vals = []
        for a, b in zip(p1, p2):
            cdi, cdt = b[0] - a[0], b[1] - a[1]
            vals.append(max(0.0, min(100.0, round(100.0 * (cdt - cdi) / cdt, 1))) if cdt > 0 else 0.0)
        per_core = vals
    return overall, per_core


def _current_clock_mhz(logical_cpus: Optional[int]) -> Tuple[Optional[int], Optional[int]]:
    ncpu = logical_cpus or os.cpu_count() or 1
    try:
        arr = (_PROC_POWER_INFO * ncpu)()
        rc = ctypes.windll.powrprof.CallNtPowerInformation(11, None, 0, arr, ctypes.sizeof(arr))
        if rc == 0:
            cur = int(arr[0].CurrentMhz) or None
            mx = int(arr[0].MaxMhz) or None
            return cur, mx
    except Exception:
        pass
    return None, None


def _cpu_temp_c(runner) -> Optional[float]:
    try:
        rows = _query_list(runner, "win_thermal")
        if rows and rows[0].get("CurrentTemperature") is not None:
            raw = float(rows[0]["CurrentTemperature"])
            c = round(raw / 10.0 - 273.15, 1)
            if -20.0 <= c <= 130.0:
                return c
    except (ToolUnavailable, ExecutionFailed, ValueError, TypeError):
        pass
    return None


def cpu_info(runner, args: Dict[str, Any]) -> Dict[str, Any]:
    rows = _query_list(runner, "win_cpu")
    if not rows:
        raise ValueError("Win32_Processor returned no CPU data")
    c = rows[0]
    phys = sum(int(r.get("NumberOfCores") or 0) for r in rows) or None
    logical = sum(int(r.get("NumberOfLogicalProcessors") or 0) for r in rows) or None
    tpc = (logical // phys) if phys and logical and logical >= phys else None
    width = c.get("AddressWidth")
    usage_pct, per_core = _sample_cpu_usage(logical)
    cur_mhz, pow_max_mhz = _current_clock_mhz(logical)
    max_mhz = int(c["MaxClockSpeed"]) if c.get("MaxClockSpeed") else pow_max_mhz
    return {
        "model": (c.get("Name") or "").strip() or None,
        "vendor": (c.get("Manufacturer") or "").strip() or None,
        "architecture": f"x86_{width}" if width in (32, 64) else None,
        "physical_cores": phys,
        "logical_cpus": logical,
        "threads_per_core": tpc,
        "usage_percent": usage_pct,
        "per_core_usage": per_core,
        "current_mhz": cur_mhz,
        "max_mhz": max_mhz,
        "min_mhz": None,
        "temperature_c": _cpu_temp_c(runner),
        "l2_cache": _kb_human(c.get("L2CacheSize")),
        "l3_cache": _kb_human(c.get("L3CacheSize")),
        "virtualization": "Enabled" if c.get("VirtualizationFirmwareEnabled") else None,
        "hypervisor": None,
        "source": "Win32_Processor",
    }


def memory_info(runner, args: Dict[str, Any], upgrade_fn) -> Dict[str, Any]:
    usage = _live_memory_usage()
    physical = None
    upgrade = None
    priv = "available"
    try:
        dimms = _query_list(runner, "win_mem_dimm")
        arrs = _query_list(runner, "win_mem_arr")
        modules = []
        for d in dimms:
            cap = int(d.get("Capacity") or 0)
            if cap <= 0:
                continue
            mtype = _SMBIOS_MEM_TYPE.get(int(d.get("SMBIOSMemoryType") or 0))
            spd = d.get("ConfiguredClockSpeed")
            modules.append({
                "slot": (d.get("DeviceLocator") or "").strip() or None,
                "size_bytes": cap,
                "size_human": P.human_bytes(cap),
                "type": mtype,
                "speed": f"{int(spd)} MT/s" if spd else None,
                "manufacturer": (d.get("Manufacturer") or "").strip() or None,
            })
        slots_total = sum(int(a.get("MemoryDevices") or 0) for a in arrs) or len(modules)
        max_kb = sum(int(a.get("MaxCapacityEx") or a.get("MaxCapacity") or 0) for a in arrs)
        max_bytes = max_kb * 1024 if max_kb > 0 else None
        installed = sum(m["size_bytes"] for m in modules)
        free_slots = max(slots_total - len(modules), 0)
        if not modules and slots_total == 0:
            priv = "unavailable: no SMBIOS memory slot or module data reported"
        else:
            physical = {
                "total_slots": slots_total,
                "populated_slots": len(modules),
                "free_slots": free_slots,
                "installed_human": P.human_bytes(installed) if installed else None,
                "maximum_capacity_bytes": max_bytes,
                "maximum_capacity_human": P.human_bytes(max_bytes) if max_bytes else None,
                "modules": modules,
                "soldered_suspected": False,
            }
            upgrade = upgrade_fn(physical, installed)
    except (ToolUnavailable, ExecutionFailed, ValueError, KeyError) as e:
        priv = f"unavailable: {e}"
    if usage is None and physical is None:
        raise ValueError("no Windows memory data source worked")
    out: Dict[str, Any] = {"usage": usage, "slot_and_capacity_data": priv}
    if physical:
        out["physical"] = physical
        out["upgrade"] = upgrade
    else:
        out["hint"] = "Could not read SMBIOS physical memory slots from WMI."
    return out


def _win_disk_kind(media: str, bus: str) -> str:
    m, b = (media or "").upper(), (bus or "").upper()
    if b == "NVME":
        return "NVMe SSD"
    if b == "USB":
        return "USB external"
    if m == "SSD":
        return f"{bus} SSD" if bus and bus.upper() not in ("UNKNOWN", "UNSPECIFIED") else "SSD"
    if m == "HDD":
        return "HDD (spinning disk)"
    return media or bus or "disk"


def _partition_entry(name: str, total: int, free: Optional[int], fstype: Optional[str], mountpoint: Optional[str], label: Optional[str] = None) -> Dict[str, Any]:
    used = max(total - free, 0) if (total and free is not None) else None
    pct = round(used / total * 100) if (total and used is not None) else None
    low = bool((pct is not None and pct >= 90) or (free is not None and free < 10 * 1024**3 and pct is not None and pct >= 85))
    return {
        "name": name,
        "size_bytes": total,
        "size_human": P.human_bytes(total),
        "free_bytes": free,
        "free_human": P.human_bytes(free) if free is not None else None,
        "used_bytes": used,
        "used_human": P.human_bytes(used) if used is not None else None,
        "used_percent": pct,
        "low_space": low,
        "fstype": fstype,
        "mountpoint": mountpoint,
        "label": label or None,
    }


def _collect_partitions(runner) -> tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]]]:
    """Return (partitions_by_disk_name, unmapped_partitions)."""
    by_disk: Dict[str, List[Dict[str, Any]]] = {}
    unmapped: List[Dict[str, Any]] = []
    try:
        parts = _query_list(runner, "win_partitions")
        vols = _query_list(runner, "win_volumes")
        vol_map = {
            str(v.get("DriveLetter") or "").strip().upper(): v
            for v in vols
            if v.get("DriveLetter")
        }
        for p in parts:
            letter = str(p.get("DriveLetter") or "").strip().upper()
            if not letter:
                continue
            v = vol_map.get(letter, {})
            total = int(v.get("Size") or p.get("Size") or 0)
            free_raw = v.get("SizeRemaining")
            free = int(free_raw) if free_raw is not None else None
            entry = _partition_entry(
                name=f"{letter}:",
                total=total,
                free=free,
                fstype=(v.get("FileSystem") or "").strip() or None,
                mountpoint=f"{letter}:\\",
                label=(v.get("FileSystemLabel") or "").strip() or None,
            )
            disk_num = p.get("DiskNumber")
            if disk_num is not None:
                by_disk.setdefault(f"disk{disk_num}", []).append(entry)
            else:
                unmapped.append(entry)
        if by_disk or unmapped:
            for plist in by_disk.values():
                plist.sort(key=lambda x: x["name"])
            return by_disk, unmapped
    except (ToolUnavailable, ExecutionFailed, ValueError):
        pass

    try:
        for ld in _query_list(runner, "win_logical_disks"):
            dev = str(ld.get("DeviceID") or "").strip().upper()
            if not dev:
                continue
            total = int(ld.get("Size") or 0)
            free_raw = ld.get("FreeSpace")
            free = int(free_raw) if free_raw is not None else None
            unmapped.append(_partition_entry(
                name=dev,
                total=total,
                free=free,
                fstype=(ld.get("FileSystem") or "").strip() or None,
                mountpoint=f"{dev}\\",
                label=(ld.get("VolumeName") or "").strip() or None,
            ))
    except (ToolUnavailable, ExecutionFailed, ValueError):
        pass
    return by_disk, unmapped


def storage_info(runner, args: Dict[str, Any]) -> Dict[str, Any]:
    rows = []
    try:
        rows = _query_list(runner, "win_storage")
    except (ToolUnavailable, ExecutionFailed, ValueError):
        rows = []
    if not rows:
        rows = _query_list(runner, "win_storage_fallback")
    by_disk, unmapped = _collect_partitions(runner)
    disks = []
    for i, r in enumerate(rows):
        size = int(r.get("Size") or 0)
        dev_id = r.get("DeviceId")
        if dev_id is None:
            dev_id = r.get("Index", i)
        name = f"disk{dev_id}"
        bus = (r.get("BusType") or r.get("InterfaceType") or "").strip()
        media = (r.get("MediaType") or "").strip()
        model = (r.get("FriendlyName") or r.get("Model") or "").strip() or None
        disks.append({
            "name": name,
            "model": model,
            "manufacturer": (r.get("Manufacturer") or "").strip() or None,
            "size_bytes": size,
            "size_human": P.human_bytes(size, decimal=True),
            "kind": _win_disk_kind(media, bus),
            "transport": bus.lower() or None,
            "health_status": (r.get("HealthStatus") or "").strip() or None,
            "temperature_c": None,
            "partitions": by_disk.get(name, []),
        })
    if unmapped and len(disks) == 1 and not disks[0]["partitions"]:
        disks[0]["partitions"] = unmapped
    elif unmapped:
        for d in disks:
            if not d["partitions"]:
                d["partitions"] = unmapped
                break
    dev = args.get("device")
    if dev:
        want = dev.strip().rstrip("\\").upper()
        if len(want) == 1 and want.isalpha():
            want = f"{want}:"
        disks = [
            d for d in disks
            if d["name"].upper() == want or any(p["name"].upper() == want for p in d["partitions"])
        ]
        if not disks:
            raise ValueError(f"no disk or drive named '{dev}'")
    return {"disks": disks, "count": len(disks)}


def gpu_info(runner, args: Dict[str, Any]) -> Dict[str, Any]:
    rows = _query_list(runner, "win_gpu")
    gpus = []
    for r in rows:
        device = (r.get("Name") or "").strip()
        if not device:
            continue
        vendor = (r.get("AdapterCompatibility") or "unknown").strip()
        kind = P.classify_gpu_kind(vendor, device)
        ram_raw = r.get("AdapterRAM")
        ram_bytes = int(ram_raw) if ram_raw is not None and int(ram_raw) > 0 else 0
        gpus.append({
            "vendor": vendor,
            "device": device,
            "kind": kind,
            "driver_version": (r.get("DriverVersion") or "").strip() or None,
            "vram_human": P.human_bytes(ram_bytes) if (ram_bytes > 0 and kind == "Dedicated") else None,
            "shared_memory_note": "Uses shared system RAM" if kind == "Integrated" else None,
            "status": (r.get("Status") or "").strip() or None,
        })
    out: Dict[str, Any] = {"gpus": gpus, "sources": ["Win32_VideoController"]}
    try:
        out["nvidia"] = P.parse_nvidia_smi(runner.run("nvidia_smi"))
        out["sources"].append("nvidia-smi")
    except (ToolUnavailable, ExecutionFailed):
        out["nvidia"] = "nvidia-smi not available (normal if there is no NVIDIA driver)"
    return out


_VIRTUAL_NET = re.compile(r"(virtual|vpn|loopback|hyper-v|tap-|tunnel|wan miniport)", re.I)


def network_info(runner, args: Dict[str, Any]) -> Dict[str, Any]:
    rows = _query_list(runner, "win_network")
    adapters = []
    for r in rows:
        name = (r.get("Name") or "").strip()
        pnp = (r.get("PNPDeviceID") or "").upper()
        if not name or _VIRTUAL_NET.search(name) or pnp.startswith(("ROOT\\", "SWD\\")):
            continue
        is_wifi = any(w in name.lower() for w in ("wireless", "wi-fi", "wifi", "802.11", "wlan"))
        adapters.append({
            "type": "Wi-Fi controller" if is_wifi else "Ethernet controller",
            "vendor": (r.get("Manufacturer") or "unknown").strip(),
            "device": name,
        })
    return {"adapters": adapters}


def system_info(runner, args: Dict[str, Any]) -> Dict[str, Any]:
    cs_rows = _query_list(runner, "win_system_cs")
    bios_rows = _query_list(runner, "win_system_bios")
    os_rows = _query_list(runner, "win_system_os")
    cs = cs_rows[0] if cs_rows else {}
    bios = bios_rows[0] if bios_rows else {}
    os_row = os_rows[0] if os_rows else {}
    rel_date = bios.get("ReleaseDate")
    if isinstance(rel_date, str):
        m_dt = re.search(r"/Date\((\d+)\)/", rel_date)
        if m_dt:
            import datetime
            rel_date = datetime.datetime.fromtimestamp(int(m_dt.group(1)) / 1000, tz=datetime.timezone.utc).strftime("%Y-%m-%d")
    ver = (os_row.get("Version") or "").strip()
    arch = (os_row.get("OSArchitecture") or "").strip()
    kernel = f"Windows {ver} ({arch})".strip() if ver else (arch or None)
    return {
        "machine": {
            "vendor": (cs.get("Manufacturer") or "").strip() or None,
            "model": (cs.get("Model") or "").strip() or None,
            "product_code": (cs.get("SystemFamily") or "").strip() or None,
            "bios_version": (bios.get("SMBIOSBIOSVersion") or "").strip() or None,
            "bios_date": str(rel_date).strip() if rel_date else None,
        },
        "os": {
            "name": (os_row.get("Caption") or "").strip() or None,
            "kernel": kernel,
        },
    }


def battery_info(runner, args: Dict[str, Any]) -> Dict[str, Any]:
    rows = []
    try:
        rows = _query_list(runner, "win_battery")
    except (ToolUnavailable, ExecutionFailed, ValueError):
        rows = []
    if rows:
        wmi_bat = {}
        try:
            wmi_rows = _query_list(runner, "win_battery_wmi")
            wmi_bat = wmi_rows[0] if wmi_rows else {}
        except (ToolUnavailable, ExecutionFailed, ValueError):
            wmi_bat = {}
        out = []
        for idx, b in enumerate(rows):
            raw_full = b.get("FullChargeCapacity") or (wmi_bat.get("FullChargedCapacity") if idx == 0 else None)
            raw_design = b.get("DesignCapacity") or (wmi_bat.get("DesignedCapacity") if idx == 0 else None)
            full = int(raw_full) if raw_full is not None and int(raw_full) > 0 else None
            design = int(raw_design) if raw_design is not None and int(raw_design) > 0 else None
            cyc = wmi_bat.get("CycleCount") if idx == 0 else None
            cyc_val = int(cyc) if cyc is not None and int(cyc) > 0 else None
            health = P.battery_health(full, design)
            out.append({
                "name": (b.get("DeviceID") or f"BAT{idx}")[:32],
                "manufacturer": None,
                "charge_percent": int(b["EstimatedChargeRemaining"]) if b.get("EstimatedChargeRemaining") is not None else None,
                "status": _BATTERY_STATUS.get(int(b.get("BatteryStatus") or 0), "Unknown"),
                "technology": _BATTERY_CHEM.get(int(b.get("Chemistry") or 0), "Unknown"),
                "cycle_count": cyc_val,
                "design_capacity_mwh": design,
                "full_charge_capacity_mwh": full,
                "health_percent_of_design_capacity": health,
                "wear_level_percent": P.battery_wear(health),
            })
        return {"battery_present": True, "batteries": out}
    # Fallback to kernel32 GetSystemPowerStatus
    try:
        sps = _SYSTEM_POWER_STATUS()
        if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(sps)):
            if sps.BatteryFlag == 128 or sps.BatteryFlag == 255:
                return {"battery_present": False, "note": "No battery found (desktop or battery not exposed)."}
            pct = int(sps.BatteryLifePercent) if sps.BatteryLifePercent <= 100 else None
            status = "AC / Charging" if sps.ACLineStatus == 1 else "Discharging"
            return {
                "battery_present": True,
                "batteries": [{
                    "name": "BAT0",
                    "manufacturer": None,
                    "charge_percent": pct,
                    "status": status,
                    "technology": None,
                    "cycle_count": None,
                    "design_capacity_mwh": None,
                    "full_charge_capacity_mwh": None,
                    "health_percent_of_design_capacity": None,
                    "wear_level_percent": None,
                }],
            }
    except Exception:
        pass
    return {"battery_present": False, "note": "No battery found (desktop or battery not exposed)."}
