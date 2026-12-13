"""The ONLY module that touches the operating system.

Safety model
------------
* Commands come from a fixed allow-list (``ALLOWED_COMMANDS``). Neither the LLM nor
  the user can add a binary, a flag or an argument: nothing user-controlled ever
  reaches a command line.
* ``shell=False`` + absolute binary paths from trusted directories (no PATH lookup),
  a scrubbed environment, a timeout and an output cap.
* Files may only be read if the path fully matches ``ALLOWED_FILES`` (read-only
  /proc, /sys and /etc/os-release entries); directories likewise.
* Root is never held by the assistant. The single privileged command
  (``dmidecode -t memory``) goes through ``sudo -n`` and a sudoers rule that
  permits exactly that command line (see scripts/install_sudoers.sh).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Dict, List

TRUSTED_DIRS = ("/usr/bin", "/usr/sbin", "/bin", "/sbin", "/usr/local/bin")
TIMEOUT_S = 5
MAX_BYTES = 2_000_000
SAFE_ENV = {"LC_ALL": "C", "LANG": "C", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}


class ToolUnavailable(Exception):
    """Binary missing, or command/file not on the allow-list."""


class PermissionNeeded(Exception):
    """Data exists but needs root and the scoped sudo rule isn't installed."""


class ExecutionFailed(Exception):
    """Command ran but failed or timed out."""


@dataclass(frozen=True)
class CommandSpec:
    binary: str
    args: tuple = ()
    privileged: bool = False


ALLOWED_COMMANDS: Dict[str, CommandSpec] = {
    "lscpu": CommandSpec("lscpu"),
    "lsblk": CommandSpec(
        "lsblk", ("-J", "-b", "-o", "NAME,SIZE,TYPE,MOUNTPOINT,MODEL,ROTA,TRAN,RM,FSTYPE")
    ),
    # older util-linux (<2.27 / minimal builds) may lack some columns: fallback with fewer
    "lsblk_basic": CommandSpec("lsblk", ("-J", "-b", "-o", "NAME,SIZE,TYPE,ROTA,MODEL")),
    "free": CommandSpec("free", ("-b",)),
    "lspci": CommandSpec("lspci", ("-mm",)),
    "nvidia_smi": CommandSpec(
        "nvidia-smi",
        ("--query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,clocks.current.graphics,driver_version", "--format=csv,noheader"),
    ),
    "dmidecode_memory": CommandSpec("dmidecode", ("-t", "memory"), privileged=True),
}

_SYS_DMI = r"/sys/class/dmi/id/(sys_vendor|product_name|product_version|board_name|board_vendor|bios_vendor|bios_version|bios_date)"
_SYS_BAT = r"/sys/class/power_supply/BAT[0-9A-Za-z]{0,3}/(status|capacity|technology|cycle_count|manufacturer|model_name|energy_full|energy_full_design|charge_full|charge_full_design)"
ALLOWED_FILES = tuple(
    re.compile(p)
    for p in (
        r"/proc/cpuinfo",
        r"/proc/stat",
        r"/proc/meminfo",
        r"/proc/sys/kernel/osrelease",
        r"/etc/os-release",
        r"/usr/lib/os-release",
        r"/sys/devices/system/cpu/cpu0/cpufreq/(cpuinfo_(max|min)_freq|scaling_cur_freq)",
        r"/sys/class/thermal/thermal_zone[0-9]{1,2}/(type|temp)",
        r"/sys/class/drm/card[0-9]{1,2}/device/(vendor|device)",
        _SYS_DMI,
        _SYS_BAT,
    )
)
ALLOWED_DIRS = {"/sys/class/power_supply", "/sys/class/drm", "/sys/class/net", "/sys/class/thermal"}


def _find_binary(name: str):
    for d in TRUSTED_DIRS:  # deliberately NOT $PATH: avoids PATH hijacking
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def _check_file(path: str) -> None:
    if not any(rx.fullmatch(path) for rx in ALLOWED_FILES):
        raise ToolUnavailable(f"path not on allow-list: {path}")


class LiveRunner:
    """Runs allow-listed commands / reads allow-listed files on this machine."""

    name = "live"

    def available(self, cmd_id: str) -> bool:
        spec = ALLOWED_COMMANDS.get(cmd_id)
        return bool(spec and _find_binary(spec.binary))

    def run(self, cmd_id: str) -> str:
        spec = ALLOWED_COMMANDS.get(cmd_id)
        if spec is None:
            raise ToolUnavailable(f"'{cmd_id}' is not an allow-listed command")
        exe = _find_binary(spec.binary)
        if exe is None:
            raise ToolUnavailable(f"{spec.binary} is not installed")
        argv: List[str] = [exe, *spec.args]
        if spec.privileged and os.geteuid() != 0:
            sudo = _find_binary("sudo")
            if sudo is None:
                raise PermissionNeeded("root is required and sudo is not installed")
            argv = [sudo, "-n", *argv]  # -n: never prompt, fail instead
        try:
            p = subprocess.run(
                argv,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=TIMEOUT_S,
                env=SAFE_ENV,
                shell=False,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as e:
            raise ExecutionFailed(f"{spec.binary} timed out after {TIMEOUT_S}s") from e
        except OSError as e:
            raise ExecutionFailed(str(e)) from e
        if p.returncode != 0:
            err = (p.stderr or "").lower()
            if spec.privileged and any(
                s in err for s in ("password", "terminal is required", "not allowed", "permission denied", "must be root")
            ):
                raise PermissionNeeded("root permission is required")
            raise ExecutionFailed(f"{spec.binary} exited with code {p.returncode}")
        if len(p.stdout) > MAX_BYTES:  # truncated JSON/text would parse wrongly: fail loudly instead
            raise ExecutionFailed(f"{spec.binary} produced more than {MAX_BYTES // 1000} KB of output")
        return p.stdout

    def read(self, path: str) -> str:
        _check_file(path)
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                return f.read(MAX_BYTES)
        except OSError as e:
            raise ToolUnavailable(f"cannot read {path}") from e

    def listdir(self, path: str) -> List[str]:
        if path not in ALLOWED_DIRS:
            raise ToolUnavailable(f"directory not on allow-list: {path}")
        try:
            return sorted(os.listdir(path))
        except OSError as e:
            raise ToolUnavailable(f"cannot list {path}") from e


class FixtureRunner:
    """Serves recorded outputs (demo mode, tests, the hosted web demo).

    Same interface and same allow-list checks as LiveRunner, so demo mode exercises
    the real parsers and tools.
    """

    name = "demo"

    def __init__(self, fixture: dict, privileged: bool = True):
        self.fx = fixture
        self.privileged = privileged

    def available(self, cmd_id: str) -> bool:
        return cmd_id in ALLOWED_COMMANDS and cmd_id in self.fx["commands"]

    def run(self, cmd_id: str) -> str:
        spec = ALLOWED_COMMANDS.get(cmd_id)
        if spec is None:
            raise ToolUnavailable(f"'{cmd_id}' is not an allow-listed command")
        if cmd_id not in self.fx["commands"]:
            raise ToolUnavailable(f"{spec.binary} is not installed")
        if spec.privileged and not self.privileged:
            raise PermissionNeeded("root permission is required")
        return self.fx["commands"][cmd_id]

    def read(self, path: str) -> str:
        _check_file(path)
        if path not in self.fx["files"]:
            raise ToolUnavailable(f"cannot read {path}")
        return self.fx["files"][path]

    def listdir(self, path: str) -> List[str]:
        if path not in ALLOWED_DIRS:
            raise ToolUnavailable(f"directory not on allow-list: {path}")
        return list(self.fx["dirs"].get(path, []))


ALLOWED_WIN_QUERIES: Dict[str, str] = {
    "win_cpu": "Get-CimInstance Win32_Processor | Select-Object Name,Manufacturer,NumberOfCores,NumberOfLogicalProcessors,MaxClockSpeed,L2CacheSize,L3CacheSize,AddressWidth,VirtualizationFirmwareEnabled | ConvertTo-Json -Compress",
    "win_mem_dimm": "Get-CimInstance Win32_PhysicalMemory | Select-Object DeviceLocator,Capacity,ConfiguredClockSpeed,SMBIOSMemoryType,Manufacturer | ConvertTo-Json -Compress",
    "win_mem_arr": "Get-CimInstance Win32_PhysicalMemoryArray | Select-Object MaxCapacity,MaxCapacityEx,MemoryDevices | ConvertTo-Json -Compress",
    "win_storage": "Get-PhysicalDisk | Select-Object FriendlyName,Manufacturer,HealthStatus,MediaType,BusType,Size,DeviceId | ConvertTo-Json -Compress",
    "win_storage_fallback": "Get-CimInstance Win32_DiskDrive | Select-Object Model,InterfaceType,MediaType,Size,Index | ConvertTo-Json -Compress",
    "win_partitions": "Get-Partition | Where-Object { $_.DriveLetter } | Select-Object DiskNumber,PartitionNumber,DriveLetter,Size | ConvertTo-Json -Compress",
    "win_volumes": "Get-Volume | Where-Object { $_.DriveLetter } | Select-Object DriveLetter,FileSystem,FileSystemLabel,Size,SizeRemaining | ConvertTo-Json -Compress",
    "win_logical_disks": "Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | Select-Object DeviceID,FileSystem,VolumeName,Size,FreeSpace | ConvertTo-Json -Compress",
    "win_gpu": "Get-CimInstance Win32_VideoController | Select-Object Name,AdapterCompatibility,AdapterRAM,DriverVersion,Status | ConvertTo-Json -Compress",
    "win_network": "Get-CimInstance Win32_NetworkAdapter -Filter 'PhysicalAdapter=True' | Select-Object Name,Manufacturer,AdapterType,NetConnectionID,PNPDeviceID | ConvertTo-Json -Compress",
    "win_system_cs": "Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer,Model,SystemFamily | ConvertTo-Json -Compress",
    "win_system_bios": "Get-CimInstance Win32_BIOS | Select-Object SMBIOSBIOSVersion,ReleaseDate | ConvertTo-Json -Compress",
    "win_system_os": "Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,BuildNumber,OSArchitecture | ConvertTo-Json -Compress",
    "win_battery": "Get-CimInstance Win32_Battery | Select-Object DeviceID,EstimatedChargeRemaining,BatteryStatus,Chemistry,DesignCapacity,FullChargeCapacity | ConvertTo-Json -Compress",
    "win_battery_wmi": "$s=Get-CimInstance -Namespace root/WMI -ClassName BatteryStaticData -EA SilentlyContinue|Select-Object -First 1 DesignedCapacity;$f=Get-CimInstance -Namespace root/WMI -ClassName BatteryFullChargedCapacity -EA SilentlyContinue|Select-Object -First 1 FullChargedCapacity;$c=Get-CimInstance -Namespace root/WMI -ClassName BatteryCycleCount -EA SilentlyContinue|Select-Object -First 1 CycleCount;@{DesignedCapacity=$s.DesignedCapacity;FullChargedCapacity=$f.FullChargedCapacity;CycleCount=$c.CycleCount}|ConvertTo-Json -Compress",
    "win_thermal": "Get-CimInstance -Namespace root/WMI -ClassName MSAcpi_ThermalZoneTemperature -EA SilentlyContinue | Select-Object -First 1 CurrentTemperature | ConvertTo-Json -Compress",
}

_WIN_BATCH_SCRIPT = (
    "$ErrorActionPreference='SilentlyContinue';"
    "$s=Get-CimInstance -Namespace root/WMI -ClassName BatteryStaticData|Select-Object -First 1 DesignedCapacity;"
    "$f=Get-CimInstance -Namespace root/WMI -ClassName BatteryFullChargedCapacity|Select-Object -First 1 FullChargedCapacity;"
    "$c=Get-CimInstance -Namespace root/WMI -ClassName BatteryCycleCount|Select-Object -First 1 CycleCount;"
    "@{"
    "win_cpu=@(Get-CimInstance Win32_Processor|Select-Object Name,Manufacturer,NumberOfCores,NumberOfLogicalProcessors,MaxClockSpeed,L2CacheSize,L3CacheSize,AddressWidth,VirtualizationFirmwareEnabled);"
    "win_mem_dimm=@(Get-CimInstance Win32_PhysicalMemory|Select-Object DeviceLocator,Capacity,ConfiguredClockSpeed,SMBIOSMemoryType,Manufacturer);"
    "win_mem_arr=@(Get-CimInstance Win32_PhysicalMemoryArray|Select-Object MaxCapacity,MaxCapacityEx,MemoryDevices);"
    "win_storage=@(Get-PhysicalDisk|Select-Object FriendlyName,Manufacturer,HealthStatus,MediaType,BusType,Size,DeviceId);"
    "win_partitions=@(Get-Partition|Where-Object{$_.DriveLetter}|Select-Object DiskNumber,PartitionNumber,DriveLetter,Size);"
    "win_volumes=@(Get-Volume|Where-Object{$_.DriveLetter}|Select-Object DriveLetter,FileSystem,FileSystemLabel,Size,SizeRemaining);"
    "win_gpu=@(Get-CimInstance Win32_VideoController|Select-Object Name,AdapterCompatibility,AdapterRAM,DriverVersion,Status);"
    "win_network=@(Get-CimInstance Win32_NetworkAdapter -Filter 'PhysicalAdapter=True'|Select-Object Name,Manufacturer,AdapterType,NetConnectionID,PNPDeviceID);"
    "win_system_cs=@(Get-CimInstance Win32_ComputerSystem|Select-Object Manufacturer,Model,SystemFamily);"
    "win_system_bios=@(Get-CimInstance Win32_BIOS|Select-Object SMBIOSBIOSVersion,ReleaseDate);"
    "win_system_os=@(Get-CimInstance Win32_OperatingSystem|Select-Object Caption,Version,BuildNumber,OSArchitecture);"
    "win_battery=@(Get-CimInstance Win32_Battery|Select-Object DeviceID,EstimatedChargeRemaining,BatteryStatus,Chemistry,DesignCapacity,FullChargeCapacity);"
    "win_battery_wmi=@{DesignedCapacity=$s.DesignedCapacity;FullChargedCapacity=$f.FullChargedCapacity;CycleCount=$c.CycleCount};"
    "win_thermal=@(Get-CimInstance -Namespace root/WMI -ClassName MSAcpi_ThermalZoneTemperature|Select-Object -First 1 CurrentTemperature)"
    "}|ConvertTo-Json -Depth 4 -Compress"
)

_WIN_POWERSHELL = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
_WIN_NVIDIA_PATHS = (
    r"C:\Windows\System32\nvidia-smi.exe",
    r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe",
)


class WindowsLiveRunner:
    """Runs allow-listed read-only CIM queries on native Windows (with 15s batch cache)."""

    name = "live"
    platform_name = "windows"
    BATCH_TTL_S = 15.0

    def __init__(self):
        self._lock = threading.Lock()
        self._batch_cache: Dict[str, str] = {}
        self._batch_exp: float = 0.0

    def available(self, cmd_id: str) -> bool:
        if cmd_id == "nvidia_smi":
            return any(os.path.isfile(p) for p in _WIN_NVIDIA_PATHS)
        return cmd_id in ALLOWED_WIN_QUERIES and os.path.isfile(_WIN_POWERSHELL)

    def _exec(self, argv: List[str], label: str, timeout_s: int = 10) -> str:
        try:
            p = subprocess.run(
                argv,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                shell=False,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as e:
            raise ExecutionFailed(f"{label} timed out") from e
        except OSError as e:
            raise ExecutionFailed(str(e)) from e
        if p.returncode != 0:
            raise ExecutionFailed(f"{label} exited with code {p.returncode}")
        if len(p.stdout) > MAX_BYTES:
            raise ExecutionFailed(f"{label} produced more than {MAX_BYTES // 1000} KB of output")
        return p.stdout

    def _ensure_batch(self) -> None:
        if not os.path.isfile(_WIN_POWERSHELL):
            return
        with self._lock:
            if time.monotonic() < self._batch_exp and self._batch_cache:
                return
            try:
                raw = self._exec(
                    [_WIN_POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", _WIN_BATCH_SCRIPT],
                    "win_batch",
                    timeout_s=15,
                )
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    self._batch_cache = {k: json.dumps(v) for k, v in parsed.items()}
                    self._batch_exp = time.monotonic() + self.BATCH_TTL_S
            except (ExecutionFailed, ValueError):
                pass

    def run(self, cmd_id: str) -> str:
        if cmd_id == "nvidia_smi":
            exe = next((p for p in _WIN_NVIDIA_PATHS if os.path.isfile(p)), None)
            if exe is None:
                raise ToolUnavailable("nvidia-smi is not installed")
            return self._exec(
                [exe, "--query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,clocks.current.graphics,driver_version", "--format=csv,noheader"],
                "nvidia-smi",
            )
        query = ALLOWED_WIN_QUERIES.get(cmd_id)
        if query is None:
            raise ToolUnavailable(f"'{cmd_id}' is not an allow-listed Windows query")
        if not os.path.isfile(_WIN_POWERSHELL):
            raise ToolUnavailable("Windows PowerShell is not available")
        self._ensure_batch()
        with self._lock:
            if time.monotonic() < self._batch_exp and cmd_id in self._batch_cache:
                return self._batch_cache[cmd_id]
        return self._exec([_WIN_POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", query], cmd_id)


def make_live_runner():
    """Return the native live hardware runner for the current host OS."""
    return WindowsLiveRunner() if sys.platform == "win32" else LiveRunner()
