"""Incremental rebuilds must hand the resolvers the same node markers a full build has.

`_rebuild_code_inner` (watch.py) copies persisted resolver markers from the
unchanged corpus into `resolution_context_nodes` through a hand-written
allowlist. A marker an extractor sets but the allowlist omits is silently
dropped, so a call or inheritance edge a full build finds goes missing after
`graphify update` (#2437, #2438, #3714, #4570, #4584 were each one such gap).
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from graphify.extract import collect_files, extract

_REPO = Path(__file__).resolve().parents[1]
_FIXTURES = _REPO / "tests" / "fixtures"

# Keys on sourced AST nodes that are deliberately not forwarded.
_NOT_RESOLVER_INPUTS = {
    "_origin",  # provenance stamp; context nodes are AST-tier by construction
}


def _forwarded_markers() -> set[str]:
    tree = ast.parse((_REPO / "graphify" / "watch.py").read_text(encoding="utf-8"))
    fn = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_rebuild_code_inner"
    )
    for node in ast.walk(fn):
        if (isinstance(node, ast.For) and isinstance(node.target, ast.Name)
                and node.target.id == "marker" and isinstance(node.iter, ast.Tuple)):
            return {e.value for e in node.iter.elts}
    raise AssertionError("marker allowlist loop not found in _rebuild_code_inner")


def test_every_marker_on_a_sourced_ast_node_is_forwarded(tmp_path):
    files = [p for p in collect_files(_FIXTURES) if "graphify-out" not in p.parts]
    result = extract(files, cache_root=tmp_path, root=_FIXTURES)
    seen: dict[str, str] = {}
    for node in result["nodes"]:
        # Sourceless stubs never enter the context (watch.py skips them).
        if node.get("_origin", "ast") != "ast" or not node.get("source_file"):
            continue
        for key, value in node.items():
            if key.startswith("_") and value not in (None, False, "", [], {}):
                seen.setdefault(key, str(node.get("source_file")))
    missing = {k: f for k, f in seen.items()
               if k not in _forwarded_markers() and k not in _NOT_RESOLVER_INPUTS}
    assert not missing, (
        "markers set by extractors but not forwarded as incremental resolution "
        f"context (add to watch.py allowlist or _NOT_RESOLVER_INPUTS): {missing}"
    )


# A bare supertype (no `()`) with a secondary constructor: only the JVM pass can
# tell class from interface, by the target node's `_kotlin_class` (engine.py).
_KOTLIN = {
    "Base.kt": "package demo\n\nopen class Base {\n    fun greet(): String = \"hi\"\n}\n",
    "Child.kt": (
        "package demo\n\nclass Child : Base {\n"
        "    constructor() : super()\n"
        "    fun run(): String = greet()\n}\n"
    ),
}


def _graph_edges(root: Path) -> set[tuple[str, str, str]]:
    graph = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    return {
        (e["source"], e["relation"], e["target"])
        for e in graph.get("links", graph.get("edges", []))
        if e["relation"] in ("inherits", "implements", "calls")
    }


def test_kotlin_supertype_in_an_unchanged_file_matches_a_full_build(tmp_path):
    pytest.importorskip("tree_sitter_kotlin")
    from graphify.watch import _rebuild_code

    inc, full = tmp_path / "inc", tmp_path / "full"
    for root in (inc, full):
        root.mkdir()
        for name, body in _KOTLIN.items():
            (root / name).write_text(body, encoding="utf-8")
    assert _rebuild_code(inc, no_cluster=True, acquire_lock=False, force=True)
    for root in (inc, full):
        child = root / "Child.kt"
        child.write_text(child.read_text(encoding="utf-8") + "// touched\n", encoding="utf-8")
    assert _rebuild_code(inc, changed_paths=[inc / "Child.kt"], no_cluster=True, acquire_lock=False)
    assert _rebuild_code(full, no_cluster=True, acquire_lock=False, force=True)

    full_edges = _graph_edges(full)
    assert any(rel == "inherits" for _, rel, _ in full_edges), full_edges
    assert _graph_edges(inc) == full_edges
