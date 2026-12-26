"""Persistent per-project output outside the Git working tree (#4063)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from graphify import paths


def _git_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / ".git").mkdir()
    return path


def test_persistent_graph_survives_worktree_cleanup(tmp_path, monkeypatch):
    repo = _git_repo(tmp_path / "workspace" / "repo")
    home = tmp_path / "external-store"
    monkeypatch.chdir(repo)
    monkeypatch.delenv("GRAPHIFY_OUT", raising=False)
    monkeypatch.setenv("GRAPHIFY_HOME", str(home))

    out = Path(paths._out_from_env())
    assert out.parent.parent == home / "projects"
    assert out.name == "graphify-out"
    assert not out.is_relative_to(repo)

    out.mkdir(parents=True)
    (out / "graph.json").write_text('{"nodes":[]}', encoding="utf-8")
    (out / "cache").mkdir()
    (out / "cache" / "entry").write_text("cached", encoding="utf-8")
    # Run a real git clean, not just a simulated deletion.
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    local_out = repo / "graphify-out"
    local_out.mkdir()
    (local_out / "graph.json").write_text("not persistent", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repo), "clean", "-fdx"],
        check=True,
        capture_output=True,
    )
    assert not local_out.exists()
    assert Path(paths._out_from_env()) == out
    assert (out / "graph.json").exists()
    assert (out / "cache" / "entry").read_text(encoding="utf-8") == "cached"


def test_same_name_repositories_have_separate_stores(tmp_path, monkeypatch):
    first = _git_repo(tmp_path / "alpha" / "repo")
    second = _git_repo(tmp_path / "beta" / "repo")
    monkeypatch.delenv("GRAPHIFY_OUT", raising=False)
    monkeypatch.setenv("GRAPHIFY_HOME", str(tmp_path / "store"))

    monkeypatch.chdir(first)
    first_out = paths._out_from_env()
    monkeypatch.chdir(second)
    assert paths._out_from_env() != first_out
    monkeypatch.chdir(first)
    assert paths._out_from_env() == first_out


def test_git_subfolder_and_git_worktree_marker_use_same_store(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").write_text("gitdir: /some/worktree/metadata", encoding="utf-8")
    subfolder = repo / "nested" / "src"
    subfolder.mkdir(parents=True)
    monkeypatch.setenv("GRAPHIFY_HOME", str(tmp_path / "store"))
    monkeypatch.delenv("GRAPHIFY_OUT", raising=False)

    monkeypatch.chdir(repo)
    out = paths._out_from_env()
    monkeypatch.chdir(subfolder)
    assert paths._out_from_env() == out


def test_existing_override_takes_priority_and_default_is_unchanged(tmp_path, monkeypatch):
    repo = _git_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    monkeypatch.setenv("GRAPHIFY_HOME", str(tmp_path / "store"))
    monkeypatch.setenv("GRAPHIFY_OUT", str(tmp_path / "manual"))
    assert paths._out_from_env() == str(tmp_path / "manual")
    monkeypatch.delenv("GRAPHIFY_OUT")
    monkeypatch.delenv("GRAPHIFY_HOME")
    assert paths._out_from_env() == "graphify-out"


def test_home_inside_repo_is_rejected(tmp_path, monkeypatch, capsys):
    repo = _git_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    monkeypatch.delenv("GRAPHIFY_OUT", raising=False)
    monkeypatch.setenv("GRAPHIFY_HOME", str(repo / "cache"))
    assert paths._out_from_env() == "graphify-out"
    assert "outside the repository" in capsys.readouterr().err


def test_external_graph_uses_persisted_source_root(tmp_path, monkeypatch):
    from graphify import watch

    repo = _git_repo(tmp_path / "repo")
    home = tmp_path / "store"
    monkeypatch.chdir(repo)
    monkeypatch.delenv("GRAPHIFY_OUT", raising=False)
    monkeypatch.setenv("GRAPHIFY_HOME", str(home))
    out = Path(paths._out_from_env())
    out.mkdir(parents=True)
    graph = out / "graph.json"
    graph.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(paths, "GRAPHIFY_OUT", str(out))
    monkeypatch.setattr(watch, "_GRAPHIFY_OUT", str(out))

    # Use the same marker writer as a real update rather than faking its value.
    marker = out / ".graphify_root"
    marker.write_text(watch._graphify_root_marker_value(Path(".")), encoding="utf-8")
    assert marker.read_text(encoding="utf-8") == str(repo.resolve())
    assert paths.graph_root_for(graph) == repo.resolve()

    marker.write_text("not-an-absolute-path", encoding="utf-8")
    assert paths.graph_root_for(graph) == out
    marker.unlink()
    assert paths.graph_root_for(graph) == out


def _run(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    code_root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(code_root), "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, "-m", "graphify", *args],
        cwd=cwd, env=env, text=True, encoding="utf-8", capture_output=True,
    )


def test_subfolder_scan_does_not_replace_project_graph(tmp_path, monkeypatch):
    repo = _git_repo(tmp_path / "repo")
    pkg = repo / "pkg"
    pkg.mkdir()
    (pkg / "a.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    (repo / "main.py").write_text(
        "from pkg.a import helper\n\ndef main():\n    return helper()\n", encoding="utf-8"
    )
    monkeypatch.chdir(repo)
    monkeypatch.delenv("GRAPHIFY_OUT", raising=False)
    monkeypatch.setenv("GRAPHIFY_HOME", str(tmp_path / "store"))
    graph = Path(paths._out_from_env()) / "graph.json"

    built = _run(repo, "extract", ".", "--code-only")
    assert built.returncode == 0, built.stderr
    before = graph.read_bytes()

    for args in (("update", "."), ("extract", ".", "--code-only")):
        refused = _run(pkg, *args)
        assert refused.returncode == 1
        assert "would replace it" in refused.stderr
        assert graph.read_bytes() == before

    # The saved root is still usable from the subfolder, with and without a path.
    assert _run(pkg, "update").returncode == 0
    assert _run(pkg, "update", str(repo)).returncode == 0
    # An absolute seed needs the real source root, not the external store.
    affected = _run(pkg, "affected", str(pkg / "a.py"))
    assert affected.returncode == 0, affected.stderr
    assert "main.py" in affected.stdout


def test_imported_default_output_is_external(tmp_path, monkeypatch):
    repo = _git_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    monkeypatch.delenv("GRAPHIFY_OUT", raising=False)
    monkeypatch.setenv("GRAPHIFY_HOME", str(tmp_path / "store"))
    env = dict(os.environ)
    code_root = Path(__file__).resolve().parents[1]
    env["PYTHONPATH"] = str(code_root) + os.pathsep + env.get("PYTHONPATH", "")
    run = subprocess.run(
        [sys.executable, "-c", "from graphify.paths import GRAPHIFY_OUT; print(GRAPHIFY_OUT)"],
        cwd=repo, env=env, text=True, capture_output=True, check=True,
    )

    assert Path(run.stdout.strip()) == Path(paths._out_from_env())
