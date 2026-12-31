"""Re-extraction must collect the placeholders it strands, not only prunes (#4399).

build_merge drops the old nodes and edges of re-extracted files by source_file.
A source-less placeholder (an external type like `List`, a namespace node) is
owned by no file, so it survived with no edges, and the #2807 sweep only ran
under prune_sources. Two ways to get there: per-file stubs re-pointed at a shared
node (#4247 upgrade), and an edit that removes a type's last reference.
"""
import json
from pathlib import Path

from networkx.readwrite import json_graph

from graphify.build import build_from_json, build_merge, take_shrink_accounting


def _x(nodes, edges):
    return {"nodes": nodes, "edges": edges, "hyperedges": []}


def _n(nid, sf=None, ft="code"):
    d = {"id": nid, "label": nid, "file_type": ft}
    if sf:
        d["source_file"] = sf
    return d


def _e(s, t, sf, rel="references"):
    return {"source": s, "target": t, "relation": rel,
            "confidence": "EXTRACTED", "source_file": sf}


def _save(extraction, tmp_path) -> str:
    gp = Path(tmp_path) / "graph.json"
    G = build_from_json(extraction)
    gp.write_text(json.dumps(json_graph.node_link_data(G, edges="links")), encoding="utf-8")
    return str(gp)


def test_stale_per_file_stubs_are_collected_after_a_rebind(tmp_path):
    """Path 1: old per-file stubs lose their edges to a shared placeholder."""
    gp = _save(_x(
        [_n("a", "A.cs"), _n("b", "B.cs"), _n("a_cs_list"), _n("b_cs_list")],
        [_e("a", "a_cs_list", "A.cs"), _e("b", "b_cs_list", "B.cs")],
    ), tmp_path)
    G = build_merge([_x(
        [_n("a", "A.cs"), _n("b", "B.cs"), _n("list")],
        [_e("a", "list", "A.cs"), _e("b", "list", "B.cs")],
    )], graph_path=gp, root=".")
    assert "a_cs_list" not in G and "b_cs_list" not in G
    assert G.degree("list") == 2
    assert take_shrink_accounting(G)[1] == 2  # swept disk nodes are excused


def test_shared_placeholder_is_collected_when_its_last_reference_is_edited_away(tmp_path):
    """Path 2: both referrers are edited, nothing is deleted."""
    gp = _save(_x(
        [_n("a", "A.cs"), _n("b", "B.cs"), _n("list"), _n("ns")],
        [_e("a", "list", "A.cs"), _e("b", "list", "B.cs"),
         _e("a", "ns", "A.cs", "imports"), _e("b", "ns", "B.cs", "imports")],
    ), tmp_path)
    G = build_merge([_x([_n("a", "A.cs"), _n("b", "B.cs")], [])], graph_path=gp, root=".")
    assert sorted(G.nodes) == ["a", "b"]


def test_external_namespace_stub_is_collected(tmp_path):
    """#2873 import stubs are file_type 'concept' but machine-minted."""
    stub = {"id": "system_collections_generic", "label": "system_collections_generic",
            "file_type": "concept", "type": "external", "external": True, "source_file": ""}
    gp = _save(_x([_n("a", "A.cs"), stub],
                  [_e("a", "system_collections_generic", "A.cs", "imports")]), tmp_path)
    G = build_merge([_x([_n("a", "A.cs")], [])], graph_path=gp, root=".")
    assert "system_collections_generic" not in G


def test_placeholder_still_referenced_elsewhere_survives(tmp_path):
    gp = _save(_x(
        [_n("a", "A.cs"), _n("b", "B.cs"), _n("list")],
        [_e("a", "list", "A.cs"), _e("b", "list", "B.cs")],
    ), tmp_path)
    G = build_merge([_x([_n("a", "A.cs")], [])], graph_path=gp, root=".")
    assert G.degree("list") == 1


def test_a_node_already_isolated_on_disk_is_kept(tmp_path):
    gp = _save(_x(
        [_n("a", "A.cs"), _n("list"), _n("lonely")],
        [_e("a", "list", "A.cs")],
    ), tmp_path)
    G = build_merge([_x([_n("a", "A.cs")], [])], graph_path=gp, root=".")
    assert "lonely" in G
    assert "list" not in G


def test_a_fresh_isolated_placeholder_is_kept(tmp_path):
    """The extractor's own isolated output matches a from-scratch build."""
    gp = _save(_x([_n("a", "A.cs")], []), tmp_path)
    G = build_merge([_x([_n("a", "A.cs"), _n("solo")], [])], graph_path=gp, root=".")
    assert "solo" in G


def test_a_sourceless_semantic_node_is_untouched(tmp_path):
    """Off the prune path only file_type == 'code' placeholders are collected."""
    gp = _save(_x(
        [_n("a", "A.cs"), _n("concept", ft="concept"), _n("doc_idea", ft="document")],
        [_e("a", "concept", "A.cs", "mentions"), _e("a", "doc_idea", "A.cs", "mentions")],
    ), tmp_path)
    G = build_merge([_x([_n("a", "A.cs")], [])], graph_path=gp, root=".")
    assert "concept" in G and "doc_idea" in G


def _save_he(extraction, tmp_path) -> str:
    gp = Path(_save(extraction, tmp_path))
    data = json.loads(gp.read_text(encoding="utf-8"))
    data["hyperedges"] = extraction["hyperedges"]
    gp.write_text(json.dumps(data), encoding="utf-8")
    return str(gp)


def test_hyperedge_member_is_not_swept_as_an_orphan(tmp_path):
    """A degree-0 placeholder still referenced by a carried hyperedge stays."""
    he = {"id": "h1", "label": "grp", "nodes": ["c", "list"],
          "relation": "participate_in", "source_file": "C.md"}
    gp = _save_he({"nodes": [_n("a", "A.cs"), _n("c", "C.md", "document"), _n("list")],
                   "edges": [_e("a", "list", "A.cs")], "hyperedges": [he]}, tmp_path)
    G = build_merge([_x([_n("a", "A.cs")], [])], graph_path=gp, root=".")
    assert "list" in G
    for h in G.graph.get("hyperedges", []):
        assert all(m in G for m in h["nodes"])


def test_prune_spares_semantic_node_stranded_by_reextraction(tmp_path):
    """Under prune, a source-less non-code node goes only if the prune isolated it."""
    gp = _save(_x(
        [_n("a", "A.md", "document"), _n("concept", None, "document"), _n("d", "D.cs")],
        [_e("a", "concept", "A.md")],
    ), tmp_path)
    G = build_merge([_x([_n("a", "A.md", "document")], [])],
                    graph_path=gp, root=".", prune_sources=["D.cs"])
    assert "concept" in G and "d" not in G


def _save_raw(extraction, tmp_path) -> str:
    gp = Path(tmp_path) / "graph.json"
    gp.write_text(json.dumps({
        "directed": False,
        "multigraph": False,
        "nodes": extraction.get("nodes", []),
        "links": extraction.get("edges", []),
        "hyperedges": extraction.get("hyperedges", []),
    }), encoding="utf-8")
    return str(gp)


def test_raw_merge_sweeps_reextracted_base_stub_and_spares_others(tmp_path):
    """merge_raw_extraction mirrors build_merge's #4399/#5726 orphan sweep."""
    from graphify.build import merge_raw_extraction

    stub_a = {"id": "a", "label": "A", "file_type": "code", "source_file": ""}
    ext_stub = {
        "id": "ext_pkg", "label": "ext_pkg",
        "file_type": "concept", "type": "external", "external": True, "source_file": "",
    }
    gp = _save_raw({
        "nodes": [
            _n("b", "b.py"), _n("b_b", "b.py"), _n("c", "c.py"),
            stub_a, ext_stub,
            _n("shared", None), _n("lonely", None), _n("concept", None, "concept"),
        ],
        "edges": [
            _e("b_b", "a", "b.py", "inherits"),
            _e("b", "ext_pkg", "b.py", "imports_from"),
            _e("b", "shared", "b.py"),
            _e("c", "shared", "c.py"),
            _e("b", "concept", "b.py", "mentions"),
        ],
    }, tmp_path)

    merged = merge_raw_extraction({
        "nodes": [_n("a_py_a", "a.py"), _n("a_a", "a.py"), _n("b", "b.py"), _n("b_b", "b.py"), _n("solo", None)],
        "edges": [_e("b_b", "a_a", "b.py", "inherits")],
    }, graph_path=gp, root=str(tmp_path))

    node_ids = {n["id"] for n in merged["nodes"]}
    assert "a" not in node_ids
    assert "ext_pkg" not in node_ids
    assert {"a_py_a", "a_a", "b", "b_b", "c", "shared", "lonely", "solo", "concept"} <= node_ids


def test_raw_merge_spares_hyperedge_member_and_prune_stranded_semantic_node(tmp_path):
    """Raw merge preserves hyperedge members and semantic nodes stranded prior to prune."""
    from graphify.build import merge_raw_extraction

    he = {"id": "h1", "label": "grp", "nodes": ["c", "list"], "relation": "participate_in", "source_file": "C.md"}
    gp = _save_raw({
        "nodes": [_n("a", "A.md", "document"), _n("c", "C.md", "document"), _n("d", "D.cs"), _n("list", None), _n("concept", None, "document")],
        "edges": [_e("a", "concept", "A.md"), _e("d", "list", "D.cs")],
        "hyperedges": [he],
    }, tmp_path)

    merged = merge_raw_extraction(
        _x([_n("a", "A.md", "document")], []),
        graph_path=gp,
        prune_sources=["D.cs"],
        root=str(tmp_path),
    )
    node_ids = {n["id"] for n in merged["nodes"]}
    assert "concept" in node_ids
    assert "list" in node_ids
    assert "d" not in node_ids


def test_incremental_no_cluster_extract_matches_fresh_after_base_file_added(tmp_path):
    """#5726: repeated `graphify extract --code-only --no-cluster` drops resolved base stub."""
    import shutil
    import subprocess
    import sys

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "b.py").write_text(
        "from a import A\n\nclass B(A):\n    def m(self):\n        return self.n()\n",
        encoding="utf-8",
    )
    subprocess.run(
        [sys.executable, "-m", "graphify", "extract", ".", "--code-only", "--no-cluster"],
        cwd=proj, check=True, capture_output=True,
    )

    (proj / "a.py").write_text("class A:\n    def n(self):\n        return 1\n", encoding="utf-8")
    shutil.rmtree(proj / "graphify-out" / "cache", ignore_errors=True)
    subprocess.run(
        [sys.executable, "-m", "graphify", "extract", ".", "--code-only", "--no-cluster"],
        cwd=proj, check=True, capture_output=True,
    )
    inc = json.loads((proj / "graphify-out" / "graph.json").read_text(encoding="utf-8"))

    shutil.rmtree(proj / "graphify-out")
    subprocess.run(
        [sys.executable, "-m", "graphify", "extract", ".", "--code-only", "--no-cluster"],
        cwd=proj, check=True, capture_output=True,
    )
    fresh = json.loads((proj / "graphify-out" / "graph.json").read_text(encoding="utf-8"))

    assert {n["id"] for n in inc["nodes"]} == {n["id"] for n in fresh["nodes"]}
    assert "a" not in {n["id"] for n in inc["nodes"]}
    inc_edges = {(e["source"], e["target"], e["relation"]) for e in inc.get("links", inc.get("edges", []))}
    fresh_edges = {(e["source"], e["target"], e["relation"]) for e in fresh.get("links", fresh.get("edges", []))}
    assert inc_edges == fresh_edges
