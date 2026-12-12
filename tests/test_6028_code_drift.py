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


def test_root_output_dir_excludes_graph_and_freshness_file(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    G = nx.DiGraph()
    G.add_node("n1", label="greet", source_file="app.py", file_type="code")
    gp = tmp_path / "graph.json"
    assert to_json(G, {0: ["n1"]}, str(gp), force=True)
    assert (tmp_path / FRESHNESS_FILENAME).is_file()
    assert check_code_drift(gp) == (False, None)


def test_refresh_uses_saved_repo_root_when_no_marker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    src = _init_git_repo(repo)
    out_dir = repo / "graphify-out"
    out_dir.mkdir()
    gp = out_dir / "graph.json"

    G = nx.DiGraph()
    G.add_node("n1", label="greet", source_file="app.py", file_type="code")
    assert to_json(G, {0: ["n1"]}, str(gp), force=True)
    assert not (out_dir / ".graphify_root").exists()

    src.write_text("def greet():\n    return 'changed'\n", encoding="utf-8")

    seen_roots: list[Path] = []

    def _fake_rebuild(watch_path: Path, **kwargs) -> bool:
        seen_roots.append(watch_path.resolve())
        return True

    import graphify.watch as watch_mod
    monkeypatch.setattr(watch_mod, "_rebuild_code", _fake_rebuild)
    handle_read_freshness(gp, refresh=True)
    assert seen_roots == [repo.resolve()]


def test_refresh_warns_when_graph_path_differs_from_rebuild_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    src = _init_git_repo(repo)
    custom_out = tmp_path / "custom_out"
    custom_out.mkdir()
    gp = custom_out / "graph.json"

    G = nx.DiGraph()
    G.add_node("n1", label="greet", source_file="app.py", file_type="code")
    assert to_json(G, {0: ["n1"]}, str(gp), force=True)
    from graphify.freshness import write_freshness_key
    write_freshness_key(gp, repo_root=repo)

    src.write_text("def greet():\n    return 'changed'\n", encoding="utf-8")

    called: list[Path] = []
    import graphify.watch as watch_mod
    monkeypatch.setattr(watch_mod, "_rebuild_code", lambda p, **kw: called.append(p) or True)
    handle_read_freshness(gp, refresh=True)
    captured = capsys.readouterr()
    assert called == []
    assert "--refresh only updates" in captured.err


def test_git_timeout_warns_unavailable_on_stderr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)

    import graphify.freshness as freshness_mod
    real_run_git = freshness_mod._run_git

    def _timeout_on_diff(args: list[str], cwd: Path):
        if args and args[0] == "diff":
            return None, b"", b""
        return real_run_git(args, cwd)

    monkeypatch.setattr(freshness_mod, "_run_git", _timeout_on_diff)
    handle_read_freshness(gp, refresh=False)
    captured = capsys.readouterr()
    assert "unable to verify code drift" in captured.err


def test_moved_repo_falls_back_to_resolve_repo_root(tmp_path: Path) -> None:
    import json
    src = _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)

    key_path = gp.parent / FRESHNESS_FILENAME
    data = json.loads(key_path.read_text(encoding="utf-8"))
    data["repo_root"] = str(tmp_path / "deleted_old_location")
    key_path.write_text(json.dumps(data), encoding="utf-8")

    src.write_text("def greet():\n    return 'moved'\n", encoding="utf-8")
    drifted, reason = check_code_drift(gp)
    assert drifted is True
    assert reason is not None and "uncommitted edits" in reason


def test_staging_dotfile_does_not_overwrite_freshness_key(tmp_path: Path) -> None:
    src = _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)
    key_before = (gp.parent / FRESHNESS_FILENAME).read_text(encoding="utf-8")

    src.write_text("def greet():\n    return 'staged'\n", encoding="utf-8")
    G = nx.DiGraph()
    G.add_node("n1", label="greet", source_file="app.py", file_type="code")
    staging = gp.parent / ".graph.tmp.json"
    assert to_json(G, {0: ["n1"]}, str(staging), force=True, write_freshness=False)

    assert (gp.parent / FRESHNESS_FILENAME).read_text(encoding="utf-8") == key_before
    drifted, _ = check_code_drift(gp)
    assert drifted is True


def test_refresh_failure_warns_on_stderr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    src = _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)
    src.write_text("def greet():\n    return 'fail'\n", encoding="utf-8")

    import graphify.watch as watch_mod
    monkeypatch.setattr(watch_mod, "_rebuild_code", lambda *a, **kw: False)
    handle_read_freshness(gp, refresh=True)
    captured = capsys.readouterr()
    assert "--refresh failed" in captured.err


def test_unborn_head_detects_unstaged_worktree_edits(tmp_path: Path) -> None:
    _git(tmp_path, "init")
    src = tmp_path / "app.py"
    src.write_text("def f():\n    return 1\n", encoding="utf-8")
    _git(tmp_path, "add", "app.py")

    gp = _build_sample_graph(tmp_path)
    assert check_code_drift(gp) == (False, None)

    src.write_text("def f():\n    return 2\n", encoding="utf-8")
    drifted, reason = check_code_drift(gp)
    assert drifted is True
    assert reason is not None and "uncommitted edits" in reason


def test_export_warns_on_freshness_write_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)
    assert (gp.parent / FRESHNESS_FILENAME).is_file()

    import graphify.freshness as freshness_mod
    monkeypatch.setattr(
        freshness_mod,
        "write_freshness_key",
        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("disk full")),
    )
    _build_sample_graph(tmp_path)
    captured = capsys.readouterr()
    assert "failed to write freshness key" in captured.err
    assert not (gp.parent / FRESHNESS_FILENAME).exists()


def test_dubious_ownership_warns_unavailable_instead_of_clean(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)

    import graphify.freshness as freshness_mod
    monkeypatch.setattr(
        freshness_mod,
        "_run_git",
        lambda _args, cwd=None: (128, b"", b"fatal: detected dubious ownership in repository"),
    )
    handle_read_freshness(gp, refresh=False)
    captured = capsys.readouterr()
    assert "unable to verify code drift" in captured.err
    assert "dubious ownership" in captured.err


def test_same_size_same_mtime_untracked_edit_detected(tmp_path: Path) -> None:
    import os
    _init_git_repo(tmp_path)
    extra = tmp_path / "extra.py"
    extra.write_text("val = 111\n", encoding="utf-8")
    st_before = os.stat(extra)
    gp = _build_sample_graph(tmp_path)
    assert check_code_drift(gp) == (False, None)

    extra.write_text("val = 222\n", encoding="utf-8")
    os.utime(extra, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
    drifted, reason = check_code_drift(gp)
    assert drifted is True
    assert reason is not None and "untracked files changed" in reason


def test_git_timeout_is_configurable_via_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from graphify.freshness import _git_timeout_seconds
    monkeypatch.setenv("GRAPHIFY_GIT_TIMEOUT", "30")
    assert _git_timeout_seconds() == 30.0


def test_damaged_freshness_sidecar_warns_unavailable(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)
    (gp.parent / FRESHNESS_FILENAME).write_text("{corrupt json", encoding="utf-8")

    handle_read_freshness(gp, refresh=False)
    captured = capsys.readouterr()
    assert "unable to verify code drift" in captured.err
    assert "corrupt or unreadable" in captured.err


def test_different_graph_filenames_use_separate_sidecars(tmp_path: Path) -> None:
    src = _init_git_repo(tmp_path)
    gp_main = _build_sample_graph(tmp_path)
    assert check_code_drift(gp_main) == (False, None)

    src.write_text("def greet():\n    return 'changed'\n", encoding="utf-8")
    G = nx.DiGraph()
    G.add_node("n1", label="greet", source_file="app.py", file_type="code")
    gp_alt = gp_main.parent / "custom.json"
    assert to_json(G, {0: ["n1"]}, str(gp_alt), force=True)

    # custom.json is clean, while graph.json must still report drifted.
    assert check_code_drift(gp_alt) == (False, None)
    drifted, _ = check_code_drift(gp_main)
    assert drifted is True


def test_large_untracked_same_size_same_mtime_edit_detected(tmp_path: Path) -> None:
    import os
    _init_git_repo(tmp_path)
    big = tmp_path / "large.bin"
    big.write_bytes(b"A" * (1024 * 1024 + 64))
    st_before = os.stat(big)
    gp = _build_sample_graph(tmp_path)
    assert check_code_drift(gp) == (False, None)

    big.write_bytes(b"B" * (1024 * 1024 + 64))
    os.utime(big, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
    drifted, reason = check_code_drift(gp)
    assert drifted is True
    assert reason is not None and "untracked files changed" in reason


def test_pre_captured_freshness_key_detects_edits_made_during_build(tmp_path: Path) -> None:
    from graphify.freshness import compute_git_freshness_key

    src = _init_git_repo(tmp_path)
    out_dir = tmp_path / "graphify-out"
    out_dir.mkdir()
    gp = out_dir / "graph.json"

    # Capture freshness key before extraction starts, then edit file mid-build.
    pre_key = compute_git_freshness_key(tmp_path, graph_out_dir=out_dir, graph_filename="graph.json")
    assert pre_key is not None
    src.write_text("def greet():\n    return 'mid-build-edit'\n", encoding="utf-8")

    G = nx.DiGraph()
    G.add_node("n1", label="greet", source_file="app.py", file_type="code")
    assert to_json(G, {0: ["n1"]}, str(gp), force=True, freshness_key=pre_key)

    # Mid-build edit marks sidecar unavailable so subsequent reads warn instead of treating as clean.
    handle_read_freshness(gp, refresh=False)
    # Use capsys or check sidecar status directly:
    import json
    data = json.loads((gp.parent / FRESHNESS_FILENAME).read_text(encoding="utf-8"))
    assert data["status"] == "unavailable"


def test_no_cluster_update_refreshes_freshness_key(tmp_path: Path) -> None:
    from graphify.watch import _rebuild_code

    src = _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)
    src.write_text("def greet():\n    return 'updated-no-cluster'\n", encoding="utf-8")
    drifted, _ = check_code_drift(gp)
    assert drifted is True

    assert _rebuild_code(tmp_path, incremental=False, force=True, no_cluster=True, block_on_lock=True)
    assert check_code_drift(gp) == (False, None)


def test_invalid_utf8_sidecar_warns_unavailable(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)
    (gp.parent / FRESHNESS_FILENAME).write_bytes(b"\xff\xfe\x00\x80")

    handle_read_freshness(gp, refresh=False)
    captured = capsys.readouterr()
    assert "unable to verify code drift" in captured.err
    assert "corrupt or unreadable" in captured.err


def test_write_freshness_key_removes_old_sidecar_when_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from graphify.freshness import write_freshness_key

    _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)
    sidecar = gp.parent / FRESHNESS_FILENAME
    assert sidecar.is_file()

    import graphify.freshness as freshness_mod
    real_compute = freshness_mod._compute_git_freshness_state
    monkeypatch.setattr(
        freshness_mod,
        "_compute_git_freshness_state",
        lambda *_a, **_kw: ("unavailable", None, "git timed out"),
    )
    write_freshness_key(gp)
    monkeypatch.setattr(freshness_mod, "_compute_git_freshness_state", real_compute)

    handle_read_freshness(gp, refresh=False)
    captured = capsys.readouterr()
    assert "unable to verify code drift" in captured.err


def test_missing_sidecar_in_git_repo_warns_unavailable(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)
    (gp.parent / FRESHNESS_FILENAME).unlink()

    handle_read_freshness(gp, refresh=False)
    captured = capsys.readouterr()
    assert "unable to verify code drift" in captured.err
    assert "no freshness sidecar found" in captured.err


def test_pre_build_unavailable_marks_unavailable_in_git_repo(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from graphify.freshness import write_freshness_key

    _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)
    write_freshness_key(gp, pre_build_unavailable=True)

    handle_read_freshness(gp, refresh=False)
    captured = capsys.readouterr()
    assert "unable to verify code drift" in captured.err
    assert "pre-build git freshness check unavailable" in captured.err


def test_removed_git_metadata_warns_unavailable(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import shutil
    import stat

    def _force_remove_readonly(func, path, _exc_info):
        import os
        os.chmod(path, stat.S_IWRITE)
        func(path)

    _init_git_repo(tmp_path)
    gp = _build_sample_graph(tmp_path)
    rmtree_kwargs = (
        {"onexc": _force_remove_readonly}
        if sys.version_info >= (3, 12)
        else {"onerror": _force_remove_readonly}
    )
    shutil.rmtree(tmp_path / ".git", **rmtree_kwargs)

    handle_read_freshness(gp, refresh=False)
    captured = capsys.readouterr()
    assert "unable to verify code drift" in captured.err
    assert "git repository metadata removed" in captured.err


def test_to_json_with_out_outside_repo_records_source_repo_root(tmp_path: Path) -> None:
    repo = tmp_path / "src_repo"
    repo.mkdir()
    src = _init_git_repo(repo)
    ext_out = tmp_path / "external_out"
    ext_out.mkdir()
    gp = ext_out / "graph.json"

    G = nx.DiGraph()
    G.add_node("n1", label="greet", source_file="app.py", file_type="code")
    assert to_json(G, {0: ["n1"]}, str(gp), force=True, repo_root=repo)
    assert check_code_drift(gp) == (False, None)

    src.write_text("def greet():\n    return 'outside-out-drift'\n", encoding="utf-8")
    drifted, reason = check_code_drift(gp)
    assert drifted is True
    assert reason is not None and "uncommitted edits" in reason


def test_hidden_graph_filename_gets_freshness_sidecar(tmp_path: Path) -> None:
    src = _init_git_repo(tmp_path)
    out_dir = tmp_path / "graphify-out"
    out_dir.mkdir()
    gp = out_dir / ".mygraph.json"

    G = nx.DiGraph()
    G.add_node("n1", label="greet", source_file="app.py", file_type="code")
    assert to_json(G, {0: ["n1"]}, str(gp), force=True)
    assert check_code_drift(gp) == (False, None)

    src.write_text("def greet():\n    return 'hidden-drift'\n", encoding="utf-8")
    drifted, _ = check_code_drift(gp)
    assert drifted is True


def test_nested_sidecar_like_file_still_triggers_drift(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    G = nx.DiGraph()
    G.add_node("n1", label="greet", source_file="app.py", file_type="code")
    gp = tmp_path / "graph.json"
    assert to_json(G, {0: ["n1"]}, str(gp), force=True)
    assert check_code_drift(gp) == (False, None)

    nested = tmp_path / "sub"
    nested.mkdir()
    (nested / ".graphify_freshness.other.json").write_text("{}", encoding="utf-8")
    drifted, reason = check_code_drift(gp)
    assert drifted is True
    assert reason is not None and "untracked files changed" in reason


def test_include_ignored_detects_gitignored_untracked_file_edits(tmp_path: Path) -> None:
    from graphify.freshness import write_freshness_key

    _init_git_repo(tmp_path)
    (tmp_path / ".gitignore").write_text("ignored.py\n", encoding="utf-8")
    _git(tmp_path, "add", ".gitignore")
    _git(tmp_path, "commit", "-m", "add gitignore")

    ignored = tmp_path / "ignored.py"
    ignored.write_text("x = 1\n", encoding="utf-8")

    out_dir = tmp_path / "graphify-out"
    out_dir.mkdir()
    gp = out_dir / "graph.json"
    G = nx.DiGraph()
    G.add_node("n1", label="greet", source_file="app.py", file_type="code")
    assert to_json(G, {0: ["n1"]}, str(gp), force=True)
    write_freshness_key(gp, repo_root=tmp_path, include_ignored=True)
    assert check_code_drift(gp) == (False, None)

    ignored.write_text("x = 2\n", encoding="utf-8")
    drifted, reason = check_code_drift(gp)
    assert drifted is True
    assert reason is not None and "untracked files changed" in reason
