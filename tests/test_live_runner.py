"""Exercises the REAL subprocess / sudo code path using stub binaries in a temp 'trusted dir'.
No root and no special hardware needed, so this also runs in CI."""
import os
import pytest

from hwassist import executor
from hwassist.executor import ExecutionFailed, LiveRunner, PermissionNeeded, ToolUnavailable
from hwassist.fixtures import SAMPLE_LAPTOP
from hwassist.tools import execute_tool


@pytest.fixture
def stubs(tmp_path, monkeypatch):
    d = tmp_path / "bin"
    d.mkdir()
    monkeypatch.setattr(executor, "TRUSTED_DIRS", (str(d),))

    def make(name, body):
        p = d / name
        p.write_text("#!/bin/sh\n" + body + "\n")
        p.chmod(0o755)
        return p

    def make_output(name, text, check=""):
        f = tmp_path / (name + ".out")
        f.write_text(text)
        return make(name, f'{check}\ncat "{f}"')

    make.output = make_output
    make.dir = d
    return make


def test_lspci_through_real_subprocess(stubs):
    stubs.output("lspci", SAMPLE_LAPTOP["commands"]["lspci"], check='[ "$1" = "-mm" ] && [ $# -eq 1 ] || exit 7')
    r = execute_tool(LiveRunner(), "get_gpu_info")
    assert r["ok"] and "Iris Xe" in r["data"]["gpus"][0]["device"]


def test_privileged_goes_through_sudo_n_with_exact_argv(stubs, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    stubs("sudo", '[ "$1" = "-n" ] || exit 9\nshift\nexec "$@"')
    stubs.output("dmidecode", SAMPLE_LAPTOP["commands"]["dmidecode_memory"], check='[ "$1 $2" = "-t memory" ] && [ $# -eq 2 ] || exit 8')
    r = execute_tool(LiveRunner(), "get_memory_info")
    assert r["ok"] and r["data"]["upgrade"]["board_max_human"] == "64 GB"


def test_sudo_rule_missing_is_permission_needed_not_a_crash(stubs, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    stubs("sudo", 'echo "sudo: a password is required" >&2; exit 1')
    stubs.output("dmidecode", "x")
    stubs.output("free", SAMPLE_LAPTOP["commands"]["free"])
    with pytest.raises(PermissionNeeded):
        LiveRunner().run("dmidecode_memory")
    r = execute_tool(LiveRunner(), "get_memory_info")
    assert r["ok"] and "needs root" in r["data"]["slot_and_capacity_data"] and "physical" not in r["data"]


def test_no_sudo_binary_when_not_root(stubs, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    stubs.output("dmidecode", "x")
    with pytest.raises(PermissionNeeded):
        LiveRunner().run("dmidecode_memory")


def test_timeout_is_reported(stubs, monkeypatch):
    monkeypatch.setattr(executor, "TIMEOUT_S", 0.3)
    stubs("lscpu", "sleep 5")
    with pytest.raises(ExecutionFailed, match="timed out"):
        LiveRunner().run("lscpu")


def test_nonzero_exit_is_reported(stubs):
    stubs("lscpu", "exit 3")
    with pytest.raises(ExecutionFailed):
        LiveRunner().run("lscpu")


def test_missing_binary(stubs):
    with pytest.raises(ToolUnavailable, match="not installed"):
        LiveRunner().run("lspci")


def test_environment_is_scrubbed(stubs, monkeypatch):
    monkeypatch.setenv("SECRET_TOKEN", "hunter2")
    stubs("lscpu", 'echo "LC_ALL=$LC_ALL SECRET=${SECRET_TOKEN:-none} HOME=${HOME:-none}"')
    assert LiveRunner().run("lscpu").strip() == "LC_ALL=C SECRET=none HOME=none"


def test_binaries_outside_trusted_dirs_are_never_used(stubs, tmp_path, monkeypatch):
    evil = tmp_path / "evil"
    evil.mkdir()
    (evil / "lscpu").write_text("#!/bin/sh\necho pwned\n")
    (evil / "lscpu").chmod(0o755)
    monkeypatch.setenv("PATH", str(evil))
    with pytest.raises(ToolUnavailable):
        LiveRunner().run("lscpu")  # stub dir has no lscpu, and $PATH is ignored


def test_real_machine_smoke():
    """Real lscpu/free/lsblk on whatever machine runs the tests (skips if absent)."""
    r = LiveRunner()
    if not (r.available("free") and r.available("lscpu")):
        pytest.skip("no procps/util-linux")
    assert execute_tool(r, "get_memory_info")["ok"]
    assert execute_tool(r, "get_cpu_info")["ok"]


def test_oversized_output_is_an_error_not_silently_truncated(stubs):
    stubs("lscpu", "head -c 3000000 /dev/zero | tr '\\0' a")
    with pytest.raises(ExecutionFailed, match="more than"):
        LiveRunner().run("lscpu")
    r = execute_tool(LiveRunner(), "get_cpu_info")  # falls back to /proc/cpuinfo or reports an error: never crashes
    assert "ok" in r
