"""Scope regression tests for the uninstall API trap (issue #2215).

`X_uninstall(project_dir)` used to delete the USER-GLOBAL skill tree because
`_platform_skill_destination` honors ``project_dir`` only when ``project=True``.
These tests pin the fixed contract:

- bare call            -> global skill removed (CLI behavior unchanged)
- fn(pd)               -> project-scoped, global untouched (trap closed)
- fn(pd, project=True) -> project only
- fn(pd, remove_user_skill=True) -> global removed, project tree untouched
- `graphify uninstall --project` for codebuddy no longer nukes the global skill
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.install import (
    _project_uninstall,
    claude_uninstall,
    codebuddy_uninstall,
    gemini_uninstall,
)

PLATFORMS = [
    pytest.param(claude_uninstall, "claude", ".claude", id="claude"),
    pytest.param(gemini_uninstall, "gemini", ".gemini", id="gemini"),
    pytest.param(codebuddy_uninstall, "codebuddy", ".codebuddy", id="codebuddy"),
]


def _plant_skill_tree(root: Path, dot_dir: str) -> Path:
    """Create <root>/<dot_dir>/skills/graphify/{SKILL.md, references/x.md, .graphify_version}."""
    skill_dir = root / dot_dir / "skills" / "graphify"
    (skill_dir / "references").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# graphify skill\n", encoding="utf-8")
    (skill_dir / "references" / "x.md").write_text("ref\n", encoding="utf-8")
    (skill_dir / ".graphify_version").write_text("0.0.0-test", encoding="utf-8")
    return skill_dir


@pytest.mark.parametrize("uninstall_fn,platform,dot_dir", PLATFORMS)
def test_project_dir_call_never_touches_global(uninstall_fn, platform, dot_dir, tmp_path):
    """fn(project_dir) removes only the project skill tree (#2215 trap closed)."""
    global_tree = _plant_skill_tree(Path.home(), dot_dir)
    proj_dir = tmp_path / "proj"
    project_tree = _plant_skill_tree(proj_dir, dot_dir)

    uninstall_fn(proj_dir)

    assert (global_tree / "SKILL.md").exists(), "global skill deleted by project-scoped uninstall"
    assert (global_tree / "references" / "x.md").exists()
    assert (global_tree / ".graphify_version").exists()
    assert not (project_tree / "SKILL.md").exists()
    assert not project_tree.exists()


@pytest.mark.parametrize("uninstall_fn,platform,dot_dir", PLATFORMS)
def test_bare_call_still_removes_global(uninstall_fn, platform, dot_dir, tmp_path, monkeypatch):
    """fn() with no args keeps the historical CLI behavior: global skill removed."""
    global_tree = _plant_skill_tree(Path.home(), dot_dir)
    cwd = tmp_path / "empty-cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)

    uninstall_fn()

    assert not (global_tree / "SKILL.md").exists()
    assert not global_tree.exists()


@pytest.mark.parametrize("uninstall_fn,platform,dot_dir", PLATFORMS)
def test_remove_user_skill_opt_in_with_project_dir(uninstall_fn, platform, dot_dir, tmp_path):
    """fn(pd, remove_user_skill=True) removes the global skill, leaves the project tree."""
    global_tree = _plant_skill_tree(Path.home(), dot_dir)
    proj_dir = tmp_path / "proj"
    project_tree = _plant_skill_tree(proj_dir, dot_dir)

    uninstall_fn(proj_dir, remove_user_skill=True)

    assert not (global_tree / "SKILL.md").exists()
    assert not global_tree.exists()
    assert (project_tree / "SKILL.md").exists()
    assert (project_tree / "references" / "x.md").exists()


@pytest.mark.parametrize("uninstall_fn,platform,dot_dir", PLATFORMS)
def test_project_true_removes_only_project_tree(uninstall_fn, platform, dot_dir, tmp_path):
    """fn(pd, project=True) removes only the project skill tree."""
    global_tree = _plant_skill_tree(Path.home(), dot_dir)
    proj_dir = tmp_path / "proj"
    project_tree = _plant_skill_tree(proj_dir, dot_dir)

    uninstall_fn(proj_dir, project=True)

    assert (global_tree / "SKILL.md").exists()
    assert not (project_tree / "SKILL.md").exists()
    assert not project_tree.exists()


def test_project_uninstall_codebuddy_spares_global(tmp_path):
    """`graphify uninstall --project` (codebuddy branch) must not delete ~/.codebuddy (#2215)."""
    global_tree = _plant_skill_tree(Path.home(), ".codebuddy")
    proj_dir = tmp_path / "proj"
    project_tree = _plant_skill_tree(proj_dir, ".codebuddy")

    _project_uninstall("codebuddy", proj_dir)

    assert (global_tree / "SKILL.md").exists(), "CLI --project uninstall deleted the global codebuddy skill"
    assert (global_tree / ".graphify_version").exists()
    assert not (project_tree / "SKILL.md").exists()
    assert not project_tree.exists()


import pytest as _pytest_posix


@_pytest_posix.fixture(autouse=True)
def _posix_skill_layout(monkeypatch):
    """hermes installs to a different directory on Windows; these tests
    assert the POSIX layout, so pin it."""
    monkeypatch.setattr("platform.system", lambda: "Linux")


def test_windows_gemini_install_and_uninstall_leave_the_agents_skill(tmp_path, monkeypatch, capsys):
    """On Windows gemini used to install into ~/.agents/skills, the `agents`
    platform's dir, so a gemini uninstall deleted the agents skill (#2800)."""
    from graphify.install import gemini_install

    monkeypatch.setattr("platform.system", lambda: "Windows")
    agents_tree = _plant_skill_tree(Path.home(), ".agents")
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    monkeypatch.chdir(proj_dir)

    gemini_install(proj_dir)
    assert (Path.home() / ".gemini" / "skills" / "graphify" / "SKILL.md").exists()
    assert (agents_tree / "SKILL.md").read_text(encoding="utf-8") == "# graphify skill\n"
    assert "loads" in capsys.readouterr().out  # the ~/.agents copy shadows this install

    gemini_uninstall()
    assert not (Path.home() / ".gemini" / "skills" / "graphify").exists()
    assert (agents_tree / "SKILL.md").exists()
    assert (agents_tree / "references" / "x.md").exists()
    assert (agents_tree / ".graphify_version").exists()


def test_cli_uninstall_platform_only_removes_requested_platform(tmp_path, monkeypatch):
    """`graphify uninstall --platform <X>` (without --project) must remove only <X> (#5917)."""
    import sys
    from graphify.__main__ import main
    from graphify.install import install

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    monkeypatch.chdir(proj_dir)

    install(platform="claude")
    install(platform="codex")
    install(platform="cursor")
    claude_skill = Path.home() / ".claude" / "skills" / "graphify" / "SKILL.md"
    codex_skill = Path.home() / ".codex" / "skills" / "graphify" / "SKILL.md"
    cursor_rule = proj_dir / ".cursor" / "rules" / "graphify.mdc"
    assert claude_skill.exists()
    assert codex_skill.exists()
    assert cursor_rule.exists()

    monkeypatch.setattr(sys, "argv", ["graphify", "uninstall", "--platform", "codex"])
    main()

    assert not codex_skill.exists()
    assert claude_skill.exists(), "claude skill was removed by --platform codex"
    assert (Path.home() / ".claude" / "CLAUDE.md").exists(), "global CLAUDE.md registration was removed"
    assert cursor_rule.exists(), "cursor rule was removed by --platform codex"


@pytest.mark.parametrize(
    "argv",
    [
        ["graphify", "uninstall", "--platform", "nonexistent-tool"],
        ["graphify", "uninstall", "--project", "--platform", "nonexistent-tool"],
        ["graphify", "uninstall", "--platform="],
        ["graphify", "uninstall", "--platform", "codex", "--platform", "claude"],
    ],
)
def test_cli_uninstall_rejects_unknown_or_conflicting_platform(tmp_path, monkeypatch, capsys, argv):
    """Unknown, empty, or conflicting --platform values exit 1 without deleting anything (#5917)."""
    import sys
    from graphify.__main__ import main
    from graphify.install import install

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    monkeypatch.chdir(proj_dir)
    install(platform="claude")
    claude_skill = Path.home() / ".claude" / "skills" / "graphify" / "SKILL.md"
    assert claude_skill.exists()

    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as excinfo:
        main()

    assert excinfo.value.code == 1
    assert capsys.readouterr().err.strip()
    assert claude_skill.exists(), "invalid uninstall invocation still removed claude skill"


def test_cli_uninstall_platform_purge_and_alias_isolation(tmp_path, monkeypatch):
    """`--platform <X> --purge` purges graphify-out safely and leaves other platforms intact (#5917)."""
    import sys
    from graphify.__main__ import main
    from graphify.install import install

    proj_dir = tmp_path / "proj"
    (proj_dir / "graphify-out").mkdir(parents=True)
    (proj_dir / "graphify-out" / "graph.json").write_text("{}", encoding="utf-8")
    monkeypatch.chdir(proj_dir)

    install(platform="claude")
    install(platform="skills")
    claude_skill = Path.home() / ".claude" / "skills" / "graphify" / "SKILL.md"
    agents_skill = Path.home() / ".agents" / "skills" / "graphify" / "SKILL.md"
    assert claude_skill.exists()
    assert agents_skill.exists()

    monkeypatch.setattr(sys, "argv", ["graphify", "uninstall", "--platform=skills", "--purge"])
    main()

    assert not agents_skill.exists()
    assert not (proj_dir / "graphify-out").exists()
    assert claude_skill.exists(), "claude skill was removed by --platform=skills --purge"


def test_uninstall_platform_preserves_shared_agents_md_while_other_agent_installed(
    tmp_path, monkeypatch, capsys
):
    """Uninstalling one AGENTS.md platform keeps AGENTS.md while another remains installed."""
    import sys
    from graphify.__main__ import main
    from graphify.install import _agents_install, install

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    monkeypatch.chdir(proj_dir)

    install(platform="codex")
    _agents_install(proj_dir, "codex")
    install(platform="opencode")
    _agents_install(proj_dir, "opencode")

    codex_skill = Path.home() / ".codex" / "skills" / "graphify" / "SKILL.md"
    opencode_skill = Path.home() / ".config" / "opencode" / "skills" / "graphify" / "SKILL.md"
    opencode_plugin = proj_dir / ".opencode" / "plugins" / "graphify.js"
    agents_md = proj_dir / "AGENTS.md"
    assert codex_skill.exists()
    assert opencode_skill.exists()
    assert opencode_plugin.exists()
    assert "## graphify" in agents_md.read_text(encoding="utf-8")

    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["graphify", "uninstall", "--platform", "codex"])
    main()
    out = capsys.readouterr().out

    assert not codex_skill.exists()
    assert "graphify" not in (proj_dir / ".codex" / "hooks.json").read_text(encoding="utf-8")
    assert opencode_skill.exists()
    assert opencode_plugin.exists()
    assert agents_md.exists() and "## graphify" in agents_md.read_text(encoding="utf-8")
    assert "AGENTS.md" in out and "opencode" in out

    monkeypatch.setattr(sys, "argv", ["graphify", "uninstall", "--platform", "opencode"])
    main()

    assert not opencode_skill.exists()
    assert not opencode_plugin.exists()
    assert not agents_md.exists()


def test_uninstall_platform_preserves_agents_md_when_claude_reads_it(tmp_path, monkeypatch):
    """Uninstalling Codex keeps AGENTS.md when Claude is installed and reading AGENTS.md."""
    import sys
    from graphify.__main__ import main
    from graphify.install import _agents_install, claude_install, install

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    agents_md = proj_dir / "AGENTS.md"
    agents_md.write_text("# Rules\n", encoding="utf-8")
    monkeypatch.chdir(proj_dir)

    install(platform="claude")
    claude_install(proj_dir)
    install(platform="codex")
    _agents_install(proj_dir, "codex")

    monkeypatch.setattr(sys, "argv", ["graphify", "uninstall", "--platform", "codex"])
    main()

    assert not (Path.home() / ".codex" / "skills" / "graphify" / "SKILL.md").exists()
    assert "## graphify" in agents_md.read_text(encoding="utf-8")

    # Once CLAUDE.md exists, Claude reads CLAUDE.md instead of AGENTS.md.
    (proj_dir / "CLAUDE.md").write_text("# Claude\n", encoding="utf-8")
    install(platform="codex")
    _agents_install(proj_dir, "codex")

    monkeypatch.setattr(sys, "argv", ["graphify", "uninstall", "--platform", "codex"])
    main()

    body = agents_md.read_text(encoding="utf-8")
    assert "## graphify" not in body
    assert "# Rules" in body



