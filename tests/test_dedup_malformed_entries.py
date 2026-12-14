"""Regression tests for malformed non-dict entries and null labels in graphify.dedup."""

from __future__ import annotations

from graphify.dedup import deduplicate_entities


def test_dedup_skips_non_dict_nodes_edges_and_hyperedges() -> None:
    nodes = [
        "not-a-dict",
        None,
        42,
        {"id": "cache_service", "label": "Cache Service", "source_file": "test.md"},
        {"id": "cache_service_2", "label": "cache service", "source_file": "test.md"},
        {"id": "null_lbl", "label": None, "source_file": None, "file_type": "document"},
        {"id": "int_lbl", "label": 999, "source_file": "doc3.md", "file_type": "document"},
    ]
    edges = [
        "bad-edge",
        None,
        {"source": "cache_service_2", "target": "int_lbl", "relation": "references"},
    ]
    hyperedges = [
        "bad-hyperedge",
        None,
        {"id": "he1", "label": "Pipeline", "nodes": ["cache_service", "cache_service_2", "int_lbl"]},
    ]
    remap: dict[str, str] = {}

    deduped_nodes, deduped_edges = deduplicate_entities(
        nodes,  # type: ignore[arg-type]
        edges,  # type: ignore[arg-type]
        communities={"cache_service": 0, "cache_service_2": 0, "null_lbl": 0, "int_lbl": 0},
        hyperedges=hyperedges,  # type: ignore[arg-type]
        remap_out=remap,
    )

    surviving_ids = {n["id"] for n in deduped_nodes}
    assert len(remap) == 1
    winner_id = "cache_service" if "cache_service" in surviving_ids else "cache_service_2"
    loser_id = "cache_service_2" if winner_id == "cache_service" else "cache_service"
    assert remap == {loser_id: winner_id}
    assert surviving_ids == {winner_id, "null_lbl", "int_lbl"}
    assert len(deduped_edges) == 1
    assert deduped_edges[0]["source"] == winner_id
    assert deduped_edges[0]["target"] == "int_lbl"
    assert hyperedges[2]["nodes"] == [winner_id, "int_lbl"]  # type: ignore[index]


def test_dedup_handles_non_dict_entries_with_single_valid_node() -> None:
    nodes = ["stray", None, {"id": "only", "label": None, "source_file": None}]
    edges = ["stray-edge", None]

    deduped_nodes, deduped_edges = deduplicate_entities(
        nodes,  # type: ignore[arg-type]
        edges,  # type: ignore[arg-type]
        communities={"only": 0},
    )

    assert [n["id"] for n in deduped_nodes] == ["only"]
    assert deduped_edges == []
