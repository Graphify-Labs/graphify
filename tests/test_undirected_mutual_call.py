"""A mutual call keeps both directions visible in the undirected build (#5944).

The undirected build keeps one edge per node pair and drops the reverse-direction
duplicate (#1061). For a mutual call that dropped leg is a real call the other
way, so it is kept as a ``reverse_call`` stamp on the surviving edge, and
``callees``/``callers``/``chain`` read it back -- the same pattern
``reverse_import`` established for import cycles (#4839).
"""
from __future__ import annotations

import io
import tempfile
from pathlib import Path

import networkx as nx

from graphify import terse
from graphify.build import build_from_json
from graphify.extract import extract

MUTUAL = {
    "walk.py": (
        "def visit(node):\n"
        "    for child in node.children:\n"
        "        expand(child)\n"
        "\n"
        "\n"
        "def expand(node):\n"
        "    visit(node)\n"
    ),
}


def _build(tmp_path, files):
    for name, body in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    r = extract(
        [tmp_path / n for n in files],
        cache_root=Path(tempfile.mkdtemp()),
        root=tmp_path,
        parallel=False,
    )
    return build_from_json(
        {"nodes": r["nodes"], "edges": r["edges"], "hyperedges": []},
        root=str(tmp_path),
    )


def _terse(G, tmp_path) -> "terse.TerseGraph":
    return terse.TerseGraph(nx.node_link_data(G), tmp_path)


def test_mutual_call_stamps_the_kept_edge(tmp_path):
    G = _build(tmp_path, MUTUAL)
    calls = [d for *_e, d in G.edges(data=True) if d.get("relation") == "calls"]
    assert len(calls) == 1  # still one stored edge per pair (#1061)
    stamp = calls[0].get("reverse_call")
    assert isinstance(stamp, dict)
    assert stamp.get("source_file") == "walk.py"
    assert stamp.get("source_location") is not None


def test_one_way_call_is_not_stamped(tmp_path):
    G = _build(tmp_path, {"a.py": "def a():\n    b()\n\n\ndef b():\n    return 1\n"})
    calls = [d for *_e, d in G.edges(data=True) if d.get("relation") == "calls"]
    assert len(calls) == 1
    assert not any(d.get("reverse_call") for d in calls)


def test_callees_see_the_dropped_leg(tmp_path):
    graph = _terse(_build(tmp_path, MUTUAL), tmp_path)
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_callees(graph, "visit", out, err) == terse.EXIT_OK
    assert "expand()" in out.getvalue()


def test_callers_see_the_dropped_leg(tmp_path):
    graph = _terse(_build(tmp_path, MUTUAL), tmp_path)
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_callers(graph, "expand", 1, out, err) == terse.EXIT_OK
    assert "visit()" in out.getvalue()


def test_chain_uses_the_dropped_leg(tmp_path):
    graph = _terse(_build(tmp_path, MUTUAL), tmp_path)
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_chain(graph, "visit", "expand", out, err) == terse.EXIT_OK
    text = out.getvalue()
    assert "no call path" not in text
    assert "visit()" in text and "expand()" in text

MUTUAL_XFILE = {
    "a.py": (
        "from b import expand\n"
        "\n"
        "\n"
        "def visit(node):\n"
        "    expand(node)\n"
    ),
    "b.py": (
        "from a import visit\n"
        "\n"
        "\n"
        "def expand(node):\n"
        "    visit(node)\n"
    ),
}


def test_chain_renders_each_hop_in_the_traversed_direction(tmp_path):
    graph = _terse(_build(tmp_path, MUTUAL), tmp_path)
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_chain(graph, "visit", "expand", out, err) == terse.EXIT_OK
    text = out.getvalue()
    # The hop visit -> expand is the dropped leg: render its own call site
    # (walk.py:3, `expand(child)`), not the kept edge's direction and site.
    assert "visit() -> expand()" in text
    assert "walk.py:3" in text
    assert "expand(child)" in text
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_chain(graph, "expand", "visit", out, err) == terse.EXIT_OK
    text = out.getvalue()
    # The kept leg (expand -> visit) keeps its own site (walk.py:7).
    assert "expand() -> visit()" in text
    assert "walk.py:7" in text
    assert "visit(node)" in text


def _incremental_call_edges(root, changed=None):
    import json

    from graphify.build import build_from_json
    from graphify.watch import _rebuild_code

    assert _rebuild_code(root, changed_paths=changed, acquire_lock=False, force=True)
    data = json.loads(
        (root / "graphify-out" / "graph.json").read_text(encoding="utf-8")
    )
    G = build_from_json(
        {"nodes": data["nodes"], "edges": data["links"], "hyperedges": []},
        directed=bool(data.get("directed")),
    )
    return [d for *_e, d in G.edges(data=True) if d.get("relation") == "calls"]


def test_incremental_rebuild_carries_the_dropped_legs_call_site(tmp_path):
    """Re-extracting only the kept edge's file must move the whole stamp
    (file + line) onto the fresh edge, not degrade it to ``True``."""
    for name, body in MUTUAL_XFILE.items():
        (tmp_path / name).write_text(body, encoding="utf-8")
    edges = _incremental_call_edges(tmp_path)
    assert len(edges) == 1
    stamp = edges[0].get("reverse_call")
    assert isinstance(stamp, dict)
    assert stamp.get("source_file") == "b.py"
    assert stamp.get("source_location") is not None
    (tmp_path / "a.py").write_text(
        "# edited\n" + MUTUAL_XFILE["a.py"], encoding="utf-8"
    )
    edges = _incremental_call_edges(tmp_path, [tmp_path / "a.py"])
    assert len(edges) == 1
    stamp = edges[0].get("reverse_call")
    assert isinstance(stamp, dict), (
        "stamp must keep the dropped leg's call site, not degrade to True"
    )
    assert stamp.get("source_file") == "b.py"
    assert stamp.get("source_location") is not None
