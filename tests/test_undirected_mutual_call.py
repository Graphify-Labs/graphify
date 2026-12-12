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


def test_multiple_dropped_call_sites_accumulate(tmp_path):
    """Review follow-up: a mutual pair called from several places must keep
    every dropped-direction call site, not just the last one stamped."""
    (tmp_path / "walk.py").write_text(MUTUAL["walk.py"], encoding="utf-8")
    r = extract(
        [tmp_path / "walk.py"],
        cache_root=Path(tempfile.mkdtemp()),
        root=tmp_path,
        parallel=False,
    )
    dropped = next(
        e
        for e in r["edges"]
        if e.get("relation") == "calls" and e["source"].endswith("visit")
    )
    extra = {**dropped, "source_location": "L4"}
    r["edges"].append(extra)
    G = build_from_json(
        {"nodes": r["nodes"], "edges": r["edges"], "hyperedges": []},
        root=str(tmp_path),
    )
    calls = [d for *_e, d in G.edges(data=True) if d.get("relation") == "calls"]
    assert len(calls) == 1
    stamp = calls[0]["reverse_call"]
    sites = {stamp.get("source_location")} | {
        s.get("source_location")
        for s in stamp.get("also_seen", [])
        if isinstance(s, dict)
    }
    assert sites == {"L3", "L4"}
    graph = _terse(G, tmp_path)
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_callees(graph, "visit", out, err) == terse.EXIT_OK
    assert "walk.py:3" in out.getvalue() and "walk.py:4" in out.getvalue()


def test_path_renders_a_reverse_call_hop_forward(monkeypatch, tmp_path, capsys):
    """Review follow-up: a path hop along the dropped mutual-call leg is a
    real call in the traversed direction, so the arrow points forward; a
    plain backward walk over a stored edge keeps the backward arrow."""
    import json as _json

    import graphify.__main__ as mainmod

    from graphify.export import to_json

    G = _build(tmp_path, MUTUAL)
    graph_path = tmp_path / "graph.json"
    assert to_json(G, {}, str(graph_path), force=True)

    def run(src, tgt, *extra):
        monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
        monkeypatch.setattr(
            mainmod.sys,
            "argv",
            ["graphify", "path", src, tgt, "--graph", str(graph_path), *extra],
        )
        mainmod.main()
        return capsys.readouterr().out

    out = run("visit", "expand")
    assert "visit() --calls [EXTRACTED]--> expand()" in out
    assert "<--calls" not in out
    out = run("expand", "visit")
    assert "expand() --calls [EXTRACTED]--> visit()" in out
    assert "<--calls" not in out


def test_rebase_preserved_rebases_reverse_call_stamp_paths(tmp_path):
    """Review follow-up: a reverse_call stamp's nested call-site paths must
    be rebased with the edge's own source_file, or terse output shows the
    stale path after a source-root move."""
    from graphify.watch import _StoredSourcePaths

    sp = _StoredSourcePaths.__new__(_StoredSourcePaths)
    sp._rebased_cache = {}
    sp._rebased_uncached = lambda sf: (
        {"old/b.py": "new/b.py"}.get(sf) if isinstance(sf, str) else None
    )
    edge = {
        "source_file": "a.py",
        "reverse_call": {
            "source_file": "old/b.py",
            "source_location": "L5",
            "also_seen": [{"source_file": "old/b.py", "source_location": "L9"}],
        },
    }
    _StoredSourcePaths.rebase_preserved(sp, edge)
    stamp = edge["reverse_call"]
    assert stamp["source_file"] == "new/b.py"
    assert stamp["also_seen"][0]["source_file"] == "new/b.py"
    assert stamp["source_location"] == "L5"
