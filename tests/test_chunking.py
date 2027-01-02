"""Tests for token-aware chunking and parallel chunk execution in graphify.llm."""
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture(autouse=False)
def no_tokenizer():
    """Force the chars/4 fallback so packing math is deterministic regardless
    of whether tiktoken is installed in the test environment. tiktoken's BPE
    compresses repeated/synthetic content heavily, which would make pack-size
    assertions tied to specific input sizes flaky."""
    from graphify import llm
    with patch.object(llm, "_TOKENIZER", None):
        yield


# ---- Token-aware packing -----------------------------------------------------

def test_pack_chunks_packs_small_files_together(tmp_path):
    """Many small files should land in a single chunk, not one chunk per file."""
    from graphify.llm import _pack_chunks_by_tokens

    files = []
    for i in range(20):
        f = tmp_path / f"small_{i}.py"
        f.write_text("x = 1\n")  # ~6 bytes => ~1 token
        files.append(f)

    chunks = _pack_chunks_by_tokens(files, token_budget=10_000)
    assert len(chunks) == 1
    assert sorted(chunks[0]) == sorted(files)


def test_pack_chunks_starts_new_chunk_when_budget_would_overflow(tmp_path, no_tokenizer):
    """When the next file would push the chunk past the budget, start a new chunk.

    With chars/4 fallback: each 10,000-char file = (10000+80)/4 = 2520 tokens.
    Budget 6000 fits two (5040 < 6000) but not three (7560 > 6000).
    Five files → 2/2/1 = three chunks.
    """
    from graphify.llm import _pack_chunks_by_tokens

    files = []
    for i in range(5):
        f = tmp_path / f"file_{i}.py"
        f.write_text("x" * 10_000)
        files.append(f)

    chunks = _pack_chunks_by_tokens(files, token_budget=6_000)
    sizes = [len(c) for c in chunks]
    assert sizes == [2, 2, 1], f"expected [2, 2, 1], got {sizes}"
    assert sum(sizes) == 5  # all files accounted for


def test_pack_chunks_groups_by_directory(tmp_path):
    """Files in the same directory should land in the same chunk when they fit."""
    from graphify.llm import _pack_chunks_by_tokens

    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()

    a1 = dir_a / "x.py"; a1.write_text("a")
    a2 = dir_a / "y.py"; a2.write_text("a")
    b1 = dir_b / "x.py"; b1.write_text("b")
    b2 = dir_b / "y.py"; b2.write_text("b")

    # Big budget — everything fits in one chunk in principle, but the order
    # within the chunk should keep dir_a's files contiguous and dir_b's
    # contiguous (not interleaved).
    chunks = _pack_chunks_by_tokens([a1, b1, a2, b2], token_budget=1_000_000)
    assert len(chunks) == 1
    chunk = chunks[0]
    a_indices = [i for i, p in enumerate(chunk) if p.parent == dir_a]
    b_indices = [i for i, p in enumerate(chunk) if p.parent == dir_b]
    assert a_indices == sorted(a_indices)
    assert b_indices == sorted(b_indices)
    # all of one directory comes before all of the other
    assert max(a_indices) < min(b_indices) or max(b_indices) < min(a_indices)


def test_pack_chunks_oversized_file_gets_its_own_chunk(tmp_path, no_tokenizer):
    """A file larger than the budget can't be split — it goes alone in a chunk."""
    from graphify.llm import _pack_chunks_by_tokens

    big = tmp_path / "big.py"; big.write_text("x" * 200_000)  # ~50k tokens (cap-bound)
    small = tmp_path / "small.py"; small.write_text("x")

    chunks = _pack_chunks_by_tokens([big, small], token_budget=1_000)
    sizes = [len(c) for c in chunks]
    # big should be alone in its own chunk; small in its own (no other file
    # to share with)
    assert sizes == [1, 1]


def test_pack_chunks_rejects_non_positive_budget(tmp_path):
    from graphify.llm import _pack_chunks_by_tokens

    f = tmp_path / "x.py"; f.write_text("a")
    with pytest.raises(ValueError):
        _pack_chunks_by_tokens([f], token_budget=0)


# ---- Tokenizer fallback ------------------------------------------------------

def test_estimate_file_tokens_uses_tiktoken_when_available(tmp_path):
    """When tiktoken is installed, the estimator should call into it for
    accurate counts rather than the chars/4 heuristic."""
    from graphify import llm

    f = tmp_path / "sample.py"
    text = "def hello():\n    return 'world'\n" * 50  # ~1500 chars
    f.write_text(text)

    # Force the tokenizer to be a mock that records calls and returns a known
    # token list, so we can assert the tiktoken path is taken.
    # Match tiktoken's real signature: encode(text, *, disallowed_special=...)
    # so the #1685 hardening call (disallowed_special=()) reaches the mock.
    fake_encoder = type("E", (), {"encode": staticmethod(lambda s, **kw: [0] * 999)})()
    with patch.object(llm, "_TOKENIZER", fake_encoder):
        n = llm._estimate_file_tokens(f)
    assert n == 999 + (llm._PER_FILE_OVERHEAD_CHARS // llm._CHARS_PER_TOKEN)


def test_estimate_file_tokens_falls_back_to_chars_when_no_tokenizer(tmp_path):
    """Without tiktoken installed, the estimator falls back to chars/4."""
    from graphify import llm

    f = tmp_path / "sample.py"
    f.write_text("x" * 1_000)  # 1000 bytes

    with patch.object(llm, "_TOKENIZER", None):
        n = llm._estimate_file_tokens(f)
    # 1000 chars + 80 overhead = 1080 / 4 = 270 tokens
    assert n == (1000 + llm._PER_FILE_OVERHEAD_CHARS) // llm._CHARS_PER_TOKEN


# ---- Parallel execution ------------------------------------------------------

def _stub_chunk_result(file_count: int, idx: int) -> dict:
    """Build a deterministic fake extraction result for a chunk."""
    return {
        "nodes": [{"id": f"chunk_{idx}_node_{i}"} for i in range(file_count)],
        "edges": [],
        "hyperedges": [],
        "input_tokens": 100 * file_count,
        "output_tokens": 50 * file_count,
    }


def test_corpus_parallel_runs_chunks_concurrently(tmp_path):
    """With max_concurrency > 1, total wall time should be ~max(chunk times),
    not the sum. Each stub extraction sleeps; we assert wall time."""
    from graphify.llm import extract_corpus_parallel

    files = []
    for i in range(8):
        f = tmp_path / f"f{i}.py"; f.write_text("x")
        files.append(f)

    def slow_extract(chunk, **kwargs):
        time.sleep(0.3)
        return _stub_chunk_result(len(chunk), 0)

    with patch("graphify.llm.extract_files_direct", side_effect=slow_extract):
        t0 = time.time()
        # Force 4 chunks of 2 files each by setting a tight token budget.
        result = extract_corpus_parallel(
            files, backend="kimi", token_budget=None, chunk_size=2, max_concurrency=4
        )
        elapsed = time.time() - t0

    # 4 chunks × 0.3s sequential = 1.2s. Parallel with 4 workers should land near 0.3-0.5s.
    assert elapsed < 1.0, f"expected parallel speedup, took {elapsed:.2f}s"
    assert len(result["nodes"]) == 8


def test_corpus_parallel_sequential_when_max_concurrency_is_one(tmp_path):
    """max_concurrency=1 should run sequentially (no thread pool)."""
    from graphify.llm import extract_corpus_parallel

    files = []
    for i in range(3):
        f = tmp_path / f"f{i}.py"; f.write_text("x")
        files.append(f)

    call_order = []

    def record(chunk, **kwargs):
        call_order.append(tuple(p.name for p in chunk))
        return _stub_chunk_result(len(chunk), len(call_order))

    with patch("graphify.llm.extract_files_direct", side_effect=record):
        extract_corpus_parallel(
            files, backend="kimi", token_budget=None, chunk_size=1, max_concurrency=1
        )

    # Sequential => we see calls in submission order
    assert call_order == [("f0.py",), ("f1.py",), ("f2.py",)]


def test_corpus_parallel_merge_order_is_submission_order_not_completion(tmp_path):
    """#1632: merged node/edge order must be deterministic (submission order),
    not the order chunks' network calls happen to finish. We skew latencies so
    the first-submitted chunk finishes LAST; the merged result must still be in
    file/submission order so graph.json is stable run-to-run."""
    from graphify.llm import extract_corpus_parallel

    files = []
    for i in range(4):
        f = tmp_path / f"f{i}.py"; f.write_text("x")
        files.append(f)

    def latency_skewed(chunk, **kwargs):
        # chunk is a single file (chunk_size=1). Earlier files sleep longer, so
        # completion order is the reverse of submission order.
        name = chunk[0].name  # f0.py .. f3.py
        idx = int(name[1])
        time.sleep(0.05 * (4 - idx))  # f0 sleeps 0.20s, f3 sleeps 0.05s
        return {
            "nodes": [{"id": f"node_from_{name}"}],
            "edges": [{"source": f"node_from_{name}", "target": "t"}],
            "hyperedges": [],
            "input_tokens": 1,
            "output_tokens": 1,
        }

    with patch("graphify.llm.extract_files_direct", side_effect=latency_skewed):
        result = extract_corpus_parallel(
            files, backend="kimi", token_budget=None, chunk_size=1, max_concurrency=4
        )

    node_ids = [n["id"] for n in result["nodes"]]
    assert node_ids == [
        "node_from_f0.py",
        "node_from_f1.py",
        "node_from_f2.py",
        "node_from_f3.py",
    ], f"merge order not deterministic: {node_ids}"
    edge_srcs = [e["source"] for e in result["edges"]]
    assert edge_srcs == [
        "node_from_f0.py",
        "node_from_f1.py",
        "node_from_f2.py",
        "node_from_f3.py",
    ], f"edge merge order not deterministic: {edge_srcs}"


def test_corpus_parallel_continues_after_chunk_failure(tmp_path, capsys):
    """A single chunk raising should be logged but not abort the run.
    Other chunks' results should still be merged."""
    from graphify.llm import extract_corpus_parallel

    files = []
    for i in range(4):
        f = tmp_path / f"f{i}.py"; f.write_text("x")
        files.append(f)

    call_count = {"n": 0}

    def maybe_fail(chunk, **kwargs):
        call_count["n"] += 1
        if call_count["n"] == 2:
            raise RuntimeError("simulated API error")
        return _stub_chunk_result(len(chunk), call_count["n"])

    with patch("graphify.llm.extract_files_direct", side_effect=maybe_fail):
        result = extract_corpus_parallel(
            files, backend="kimi", token_budget=None, chunk_size=1, max_concurrency=1
        )

    # 4 chunks dispatched, 1 failed → 3 chunks contributed nodes
    assert len(result["nodes"]) == 3
    err = capsys.readouterr().err
    assert "failed" in err and "simulated API error" in err


def test_checkpoint_scopes_cache_writes_to_chunk_files(tmp_path):
    """#1757: the per-chunk incremental checkpoint must not let a chunk's
    mis-attributed node clobber another corpus file's semantic cache. A chunk
    processing only A.py that returns a node attributed to B.py must leave B.py's
    existing cache entry untouched. Guards the call site the original fix missed."""
    from graphify.llm import extract_corpus_parallel
    from graphify.cache import save_semantic_cache, load_cached

    a = tmp_path / "A.py"; a.write_text("def a(): pass")
    b = tmp_path / "B.py"; b.write_text("def b(): pass")

    # Seed B.py's legitimate semantic cache (a full, correct entry).
    save_semantic_cache(
        [{"id": "b_real", "source_file": "B.py", "file_type": "code"}],
        [], [], root=tmp_path,
    )
    before = load_cached(b, tmp_path, kind="semantic")
    assert before and [n["id"] for n in before["nodes"]] == ["b_real"]

    # The chunk dispatches only A.py, but the (untrusted) model result attributes
    # a stray node to B.py — the #1757 mis-attribution.
    def stray(chunk, **kwargs):
        return {
            "nodes": [
                {"id": "a_ok", "source_file": "A.py", "file_type": "code"},
                {"id": "b_stray", "source_file": "B.py", "file_type": "code"},
            ],
            "edges": [], "hyperedges": [],
            "input_tokens": 1, "output_tokens": 1,
        }

    with patch("graphify.llm.extract_files_direct", side_effect=stray):
        extract_corpus_parallel(
            [a], backend="kimi", root=tmp_path,
            token_budget=None, chunk_size=1, max_concurrency=1,
        )

    # B.py's cache is unchanged: the stray node was rejected, not merged in.
    after = load_cached(b, tmp_path, kind="semantic")
    assert [n["id"] for n in after["nodes"]] == ["b_real"], (
        f"B.py cache was clobbered by an out-of-chunk node: {after}"
    )
    # A.py (the actual chunk file) was legitimately cached. The checkpoint stamps
    # entries with the prompt that produced them (#1939), so read that namespace.
    from graphify.llm import _extraction_system

    a_cache = load_cached(a, tmp_path, kind="semantic", prompt=_extraction_system())
    assert a_cache and any(n["id"] == "a_ok" for n in a_cache["nodes"])


def test_truncated_chunk_is_cached_partial_and_missed_on_reload(tmp_path):
    """A single-file chunk that stays truncated is checkpointed as a PARTIAL
    entry, so reloading it is a cache miss (the file re-dispatches next run)
    instead of serving the incomplete node set forever."""
    from graphify.llm import extract_corpus_parallel, _extraction_system
    from graphify.cache import load_cached

    doc = tmp_path / "doc.md"; doc.write_text("# Heading\nlots of prose\n")

    def truncated(chunk, **kwargs):
        return {
            "nodes": [{"id": "n1", "source_file": "doc.md", "file_type": "document"}],
            "edges": [], "hyperedges": [],
            "input_tokens": 1, "output_tokens": 1,
            "finish_reason": "length",
        }

    with patch("graphify.llm.extract_files_direct", side_effect=truncated):
        extract_corpus_parallel(
            [doc], backend="kimi", root=tmp_path,
            token_budget=None, chunk_size=1, max_concurrency=1,
        )

    # The entry was written but stamped partial, so load_cached rejects it.
    assert load_cached(doc, tmp_path, kind="semantic", prompt=_extraction_system()) is None


def test_checkpoint_writes_deep_namespace_in_deep_mode(tmp_path):
    """#1894: the per-chunk checkpoint must follow the run's mode — a
    deep_mode=True run checkpoints into cache/semantic-deep/, leaving the
    standard cache/semantic/ namespace untouched (and vice versa)."""
    from graphify.llm import extract_corpus_parallel, _extraction_system
    from graphify.cache import load_cached

    doc = tmp_path / "doc.md"
    doc.write_text("# Doc\n\nsome content\n")

    def ok(chunk, **kwargs):
        return {
            "nodes": [{"id": "d1", "source_file": "doc.md", "file_type": "document"}],
            "edges": [], "hyperedges": [], "input_tokens": 1, "output_tokens": 1,
        }

    with patch("graphify.llm.extract_files_direct", side_effect=ok):
        extract_corpus_parallel(
            [doc], backend="kimi", root=tmp_path,
            token_budget=None, chunk_size=1, max_concurrency=1,
            deep_mode=True,
        )

    # The checkpoint also stamps entries with the prompt that produced them
    # (#1939) — a deep run's prompt carries the deep suffix.
    deep = load_cached(doc, tmp_path, kind="semantic-deep",
                       prompt=_extraction_system(deep=True))
    assert deep and [n["id"] for n in deep["nodes"]] == ["d1"], (
        "deep-mode checkpoint must land in cache/semantic-deep/"
    )
    assert load_cached(doc, tmp_path, kind="semantic",
                       prompt=_extraction_system(deep=False)) is None, (
        "deep-mode checkpoint must not write the standard semantic namespace"
    )


def test_omitted_documents_are_reconciled_and_warned(tmp_path, capsys):
    """#1890: a chunk can return a clean, non-empty response that omits some of the
    documents it was given. Those docs must not vanish silently — the run reports
    them in `uncovered_files` and warns, instead of dropping them with no signal."""
    from graphify.llm import extract_corpus_parallel

    docs = []
    for i in range(4):
        f = tmp_path / f"doc{i}.md"
        f.write_text(f"# Doc {i}\n\nsome content\n", encoding="utf-8")
        docs.append(f)

    def omit_odd(chunk, **kwargs):
        # Return nodes only for even-numbered docs; a clean response, not a failure.
        nodes = []
        for u in chunk:
            name = getattr(u, "path", u).name
            idx = int(name[len("doc")])
            if idx % 2 == 0:
                nodes.append({"id": f"n{idx}", "source_file": name, "file_type": "document"})
        return {"nodes": nodes, "edges": [], "hyperedges": [], "input_tokens": 1, "output_tokens": 1}

    with patch("graphify.llm.extract_files_direct", side_effect=omit_odd):
        result = extract_corpus_parallel(
            docs, backend="kimi", root=tmp_path,
            token_budget=None, chunk_size=1, max_concurrency=1,
        )

    uncovered = {Path(p).name for p in result.get("uncovered_files", [])}
    assert uncovered == {"doc1.md", "doc3.md"}, f"reconciliation missed omissions: {uncovered}"
    err = capsys.readouterr().err
    assert "produced no nodes" in err and "doc1.md" in err


@pytest.mark.parametrize("max_concurrency", [1, 2])
def test_files_of_a_failed_chunk_are_not_reported_as_model_omissions(
    tmp_path, capsys, max_concurrency,
):
    """#3616: a chunk that raises never got a model response, so its files must
    not be described as "the model returned a response but omitted them". Only
    files absent from a successful chunk keep that wording; both still land in
    `uncovered_files` so a re-run retries them. Serial and pooled paths alike."""
    from graphify.llm import extract_corpus_parallel

    failed = tmp_path / "failed.md"
    failed.write_text("# Failed\n", encoding="utf-8")
    omitted = tmp_path / "omitted.md"
    omitted.write_text("# Omitted\n", encoding="utf-8")
    kept = tmp_path / "kept.md"
    kept.write_text("# Kept\n", encoding="utf-8")

    def fake(chunk, **kwargs):
        name = getattr(chunk[0], "path", chunk[0]).name
        if name == "failed.md":
            raise ImportError("OpenAI package not installed.")
        nodes = [] if name == "omitted.md" else [
            {"id": "k", "source_file": name, "file_type": "document"}
        ]
        return {"nodes": nodes, "edges": [], "hyperedges": [], "input_tokens": 1, "output_tokens": 1}

    with patch("graphify.llm.extract_files_direct", side_effect=fake):
        result = extract_corpus_parallel(
            [failed, omitted, kept], backend="kimi", root=tmp_path,
            token_budget=None, chunk_size=1, max_concurrency=max_concurrency,
        )

    assert result["failed_chunks"] == 1
    assert {Path(p).name for p in result["uncovered_files"]} == {"failed.md", "omitted.md"}
    lines = [line for line in capsys.readouterr().err.splitlines() if "produced no nodes" in line]
    failed_lines = [line for line in lines if "failed.md" in line]
    omitted_lines = [line for line in lines if "omitted.md" in line]
    assert failed_lines and omitted_lines
    assert all("failed before returning a response" in line for line in failed_lines)
    assert not any("returned a response but omitted" in line for line in failed_lines), (
        "a failed chunk's file was described as a model omission (#3616)"
    )
    assert all("returned a response but omitted" in line for line in omitted_lines)


def test_out_of_scope_nodes_are_dropped_from_merged_result(tmp_path, capsys):
    """#1895: the #1757 cache guard skips the CACHE write for a node attributed
    to a real corpus file that was not dispatched, but the node itself still
    flowed into merged["nodes"] and landed in graph.json. The merged result must
    drop such nodes (and edges/hyperedges touching them), warn once, and record
    the count — while keeping in-scope sibling attributions (a node attributed
    to a different dispatched file in the same chunk) and non-file concept
    source_files, mirroring the #1757 `.is_file()` condition."""
    from graphify.llm import extract_corpus_parallel

    a = tmp_path / "A.md"; a.write_text("# a\n")
    c = tmp_path / "C.md"; c.write_text("# c\n")
    # B.py exists on disk but is NOT dispatched — the #1895 out-of-scope case.
    b = tmp_path / "B.py"; b.write_text("def b(): pass\n")

    def stray(chunk, **kwargs):
        return {
            "nodes": [
                {"id": "a_ok", "source_file": "A.md", "file_type": "document"},
                # sibling attribution: a different dispatched file in the same chunk
                {"id": "c_sibling", "source_file": "C.md", "file_type": "document"},
                # out-of-scope: real file on disk, never dispatched
                {"id": "b_stray", "source_file": "B.py", "file_type": "code"},
                # concept node: source_file is not a file — must survive
                {"id": "auth_flow", "source_file": "auth flow", "file_type": "concept"},
            ],
            "edges": [
                {"source": "a_ok", "target": "c_sibling", "source_file": "A.md"},
                {"source": "a_ok", "target": "b_stray", "source_file": "A.md"},
            ],
            "hyperedges": [
                {"id": "h_bad", "nodes": ["a_ok", "c_sibling", "b_stray"], "source_file": "A.md"},
                {"id": "h_ok", "nodes": ["a_ok", "c_sibling", "auth_flow"], "source_file": "A.md"},
            ],
            "input_tokens": 1, "output_tokens": 1,
        }

    with patch("graphify.llm.extract_files_direct", side_effect=stray):
        result = extract_corpus_parallel(
            [a, c], backend="kimi", root=tmp_path,
            token_budget=None, chunk_size=2, max_concurrency=1,
        )

    ids = {n["id"] for n in result["nodes"]}
    assert "b_stray" not in ids, "out-of-scope node leaked into the merged graph (#1895)"
    assert {"a_ok", "c_sibling", "auth_flow"} <= ids, (
        f"in-scope sibling/concept attributions must be kept: {ids}"
    )
    assert result["out_of_scope_dropped"] == 1
    # Edges/hyperedges referencing the dropped node id are gone; in-scope ones stay.
    assert all(
        "b_stray" not in (e.get("source"), e.get("target")) for e in result["edges"]
    ), f"edge to dropped node survived: {result['edges']}"
    assert any(
        e["source"] == "a_ok" and e["target"] == "c_sibling" for e in result["edges"]
    )
    assert [h["id"] for h in result["hyperedges"]] == ["h_ok"]
    err = capsys.readouterr().err
    assert "out-of-scope" in err and "B.py" in err
    # The dispatched files all produced nodes — reconciliation sees no gaps.
    assert result["uncovered_files"] == []


def test_rationale_stub_nodes_are_dropped_from_merged_result(tmp_path, capsys):
    """#751: the extraction prompt tells the model to store WHY-type prose as a
    `rationale` attribute on the relevant concept node, not as its own node, but
    chunked semantic extraction still emits sentence-fragment "rationale" nodes
    at a high rate. Each stub falls back to a plain counter id
    (`{stem}_rationale_{n}`) since it has no named entity to derive a
    label-based id from. The merged result must drop such nodes (and
    edges/hyperedges touching them), warn once, and record the count — while
    keeping a `rationale` node whose id does NOT carry that counter shape (a
    well-labeled, genuinely concept-like rationale node the schema intends)."""
    from graphify.llm import extract_corpus_parallel

    a = tmp_path / "ADR.md"; a.write_text("# adr\n")

    def rationale_heavy(chunk, **kwargs):
        return {
            "nodes": [
                {"id": "adr_offline_first", "source_file": "ADR.md", "file_type": "concept"},
                # stub: counter id, sentence-fragment label
                {
                    "id": "adr_rationale_14",
                    "label": "Offline first was chosen because mobile",
                    "source_file": "ADR.md",
                    "file_type": "rationale",
                },
                {
                    "id": "adr_rationale_27",
                    "label": "connectivity in target markets is unreliable",
                    "source_file": "ADR.md",
                    "file_type": "rationale",
                },
                # kept: rationale file_type, but a genuinely concept-shaped id/label
                {
                    "id": "adr_eventual_consistency",
                    "label": "Eventual Consistency",
                    "source_file": "ADR.md",
                    "file_type": "rationale",
                },
            ],
            "edges": [
                {"source": "adr_rationale_14", "target": "adr_offline_first", "source_file": "ADR.md"},
                {"source": "adr_eventual_consistency", "target": "adr_offline_first", "source_file": "ADR.md"},
            ],
            "hyperedges": [
                {
                    "id": "h_bad",
                    "nodes": ["adr_offline_first", "adr_rationale_14", "adr_rationale_27"],
                    "source_file": "ADR.md",
                },
                {
                    "id": "h_ok",
                    "nodes": ["adr_offline_first", "adr_eventual_consistency"],
                    "source_file": "ADR.md",
                },
            ],
            "input_tokens": 1, "output_tokens": 1,
        }

    with patch("graphify.llm.extract_files_direct", side_effect=rationale_heavy):
        result = extract_corpus_parallel(
            [a], backend="kimi", root=tmp_path,
            token_budget=None, chunk_size=2, max_concurrency=1,
        )

    ids = {n["id"] for n in result["nodes"]}
    assert "adr_rationale_14" not in ids and "adr_rationale_27" not in ids, (
        f"rationale stub leaked into the merged graph (#751): {ids}"
    )
    assert {"adr_offline_first", "adr_eventual_consistency"} <= ids, (
        f"genuine concept and concept-shaped rationale nodes must be kept: {ids}"
    )
    assert result["rationale_stubs_dropped"] == 2
    assert all(
        "adr_rationale_14" not in (e.get("source"), e.get("target"))
        and "adr_rationale_27" not in (e.get("source"), e.get("target"))
        for e in result["edges"]
    ), f"edge to dropped stub survived: {result['edges']}"
    assert any(
        e["source"] == "adr_eventual_consistency" and e["target"] == "adr_offline_first"
        for e in result["edges"]
    )
    assert [h["id"] for h in result["hyperedges"]] == ["h_ok"]
    err = capsys.readouterr().err
    assert "rationale-stub" in err and "2" in err


def test_rationale_stub_drop_count_is_zero_when_no_stub_shaped_ids(tmp_path, capsys):
    """Counter-test: a run with no counter-shaped rationale ids records
    rationale_stubs_dropped == 0, no warning, and an AST-style rationale id
    (which legitimately has the same `_rationale_<digits>` shape, since this
    filter only ever runs on chunked semantic output) is never at risk here
    because extract_corpus_parallel never receives AST results at all."""
    from graphify.llm import extract_corpus_parallel

    a = tmp_path / "ADR.md"; a.write_text("# adr\n")

    def clean(chunk, **kwargs):
        return {
            "nodes": [
                {"id": "adr_offline_first", "source_file": "ADR.md", "file_type": "concept"},
                {
                    "id": "adr_eventual_consistency",
                    "label": "Eventual Consistency",
                    "source_file": "ADR.md",
                    "file_type": "rationale",
                },
            ],
            "edges": [], "hyperedges": [],
            "input_tokens": 1, "output_tokens": 1,
        }

    with patch("graphify.llm.extract_files_direct", side_effect=clean):
        result = extract_corpus_parallel(
            [a], backend="kimi", root=tmp_path,
            token_budget=None, chunk_size=2, max_concurrency=1,
        )

    assert result["rationale_stubs_dropped"] == 0
    assert {n["id"] for n in result["nodes"]} == {"adr_offline_first", "adr_eventual_consistency"}
    err = capsys.readouterr().err
    assert "rationale-stub" not in err


def test_edge_between_kept_nodes_survives_when_source_file_was_not_dispatched(tmp_path):
    """#2276: a references edge between two re-extracted pages is kept when the
    model stamps it with a real file this run did not dispatch, and a node
    attributed to another undispatched file is still dropped."""
    from graphify.build import build, build_merge
    from graphify.cache import scope_semantic_result
    from graphify.export import to_json
    from graphify.llm import extract_corpus_parallel

    page_a = tmp_path / "page_a.md"
    page_b = tmp_path / "page_b.md"
    log = tmp_path / "log.md"
    other = tmp_path / "other.md"
    for path in (page_a, page_b, log, other):
        path.write_text("# page\n", encoding="utf-8")

    def _node(nid: str, source_file: str) -> dict:
        return {
            "id": nid,
            "label": nid,
            "file_type": "document",
            "source_file": source_file,
            "source_location": None,
            "_origin": "semantic",
        }

    def _edge(source: str, target: str, source_file: str) -> dict:
        return {
            "source": source,
            "target": target,
            "relation": "references",
            "source_location": None,
            "_origin": "semantic",
            "confidence": "INFERRED",
            "weight": 1.0,
            "source_file": source_file,
            "file_type": "document",
        }

    prior = {
        "nodes": [
            _node("page_a", "page_a.md"),
            _node("page_b", "page_b.md"),
            _node("log", "log.md"),
            _node("leaf", "log.md"),
        ],
        "edges": [
            _edge("log", "leaf", "log.md"),
            _edge("page_a", "page_b", "page_a.md"),
        ],
        "hyperedges": [],
    }
    graph_path = tmp_path / "graph.json"
    to_json(build([prior], root=tmp_path), {}, str(graph_path))

    def fresh(chunk, **kwargs):
        return {
            "nodes": [
                _node("page_a", "page_a.md"),
                _node("page_b", "page_b.md"),
                _node("stray", "other.md"),
            ],
            "edges": [
                _edge("page_a", "page_b", "log.md"),
                _edge("page_a", "stray", "page_a.md"),
            ],
            "hyperedges": [],
            "input_tokens": 1,
            "output_tokens": 1,
        }

    with patch("graphify.llm.extract_files_direct", side_effect=fresh):
        result = extract_corpus_parallel(
            [page_a, page_b], backend="kimi", root=tmp_path,
            token_budget=None, chunk_size=2, max_concurrency=1,
        )

    assert any(
        e.get("source") == "page_a" and e.get("target") == "page_b"
        for e in result["edges"]
    ), f"page_a→page_b missing after extract: {result['edges']}"
    assert all(n.get("id") != "stray" for n in result["nodes"])

    scope_semantic_result(result, tmp_path, [page_a, page_b])
    assert any(
        e.get("source") == "page_a" and e.get("target") == "page_b"
        for e in result["edges"]
    ), f"page_a→page_b missing after scope: {result['edges']}"

    G = build_merge([result], graph_path, root=tmp_path)
    assert G.has_edge("page_a", "page_b")
    assert G.has_edge("log", "leaf")
    assert "stray" not in G
    assert not G.has_edge("page_a", "stray")
    assert "page_a" in G and "page_b" in G


def test_out_of_scope_drop_count_is_zero_when_all_in_scope(tmp_path, capsys):
    """Counter-test: a clean run records out_of_scope_dropped == 0 and no warning."""
    from graphify.llm import extract_corpus_parallel

    a = tmp_path / "A.md"; a.write_text("# a\n")

    def clean(chunk, **kwargs):
        return {
            "nodes": [{"id": "a_ok", "source_file": "A.md", "file_type": "document"}],
            "edges": [], "hyperedges": [], "input_tokens": 1, "output_tokens": 1,
        }

    with patch("graphify.llm.extract_files_direct", side_effect=clean):
        result = extract_corpus_parallel(
            [a], backend="kimi", root=tmp_path,
            token_budget=None, chunk_size=1, max_concurrency=1,
        )

    assert result["out_of_scope_dropped"] == 0
    assert [n["id"] for n in result["nodes"]] == ["a_ok"]
    assert "out-of-scope" not in capsys.readouterr().err


def test_extracted_confidence_is_downgraded_for_a_non_ast_node(tmp_path):
    """#2270: a doc describes a planned method on a real class and names the
    class's own code file as the method node's source_file. The model reads
    the method name verbatim from the doc, so it still reports the edge as
    EXTRACTED even though the method was never implemented. EXTRACTED reads
    downstream as "AST derived, deterministic" (graphify/report.py), which
    this pass never is, so the merged result must downgrade it to INFERRED
    whenever either endpoint is not a genuinely AST origin node."""
    from graphify.llm import extract_corpus_parallel

    doc = tmp_path / "plan.md"
    doc.write_text("# plan\nSvc.ghostMethod() will acquire a lock.\n")

    def planned(chunk, **kwargs):
        return {
            "nodes": [
                {"id": "svc_class", "source_file": "src/svc.ts", "file_type": "code"},
                {"id": "ghost_method", "source_file": "src/svc.ts", "file_type": "code"},
            ],
            "edges": [
                {
                    "source": "svc_class", "target": "ghost_method",
                    "relation": "method", "confidence": "EXTRACTED",
                    "source_file": "plan.md",
                },
            ],
            "hyperedges": [], "input_tokens": 1, "output_tokens": 1,
        }

    with patch("graphify.llm.extract_files_direct", side_effect=planned):
        result = extract_corpus_parallel(
            [doc], backend="kimi", root=tmp_path,
            token_budget=None, chunk_size=1, max_concurrency=1,
        )

    edge = result["edges"][0]
    assert edge["confidence"] == "INFERRED", (
        f"a semantic origin node's edge must not keep EXTRACTED: {edge}"
    )


def test_extracted_confidence_survives_when_both_endpoints_are_ast(tmp_path):
    """Counter-test: an edge whose endpoints are already stamped AST origin
    (e.g. carried forward from a prior AST pass) keeps its EXTRACTED
    confidence untouched — the downgrade only targets non AST nodes."""
    from graphify.llm import extract_corpus_parallel

    doc = tmp_path / "plan.md"
    doc.write_text("# plan\n")

    def already_ast(chunk, **kwargs):
        return {
            "nodes": [
                {"id": "real_a", "source_file": "src/a.ts", "file_type": "code", "_origin": "ast"},
                {"id": "real_b", "source_file": "src/a.ts", "file_type": "code", "_origin": "ast"},
            ],
            "edges": [
                {
                    "source": "real_a", "target": "real_b",
                    "relation": "calls", "confidence": "EXTRACTED",
                    "source_file": "src/a.ts",
                },
            ],
            "hyperedges": [], "input_tokens": 1, "output_tokens": 1,
        }

    with patch("graphify.llm.extract_files_direct", side_effect=already_ast):
        result = extract_corpus_parallel(
            [doc], backend="kimi", root=tmp_path,
            token_budget=None, chunk_size=1, max_concurrency=1,
        )

    edge = result["edges"][0]
    assert edge["confidence"] == "EXTRACTED", (
        f"an edge between two genuinely AST origin nodes must keep EXTRACTED: {edge}"
    )


def test_checkpoint_caches_sliced_document_chunks(tmp_path, capsys):
    """#1870: the checkpoint's allowlist must resolve a FileSlice to its parent
    path (via unit_path), not read a non-existent `.rel`. An oversized doc is
    split into FileSlice units; before the fix each sliced chunk leaked the
    FileSlice object into the allowlist, so save_semantic_cache raised TypeError,
    the best-effort except swallowed it, and the slice was never checkpointed."""
    from graphify.llm import (
        extract_corpus_parallel, expand_oversized_files, _FILE_CHAR_CAP, _extraction_system,
    )
    from graphify.file_slice import FileSlice
    from graphify.cache import load_cached

    doc = tmp_path / "big.md"
    doc.write_text("# Title\n" + ("word " * 12000) + "\n## Section\n" + ("more " * 12000))
    # sanity: the doc really does slice into FileSlice units
    units = expand_oversized_files([doc], _FILE_CHAR_CAP)
    assert len(units) > 1 and all(isinstance(u, FileSlice) for u in units)

    def sliced(chunk, **kwargs):
        assert any(isinstance(c, FileSlice) for c in chunk)
        return {
            "nodes": [{"id": "big_title", "source_file": "big.md", "file_type": "document"}],
            "edges": [], "hyperedges": [], "input_tokens": 1, "output_tokens": 1,
        }

    with patch("graphify.llm.extract_files_direct", side_effect=sliced):
        extract_corpus_parallel(
            [doc], backend="kimi", root=tmp_path,
            token_budget=None, chunk_size=1, max_concurrency=1,
        )

    assert "incremental cache checkpoint failed" not in capsys.readouterr().err, (
        "checkpoint raised on a FileSlice chunk (#1870)"
    )
    # The checkpoint stamps entries with the prompt that produced them (#1939).
    cached = load_cached(doc, tmp_path, kind="semantic", prompt=_extraction_system())
    assert cached and any(n["id"] == "big_title" for n in cached["nodes"]), (
        "sliced document was never checkpointed (#1870)"
    )


def test_corpus_parallel_legacy_mode_when_token_budget_is_none(tmp_path):
    """token_budget=None should fall back to legacy fixed-count chunking."""
    from graphify.llm import extract_corpus_parallel

    files = []
    for i in range(45):
        f = tmp_path / f"f{i}.py"; f.write_text("x")
        files.append(f)

    chunks_seen = []

    def record(chunk, **kwargs):
        chunks_seen.append(len(chunk))
        return _stub_chunk_result(len(chunk), len(chunks_seen))

    with patch("graphify.llm.extract_files_direct", side_effect=record):
        extract_corpus_parallel(
            files, backend="kimi", token_budget=None, chunk_size=20, max_concurrency=1
        )

    # 45 files / chunk_size=20 = 3 chunks of 20, 20, 5
    assert chunks_seen == [20, 20, 5]


def test_corpus_parallel_token_budget_default_packs_files(tmp_path):
    """With the default token_budget, many tiny files pack into one chunk."""
    from graphify.llm import extract_corpus_parallel

    files = []
    for i in range(50):
        f = tmp_path / f"f{i}.py"; f.write_text("x = 1\n")
        files.append(f)

    chunks_seen = []

    def record(chunk, **kwargs):
        chunks_seen.append(len(chunk))
        return _stub_chunk_result(len(chunk), len(chunks_seen))

    with patch("graphify.llm.extract_files_direct", side_effect=record):
        extract_corpus_parallel(files, backend="kimi", max_concurrency=1)

    # 50 tiny files at default 60k token budget should pack into 1 chunk
    assert len(chunks_seen) == 1
    assert chunks_seen[0] == 50


# ---- Adaptive retry on truncation -------------------------------------------

def _stub_with_finish(file_count: int, finish_reason: str = "stop") -> dict:
    """Build a stub extraction result with a controllable finish_reason."""
    return {
        "nodes": [{"id": f"n_{i}"} for i in range(file_count)],
        "edges": [],
        "hyperedges": [],
        "input_tokens": 100 * file_count,
        "output_tokens": 50 * file_count,
        "finish_reason": finish_reason,
    }


def test_adaptive_retry_returns_directly_when_not_truncated(tmp_path):
    """No retry when finish_reason='stop' — single call, result passes through."""
    from graphify.llm import _extract_with_adaptive_retry

    files = [tmp_path / f"f{i}.py" for i in range(4)]
    for f in files:
        f.write_text("x")

    calls = []

    def stub(chunk, **kwargs):
        calls.append(len(chunk))
        return _stub_with_finish(len(chunk), finish_reason="stop")

    with patch("graphify.llm.extract_files_direct", side_effect=stub):
        result = _extract_with_adaptive_retry(
            files, backend="kimi", api_key=None, model=None, root=tmp_path, max_depth=3
        )

    assert calls == [4], f"expected 1 call of 4 files, got {calls}"
    assert len(result["nodes"]) == 4


def test_adaptive_retry_splits_when_finish_reason_length(tmp_path):
    """finish_reason='length' triggers split-in-half. Both halves succeed
    on the second try (mocked) and results merge."""
    from graphify.llm import _extract_with_adaptive_retry

    files = [tmp_path / f"f{i}.py" for i in range(4)]
    for f in files:
        f.write_text("x")

    calls = []

    def stub(chunk, **kwargs):
        calls.append(len(chunk))
        finish = "length" if len(chunk) == 4 else "stop"
        return _stub_with_finish(len(chunk), finish_reason=finish)

    with patch("graphify.llm.extract_files_direct", side_effect=stub):
        result = _extract_with_adaptive_retry(
            files, backend="kimi", api_key=None, model=None, root=tmp_path, max_depth=3
        )

    assert calls == [4, 2, 2], f"expected [4, 2, 2], got {calls}"
    assert len(result["nodes"]) == 4
    assert result["finish_reason"] == "stop"


def test_adaptive_retry_recurses_for_persistent_truncation(tmp_path):
    """When even the half-chunk truncates, split again. With 8 files and a
    truncation cutoff at >2 files, splits 8 → 4 → 2 (4 leaves of 2)."""
    from graphify.llm import _extract_with_adaptive_retry

    files = [tmp_path / f"f{i}.py" for i in range(8)]
    for f in files:
        f.write_text("x")

    calls = []

    def stub(chunk, **kwargs):
        calls.append(len(chunk))
        finish = "length" if len(chunk) > 2 else "stop"
        return _stub_with_finish(len(chunk), finish_reason=finish)

    with patch("graphify.llm.extract_files_direct", side_effect=stub):
        result = _extract_with_adaptive_retry(
            files, backend="kimi", api_key=None, model=None, root=tmp_path, max_depth=3
        )

    # Tree: 8 (trunc) → 4 + 4 (both trunc) → 2+2+2+2 (all stop)
    # Total calls: 1 + 2 + 4 = 7
    assert sorted(calls) == [2, 2, 2, 2, 4, 4, 8]
    assert len(result["nodes"]) == 8


def test_adaptive_retry_caps_at_max_depth(tmp_path, capsys):
    """If everything truncates, retries stop at max_depth — partial result
    kept with a warning, no infinite loop."""
    from graphify.llm import _extract_with_adaptive_retry

    files = [tmp_path / f"f{i}.py" for i in range(8)]
    for f in files:
        f.write_text("x")

    calls = []

    def always_truncate(chunk, **kwargs):
        calls.append(len(chunk))
        return _stub_with_finish(len(chunk), finish_reason="length")

    with patch("graphify.llm.extract_files_direct", side_effect=always_truncate):
        _extract_with_adaptive_retry(
            files, backend="kimi", api_key=None, model=None, root=tmp_path, max_depth=2
        )

    # max_depth=2 bounds the tree: root + 2 + 4 = 7 calls maximum
    assert len(calls) <= 7, f"recursion not bounded — {len(calls)} calls"
    err = capsys.readouterr().err
    assert "still truncated" in err


def test_adaptive_retry_single_file_truncation_does_not_recurse(tmp_path, capsys):
    """A single file that truncates can't be split further — surface a
    warning and return what we got. No infinite loop."""
    from graphify.llm import _extract_with_adaptive_retry

    f = tmp_path / "huge.py"; f.write_text("x")

    calls = []

    def stub(chunk, **kwargs):
        calls.append(len(chunk))
        return _stub_with_finish(len(chunk), finish_reason="length")

    with patch("graphify.llm.extract_files_direct", side_effect=stub):
        _extract_with_adaptive_retry(
            [f], backend="kimi", api_key=None, model=None, root=tmp_path, max_depth=3
        )

    assert calls == [1], f"single-file chunk recursed; calls = {calls}"
    err = capsys.readouterr().err
    assert "single-file chunk" in err and "truncated" in err


def test_adaptive_retry_marks_single_file_truncation_partial(tmp_path):
    """A non-splittable single-file truncation keeps its partial result but
    marks every item ``_partial`` so it is not cached as complete."""
    from graphify.llm import _extract_with_adaptive_retry

    f = tmp_path / "huge.py"; f.write_text("x")

    def stub(chunk, **kwargs):
        return _stub_with_finish(len(chunk), finish_reason="length")

    with patch("graphify.llm.extract_files_direct", side_effect=stub):
        result = _extract_with_adaptive_retry(
            [f], backend="kimi", api_key=None, model=None, root=tmp_path, max_depth=3
        )

    assert result["nodes"], "the partial result should still be returned"
    assert all(n.get("_partial") for n in result["nodes"])


def test_adaptive_retry_marks_max_depth_giveup_partial(tmp_path):
    """When recursion caps at max_depth with everything still truncated, the
    merged partial result is marked ``_partial`` on every item."""
    from graphify.llm import _extract_with_adaptive_retry

    files = [tmp_path / f"f{i}.py" for i in range(8)]
    for f in files:
        f.write_text("x")

    def stub(chunk, **kwargs):
        return _stub_with_finish(len(chunk), finish_reason="length")

    with patch("graphify.llm.extract_files_direct", side_effect=stub):
        result = _extract_with_adaptive_retry(
            files, backend="kimi", api_key=None, model=None, root=tmp_path, max_depth=2
        )

    assert result["nodes"]
    assert all(n.get("_partial") for n in result["nodes"])


def test_adaptive_retry_successful_split_is_not_marked_partial(tmp_path):
    """A truncation that IS recovered by splitting yields a complete result —
    it must NOT carry the partial marker."""
    from graphify.llm import _extract_with_adaptive_retry

    files = [tmp_path / f"f{i}.py" for i in range(4)]
    for f in files:
        f.write_text("x")

    def stub(chunk, **kwargs):
        finish = "length" if len(chunk) == 4 else "stop"
        return _stub_with_finish(len(chunk), finish_reason=finish)

    with patch("graphify.llm.extract_files_direct", side_effect=stub):
        result = _extract_with_adaptive_retry(
            files, backend="kimi", api_key=None, model=None, root=tmp_path, max_depth=3
        )

    assert result["nodes"]
    assert not any(n.get("_partial") for n in result["nodes"])


def test_corpus_parallel_uses_adaptive_retry(tmp_path):
    """End-to-end: extract_corpus_parallel routes through adaptive retry,
    so a chunk that truncates gets split and merged transparently before
    on_chunk_done fires."""
    from graphify.llm import extract_corpus_parallel

    files = [tmp_path / f"f{i}.py" for i in range(4)]
    for f in files:
        f.write_text("x")

    calls = []

    def stub(chunk, **kwargs):
        calls.append(len(chunk))
        finish = "length" if len(chunk) == 4 else "stop"
        return _stub_with_finish(len(chunk), finish_reason=finish)

    chunk_done_args = []
    with patch("graphify.llm.extract_files_direct", side_effect=stub):
        result = extract_corpus_parallel(
            files,
            backend="kimi",
            token_budget=None,
            chunk_size=4,
            max_concurrency=1,
            on_chunk_done=lambda i, t, r: chunk_done_args.append((i, t, len(r["nodes"]))),
        )

    # Adaptive retry runs INSIDE _run_one: 4 → 2 + 2 = 3 underlying API calls
    assert calls == [4, 2, 2]
    # User-visible: 1 chunk completion (the merged result)
    assert len(chunk_done_args) == 1
    assert chunk_done_args[0] == (0, 1, 4)
    assert len(result["nodes"]) == 4


def test_corpus_parallel_cancels_queued_chunks_when_callback_raises(tmp_path, monkeypatch):
    """A raising on_chunk_done must not run chunks that are still queued (#5184).

    The pool submits every chunk before the first callback. Two workers take
    the first pair and the callback rejects the first result. Work already
    inside the model may finish; a chunk that has not started must not be
    called, and the callback's own exception must propagate.
    """
    from graphify.llm import extract_corpus_parallel

    monkeypatch.setenv("GRAPHIFY_NO_INCREMENTAL_CACHE", "1")
    files = [tmp_path / f"d{index}.md" for index in range(6)]
    for path in files:
        path.write_text("Cedar requires Beacon approval.\n")

    pair = threading.Barrier(2)
    failed = threading.Event()
    lock = threading.Lock()
    calls = []
    callbacks = []
    # Long enough that cancel wins over the worker picking up the rest of the
    # queue, short enough that the pre-fix run still finishes in this test.
    hold_s = 0.3

    def _result(path: Path) -> dict:
        return {
            "nodes": [{"id": path.stem, "label": path.stem, "source_file": str(path)}],
            "edges": [],
            "hyperedges": [],
            "finish_reason": "stop",
        }

    def fake(chunk, **kwargs):
        index = int(chunk[0].stem[1:])
        with lock:
            calls.append(index)
        if index >= 2:
            time.sleep(hold_s)
            return _result(chunk[0])
        pair.wait(5)
        if index != 0:
            time.sleep(hold_s)
        return _result(chunk[0])

    def reject(idx, total, result):
        callbacks.append(idx)
        failed.set()
        raise RuntimeError("callback rejected chunk")

    with patch("graphify.llm.extract_files_direct", side_effect=fake):
        with pytest.raises(RuntimeError, match="callback rejected chunk"):
            extract_corpus_parallel(
                files,
                backend="kimi",
                api_key="unused",
                model="unused",
                root=tmp_path,
                chunk_size=1,
                token_budget=None,
                max_concurrency=2,
                max_retry_depth=0,
                on_chunk_done=reject,
            )

    assert callbacks == [0]
    assert failed.is_set()
    # 0 and 1 were in flight. The worker freed by chunk 0 may enter chunk 2
    # before the callback returns. 3, 4, and 5 are still queued.
    assert 0 in calls and 1 in calls, calls
    assert all(index < 3 for index in calls), calls


# ---- #1685: special-token strings in docs must not crash token estimation ----

def test_estimate_file_tokens_handles_tiktoken_special_token(tmp_path):
    """A doc containing a literal tiktoken special token (e.g. <|endoftext|>)
    must not crash token estimation. tiktoken's default encode() raises on such
    strings appearing as ordinary text; we pass disallowed_special=() since this
    is only an estimate (#1685)."""
    import graphify.llm as llm
    if llm._TOKENIZER is None:
        import pytest
        pytest.skip("tiktoken not installed; estimation uses the char heuristic")
    f = tmp_path / "tokenizer-notes.md"
    f.write_text("The GPT end-of-text token is <|endoftext|> in the vocab.\n")
    n = llm._estimate_file_tokens(f)  # must not raise
    assert isinstance(n, int) and n > 0


def test_pack_chunks_with_special_token_doc_does_not_crash(tmp_path):
    """End to end: packing a corpus that includes a special-token doc must not
    raise (the crash in #1685 happened during token-budget packing)."""
    from graphify.llm import _pack_chunks_by_tokens
    doc = tmp_path / "doc.md"; doc.write_text("see <|endoftext|> and <|im_start|> tokens\n")
    code = tmp_path / "code.py"; code.write_text("def f():\n    return 1\n")
    chunks = _pack_chunks_by_tokens([doc, code], token_budget=60_000)
    assert chunks  # produced at least one chunk, no exception


# ---- #5974: concurrent LLM processing of split chunks ----


def test_split_chunks_run_concurrently_for_single_top_level_chunk(tmp_path, monkeypatch):
    """#5974: When a single top-level chunk splits on truncation, both halves
    are scheduled as independent units of work and execute concurrently, while
    merging back in deterministic left-to-right order regardless of completion
    order."""
    from graphify.llm import extract_corpus_parallel

    monkeypatch.setenv("GRAPHIFY_NO_INCREMENTAL_CACHE", "1")
    files = [tmp_path / f"f{i}.py" for i in range(4)]
    for f in files:
        f.write_text("x = 1\n")

    both_halves_running = threading.Barrier(2, timeout=5.0)
    right_done = threading.Event()

    def stub(chunk, **kwargs):
        if len(chunk) == 4:
            return {
                "nodes": [], "edges": [], "hyperedges": [],
                "input_tokens": 400, "output_tokens": 200,
                "model": "test-model", "finish_reason": "length",
            }
        # Both halves must reach this barrier concurrently — serial execution
        # would time out with BrokenBarrierError.
        both_halves_running.wait()
        names = [p.stem for p in chunk]
        # Force the right half to finish BEFORE the left half to verify
        # deterministic left-to-right merge order.
        if names[0] == "f0":
            right_done.wait(timeout=5.0)
        nodes = [
            {"id": p.stem, "label": p.stem, "source_file": str(p)}
            for p in chunk
        ]
        result = {
            "nodes": nodes, "edges": [], "hyperedges": [],
            "input_tokens": 100 * len(chunk), "output_tokens": 50 * len(chunk),
            "model": "test-model", "finish_reason": "stop",
        }
        if names[0] == "f2":
            right_done.set()
        return result

    callbacks = []
    with patch("graphify.llm.extract_files_direct", side_effect=stub):
        result = extract_corpus_parallel(
            files,
            backend="kimi",
            api_key="unused",
            model="test-model",
            root=tmp_path,
            token_budget=None,
            chunk_size=4,
            max_concurrency=4,
            max_retry_depth=3,
            on_chunk_done=lambda idx, total, r: callbacks.append(
                (idx, total, [n["id"] for n in r["nodes"]])
            ),
        )

    assert [n["id"] for n in result["nodes"]] == ["f0", "f1", "f2", "f3"]
    assert result["input_tokens"] == 400
    assert result["output_tokens"] == 200
    assert result["failed_chunks"] == 0
    assert callbacks == [(0, 1, ["f0", "f1", "f2", "f3"])]


def test_split_dense_markdown_slices_run_concurrently_multi_level(tmp_path, monkeypatch):
    """#5974: A single dense markdown file that bisects twice (1 -> 2 -> 4
    FileSlices) runs all 4 leaf slices concurrently and merges them in
    deterministic slice order."""
    from graphify.file_slice import FileSlice
    from graphify.llm import extract_corpus_parallel

    monkeypatch.setenv("GRAPHIFY_NO_INCREMENTAL_CACHE", "1")
    doc = tmp_path / "dense.md"
    sections = [
        f"## Section {i}\n| col_a | col_b |\n|---|---|\n" + ("| val | data |\n" * 10)
        for i in range(16)
    ]
    doc.write_text("\n".join(sections))
    doc_len = len(doc.read_text())

    four_leaves_running = threading.Barrier(4, timeout=5.0)
    leaf_starts: list[int] = []
    lock = threading.Lock()

    def stub(chunk, **kwargs):
        assert len(chunk) == 1
        unit = chunk[0]
        if not isinstance(unit, FileSlice):
            # Depth 0: whole file truncates.
            return {
                "nodes": [], "edges": [], "hyperedges": [],
                "input_tokens": 100, "output_tokens": 50,
                "model": "local-llm", "finish_reason": "length",
            }
        span = unit.end - unit.start
        if span > doc_len // 3:
            # Depth 1: half-file slices also truncate.
            return {
                "nodes": [], "edges": [], "hyperedges": [],
                "input_tokens": 60, "output_tokens": 30,
                "model": "local-llm", "finish_reason": "length",
            }
        # Depth 2: all 4 quarter slices must execute concurrently.
        with lock:
            leaf_starts.append(unit.start)
        four_leaves_running.wait()
        # Sleep proportionally to inverse offset so right-most slices finish first.
        time.sleep(0.02 * (1.0 - unit.start / doc_len))
        return {
            "nodes": [{
                "id": f"slice_{unit.start}",
                "label": f"slice_{unit.start}",
                "source_file": str(unit.path),
            }],
            "edges": [],
            "hyperedges": [],
            "input_tokens": 40,
            "output_tokens": 20,
            "model": "local-llm",
            "finish_reason": "stop",
        }

    callbacks = []
    with patch("graphify.llm.extract_files_direct", side_effect=stub):
        result = extract_corpus_parallel(
            [doc],
            backend="openai",
            api_key="unused",
            model="local-llm",
            root=tmp_path,
            token_budget=60_000,
            max_concurrency=4,
            max_retry_depth=3,
            on_chunk_done=lambda idx, total, r: callbacks.append((idx, total, len(r["nodes"]))),
        )

    assert len(leaf_starts) == 4
    expected_ids = [f"slice_{s}" for s in sorted(leaf_starts)]
    assert [n["id"] for n in result["nodes"]] == expected_ids
    assert result["failed_chunks"] == 0
    assert not result.get("_partial_files")
    assert callbacks == [(0, 1, 4)]


def test_split_chunks_no_deadlock_when_all_workers_split_simultaneously(tmp_path, monkeypatch):
    """When every worker in the pool splits simultaneously, scheduling splits
    as independent work items must not deadlock the pool."""
    from graphify.llm import extract_corpus_parallel

    monkeypatch.setenv("GRAPHIFY_NO_INCREMENTAL_CACHE", "1")
    files = [tmp_path / f"f{i}.py" for i in range(4)]
    for f in files:
        f.write_text("x = 1\n")

    both_roots_running = threading.Barrier(2, timeout=5.0)

    def stub(chunk, **kwargs):
        if len(chunk) == 2:
            both_roots_running.wait()
            return {
                "nodes": [], "edges": [], "hyperedges": [],
                "input_tokens": 50, "output_tokens": 25,
                "model": "m", "finish_reason": "length",
            }
        return {
            "nodes": [{"id": p.stem, "label": p.stem, "source_file": str(p)} for p in chunk],
            "edges": [], "hyperedges": [],
            "input_tokens": 20, "output_tokens": 10,
            "model": "m", "finish_reason": "stop",
        }

    with patch("graphify.llm.extract_files_direct", side_effect=stub):
        result = extract_corpus_parallel(
            files,
            backend="kimi",
            api_key="unused",
            model="m",
            root=tmp_path,
            token_budget=None,
            chunk_size=2,
            max_concurrency=2,
            max_retry_depth=2,
        )

    assert [n["id"] for n in result["nodes"]] == ["f0", "f1", "f2", "f3"]
    assert result["failed_chunks"] == 0


def test_split_chunk_fatal_error_in_children_fails_top_level_chunk_once(tmp_path, monkeypatch):
    """If both halves of a split chunk raise fatal errors concurrently, the
    top-level chunk is counted as failed exactly once and on_chunk_done does
    not fire for it."""
    from graphify.llm import extract_corpus_parallel

    monkeypatch.setenv("GRAPHIFY_NO_INCREMENTAL_CACHE", "1")
    files = [tmp_path / f"f{i}.py" for i in range(4)]
    for f in files:
        f.write_text("x = 1\n")

    both_halves = threading.Barrier(2, timeout=5.0)

    def stub(chunk, **kwargs):
        if len(chunk) == 4:
            return {
                "nodes": [], "edges": [], "hyperedges": [],
                "input_tokens": 50, "output_tokens": 25,
                "model": "m", "finish_reason": "length",
            }
        both_halves.wait()
        raise RuntimeError(f"backend 500 on {chunk[0].stem}")

    callbacks = []
    with patch("graphify.llm.extract_files_direct", side_effect=stub):
        result = extract_corpus_parallel(
            files,
            backend="kimi",
            api_key="unused",
            model="m",
            root=tmp_path,
            token_budget=None,
            chunk_size=4,
            max_concurrency=2,
            max_retry_depth=2,
            on_chunk_done=lambda idx, total, r: callbacks.append(idx),
        )

    assert result["failed_chunks"] == 1
    assert result["nodes"] == []
    assert callbacks == []


def test_split_chunk_serial_when_max_concurrency_is_one(tmp_path, monkeypatch):
    """max_concurrency=1 keeps split chunks strictly sequential without
    creating a ThreadPoolExecutor."""
    from graphify.llm import extract_corpus_parallel

    monkeypatch.setenv("GRAPHIFY_NO_INCREMENTAL_CACHE", "1")
    files = [tmp_path / f"f{i}.py" for i in range(4)]
    for f in files:
        f.write_text("x = 1\n")

    in_flight = 0
    peak = 0
    lock = threading.Lock()

    def stub(chunk, **kwargs):
        nonlocal in_flight, peak
        with lock:
            in_flight += 1
            peak = max(peak, in_flight)
        try:
            time.sleep(0.01)
            if len(chunk) == 4:
                return {
                    "nodes": [], "edges": [], "hyperedges": [],
                    "input_tokens": 50, "output_tokens": 25,
                    "model": "m", "finish_reason": "length",
                }
            return {
                "nodes": [{"id": p.stem, "label": p.stem, "source_file": str(p)} for p in chunk],
                "edges": [], "hyperedges": [],
                "input_tokens": 20, "output_tokens": 10,
                "model": "m", "finish_reason": "stop",
            }
        finally:
            with lock:
                in_flight -= 1

    with patch("graphify.llm.extract_files_direct", side_effect=stub):
        with patch("graphify.llm.ThreadPoolExecutor") as mock_pool:
            result = extract_corpus_parallel(
                files,
                backend="kimi",
                api_key="unused",
                model="m",
                root=tmp_path,
                token_budget=None,
                chunk_size=4,
                max_concurrency=1,
                max_retry_depth=2,
            )

    mock_pool.assert_not_called()
    assert peak == 1
    assert [n["id"] for n in result["nodes"]] == ["f0", "f1", "f2", "f3"]
