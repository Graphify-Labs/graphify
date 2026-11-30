"""Native plugins must route every component through their bundled runtime."""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

import pytest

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


def _sync_checkout(root):
    for relative in (".claude-plugin", ".codex-plugin", "hooks", "plugin"):
        shutil.copytree(REPO_ROOT / relative, root / relative)
    (root / "graphify").mkdir()
    for filename in ("cli.py", "install.py", "__main__.py"):
        (root / "graphify" / filename).write_text("if cmd == 'query': pass\n", encoding="utf-8")
    shutil.copy2(REPO_ROOT / "pyproject.toml", root / "pyproject.toml")
    sync_manifests(root=root)
    return root


def _retire_reference(monkeypatch, relative):
    from tools.skillgen import plugin

    artifacts = plugin.render_plugin()
    monkeypatch.setattr(plugin, "render_plugin", lambda: [a for a in artifacts if a.path != relative])


@pytest.mark.parametrize("check", [False, True])
def test_sync_preserves_custom_markdown_without_reporting_drift(tmp_path, check):
    root = _sync_checkout(tmp_path / "repo")
    custom = root / "skills/graphify/personal/nested/notes.md"
    custom.parent.mkdir(parents=True)
    content = b"<!-- Generated from canonical tools/skillgen fragments. -->\n\nPersonal notes\xff"
    custom.write_bytes(content)
    assert sync_manifests(root=root, check=check) == []
    assert custom.read_bytes() == content


@pytest.mark.parametrize("modified", [False, True])
def test_sync_prunes_only_unchanged_obsolete_owned_references(tmp_path, monkeypatch, modified):
    root = _sync_checkout(tmp_path / "repo")
    relative = "skills/graphify/references/claude/posix/hooks.md"
    obsolete = root / relative
    content = obsolete.read_text(encoding="utf-8")
    if modified:
        content += "\nUser additions must survive retirement.\n"
    # Git can check Markdown out with CRLF on Windows.
    obsolete.write_bytes(content.replace("\n", "\r\n").encode("utf-8"))
    _retire_reference(monkeypatch, relative)
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    stale = sync_manifests(root=root, check=True)
    assert (obsolete in stale) is not modified
    assert {p: p.read_bytes() for p in before} == before, "check mode must not write or delete"
    sync_manifests(root=root)
    assert obsolete.exists() is modified
    if modified:
        assert obsolete.read_bytes() == before[obsolete]
    assert sync_manifests(root=root, check=True) == []


@pytest.mark.parametrize("inventory", [None, b"{broken", b"\xff", b"[]",
                                      b'{"schema":2,"files":{}}', b'{"schema":1,"files":[]}'])
def test_sync_without_a_valid_previous_inventory_never_infers_ownership(tmp_path, monkeypatch, inventory):
    root = _sync_checkout(tmp_path / "repo")
    relative = "skills/graphify/references/claude/posix/hooks.md"
    obsolete = root / relative
    original = obsolete.read_bytes()
    registry = root / "plugin/generated-skills.json"
    if inventory is None:
        registry.unlink(missing_ok=True)
    else:
        registry.write_bytes(inventory)
    _retire_reference(monkeypatch, relative)
    sync_manifests(root=root)
    assert obsolete.read_bytes() == original


def test_sync_rejects_unsafe_inventory_paths_and_invalid_digests(tmp_path):
    import hashlib

    root = _sync_checkout(tmp_path / "repo")
    custom = root / "skills/graphify/custom.md"
    outside = tmp_path / "outside.md"
    content = b"Unrelated user content\n"
    custom.write_bytes(content)
    outside.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    files = {"../outside.md": digest, str(outside): digest,
             "skills/graphify/../../../outside.md": digest,
             "skills\\graphify\\custom.md": digest,
             "skills/graphify//custom.md": digest,
             "skills/graphify/bad\0.md": digest,
             "skills/graphify/custom.md": "not-a-sha256"}
    (root / "plugin/generated-skills.json").write_text(json.dumps({"schema": 1, "files": files}))
    sync_manifests(root=root)
    assert custom.read_bytes() == outside.read_bytes() == content


def test_sync_preserves_obsolete_symlinks_and_their_targets(tmp_path, monkeypatch):
    root = _sync_checkout(tmp_path / "repo")
    relative = "skills/graphify/references/claude/posix/hooks.md"
    obsolete = root / relative
    content = obsolete.read_bytes()
    outside = tmp_path / "outside.md"
    outside.write_bytes(content)
    obsolete.unlink()
    try:
        obsolete.symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"Symlinks unavailable: {exc}")
    _retire_reference(monkeypatch, relative)
    sync_manifests(root=root)
    assert obsolete.is_symlink()
    assert outside.read_bytes() == content


def test_sync_refuses_linked_current_outputs_before_any_write(tmp_path):
    root = _sync_checkout(tmp_path / "repo")
    target = root / "skills/graphify/SKILL.md"
    target.unlink()
    outside = tmp_path / "outside.md"
    outside.write_text("User content\n")
    try:
        target.symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"Symlinks unavailable: {exc}")
    before = (root / "plugin/runtime.json").read_bytes()
    with pytest.raises(ValueError, match="linked"):
        sync_manifests(version="9.9.9", root=root)
    assert (root / "plugin/runtime.json").read_bytes() == before
    assert outside.read_text() == "User content\n"


def test_sync_preserves_obsolete_files_behind_directory_aliases(tmp_path):
    import hashlib

    root = _sync_checkout(tmp_path / "repo")
    directory = root / "skills/graphify/retired"
    directory.mkdir()
    obsolete = directory / "old.md"
    content = b"Old generated content\n"
    obsolete.write_bytes(content)
    registry = root / "plugin/generated-skills.json"
    inventory = json.loads(registry.read_text())
    inventory["files"][obsolete.relative_to(root).as_posix()] = hashlib.sha256(content).hexdigest()
    registry.write_text(json.dumps(inventory))
    archive = root / "archive"
    directory.rename(archive)
    try:
        directory.symlink_to(archive, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Directory symlinks unavailable: {exc}")
    sync_manifests(root=root)
    assert directory.is_symlink()
    assert (archive / "old.md").read_bytes() == content


def test_sync_retains_previous_ownership_when_cleanup_fails(tmp_path, monkeypatch):
    root = _sync_checkout(tmp_path / "repo")
    relative = "skills/graphify/references/claude/posix/hooks.md"
    obsolete = root / relative
    registry = root / "plugin/generated-skills.json"
    original_inventory = registry.read_bytes()
    _retire_reference(monkeypatch, relative)
    original_unlink = Path.unlink

    def deny_obsolete(path, *args, **kwargs):
        if path == obsolete:
            raise PermissionError("Simulated cleanup failure")
        return original_unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", deny_obsolete)
        with pytest.raises(PermissionError, match="cleanup failure"):
            sync_manifests(root=root)
    assert registry.read_bytes() == original_inventory
    assert obsolete.is_file()
    sync_manifests(root=root)
    assert not obsolete.exists()


def test_capability_inventory_accepts_no_optional_dependencies(tmp_path):
    (tmp_path / "graphify").mkdir()
    for filename in ("cli.py", "install.py", "__main__.py"):
        (tmp_path / "graphify" / filename).write_text("if cmd == 'query': pass\n")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "1.0.0"\n')
    assert capability_inventory(tmp_path)["optional_extras"] == []
