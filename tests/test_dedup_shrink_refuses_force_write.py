"""A complete `graphify extract` must not force-write a shrink that dedup caused (#3774).

A full build sets force=True, and to_json then skips the #479 node-count check.
Dedup can merge a same-file duplicate and replace graph.json with no message.
A deleted file is a different shrink: that write still happens.
`--allow-dedup-shrink` is the only flag that accepts the dedup shrink.
"""
from __future__ import annotations

import json

import pytest

import graphify.__main__ as mainmod


def _notes(corpus):
    readme = str(corpus / "README.md")
    return [
        {
            "id": "readme_decisions_a",
            "label": "Decisions",
            "file_type": "document",
            "source_file": readme,
            "source_location": "L1",
            "_origin": "semantic",
        },
        {
            "id": "readme_decisions_b",
            "label": "Decisions",
            "file_type": "document",
            "source_file": readme,
            "source_location": "L2",
            "_origin": "semantic",
        },
        {
            "id": "readme_overview",
            "label": "Overview",
            "file_type": "document",
            "source_file": readme,
            "source_location": "L3",
            "_origin": "semantic",
        },
    ]


def _write_graph(path, nodes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"nodes": nodes, "links": []}),
        encoding="utf-8",
    )


def _node_ids(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    return [n["id"] for n in data["nodes"]]


def _corpus(tmp_path):
    (tmp_path / "README.md").write_text("# Notes\nThe entry point overview.\n", encoding="utf-8")
    (tmp_path / "GUIDE.md").write_text("# Guide\nHow to use the thing.\n", encoding="utf-8")
    return tmp_path


def _arm(monkeypatch, tmp_path, *, nodes, extra_argv=()):
    corpus = _corpus(tmp_path)
    out_dir = tmp_path / "out"
    graph_path = out_dir / "graphify-out" / "graph.json"
    _write_graph(graph_path, nodes)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")

    def _stub_corpus(paths, **kwargs):
        on_chunk = kwargs.get("on_chunk_done")
        if on_chunk:
            on_chunk(0, 1, {"nodes": [], "edges": [], "hyperedges": []})
        return {
            "nodes": nodes,
            "edges": [],
            "hyperedges": [],
            "input_tokens": 10,
            "output_tokens": 5,
        }

    monkeypatch.setattr("graphify.llm.extract_corpus_parallel", _stub_corpus)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys, "argv",
        ["graphify", "extract", str(corpus), "--backend", "claude",
         "--out", str(out_dir), *extra_argv],
    )
    return graph_path


def _run():
    try:
        mainmod.main()
    except SystemExit as exc:
        return exc.code
    return 0


def test_complete_run_refuses_a_same_file_dedup_shrink(monkeypatch, tmp_path, capsys):
    """Two same-file duplicates plus one keeper. Dedup merges the pair.
    The file on disk must keep all three nodes."""
    graph_path = _arm(monkeypatch, tmp_path, nodes=_notes(tmp_path))
    code = _run()
    err = capsys.readouterr().err
    assert code not in (None, 0)
    assert _node_ids(graph_path) == [
        "readme_decisions_a",
        "readme_decisions_b",
        "readme_overview",
    ]
    assert "3" in err and "2" in err
    # the message attributes the shrink to the actual dedup contribution
    # (1 merged node), not the whole 3->2 delta
    assert "merged 1" in err
    assert "--allow-dedup-shrink" in err


def test_allow_dedup_shrink_writes_the_smaller_graph(monkeypatch, tmp_path):
    graph_path = _arm(
        monkeypatch, tmp_path, nodes=_notes(tmp_path),
        extra_argv=["--allow-dedup-shrink"],
    )
    code = _run()
    ids = _node_ids(graph_path)
    assert code in (None, 0)
    assert len(ids) == 2
    assert "readme_overview" in ids
    assert not {"readme_decisions_a", "readme_decisions_b"} <= set(ids)
    raw = graph_path.read_text(encoding="utf-8")
    assert "_dedup_collapsed" not in raw
    assert "_pruned_node_count" not in raw


def test_a_deleted_file_still_writes(monkeypatch, tmp_path):
    """The shrink is one missing file. Dedup merges nothing. The write proceeds."""
    corpus = tmp_path
    readme = str(corpus / "README.md")
    gone = str(corpus / "gone.md")
    nodes = [
        {
            "id": "readme_overview",
            "label": "Overview",
            "file_type": "document",
            "source_file": readme,
            "source_location": "L1",
            "_origin": "semantic",
        },
        {
            "id": "gone_notes",
            "label": "Gone notes",
            "file_type": "document",
            "source_file": gone,
            "source_location": "L1",
            "_origin": "semantic",
        },
    ]
    fresh = [nodes[0]]
    graph_path = _arm(monkeypatch, tmp_path, nodes=fresh)
    # Replace the seeded graph with both files. The stub still returns only README.
    _write_graph(graph_path, nodes)
    code = _run()
    ids = _node_ids(graph_path)
    assert code in (None, 0)
    assert "gone_notes" not in ids
    assert "readme_overview" in ids


def test_to_json_does_not_store_shrink_accounting(tmp_path):
    """build() records the counters on the graph object. to_json must not
    write them. Callers other than extract follow that path (#3774)."""
    from graphify.build import build
    from graphify.export import to_json

    G = build([{"nodes": _notes(tmp_path), "edges": [], "hyperedges": []}])
    assert G.graph.get("_dedup_collapsed") == 1
    out = tmp_path / "graph.json"
    assert to_json(G, {}, str(out), force=True) is True
    raw = out.read_text(encoding="utf-8")
    assert "_dedup_collapsed" not in raw
    assert "_pruned_node_count" not in raw


def test_pruned_node_count_ignores_a_stub_created_this_run(tmp_path):
    """A source-less stub minted this run and then orphaned by the prune is
    not a saved node. It must not excuse a dedup shrink."""
    from graphify.build import build_merge

    root = tmp_path / "repo"
    root.mkdir()
    kept = "README.md"
    gone = "gone.md"
    disk = [
        {"id": "kept", "label": "Overview", "file_type": "document", "source_file": kept},
        {"id": "gone", "label": "Gone", "file_type": "document", "source_file": gone},
    ]
    graph_path = root / "graphify-out" / "graph.json"
    _write_graph(graph_path, disk)
    stub_edge = {"source": "gone", "target": "fresh_stub", "source_file": gone}
    chunk = {
        "nodes": [
            {"id": "kept", "label": "Overview", "file_type": "document", "source_file": kept},
            {"id": "fresh_stub", "label": "Path", "file_type": "code"},
        ],
        "edges": [stub_edge],
        "hyperedges": [],
    }
    G = build_merge([chunk], graph_path, prune_sources=[gone], dedup=False, root=root)
    assert "gone" not in G
    assert "fresh_stub" not in G
    assert G.graph.get("_pruned_node_count") == 1


def _shared_module_extractions():
    """Two files that each emit the same external-module node id, as two
    files with `import('pkg')` do. Compressing those records merges nothing."""
    module = {"id": "ref_pkg", "label": "pkg", "file_type": "code"}
    return [
        {"nodes": [{"id": "a", "label": "a.ts", "file_type": "code", "source_file": "a.ts"},
                   dict(module)],
         "edges": [], "hyperedges": []},
        {"nodes": [{"id": "b", "label": "b.ts", "file_type": "code", "source_file": "b.ts"},
                   dict(module)],
         "edges": [], "hyperedges": []},
    ]


def test_same_id_records_are_not_counted_as_a_dedup_merge():
    """The counter arms the extract guard, so it must count ids dedup merged
    away, not records that shared one id to begin with (#5975)."""
    from graphify.build import build, take_shrink_accounting

    G = build(_shared_module_extractions())
    assert sorted(G.nodes) == ["a", "b", "ref_pkg"]
    assert take_shrink_accounting(G)[0] == 0


def test_two_ids_merged_into_one_are_still_counted(tmp_path):
    from graphify.build import build, take_shrink_accounting

    G = build([{"nodes": _notes(tmp_path), "edges": [], "hyperedges": []}])
    assert take_shrink_accounting(G)[0] == 1


def test_incremental_extract_writes_when_a_changed_file_lost_a_symbol(tmp_path):
    """#5975: two changed files import the same package and a third lost a
    function. Nothing was merged away, so the smaller graph must be written."""
    pytest.importorskip("tree_sitter_typescript")
    import subprocess
    import sys

    src = tmp_path / "src"
    src.mkdir()
    (src / "u1.ts").write_text(
        "export async function load1() { return await import('woodaxe'); }\n", encoding="utf-8")
    (src / "u2.ts").write_text(
        "export async function load2() { return await import('woodaxe'); }\n", encoding="utf-8")
    (src / "c.ts").write_text(
        "export function keep() { return 1; }\nexport function drop() { return 2; }\n",
        encoding="utf-8")

    def extract():
        return subprocess.run(
            [sys.executable, "-m", "graphify", "extract", ".", "--code-only"],
            cwd=tmp_path, capture_output=True, text=True,
        )

    graph_path = tmp_path / "graphify-out" / "graph.json"
    assert extract().returncode == 0
    assert any("drop" in i for i in _node_ids(graph_path))

    (src / "c.ts").write_text("export function keep() { return 1; }\n", encoding="utf-8")
    for name in ("u1.ts", "u2.ts"):
        with (src / name).open("a", encoding="utf-8") as fh:
            fh.write("// touched\n")
    second = extract()
    assert second.returncode == 0, second.stderr
    assert not any("drop" in i for i in _node_ids(graph_path))


def _colliding_docs(corpus):
    """Two documents in different folders whose semantic nodes share a bare
    id. Dedup renames them apart (a_x, b_x); it merges neither away."""
    for folder in ("a", "b"):
        (corpus / folder).mkdir(exist_ok=True)
        (corpus / folder / "x.md").write_text("# X\n", encoding="utf-8")
    return [
        {"id": "x", "label": "X", "file_type": "document",
         "source_file": str(corpus / folder / "x.md"), "source_location": "L1",
         "_origin": "semantic"}
        for folder in ("a", "b")
    ]


def test_a_collision_rename_is_not_counted_as_a_dedup_merge(tmp_path):
    from graphify.build import build, take_shrink_accounting

    G = build([{"nodes": [n], "edges": [], "hyperedges": []}
               for n in _colliding_docs(tmp_path)], root=str(tmp_path))
    assert sorted(G.nodes) == ["a_x", "b_x"]
    assert take_shrink_accounting(G)[0] == 0
