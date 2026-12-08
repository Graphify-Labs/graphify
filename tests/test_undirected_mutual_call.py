"""A mutual call (a calls b, b calls a) keeps both calls in the default build (#5944).

The undirected build keeps one edge per node pair and drops the reverse-direction
duplicate (#1061). For a call that dropped leg is a real call back, so its call
site is kept as a `reverse_call` stamp on the surviving edge, and the terse
lookups read it back.
"""
from __future__ import annotations

import io
import json
import tempfile
from pathlib import Path

from graphify import terse
from graphify.build import build_from_json
from graphify.export import to_json
from graphify.extract import extract

_WALK = (
    "def visit(node):\n"
    "    for child in node.children:\n"
    "        expand(child)\n"
    "\n"
    "\n"
    "def expand(node):\n"
    "    visit(node)\n"
)
_TWO_FILES = {
    "a.py": "from b import g\n\n\ndef f(n):\n    return g(n - 1) if n else 0\n",
    "b.py": "from a import f\n\n\ndef g(n):\n    return f(n)\n",
}


def _write(root: Path, files: dict[str, str]) -> None:
    for name, body in files.items():
        (root / name).write_text(body, encoding="utf-8")


def _build(root: Path, files: dict[str, str], directed: bool = False):
    _write(root, files)
    r = extract([root / n for n in files], cache_root=Path(tempfile.mkdtemp()),
                root=root, parallel=False)
    return build_from_json({"nodes": r["nodes"], "edges": r["edges"], "hyperedges": []},
                           root=str(root), directed=directed)


def _calls(G) -> list[dict]:
    return [d for *_e, d in G.edges(data=True) if d.get("relation") == "calls"]


def _terse_graph(G, root: Path) -> terse.TerseGraph:
    path = root / "graph.json"
    assert to_json(G, {}, str(path), force=True)
    return terse.TerseGraph(json.loads(path.read_text(encoding="utf-8")), root)


def _run(fn, graph, *args) -> list[str]:
    out, err = io.StringIO(), io.StringIO()
    fn(graph, *args, out, err)
    return out.getvalue().splitlines()


def test_the_undirected_build_keeps_the_reverse_call_site(tmp_path):
    G = _build(tmp_path, {"walk.py": _WALK})
    calls = _calls(G)
    assert len(calls) == 1  # still one stored edge per pair (#1061)
    kept = calls[0]
    assert kept["_src"] == "walk_expand" and kept["source_location"] == "L7"
    assert kept["reverse_call"] == {"source_file": "walk.py", "source_location": "L3"}


def test_the_directed_build_needs_no_stamp(tmp_path):
    G = _build(tmp_path, {"walk.py": _WALK}, directed=True)
    calls = _calls(G)
    assert len(calls) == 2
    assert not any("reverse_call" in d for d in calls)


def test_a_one_way_call_is_not_stamped(tmp_path):
    G = _build(tmp_path, {"m.py": "def a():\n    return b()\n\n\ndef b():\n    return 1\n"})
    assert not any("reverse_call" in d for d in _calls(G))


def test_terse_lookups_see_both_calls_after_a_round_trip(tmp_path):
    graph = _terse_graph(_build(tmp_path, {"walk.py": _WALK}), tmp_path)
    assert _run(terse.cmd_callees, graph, "visit") == ["walk.py:3  expand()"]
    assert _run(terse.cmd_callees, graph, "expand") == ["walk.py:7  visit()"]
    assert _run(terse.cmd_chain, graph, "visit", "expand") == [
        "walk.py:3  visit() -> expand()  expand(child)"
    ]
    assert _run(terse.cmd_chain, graph, "expand", "visit") == [
        "walk.py:7  expand() -> visit()  visit(node)"
    ]


def test_a_cross_file_mutual_call_keeps_both_sites(tmp_path):
    graph = _terse_graph(_build(tmp_path, _TWO_FILES), tmp_path)
    assert _run(terse.cmd_callees, graph, "f") == ["a.py:5  g()"]
    assert _run(terse.cmd_callees, graph, "g") == ["b.py:5  f()"]


# Incremental (hook) rebuilds ------------------------------------------------

def _rebuild_callees(root: Path, changed=None) -> dict[str, list[str]]:
    from graphify.watch import _rebuild_code

    assert _rebuild_code(root, changed_paths=changed, acquire_lock=False, force=True)
    data = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    graph = terse.TerseGraph(data, root)
    return {name: _run(terse.cmd_callees, graph, name) for name in ("f", "g")}


def test_an_incremental_rebuild_drops_the_stamp_with_the_call_back(tmp_path):
    """Whichever file's call was dropped, removing that call and re-extracting
    only its file must not leave a stale call behind."""
    _write(tmp_path, _TWO_FILES)
    assert _rebuild_callees(tmp_path) == {"f": ["a.py:5  g()"], "g": ["b.py:5  f()"]}
    (tmp_path / "b.py").write_text("def g(n):\n    return n\n", encoding="utf-8")
    after = _rebuild_callees(tmp_path, [tmp_path / "b.py"])
    assert after["g"] == ["no callees recorded for g()"]
    assert after["f"] == ["a.py:5  g()"]


def test_an_incremental_rebuild_of_one_side_keeps_both_calls(tmp_path):
    _write(tmp_path, _TWO_FILES)
    expected = {"f": ["a.py:5  g()"], "g": ["b.py:5  f()"]}
    assert _rebuild_callees(tmp_path) == expected
    for name in ("a.py", "b.py"):
        (tmp_path / name).write_text(_TWO_FILES[name] + "# edited\n", encoding="utf-8")
        assert _rebuild_callees(tmp_path, [tmp_path / name]) == expected


def test_every_reverse_call_site_is_kept():
    # Two reverse legs for the same pair (e.g. from two extraction chunks), one
    # carrying its own also_seen: all three sites survive on the stamp.
    def node(nid, line):
        return {"id": nid, "label": f"{nid}()", "file_type": "code",
                "source_file": "w.py", "source_location": f"L{line}"}

    def call(src, tgt, line, also=None):
        e = {"source": src, "target": tgt, "relation": "calls", "confidence": "EXTRACTED",
             "source_file": "w.py", "source_location": f"L{line}"}
        if also:
            e["also_seen"] = [{"source_file": "w.py", "source_location": f"L{n}"} for n in also]
        return e
    G = build_from_json({"nodes": [node("a", 1), node("b", 5)],
                         "edges": [call("a", "b", 2), call("b", "a", 6, also=[7]),
                                   call("b", "a", 8), call("b", "a", 6)],
                         "hyperedges": []})
    stamp = _calls(G)[0]["reverse_call"]
    sites = [stamp["source_location"]] + [x["source_location"] for x in stamp["also_seen"]]
    assert sorted(sites) == ["L6", "L7", "L8"]
    graph = terse.TerseGraph(
        {"nodes": [node("a", 1), node("b", 5)],
         "links": [{**d, "source": d["_src"], "target": d["_tgt"]} for d in _calls(G)]},
        Path("."),
    )
    callee_of = "b" if _calls(G)[0]["_src"] == "a" else "a"
    assert _run(terse.cmd_callees, graph, callee_of) == [
        f"w.py:{n}  {'a' if callee_of == 'b' else 'b'}()" for n in (6, 7, 8)
    ]
