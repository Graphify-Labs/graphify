"""`affected` on a method that overrides a supertype member must reach the callers bound to that member.

A call site names the declared type: `visitor.head()` with `visitor: NodeVisitor` binds to
`NodeVisitor.head`, and at runtime runs `FormattingVisitor.head`. Changing the override therefore
affects those callers, although no edge points at the override. The overridden member is walked as a
stepping stone (it did not change), unless a real edge reaches it too.
"""
from __future__ import annotations

import json
from pathlib import Path

import networkx as nx

from graphify.affected import affected_nodes, load_graph
from graphify.extract import extract


def _graph(*edges: tuple[str, str, str]) -> nx.DiGraph:
    g = nx.DiGraph()
    for src, tgt, rel in edges:
        for nid in (src, tgt):
            if nid not in g:
                g.add_node(nid, label=f".{nid.split('.')[-1]}()" if "." in nid else nid)
        g.add_edge(src, tgt, relation=rel)
    return g


def _hits(g, seed, depth=2):
    return {h.node_id: h.depth for h in affected_nodes(g, seed, depth=depth)}


def test_caller_of_the_overridden_interface_method_is_affected():
    g = _graph(
        ("Visitor", "Visitor.head", "method"),
        ("Impl", "Impl.head", "method"),
        ("Impl", "Visitor", "implements"),
        ("walk", "Visitor.head", "calls"),
    )
    hits = _hits(g, "Impl.head")
    assert hits.get("walk") == 1
    assert "Visitor.head" not in hits, "the overridden member did not change"


def test_override_through_a_superclass_chain():
    g = _graph(
        ("Root", "Root.close", "method"),
        ("Mid", "Root", "inherits"),
        ("Leaf", "Mid", "inherits"),
        ("Leaf", "Leaf.close", "method"),
        ("client", "Root.close", "calls"),
        ("outer", "client", "calls"),
    )
    hits = _hits(g, "Leaf.close")
    assert hits == {"client": 1, "outer": 2}


def test_overridden_member_reached_by_a_real_edge_is_reported():
    # An overload in the base calls the abstract member the subclass overrides;
    # both share one node, so the base member really is a caller.
    g = _graph(
        ("Base", "Base.read", "method"),
        ("Base.read", "Base.read_all", "calls"),
        ("Base", "Base.read_all", "method"),
        ("Impl", "Base", "inherits"),
        ("Impl", "Impl.read", "method"),
        ("Base.read_all", "Base.read", "calls"),
    )
    hits = _hits(g, "Impl.read")
    assert hits.get("Base.read_all") == 1


def test_recursive_overridden_member_is_a_caller_of_the_override():
    # `Base.m` calling `m()` on its own object dispatches to `Impl.m` for an Impl
    # instance, so the self-loop is a real edge into it: Base.m is affected.
    g = _graph(
        ("Base", "Base.m", "method"),
        ("Base.m", "Base.m", "calls"),
        ("Impl", "Base", "inherits"),
        ("Impl", "Impl.m", "method"),
    )
    assert _hits(g, "Impl.m") == {"Base.m": 1}


def test_same_depth_keeps_the_depth_limit_exact():
    # depth=1 must still list the supertype member's direct callers.
    g = _graph(
        ("Iface", "Iface.run", "method"),
        ("Impl", "Iface", "implements"),
        ("Impl", "Impl.run", "method"),
        ("a", "Iface.run", "calls"),
        ("b", "a", "calls"),
    )
    assert _hits(g, "Impl.run", depth=1) == {"a": 1}


def test_unrelated_same_named_method_is_not_walked():
    g = _graph(
        ("Other", "Other.head", "method"),
        ("Impl", "Impl.head", "method"),
        ("walk", "Other.head", "calls"),
    )
    assert "walk" not in _hits(g, "Impl.head")


def test_inheritance_cycle_terminates():
    g = _graph(
        ("A", "B", "inherits"),
        ("B", "A", "inherits"),
        ("A", "A.m", "method"),
        ("B", "B.m", "method"),
        ("x", "B.m", "calls"),
    )
    assert _hits(g, "A.m") == {"x": 1}


def test_undirected_graph_is_unchanged():
    g = _graph(
        ("Visitor", "Visitor.head", "method"),
        ("Impl", "Impl.head", "method"),
        ("Impl", "Visitor", "implements"),
        ("walk", "Visitor.head", "calls"),
    ).to_undirected()
    # no edge direction, no way to tell a subtype from a supertype: no expansion
    assert "walk" not in _hits(g, "Impl.head")


def _extract_graph(tmp_path: Path, files: dict[str, str]) -> nx.Graph:
    paths = []
    for name, body in files.items():
        p = tmp_path / name
        p.write_text(body, encoding="utf-8")
        paths.append(p)
    result = extract(paths, cache_root=tmp_path / "graphify-out")
    # loaded the way `graphify affected` loads graph.json (parallel edges kept)
    graph_json = tmp_path / "graph.json"
    graph_json.write_text(json.dumps({"nodes": result["nodes"], "links": result["edges"]}), encoding="utf-8")
    return load_graph(graph_json)


def _node(g, label, id_suffix):
    return next(n for n, a in g.nodes(data=True) if a.get("label") == label and n.endswith(id_suffix))


def test_java_interface_caller_end_to_end(tmp_path: Path):
    g = _extract_graph(tmp_path, {
        "NodeVisitor.java": "interface NodeVisitor { void head(String n); }\n",
        "Printer.java": "class Printer implements NodeVisitor { public void head(String n) {} }\n",
        "Walker.java": "class Walker { void walk(NodeVisitor v) { v.head(\"x\"); } }\n",
    })
    hits = _hits(g, _node(g, ".head()", "printer_head"))
    assert _node(g, ".walk()", "walker_walk") in hits


def test_typescript_abstract_method_caller_end_to_end(tmp_path: Path):
    g = _extract_graph(tmp_path, {
        "cache.ts": "export abstract class Cache { abstract connect(): void; }\n",
        "db.ts": ('import { Cache } from "./cache";\n'
                  "export class DbCache extends Cache { connect(): void {} }\n"),
        "app.ts": ('import { Cache } from "./cache";\n'
                   "export function boot(c: Cache) { c.connect(); }\n"),
    })
    hits = _hits(g, _node(g, ".connect()", "dbcache_connect"))
    assert _node(g, "boot()", "app_boot") in hits


def test_python_base_method_caller_end_to_end(tmp_path: Path):
    g = _extract_graph(tmp_path, {
        "base.py": "class Base:\n    def run(self):\n        pass\n\n    def go(self):\n        self.run()\n",
        "impl.py": "from base import Base\n\n\nclass Impl(Base):\n    def run(self):\n        pass\n",
    })
    hits = _hits(g, _node(g, ".run()", "impl_impl_run"))
    assert _node(g, ".go()", "base_base_go") in hits


def test_java_overloads_are_not_overrides_of_a_different_arity(tmp_path: Path):
    """Overloads share a label, but `Impl.run(int)` overrides only `Api.run(int)`:
    a caller of the zero-argument `Api.run()` is not affected (#5251)."""
    g = _extract_graph(tmp_path, {
        "Api.java": "interface Api { void run(); void run(int n); }\n",
        "Impl.java": "class Impl implements Api { public void run() {} public void run(int n) {} }\n",
        "Zero.java": "class Zero { void a(Api x) { x.run(); } }\n",
        "One.java": "class One { void b(Api x) { x.run(1); } }\n",
    })
    impl_runs = sorted(
        (n for n, a in g.nodes(data=True)
         if a.get("label") == ".run()" and "impl" in n),
        key=lambda n: g.nodes[n].get("metadata", {}).get("arity", 0),
    )
    run_int = impl_runs[-1]
    assert g.nodes[run_int]["metadata"]["arity"] == 1
    hits = _hits(g, run_int)
    assert _node(g, ".b()", "one_b") in hits
    assert _node(g, ".a()", "zero_a") not in hits
    # the zero-argument override is reached by the zero-argument callers only
    hits_zero = _hits(g, impl_runs[0])
    assert _node(g, ".a()", "zero_a") in hits_zero
    assert _node(g, ".b()", "one_b") not in hits_zero


def test_a_generic_supertype_override_keeps_its_caller(tmp_path: Path):
    """`save(T)` erases to `T`, its override `save(String)` to `String`: same
    arity, so the override is still found and the caller is still affected."""
    g = _extract_graph(tmp_path, {
        "Repo.java": "interface Repo<T> { void save(T t); }\n",
        "Names.java": "class Names implements Repo<String> { public void save(String s) {} }\n",
        "Use.java": "class Use { void go(Repo<String> r) { r.save(\"x\"); } }\n",
    })
    hits = _hits(g, _node(g, ".save()", "names_save"))
    assert _node(g, ".go()", "use_go") in hits


def test_generic_and_concrete_overloads_in_a_supertype_are_both_overridden(tmp_path: Path):
    """`Repo<T>` declares `save(T)` and `save(String)`; `Names.save(String)` can
    override either, so a caller bound to either is affected (#5251)."""
    g = _extract_graph(tmp_path, {
        "Repo.java": "interface Repo<T> { void save(T t); void save(String s); }\n",
        "Names.java": "class Names implements Repo<String> { public void save(String s) {} }\n",
        "Generic.java": "class Generic { void g(Repo<Integer> r) { r.save(1); } }\n",
        "Concrete.java": "class Concrete { void c(Repo<Integer> r) { r.save(\"x\"); } }\n",
    })
    hits = _hits(g, _node(g, ".save()", "names_save"))
    assert _node(g, ".c()", "concrete_c") in hits
    assert _node(g, ".g()", "generic_g") in hits


def test_a_primitive_overload_is_not_an_override_of_a_reference_one(tmp_path: Path):
    """`put(int)` and `put(String)` take one argument each, so a call binds to the
    first declared (`put(int)`) when its type is not known. Changing
    `Impl.put(String)` must not reach that caller through `Api.put(int)`: a
    primitive parameter never overrides a reference one (#5251)."""
    g = _extract_graph(tmp_path, {
        "Api.java": "interface Api { void put(int n); void put(String s); }\n",
        "Impl.java": "class Impl implements Api { public void put(int n) {} public void put(String s) {} }\n",
        "Num.java": "class Num { void n(Api a) { a.put(1); } }\n",
    })
    by_sig = {
        a["metadata"]["signature"]: n for n, a in g.nodes(data=True)
        if a.get("label") == ".put()" and "impl" in n
    }
    assert _node(g, ".n()", "num_n") in _hits(g, by_sig["int"])
    assert _node(g, ".n()", "num_n") not in _hits(g, by_sig["String"])


def test_a_variadic_overrides_the_array_form_but_not_the_empty_one(tmp_path: Path):
    """`run(String...)` and `run(String[])` are one declared shape; a call to the
    variadic may pass no arguments, but `run()` is a different method (#5251)."""
    g = _extract_graph(tmp_path, {
        "Api.java": "interface Api { void run(); void run(String[] xs); }\n",
        "Impl.java": "class Impl implements Api { public void run() {} public void run(String... xs) {} }\n",
        "Empty.java": "class Empty { void e(Api a) { a.run(); } }\n",
        "Arr.java": "class Arr { void r(Api a) { a.run(new String[0]); } }\n",
    })
    impl_var = next(n for n, a in g.nodes(data=True)
                    if a.get("label") == ".run()" and "impl" in n
                    and a["metadata"].get("variadic"))
    hits = _hits(g, impl_var)
    assert _node(g, ".r()", "arr_r") in hits
    assert _node(g, ".e()", "empty_e") not in hits


def test_affected_indexes_base_members_once_per_walk(monkeypatch):
    size = 100
    graph = nx.DiGraph()
    graph.add_edge("Derived", "Base", relation="inherits")
    for i in range(size):
        label = f"run_{i}"
        graph.add_node(f"base_{i}", label=label)
        graph.add_node(f"derived_{i}", label=label)
        graph.add_edge("Base", f"base_{i}", relation="method")
        graph.add_edge("Derived", f"derived_{i}", relation="method")
        graph.add_edge(f"caller_{i}", f"base_{i}", relation="calls")

    base_scans = 0
    out_edges = graph.out_edges

    def count_base_scans(node, **kwargs):
        nonlocal base_scans
        if node == "Base":
            base_scans += 1
        return out_edges(node, **kwargs)

    monkeypatch.setattr(graph, "out_edges", count_base_scans)
    assert _hits(graph, "Derived", depth=1) == {f"caller_{i}": 1 for i in range(size)}
    # The base can also be visited by the inheritance walk.
    assert base_scans <= 3
