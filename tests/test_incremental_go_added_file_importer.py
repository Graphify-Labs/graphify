"""A Go importer must link to a file added to the package it imports.

A full build points ``import "ex/p"`` at every file of the package. Adding
``p/z.go`` therefore gives an unchanged ``main.go`` a new ``imports_from``
edge. An incremental run did not re-extract ``main.go``, so it never linked to
the new file.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from graphify.watch import _go_added_file_importers

_COMMANDS = {
    "update": ["update", "."],
    "extract": ["extract", ".", "--code-only", "--no-cluster"],
}


def _run(project: Path, command: str) -> None:
    # No ambient GRAPHIFY_* setting (GRAPHIFY_FORCE would turn the incremental
    # run into a full build) and no LLM credentials.
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith("GRAPHIFY_") and not k.endswith("_API_KEY")
    }
    env["GRAPHIFY_BACKEND"] = "none"
    result = subprocess.run(
        [sys.executable, "-m", "graphify", *_COMMANDS[command]],
        cwd=project, capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stderr


def _graph(project: Path) -> dict:
    return json.loads((project / "graphify-out" / "graph.json").read_text(encoding="utf-8"))


def _shape(project: Path, command: str) -> tuple[set[str], set[tuple[str, str, str, str]]]:
    graph = _graph(project)
    edges = {
        (e["source"], e["target"], e["relation"], e.get("confidence", ""))
        for e in graph.get("links", graph.get("edges", []))
    }
    nodes = {n["id"] for n in graph["nodes"]}
    if command == "extract":
        # A repeated `graphify extract` keeps a sourceless stub nothing references
        # any more (#5726); that is not what these tests are about.
        linked = {end for s, t, _, _ in edges for end in (s, t)}
        nodes -= {
            n["id"] for n in graph["nodes"]
            if not n.get("source_file") and n["id"] not in linked
        }
    return nodes, edges


def _write(root: Path, files: "dict[str, str]") -> None:
    for rel, text in files.items():
        path = root.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _check(tmp_path: Path, command: str, before: dict, steps: "list[dict]", wanted: "set[tuple[str, str, str]]") -> None:
    """Run ``steps`` incrementally and compare the result with a full build."""
    project = tmp_path / "incremental"
    _write(project, before)
    _run(project, command)
    final = dict(before)
    for step in steps:
        for rel, text in step.items():
            if text is None:
                (project / rel).unlink()
                del final[rel]
        changed = {rel: text for rel, text in step.items() if text is not None}
        _write(project, changed)
        final.update(changed)
        _run(project, command)

    full = tmp_path / "full"
    _write(full, final)
    _run(full, command)
    nodes, edges = _shape(full, command)
    # The full build must hold the edge under test, or a fixture that does not
    # parse would compare two empty graphs.
    assert wanted <= {(s, t, r) for s, t, r, _ in edges}
    assert _shape(project, command) == (nodes, edges)


_MOD = "module ex\n\ngo 1.21\n"
_MAIN = 'package main\n\nimport "ex/p"\n\nfunc main() {\n\tp.F()\n}\n'
_F = "func F() int { return 1 }\n"
_G = "func G() int { return 2 }\n"
_H = "func H() int { return 3 }\n"
_T = "type T struct{}\n"
_M = "func (t T) M() int { return 1 }\n"
_BASE = {"go.mod": _MOD, "main.go": _MAIN}


def _p(*decls: str) -> str:
    return "package p\n\n" + "\n".join(decls)


_CASES = {
    "func-to-new-file": (
        {**_BASE, "p/a.go": _p(_F, _G)},
        [{"p/a.go": _p(_G), "p/f.go": _p(_F)}],
        {("main_main", "p_f_f", "calls"), ("main", "p_f", "imports_from")},
    ),
    "method-to-new-file": (
        {
            "go.mod": _MOD,
            "main.go": 'package main\n\nimport "ex/p"\n\nfunc main() {\n\tvar t p.T\n\tt.M()\n}\n',
            "p/a.go": _p(_T, _M),
        },
        [{"p/a.go": _p(_T), "p/m.go": _p(_M)}],
        {("main", "p_m", "imports_from")},
    ),
    "package-file-renamed": (
        {**_BASE, "p/a.go": _p(_F)},
        [{"p/a.go": None, "p/f.go": _p(_F)}],
        {("main", "p_f", "imports_from"), ("main_main", "p_f_f", "calls")},
    ),
    "unrelated-file-added": (
        {**_BASE, "p/a.go": _p(_F)},
        [{"p/z.go": _p(_H)}],
        {("main", "p_z", "imports_from"), ("main_main", "p_a_f", "calls")},
    ),
}


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("case", sorted(_CASES))
def test_importer_matches_a_full_build(tmp_path, case, command):
    before, steps, wanted = _CASES[case]
    _check(tmp_path, command, before, steps, wanted)


def _partners(tmp_path: Path, nodes: list, edges: list, changed: "list[str]") -> "set[str]":
    files = sorted(p for p in tmp_path.rglob("*") if p.is_file())
    got = _go_added_file_importers(
        [tmp_path / rel for rel in changed], files, nodes, edges,
        lambda sf: str(tmp_path / sf) if sf else None,
        set(),
    )
    return {p.relative_to(tmp_path).as_posix() for p in got}


def _go_graph(tmp_path: Path) -> "tuple[list, list]":
    """``main.go`` calls ``p.F``, ``other.go`` imports ``p`` but uses only ``p.G``."""
    _write(tmp_path, {
        **_BASE, "p/a.go": _p(_F, _G),
        "other.go": 'package main\n\nimport "ex/p"\n\nfunc other() {\n\tp.G()\n}\n',
    })
    nodes = [
        {"id": nid, "label": label, "source_file": sf, "_origin": "ast"}
        for nid, label, sf in (
            ("main", "main.go", "main.go"), ("main_main", "main()", "main.go"),
            ("other", "other.go", "other.go"), ("other_other", "other()", "other.go"),
            ("p_a", "a.go", "p/a.go"), ("p_a_f", "F()", "p/a.go"), ("p_a_g", "G()", "p/a.go"),
        )
    ]
    edges = [
        {"source": s, "target": t, "relation": r, "source_file": sf, "_origin": "ast"}
        for s, t, r, sf in (
            ("main", "p_a", "imports_from", "main.go"), ("main_main", "p_a_f", "calls", "main.go"),
            ("other", "p_a", "imports_from", "other.go"), ("other_other", "p_a_g", "calls", "other.go"),
        )
    ]
    return nodes, edges


def test_edit_of_a_known_file_widens_nothing(tmp_path):
    nodes, edges = _go_graph(tmp_path)
    _write(tmp_path, {"p/a.go": _p(_G, _H)})
    assert _partners(tmp_path, nodes, edges, ["p/a.go"]) == set()


def test_added_file_widens_every_importer_of_its_package_only(tmp_path):
    nodes, edges = _go_graph(tmp_path)
    _write(tmp_path, {"p/z.go": _p(_H), "q/z.go": "package q\n"})
    assert _partners(tmp_path, nodes, edges, ["p/z.go"]) == {"main.go", "other.go"}
    assert _partners(tmp_path, nodes, edges, ["q/z.go"]) == set()
