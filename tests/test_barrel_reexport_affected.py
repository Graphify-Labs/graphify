"""Tests for #5730: preserving barrel re_exports when the target imports the barrel."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import networkx as nx

from graphify.affected import affected_nodes, load_graph
from graphify.analyze import find_import_cycles
from graphify.build import build_from_json
from graphify.export import to_json
from graphify.extract import extract
from graphify.watch import _rebuild_code


def _extract_files(root: Path, files: dict[str, str]):
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return extract(
        [root / rel for rel in files],
        cache_root=Path(tempfile.mkdtemp()),
        root=root,
        parallel=False,
    )


def _node_by_sf(graph, sf: str) -> str:
    for nid, data in graph.nodes(data=True):
        if data.get("source_file") == sf and data.get("source_location") == "L1":
            return str(nid)
    raise AssertionError(f"missing file node for {sf}")


def test_barrel_reexport_and_type_import_preserves_affected_chain_both_orders(tmp_path):
    """#5730: undirected default graph must preserve the barrel's re_exports leg for affected()."""
    cases = [
        ("src/lib/index.ts", "src/lib/thing.ts"),
        ("src/lib/z_index.ts", "src/lib/a_thing.ts"),
    ]
    for barrel_rel, target_rel in cases:
        sub = tmp_path / Path(barrel_rel).stem
        sub.mkdir()
        target_stem = Path(target_rel).stem
        barrel_stem = Path(barrel_rel).stem
        files = {
            barrel_rel: (
                "export interface Status { code: string }\n"
                f"export {{ createThing }} from './{target_stem}.js';\n"
            ),
            target_rel: (
                f"import type {{ Status }} from './{barrel_stem}.js';\n"
                "export function createThing(): Status { return { code: 'ok' }; }\n"
            ),
            "src/app.ts": (
                f"import {{ createThing }} from './lib/{barrel_stem}.js';\n"
                "export function run() { return createThing(); }\n"
            ),
        }
        res = _extract_files(sub, files)
        G = build_from_json({"nodes": res["nodes"], "edges": res["edges"], "hyperedges": []}, root=str(sub))

        # In-memory undirected graph traversal
        target_id = _node_by_sf(G, target_rel)
        barrel_id = _node_by_sf(G, barrel_rel)
        app_id = _node_by_sf(G, "src/app.ts")
        in_mem_hits = {h.node_id for h in affected_nodes(G, target_id, depth=4)}
        assert barrel_id in in_mem_hits
        assert app_id in in_mem_hits
        assert find_import_cycles(G) == []

        # Round-trip through graph.json and load_graph()
        gp = sub / "graph.json"
        assert to_json(G, {}, str(gp), force=True)
        G_loaded = load_graph(gp)
        loaded_hits = affected_nodes(G_loaded, target_id, depth=4)
        loaded_ids = {h.node_id for h in loaded_hits}
        assert barrel_id in loaded_ids
        assert app_id in loaded_ids
        barrel_hit = next(h for h in loaded_hits if h.node_id == barrel_id)
        assert barrel_hit.via_relation in ("re_exports", "imports_from")
        assert barrel_hit.via_file == barrel_rel


def test_runtime_barrel_reexport_cycle_is_still_reported(tmp_path):
    """Runtime re_exports + runtime imports_from between two files closes an import cycle."""
    res = _extract_files(
        tmp_path,
        {
            "src/index.ts": "export const val = 1;\nexport { helper } from './helper.js';\n",
            "src/helper.ts": "import { val } from './index.js';\nexport function helper() { return val; }\n",
        },
    )
    G = build_from_json({"nodes": res["nodes"], "edges": res["edges"], "hyperedges": []}, root=str(tmp_path))
    cycles = [sorted(Path(p).name for p in c["cycle"]) for c in find_import_cycles(G)]
    assert cycles == [["helper.ts", "index.ts"]]


def test_incremental_watch_clears_reverse_relation_when_reverse_leg_removed(tmp_path):
    """watch._rebuild_code must drop stale reverse_relation when the reverse file removes its edge."""
    src = tmp_path / "src" / "lib"
    src.mkdir(parents=True)
    barrel = src / "index.ts"
    thing = src / "thing.ts"
    barrel.write_text(
        "export interface Status { code: string }\n"
        "export { createThing } from './thing.js';\n",
        encoding="utf-8",
    )
    thing.write_text(
        "import type { Status } from './index.js';\n"
        "export function createThing(): Status { return { code: 'ok' }; }\n",
        encoding="utf-8",
    )

    assert _rebuild_code(tmp_path, acquire_lock=False, force=True)
    gp = tmp_path / "graphify-out" / "graph.json"
    G1 = load_graph(gp)
    assert any(h.node_id == "src_lib_index" for h in affected_nodes(G1, "src_lib_thing", depth=2))

    # Stop barrel from re-exporting thing.ts while keeping thing.ts's import_type from index.ts.
    barrel.write_text("export interface Status { code: string }\n", encoding="utf-8")
    assert _rebuild_code(tmp_path, changed_paths=[barrel], acquire_lock=False, force=True)
    data2 = json.loads(gp.read_text(encoding="utf-8"))
    for link in data2["links"]:
        assert not link.get("reverse_relation")
        assert not link.get("reverse_relations")
    G2 = load_graph(gp)
    assert not any(h.node_id == "src_lib_index" for h in affected_nodes(G2, "src_lib_thing", depth=2))



def test_directed_reverse_relation_respects_stored_edge_direction():
    """Filtering for reverse_relation on directed views must not emit reverse endpoints."""
    edge_attrs = {
        "_src": "A",
        "_tgt": "B",
        "relation": "imports_from",
        "source_file": "a.ts",
        "source_location": "L1",
        "reverse_relation": "re_exports",
        "reverse_source_file": "b.ts",
        "reverse_source_location": "L2",
    }

    undir = nx.Graph()
    undir.add_node("A", label="a.ts", source_file="a.ts")
    undir.add_node("B", label="b.ts", source_file="b.ts")
    undir.add_edge("A", "B", **edge_attrs)
    directed_view = undir.to_directed()

    multidir = nx.MultiDiGraph()
    multidir.add_node("A", label="a.ts", source_file="a.ts")
    multidir.add_node("B", label="b.ts", source_file="b.ts")
    multidir.add_edge("B", "A", **edge_attrs)

    for G in (directed_view, multidir):
        # B -> A carries reverse_relation="re_exports", so only B depends on A via re_exports.
        assert affected_nodes(G, "B", depth=1, relations={"re_exports"}) == []
        rev_hits = affected_nodes(G, "A", depth=1, relations={"re_exports"})
        assert [(h.node_id, h.via_relation, h.via_file) for h in rev_hits] == [("B", "re_exports", "b.ts")]

        # A -> B carries forward relation="imports_from", so only A depends on B via imports_from.
        fwd_hits = affected_nodes(G, "B", depth=1, relations={"imports_from"})
        assert [(h.node_id, h.via_relation, h.via_file) for h in fwd_hits] == [("A", "imports_from", "a.ts")]
        assert affected_nodes(G, "A", depth=1, relations={"imports_from"}) == []


def test_reverse_preserves_both_imports_from_and_re_exports(tmp_path):
    """When the reverse file both imports and re-exports the target, both relations survive."""
    extraction = {
        "nodes": [
            {"id": "a_file", "label": "a.ts", "source_file": "a.ts", "source_location": "L1"},
            {"id": "b_file", "label": "b.ts", "source_file": "b.ts", "source_location": "L1"},
        ],
        "edges": [
            {
                "source": "a_file",
                "target": "b_file",
                "relation": "imports_from",
                "confidence": "EXTRACTED",
                "source_file": "a.ts",
                "source_location": "L1",
                "type_only": True,
            },
            {
                "source": "b_file",
                "target": "a_file",
                "relation": "imports_from",
                "confidence": "EXTRACTED",
                "source_file": "b.ts",
                "source_location": "L2",
            },
            {
                "source": "b_file",
                "target": "a_file",
                "relation": "re_exports",
                "confidence": "EXTRACTED",
                "source_file": "b.ts",
                "source_location": "L4",
            },
        ],
        "hyperedges": [],
    }
    G = build_from_json(extraction, root=str(tmp_path))
    gp = tmp_path / "graph.json"
    assert to_json(G, {}, str(gp), force=True)
    G_loaded = load_graph(gp)

    for graph in (G, G_loaded):
        imp_hits = affected_nodes(graph, "a_file", depth=1, relations={"imports_from"})
        assert [(h.node_id, h.via_relation, h.via_file, h.via_location) for h in imp_hits] == [
            ("b_file", "imports_from", "b.ts", "L2")
        ]
        reexp_hits = affected_nodes(graph, "a_file", depth=1, relations={"re_exports"})
        assert [(h.node_id, h.via_relation, h.via_file, h.via_location) for h in reexp_hits] == [
            ("b_file", "re_exports", "b.ts", "L4")
        ]


def test_runtime_reverse_import_promotes_location_over_type_only_reverse_import(tmp_path):
    """A runtime reverse import overrides a prior type-only reverse leg's primary location."""
    extraction = {
        "nodes": [
            {"id": "a_file", "label": "a.ts", "source_file": "a.ts", "source_location": "L1"},
            {"id": "b_file", "label": "b.ts", "source_file": "b.ts", "source_location": "L1"},
        ],
        "edges": [
            {
                "source": "a_file",
                "target": "b_file",
                "relation": "imports_from",
                "confidence": "EXTRACTED",
                "source_file": "a.ts",
                "source_location": "L1",
            },
            {
                "source": "b_file",
                "target": "a_file",
                "relation": "imports_from",
                "confidence": "EXTRACTED",
                "source_file": "b.ts",
                "source_location": "L1",
                "type_only": True,
            },
            {
                "source": "b_file",
                "target": "a_file",
                "relation": "imports_from",
                "confidence": "EXTRACTED",
                "source_file": "b.ts",
                "source_location": "L5",
            },
        ],
        "hyperedges": [],
    }
    G = build_from_json(extraction, root=str(tmp_path))
    edge = G["a_file"]["b_file"]
    assert edge.get("reverse_import") is True
    rev_imp = edge["reverse_relations"]["imports_from"]
    assert rev_imp["source_file"] == "b.ts"
    assert rev_imp["source_location"] == "L5"
    assert "non_runtime" not in rev_imp
    assert rev_imp["also_seen"] == [1, 5]

    hits = affected_nodes(G, "a_file", depth=1, relations={"imports_from"})
    assert [(h.node_id, h.via_relation, h.via_location, h.via_lines) for h in hits] == [
        ("b_file", "imports_from", "L5", (1, 5))
    ]
