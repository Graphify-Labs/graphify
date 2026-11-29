"""Hook install/uninstall must remove only graphify's own hook entries (#4359).

Install and uninstall used to identify graphify's hooks with
``"graphify" in str(group)`` over the whole group dict. That removed:

- a user's own command sharing graphify's ``hooks`` array, along with the group;
- an unrelated group whose command path merely contained the word ``graphify``
  (e.g. a script under a folder named ``graphify-notes``);
- and, on uninstall, wrote the settings file back with no backup while
  ``_strip_graphify_hook`` raised ``AttributeError`` on a non-dict entry.

These tests pin the entry-scoped contract: only entries graphify installed go,
a group is dropped only when nothing is left in it, other tools' commands
survive, and uninstall keeps a rolling backup.
"""
from __future__ import annotations

import json

import pytest

from graphify import install as install_mod

# id -> (install, uninstall, settings file relative to project, section key)
_INSTALLERS = {
    "claude": (
        lambda project: install_mod._install_claude_hook(project),
        lambda project: install_mod._uninstall_claude_hook(project),
        ".claude/settings.json",
        "PreToolUse",
    ),
    "codebuddy": (
        lambda project: install_mod._install_codebuddy_hook(project),
        lambda project: install_mod._uninstall_codebuddy_hook(project),
        ".codebuddy/settings.json",
        "PreToolUse",
    ),
    "codex": (
        lambda project: install_mod._install_codex_hook(project),
        lambda project: install_mod._uninstall_codex_hook(project),
        ".codex/hooks.json",
        "PreToolUse",
    ),
    "gemini": (
        lambda project: install_mod._install_gemini_hook(project),
        lambda project: install_mod._uninstall_gemini_hook(project),
        ".gemini/settings.json",
        "BeforeTool",
    ),
}


def _groups(settings: dict, section: str) -> list:
    return settings["hooks"][section]


def _commands(groups: list) -> "list[str]":
    """Every command string in a hook-group list, skipping malformed entries."""
    return [
        entry.get("command", "")
        for group in groups
        if isinstance(group, dict)
        for entry in group.get("hooks", [])
        if isinstance(entry, dict)
    ]


def _has_graphify(entry: object) -> bool:
    return install_mod._is_graphify_hook_entry(entry)


@pytest.mark.parametrize("name", sorted(_INSTALLERS))
def test_uninstall_keeps_user_commands_and_unrelated_groups(tmp_path, name):
    install, uninstall, rel, section = _INSTALLERS[name]
    project = tmp_path / "proj"
    project.mkdir()

    install(project)
    settings_path = project / rel
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    groups = _groups(settings, section)
    assert any(
        _has_graphify(e) for g in groups if isinstance(g, dict) for e in g.get("hooks", [])
    ), f"{name} install registered no graphify hook"

    # 1) the user adds their own command to graphify's own group;
    # 2) an unrelated guard group whose command path contains "graphify".
    for group in groups:
        if isinstance(group, dict) and any(_has_graphify(e) for e in group.get("hooks", [])):
            group["hooks"].append({"type": "command", "command": "python /tools/my-linter.py"})
            break
    groups.append(
        {
            "matcher": "Bash",
            "hooks": [{"type": "command", "command": "python /tools/graphify-notes/check.py"}],
        }
    )
    settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    uninstall(project)

    after = settings_path.read_text(encoding="utf-8")
    assert "my-linter" in after, f"{name}: the user's command in graphify's group was removed"
    assert "graphify-notes" in after, f"{name}: the unrelated group was removed"
    assert "hook-guard" not in after and "hook-check" not in after, (
        f"{name}: graphify's own hook commands were not removed"
    )
    backup = settings_path.with_name(settings_path.name + ".graphify-bak")
    assert backup.exists(), f"{name}: uninstall wrote no backup"


@pytest.mark.parametrize("name", sorted(_INSTALLERS))
def test_uninstall_survives_a_non_dict_entry(tmp_path, name):
    """#4359: a plain string in the hook array must not crash uninstall, and must
    be preserved (it is not graphify's)."""
    install, uninstall, rel, section = _INSTALLERS[name]
    project = tmp_path / "proj"
    project.mkdir()

    install(project)
    settings_path = project / rel
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    _groups(settings, section).append("a-legacy-string-entry")
    settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    uninstall(project)  # must not raise

    after = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "a-legacy-string-entry" in _groups(after, section)


def test_uninstall_keeps_a_foreign_command_ending_in_graphify_subcommand_shape(tmp_path):
    """PR #5443 review: matching on the argv tail alone deleted a user's own
    command that never invokes graphify; only entries naming the executable go,
    whether they sit in graphify's group or a group of their own."""
    project = tmp_path / "proj"
    project.mkdir()

    install_mod._install_claude_hook(project)
    settings_path = project / ".claude" / "settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    groups = _groups(settings, "PreToolUse")
    foreign = [
        {"type": "command", "command": "mytool hook-check"},
        {"type": "command", "command": "mytool hook-guard read --strict"},
        {"type": "command", "command": "python /tools/graphify-notes/check.py hook-check"},
        {"type": "command", "command": "grep -r graphify-out/ ."},
        {"type": "command", "command": "[ -f graphify-out/graph.json ] && mytool hook-check"},
    ]
    for group in groups:
        if isinstance(group, dict) and any(_has_graphify(e) for e in group.get("hooks", [])):
            group["hooks"].extend(foreign)
            break
    groups.append({"matcher": "Bash", "hooks": list(foreign)})
    settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    install_mod._uninstall_claude_hook(project)

    after = json.loads(settings_path.read_text(encoding="utf-8"))
    commands = _commands(_groups(after, "PreToolUse"))
    for entry in foreign:
        assert commands.count(entry["command"]) == 2, (
            f"uninstall removed a user command: {entry['command']}"
        )
    assert not any(install_mod._is_graphify_hook_command(c) for c in commands)


def test_install_removes_legacy_bash_hook_and_stays_idempotent(tmp_path):
    """The pre-#522 inline bash guard is still replaced, without duplicating
    graphify's groups on a re-run."""
    project = tmp_path / "proj"
    settings_path = project / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "[ -f graphify-out/graph.json ] && echo x || true",
                                }
                            ],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    install_mod._install_claude_hook(project)
    install_mod._install_claude_hook(project)

    groups = json.loads(settings_path.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert "graphify-out/graph.json" not in json.dumps(groups), "legacy bash guard survived"
    assert len([g for g in groups if "graphify" in json.dumps(g)]) == 2, "not idempotent"


@pytest.mark.parametrize(
    "command",
    [
        "graphify hook-guard search",
        '"C:/tools/graphify.EXE" hook-guard read --strict',
        "graphify hook-guard gemini",
        "graphify hook-check",
        "[ -f graphify-out/graph.json ] && echo x || true",
        "case x in *) Read graphify-out/GRAPH_REPORT.md before searching esac",
        "python -c \"import pathlib;e=pathlib.Path('graphify-out/graph.json').exists()\"",
        # The exact path is not part of the identity: it moves between pipx,
        # uv tool, homebrew and a plain venv, so a re-install must replace the
        # old entry instead of appending a second set. The executable's name is.
        "/opt/bin/graphify hook-guard compact",
        "/home/me/.local/pipx/venvs/graphify/bin/graphify hook-guard search --strict",
        '"/opt/Program Files/graphify/graphify.exe" hook-check',
        r"C:\tools\graphify\graphify.exe hook-check",
        # Matchers and subcommands compare case-insensitively: a hand-edited or
        # re-cased command is still ours.
        "GRAPHIFY HOOK-GUARD READ",
    ],
)
def test_graphify_commands_are_recognised(command):
    assert install_mod._is_graphify_hook_command(command)


@pytest.mark.parametrize(
    "command",
    [
        "python /tools/graphify-notes/check.py",
        "python /tools/check.py",
        "eslint .",
        "",
        # Near-misses: our subcommand vocabulary, but not our argv shape.
        "mytool hook-guard scan",
        "python /tools/check.py hook-guard-read",
        # The shape must END the command. A user composing our guard with other
        # shell is their own entry, and uninstall must not eat it.
        "gf-guard hook-guard read && rm -rf build",
        "gf-guard hook-guard search | tee hook.log",
        # The tail alone is not identity (PR #5443 review): a user command that
        # ends in our words but never invokes graphify is not ours.
        "mytool hook-check",
        "mytool hook-guard read",
        "hook-wrapper.sh hook-guard search --strict",
        "/opt/bin/gf-guard hook-guard session",
        "GF-GUARD HOOK-GUARD READ",
        "python /tools/graphify-notes/check.py hook-check",
        # A directory named graphify is not the executable.
        "/opt/graphify/bin/gf-guard hook-guard read",
        "python /tools/graphify/check.py hook-check",
        # Mentioning graphify or its output dir is not invoking it either.
        "grep -r graphify-out/ .",
        # A legacy scaffold cannot launder a foreign command: the tail still
        # has to name the graphify executable.
        "[ -f graphify-out/graph.json ] && mytool hook-check",
    ],
)
def test_other_commands_are_not_recognised(command):
    assert not install_mod._is_graphify_hook_command(command)


@pytest.mark.parametrize("name", sorted(_INSTALLERS))
def test_a_reinstall_after_the_exe_path_changed_replaces_the_old_entries(
    tmp_path, monkeypatch, name
):
    """A moved exe must not leave the previous install's hooks behind.

    Re-installing after switching how graphify is installed (pipx -> uv tool, a
    venv -> homebrew, or a wrapper script earlier on PATH) changed the command
    text, so the old entry was no longer recognised: the install appended a
    second full set and uninstall removed only the second. Both guards then ran
    on every tool call (PR #5443 review, finding 2). Identity therefore follows
    the `graphify` command name, not the exact path it resolved to.
    """
    install, uninstall, rel, section = _INSTALLERS[name]
    project = tmp_path / "proj"
    project.mkdir()

    monkeypatch.setattr(
        install_mod, "_resolve_graphify_exe", lambda project=False: "/opt/old/bin/graphify"
    )
    install(project)
    once = _groups(json.loads((project / rel).read_text(encoding="utf-8")), section)

    monkeypatch.setattr(
        install_mod, "_resolve_graphify_exe", lambda project=False: "/opt/new/bin/graphify"
    )
    install(project)
    twice = _groups(json.loads((project / rel).read_text(encoding="utf-8")), section)

    assert len(twice) == len(once), f"{name}: re-install appended a second set of groups"
    commands = _commands(twice)
    assert not any("/opt/old/" in command for command in commands), (
        f"{name}: the stale hook survived the re-install"
    )
    assert any("/opt/new/" in command for command in commands), f"{name}: new exe not written"

    uninstall(project)
    after = (project / rel).read_text(encoding="utf-8")
    assert "hook-guard" not in after, f"{name}: uninstall left a graphify hook behind"


def test_strip_drops_only_emptied_groups_and_passes_malformed_through():
    groups = [
        {
            "matcher": "Bash|Grep",
            "hooks": [
                {"type": "command", "command": "graphify hook-guard search"},
                {"type": "command", "command": "my-own-command"},
            ],
        },
        {"matcher": "Read|Glob", "hooks": [{"type": "command", "command": "graphify hook-guard read"}]},
        "not-a-dict",
        {"matcher": "Bash", "hooks": "not-a-list"},
    ]

    out = install_mod._strip_graphify_hooks(groups)

    assert out == [
        {"matcher": "Bash|Grep", "hooks": [{"type": "command", "command": "my-own-command"}]},
        "not-a-dict",
        {"matcher": "Bash", "hooks": "not-a-list"},
    ]
