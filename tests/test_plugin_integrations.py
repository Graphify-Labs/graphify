"""Owned integrations preserve unrelated content and do not follow stale PIDs."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest


def integration_module():
    assert importlib.util.find_spec("graphify.plugin_integrations") is not None
    from graphify import plugin_integrations
    return plugin_integrations


def test_owned_instruction_block_is_idempotent_and_removable(tmp_path):
    module = integration_module()
    path = tmp_path / "AGENTS.md"
    path.write_text("# My project\n\nKeep this instruction.\n", encoding="utf-8")
    module.update_instruction_block(path, "Use the managed command.")
    first = path.read_text()
    module.update_instruction_block(path, "Use the managed command.")
    assert path.read_text() == first
    path.write_text(first + "\nNew unrelated instruction.\n", encoding="utf-8")
    module.update_instruction_block(path, None)
    assert "Keep this instruction." in path.read_text()
    assert "New unrelated instruction." in path.read_text()
    assert "Use the managed command." not in path.read_text()


def test_instruction_update_refuses_an_unclosed_owned_block(tmp_path):
    module = integration_module()
    path = tmp_path / "CLAUDE.md"
    text = "User text\n" + module.BEGIN + "\nManual edit\n"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="marker"):
        module.update_instruction_block(path, "Replacement")
    assert path.read_text() == text


def test_migration_inventory_never_exposes_credentials(tmp_path, monkeypatch):
    module = integration_module()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    config = project / ".mcp.json"
    config.write_text(json.dumps({"mcpServers": {
        "graphify": {"command": "graphify-mcp", "env": {"API_KEY": "sensitive"}},
        "other": {"command": "different"},
    }}), encoding="utf-8")
    inventory = module.migration_inventory(project)
    serialized = json.dumps(inventory)
    assert "graphify" in serialized
    assert "sensitive" not in serialized and "API_KEY" not in serialized
    assert config.read_text().count("sensitive") == 1


@pytest.mark.parametrize("data, section, reason", [
    (None, "hooks", "JSON root must be an object"),
    (["private-config-value"], "hooks", "JSON root must be an object"),
    ({"mcpServers": ["private-config-value"]}, "mcp", "mcpServers must be an object"),
    ({"mcpServers": {"broken": None}}, "mcp", "MCP server entry must be an object"),
    ({"hooks": ["private-config-value"]}, "hooks", "hooks must be an object"),
    ({"hooks": {"PreToolUse": None}}, "hooks", "Hook event entries must be an array"),
    ({"hooks": {"PreToolUse": [None]}}, "hooks", "Hook entry must be an object"),
    ({"hooks": {"PreToolUse": [{"hooks": None}]}}, "hooks", "Hook commands must be an array"),
    ({"hooks": {"PreToolUse": [{"hooks": [None]}]}}, "hooks", "Hook command must be an object"),
    ({"hooks": {"PreToolUse": [{"hooks": [{"command": ["private-config-value"]}]}]}},
     "hooks", "Hook command value must be a string"),
])
def test_migration_status_reports_invalid_shapes_without_crashing_or_mutating(
    data, section, reason, tmp_path, monkeypatch, capsys,
):
    module = integration_module()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(module.shutil, "which", lambda name: None)
    project = tmp_path / "project"
    project.mkdir()
    config = project / ".mcp.json"
    config.write_text(json.dumps(data), encoding="utf-8")
    sibling = project / ".claude" / "settings.json"
    sibling.parent.mkdir()
    sibling.write_text(json.dumps({"mcpServers": {"valid": {"command": "graphify-mcp"}}}),
                       encoding="utf-8")
    before = {path: path.read_bytes() for path in (config, sibling)}
    home = tmp_path / "runtime"
    monkeypatch.setenv("GRAPHIFY_PLUGIN_HOME", str(home))
    monkeypatch.setenv("GRAPHIFY_PLUGIN_PROJECT", str(project))

    assert module.main(["migration", "status"]) == 0
    captured = capsys.readouterr()
    inventory = json.loads(captured.out)
    assert any(entry.get("path") == str(config) and entry.get("review") == reason
               for entry in inventory[section])
    assert {"path": str(sibling), "server": "valid"} in inventory["mcp"]
    assert "private-config-value" not in captured.out + captured.err
    assert {path: path.read_bytes() for path in before} == before
    assert not home.exists()


def test_migration_inventory_keeps_valid_siblings_inside_malformed_sections(tmp_path, monkeypatch):
    module = integration_module()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(module.shutil, "which", lambda name: None)
    project = tmp_path / "project"
    project.mkdir()
    config = project / ".mcp.json"
    data = {
        "mcpServers": {"broken": None, "valid": {"command": "graphify-mcp",
                                                "env": {"API_KEY": "private-config-value"}}},
        "hooks": {"BrokenEvent": None, "PreToolUse": [None, {"hooks": [
            None, {"command": ["private-config-value"]},
            {"command": "graphify hook-guard search"},
        ]}]},
    }
    config.write_text(json.dumps(data), encoding="utf-8")
    before = config.read_bytes()

    inventory = module.migration_inventory(project)

    assert {"path": str(config), "server": "valid"} in inventory["mcp"]
    assert {"path": str(config), "event": "PreToolUse", "entry": 1} in inventory["hooks"]
    assert sum("review" in item for item in inventory["hooks"]) == 4
    assert "private-config-value" not in json.dumps(inventory)
    assert config.read_bytes() == before


def test_migration_removes_only_explicit_graphify_entry_and_keeps_backup(tmp_path):
    module = integration_module()
    config = tmp_path / ".mcp.json"
    data = {"mcpServers": {"graphify": {"command": "graphify-mcp"},
                           "other": {"command": "unrelated"}}, "unrelated": 1}
    config.write_text(json.dumps(data), encoding="utf-8")
    backup = module.remove_legacy_mcp(config, "graphify")
    assert json.loads(backup.read_text()) == data
    assert json.loads(config.read_text()) == {"mcpServers": {"other": {"command": "unrelated"}}, "unrelated": 1}


def test_watch_stop_requests_owned_lease_instead_of_killing_pid(tmp_path, monkeypatch):
    module = integration_module()
    home = tmp_path / "runtime"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    lease = home / "watch" / "abc.json"
    lease.parent.mkdir()
    lease.write_text(json.dumps({"run": True, "pid": os.getpid(), "token": "owned", "project": str(project)}))
    registry = {str(project): {"watch": str(lease)}}
    monkeypatch.setattr(os, "kill", lambda *args: pytest.fail("Do not signal a PID from a stale file"))
    module.stop_watch(home, project, registry)
    assert json.loads(lease.read_text())["run"] is False


def test_legacy_detection_does_not_mistake_prose_or_project_args_for_ownership():
    module = integration_module()
    assert not module._is_legacy_hook("echo status: graphify hook-guard disabled")
    assert not module._is_graphify_server({"command": "python", "args": ["-m", "myserver", "--project", "graphify"]})
    assert module._is_legacy_hook("uvx --from 'graphifyy[sql,mcp]==0.9.123' graphify hook-guard search")
    assert module._is_graphify_server({"command": "/private/python", "args": ["-m", "graphify.serve"]})
