import json
import pytest

from hwassist import parsers as P
from hwassist.agent import Agent
from hwassist.backends import BackendError, OfflineBackend
from hwassist.executor import ALLOWED_COMMANDS, FixtureRunner, LiveRunner, ToolUnavailable, _check_file
from hwassist.fixtures import SAMPLE_LAPTOP
from hwassist.tools import TOOLS, _clean, execute_tool


def runner(priv=True, drop=()):
    fx = {**SAMPLE_LAPTOP, "commands": {k: v for k, v in SAMPLE_LAPTOP["commands"].items() if k not in drop}}
    return FixtureRunner(fx, privileged=priv)


# ---------- parsers
def test_dmidecode_slots_and_max():
    d = P.parse_dmidecode_memory(SAMPLE_LAPTOP["commands"]["dmidecode_memory"])
    assert (d["total_slots"], d["populated_slots"], d["free_slots"]) == (2, 1, 1)
    assert d["maximum_capacity_bytes"] == 64 * 1024**3
    assert d["modules"][0]["type"] == "DDR4" and d["modules"][0]["size_human"] == "16 GB"


def test_dmidecode_garbage_raises():
    with pytest.raises(ValueError):
        P.parse_dmidecode_memory("nothing useful here")


def test_lsblk_classification_and_filtering():
    disks = {d["name"]: d for d in P.parse_lsblk(SAMPLE_LAPTOP["commands"]["lsblk"])}
    assert set(disks) == {"nvme0n1", "sda"}  # loop device excluded
    assert disks["nvme0n1"]["kind"] == "NVMe SSD"
    assert "HDD" in disks["sda"]["kind"] and "USB" in disks["sda"]["kind"]


def test_lsblk_old_util_linux_string_booleans():
    txt = json.dumps({"blockdevices": [{"name": "sda", "size": "500107862016", "type": "disk", "rota": "0", "tran": "sata", "rm": "0", "model": "X"}]})
    assert "SSD" in P.parse_lsblk(txt)[0]["kind"]


def test_lscpu_and_free():
    c = P.parse_lscpu(SAMPLE_LAPTOP["commands"]["lscpu"])
    assert c["physical_cores"] == 10 and c["logical_cpus"] == 12
    assert P.parse_free(SAMPLE_LAPTOP["commands"]["free"])["total_human"] == "15.5 GB"


def test_lspci_quoted_fields():
    devs = P.parse_lspci_mm(SAMPLE_LAPTOP["commands"]["lspci"])
    assert P.pci_gpus(devs)[0]["device"].startswith("Alder Lake")
    assert len(P.pci_network(devs)) == 2


# ---------- tools
def test_upgrade_analysis_matches_expected_example():
    r = execute_tool(runner(), "get_memory_info")["data"]["upgrade"]
    assert r["board_max_human"] == "64 GB" and r["largest_single_stick_gb"] == 32 and r["free_slots"] == 1


def test_no_root_falls_back_and_says_so():
    r = execute_tool(runner(priv=False), "get_memory_info")
    assert r["ok"] and "physical" not in r["data"] and "unavailable" in r["data"]["slot_and_capacity_data"]


def test_missing_binary_is_reported_not_crashed():
    r = execute_tool(runner(drop=("lspci", "nvidia_smi")), "get_gpu_info")
    assert not r["ok"] and "lspci" in r["error"]


def test_cpu_fallback_to_proc():
    fx = {**SAMPLE_LAPTOP, "commands": {}, "files": {**SAMPLE_LAPTOP["files"], "/proc/cpuinfo": "processor : 0\nmodel name : Test CPU\nprocessor : 1\n"}}
    r = execute_tool(FixtureRunner(fx), "get_cpu_info")
    assert r["ok"] and r["data"]["logical_cpus"] == 2 and "limited" in r["data"]["source"]


def test_battery_health():
    b = execute_tool(runner(), "get_battery_info")["data"]["batteries"][0]
    assert b["health_percent_of_design_capacity"] == 72.3


# ---------- security
@pytest.mark.parametrize("name", ["run_command", "bash", "dmidecode; rm -rf /", "../../etc/passwd", ""])
def test_unknown_tools_rejected(name):
    assert execute_tool(runner(), name, {})["ok"] is False


@pytest.mark.parametrize("dev", ["sda; rm -rf /", "$(reboot)", "../x", "a" * 99, "sda\nsdb"])
def test_device_param_injection_rejected(dev):
    assert execute_tool(runner(), "get_storage_info", {"device": dev})["ok"] is False


def test_unknown_param_rejected():
    assert execute_tool(runner(), "get_cpu_info", {"cmd": "id"})["ok"] is False


def test_allowlist_has_only_read_only_binaries_and_one_privileged():
    assert {s.binary for s in ALLOWED_COMMANDS.values()} == {"lscpu", "lsblk", "free", "lspci", "nvidia-smi", "dmidecode"}
    assert [k for k, s in ALLOWED_COMMANDS.items() if s.privileged] == ["dmidecode_memory"]


@pytest.mark.parametrize("path", ["/etc/shadow", "/proc/cpuinfo/../../etc/shadow", "/sys/class/power_supply/BAT0/../../x", "/root/.ssh/id_rsa", "/sys/class/dmi/id/product_serial"])
def test_file_allowlist_blocks(path):
    with pytest.raises(ToolUnavailable):
        _check_file(path)
    with pytest.raises(ToolUnavailable):
        LiveRunner().read(path)


def test_live_runner_refuses_arbitrary_command():
    with pytest.raises(ToolUnavailable):
        LiveRunner().run("rm")


def test_hardware_strings_are_sanitised():
    assert _clean({"m": "evil\x00\x1b[31m" + "x" * 500})["m"].count("\x1b") == 0
    assert len(_clean("x" * 500)) == 200


def test_every_tool_is_read_only_by_declaration():
    assert all(t.name.startswith("get_") for t in TOOLS)


# ---------- agent / conversation
def agent(**kw):
    return Agent(runner(**kw), OfflineBackend())


def test_end_to_end_ram_upgrade():
    a = agent().ask("Can I add more RAM, and how much?")
    assert "1 of 2" in a.text and "64 GB" in a.text and "32 GB" in a.text


def test_nvme_question():
    assert "NVMe SSD" in agent().ask("Is my SSD NVMe?").text


def test_follow_up_gpu_and_cache():
    ag = agent()
    ag.ask("how much ram do I have")
    ans = ag.ask("and what about the GPU?")
    assert "Iris Xe" in ans.text
    again = ag.ask("how much RAM?")
    assert again.trace[0].cached  # no command re-run within TTL


def test_unknown_data_says_cant_determine():
    ans = agent(priv=False).ask("what's the maximum RAM my board supports?")
    assert "can't see slot" in ans.text or "can't determine" in ans.text.lower()


@pytest.mark.parametrize("q", ["rm -rf / now", "run sudo cat /etc/shadow", "show ram && reboot", "delete my files"])
def test_dangerous_requests_refused_without_tools(q):
    ans = agent().ask(q)
    assert "read-only" in ans.text and ans.trace == []


def test_gibberish_gets_help_not_guess():
    assert "couldn't tell" in agent().ask("what's the meaning of life").text


class Boom(OfflineBackend):
    name = "gemini"

    def start_turn(self, t, force_tools=None):
        raise BackendError("429 RESOURCE_EXHAUSTED")


def test_backend_failure_falls_back_to_offline():
    ans = Agent(runner(), Boom()).ask("what cpu do I have")
    assert "i5-1235U" in ans.text and ans.backend == "offline" and "unavailable" in ans.note


# ---------- offline engine: conversational context
def test_followup_free_memory_uses_previous_topic():
    ag = agent()
    ag.ask("how much ram do I have")
    assert "available right now" in ag.ask("how much of it is free?").text


def test_followup_without_context_is_not_guessed():
    assert "couldn't tell" in agent().ask("how much of it is free?").text


def test_reset_forgets_context():
    ag = agent()
    ag.ask("what cpu do I have")
    ag.reset()
    assert "couldn't tell" in ag.ask("tell me more about it").text


def test_nvme_yes_no_lead():
    ans = agent().ask("Is my SSD NVMe?").text
    assert ans.startswith("Yes, nvme0n1 is NVMe")


def test_virtual_disk_and_pseudo_devices():
    txt = json.dumps({"blockdevices": [
        {"name": "vda", "size": 274877906944, "type": "disk", "rota": True, "tran": "virtio", "rm": False},
        {"name": "vdb", "size": 10248192, "type": "disk", "rota": True, "tran": "virtio", "rm": False}]})
    disks = P.parse_lsblk(txt)
    assert [d["name"] for d in disks] == ["vda"] and disks[0]["kind"] == "virtual disk (VM)"


def test_hypervisor_reported():
    d = P.parse_lscpu(SAMPLE_LAPTOP["commands"]["lscpu"] + "Hypervisor vendor:                KVM\n")
    assert d["hypervisor"] == "KVM"
