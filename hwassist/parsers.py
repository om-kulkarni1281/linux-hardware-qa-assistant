"""Turn raw command output into small, validated, LLM-friendly dicts.

Every parser is a pure function (text in, dict out), so it is unit-testable with
recorded outputs and never needs the hardware it parses.
"""
from __future__ import annotations

import json
import re
import shlex
from typing import Any, Dict, List, Optional

_UNITS = {"B": 1, "kB": 1024, "KB": 1024, "KiB": 1024, "MB": 1024**2, "MiB": 1024**2,
          "GB": 1024**3, "GiB": 1024**3, "TB": 1024**4, "TiB": 1024**4}
_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(B|kB|KB|KiB|MB|MiB|GB|GiB|TB|TiB)\s*$")


def parse_size(s: str) -> Optional[int]:
    m = _SIZE_RE.match(s or "")
    return int(float(m.group(1)) * _UNITS[m.group(2)]) if m else None


def human_bytes(n: Optional[int], decimal: bool = False) -> Optional[str]:
    """RAM uses binary units (16 GB = 16 GiB); disks use decimal (512 GB), as sold."""
    if n is None:
        return None
    base = 1000 if decimal else 1024
    for unit, power in (("TB", 4), ("GB", 3), ("MB", 2)):
        div = base**power
        if n >= div:
            v = n / div
            return f"{v:.0f} {unit}" if abs(v - round(v)) < 0.05 else f"{v:.1f} {unit}"
    return f"{n} B"


def _kv_lines(text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for line in text.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            out.setdefault(k.strip(), v.strip())
    return out


def _int(v: Any) -> Optional[int]:
    try:
        return int(str(v).strip().split()[0])
    except (ValueError, IndexError):
        return None


# ---------------------------------------------------------------- CPU
def parse_lscpu(text: str) -> Dict[str, Any]:
    kv = _kv_lines(text)
    sockets, cps = _int(kv.get("Socket(s)")), _int(kv.get("Core(s) per socket"))
    logical, tpc = _int(kv.get("CPU(s)")), _int(kv.get("Thread(s) per core"))
    if sockets and cps:
        physical = sockets * cps
    elif logical and tpc:  # ARM / SBC lscpu has no "Socket(s)" (it reports clusters)
        physical = max(logical // tpc, 1)
    else:
        physical = None
    mhz = lambda k: round(float(kv[k]), 0) if k in kv else None  # noqa: E731
    return {
        "model": kv.get("Model name"),
        "vendor": kv.get("Vendor ID"),
        "architecture": kv.get("Architecture"),
        "physical_cores": physical,
        "logical_cpus": logical,
        "threads_per_core": _int(kv.get("Thread(s) per core")),
        "max_mhz": mhz("CPU max MHz"),
        "min_mhz": mhz("CPU min MHz"),
        "l2_cache": kv.get("L2 cache"),
        "l3_cache": kv.get("L3 cache"),
        "virtualization": kv.get("Virtualization"),
        "hypervisor": kv.get("Hypervisor vendor"),
    }


def parse_cpuinfo(text: str) -> Dict[str, Any]:
    """Fallback when lscpu is missing."""
    kv = _kv_lines(text)
    try:
        cur_mhz: Optional[int] = round(float(kv["cpu mhz"]))
    except (KeyError, ValueError, TypeError):
        cur_mhz = None
    return {
        "model": kv.get("model name") or kv.get("Hardware") or kv.get("Processor"),
        "vendor": kv.get("vendor_id"),
        "architecture": None,
        "physical_cores": None,
        "logical_cpus": len(re.findall(r"^processor\s*:", text, re.M)) or None,
        "threads_per_core": None, "current_mhz": cur_mhz,
        "max_mhz": None, "min_mhz": None,
        "l2_cache": None, "l3_cache": None, "virtualization": None, "hypervisor": None,
    }


def parse_proc_stat(text: str) -> Dict[str, tuple]:
    """Parse /proc/stat CPU lines into {cpu_id: (idle_ticks, total_ticks)}."""
    out: Dict[str, tuple] = {}
    for line in text.splitlines():
        if not line.startswith("cpu"):
            continue
        parts = line.split()
        if len(parts) < 5:
            continue
        nums = []
        for p in parts[1:]:
            try:
                nums.append(int(p))
            except ValueError:
                break
        if len(nums) >= 4:
            idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
            out[parts[0]] = (idle, sum(nums))
    return out


def compute_cpu_usage(prev: Dict[str, tuple], curr: Dict[str, tuple]) -> Dict[str, Any]:
    """Compute overall and per-core CPU usage % from two /proc/stat snapshots."""
    overall = None
    if "cpu" in prev and "cpu" in curr:
        di = curr["cpu"][0] - prev["cpu"][0]
        dt = curr["cpu"][1] - prev["cpu"][1]
        if dt > 0:
            overall = max(0.0, min(100.0, round(100.0 * (dt - di) / dt, 1)))
    per_core: List[float] = []
    idx = 0
    while f"cpu{idx}" in curr:
        k = f"cpu{idx}"
        if k in prev:
            di = curr[k][0] - prev[k][0]
            dt = curr[k][1] - prev[k][1]
            if dt > 0:
                per_core.append(max(0.0, min(100.0, round(100.0 * (dt - di) / dt, 1))))
        idx += 1
    return {"usage_percent": overall, "per_core_usage": per_core or None}


# ---------------------------------------------------------------- memory
def parse_free(text: str) -> Dict[str, Any]:
    mem, swap = [], []
    header = next((l.split() for l in text.splitlines() if l.split()[:1] == ["total"]), [])
    if header[-1:] != ["available"]:
        # procps < 3.3.10 has no "available" column; reading "cached" as available would be badly wrong
        raise ValueError("`free` output has no 'available' column")
    for line in text.splitlines():
        cols = line.split()
        if cols[:1] == ["Mem:"] and len(cols) >= 7:
            mem = [int(c) for c in cols[1:7]]
        elif cols[:1] == ["Swap:"] and len(cols) >= 3:
            swap = [int(c) for c in cols[1:3]]
    if not mem:
        raise ValueError("unrecognised `free` output")
    total, used, free_b, _shared, cache_b, avail = mem
    return {
        "used_percent": round(100 * (total - avail) / total) if total else None,
        "total_bytes": total, "total_human": human_bytes(total),
        "used_human": human_bytes(used), "available_human": human_bytes(avail),
        "free_human": human_bytes(free_b), "cached_human": human_bytes(cache_b),
        "committed_human": None,
        "swap_total_human": human_bytes(swap[0]) if swap else None,
    }


def parse_meminfo(text: str) -> Dict[str, Any]:
    kv = _kv_lines(text)
    kb = lambda k: (_int(kv.get(k)) or 0) * 1024  # noqa: E731
    total = kb("MemTotal")
    if not total:
        raise ValueError("unrecognised /proc/meminfo")
    used = total - kb("MemAvailable")
    return {
        "used_percent": round(100 * used / total),
        "total_bytes": total, "total_human": human_bytes(total),
        "used_human": human_bytes(used), "available_human": human_bytes(kb("MemAvailable")),
        "free_human": human_bytes(kb("MemFree")) if "MemFree" in kv else None,
        "cached_human": human_bytes(kb("Cached") + kb("Buffers")) if ("Cached" in kv or "Buffers" in kv) else None,
        "committed_human": human_bytes(kb("Committed_AS")) if "Committed_AS" in kv else None,
        "swap_total_human": human_bytes(kb("SwapTotal")),
    }


def parse_dmidecode_memory(text: str) -> Dict[str, Any]:
    """Physical memory array (slots, max capacity) + installed modules (DMI types 16/17)."""
    max_cap, slots, modules, empty = 0, 0, [], 0
    saw_array = False
    for block in re.split(r"\n\s*\n", text):
        lines = [l.strip() for l in block.strip().splitlines()]
        if len(lines) < 2 or not lines[0].startswith("Handle"):
            continue
        kv = _kv_lines("\n".join(lines[2:]))
        if lines[1] == "Physical Memory Array":
            saw_array = True
            max_cap += parse_size(kv.get("Maximum Capacity", "")) or 0
            slots += _int(kv.get("Number Of Devices")) or 0
        elif lines[1] == "Memory Device":
            size = parse_size(kv.get("Size", ""))
            if not size:
                empty += 1
                continue
            speed = kv.get("Configured Memory Speed") or kv.get("Speed")
            modules.append({
                "slot": kv.get("Locator"), "size_bytes": size, "size_human": human_bytes(size),
                "type": kv.get("Type"), "speed": speed if speed and "Unknown" not in speed else None,
                "form_factor": kv.get("Form Factor"), "manufacturer": kv.get("Manufacturer"),
            })
    if not saw_array and not modules:
        raise ValueError("no memory information in dmidecode output")
    total_slots = slots or (len(modules) + empty)
    return {
        "maximum_capacity_bytes": max_cap or None,
        "total_slots": total_slots,
        "populated_slots": len(modules),
        "free_slots": max(total_slots - len(modules), 0),
        "modules": modules,
        "soldered_suspected": any(
            (m["form_factor"] or "") in ("Row Of Chips", "Chip", "Die") or (m["type"] or "").upper().startswith("LPDDR")
            for m in modules),
    }


# ---------------------------------------------------------------- storage
def _truthy(v: Any) -> Optional[bool]:
    if v is None:
        return None
    return v in (True, 1, "1", "true")


def classify_disk(name: str, tran: Optional[str], rota: Optional[bool], removable: bool) -> str:
    if name.startswith("nvme") or tran == "nvme":
        kind = "NVMe SSD"
    elif tran == "virtio" or name.startswith(("vd", "xvd")):
        kind = "virtual disk (VM)"  # the "rotational" flag is meaningless for virtual disks
    elif name.startswith("mmcblk"):
        kind = "eMMC / SD card"
    elif rota is True:
        kind = "HDD (spinning disk)"
    elif rota is False:
        kind = "SSD (SATA or other, not NVMe)"
    else:
        kind = "unknown type"
    if tran == "usb" or removable:
        kind += ", external/USB"
    return kind


MIN_DISK_BYTES = 128 * 1024**2  # smaller "disks" are pseudo-devices (config drives, firmware stubs)


def parse_lsblk(text: str) -> List[Dict[str, Any]]:
    disks = []
    for d in json.loads(text).get("blockdevices", []):
        name = d.get("name") or ""
        if d.get("type") != "disk" or name.startswith(("zram", "ram", "loop")):
            continue
        size = _int(d.get("size"))
        if size is not None and size < MIN_DISK_BYTES:
            continue
        tran, rota, rm = d.get("tran"), _truthy(d.get("rota")), bool(_truthy(d.get("rm")))
        disks.append({
            "name": name, "model": (d.get("model") or "").strip() or None,
            "size_human": human_bytes(size, decimal=True), "size_bytes": size,
            "kind": classify_disk(name, tran, rota, rm), "transport": tran,
            "partitions": [
                {"name": c.get("name"), "size_human": human_bytes(_int(c.get("size")), decimal=True),
                 "fstype": c.get("fstype"), "mountpoint": c.get("mountpoint")}
                for c in d.get("children", []) or [] if c.get("type") in ("part", "lvm", "crypt")
            ],
        })
    return disks


# ---------------------------------------------------------------- PCI / GPU / network
def parse_lspci_mm(text: str) -> List[Dict[str, str]]:
    out = []
    for line in text.splitlines():
        try:
            f = shlex.split(line)
        except ValueError:
            continue
        if len(f) >= 4:
            out.append({"slot": f[0], "class": f[1], "vendor": f[2], "device": f[3]})
    return out


def pci_gpus(devs): return [d for d in devs if d["class"].startswith(("VGA", "3D controller", "Display controller"))]
def pci_network(devs): return [d for d in devs if d["class"].startswith(("Network controller", "Ethernet controller"))]


def classify_gpu_kind(vendor: Optional[str], device: Optional[str]) -> Optional[str]:
    v, d = (vendor or "").lower(), (device or "").lower()
    combo = f"{v} {d}"
    if any(w in combo for w in ("basic render", "microsoft", "vmware", "qxl", "virtio", "hyper-v")):
        return "Virtual"
    if "nvidia" in combo or any(w in d for w in ("geforce", "rtx", "gtx", "quadro", "tesla")):
        return "Dedicated"
    if "intel" in combo:
        return "Dedicated" if "arc" in d else "Integrated"
    if "amd" in combo or "ati" in combo or "radeon" in d:
        if any(w in d for w in ("rx ", "radeon pro", "firepro", "instinct", "vega 56", "vega 64")):
            return "Dedicated"
        if any(w in d for w in ("graphics", "vega", "renoir", "cezanne", "rembrandt", "phoenix", "apu")):
            return "Integrated"
    return None


def _smi_num(val: str) -> Optional[float]:
    low = (val or "").strip().lower()
    if not low or low in ("n/a", "[n/a]", "[not supported]", "not supported"):
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", low)
    return float(m.group(0)) if m else None


def parse_nvidia_smi(text: str) -> List[Dict[str, Any]]:
    out = []
    for line in text.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 8:
            util = _smi_num(parts[4])
            temp = _smi_num(parts[5])
            clk = _smi_num(parts[6])
            out.append({
                "name": parts[0],
                "vram": parts[1],
                "vram_used": parts[2] if _smi_num(parts[2]) is not None else None,
                "vram_free": parts[3] if _smi_num(parts[3]) is not None else None,
                "usage_percent": round(util, 1) if util is not None else None,
                "temperature_c": round(temp, 1) if temp is not None else None,
                "clock_mhz": round(clk) if clk is not None else None,
                "driver_version": parts[7],
            })
        elif len(parts) >= 3:
            out.append({"name": parts[0], "vram": parts[1], "driver_version": parts[2]})
    return out


# ---------------------------------------------------------------- OS / battery
def parse_os_release(text: str) -> Dict[str, str]:
    out = {}
    for line in text.splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            out[k] = v.strip().strip('"')
    return out


def battery_health(energy_full: Optional[int], energy_design: Optional[int]) -> Optional[float]:
    if energy_full and energy_design and energy_full > 0 and energy_design > 0:
        return round(100 * energy_full / energy_design, 1)
    return None


def battery_wear(health_percent: Optional[float]) -> Optional[float]:
    if health_percent is None:
        return None
    return max(round(100.0 - health_percent, 1), 0.0)


# ---------------------------------------------------------------- sysfs fallbacks (no pciutils)
PCI_VENDORS = {0x8086: "Intel", 0x10DE: "NVIDIA", 0x1002: "AMD/ATI", 0x1022: "AMD", 0x15AD: "VMware",
               0x1AF4: "Red Hat (virtio)", 0x1234: "QEMU/Bochs", 0x1B36: "Red Hat (QXL)", 0x1414: "Microsoft (Hyper-V)",
               0x14E4: "Broadcom", 0x5143: "Qualcomm", 0x13B5: "ARM", 0x1D17: "Zhaoxin"}


def parse_drm_ids(vendor_txt: str, device_txt: str) -> Dict[str, str]:
    """/sys/class/drm/cardN/device/{vendor,device} hold hex ids like '0x8086'."""
    v, d = int(vendor_txt.strip(), 16), int(device_txt.strip(), 16)
    return {"vendor": PCI_VENDORS.get(v, f"vendor 0x{v:04x}"), "device": f"PCI device 0x{d:04x} (model name needs pciutils)"}


_VIRTUAL_IF = re.compile(r"^(lo|docker\d*|veth.*|br-.*|br\d+|virbr.*|tun\d*|tap.*|wg\d*|vmnet.*|vboxnet.*|tailscale.*|zt.*|dummy.*|bond.*)$")


def classify_iface(name: str) -> Optional[str]:
    if _VIRTUAL_IF.match(name):
        return None
    if name.startswith(("wl", "wlan")):
        return "Wi-Fi interface"
    if name.startswith(("en", "eth")):
        return "Ethernet interface"
    if name.startswith("ww"):
        return "Mobile broadband interface"
    return None
