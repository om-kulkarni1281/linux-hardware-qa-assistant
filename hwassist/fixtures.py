"""Recorded outputs from a sample laptop (Lenovo ThinkPad E14, 16 GB in 1 of 2 slots).

Used by --demo, the hosted web demo and the test-suite.
"""
import json

_LSCPU = """Architecture:                    x86_64
CPU(s):                          12
On-line CPU(s) list:             0-11
Vendor ID:                       GenuineIntel
Model name:                      12th Gen Intel(R) Core(TM) i5-1235U
Thread(s) per core:              2
Core(s) per socket:              10
Socket(s):                       1
CPU max MHz:                     4400.0000
CPU min MHz:                     400.0000
L2 cache:                        6.5 MiB (4 instances)
L3 cache:                        12 MiB (1 instance)
Virtualization:                  VT-x
"""

_FREE = """               total        used        free      shared  buff/cache   available
Mem:     16634937344  5218344960  6120247296   612368384  5296345088 10784505856
Swap:     2147479552           0  2147479552
"""

_DMI_MEM = """# dmidecode 3.3
Getting SMBIOS data from sysfs.
SMBIOS 3.3.0 present.

Handle 0x0007, DMI type 16, 23 bytes
Physical Memory Array
\tLocation: System Board Or Motherboard
\tUse: System Memory
\tError Correction Type: None
\tMaximum Capacity: 64 GB
\tError Information Handle: Not Provided
\tNumber Of Devices: 2

Handle 0x0008, DMI type 17, 40 bytes
Memory Device
\tArray Handle: 0x0007
\tSize: 16 GB
\tForm Factor: SODIMM
\tLocator: DIMM A
\tType: DDR4
\tSpeed: 3200 MT/s
\tManufacturer: Samsung
\tPart Number: M471A2G43AB2-CWE
\tConfigured Memory Speed: 3200 MT/s

Handle 0x0009, DMI type 17, 40 bytes
Memory Device
\tArray Handle: 0x0007
\tSize: No Module Installed
\tForm Factor: Unknown
\tLocator: DIMM B
\tType: Unknown
\tSpeed: Unknown
"""

_LSBLK = json.dumps({"blockdevices": [
    {"name": "loop0", "size": 63963136, "type": "loop", "mountpoint": "/snap/core", "model": None, "rota": False, "tran": None, "rm": False, "fstype": "squashfs"},
    {"name": "nvme0n1", "size": 512110190592, "type": "disk", "mountpoint": None, "model": "SAMSUNG MZVL2512HCJQ-00B00", "rota": False, "tran": "nvme", "rm": False, "fstype": None,
     "children": [
         {"name": "nvme0n1p1", "size": 536870912, "type": "part", "mountpoint": "/boot/efi", "fstype": "vfat"},
         {"name": "nvme0n1p2", "size": 511571517440, "type": "part", "mountpoint": "/", "fstype": "ext4"}]},
    {"name": "sda", "size": 1000204886016, "type": "disk", "mountpoint": None, "model": "My Passport 2626", "rota": True, "tran": "usb", "rm": False, "fstype": None,
     "children": [{"name": "sda1", "size": 1000203091968, "type": "part", "mountpoint": "/media/backup", "fstype": "ntfs"}]},
]})

_LSPCI = '''00:02.0 "VGA compatible controller" "Intel Corporation" "Alder Lake-UP3 GT2 [Iris Xe Graphics]" -r0c "Lenovo" "Device 22d2"
00:14.3 "Network controller" "Intel Corporation" "Alder Lake PCH CNVi WiFi" -r01 "Intel Corporation" "Wi-Fi 6 AX211 160MHz"
00:1f.3 "Audio device" "Intel Corporation" "Alder Lake PCH-P High Definition Audio Controller" -r01 "Lenovo" "Device 22d2"
02:00.0 "Ethernet controller" "Realtek Semiconductor Co., Ltd." "RTL8111/8168/8411 PCI Express Gigabit Ethernet Controller" -r15 "Lenovo" "Device 22d2"
'''

SAMPLE_LAPTOP = {
    "commands": {"lscpu": _LSCPU, "free": _FREE, "dmidecode_memory": _DMI_MEM, "lsblk": _LSBLK, "lspci": _LSPCI},
    # nvidia-smi intentionally absent: shows graceful "tool missing" handling.
    "files": {
        "/etc/os-release": 'PRETTY_NAME="Ubuntu 24.04.1 LTS"\nNAME="Ubuntu"\nVERSION_ID="24.04"\n',
        "/proc/sys/kernel/osrelease": "6.8.0-48-generic\n",
        "/sys/class/dmi/id/sys_vendor": "LENOVO\n",
        "/sys/class/dmi/id/product_name": "21E30051IX\n",
        "/sys/class/dmi/id/product_version": "ThinkPad E14 Gen 4\n",
        "/sys/class/dmi/id/bios_version": "R1XET41W (1.20 )\n",
        "/sys/class/dmi/id/bios_date": "08/17/2023\n",
        "/sys/class/power_supply/BAT0/status": "Discharging\n",
        "/sys/class/power_supply/BAT0/capacity": "78\n",
        "/sys/class/power_supply/BAT0/technology": "Li-poly\n",
        "/sys/class/power_supply/BAT0/cycle_count": "212\n",
        "/sys/class/power_supply/BAT0/energy_full": "41200000\n",
        "/sys/class/power_supply/BAT0/energy_full_design": "57000000\n",
    },
    "dirs": {"/sys/class/power_supply": ["AC", "BAT0"]},
}
