"""Managed runtimes must never depend on a legacy Graphify installation."""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def runtime_module():
    assert importlib.util.find_spec("graphify.plugin_runtime") is not None, (
        "The plugin has no managed runtime; it still relies on external uvx/Graphify"
    )
    return importlib.import_module("graphify.plugin_runtime")


@pytest.fixture
def plugin_source(tmp_path):
    root = tmp_path / "plugin source with spaces á"
    (root / "graphify").mkdir(parents=True)
    (root / "plugin").mkdir()
    (root / "graphify" / "__init__.py").write_text("", encoding="utf-8")
    (root / "graphify" / "example.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "README.md").write_text("Fixture package\n", encoding="utf-8")
    (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(
        '[project]\nname="graphifyy"\nversion="1.2.3"\n'
        '[project.optional-dependencies]\n'
        'mcp=["mcp"]\nsql=["tree-sitter-sql"]\npdf=["pypdf"]\n'
        'watch=["watchdog"]\nall=["mcp", "tree-sitter-sql", "pypdf", "watchdog"]\n',
        encoding="utf-8",
    )
    (root / "plugin" / "runtime.json").write_text(json.dumps({
        "schema": 1, "version": "1.2.3", "python": "3.12.14",
        "uv_version": "0.13.9", "default_profiles": ["core"],
        "profiles": {"core": ["mcp", "sql"], "documents": ["pdf"], "watch": ["watch"]},
    }), encoding="utf-8")
    return root


def make_manager(root, tmp_path, runner=None):
    module = runtime_module()
    return module.RuntimeManager(
        root, tmp_path / "durable data á", tmp_path / "private uv", runner=runner
    )


def installer(command, *, env, **kwargs):
    """Model uv's filesystem contract without a network dependency."""
    target = Path(env["UV_PROJECT_ENVIRONMENT"])
    executable = target / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    executable.parent.mkdir(parents=True, exist_ok=True)
    executable.write_bytes(Path(sys.executable).read_bytes())
    executable.chmod(0o755)
    return subprocess.CompletedProcess(command, 0)


def test_every_extra_is_available_without_an_ambient_install(plugin_source, tmp_path):
    manager = make_manager(plugin_source, tmp_path)
    assert manager.extras_for(["all"]) == ("mcp", "pdf", "sql", "watch")
    assert manager.extras_for(["documents"]) == ("mcp", "pdf", "sql")
    assert manager.extras_for(["pdf"]) == ("mcp", "pdf", "sql")
    with pytest.raises(ValueError, match="Unknown"):
        manager.extras_for(["../outside"])


def test_runtime_identity_changes_when_bundled_source_changes(plugin_source, tmp_path):
    manager = make_manager(plugin_source, tmp_path)
    original = manager.source_id()
    (plugin_source / "graphify" / "example.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert manager.source_id() != original


def test_prepared_runtime_survives_plugin_source_removal(plugin_source, tmp_path):
    manager = make_manager(plugin_source, tmp_path, installer)
    runtime = manager.prepare(["core"])
    assert runtime.python.is_file()
    assert runtime.root.is_relative_to(manager.home)
    assert runtime.source.is_relative_to(manager.home)
    assert runtime.source != plugin_source
    assert json.loads(manager.state_path.read_text())["active"] == runtime.identity
    import shutil
    shutil.rmtree(plugin_source)
    assert (runtime.source / "graphify" / "example.py").read_text() == "VALUE = 1\n"
    assert manager.command("cli", ["query", "space; $(bad)"], runtime) == [
        str(runtime.python), "-m", "graphify", "query", "space; $(bad)"
    ]


def test_failed_profile_install_keeps_previous_runtime_and_preferences(plugin_source, tmp_path):
    manager = make_manager(plugin_source, tmp_path, installer)
    active = manager.prepare(["core"])
    before = manager.state_path.read_bytes()

    def fails(command, **kwargs):
        raise subprocess.CalledProcessError(1, command)

    manager.runner = fails
    with pytest.raises(subprocess.CalledProcessError):
        manager.prepare(["documents"])
    assert manager.state_path.read_bytes() == before
    assert active.python.is_file()


def test_profiles_accumulate_and_mcp_uses_the_same_python(plugin_source, tmp_path):
    manager = make_manager(plugin_source, tmp_path, installer)
    manager.prepare(["documents"])
    runtime = manager.prepare(["watch"])
    assert runtime.extras == ("mcp", "pdf", "sql", "watch")
    assert manager.command("mcp", ["--graph", "custom/graph.json"], runtime) == [
        str(runtime.python), "-m", "graphify.plugin_runtime", "_mcp",
        "--graph", "custom/graph.json",
    ]


def test_child_environment_preserves_settings_but_excludes_foreign_python(
    plugin_source, tmp_path, monkeypatch,
):
    monkeypatch.setenv("PYTHONPATH", "/old/graphify")
    monkeypatch.setenv("PYTHONHOME", "/old/python")
    monkeypatch.setenv("GRAPHIFY_OUT", "custom graph")
    monkeypatch.setenv("EXAMPLE_API_KEY", "must-not-be-logged")
    manager = make_manager(plugin_source, tmp_path, installer)
    runtime = manager.prepare(["core"])
    project = tmp_path / "project with spaces"
    project.mkdir()
    env = manager.child_env(runtime, project)
    assert "PYTHONPATH" not in env and "PYTHONHOME" not in env
    assert env["GRAPHIFY_OUT"] == "custom graph"
    assert env["EXAMPLE_API_KEY"] == "must-not-be-logged"
    assert env["GRAPHIFY_PLUGIN_PROJECT"] == str(project)
    assert env["GRAPHIFY_PLUGIN_HOME"] == str(manager.home)
    assert env["PATH"].split(os.pathsep)[0] == str(runtime.python.parent)


def test_unowned_directory_cannot_be_used_as_runtime_home(plugin_source, tmp_path):
    module = runtime_module()
    with pytest.raises(ValueError, match="outside"):
        module.RuntimeManager(plugin_source, plugin_source / "state", tmp_path / "uv")


def test_existing_unowned_home_is_never_claimed(plugin_source, tmp_path):
    manager = make_manager(plugin_source, tmp_path, installer)
    existing = manager.home / "bin" / "graphify"
    existing.parent.mkdir(parents=True)
    existing.write_text("unrelated executable", encoding="utf-8")
    with pytest.raises(ValueError, match="ownership"):
        manager.prepare(["core"])
    assert existing.read_text() == "unrelated executable"


def test_rollback_retains_latest_source_for_future_update(plugin_source, tmp_path):
    manager = make_manager(plugin_source, tmp_path, installer)
    old = manager.prepare(["core"])
    (plugin_source / "graphify" / "example.py").write_text("VALUE = 2\n", encoding="utf-8")
    new = manager.prepare(["core"])
    manager.rollback()
    state = manager.state()
    assert state["active"] == old.identity
    latest = manager.home / "sources" / state["latest_source"]
    assert latest == new.source
    current = runtime_module().RuntimeManager(latest, manager.home, manager.uv, runner=installer)
    assert current.prepare(update=True).identity == new.identity


def test_explicit_project_controls_child_cwd(plugin_source, tmp_path, monkeypatch):
    module = runtime_module()
    manager = make_manager(plugin_source, tmp_path, installer)
    runtime = manager.prepare(["core"])
    project = tmp_path / "second project"
    project.mkdir()
    calls = []
    monkeypatch.setattr(module.RuntimeManager, "prepare", lambda *args, **kwargs: runtime)
    monkeypatch.setattr(module.subprocess, "call", lambda command, **kwargs: calls.append((command, kwargs)) or 0)
    assert module.main(["--root", str(plugin_source), "--home", str(manager.home),
                        "--project", str(project), "cli", "update", "."]) == 0
    assert calls[0][1]["cwd"] == project
    assert calls[0][1]["env"]["GRAPHIFY_PLUGIN_PROJECT"] == str(project)


def test_disable_without_install_is_idempotent_and_never_installs_software(plugin_source, tmp_path):
    module = runtime_module()
    def unexpected_install(*args, **kwargs):
        pytest.fail("Disabling an unused plugin must not install a runtime")
    manager = make_manager(plugin_source, tmp_path, unexpected_install)
    assert module.manage(manager, ["disable"], tmp_path) == 0
    assert module.manage(manager, ["disable"], tmp_path) == 0
    assert module.manage(manager, ["uninstall"], tmp_path) == 0
    assert manager.state()["disabled"] is True


def test_disable_already_prepared_runtime_does_not_try_to_reenable_it(plugin_source, tmp_path, monkeypatch):
    module = runtime_module()
    manager = make_manager(plugin_source, tmp_path, installer)
    manager.prepare(["core"])
    state = manager.state()
    state["disabled"] = True
    module.write_json(manager.state_path, state)
    calls = []
    monkeypatch.setattr(module.subprocess, "call", lambda command, **kwargs: calls.append(command) or 0)
    assert module.manage(manager, ["disable"], tmp_path) == 0
    assert module.manage(manager, ["uninstall"], tmp_path) == 0
    assert manager.state()["disabled"] is True
    assert len(calls) == 2
