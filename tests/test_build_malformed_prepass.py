"""A malformed node id must not abort build_merge's MATLAB inheritance prepass."""
from graphify.build import build_merge


def _chunk():
    return {"nodes": [
        {"id": "good", "label": "good", "source_file": "a.py",
         "file_type": "code", "_origin": "ast", "source_location": "L1"},
        {"id": ["bad"], "label": "bad", "source_file": "b.py",
         "file_type": "code", "_origin": "ast", "source_location": "L1"},
    ], "edges": [], "hyperedges": []}


def test_build_merge_drops_malformed_node_instead_of_crashing(tmp_path):
    G = build_merge([_chunk()], graph_path=tmp_path / "graph.json", root=tmp_path)
    assert "good" in G.nodes
    assert list(G.nodes) == ["good"]
