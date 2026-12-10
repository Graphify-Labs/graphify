"""A malformed node id must not abort build_merge's MATLAB inheritance prepass."""
import pytest

from graphify.build import build_from_json, build_merge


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


@pytest.mark.parametrize("metadata", [["language", "matlab"], "matlab"])
def test_build_from_json_tolerates_non_dict_metadata(metadata):
    nodes = [
        {"id": "caller", "label": "caller()", "source_file": "a.py",
         "file_type": "code", "source_location": "L1", "metadata": metadata},
        {"id": "callee", "label": "callee()", "source_file": "b.py",
         "file_type": "code", "source_location": "L1"},
    ]
    edge = {"source": "caller", "target": "callee", "relation": "calls",
            "source_file": "a.py", "confidence": "EXTRACTED",
            "confidence_score": 1.0, "weight": 1.0}
    G = build_from_json({"nodes": nodes, "edges": [edge]})
    assert "caller" in G.nodes and "callee" in G.nodes
    assert G.has_edge("caller", "callee")
