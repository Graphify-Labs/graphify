"""Tests for the bitemporal history layer (graphify/bitemporal.py).

Covers the two time axes, idempotence, line-move noise suppression, valid-time
tombstoning, the three conflict-resolution policies, as-of materialization along
both axes, timeline, stats, and round-trip persistence.
"""
from __future__ import annotations

import json
import subprocess

import pytest

from graphify import bitemporal as bt
from graphify.bitemporal import ConflictPolicy as CP


def _graph(nodes, edges):
    return {"nodes": nodes, "links": edges, "directed": True, "multigraph": False}


def _node(nid, label=None, loc="L1", **extra):
    return {"id": nid, "label": label or nid, "file_type": "code",
            "source_file": "a.blood", "source_location": loc, **extra}


def _edge(src, tgt, rel="calls", conf="EXTRACTED", weight=1.0, loc="L1", **extra):
    return {"source": src, "target": tgt, "relation": rel, "confidence": conf,
            "weight": weight, "source_location": loc, **extra}


# --- basics ---------------------------------------------------------------

def test_first_ingest_adds_all_facts_open():
    h = bt.empty_history()
    g = _graph([_node("a"), _node("b")], [_edge("a", "b")])
    r = bt.ingest(h, g, valid_time="2026-01-01T00:00:00+00:00",
                  tx_time="2026-01-01T00:00:00+00:00")
    assert r.added == 3 and r.superseded == 0 and r.tombstoned == 0
    cur = bt._current(h["nodes"]["a"])
    assert cur["valid_to"] is None and cur["tx_to"] is None


def test_reingest_identical_is_idempotent():
    h = bt.empty_history()
    g = _graph([_node("a"), _node("b")], [_edge("a", "b")])
    bt.ingest(h, g, valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-01-01T00:00:00+00:00")
    r = bt.ingest(h, g, valid_time="2026-01-02T00:00:00+00:00", tx_time="2026-01-02T00:00:00+00:00")
    assert r.added == 0 and r.superseded == 0 and r.unchanged == 3
    assert len(h["nodes"]["a"]) == 1  # no new version


def test_line_move_is_not_a_change():
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a", loc="L1")], []),
              valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-01-01T00:00:00+00:00")
    # same fact, different line only
    r = bt.ingest(h, _graph([_node("a", loc="L99")], []),
                  valid_time="2026-01-02T00:00:00+00:00", tx_time="2026-01-02T00:00:00+00:00")
    assert r.unchanged == 1 and r.superseded == 0
    assert len(h["nodes"]["a"]) == 1


def test_disappeared_fact_is_tombstoned_not_deleted():
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a"), _node("b")], [_edge("a", "b")]),
              valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-01-01T00:00:00+00:00")
    r = bt.ingest(h, _graph([_node("a")], []),  # b and the edge are gone
                  valid_time="2026-01-02T00:00:00+00:00", tx_time="2026-01-02T00:00:00+00:00")
    assert r.tombstoned == 2  # node b + edge a->b
    cur_b = bt._current(h["nodes"]["b"])
    assert cur_b["valid_to"] == "2026-01-02T00:00:00+00:00"  # closed, still present
    assert "b" in h["nodes"]  # not deleted


# --- conflict resolution --------------------------------------------------

def test_different_valid_time_is_a_revision():
    # A change across two snapshots (distinct valid times) is a valid-time
    # succession: the old value was true until the new commit; its belief stays
    # open, only its valid interval closes.
    h = bt.empty_history()
    bt.ingest(h, _graph([], [_edge("a", "b", conf="EXTRACTED")]),
              valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-01-01T00:00:00+00:00")
    r = bt.ingest(h, _graph([], [_edge("a", "b", conf="INFERRED")]),
                  valid_time="2026-01-02T00:00:00+00:00", tx_time="2026-01-02T00:00:00+00:00",
                  policy=CP.TX_LATEST, scope_full=False)
    assert r.revised == 1 and r.superseded == 0
    key = bt.edge_key(_edge("a", "b"))
    versions = h["edges"][key]
    assert len(versions) == 2
    assert versions[0]["valid_to"] == "2026-01-02T00:00:00+00:00"  # old value closed
    assert versions[0]["tx_to"] is None  # ...but still a correct belief for its window
    assert bt._current(versions)["attrs"]["confidence"] == "INFERRED"


def test_same_valid_time_is_a_tx_correction():
    # Re-extracting the same snapshot (same valid time) with a different answer is
    # a transaction-time correction: the old belief's tx interval closes.
    h = bt.empty_history()
    bt.ingest(h, _graph([], [_edge("a", "b", conf="EXTRACTED")]),
              valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-01-01T00:00:00+00:00")
    r = bt.ingest(h, _graph([], [_edge("a", "b", conf="INFERRED")]),
                  valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-05-01T00:00:00+00:00",
                  policy=CP.TX_LATEST, scope_full=False)
    assert r.superseded == 1 and r.revised == 0
    key = bt.edge_key(_edge("a", "b"))
    versions = h["edges"][key]
    assert versions[0]["tx_to"] == "2026-05-01T00:00:00+00:00"  # old belief closed
    assert bt._current(versions)["attrs"]["confidence"] == "INFERRED"


def test_confidence_policy_keeps_stronger_fact():
    h = bt.empty_history()
    bt.ingest(h, _graph([], [_edge("a", "b", conf="EXTRACTED")]),
              valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-01-01T00:00:00+00:00")
    # an INFERRED fact must NOT clobber an EXTRACTED one under the confidence policy
    r = bt.ingest(h, _graph([], [_edge("a", "b", conf="INFERRED")]),
                  valid_time="2026-01-02T00:00:00+00:00", tx_time="2026-01-02T00:00:00+00:00",
                  policy=CP.CONFIDENCE, scope_full=False)
    assert r.kept_existing == 1 and r.superseded == 0
    key = bt.edge_key(_edge("a", "b"))
    assert bt._current(h["edges"][key])["attrs"]["confidence"] == "EXTRACTED"


def test_confidence_policy_upgrades_to_stronger_fact():
    h = bt.empty_history()
    bt.ingest(h, _graph([], [_edge("a", "b", conf="INFERRED")]),
              valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-01-01T00:00:00+00:00")
    r = bt.ingest(h, _graph([], [_edge("a", "b", conf="EXTRACTED")]),
                  valid_time="2026-01-02T00:00:00+00:00", tx_time="2026-01-02T00:00:00+00:00",
                  policy=CP.CONFIDENCE, scope_full=False)
    assert r.revised == 1  # distinct valid time -> succession to the stronger value
    key = bt.edge_key(_edge("a", "b"))
    assert bt._current(h["edges"][key])["attrs"]["confidence"] == "EXTRACTED"


def test_valid_latest_policy_rejects_older_snapshot():
    h = bt.empty_history()
    bt.ingest(h, _graph([], [_edge("a", "b", conf="EXTRACTED")]),
              valid_time="2026-06-01T00:00:00+00:00", tx_time="2026-06-02T00:00:00+00:00")
    # a later ingestion carrying an OLDER valid time (e.g. replaying an old commit)
    r = bt.ingest(h, _graph([], [_edge("a", "b", conf="INFERRED")]),
                  valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-06-03T00:00:00+00:00",
                  policy=CP.VALID_LATEST, scope_full=False)
    assert r.kept_existing == 1 and r.superseded == 0


# --- as-of materialization ------------------------------------------------

def test_reappearance_after_tombstone_reopens():
    # A fact removed and later re-added must reopen a fresh valid interval, not be
    # mistaken for an unchanged tombstoned version (regression: it stayed invisible
    # in every reconstruction after re-addition).
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("foo")], []),
              valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-01-01T00:00:00+00:00")
    bt.ingest(h, _graph([], []),  # removed
              valid_time="2026-02-01T00:00:00+00:00", tx_time="2026-02-01T00:00:00+00:00")
    r = bt.ingest(h, _graph([_node("foo")], []),  # re-added, same attrs
                  valid_time="2026-03-01T00:00:00+00:00", tx_time="2026-03-01T00:00:00+00:00")
    assert r.reappeared == 1 and r.unchanged == 0 and r.added == 0
    assert len(h["nodes"]["foo"]) == 2
    tx = "2026-06-01T00:00:00+00:00"
    present = lambda d: "foo" in {n["id"] for n in
                                  bt.as_of(h, valid_at=d, tx_at=tx)["nodes"]}
    assert present("2026-01-15T00:00:00+00:00")       # originally present
    assert not present("2026-02-15T00:00:00+00:00")   # gap stays empty
    assert present("2026-03-15T00:00:00+00:00")       # reappeared, visible again


def test_reappearance_changed_does_not_extend_over_the_gap():
    # Regression (found by the real-repo reconstruction test): a node tombstoned
    # at c1 and reappearing CHANGED at c2 must not have its old valid interval
    # stretched across the absence gap -- that leaked the node into every
    # reconstruction inside the gap (EXTRA nodes).
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("x", label="A")], []),
              valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-01-01T00:00:00+00:00")
    bt.ingest(h, _graph([], []),  # x removed
              valid_time="2026-02-01T00:00:00+00:00", tx_time="2026-02-01T00:00:00+00:00")
    bt.ingest(h, _graph([_node("x", label="B")], []),  # x back, changed
              valid_time="2026-03-01T00:00:00+00:00", tx_time="2026-03-01T00:00:00+00:00")
    tx = "2026-06-01T00:00:00+00:00"

    def label_at(d):
        ns = [n for n in bt.as_of(h, valid_at=d, tx_at=tx)["nodes"] if n["id"] == "x"]
        return ns[0]["label"] if ns else None

    assert label_at("2026-01-15T00:00:00+00:00") == "A"   # original value
    assert label_at("2026-02-15T00:00:00+00:00") is None  # gap stays empty, no leak
    assert label_at("2026-03-15T00:00:00+00:00") == "B"   # new value after reappearance


def test_as_of_now_excludes_tombstoned():
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a"), _node("b")], []),
              valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-01-01T00:00:00+00:00")
    bt.ingest(h, _graph([_node("a")], []),
              valid_time="2026-01-02T00:00:00+00:00", tx_time="2026-01-02T00:00:00+00:00")
    g = bt.as_of(h, valid_at="2026-06-01T00:00:00+00:00", tx_at="2026-06-01T00:00:00+00:00")
    ids = {n["id"] for n in g["nodes"]}
    assert ids == {"a"}  # b tombstoned out of the current valid view


def test_as_of_past_valid_time_shows_tombstoned_fact():
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a"), _node("b")], []),
              valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-01-01T00:00:00+00:00")
    bt.ingest(h, _graph([_node("a")], []),
              valid_time="2026-01-02T00:00:00+00:00", tx_time="2026-01-02T00:00:00+00:00")
    # as of a valid instant while b still existed
    g = bt.as_of(h, valid_at="2026-01-01T12:00:00+00:00", tx_at="2026-06-01T00:00:00+00:00")
    assert {n["id"] for n in g["nodes"]} == {"a", "b"}


def test_as_of_past_transaction_time_shows_old_belief():
    h = bt.empty_history()
    bt.ingest(h, _graph([], [_edge("a", "b", conf="EXTRACTED")]),
              valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-01-01T00:00:00+00:00")
    bt.ingest(h, _graph([], [_edge("a", "b", conf="INFERRED")]),
              valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-05-01T00:00:00+00:00",
              policy=CP.TX_LATEST, scope_full=False)
    # as known before the correction, the belief was EXTRACTED
    g = bt.as_of(h, valid_at="2026-06-01T00:00:00+00:00", tx_at="2026-02-01T00:00:00+00:00")
    assert g["links"][0]["confidence"] == "EXTRACTED"
    # as known today, it is INFERRED
    g2 = bt.as_of(h, valid_at="2026-06-01T00:00:00+00:00", tx_at="2026-06-01T00:00:00+00:00")
    assert g2["links"][0]["confidence"] == "INFERRED"


# --- timeline / stats / persistence --------------------------------------

def test_at_commit_reconstructs_each_commit():
    # The commit-ordinal axis reconstructs each snapshot exactly, independent of
    # dates. c0: {a,b}; c1 adds c; c2 removes b.
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a"), _node("b")], []),
              valid_time="2026-01-01T00:00:00+00:00", tx_time="t0", commit="sha0")
    bt.ingest(h, _graph([_node("a"), _node("b"), _node("c")], []),
              valid_time="2026-02-01T00:00:00+00:00", tx_time="t1", commit="sha1")
    bt.ingest(h, _graph([_node("a"), _node("c")], []),
              valid_time="2026-03-01T00:00:00+00:00", tx_time="t2", commit="sha2")
    ids = lambda sha: {n["id"] for n in bt.at_commit(h, sha)["nodes"]}
    assert ids("sha0") == {"a", "b"}
    assert ids("sha1") == {"a", "b", "c"}
    assert ids("sha2") == {"a", "c"}


def test_at_commit_is_date_independent():
    # Two commits sharing the SAME committer date (a real collision) still
    # reconstruct distinctly by commit ordinal, which as_of-by-date cannot do.
    same = "2026-01-01T00:00:00+00:00"
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a")], []), valid_time=same, tx_time="t0", commit="sha0")
    bt.ingest(h, _graph([_node("a"), _node("b")], []), valid_time=same, tx_time="t1", commit="sha1")
    assert {n["id"] for n in bt.at_commit(h, "sha0")["nodes"]} == {"a"}
    assert {n["id"] for n in bt.at_commit(h, "sha1")["nodes"]} == {"a", "b"}


def test_at_commit_short_sha_and_errors():
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a")], []), valid_time="2026-01-01T00:00:00+00:00",
              tx_time="t0", commit="abcdef1234567890")
    assert {n["id"] for n in bt.at_commit(h, "abcdef")["nodes"]} == {"a"}
    import pytest
    with pytest.raises(KeyError):
        bt.at_commit(h, "deadbeef")


def test_at_commit_reappearance_across_commits():
    # A symbol removed then re-added reconstructs per commit on the commit axis.
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("x")], []), valid_time="2026-01-01T00:00:00+00:00",
              tx_time="t0", commit="s0")
    bt.ingest(h, _graph([], []), valid_time="2026-02-01T00:00:00+00:00",
              tx_time="t1", commit="s1")
    bt.ingest(h, _graph([_node("x")], []), valid_time="2026-03-01T00:00:00+00:00",
              tx_time="t2", commit="s2")
    present = lambda sha: "x" in {n["id"] for n in bt.at_commit(h, sha)["nodes"]}
    assert present("s0") and not present("s1") and present("s2")


def test_timeline_reports_versions():
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a", label="alpha")], []),
              valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-01-01T00:00:00+00:00")
    bt.ingest(h, _graph([], []),  # a disappears
              valid_time="2026-02-01T00:00:00+00:00", tx_time="2026-02-01T00:00:00+00:00")
    rows = bt.timeline(h, "a")
    assert len(rows) == 1
    assert rows[0]["valid_to"] == "2026-02-01T00:00:00+00:00"
    assert rows[0]["open"] is True  # belief still current, only valid-time closed


def test_stats_counts_live_and_tombstoned():
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a"), _node("b")], [_edge("a", "b")]),
              valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-01-01T00:00:00+00:00")
    bt.ingest(h, _graph([_node("a")], []),
              valid_time="2026-02-01T00:00:00+00:00", tx_time="2026-02-01T00:00:00+00:00")
    s = bt.stats(h)
    assert s["node_entities"] == 2 and s["node_live"] == 1 and s["node_tombstoned"] == 1
    assert s["edge_tombstoned"] == 1


def test_save_load_round_trip(tmp_path):
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a")], []),
              valid_time="2026-01-01T00:00:00+00:00", tx_time="2026-01-01T00:00:00+00:00")
    p = tmp_path / "history.json"
    bt.save_history(p, h)
    h2 = bt.load_history(p)
    assert h2["schema"] == bt.SCHEMA
    assert bt._current(h2["nodes"]["a"])["attrs"]["label"] == "a"


def test_load_rejects_non_history_file(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text(json.dumps({"nodes": [], "links": []}))  # a graph, not a history
    import pytest
    with pytest.raises(ValueError):
        bt.load_history(p)


def test_now_iso_honours_override(monkeypatch):
    monkeypatch.setenv("GRAPHIFY_NOW", "2030-03-03T03:03:03+00:00")
    assert bt.now_iso() == "2030-03-03T03:03:03+00:00"


def test_git_commit_time_on_this_repo():
    # graphify itself is a git repo; the helper should return an ISO stamp.
    import graphify
    root = str(__import__("pathlib").Path(graphify.__file__).resolve().parent.parent)
    stamp = bt.git_commit_time(root)
    assert stamp is None or stamp.endswith("+00:00")


# --- source citations (gap #2) -------------------------------------------

def test_parse_loc():
    assert bt._parse_loc("L123") == (123, 123)
    assert bt._parse_loc("L123-L130") == (123, 130)
    assert bt._parse_loc("L130-L123") == (123, 130)  # normalized
    assert bt._parse_loc(None) is None
    assert bt._parse_loc("") is None
    assert bt._parse_loc("no-digits") is None


def _run_git(cwd, *args):
    import os
    import subprocess
    env = {**os.environ,
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "-C", str(cwd), *args], check=True,
                   capture_output=True, text=True, env=env)


def _head(cwd):
    import subprocess
    return subprocess.run(["git", "-C", str(cwd), "rev-parse", "HEAD"],
                          capture_output=True, text=True).stdout.strip()


def test_cite_reads_commit_accurate_text(tmp_path):
    # The same symbol sits at a stable line (L2) across two commits, but the line
    # TEXT differs per commit and differs again in the uncommitted work tree.
    # cite must read the text from the requested commit's blob, and the work tree
    # for the current view -- proving on-demand, commit-accurate citation with no
    # stored passages.
    repo = tmp_path / "r"
    repo.mkdir()
    _run_git(repo, "init", "-q")
    m = repo / "m.py"
    m.write_text("import x\nclass Foo:  # v1\n    pass\n")
    _run_git(repo, "add", "m.py")
    _run_git(repo, "commit", "-q", "-m", "c0")
    sha0 = _head(repo)
    m.write_text("import x\nclass Foo:  # v2\n    pass\n")
    _run_git(repo, "commit", "-qam", "c1")
    sha1 = _head(repo)
    m.write_text("import x\nclass Foo:  # v3\n    pass\n")  # uncommitted work tree

    node = {"id": "Foo", "label": "Foo", "file_type": "code",
            "source_file": "m.py", "source_location": "L2"}
    h = bt.empty_history()
    bt.ingest(h, _graph([node], []), valid_time="2026-01-01T00:00:00+00:00",
              tx_time="2026-01-01T00:00:00+00:00", commit=sha0)
    bt.ingest(h, _graph([node], []), valid_time="2026-01-02T00:00:00+00:00",
              tx_time="2026-01-02T00:00:00+00:00", commit=sha1)

    worktree = bt.cite(h, "Foo", repo_root=repo)
    assert worktree[0]["source"] == "worktree"
    assert worktree[0]["text"][0]["line"] == "class Foo:  # v3"

    at0 = bt.cite(h, "Foo", repo_root=repo, sha=sha0)
    assert at0[0]["text"][0]["line"] == "class Foo:  # v1"
    at1 = bt.cite(h, "Foo", repo_root=repo, sha=sha1)
    assert at1[0]["text"][0]["line"] == "class Foo:  # v2"


def test_cite_context_window(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _run_git(repo, "init", "-q")
    (repo / "m.py").write_text("a\nb\nTARGET\nd\ne\n")
    _run_git(repo, "add", "m.py")
    _run_git(repo, "commit", "-q", "-m", "c0")
    node = {"id": "T", "label": "T", "file_type": "code",
            "source_file": "m.py", "source_location": "L3"}
    h = bt.empty_history()
    bt.ingest(h, _graph([node], []), valid_time="2026-01-01T00:00:00+00:00",
              tx_time="2026-01-01T00:00:00+00:00", commit=_head(repo))
    rows = bt.cite(h, "T", repo_root=repo, context=1)
    assert [c["n"] for c in rows[0]["text"]] == [2, 3, 4]
    assert [c["line"] for c in rows[0]["text"]] == ["b", "TARGET", "d"]


def test_cite_graceful_misses(tmp_path):
    # No source location, and a file that is not in the work tree: both report a
    # reason with text None rather than raising.
    h = bt.empty_history()
    no_loc = {"id": "n", "label": "n", "file_type": "code"}
    gone = {"id": "g", "label": "g", "file_type": "code",
            "source_file": "absent.py", "source_location": "L5"}
    bt.ingest(h, _graph([no_loc, gone], []), valid_time="2026-01-01T00:00:00+00:00",
              tx_time="2026-01-01T00:00:00+00:00")
    by = {r["entity"]: r for r in bt.cite(h, "n", repo_root=tmp_path)
          + bt.cite(h, "g", repo_root=tmp_path)}
    assert by["n"]["text"] is None and "location" in by["n"]["reason"]
    assert by["g"]["text"] is None and by["g"]["reason"]


# --- external sqlite store (gap #3) --------------------------------------

def _norm(graph):
    return (sorted(json.dumps(n, sort_keys=True) for n in graph["nodes"]),
            sorted(json.dumps(e, sort_keys=True) for e in graph["links"]))


def _multi_commit_history():
    # c0 {a,b | a->b}; c1 adds c and b->c; c2 removes b, swaps to a->c.
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a"), _node("b")], [_edge("a", "b")]),
              valid_time="2026-01-01T00:00:00+00:00",
              tx_time="2026-01-01T00:00:00+00:00", commit="sha0aaa")
    bt.ingest(h, _graph([_node("a"), _node("b"), _node("c")],
                        [_edge("a", "b"), _edge("b", "c")]),
              valid_time="2026-02-01T00:00:00+00:00",
              tx_time="2026-02-01T00:00:00+00:00", commit="sha1bbb")
    bt.ingest(h, _graph([_node("a"), _node("c")], [_edge("a", "c")]),
              valid_time="2026-03-01T00:00:00+00:00",
              tx_time="2026-03-01T00:00:00+00:00", commit="sha2ccc")
    return h


def test_sqlite_at_commit_matches_json(tmp_path):
    h = _multi_commit_history()
    db = tmp_path / "h.db"
    summary = bt.export_sqlite(h, db)
    assert summary["commits"] == 3 and summary["versions"] > 0
    for sha in ("sha0aaa", "sha1bbb", "sha2ccc"):
        assert _norm(bt.at_commit(h, sha)) == _norm(bt.at_commit_sqlite(db, sha))


def test_sqlite_as_of_matches_json(tmp_path):
    h = _multi_commit_history()
    db = tmp_path / "h.db"
    bt.export_sqlite(h, db)
    for v in ("2026-01-15T00:00:00+00:00", "2026-02-15T00:00:00+00:00",
              "2026-03-15T00:00:00+00:00"):
        assert _norm(bt.as_of(h, valid_at=v)) == _norm(bt.as_of_sqlite(db, valid_at=v))


def test_sqlite_short_sha_and_errors(tmp_path):
    import pytest
    h = _multi_commit_history()
    db = tmp_path / "h.db"
    bt.export_sqlite(h, db)
    assert _norm(bt.at_commit_sqlite(db, "sha1")) == _norm(bt.at_commit(h, "sha1bbb"))
    with pytest.raises(KeyError):
        bt.at_commit_sqlite(db, "nope999")


def _nbr_norm(sub):
    return (sub["node"] and json.dumps(sub["node"], sort_keys=True),
            sorted(json.dumps(e, sort_keys=True) for e in sub["edges"]),
            sorted(json.dumps(n, sort_keys=True) for n in sub["neighbors"]))


def test_neighbors_subset_view():
    h = _multi_commit_history()
    # at c1: b is connected to a (a->b) and c (b->c).
    sub = bt.neighbors(h, "b", sha="sha1bbb")
    assert sub["node"]["id"] == "b"
    rels = sorted((e["source"], e["target"]) for e in sub["edges"])
    assert rels == [("a", "b"), ("b", "c")]
    assert sorted(n["id"] for n in sub["neighbors"]) == ["a", "c"]
    # at c2: b is gone, so its neighbourhood is empty.
    gone = bt.neighbors(h, "b", sha="sha2ccc")
    assert gone["node"] is None and gone["edges"] == []


def test_neighbors_sqlite_matches_json(tmp_path):
    h = _multi_commit_history()
    db = tmp_path / "h.db"
    bt.export_sqlite(h, db)
    for sha in ("sha0aaa", "sha1bbb", "sha2ccc"):
        for node in ("a", "b", "c"):
            assert _nbr_norm(bt.neighbors(h, node, sha=sha)) == \
                   _nbr_norm(bt.neighbors_sqlite(db, node, sha=sha))
    # current/live view and a valid-time view also agree
    assert _nbr_norm(bt.neighbors(h, "a")) == _nbr_norm(bt.neighbors_sqlite(db, "a"))
    v = "2026-02-15T00:00:00+00:00"
    assert _nbr_norm(bt.neighbors(h, "c", valid_at=v)) == \
           _nbr_norm(bt.neighbors_sqlite(db, "c", valid_at=v))


def test_sqlite_export_overwrites(tmp_path):
    db = tmp_path / "h.db"
    bt.export_sqlite(_multi_commit_history(), db)
    first = db.stat().st_size
    # a smaller history must fully replace, not append to, the old store
    small = bt.empty_history()
    bt.ingest(small, _graph([_node("a")], []), valid_time="2026-01-01T00:00:00+00:00",
              tx_time="2026-01-01T00:00:00+00:00", commit="only")
    bt.export_sqlite(small, db)
    assert _norm(bt.at_commit_sqlite(db, "only")) == _norm(bt.at_commit(small, "only"))
    assert db.stat().st_size <= first


@pytest.mark.parametrize(
    "argv",
    [
        ["graphify", "history", "neighbors", "--at-commit", "abc123"],
        ["graphify", "history", "at-commit", "--out", "out.json"],
        ["graphify", "history", "cite", "--repo", "."],
        ["graphify", "history", "ingest", "--partial"],
    ],
)
def test_cli_history_missing_positional_after_options_prints_usage(monkeypatch, capsys, argv):
    from graphify.cli import dispatch_command

    monkeypatch.setattr("sys.argv", argv)
    with pytest.raises(SystemExit) as exc:
        dispatch_command("history")
    assert exc.value.code == 2
    assert "Usage:" in capsys.readouterr().err


# --- line moves of unchanged facts ---------------------------------------
#
# A fact whose line moved is not a new version, but every view must still report
# the line as it stood in that view, not the line first recorded.

_T = ["2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00",
      "2026-03-01T00:00:00+00:00", "2026-04-01T00:00:00+00:00"]


def _moved_history():
    # a: L1 -> L5 -> L5 -> L1 (moves back); a->b edge: L2 -> L6 -> L6 -> L6.
    h = bt.empty_history()
    for i, (na, ea) in enumerate([("L1", "L2"), ("L5", "L6"),
                                  ("L5", "L6"), ("L1", "L6")]):
        bt.ingest(h, _graph([_node("a", loc=na), _node("b")], [_edge("a", "b", loc=ea)]),
                  valid_time=_T[i], tx_time=_T[i], commit=f"sha{i}xxx")
    return h


def _loc(graph, nid=None, edge=None):
    if nid is not None:
        return next(n for n in graph["nodes"] if n["id"] == nid).get("source_location")
    return next(e for e in graph["links"]
                if (e["source"], e["target"]) == edge).get("source_location")


def test_line_move_keeps_one_version_and_logs_the_move():
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a", loc="L1")], []), valid_time=_T[0], tx_time=_T[0],
              commit="sha0xxx")
    r = bt.ingest(h, _graph([_node("a", loc="L5")], []), valid_time=_T[1],
                  tx_time=_T[1], commit="sha1xxx")
    assert r.unchanged == 1 and r.relocated == 1 and r.revised == 0
    assert len(h["nodes"]["a"]) == 1
    r = bt.ingest(h, _graph([_node("a", loc="L5")], []), valid_time=_T[2],
                  tx_time=_T[2], commit="sha2xxx")
    assert r.unchanged == 1 and r.relocated == 0  # same line: nothing logged
    assert len(h["nodes"]["a"][0]["loc"]) == 1


def test_at_commit_returns_the_line_of_that_commit():
    h = _moved_history()
    want_a = ["L1", "L5", "L5", "L1"]
    want_e = ["L2", "L6", "L6", "L6"]
    for i in range(4):
        g = bt.at_commit(h, f"sha{i}xxx")
        assert _loc(g, nid="a") == want_a[i], i
        assert _loc(g, edge=("a", "b")) == want_e[i], i
    assert len(h["nodes"]["a"]) == 1 and len(h["edges"][bt.edge_key(_edge("a", "b"))]) == 1


def test_as_of_returns_the_line_of_that_valid_and_tx_time():
    h = _moved_history()
    assert _loc(bt.as_of(h, valid_at="2026-01-15T00:00:00+00:00"), nid="a") == "L1"
    assert _loc(bt.as_of(h, valid_at="2026-02-15T00:00:00+00:00"), nid="a") == "L5"
    assert _loc(bt.as_of(h, valid_at="2026-04-15T00:00:00+00:00"), nid="a") == "L1"
    assert _loc(bt.as_of(h), nid="a") == "L1"
    # As known before the move was recorded, Feb still shows the old line.
    assert _loc(bt.as_of(h, valid_at="2026-02-15T00:00:00+00:00",
                         tx_at="2026-01-15T00:00:00+00:00"), nid="a") == "L1"


def test_neighbors_return_the_line_of_the_view():
    h = _moved_history()
    sub = bt.neighbors(h, "a", sha="sha1xxx")
    assert sub["node"]["source_location"] == "L5"
    assert sub["edges"][0]["source_location"] == "L6"
    assert bt.neighbors(h, "a", sha="sha0xxx")["edges"][0]["source_location"] == "L2"
    assert bt.neighbors(h, "b", sha="sha3xxx")["neighbors"][0]["source_location"] == "L1"
    assert bt.neighbors(h, "a")["node"]["source_location"] == "L1"


def test_sqlite_line_moves_match_json(tmp_path):
    h = _moved_history()
    db = tmp_path / "h.db"
    bt.export_sqlite(h, db)
    for i in range(4):
        sha = f"sha{i}xxx"
        assert _norm(bt.at_commit_sqlite(db, sha)) == _norm(bt.at_commit(h, sha))
        for n in ("a", "b"):
            assert _nbr_norm(bt.neighbors_sqlite(db, n, sha=sha)) == \
                   _nbr_norm(bt.neighbors(h, n, sha=sha))
    assert _loc(bt.at_commit_sqlite(db, "sha1xxx"), nid="a") == "L5"
    assert _loc(bt.at_commit_sqlite(db, "sha0xxx"), edge=("a", "b")) == "L2"
    for v in ("2026-01-15T00:00:00+00:00", "2026-02-15T00:00:00+00:00",
              "2026-04-15T00:00:00+00:00"):
        assert _norm(bt.as_of_sqlite(db, valid_at=v)) == _norm(bt.as_of(h, valid_at=v))
        assert _nbr_norm(bt.neighbors_sqlite(db, "a", valid_at=v)) == \
               _nbr_norm(bt.neighbors(h, "a", valid_at=v))
    assert _loc(bt.as_of_sqlite(db, valid_at="2026-02-15T00:00:00+00:00"), nid="a") == "L5"
    assert _nbr_norm(bt.neighbors_sqlite(db, "a")) == _nbr_norm(bt.neighbors(h, "a"))


def test_sqlite_store_without_loc_column_still_reads(tmp_path):
    # A store exported before the loc column existed reads as before.
    import sqlite3
    h = _multi_commit_history()
    db = tmp_path / "h.db"
    bt.export_sqlite(h, db)
    con = sqlite3.connect(str(db))
    con.execute("ALTER TABLE versions DROP COLUMN loc")
    con.commit()
    con.close()
    assert _norm(bt.at_commit_sqlite(db, "sha1bbb")) == _norm(bt.at_commit(h, "sha1bbb"))
    assert _nbr_norm(bt.neighbors_sqlite(db, "b", sha="sha1bbb")) == \
           _nbr_norm(bt.neighbors(h, "b", sha="sha1bbb"))


def test_history_without_loc_log_loads_as_before(tmp_path):
    # A history written before the fix has no "loc" key: base attrs apply.
    h = _moved_history()
    for versions in list(h["nodes"].values()) + list(h["edges"].values()):
        for v in versions:
            v.pop("loc", None)
    p = tmp_path / "history.json"
    bt.save_history(p, h)
    old = bt.load_history(p)
    assert _loc(bt.at_commit(old, "sha2xxx"), nid="a") == "L1"
    # The next build logs its line against the old file without error.
    bt.ingest(old, _graph([_node("a", loc="L7"), _node("b")], [_edge("a", "b", loc="L6")]),
              valid_time="2026-05-01T00:00:00+00:00",
              tx_time="2026-05-01T00:00:00+00:00", commit="sha4xxx")
    assert _loc(bt.at_commit(old, "sha4xxx"), nid="a") == "L7"
    assert _loc(bt.at_commit(old, "sha4xxx"), edge=("a", "b")) == "L6"


def test_line_move_then_real_change_keeps_each_commit_right():
    h = _moved_history()
    bt.ingest(h, _graph([_node("a", loc="L3", kind="x"), _node("b")],
                        [_edge("a", "b", loc="L6")]),
              valid_time="2026-05-01T00:00:00+00:00",
              tx_time="2026-05-01T00:00:00+00:00", commit="sha4xxx")
    assert len(h["nodes"]["a"]) == 2
    assert _loc(bt.at_commit(h, "sha1xxx"), nid="a") == "L5"
    assert _loc(bt.at_commit(h, "sha3xxx"), nid="a") == "L1"
    assert _loc(bt.at_commit(h, "sha4xxx"), nid="a") == "L3"


def _moved_repo(tmp_path):
    # Foo is at L2 at c0; c1 adds two lines above it, so Foo moves to L4.
    repo = tmp_path / "r"
    repo.mkdir()
    _run_git(repo, "init", "-q")
    m = repo / "m.py"
    m.write_text("import x\nclass Foo:\n    pass\n")
    _run_git(repo, "add", "m.py")
    _run_git(repo, "commit", "-q", "-m", "c0")
    sha0 = _head(repo)
    m.write_text("import x\nimport y\nimport z\nclass Foo:\n    pass\n")
    _run_git(repo, "commit", "-qam", "c1")
    sha1 = _head(repo)
    h = bt.empty_history()
    for i, (sha, loc) in enumerate([(sha0, "L2"), (sha1, "L4")]):
        node = {"id": "Foo", "label": "Foo", "file_type": "code",
                "source_file": "m.py", "source_location": loc}
        bt.ingest(h, _graph([node], []), valid_time=_T[i], tx_time=_T[i], commit=sha)
    return repo, h, sha0, sha1


def test_cite_at_commit_reads_the_moved_line(tmp_path):
    repo, h, sha0, sha1 = _moved_repo(tmp_path)
    at0 = bt.cite(h, "Foo", repo_root=repo, sha=sha0)[0]
    assert at0["line"] == 2 and at0["text"][0]["line"] == "class Foo:"
    at1 = bt.cite(h, "Foo", repo_root=repo, sha=sha1)[0]
    assert at1["line"] == 4 and at1["text"][0]["line"] == "class Foo:"
    cur = bt.cite(h, "Foo", repo_root=repo)[0]
    assert cur["line"] == 4 and cur["text"][0]["line"] == "class Foo:"
    asof = bt.cite(h, "Foo", repo_root=repo, valid_at="2026-01-15T00:00:00+00:00")[0]
    assert asof["line"] == 2


def test_cli_history_cite_at_commit_reads_the_moved_line(tmp_path, capsys):
    from graphify.cli import _cmd_history
    repo, h, sha0, sha1 = _moved_repo(tmp_path)
    hp = tmp_path / "history.json"
    bt.save_history(hp, h)
    _cmd_history(["cite", "Foo", "--at-commit", sha1[:10], "--repo", str(repo),
                  "--history", str(hp)])
    out = capsys.readouterr().out
    assert "m.py:4" in out and "class Foo:" in out
    _cmd_history(["cite", "Foo", "--at-commit", sha0[:10], "--repo", str(repo),
                  "--history", str(hp)])
    out = capsys.readouterr().out
    assert "m.py:2" in out and "class Foo:" in out


def test_commit_view_logged_after_a_commitless_run():
    # A build without a commit stamp logs the move; the next stamped build at the
    # same line must still log it on the commit axis or at_commit shows L1.
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a", loc="L1")], []), valid_time=_T[0], tx_time=_T[0],
              commit="sha0xxx")
    bt.ingest(h, _graph([_node("a", loc="L5")], []), valid_time=_T[1], tx_time=_T[1])
    bt.ingest(h, _graph([_node("a", loc="L5")], []), valid_time=_T[2], tx_time=_T[2],
              commit="sha1xxx")
    assert _loc(bt.at_commit(h, "sha0xxx"), nid="a") == "L1"
    assert _loc(bt.at_commit(h, "sha1xxx"), nid="a") == "L5"


def test_older_snapshot_move_does_not_override_the_version_line():
    # An out-of-order build of an older commit logs its line on the commit axis,
    # but on the valid axis it predates the version and must not replace its line.
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a", loc="L5")], []), valid_time=_T[1], tx_time=_T[1],
              commit="shaNEWxx")
    bt.ingest(h, _graph([_node("a", loc="L1")], []), valid_time=_T[0], tx_time=_T[2],
              commit="shaOLDxx")
    assert _loc(bt.as_of(h, valid_at="2026-03-15T00:00:00+00:00"), nid="a") == "L5"
    assert _loc(bt.as_of(h), nid="a") == "L5"
    assert _loc(bt.at_commit(h, "shaOLDxx"), nid="a") == "L1"
    assert _loc(bt.at_commit(h, "shaNEWxx"), nid="a") == "L5"


def test_backfilled_move_does_not_override_a_later_observation(tmp_path):
    # Jan L1, Mar L1 (unchanged, nothing logged), then a backfill of Feb at L5.
    # March was seen at L1, so the valid view at March must stay L1.
    h = bt.empty_history()
    for v, t, loc, sha in [(_T[0], _T[0], "L1", "shaJANxx"), (_T[2], _T[1], "L1", "shaMARxx"),
                           (_T[1], _T[2], "L5", "shaFEBxx")]:
        bt.ingest(h, _graph([_node("a", loc=loc)], []), valid_time=v, tx_time=t, commit=sha)
    assert _loc(bt.as_of(h, valid_at="2026-03-15T00:00:00+00:00"), nid="a") == "L1"
    assert _loc(bt.as_of(h), nid="a") == "L1"
    assert _loc(bt.at_commit(h, "shaMARxx"), nid="a") == "L1"
    assert _loc(bt.at_commit(h, "shaFEBxx"), nid="a") == "L5"
    db = tmp_path / "h.db"
    bt.export_sqlite(h, db)
    for sha in ("shaJANxx", "shaMARxx", "shaFEBxx"):
        assert _norm(bt.at_commit_sqlite(db, sha)) == _norm(bt.at_commit(h, sha))
    for v in ("2026-01-15T00:00:00+00:00", "2026-02-15T00:00:00+00:00",
              "2026-03-15T00:00:00+00:00"):
        assert _norm(bt.as_of_sqlite(db, valid_at=v)) == _norm(bt.as_of(h, valid_at=v))


def test_rerunning_an_older_snapshot_logs_its_move_once():
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a", loc="L5")], []), valid_time=_T[1], tx_time=_T[1],
              commit="shaNEWxx")
    r = bt.ingest(h, _graph([_node("a", loc="L1")], []), valid_time=_T[0], tx_time=_T[2],
                  commit="shaOLDxx")
    assert r.relocated == 1
    for t in (_T[3], "2026-05-01T00:00:00+00:00"):
        r = bt.ingest(h, _graph([_node("a", loc="L1")], []), valid_time=_T[0], tx_time=t,
                      commit="shaOLDxx")
        assert r.relocated == 0
    r = bt.ingest(h, _graph([_node("a", loc="L1")], []), valid_time=_T[0],
                  tx_time="2026-06-01T00:00:00+00:00")  # commitless rerun
    assert r.relocated == 0
    assert len(h["nodes"]["a"][0]["loc"]) == 1
    assert _loc(bt.at_commit(h, "shaOLDxx"), nid="a") == "L1"
    assert _loc(bt.as_of(h), nid="a") == "L5"


def test_backfill_after_a_commitless_observation_keeps_the_later_line():
    # March is seen at L1 by a build with no commit stamp; a later backfill of
    # February at L5 must not take over the March valid view.
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a", loc="L1")], []), valid_time=_T[0], tx_time=_T[0],
              commit="shaJANxx")
    bt.ingest(h, _graph([_node("a", loc="L1")], []), valid_time=_T[2], tx_time=_T[1])
    bt.ingest(h, _graph([_node("a", loc="L5")], []), valid_time=_T[1], tx_time=_T[3],
              commit="shaFEBxx")
    assert _loc(bt.as_of(h, valid_at="2026-03-15T00:00:00+00:00"), nid="a") == "L1"
    assert _loc(bt.at_commit(h, "shaFEBxx"), nid="a") == "L5"


def test_unrelated_partial_build_does_not_mark_a_move_as_backfill():
    # A March partial build that does not contain a must not count as seeing a,
    # so a's February move (ingested later) is an ordinary valid-time move.
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a", loc="L1")], []), valid_time=_T[0], tx_time=_T[0],
              commit="shaJANxx")
    bt.ingest(h, _graph([_node("b")], []), valid_time=_T[2], tx_time=_T[1],
              commit="shaMARxx", scope_full=False)
    bt.ingest(h, _graph([_node("a", loc="L5")], []), valid_time=_T[1], tx_time=_T[3],
              commit="shaFEBxx", scope_full=False)
    assert _loc(bt.as_of(h, valid_at="2026-02-15T00:00:00+00:00"), nid="a") == "L5"
    assert _loc(bt.as_of(h, valid_at="2026-03-15T00:00:00+00:00"), nid="a") == "L5"
    assert _loc(bt.as_of(h, valid_at="2026-01-15T00:00:00+00:00"), nid="a") == "L1"


def test_line_moves_compare_offset_times_as_instants(tmp_path):
    # A history written before times were stored in UTC keeps its offsets. 00:00+05:00 is
    # 19:00Z the day before, so the 20:00Z build is the later one although its text sorts first.
    h = bt.empty_history()
    bt.ingest(h, _graph([_node("a", loc="L1")], []), valid_time="2025-12-31T19:00:00+00:00",
              tx_time="2025-12-31T19:00:00+00:00", commit="sha0xxx")
    h["nodes"]["a"][0]["valid_from"] = "2026-01-01T00:00:00+05:00"
    h["nodes"]["a"][0]["tx_from"] = "2026-01-01T00:00:00+05:00"
    bt.ingest(h, _graph([_node("a", loc="L5")], []), valid_time="2025-12-31T20:00:00+00:00",
              tx_time="2025-12-31T20:00:00+00:00", commit="sha1xxx")
    assert "axis" not in h["nodes"]["a"][0]["loc"][0]  # in order, not a backfill
    db = tmp_path / "h.db"
    bt.export_sqlite(h, db)
    for at, want in [("2026-01-01T00:30:00+05:00", "L1"), ("2026-01-01T01:30:00+05:00", "L5"),
                     ("2025-12-31T19:30:00+00:00", "L1"), ("2025-12-31T20:30:00+00:00", "L5")]:
        q = {"valid_at": at, "tx_at": "2026-01-02T00:00:00+00:00"}
        assert _loc(bt.as_of(h, **q), nid="a") == want, at
        assert _loc(bt.as_of_sqlite(db, **q), nid="a") == want, at
        assert bt.neighbors(h, "a", **q)["node"]["source_location"] == want, at
        assert bt.neighbors_sqlite(db, "a", **q)["node"]["source_location"] == want, at


def test_blob_lines_decode_like_worktree_lines(tmp_path):
    # An accented letter, a curly quote and a byte that is not valid UTF-8.
    (tmp_path / "a.py").write_bytes(b"# caf\xc3\xa9 \xe2\x80\x9d \xff\n")
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com",
           "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "a.py"], ["commit", "-qm", "a"]):
        subprocess.run(git + args, check=True)
    at_commit = bt._blob_lines_at(tmp_path, "a.py", "HEAD")
    assert at_commit == bt._worktree_lines(tmp_path, "a.py")
    assert at_commit == ["# caf\u00e9 \u201d \ufffd"]
