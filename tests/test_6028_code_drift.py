"""Regression and feature tests for git code-drift detection (#6028)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import networkx as nx
import pytest

from graphify.cli import dispatch_command
from graphify.export import to_json
from graphify.freshness import (
    FRESHNESS_FILENAME,
    check_code_drift,
    handle_read_freshness,
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(repo),
        check=True,
        capture_output=True,
        text=True,
    )


def _init_git_repo(repo: Path) -> Path:
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    src = repo / "app.py"
    src.write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "init")
    return src


def _build_sample_graph(repo: Path) -> Path:
    G = nx.DiGraph()
    G.add_node("n_greet", label="greet", source_file="app.py", file_type="code", source_location="L1")
    G.add_node("n_caller", label="main", source_file="app.py", file_type="code", source_location="L3")
    G.add_edge("n_caller", "n_greet", relation="calls", confidence="EXTRACTED")
    out_dir = repo / "graphify-out"
    out_dir.mkdir(parents=True, exist_ok=True)
    graph_path = out_dir / "graph.json"
    assert to_json(G, {0: ["n_greet", "n_caller"]}, str(graph_path), force=True)
    return graph_path


def test_freshness_key_written_and_ignores_graphify_out(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)

    assert (gp.parent / FRESHNESS_FILENAME).is_file()
    assert check_code_drift(gp) == (False, None)

    # Writing unrelated files inside graphify-out/ must not trigger drift.
    (gp.parent / "extra.txt").write_text("report cache", encoding="utf-8")
    assert check_code_drift(gp) == (False, None)


def test_detects_uncommitted_untracked_and_head_drift(tmp_path: Path) -> None:
    src = _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)

    # 1. Uncommitted edit
    src.write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    drifted, reason = check_code_drift(gp)
    assert drifted is True
    assert reason is not None and "uncommitted edits" in reason

    # 2. Commit advances HEAD (rebuild first to reset baseline, then commit)
    _git(tmp_path, "add", "app.py")
    _git(tmp_path, "commit", "-m", "second")
    gp = _build_sample_graph(tmp_path)
    assert check_code_drift(gp) == (False, None)

    (tmp_path / "app.py").write_text("def greet():\n    return 'v3'\n", encoding="utf-8")
    _git(tmp_path, "add", "app.py")
    _git(tmp_path, "commit", "-m", "third")
    drifted, reason = check_code_drift(gp)
    assert drifted is True
    assert reason is not None and "HEAD changed" in reason

    # 3. Untracked file added
    gp = _build_sample_graph(tmp_path)
    assert check_code_drift(gp) == (False, None)
    (tmp_path / "new_mod.py").write_text("x = 1\n", encoding="utf-8")
    drifted, reason = check_code_drift(gp)
    assert drifted is True
    assert reason is not None and "untracked files changed" in reason


def test_non_git_directory_skips_freshness_cleanly(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("def f(): pass\n", encoding="utf-8")
    gp = _build_sample_graph(tmp_path)

    assert not (gp.parent / FRESHNESS_FILENAME).exists()
    assert check_code_drift(gp) == (False, None)


@pytest.mark.parametrize(
    "argv_factory",
    [
        lambda gp: ["graphify", "query", "greet", "--graph", str(gp)],
        lambda gp: ["graphify", "explain", "greet", "--graph", str(gp)],
        lambda gp: ["graphify", "path", "main", "greet", "--graph", str(gp)],
    ],
)
def test_cli_read_commands_warn_on_stderr_when_drifted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv_factory,
) -> None:
    src = _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)

    # Clean run: no drift warning on stderr
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", argv_factory(gp))
    dispatch_command(sys.argv[1])
    clean_captured = capsys.readouterr()
    assert "code has drifted" not in clean_captured.err
    assert clean_captured.out.strip() != ""

    # Introduce uncommitted edit -> warning on stderr, stdout output preserved
    src.write_text("def greet():\n    return 'drifted'\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", argv_factory(gp))
    dispatch_command(sys.argv[1])
    drifted_captured = capsys.readouterr()
    assert "code has drifted" in drifted_captured.err
    assert "graphify update ." in drifted_captured.err
    assert drifted_captured.out == clean_captured.out


def test_refresh_invokes_incremental_rebuild(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    src = _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)
    src.write_text("def greet():\n    return 'refreshed'\n", encoding="utf-8")

    called: list[tuple[Path, bool, bool]] = []

    def _fake_rebuild(
        watch_path: Path,
        *,
        incremental: bool = False,
        force: bool = False,
        no_cluster: bool = False,
        block_on_lock: bool = False,
    ) -> bool:
        called.append((watch_path.resolve(), incremental, block_on_lock))
        _build_sample_graph(tmp_path)
        return True

    import graphify.watch as watch_mod

    monkeypatch.setattr(watch_mod, "_rebuild_code", _fake_rebuild)
    handle_read_freshness(gp, refresh=True)

    captured = capsys.readouterr()
    assert len(called) == 1
    assert called[0] == (tmp_path.resolve(), True, True)
    assert "code has drifted" not in captured.err
    assert check_code_drift(gp) == (False, None)
