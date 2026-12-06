"""Tests for `graphify extract` CLI dispatch path in graphify.__main__."""
from __future__ import annotations

import os

import pytest

import graphify.__main__ as mainmod


def _make_corpus(tmp_path):
    """Minimal corpus: one Go code file + one Markdown doc.

    Both file types are needed so semantic extraction is requested
    (docs path triggers the LLM step we want to assert against).
    """
    (tmp_path / "main.go").write_text("package main\nfunc main() {}\n")
    (tmp_path / "README.md").write_text("# Notes\nThe main function entry point.\n")
    return tmp_path


@pytest.fixture
def ignored_nested_repo(monkeypatch, tmp_path):
    import subprocess

    corpus = tmp_path / "corpus"
    nested = corpus / "nested"
    nested.mkdir(parents=True)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    for repo in (corpus, nested):
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    (nested / "tracked.py").write_text("def tracked():\n    return 1\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(nested), "add", "tracked.py"], check=True
    )
    (corpus / ".gitignore").write_text("nested/\n", encoding="utf-8")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    return corpus


@pytest.mark.parametrize("has_visible_code", [False, True])
def test_extract_reports_ignored_nested_tracked_repo(
    monkeypatch, tmp_path, capsys, ignored_nested_repo, has_visible_code
):
    corpus = ignored_nested_repo
    if has_visible_code:
        (corpus / "keep.py").write_text("def keep():\n    return 1\n", encoding="utf-8")
    real_scandir = os.scandir

    def _guarded_scandir(path):
        from pathlib import Path

        assert not Path(path).is_relative_to(corpus / "nested")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", _guarded_scandir)
    out = tmp_path / "output"
    _run_extract(monkeypatch, [
        "graphify", "extract", str(corpus), "--code-only", "--no-cluster",
        "--out", str(out),
    ])
    text = capsys.readouterr().out
    assert "1 path(s) ignored by ignore rules" in text
    assert "pruned directories count once" in text
    assert "'nested/'" in text
    assert "--no-gitignore bypasses VCS ignore rules only" in text
    assert ".graphifyignore and --exclude still apply" in text
    assert "tracked.py" not in text
    graph = out / "graphify-out" / "graph.json"
    if graph.exists():
        assert "nested/tracked.py" not in _node_sources(graph)


@pytest.mark.parametrize("explicit_ignore", [None, "graphifyignore", "exclude"])
def test_extract_no_gitignore_summary_respects_explicit_rules(
    monkeypatch, tmp_path, capsys, ignored_nested_repo, explicit_ignore
):
    corpus = ignored_nested_repo
    args = ["--no-gitignore"]
    if explicit_ignore == "graphifyignore":
        (corpus / ".graphifyignore").write_text("nested/\n", encoding="utf-8")
    elif explicit_ignore == "exclude":
        args += ["--exclude", "nested/"]
    out = tmp_path / "output"
    _run_extract(monkeypatch, [
        "graphify", "extract", str(corpus), "--code-only", "--no-cluster",
        "--out", str(out), *args,
    ])
    text = capsys.readouterr().out
    if explicit_ignore is None:
        assert "path(s) ignored" not in text
        assert "VCS ignore rules" not in text
        assert "nested/tracked.py" in _node_sources(out / "graphify-out" / "graph.json")
    else:
        assert "1 path(s) ignored by ignore rules" in text
        assert "'nested/'" in text
        assert "VCS ignore rules disabled" in text
        assert ".graphifyignore and --exclude still apply" in text
        assert "--no-gitignore bypasses" not in text


def test_extract_ignored_samples_are_bounded_sorted_and_noise_free(monkeypatch, tmp_path, capsys):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    names = ["z-dir", "e-dir", "d-dir", "b-dir"]
    for name in [*names, "node_modules"]:
        directory = corpus / name
        directory.mkdir()
        (directory / "hidden.py").write_text("value = 1\n", encoding="utf-8")
    (corpus / "a.py").write_text("value = 1\n", encoding="utf-8")
    (corpus / ".graphifyignore").write_text("*-dir/\na.py\n", encoding="utf-8")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    _run_extract(monkeypatch, [
        "graphify", "extract", str(corpus), "--code-only", "--no-cluster",
        "--out", str(tmp_path / "output"),
    ])
    text = capsys.readouterr().out
    assert "5 path(s) ignored by ignore rules" in text
    assert "'a.py', 'b-dir/', 'd-dir/' (+2 more)" in text
    assert "e-dir" not in text
    assert "z-dir" not in text
    assert "node_modules" not in text
    assert "hidden.py" not in text


def test_extract_default_noise_alone_has_no_ignore_summary(monkeypatch, tmp_path, capsys):
    corpus = tmp_path / "corpus"
    (corpus / "node_modules").mkdir(parents=True)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    _run_extract(monkeypatch, [
        "graphify", "extract", str(corpus), "--code-only", "--no-cluster",
        "--out", str(tmp_path / "output"),
    ])
    text = capsys.readouterr().out
    assert "path(s) ignored" not in text
    assert "VCS ignore rules" not in text


def test_extract_exits_nonzero_when_ast_extraction_raises(
    monkeypatch, tmp_path, capsys
):
    """#2445: an AST-pass failure on a fresh build must not be presented as a
    successful empty corpus (exit 0 + 0-node graph.json)."""
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "main.go").write_text("package main\nfunc main() {}\n")
    out_dir = tmp_path / "out"

    import graphify.extract as extractmod

    def _ast_failed(paths, **kwargs):
        raise RuntimeError("worker pool failed")

    monkeypatch.setattr(extractmod, "extract", _ast_failed)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys,
        "argv",
        ["graphify", "extract", str(corpus), "--code-only",
         "--out", str(out_dir)],
    )

    with pytest.raises(SystemExit) as exc_info:
        mainmod.main()

    assert exc_info.value.code == 1
    assert (
        "[graphify extract] AST extraction failed: worker pool failed"
        in capsys.readouterr().err
    )
    assert not (out_dir / "graphify-out" / "graph.json").exists(), (
        "graph.json must not be written when the whole AST pass is lost"
    )


def test_extract_allow_partial_continues_past_ast_failure(
    monkeypatch, tmp_path, capsys
):
    """#2445 complement: --allow-partial opts back into the best-effort path —
    the run continues, and a graph built from the surviving (semantic) pass is
    written with exit 0."""
    corpus = _make_corpus(tmp_path)  # main.go + README.md
    out_dir = tmp_path / "out"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")

    import graphify.extract as extractmod

    def _ast_failed(paths, **kwargs):
        raise RuntimeError("worker pool failed")

    monkeypatch.setattr(extractmod, "extract", _ast_failed)

    def _one_chunk_succeeded(paths, **kwargs):
        chunk = {
            "nodes": [
                {"id": "concept_main_entry", "label": "main entry point",
                 "type": "concept", "source_file": "README.md"},
            ],
            "edges": [],
            "hyperedges": [],
        }
        on_chunk = kwargs.get("on_chunk_done")
        if on_chunk:
            on_chunk(0, 1, chunk)
        return {**chunk, "input_tokens": 100, "output_tokens": 50}

    monkeypatch.setattr(
        "graphify.llm.extract_corpus_parallel", _one_chunk_succeeded
    )
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys,
        "argv",
        ["graphify", "extract", str(corpus), "--backend", "claude",
         "--allow-partial", "--out", str(out_dir)],
    )

    try:
        mainmod.main()
    except SystemExit as exc:
        assert exc.code in (None, 0), f"unexpected exit code {exc.code}"

    assert "AST extraction failed" in capsys.readouterr().err
    assert (out_dir / "graphify-out" / "graph.json").exists(), (
        "--allow-partial must still write the best-effort graph"
    )


def test_extract_exits_nonzero_when_all_semantic_chunks_fail(
    monkeypatch, tmp_path, capsys
):
    """When every semantic chunk errors (e.g. backend SDK not installed),
    the CLI must exit non-zero instead of silently writing an AST-only graph.

    The bug this guards: `pip install graphifyy` doesn't pull in `anthropic`,
    so `graphify extract --backend claude` would print per-chunk errors and
    still exit 0 with a graph.json. Callers checking exit status saw success.
    """
    corpus = _make_corpus(tmp_path)
    out_dir = tmp_path / "out"

    # Stub the API-key check so the backend gate doesn't reject before we
    # reach the semantic-extraction step.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")

    # Patch extract_corpus_parallel to simulate "all chunks failed":
    # return an empty merged accumulator without ever invoking on_chunk_done.
    # This matches the real behavior of extract_corpus_parallel when every
    # chunk raises (the per-chunk failures print to stderr and the loop
    # continues without calling the success callback).
    def _all_chunks_failed(paths, **kwargs):
        return {
            "nodes": [],
            "edges": [],
            "hyperedges": [],
            "input_tokens": 0,
            "output_tokens": 0,
        }

    monkeypatch.setattr(
        "graphify.llm.extract_corpus_parallel", _all_chunks_failed
    )
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys,
        "argv",
        ["graphify", "extract", str(corpus), "--backend", "claude",
         "--out", str(out_dir)],
    )

    with pytest.raises(SystemExit) as exc_info:
        mainmod.main()

    assert exc_info.value.code == 1, (
        f"expected exit code 1 when all semantic chunks fail, "
        f"got {exc_info.value.code}"
    )

    stderr = capsys.readouterr().err
    assert "all semantic chunks failed" in stderr
    assert "claude" in stderr

    # No graph.json should have been written - the failure must abort before
    # the merge/cluster/write phase, not after.
    assert not (out_dir / "graphify-out" / "graph.json").exists(), (
        "graph.json must not be written when semantic extraction fails"
    )


def test_extract_succeeds_when_at_least_one_chunk_completes(
    monkeypatch, tmp_path
):
    """Sanity counter-test: a successful chunk run keeps exit 0. Confirms the
    new guard only fires on the all-failed path, not on every extract."""
    corpus = _make_corpus(tmp_path)
    out_dir = tmp_path / "out"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")

    def _one_chunk_succeeded(paths, **kwargs):
        on_chunk = kwargs.get("on_chunk_done")
        if on_chunk:
            on_chunk(0, 1, {"nodes": [], "edges": [], "hyperedges": []})
        return {
            "nodes": [],
            "edges": [],
            "hyperedges": [],
            "input_tokens": 100,
            "output_tokens": 50,
        }

    monkeypatch.setattr(
        "graphify.llm.extract_corpus_parallel", _one_chunk_succeeded
    )
    cache_call = {}

    def _capture_semantic_cache(*args, **kwargs):
        cache_call.update(kwargs)
        return 0

    monkeypatch.setattr(
        "graphify.cache.save_semantic_cache", _capture_semantic_cache
    )
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys,
        "argv",
        ["graphify", "extract", str(corpus), "--backend", "claude",
         "--out", str(out_dir)],
    )

    # extract may still raise SystemExit at the end (clean exit code 0)
    # depending on platform; accept either no exception or SystemExit(0).
    try:
        mainmod.main()
    except SystemExit as exc:
        assert exc.code in (None, 0), f"unexpected exit code {exc.code}"

    # graph.json should exist on the happy path
    assert (out_dir / "graphify-out" / "graph.json").exists(), (
        "graph.json must be written on the happy path"
    )
    assert {
        str(path) for path in cache_call["allowed_source_files"]
    } == {str(corpus / "README.md")}


def test_extract_passes_cached_node_ids_to_fresh_provenance_resolution(
    monkeypatch, tmp_path,
):
    from graphify.cache import save_semantic_cache
    from graphify.llm import _extraction_system

    corpus = _make_corpus(tmp_path)
    cached_doc = corpus / "CACHED.md"
    cached_doc.write_text("# Cached\nAn authoritative cached entity.\n")
    out_dir = tmp_path / "out"
    save_semantic_cache(
        [{
            "id": "cached_entity",
            "label": "Cached Entity",
            "source_file": "CACHED.md",
            "file_type": "document",
        }, *[
            {"id": invalid_id, "label": "Invalid ID", "source_file": "CACHED.md",
             "file_type": "document"}
            for invalid_id in (0, "")
        ]],
        [], [], root=corpus, cache_root=out_dir,
        prompt=_extraction_system(),
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")
    captured = {}

    def _fresh(paths, **kwargs):
        captured.update(kwargs)
        result = {
            "nodes": [{
                "id": "readme",
                "label": "README",
                "source_file": "README.md",
                "file_type": "document",
            }],
            "edges": [], "hyperedges": [],
            "input_tokens": 1, "output_tokens": 1,
        }
        kwargs["on_chunk_done"](0, 1, result)
        return result

    monkeypatch.setattr("graphify.llm.extract_corpus_parallel", _fresh)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys,
        "argv",
        ["graphify", "extract", str(corpus), "--backend", "claude", "--out", str(out_dir)],
    )

    try:
        mainmod.main()
    except SystemExit as exc:
        assert exc.code in (None, 0), f"unexpected exit code {exc.code}"

    assert captured["known_node_ids"] == {"cached_entity"}


@pytest.mark.parametrize("scan_name, source_name", [
    ("B.md", "B.md"),
    ("cafe\u0301.md", "caf\u00e9.md"),
])
def test_incremental_extract_resolves_foreign_stub_against_unchanged_graph_node(
    monkeypatch, tmp_path, scan_name, source_name,
):
    import graphify.llm as llmmod

    corpus = tmp_path / "corpus"
    corpus.mkdir()
    changed = corpus / "A.md"
    unchanged = corpus / scan_name
    changed.write_text("# A\nInitial content.\n")
    unchanged.write_text("# B\nAuthoritative target.\n")
    if scan_name != source_name and (
        not (corpus / source_name).is_file()
        or not unchanged.samefile(corpus / source_name)
    ):
        pytest.skip("Filesystem does not alias NFC and NFD filename spellings")
    out_dir = tmp_path / "out"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")
    real_parallel = llmmod.extract_corpus_parallel

    def _initial(paths, **kwargs):
        result = {
            "nodes": [
                {"id": "a", "label": "A", "source_file": "A.md", "file_type": "document"},
                {"id": "b", "label": "B", "source_file": scan_name, "file_type": "document"},
            ],
            "edges": [], "hyperedges": [],
            "input_tokens": 2, "output_tokens": 2,
        }
        kwargs["on_chunk_done"](0, 1, result)
        return result

    monkeypatch.setattr(llmmod, "extract_corpus_parallel", _initial)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)

    def _run_extract():
        monkeypatch.setattr(
            mainmod.sys, "argv",
            ["graphify", "extract", str(corpus), "--backend", "claude",
             "--no-cluster", "--out", str(out_dir)],
        )
        try:
            mainmod.main()
        except SystemExit as exc:
            assert exc.code in (None, 0), f"unexpected exit code {exc.code}"

    _run_extract()
    # A valid persisted graph may use NFC while the filesystem scan returns
    # NFD, especially on macOS (#2210/#2221). Keep that unchanged source as
    # authority when the fresh response's same-ID foreign stub is removed.
    import json
    graph_path = out_dir / "graphify-out" / "graph.json"
    initial_graph = json.loads(graph_path.read_text(encoding="utf-8"))
    for node in initial_graph["nodes"]:
        if node["id"] == "b":
            node["source_file"] = source_name
    initial_graph["nodes"].extend(
        {"id": invalid_id, "label": "Invalid ID", "source_file": source_name,
         "file_type": "document"}
        for invalid_id in (0, "")
    )
    graph_path.write_text(json.dumps(initial_graph), encoding="utf-8")
    changed.write_text("# A\nChanged content that references B.\n")

    calls = []

    def _persistent_mismatch(_chunk, **_kwargs):
        calls.append(1)
        return {
            "nodes": [
                {"id": "a", "label": "A changed", "source_file": "A.md", "file_type": "document"},
                {"id": "b", "label": "stale stub", "source_file": source_name, "file_type": "document"},
            ],
            "edges": [
                {"source": "a", "target": "b", "relation": "references", "source_file": "A.md"},
            ],
            "hyperedges": [
                {"id": "a_b", "nodes": ["a", "b"], "source_file": "A.md"},
            ],
            "input_tokens": 1, "output_tokens": 1, "finish_reason": "stop",
        }

    captured = {}

    def _incremental(paths, **kwargs):
        captured["known_node_ids"] = set(kwargs["known_node_ids"])
        result = real_parallel(paths, **kwargs)
        captured["result"] = result
        return result

    monkeypatch.setattr(llmmod, "extract_corpus_parallel", _incremental)
    monkeypatch.setattr(llmmod, "extract_files_direct", _persistent_mismatch)
    _run_extract()

    assert calls == [1, 1]
    assert captured["known_node_ids"] == {"b"}
    assert [node["id"] for node in captured["result"]["nodes"]] == ["a"]
    assert [(edge["source"], edge["target"]) for edge in captured["result"]["edges"]] == [
        ("a", "b"),
    ]
    assert [(edge["id"], edge["nodes"]) for edge in captured["result"]["hyperedges"]] == [
        ("a_b", ["a", "b"]),
    ]
    assert str(changed) in captured["result"]["_partial_files"]
    final_graph = json.loads(graph_path.read_text(encoding="utf-8"))
    # Invalid existing IDs remain ordinary retained data, never resolution authority.
    assert {node["id"] for node in final_graph["nodes"]} == {"a", "b", 0, ""}
    assert [(edge["source"], edge["target"]) for edge in final_graph["edges"]] == [("a", "b")]
    assert [(edge["id"], edge["nodes"]) for edge in final_graph["hyperedges"]] == [
        ("a_b", ["a", "b"]),
    ]


def test_incremental_partial_run_preserves_untouched_semantic_hash(
    monkeypatch, tmp_path
):
    """#1948 caller-side guard: an incremental run that only re-dispatches the
    CHANGED subset must not blank semantic_hash for live-but-untouched files.

    clear_semantic must be derived from what was actually SENT to the backend
    this run (semantic_files), not from the full live corpus (files_by_type):
    with the latter, every unchanged doc lands in the clear set on every
    incremental run, so the very next run re-extracts the whole corpus,
    forever."""
    import json

    corpus = _make_corpus(tmp_path)  # main.go + README.md
    (corpus / "OTHER.md").write_text("# Other\nAn independent second doc.\n")
    out_dir = tmp_path / "out"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")

    dispatched: list[list[str]] = []

    def _stamp_everything_sent(paths, **kwargs):
        sent = sorted(os.path.relpath(str(p), str(corpus)) for p in paths)
        dispatched.append(sent)
        on_chunk = kwargs.get("on_chunk_done")
        if on_chunk:
            on_chunk(0, 1, {"nodes": [], "edges": [], "hyperedges": []})
        return {
            "nodes": [{"id": f"n-{rel}", "source_file": rel,
                       "file_type": "document"} for rel in sent],
            "edges": [],
            "hyperedges": [],
            "input_tokens": 10,
            "output_tokens": 5,
        }

    monkeypatch.setattr(
        "graphify.llm.extract_corpus_parallel", _stamp_everything_sent
    )
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)

    def _run_extract():
        monkeypatch.setattr(
            mainmod.sys, "argv",
            ["graphify", "extract", str(corpus), "--backend", "claude",
             "--no-cluster", "--out", str(out_dir)],
        )
        try:
            mainmod.main()
        except SystemExit as exc:
            assert exc.code in (None, 0), f"unexpected exit code {exc.code}"

    # Run 1: full scan — both docs dispatched and stamped.
    _run_extract()
    manifest_path = out_dir / "graphify-out" / "manifest.json"
    m1 = json.loads(manifest_path.read_text())
    assert m1["README.md"].get("semantic_hash")
    assert m1["OTHER.md"].get("semantic_hash")

    # Run 2: only README.md changes → the incremental gate dispatches it alone.
    (corpus / "README.md").write_text("# Notes\nChanged content, new hash.\n")
    _run_extract()
    assert dispatched[-1] == ["README.md"], (
        f"run 2 should dispatch only the changed doc, got {dispatched[-1]}"
    )
    m2 = json.loads(manifest_path.read_text())
    assert m2["README.md"].get("semantic_hash")
    # The heart of the guard: an untouched, never-dispatched live doc keeps
    # its stamp across a partial incremental run.
    assert m2["OTHER.md"].get("semantic_hash"), (
        "untouched doc's semantic_hash was blanked by a partial incremental "
        "run — clear_semantic was derived from the full live corpus instead "
        "of the dispatched subset (#1948)"
    )


def test_truncated_doc_semantic_hash_is_cleared_for_requeue(monkeypatch, tmp_path):
    """#1948 x #1950 interaction: a doc stamped complete on a prior run that
    TRUNCATES (partial) this run must have its stale semantic_hash cleared, so
    detect_incremental re-queues it — not inherit the old hash and look
    unchanged. Partial files are dropped by _stamped_manifest_files, so they
    land in clear_semantic (dispatched-but-not-stamped)."""
    import json

    corpus = _make_corpus(tmp_path)  # main.go + README.md
    out_dir = tmp_path / "out"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")
    partial_run = {"on": False}

    def _extract(paths, **kwargs):
        rels = sorted(os.path.relpath(str(p), str(corpus)) for p in paths)
        on_chunk = kwargs.get("on_chunk_done")
        if on_chunk:
            on_chunk(0, 1, {"nodes": [], "edges": [], "hyperedges": []})
        node = {"id": "n-readme", "source_file": "README.md", "file_type": "document"}
        if partial_run["on"] and "README.md" in rels:
            node["_partial"] = True  # this run truncated README.md
        return {"nodes": [node] if "README.md" in rels else [],
                "edges": [], "hyperedges": [], "input_tokens": 10, "output_tokens": 5}

    monkeypatch.setattr("graphify.llm.extract_corpus_parallel", _extract)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)

    def _run():
        monkeypatch.setattr(mainmod.sys, "argv",
                            ["graphify", "extract", str(corpus), "--backend", "claude",
                             "--no-cluster", "--out", str(out_dir)])
        try:
            mainmod.main()
        except SystemExit as exc:
            assert exc.code in (None, 0)

    manifest_path = out_dir / "graphify-out" / "manifest.json"
    _run()  # run 1: complete
    assert json.loads(manifest_path.read_text())["README.md"].get("semantic_hash")

    # run 2: README.md changes and truncates (partial) this time.
    (corpus / "README.md").write_text("# Notes\nNew, longer content that truncated.\n")
    partial_run["on"] = True
    _run()
    m2 = json.loads(manifest_path.read_text())
    assert not m2.get("README.md", {}).get("semantic_hash"), (
        "a truncated doc's stale semantic_hash must be cleared so it is "
        "re-queued next run (#1948 x #1950)"
    )


def test_manifest_stamps_freshly_extracted_semantic_docs(monkeypatch, tmp_path):
    """#1897: fresh extraction returns nodes with ROOT-RELATIVE source_file,
    while the #933 manifest filter compared them against detect()'s ABSOLUTE
    paths — so `f in _sem_extracted` was always False and every freshly
    extracted doc was dropped from the manifest (only code/zero-node files
    survived). Both sides must be resolved against the scan root; a genuinely
    omitted doc (zero nodes) must still stay unstamped (#933 is intentional)."""
    import json

    corpus = _make_corpus(tmp_path)  # main.go + README.md
    (corpus / "OMITTED.md").write_text("# never extracted\n")
    out_dir = tmp_path / "out"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")

    def _fresh_relative(paths, **kwargs):
        on_chunk = kwargs.get("on_chunk_done")
        if on_chunk:
            on_chunk(0, 1, {"nodes": [], "edges": [], "hyperedges": []})
        # Root-relative source_file, exactly what a fresh extraction produces.
        # OMITTED.md gets no nodes/edges — the model skipped it.
        return {
            "nodes": [{"id": "readme", "source_file": "README.md",
                       "file_type": "document"}],
            "edges": [],
            "hyperedges": [],
            "input_tokens": 10,
            "output_tokens": 5,
        }

    monkeypatch.setattr("graphify.llm.extract_corpus_parallel", _fresh_relative)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys, "argv",
        ["graphify", "extract", str(corpus), "--backend", "claude",
         "--no-cluster", "--out", str(out_dir)],
    )

    try:
        mainmod.main()
    except SystemExit as exc:
        assert exc.code in (None, 0), f"unexpected exit code {exc.code}"

    manifest_path = out_dir / "graphify-out" / "manifest.json"
    assert manifest_path.exists()
    manifest = json.loads(manifest_path.read_text())

    assert "README.md" in manifest, (
        f"freshly-extracted doc missing from manifest (#1897): {sorted(manifest)}"
    )
    assert manifest["README.md"].get("semantic_hash"), (
        "freshly-extracted doc must carry a non-empty semantic_hash"
    )
    # Code files are always stamped.
    assert manifest.get("main.go", {}).get("semantic_hash")
    # The zero-node doc stays unstamped so detect_incremental re-queues it (#933).
    assert "OMITTED.md" not in manifest, (
        "zero-node doc must not be stamped in the manifest"
    )


def test_stamped_manifest_files_normalizes_both_sides(tmp_path):
    """Unit test for the #1897 helper: relative (fresh) and absolute (cache-hit)
    source_file values must both match detect()'s absolute file lists; docs with
    no valid output (or edge-only output, #2927) are filtered; code files pass through untouched."""
    from graphify.cli import _stamped_manifest_files

    fresh_doc = tmp_path / "fresh.md"; fresh_doc.write_text("# fresh")
    cached_doc = tmp_path / "cached.md"; cached_doc.write_text("# cached")
    edge_only_doc = tmp_path / "edge_only.md"; edge_only_doc.write_text("# edge only")
    omitted_doc = tmp_path / "omitted.md"; omitted_doc.write_text("# omitted")
    code = tmp_path / "app.py"; code.write_text("x = 1")

    files_by_type = {
        "code": [str(code)],
        "document": [str(fresh_doc), str(cached_doc), str(edge_only_doc), str(omitted_doc)],
    }
    sem_result = {
        # fresh extraction: root-relative source_file
        "nodes": [
            {"id": "n1", "source_file": "fresh.md"},
            # cache replay: absolute source_file
            {"id": "n2", "source_file": str(cached_doc)},
        ],
        # edge-only: must NOT count toward stamping (#2927)
        "edges": [{"source": "a", "target": "b", "source_file": str(edge_only_doc)}],
    }

    out = _stamped_manifest_files(files_by_type, sem_result, tmp_path)
    assert out["code"] == [str(code)]
    assert out["document"] == [str(fresh_doc), str(cached_doc)]
    assert str(edge_only_doc) not in out["document"]
    assert str(omitted_doc) not in out["document"]


def test_stamped_manifest_files_counts_hyperedge_only_docs(tmp_path):
    """#1920: a doc whose only chunk output is a hyperedge (3+ nodes sharing a
    concept) is valid output — the semantic cache persists it per source_file —
    so it must be stamped. Before the fix the stamping loop only inspected
    ``nodes``/``edges``, leaving such a doc unstamped and re-queued forever."""
    from graphify.cli import _stamped_manifest_files

    hyper_doc = tmp_path / "hyper.md"; hyper_doc.write_text("# hyper")
    omitted_doc = tmp_path / "omitted.md"; omitted_doc.write_text("# omitted")

    files_by_type = {"document": [str(hyper_doc), str(omitted_doc)]}
    sem_result = {
        "nodes": [],
        "edges": [],
        "hyperedges": [
            {"id": "h1", "label": "L", "nodes": ["a", "b", "c"],
             "relation": "participate_in", "source_file": "hyper.md"},
        ],
    }

    out = _stamped_manifest_files(files_by_type, sem_result, tmp_path)
    assert str(hyper_doc) in out["document"], (
        "a hyperedge-only doc must be stamped (#1920)"
    )
    # A doc with no output at all still stays unstamped (#933).
    assert str(omitted_doc) not in out["document"]


def test_manifest_stamps_hyperedge_only_docs(monkeypatch, tmp_path):
    """#1920 end-to-end: a fresh extraction whose only output for a doc is a
    hyperedge stamps that doc's semantic_hash, so it is not re-dispatched."""
    import json

    corpus = _make_corpus(tmp_path)  # main.go + README.md
    out_dir = tmp_path / "out"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")

    def _hyperedge_only(paths, **kwargs):
        on_chunk = kwargs.get("on_chunk_done")
        if on_chunk:
            on_chunk(0, 1, {"nodes": [], "edges": [], "hyperedges": []})
        return {
            "nodes": [],
            "edges": [],
            "hyperedges": [{"id": "h1", "label": "Shared", "nodes": ["a", "b", "c"],
                            "relation": "participate_in", "source_file": "README.md"}],
            "input_tokens": 10,
            "output_tokens": 5,
        }

    monkeypatch.setattr("graphify.llm.extract_corpus_parallel", _hyperedge_only)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys, "argv",
        ["graphify", "extract", str(corpus), "--backend", "claude",
         "--no-cluster", "--out", str(out_dir)],
    )
    try:
        mainmod.main()
    except SystemExit as exc:
        assert exc.code in (None, 0), f"unexpected exit code {exc.code}"

    manifest = json.loads((out_dir / "graphify-out" / "manifest.json").read_text())
    assert manifest.get("README.md", {}).get("semantic_hash"), (
        f"hyperedge-only doc must be stamped (#1920): {sorted(manifest)}"
    )


# --- #1894: --force and deep-mode dispatch over a warm cache -----------------

def _recording_extractor(calls):
    """extract_corpus_parallel stand-in that records each dispatch."""
    def _extract(paths, **kwargs):
        calls.append({"paths": [str(p) for p in paths], "kwargs": kwargs})
        on_chunk = kwargs.get("on_chunk_done")
        if on_chunk:
            on_chunk(0, 1, {"nodes": [], "edges": [], "hyperedges": []})
        return {
            "nodes": [{"id": "readme", "source_file": "README.md",
                       "file_type": "document"}],
            "edges": [],
            "hyperedges": [],
            "input_tokens": 10,
            "output_tokens": 5,
        }
    return _extract


def _run_extract(monkeypatch, argv):
    monkeypatch.setattr(mainmod.sys, "argv", argv)
    try:
        mainmod.main()
    except SystemExit as exc:
        assert exc.code in (None, 0), f"unexpected exit code {exc.code}"


def test_extract_mode_deep_dispatches_over_warm_cache(monkeypatch, tmp_path):
    """#1894 repro: over a warm manifest + warm standard semantic cache,
    `extract --mode deep` was a silent no-op — the incremental gate dispatched
    zero files before the cache was ever consulted, and the cache key ignored
    mode anyway. Deep must re-dispatch on the first deep run (deep namespace
    cold) and be served from cache/semantic-deep/ on the second."""
    corpus = _make_corpus(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")
    monkeypatch.delenv("GRAPHIFY_FORCE", raising=False)
    calls: list[dict] = []
    monkeypatch.setattr("graphify.llm.extract_corpus_parallel",
                        _recording_extractor(calls))
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)

    # No --out: the default layout (graphify-out/ beside the sources) keeps the
    # CLI-level cache write's root anchored at the corpus, so the stub's
    # root-relative source_file resolves (real runs also checkpoint per chunk
    # inside llm.extract_corpus_parallel, which this stub replaces).
    base = ["graphify", "extract", str(corpus), "--backend", "claude",
            "--no-cluster"]

    # Run 1: cold standard extraction — warms manifest + plain semantic cache.
    _run_extract(monkeypatch, base)
    assert len(calls) == 1

    # Sanity: a warm standard re-run dispatches nothing (expected behavior).
    _run_extract(monkeypatch, base)
    assert len(calls) == 1

    # The repro: warm tree + --mode deep MUST dispatch.
    _run_extract(monkeypatch, base + ["--mode", "deep"])
    assert len(calls) == 2, (
        "--mode deep over a warm cache must re-dispatch (#1894)"
    )
    assert calls[1]["paths"] == [str(corpus / "README.md")]
    assert calls[1]["kwargs"].get("deep_mode") is True

    # Second deep run: served from the (now warm) deep namespace, no dispatch.
    _run_extract(monkeypatch, base + ["--mode", "deep"])
    assert len(calls) == 2, (
        "second deep run must be served from cache/semantic-deep/"
    )
    # The deep entry landed in its own namespace, not cache/semantic/. Entries are
    # nested under a p{prompt-fingerprint}/ subdir (#1939), hence the recursive glob.
    assert any((corpus / "graphify-out" / "cache" / "semantic-deep").glob("**/*.json"))


def test_extract_force_flag_redispatches_and_stamps_manifest(monkeypatch, tmp_path):
    """extract accepts --force: a warm tree re-dispatches every semantic file
    (cache read skipped, incremental gate off) and the manifest is still
    stamped afterward (#1897-compatible full coverage)."""
    import json

    corpus = _make_corpus(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")
    monkeypatch.delenv("GRAPHIFY_FORCE", raising=False)
    calls: list[dict] = []
    monkeypatch.setattr("graphify.llm.extract_corpus_parallel",
                        _recording_extractor(calls))
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)

    base = ["graphify", "extract", str(corpus), "--backend", "claude",
            "--no-cluster"]

    _run_extract(monkeypatch, base)
    assert len(calls) == 1
    _run_extract(monkeypatch, base)  # warm: no dispatch
    assert len(calls) == 1

    _run_extract(monkeypatch, base + ["--force"])
    assert len(calls) == 2, (
        "--force over a warm tree must re-dispatch every semantic file"
    )
    assert calls[1]["paths"] == [str(corpus / "README.md")]

    # The forced run still wrote the semantic cache and stamped the manifest.
    # Entries nest under a p{prompt-fingerprint}/ subdir (#1939).
    assert any((corpus / "graphify-out" / "cache" / "semantic").glob("**/*.json"))
    manifest = json.loads(
        (corpus / "graphify-out" / "manifest.json").read_text()
    )
    assert manifest.get("README.md", {}).get("semantic_hash"), (
        "forced re-dispatch must still stamp the manifest"
    )
    assert manifest.get("main.go", {}).get("semantic_hash")


def test_extract_graphify_force_env_redispatches(monkeypatch, tmp_path):
    """GRAPHIFY_FORCE=1 behaves like --force (env parity with `update`)."""
    corpus = _make_corpus(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")
    monkeypatch.delenv("GRAPHIFY_FORCE", raising=False)
    calls: list[dict] = []
    monkeypatch.setattr("graphify.llm.extract_corpus_parallel",
                        _recording_extractor(calls))
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)

    base = ["graphify", "extract", str(corpus), "--backend", "claude",
            "--no-cluster"]

    _run_extract(monkeypatch, base)
    assert len(calls) == 1
    _run_extract(monkeypatch, base)  # warm: no dispatch
    assert len(calls) == 1

    monkeypatch.setenv("GRAPHIFY_FORCE", "1")
    _run_extract(monkeypatch, base)
    assert len(calls) == 2, "GRAPHIFY_FORCE=1 must force a re-dispatch"


def test_cache_check_mode_deep_reads_deep_namespace(monkeypatch, tmp_path, capsys):
    """cache-check --mode deep consults cache/semantic-deep/; without the flag
    it keeps reading cache/semantic/ (deep entries are invisible to it)."""
    from graphify.cache import save_semantic_cache

    doc = tmp_path / "doc.md"
    doc.write_text("# Doc\n")
    save_semantic_cache([{"id": "d", "source_file": "doc.md"}], [],
                        root=tmp_path, mode="deep")
    files_from = tmp_path / "files.txt"
    files_from.write_text(str(doc) + "\n")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)

    _run_extract(monkeypatch, ["graphify", "cache-check", str(files_from),
                               "--root", str(tmp_path)])
    assert "Cache: 0 hit, 1 miss" in capsys.readouterr().out

    _run_extract(monkeypatch, ["graphify", "cache-check", str(files_from),
                               "--root", str(tmp_path), "--mode", "deep"])
    assert "Cache: 1 hit, 0 miss" in capsys.readouterr().out


def _code_only_corpus(tmp_path):
    """A corpus with only code — no docs/papers/images."""
    (tmp_path / "auth.py").write_text(
        "def login(user):\n    return validate(user)\n\n"
        "def validate(user):\n    return True\n"
    )
    return tmp_path


def _clear_backend_keys(monkeypatch):
    """Clear every env var that detect_backend() or _get_backend_api_key() reads."""
    for key in (
        "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY", "MOONSHOT_API_KEY",
        # bedrock: presence of any of these is treated as a valid credential
        "AWS_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_ACCESS_KEY_ID",
        # ollama: a set OLLAMA_BASE_URL triggers backend detection
        "OLLAMA_BASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)


def test_extract_codeonly_succeeds_without_api_key(monkeypatch, tmp_path):
    """A code-only corpus must run with no LLM API key.

    Regression: graphify extract validated a backend upfront and exited 1 with
    'no LLM API key found' even for a code-only corpus that never calls a model.
    The keyless AST path now runs to a written graph.json (#1122).
    """
    corpus = _code_only_corpus(tmp_path)
    out_dir = tmp_path / "out"
    _clear_backend_keys(monkeypatch)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys, "argv",
        ["graphify", "extract", str(corpus), "--out", str(out_dir)],
    )

    try:
        mainmod.main()
    except SystemExit as exc:
        assert exc.code in (None, 0), f"unexpected exit code {exc.code}"

    graph = out_dir / "graphify-out" / "graph.json"
    assert graph.exists(), "code-only extract must write graph.json without a key"
    import json
    assert len(json.loads(graph.read_text()).get("nodes", [])) > 0


def test_missing_manifest_code_only_preserves_semantic_layer(monkeypatch, tmp_path):
    """#1925: `graphify extract --code-only` with a MISSING manifest.json must
    not degrade to a full scan that discards the committed semantic layer. An
    existing graph.json is a sufficient incremental baseline, so doc/paper/image
    nodes (excluded by --code-only, not deleted) are preserved; a genuinely
    deleted source is still evicted (#1909 semantics retained)."""
    import json

    corpus = tmp_path / "proj"; corpus.mkdir()
    (corpus / "keep.py").write_text("def keep():\n    return 1\n")
    (corpus / "README.md").write_text("# Notes\nCurated docs.\n")
    out_dir = tmp_path / "out"
    graphify_out = out_dir / "graphify-out"
    _clear_backend_keys(monkeypatch)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)

    def _sem_doc_count(g):
        return sum(1 for n in g["nodes"] if n.get("source_file") == "README.md")

    # 1) seed a code-only graph
    _run_extract(monkeypatch, ["graphify", "extract", str(corpus),
                               "--code-only", "--out", str(out_dir)])
    graph_path = graphify_out / "graph.json"
    graph = json.loads(graph_path.read_text())

    # 2) inject a committed semantic layer for README.md (nodes + edge + hyperedge)
    graph["nodes"].append({"id": "doc_readme_a", "label": "Concept A",
                           "source_file": "README.md", "file_type": "document"})
    graph["nodes"].append({"id": "doc_readme_b", "label": "Concept B",
                           "source_file": "README.md", "file_type": "document"})
    graph.setdefault("edges", []).append(
        {"source": "doc_readme_a", "target": "doc_readme_b",
         "relation": "relates_to", "source_file": "README.md"})
    graph.setdefault("hyperedges", []).append(
        {"id": "h1", "label": "Shared", "nodes": ["doc_readme_a", "doc_readme_b"],
         "relation": "participate_in", "source_file": "README.md"})
    graph_path.write_text(json.dumps(graph))
    (graphify_out / ".graphify_semantic_marker").write_text(
        json.dumps({"output_tokens": 1}))

    # 3) manifest goes missing (fresh clone / deliberately untracked)
    (graphify_out / "manifest.json").unlink()

    # 4) re-run the SAME code-only extract
    _run_extract(monkeypatch, ["graphify", "extract", str(corpus),
                               "--code-only", "--out", str(out_dir)])
    after = json.loads(graph_path.read_text())
    assert _sem_doc_count(after) >= 2, (
        "committed semantic doc nodes must survive a missing-manifest "
        f"--code-only rebuild (#1925); got {_sem_doc_count(after)}"
    )
    assert any(h.get("id") == "h1" for h in after.get("hyperedges", [])), (
        "committed hyperedge must survive the rebuild"
    )
    assert any("keep" in n["id"] for n in after["nodes"]), "code nodes intact"

    # 5) a genuine deletion still evicts the doc's semantic nodes
    (corpus / "README.md").unlink()
    (graphify_out / "manifest.json").unlink(missing_ok=True)
    _run_extract(monkeypatch, ["graphify", "extract", str(corpus),
                               "--code-only", "--out", str(out_dir)])
    gone = json.loads(graph_path.read_text())
    assert _sem_doc_count(gone) == 0, (
        "a genuinely deleted doc must still be evicted (#1909 semantics preserved)"
    )


def test_extract_out_keeps_project_root_clean(monkeypatch, tmp_path):
    """`extract --out DIR` routes every artifact to DIR/graphify-out/ and the
    scanned project must not grow a graphify-out/ (or anything else) beside
    its sources.

    Guards the centralized-output workflow: run from the project root with
    --out pointing outside the repo, and the repo stays byte-identical.
    """
    project = tmp_path / "project"
    project.mkdir()
    corpus = _code_only_corpus(project)
    external = tmp_path / "external-graphs"

    _clear_backend_keys(monkeypatch)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.chdir(corpus)  # run from the project root, like a real user
    monkeypatch.setattr(
        mainmod.sys, "argv",
        ["graphify", "extract", ".", "--out", str(external)],
    )

    try:
        mainmod.main()
    except SystemExit as exc:
        assert exc.code in (None, 0), f"unexpected exit code {exc.code}"

    out = external / "graphify-out"
    assert (out / "graph.json").exists(), "graph.json must land under --out"
    assert (out / "manifest.json").exists(), "manifest.json must land under --out"
    assert not (corpus / "graphify-out").exists(), (
        "scanned project must not grow a graphify-out/ when --out is set"
    )
    assert sorted(p.name for p in corpus.iterdir()) == ["auth.py"], (
        "no stray files may appear in the project root"
    )


def test_extract_without_key_still_errors_when_docs_present(
    monkeypatch, tmp_path, capsys
):
    """Key requirement still fires when semantic work is needed.

    A corpus with a Markdown doc needs LLM semantic extraction, so a keyless
    extract must exit 1 with clear guidance (#1122).
    """
    corpus = _make_corpus(tmp_path)  # includes a Markdown doc
    out_dir = tmp_path / "out"
    _clear_backend_keys(monkeypatch)
    # Patch detect_backend too so ambient AWS/ollama env can't slip through.
    monkeypatch.setattr("graphify.llm.detect_backend", lambda: None)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys, "argv",
        ["graphify", "extract", str(corpus), "--out", str(out_dir)],
    )

    with pytest.raises(SystemExit) as exc_info:
        mainmod.main()
    assert exc_info.value.code == 1
    err = capsys.readouterr().err
    assert "no LLM API key found" in err
    assert "code-only corpus needs no key" in err
    assert not (out_dir / "graphify-out" / "graph.json").exists()


def test_extract_timing_flag_emits_stage_timings(monkeypatch, tmp_path, capsys):
    """--timing prints per-stage `[graphify timing]` lines to stderr (#1490); omitting
    it prints none, so default output is unchanged. Code-only corpus => no API key."""
    code = tmp_path / "code"
    code.mkdir()
    (code / "a.py").write_text("def a():\n    return b()\ndef b():\n    return 1\n")

    # with --timing
    monkeypatch.setattr(
        mainmod.sys, "argv",
        ["graphify", "extract", str(code), "--no-cluster", "--out", str(tmp_path / "o1"), "--timing"],
    )
    with pytest.raises(SystemExit) as exc:
        mainmod.main()
    assert exc.value.code == 0
    err = capsys.readouterr().err
    assert "[graphify timing] detect:" in err
    assert "[graphify timing] total:" in err

    # without --timing => no timing lines
    monkeypatch.setattr(
        mainmod.sys, "argv",
        ["graphify", "extract", str(code), "--no-cluster", "--out", str(tmp_path / "o2")],
    )
    with pytest.raises(SystemExit) as exc2:
        mainmod.main()
    assert exc2.value.code == 0
    assert "graphify timing" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "postgres_args",
    [["--postgres", "test-dsn"], ["--postgres=test-dsn"]],
)
@pytest.mark.parametrize("cluster_args", [[], ["--no-cluster"]])
def test_pathless_postgres_extract_initializes_empty_detection(
    monkeypatch, tmp_path, postgres_args, cluster_args
):
    calls = []

    def _introspect(dsn):
        calls.append(dsn)
        return {
            "nodes": [
                {
                    "id": "postgresql_users",
                    "label": "users",
                    "type": "table",
                    "file_type": "code",
                    "source_file": "postgresql:/localhost/test",
                }
            ],
            "edges": [],
        }

    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "app.py").write_text("def app():\n    return 1\n")
    launcher = tmp_path / "launcher"
    launcher.mkdir()
    monkeypatch.chdir(launcher)
    out_root = tmp_path / "output"
    graph_path = out_root / "graphify-out" / "graph.json"
    manifest = out_root / "graphify-out" / "manifest.json"
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr("graphify.pg_introspect.introspect_postgres", _introspect)

    def _run(argv):
        monkeypatch.setattr(mainmod.sys, "argv", argv)
        try:
            mainmod.main()
        except SystemExit as exc:
            assert exc.code in (None, 0)

    _run(
        [
            "graphify",
            "extract",
            str(corpus),
            "--code-only",
            "--no-cluster",
            "--out",
            str(out_root),
        ]
    )
    assert manifest.exists()
    assert "app.py" in _node_sources(graph_path)
    manifest_content = manifest.read_text()
    (out_root / "graphify-out" / ".graphify_semantic_marker").write_text(
        '{"output_tokens": 1}'
    )

    cache_entry = (
        out_root
        / "graphify-out"
        / "cache"
        / "semantic"
        / "deadbeef.json"
    )
    cache_entry.parent.mkdir(parents=True)
    cache_entry.write_text('{"nodes": [], "edges": []}')
    _run(
        [
            "graphify",
            "extract",
            *postgres_args,
            *cluster_args,
            "--out",
            str(out_root),
        ]
    )
    assert calls == ["test-dsn"]
    assert cache_entry.exists()
    assert not manifest.exists()
    assert "postgresql:/localhost/test" in _node_sources(graph_path)
    backups = [
        path
        for path in (out_root / "graphify-out").iterdir()
        if path.is_dir() and (path / "manifest.json").exists()
    ]
    assert backups
    assert backups[0].joinpath("manifest.json").read_text() == manifest_content

    _run(
        [
            "graphify",
            "extract",
            str(corpus),
            "--code-only",
            "--no-cluster",
            "--out",
            str(out_root),
        ]
    )
    final_sources = _node_sources(graph_path)
    assert "app.py" in final_sources
    assert "postgresql:/localhost/test" not in final_sources
    assert manifest.exists()


# ---------------------------------------------------------------------------
# #1909: a newly-excluded file's nodes must be pruned from graph.json on the
# next incremental extract even when the manifest never listed the file (the
# pre-#1897 state every 0.9.16 graph is in), so the manifest-diff prune set
# (`manifest - corpus`) can never see it.
# ---------------------------------------------------------------------------

def _two_file_corpus(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "x.py").write_text(
        "def secret_helper():\n    return 42\n\n"
        "def secret_caller():\n    return secret_helper()\n"
    )
    (project / "keep.py").write_text(
        "def kept():\n    return still_here()\n\n"
        "def still_here():\n    return 1\n"
    )
    return project


def _node_sources(graph_path):
    import json
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    return {n.get("source_file", "") for n in data.get("nodes", [])}


def _run_extract(monkeypatch, argv):
    monkeypatch.setattr(mainmod.sys, "argv", argv)
    try:
        mainmod.main()
    except SystemExit as exc:
        assert exc.code in (None, 0), f"unexpected exit code {exc.code}"


def test_incremental_extract_prunes_newly_excluded_file_not_in_manifest(
    monkeypatch, tmp_path
):
    """Seed a graph with nodes for x.py, drop x.py from the manifest (pre-#1897
    manifests never listed excluded/omitted files), exclude x.py via
    .graphifyignore, re-run extract: x.py's nodes must be gone even though it
    was never on the deleted list."""
    import json
    project = _two_file_corpus(tmp_path)
    out_dir = tmp_path / "out"
    _clear_backend_keys(monkeypatch)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)

    _run_extract(
        monkeypatch,
        ["graphify", "extract", str(project), "--out", str(out_dir)],
    )
    graph_path = out_dir / "graphify-out" / "graph.json"
    manifest_path = out_dir / "graphify-out" / "manifest.json"
    assert any("x.py" in s for s in _node_sources(graph_path)), (
        "seed extract must produce nodes for x.py"
    )

    # Simulate the pre-#1897 manifest state: x.py was never manifest-listed,
    # so `manifest - corpus` can never flag it.
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest = {k: v for k, v in manifest.items() if "x.py" not in k}
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    (project / ".graphifyignore").write_text("x.py\n")
    _run_extract(
        monkeypatch,
        ["graphify", "extract", str(project), "--out", str(out_dir)],
    )

    sources = _node_sources(graph_path)
    assert not any("x.py" in s for s in sources), (
        f"newly-excluded x.py must be pruned from graph.json, still see {sources}"
    )
    assert any("keep.py" in s for s in sources), (
        "unchanged keep.py nodes must survive the incremental merge"
    )
    # x.py exists on disk, is excluded, and must not creep into the manifest.
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert not any("x.py" in k for k in manifest), (
        f"excluded x.py must not be (re)listed in the manifest: {set(manifest)}"
    )


def test_incremental_extract_prunes_excluded_file_listed_in_manifest(
    monkeypatch, tmp_path
):
    """Post-#1897 state: the excluded file IS manifest-listed. It must be
    pruned from graph.json AND dropped from the manifest (#1908), and stay
    settled on a further run."""
    import json
    project = _two_file_corpus(tmp_path)
    out_dir = tmp_path / "out"
    _clear_backend_keys(monkeypatch)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)

    _run_extract(
        monkeypatch,
        ["graphify", "extract", str(project), "--out", str(out_dir)],
    )
    graph_path = out_dir / "graphify-out" / "graph.json"
    manifest_path = out_dir / "graphify-out" / "manifest.json"
    assert any("x.py" in k for k in json.loads(manifest_path.read_text()))

    (project / ".graphifyignore").write_text("x.py\n")
    _run_extract(
        monkeypatch,
        ["graphify", "extract", str(project), "--out", str(out_dir)],
    )

    sources = _node_sources(graph_path)
    assert not any("x.py" in s for s in sources)
    assert any("keep.py" in s for s in sources)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert not any("x.py" in k for k in manifest), (
        "excluded-but-alive manifest row must be pruned (#1908)"
    )

    # Steady state: a third run neither resurrects x.py nor loses keep.py.
    _run_extract(
        monkeypatch,
        ["graphify", "extract", str(project), "--out", str(out_dir)],
    )
    sources = _node_sources(graph_path)
    assert not any("x.py" in s for s in sources)
    assert any("keep.py" in s for s in sources)


def test_no_cluster_incremental_prunes_newly_excluded_file(
    monkeypatch, tmp_path, capsys
):
    """--no-cluster's exclusion-only early exit must still scrub the excluded
    file's nodes from the raw graph.json (that path never runs build_merge),
    and must not report the alive file as deleted."""
    import json
    project = _two_file_corpus(tmp_path)
    out_dir = tmp_path / "out"
    _clear_backend_keys(monkeypatch)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)

    monkeypatch.setattr(
        mainmod.sys, "argv",
        ["graphify", "extract", str(project), "--no-cluster", "--out", str(out_dir)],
    )
    with pytest.raises(SystemExit) as exc:
        mainmod.main()
    assert exc.value.code == 0
    graph_path = out_dir / "graphify-out" / "graph.json"
    manifest_path = graph_path.with_name("manifest.json")
    keep_stamp = _manifest_row(manifest_path, "keep.py")
    assert keep_stamp and keep_stamp["ast_hash"]
    assert _manifest_row(manifest_path, "x.py")
    assert any("x.py" in s for s in _node_sources(graph_path))
    capsys.readouterr()

    (project / ".graphifyignore").write_text("x.py\n")
    with pytest.raises(SystemExit) as exc:
        mainmod.main()
    assert exc.value.code == 0
    out_text = capsys.readouterr().out
    assert "1 deleted" not in out_text, (
        "excluded-but-alive file must not be reported as deleted"
    )

    sources = _node_sources(graph_path)
    assert not any("x.py" in s for s in sources), (
        f"--no-cluster early exit must prune excluded sources, still see {sources}"
    )
    assert any("keep.py" in s for s in sources)
    assert _manifest_row(manifest_path, "x.py") is None
    assert _manifest_row(manifest_path, "keep.py") == keep_stamp


@pytest.mark.parametrize("same_tick", [False, True], ids=["mtime-changes", "same-tick"])
def test_no_cluster_incremental_detects_an_edit_after_noop_scan(
    monkeypatch, tmp_path, capsys, same_tick
):
    import json
    import time

    from graphify import detect

    source = tmp_path / "app.py"
    source.write_text("def baseline():\n    return 0\n", encoding="utf-8")
    old_mtime = 1_600_000_000
    os.utime(source, (old_mtime, old_mtime))
    if same_tick:
        # Keep the manifest and stat-index observations inside the same tick.
        monkeypatch.setattr(time, "time", lambda: float(old_mtime))
        monkeypatch.setattr(time, "time_ns", lambda: old_mtime * 1_000_000_000)
        monkeypatch.setenv("GRAPHIFY_MTIME_GRANULARITY_MS", "2000")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    argv = ["graphify", "extract", str(tmp_path), "--code-only", "--no-cluster"]
    _run_extract(monkeypatch, argv)
    capsys.readouterr()

    graph_path = tmp_path / "graphify-out" / "graph.json"
    manifest_path = graph_path.with_name("manifest.json")

    def graph_labels():
        return {node["label"] for node in json.loads(graph_path.read_bytes())["nodes"]}

    assert "baseline()" in graph_labels()
    stamp = _manifest_row(manifest_path, "app.py")
    real_save = detect.save_manifest
    edit_injected = False

    def edit_before_save(*args, **kwargs):
        nonlocal edit_injected
        edit_injected = True
        source.write_text("def modified():\n    return 1\n", encoding="utf-8")
        mtime = old_mtime if same_tick else old_mtime + 10
        os.utime(source, (mtime, mtime))
        return real_save(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(detect, "save_manifest", edit_before_save)
        _run_extract(monkeypatch, argv)
    assert edit_injected
    assert "no incremental changes detected" in capsys.readouterr().out
    assert "baseline()" in graph_labels()
    stamp_during_noop = _manifest_row(manifest_path, "app.py")

    _run_extract(monkeypatch, argv)
    assert "modified()" in graph_labels()
    assert "baseline()" not in graph_labels()
    assert stamp_during_noop == stamp


@pytest.mark.parametrize("touch", [False, True], ids=["settled", "identical-touch"])
def test_no_cluster_noop_hashes_only_when_required_by_scan(
    monkeypatch, tmp_path, capsys, touch
):
    from graphify import detect

    project = _two_file_corpus(tmp_path)
    old_mtime = 1_600_000_000
    for source in project.glob("*.py"):
        os.utime(source, (old_mtime, old_mtime))
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    argv = ["graphify", "extract", str(project), "--code-only", "--no-cluster"]
    _run_extract(monkeypatch, argv)
    capsys.readouterr()
    manifest_path = project / "graphify-out" / "manifest.json"
    stamp = manifest_path.read_bytes()
    source = project / "keep.py"
    touched_mtime = old_mtime + 10
    if touch:
        os.utime(source, (touched_mtime, touched_mtime))

    hashed_paths = []
    real_md5 = detect._md5_file

    def record_hash(path):
        hashed_paths.append(path)
        return real_md5(path)

    monkeypatch.setattr(detect, "_md5_file", record_hash)
    _run_extract(monkeypatch, argv)

    assert "no incremental changes detected" in capsys.readouterr().out
    assert hashed_paths == ([source.resolve()] if touch else [])
    assert manifest_path.read_bytes() == stamp

    if touch:
        # A later edit can still share the touched mtime. The original stamp
        # keeps the next scan comparing content until extraction incorporates it.
        source.write_text("def modified():\n    return 1\n", encoding="utf-8")
        os.utime(source, (touched_mtime, touched_mtime))
        _run_extract(monkeypatch, argv)
        assert "1 code, 0 docs" in capsys.readouterr().out
        assert manifest_path.read_bytes() != stamp


def test_no_cluster_noop_prunes_previous_checkout_manifest_rows(monkeypatch, tmp_path, capsys):
    import json
    import shutil

    project = _two_file_corpus(tmp_path)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    argv = ["graphify", "extract", str(project), "--code-only", "--no-cluster"]
    _run_extract(monkeypatch, argv)
    capsys.readouterr()

    manifest_path = project / "graphify-out" / "manifest.json"
    rows = json.loads(manifest_path.read_bytes())
    previous_checkout = tmp_path / "previous-checkout"
    previous_checkout.mkdir()
    stale = {
        str(shutil.copy2(project / relative, previous_checkout)): stamp
        for relative, stamp in rows.items()
    }
    absolute_rows = {str(project / relative): stamp for relative, stamp in rows.items()}
    manifest_path.write_text(json.dumps({**absolute_rows, **stale}), encoding="utf-8")

    _run_extract(monkeypatch, argv)

    assert "no incremental changes detected" in capsys.readouterr().out
    assert json.loads(manifest_path.read_bytes()) == rows


# ---------------------------------------------------------------------------
# #2543: a code file whose AST extraction FAILED (error result — e.g. missing
# optional extra — or extractor-present zero nodes) must not be stamped in the
# incremental manifest, or detect_incremental reports it unchanged forever and
# only `rm -rf graphify-out` recovers. The extractor is swapped through
# extract._DISPATCH so the tests run without tree-sitter-sql installed.
# ---------------------------------------------------------------------------

def _sql_failure_corpus(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "keep.py").write_text(
        "def kept():\n    return still_here()\n\n"
        "def still_here():\n    return 1\n"
    )
    (project / "schema.sql").write_text("CREATE TABLE users (id INT);\n")
    return project


def _failing_sql(path):
    # Mirrors extractors/sql.py's missing-extra result (#1745).
    return {"nodes": [], "edges": [],
            "error": "tree_sitter_sql not installed. Run: pip install tree-sitter-sql"}


def _ok_sql(path):
    return {
        "nodes": [{"id": "sql_schema_users", "label": path.name, "file_type": "code",
                   "source_file": str(path), "source_location": None}],
        "edges": [],
    }


def _manifest_row(manifest_path, name):
    import json
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for key, entry in manifest.items():
        if name in key:
            return entry
    return None


def test_failed_extra_is_retried_and_recovers(monkeypatch, tmp_path, capsys):
    """Run 1 fails on schema.sql (missing extra) -> no live manifest hash;
    run 2 with the extra 'installed' re-queues it and the graph gains its
    nodes; run 3 settles at 0 re-extracted (no requeue loop)."""
    import graphify.extract as extractmod

    project = _sql_failure_corpus(tmp_path)
    out_dir = tmp_path / "out"
    _clear_backend_keys(monkeypatch)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    graph_path = out_dir / "graphify-out" / "graph.json"
    manifest_path = out_dir / "graphify-out" / "manifest.json"
    argv = ["graphify", "extract", str(project), "--out", str(out_dir)]

    # Run 1: extraction of schema.sql fails.
    failing = pytest.MonkeyPatch()
    failing.setitem(extractmod._DISPATCH, ".sql", _failing_sql)
    try:
        _run_extract(monkeypatch, argv)
    finally:
        failing.undo()
    capsys.readouterr()
    assert not any("schema.sql" in s for s in _node_sources(graph_path))
    row = _manifest_row(manifest_path, "schema.sql")
    assert row is None or (not row.get("ast_hash") and not row.get("semantic_hash")), (
        f"failed schema.sql must carry no live hash in the manifest, got {row}"
    )
    assert _manifest_row(manifest_path, "keep.py")["ast_hash"] != ""

    # Run 2: the extra is now 'installed' — the file must be re-queued.
    monkeypatch.setitem(extractmod._DISPATCH, ".sql", _ok_sql)
    _run_extract(monkeypatch, argv)
    out_text = capsys.readouterr().out
    assert "1 code" in out_text, f"schema.sql must be in the changed set: {out_text}"
    assert any("schema.sql" in s for s in _node_sources(graph_path)), (
        "recovered schema.sql must contribute nodes to graph.json"
    )
    assert _manifest_row(manifest_path, "schema.sql")["ast_hash"] != "", (
        "recovered schema.sql must be stamped up-to-date"
    )

    # Run 3: steady state — nothing re-extracted, no heal/requeue loop.
    _run_extract(monkeypatch, argv)
    out_text = capsys.readouterr().out
    assert "0 re-extracted" in out_text, f"run 3 must be a no-op: {out_text}"
    assert "re-queuing" not in out_text
    assert any("schema.sql" in s for s in _node_sources(graph_path))


def test_permanent_failure_does_not_wedge(monkeypatch, tmp_path, capsys):
    """A file that keeps failing is retried on every run (exactly 1 file), the
    runs complete, and the rest of the graph stays stable — no wedge, no loop."""
    import graphify.extract as extractmod

    project = _sql_failure_corpus(tmp_path)
    out_dir = tmp_path / "out"
    _clear_backend_keys(monkeypatch)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setitem(extractmod._DISPATCH, ".sql", _failing_sql)
    graph_path = out_dir / "graphify-out" / "graph.json"
    manifest_path = out_dir / "graphify-out" / "manifest.json"
    argv = ["graphify", "extract", str(project), "--out", str(out_dir)]

    _run_extract(monkeypatch, argv)  # seed (full scan)
    capsys.readouterr()

    for run in (2, 3):
        _run_extract(monkeypatch, argv)
        out_text = capsys.readouterr().out
        assert "1 code" in out_text, (
            f"run {run}: the failed file must be retried, not frozen: {out_text}"
        )
        assert "1 re-extracted" in out_text, f"run {run}: {out_text}"
        sources = _node_sources(graph_path)
        assert any("keep.py" in s for s in sources), f"run {run}: graph must stay stable"
        assert not any("schema.sql" in s for s in sources)
        row = _manifest_row(manifest_path, "schema.sql")
        assert row is None or (not row.get("ast_hash") and not row.get("semantic_hash")), (
            f"run {run}: still-failing schema.sql must never gain a live hash, got {row}"
        )


def test_success_and_unchanged_unaffected(monkeypatch, tmp_path, capsys):
    """Healthy corpus: second run re-extracts nothing and hashes stay live."""
    project = _two_file_corpus(tmp_path)
    out_dir = tmp_path / "out"
    _clear_backend_keys(monkeypatch)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    manifest_path = out_dir / "graphify-out" / "manifest.json"
    argv = ["graphify", "extract", str(project), "--out", str(out_dir)]

    _run_extract(monkeypatch, argv)
    capsys.readouterr()
    _run_extract(monkeypatch, argv)
    out_text = capsys.readouterr().out
    assert "0 re-extracted" in out_text, f"warm healthy run must be a no-op: {out_text}"
    for name in ("x.py", "keep.py"):
        assert _manifest_row(manifest_path, name)["ast_hash"] != "", (
            f"{name} must keep its live stamp on a no-op run"
        )


def test_warm_code_only_no_cluster_reads_graph_once(monkeypatch, tmp_path, capsys):
    import json
    from pathlib import Path

    project = _two_file_corpus(tmp_path)
    out_dir = tmp_path / "out"
    _clear_backend_keys(monkeypatch)
    monkeypatch.delenv("GRAPHIFY_FORCE", raising=False)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    argv = [
        "graphify", "extract", str(project), "--code-only", "--no-cluster",
        "--out", str(out_dir),
    ]
    _run_extract(monkeypatch, argv)
    capsys.readouterr()

    graph_path = (out_dir / "graphify-out" / "graph.json").resolve()
    saved_graph = graph_path.read_bytes()
    saved_mtime = graph_path.stat().st_mtime_ns
    assert json.loads(saved_graph)["nodes"]

    reads = parses = 0
    open_path = Path.open
    loads = json.loads

    def count_graph_reads(path, mode="r", *args, **kwargs):
        nonlocal reads
        if path == graph_path and "r" in mode:
            reads += 1
        return open_path(path, mode, *args, **kwargs)

    def count_graph_parses(data, *args, **kwargs):
        nonlocal parses
        if data == saved_graph_text or data == saved_graph:
            parses += 1
        return loads(data, *args, **kwargs)

    saved_graph_text = saved_graph.decode("utf-8")
    with monkeypatch.context() as warm_run:
        warm_run.setattr(Path, "open", count_graph_reads)
        warm_run.setattr(json, "loads", count_graph_parses)
        _run_extract(monkeypatch, argv)

    assert "no incremental changes detected" in capsys.readouterr().out
    assert graph_path.read_bytes() == saved_graph
    assert graph_path.stat().st_mtime_ns == saved_mtime
    assert (reads, parses) == (1, 1)


def test_poisoned_manifest_is_healed(monkeypatch, tmp_path, capsys):
    """A manifest poisoned BEFORE the #2543 fix (live hash stamped, file absent
    from graph.json) must be re-queued and healed by the next run."""
    import json
    import graphify.extract as extractmod
    from graphify.detect import save_manifest

    project = _sql_failure_corpus(tmp_path)
    out_dir = tmp_path / "out"
    _clear_backend_keys(monkeypatch)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setitem(extractmod._DISPATCH, ".sql", _ok_sql)
    graph_path = out_dir / "graphify-out" / "graph.json"
    manifest_path = out_dir / "graphify-out" / "manifest.json"
    argv = ["graphify", "extract", str(project), "--out", str(out_dir)]

    _run_extract(monkeypatch, argv)  # healthy seed: schema.sql stamped + in graph
    capsys.readouterr()
    assert any("schema.sql" in s for s in _node_sources(graph_path))

    # Poison: pre-fix state — manifest keeps the live hash while the graph has
    # no nodes for the file (the old stamping path never saw the failure).
    graph = json.loads(graph_path.read_text(encoding="utf-8"))
    graph["nodes"] = [n for n in graph["nodes"] if "schema.sql" not in n.get("source_file", "")]
    for key in ("links", "edges"):
        if key in graph:
            graph[key] = [e for e in graph[key] if "schema.sql" not in e.get("source_file", "")]
    graph_path.write_text(json.dumps(graph), encoding="utf-8")
    save_manifest(
        {"code": [str(project / "schema.sql")]},
        manifest_path=str(manifest_path), kind="both", root=project,
    )
    assert _manifest_row(manifest_path, "schema.sql")["ast_hash"] != ""

    _run_extract(monkeypatch, argv)
    out_text = capsys.readouterr().out
    assert "re-queuing 1" in out_text, (
        f"poisoned stamped file must be healed via re-queue (#2543): {out_text}"
    )
    assert any("schema.sql" in s for s in _node_sources(graph_path)), (
        "healed schema.sql must be back in graph.json"
    )


def test_declined_by_design_file_is_not_requeued_every_run(monkeypatch, tmp_path, capsys):
    """#2879: a file the extractor declines by design (data JSON, etc.) is
    stamped yet has zero nodes — the same shape the #2543 heal re-queues. Its
    manifest row carries ``ast_empty: true`` so the heal leaves it alone; a
    pre-#2879 manifest (no marker) re-queues it once, then settles."""
    import json
    import graphify.extract as extractmod

    def _skipped_sql(path):
        return {"nodes": [], "edges": [], "skipped": True}

    project = _sql_failure_corpus(tmp_path)
    out_dir = tmp_path / "out"
    _clear_backend_keys(monkeypatch)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setitem(extractmod._DISPATCH, ".sql", _skipped_sql)
    manifest_path = out_dir / "graphify-out" / "manifest.json"
    argv = ["graphify", "extract", str(project), "--out", str(out_dir)]

    _run_extract(monkeypatch, argv)  # seed: schema.sql declined, keep.py in graph
    capsys.readouterr()
    row = _manifest_row(manifest_path, "schema.sql")
    assert row and row.get("ast_empty") is True and row.get("ast_hash"), (
        f"declined file must be stamped and marked intentional-empty, got {row}"
    )

    for run in (2, 3):
        _run_extract(monkeypatch, argv)
        out_text = capsys.readouterr().out
        assert "re-queuing" not in out_text, (
            f"run {run}: a declined-by-design file must not be re-queued: {out_text}"
        )
        assert "0 re-extracted" in out_text, f"run {run} must be a no-op: {out_text}"

    # Pre-#2879 manifest: strip the marker. The heal re-queues once, the re-run
    # restamps the marker, and the run after that settles — a one-cycle migration.
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for entry in manifest.values():
        if isinstance(entry, dict):
            entry.pop("ast_empty", None)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    _run_extract(monkeypatch, argv)
    out_text = capsys.readouterr().out
    assert "re-queuing 1" in out_text, (
        f"an unmarked declined file is re-queued once (pre-#2879 state): {out_text}"
    )
    assert _manifest_row(manifest_path, "schema.sql").get("ast_empty") is True

    _run_extract(monkeypatch, argv)
    assert "re-queuing" not in capsys.readouterr().out


def test_cache_check_prompt_file_scopes_hits_to_that_prompt(monkeypatch, tmp_path, capsys):
    """#1939: cache-check --prompt-file only counts entries produced by that same
    extraction prompt, so an upgraded prompt reports a miss (re-extract) rather
    than replaying the older vintage."""
    from graphify.cache import save_semantic_cache

    doc = tmp_path / "doc.md"
    doc.write_text("# Doc\n")
    spec = tmp_path / "extraction-spec.md"
    spec.write_text("PROMPT V1", encoding="utf-8")
    save_semantic_cache([{"id": "d", "source_file": "doc.md"}], [],
                        root=tmp_path, prompt_file=str(spec))
    files_from = tmp_path / "files.txt"
    files_from.write_text(str(doc) + "\n")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)

    base = ["graphify", "cache-check", str(files_from), "--root", str(tmp_path)]
    _run_extract(monkeypatch, base + ["--prompt-file", str(spec)])
    assert "Cache: 1 hit, 0 miss" in capsys.readouterr().out

    # An upgrade rewrites the prompt: the entry must no longer satisfy the run.
    spec.write_text("PROMPT V2 — rewritten by an upgrade", encoding="utf-8")
    os.utime(spec, ns=(0, 0))
    _run_extract(monkeypatch, base + ["--prompt-file", str(spec)])
    assert "Cache: 0 hit, 1 miss" in capsys.readouterr().out


# --- #2927: zero-node / edge-only semantic retry and manifest healing --------

def test_edge_only_semantic_extraction_not_stamped_and_retried(monkeypatch, tmp_path):
    """#2927 end-to-end: a semantic extraction where a dispatched doc produces
    edges but zero nodes must NOT be cached or stamped into manifest.json, so
    subsequent incremental runs re-dispatch and retry the file."""
    import json
    from graphify.cache import check_semantic_cache

    corpus = _make_corpus(tmp_path)  # main.go + README.md
    arch = corpus / "ARCH.md"
    arch.write_text("# Architecture\nDetailed arch notes.\n", encoding="utf-8")
    out_dir = tmp_path / "out"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)

    call_count = {"count": 0}

    def _mock_llm(paths, **kwargs):
        call_count["count"] += 1
        on_chunk = kwargs.get("on_chunk_done")
        if on_chunk:
            on_chunk(0, 1, {"nodes": [], "edges": [], "hyperedges": []})

        path_strs = [p.name for p in paths]
        nodes = []
        edges = []
        if "README.md" in path_strs:
            nodes.append({
                "id": "readme_concept",
                "label": "README Concept",
                "source_file": "README.md",
                "file_type": "document",
            })
        if "ARCH.md" in path_strs:
            if call_count["count"] == 1:
                # Run 1: Model responds with edge only (omits nodes for ARCH.md)
                edges.append({
                    "source": "readme_concept",
                    "target": "readme_concept",
                    "relation": "relates_to",
                    "source_file": "ARCH.md",
                })
            else:
                # Run 2: Retry succeeds with actual nodes for ARCH.md
                nodes.append({
                    "id": "arch_concept",
                    "label": "Arch Concept",
                    "source_file": "ARCH.md",
                    "file_type": "document",
                })
        return {
            "nodes": nodes,
            "edges": edges,
            "hyperedges": [],
            "input_tokens": 10,
            "output_tokens": 5,
        }

    monkeypatch.setattr("graphify.llm.extract_corpus_parallel", _mock_llm)
    argv = ["graphify", "extract", str(corpus), "--backend", "claude",
            "--no-cluster", "--out", str(out_dir)]

    # --- Run 1: ARCH.md produces only edges ---
    _run_extract(monkeypatch, argv)

    manifest_path = out_dir / "graphify-out" / "manifest.json"
    assert manifest_path.exists()
    m1 = json.loads(manifest_path.read_text(encoding="utf-8"))

    # README.md has nodes -> stamped
    assert m1.get("README.md", {}).get("semantic_hash") != ""
    # ARCH.md has only edges -> NOT stamped in manifest (#2927)
    assert not m1.get("ARCH.md", {}).get("semantic_hash"), (
        f"ARCH.md had zero nodes and must stay unstamped: {m1}"
    )

    # Cache check: README.md is cached, ARCH.md is NOT cached
    from graphify.cache import file_hash
    cache_sem_dir = out_dir / "graphify-out" / "cache" / "semantic"
    arch_h = file_hash(arch, corpus)
    readme_h = file_hash(corpus / "README.md", corpus)
    assert not list(cache_sem_dir.rglob(f"{arch_h}.json")), "ARCH.md must not have a cache file"
    assert list(cache_sem_dir.rglob(f"{readme_h}.json")), "README.md must have a cache file"

    # --- Run 2: Incremental run without modifying files on disk ---
    # Because ARCH.md was left unstamped and uncached, it must be re-dispatched!
    _run_extract(monkeypatch, argv)
    assert call_count["count"] == 2, "ARCH.md must have triggered a second LLM call"

    m2 = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert m2.get("ARCH.md", {}).get("semantic_hash") != "", (
        "ARCH.md must now be stamped after successful node extraction"
    )

    graph_path = out_dir / "graphify-out" / "graph.json"
    g2 = json.loads(graph_path.read_text(encoding="utf-8"))
    node_ids = {n["id"] for n in g2.get("nodes", [])}
    assert "arch_concept" in node_ids, "ARCH.md nodes must be present in graph.json"


def test_stale_poisoned_manifest_semantic_source_healed(monkeypatch, tmp_path, capsys):
    """#2927 healing: a manifest poisoned BEFORE #2927 (carrying a live semantic_hash
    for a semantic file with zero nodes/hyperedges in graph.json) is healed by
    re-queuing the file on an incremental extract."""
    import json
    from graphify.detect import save_manifest

    project = tmp_path / "proj"
    project.mkdir()
    doc = project / "guide.md"
    doc.write_text("# Guide\nSome instructions.\n", encoding="utf-8")
    app = project / "app.py"
    app.write_text("def run(): pass\n", encoding="utf-8")

    out_dir = tmp_path / "out"
    graphify_out = out_dir / "graphify-out"
    graphify_out.mkdir(parents=True, exist_ok=True)
    graph_path = graphify_out / "graph.json"
    manifest_path = graphify_out / "manifest.json"

    # 1) Seed a graph where guide.md has 0 nodes and 0 hyperedges
    graph_path.write_text(
        json.dumps({
            "nodes": [{"id": "app_run", "label": "run", "source_file": "app.py", "file_type": "code"}],
            "edges": [],
            "hyperedges": [],
        }),
        encoding="utf-8",
    )

    # 2) Seed a poisoned manifest where guide.md has a valid semantic_hash
    save_manifest(
        {"code": [str(app)], "document": [str(doc)]},
        manifest_path=str(manifest_path),
        kind="both",
        root=project,
    )
    m = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert m.get("guide.md", {}).get("semantic_hash") != ""

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)

    dispatched_files = []

    def _mock_llm(paths, **kwargs):
        dispatched_files.extend(p.name for p in paths)
        on_chunk = kwargs.get("on_chunk_done")
        if on_chunk:
            on_chunk(0, 1, {"nodes": [], "edges": [], "hyperedges": []})
        return {
            "nodes": [{"id": "guide_doc", "label": "Guide Doc", "source_file": "guide.md", "file_type": "document"}],
            "edges": [],
            "hyperedges": [],
            "input_tokens": 10,
            "output_tokens": 5,
        }

    monkeypatch.setattr("graphify.llm.extract_corpus_parallel", _mock_llm)
    argv = ["graphify", "extract", str(project), "--backend", "claude",
            "--no-cluster", "--out", str(out_dir)]

    _run_extract(monkeypatch, argv)
    out_text = capsys.readouterr().out
    assert "re-queuing 1 manifest-stamped semantic file" in out_text, (
        f"poisoned semantic file must be healed via re-queue: {out_text}"
    )
    assert "guide.md" in dispatched_files, "guide.md must have been dispatched"

    # Verify guide.md is now in graph.json
    g = json.loads(graph_path.read_text(encoding="utf-8"))
    node_ids = {n["id"] for n in g.get("nodes", [])}
    assert "guide_doc" in node_ids, "guide.md node must be present in graph.json after healing"
# ---------------------------------------------------------------------------
# #2926: LLM output misattributed to a NON-dispatched file must not reach
# build_merge. Its replace-set logic swaps any source_file present in the new
# chunks for the new fragment — so a 1-node stray for an unchanged doc used to
# delete that doc's entire prior contribution (the doc is never re-dispatched
# and, being unchanged, never even read back from the semantic cache), and a
# stray naming a nonexistent path accumulated phantom nodes forever.
# ---------------------------------------------------------------------------

def _stray_corpus(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "main.go").write_text("package main\nfunc main() {}\n")
    (project / "README.md").write_text("# Notes\nThe main function entry point.\n")
    (project / "OTHER.md").write_text("# Other\nAn independent second doc.\n")
    return project


def test_incremental_stray_attribution_preserves_undispatched_file(
    monkeypatch, tmp_path, capsys
):
    """Run 1 builds a graph where OTHER.md contributes two nodes. Run 2 changes
    only README.md; the stubbed model answers with README's node PLUS strays
    attributed to OTHER.md and to a nonexistent src/foo.ts. OTHER.md's original
    nodes must survive intact and no phantom may appear."""
    project = _stray_corpus(tmp_path)
    out_dir = tmp_path / "out"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")

    def _seed_extraction(paths, **kwargs):
        on_chunk = kwargs.get("on_chunk_done")
        chunk = {
            "nodes": [
                {"id": "readme_page", "label": "Notes",
                 "file_type": "document", "source_file": "README.md"},
                {"id": "other_page", "label": "Other",
                 "file_type": "document", "source_file": "OTHER.md"},
                {"id": "other_concept_a", "label": "Other concept A",
                 "file_type": "document", "source_file": "OTHER.md"},
            ],
            "edges": [],
            "hyperedges": [],
        }
        if on_chunk:
            on_chunk(0, 1, chunk)
        return {**chunk, "input_tokens": 100, "output_tokens": 50}

    monkeypatch.setattr(
        "graphify.llm.extract_corpus_parallel", _seed_extraction
    )
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    argv = ["graphify", "extract", str(project), "--out", str(out_dir)]
    _run_extract(monkeypatch, argv)
    capsys.readouterr()

    graph_path = out_dir / "graphify-out" / "graph.json"

    def _node_ids():
        import json
        data = json.loads(graph_path.read_text(encoding="utf-8"))
        return {n["id"]: n.get("source_file") for n in data.get("nodes", [])}

    ids = _node_ids()
    assert ids.get("other_page") == "OTHER.md" and ids.get("other_concept_a") == "OTHER.md", (
        f"seed run must give OTHER.md a two-node contribution: {ids}"
    )

    # Change ONLY README.md; OTHER.md stays untouched (never dispatched).
    (project / "README.md").write_text(
        "# Notes\nThe main function entry point. Now with more detail.\n"
    )

    def _straying_extraction(paths, **kwargs):
        on_chunk = kwargs.get("on_chunk_done")
        chunk = {
            "nodes": [
                {"id": "readme_page", "label": "Notes v2",
                 "file_type": "document", "source_file": "README.md"},
                # Stray: attributed to a file NOT dispatched this run.
                {"id": "stray_other", "label": "Stray fragment",
                 "file_type": "document", "source_file": "OTHER.md"},
                # Stray: forward-reference to a nonexistent path.
                {"id": "phantom_ts", "label": "Phantom",
                 "file_type": "code", "source_file": "src/foo.ts"},
            ],
            "edges": [
                {"source": "stray_other", "target": "readme_page",
                 "source_file": "OTHER.md"},
            ],
            "hyperedges": [],
        }
        if on_chunk:
            on_chunk(0, 1, chunk)
        return {**chunk, "input_tokens": 10, "output_tokens": 5}

    monkeypatch.setattr(
        "graphify.llm.extract_corpus_parallel", _straying_extraction
    )
    _run_extract(monkeypatch, argv)

    out_text = capsys.readouterr().out
    assert "out-of-scope" in out_text, (
        f"the scope filter must report what it dropped: {out_text}"
    )
    ids = _node_ids()
    assert ids.get("other_page") == "OTHER.md", (
        f"#2926: the undispatched file's prior node was deleted by the stray "
        f"fragment's replace-set: {ids}"
    )
    assert ids.get("other_concept_a") == "OTHER.md", (
        f"#2926: second prior node also lost: {ids}"
    )
    assert "stray_other" not in ids, f"stray fragment leaked into the graph: {ids}"
    assert "phantom_ts" not in ids, (
        f"stray attributed to a nonexistent path became a phantom node: {ids}"
    )


@pytest.mark.parametrize("healthy_b_edge", [False, True])
def test_extract_keeps_provisional_graph_edge_out_of_complete_sibling_cache(
    tmp_path, monkeypatch, capsys, healthy_b_edge,
):
    import json
    import graphify.llm as llm
    from graphify.cache import check_semantic_cache, load_cached

    corpus = _make_corpus(tmp_path)
    first = corpus / "README.md"
    second = corpus / "B.md"
    second.write_text("# B\nAuthoritative sibling.\n")
    out_dir = tmp_path / "out"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    real_parallel = llm.extract_corpus_parallel
    calls = []

    def direct(chunk, **_kwargs):
        name = chunk[0].name
        calls.append(name)
        result = {
            "nodes": [{"id": "a" if name == "README.md" else "b", "label": name,
                       "source_file": name, "file_type": "document"}],
            "edges": [], "hyperedges": [], "finish_reason": "stop",
            "input_tokens": 101 if name == "README.md" else 202,
            "output_tokens": 11 if name == "README.md" else 22,
        }
        if name == "README.md":
            result["nodes"].append({"id": "b", "label": "foreign stub",
                                    "source_file": "B.md", "file_type": "document"})
        if name == "README.md" or healthy_b_edge:
            result["edges"].append({"source": "a", "target": "b", "relation": "references",
                                    "source_file": "B.md"})
        return result

    def parallel(paths, **kwargs):
        kwargs.update(token_budget=None, chunk_size=1, max_concurrency=1)
        return real_parallel(sorted(paths, key=lambda path: path.name != "README.md"), **kwargs)

    monkeypatch.setattr(llm, "extract_files_direct", direct)
    monkeypatch.setattr(llm, "extract_corpus_parallel", parallel)
    monkeypatch.setattr(mainmod.sys, "argv", [
        "graphify", "extract", str(corpus), "--backend", "claude", "--no-cluster",
        "--out", str(out_dir),
    ])
    try:
        mainmod.main()
    except SystemExit as exc:
        assert exc.code in (None, 0)

    assert calls == ["README.md", "README.md", "B.md"]
    graph = json.loads((out_dir / "graphify-out" / "graph.json").read_text())
    assert {"a", "b"} <= {node["id"] for node in graph["nodes"]}
    assert ("a", "b") in [(edge["source"], edge["target"]) for edge in graph["edges"]]
    assert "tokens: 404 in / 44 out" in capsys.readouterr().out
    assert all("_partial" not in item and "_provenance_partial" not in item
               for bucket in ("nodes", "edges") for item in graph[bucket])
    cached_nodes, cached_edges, _hyperedges, uncached = check_semantic_cache(
        [first, second], corpus, cache_root=out_dir, prompt=llm._extraction_system(),
    )
    assert uncached == [first]
    assert [node["id"] for node in cached_nodes] == ["b"]
    assert [(edge["source"], edge["target"]) for edge in cached_edges] == (
        [("a", "b")] if healthy_b_edge else []
    )
    cached_b = load_cached(second, corpus, cache_root=out_dir,
                           kind="semantic", prompt=llm._extraction_system())
    assert cached_b is not None and not cached_b.get("partial")
    assert all("_provenance_partial" not in edge for edge in cached_b["edges"])
