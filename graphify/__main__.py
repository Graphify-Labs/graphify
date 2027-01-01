"""graphify CLI - `graphify install` sets up the Claude Code skill."""

from __future__ import annotations
import contextlib
import errno
import functools
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

try:
    from importlib.metadata import version as _pkg_version

    __version__ = _pkg_version("graphifyy")
except Exception:
    __version__ = "unknown"

# Output directory — override with GRAPHIFY_OUT env var for worktrees or shared-output setups.
# Accepts a relative name ("graphify-out-feature") or an absolute path ("/shared/graphify-out").
# Defined once in graphify.paths so the security/callflow path guards honour the
# same override (#1423).
from graphify.paths import GRAPHIFY_OUT as _GRAPHIFY_OUT

# Install/uninstall subsystem moved to graphify/install.py; re-exported here so
# `from graphify.__main__ import <name>` keeps working unchanged.
from graphify.install import (  # noqa: E402,F401
    dispatch_install_cli,
    _agents_install,
    _agents_platform_install,
    _agents_platform_uninstall,
    _agents_uninstall,
    _always_on,
    _amp_install,
    _amp_legacy_cleanup,
    _amp_uninstall,
    _antigravity_finalize,
    _antigravity_install,
    _antigravity_uninstall,
    _canonical_platform,
    _claude_pretooluse_hooks,
    _copy_skill_file,
    _cursor_install,
    _cursor_uninstall,
    _devin_rules_install,
    _devin_rules_uninstall,
    _gemini_hook,
    _install_claude_hook,
    _install_codebuddy_hook,
    _install_codex_hook,
    _install_gemini_hook,
    _install_kilo_plugin,
    _install_opencode_plugin,
    _install_skill_references,
    _kilo_config_path,
    _kilo_config_write_path,
    _kilo_install,
    _kilo_uninstall,
    _kilo_uninstall_global,
    _kiro_install,
    _kiro_uninstall,
    _load_json_like,
    _packaged_skill_refs_dir,
    _platform_skill_destination,
    _print_banner,
    _print_install_usage,
    _print_project_git_add_hint,
    _project_install,
    _project_scope_root,
    _project_uninstall,
    _project_uninstall_all,
    _remove_claude_skill_registration,
    _remove_skill_file,
    _replace_or_append_section,
    _resolve_graphify_exe,
    _skill_registration,
    _strip_graphify_hook,
    _strip_graphify_md_section,
    _strip_json_comments,
    _uninstall_claude_hook,
    _uninstall_codebuddy_hook,
    _uninstall_codex_hook,
    _uninstall_gemini_hook,
    _uninstall_kilo_plugin,
    _uninstall_opencode_plugin,
    _vscode_skill_destination,
    claude_install,
    claude_uninstall,
    codebuddy_install,
    codebuddy_uninstall,
    gemini_install,
    gemini_uninstall,
    install,
    uninstall_all,
    vscode_install,
    vscode_uninstall,
    _PLATFORM_ALIASES,
    _CLAUDE_MD_MARKER,
    _CODEBUDDY_MD_MARKER,
    _AGENTS_MD_MARKER,
    _GEMINI_MD_MARKER,
    _VSCODE_INSTRUCTIONS_MARKER,
    _ANTIGRAVITY_RULES_PATH,
    _ANTIGRAVITY_WORKFLOW_PATH,
    _ANTIGRAVITY_WORKFLOW,
    _CURSOR_RULE_PATH,
    _CURSOR_RULE,
    _DEVIN_RULES_PATH,
    _DEVIN_RULES,
    _KILO_PLUGIN_JS,
    _KILO_PLUGIN_PATH,
    _KILO_CONFIG_JSON_PATH,
    _KILO_CONFIG_JSONC_PATH,
    _OPENCODE_PLUGIN_JS,
    _OPENCODE_PLUGIN_PATH,
    _OPENCODE_CONFIG_PATH,
    _OPENCODE_PLUGIN_HEADER,
    _drop_opencode_config_entry,
    _opencode_config_names_plugin,
    _opencode_dir,
    _opencode_plugin_is_v1_only,
    _PLATFORM_CONFIG,
    _skill_lock,
)
from graphify.cli import (  # noqa: E402,F401
    dispatch_command,
    _StageTimer,
    _clone_repo,
    _default_graph_path,
    _enforce_graph_size_cap_or_exit,
    _run_hook_guard,
    _SEARCH_NUDGE,
    _READ_NUDGE,
    _HOOK_SOURCE_EXTS,
    _GEMINI_NUDGE_TEXT,
)




_ALWAYS_ON_ALIASES = {
    "_CLAUDE_MD_SECTION": "claude-md",
    "_AGENTS_MD_SECTION": "agents-md",
    "_GEMINI_MD_SECTION": "gemini-md",
    "_VSCODE_INSTRUCTIONS_SECTION": "vscode-instructions",
    "_ANTIGRAVITY_RULES": "antigravity-rules",
    "_KIRO_STEERING": "kiro-steering",
}


def __getattr__(name: str) -> str:
    # PEP 562: lazily resolve the legacy always-on section constants for external
    # importers (e.g. the install-string tests). In-module code calls _always_on()
    # directly; nothing is read at import time, so a missing block can no longer
    # brick the CLI on `import graphify.__main__` (#1121 follow-up).
    base = _ALWAYS_ON_ALIASES.get(name)
    if base is not None:
        return _always_on(base)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")








def _check_skill_version(skill_dst: Path, platform_names: "list[str] | None" = None) -> None:
    """Warn if the installed skill is from an older graphify version.

    ``platform_names`` are the platforms installing into this destination
    (resolved here when not given - the call site passes one positional
    argument only, because tests stub this function with one-arg lambdas), so
    the warning can name the exact command that refreshes THIS copy (#3144):
    a plain `graphify install` only refreshes the detected platform, and a
    stale marker at another platform's destination made the warning permanent
    - the user followed the advice, the warning stayed, and only editing the
    marker by hand cleared it.
    """
    if platform_names is None:
        try:
            platform_names = [
                name for name in _skill_platforms()
                if _platform_skill_destination(name) == skill_dst
            ]
        except Exception:
            platform_names = []
    version_file = skill_dst.parent / ".graphify_version"
    try:
        if not version_file.exists():
            return
    except OSError:
        return
    try:
        skill_exists = skill_dst.exists()
    except OSError:
        return
    if not skill_exists:
        print("  warning: skill dir exists but SKILL.md is missing. Run 'graphify install' to repair.", file=sys.stderr)
        return
    # A progressive SKILL.md links to its references/ sidecar. If the body points
    # at references/ but the dir is gone (manual delete, partial upgrade), the
    # on-demand fragments won't load — flag it for repair.
    try:
        body = skill_dst.read_text(encoding="utf-8")
    except OSError:
        body = ""
    if "references/" in body and not (skill_dst.parent / "references").exists():
        print("  warning: skill references/ sidecar is missing. Run 'graphify install' to repair.", file=sys.stderr)
    try:
        installed = version_file.read_text(encoding="utf-8").strip()
    except OSError:
        return
    if installed != __version__:
        if _version_tuple(installed) > _version_tuple(__version__):
            # The skill on disk is NEWER than the running package. `graphify install`
            # writes the package's OWN (older) bundled skill and re-stamps the version,
            # so following the old "run install" advice would silently DOWNGRADE the
            # skill. The real fix is to upgrade the package (#1568). Common for a stale
            # `uv tool` CLI, or a contributor whose dev checkout stamped a newer skill.
            print(
                f"  warning: skill is from graphify {installed}, but the package is "
                f"{__version__} (older). Upgrade the package "
                f"(e.g. 'uv tool upgrade graphifyy' or 'pip install -U graphifyy'); "
                f"running 'graphify install' would downgrade the skill.",
                file=sys.stderr,
            )
        else:
            _cmd = (
                f"graphify install --platform {platform_names[0]}"
                if platform_names else "graphify install"
            )
            print(
                f"  warning: skill at {skill_dst.parent} is from graphify {installed}, "
                f"package is {__version__}. Run '{_cmd}' to update it "
                f"(a plain 'graphify install' refreshes only the detected platform).",
                file=sys.stderr,
            )


def _version_tuple(version: str) -> tuple[int, ...]:
    """Parse a version string into a comparable integer tuple (``0.9.2`` -> ``(0, 9, 2)``).

    Reads the leading digits of each dot-segment, so pre/post-release suffixes
    (``1.0.0rc1``) compare by their numeric core. A non-numeric or empty segment
    becomes 0, so a malformed stamp degrades to a conservative comparison rather
    than raising.
    """
    parts: list[int] = []
    for segment in str(version).split("."):
        digits = ""
        for ch in segment:
            if ch.isdigit():
                digits += ch
            else:
                break
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def _refresh_stale_skills() -> None:
    """Refresh user-scope skills left behind by a package upgrade (#1805).

    Upgrading the package (``uv tool upgrade graphifyy``, ``pip install -U``)
    does not touch the installed skill copies, and a plain ``graphify install``
    refreshes only the detected platform, so every other platform (codex,
    opencode, gemini, ...) kept running the old skill instructions until each
    was reinstalled by hand. On the first CLI run after an upgrade, re-copy
    every user-scope skill whose ``.graphify_version`` stamp is older than the
    running package - exactly the copies the stale-skill warning would tell the
    user to reinstall.

    Only copies graphify installed are touched (a stamp and SKILL.md exist);
    nothing is installed that was not there before. Left alone, so the
    warning still fires for them:

    * a stamp NEWER than the package - installing would downgrade it (#1568);
    * a directory written by more than one installer (gemini + agents on
      Windows, copilot + ``graphify vscode install``) - the stamp does not
      record which variant is there, and guessing would swap it.

    Directories are grouped by their resolved path, so two platforms sharing
    one directory through a symlink count as shared too.

    A locally edited SKILL.md is kept as ``SKILL.md.bak`` by _copy_skill_file
    (#3144). Output goes to stderr so piped stdout (``--json``, the MCP stdio
    server) stays clean. Set ``GRAPHIFY_NO_AUTO_REFRESH=1`` to opt out, e.g.
    for pinned or centrally managed skill directories.
    """
    if os.environ.get("GRAPHIFY_NO_AUTO_REFRESH", "").strip().lower() in ("1", "true", "yes"):
        return
    if __version__ == "unknown":
        return
    # 'claude'/'windows' and 'antigravity'/'antigravity-windows' write one
    # directory and differ only in the host shell; keep the variant a plain
    # `graphify install` picks on this OS rather than calling the pair ambiguous.
    if platform.system() == "Windows":
        other_os = {"claude", "antigravity"}
    else:
        other_os = {"windows", "antigravity-windows"}
    candidates = [("vscode", _vscode_skill_destination)]
    candidates += [
        (name, functools.partial(_platform_skill_destination, name))
        for name in _skill_platforms() if name not in other_os
    ]
    writers: dict[Path, list[tuple[str, Path]]] = {}
    for name, destination in candidates:
        try:
            skill_dst = destination()
        except Exception:
            continue  # one unresolvable platform must not cancel the others
        try:
            real = skill_dst.resolve()
        except (OSError, RuntimeError):  # symlink loop: the is_file checks skip it
            real = skill_dst
        writers.setdefault(real, []).append((name, skill_dst))
    for entries in writers.values():
        if len(entries) != 1 or entries[0][0] == "vscode":
            continue
        name, skill_dst = entries[0]
        if _stale_stamp(skill_dst) is None:
            continue
        # Without waiting: when another process holds the directory (a refresh,
        # an install, an uninstall) this one skips it and leaves it to them.
        with _skill_lock(skill_dst.parent, wait=False) as owned:
            # Read the stamp again under the lock: a process that refreshed
            # this directory in the meantime has already brought it current,
            # and one that uninstalled it has left nothing to refresh.
            installed = _stale_stamp(skill_dst) if owned else None
            if installed is not None:
                _refresh_one_skill(name, skill_dst, installed)


def _stale_stamp(skill_dst: Path) -> str | None:
    """The version stamped beside ``skill_dst`` if it is older than the package."""
    version_file = skill_dst.parent / ".graphify_version"
    try:
        if not (version_file.is_file() and skill_dst.is_file()):
            return None
        installed = version_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if installed == __version__ or _version_tuple(installed) > _version_tuple(__version__):
        return None
    return installed


# gemini installs through gemini_install, not _PLATFORM_CONFIG, but
# _platform_skill_destination and _copy_skill_file both handle it.
def _skill_platforms() -> list[str]:
    """Every platform with a user-scope skill directory, gemini included."""
    return list(dict.fromkeys([*_PLATFORM_CONFIG, "gemini"]))


def _refresh_one_skill(name: str, skill_dst: Path, installed: str) -> None:
    """Re-copy one platform's skill and report it in one line on stderr."""
    backup = skill_dst.with_suffix(skill_dst.suffix + ".bak")
    captured = io.StringIO()
    try:
        with contextlib.redirect_stdout(captured):
            _copy_skill_file(name)
    except (Exception, SystemExit) as exc:
        # _copy_skill_file exits on a broken package (after printing why);
        # a refresh must never take the user's actual command down with it.
        # The stamp stays old, so the version warning names the manual fix.
        detail = "" if isinstance(exc, SystemExit) else f": {exc}"
        print(
            f"graphify: could not refresh skill at {skill_dst.parent} "
            f"({installed} -> {__version__}){detail}",
            file=sys.stderr,
        )
        return
    print(
        f"graphify: refreshed skill at {skill_dst.parent} ({installed} -> {__version__}); "
        f"set GRAPHIFY_NO_AUTO_REFRESH=1 to disable",
        file=sys.stderr,
    )
    # Of _copy_skill_file's per-file lines, only the backup notice matters here.
    for line in captured.getvalue().splitlines():
        if str(backup) in line:
            print(line, file=sys.stderr)


def _opencode_loads_current_plugin() -> bool:
    """True when the ``opencode`` on PATH can load the plugin graphify writes now.

    That plugin is a default export, which OpenCode reads from 1.3.4 on. Older
    OpenCode 1 releases call every export as a function and fail on it, while
    the plugin they already have keeps working, so it must be left alone.
    Unknown (no ``opencode`` on PATH, no version in its output) counts as no:
    the refresh is a convenience, ``graphify opencode install`` still rewrites.
    """
    exe = shutil.which("opencode")
    if exe is None:
        return False
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    found = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    return found is not None and tuple(int(part) for part in found.groups()) >= (1, 3, 4)


def _refresh_v1_opencode_plugins() -> None:
    """Rewrite OpenCode plugins an older release left behind (#3554, #3732).

    Releases up to 0.9.74 wrote a plugin only OpenCode 1 can load, and an
    opencode.json entry OpenCode 2 fails on. Upgrading OpenCode to 2 turns both
    into a load error on every start, and upgrading graphify touches neither.
    So on a CLI run, replace such a plugin with the current one and drop the
    entry.

    Two directories are checked: the working directory, where the install
    writes the plugin, and the home directory, where it lands when the install
    was run from there (OpenCode then loads it for every project below home).
    Only a plugin graphify wrote is touched. The entry is dropped beside a
    current plugin too: a checkout or a failed write can bring it back alone.

    An old plugin is replaced only when the installed OpenCode can load the new
    one (see _opencode_loads_current_plugin), and under the directory's lock,
    without waiting: when another graphify process is already at it, this one
    leaves it to them. ``GRAPHIFY_NO_AUTO_REFRESH=1`` opts out, as it does for
    skills.
    """
    if os.environ.get("GRAPHIFY_NO_AUTO_REFRESH", "").strip().lower() in ("1", "true", "yes"):
        return
    try:
        # The cwd and home .opencode dirs are where installs before #3398 wrote,
        # ~/.config/opencode is the global install's dir since.
        directories = dict.fromkeys(
            d.resolve()
            for d in (
                _opencode_dir(project=True, project_dir=Path.cwd()),
                _opencode_dir(project=True, project_dir=Path.home()),
                _opencode_dir(project=False),
            )
        )
    except (OSError, RuntimeError):
        return
    loadable: "bool | None" = None  # asked once, and only when an old plugin is found
    for directory in directories:
        plugin_file = directory / _OPENCODE_PLUGIN_PATH.relative_to(".opencode")

        def pending() -> "bool | None":
            """True for an old plugin, False for a stale entry only, None for neither."""
            try:
                body = plugin_file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return None  # no plugin here
            if not body.startswith(_OPENCODE_PLUGIN_HEADER):
                return None  # not graphify's
            if _opencode_plugin_is_v1_only(body):
                return True
            return False if _opencode_config_names_plugin(directory) else None

        stale = pending()
        if stale is None:
            continue
        if stale:
            if loadable is None:
                loadable = _opencode_loads_current_plugin()
            if not loadable:
                continue
        with _skill_lock(plugin_file.parent, wait=False) as owned:
            # Look again under the lock: a process that held it may have finished the job.
            stale = pending() if owned else None
            if stale is None:
                continue
            captured = io.StringIO()
            try:
                with contextlib.redirect_stdout(captured):
                    if stale:
                        _install_opencode_plugin(directory)
                        dropped = False
                    else:
                        dropped = _drop_opencode_config_entry(directory)
            except Exception as exc:
                # A refresh must never take the user's actual command down with it.
                print(f"graphify: could not refresh {plugin_file}: {exc}", file=sys.stderr)
                continue
        if stale:
            print(
                f"graphify: refreshed {plugin_file} so OpenCode 2 can load it; "
                f"set GRAPHIFY_NO_AUTO_REFRESH=1 to disable",
                file=sys.stderr,
            )
            # Of the install's own lines, only the one asking for a manual edit matters here.
            for line in captured.getvalue().splitlines():
                if "by hand" in line:
                    print(line, file=sys.stderr)
        elif dropped:
            print(
                f"graphify: removed the stale graphify entry from "
                f"{directory / _OPENCODE_CONFIG_PATH.name}; set GRAPHIFY_NO_AUTO_REFRESH=1 to disable",
                file=sys.stderr,
            )




















# PreToolUse nudge payloads, emitted verbatim by the shell-agnostic
# `graphify hook-guard` subcommand (see _run_hook_guard). The previous hooks
# inlined POSIX bash (case/esac, [ -f ], single-quoted echo) which Windows
# cmd.exe/PowerShell cannot parse, so on Windows the hook failed and the nudge
# silently vanished — users had to invoke /graphify by hand (#522). Moving the
# logic into a Python subcommand invoked via an absolute exe path makes the hook
# parse identically under sh, cmd.exe and PowerShell. Claude Code accepts
# additionalContext on PreToolUse (Codex Desktop does not — that path stays a
# no-op via `hook-check`). Compact separators keep the payload byte-for-byte the
# same JSON the old `echo` emitted.


# Source/doc extensions the Read|Glob guard nudges on (verbatim from the old hook).
# The trailing-extension test (real final path segment, then its last '.') means
# '.json' never false-matches '.js', and framework files like '.astro' are kept.


















# The always-on instruction blocks are packaged markdown under graphify/always_on/,
# generated by tools/skillgen and guarded by `skillgen --check`. Reading them at
# load keeps the install-string / issue-#580 contract byte-for-byte while letting
# a human edit one fragment instead of a triple-quoted literal here.



# AGENTS.md section for Codex, OpenCode, and OpenClaw.
# All three platforms read AGENTS.md in the project root for persistent instructions.




# Gemini CLI BeforeTool hook nudge text. The hook always returns
# {"decision":"allow"} (never blocks a tool) and appends this as additionalContext
# when a graph exists. Emitted by `graphify hook-guard gemini`. The old hook was a
# `python -c "..."` one-liner that depended on a bare `python` on PATH (often
# `python`/`py` or absent on Windows) and embedded backticks + escaped quotes that
# Windows PowerShell mangles (#522 follow-up); the subcommand form has no such
# dependency and parses under every shell.























_KIRO_STEERING_MARKER = "graphify: A knowledge graph of this project"














































_CODEX_HOOK = {
    "hooks": {
        "PreToolUse": [
            {
                "matcher": "Bash",
                "hooks": [
                    {
                        "type": "command",
                        # Use the graphify CLI itself so the hook is shell-agnostic:
                        # no [ -f ] bash syntax, no python3 vs python Conda issue,
                        # no JSON escaping inside PowerShell strings. Works on
                        # Windows (PowerShell/cmd.exe), macOS, and Linux.
                        "command": "graphify hook-check",
                    }
                ],
            }
        ]
    }
}



























































def _silence_broken_pipe() -> None:
    """Handle a downstream reader that closed the pipe early. Redirect stdout to
    devnull so the interpreter's shutdown flush does not raise a second time, then
    exit 0 — the reader (head, `Select-Object -First N`, `sed q`) has what it needs."""
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
    except Exception:
        pass
    sys.exit(0)


_HASHSEED_PINNED_COMMANDS = frozenset({"update", "extract", "cluster-only", "label"})


def _pin_hash_seed_if_needed() -> None:
    """Re-exec with PYTHONHASHSEED=0 for commands whose output must be
    deterministic run-to-run (#3641).

    PYTHONHASHSEED is read once at interpreter startup; setting it on
    os.environ from inside an already-running process has no effect on that
    process's own hash randomization, so pinning it requires restarting the
    interpreter with it set from the start. The generated git hooks already
    export it for exactly this reason: networkx's Louvain implementation
    iterates string-keyed sets whose order is randomized per-process, so
    community assignments otherwise churn between runs with no code change.
    A bare `graphify update .` (which the CLAUDE.md template tells agents to
    run after every code change) skipped this, re-clustering differently
    every time and producing a large, spurious graphify-out diff.

    Only re-execs for the commands whose output actually depends on
    clustering, and only when the caller has not already set
    PYTHONHASHSEED themselves — an explicit choice is left alone. Degrades
    instead of raising if the re-exec itself fails, since an unusual host
    that disallows it should still be able to run graphify, just without
    this determinism guarantee.

    Also does nothing under pytest: dozens of existing tests call main()
    directly with a monkeypatched sys.argv to simulate a full CLI run in
    process, an approach that only works because main() was previously
    side-effect-free at the point it starts. A real os.execvpe there would
    replace the test process running those tests, not something to launch
    for real -- PYTEST_CURRENT_TEST is set by pytest for exactly the
    duration of a running test's setup/call/teardown, so this only ever
    skips the pin inside an actual test, never a real invocation.
    """
    if len(sys.argv) < 2 or sys.argv[1] not in _HASHSEED_PINNED_COMMANDS:
        return
    if "PYTHONHASHSEED" in os.environ or "PYTEST_CURRENT_TEST" in os.environ:
        return
    try:
        # Re-exec as a module (-m graphify) rather than replaying sys.argv[0]
        # as a script path: that works for a POSIX console-script wrapper or
        # a `python -m graphify` invocation, but a uv/pip/pipx console-script
        # launcher on Windows is a native .exe with no .py content, so
        # `python.exe <that .exe path>` fails outright with "can't open
        # file" -- every command this function touches (#3779).
        _reexec(
            [sys.executable, "-m", "graphify", *sys.argv[1:]],
            {**os.environ, "PYTHONHASHSEED": "0"},
        )
    except OSError:
        pass


def _reexec(argv: list[str], env: dict[str, str], windows: bool | None = None) -> None:
    """Replace the current command with `argv` run under `env`.

    On POSIX this is a real os.execvpe. On Windows os.exec* does not replace
    the process: CPython spawns a new one and the calling process exits at
    once, so the caller sees the command "finish" while the work continues
    detached, and the exiting parent intermittently dies with an access
    violation (exit 139 / 0xC0000005) instead (#3799). There the child is
    run with subprocess and waited for, and its exit status is propagated.
    """
    if windows is None:
        windows = os.name == "nt"
    if windows:
        import subprocess
        sys.stdout.flush()
        sys.stderr.flush()
        raise SystemExit(subprocess.run(argv, env=env).returncode)
    os.execvpe(argv[0], argv, env)


def main() -> None:
    """Console entry point. Wraps the CLI so that when a downstream consumer closes
    stdout early, graphify treats it as success instead of crashing with an
    unhandled write-to-closed-pipe error and exit 255 — which made CI wrappers and
    agent harnesses read a successful query as a command failure (#1807)."""
    _pin_hash_seed_if_needed()
    try:
        _run_cli()
        # Flush explicitly, inside the guard. Piped stdout is block-buffered, so a
        # small fully-buffered output would otherwise only flush at interpreter
        # shutdown — outside this try — where a reader that closed the pipe surfaces
        # as a noisy "Exception ignored on flushing sys.stdout" and a nonzero exit.
        sys.stdout.flush()
    except BrokenPipeError:
        _silence_broken_pipe()
    except OSError as exc:
        # Windows surfaces a write to a closed pipe as OSError(EINVAL) rather than
        # BrokenPipeError; EPIPE is the POSIX form when it slips past the above.
        if getattr(exc, "errno", None) in (errno.EPIPE, errno.EINVAL):
            _silence_broken_pipe()
        else:
            raise


def _run_cli() -> None:
    for _stream in (sys.stdout, sys.stderr):
        if _stream is not None and hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    # Check all known skill install locations for a stale version stamp.
    # Skip during install/uninstall (hook writes trigger a fresh check anyway).
    # Skip during hook-check — it runs on every editor tool use and must be silent.
    # Deduplicate paths so platforms sharing the same install dir don't warn twice.
    _silent_cmds = {"install", "uninstall", "hook-check", "hook-guard", "token-guard"}
    _FREE_TEXT_CMDS = {"query", "explain", "section", "path", "save-result", "install", "uninstall"}
    _help_flags = {"-h", "--help", "-?"}
    # Version and help only report, so they leave installed files alone (#4545).
    _informational = (
        len(sys.argv) < 2
        or sys.argv[1] in {"-v", "--version", "version", *_help_flags}
        or (sys.argv[1] not in _FREE_TEXT_CMDS and any(a in _help_flags for a in sys.argv[2:]))
    )
    if not any(arg in _silent_cmds for arg in sys.argv):
        # A package upgrade leaves every installed skill at the old version;
        # refresh them first, so the check below only fires for copies the
        # refresh could not or must not touch (#1805).
        if not _informational:
            _refresh_stale_skills()
            _refresh_v1_opencode_plugins()
        # Resolve each platform's real user-scope destination so per-platform
        # overrides (gemini, opencode, devin, antigravity, amp) check the dir
        # they actually install into, not the bare cfg['skill_dst'].
        for skill_dst in {_platform_skill_destination(name) for name in _skill_platforms()}:
            _check_skill_version(skill_dst)

    if len(sys.argv) >= 2 and sys.argv[1] in ("-v", "--version", "version"):
        print(f"graphify {__version__}")
        return

    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help", "-?"):
        _print_banner()
        print("Usage: graphify <command>")
        print()
        print("Commands:")
        # Derive the list from the same source as `graphify install` usage
        # (_print_install_usage) so the two can never drift apart, rather than
        # hand-maintaining it (amp, copilot, antigravity-windows had been missed, #4655).
        _platform_values = "|".join([*_PLATFORM_CONFIG, "gemini", "cursor"])
        print(f"  install [--platform P]  copy skill to platform config dir ({_platform_values})")
        print("  uninstall               remove graphify from all detected platforms in one shot")
        print("    --purge                 also delete graphify-out/ directory")
        print("  path \"A\" \"B\"            shortest path between two nodes in graph.json")
        print("    --graph <path>          path to graph.json (default graphify-out/graph.json)")
        print("    --directed              force a directed search (the default;")
        print("                            the JSON 'directed' flag is NOT consulted)")
        print("    --undirected            ignore edge direction")
        print("  explain \"X\"             plain-language explanation of a node and its neighbors")
        print("    --all                   list every connection (default: the 20 most connected)")
        print("    --graph <path>          path to graph.json (default graphify-out/graph.json)")
        print("  section \"X\"             print the text of a Markdown section (heading and subsections)")
        print("                            \"docs/api.md#X\" picks X in one file when several share it")
        print("    --max-chars N           cap on printed characters (default 8000)")
        print("    --graph <path>          path to graph.json (default graphify-out/graph.json)")
        print("  diagnose multigraph     report same-endpoint edge collapse risk in graph.json")
        print("    --graph <path>          path to graph/extraction JSON")
        print("                            (default graphify-out/graph.json)")
        print("    --json                  emit machine-readable JSON")
        print("    --max-examples N        max same-endpoint examples to print (default 5)")
        print("    --directed              force directed post-build simulation")
        print("    --undirected            force undirected post-build simulation")
        print("                            (default follows JSON directed flag;")
        print("                             raw extraction with no flag defaults directed)")
        print("    --extract-path PATH     extractor source for suppression scan")
        print("  clone <github-url>      clone a GitHub repo locally and print its path for /graphify")
        print("    --branch <branch>       checkout a specific branch (default: repo default)")
        print("    --out <dir>             clone to a custom directory (default: ~/.graphify/repos/<owner>/<repo>)")
        print("  merge-driver <base> <current> <other>  git merge driver: union-merge two graph.json files (set up via hook install)")
        print("  merge-graphs <g1> <g2>  merge two or more graph.json files into one cross-repo graph")
        print("    --out <path>            output path (default: graphify-out/merged-graph.json)")
        print("    --previous <path>       restore the previous merged clustering's community ids")
        print("                            (by node id) instead of each input's own per-source ids,")
        print("                            so a later cluster-only run reuses labels correctly")
        print("  add <url>               fetch a URL and save it to ./raw, then update the graph")
        print("    --author \"Name\"         tag the author of the content")
        print("    --contributor \"Name\"    tag who added it to the corpus")
        print("    --dir <path>            target directory (default: ./raw)")
        print("  watch <path>            watch a folder and rebuild the graph on code changes")
        print("  update <path>           re-extract code files and update the graph (no LLM needed)")
        print("    --force                 overwrite graph.json even if the rebuild has fewer nodes")
        print("                            (also: GRAPHIFY_FORCE=1 env var; use after refactors that delete code)")
        print("    --no-cluster            skip clustering, write raw extraction only")
        print("    --history               also fold the rebuilt graph into the bitemporal")
        print("                            history sidecar (graphify-out/history.json)")
        print("  history <subcommand>    query the bitemporal history (valid/tx/commit axes, never deletes)")
        print("    stats                   live vs tombstoned fact counts")
        print("    timeline <selector>     version history of a node id/label or edge")
        print("    as-of <ISO> [--tx ISO]  materialize the graph as of a valid/transaction time")
        print("    at-commit <sha>         materialize the graph exactly as it was at a git commit")
        print("    cite <selector>         show the source lines backing a fact (git-accurate)")
        print("                            [--at-commit SHA | --as-of ISO] [--repo PATH] [--context N]")
        print("    neighbors <node-id>     the edges/nodes incident to a node in a chosen view")
        print("                            [--at-commit SHA | --as-of ISO] [--store DB]")
        print("    export-sqlite <db>      write history to an indexed sqlite store (streamed queries)")
        print("    as-of/at-commit --store <db>   answer from the sqlite store, not the JSON blob")
        print("    ingest <graph.json>     fold a graph into history with a conflict policy")
        print("                            [--policy tx-latest|confidence|valid-latest] [--partial]")
        print("  cluster-only <path>     rerun clustering on an existing graph.json and regenerate report")
        print("    --no-viz                skip graph.html generation (useful for >5000 node graphs / CI)")
        print("    --graph <path>          path to graph.json (default <path>/graphify-out/graph.json)")
        print("    --no-label              keep 'Community N' placeholders (skip LLM community naming)")
        print("    --backend=<name>        backend to use for community naming (default: auto-detect)")
        print("    --model=<name>          model to use for community naming (claude-cli also reads GRAPHIFY_CLAUDE_CLI_MODEL)")
        print("    --max-concurrency=N     parallel community-labeling LLM calls (default 4; forced to 1 for ollama/claude-cli)")
        print("    --batch-size=N          communities per labeling LLM call (default 100, sized for ~16k context; use 40 for 8k)")
        print("  label <path>            (re)name communities with the configured LLM backend, regenerate report")
        print("    --missing-only         keep existing labels and only name missing/placeholder communities")
        print("    --backend=<name>        backend to use (default: auto-detect from API keys)")
        print("    --model=<name>          model to use for community naming (claude-cli also reads GRAPHIFY_CLAUDE_CLI_MODEL)")
        print("    --max-concurrency=N     parallel labeling LLM calls (default 4; forced to 1 for ollama/claude-cli)")
        print("    --batch-size=N          communities per labeling LLM call (default 100)")
        print("  query \"<question>\"       BFS traversal of graph.json for a question")
        print("    --dfs                   use depth-first instead of breadth-first")
        print("    --context C             explicit edge-context filter (repeatable)")
        print("    --seed X                start at node X (id, label or file path; repeatable)")
        print("                            instead of the question's keyword matches")
        print("    --budget N, --budget=N  cap output at N tokens (default 2000)")
        print("    --depth N, --depth=N    traversal depth 1-6 (default 2)")
        print("                            absent options use the selected graph project's .graphifyrc")
        print("                            query_budget / query_depth. Explicit options override project values.")
        print("    --graph <path>          path to graph.json (default graphify-out/graph.json)")
        print("  query, path and explain exit 0 with an answer, 3 when a name is ambiguous")
        print("  (the candidates are listed), 4 when no node matches")
        print("  affected \"X\"             reverse traversal to find nodes impacted by X")
        print("    --relation R            edge relation to traverse in reverse (repeatable)")
        print("    --depth N               reverse traversal depth (default 2)")
        print("    --graph <path>          path to graph.json (default graphify-out/graph.json)")
        print("  terse file:line lookups (read graph.json only; far cheaper than query):")
        print("  def NAME                where NAME is defined (file:line + source line; lists all if ambiguous)")
        print("  callers NAME            every call site into NAME, then an rg cross-check")
        print("    --depth N               also show callers-of-callers, indented per hop (default 1)")
        print("  callees NAME            call sites out of NAME")
        print("  chain FROM TO           shortest call path FROM->TO, one hop per line")
        print("  importers FILE_OR_MODULE  files that import it")
        print("  tests NAME              test files that exercise NAME")
        print("  outline FILE            the file's symbols with line numbers")
        print("    NAME accepts Class.method or FILE:NAME to disambiguate; all take --graph <path>")
        print("  god-nodes               list the most connected nodes (architectural hubs)")
        print("    --top N                 how many to show (default 10)")
        print("    --graph <path>          path to graph.json (default graphify-out/graph.json)")
        print("    --json                  emit JSON instead of text")
        print("  cycles                  detect circular import dependencies at the file level")
        print("    --max-length N          maximum cycle length to report (default 5)")
        print("    --top N                 maximum number of cycles to show (default 20)")
        print("    --graph <path>          path to graph.json (default graphify-out/graph.json)")
        print("    --json                  emit JSON instead of text")
        print("  prs                     PR dashboard: CI state, review status, worktree mapping")
        print("  save-result             save a Q&A result to graphify-out/memory/ for graph feedback loop")
        print("    --question Q            the question asked")
        print("    --answer A              the answer to save")
        print(
            "    --type T                query type: query|path_query|explain (default: query)"
        )
        print("    --nodes N1 N2 ...       source node labels cited in the answer")
        print("    --outcome O             work-memory signal: useful|dead_end|corrected")
        print("    --correction TEXT       what the right answer was (pairs with --outcome corrected)")
        print("    --memory-dir DIR        memory directory (default: graphify-out/memory)")
        print("  reflect                 aggregate graphify-out/memory/ outcomes into a deterministic lessons doc")
        print("    --memory-dir DIR        memory directory (default: graphify-out/memory)")
        print("    --out FILE              output path (default: graphify-out/reflections/LESSONS.md)")
        print("    --graph PATH            graph.json, for community grouping + dropping stale nodes (optional)")
        print("    --analysis PATH         .graphify_analysis.json (optional, auto-detected next to --graph)")
        print("    --labels PATH           .graphify_labels.json (optional, auto-detected next to --graph)")
        print("    --half-life-days N      signal weight halves every N days (default 30)")
        print("    --min-corroboration N   distinct useful results to prefer a node (default 2)")
        print("  check-update <path>     check needs_update flag and notify if semantic re-extraction is pending (cron-safe)")
        print("  tree                    emit a D3 v7 collapsible-tree HTML for graph.json")
        print("    --graph PATH            path to graph.json (default graphify-out/graph.json)")
        print("    --output HTML           output path (default graphify-out/GRAPH_TREE.html)")
        print("    --root PATH             filesystem root for the hierarchy")
        print("    --max-children N        cap children per node (default 200)")
        print("    --top-k-edges N         per-symbol outbound edges in inspector (default 12)")
        print("    --label NAME            project label in header")
        print("  extract <path>          headless full extraction (AST + semantic LLM) for CI/scripts")
        print("    --backend B             gemini|kimi|claude|openai|deepseek|ollama (default: whichever API key is set)")
        print("                            openai also reaches self-hosted OpenAI-compatible servers (llama.cpp,")
        print("                            vLLM, LM Studio): set OPENAI_BASE_URL (e.g. http://localhost:8080/v1)")
        print("                            and OPENAI_MODEL to the model name your server serves")
        print("                            claude also reaches custom Anthropic-compatible endpoints (LiteLLM")
        print("                            proxy, gateways): set ANTHROPIC_BASE_URL and ANTHROPIC_MODEL")
        print("                            GRAPHIFY_CLAUDE_PROMPT_CACHE=0 disables Claude system-prompt caching")
        print("                            (default: enabled; set 1 to explicitly enable)")
        print("    --model M               override backend default model")
        print("    --mode deep             aggressive INFERRED-edge semantic extraction")
        print("    --force                 full re-scan and re-dispatch: skip the incremental")
        print("                            manifest gate and semantic cache reads (env: GRAPHIFY_FORCE=1)")
        print("    --max-workers N         AST extraction subprocess count (default: cpu_count)")
        print("    --token-budget N        per-chunk token cap for semantic extraction (default: 60000)")
        print("    --max-concurrency N     parallel semantic chunks in flight (default: 4; set 1 for local LLMs)")
        print("    --api-timeout S         per-request timeout in seconds for the LLM client (default: 600)")
        print("    --out DIR, --output DIR output dir (default: <path>); writes <DIR>/graphify-out/")
        print("    --google-workspace      export .gdoc/.gsheet/.gslides shortcuts via gws before extraction")
        print("    --no-gitignore         ignore .gitignore and .git/info/exclude (prioritizes .graphifyignore)")
        print("    --no-cluster            skip clustering, write raw extraction only")
        print("    --code-only             index code (local AST, no API key) and skip doc/paper/image files")
        print("    --postgres DSN          extract schema from a live PostgreSQL database")
        print("                            maps tables, views, functions + FK relationships;")
        print("                            column-level detail is not represented in the graph")
        print("    --cargo                 extract crate→crate deps from Cargo.toml")
        print("    --global                also merge the resulting graph into the global graph")
        print("    --as <tag>              repo tag for --global (default: target directory name)")
        print("  provider [list|show|add|remove]  manage custom LLM providers")
        print("  global add <graph.json>  add/update a project graph in the global graph (~/.graphify/global-graph.json)")
        print("    --as <tag>               repo tag (default: parent directory name)")
        print("  global remove <tag>      remove a repo's nodes from the global graph")
        print("  global list              list repos in the global graph")
        print("  global path              print path to the global graph file")
        print("  benchmark [graph.json]  measure token reduction vs naive full-corpus approach")
        print("  usage                   where Claude Code tokens went: models, days, projects, context size, re-reads")
        print("    --days N                only the last N days")
        print("    --project SUBSTR        only projects whose name contains SUBSTR")
        print("    --json                  machine-readable output")
        print("    --html [PATH]           write a self-contained HTML report (default graphify-out/usage.html)")
        print("  handoff                 write graphify-out/HANDOFF.md so a fresh session can replace a bloated one")
        print("  token-guard install     add context-saving Claude Code hooks (re-read guard, context budget, Bash output cap, daily savings notice)")
        print("    --project               write to ./.claude/settings.json instead of the user settings")
        print("  token-guard uninstall   remove those hooks")
        print("  token-guard status      show whether those hooks are installed")
        print("  token-guard savings     what the hooks kept out of context per day [--days N] [--json]")
        print("  export html             emit interactive graph.html [--graph PATH] [--labels PATH] [--node-limit N, default 5000] [--no-viz]")
        print("  export callflow-html    emit Mermaid-based architecture/call-flow HTML")
        print("                          [GRAPH|DIR] [--graph PATH] [--labels PATH] [--report PATH] [--sections PATH] [--output HTML]")
        print("                          [--lang auto|zh-CN|en] [--max-sections N] [--diagram-scale N]")
        print("  export obsidian         emit Obsidian vault notes + canvas [--graph PATH] [--labels PATH] [--dir PATH]")
        print("  export wiki             emit wiki markdown articles [--graph PATH] [--labels PATH]")
        print("  export svg              emit graph.svg [--graph PATH] [--labels PATH]")
        print("  export graphml          emit GraphML [--graph PATH]")
        print("  export neo4j            emit Cypher or push to Neo4j [--graph PATH] [--push URI] [--user U] [--password P]")
        print("                          (or set NEO4J_PASSWORD instead of --password to keep it off argv)")
        print("  export falkordb         emit Cypher or push to FalkorDB [--graph PATH] [--push URI] [--user U] [--password P]")
        print("                          (or set FALKORDB_PASSWORD instead of --password to keep it off argv)")
        print("  hook install            install post-commit/post-checkout/post-merge/post-rewrite git hooks (all platforms)")
        print("  hook uninstall          remove git hooks")
        print("  hook status             check if git hooks are installed")
        print(
            "  gemini install          write GEMINI.md section + BeforeTool hook (Gemini CLI)"
        )
        print("  gemini uninstall        remove GEMINI.md section + BeforeTool hook")
        print("  cursor install          write .cursor/rules/graphify.mdc (Cursor)")
        print("  cursor uninstall        remove .cursor/rules/graphify.mdc")
        print("  claude install          write graphify section to CLAUDE.md (or the AGENTS.md Claude Code reads) + PreToolUse hook")
        print("  claude uninstall        remove graphify section from CLAUDE.md + PreToolUse hook")
        print("  codebuddy install       write graphify section to CODEBUDDY.md + PreToolUse hook (CodeBuddy)")
        print("  codebuddy uninstall     remove graphify section from CODEBUDDY.md + PreToolUse hook")
        print("  codex install           write graphify section to AGENTS.md (Codex)")
        print("  codex uninstall         remove graphify section from AGENTS.md")
        print(
            "  opencode install        write graphify section to AGENTS.md + tool.execute.before plugin (OpenCode)"
        )
        print(
            "  opencode uninstall      remove graphify section from AGENTS.md + plugin"
        )
        print(
            "  kilo install            install native Kilo skill + command + AGENTS.md + .kilo plugin"
        )
        print(
            "  kilo uninstall          remove native Kilo skill + command + AGENTS.md + .kilo plugin"
        )
        print("  aider install           write graphify section to AGENTS.md (Aider)")
        print("  aider uninstall         remove graphify section from AGENTS.md")
        print("  amp install             copy graphify skill + write AGENTS.md section (Amp)")
        print("  amp uninstall           remove graphify skill + AGENTS.md section (Amp)")
        print(
            "  copilot install         copy graphify skill to ~/.copilot/skills (GitHub Copilot CLI)"
        )
        print("  copilot uninstall       remove graphify skill from ~/.copilot/skills")
        print(
            "  vscode install          configure VS Code Copilot Chat (skill + .github/copilot-instructions.md)"
        )
        print("  vscode uninstall        remove VS Code Copilot Chat configuration")
        print(
            "  claw install            write graphify section to AGENTS.md (OpenClaw)"
        )
        print("  claw uninstall          remove graphify section from AGENTS.md")
        print(
            "  droid install           write graphify section to AGENTS.md (Factory Droid)"
        )
        print("  droid uninstall         remove graphify section from AGENTS.md")
        print("  trae install            write graphify section to AGENTS.md (Trae)")
        print("  trae uninstall          remove graphify section from AGENTS.md")
        print("  trae-cn install         write graphify section to AGENTS.md (Trae CN)")
        print("  trae-cn uninstall       remove graphify section from AGENTS.md")
        print(
            "  antigravity install     write .agents/rules + .agents/workflows + skill (Google Antigravity)"
        )
        print(
            "  antigravity uninstall   remove .agents/rules, .agents/workflows, and skill"
        )
        print(
            "  hermes install          write skill to ~/.hermes/skills/graphify/ (Hermes)"
        )
        print("  hermes uninstall        remove skill from ~/.hermes/skills/graphify/")
        print(
            "  kiro install            write skill to .kiro/skills/graphify/ + steering file (Kiro IDE/CLI)"
        )
        print("  kiro uninstall          remove skill + steering file")
        print("  pi install              write skill to ~/.pi/agent/skills/graphify/ (Pi coding agent)")
        print("  pi uninstall            remove skill from ~/.pi/agent/skills/graphify/")
        print("  pi guard install        register the native Pi guard extension via `pi install`")
        print("  pi guard uninstall      unregister it via `pi remove`")
        print("  pi guard path           print the guard package path (e.g. for `omp plugin install`)")
        print("  devin install           write skill to ~/.config/devin/skills/graphify/ (Devin CLI)")
        print("  devin uninstall         remove skill from ~/.config/devin/skills/graphify/")
        print()
        print("Prefer a hosted version? Graphify Cloud has a free plan, no card required:")
        print("https://app.graphify.com/signup?utm_source=cli&utm_medium=terminal&utm_campaign=oss&utm_content=help")
        print()
        return

    cmd = sys.argv[1]

    # Universal help guard: -h/--help/-? anywhere after the command shows help
    # and stops — prevents flags from silently triggering destructive subcommands
    # (e.g. "cursor install --help" was silently installing into Cursor, #821).
    # Exempt: free-text commands (user string may contain these tokens), and
    # "install"/"uninstall" which have their own per-subcommand help handlers.
    if cmd not in _FREE_TEXT_CMDS and any(a in _help_flags for a in sys.argv[2:]):
        print(f"Run 'graphify --help' for full usage.")
        return

    if dispatch_install_cli(cmd):
        return
    dispatch_command(cmd)


if __name__ == "__main__":
    main()
