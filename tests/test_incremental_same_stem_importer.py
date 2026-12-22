"""Adding or deleting one file of a same-stem pair must match a full build.

``foo.c`` and ``foo.h`` both yield the id ``foo``, so their nodes are salted
(``foo_h_foo``) while both exist. When one is added or deleted, the other's ids
change and it is re-extracted, but an unchanged ``main.c`` including it was
not: its edge still named the old id and was dropped, or left on a placeholder.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from graphify.watch import _same_stem_importers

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


_FOO_H = "int foo(void);\n"
_FOO_C = "int foo(void) { return 1; }\n"
_MAIN_C = '#include "foo.h"\nint main(void) { return foo(); }\n'
_UTIL_PY = "def u():\n    return 1\n"
_UTIL_JS = "export function k() { return 1; }\n"
_APP_PY = "from util import u\n\ndef g():\n    return u()\n"
_INDEX_TS = "export function a(): number { return 1; }\n"
_USE_TS = "import { a } from './index';\nexport function u() { return a(); }\n"

_CASES = {
    "c-source-deleted": (
        {"foo.h": _FOO_H, "foo.c": _FOO_C, "main.c": _MAIN_C},
        [{"foo.c": None}],
        {("main", "foo", "imports")},
    ),
    "c-source-added": (
        {"foo.h": _FOO_H, "main.c": _MAIN_C},
        [{"foo.c": _FOO_C}],
        {("main", "foo_h_foo", "imports")},
    ),
    "py-js-twin-deleted": (
        {"util.py": _UTIL_PY, "util.js": _UTIL_JS, "app.py": _APP_PY},
        [{"util.js": None}],
        {("app", "util", "imports_from"), ("app_g", "util_u", "calls")},
    ),
    "py-js-twin-added": (
        {"util.py": _UTIL_PY, "app.py": _APP_PY},
        [{"util.js": _UTIL_JS}],
        {("app", "util_py_util", "imports_from")},
    ),
    "ts-js-twin-deleted": (
        {"src/index.ts": _INDEX_TS, "src/index.js": _UTIL_JS, "src/use.ts": _USE_TS},
        [{"src/index.js": None}],
        {("src_use", "src_index", "imports_from")},
    ),
}


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("case", sorted(_CASES))
def test_importer_matches_a_full_build(tmp_path, case, command):
    before, steps, wanted = _CASES[case]
    _check(tmp_path, command, before, steps, wanted)


def _partners(tmp_path: Path, nodes: list, edges: list, changed: "list[str]", deleted: "list[str]" = ()) -> "set[str]":
    files = sorted(p for p in tmp_path.rglob("*") if p.is_file())
    got = _same_stem_importers(
        [tmp_path / rel for rel in changed],
        {str(tmp_path / rel) for rel in deleted},
        files, nodes, edges,
        lambda sf: str(tmp_path / sf) if sf else None,
        tmp_path,
        set(),
    )
    return {p.relative_to(tmp_path).as_posix() for p in got}


def _c_graph(tmp_path: Path) -> "tuple[list, list]":
    """``main.c`` includes ``foo.h``; ``top.c`` includes only ``main.c``."""
    _write(tmp_path, {
        "foo.h": _FOO_H, "main.c": _MAIN_C, "top.c": '#include "main.c"\n', "bar.c": "int bar;\n",
    })
    nodes = [
        {"id": nid, "label": sf, "source_file": sf, "_origin": "ast"}
        for nid, sf in (
            ("foo_h_foo", "foo.h"), ("foo_c_foo", "foo.c"),
            ("main", "main.c"), ("top", "top.c"), ("bar", "bar.c"),
        )
    ]
    edges = [
        {"source": s, "target": t, "relation": "imports", "source_file": sf, "_origin": "ast"}
        for s, t, sf in (("main", "foo_h_foo", "main.c"), ("top", "main", "top.c"))
    ]
    return nodes, edges


def test_deleted_twin_widens_direct_importers_only(tmp_path):
    nodes, edges = _c_graph(tmp_path)
    assert _partners(tmp_path, nodes, edges, [], ["foo.c"]) == {"main.c"}


def test_added_twin_widens_direct_importers_only(tmp_path):
    nodes, edges = _c_graph(tmp_path)
    nodes = [n for n in nodes if n["source_file"] != "foo.c"]
    _write(tmp_path, {"foo.c": _FOO_C})
    assert _partners(tmp_path, nodes, edges, ["foo.c"]) == {"main.c"}


def test_edited_twin_or_unrelated_delete_widens_nothing(tmp_path):
    nodes, edges = _c_graph(tmp_path)
    _write(tmp_path, {"foo.c": _FOO_C})
    assert _partners(tmp_path, nodes, edges, ["foo.c"]) == set()
    assert _partners(tmp_path, nodes, edges, [], ["bar.c"]) == set()
