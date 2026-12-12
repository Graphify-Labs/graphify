"""A class name resolves to the class, not to the constructor that shares it (#5920).

A Java or C# constructor carries its type's name, so `Impl` and
`Impl.java::Impl` tied the class with its constructor in one file and every
lookup (`explain`, `affected`, get_node, `path`) was refused as ambiguous.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from networkx.readwrite import json_graph

from graphify.extract import extract
from graphify.serve import _find_node_tiers, _resolve_single_node

_JAVA = (
    "package demo;\n"
    "public class Impl {\n"
    "    private final int n;\n"
    "    public Impl(int n) { this.n = n; }\n"
    "    public Impl() { this(0); }\n"
    "    public int get() { return n; }\n"
    "}\n"
)

_CS = (
    "public class Impl {\n"
    "    private readonly int _n;\n"
    "    public Impl(int n) { _n = n; }\n"
    "    public int Get() { return _n; }\n"
    "}\n"
)


def _graph(tmp_path, files: dict[str, str]):
    for name, body in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    old = os.getcwd()
    try:
        os.chdir(tmp_path)
        r = extract([Path(n) for n in files], cache_root=tmp_path / "cache")
    finally:
        os.chdir(old)
    data = {"directed": True, "multigraph": False, "graph": {},
            "nodes": r["nodes"], "links": r["edges"]}
    return json_graph.node_link_graph(json.loads(json.dumps(data)), edges="links")


def _class_id(G, label="Impl"):
    return next(n for n, d in G.nodes(data=True)
                if d.get("label") == label and (d.get("metadata") or {}).get("kind") != "constructor")


def _ctor_ids(G):
    return [n for n, d in G.nodes(data=True) if (d.get("metadata") or {}).get("kind") == "constructor"]


def test_java_class_name_resolves_to_the_class(tmp_path):
    G = _graph(tmp_path, {"src/demo/Impl.java": _JAVA})
    cls = _class_id(G)
    assert _ctor_ids(G)
    for query in ("Impl", "src/demo/Impl.java::Impl", "Impl.java::Impl"):
        assert _resolve_single_node(G, query) == (cls, None), query


def test_csharp_class_name_resolves_to_the_class(tmp_path):
    G = _graph(tmp_path, {"Impl.cs": _CS})
    cls = _class_id(G)
    assert _ctor_ids(G)
    assert _resolve_single_node(G, "Impl") == (cls, None)
    assert _resolve_single_node(G, "Impl.cs::Impl") == (cls, None)


def test_constructors_move_one_tier_down(tmp_path):
    G = _graph(tmp_path, {"src/demo/Impl.java": _JAVA})
    cls = _class_id(G)
    _source_exact, exact, prefix, _substring = _find_node_tiers(G, "Impl")
    assert exact == [cls]
    assert set(_ctor_ids(G)) <= set(prefix)


def test_same_named_classes_in_two_files_stay_ambiguous(tmp_path):
    G = _graph(tmp_path, {"a/Impl.java": "package a;\n" + _JAVA.split("\n", 1)[1],
                          "b/Impl.java": "package b;\n" + _JAVA.split("\n", 1)[1]})
    node, message = _resolve_single_node(G, "Impl")
    assert node is None
    assert message and "different files" in message


def test_call_form_query_is_unchanged(tmp_path):
    """`.Impl()` is written as the constructor call, so the class is not preferred."""
    G = _graph(tmp_path, {"src/demo/Impl.java": _JAVA})
    _source_exact, exact, _prefix, _substring = _find_node_tiers(G, ".Impl()")
    assert _class_id(G) in exact and set(_ctor_ids(G)) & set(exact)
