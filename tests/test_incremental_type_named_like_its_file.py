"""A reference to class ``K`` must not land on the file ``K.rb`` after an update.

Right under the scan root, the node of ``K.rb`` and the unresolved name ``K`` both
have the id ``k``. A full build extracts the two files together and salts the ids
apart. An incremental run extracts only the file that names ``K``, so nothing
collided and the reference stayed on the unchanged file's node.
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

# case -> suffix, the file defining K, and a file whose {name} uses it
_CASES = {
    "cpp": (".hpp", "class K {};\n", '#include "K.hpp"\nclass {name} : public K {{}};\n'),
    "go": (".go", "package p\n\ntype K struct{}\n", "package p\n\ntype {name} struct {{ k K }}\n"),
    "groovy": (".groovy", "class K {\n}\n", "class {name} extends K {{\n}}\n"),
    "julia": (".jl", "struct K\n  x::Int\nend\n", "struct {name}\n  k::K\nend\n"),
    "php": (".php", "<?php\nclass K {\n}\n", "<?php\nrequire 'K.php';\nclass {name} extends K {{\n}}\n"),
    "powershell": (".ps1", "class K {\n}\n", "class {name} : K {{\n}}\n"),
    "python": (".py", "class K:\n    pass\n", "from K import *\n\n\nclass {name}(K):\n    pass\n"),
    "ruby": (".rb", "class K\nend\n", "class {name} < K\nend\n"),
    "rust": (".rs", "pub struct K;\n", "use crate::K::K;\npub struct {name} {{ k: K }}\n"),
    "scala": (".scala", "class K {\n}\n", "class {name} extends K {{\n}}\n"),
    "sql": (
        ".sql", "CREATE TABLE K (id INT PRIMARY KEY);\n",
        "CREATE TABLE {name} (id INT PRIMARY KEY, k INT REFERENCES K(id));\n",
    ),
    "swift-base": (".swift", "class K {\n}\n", "class {name}: K {{\n}}\n"),
    "swift-field": (".swift", "class K {\n}\n", "class {name} {{\n  var k: K\n}}\n"),
}


def _write(root: Path, files: "dict[str, str]") -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def _shape(root: Path) -> "tuple[list, set]":
    """Nodes and edges by label and file: which ids get salted depends on the batch."""
    graph = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    names = {n["id"]: (n.get("label"), n.get("source_file") or "") for n in graph["nodes"]}
    edges = {
        (names[e["source"]], e["relation"], names[e["target"]])
        for e in graph.get("links", graph.get("edges", []))
    }
    return sorted(names.values()), edges


def _full_build(root: Path, copy: Path) -> "tuple[list, set]":
    shutil.copytree(root, copy, ignore=shutil.ignore_patterns("graphify-out"))
    assert _rebuild_code(copy, acquire_lock=False) is True
    return _shape(copy)


def _update(root: Path, files: "dict[str, str]") -> None:
    _write(root, files)
    assert _rebuild_code(root, incremental=True, acquire_lock=False) is True


# A base class placeholder records no origin file in these, so two files share one.
_SHARED = ("groovy", "php", "swift-base")


@pytest.mark.parametrize(
    ("case", "names"), [*((c, "B") for c in sorted(_CASES)), *((c, "BC") for c in _SHARED)],
)
def test_new_files_reference_the_type_and_not_its_file(tmp_path: Path, case: str, names: str) -> None:
    suffix, definition, user = _CASES[case]
    root = tmp_path / "corpus"
    _write(root, {f"K{suffix}": definition})
    assert _rebuild_code(root, acquire_lock=False) is True

    _update(root, {f"{name}{suffix}": user.format(name=name) for name in names})
    shape = _shape(root)
    assert {source for source, _, target in shape[1] if target == ("K", f"K{suffix}")} >= {
        (name, f"{name}{suffix}") for name in names
    }
    assert shape == _full_build(root, tmp_path / "full")


def test_editing_the_type_and_then_its_user_keeps_the_reference(tmp_path: Path) -> None:
    _, definition, user = _CASES["ruby"]
    root = tmp_path / "corpus"
    _write(root, {"K.rb": definition, "B.rb": user.format(name="B")})
    assert _rebuild_code(root, acquire_lock=False) is True
    before = _shape(root)

    _update(root, {"K.rb": definition + "# edited\n"})
    _update(root, {"B.rb": user.format(name="B") + "# edited\n"})
    assert _shape(root) == before


def test_a_name_with_two_definitions_stays_a_placeholder(tmp_path: Path) -> None:
    root = tmp_path / "corpus"
    _write(root, {"K.rb": "class K\nend\n", "lib/other.rb": "class K\nend\n"})
    assert _rebuild_code(root, acquire_lock=False) is True

    _update(root, {"B.rb": "class B < K\nend\n"})
    assert (("B", "B.rb"), "inherits", ("K", "")) in _shape(root)[1]
    assert _shape(root) == _full_build(root, tmp_path / "full")


@pytest.mark.parametrize("case", _SHARED)
def test_another_user_of_an_undefined_base_class_shares_its_placeholder(tmp_path: Path, case: str) -> None:
    suffix, definition, user = _CASES[case]
    root = tmp_path / "corpus"
    _write(root, {f"K{suffix}": definition.replace("K", "Other"), f"B{suffix}": user.format(name="B")})
    assert _rebuild_code(root, acquire_lock=False) is True

    _update(root, {f"C{suffix}": user.format(name="C")})
    assert _shape(root) == _full_build(root, tmp_path / "full")


def test_two_files_with_the_same_path_id(tmp_path: Path) -> None:
    """``foo-bar.rb`` and ``foo_bar.rb`` need a hash in their ids to be told apart."""
    root = tmp_path / "corpus"
    _write(root, {
        "foo-bar.rb": "class One\nend\n", "foo_bar.rb": "class Two\nend\n", "B.rb": "class B < Foo_bar\nend\n",
    })
    assert _rebuild_code(root, acquire_lock=False) is True

    _update(root, {"B.rb": "class B < Foo_bar\nend\n# edited\n"})
    (root / "foo-bar.rb").unlink()
    _update(root, {})
    assert (("B", "B.rb"), "inherits", ("Foo_bar", "")) in _shape(root)[1]
    assert _shape(root) == _full_build(root, tmp_path / "full")


def test_an_id_that_only_looks_salted_takes_no_other_id(tmp_path: Path) -> None:
    """The class ``Rb_base`` in ``K.rb`` is ``k_rb_base``, like a salted ``base``."""
    root = tmp_path / "corpus"
    _write(root, {"K.rb": "class Rb_base\nend\n"})
    assert _rebuild_code(root, acquire_lock=False) is True

    _update(root, {"B.rb": "class B < Base\nend\n"})
    graph = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    assert [e["target"] for e in graph["links"] if e["relation"] == "inherits"] == ["base"]


def test_a_base_class_no_file_defines_keeps_its_id(tmp_path: Path) -> None:
    root = tmp_path / "corpus"
    field = "class {name} {{\n  var v: Base\n}}\n"
    _write(root, {"A.swift": field.format(name="A"), "C.swift": field.format(name="C")})
    assert _rebuild_code(root, acquire_lock=False) is True

    _update(root, {"B.swift": "class B: Base {\n}\n"})
    graph = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    assert [e["target"] for e in graph["links"] if e["relation"] == "inherits"] == ["base"]


def test_extract_references_the_type_and_not_its_file(tmp_path: Path) -> None:
    root = tmp_path / "corpus"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GRAPHIFY_") and not k.endswith("_API_KEY")}
    command = [sys.executable, "-m", "graphify", "extract", ".", "--code-only", "--no-cluster"]
    for files in ({"K.rb": "class K\nend\n"}, {"B.rb": "class B < K\nend\n"}):
        _write(root, files)
        result = subprocess.run(
            command, cwd=root, capture_output=True, text=True, env={**env, "GRAPHIFY_BACKEND": "none"},
        )
        assert result.returncode == 0, result.stderr
    assert _shape(root) == _full_build(root, tmp_path / "full")
