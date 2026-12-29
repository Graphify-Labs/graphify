"""Deleting a file must leave the same graph as a full build, without an import to follow.

A Kotlin class is used from its own package without an import, a Ruby constant
from anywhere. The build binds such a reference to the definition in another
file. When that file was deleted, the unchanged referrer was not re-extracted,
so its edge was pruned with the definition and the stub a full build leaves
never came back. #6276 fixed this for SQL.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from graphify.watch import _rebuild_code

_KT_A = "package app\n\nclass A {\n    fun go(): Int = 1\n}\n"
_KT_B = "package app\n\nimport lib.K\n\nclass B : K() {\n    fun use(a: A) = a.go()\n}\n"
_JAVA_A = "package app;\npublic class A { public int go() { return 1; } }\n"
_JAVA_B = "package app;\npublic class B { public int use(A a) { return a.go(); } }\n"
_RB_A = "class A\n  def go\n    1\n  end\nend\n"
_RB_B = "class B < A\n  def use\n    A.new.go\n  end\nend\n"
_JL_A = "struct A\n  x::Int\nend\n"

# case -> files; the first one is deleted. Besides A, some referrers use K from a
# file that stays: re-extracting them must not lose that.
_CASES = {
    "kotlin": {
        "A.kt": _KT_A, "B.kt": _KT_B,
        "lib/K.kt": "package lib\n\nopen class K {\n    fun run() = 2\n}\n",
    },
    "kotlin-moved": {"A.kt": _KT_A, "B.kt": _KT_B, "C.kt": "package app\n\nclass C\n"},
    "kotlin-uses-java": {"A.java": _JAVA_A, "B.kt": "package app\n\nclass B {\n    fun use(a: A) = a.go()\n}\n"},
    "java-uses-kotlin": {"A.kt": _KT_A, "B.java": _JAVA_B},
    "scala": {
        "A.scala": "package app\nclass A {\n  def go(): Int = 1\n}\n",
        "K.scala": "package app\nclass K {\n  def run(): Int = 2\n}\n",
        "B.scala": "package app\nclass B extends K {\n  def use(a: A): Int = a.go()\n}\n",
    },
    "swift": {
        "A.swift": "class A {\n    func go() -> Int { return 1 }\n}\n",
        "K.swift": "class K {\n    func run() -> Int { return 2 }\n}\n",
        "B.swift": "class B: K {\n    func use(a: A) -> Int { return a.go() }\n}\n",
    },
    "ruby": {"a.rb": _RB_A, "b.rb": _RB_B},
    "ruby-two-definitions": {"other/a.rb": _RB_A, "a.rb": _RB_A, "b.rb": _RB_B},
    "julia": {"a.jl": _JL_A, "b.jl": "struct B\n  a::A\nend\n"},
    # Both name each other, and the graph keeps one link for the two.
    "julia-mutual": {"a.jl": "struct A\n  b::B\nend\n", "b.jl": "struct B\n  a::A\nend\n"},
    "powershell": {
        "A.ps1": "class A {\n  [int] Go() { return 1 }\n}\n",
        "K.ps1": "class K {\n  [int] Run() { return 2 }\n}\n",
        "B.ps1": "class B : K {\n  [int] Use([A]$a) { return $a.Go() }\n}\n",
    },
}


def _write(root: Path, files: "dict[str, str]") -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _shape(root: Path) -> "tuple[set[str], set[tuple[str, str, str, str]]]":
    graph = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    edges = {
        (e["source"], e["target"], e["relation"], e.get("confidence", ""))
        for e in graph.get("links", graph.get("edges", []))
    }
    return {n["id"] for n in graph["nodes"]}, edges


def _full_build(root: Path, copy: Path) -> "tuple[set[str], set[tuple[str, str, str, str]]]":
    shutil.copytree(root, copy, ignore=shutil.ignore_patterns("graphify-out"))
    assert _rebuild_code(copy, acquire_lock=False) is True
    return _shape(copy)


@pytest.mark.parametrize("case", sorted(_CASES))
def test_update_after_deleting_a_definition_matches_a_full_build(tmp_path: Path, case: str) -> None:
    root = tmp_path / "corpus"
    files = _CASES[case]
    _write(root, files)
    assert _rebuild_code(root, acquire_lock=False) is True

    deleted = next(iter(files))
    (root / deleted).unlink()
    if case == "kotlin-moved":
        _write(root, {"New.kt": files[deleted]})
    assert _rebuild_code(root, incremental=True, acquire_lock=False) is True
    assert _shape(root) == _full_build(root, tmp_path / "full")


def test_extract_after_deleting_a_definition_keeps_the_reference(tmp_path: Path) -> None:
    root = tmp_path / "corpus"
    _write(root, _CASES["kotlin"])
    env = {k: v for k, v in os.environ.items() if not k.startswith("GRAPHIFY_") and not k.endswith("_API_KEY")}
    command = [sys.executable, "-m", "graphify", "extract", ".", "--code-only", "--no-cluster"]
    for delete in (False, True):
        if delete:
            (root / "A.kt").unlink()
        result = subprocess.run(
            command, cwd=root, capture_output=True, text=True, env={**env, "GRAPHIFY_BACKEND": "none"},
        )
        assert result.returncode == 0, result.stderr
    assert _shape(root)[1] == _full_build(root, tmp_path / "full")[1]


@pytest.mark.parametrize("files", [
    {
        "A.cs": "namespace App;\npublic class A { }\n",
        "lib/K.cs": "namespace Lib;\npublic class K { }\n",
        "B.cs": "using Lib;\nnamespace App;\npublic class B : K { public void Use(A a) { } }\n",
    },
    {
        "A.php": "<?php\nnamespace App;\nclass A { }\n",
        "lib/K.php": "<?php\nnamespace Lib;\nclass K { }\n",
        "B.php": "<?php\nnamespace App;\nuse Lib\\K;\nclass B extends K { public function use1(A $a) { } }\n",
    },
], ids=["csharp", "php"])
def test_other_links_survive_where_a_lone_file_resolves_less(tmp_path: Path, files: "dict[str, str]") -> None:
    """C# and PHP lose links to unchanged files when one file is re-extracted, so they are left alone."""
    _write(tmp_path, files)
    assert _rebuild_code(tmp_path, acquire_lock=False) is True
    before = _shape(tmp_path)[1]
    deleted = next(iter(files))
    (tmp_path / deleted).unlink()
    assert _rebuild_code(tmp_path, incremental=True, acquire_lock=False) is True
    nodes, after = _shape(tmp_path)
    assert after == {e for e in before if e[0] in nodes and e[1] in nodes}
