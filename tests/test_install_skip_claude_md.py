"""Skill-only install opt-out (#6029): --no-claude-md / --skill-only / GRAPHIFY_NO_CLAUDE_MD.

A skill-only install drops the packaged skill files but leaves every
instruction file (CLAUDE.md / AGENTS.md) completely alone: no create, no
append, no write-through of a symlinked CLAUDE.md. Default behavior (no flag,
no env var) is byte-for-byte unchanged.
"""
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from graphify.install import (
    _SKILL_REGISTRATION_MARKER,
    _skip_claude_md_from_env,
)


CLAUDE_SKILL = Path(".claude") / "skills" / "graphify" / "SKILL.md"
CODEBUDDY_MD = Path(".codebuddy") / "CODEBUDDY.md"
CODEBUDDY_SKILL = Path(".codebuddy") / "skills" / "graphify" / "SKILL.md"


def _install(tmp_path, monkeypatch, platform="claude", *, skip_claude_md=False, env_value=None):
    """install() with Path.home mocked to tmp_path and a clean Claude env.

    env_value sets GRAPHIFY_NO_CLAUDE_MD (None leaves it unset).
    """
    from graphify.__main__ import install

    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("GRAPHIFY_NO_CLAUDE_MD", raising=False)
    if env_value is not None:
        monkeypatch.setenv("GRAPHIFY_NO_CLAUDE_MD", env_value)
    monkeypatch.chdir(tmp_path)
    with patch("graphify.__main__.Path.home", return_value=tmp_path):
        install(platform=platform, skip_claude_md=skip_claude_md)


# ---------------------------------------------------------------------------
# 1. env-var helper
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "YES", "on", " True ", " 1"])
def test_skip_claude_md_from_env_truthy(monkeypatch, value):
    monkeypatch.setenv("GRAPHIFY_NO_CLAUDE_MD", value)
    assert _skip_claude_md_from_env() is True


@pytest.mark.parametrize("value", ["0", "false", "FALSE", "no", "off", "", "maybe", "2", "-1"])
def test_skip_claude_md_from_env_falsy(monkeypatch, value):
    monkeypatch.setenv("GRAPHIFY_NO_CLAUDE_MD", value)
    assert _skip_claude_md_from_env() is False


def test_skip_claude_md_from_env_unset(monkeypatch):
    monkeypatch.delenv("GRAPHIFY_NO_CLAUDE_MD", raising=False)
    assert _skip_claude_md_from_env() is False


# ---------------------------------------------------------------------------
# 2. default behavior is unchanged (regression)
# ---------------------------------------------------------------------------

def test_default_install_still_writes_claude_md(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "claude")
    md = tmp_path / ".claude" / "CLAUDE.md"
    assert md.exists()
    assert _SKILL_REGISTRATION_MARKER in md.read_text(encoding="utf-8")
    assert (tmp_path / CLAUDE_SKILL).exists()


# ---------------------------------------------------------------------------
# 3. skip_claude_md=True
# ---------------------------------------------------------------------------

def test_skip_installs_skill_but_not_claude_md_when_absent(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "claude", skip_claude_md=True)
    assert not (tmp_path / ".claude" / "CLAUDE.md").exists()
    assert (tmp_path / CLAUDE_SKILL).exists()


def test_skip_leaves_existing_claude_md_byte_for_byte_unchanged(tmp_path, monkeypatch):
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    md = claude_dir / "CLAUDE.md"
    original = "# my rules\n\nkeep me exactly as-is\n"
    md.write_text(original, encoding="utf-8")

    _install(tmp_path, monkeypatch, "claude", skip_claude_md=True)

    assert md.read_text(encoding="utf-8") == original
    assert (tmp_path / CLAUDE_SKILL).exists()


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need admin rights on Windows")
def test_skip_does_not_touch_symlinked_claude_md_or_target(tmp_path, monkeypatch):
    from graphify.__main__ import install

    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    rules = tmp_path / "rules.md"
    rules.write_text("# my rules\n", encoding="utf-8")
    link = home / ".claude" / "CLAUDE.md"
    link.symlink_to(rules)

    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("GRAPHIFY_NO_CLAUDE_MD", raising=False)
    monkeypatch.chdir(tmp_path)
    with patch("graphify.__main__.Path.home", return_value=home):
        install(platform="claude", skip_claude_md=True)

    assert link.is_symlink(), "the link itself must be left in place"
    assert rules.read_text(encoding="utf-8") == "# my rules\n", "symlink target must be untouched"
    assert (home / CLAUDE_SKILL).exists()


# ---------------------------------------------------------------------------
# 4. GRAPHIFY_NO_CLAUDE_MD env var drives the same skip
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["1", "true", "YES", "on"])
def test_env_truthy_skips_claude_md(tmp_path, monkeypatch, value):
    _install(tmp_path, monkeypatch, "claude", env_value=value)
    assert not (tmp_path / ".claude" / "CLAUDE.md").exists()
    assert (tmp_path / CLAUDE_SKILL).exists()


@pytest.mark.parametrize("value", ["0", "false", ""])
def test_env_falsy_still_writes_claude_md(tmp_path, monkeypatch, value):
    _install(tmp_path, monkeypatch, "claude", env_value=value)
    md = tmp_path / ".claude" / "CLAUDE.md"
    assert md.exists()
    assert _SKILL_REGISTRATION_MARKER in md.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 5. project-scoped install
# ---------------------------------------------------------------------------

def test_project_install_skip_claude_md(tmp_path, monkeypatch):
    from graphify.install import _project_install

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("GRAPHIFY_NO_CLAUDE_MD", raising=False)
    monkeypatch.chdir(project)
    with patch("graphify.__main__.Path.home", return_value=tmp_path / "home"):
        _project_install("claude", project, skip_claude_md=True)

    assert (project / CLAUDE_SKILL).exists()
    assert not (project / ".claude" / "CLAUDE.md").exists()


def _git_add_hint(capsys) -> str:
    """The 'git add ...' hint line _project_install prints, or fail the test."""
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "git add" in ln]
    assert lines, "no git-add hint was printed"
    return lines[-1]


@pytest.mark.parametrize("via_env", [False, True], ids=["flag", "env"])
def test_project_git_add_hint_omits_unwritten_target_when_skipping(
    tmp_path, monkeypatch, capsys, via_env
):
    """The skip path never writes the instruction file, so the git-add hint
    must not name it (via_env exercises GRAPHIFY_NO_CLAUDE_MD=1 instead of
    the skip_claude_md argument)."""
    from graphify.install import _project_install

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("GRAPHIFY_NO_CLAUDE_MD", raising=False)
    if via_env:
        monkeypatch.setenv("GRAPHIFY_NO_CLAUDE_MD", "1")
    monkeypatch.chdir(project)
    with patch("graphify.__main__.Path.home", return_value=tmp_path / "home"):
        _project_install("claude", project, skip_claude_md=not via_env)

    hint = _git_add_hint(capsys)
    assert ".claude" in hint
    assert "CLAUDE.md" not in hint
    assert not (project / "CLAUDE.md").exists()


def test_project_git_add_hint_includes_target_by_default(tmp_path, monkeypatch, capsys):
    """Without the opt-out, claude_install writes the instruction file, so the
    git-add hint must keep naming it."""
    from graphify.install import _project_install

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("GRAPHIFY_NO_CLAUDE_MD", raising=False)
    monkeypatch.chdir(project)
    with patch("graphify.__main__.Path.home", return_value=tmp_path / "home"):
        _project_install("claude", project)

    hint = _git_add_hint(capsys)
    assert ".claude" in hint
    assert "CLAUDE.md" in hint
    assert (project / "CLAUDE.md").exists()


# ---------------------------------------------------------------------------
# 6. CLI dispatch
# ---------------------------------------------------------------------------

def _dispatch_install(monkeypatch, tmp_path, argv_flags):
    from graphify.install import dispatch_install_cli

    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("GRAPHIFY_NO_CLAUDE_MD", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["graphify", "install", *argv_flags])
    with patch("graphify.__main__.Path.home", return_value=tmp_path):
        return dispatch_install_cli("install")


def test_cli_install_no_claude_md_flag(tmp_path, monkeypatch):
    assert _dispatch_install(monkeypatch, tmp_path, ["--no-claude-md"]) is True
    assert not (tmp_path / ".claude" / "CLAUDE.md").exists()
    assert (tmp_path / CLAUDE_SKILL).exists()


def test_cli_install_skill_only_flag(tmp_path, monkeypatch):
    assert _dispatch_install(monkeypatch, tmp_path, ["--skill-only"]) is True
    assert not (tmp_path / ".claude" / "CLAUDE.md").exists()
    assert (tmp_path / CLAUDE_SKILL).exists()


def test_cli_install_help_documents_flags(tmp_path, monkeypatch, capsys):
    _dispatch_install(monkeypatch, tmp_path, ["--help"])
    out = capsys.readouterr().out
    assert "--no-claude-md" in out
    assert "--skill-only" in out
    assert "GRAPHIFY_NO_CLAUDE_MD" in out


def test_cli_claude_install_no_claude_md_flag(tmp_path, monkeypatch):
    from graphify.install import dispatch_install_cli

    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("GRAPHIFY_NO_CLAUDE_MD", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["graphify", "claude", "install", "--no-claude-md"])
    with patch("graphify.__main__.Path.home", return_value=tmp_path):
        assert dispatch_install_cli("claude") is True

    assert not (tmp_path / "CLAUDE.md").exists()
    # The PreToolUse hook is a separate concern and is still installed.
    assert (tmp_path / ".claude" / "settings.json").exists()


# ---------------------------------------------------------------------------
# 7. non-Claude platform is unaffected and prints no CLAUDE.md skip line
# ---------------------------------------------------------------------------

def test_non_claude_platform_skip_prints_no_claude_md_line(tmp_path, monkeypatch, capsys):
    _install(tmp_path, monkeypatch, "codex", skip_claude_md=True)
    out = capsys.readouterr().out
    assert "CLAUDE.md" not in out
    # Platforms without an always-on instruction file stay strictly silent.
    assert "skipped" not in out
    assert (tmp_path / ".codex" / "skills" / "graphify" / "SKILL.md").exists()


# ---------------------------------------------------------------------------
# 8. claude_install honors the skip but still installs the hook
# ---------------------------------------------------------------------------

def test_claude_install_skip_writes_no_section_but_installs_hook(tmp_path, monkeypatch):
    from graphify.install import claude_install

    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("GRAPHIFY_NO_CLAUDE_MD", raising=False)
    monkeypatch.chdir(tmp_path)

    claude_install(tmp_path, skip_claude_md=True)

    assert not (tmp_path / "CLAUDE.md").exists()
    assert (tmp_path / ".claude" / "settings.json").exists()


# ---------------------------------------------------------------------------
# 9. CodeBuddy instruction file obeys the same opt-out (#6147 P2)
# ---------------------------------------------------------------------------

def test_codebuddy_skip_installs_skill_but_not_instruction_file(
    tmp_path, monkeypatch, capsys
):
    _install(tmp_path, monkeypatch, "codebuddy", skip_claude_md=True)
    assert (tmp_path / CODEBUDDY_SKILL).exists()
    assert not (tmp_path / CODEBUDDY_MD).exists()
    out = capsys.readouterr().out
    assert "  CODEBUDDY.md     ->  skipped" in out


def test_codebuddy_skip_leaves_existing_instruction_file_untouched(
    tmp_path, monkeypatch
):
    cb_md = tmp_path / CODEBUDDY_MD
    cb_md.parent.mkdir()
    original = "# my codebuddy rules\n\nkeep me exactly as-is\n"
    cb_md.write_text(original, encoding="utf-8")

    _install(tmp_path, monkeypatch, "codebuddy", skip_claude_md=True)

    assert cb_md.read_text(encoding="utf-8") == original
    assert (tmp_path / CODEBUDDY_SKILL).exists()


def test_codebuddy_env_var_skips_instruction_file(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "codebuddy", env_value="1")
    assert not (tmp_path / CODEBUDDY_MD).exists()
    assert (tmp_path / CODEBUDDY_SKILL).exists()


def test_codebuddy_default_install_still_writes_instruction_file(
    tmp_path, monkeypatch
):
    _install(tmp_path, monkeypatch, "codebuddy")
    md = tmp_path / CODEBUDDY_MD
    assert md.exists()
    assert _SKILL_REGISTRATION_MARKER in md.read_text(encoding="utf-8")
    assert (tmp_path / CODEBUDDY_SKILL).exists()


@pytest.mark.parametrize("flag", ["--skill-only", "--no-claude-md"])
def test_cli_codebuddy_skill_only_skips_instruction_file(
    tmp_path, monkeypatch, flag
):
    assert _dispatch_install(
        monkeypatch, tmp_path, ["--platform", "codebuddy", flag]
    ) is True
    assert not (tmp_path / CODEBUDDY_MD).exists()
    assert (tmp_path / CODEBUDDY_SKILL).exists()


def test_cli_project_codebuddy_skill_only_skips_instruction_file(
    tmp_path, monkeypatch
):
    """_project_install routes codebuddy through its else branch; the opt-out
    flag must reach install() there too (project skill lands in the project,
    the user-global CODEBUDDY.md is never written)."""
    from graphify.install import dispatch_install_cli

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("GRAPHIFY_NO_CLAUDE_MD", raising=False)
    monkeypatch.chdir(project)
    monkeypatch.setattr(
        sys,
        "argv",
        ["graphify", "install", "--project", "--platform", "codebuddy",
         "--skill-only"],
    )
    with patch("graphify.__main__.Path.home", return_value=tmp_path / "home"):
        assert dispatch_install_cli("install") is True

    assert not (tmp_path / "home" / CODEBUDDY_MD).exists()
    assert (project / CODEBUDDY_SKILL).exists()
