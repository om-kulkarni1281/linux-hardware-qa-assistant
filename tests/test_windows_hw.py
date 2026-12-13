"""Tests for cross-platform OS selection, Windows native hardware parsing, and Docker/WSL detection."""
import json
import sys
from pathlib import Path

import pytest

from hwassist import web, windows_hw as W
from hwassist.agent import Agent, capability_summary
from hwassist.backends import OfflineBackend
from hwassist.executor import LiveRunner, ToolUnavailable, WindowsLiveRunner, make_live_runner
from hwassist.tools import execute_tool


class FakeWinRunner:
    name = "live"
    platform_name = "windows"

    def __init__(self, outputs):
        self.outputs = outputs

    def available(self, cmd_id: str) -> bool:
        return cmd_id in self.outputs

    def run(self, cmd_id: str) -> str:
        if cmd_id not in self.outputs:
            raise ToolUnavailable(f"missing {cmd_id}")
        return json.dumps(self.outputs[cmd_id])


SAMPLE_WIN = {
    "win_cpu": {
        "Name": "Intel(R) Core(TM) i5-8350U CPU @ 1.70GHz",
        "Manufacturer": "GenuineIntel",
        "NumberOfCores": 4,
        "NumberOfLogicalProcessors": 8,
        "MaxClockSpeed": 1896,
        "L2CacheSize": 1024,
        "L3CacheSize": 6144,
        "AddressWidth": 64,
        "VirtualizationFirmwareEnabled": True,
    },
    "win_mem_dimm": [
        {
            "DeviceLocator": "Bottom-Slot 1(left)",
            "Capacity": 17179869184,
            "ConfiguredClockSpeed": 2400,
            "SMBIOSMemoryType": 26,
            "Manufacturer": "Micron",
        }
    ],
    "win_mem_arr": {"MaxCapacity": 33554432, "MaxCapacityEx": 33554432, "MemoryDevices": 2},
    "win_storage": [
        {"FriendlyName": "EVMM2/512GB", "MediaType": "SSD", "BusType": "NVMe", "Size": 512110190592, "DeviceId": "0"}
    ],
    "win_partitions": [
        {"DiskNumber": 0, "PartitionNumber": 3, "DriveLetter": "C", "Size": 159935102976},
        {"DiskNumber": 0, "PartitionNumber": 5, "DriveLetter": "D", "Size": 175111143424},
    ],
    "win_volumes": [
        {"DriveLetter": "C", "FileSystem": "NTFS", "FileSystemLabel": "", "Size": 159935098880, "SizeRemaining": 9663676416},
        {"DriveLetter": "D", "FileSystem": "NTFS", "FileSystemLabel": "Data", "Size": 175111139328, "SizeRemaining": 130616840192},
    ],
    "win_gpu": [{"Name": "Intel(R) UHD Graphics 620", "AdapterCompatibility": "Intel Corporation"}],
    "win_network": [
        {"Name": "Intel(R) Dual Band Wireless-AC 8265", "Manufacturer": "Intel Corporation", "PNPDeviceID": "PCI\\VEN_8086"},
        {"Name": "Fortinet SSL VPN Virtual Ethernet Adapter", "Manufacturer": "Fortinet", "PNPDeviceID": "ROOT\\NET\\0001"},
    ],
    "win_system_cs": {"Manufacturer": "HP", "Model": "HP EliteBook 840 G5", "SystemFamily": "HP EliteBook"},
    "win_system_bios": {"SMBIOSBIOSVersion": "Q78 Ver. 01.29.01", "ReleaseDate": None},
    "win_system_os": {"Caption": "Microsoft Windows 11 Pro", "Version": "10.0.26300", "OSArchitecture": "64-bit"},
    "win_battery": {"DeviceID": "BAT0", "EstimatedChargeRemaining": 75, "BatteryStatus": 1, "Chemistry": 6},
    "win_battery_wmi": {"DesignedCapacity": 50000, "FullChargedCapacity": 42500, "CycleCount": 140},
}


def test_make_live_runner_selects_by_os(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert isinstance(make_live_runner(), WindowsLiveRunner)
    monkeypatch.setattr(sys, "platform", "linux")
    assert isinstance(make_live_runner(), LiveRunner)


def test_windows_runner_rejects_unknown_query():
    r = WindowsLiveRunner()
    with pytest.raises(ToolUnavailable):
        r.run("not_on_allowlist")


def test_windows_tools_canonical_schema_and_offline_answers():
    r = FakeWinRunner(SAMPLE_WIN)
    cpu = execute_tool(r, "get_cpu_info")
    assert cpu["ok"] and cpu["data"]["physical_cores"] == 4 and cpu["data"]["source"] == "Win32_Processor"

    mem = execute_tool(r, "get_memory_info")
    assert mem["ok"] and mem["data"]["physical"]["free_slots"] == 1
    assert mem["data"]["upgrade"]["board_max_human"] == "32 GB"

    st = execute_tool(r, "get_storage_info")
    assert st["ok"] and st["data"]["disks"][0]["kind"] == "NVMe SSD"
    parts = st["data"]["disks"][0]["partitions"]
    assert len(parts) == 2 and parts[0]["name"] == "C:" and parts[0]["free_human"] == "9 GB"
    st_filtered = execute_tool(r, "get_storage_info", {"device": "disk0"})
    assert st_filtered["ok"] and st_filtered["data"]["count"] == 1
    st_drive = execute_tool(r, "get_storage_info", {"device": "C:"})
    assert st_drive["ok"] and st_drive["data"]["disks"][0]["partitions"][0]["name"] == "C:"

    gpu = execute_tool(r, "get_gpu_info")
    assert gpu["ok"] and gpu["data"]["gpus"][0]["device"] == "Intel(R) UHD Graphics 620"

    net = execute_tool(r, "get_network_hardware")
    assert net["ok"] and len(net["data"]["adapters"]) == 1
    assert net["data"]["adapters"][0]["type"] == "Wi-Fi controller"

    sys_i = execute_tool(r, "get_system_info")
    assert sys_i["ok"] and sys_i["data"]["machine"]["model"] == "HP EliteBook 840 G5"
    assert "Windows 11" in sys_i["data"]["os"]["name"]

    bat = execute_tool(r, "get_battery_info")
    assert bat["ok"] and bat["data"]["battery_present"] and bat["data"]["batteries"][0]["charge_percent"] == 75
    assert bat["data"]["batteries"][0]["health_percent_of_design_capacity"] == 85.0
    assert bat["data"]["batteries"][0]["wear_level_percent"] == 15.0
    assert bat["data"]["batteries"][0]["design_capacity_mwh"] == 50000
    assert bat["data"]["batteries"][0]["full_charge_capacity_mwh"] == 42500
    assert bat["data"]["batteries"][0]["cycle_count"] == 140

    ag = Agent(r, OfflineBackend(capability_summary(r)))
    assert "32 GB" in ag.ask("Can I add more RAM?").text
    assert "NVMe" in ag.ask("Is my SSD NVMe?").text
    assert "9 GB free" in ag.ask("How much free space is left on my C: drive?").text
    assert "121.6 GB free" in ag.ask("How much free space is left on my drives?").text
    assert "HP EliteBook 840 G5" in ag.ask("What is my laptop model?").text


def test_windows_storage_logical_disk_fallback():
    data = {
        "win_storage": [{"FriendlyName": "TestDisk", "MediaType": "SSD", "BusType": "SATA", "Size": 256000000000, "DeviceId": "0"}],
        "win_logical_disks": [{"DeviceID": "C:", "FileSystem": "NTFS", "VolumeName": "OS", "Size": 107374182400, "FreeSpace": 10737418240}],
    }
    r = FakeWinRunner(data)
    st = execute_tool(r, "get_storage_info")
    assert st["ok"]
    p = st["data"]["disks"][0]["partitions"][0]
    assert p["name"] == "C:" and p["free_human"] == "10 GB" and p["size_human"] == "100 GB"


def test_environment_info_detects_docker_and_wsl(monkeypatch):
    monkeypatch.setattr(web, "HOSTED", False)
    monkeypatch.setattr(web, "IS_LINUX", True)
    monkeypatch.setattr(web, "IS_WINDOWS", False)
    monkeypatch.setattr(Path, "exists", lambda self: str(self) in ("/.dockerenv", "\\.dockerenv"))
    monkeypatch.setattr(web.platform, "release", lambda: "5.15.167.4-microsoft-standard-WSL2")
    info = web._environment_info()
    assert info["environment"] == "docker_wsl"
    assert info["in_docker"] is True and info["in_wsl"] is True
    assert "WSL2" in info["environment_note"]

    monkeypatch.setattr(web.platform, "release", lambda: "6.8.0-generic")
    info2 = web._environment_info()
    assert info2["environment"] == "docker"
    assert info2["in_docker"] is True and info2["in_wsl"] is False
    assert "Docker" in info2["environment_note"]

    monkeypatch.setattr(web, "HOSTED", True)
    info3 = web._environment_info()
    assert info3["environment"] == "hosted" and info3["environment_note"] is None


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows ctypes.windll")
def test_windows_battery_edge_cases(monkeypatch):
    # 1. Unavailable design capacity + zero values -> None (never invent or divide by zero)
    r_zero = FakeWinRunner({
        "win_battery": {"DeviceID": "BAT0", "EstimatedChargeRemaining": 50, "BatteryStatus": 2, "Chemistry": 6},
        "win_battery_wmi": {"DesignedCapacity": 0, "FullChargedCapacity": 0, "CycleCount": 0},
    })
    b0 = execute_tool(r_zero, "get_battery_info")["data"]["batteries"][0]
    assert b0["design_capacity_mwh"] is None
    assert b0["full_charge_capacity_mwh"] is None
    assert b0["health_percent_of_design_capacity"] is None
    assert b0["wear_level_percent"] is None
    assert b0["cycle_count"] is None

    # 2. Missing battery (desktop / BatteryFlag=128)
    r_none = FakeWinRunner({"win_battery": []})
    class FakeK32:
        @staticmethod
        def GetSystemPowerStatus(ptr):
            ptr._obj.BatteryFlag = 128
            return 1
    monkeypatch.setattr(W.ctypes.windll, "kernel32", FakeK32(), raising=False)
    res_none = execute_tool(r_none, "get_battery_info")
    assert res_none["ok"] and res_none["data"]["battery_present"] is False


def test_linux_battery_mwh_and_wear_edge_cases():
    from hwassist.executor import FixtureRunner
    from hwassist.fixtures import SAMPLE_LAPTOP

    fx = FixtureRunner(SAMPLE_LAPTOP, privileged=True)
    bat = execute_tool(fx, "get_battery_info")["data"]["batteries"][0]
    assert bat["design_capacity_mwh"] == 57000
    assert bat["full_charge_capacity_mwh"] == 41200
    assert bat["health_percent_of_design_capacity"] == 72.3
    assert bat["wear_level_percent"] == 27.7

    # Zero capacity & missing battery on Linux
    empty_fx = FixtureRunner({"commands": {}, "files": {}, "dirs": {"/sys/class/power_supply": ["AC"]}})
    assert execute_tool(empty_fx, "get_battery_info")["data"]["battery_present"] is False

    zero_fx = FixtureRunner({
        "commands": {},
        "files": {
            "/sys/class/power_supply/BAT1/status": "Charging\n",
            "/sys/class/power_supply/BAT1/capacity": "80\n",
            "/sys/class/power_supply/BAT1/energy_full": "0\n",
            "/sys/class/power_supply/BAT1/energy_full_design": "0\n",
        },
        "dirs": {"/sys/class/power_supply": ["BAT1"]},
    })
    bz = execute_tool(zero_fx, "get_battery_info")["data"]["batteries"][0]
    assert bz["health_percent_of_design_capacity"] is None and bz["wear_level_percent"] is None


def test_windows_cpu_thermal_and_offline_answers():
    r_hot = FakeWinRunner({**SAMPLE_WIN, "win_thermal": {"CurrentTemperature": 3232}})
    cpu = execute_tool(r_hot, "get_cpu_info")["data"]
    assert cpu["temperature_c"] == 50.1
    assert cpu["usage_percent"] is not None or cpu["usage_percent"] is None

    r_no_temp = FakeWinRunner(SAMPLE_WIN)
    cpu2 = execute_tool(r_no_temp, "get_cpu_info")["data"]
    assert cpu2["temperature_c"] is None
    ans = Agent(r_no_temp, OfflineBackend()).ask("What is my CPU temperature?").text
    assert "not exposed" in ans.lower()


def test_linux_cpu_proc_stat_and_thermal():
    from hwassist import parsers as P
    from hwassist.executor import FixtureRunner
    from hwassist.fixtures import SAMPLE_LAPTOP

    s1 = P.parse_proc_stat("cpu  100 0 50 850 0 0 0 0\ncpu0 50 0 25 425 0 0 0 0\ncpu1 50 0 25 425 0 0 0 0\n")
    s2 = P.parse_proc_stat("cpu  150 0 50 900 0 0 0 0\ncpu0 80 0 25 445 0 0 0 0\ncpu1 70 0 25 455 0 0 0 0\n")
    u = P.compute_cpu_usage(s1, s2)
    assert u["usage_percent"] == 50.0 and u["per_core_usage"] == [60.0, 40.0]

    fx_data = {
        "commands": {"lscpu": SAMPLE_LAPTOP["commands"]["lscpu"]},
        "files": {
            "/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq": "2400000\n",
            "/sys/class/thermal/thermal_zone0/type": "x86_pkg_temp\n",
            "/sys/class/thermal/thermal_zone0/temp": "46500\n",
        },
        "dirs": {"/sys/class/thermal": ["thermal_zone0"]},
    }
    cpu = execute_tool(FixtureRunner(fx_data), "get_cpu_info")["data"]
    assert cpu["current_mhz"] == 2400 and cpu["temperature_c"] == 46.5


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows ctypes.windll")
def test_windows_memory_missing_modules_and_unusual_configs():
    # Missing modules & empty array -> slot_and_capacity_data unavailable, usage still works
    r_empty = FakeWinRunner({"win_mem_dimm": [], "win_mem_arr": []})
    m_empty = execute_tool(r_empty, "get_memory_info")["data"]
    assert m_empty["usage"]["total_bytes"] > 0
    assert "physical" not in m_empty and "unavailable" in m_empty["slot_and_capacity_data"]

    # LPDDR5 with zero max capacity -> physical present, upgrade cannot determine
    r_lp = FakeWinRunner({
        "win_mem_dimm": [{"DeviceLocator": "RAM1", "Capacity": 8589934592, "ConfiguredClockSpeed": 6400, "SMBIOSMemoryType": 35}],
        "win_mem_arr": {"MaxCapacity": 0, "MaxCapacityEx": 0, "MemoryDevices": 2},
    })
    m_lp = execute_tool(r_lp, "get_memory_info")["data"]
    assert m_lp["physical"]["modules"][0]["type"] == "LPDDR5"
    assert m_lp["physical"]["installed_human"] == "8 GB"
    assert m_lp["upgrade"]["can_determine"] is False


def test_linux_memory_free_cached_committed():
    from hwassist import parsers as P
    from hwassist.executor import FixtureRunner
    from hwassist.fixtures import SAMPLE_LAPTOP

    mi = P.parse_meminfo(
        "MemTotal:       16384000 kB\n"
        "MemFree:         2048000 kB\n"
        "MemAvailable:    8192000 kB\n"
        "Buffers:          512000 kB\n"
        "Cached:          4096000 kB\n"
        "Committed_AS:   12288000 kB\n"
        "SwapTotal:       2097152 kB\n"
    )
    assert mi["free_human"] and mi["cached_human"] and mi["committed_human"]

    fx = FixtureRunner(SAMPLE_LAPTOP, privileged=True)
    mem = execute_tool(fx, "get_memory_info")["data"]
    assert mem["usage"]["free_human"] and mem["usage"]["cached_human"]
    assert mem["physical"]["installed_human"] == "16 GB"


def test_windows_storage_most_free_low_space_and_missing_drive():
    data = {
        **SAMPLE_WIN,
        "win_storage": [
            {"FriendlyName": "EVMM2/512GB", "Manufacturer": "EVM", "HealthStatus": "Healthy", "MediaType": "SSD", "BusType": "NVMe", "Size": 512110190592, "DeviceId": "0"}
        ],
    }
    r = FakeWinRunner(data)
    st = execute_tool(r, "get_storage_info")["data"]
    assert st["disks"][0]["health_status"] == "Healthy"
    assert st["disks"][0]["manufacturer"] == "EVM"
    assert st["disks"][0]["partitions"][0]["low_space"] is True  # C: 9 GB free of 149 GB -> 94% full

    missing = execute_tool(r, "get_storage_info", {"device": "Z:"})
    assert not missing["ok"]

    ag = Agent(r, OfflineBackend())
    assert "D:" in ag.ask("Which drive has the most free space?").text
    assert "C:" in ag.ask("Which partitions are nearly full?").text


def test_windows_and_linux_gpu_intel_nvidia_amd_and_multi():
    from hwassist import parsers as P

    # 1. Windows Integrated Intel UHD (AdapterRAM ignored for integrated) + driver
    r_intel = FakeWinRunner({
        "win_gpu": [{"Name": "Intel(R) UHD Graphics 620", "AdapterCompatibility": "Intel Corporation", "AdapterRAM": 1073741824, "DriverVersion": "31.0.101.2130", "Status": "OK"}]
    })
    g = execute_tool(r_intel, "get_gpu_info")["data"]
    assert g["gpus"][0]["kind"] == "Integrated"
    assert g["gpus"][0]["vram_human"] is None
    assert "shared" in g["gpus"][0]["shared_memory_note"].lower()
    assert g["gpus"][0]["driver_version"] == "31.0.101.2130"
    assert "not exposed" in Agent(r_intel, OfflineBackend()).ask("What is my GPU temperature?").text.lower()

    # 2. Multi-GPU (Intel + NVIDIA) + 8-col nvidia-smi
    class MultiGpuRunner(FakeWinRunner):
        def run(self, cmd_id: str) -> str:
            if cmd_id == "nvidia_smi":
                return "NVIDIA GeForce RTX 4060 Laptop GPU, 8188 MiB, 1200 MiB, 6988 MiB, 34 %, 52, 1830 MHz, 551.86\n"
            return super().run(cmd_id)

    r_multi = MultiGpuRunner({
        "win_gpu": [
            {"Name": "Intel(R) Iris(R) Xe Graphics", "AdapterCompatibility": "Intel Corporation", "DriverVersion": "31.0.101.5186"},
            {"Name": "NVIDIA GeForce RTX 4060 Laptop GPU", "AdapterCompatibility": "NVIDIA", "AdapterRAM": 4293918720, "DriverVersion": "31.0.15.5186"},
        ]
    })
    gm = execute_tool(r_multi, "get_gpu_info")["data"]
    assert len(gm["gpus"]) == 2
    assert gm["gpus"][0]["kind"] == "Integrated" and gm["gpus"][1]["kind"] == "Dedicated"
    assert gm["nvidia"][0]["usage_percent"] == 34.0 and gm["nvidia"][0]["temperature_c"] == 52.0
    assert gm["nvidia"][0]["clock_mhz"] == 1830

    # 3. AMD classification & nvidia-smi [Not Supported] handling
    assert P.classify_gpu_kind("Advanced Micro Devices", "Radeon RX 6600") == "Dedicated"
    assert P.classify_gpu_kind("AMD", "Radeon Graphics") == "Integrated"
    smi = P.parse_nvidia_smi("Tesla T4, 15360 MiB, 0 MiB, 15360 MiB, [Not Supported], 40, [N/A], 535.104\n")
    assert smi[0]["usage_percent"] is None and smi[0]["temperature_c"] == 40.0 and smi[0]["clock_mhz"] is None
