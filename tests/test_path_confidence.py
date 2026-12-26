"""`path` reports the path's overall confidence: its weakest hop (#4885).

Each hop was labelled on its own, so a path with one INFERRED or AMBIGUOUS hop
among EXTRACTED ones read as a list of independent tags. The CLI and the MCP
`shortest_path` tool now end with one summary line naming the weakest hop,
ranked by `_CONFIDENCE_RANK` and then by the lowest `confidence_score`.
"""
from __future__ import annotations

import json

from networkx.readwrite import json_graph

import graphify.__main__ as mainmod
from graphify.build import build_from_json
from graphify.serve import _MAX_SHORTEST_PATHS, _path_confidence_line, _shortest_path_text

REPORT_SUMMARY = "Path confidence: INFERRED (weakest hop 2: dispatches_to, score 0.75)"


def _node(nid, label):
    return {"id": nid, "label": label, "file_type": "code", "source_file": "Report.cs"}


def _report_graph():
    """The graph `graphify update` builds for the issue's Report.cs repro."""
    return build_from_json({
        "nodes": [
            _node("report_exporter_run", ".Run()"),
            _node("report_ireport_build", ".Build()"),
            _node("report_pdfreport_build", ".Build()"),
        ],
        "edges": [
            {"source": "report_exporter_run", "target": "report_ireport_build",
             "relation": "calls", "confidence": "INFERRED", "confidence_score": 0.85,
             "source_file": "Report.cs", "source_location": "L7"},
            {"source": "report_ireport_build", "target": "report_pdfreport_build",
             "relation": "dispatches_to", "confidence": "INFERRED", "confidence_score": 0.75,
             "source_file": "Report.cs", "source_location": "L2"},
        ],
        "hyperedges": [],
    })


def test_cli_path_prints_weakest_hop(monkeypatch, tmp_path, capsys):
    p = tmp_path / "graph.json"
    p.write_text(json.dumps(json_graph.node_link_data(_report_graph(), edges="links")))
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv", [
        "graphify", "path", "report_exporter_run", "report_pdfreport_build", "--graph", str(p)])
    mainmod.main()
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "Shortest path (2 hops):"
    assert lines[2] == REPORT_SUMMARY


def test_mcp_shortest_path_prints_weakest_hop():
    out = _shortest_path_text(_report_graph(), {"source": "report_exporter_run",
                                                "target": "report_pdfreport_build"})
    assert out.splitlines()[-1] == REPORT_SUMMARY


def _e(rel, conf=None, score=None, **kw):
    d = {"relation": rel, **kw}
    if conf is not None:
        d["confidence"] = conf
    if score is not None:
        d["confidence_score"] = score
    return d


def test_tier_outranks_score():
    hops = [[_e("calls", "EXTRACTED", 1.0)], [_e("uses", "AMBIGUOUS", 0.9)],
            [_e("calls", "INFERRED", 0.5)]]
    assert _path_confidence_line(hops) == "Path confidence: AMBIGUOUS (weakest hop 2: uses, score 0.9)"


def test_lowest_score_breaks_a_tier_tie_and_missing_score_is_not_weaker():
    hops = [[_e("calls", "INFERRED")], [_e("calls", "INFERRED", 0.6)], [_e("calls", "INFERRED", 0.8)]]
    assert _path_confidence_line(hops) == "Path confidence: INFERRED (weakest hop 2: calls, score 0.6)"


def test_all_extracted_without_scores_names_first_hop():
    hops = [[_e("imports", "EXTRACTED")], [_e("calls", "EXTRACTED")]]
    assert _path_confidence_line(hops) == "Path confidence: EXTRACTED (weakest hop 1: imports)"


def test_extracted_score_is_neither_printed_nor_ranked():
    """EXTRACTED stays bare, like the hop tags; a stored 1.0 must not pick the hop."""
    hops = [[_e("imports", "EXTRACTED")], [_e("calls", "EXTRACTED", 1.0)]]
    assert _path_confidence_line(hops) == "Path confidence: EXTRACTED (weakest hop 1: imports)"


def test_extracted_path_from_built_graph_prints_no_score():
    G = build_from_json({
        "nodes": [_node("report_exporter", "Exporter"), _node("report_exporter_run", ".Run()")],
        "edges": [{"source": "report_exporter", "target": "report_exporter_run",
                   "relation": "method", "confidence": "EXTRACTED", "confidence_score": 1.0,
                   "source_file": "Report.cs", "source_location": "L7"}],
        "hyperedges": [],
    })
    out = _shortest_path_text(G, {"source": "report_exporter", "target": "report_exporter_run"})
    assert out.splitlines()[-1] == "Path confidence: EXTRACTED (weakest hop 1: method)"


def test_non_finite_score_is_treated_as_missing():
    hops = [[_e("calls", "INFERRED", float("nan"))], [_e("calls", "INFERRED", 0.7)]]
    assert _path_confidence_line(hops) == "Path confidence: INFERRED (weakest hop 2: calls, score 0.7)"


def test_parallel_edges_and_also_seen_count_toward_their_hop():
    hops = [
        [_e("calls", "EXTRACTED"), _e("references", "INFERRED", 0.7)],
        [_e("calls", "EXTRACTED", also_seen=[{"confidence": "AMBIGUOUS", "confidence_score": 0.2}])],
    ]
    assert _path_confidence_line(hops) == "Path confidence: AMBIGUOUS (weakest hop 2: calls, score 0.2)"


def test_hop_without_confidence_makes_path_unknown():
    hops = [[_e("calls", "EXTRACTED")], [_e("calls")]]
    assert _path_confidence_line(hops) == "Path confidence: unknown (hop 2: calls has no confidence tag)"


def _two_route_graph():
    """Two equal-length (2-hop) routes A -> C: a strong one via B1 (all
    EXTRACTED) and a weak one via B2 (an AMBIGUOUS hop). #4881 second half:
    the reported confidence must reflect the weakest route, not whichever one
    networkx returns first."""
    def n(nid):
        return {"id": nid, "label": nid, "file_type": "code", "source_file": "m.py"}
    return build_from_json({
        "nodes": [n("A"), n("B1"), n("C"), n("B2")],
        "edges": [
            {"source": "A", "target": "B1", "relation": "calls",
             "confidence": "EXTRACTED", "source_file": "m.py", "source_location": "L1"},
            {"source": "B1", "target": "C", "relation": "calls",
             "confidence": "EXTRACTED", "source_file": "m.py", "source_location": "L2"},
            {"source": "A", "target": "B2", "relation": "calls",
             "confidence": "EXTRACTED", "source_file": "m.py", "source_location": "L3"},
            {"source": "B2", "target": "C", "relation": "dispatches_to",
             "confidence": "AMBIGUOUS", "confidence_score": 0.3,
             "source_file": "m.py", "source_location": "L4"},
        ],
        "hyperedges": [],
    })


def test_multiple_routes_report_the_weakest_route():
    """Among equal-length routes, the weakest route's confidence is surfaced."""
    G = _two_route_graph()
    out = _shortest_path_text(G, {"source": "A", "target": "C"})
    last = out.splitlines()[-1]
    # Must report the AMBIGUOUS (weak) route, not the EXTRACTED (strong) one,
    # and say it chose the weakest of the equal-length routes.
    assert "AMBIGUOUS" in last, out
    assert "weakest of 2 equal-length routes" in last, out


def test_single_route_has_no_equal_length_note():
    """A unique shortest path must not carry the multi-route suffix."""
    G = _report_graph()
    out = _shortest_path_text(G, {"source": "report_exporter_run", "target": "report_pdfreport_build"})
    assert "equal-length routes" not in out, out


def _hub_vs_real_graph():
    """Two equal-length (2-hop) routes A -> B: one through a sourceless
    import-hub node (no source_file, the json/os/etc. shape hundreds of
    unrelated files import) and one through a real file both hops carry
    identical EXTRACTED confidence for, so the existing weakest-hop tiebreak
    cannot distinguish them (#5153). "hub" is chosen to sort alphabetically
    before "real", matching the ordering that used to leak the hub route
    through once _path_search_graph's own deterministic sort (#2074) made
    enumeration order reproducible but not hub-aware.
    """
    return build_from_json({
        "nodes": [
            {"id": "A", "label": "A.py", "file_type": "code", "source_file": "a.py"},
            {"id": "hub", "label": "json", "file_type": "code", "source_file": ""},
            {"id": "real", "label": "real_helper.py", "file_type": "code", "source_file": "real_helper.py"},
            {"id": "B", "label": "B.py", "file_type": "code", "source_file": "b.py"},
        ],
        "edges": [
            {"source": "A", "target": "hub", "relation": "imports",
             "confidence": "EXTRACTED", "source_file": "a.py", "source_location": "L1"},
            {"source": "hub", "target": "B", "relation": "imports",
             "confidence": "EXTRACTED", "source_file": "b.py", "source_location": "L1"},
            {"source": "A", "target": "real", "relation": "contains",
             "confidence": "EXTRACTED", "source_file": "a.py", "source_location": "L2"},
            {"source": "real", "target": "B", "relation": "contains",
             "confidence": "EXTRACTED", "source_file": "real_helper.py", "source_location": "L1"},
        ],
        "hyperedges": [],
    })


def test_equal_length_route_through_a_sourceless_hub_is_not_preferred():
    """#5153: among equal-length, equally-confident routes, the one through a
    sourceless import-hub node must not be the one reported."""
    G = _hub_vs_real_graph()
    out = _shortest_path_text(G, {"source": "A", "target": "B"})
    assert "real_helper.py" in out, out
    assert " json " not in out and "-- json" not in out and "json --" not in out, out


def test_both_routes_through_hubs_still_resolves(tmp_path):
    """Control: when EVERY equal-length route goes through a sourceless node,
    the hub penalty ties and the existing weakest-hop rule still picks a
    route deterministically, rather than raising or refusing to answer."""
    G = build_from_json({
        "nodes": [
            {"id": "A", "label": "A.py", "file_type": "code", "source_file": "a.py"},
            {"id": "hub1", "label": "json", "file_type": "code", "source_file": ""},
            {"id": "hub2", "label": "os", "file_type": "code", "source_file": ""},
            {"id": "B", "label": "B.py", "file_type": "code", "source_file": "b.py"},
        ],
        "edges": [
            {"source": "A", "target": "hub1", "relation": "imports",
             "confidence": "EXTRACTED", "source_file": "a.py", "source_location": "L1"},
            {"source": "hub1", "target": "B", "relation": "imports",
             "confidence": "EXTRACTED", "source_file": "b.py", "source_location": "L1"},
            {"source": "A", "target": "hub2", "relation": "imports",
             "confidence": "EXTRACTED", "source_file": "a.py", "source_location": "L2"},
            {"source": "hub2", "target": "B", "relation": "imports",
             "confidence": "EXTRACTED", "source_file": "b.py", "source_location": "L2"},
        ],
        "hyperedges": [],
    })
    out = _shortest_path_text(G, {"source": "A", "target": "B"})
    assert "Shortest path" in out, out


def _package_hub_graph(with_real_route: bool = True):
    """The NestJS shape: two services that both import `@nestjs/common`.

    A JS/TS package import resolves to the `ref_<package>` node the
    package.json dependency entry declares, so the hub is a `file_type ==
    "concept"` node WITH a source_file (`package.json`), unlike the
    sourceless stubs #5153 handles. "ref_nestjs_common" sorts before "svc",
    so without hub awareness the package route is the one enumerated first.
    With `with_real_route`, an equal-length route through a real shared
    service file exists as well.
    """
    nodes = [
        {"id": "ctrl", "label": "orders.controller.ts", "file_type": "code", "source_file": "src/orders.controller.ts"},
        {"id": "ref_nestjs_common", "label": "@nestjs/common", "file_type": "concept",
         "source_file": "package.json", "source_location": "L12"},
        {"id": "roll", "label": "billing-renewal.service.ts", "file_type": "code", "source_file": "src/billing-renewal.service.ts"},
    ]
    edges = [
        {"source": "ctrl", "target": "ref_nestjs_common", "relation": "imports_from",
         "confidence": "EXTRACTED", "source_file": "src/orders.controller.ts", "source_location": "L1"},
        {"source": "roll", "target": "ref_nestjs_common", "relation": "imports_from",
         "confidence": "EXTRACTED", "source_file": "src/billing-renewal.service.ts", "source_location": "L1"},
    ]
    if with_real_route:
        nodes.append({"id": "svc", "label": "orders.service.ts", "file_type": "code", "source_file": "src/orders.service.ts"})
        edges += [
            {"source": "ctrl", "target": "svc", "relation": "imports_from",
             "confidence": "EXTRACTED", "source_file": "src/orders.controller.ts", "source_location": "L2"},
            {"source": "roll", "target": "svc", "relation": "imports_from",
             "confidence": "EXTRACTED", "source_file": "src/billing-renewal.service.ts", "source_location": "L2"},
        ]
    return build_from_json({"nodes": nodes, "edges": edges, "hyperedges": []})


def test_equal_length_route_through_a_package_ref_hub_is_not_preferred():
    """A `ref_` package node with a package.json source_file is a hub too:
    the route through the shared service file wins the tie."""
    G = _package_hub_graph()
    out = _shortest_path_text(G, {"source": "ctrl", "target": "roll", "undirected": True})
    assert "orders.service.ts" in out, out
    assert "@nestjs/common" not in out, out
    assert "Note:" not in out, out


def test_cli_path_avoids_a_package_ref_hub(monkeypatch, tmp_path, capsys):
    """`graphify path --undirected` shares `_weakest_shortest_path`, so it
    avoids the package hub the same way."""
    p = tmp_path / "graph.json"
    p.write_text(json.dumps(json_graph.node_link_data(_package_hub_graph(), edges="links")))
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv", [
        "graphify", "path", "ctrl", "roll", "--undirected", "--graph", str(p)])
    mainmod.main()
    out = capsys.readouterr().out
    assert "orders.service.ts" in out, out
    assert "@nestjs/common" not in out, out


def test_path_only_through_a_package_hub_carries_a_note(monkeypatch, tmp_path, capsys):
    """When every shortest route goes through a package hub, the path is still
    reported (it is a true shortest path) but with a note saying it may not
    reflect a real relationship, in both the MCP tool and the CLI."""
    G = _package_hub_graph(with_real_route=False)
    out = _shortest_path_text(G, {"source": "ctrl", "target": "roll", "undirected": True})
    assert out.startswith("Shortest path (2 hops):"), out
    note = out.splitlines()[-1]
    assert note.startswith("Note: this path goes through @nestjs/common"), out

    p = tmp_path / "graph.json"
    # A fresh graph: the MCP call above cached its search graph on G.graph.
    p.write_text(json.dumps(json_graph.node_link_data(
        _package_hub_graph(with_real_route=False), edges="links")))
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv", [
        "graphify", "path", "ctrl", "roll", "--undirected", "--graph", str(p)])
    mainmod.main()
    assert capsys.readouterr().out.splitlines()[-1] == note


def test_package_hub_as_an_endpoint_is_not_flagged():
    """Endpoints are what the caller asked about: a path that ends at the
    package node is answered without the hub note."""
    G = _package_hub_graph(with_real_route=False)
    out = _shortest_path_text(G, {"source": "ctrl", "target": "ref_nestjs_common"})
    assert out.startswith("Shortest path (1 hops):"), out
    assert "Note:" not in out, out


def test_local_code_node_with_a_ref_prefixed_id_is_not_a_hub():
    """Only `concept` nodes in the `ref_` namespace count: a local file whose
    id happens to start with `ref_` (e.g. `ref_utils.py`) is real code."""
    G = build_from_json({
        "nodes": [
            {"id": "A", "label": "a.py", "file_type": "code", "source_file": "a.py"},
            {"id": "ref_utils", "label": "ref_utils.py", "file_type": "code", "source_file": "ref_utils.py"},
            {"id": "B", "label": "b.py", "file_type": "code", "source_file": "b.py"},
        ],
        "edges": [
            {"source": "A", "target": "ref_utils", "relation": "imports_from",
             "confidence": "EXTRACTED", "source_file": "a.py", "source_location": "L1"},
            {"source": "ref_utils", "target": "B", "relation": "imports_from",
             "confidence": "EXTRACTED", "source_file": "ref_utils.py", "source_location": "L1"},
        ],
        "hyperedges": [],
    })
    out = _shortest_path_text(G, {"source": "A", "target": "B"})
    assert "ref_utils.py" in out and "Note:" not in out, out


def _many_package_hubs_graph(with_real_route: bool):
    """More equal-length package routes than `_MAX_SHORTEST_PATHS` enumerates.

    `ctrl` and `roll` both import every package. The `ref_` ids sort before
    "svc", so the one route through a real shared file falls past the cap.
    """
    names = [("ref_pkg_%03d" % i, "@scope/pkg-%03d" % i) for i in range(_MAX_SHORTEST_PATHS + 20)]
    nodes = [
        {"id": "ctrl", "label": "orders.controller.ts", "file_type": "code", "source_file": "src/orders.controller.ts"},
        {"id": "roll", "label": "billing-renewal.service.ts", "file_type": "code",
         "source_file": "src/billing-renewal.service.ts"},
        *({"id": nid, "label": label, "file_type": "concept", "source_file": "package.json"} for nid, label in names),
    ]
    middle = [nid for nid, _ in names]
    if with_real_route:
        nodes.append({"id": "svc", "label": "orders.service.ts", "file_type": "code",
                      "source_file": "src/orders.service.ts"})
        middle.append("svc")
    edges = [
        {"source": end, "target": mid, "relation": "imports_from", "confidence": "EXTRACTED",
         "source_file": f"src/{end}.ts", "source_location": f"L{i + 1}"}
        for end in ("ctrl", "roll") for i, mid in enumerate(middle)
    ]
    return build_from_json({"nodes": nodes, "edges": edges, "hyperedges": []})


def test_hub_free_route_past_the_enumeration_cap_is_still_found():
    """The cap bounds how many tied routes are ranked. It must not hide the one
    route that avoids a hub, nor let the note deny that it exists."""
    G = _many_package_hubs_graph(with_real_route=True)
    out = _shortest_path_text(G, {"source": "ctrl", "target": "roll", "undirected": True})
    assert "orders.service.ts" in out, out
    assert "@scope/pkg-" not in out and "Note:" not in out, out
    assert "256+ equal-length routes" in out, out


def test_hub_note_holds_when_the_enumeration_was_capped():
    """Capped and every tied route uses a hub: the note is still shown."""
    G = _many_package_hubs_graph(with_real_route=False)
    out = _shortest_path_text(G, {"source": "ctrl", "target": "roll", "undirected": True})
    assert out.startswith("Shortest path (2 hops):"), out
    assert out.splitlines()[-1].startswith("Note: this path goes through @scope/pkg-"), out
