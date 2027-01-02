"""GRAPHIFY_REBUILD_MEMORY_LIMIT_MB and the lowered priority of hook rebuilds (#6155).

Every check runs in a subprocess: a limit set on the pytest process would stay
there for the rest of the run.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_ENV = "GRAPHIFY_REBUILD_MEMORY_LIMIT_MB"
_REPO = Path(__file__).resolve().parents[1]
_APPLY = "from graphify.watch import _apply_resource_limits\n_apply_resource_limits()\n"
# Commits 1 GiB in one call, over the 512 MB cap the tests set.
_ALLOCATE = (
    "try:\n"
    "    block = bytearray(1024 * 1024 * 1024)\n"
    "    print('allocated')\n"
    "except MemoryError:\n"
    "    print('MemoryError')\n"
)
_PRIORITY = (
    "import ctypes\n"
    "from ctypes import wintypes\n"
    "k = ctypes.WinDLL('kernel32')\n"
    "k.GetCurrentProcess.restype = wintypes.HANDLE\n"
    "k.GetPriorityClass.argtypes = [wintypes.HANDLE]\n"
    "print(hex(k.GetPriorityClass(k.GetCurrentProcess())))\n"
)
_BELOW_NORMAL = "0x4000"

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Job Objects are Windows-only")


def _run(code: str, limit: str | None) -> subprocess.CompletedProcess[str]:
    # PYTHONHOME, PYTHONWARNINGS and the like would change how the child starts.
    env = {k: v for k, v in os.environ.items() if k != _ENV and not k.startswith("PYTHON")}
    env["PYTHONPATH"] = str(_REPO)
    if limit is not None:
        env[_ENV] = limit
    result = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr
    return result


def test_malformed_limit_is_reported_and_not_fatal():
    result = _run(_APPLY + "print('ran')", "512MB")
    assert result.stdout.split() == ["ran"]
    assert f"{_ENV}='512MB'" in result.stderr


@pytest.mark.parametrize("limit", [None, "", "4096"])
def test_usable_or_unset_limit_is_silent(limit):
    assert _run(_APPLY, limit).stderr == ""


@windows_only
def test_windows_memory_cap_stops_an_allocation_over_it():
    assert _run(_APPLY + _ALLOCATE, "512").stdout.split() == ["MemoryError"]


@windows_only
def test_windows_memory_cap_reaches_child_processes():
    child = f"import subprocess, sys\nsubprocess.run([sys.executable, '-c', {_ALLOCATE!r}], check=True)"
    assert _run(_APPLY + child, "512").stdout.split() == ["MemoryError"]


@windows_only
def test_windows_child_processes_end_with_the_rebuild():
    # The child holds the captured stdout open, so a survivor gets to print.
    child = "import time; time.sleep(20); print('survived')"
    spawn = f"import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', {child!r}])\nprint('parent')"
    assert _run(_APPLY + spawn, None).stdout.split() == ["parent"]


@windows_only
def test_windows_priority_is_lowered_without_a_cap():
    assert _run(_APPLY + _PRIORITY + _ALLOCATE, None).stdout.split() == [_BELOW_NORMAL, "allocated"]


@windows_only
@pytest.mark.parametrize("limit", ["0", "-1"])
def test_windows_non_positive_limit_is_reported_and_keeps_the_priority(limit):
    result = _run(_APPLY + _PRIORITY, limit)
    assert result.stdout.split() == [_BELOW_NORMAL]
    assert f"{_ENV}='{limit}'" in result.stderr


@windows_only
def test_windows_refused_cap_is_reported_and_not_fatal():
    code = (
        "import graphify.watch as w\n"
        "w._apply_windows_job_limits = lambda limit: False\n"
        "w._apply_resource_limits()\nprint('ran')"
    )
    result = _run(code, "512")
    assert result.stdout.split() == ["ran"]
    assert "without a memory cap" in result.stderr
