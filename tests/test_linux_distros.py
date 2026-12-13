"""Cross-distribution Linux compatibility tests (Ubuntu, Debian, Fedora, Arch, Linux Mint)."""
import pytest

from hwassist.executor import ExecutionFailed, PermissionNeeded, ToolUnavailable
from hwassist.tools import (
    ToolError,
    battery_info,
    cpu_info,
    gpu_info,
    memory_info,
    network_info,
    storage_info,
    system_info,
)


class _DistroRunner:
    """Mock Linux runner simulating specific distro outputs, missing tools, and permissions."""

    def __init__(self, commands=None, files=None, dirs=None, denied=None):
        self.name = "demo"
        self.platform_name = "linux"
        self._cmds = commands or {}
        self._files = files or {}
        self._dirs = dirs or {}
        self._denied = set(denied or ())

    def available(self, cmd_id: str) -> bool:
        return cmd_id in self._cmds or cmd_id in self._denied

    def run(self, cmd_id: str) -> str:
        if cmd_id in self._denied:
            raise PermissionNeeded(f"{cmd_id} requires root")
        if cmd_id not in self._cmds:
            raise ToolUnavailable(f"{cmd_id} is not installed")
        val = self._cmds[cmd_id]
        if isinstance(val, Exception):
            raise val
        return val

    def read(self, path: str) -> str:
        if path not in self._files:
            raise ToolUnavailable(f"missing {path}")
        return self._files[path]

    def listdir(self, path: str):
        if path not in self._dirs:
            raise ToolUnavailable(f"missing dir {path}")
        return list(self._dirs[path])


_COMMON_CMDS = {
    "lscpu": "Architecture: x86_64\nModel name: AMD Ryzen 5 5600U\nCPU(s): 12\nCore(s) per socket: 6\nThread(s) per core: 2\nCPU max MHz: 4200.0000\n",
    "free": "               total        used        free      shared  buff/cache   available\nMem:     16777216000  6442450944  5368709120   536870912  4966055936  9663676416\nSwap:     2147483648           0  2147483648\n",
    "lsblk": '{"blockdevices": [{"name": "nvme0n1", "size": 512110190592, "type": "disk", "mountpoint": null, "model": "WD Black", "rota": false, "tran": "nvme", "rm": false, "fstype": null, "children": [{"name": "nvme0n1p1", "size": 511000000000, "type": "part", "mountpoint": "/", "fstype": "ext4"}]}]}',
    "lspci": '00:02.0 "VGA compatible controller" "AMD/ATI" "Cezanne [Radeon Vega Series]" -r05 "" ""\n01:00.0 "Network controller" "Realtek" "RTL8852AE 802.11ax" "" ""\n',
}

_COMMON_FILES = {
    "/proc/stat": "cpu  100 0 50 850 0 0 0 0 0 0\n",
    "/proc/meminfo": "MemTotal:       16384000 kB\nMemFree:         5242880 kB\nMemAvailable:    9437184 kB\nCached:          4000000 kB\nCommitted_AS:    8000000 kB\n",
    "/sys/class/dmi/id/sys_vendor": "LENOVO\n",
    "/sys/class/dmi/id/product_name": "20X5\n",
    "/sys/class/dmi/id/product_version": "ThinkPad L14 Gen 2\n",
    "/sys/class/dmi/id/bios_version": "R1KET40W\n",
    "/sys/class/power_supply/BAT0/status": "Discharging\n",
    "/sys/class/power_supply/BAT0/capacity": "78\n",
    "/sys/class/power_supply/BAT0/energy_full": "42000000\n",
    "/sys/class/power_supply/BAT0/energy_full_design": "45000000\n",
}

_COMMON_DIRS = {
    "/sys/class/power_supply": ["AC", "BAT0"],
    "/sys/class/thermal": [],
    "/sys/class/drm": [],
    "/sys/class/net": ["lo", "wlp1s0"],
}


@pytest.mark.parametrize(
    "distro_id,os_release_path,os_release_body,kernel,expected_name",
    [
        ("ubuntu", "/etc/os-release", 'PRETTY_NAME="Ubuntu 24.04.1 LTS"\nNAME="Ubuntu"\nVERSION_ID="24.04"\nID=ubuntu\n', "6.8.0-45-generic\n", "Ubuntu 24.04.1 LTS"),
        ("debian", "/etc/os-release", 'PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\nNAME="Debian GNU/Linux"\nVERSION_ID="12"\nID=debian\n', "6.1.0-25-amd64\n", "Debian GNU/Linux 12 (bookworm)"),
        ("fedora", "/etc/os-release", 'PRETTY_NAME="Fedora Linux 40 (Workstation Edition)"\nNAME="Fedora Linux"\nVERSION_ID="40"\nID=fedora\n', "6.10.10-200.fc40.x86_64\n", "Fedora Linux 40 (Workstation Edition)"),
        ("arch", "/usr/lib/os-release", 'NAME="Arch Linux"\nID=arch\nBUILD_ID=rolling\n', "6.11.2-arch1-1\n", "Arch Linux"),
        ("linuxmint", "/etc/os-release", 'NAME="Linux Mint"\nVERSION="22 (Wilma)"\nVERSION_ID="22"\nID=linuxmint\n', "6.8.0-41-generic\n", "Linux Mint 22 (Wilma)"),
    ],
)
def test_all_seven_categories_across_five_distros(distro_id, os_release_path, os_release_body, kernel, expected_name):
    files = {**_COMMON_FILES, os_release_path: os_release_body, "/proc/sys/kernel/osrelease": kernel}
    r = _DistroRunner(commands=_COMMON_CMDS, files=files, dirs=_COMMON_DIRS, denied={"dmidecode_memory"})

    sys_d = system_info(r, {})
    assert sys_d["os"]["name"] == expected_name
    assert sys_d["os"]["distro"] == distro_id
    assert sys_d["os"]["kernel"] == kernel.strip()

    cpu_d = cpu_info(r, {})
    assert "Ryzen 5 5600U" in cpu_d["model"] and cpu_d["logical_cpus"] == 12

    mem_d = memory_info(r, {})
    assert mem_d["usage"]["total_bytes"] > 0
    assert "root" in mem_d["slot_and_capacity_data"]  # permission denied handled gracefully

    st_d = storage_info(r, {})
    assert st_d["count"] == 1 and st_d["disks"][0]["kind"] == "NVMe SSD"

    gpu_d = gpu_info(r, {})
    assert gpu_d["gpus"] and gpu_d["gpus"][0]["kind"] == "Integrated"

    net_d = network_info(r, {})
    assert net_d["adapters"] and net_d["adapters"][0]["type"] == "Network controller"

    bat_d = battery_info(r, {})
    assert bat_d["battery_present"] is True and bat_d["batteries"][0]["charge_percent"] == 78


def test_missing_utilities_fallback_to_proc_and_sys():
    files = {
        "/proc/cpuinfo": "model name\t: Intel(R) Core(TM) i7-1165G7\ncpu MHz\t\t: 2800.000\nprocessor\t: 0\nprocessor\t: 1\n",
        "/proc/stat": "cpu  100 0 50 850 0 0 0 0 0 0\n",
        "/proc/meminfo": "MemTotal:       8192000 kB\nMemFree:        2048000 kB\nMemAvailable:   4096000 kB\n",
        "/sys/class/drm/card0/device/vendor": "0x8086\n",
        "/sys/class/drm/card0/device/device": "0x9a49\n",
        "/proc/sys/kernel/osrelease": "6.6.0-generic\n",
    }
    dirs = {"/sys/class/drm": ["card0"], "/sys/class/net": ["lo", "enp0s3", "wlan0"], "/sys/class/thermal": [], "/sys/class/power_supply": []}
    r = _DistroRunner(commands={}, files=files, dirs=dirs)

    assert "Intel" in cpu_info(r, {})["model"]
    assert memory_info(r, {})["usage"]["total_bytes"] == 8192000 * 1024
    assert gpu_info(r, {})["gpus"]  # /sys/class/drm fallback
    assert len(network_info(r, {})["adapters"]) == 2  # /sys/class/net fallback
    assert battery_info(r, {})["battery_present"] is False
    with pytest.raises(ToolError):
        storage_info(r, {})
