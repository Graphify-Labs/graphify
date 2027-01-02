"""get_neighbors: the ``direction`` option and truncation that keeps both sides visible.

On a large TypeScript graph, a service file imported by 11 files came back from
get_neighbors at the default 2000-token budget as "showing 47 of 68 lines", every
one of them ``-->``: the importers were cut entirely, and nothing in the output said
they existed.
"""
from __future__ import annotations

import json
import re

from graphify.serve import (
    _cut_lines_to_budget,
    _direction_arg,
    _load_graph,
    _neighbor_lines,
    _render_neighbors,
)

N_OUT = 60
N_IN = 3


def _hub_graph_json(tmp_path) -> str:
    """`svc` imports N_OUT modules (one also by a `calls` edge) and is imported by N_IN files."""
    nodes = [{"id": "svc", "label": "svc.ts", "source_file": "src/svc.ts", "source_location": "L1"}]
    links = []
    for i in range(N_OUT):
        nodes.append({"id": f"dep{i}", "label": f"dependency_module_{i:02d}.ts", "source_file": f"src/dep{i}.ts"})
        links.append({"source": "svc", "target": f"dep{i}", "relation": "imports_from",
                      "confidence": "EXTRACTED", "source_file": "src/svc.ts", "source_location": f"L{i + 2}"})
    links.append({"source": "svc", "target": "dep0", "relation": "calls",
                  "confidence": "EXTRACTED", "source_file": "src/svc.ts", "source_location": "L90"})
    for i in range(N_IN):
        nodes.append({"id": f"user{i}", "label": f"importer_{i}.ts", "source_file": f"src/user{i}.ts"})
        links.append({"source": f"user{i}", "target": "svc", "relation": "imports_from",
                      "confidence": "EXTRACTED", "source_file": f"src/user{i}.ts", "source_location": "L3"})
    links.append({"source": "user0", "target": "svc", "relation": "calls",
                  "confidence": "EXTRACTED", "source_file": "src/user0.ts", "source_location": "L40"})
    p = tmp_path / "graph.json"
    p.write_text(json.dumps({"directed": True, "multigraph": True, "graph": {},
                             "nodes": nodes, "links": links}), encoding="utf-8")
    return str(p)


def _out(lines):
    return [line for line in lines if line.startswith("  --> ")]


def _in(lines):
    return [line for line in lines if line.startswith("  <-- ")]


def test_direction_arg_defaults_to_both_and_normalises():
    assert _direction_arg({}) == ("both", None)
    assert _direction_arg({"direction": None}) == ("both", None)
    assert _direction_arg({"direction": "  "}) == ("both", None)
    assert _direction_arg({"direction": "IN"}) == ("in", None)
    assert _direction_arg({"direction": " out "}) == ("out", None)
    assert _direction_arg({"direction": "both"}) == ("both", None)


def test_direction_arg_rejects_other_values_with_an_error_string():
    for bad in ("incoming", "up", 1, True, ["in"]):
        direction, err = _direction_arg({"direction": bad})
        assert direction == "", bad
        assert err == "error: direction must be one of: in, out, both", bad


def test_neighbor_lines_direction_in_out_both(tmp_path):
    G = _load_graph(_hub_graph_json(tmp_path))
    both = _neighbor_lines(G, "svc")
    assert len(_out(both)) == N_OUT + 1 and len(_in(both)) == N_IN + 1
    assert _neighbor_lines(G, "svc", direction="both") == both  # default unchanged

    incoming = _neighbor_lines(G, "svc", direction="in")
    assert incoming == _in(both)
    assert {re.search(r"importer_\d", line).group(0) for line in incoming} == {
        f"importer_{i}" for i in range(N_IN)
    }

    outgoing = _neighbor_lines(G, "svc", direction="out")
    assert outgoing == _out(both)


def test_neighbor_lines_relation_filter_combines_with_direction(tmp_path):
    G = _load_graph(_hub_graph_json(tmp_path))
    in_calls = _neighbor_lines(G, "svc", rel_filter="calls", direction="in")
    assert len(in_calls) == 1 and "importer_0.ts [calls]" in in_calls[0], in_calls
    out_calls = _neighbor_lines(G, "svc", rel_filter="calls", direction="out")
    assert len(out_calls) == 1 and "dependency_module_00.ts [calls]" in out_calls[0], out_calls


def test_direction_follows_src_tgt_markers_on_a_flipped_arc(tmp_path):
    """A legacy canonicalized file can store an arc flipped, with the true direction in
    `_src`/`_tgt` (#2309). `importer` imports `svc` and `svc` imports `dep`, both flipped."""
    nodes = [{"id": n, "label": f"{n}.ts", "source_file": f"src/{n}.ts"}
             for n in ("svc", "importer", "dep", "plain")]
    links = [
        {"source": "svc", "target": "importer", "_src": "importer", "_tgt": "svc", "relation": "imports_from",
         "confidence": "EXTRACTED", "source_file": "src/importer.ts", "source_location": "L3"},
        {"source": "dep", "target": "svc", "_src": "svc", "_tgt": "dep", "relation": "imports_from",
         "confidence": "EXTRACTED", "source_file": "src/svc.ts", "source_location": "L1"},
        {"source": "svc", "target": "plain", "relation": "imports_from",
         "confidence": "EXTRACTED", "source_file": "src/svc.ts", "source_location": "L2"},
        {"source": "svc", "target": "svc", "relation": "calls",
         "confidence": "EXTRACTED", "source_file": "src/svc.ts", "source_location": "L9"},
    ]
    p = tmp_path / "graph.json"
    p.write_text(json.dumps({"directed": True, "multigraph": True, "graph": {},
                             "nodes": nodes, "links": links}), encoding="utf-8")
    G = _load_graph(str(p))

    def labels(lines):
        return sorted(line.split()[1] for line in lines)

    incoming = _neighbor_lines(G, "svc", direction="in")
    assert incoming == _in(incoming) and labels(incoming) == ["importer.ts", "svc.ts"], incoming
    outgoing = _neighbor_lines(G, "svc", direction="out")
    assert outgoing == _out(outgoing) and labels(outgoing) == ["dep.ts", "plain.ts", "svc.ts"], outgoing
    assert _neighbor_lines(G, "svc") == outgoing + incoming


def test_direction_ignores_unusable_src_markers(tmp_path):
    """A null, empty or dangling `_src` says nothing: the stored arc order stands."""
    for i, marker in enumerate((None, "", "gone")):
        nodes = [{"id": n, "label": f"{n}.ts", "source_file": f"src/{n}.ts"} for n in ("svc", "importer", "dep")]
        links = [
            {"source": "importer", "target": "svc", "_src": marker, "_tgt": marker, "relation": "imports_from",
             "confidence": "EXTRACTED", "source_file": "src/importer.ts", "source_location": "L3"},
            {"source": "svc", "target": "dep", "_src": marker, "_tgt": marker, "relation": "imports_from",
             "confidence": "EXTRACTED", "source_file": "src/svc.ts", "source_location": "L1"},
        ]
        p = tmp_path / f"graph{i}.json"
        p.write_text(json.dumps({"directed": True, "multigraph": True, "graph": {},
                                 "nodes": nodes, "links": links}), encoding="utf-8")
        G = _load_graph(str(p))
        incoming = _neighbor_lines(G, "svc", direction="in")
        outgoing = _neighbor_lines(G, "svc", direction="out")
        assert len(incoming) == 1 and "importer.ts" in incoming[0], (marker, incoming)
        assert len(outgoing) == 1 and "dep.ts" in outgoing[0], (marker, outgoing)


def test_truncated_both_still_reports_the_incoming_side(tmp_path):
    G = _load_graph(_hub_graph_json(tmp_path))
    edges = _neighbor_lines(G, "svc")
    out = _render_neighbors("Neighbors of svc.ts:", edges, token_budget=300, direction="both")
    assert out.startswith("[!] TRUNCATED:"), out
    body = out.split("\n\n", 1)[1]
    # The cut kept only outgoing edges ...
    assert "  <-- " not in body
    # ... but the counts line right under the header says the importers exist and how to get them.
    assert body.startswith("Neighbors of svc.ts:\n"), body
    counts = body.splitlines()[1]
    assert f"{N_OUT + 1} outgoing -->" in counts and f"{N_IN + 1} incoming <--" in counts, counts
    assert 'direction="in"' in counts
    # The narrowing hint in the TRUNCATED notice mentions direction too.
    assert 'direction="in"' in out.splitlines()[0]


def test_direction_in_lists_every_importer_within_the_same_budget(tmp_path):
    G = _load_graph(_hub_graph_json(tmp_path))
    out = _render_neighbors(
        "Neighbors of svc.ts:", _neighbor_lines(G, "svc", direction="in"), token_budget=300, direction="in"
    )
    assert "TRUNCATED" not in out
    assert len(_in(out.splitlines())) == N_IN + 1
    assert "outgoing" not in out  # no counts line for a one-sided listing


def test_output_that_fits_the_budget_is_unchanged(tmp_path):
    """No counts line and no reordering when nothing is cut: same bytes as before."""
    G = _load_graph(_hub_graph_json(tmp_path))
    header = "Neighbors of svc.ts:"
    edges = _neighbor_lines(G, "svc")
    out = _render_neighbors(header, edges, token_budget=100_000, direction="both")
    assert out == _cut_lines_to_budget([header, *edges], 100_000, "unused")
    assert out == "\n".join([header, *edges])
