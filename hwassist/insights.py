"""Read-only hardware alerts and recommendation engine.

Analyzes actual tool outputs (CPU, RAM, storage, battery, GPU) against
configurable thresholds. Never invents unavailable metrics and never
modifies system settings.
"""
from __future__ import annotations

import os
import re
from collections import deque
from threading import Lock
from typing import Any, Deque, Dict, List, Optional

DEFAULT_THRESHOLDS: Dict[str, float] = {
    "cpu_usage_warn": float(os.environ.get("HWA_CPU_WARN", "80")),
    "cpu_usage_crit": float(os.environ.get("HWA_CPU_CRIT", "95")),
    "cpu_temp_warn": float(os.environ.get("HWA_CPU_TEMP_WARN", "80")),
    "cpu_temp_crit": float(os.environ.get("HWA_CPU_TEMP_CRIT", "92")),
    "ram_usage_warn": float(os.environ.get("HWA_RAM_WARN", "80")),
    "ram_usage_crit": float(os.environ.get("HWA_RAM_CRIT", "92")),
    "ram_avail_low_gb": float(os.environ.get("HWA_RAM_AVAIL_GB", "2.0")),
    "disk_usage_warn": float(os.environ.get("HWA_DISK_WARN", "85")),
    "disk_usage_crit": float(os.environ.get("HWA_DISK_CRIT", "95")),
    "disk_free_crit_gb": float(os.environ.get("HWA_DISK_FREE_CRIT_GB", "10.0")),
    "battery_low_warn": float(os.environ.get("HWA_BATT_LOW_WARN", "25")),
    "battery_low_crit": float(os.environ.get("HWA_BATT_LOW_CRIT", "15")),
    "battery_health_warn": float(os.environ.get("HWA_BATT_HEALTH_WARN", "80")),
    "battery_health_crit": float(os.environ.get("HWA_BATT_HEALTH_CRIT", "60")),
    "battery_cycles_info": float(os.environ.get("HWA_BATT_CYCLES_INFO", "800")),
    "gpu_usage_warn": float(os.environ.get("HWA_GPU_WARN", "85")),
    "gpu_usage_crit": float(os.environ.get("HWA_GPU_CRIT", "95")),
    "gpu_temp_warn": float(os.environ.get("HWA_GPU_TEMP_WARN", "80")),
    "gpu_temp_crit": float(os.environ.get("HWA_GPU_TEMP_CRIT", "90")),
}

_SEV_ORDER = {"critical": 0, "warning": 1, "info": 2}


def _gib(b: Optional[int]) -> Optional[float]:
    if b is None or b <= 0:
        return None
    return b / (1024**3)


def _mib_num(s: Optional[str]) -> Optional[float]:
    if not s:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*MiB", s, re.I)
    return float(m.group(1)) if m else None


def analyze_hardware(tools: Dict[str, dict], thresholds: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    """Return {status, summary, alerts} from actual tool outputs."""
    cfg = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    alerts: List[Dict[str, str]] = []
    seen = set()

    def add(aid: str, cat: str, sev: str, title: str, metric: str, reason: str, rec: str) -> None:
        key = (cat, aid)
        if key in seen:
            return
        seen.add(key)
        alerts.append({
            "id": aid,
            "category": cat,
            "severity": sev,
            "title": title,
            "metric": metric,
            "reason": reason,
            "recommendation": rec,
        })

    # 1. CPU
    cpu_r = tools.get("get_cpu_info") or {}
    if cpu_r.get("ok") and isinstance(cpu_r.get("data"), dict):
        d = cpu_r["data"]
        u = d.get("usage_percent")
        if u is not None:
            if u >= cfg["cpu_usage_crit"]:
                add("cpu_usage", "cpu", "critical", "Very high CPU usage", f"{u}%",
                    f"CPU load is {u}% (>= {cfg['cpu_usage_crit']:.0f}% threshold).",
                    "Close heavy background processes or check which app is saturating the CPU.")
            elif u >= cfg["cpu_usage_warn"]:
                add("cpu_usage", "cpu", "warning", "Elevated CPU usage", f"{u}%",
                    f"CPU load is {u}% (>= {cfg['cpu_usage_warn']:.0f}% threshold).",
                    "Monitor running tasks if fans or responsiveness are affected.")
        t = d.get("temperature_c")
        if t is not None:
            if t >= cfg["cpu_temp_crit"]:
                add("cpu_temp", "cpu", "critical", "High CPU temperature", f"{t} °C",
                    f"CPU temperature reached {t} °C (>= {cfg['cpu_temp_crit']:.0f} °C).",
                    "Ensure vents are unobstructed, reduce sustained load, and check cooling.")
            elif t >= cfg["cpu_temp_warn"]:
                add("cpu_temp", "cpu", "warning", "Warm CPU temperature", f"{t} °C",
                    f"CPU temperature is {t} °C (>= {cfg['cpu_temp_warn']:.0f} °C).",
                    "Keep airflow clear during heavy workloads.")

    # 2. RAM
    mem_r = tools.get("get_memory_info") or {}
    if mem_r.get("ok") and isinstance(mem_r.get("data"), dict):
        d = mem_r["data"]
        u = d.get("usage") or {}
        up = d.get("upgrade") or {}
        pct = u.get("used_percent")
        avail_gb = None
        if u.get("total_bytes") and pct is not None:
            avail_gb = round(_gib(u["total_bytes"]) * (100 - pct) / 100, 1)
        upgrade_tip = ""
        if up.get("can_add_ram_without_replacing") and up.get("free_slots"):
            upgrade_tip = f" You also have {up['free_slots']} free RAM slot (up to {up.get('board_max_human')})."
        if pct is not None:
            if pct >= cfg["ram_usage_crit"]:
                add("ram_pressure", "memory", "critical", "Critical memory pressure",
                    f"{pct}% used ({u.get('available_human', '?')} free)",
                    f"RAM usage is {pct}% with only {u.get('available_human', 'limited')} available.",
                    "Close unused browser tabs or memory-heavy applications to avoid swapping." + upgrade_tip)
            elif pct >= cfg["ram_usage_warn"] or (avail_gb is not None and avail_gb < cfg["ram_avail_low_gb"]):
                add("ram_pressure", "memory", "warning", "High memory usage",
                    f"{pct}% used ({u.get('available_human', '?')} free)",
                    f"RAM usage is {pct}% with {u.get('available_human', '?')} available.",
                    "Consider closing unused apps under heavy multitasking." + upgrade_tip)

    # 3. Storage
    st_r = tools.get("get_storage_info") or {}
    if st_r.get("ok") and isinstance(st_r.get("data"), dict):
        for disk in st_r["data"].get("disks", []):
            hs = (disk.get("health_status") or "").strip()
            if hs and hs.lower() != "healthy":
                sev = "critical" if "unhealthy" in hs.lower() else "warning"
                add(f"disk_health_{disk.get('name')}", "storage", sev,
                    f"Disk health {hs}: {disk.get('name')}", hs,
                    f"Disk {disk.get('name')} ({disk.get('model') or 'unknown'}) reported status '{hs}'.",
                    "Back up important data and inspect the drive's SMART diagnostics.")
            dt = disk.get("temperature_c")
            if dt is not None and dt >= 60:
                add(f"disk_temp_{disk.get('name')}", "storage", "warning",
                    f"Warm drive: {disk.get('name')}", f"{dt} °C",
                    f"Drive {disk.get('name')} temperature is {dt} °C.",
                    "Check laptop ventilation around the SSD/HDD bay.")
            for p in disk.get("partitions", []):
                pct = p.get("used_percent")
                free_gb = _gib(p.get("free_bytes"))
                pname = p.get("name") or p.get("mountpoint") or "partition"
                if pct is None and free_gb is None:
                    continue
                is_crit = (pct is not None and pct >= cfg["disk_usage_crit"]) or (
                    free_gb is not None and free_gb < cfg["disk_free_crit_gb"] and (pct or 0) >= cfg["disk_usage_warn"]
                )
                is_warn = not is_crit and (pct is not None and pct >= cfg["disk_usage_warn"])
                if is_crit:
                    add(f"part_space_{pname}", "storage", "critical",
                        f"Critically low space on {pname}",
                        f"{p.get('free_human', '?')} free ({pct}% used)",
                        f"Partition {pname} has only {p.get('free_human', '?')} free out of {p.get('size_human', '?')}.",
                        f"Free up space on {pname} (clear temporary files, installers, or move large media) to prevent OS slowdowns.")
                elif is_warn:
                    add(f"part_space_{pname}", "storage", "warning",
                        f"Low space on {pname}",
                        f"{p.get('free_human', '?')} free ({pct}% used)",
                        f"Partition {pname} is {pct}% full ({p.get('free_human', '?')} remaining).",
                        f"Review large files on {pname} before it fills up.")

    # 4. Battery
    bat_r = tools.get("get_battery_info") or {}
    if bat_r.get("ok") and isinstance(bat_r.get("data"), dict) and bat_r["data"].get("battery_present"):
        for b in bat_r["data"].get("batteries", []):
            bname = b.get("name") or "BAT"
            pct = b.get("charge_percent")
            status = (b.get("status") or "").lower()
            if pct is not None and "discharg" in status:
                if pct <= cfg["battery_low_crit"]:
                    add(f"batt_low_{bname}", "battery", "critical", "Critically low battery", f"{pct}% ({b.get('status')})",
                        f"Battery charge is {pct}% and discharging.",
                        "Plug in the charger soon to avoid unexpected shutdown.")
                elif pct <= cfg["battery_low_warn"]:
                    add(f"batt_low_{bname}", "battery", "warning", "Low battery", f"{pct}% ({b.get('status')})",
                        f"Battery charge is {pct}% and discharging.",
                        "Connect power or enable power-saving mode.")
            h = b.get("health_percent_of_design_capacity")
            if h is not None:
                if h < cfg["battery_health_crit"]:
                    add(f"batt_health_{bname}", "battery", "critical", "Degraded battery health", f"{h}% of design",
                        f"Battery full charge capacity has dropped to {h}% of design capacity.",
                        "Consider battery replacement if runtime is too short.")
                elif h < cfg["battery_health_warn"]:
                    add(f"batt_health_{bname}", "battery", "warning", "Moderate battery wear", f"{h}% of design",
                        f"Battery holds {h}% of original design capacity.",
                        "Normal wear over time; avoid keeping the battery at 0% or high heat.")
            cyc = b.get("cycle_count")
            if cyc is not None and cyc >= cfg["battery_cycles_info"] and h is None:
                add(f"batt_cycles_{bname}", "battery", "info", "High battery cycle count", f"{cyc} cycles",
                    f"Battery has logged {cyc} charge cycles (design capacity not exposed to compute wear %).",
                    "Monitor runtime on battery; high cycle counts often correlate with reduced capacity.")

    # 5. GPU
    gpu_r = tools.get("get_gpu_info") or {}
    if gpu_r.get("ok") and isinstance(gpu_r.get("data"), dict):
        nv = gpu_r["data"].get("nvidia")
        if isinstance(nv, list):
            for idx, n in enumerate(nv):
                gname = n.get("name") or f"NVIDIA {idx}"
                gu = n.get("usage_percent")
                if gu is not None:
                    if gu >= cfg["gpu_usage_crit"]:
                        add(f"gpu_use_{idx}", "gpu", "critical", f"Very high GPU usage ({gname})", f"{gu}%",
                            f"GPU utilization is {gu}%.",
                            "Close GPU-intensive workloads if not actively rendering or training.")
                    elif gu >= cfg["gpu_usage_warn"]:
                        add(f"gpu_use_{idx}", "gpu", "warning", f"High GPU usage ({gname})", f"{gu}%",
                            f"GPU utilization is {gu}%.",
                            "Monitor GPU load and thermals.")
                gt = n.get("temperature_c")
                if gt is not None:
                    if gt >= cfg["gpu_temp_crit"]:
                        add(f"gpu_temp_{idx}", "gpu", "critical", f"High GPU temperature ({gname})", f"{gt} °C",
                            f"GPU temperature reached {gt} °C.",
                            "Improve cooling and reduce GPU load.")
                    elif gt >= cfg["gpu_temp_warn"]:
                        add(f"gpu_temp_{idx}", "gpu", "warning", f"Warm GPU temperature ({gname})", f"{gt} °C",
                            f"GPU temperature is {gt} °C.",
                            "Ensure fan airflow is clear.")
                v_tot, v_free = _mib_num(n.get("vram")), _mib_num(n.get("vram_free"))
                if v_tot and v_free is not None and v_tot > 0 and (v_free / v_tot) < 0.15:
                    add(f"gpu_vram_{idx}", "gpu", "warning", f"Low free GPU memory ({gname})",
                        f"{n.get('vram_free')} free of {n.get('vram')}",
                        f"Less than 15% of dedicated VRAM remains free ({n.get('vram_free')} / {n.get('vram')}).",
                        "Reduce GPU memory allocation or close other graphics apps.")

    alerts.sort(key=lambda a: _SEV_ORDER.get(a["severity"], 9))
    if not alerts:
        return {"status": "healthy", "summary": "All monitored hardware metrics look healthy.", "alerts": []}
    top = alerts[0]["severity"]
    return {
        "status": top,
        "summary": f"{len(alerts)} insight{'s' if len(alerts) != 1 else ''} detected from current readings.",
        "alerts": alerts,
    }


HEALTH_WEIGHTS: Dict[str, float] = {
    "cpu": 0.20,
    "ram": 0.25,
    "storage": 0.25,
    "gpu": 0.15,
    "battery": 0.15,
}


def _health_category(score: Optional[int]) -> str:
    if score is None:
        return "Insufficient Data"
    if score >= 90:
        return "Excellent"
    if score >= 75:
        return "Good"
    if score >= 55:
        return "Fair"
    return "Needs Attention"


def compute_health_score(tools: Dict[str, dict], thresholds: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    """Compute a deterministic, explainable 0-100 Hardware Health Score from actual tool outputs.

    Missing or unsupported metrics are excluded from the weighted denominator so they
    never unfairly penalize or inflate the score.
    """
    cfg = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    components: Dict[str, Dict[str, Any]] = {}
    positive: List[str] = []
    negative: List[str] = []
    limitations: List[str] = []

    # 1. CPU (usage + temperature if available)
    cpu_r = tools.get("get_cpu_info") or {}
    cpu_pos, cpu_neg, cpu_lim, cpu_metrics = [], [], [], {}
    cpu_score: Optional[float] = None
    if cpu_r.get("ok") and isinstance(cpu_r.get("data"), dict):
        d = cpu_r["data"]
        sub_scores: List[float] = []
        u = d.get("usage_percent")
        if u is not None:
            cpu_metrics["usage_percent"] = u
            if u >= cfg["cpu_usage_crit"]:
                sub_scores.append(max(20.0, 100.0 - u))
                cpu_neg.append(f"Very high CPU load ({u}%)")
            elif u >= cfg["cpu_usage_warn"]:
                sub_scores.append(65.0 - (u - cfg["cpu_usage_warn"]) * 1.5)
                cpu_neg.append(f"Elevated CPU load ({u}%)")
            elif u >= 50:
                sub_scores.append(92.0 - (u - 50) * 0.4)
                cpu_pos.append(f"Moderate CPU load ({u}%)")
            else:
                sub_scores.append(100.0)
                cpu_pos.append(f"Low CPU load ({u}%)")
        else:
            cpu_lim.append("CPU usage % unavailable")
        t = d.get("temperature_c")
        if t is not None:
            cpu_metrics["temperature_c"] = t
            if t >= cfg["cpu_temp_crit"]:
                sub_scores.append(25.0)
                cpu_neg.append(f"High CPU temperature ({t} °C)")
            elif t >= cfg["cpu_temp_warn"]:
                sub_scores.append(65.0)
                cpu_neg.append(f"Warm CPU temperature ({t} °C)")
            else:
                sub_scores.append(100.0)
                cpu_pos.append(f"Normal CPU temperature ({t} °C)")
        else:
            cpu_lim.append("CPU temperature sensor not exposed")
        if sub_scores:
            cpu_score = round(sum(sub_scores) / len(sub_scores))
    else:
        cpu_lim.append("CPU metrics unavailable")
    components["cpu"] = {
        "label": "CPU", "weight": HEALTH_WEIGHTS["cpu"], "measured": cpu_score is not None,
        "score": cpu_score, "metrics": cpu_metrics,
        "positive_factors": cpu_pos, "negative_factors": cpu_neg, "limitations": cpu_lim,
    }

    # 2. RAM (used % + available GB)
    mem_r = tools.get("get_memory_info") or {}
    ram_pos, ram_neg, ram_lim, ram_metrics = [], [], [], {}
    ram_score: Optional[float] = None
    if mem_r.get("ok") and isinstance(mem_r.get("data"), dict):
        u = (mem_r["data"].get("usage") or {})
        pct = u.get("used_percent")
        avail_gb = round(_gib(u["total_bytes"]) * (100 - pct) / 100, 1) if (u.get("total_bytes") and pct is not None) else None
        if pct is not None:
            ram_metrics["used_percent"] = pct
            if u.get("available_human"):
                ram_metrics["available"] = u["available_human"]
            if pct >= cfg["ram_usage_crit"]:
                ram_score = max(15.0, 100.0 - pct) * 2.5
                ram_score = round(min(45.0, max(15.0, 45.0 - (pct - cfg["ram_usage_crit"]) * 3.0)))
                ram_neg.append(f"Critical memory pressure ({pct}% used, {u.get('available_human', '?')} free)")
            elif pct >= cfg["ram_usage_warn"] or (avail_gb is not None and avail_gb < cfg["ram_avail_low_gb"]):
                ram_score = round(max(50.0, 78.0 - max(0.0, pct - cfg["ram_usage_warn"]) * 1.5))
                ram_neg.append(f"High RAM usage ({pct}% used, {u.get('available_human', '?')} free)")
            elif pct >= 60:
                ram_score = round(92.0 - (pct - 60) * 0.5)
                ram_pos.append(f"Healthy RAM headroom ({pct}% used, {u.get('available_human', '?')} free)")
            else:
                ram_score = 100
                ram_pos.append(f"Plenty of free RAM ({pct}% used, {u.get('available_human', '?')} free)")
        else:
            ram_lim.append("RAM usage metrics unavailable")
    else:
        ram_lim.append("Memory metrics unavailable")
    components["ram"] = {
        "label": "Memory", "weight": HEALTH_WEIGHTS["ram"], "measured": ram_score is not None,
        "score": ram_score, "metrics": ram_metrics,
        "positive_factors": ram_pos, "negative_factors": ram_neg, "limitations": ram_lim,
    }

    # 3. Storage (partition free space + disk SMART health + temperature)
    st_r = tools.get("get_storage_info") or {}
    st_pos, st_neg, st_lim, st_metrics = [], [], [], {}
    st_score: Optional[float] = None
    if st_r.get("ok") and isinstance(st_r.get("data"), dict):
        disks = st_r["data"].get("disks", [])
        part_scores: List[float] = []
        disk_scores: List[float] = []
        smart_seen = False
        for disk in disks:
            hs = (disk.get("health_status") or "").strip()
            if hs:
                smart_seen = True
                if hs.lower() == "healthy":
                    disk_scores.append(100.0)
                    st_pos.append(f"Disk {disk.get('name')} SMART status healthy")
                elif "unhealthy" in hs.lower():
                    disk_scores.append(20.0)
                    st_neg.append(f"Disk {disk.get('name')} SMART status: {hs}")
                else:
                    disk_scores.append(60.0)
                    st_neg.append(f"Disk {disk.get('name')} SMART status: {hs}")
            dt = disk.get("temperature_c")
            if dt is not None and dt >= 60:
                disk_scores.append(65.0)
                st_neg.append(f"Warm drive {disk.get('name')} ({dt} °C)")
            for p in disk.get("partitions", []):
                pct = p.get("used_percent")
                free_gb = _gib(p.get("free_bytes"))
                pname = p.get("name") or p.get("mountpoint") or "partition"
                if pct is None and free_gb is None:
                    continue
                is_crit = (pct is not None and pct >= cfg["disk_usage_crit"]) or (
                    free_gb is not None and free_gb < cfg["disk_free_crit_gb"] and (pct or 0) >= cfg["disk_usage_warn"]
                )
                is_warn = not is_crit and (pct is not None and pct >= cfg["disk_usage_warn"])
                if is_crit:
                    part_scores.append(25.0)
                    st_neg.append(f"Critically low space on {pname} ({p.get('free_human', '?')} free, {pct}% used)")
                elif is_warn:
                    part_scores.append(65.0)
                    st_neg.append(f"Low space on {pname} ({p.get('free_human', '?')} free, {pct}% used)")
                else:
                    part_scores.append(100.0)
                    st_pos.append(f"Sufficient free space on {pname} ({p.get('free_human', '?')} free)")
                st_metrics[pname] = f"{p.get('free_human', '?')} free ({pct}% used)"
        all_st = part_scores + disk_scores
        if all_st:
            # Worst partition/disk drives storage risk more than average
            st_score = round(0.6 * min(all_st) + 0.4 * (sum(all_st) / len(all_st)))
        if not smart_seen:
            st_lim.append("Disk SMART health not exposed")
    else:
        st_lim.append("Storage metrics unavailable")
    components["storage"] = {
        "label": "Storage", "weight": HEALTH_WEIGHTS["storage"], "measured": st_score is not None,
        "score": st_score, "metrics": st_metrics,
        "positive_factors": st_pos, "negative_factors": st_neg, "limitations": st_lim,
    }

    # 4. GPU (usage + temperature if exposed)
    gpu_r = tools.get("get_gpu_info") or {}
    gpu_pos, gpu_neg, gpu_lim, gpu_metrics = [], [], [], {}
    gpu_score: Optional[float] = None
    if gpu_r.get("ok") and isinstance(gpu_r.get("data"), dict):
        nv = gpu_r["data"].get("nvidia")
        sub_gpu: List[float] = []
        if isinstance(nv, list):
            for idx, n in enumerate(nv):
                gname = n.get("name") or f"NVIDIA {idx}"
                gu = n.get("usage_percent")
                if gu is not None:
                    gpu_metrics[f"{gname}_usage_percent"] = gu
                    if gu >= cfg["gpu_usage_crit"]:
                        sub_gpu.append(40.0)
                        gpu_neg.append(f"Very high GPU usage ({gname}: {gu}%)")
                    elif gu >= cfg["gpu_usage_warn"]:
                        sub_gpu.append(70.0)
                        gpu_neg.append(f"High GPU usage ({gname}: {gu}%)")
                    else:
                        sub_gpu.append(100.0)
                        gpu_pos.append(f"Normal GPU usage ({gname}: {gu}%)")
                gt = n.get("temperature_c")
                if gt is not None:
                    gpu_metrics[f"{gname}_temperature_c"] = gt
                    if gt >= cfg["gpu_temp_crit"]:
                        sub_gpu.append(30.0)
                        gpu_neg.append(f"High GPU temperature ({gname}: {gt} °C)")
                    elif gt >= cfg["gpu_temp_warn"]:
                        sub_gpu.append(65.0)
                        gpu_neg.append(f"Warm GPU temperature ({gname}: {gt} °C)")
                    else:
                        sub_gpu.append(100.0)
                        gpu_pos.append(f"Normal GPU temperature ({gname}: {gt} °C)")
        if sub_gpu:
            gpu_score = round(sum(sub_gpu) / len(sub_gpu))
        else:
            gpu_lim.append("GPU usage and temperature sensors not exposed by this adapter")
    else:
        gpu_lim.append("GPU metrics unavailable")
    components["gpu"] = {
        "label": "Graphics", "weight": HEALTH_WEIGHTS["gpu"], "measured": gpu_score is not None,
        "score": gpu_score, "metrics": gpu_metrics,
        "positive_factors": gpu_pos, "negative_factors": gpu_neg, "limitations": gpu_lim,
    }

    # 5. Battery (design-capacity health % if exposed)
    bat_r = tools.get("get_battery_info") or {}
    bat_pos, bat_neg, bat_lim, bat_metrics = [], [], [], {}
    bat_score: Optional[float] = None
    if bat_r.get("ok") and isinstance(bat_r.get("data"), dict) and bat_r["data"].get("battery_present"):
        b_scores: List[float] = []
        for b in bat_r["data"].get("batteries", []):
            bname = b.get("name") or "BAT"
            h = b.get("health_percent_of_design_capacity")
            cyc = b.get("cycle_count")
            if h is not None:
                bat_metrics[f"{bname}_health_percent"] = h
                if h < cfg["battery_health_crit"]:
                    b_scores.append(max(20.0, float(h)))
                    bat_neg.append(f"Degraded battery health ({h}% of design capacity)")
                elif h < cfg["battery_health_warn"]:
                    b_scores.append(float(h))
                    bat_neg.append(f"Moderate battery wear ({h}% of design capacity)")
                else:
                    b_scores.append(min(100.0, float(h)))
                    bat_pos.append(f"Good battery health ({h}% of design capacity)")
            elif cyc is not None:
                bat_metrics[f"{bname}_cycle_count"] = cyc
                if cyc >= cfg["battery_cycles_info"]:
                    bat_lim.append(f"Battery design capacity not exposed ({cyc} cycles logged)")
                else:
                    bat_lim.append("Battery design capacity not exposed by firmware")
            else:
                bat_lim.append("Battery health capacity not exposed")
        if b_scores:
            bat_score = round(sum(b_scores) / len(b_scores))
    else:
        bat_lim.append("No battery present or battery metrics unavailable")
    components["battery"] = {
        "label": "Battery", "weight": HEALTH_WEIGHTS["battery"], "measured": bat_score is not None,
        "score": bat_score, "metrics": bat_metrics,
        "positive_factors": bat_pos, "negative_factors": bat_neg, "limitations": bat_lim,
    }

    active = [c for c in components.values() if c["measured"] and c["score"] is not None]
    active_weight = sum(c["weight"] for c in active)
    for c in components.values():
        positive.extend(c["positive_factors"])
        negative.extend(c["negative_factors"])
        limitations.extend(c["limitations"])

    sufficient = active_weight >= 0.30
    overall: Optional[int] = round(sum(c["score"] * c["weight"] for c in active) / active_weight) if sufficient else None
    category = _health_category(overall)
    if not sufficient:
        summary = "Insufficient hardware metrics available to compute a reliable health score."
    elif negative:
        summary = f"Hardware Health Score is {overall}/100 ({category}), mainly affected by: {negative[0]}."
    else:
        summary = f"Hardware Health Score is {overall}/100 ({category}); all measured components look healthy."

    return {
        "score": overall,
        "category": category,
        "sufficient_data": sufficient,
        "measured_weight": round(active_weight, 2),
        "weights": dict(HEALTH_WEIGHTS),
        "summary": summary,
        "positive_factors": positive[:5],
        "negative_factors": negative[:5],
        "limitations": limitations,
        "components": components,
    }


def format_health_score_text(hs: Dict[str, Any]) -> str:
    """Render a concise, evidence-backed explanation of the Hardware Health Score."""
    if not hs.get("sufficient_data") or hs.get("score") is None:
        lims = "; ".join(hs.get("limitations") or ["hardware metrics unavailable"])
        return f"Hardware Health Score: Insufficient Data ({lims})."
    lines = [f"Hardware Health Score: {hs['score']}/100 ({hs['category']})."]
    if hs.get("negative_factors"):
        lines.append("Needs attention: " + "; ".join(hs["negative_factors"]) + ".")
    if hs.get("positive_factors"):
        lines.append("Healthy factors: " + "; ".join(hs["positive_factors"]) + ".")
    if hs.get("limitations"):
        lines.append("Unmeasured (not penalized): " + "; ".join(hs["limitations"]) + ".")
    return " ".join(lines)


_RCA_SEV_RANK = {"High": 0, "Medium": 1, "Low": 2}


def analyze_root_causes(tools: Dict[str, dict], thresholds: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    """Identify hardware bottlenecks, correlate metrics, and explain likely root causes."""
    cfg = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    causes: List[Dict[str, Any]] = []
    limitations: List[str] = []
    measured_categories = 0

    # Extract CPU
    cpu_r = tools.get("get_cpu_info") or {}
    cpu_u = cpu_t = cpu_cur = cpu_max = None
    if cpu_r.get("ok") and isinstance(cpu_r.get("data"), dict):
        cd = cpu_r["data"]
        cpu_u = cd.get("usage_percent")
        cpu_t = cd.get("temperature_c")
        cpu_cur = cd.get("current_mhz")
        cpu_max = cd.get("max_mhz")
        if cpu_u is not None or cpu_t is not None:
            measured_categories += 1
        if cpu_t is None:
            limitations.append("CPU temperature sensor not exposed")
    else:
        limitations.append("CPU metrics unavailable")

    # Extract RAM
    mem_r = tools.get("get_memory_info") or {}
    ram_pct = ram_avail_gb = None
    ram_avail_h = None
    ram_up: Dict[str, Any] = {}
    if mem_r.get("ok") and isinstance(mem_r.get("data"), dict):
        mu = mem_r["data"].get("usage") or {}
        ram_up = mem_r["data"].get("upgrade") or {}
        ram_pct = mu.get("used_percent")
        ram_avail_h = mu.get("available_human")
        if mu.get("total_bytes") and ram_pct is not None:
            ram_avail_gb = round(_gib(mu["total_bytes"]) * (100 - ram_pct) / 100, 1)
            measured_categories += 1
    else:
        limitations.append("Memory metrics unavailable")

    # Extract Storage
    st_r = tools.get("get_storage_info") or {}
    low_parts: List[Dict[str, Any]] = []
    bad_disks: List[Dict[str, Any]] = []
    if st_r.get("ok") and isinstance(st_r.get("data"), dict):
        saw_part = False
        for disk in st_r["data"].get("disks", []):
            hs = (disk.get("health_status") or "").strip()
            if hs and hs.lower() != "healthy":
                bad_disks.append({"name": disk.get("name"), "status": hs, "model": disk.get("model")})
            for p in disk.get("partitions", []):
                pct = p.get("used_percent")
                fgb = _gib(p.get("free_bytes"))
                if pct is None and fgb is None:
                    continue
                saw_part = True
                is_crit = (pct is not None and pct >= cfg["disk_usage_crit"]) or (
                    fgb is not None and fgb < cfg["disk_free_crit_gb"] and (pct or 0) >= cfg["disk_usage_warn"]
                )
                is_warn = not is_crit and (pct is not None and pct >= cfg["disk_usage_warn"])
                if is_crit or is_warn:
                    low_parts.append({
                        "name": p.get("name") or p.get("mountpoint") or "partition",
                        "pct": pct, "free_human": p.get("free_human", "?"), "size_human": p.get("size_human", "?"),
                        "crit": is_crit,
                    })
        if saw_part or bad_disks:
            measured_categories += 1
    else:
        limitations.append("Storage metrics unavailable")

    # Extract GPU
    gpu_r = tools.get("get_gpu_info") or {}
    gpu_hot: Optional[Dict[str, Any]] = None
    gpu_busy: Optional[Dict[str, Any]] = None
    gpu_vram_low: Optional[Dict[str, Any]] = None
    if gpu_r.get("ok") and isinstance(gpu_r.get("data"), dict):
        nv = gpu_r["data"].get("nvidia")
        if isinstance(nv, list) and nv:
            measured_categories += 1
            for idx, n in enumerate(nv):
                gname = n.get("name") or f"NVIDIA {idx}"
                gu, gt = n.get("usage_percent"), n.get("temperature_c")
                if gt is not None and gt >= cfg["gpu_temp_warn"]:
                    gpu_hot = {"name": gname, "temp": gt, "crit": gt >= cfg["gpu_temp_crit"]}
                if gu is not None and gu >= cfg["gpu_usage_warn"]:
                    gpu_busy = {"name": gname, "usage": gu, "crit": gu >= cfg["gpu_usage_crit"]}
                vt, vf = _mib_num(n.get("vram")), _mib_num(n.get("vram_free"))
                if vt and vf is not None and vt > 0 and (vf / vt) < 0.15:
                    gpu_vram_low = {"name": gname, "free": n.get("vram_free"), "total": n.get("vram")}
        else:
            limitations.append("GPU runtime usage/temperature not exposed by this adapter")

    # Extract Battery
    bat_r = tools.get("get_battery_info") or {}
    bat_deg: Optional[Dict[str, Any]] = None
    if bat_r.get("ok") and isinstance(bat_r.get("data"), dict) and bat_r["data"].get("battery_present"):
        for b in bat_r["data"].get("batteries", []):
            h = b.get("health_percent_of_design_capacity")
            if h is not None:
                measured_categories += 1
                if h < cfg["battery_health_warn"]:
                    bat_deg = {"name": b.get("name") or "BAT", "health": h, "crit": h < cfg["battery_health_crit"]}

    if measured_categories < 2:
        return {
            "status": "insufficient_data",
            "summary": "Insufficient hardware metrics available to perform reliable root cause analysis.",
            "primary_issue": None,
            "causes": [],
            "correlations": [],
            "limitations": limitations,
        }

    correlations: List[str] = []

    # Correlation 1: High RAM + Low Storage -> Paging / Swap Thrashing
    ram_high = ram_pct is not None and (ram_pct >= cfg["ram_usage_warn"] or (ram_avail_gb is not None and ram_avail_gb < cfg["ram_avail_low_gb"]))
    if ram_high and low_parts:
        lp = low_parts[0]
        correlations.append(
            f"Memory pressure ({ram_pct}% RAM used) combined with low space on {lp['name']} ({lp['free_human']} free) can severely slow down virtual-memory paging."
        )
        causes.append({
            "id": "ram_storage_paging",
            "problem": "Combined memory pressure and low disk space",
            "likely_cause": "Active workloads are exhausting physical RAM while the drive has minimal free space for pagefile/swap and OS temporary files.",
            "metrics": [f"RAM: {ram_pct}% used ({ram_avail_h or '?'} free)", f"Storage {lp['name']}: {lp['free_human']} free ({lp['pct']}% used)"],
            "severity": "High",
            "confidence": "High",
            "confirmed": [f"RAM is {ram_pct}% used", f"{lp['name']} has only {lp['free_human']} free"],
            "possible": ["Windows/Linux pagefile expansion or browser tab memory spikes causing disk thrashing"],
            "recommendations": [
                f"Free space on {lp['name']} immediately (clear temp files, installers, or move large media).",
                "Close memory-heavy browser tabs or background applications.",
            ],
        })

    # Correlation 2: Thermal throttling (CPU/GPU temp + load/clock)
    if cpu_t is not None and cpu_t >= cfg["cpu_temp_warn"]:
        throttled = bool(cpu_cur and cpu_max and cpu_cur < cpu_max * 0.75 and cpu_u is not None and cpu_u >= 60)
        sev = "High" if (cpu_t >= cfg["cpu_temp_crit"] or throttled) else "Medium"
        conf = "High" if throttled or cpu_u is not None else "Medium"
        corr_note = f"Elevated CPU temperature ({cpu_t} °C) alongside {cpu_u}% CPU load" if cpu_u is not None else f"Elevated CPU temperature ({cpu_t} °C)"
        correlations.append(corr_note + (" with reduced clock speed." if throttled else "."))
        causes.append({
            "id": "cpu_thermal",
            "problem": "High CPU temperature / thermal throttling risk",
            "likely_cause": "Sustained CPU heat dissipation is approaching thermal limits, which can trigger clock throttling.",
            "metrics": [f"CPU Temp: {cpu_t} °C"] + ([f"CPU Load: {cpu_u}%"] if cpu_u is not None else []),
            "severity": sev,
            "confidence": conf,
            "confirmed": [f"CPU temperature is {cpu_t} °C"],
            "possible": ["Restricted fan vents, dried thermal paste, or sustained heavy background tasks"],
            "recommendations": ["Ensure laptop vents are unobstructed on a hard surface.", "Close sustained high-CPU background tasks."],
        })

    # Individual: Low Storage
    if low_parts:
        lp = sorted(low_parts, key=lambda x: (not x["crit"], -(x["pct"] or 0)))[0]
        causes.append({
            "id": f"storage_low_{lp['name']}",
            "problem": f"Low free storage on {lp['name']}",
            "likely_cause": f"Partition {lp['name']} is nearly full, leaving little room for OS updates, caches, and virtual memory.",
            "metrics": [f"{lp['name']}: {lp['free_human']} free of {lp['size_human']} ({lp['pct']}% used)"],
            "severity": "High" if lp["crit"] else "Medium",
            "confidence": "High",
            "confirmed": [f"{lp['name']} is {lp['pct']}% full with {lp['free_human']} remaining"],
            "possible": ["Large downloads, temporary update caches, or accumulated app data"],
            "recommendations": [f"Clear temporary files or move large files off {lp['name']} to keep at least 15–20% free."],
        })

    # Individual: Disk SMART health
    if bad_disks:
        bd = bad_disks[0]
        causes.append({
            "id": f"disk_smart_{bd['name']}",
            "problem": f"Drive health warning on {bd['name']}",
            "likely_cause": f"Drive {bd['name']} ({bd.get('model') or 'unknown'}) reported '{bd['status']}', indicating possible hardware wear or media errors.",
            "metrics": [f"Disk {bd['name']} SMART: {bd['status']}"],
            "severity": "High",
            "confidence": "High",
            "confirmed": [f"Drive reported status '{bd['status']}'"],
            "possible": ["NAND wear, bad sectors, or controller errors"],
            "recommendations": ["Back up critical files immediately and run vendor SMART diagnostics."],
        })

    # Individual: RAM Pressure
    if ram_high and not low_parts:
        sev = "High" if (ram_pct >= cfg["ram_usage_crit"]) else "Medium"
        up_tip = (
            f" You have {ram_up['free_slots']} free RAM slot (board max {ram_up.get('board_max_human')})."
            if ram_up.get("can_add_ram_without_replacing") and ram_up.get("free_slots")
            else ""
        )
        causes.append({
            "id": "ram_pressure",
            "problem": "High memory (RAM) usage",
            "likely_cause": "Running applications and OS cache are consuming most physical RAM, increasing paging overhead.",
            "metrics": [f"RAM: {ram_pct}% used ({ram_avail_h or '?'} free)"],
            "severity": sev,
            "confidence": "High",
            "confirmed": [f"RAM usage is {ram_pct}% with {ram_avail_h or '?'} available"],
            "possible": ["Multiple browser tabs, IDEs, or background services holding memory"],
            "recommendations": ["Close unused memory-intensive apps or browser tabs." + up_tip],
        })

    # Individual: CPU Saturation
    if cpu_u is not None and cpu_u >= cfg["cpu_usage_warn"]:
        sev = "High" if cpu_u >= cfg["cpu_usage_crit"] else "Medium"
        causes.append({
            "id": "cpu_saturation",
            "problem": "High CPU utilization",
            "likely_cause": "One or more active workloads are saturating CPU threads, which can cause UI stutter and fan noise.",
            "metrics": [f"CPU Usage: {cpu_u}%"] + ([f"CPU Temp: {cpu_t} °C (normal)"] if (cpu_t is not None and cpu_t < cfg["cpu_temp_warn"]) else []),
            "severity": sev,
            "confidence": "High",
            "confirmed": [f"CPU load is {cpu_u}%"],
            "possible": ["Heavy foreground tasks, indexing, or background updates (per-process list is not collected)"],
            "recommendations": ["Check Task Manager / top to identify the specific process using CPU."],
        })

    # Individual: GPU Pressure
    if gpu_hot or gpu_busy or gpu_vram_low:
        g = gpu_hot or gpu_busy or gpu_vram_low
        metrics_g = []
        if gpu_busy:
            metrics_g.append(f"GPU Usage ({gpu_busy['name']}): {gpu_busy['usage']}%")
        if gpu_hot:
            metrics_g.append(f"GPU Temp ({gpu_hot['name']}): {gpu_hot['temp']} °C")
        if gpu_vram_low:
            metrics_g.append(f"GPU VRAM ({gpu_vram_low['name']}): {gpu_vram_low['free']} free of {gpu_vram_low['total']}")
        sev = "High" if ((gpu_hot and gpu_hot["crit"]) or (gpu_busy and gpu_busy["crit"])) else "Medium"
        causes.append({
            "id": "gpu_pressure",
            "problem": "GPU resource or thermal pressure",
            "likely_cause": "Graphics workloads are saturating GPU compute, VRAM, or thermal headroom.",
            "metrics": metrics_g,
            "severity": sev,
            "confidence": "High",
            "confirmed": metrics_g,
            "possible": ["3D rendering, gaming, video encoding, or GPU-accelerated ML workloads"],
            "recommendations": ["Close background GPU-accelerated apps or lower graphics/render settings."],
        })

    # Individual: Battery Degradation
    if bat_deg:
        causes.append({
            "id": f"battery_wear_{bat_deg['name']}",
            "problem": "Battery capacity degradation",
            "likely_cause": "Battery full-charge capacity has degraded relative to factory design capacity, reducing unplugged runtime.",
            "metrics": [f"Battery {bat_deg['name']}: {bat_deg['health']}% of design capacity"],
            "severity": "High" if bat_deg["crit"] else "Medium",
            "confidence": "High",
            "confirmed": [f"Measured health is {bat_deg['health']}% of design capacity"],
            "possible": ["Normal lithium-ion aging over charge cycles or heat exposure"],
            "recommendations": ["Keep plugged in for heavy workloads; consider battery replacement if runtime is too short."],
        })

    causes.sort(key=lambda c: _RCA_SEV_RANK.get(c["severity"], 9))
    if not causes:
        return {
            "status": "healthy",
            "summary": "No hardware bottlenecks detected from current CPU, RAM, storage, GPU, or battery readings.",
            "primary_issue": None,
            "causes": [],
            "correlations": correlations,
            "limitations": limitations,
        }

    primary = causes[0]
    return {
        "status": "issues_found",
        "summary": f"Primary issue ({primary['severity']} severity, {primary['confidence']} confidence): {primary['problem']}.",
        "primary_issue": primary,
        "causes": causes,
        "correlations": correlations,
        "limitations": limitations,
    }


def format_root_cause_text(rca: Dict[str, Any]) -> str:
    """Render a deterministic, evidence-backed Root Cause Analysis summary for Offline Mode."""
    if rca.get("status") == "insufficient_data":
        lims = "; ".join(rca.get("limitations") or ["hardware metrics unavailable"])
        return f"Root Cause Analysis: Insufficient data ({lims})."
    if rca.get("status") == "healthy" or not rca.get("causes"):
        base = rca.get("summary") or "No hardware bottlenecks detected."
        if rca.get("limitations"):
            base += " Limitations: " + "; ".join(rca["limitations"]) + "."
        return base
    parts = [rca["summary"]]
    for c in rca["causes"][:3]:
        parts.append(
            f"[{c['severity']} / {c['confidence']} confidence] {c['problem']} ({', '.join(c['metrics'])}): "
            f"{c['likely_cause']} Recommendation: {' '.join(c['recommendations'])}"
        )
    if rca.get("correlations"):
        parts.append("Correlations: " + " ".join(rca["correlations"]))
    if rca.get("limitations"):
        parts.append("Unmeasured: " + "; ".join(rca["limitations"]) + ".")
    return "\n".join(parts)


def advise_upgrades(tools: Dict[str, dict]) -> Dict[str, Any]:
    """Analyze detected hardware and produce evidence-based upgrade recommendations."""
    recs: List[Dict[str, Any]] = []
    mem_r = tools.get("get_memory_info") or {}
    st_r = tools.get("get_storage_info") or {}
    gpu_r = tools.get("get_gpu_info") or {}
    bat_r = tools.get("get_battery_info") or {}
    sys_r = tools.get("get_system_info") or {}

    is_laptop = bool((bat_r.get("data") or {}).get("battery_present")) if bat_r.get("ok") else False
    machine = ((sys_r.get("data") or {}).get("machine") or {}) if sys_r.get("ok") else {}
    model_str = " ".join(x for x in (machine.get("vendor"), machine.get("model")) if x) or "Unknown machine"

    # 1. Storage Upgrade Analysis
    if st_r.get("ok") and isinstance(st_r.get("data"), dict) and st_r["data"].get("disks"):
        disks = st_r["data"]["disks"]
        primary = disks[0]
        iface = (primary.get("interface") or primary.get("type") or "").strip()
        dtype = (primary.get("type") or "disk").strip()
        size_h = primary.get("size_human") or "unknown size"
        low_space = any(
            (p.get("used_percent") or 0) >= 85
            for d in disks for p in d.get("partitions", [])
        )
        is_hdd = "hdd" in dtype.lower()
        is_nvme = "nvme" in dtype.lower() or "nvme" in iface.lower()
        is_sata = "sata" in dtype.lower() or "sata" in iface.lower()

        if is_nvme:
            suggested = "Higher-capacity M.2 NVMe PCIe SSD (e.g. 1 TB or 2 TB)"
            ev = f"Detected {dtype} ({primary.get('model') or primary.get('name')}, {size_h}, interface: {iface or 'NVMe'})."
            conf = "High"
        elif is_sata:
            suggested = "Higher-capacity 2.5\" SATA SSD (or SATA HDD replacement)"
            ev = f"Detected {dtype} ({primary.get('model') or primary.get('name')}, {size_h}, interface: {iface or 'SATA'})."
            conf = "High"
        else:
            suggested = "Verify physical storage interface before purchasing an SSD"
            ev = f"Detected {dtype} ({primary.get('model') or primary.get('name')}, {size_h}); bus interface is not clearly exposed."
            conf = "Unverified"

        prio = "High" if (low_space or is_hdd) else "Medium"
        benefit = (
            "Relieves critically low free space and prevents OS/paging slowdowns." if low_space
            else ("Dramatically faster boot, app launch, and file transfer speeds vs HDD." if is_hdd
                  else "Expands capacity for large files, games, or VMs.")
        )
        recs.append({
            "category": "storage",
            "title": "Storage SSD Upgrade",
            "priority": prio,
            "current": f"{size_h} {dtype} ({primary.get('model') or primary.get('name')})",
            "suggested_upgrade": suggested,
            "benefit": benefit,
            "evidence": ev,
            "confidence": conf,
            "missing_info": "Whether a secondary M.2 or 2.5\" bay is free inside the chassis is not exposed by OS APIs.",
        })
    else:
        recs.append({
            "category": "storage",
            "title": "Storage Upgrade",
            "priority": "Info",
            "current": "Storage details unavailable",
            "suggested_upgrade": "Inspect physical drive bay before upgrading",
            "benefit": "Additional capacity or faster SSD speeds if currently using HDD.",
            "evidence": "Storage hardware metrics were unavailable.",
            "confidence": "Unverified",
            "missing_info": "Disk interface (NVMe vs SATA) and current capacity.",
        })

    # 2. RAM Upgrade Analysis
    if mem_r.get("ok") and isinstance(mem_r.get("data"), dict):
        md = mem_r["data"]
        u = md.get("usage") or {}
        up = md.get("upgrade") or {}
        total_h = u.get("total_human") or "unknown RAM"
        used_pct = u.get("used_percent")
        slots = [s for s in (md.get("slots") or []) if not s.get("empty")]
        mem_type = next((s.get("type") for s in slots if s.get("type")), None)
        mem_speed = next((s.get("speed") for s in slots if s.get("speed")), None)
        spec_str = " ".join(str(x) for x in (mem_type, mem_speed) if x)
        high_ram = (used_pct or 0) >= 80

        if up.get("soldered"):
            recs.append({
                "category": "memory",
                "title": "Memory (RAM) Upgrade",
                "priority": "Info",
                "current": f"{total_h} ({spec_str or 'soldered'})",
                "suggested_upgrade": "Not upgradable (soldered memory detected)",
                "benefit": "N/A — memory is fixed on the motherboard.",
                "evidence": f"Slot/form-factor readings indicate soldered memory on {model_str}.",
                "confidence": "High",
                "missing_info": None,
            })
        elif up.get("can_add_ram_without_replacing") and (up.get("free_slots") or 0) > 0:
            max_h = up.get("board_max_human")
            recs.append({
                "category": "memory",
                "title": "Add RAM in Free Slot",
                "priority": "High" if high_ram else "Medium",
                "current": f"{total_h} ({up.get('used_slots')}/{up.get('total_slots')} slots used{', ' + spec_str if spec_str else ''})",
                "suggested_upgrade": f"Add a matching {spec_str + ' ' if spec_str else ''}module in the {up['free_slots']} free slot" + (f" (firmware max {max_h})" if max_h else ""),
                "benefit": "Increases multitasking headroom and reduces pagefile/swap usage.",
                "evidence": f"{up['free_slots']} empty memory slot(s) detected; populated slot uses {spec_str or 'compatible module'}.",
                "confidence": "High" if mem_type else "Medium",
                "missing_info": up.get("caveat") or (None if max_h else "Maximum supported RAM capacity not reported by firmware."),
            })
        elif up.get("total_slots") and up.get("free_slots") == 0 and up.get("board_max_bytes") and u.get("total_bytes") and up["board_max_bytes"] > u["total_bytes"]:
            max_h = up.get("board_max_human")
            recs.append({
                "category": "memory",
                "title": "Replace Existing RAM Kit",
                "priority": "High" if high_ram else "Medium",
                "current": f"{total_h} ({up['total_slots']}/{up['total_slots']} slots occupied{', ' + spec_str if spec_str else ''})",
                "suggested_upgrade": f"Replace current modules with a higher-capacity {spec_str + ' ' if spec_str else ''}kit up to {max_h}",
                "benefit": "Raises total RAM ceiling for heavy multitasking or VMs.",
                "evidence": f"All {up['total_slots']} slots are filled, but firmware reports max capacity {max_h}.",
                "confidence": "Medium",
                "missing_info": up.get("caveat") or "Verify exact motherboard QVL/BIOS max capacity.",
            })
        else:
            recs.append({
                "category": "memory",
                "title": "Memory (RAM) Upgrade",
                "priority": "Medium" if high_ram else "Info",
                "current": f"{total_h}" + (f" ({spec_str})" if spec_str else ""),
                "suggested_upgrade": "Check physical DIMM/SODIMM slots and motherboard manual",
                "benefit": "More RAM improves multitasking if slots are removable.",
                "evidence": f"Installed RAM is {total_h}, but free-slot or max-capacity firmware data is incomplete.",
                "confidence": "Unverified",
                "missing_info": "Physical free slot count, solder status, or firmware maximum RAM capacity.",
            })

    # 3. GPU Upgrade Analysis
    if gpu_r.get("ok") and isinstance(gpu_r.get("data"), dict) and gpu_r["data"].get("adapters"):
        adapters = gpu_r["data"]["adapters"]
        primary_g = adapters[0]
        gname = f"{primary_g.get('vendor', '')} {primary_g.get('model', '')}".strip() or "Unknown GPU"
        gtype = primary_g.get("type") or "unknown"
        if is_laptop or gtype == "integrated":
            recs.append({
                "category": "gpu",
                "title": "Graphics (GPU) Upgrade",
                "priority": "Info",
                "current": f"{gname} ({gtype})",
                "suggested_upgrade": "Internal GPU is not upgradable" + (" (external Thunderbolt eGPU requires port verification)" if is_laptop else ""),
                "benefit": "N/A — integrated/laptop GPUs are soldered to the system board/CPU.",
                "evidence": f"Detected {gtype} GPU ({gname}) on {model_str}.",
                "confidence": "High",
                "missing_info": "Thunderbolt/eGPU port support is not exposed by PCI/CIM queries." if is_laptop else None,
            })
        else:
            recs.append({
                "category": "gpu",
                "title": "Graphics (GPU) Upgrade",
                "priority": "Info",
                "current": f"{gname} ({gtype})",
                "suggested_upgrade": "Verify PSU wattage and PCIe physical clearance before upgrading GPU",
                "benefit": "Higher 3D/compute performance if desktop PCIe slot and PSU support it.",
                "evidence": f"Detected {gtype} GPU ({gname}).",
                "confidence": "Unverified",
                "missing_info": "Chassis form factor, PCIe power connectors, and PSU wattage are not readable via software.",
            })

    prio_rank = {"High": 0, "Medium": 1, "Info": 2}
    recs.sort(key=lambda r: prio_rank.get(r["priority"], 9))
    return {
        "machine": model_str,
        "summary": f"Top recommendation: {recs[0]['title']} — {recs[0]['suggested_upgrade']}." if recs else "No upgrade recommendations available.",
        "recommendations": recs,
    }


def format_upgrade_advice_text(adv: Dict[str, Any]) -> str:
    """Format deterministic upgrade recommendations for Offline Mode."""
    recs = adv.get("recommendations") or []
    if not recs:
        return adv.get("summary") or "Insufficient hardware data for upgrade recommendations."
    lines = [f"Upgrade Advisor for {adv.get('machine', 'this system')}:"]
    for r in recs:
        line = (
            f"- [{r['priority']} / {r['confidence']} confidence] {r['title']}: "
            f"Current: {r['current']}. Suggested: {r['suggested_upgrade']}. "
            f"Benefit: {r['benefit']} Evidence: {r['evidence']}"
        )
        if r.get("missing_info"):
            line += f" Missing/Note: {r['missing_info']}"
        lines.append(line)
    return "\n".join(lines)


_LIVE_LOCK = Lock()
_LIVE_SAMPLES: Dict[str, Deque[Dict[str, Any]]] = {}


def extract_live_metrics(tools: Dict[str, dict]) -> Dict[str, Any]:
    """Extract live monitoring metrics from tool results without inventing missing fields."""
    cpu_d = (tools.get("get_cpu_info") or {}).get("data") if (tools.get("get_cpu_info") or {}).get("ok") else {}
    mem_u = ((tools.get("get_memory_info") or {}).get("data") or {}).get("usage") if (tools.get("get_memory_info") or {}).get("ok") else {}
    st_d = (tools.get("get_storage_info") or {}).get("data") if (tools.get("get_storage_info") or {}).get("ok") else {}
    gpu_d = (tools.get("get_gpu_info") or {}).get("data") if (tools.get("get_gpu_info") or {}).get("ok") else {}
    bat_d = (tools.get("get_battery_info") or {}).get("data") if (tools.get("get_battery_info") or {}).get("ok") else {}

    worst_pct = None
    worst_label = None
    for disk in (st_d or {}).get("disks", []):
        for p in disk.get("partitions", []):
            pct = p.get("used_percent")
            if pct is not None and (worst_pct is None or pct > worst_pct):
                worst_pct = pct
                worst_label = f"{p.get('name') or p.get('mountpoint') or 'disk'} ({pct}% used, {p.get('free_human', '?')} free)"

    nv = (gpu_d or {}).get("nvidia") or []
    g0 = nv[0] if isinstance(nv, list) and nv else {}
    bats = (bat_d or {}).get("batteries") or []
    b0 = bats[0] if (bat_d or {}).get("battery_present") and bats else {}

    return {
        "cpu_usage_percent": (cpu_d or {}).get("usage_percent"),
        "cpu_temp_c": (cpu_d or {}).get("temperature_c"),
        "ram_used_percent": (mem_u or {}).get("used_percent"),
        "ram_available_human": (mem_u or {}).get("available_human"),
        "storage_worst_percent": worst_pct,
        "storage_worst_label": worst_label,
        "gpu_usage_percent": g0.get("usage_percent"),
        "gpu_memory": f"{g0.get('vram_used')} / {g0.get('vram')}" if g0.get("vram") and g0.get("vram_used") else g0.get("vram"),
        "gpu_temp_c": g0.get("temperature_c"),
        "battery_percent": b0.get("charge_percent"),
        "battery_status": b0.get("status"),
    }


def record_live_sample(source: str, metrics: Dict[str, Any]) -> None:
    with _LIVE_LOCK:
        q = _LIVE_SAMPLES.setdefault(source, deque(maxlen=12))
        q.append(metrics)


def get_ram_trend(source: str) -> Optional[str]:
    with _LIVE_LOCK:
        q = list(_LIVE_SAMPLES.get(source, ()))
    vals = [s.get("ram_used_percent") for s in q if s.get("ram_used_percent") is not None]
    if len(vals) < 2:
        return None
    diff = vals[-1] - vals[0]
    if diff >= 3:
        return f"increasing (+{diff}% over last {len(vals)} samples)"
    if diff <= -3:
        return f"decreasing ({diff}% over last {len(vals)} samples)"
    return f"stable ({vals[-1]}% across last {len(vals)} samples)"
