"""Native plugins must route every component through their bundled runtime."""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.sync_plugin_manifests import capability_inventory, read_package_version, sync_manifests


def read(relative):
    return json.loads((REPO_ROOT / relative).read_text(encoding="utf-8"))


def test_plugin_manifests_use_bundled_runtime_and_one_package_version():
    version = read_package_version()
    marketplace = read(".claude-plugin/marketplace.json")
    assert marketplace["metadata"]["version"] == version
    assert marketplace["plugins"][0]["version"] == version
    for path in ("plugin.json", ".claude-plugin/plugin.json", ".codex-plugin/plugin.json", "plugin/runtime.json"):
        assert read(path)["version"] == version
    claude = read(".claude-plugin/plugin.json")["mcpServers"]["graphify"]
    assert claude["command"] == "${CLAUDE_PLUGIN_ROOT}/bin/graphify-plugin"
    assert claude["args"] == ["mcp"]
    portable = read("mcp.json")["mcpServers"]["graphify"]
    assert portable["command"] == "./bin/graphify-plugin"
    assert portable["args"] == ["mcp"]
    assert (REPO_ROOT / "bin/graphify-plugin").is_file()
    assert (REPO_ROOT / "bin/graphify-plugin.exe").read_bytes().startswith(b"MZ")
    codex = read(".codex-plugin/plugin.json")
    assert codex["hooks"] == "./hooks/codex.json"
    assert "GRAPHIFY_OUT" in codex["mcpServers"]["graphify"]["env_vars"]
    assert "GRAPHIFY_PLUGIN_PROJECT" in codex["mcpServers"]["graphify"]["env_vars"]


def test_client_hooks_use_shell_safe_managed_entry_points():
    claude = read("hooks/hooks.json")["hooks"]
    matchers = {entry["matcher"] for entry in claude["PreToolUse"]}
    assert matchers == {"Bash|Grep", "Read|Glob"}
    for entries in claude.values():
        for entry in entries:
            hook = entry["hooks"][0]
            assert hook["command"] == "${CLAUDE_PLUGIN_ROOT}/bin/graphify-plugin"
            assert hook["args"][:2] == ["cli", "hook-guard"]
    codex = read("hooks/codex.json")["hooks"]
    assert [entry["matcher"] for entry in codex["PreToolUse"]] == ["Bash"]
    hook = codex["PreToolUse"][0]["hooks"][0]
    assert '"${PLUGIN_ROOT}/bin/graphify-plugin"' in hook["command"]
    assert '"$env:PLUGIN_ROOT/bin/graphify-plugin.exe"' in hook["commandWindows"]
    assert hook["command"].endswith("cli hook-guard search")


def test_generated_skills_cover_both_clients_and_shells_without_manual_installs():
    entry = (REPO_ROOT / "skills/graphify/SKILL.md").read_text(encoding="utf-8")
    assert entry.startswith("---\n")
    assert "project_path" in entry
    for client in ("claude", "codex"):
        for shell in ("posix", "powershell"):
            folder = REPO_ROOT / "skills/graphify/references" / client / shell
            assert (folder / "workflow.md").exists()
            for path in folder.glob("*.md"):
                text = path.read_text(encoding="utf-8")
                assert not re.search(r"(?:uv tool install|pip install|which graphify)", text), path
                assert '$(cat graphify-out/.graphify_python)' not in text, path
                if shell == "powershell":
                    assert "```bash" not in text, path
            workflow = (folder / "workflow.md").read_text(encoding="utf-8")
            assert "graphify-plugin" in workflow
            assert ("spawn_agent" in workflow) == (client == "codex")


def test_plugin_subcommands_do_not_require_legacy_interpreter_pins():
    from tools.skillgen.plugin import render_plugin

    workflows = [artifact for artifact in render_plugin() if artifact.path.endswith("/workflow.md")]
    assert len(workflows) == 4
    for artifact in workflows:
        assert "## Managed runtime for subcommands" in artifact.content, artifact.path
        assert "re-resolve the interpreter" not in artifact.content, artifact.path
        assert "check that `.graphify_python` exists" not in artifact.content, artifact.path
        assert "Run the managed launcher directly; it provisions its own interpreter." in artifact.content


def test_plugin_hooks_keep_canonical_behavior_and_managed_install_commands():
    from tools.skillgen.plugin import render_plugin

    canonical = (REPO_ROOT / "tools/skillgen/fragments/references/shared/hooks.md").read_text(encoding="utf-8")
    freshness = canonical[canonical.index("## Source-read freshness"):].strip()
    artifacts = {artifact.path: artifact.content for artifact in render_plugin()}
    for client, filename in (("claude", "CLAUDE.md"), ("codex", "AGENTS.md")):
        for shell in ("posix", "powershell"):
            path = f"skills/graphify/references/{client}/{shell}/hooks.md"
            text = artifacts[path]
            assert freshness in text, path
            assert "Doc/image changes are ignored by the hook" in text, path
            assert "If a post-commit hook already exists, graphify appends to it rather than replacing it." in text, path
            assert f"native {filename} integration" in text, path
            prefix = ("& '<PLUGIN_ROOT>/bin/graphify-plugin.exe'" if shell == "powershell"
                      else '"<PLUGIN_ROOT>/bin/graphify-plugin"')
            for arguments in ("enable git", "disable git",
                              f"enable instructions --client {client}",
                              f"disable instructions --client {client}"):
                assert f"{prefix} manage integrations {arguments}" in text, path
            assert f"{prefix} cli hook status" in text, path
            assert "cli hook install" not in text, path
            assert "cli claude install" not in text, path
            assert "../lifecycle.md" in text, path


def test_capability_inventory_and_generated_files_do_not_drift():
    inventory = read("plugin/capabilities.json")
    assert inventory == capability_inventory(REPO_ROOT)
    assert {"install", "uninstall", "claude", "codex", "extract", "query"} <= set(inventory["cli_commands"])
    assert "graphify-mcp" in inventory["console_scripts"]
    assert "graphify.serve" in inventory["python_module_entry_points"]
    assert {"graphify.ingest", "graphify.transcribe"} <= set(inventory["python_package_modules"])
    assert sync_manifests(check=True) == []


def test_sync_bumps_every_plugin_version_without_repinning_a_pypi_release(tmp_path):
    for relative in (".claude-plugin", ".codex-plugin", "hooks", "plugin"):
        shutil.copytree(REPO_ROOT / relative, tmp_path / relative)
    shutil.copytree(REPO_ROOT / "graphify", tmp_path / "graphify", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copy2(REPO_ROOT / "pyproject.toml", tmp_path / "pyproject.toml")
    sync_manifests(version="9.9.9", root=tmp_path)
    for path in ("plugin.json", ".claude-plugin/plugin.json", ".codex-plugin/plugin.json", "plugin/runtime.json"):
        assert json.loads((tmp_path / path).read_text())["version"] == "9.9.9"
    assert "uvx" not in (tmp_path / ".claude-plugin/plugin.json").read_text()
    assert (tmp_path / "skills/graphify/references/codex/powershell/workflow.md").exists()
