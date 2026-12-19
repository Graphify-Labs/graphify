"""Windows rebuild resource limits (#6155): Job Object caps what `resource` cannot.

POSIX rebuilds get RLIMIT_AS + os.nice(10) from _apply_resource_limits; on
Windows neither API exists, so GRAPHIFY_REBUILD_MEMORY_LIMIT_MB and the
lowered priority silently did nothing. The Windows path puts the process in
its own Job Object (ctypes only): PROCESS_MEMORY cap, BELOW_NORMAL priority
class, KILL_ON_JOB_CLOSE so pool workers die with the rebuild process.

Apply-and-allocate checks run in a subprocess: a process memory cap must
never be set on the pytest process itself.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object semantics")

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_child(code: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=120, cwd=REPO_ROOT,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
    )


def test_extended_limit_info_carries_cap_and_priority():
    from graphify.watch import (
        _BELOW_NORMAL_PRIORITY_CLASS,
        _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        _JOB_OBJECT_LIMIT_PRIORITY_CLASS,
        _JOB_OBJECT_LIMIT_PROCESS_MEMORY,
        _windows_extended_limit_info,
    )

    info = _windows_extended_limit_info(128)
    flags = info.BasicLimitInformation.LimitFlags
    assert flags & _JOB_OBJECT_LIMIT_PROCESS_MEMORY
    assert flags & _JOB_OBJECT_LIMIT_PRIORITY_CLASS
    assert flags & _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    assert info.ProcessMemoryLimit == 128 * 1024 * 1024
    assert info.BasicLimitInformation.PriorityClass == _BELOW_NORMAL_PRIORITY_CLASS

    uncapped = _windows_extended_limit_info(None)
    assert not uncapped.BasicLimitInformation.LimitFlags & _JOB_OBJECT_LIMIT_PROCESS_MEMORY
    assert uncapped.ProcessMemoryLimit == 0
    # Priority still applies without a memory cap (the os.nice(10) counterpart).
    assert uncapped.BasicLimitInformation.PriorityClass == _BELOW_NORMAL_PRIORITY_CLASS


def test_windows_memory_cap_fails_allocations_past_the_limit():
    child = _run_child(
        "from graphify.watch import _apply_windows_resource_limits\n"
        "assert _apply_windows_resource_limits(128)\n"
        "try:\n"
        "    block = bytearray(512 * 1024 * 1024)\n"
        "    print('ALLOCATED', len(block))\n"
        "except MemoryError:\n"
        "    print('MEMORY_ERROR')\n"
    )
    assert child.returncode == 0, child.stderr
    assert "MEMORY_ERROR" in child.stdout


def test_windows_priority_class_is_below_normal_without_a_cap():
    child = _run_child(
        "import ctypes\n"
        "from graphify.watch import _apply_windows_resource_limits\n"
        "assert _apply_windows_resource_limits(None)\n"
        "k = ctypes.windll.kernel32\n"
        "k.GetCurrentProcess.restype = ctypes.c_void_p\n"
        "k.GetPriorityClass.argtypes = [ctypes.c_void_p]\n"
        "print(hex(k.GetPriorityClass(k.GetCurrentProcess())))\n"
    )
    assert child.returncode == 0, child.stderr
    assert "0x4000" in child.stdout  # BELOW_NORMAL_PRIORITY_CLASS


def test_apply_resource_limits_warns_on_malformed_memory_value():
    child = _run_child(
        "import os\n"
        "os.environ['GRAPHIFY_REBUILD_MEMORY_LIMIT_MB'] = '512MB'\n"
        "from graphify.watch import _apply_resource_limits\n"
        "_apply_resource_limits()\n"
        "print('DONE')\n"
    )
    assert child.returncode == 0, child.stderr
    assert "DONE" in child.stdout
    assert "512MB" in child.stderr
    assert "no memory cap" in child.stderr


def test_apply_resource_limits_reads_the_env_var_on_windows():
    child_code = (
        "import os\n"
        "os.environ['GRAPHIFY_REBUILD_MEMORY_LIMIT_MB'] = '128'\n"
        "from graphify.watch import _apply_resource_limits\n"
        "_apply_resource_limits()\n"
        "try:\n"
        "    block = bytearray(512 * 1024 * 1024)\n"
        "    print('ALLOCATED', len(block))\n"
        "except MemoryError:\n"
        "    print('MEMORY_ERROR')\n"
    )
    child = _run_child(child_code)
    assert child.returncode == 0, child.stderr
    assert "MEMORY_ERROR" in child.stdout
