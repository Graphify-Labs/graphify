"""Regression tests for historical node-label selection."""
from __future__ import annotations

from graphify import bitemporal as bt


def test_timeline_matches_a_historical_node_label() -> None:
    history = bt.empty_history()
    bt.ingest(
        history,
        {"nodes": [{"id": "src_store_save", "label": "save()", "source_file": "store.py"}],
         "links": []},
        valid_time="2026-01-01T00:00:00+00:00",
        tx_time="2026-01-01T00:00:00+00:00",
    )
    bt.ingest(
        history,
        {"nodes": [{"id": "src_store_save", "label": "persist()", "source_file": "store.py"}],
         "links": []},
        valid_time="2026-01-02T00:00:00+00:00",
        tx_time="2026-01-02T00:00:00+00:00",
    )

    rows = bt.timeline(history, "save()")

    assert len(rows) == 2
    assert {row["entity"] for row in rows} == {"src_store_save"}


def test_historical_label_selector_does_not_match_unrelated_nodes() -> None:
    history = bt.empty_history()
    bt.ingest(
        history,
        {"nodes": [{"id": "first", "label": "save()", "source_file": "a.py"},
                   {"id": "second", "label": "other()", "source_file": "b.py"}],
         "links": []},
        valid_time="2026-01-01T00:00:00+00:00",
        tx_time="2026-01-01T00:00:00+00:00",
    )
    bt.ingest(
        history,
        {"nodes": [{"id": "first", "label": "persist()", "source_file": "a.py"},
                   {"id": "second", "label": "save()", "source_file": "b.py"}],
         "links": []},
        valid_time="2026-01-02T00:00:00+00:00",
        tx_time="2026-01-02T00:00:00+00:00",
    )

    rows = bt.timeline(history, "save()")

    assert {row["entity"] for row in rows} == {"first", "second"}
    assert len(rows) == 4


def test_cite_targets_include_a_historical_node_label() -> None:
    history = bt.empty_history()
    bt.ingest(
        history,
        {"nodes": [{"id": "src_store_save", "label": "save()", "source_file": "store.py"}],
         "links": []},
        valid_time="2026-01-01T00:00:00+00:00",
        tx_time="2026-01-01T00:00:00+00:00",
    )
    bt.ingest(
        history,
        {"nodes": [{"id": "src_store_save", "label": "persist()", "source_file": "store.py"}],
         "links": []},
        valid_time="2026-01-02T00:00:00+00:00",
        tx_time="2026-01-02T00:00:00+00:00",
    )

    rows = list(bt._iter_cite_targets(history, "save()"))

    assert len(rows) == 1
    assert rows[0][0:2] == ("node", "persist()")
