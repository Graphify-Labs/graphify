"""Regression tests for malformed entries and non-string fields in semantic_cleanup."""

from __future__ import annotations

from graphify.semantic_cleanup import sanitize_semantic_fragment


def test_sanitize_skips_non_dict_entries_and_non_string_fields() -> None:
    prose = (
        "Decision: cache extracted AST fragments in graphify-out/cache so "
        "unchanged files never re-run expensive tree-sitter passes across runs."
    )
    fragment = {
        "nodes": [
            "bad-node-str",
            None,
            42,
            {"id": None, "label": "null_id"},
            {"id": 123, "label": "int_id"},
            {"id": ["unhashable"], "label": "list_id"},
            {"id": "bad_ft", "label": None, "file_type": ["unhashable"]},
            {"id": "rat_none", "label": None, "file_type": "rationale"},
            {"id": "rat_ok", "label": prose, "file_type": "rationale"},
            {"id": "svc", "label": "CacheService", "file_type": "code", "rationale": 123},
            {"id": "cfg", "label": 999, "file_type": None},
        ],
        "edges": [
            "bad-edge-str",
            None,
            {"source": ["unhashable"], "target": "svc", "relation": "rationale_for"},
            {"source": "rat_none", "target": "svc", "relation": "rationale_for"},
            {"source": "rat_ok", "target": "svc", "relation": "rationale_for"},
            {"source": "svc", "target": "cfg", "relation": "uses"},
        ],
        "hyperedges": [
            "bad-hyperedge",
            None,
            {"id": "he1", "label": "Group", "nodes": ["svc", "cfg", None, 123]},
            {"id": "he_drop", "label": "Dropped", "nodes": ["rat_ok"]},
        ],
    }

    cleaned = sanitize_semantic_fragment(fragment)
    node_ids = {n["id"] for n in cleaned["nodes"]}

    assert {"bad_ft", "svc", "cfg"} == node_ids
    svc = next(n for n in cleaned["nodes"] if n["id"] == "svc")
    assert prose in svc["rationale"]
    assert cleaned["edges"] == [{"source": "svc", "target": "cfg", "relation": "uses"}]
    assert len(cleaned["hyperedges"]) == 1
    assert cleaned["hyperedges"][0]["nodes"] == ["svc", "cfg"]


def test_sanitize_handles_non_list_containers() -> None:
    fragment = {
        "nodes": "not-a-list",
        "edges": None,
        "hyperedges": "not-a-list",
    }

    cleaned = sanitize_semantic_fragment(fragment)

    assert cleaned["nodes"] == []
    assert cleaned["edges"] == []
    assert cleaned["hyperedges"] == []
