"""Tests for graphify install / uninstall with --platform minimax.

MiniMax Code loads skills from ~/.minimax/skills (user) and .minimax/skills
(project). The installer mirrors the kimi skill-only platform: same claude
skill bundle, those two destinations.
"""

from pathlib import Path
from unittest.mock import patch


def _project_skill(project_dir: Path) -> Path:
    return project_dir / ".minimax" / "skills" / "graphify" / "SKILL.md"


def _user_skill(home: Path) -> Path:
    return home / ".minimax" / "skills" / "graphify" / "SKILL.md"


def test_minimax_is_a_claude_bundle_platform():
    from graphify.install import _PLATFORM_CONFIG

    cfg = _PLATFORM_CONFIG["minimax"]
    assert cfg["skill_file"] == "skill.md"
    assert cfg["skill_dst"] == Path(".minimax") / "skills" / "graphify" / "SKILL.md"
    assert cfg["claude_md"] is False
    assert cfg["skill_refs"] == "claude"


def test_minimax_install_user_writes_to_minimax_skills(tmp_path):
    """User-scope install goes to ~/.minimax/skills/graphify/SKILL.md."""
    from graphify.install import install

    home = tmp_path / "home"
    with patch("graphify.install.Path.home", return_value=home):
        install(platform="minimax")
    skill = _user_skill(home)
    assert skill.exists()
    assert (skill.parent / "references").is_dir()
    assert not (tmp_path / ".minimax").exists()


def test_minimax_install_project_writes_to_dot_minimax_skills(tmp_path):
    """Project install goes to .minimax/skills, not the user-scope ~/.minimax/skills."""
    from graphify.install import install

    home = tmp_path / "home"
    project = tmp_path / "project"
    project.mkdir()
    with patch("graphify.install.Path.home", return_value=home):
        install(platform="minimax", project=True, project_dir=project)
    skill = _project_skill(project)
    assert skill.exists()
    assert (skill.parent / "references").is_dir()
    assert not _user_skill(home).exists()


def test_minimax_project_install_branch_is_skill_only(tmp_path):
    """`_project_install` uses the skill-only path, like kimi: no AGENTS.md."""
    from graphify.install import _project_install

    home = tmp_path / "home"
    project = tmp_path / "project"
    project.mkdir()
    with patch("graphify.install.Path.home", return_value=home):
        _project_install("minimax", project)
    assert _project_skill(project).exists()
    assert not (project / "AGENTS.md").exists()
    assert not _user_skill(home).exists()


def test_minimax_remove_skill_project_resolves_the_same_path(tmp_path):
    """Removal resolves the same project path as install, so nothing is left behind."""
    from graphify.install import _remove_skill_file, install

    home = tmp_path / "home"
    project = tmp_path / "project"
    project.mkdir()
    with patch("graphify.install.Path.home", return_value=home):
        install(platform="minimax", project=True, project_dir=project)
        assert _project_skill(project).exists()
        assert _remove_skill_file("minimax", project=True, project_dir=project)
    assert not _project_skill(project).exists()


def test_minimax_destinations(tmp_path):
    """The resolver itself: project -> .minimax/skills, user -> ~/.minimax/skills."""
    from graphify.install import _platform_skill_destination

    project = tmp_path / "project"
    assert _platform_skill_destination(
        "minimax", project=True, project_dir=project
    ) == _project_skill(project)
    with patch("graphify.install.Path.home", return_value=tmp_path):
        assert _platform_skill_destination("minimax") == _user_skill(tmp_path)
