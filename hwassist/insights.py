"""Read-only hardware alerts and recommendation engine.

Analyzes actual tool outputs (CPU, RAM, storage, battery, GPU) against
configurable thresholds. Never invents unavailable metrics and never
modifies system settings.
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional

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
