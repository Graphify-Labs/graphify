"""#5867: _run_rg must keep hits whose path contains a colon.

Extra path cases on top of #5863 (33a7db70), which fixed this with rg --null.
The backslash drive path and a colon in a file name are covered there.

rg prints "<path>:<line>:<text>". Splitting at the first colon breaks when the
path has one: a Windows drive letter (C:\\...) or a colon in a POSIX directory name.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from graphify import terse

CALLER = "def caller():\n    target()\n"


@pytest.mark.skipif(shutil.which("rg") is None, reason="needs ripgrep")
@pytest.mark.skipif(sys.platform == "win32", reason="':' is not allowed in Windows file names")
def test_real_rg_hit_under_a_directory_with_a_colon(tmp_path):
    root = (tmp_path / "a:b").resolve()
    root.mkdir()
    (root / "example.py").write_text(CALLER, encoding="utf-8")

    assert terse._run_rg("target", root, "*.py") == [("example.py", 2, "target()")]


def _fake_rg(path: str, line: int, text: str):
    """Stand-in for subprocess.run that prints one match the way real rg does
    for the flags it was given (plain, --null or --json), so the test doesn't
    care which output format the fix picks."""
    def run(cmd, **kwargs):
        if "--json" in cmd:
            out = json.dumps({"type": "match", "data": {
                "path": {"text": path}, "line_number": line,
                "lines": {"text": text + "\n"}}}) + "\n"
        elif "--null" in cmd or "-0" in cmd:
            out = f"{path}\0{line}:{text}\n"
        else:
            out = f"{path}:{line}:{text}\n"
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
    return run


@pytest.mark.parametrize("path", [
    "C:/proj/example.py",       # Windows, forward slashes
    "/srv/a:b/example.py",      # colon in a directory name: hit was dropped
    "/srv/a:2",                 # name ending ":<digits>": was read as file /srv/a, line 2
])
def test_rg_hit_is_kept_with_its_own_path_and_line(monkeypatch, path):
    monkeypatch.setattr(terse.shutil, "which", lambda _: "rg")
    monkeypatch.setattr(terse.subprocess, "run", _fake_rg(path, 2, "    target()"))

    hits = terse._run_rg("target", Path("/nowhere"), "*.py")

    assert len(hits) == 1
    file, line, text = hits[0]
    assert file == path.replace("\\", "/")   # outside root: kept as given, slashes normalised
    assert (line, text) == (2, "target()")


def _write(root: Path, rel: str, body: str) -> None:
    f = root / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(body, encoding="utf-8")


@pytest.mark.skipif(shutil.which("rg") is None, reason="needs ripgrep")
@pytest.mark.skipif(sys.platform == "win32", reason="':' is not allowed in Windows file names")
def test_real_rg_hit_under_a_colon_subdirectory_of_the_root(tmp_path):
    # The colon is below the root, so hiding the root's own path is not enough.
    root = (tmp_path / "plain").resolve()
    _write(root, "a:b/x.py", CALLER)

    assert terse._run_rg("target", root, "*.py") == [("a:b/x.py", 2, "target()")]


@pytest.mark.skipif(shutil.which("rg") is None, reason="needs ripgrep")
def test_real_rg_keeps_colon_digits_in_the_matched_text(tmp_path):
    # ":2:" inside the code must not be read as the line-number separator.
    root = (tmp_path / "plain").resolve()
    _write(root, "x.py", "def caller():\n    target(x[1:2:3])\n")

    assert terse._run_rg("target", root, "*.py") == [("x.py", 2, "target(x[1:2:3])")]


@pytest.mark.skipif(shutil.which("rg") is None, reason="needs ripgrep")
def test_real_rg_plain_project_path_is_relative_to_root(tmp_path):
    root = (tmp_path / "plain").resolve()
    _write(root, "pkg/x.py", CALLER)

    assert terse._run_rg("target", root, "*.py") == [("pkg/x.py", 2, "target()")]
