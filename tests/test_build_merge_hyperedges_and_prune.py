"""Incremental --update: hyperedge preservation (#1574, #5081) and root-less prune (#1571).

build_merge backs `graphify --update`. The regressions covered here:

- #1574 / #5081: it read only nodes+edges from the existing graph.json, never
  hyperedges, so every incremental update collapsed the graph's hyperedge set
  down to just the re-extracted files'. Now existing hyperedges are carried
  forward, with re-extracted files' replaced (by source_file) and deleted files'
  pruned. The loader also folds the nested ``graph.hyperedges`` slot (#2485),
  which node_link_data-only writers emit instead of the top-level key.
- #1571: when a caller omits `root` (the skill's --update runbook does), absolute
  prune_sources never relativized to match the stored relative source_file keys, so
  deleted files' nodes survived as ghosts. build_merge now infers a fallback root.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from graphify.build import build_merge, merge_raw_extraction, _infer_merge_root
from graphify.export import to_json


def _write_graph(graph_path: Path, nodes, edges, hyperedges) -> None:
    """Write a graph.json in the shape to_json emits (top-level hyperedges)."""
    graph_path.write_text(
        json.dumps({"nodes": nodes, "edges": edges, "hyperedges": hyperedges}),
        encoding="utf-8",
    )


def _he_ids(G) -> set[str]:
    return {h["id"] for h in G.graph.get("hyperedges", [])}


# ── #1574: hyperedge preservation ─────────────────────────────────────────────

def _seed_two_file_graph(tmp_path):
    root = tmp_path / "corpus"
    root.mkdir()
    graph_path = tmp_path / "graph.json"
    nodes = [
        {"id": "a1", "label": "a1", "file_type": "document", "source_file": "a.md"},
        {"id": "b1", "label": "b1", "file_type": "document", "source_file": "b.md"},
    ]
    hyperedges = [
        {"id": "he_a", "label": "flow A", "source_file": "a.md", "nodes": ["a1"]},
        {"id": "he_b", "label": "flow B", "source_file": "b.md", "nodes": ["b1"]},
        {"id": "he_global", "label": "cross-file flow", "nodes": ["a1", "b1"]},  # no source_file
    ]
    _write_graph(graph_path, nodes, [], hyperedges)
    return root, graph_path


def test_update_preserves_hyperedges_of_unchanged_files(tmp_path):
    root, graph_path = _seed_two_file_graph(tmp_path)
    # Re-extract only b.md, with a fresh hyperedge for it.
    new_chunk = {
        "nodes": [{"id": "b1", "label": "b1", "file_type": "document", "source_file": "b.md"}],
        "edges": [],
        "hyperedges": [{"id": "he_b_v2", "label": "flow B v2", "source_file": "b.md", "nodes": ["b1"]}],
    }
    G = build_merge([new_chunk], graph_path, dedup=False, root=root)
    ids = _he_ids(G)
    assert "he_a" in ids           # unchanged file's hyperedge preserved (the bug)
    assert "he_global" in ids      # source_file-less hyperedge preserved
    assert "he_b_v2" in ids        # re-extracted file's new hyperedge present
    assert "he_b" not in ids       # re-extracted file's OLD hyperedge replaced


def test_update_without_root_still_preserves_hyperedges(tmp_path):
    """The runbook omits root; the fallback root must not break preservation."""
    root, graph_path = _seed_two_file_graph(tmp_path)
    new_chunk = {
        "nodes": [{"id": "b1", "label": "b1", "file_type": "document", "source_file": "b.md"}],
        "edges": [],
        "hyperedges": [{"id": "he_b_v2", "source_file": "b.md", "nodes": ["b1"]}],
    }
    G = build_merge([new_chunk], graph_path, dedup=False)  # no root
    ids = _he_ids(G)
    assert {"he_a", "he_global", "he_b_v2"} <= ids
    assert "he_b" not in ids


def test_deleted_file_hyperedges_are_pruned(tmp_path):
    root, graph_path = _seed_two_file_graph(tmp_path)
    deleted_abs = [str(root / "a.md")]
    G = build_merge([], graph_path, prune_sources=deleted_abs, dedup=False, root=root)
    ids = _he_ids(G)
    assert "he_a" not in ids        # deleted file's hyperedge pruned
    assert "he_b" in ids            # untouched file's hyperedge kept
    assert "he_global" in ids       # global hyperedge kept
    # and its node is gone too
    assert "a1" not in set(G.nodes)


def test_update_keeps_unchanged_files_hyperedge_that_shares_an_id(tmp_path):
    """Hyperedge ids are chosen per extraction, so two files can emit the same
    id. Re-extracting one must not drop the other's (#3981)."""
    root = tmp_path / "corpus"
    root.mkdir()
    graph_path = tmp_path / "graph.json"
    nodes = [
        {"id": "a1", "label": "a1", "file_type": "document", "source_file": "a.md"},
        {"id": "b1", "label": "b1", "file_type": "document", "source_file": "b.md"},
    ]
    hyperedges = [
        {"id": "shared_flow", "label": "flow A", "source_file": "a.md", "nodes": ["a1"]},
        {"id": "shared_flow", "label": "flow B", "source_file": "b.md", "nodes": ["b1"]},
    ]
    _write_graph(graph_path, nodes, [], hyperedges)
    new_chunk = {
        "nodes": [{"id": "b1", "label": "b1", "file_type": "document", "source_file": "b.md"}],
        "edges": [],
        "hyperedges": [{"id": "shared_flow", "label": "flow B v2", "source_file": "b.md",
                        "nodes": ["b1"]}],
    }
    G = build_merge([new_chunk], graph_path, dedup=False, root=root)
    labels = sorted(h["label"] for h in G.graph["hyperedges"] if h["id"] == "shared_flow")
    assert labels == ["flow A", "flow B v2"]  # a.md's carried, b.md's replaced


def test_update_still_drops_a_hyperedge_the_new_chunk_re_emits(tmp_path):
    """Same id from the same file (relative or absolute form), or with no
    source_file on either side, is a re-emission: the new copy replaces it."""
    root, graph_path = _seed_two_file_graph(tmp_path)
    new_chunk = {
        "nodes": [{"id": "b1", "label": "b1", "file_type": "document", "source_file": "b.md"}],
        "edges": [],
        "hyperedges": [
            {"id": "he_a", "label": "flow A v2", "source_file": str(root / "a.md"),
             "nodes": ["a1"]},
            # empty source_file is the same as none at all
            {"id": "he_global", "label": "cross-file flow v2", "source_file": "",
             "nodes": ["a1", "b1"]},
        ],
    }
    G = build_merge([new_chunk], graph_path, dedup=False, root=root)
    labels = sorted(h["label"] for h in G.graph["hyperedges"] if h["id"] in {"he_a", "he_global"})
    assert labels == ["cross-file flow v2", "flow A v2"]


def _seed_full_graph(tmp_path, *, nested_only=False):
    """The #5081 shape: three files, one hyperedge each, plus a cross-file one."""
    root = tmp_path / "corpus"
    root.mkdir()
    graph_path = root / "graphify-out" / "graph.json"
    graph_path.parent.mkdir(parents=True)
    nodes = [
        {"id": f"{f[0]}1", "label": f, "file_type": "document", "source_file": f}
        for f in ("a.md", "b.md", "c.md")
    ]
    hyperedges = [
        {"id": f"he_{f[0]}", "label": f"flow {f}", "source_file": f, "nodes": [f"{f[0]}1"]}
        for f in ("a.md", "b.md", "c.md")
    ]
    hyperedges.append(
        {"id": "he_global", "label": "cross-file flow", "nodes": ["a1", "b1", "c1"]}
    )
    data = {"nodes": nodes, "edges": [], "hyperedges": hyperedges}
    if nested_only:
        # node_link_data-only writer: hyperedges live in graph attrs only (#2485).
        data.pop("hyperedges")
        data["graph"] = {"hyperedges": hyperedges}
    graph_path.write_text(json.dumps(data), encoding="utf-8")
    return root, graph_path


def _update_after_editing_b(graph_path, root):
    """Re-extract b.md semantically, delete c.md — the reporter's --update step."""
    new_chunk = {
        "nodes": [{"id": "b1", "label": "b.md", "file_type": "document", "source_file": "b.md"}],
        "edges": [],
        "hyperedges": [
            {"id": "he_b_v2", "label": "flow b v2", "source_file": "b.md", "nodes": ["b1"]}
        ],
    }
    return build_merge(
        [new_chunk],
        graph_path,
        prune_sources=[str(root / "c.md")],
        root=root,
        dedup=False,
    )


def test_update_keeps_unchanged_hyperedges_in_written_graph_json(tmp_path):
    """#5081 end to end, and the control arm for the nested-slot fix.

    A full build wrote one hyperedge per unchanged file plus a cross-file one.
    Re-extracting b.md and deleting c.md must leave a.md's, the cross-file
    one, and b.md's fresh version — and write them to BOTH persistence slots.
    The top-level shape already passes on v8 since #1574; this pins it (and the
    dual-slot write) so the reported flow cannot regress.
    """
    root, graph_path = _seed_full_graph(tmp_path)
    G = _update_after_editing_b(graph_path, root)
    assert to_json(G, {}, str(graph_path), force=True) is True

    data = json.loads(graph_path.read_text(encoding="utf-8"))
    ids = {h["id"] for h in data["hyperedges"]}
    assert ids == {"he_a", "he_b_v2", "he_global"}
    assert data["graph"]["hyperedges"] == data["hyperedges"]


def test_deleted_file_member_is_pruned_from_surviving_hyperedges(tmp_path):
    """#5081: a deleted file's node must not stay named by a hyperedge that
    survives. The cross-file one keeps its live members; one left with no live
    member is dropped."""
    root, graph_path = _seed_full_graph(tmp_path)
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    data["hyperedges"].append({"id": "he_c_only", "label": "only c", "nodes": ["c1"]})
    graph_path.write_text(json.dumps(data), encoding="utf-8")

    G = _update_after_editing_b(graph_path, root)  # deletes c.md
    hes = {h["id"]: h for h in G.graph["hyperedges"]}
    assert sorted(hes["he_global"]["nodes"]) == ["a1", "b1"]
    assert "he_c_only" not in hes


def test_update_reads_nested_only_hyperedge_slot(tmp_path):
    """A graph.json written by a node_link_data-only writer stores its hyperedges
    solely under ``graph.hyperedges``. The incremental loader must fold that slot
    the way build_from_json does (#2485), or --update loses the whole set."""
    root, graph_path = _seed_full_graph(tmp_path, nested_only=True)
    G = _update_after_editing_b(graph_path, root)
    ids = _he_ids(G)
    assert {"he_a", "he_global", "he_b_v2"} <= ids
    assert "he_b" not in ids
    assert "he_c" not in ids


def test_update_falls_back_to_nested_when_top_level_slot_is_malformed(tmp_path):
    """A null top-level value must not mask a readable nested list, and the
    loader must not raise on it either."""
    root, graph_path = _seed_full_graph(tmp_path, nested_only=True)
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    data["hyperedges"] = None
    graph_path.write_text(json.dumps(data), encoding="utf-8")
    G = _update_after_editing_b(graph_path, root)
    ids = _he_ids(G)
    assert {"he_a", "he_global", "he_b_v2"} <= ids
    assert "he_b" not in ids
    assert "he_c" not in ids


def test_update_prefers_top_level_slot_over_stale_nested_copy(tmp_path):
    """Both slots present: the canonical top-level key wins, so a stale nested
    copy cannot resurrect hyperedges the graph already replaced."""
    root = tmp_path / "corpus"
    root.mkdir()
    graph_path = tmp_path / "graph.json"
    nodes = [
        {"id": "a1", "label": "a1", "file_type": "document", "source_file": "a.md"},
        {"id": "b1", "label": "b1", "file_type": "document", "source_file": "b.md"},
    ]
    data = {
        "nodes": nodes,
        "edges": [],
        "hyperedges": [{"id": "he_top", "source_file": "a.md", "nodes": ["a1"]}],
        "graph": {"hyperedges": [{"id": "he_stale", "source_file": "a.md", "nodes": ["a1"]}]},
    }
    graph_path.write_text(json.dumps(data), encoding="utf-8")
    new_chunk = {
        "nodes": [{"id": "b1", "label": "b1", "file_type": "document", "source_file": "b.md"}],
        "edges": [],
    }
    G = build_merge([new_chunk], graph_path, dedup=False, root=root)
    ids = _he_ids(G)
    assert "he_top" in ids
    assert "he_stale" not in ids


def test_raw_merge_reads_nested_only_hyperedge_slot(tmp_path):
    """The --no-cluster incremental path shares the loader, so it must keep a
    nested-only graph's hyperedges too."""
    root, graph_path = _seed_full_graph(tmp_path, nested_only=True)
    new = {
        "nodes": [{"id": "b1", "label": "b.md", "file_type": "document", "source_file": "b.md"}],
        "edges": [],
        "hyperedges": [
            {"id": "he_b_v2", "label": "flow b v2", "source_file": "b.md", "nodes": ["b1"]}
        ],
    }
    merged = merge_raw_extraction(
        new, graph_path, prune_sources=[str(root / "c.md")], root=root
    )
    ids = {h["id"] for h in merged["hyperedges"]}
    assert {"he_a", "he_global", "he_b_v2"} <= ids
    assert "he_b" not in ids
    assert "he_c" not in ids


# ── #1571: root-less prune (absolute deleted paths vs relative node keys) ──────

def test_prune_without_root_removes_ghost_nodes_via_grandparent_fallback(tmp_path):
    root = tmp_path / "corpus"
    (root / "graphify-out").mkdir(parents=True)
    graph_path = root / "graphify-out" / "graph.json"
    nodes = [
        {"id": "h1", "label": "handoff", "file_type": "document", "source_file": "HANDOFF.md"},
        {"id": "k1", "label": "keep", "file_type": "document", "source_file": "KEEP.md"},
    ]
    _write_graph(graph_path, nodes, [], [])
    # Runbook-style call: absolute prune path, NO root passed.
    deleted_abs = [str(root / "HANDOFF.md")]
    G = build_merge([], graph_path, prune_sources=deleted_abs, dedup=False)
    labels = {d["label"] for _, d in G.nodes(data=True)}
    assert "handoff" not in labels, "deleted file's ghost node must be pruned without root"
    assert "keep" in labels


def test_prune_without_root_uses_graphify_root_marker(tmp_path):
    # graph.json not under a <root>/graphify-out layout, so grandparent wouldn't
    # help — the committed .graphify_root marker must be honored instead.
    out = tmp_path / "out"
    out.mkdir()
    graph_path = out / "graph.json"
    real_root = tmp_path / "elsewhere" / "repo"
    real_root.mkdir(parents=True)
    (out / ".graphify_root").write_text(str(real_root), encoding="utf-8")
    nodes = [{"id": "h1", "label": "handoff", "file_type": "document", "source_file": "HANDOFF.md"}]
    _write_graph(graph_path, nodes, [], [])
    assert _infer_merge_root(graph_path) == str(real_root.resolve())
    G = build_merge([], graph_path, prune_sources=[str(real_root / "HANDOFF.md")], dedup=False)
    assert "handoff" not in {d["label"] for _, d in G.nodes(data=True)}


def test_stale_graphify_root_marker_falls_back_to_graphify_out_parent(tmp_path):
    root = tmp_path / "repo"
    out = root / "graphify-out"
    out.mkdir(parents=True)
    graph_path = out / "graph.json"
    _write_graph(graph_path, [], [], [])
    (out / ".graphify_root").write_text(str(tmp_path / "moved" / "repo"), encoding="utf-8")

    assert _infer_merge_root(graph_path) == str(root.resolve())


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_prune_matches_across_symlinked_root(tmp_path):
    """A symlinked scan root (macOS /var -> /private/var, symlinked home/worktree)
    makes the absolute prune path and the resolved root differ by prefix. The prune
    must still match — lexical relative_to fails, so normalization resolves both
    sides. Regression for the edge case a canonical-tmp unit test can't reach."""
    real = tmp_path / "real"
    (real / "graphify-out").mkdir(parents=True)
    link = tmp_path / "link"
    os.symlink(real, link)
    graph_path = real / "graphify-out" / "graph.json"
    _write_graph(graph_path, [
        {"id": "h1", "label": "handoff", "file_type": "document", "source_file": "HANDOFF.md"},
        {"id": "k1", "label": "keep", "file_type": "document", "source_file": "KEEP.md"},
    ], [], [])
    # prune path addressed via the SYMLINK, root resolved to the real dir
    G = build_merge([], graph_path=graph_path,
                    prune_sources=[str(link / "HANDOFF.md")], root=str(real), dedup=False)
    labels = {d["label"] for _, d in G.nodes(data=True)}
    assert "handoff" not in labels and "keep" in labels


def test_reextracted_file_in_prune_sources_is_not_deleted(tmp_path):
    """#1796: a file present in BOTH new_chunks (re-extracted) and prune_sources
    must be REPLACED, not deleted. The old edit-workflow passed the changed file
    in prune_sources; combined with dedup keeping a same-label node, that used to
    silently delete the freshly re-extracted concept. Replace wins over delete."""
    graph_path = tmp_path / "graphify-out" / "graph.json"
    graph_path.parent.mkdir(parents=True)
    _write_graph(
        graph_path,
        nodes=[
            {"id": "foo_widget_cache", "label": "Widget Cache Design",
             "file_type": "concept", "source_file": "docs/foo.md", "source_location": "L1"},
            {"id": "bar_other", "label": "Other",
             "file_type": "concept", "source_file": "docs/bar.md", "source_location": "L1"},
        ],
        edges=[],
        hyperedges=[],
    )
    # foo.md edited: same-label node re-extracted (new content/line)
    new_chunk = {"nodes": [
        {"id": "foo_widget_cache", "label": "Widget Cache Design",
         "file_type": "concept", "source_file": "docs/foo.md", "source_location": "L2"}
    ], "edges": []}

    G = build_merge([new_chunk], graph_path=str(graph_path),
                    prune_sources=["docs/foo.md"], root=str(tmp_path))
    labels = {G.nodes[n].get("label") for n in G.nodes()}
    assert "Widget Cache Design" in labels, "re-extracted node was wrongly pruned"


def test_genuine_deletion_still_prunes(tmp_path):
    """#1796 guard must not break real deletions: a file in prune_sources but NOT
    in new_chunks is still removed."""
    graph_path = tmp_path / "graphify-out" / "graph.json"
    graph_path.parent.mkdir(parents=True)
    _write_graph(
        graph_path,
        nodes=[
            {"id": "foo_widget_cache", "label": "Widget Cache Design",
             "file_type": "concept", "source_file": "docs/foo.md", "source_location": "L1"},
            {"id": "bar_other", "label": "Other",
             "file_type": "concept", "source_file": "docs/bar.md", "source_location": "L1"},
        ],
        edges=[],
        hyperedges=[],
    )
    new_chunk = {"nodes": [
        {"id": "foo_widget_cache", "label": "Widget Cache Design",
         "file_type": "concept", "source_file": "docs/foo.md", "source_location": "L2"}
    ], "edges": []}
    # bar.md genuinely deleted (not re-extracted)
    G = build_merge([new_chunk], graph_path=str(graph_path),
                    prune_sources=["docs/bar.md"], root=str(tmp_path))
    labels = {G.nodes[n].get("label") for n in G.nodes()}
    assert "Other" not in labels, "genuinely deleted file's node should be pruned"
    assert "Widget Cache Design" in labels


# ── #2012: form-insensitive prune (absolute node vs relative prune, and back) ──

def test_prune_matches_node_stored_absolute_against_relative_delete(tmp_path):
    """#2012: a node whose source_file survived in ABSOLUTE form must still be
    pruned when the deletion is expressed relative to root. The runbook calls
    build_merge WITHOUT root, so build() does not re-normalize the node's stored
    absolute source_file; the old prune membership test then compared that raw
    absolute string against a prune_set that only held the relative forms, so the
    node slipped through and a deleted file's graph survived silently. build_merge
    now normalizes the node side too + an absolute-identity fallback."""
    root = tmp_path / "corpus"
    (root / "graphify-out").mkdir(parents=True)
    graph_path = root / "graphify-out" / "graph.json"
    nodes = [
        # gone.py's node kept an ABSOLUTE source_file (a semantic subagent wrote
        # it that way, #932); keep.py's is relative.
        {"id": "g1", "label": "gone", "file_type": "code",
         "source_file": str(root / "gone.py")},
        {"id": "k1", "label": "keep", "file_type": "code", "source_file": "keep.py"},
    ]
    edges = [
        {"source": "g1", "target": "k1", "type": "calls",
         "source_file": str(root / "gone.py")},
    ]
    _write_graph(graph_path, nodes, edges, [])
    # Runbook-style: NO root passed (eff_root inferred from the graphify-out
    # grandparent), so build() leaves the absolute node form intact. Deletion is
    # expressed RELATIVE — a third form vs the stored absolute node.
    G = build_merge([], graph_path, prune_sources=["gone.py"], dedup=False)
    labels = {d["label"] for _, d in G.nodes(data=True)}
    assert "gone" not in labels, "absolute-stored node not pruned by relative delete (#2012)"
    assert "keep" in labels
    assert G.number_of_edges() == 0, "edge from the deleted file must be pruned too (#2012)"


def test_prune_reextracted_absolute_node_not_deleted(tmp_path):
    """#1796 protection must hold in absolute-identity space too: a file present
    in BOTH new_chunks and prune_sources (in mismatched forms) is REPLACED, not
    deleted — the #2012 form-insensitive match must not resurrect the delete for
    a re-extracted file."""
    root = tmp_path / "corpus"
    (root / "graphify-out").mkdir(parents=True)
    graph_path = root / "graphify-out" / "graph.json"
    _write_graph(graph_path, [
        {"id": "g1", "label": "gone", "file_type": "code",
         "source_file": str(root / "mod.py")},
    ], [], [])
    # Re-extracted with a RELATIVE source_file; prune lists it RELATIVE too.
    # No root passed (runbook), so the stored absolute node is not re-normalized.
    new_chunk = {"nodes": [
        {"id": "g1", "label": "gone", "file_type": "code", "source_file": "mod.py"},
    ], "edges": []}
    G = build_merge([new_chunk], graph_path, prune_sources=["mod.py"], dedup=False)
    labels = {d["label"] for _, d in G.nodes(data=True)}
    assert "gone" in labels, "re-extracted file wrongly pruned across mismatched forms (#2012/#1796)"


def test_graphify_root_marker_with_a_utf8_bom_still_resolves(tmp_path):
    r"""A marker written by Windows PowerShell 5.1 carries a UTF-8 BOM (#3028).

    `Out-File -Encoding utf8` on 5.1 always prepends EF BB BF — there is no
    BOM-less utf8 there — and `str.strip()` does not remove U+FEFF, so the BOM
    survived into the recorded path. Worse than an error: `﻿C:\...` is no
    longer drive-qualified, so `Path.resolve()` treated it as relative and silently
    joined it onto the cwd. Reading with `utf-8-sig` drops an optional BOM and
    leaves a BOM-less file untouched, so existing broken checkouts heal in place.
    """
    out = tmp_path / "out"
    out.mkdir()
    graph_path = out / "graph.json"
    real_root = tmp_path / "elsewhere" / "repo"
    real_root.mkdir(parents=True)
    (out / ".graphify_root").write_bytes(
        b"\xef\xbb\xbf" + str(real_root).encode("utf-8")
    )

    resolved = _infer_merge_root(graph_path)
    assert resolved == str(real_root.resolve())
    assert "﻿" not in (resolved or "")


@pytest.mark.parametrize("raw", [False, True])
def test_incremental_prune_reuses_source_matches(tmp_path, monkeypatch, raw):
    from graphify import build as builder

    graph_path = tmp_path / "graph.json"
    nodes = [
        {
            "id": f"n{i}",
            "label": f"n{i}()",
            "source_file": "live.py" if i % 2 else "deleted.py",
            "file_type": "code",
            "_origin": "ast",
        }
        for i in range(100)
    ]
    _write_graph(graph_path, nodes, [], [])
    real_identity = builder._prune_identity
    calls = 0

    def count_identity(source, root):
        nonlocal calls
        calls += 1
        return real_identity(source, root)

    monkeypatch.setattr(builder, "_prune_identity", count_identity)
    prune_sources = [str(tmp_path / "deleted.py")]
    if raw:
        merged = merge_raw_extraction(
            {"nodes": [], "edges": []}, graph_path, prune_sources=prune_sources, root=tmp_path
        )
        survivors = {node["id"] for node in merged["nodes"]}
    else:
        survivors = set(build_merge([], graph_path, prune_sources=prune_sources, root=tmp_path))

    assert survivors == {f"n{i}" for i in range(1, 100, 2)}
    assert calls <= 4
