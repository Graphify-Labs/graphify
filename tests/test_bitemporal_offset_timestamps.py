"""Regression tests for bitemporal timestamps with UTC offsets."""
from __future__ import annotations

import pytest

from graphify import bitemporal as bt


def _node(label: str) -> dict:
    return {"id": "n", "label": label, "file_type": "code", "source_file": "x.py"}


def _snapshot(label: str) -> dict:
    return {"nodes": [_node(label)], "links": []}


def test_ingest_normalizes_equivalent_instants_without_creating_versions() -> None:
    history = bt.empty_history()
    bt.ingest(
        history, _snapshot("Same"),
        valid_time="2026-01-01T00:00:00+01:00",
        tx_time="2026-01-01T00:00:00+01:00",
    )

    report = bt.ingest(
        history, _snapshot("Same"),
        valid_time="2025-12-31T23:00:00+00:00",
        tx_time="2025-12-31T23:00:00+00:00",
    )

    assert report.unchanged == 1
    assert len(history["nodes"]["n"]) == 1
    assert history["nodes"]["n"][0]["valid_from"] == "2025-12-31T23:00:00+00:00"


def test_ingest_classifies_offset_later_snapshot_as_valid_time_revision() -> None:
    history = bt.empty_history()
    bt.ingest(
        history, _snapshot("Old"),
        valid_time="2026-01-01T00:00:00+01:00",
        tx_time="2026-01-01T00:00:00+01:00",
    )

    report = bt.ingest(
        history, _snapshot("New"),
        valid_time="2025-12-31T23:30:00+00:00",
        tx_time="2026-01-01T00:30:00+01:00",
    )

    assert report.revised == 1
    assert report.superseded == 0
    view = bt.as_of(
        history,
        valid_at="2025-12-31T23:15:00+00:00",
        tx_at="2026-01-02T00:00:00+00:00",
    )
    assert [node["label"] for node in view["nodes"]] == ["Old"]


def test_valid_latest_policy_compares_offset_instants() -> None:
    history = bt.empty_history()
    bt.ingest(
        history, _snapshot("Old"),
        valid_time="2026-01-01T00:00:00+01:00",
        tx_time="2026-01-01T00:00:00+01:00",
    )

    report = bt.ingest(
        history, _snapshot("New"),
        valid_time="2025-12-31T23:30:00+00:00",
        tx_time="2026-01-01T00:30:00+01:00",
        policy=bt.ConflictPolicy.VALID_LATEST,
    )

    assert report.revised == 1
    assert report.kept_existing == 0


def test_timeline_orders_versions_by_time_not_offset_spelling() -> None:
    history = bt.empty_history()
    bt.ingest(
        history, _snapshot("Old"),
        valid_time="2026-01-01T00:00:00+01:00",
        tx_time="2026-01-01T00:00:00+01:00",
    )
    bt.ingest(
        history, _snapshot("New"),
        valid_time="2025-12-31T23:30:00+00:00",
        tx_time="2026-01-01T00:30:00+01:00",
    )

    rows = bt.timeline(history, "n")

    assert [row["valid_from"] for row in rows] == [
        "2025-12-31T23:00:00+00:00",
        "2025-12-31T23:30:00+00:00",
    ]


def test_sqlite_as_of_normalizes_legacy_offset_versions(tmp_path) -> None:
    history = bt.empty_history()
    history["nodes"]["n"] = [
        {
            "valid_from": "2025-12-31T23:00:00+00:00",
            "valid_to": "2025-12-31T23:30:00+00:00",
            "tx_from": "2025-12-31T23:00:00+00:00",
            "tx_to": None,
            "attrs": _node("Old"),
        },
        {
            "valid_from": "2025-12-31T23:30:00+00:00",
            "valid_to": None,
            "tx_from": "2026-01-01T00:30:00+01:00",
            "tx_to": None,
            "attrs": _node("New"),
        },
    ]
    db = tmp_path / "legacy-history.db"
    bt.export_sqlite(history, db)

    view = bt.as_of_sqlite(
        db,
        valid_at="2025-12-31T23:15:00+00:00",
        tx_at="2026-01-02T00:00:00+00:00",
    )

    assert [node["label"] for node in view["nodes"]] == ["Old"]


def test_empty_query_times_default_to_current_view_in_json_sqlite_and_neighbors(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(bt, "now_iso", lambda: "2026-01-03T00:00:00+00:00")
    history = bt.empty_history()
    bt.ingest(
        history, _snapshot("Old"),
        valid_time="2026-01-01T00:00:00+00:00",
        tx_time="2026-01-01T00:00:00+00:00",
    )
    bt.ingest(
        history, _snapshot("New"),
        valid_time="2026-01-02T00:00:00+00:00",
        tx_time="2026-01-02T00:00:00+00:00",
    )
    db = tmp_path / "empty-query-time.db"
    bt.export_sqlite(history, db)

    assert [n["label"] for n in bt.as_of(history, valid_at="", tx_at="")["nodes"]] == ["New"]
    assert [n["label"] for n in bt.as_of_sqlite(db, valid_at="", tx_at="")["nodes"]] == ["New"]
    assert bt.neighbors(history, "n", valid_at="", tx_at="")["node"]["label"] == "New"
    assert bt.neighbors_sqlite(db, "n", valid_at="", tx_at="")["node"]["label"] == "New"


def test_comma_fraction_keeps_sub_microsecond_precision() -> None:
    stamp = "2026-01-01T01:00:00,0000001+01:00"
    assert bt._timestamp_storage(stamp) == "2026-01-01T00:00:00.0000001+00:00"


@pytest.mark.parametrize("prefix", ["123456", "000000"])
def test_sub_microsecond_offsets_do_not_collapse_to_one_timestamp(prefix: str) -> None:
    history = bt.empty_history()
    first = f"2026-01-01T00:00:00.{prefix}1+00:00"
    second = f"2026-01-01T00:00:00.{prefix}2+00:00"
    bt.ingest(history, _snapshot("Old"), valid_time=first, tx_time=first)
    report = bt.ingest(history, _snapshot("New"), valid_time=second, tx_time=second)

    assert report.revised == 1
    rows = history["nodes"]["n"]
    assert rows[0]["valid_from"] == first
    assert rows[0]["valid_to"] == second
    assert rows[1]["valid_from"] == second


def test_sqlite_as_of_matches_json_for_offset_instants(tmp_path) -> None:
    history = bt.empty_history()
    bt.ingest(
        history, _snapshot("Old"),
        valid_time="2026-01-01T00:00:00+01:00",
        tx_time="2026-01-01T00:00:00+01:00",
    )
    bt.ingest(
        history, _snapshot("New"),
        valid_time="2025-12-31T23:30:00+00:00",
        tx_time="2026-01-01T00:30:00+01:00",
    )
    db = tmp_path / "history.db"
    bt.export_sqlite(history, db)
    query = {
        "valid_at": "2025-12-31T23:15:00+00:00",
        "tx_at": "2026-01-02T00:00:00+00:00",
    }

    json_view = bt.as_of(history, **query)
    sqlite_view = bt.as_of_sqlite(db, **query)

    assert [node["label"] for node in json_view["nodes"]] == ["Old"]
    assert [node["label"] for node in sqlite_view["nodes"]] == ["Old"]


def test_sqlite_normalizes_legacy_non_utc_offset_version_rows(tmp_path) -> None:
    # A history written before the instant-comparison fix can hold version rows
    # whose boundaries still carry a non-UTC offset. export_sqlite must normalize
    # those to UTC so the SQLite range queries (which compare raw strings against
    # a normalized query) agree with the JSON path. Regression for #6404: the PR
    # normalized only the commits table, leaving these rows mis-compared.
    history = bt.empty_history()
    history["nodes"]["n"] = [{
        "valid_from": "2026-01-01T04:00:00+05:00",  # == 2025-12-31T23:00:00Z
        "valid_to": None,
        "tx_from": "2026-01-01T04:00:00+05:00",
        "tx_to": None,
        "attrs": _node("Old"),
    }]
    db = tmp_path / "legacy-offset-rows.db"
    bt.export_sqlite(history, db)

    query = {
        "valid_at": "2025-12-31T23:30:00+00:00",  # after the row's UTC valid_from
        "tx_at": "2026-06-01T00:00:00+00:00",
    }
    json_view = [node["label"] for node in bt.as_of(history, **query)["nodes"]]
    sqlite_view = [node["label"] for node in bt.as_of_sqlite(db, **query)["nodes"]]

    assert json_view == ["Old"]
    assert sqlite_view == json_view
