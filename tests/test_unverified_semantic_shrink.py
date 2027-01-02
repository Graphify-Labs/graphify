"""Tests for unverified semantic document node shrink protection (#3203).

When an incremental extraction produces strictly fewer semantic document nodes
for an existing source file (prior > 1 and fresh < prior), it is treated as an
unverified semantic shrink. build_merge flags the anomaly on G.graph so the CLI
can arm the shrink guard (force=False) and prevent the under-produced source from
being stamped in manifest.json, preserving the existing graph and allowing
subsequent incremental runs to retry.
"""
from __future__ import annotations

import json
from pathlib import Path
import pytest

import graphify.__main__ as mainmod
from graphify.build import build_merge, merge_raw_extraction
import graphify.llm as llmmod
from graphify.cli import _node_ids_by_source, _shrink_is_self_explained
from graphify.export import existing_graph_node_counts_by_source, existing_graph_node_ids_by_source


def _sem_node(sf: str, name: str) -> dict:
    """Semantic node without _origin."""
    stem = sf.replace("/", "_").replace(".", "_")
    return {
        "id": f"{stem}_{name}",
        "label": f"{sf} {name}",
        "file_type": "document",
        "source_file": sf,
    }


def _ast_node(sf: str, name: str) -> dict:
    """AST node with _origin='ast'."""
    stem = sf.replace("/", "_").replace(".", "_")
    return {
        "id": f"{stem}_{name}",
        "label": f"{sf} {name}",
        "file_type": "code",
        "source_file": sf,
        "_origin": "ast",
    }


def _write_graph(graph_path: Path, nodes, edges=()) -> None:
    graph_path.parent.mkdir(parents=True, exist_ok=True)
    graph_path.write_text(
        json.dumps({"nodes": list(nodes), "edges": list(edges), "hyperedges": []}),
        encoding="utf-8",
    )


# ── 1. Unit Tests for build_merge anomaly flagging ────────────────────────────

def test_build_merge_flags_unverified_semantic_shrink(tmp_path):
    """Semantic source with 3 prior nodes re-extracted with 1 node is flagged on G.graph."""
    gp = tmp_path / "graphify-out" / "graph.json"
    _write_graph(gp, [_sem_node("doc.md", f"n{i}") for i in range(3)])

    chunk = {"nodes": [_sem_node("doc.md", "n0")], "edges": []}
    G = build_merge([chunk], gp, dedup=False, root=tmp_path)

    assert G.number_of_nodes() == 1
    assert "_unverified_semantic_shrink" in G.graph
    assert G.graph["_unverified_semantic_shrink"] == {"doc.md": (3, 1)}


def test_build_merge_flags_shrink_when_surviving_id_is_renamed(tmp_path):
    """Surviving semantic node renamed (n0 -> renamed_concept) still flags based on count."""
    gp = tmp_path / "graphify-out" / "graph.json"
    _write_graph(gp, [_sem_node("doc.md", f"sec_{i}") for i in range(3)])

    chunk = {"nodes": [_sem_node("doc.md", "renamed_concept")], "edges": []}
    G = build_merge([chunk], gp, dedup=False, root=tmp_path)

    assert G.number_of_nodes() == 1
    assert G.graph.get("_unverified_semantic_shrink") == {"doc.md": (3, 1)}


def test_build_merge_own_file_shrink_remains_non_fatal(tmp_path):
    """build_merge must NOT raise an exception on own-file shrink; it returns G."""
    gp = tmp_path / "graphify-out" / "graph.json"
    _write_graph(gp, [_sem_node("doc.md", f"n{i}") for i in range(10)])

    chunk = {"nodes": [_sem_node("doc.md", "n0")], "edges": []}
    G = build_merge([chunk], gp, dedup=False, root=tmp_path)
    assert G.number_of_nodes() == 1


def test_build_merge_does_not_flag_ast_code_shrink(tmp_path):
    """Deterministic AST/code shrinkage (10 -> 1) is never flagged as unverified semantic shrink."""
    gp = tmp_path / "graphify-out" / "graph.json"
    _write_graph(gp, [_ast_node("mod.py", f"fn{i}") for i in range(10)])

    chunk = {"nodes": [_ast_node("mod.py", "fn0")], "edges": []}
    G = build_merge([chunk], gp, dedup=False, root=tmp_path)

    assert G.number_of_nodes() == 1
    assert "_unverified_semantic_shrink" not in G.graph


def test_build_merge_equal_count_different_ids_not_flagged(tmp_path):
    """10 -> 10 semantic nodes with completely different IDs is not flagged as a shrink."""
    gp = tmp_path / "graphify-out" / "graph.json"
    _write_graph(gp, [_sem_node("doc.md", f"old_{i}") for i in range(10)])

    chunk = {"nodes": [_sem_node("doc.md", f"new_{i}") for i in range(10)], "edges": []}
    G = build_merge([chunk], gp, dedup=False, root=tmp_path)

    assert G.number_of_nodes() == 10
    assert "_unverified_semantic_shrink" not in G.graph


def test_build_merge_semantic_growth_not_flagged(tmp_path):
    """Semantic growth (3 -> 4) is unaffected."""
    gp = tmp_path / "graphify-out" / "graph.json"
    _write_graph(gp, [_sem_node("doc.md", f"n{i}") for i in range(3)])

    chunk = {"nodes": [_sem_node("doc.md", f"n{i}") for i in range(4)], "edges": []}
    G = build_merge([chunk], gp, dedup=False, root=tmp_path)

    assert G.number_of_nodes() == 4
    assert "_unverified_semantic_shrink" not in G.graph


def test_build_merge_aggregates_multiple_chunks_per_source(tmp_path):
    """Multiple chunks for the same source are summed before comparison (2 + 2 = 4 >= 3 -> no shrink)."""
    gp = tmp_path / "graphify-out" / "graph.json"
    _write_graph(gp, [_sem_node("doc.md", f"n{i}") for i in range(3)])

    chunk1 = {"nodes": [_sem_node("doc.md", "c1_a"), _sem_node("doc.md", "c1_b")], "edges": []}
    chunk2 = {"nodes": [_sem_node("doc.md", "c2_a"), _sem_node("doc.md", "c2_b")], "edges": []}

    G = build_merge([chunk1, chunk2], gp, dedup=False, root=tmp_path)
    assert G.number_of_nodes() == 4
    assert "_unverified_semantic_shrink" not in G.graph


def test_build_merge_source_specific_growth_cannot_mask_shrink(tmp_path):
    """Growth in B (3 -> 20) cannot mask unverified shrink in A (6 -> 2)."""
    gp = tmp_path / "graphify-out" / "graph.json"
    _write_graph(
        gp,
        [_sem_node("a.md", f"a{i}") for i in range(6)]
        + [_sem_node("b.md", f"b{i}") for i in range(3)],
    )

    chunk_a = {"nodes": [_sem_node("a.md", f"a{i}") for i in range(2)], "edges": []}
    chunk_b = {"nodes": [_sem_node("b.md", f"b{i}") for i in range(20)], "edges": []}

    G = build_merge([chunk_a, chunk_b], gp, dedup=False, root=tmp_path)
    assert G.number_of_nodes() == 22
    assert G.graph.get("_unverified_semantic_shrink") == {"a.md": (6, 2)}


def test_merge_raw_extraction_parity(tmp_path):
    """merge_raw_extraction also flags unverified semantic shrink."""
    gp = tmp_path / "graph.json"
    _write_graph(gp, [_sem_node("doc.md", f"n{i}") for i in range(5)])

    new = {"nodes": [_sem_node("doc.md", "n0")], "edges": [], "hyperedges": []}
    merged = merge_raw_extraction(new, gp, root=tmp_path)

    assert merged.get("_unverified_semantic_shrink") == {"doc.md": (5, 1)}


# ── 2. Integration / CLI Tests for #3203 Behavior ─────────────────────────────

def _run_cli():
    try:
        mainmod.main()
    except SystemExit as exc:
        return exc.code
    return 0


def test_3203_e2e_repro_self_explained_shrink_proceeds(tmp_path, monkeypatch, capsys):
    """#3203 then #3412: Initial 3 nodes for README.md -> re-extracted with 1
    node, GUIDE.md untouched. The total graph shrink (5 -> 3) exactly matches
    README.md's own reported loss (3 -> 1), so nothing outside the flagged
    file went missing -- #3412 lets a write like this proceed without needing
    --allow-partial, since the guard has nothing left to verify. The write
    still logs the shrink it waved through, and the manifest is stamped for
    the newly accepted content.
    """
    corpus = tmp_path / "repo"
    corpus.mkdir()
    readme = corpus / "README.md"
    guide = corpus / "GUIDE.md"
    readme.write_text("# Readme\nInitial content\n", encoding="utf-8")
    guide.write_text("# Guide\nGuide content\n", encoding="utf-8")

    out_dir = corpus / "graphify-out"

    # Step 1: Initial build (README: 3 nodes, GUIDE: 2 nodes)
    def _mock_llm_run1(files, **kwargs):
        on_chunk = kwargs.get("on_chunk_done")
        res = {
            "nodes": [
                {"id": "readme_doc", "label": "Readme", "file_type": "document", "source_file": "README.md"},
                {"id": "readme_sec1", "label": "Section 1", "file_type": "document", "source_file": "README.md"},
                {"id": "readme_sec2", "label": "Section 2", "file_type": "document", "source_file": "README.md"},
                {"id": "guide_doc", "label": "Guide", "file_type": "document", "source_file": "GUIDE.md"},
                {"id": "guide_sec1", "label": "Guide Sec", "file_type": "document", "source_file": "GUIDE.md"},
            ],
            "edges": [], "hyperedges": [],
            "input_tokens": 10, "output_tokens": 10, "uncovered_files": [],
        }
        if on_chunk:
            on_chunk(0, 1, res)
        return res

    monkeypatch.setattr(llmmod, "extract_corpus_parallel", _mock_llm_run1)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-fake")

    monkeypatch.setattr(mainmod.sys, "argv", ["graphify", "extract", str(corpus), "--backend", "claude"])
    code1 = _run_cli()
    assert code1 == 0

    graph1 = json.loads((out_dir / "graph.json").read_text(encoding="utf-8"))
    assert len(graph1["nodes"]) == 5

    manifest1 = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert "README.md" in manifest1
    initial_hash = manifest1["README.md"]["semantic_hash"]

    # Step 2: Edit README.md and re-extract returning only 1 node
    readme.write_text("# Readme\nEdited content\n", encoding="utf-8")

    def _mock_llm_run2(files, **kwargs):
        on_chunk = kwargs.get("on_chunk_done")
        res = {
            "nodes": [
                {"id": "readme_doc_renamed", "label": "Readme Renamed", "file_type": "document", "source_file": "README.md"},
            ],
            "edges": [], "hyperedges": [],
            "input_tokens": 10, "output_tokens": 5, "uncovered_files": [],
        }
        if on_chunk:
            on_chunk(0, 1, res)
        return res

    monkeypatch.setattr(llmmod, "extract_corpus_parallel", _mock_llm_run2)
    monkeypatch.setattr(mainmod.sys, "argv", ["graphify", "extract", str(corpus), "--backend", "claude"])

    code2 = _run_cli()
    # #3412: the guard still flags and logs the shrink, but the total loss
    # (5 -> 3) is fully explained by README.md's own reported loss (3 -> 1),
    # so nothing else in the corpus went missing and the write proceeds.
    assert code2 == 0

    err = capsys.readouterr().err
    assert "unverified semantic shrink detected for 'README.md' (3 -> 1 nodes)" in err
    # The write proceeded, so a "stays armed" warning here would be stale and
    # misleading -- the guard did not, in the end, stay armed for this write.
    assert "shrink guard stays armed" not in err

    graph2 = json.loads((out_dir / "graph.json").read_text(encoding="utf-8"))
    assert len(graph2["nodes"]) == 3

    # Manifest IS stamped: the write went through, so a retry must not
    # re-dispatch README.md again.
    manifest2 = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest2["README.md"]["semantic_hash"] != initial_hash


def test_3203_shrink_beyond_the_flagged_file_still_refuses(tmp_path, monkeypatch, capsys):
    """#3412's relaxation must stay narrow: when the corpus loses MORE than
    what the flagged file's own reported counts explain -- something else
    also went missing, unrelated to the flagged shrink -- the guard still
    refuses exactly as #3203 intended."""
    corpus = tmp_path / "repo"
    corpus.mkdir()
    readme = corpus / "README.md"
    guide = corpus / "GUIDE.md"
    readme.write_text("# Readme\nInitial content\n", encoding="utf-8")
    guide.write_text("# Guide\nGuide content\n", encoding="utf-8")

    out_dir = corpus / "graphify-out"

    def _mock_llm_run1(files, **kwargs):
        on_chunk = kwargs.get("on_chunk_done")
        res = {
            "nodes": [
                {"id": "readme_doc", "label": "Readme", "file_type": "document", "source_file": "README.md"},
                {"id": "readme_sec1", "label": "Section 1", "file_type": "document", "source_file": "README.md"},
                {"id": "readme_sec2", "label": "Section 2", "file_type": "document", "source_file": "README.md"},
                {"id": "guide_doc", "label": "Guide", "file_type": "document", "source_file": "GUIDE.md"},
                {"id": "guide_sec1", "label": "Guide Sec", "file_type": "document", "source_file": "GUIDE.md"},
            ],
            "edges": [], "hyperedges": [],
            "input_tokens": 10, "output_tokens": 10, "uncovered_files": [],
        }
        if on_chunk:
            on_chunk(0, 1, res)
        return res

    monkeypatch.setattr(llmmod, "extract_corpus_parallel", _mock_llm_run1)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-fake")

    monkeypatch.setattr(mainmod.sys, "argv", ["graphify", "extract", str(corpus), "--backend", "claude"])
    assert _run_cli() == 0

    graph1 = json.loads((out_dir / "graph.json").read_text(encoding="utf-8"))
    assert len(graph1["nodes"]) == 5
    manifest1 = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    initial_hash = manifest1["README.md"]["semantic_hash"]

    # Edit only README.md, but have the mocked run ALSO silently drop
    # GUIDE.md's carried-forward nodes from the merged result -- simulating a
    # loss unrelated to the flagged shrink (e.g. a chunking/merge bug).
    readme.write_text("# Readme\nEdited content\n", encoding="utf-8")

    def _mock_llm_run2(files, **kwargs):
        on_chunk = kwargs.get("on_chunk_done")
        res = {
            "nodes": [
                {"id": "readme_doc_renamed", "label": "Readme Renamed", "file_type": "document", "source_file": "README.md"},
            ],
            "edges": [], "hyperedges": [],
            "input_tokens": 10, "output_tokens": 5, "uncovered_files": [],
        }
        if on_chunk:
            on_chunk(0, 1, res)
        return res

    monkeypatch.setattr(llmmod, "extract_corpus_parallel", _mock_llm_run2)

    import graphify.build as buildmod
    real_build_merge = buildmod.build_merge

    def _build_merge_and_drop_guide(*args, **kwargs):
        G = real_build_merge(*args, **kwargs)
        for nid in [n for n, d in G.nodes(data=True) if d.get("source_file") == "GUIDE.md"]:
            G.remove_node(nid)
        return G

    # `dispatch_command` imports build_merge locally at call time (`from
    # graphify.build import build_merge as _build_merge`), so patching the
    # module attribute it reads from -- not a graphify.cli name -- is what
    # actually takes effect.
    monkeypatch.setattr(buildmod, "build_merge", _build_merge_and_drop_guide)
    monkeypatch.setattr(mainmod.sys, "argv", ["graphify", "extract", str(corpus), "--backend", "claude"])

    code2 = _run_cli()
    # Total loss (5 -> 1) exceeds README.md's own reported loss (3 -> 1 = 2),
    # since GUIDE.md's 2 nodes also vanished unexplained -- still refused.
    assert code2 == 1

    err = capsys.readouterr().err
    assert "Refusing to overwrite" in err

    graph2 = json.loads((out_dir / "graph.json").read_text(encoding="utf-8"))
    assert len(graph2["nodes"]) == 5

    manifest2 = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest2["README.md"]["semantic_hash"] == initial_hash


def test_3203_e2e_no_cluster_self_explained_shrink_proceeds(tmp_path, monkeypatch, capsys):
    """RT-parity: the --no-cluster raw write path has its own inline copy of
    this guard (it never calls to_json), so #3412's relaxation must be
    applied there too, not just on the clustered path."""
    corpus = tmp_path / "repo"
    corpus.mkdir()
    readme = corpus / "README.md"
    guide = corpus / "GUIDE.md"
    readme.write_text("# Readme\nInitial content\n", encoding="utf-8")
    guide.write_text("# Guide\nGuide content\n", encoding="utf-8")

    out_dir = corpus / "graphify-out"

    def _mock_llm_run1(files, **kwargs):
        on_chunk = kwargs.get("on_chunk_done")
        res = {
            "nodes": [
                {"id": "readme_doc", "label": "Readme", "file_type": "document", "source_file": "README.md"},
                {"id": "readme_sec1", "label": "Section 1", "file_type": "document", "source_file": "README.md"},
                {"id": "readme_sec2", "label": "Section 2", "file_type": "document", "source_file": "README.md"},
                {"id": "guide_doc", "label": "Guide", "file_type": "document", "source_file": "GUIDE.md"},
                {"id": "guide_sec1", "label": "Guide Sec", "file_type": "document", "source_file": "GUIDE.md"},
            ],
            "edges": [], "hyperedges": [],
            "input_tokens": 10, "output_tokens": 10, "uncovered_files": [],
        }
        if on_chunk:
            on_chunk(0, 1, res)
        return res

    monkeypatch.setattr(llmmod, "extract_corpus_parallel", _mock_llm_run1)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-fake")

    monkeypatch.setattr(mainmod.sys, "argv",
                         ["graphify", "extract", str(corpus), "--backend", "claude", "--no-cluster"])
    assert _run_cli() == 0

    graph1 = json.loads((out_dir / "graph.json").read_text(encoding="utf-8"))
    assert len(graph1["nodes"]) == 5

    readme.write_text("# Readme\nEdited content\n", encoding="utf-8")

    def _mock_llm_run2(files, **kwargs):
        on_chunk = kwargs.get("on_chunk_done")
        res = {
            "nodes": [
                {"id": "readme_doc_renamed", "label": "Readme Renamed", "file_type": "document", "source_file": "README.md"},
            ],
            "edges": [], "hyperedges": [],
            "input_tokens": 10, "output_tokens": 5, "uncovered_files": [],
        }
        if on_chunk:
            on_chunk(0, 1, res)
        return res

    monkeypatch.setattr(llmmod, "extract_corpus_parallel", _mock_llm_run2)
    monkeypatch.setattr(mainmod.sys, "argv",
                         ["graphify", "extract", str(corpus), "--backend", "claude", "--no-cluster"])

    code2 = _run_cli()
    assert code2 == 0

    err = capsys.readouterr().err
    assert "unverified semantic shrink detected for 'README.md' (3 -> 1 nodes)" in err
    assert "shrink guard stays armed" not in err

    graph2 = json.loads((out_dir / "graph.json").read_text(encoding="utf-8"))
    assert len(graph2["nodes"]) == 3


def test_3203_allow_partial_override_permits_intentional_reduction(tmp_path, monkeypatch, capsys):
    """Passing --allow-partial permits an intentional semantic reduction and stamps manifest."""
    corpus = tmp_path / "repo"
    corpus.mkdir()
    readme = corpus / "README.md"
    readme.write_text("# Readme\nInitial content\n", encoding="utf-8")

    out_dir = corpus / "graphify-out"

    def _mock_llm_run1(files, **kwargs):
        on_chunk = kwargs.get("on_chunk_done")
        res = {
            "nodes": [
                {"id": "readme_doc", "label": "Readme", "file_type": "document", "source_file": "README.md"},
                {"id": "readme_sec1", "label": "Section 1", "file_type": "document", "source_file": "README.md"},
                {"id": "readme_sec2", "label": "Section 2", "file_type": "document", "source_file": "README.md"},
            ],
            "edges": [], "hyperedges": [],
            "input_tokens": 10, "output_tokens": 10, "uncovered_files": [],
        }
        if on_chunk:
            on_chunk(0, 1, res)
        return res

    monkeypatch.setattr(llmmod, "extract_corpus_parallel", _mock_llm_run1)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-fake")

    monkeypatch.setattr(mainmod.sys, "argv", ["graphify", "extract", str(corpus), "--backend", "claude"])
    code1 = _run_cli()
    assert code1 == 0

    # Re-extract with --allow-partial
    readme.write_text("# Readme\nShortened content\n", encoding="utf-8")

    def _mock_llm_run2(files, **kwargs):
        on_chunk = kwargs.get("on_chunk_done")
        res = {
            "nodes": [
                {"id": "readme_doc", "label": "Readme", "file_type": "document", "source_file": "README.md"},
            ],
            "edges": [], "hyperedges": [],
            "input_tokens": 10, "output_tokens": 5, "uncovered_files": [],
        }
        if on_chunk:
            on_chunk(0, 1, res)
        return res

    monkeypatch.setattr(llmmod, "extract_corpus_parallel", _mock_llm_run2)
    monkeypatch.setattr(
        mainmod.sys, "argv",
        ["graphify", "extract", str(corpus), "--backend", "claude", "--allow-partial"],
    )

    code2 = _run_cli()
    assert code2 == 0

    # With override, the 1-node graph is persisted
    graph = json.loads((out_dir / "graph.json").read_text(encoding="utf-8"))
    assert len(graph["nodes"]) == 1


# -- 3. #5083: the degraded cache entry must not pin the corpus forever --------

_PROMPT = llmmod._extraction_system(deep=False)


def _doc_result(sf: str, count: int, prefix: str) -> dict:
    return {
        "nodes": [
            {
                "id": f"{prefix}_{i}",
                "label": f"{sf} {i}",
                "file_type": "document",
                "source_file": sf,
            }
            for i in range(count)
        ],
        "edges": [],
        "hyperedges": [],
        "input_tokens": 10,
        "output_tokens": 10,
        "uncovered_files": [],
    }


def _mock_extract(result: dict, calls: list):
    def _run(files, **kwargs):
        calls.append([str(f) for f in files])
        on_chunk = kwargs.get("on_chunk_done")
        if on_chunk:
            on_chunk(0, 1, result)
        return result

    return _run


def _cache_entry(root: Path, path: Path) -> Path:
    from graphify.cache import _resolve_prompt_fp, cache_dir, file_hash

    fp = _resolve_prompt_fp(_PROMPT)
    digest = file_hash(path, root)
    return cache_dir(root, "semantic", fp) / digest[:2] / f"{digest}.json"


def _clear_partial_flag(entry: Path) -> None:
    """Simulate an entry written by a graphify that predates this fix."""
    data = json.loads(entry.read_text(encoding="utf-8"))
    data.pop("partial", None)
    entry.write_text(json.dumps(data), encoding="utf-8")


def _boot_corpus(tmp_path, monkeypatch, capsys, calls):
    corpus = tmp_path / "repo"
    corpus.mkdir()
    readme = corpus / "README.md"
    readme.write_text("# Readme\nInitial content\n", encoding="utf-8")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-fake")
    monkeypatch.setattr(
        llmmod, "extract_corpus_parallel", _mock_extract(_doc_result("README.md", 3, "readme_n"), calls)
    )
    monkeypatch.setattr(
        mainmod.sys, "argv", ["graphify", "extract", str(corpus), "--backend", "claude"]
    )
    assert _run_cli() == 0
    capsys.readouterr()
    return corpus, readme


def test_5083_degraded_entry_is_marked_partial_and_next_run_reextracts(
    tmp_path, monkeypatch, capsys
):
    calls: list = []
    corpus, readme = _boot_corpus(tmp_path, monkeypatch, capsys, calls)
    out_dir = corpus / "graphify-out"

    readme.write_text("# Readme\nEdited content\n", encoding="utf-8")
    monkeypatch.setattr(
        llmmod, "extract_corpus_parallel", _mock_extract(_doc_result("README.md", 1, "readme_doc"), calls)
    )
    assert _run_cli() == 1
    err = capsys.readouterr().err
    assert "unverified semantic shrink detected for 'README.md' (3 -> 1 nodes)" in err
    assert "marked 1 semantic cache entry partial" in err

    from graphify.cache import load_cached

    assert load_cached(readme, root=corpus, kind="semantic", prompt=_PROMPT) is None
    kept = load_cached(
        readme, root=corpus, kind="semantic", prompt=_PROMPT, allow_partial=True
    )
    assert kept["partial"] is True
    assert len(kept["nodes"]) == 1
    # The graph on disk is untouched.
    assert len(json.loads((out_dir / "graph.json").read_text(encoding="utf-8"))["nodes"]) == 3

    # Next run: the partial entry is a MISS, so the model is consulted again and
    # the healthy extraction lands instead of re-failing against the cache.
    monkeypatch.setattr(
        llmmod, "extract_corpus_parallel", _mock_extract(_doc_result("README.md", 24, "readme_h"), calls)
    )
    assert _run_cli() == 0
    assert any(str(readme) in c for c in calls[-1])
    assert len(json.loads((out_dir / "graph.json").read_text(encoding="utf-8"))["nodes"]) == 24


def test_5083_cached_degraded_replay_is_marked_and_does_not_advise_allow_partial(
    tmp_path, monkeypatch, capsys
):
    calls: list = []
    corpus, readme = _boot_corpus(tmp_path, monkeypatch, capsys, calls)

    readme.write_text("# Readme\nEdited content\n", encoding="utf-8")
    monkeypatch.setattr(
        llmmod, "extract_corpus_parallel", _mock_extract(_doc_result("README.md", 1, "readme_doc"), calls)
    )
    assert _run_cli() == 1
    capsys.readouterr()

    # Pretend the 1-node entry was written by a graphify that predates the fix:
    # the shrink guard refuses, but nothing marks the entry, so the next run
    # replays it without ever calling the model.
    entry = _cache_entry(corpus, readme)
    _clear_partial_flag(entry)

    def _must_not_call(files, **kwargs):  # pragma: no cover - must stay uncalled
        raise AssertionError(f"a cached degraded replay must not call the model: {files}")

    monkeypatch.setattr(llmmod, "extract_corpus_parallel", _must_not_call)
    assert _run_cli() == 1
    err = capsys.readouterr().err
    assert "replayed from the semantic" in err
    assert "Do NOT pass --allow-partial" in err
    # No misleading "pass --allow-partial" advice for a cached replay.
    assert "pass --allow-partial to overwrite a larger existing graph" not in err
    assert "marked 1 semantic cache entry partial" in err
    assert json.loads(entry.read_text(encoding="utf-8"))["partial"] is True

    # Re-run now re-extracts and heals the graph.
    monkeypatch.setattr(
        llmmod, "extract_corpus_parallel", _mock_extract(_doc_result("README.md", 24, "readme_h"), calls)
    )
    assert _run_cli() == 0
    assert any(str(readme) in c for c in calls[-1])
    assert len(
        json.loads((corpus / "graphify-out" / "graph.json").read_text(encoding="utf-8"))["nodes"]
    ) == 24


# -- Review finding: net-total comparison masks an unflagged loss (#3412 review) --

def test_shrink_is_self_explained_rejects_a_masked_unflagged_loss():
    """Review finding on #3412: comparing the NET total shrink against the
    flagged file's own reported drop lets unrelated growth elsewhere mask a
    genuine, unflagged loss. README.md explains a drop of 2 (3 -> 1); a.py
    silently also lost 2 nodes nobody flagged, but a brand new file gained 2
    nodes elsewhere, so the net total shrink (old 10 -> new 8, down 2) still
    exactly equals README's own explained drop -- the old net sum comparison
    returned True here, waving through an undetected loss that is exactly
    what the #3203 guard exists to catch. The per source check must refuse:
    a.py shrank and is not one of the flagged sources."""
    unverified_shrink = {"README.md": (3, 1)}
    old_ids = {"README.md": {"r0", "r1", "r2"}, "a.py": {f"a{i}" for i in range(7)}}
    new_ids = {"README.md": {"r0"}, "a.py": {f"a{i}" for i in range(5)},
               "new_file.py": {"n0", "n1"}}
    assert _shrink_is_self_explained(unverified_shrink, old_ids, new_ids) is False


def test_shrink_is_self_explained_accepts_a_genuinely_self_explained_shrink():
    """The positive case the #3412 exemption exists for: only the flagged
    file's count went down, nothing else in the corpus shrank at all."""
    unverified_shrink = {"README.md": (3, 1)}
    a_ids = {f"a{i}" for i in range(7)}
    old_ids = {"README.md": {"r0", "r1", "r2"}, "a.py": a_ids}
    new_ids = {"README.md": {"r0"}, "a.py": a_ids}
    assert _shrink_is_self_explained(unverified_shrink, old_ids, new_ids) is True


def test_shrink_is_self_explained_accepts_unflagged_growth_not_just_equality():
    """An unflagged source is only a problem if it SHRANK; growing further
    (e.g. new content appended during the same run) is not itself suspicious
    and must not re-arm a guard that would otherwise release."""
    unverified_shrink = {"README.md": (3, 1)}
    a_ids = {f"a{i}" for i in range(7)}
    old_ids = {"README.md": {"r0", "r1", "r2"}, "a.py": a_ids}
    new_ids = {"README.md": {"r0"}, "a.py": a_ids | {"a7", "a8"}}
    assert _shrink_is_self_explained(unverified_shrink, old_ids, new_ids) is True


def test_shrink_is_self_explained_rejects_a_swap_hidden_behind_an_equal_count():
    """Review finding on #3412: an unflagged source's node count alone cannot
    tell a genuine loss apart from that same source losing old nodes and
    gaining an equal number of unrelated new ones this run. a.py keeps its
    count at 7 (old count == new count) but two of its old ids (a5, a6) are
    gone, replaced by two ids (a7, a8) that were never there before -- a real
    loss a count comparison would silently wave through."""
    unverified_shrink = {"README.md": (3, 1)}
    old_ids = {"README.md": {"r0", "r1", "r2"}, "a.py": {f"a{i}" for i in range(7)}}
    new_ids = {"README.md": {"r0"},
               "a.py": {f"a{i}" for i in range(5)} | {"a7", "a8"}}
    assert len(old_ids["a.py"]) == len(new_ids["a.py"]) == 7
    assert _shrink_is_self_explained(unverified_shrink, old_ids, new_ids) is False


def test_shrink_is_self_explained_rejects_a_loss_hidden_in_the_no_source_file_bucket():
    """Review finding on #3412: nodes with no source_file share one bucket
    keyed by the empty string. A loss among them, masked by an equal number
    of unrelated new no-source_file nodes landing this run, must be caught
    the same way a named source's loss is."""
    unverified_shrink = {"README.md": (3, 1)}
    old_ids = {"README.md": {"r0", "r1", "r2"}, "": {"c0", "c1", "c2"}}
    new_ids = {"README.md": {"r0"}, "": {"c0", "c3", "c4"}}
    assert len(old_ids[""]) == len(new_ids[""]) == 3
    assert _shrink_is_self_explained(unverified_shrink, old_ids, new_ids) is False


def test_node_ids_by_source_groups_a_plain_node_list():
    nodes = [
        {"id": "a1", "source_file": "a.py"},
        {"id": "a2", "source_file": "a.py"},
        {"id": "b1", "source_file": "b.py"},
    ]
    assert _node_ids_by_source(nodes) == {"a.py": {"a1", "a2"}, "b.py": {"b1"}}


def test_existing_graph_node_counts_by_source_groups_an_existing_graph(tmp_path):
    gp = tmp_path / "graphify-out" / "graph.json"
    _write_graph(
        gp,
        [_sem_node("doc.md", f"n{i}") for i in range(3)] + [_sem_node("other.md", "n0")],
    )
    assert existing_graph_node_counts_by_source(gp) == {"doc.md": 3, "other.md": 1}


def test_existing_graph_node_ids_by_source_groups_an_existing_graph(tmp_path):
    gp = tmp_path / "graphify-out" / "graph.json"
    _write_graph(
        gp,
        [_sem_node("doc.md", f"n{i}") for i in range(3)] + [_sem_node("other.md", "n0")],
    )
    assert existing_graph_node_ids_by_source(gp) == {
        "doc.md": {"doc_md_n0", "doc_md_n1", "doc_md_n2"},
        "other.md": {"other_md_n0"},
    }


def test_shrink_is_self_explained_refuses_when_corpus_is_only_the_flagged_file():
    """A corpus whose only tracked source is the flagged one gives the
    exemption nothing real to verify against, so it must stay refused even
    though no OTHER source technically shrank (#5083)."""
    unverified_shrink = {"README.md": (3, 1)}
    old_ids = {"README.md": {"r0", "r1", "r2"}}
    new_ids = {"README.md": {"r0"}}
    assert _shrink_is_self_explained(unverified_shrink, old_ids, new_ids) is False


def test_shrink_has_cached_replay_detects_an_overlapping_flagged_source(tmp_path):
    from graphify.cli import _shrink_has_cached_replay
    readme = tmp_path / "README.md"
    readme.write_text("x", encoding="utf-8")
    unverified_shrink = {"README.md": (3, 1)}
    assert _shrink_has_cached_replay(unverified_shrink, [str(readme)], tmp_path) is True


def test_shrink_has_cached_replay_is_false_for_a_fresh_source(tmp_path):
    from graphify.cli import _shrink_has_cached_replay
    other = tmp_path / "OTHER.md"
    other.write_text("x", encoding="utf-8")
    unverified_shrink = {"README.md": (3, 1)}
    assert _shrink_has_cached_replay(unverified_shrink, [str(other)], tmp_path) is False
    assert _shrink_has_cached_replay(unverified_shrink, [], tmp_path) is False
