"""#1769 - `graphify extract` printed this run's tokens but never added them to
graphify-out/cost.json, so the ledger only ever showed the skill's first run.
"""
from __future__ import annotations

import json

import pytest

import graphify.__main__ as mainmod


def _make_corpus(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "main.go").write_text("package main\nfunc main() {}\n")
    (corpus / "README.md").write_text("# Notes\nThe main function entry point.\n")
    return corpus


def _fake_llm(paths, **kwargs):
    on_chunk = kwargs.get("on_chunk_done")
    if on_chunk:
        on_chunk(0, 1, {"nodes": [], "edges": [], "hyperedges": []})
    return {
        "nodes": [{"id": f"n{i}", "label": f"n{i}", "source_file": str(p),
                   "file_type": "document"} for i, p in enumerate(paths)],
        "edges": [],
        "hyperedges": [],
        "input_tokens": 100,
        "output_tokens": 40,
    }


def _run_extract(monkeypatch, corpus, out_dir, *extra):
    monkeypatch.setattr(
        mainmod.sys, "argv",
        ["graphify", "extract", str(corpus), "--backend", "claude",
         "--out", str(out_dir), *extra],
    )
    try:
        mainmod.main()
    except SystemExit as exc:
        assert exc.code in (None, 0), f"unexpected exit code {exc.code}"


@pytest.fixture
def setup(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-fake-key")
    monkeypatch.setattr("graphify.llm.extract_corpus_parallel", _fake_llm)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    return _make_corpus(tmp_path), tmp_path / "out"


@pytest.mark.parametrize("extra", [(), ("--no-cluster",)])
def test_each_extract_run_is_added_to_cost_json(monkeypatch, setup, extra):
    corpus, out_dir = setup
    cost_path = out_dir / "graphify-out" / "cost.json"

    _run_extract(monkeypatch, corpus, out_dir, *extra)
    cost = json.loads(cost_path.read_text(encoding="utf-8"))
    assert len(cost["runs"]) == 1
    assert cost["runs"][0]["input_tokens"] == 100
    assert cost["runs"][0]["output_tokens"] == 40
    assert cost["runs"][0]["files"] == 2
    assert cost["runs"][0]["date"]

    # A changed doc is re-extracted, and that run is added on top.
    (corpus / "README.md").write_text("# Notes\nChanged, so it is sent again.\n")
    _run_extract(monkeypatch, corpus, out_dir, *extra)
    cost = json.loads(cost_path.read_text(encoding="utf-8"))
    assert len(cost["runs"]) == 2
    assert cost["total_input_tokens"] == 200
    assert cost["total_output_tokens"] == 80


def test_existing_skill_ledger_is_kept(monkeypatch, setup):
    corpus, out_dir = setup
    cost_path = out_dir / "graphify-out" / "cost.json"
    cost_path.parent.mkdir(parents=True)
    earlier = {"date": "2026-01-01T00:00:00+00:00", "input_tokens": 5000,
               "output_tokens": 0, "files": 493}
    cost_path.write_text(json.dumps({"runs": [earlier], "total_input_tokens": 5000,
                                     "total_output_tokens": 0}), encoding="utf-8")

    _run_extract(monkeypatch, corpus, out_dir)
    cost = json.loads(cost_path.read_text(encoding="utf-8"))
    assert cost["runs"][0] == earlier
    assert len(cost["runs"]) == 2
    assert cost["total_input_tokens"] == 5100
    assert cost["total_output_tokens"] == 40


@pytest.mark.parametrize("bad", [
    "{not json",
    "[]",
    "null",
    '{"runs": {}}',
    '{"runs": [], "total_input_tokens": "5"}',
    '{"runs": [], "total_input_tokens": null}',
])
def test_unreadable_ledger_is_not_overwritten(monkeypatch, setup, bad):
    corpus, out_dir = setup
    cost_path = out_dir / "graphify-out" / "cost.json"
    cost_path.parent.mkdir(parents=True)
    cost_path.write_text(bad, encoding="utf-8")

    _run_extract(monkeypatch, corpus, out_dir)
    assert (out_dir / "graphify-out" / "graph.json").exists()
    assert cost_path.read_text(encoding="utf-8") == bad


def test_code_only_run_with_no_tokens_writes_nothing(monkeypatch, tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "main.go").write_text("package main\nfunc main() {}\n")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    out_dir = tmp_path / "out"

    _run_extract(monkeypatch, corpus, out_dir)
    assert (out_dir / "graphify-out" / "graph.json").exists()
    assert not (out_dir / "graphify-out" / "cost.json").exists()


def test_concurrent_writers_do_not_drop_a_run(tmp_path):
    """#5915: the CLI and the skill each did their own unlocked read modify
    write on cost.json, so two runs finishing close together could clobber
    each other's entry. record_run_cost is now the one writer, serialized by
    a sidecar lock, so a tight concurrent loop across processes must still
    record every run (this would intermittently undercount before the fix:
    an unmodified v0.9.128 checkout recorded 202 of 400 in one run here)."""
    import multiprocessing as mp

    out = tmp_path / "graphify-out"
    out.mkdir()
    n_per_proc = 150
    n_procs = 2

    procs = [mp.Process(target=_cost_worker, args=(out, n_per_proc)) for _ in range(n_procs)]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
        assert p.exitcode == 0

    cost = json.loads((out / "cost.json").read_text(encoding="utf-8"))
    total = n_per_proc * n_procs
    assert len(cost["runs"]) == total
    assert cost["total_input_tokens"] == total * 10
    assert cost["total_output_tokens"] == total


def _cost_worker(out_dir, n):
    from graphify.report import record_run_cost
    for _ in range(n):
        record_run_cost(out_dir, 10, 1, 1)


@pytest.mark.parametrize("locked_value", [False, None])
def test_unlocked_write_warns_on_stderr(monkeypatch, tmp_path, capsys, locked_value):
    """#5915 follow-up: a timed out lock (False) or one that could not even be
    opened (None) must still warn that the ledger is being updated unlocked,
    the same way an unreadable ledger already warns, instead of writing
    silently."""
    import contextlib
    from graphify.report import record_run_cost

    @contextlib.contextmanager
    def fake_cost_lock(graphify_out, *, timeout=5.0):
        yield locked_value

    monkeypatch.setattr("graphify.report._cost_lock", fake_cost_lock)
    result = record_run_cost(tmp_path, 10, 1, 1)
    assert result is not None
    assert result["runs"]
    err = capsys.readouterr().err
    assert "could not lock" in err
    assert str(tmp_path / "cost.json") in err


def test_locked_write_prints_nothing(monkeypatch, tmp_path, capsys):
    import contextlib
    from graphify.report import record_run_cost

    @contextlib.contextmanager
    def fake_cost_lock(graphify_out, *, timeout=5.0):
        yield True

    monkeypatch.setattr("graphify.report._cost_lock", fake_cost_lock)
    record_run_cost(tmp_path, 10, 1, 1)
    assert capsys.readouterr().err == ""


def test_skill_and_cli_paths_both_go_through_the_same_writer(monkeypatch, tmp_path):
    """#5915: the skill snippet used to carry its own copy of the read modify
    write; it now calls graphify.report.record_run_cost, the same function the
    CLI's _record_extract_cost delegates to, so the two paths cannot drift
    apart again."""
    from graphify.report import record_run_cost
    import graphify.cli as climod

    assert climod._record_extract_cost.__module__ == "graphify.cli"
    calls = []
    monkeypatch.setattr("graphify.report.record_run_cost", lambda *a, **k: calls.append((a, k)) or {"runs": [], "total_input_tokens": 0, "total_output_tokens": 0})
    climod._record_extract_cost(tmp_path, 7, 3, 1)
    assert calls == [((tmp_path, 7, 3, 1), {})]
