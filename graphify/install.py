"""graphify install/uninstall subsystem.

The per-platform skill/hook installers and uninstallers, extracted verbatim from
graphify/__main__.py so the CLI dispatcher (`main`) stays readable. Import path is
unchanged: `graphify.__main__` re-exports every name defined here, so
`from graphify.__main__ import claude_install` (etc.) keeps working.

Lives at graphify/install.py (same package dir as __main__) on purpose: the
installers resolve packaged assets via `Path(__file__).parent / "always_on"` and
`/ "skills"`, which only works from within the graphify/ directory.
"""

from __future__ import annotations
import contextlib
import errno
import functools
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import NamedTuple, NoReturn

if sys.platform == "win32":
    import msvcrt
    fcntl = None
else:
    import fcntl
    msvcrt = None

try:
    from importlib.metadata import version as _pkg_version

    __version__ = _pkg_version("graphifyy")
except Exception:
    __version__ = "unknown"

from graphify.paths import GRAPHIFY_OUT as _GRAPHIFY_OUT
from graphify.paths import os_replace_with_fallback as _os_replace_with_fallback
from graphify.paths import write_text_atomic as _write_text_atomic


def _skill_lock_path(skill_dir: Path) -> Path:
    """The lock file for ``skill_dir``, kept out of the skill directory.

    Inside it, a project-scope install would leave the file in the user's
    repository, and uninstall would have to delete a file another process may
    still hold - letting that process and a new one both own the lock.
    """
    try:
        real = skill_dir.resolve()
    except (OSError, RuntimeError):  # symlink loop
        real = skill_dir.absolute()
    digest = hashlib.sha256(os.path.normcase(str(real)).encode("utf-8")).hexdigest()[:16]
    return Path.home() / ".cache" / "graphify" / "skill-locks" / f"{digest}.lock"


# Lock files this thread holds: the CLI's refresh takes the lock and then calls
# _copy_skill_file, which takes it again. Per thread, so another thread of the
# same process still waits its turn.
_held_skill_locks = threading.local()


def _try_skill_lock(fh) -> bool:
    """Take the lock on ``fh`` without waiting; False if another process holds it.

    Raises OSError when the file system cannot lock at all (e.g. some network
    mounts).
    """
    try:
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError as exc:
        if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
            return False
        raise
    return True


def _release_skill_lock(fh) -> None:
    with contextlib.suppress(OSError):
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        else:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)


@contextlib.contextmanager
def _skill_lock(skill_dir: Path, *, wait: bool = True):
    """Serialize every process that writes ``skill_dir``.

    Install, uninstall and the CLI's stale-skill refresh (#1805) all write the
    same files and stage through fixed ``SKILL.md.tmp`` / ``references.tmp``
    names, so two of them at once would write through each other - and an
    uninstall racing a refresh could see the refresh put the skill back.

    Yields True while this process holds the lock. With ``wait`` off (the
    refresh) it yields False instead of waiting when another process holds it.
    It yields None when locking is unavailable here (no writable cache
    directory, a file system that refuses to lock): install and uninstall then
    go ahead unlocked, as they did before the lock existed; the refresh skips.

    An OS lock (flock / msvcrt.locking): the OS releases it however the holder
    exits, so a crash or a kill never leaves the directory locked and there is
    no staleness timeout to guess. The lock file is never deleted.
    """
    path = _skill_lock_path(skill_dir)
    held = _held_skill_locks.__dict__.setdefault("paths", set())
    if path in held:
        yield True
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(path, "a+b")
    except OSError:
        fh = None
    if fh is None:
        yield None
        return
    with fh:
        try:
            locked = _try_skill_lock(fh)
            while not locked and wait:
                time.sleep(0.05)
                locked = _try_skill_lock(fh)
        except OSError:
            locked = None
        if not locked:
            yield locked
            return
        held.add(path)
        try:
            yield True
        finally:
            held.discard(path)
            _release_skill_lock(fh)


def _write_version_stamp(skill_dst: Path, version: str) -> None:
    """Atomically write ``.graphify_version`` beside ``skill_dst``.

    Matches the SKILL.md install path: unique temp file in the same directory,
    then ``os.replace``. Unlike ``Path.write_text`` (and unlike
    ``paths.write_text_atomic``, which resolves through symlinks), ``os.replace``
    replaces a managed symlink in place — consistent with SKILL.md /
    ``references/`` and crash-safe against a half-written stamp (#3286).
    """
    version_file = skill_dst.parent / ".graphify_version"
    fd, tmp_name = tempfile.mkstemp(
        dir=str(skill_dst.parent),
        prefix=".graphify_version.",
        suffix=".tmp",
    )
    tmp = Path(tmp_name)
    fd_closed = False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fd_closed = True
            fh.write(version)
        with contextlib.suppress(OSError):
            if version_file.exists() and not version_file.is_symlink():
                os.chmod(tmp, stat.S_IMODE(version_file.stat().st_mode))
        _os_replace_with_fallback(tmp, version_file)
    finally:
        if not fd_closed:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


@functools.lru_cache(maxsize=None)
def _always_on(basename: str) -> str:
    """Read a packaged always-on instruction block from graphify/always_on/.

    The six always-on blocks (CLAUDE.md / AGENTS.md / GEMINI.md / VS Code
    Copilot instructions / Antigravity rules / Kiro steering) live as committed
    markdown next to this module, generated by tools/skillgen from a single
    human-edited fragment and guarded against drift by ``skillgen --check``. The
    installer injects them verbatim via ``_replace_or_append_section``, so the
    bytes here must match the former triple-quoted constant exactly — the
    always-on-roundtrip validator proves that.
    """
    path = Path(__file__).parent / "always_on" / f"{basename}.md"
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        # Defer to use-time so a missing/corrupt packaged block can't crash module
        # import (which would brick every CLI command, not just install). Reached
        # only by an install/integration path that actually needs this block.
        raise RuntimeError(
            f"graphify install is incomplete: missing always-on block '{basename}' "
            f"at {path}. Reinstall graphifyy (e.g. `uv tool install --reinstall graphifyy`)."
        ) from exc
def _platform_skill_destination(platform_name: str, *, project: bool = False, project_dir: Path | None = None) -> Path:
    """Return the skill destination for a platform and scope."""
    if platform_name == "gemini":
        if project:
            return (project_dir or Path(".")) / ".gemini" / "skills" / "graphify" / "SKILL.md"
        # Gemini CLI reads ~/.gemini/skills on every OS. ~/.agents/skills is the
        # `agents` platform's destination, and sharing it let each platform
        # overwrite and uninstall the other's skill (#2800).
        return Path.home() / ".gemini" / "skills" / "graphify" / "SKILL.md"

    if platform_name == "opencode":
        if project:
            return (project_dir or Path(".")) / ".opencode" / "skills" / "graphify" / "SKILL.md"
        return Path.home() / ".config" / "opencode" / "skills" / "graphify" / "SKILL.md"

    if platform_name == "hermes":
        if project:
            return (project_dir or Path(".")) / ".hermes" / "skills" / "graphify" / "SKILL.md"
        # On Windows, Hermes scans %LOCALAPPDATA%\hermes\skills, not ~/.hermes (#1403).
        if platform.system() == "Windows":
            local_appdata = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
            return local_appdata / "hermes" / "skills" / "graphify" / "SKILL.md"
        return Path.home() / ".hermes" / "skills" / "graphify" / "SKILL.md"

    if platform_name == "devin":
        if project:
            return (project_dir or Path(".")) / ".devin" / "skills" / "graphify" / "SKILL.md"
        return Path.home() / ".config" / "devin" / "skills" / "graphify" / "SKILL.md"

    if platform_name == "amp":
        if project:
            return (project_dir or Path(".")) / ".agents" / "skills" / "graphify" / "SKILL.md"
        return Path.home() / ".config" / "agents" / "skills" / "graphify" / "SKILL.md"

    if platform_name == "pi":
        # Pi reads project skills from ./.pi/skills; ~/.pi/agent/skills is the
        # user-scope path only. Writing the $HOME shape into a project left the
        # skill where Pi never looks, with no error (#5011).
        if project:
            return (project_dir or Path(".")) / ".pi" / "skills" / "graphify" / "SKILL.md"
        return Path.home() / _PLATFORM_CONFIG["pi"]["skill_dst"]

    if platform_name == "agents":
        # The generic Agent-Skills target: project ./.agents/skills, global the
        # spec's user-global ~/.agents/skills (read by `npx skills` and compliant
        # frameworks), NOT amp's ~/.config/agents/skills.
        if project:
            return (project_dir or Path(".")) / ".agents" / "skills" / "graphify" / "SKILL.md"
        return Path.home() / ".agents" / "skills" / "graphify" / "SKILL.md"

    if platform_name in ("antigravity", "antigravity-windows"):
        if project:
            return (project_dir or Path(".")) / ".agents" / "skills" / "graphify" / "SKILL.md"
        # Global Antigravity skill dir (all workspaces): ~/.gemini/config/skills/
        return Path.home() / ".gemini" / "config" / "skills" / "graphify" / "SKILL.md"

    if platform_name == "dsh":
        # dsh discovers project skills at ./.dsh/skills and user skills under its
        # own home, which $DSH_HOME relocates (default ~/.dsh). Reading the env
        # var here keeps the skill, the hook config and the patch layer in the
        # same dsh home.
        if project:
            return (project_dir or Path(".")) / ".dsh" / "skills" / "graphify" / "SKILL.md"
        return _dsh_home() / "skills" / "graphify" / "SKILL.md"

    cfg = _PLATFORM_CONFIG[platform_name]
    if project:
        return (project_dir or Path(".")) / cfg["skill_dst"]

    if platform_name in ("claude", "windows") and os.environ.get("CLAUDE_CONFIG_DIR"):
        return Path(os.environ["CLAUDE_CONFIG_DIR"]) / "skills" / "graphify" / "SKILL.md"
    return Path.home() / cfg["skill_dst"]
def _packaged_skill_refs_dir(platform_name: str) -> Path | None:
    """Return the packaged references source dir for a progressive platform, else None.

    A platform opts into progressive disclosure by setting ``skill_refs`` in its
    ``_PLATFORM_CONFIG`` entry. The value names a bundle under
    ``graphify/skills/<bundle>/references/``. Reuse keys (e.g. trae-cn) point at
    their twin's bundle.

    ``gemini`` has no ``_PLATFORM_CONFIG`` entry: it installs claude's
    ``skill.md`` body verbatim (see ``_copy_skill_file``). Since that body is the
    lean progressive core that links to ``references/``, gemini needs claude's
    references/ sidecar too, or its SKILL.md ships with dead pointers. So gemini
    resolves to the claude bundle rather than opting out.

    Bundles ship one platform-group at a time. A host whose bundle directory
    ``graphify/skills/<bundle>/`` is not in this build has not gone progressive
    yet, so this returns None and the host installs today's monolithic SKILL.md
    with no references/ sidecar. Only when the bundle directory IS present does
    this return the references path; if that directory then lacks its
    ``references/`` subdir, ``_copy_skill_file`` hard-fails (a malformed bundle,
    the empty-sidecar regression the wheel-content test also guards).
    """
    if platform_name == "gemini":
        bundle = "claude"
    else:
        bundle = _PLATFORM_CONFIG[platform_name].get("skill_refs")
    if not bundle:
        return None
    bundle_dir = Path(__file__).parent / "skills" / bundle
    if not bundle_dir.is_dir():
        return None
    return bundle_dir / "references"
def _install_skill_references(skill_dst: Path, refs_src: Path) -> None:
    """Atomically install a packaged references/ sidecar next to SKILL.md.

    Stages the packaged dir into a unique temporary directory (copytree), drops
    any stale ``references/`` already on disk, then ``os.replace``-renames the
    staged dir into place. The rename is atomic on the same filesystem, so an
    interrupted install never leaves a half-written references/ visible to the
    agent.
    """
    refs_dst = skill_dst.parent / "references"
    legacy_staged = skill_dst.parent / "references.tmp"
    if not legacy_staged.is_symlink() and legacy_staged.is_dir():
        shutil.rmtree(legacy_staged, ignore_errors=True)
    staging_root = Path(
        tempfile.mkdtemp(dir=str(skill_dst.parent), prefix=".references.", suffix=".tmp")
    )
    refs_staged = staging_root / "references"
    try:
        shutil.copytree(refs_src, refs_staged)
        # copytree preserves the source's mode bits, and a packaged bundle can
        # be read-only: a Nix store path, a root-owned site-packages, a
        # container image layer. Renaming a directory needs write permission on
        # the directory itself, to update its ".." entry, so the os.replace
        # below would fail with EACCES. Restore owner-write on the staged copy.
        for path in (refs_staged, *refs_staged.rglob("*")):
            path.chmod(path.stat().st_mode | stat.S_IWUSR)
        if refs_dst.is_symlink():
            refs_dst.unlink()
        elif refs_dst.exists():
            shutil.rmtree(refs_dst)
        os.replace(refs_staged, refs_dst)
    finally:
        if staging_root.is_symlink():
            with contextlib.suppress(OSError):
                staging_root.unlink()
        elif staging_root.exists():
            shutil.rmtree(staging_root, ignore_errors=True)
def _copy_skill_file(platform_name: str, *, project: bool = False, project_dir: Path | None = None) -> Path:
    """Copy a packaged skill file and write its version stamp.

    For progressive platforms (those with ``skill_refs`` set), the packaged
    ``references/`` sidecar is installed alongside SKILL.md and the single
    ``.graphify_version`` stamp covers both. For monolith platforms (no
    ``skill_refs``), any orphan ``references/`` left by a prior progressive
    install is removed so the on-disk layout matches the package.
    """
    skill_file = "skill.md" if platform_name == "gemini" else _PLATFORM_CONFIG[platform_name]["skill_file"]
    skill_src = Path(__file__).parent / skill_file
    if not skill_src.exists():
        print(f"error: {skill_file} not found in package - reinstall graphify", file=sys.stderr)
        sys.exit(1)

    refs_src = _packaged_skill_refs_dir(platform_name)
    if refs_src is not None and not refs_src.exists():
        # Progressive platform declared a references bundle that is missing from
        # the package. Fail loud rather than silently shipping an empty sidecar.
        print(
            f"error: references for '{platform_name}' not found in package "
            f"({refs_src}) - reinstall graphify",
            file=sys.stderr,
        )
        sys.exit(1)

    skill_dst = _platform_skill_destination(platform_name, project=project, project_dir=project_dir)
    with _skill_lock(skill_dst.parent):
        skill_dst.parent.mkdir(parents=True, exist_ok=True)

        # Install the references/ sidecar (or clear an orphan one) BEFORE writing
        # SKILL.md, so SKILL.md is the last artifact laid down. An install that is
        # interrupted partway then leaves no SKILL.md rather than a SKILL.md that
        # points at an absent references/ dir.
        if refs_src is not None:
            _install_skill_references(skill_dst, refs_src)
            print(f"  references       ->  {skill_dst.parent / 'references'}")
        else:
            # Monolith (or progressive-with-no-refs): clear any orphan references/.
            orphan_refs = skill_dst.parent / "references"
            if orphan_refs.exists():
                shutil.rmtree(orphan_refs)

        # A SKILL.md that differs from what is about to be written may carry the
        # user's local edits (a tuned description:, extra guidance); replacing it
        # wholesale with only "skill installed ->" for output read like a no-op
        # while the edits were gone (#3144). Keep one .bak beside it and say so.
        # Every upgrade differs too - the .bak is overwritten each install, so it
        # always holds exactly the previous copy.
        try:
            if skill_dst.exists() and skill_dst.read_bytes() != skill_src.read_bytes():
                backup = skill_dst.with_suffix(skill_dst.suffix + ".bak")
                shutil.copy2(skill_dst, backup)
                print(f"  previous copy    ->  {backup} (differed from the packaged skill)")
        except OSError:
            pass  # a failed backup must not block the install
        # SKILL.md last (crash-safety), via an atomic temp + rename.
        fd, tmp_name = tempfile.mkstemp(
            dir=str(skill_dst.parent),
            prefix=f".{skill_dst.name}.",
            suffix=".tmp",
        )
        tmp_dst = Path(tmp_name)
        fd_closed = False
        try:
            with os.fdopen(fd, "wb") as dst_fh:
                fd_closed = True
                with open(skill_src, "rb") as src_fh:
                    shutil.copyfileobj(src_fh, dst_fh)
            shutil.copymode(skill_src, tmp_dst)
            _os_replace_with_fallback(tmp_dst, skill_dst)
        finally:
            if not fd_closed:
                with contextlib.suppress(OSError):
                    os.close(fd)
            with contextlib.suppress(OSError):
                tmp_dst.unlink(missing_ok=True)

        _write_version_stamp(skill_dst, __version__)
        print(f"  skill installed  ->  {skill_dst}")
    return skill_dst
def _remove_skill_file(platform_name: str, *, project: bool = False, project_dir: Path | None = None) -> bool:
    """Remove a platform skill file and its version stamp without touching other scopes."""
    skill_dst = _platform_skill_destination(platform_name, project=project, project_dir=project_dir)
    removed = False
    with _skill_lock(skill_dst.parent):
        if skill_dst.exists():
            skill_dst.unlink()
            print(f"  skill removed    ->  {skill_dst}")
            removed = True
        version_file = skill_dst.parent / ".graphify_version"
        if version_file.exists():
            version_file.unlink()
            removed = True
        refs_dir = skill_dst.parent / "references"
        if refs_dir.exists():
            shutil.rmtree(refs_dir)
            removed = True
        for d in (skill_dst.parent, skill_dst.parent.parent, skill_dst.parent.parent.parent):
            try:
                d.rmdir()
            except OSError:
                break
    return removed
def _project_scope_root(path: Path, project_dir: Path) -> Path:
    """Return the top-level project artifact for a project-scoped skill path."""
    try:
        rel = path.relative_to(project_dir)
    except ValueError:
        return path
    return project_dir / rel.parts[0] if rel.parts else path
def _is_graphify_skill_registration(section: "list[str]") -> bool:
    """Whether a `# graphify` section is the registration graphify writes.

    Every version of the registration has had the bullet naming the graphify
    skill and the `/graphify` trigger, which a hand-written section has no
    reason to repeat.
    """
    return any(
        line.strip().startswith("- **graphify** (`") and "Trigger: `/graphify`" in line
        for line in section
    )
def _skill_registration_sections(content: str) -> "list[list[str]]":
    """The body of each exact `# graphify` section, bounded as
    _remove_marker_section bounds it: up to the next H1."""
    lines = content.split("\n")
    sections = []
    for start, line in enumerate(lines):
        if line.strip() == _SKILL_REGISTRATION_MARKER:
            end = next(
                (j for j in range(start + 1, len(lines)) if lines[j].startswith("# ")),
                len(lines),
            )
            sections.append(lines[start + 1:end])
    return sections
def _remove_skill_registration(target: Path, prefix: str, *, only_graphify_written: bool = False) -> None:
    """Remove the skill registration _register_always_on_block wrote into *target*.

    *only_graphify_written* is for the user's global CLAUDE.md / CODEBUDDY.md,
    which every `graphify uninstall` visits, also for users who never installed
    the skill there. Only a `# graphify` section carrying graphify's
    registration bullet goes; a hand-written `# graphify` section stays, and a
    file holding both is left as is, with a hint, rather than guessed at.

    Degrades instead of raising, as the install side does (#3474): a CLAUDE.md
    that nix/home-manager links into a read-only store must not abort an
    uninstall halfway, with later platforms not yet cleaned.
    """
    try:
        if not target.exists():
            return
        # A file without the heading is never decoded or rewritten, so an
        # unrelated non-UTF-8 file draws no warning.
        if _SKILL_REGISTRATION_MARKER.encode("utf-8") not in target.read_bytes():
            return
        content, newline = _read_keep_newline(target)
        # A BOM would hide a heading on the first line; it is written back as found.
        bom = "﻿" if content.startswith("﻿") else ""
        content = content[len(bom):]
        if only_graphify_written:
            written = [_is_graphify_skill_registration(s) for s in _skill_registration_sections(content)]
            if not any(written):
                return
            if not all(written):
                print(
                    f"{prefix}left as is: {_shown_path(target)} also has a "
                    f"`{_SKILL_REGISTRATION_MARKER}` section graphify did not write",
                    file=sys.stderr,
                )
                print(
                    f"  hint: remove graphify's own `{_SKILL_REGISTRATION_MARKER}` block "
                    "(the one naming the graphify skill) by hand",
                    file=sys.stderr,
                )
                return
        # Match the exact H1 `# graphify` registration heading, never a substring of a
        # user's `## graphify`/`### graphify` (#2062). Section runs to the next H1.
        # _SKILL_REGISTRATION_MARKER is the single source of truth for this heading,
        # shared with _register_always_on_block so an insert and its removal always
        # agree on what they're matching (#3668).
        cleaned = _remove_marker_section(content, _SKILL_REGISTRATION_MARKER, boundary_prefix="# ")
        if cleaned is None:
            return
        # A symlink stays: writing through it cleans the file it points to.
        if cleaned or target.is_symlink():
            # The file's own line ending is restored, so the rest of its content is
            # never re-translated on write (#3668/#4360).
            _write_keep_newline(target, bom + cleaned + "\n", newline)
            print(f"{prefix}graphify skill registration removed from {_shown_path(target)}")
        else:
            target.unlink()
            print(f"{prefix}deleted {target}")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"{prefix}skipped: {exc.__class__.__name__}: {exc}", file=sys.stderr)
        print(
            f"  hint: remove the `{_SKILL_REGISTRATION_MARKER}` block from {target} "
            "manually to finish the uninstall",
            file=sys.stderr,
        )
def _remove_claude_skill_registration(project_dir: Path) -> None:
    """Remove the project-scoped Claude skill registration file/section."""
    _remove_skill_registration(project_dir / ".claude" / "CLAUDE.md", "  CLAUDE.md        ->  ")
    # `install --project` registers in AGENTS.md when Claude Code reads that file.
    for name in _CLAUDE_AGENTS_MD_FILES:
        _remove_skill_registration(project_dir / name, "  AGENTS.md        ->  ", only_graphify_written=True)
def _claude_global_registration() -> "tuple[Path, str]":
    """The CLAUDE.md a global (non-project) Claude install registers the skill in,
    and the skill path that registration names: the same choice install() makes.

    CLAUDE_CONFIG_DIR relocates both, as it does the skill copy (#527, #2694).
    """
    config = os.environ.get("CLAUDE_CONFIG_DIR")
    if config:
        config_dir = Path(config)
        return config_dir / "CLAUDE.md", str(config_dir / "skills" / "graphify" / "SKILL.md")
    return Path.home() / ".claude" / "CLAUDE.md", "~/.claude/skills/graphify/SKILL.md"
def _codebuddy_global_registration() -> Path:
    """The CODEBUDDY.md `install --platform codebuddy` registers the skill in."""
    return Path.home() / ".codebuddy" / "CODEBUDDY.md"
def _print_project_git_add_hint(paths: list[Path]) -> None:
    unique: list[str] = []
    for path in paths:
        text = path.as_posix().rstrip("/")
        if path.exists() and path.is_dir():
            text += "/"
        if text not in unique:
            unique.append(text)
    if not unique:
        return
    print()
    print("Project-scoped install. Add to version control:")
    print(f"  git add {' '.join(unique)}")
def _claude_pretooluse_hooks(strict: bool = False, project: bool = False) -> "list[dict]":
    """graphify's Claude/Codebuddy PreToolUse hooks, resolved at install time.

    The command invokes `graphify hook-guard <search|read>` via the absolute exe
    path (`_resolve_graphify_exe`) — or, for a project-scoped install, via the
    bare `graphify` command, since that config gets committed (#3129). Either
    form parses under sh, cmd.exe and PowerShell alike — this is the #522 fix,
    and mirrors the codex hook. Matchers are
    "Bash|Grep" and "Read|Glob" and the command always contains "graphify", so the
    existing install/uninstall filters find and replace both old bash hooks and
    these. "Grep" is in the search matcher because current Claude Code routes
    content search through its dedicated Grep tool, not Bash (#1986) — a
    Bash-only matcher never fired on the agent's primary search path.

    When ``strict`` is set, both hooks carry ``--strict`` so Read and dedicated
    Grep share one block per session; Bash and Glob remain advisory. The
    ``GRAPHIFY_HOOK_STRICT`` env var can force it on or off without a reinstall.

    Each entry carries a ``timeout`` (#3314): unset, Claude Code defaults a
    command hook to 600s, so a single wedged guard (a stuck filesystem, a
    hung subprocess) stalls the surrounding tool call for ten minutes on
    every Bash/Grep/Read/Glob call -- the four highest-frequency tools an
    agent uses. The guard itself measures ~170ms warm; 10s is generous
    headroom over that while still two orders of magnitude below the
    unset default.
    """
    exe = _quote_hook_path(_resolve_graphify_exe(project=project))
    read_cmd = f"{exe} hook-guard read" + (" --strict" if strict else "")
    search_cmd = f"{exe} hook-guard search" + (" --strict" if strict else "")
    return [
        {"matcher": "Bash|Grep",
         "hooks": [{"type": "command", "command": search_cmd, "timeout": 10}]},
        {"matcher": "Read|Glob",
         "hooks": [{"type": "command", "command": read_cmd, "timeout": 10}]},
    ]
def _claude_sessionstart_hooks(project: bool = False) -> "list[dict]":
    """graphify's Claude Code SessionStart hook: matcher "compact" only.

    Claude Code fires SessionStart with source "compact" after an auto or manual
    compaction, keeping the session id. The model has lost the earlier nudges by
    then, but their per-session budget is spent, so `hook-guard compact` resets
    it (and the strict-mode deny marker) and restates the graph in one line.
    Same command form and timeout as _claude_pretooluse_hooks; the command
    carries "hook-guard", so the install/uninstall filters recognise it.
    """
    exe = _quote_hook_path(_resolve_graphify_exe(project=project))
    return [
        {"matcher": "compact",
         "hooks": [{"type": "command", "command": f"{exe} hook-guard compact", "timeout": 10}]},
    ]
# Tokens that only ever appear in a command graphify itself writes: its
# `hook-guard <search|read|gemini>` and `hook-check` subcommands. Legacy
# installs shipped inline payloads instead, and their scaffolds - the POSIX
# `[ -f graphify-out/graph.json ]` guard, the Windows-safe `case x in *) ...
# graphify-out/ ... esac` wrapper, and Gemini's `python -c` guard - identify
# them. The scaffold matters: a user command that merely reads graphify's
# output dir is not graphify's.
_GRAPHIFY_LEGACY_HOOK = re.compile(
    r"graphify-out/graph\.json\s*\]"
    r"|case\s+x\s+in\s+\*\).*graphify-out/"
    r"|pathlib\.path\(['\"]graphify-out/graph\.json"
)
# The kinds `graphify hook-guard` actually dispatches on (`_run_hook_guard` in
# cli.py) - the tail match below accepts exactly these words and nothing else.
_GRAPHIFY_HOOK_KINDS = ("read", "search", "compact", "session", "gemini")

# graphify's hook commands are `<executable> hook-guard <kind>` (optionally with
# `--strict`) or `<executable> hook-check`, where the executable is always a
# command named `graphify`: the bare project-scope command, or a resolved path
# from pip, a venv, pipx, uv tool or homebrew (`graphify.exe`, or a `.cmd`/`.bat`
# shim, on Windows). The exact path is not part of the identity - it moves
# between install methods, and matching it meant a re-install appended a second
# full set of hooks instead of replacing the first (PR #5443 review, finding 2)
# - but the executable's own name is. So the first shell word, quoted or not,
# has to end in that name: matching the tail alone deleted a user's own command
# that happened to end in the same words (`mytool hook-check`), and a foreign
# tool that merely lives under a directory named `graphify` stays too.
_GRAPHIFY_HOOK_EXE = re.compile(
    r"""^(?:"(?:\\.|""|[^"\\])*[/\\])?(?:[^\s"']*[/\\])?graphify"""
    r"""(?:\.(?:exe|com|bat|cmd))?"?(?=\s|$)"""
)

_GRAPHIFY_HOOK_TAIL = re.compile(
    r"\b(?:hook-guard\s+(?:" + "|".join(_GRAPHIFY_HOOK_KINDS) + r")|hook-check)"
    r"(?:\s+--?[^\s]+)*\s*$"
)


def _is_graphify_hook_command(command: str) -> bool:
    """True when a hook ``command`` string is one graphify installed.

    Matches graphify's own guard/check subcommands (current installs) by their
    argv tail, but only when the command's first word - quoted or not - names
    the graphify executable, or a pre-#522 inline guard by its own scaffold
    (legacy installs). A command ending in our subcommand shape without the
    executable is foreign, even when it carries a legacy scaffold, so
    ``... && mytool hook-check`` is not ours. Deliberately command-scoped: the
    old ``"graphify" in str(group)`` match also caught an unrelated group whose
    command path merely contained the word "graphify" (#4359).
    """
    lowered = command.lower().strip()
    if _GRAPHIFY_HOOK_TAIL.search(lowered):
        return bool(_GRAPHIFY_HOOK_EXE.search(lowered))
    return bool(_GRAPHIFY_LEGACY_HOOK.search(lowered))


def _is_graphify_hook_entry(entry: object) -> bool:
    """True when a single ``hooks[]`` element is a graphify command entry.

    Non-dict and non-command entries are never graphify's (the old uninstall
    filter called ``.get`` on every entry and raised ``AttributeError`` on a
    plain string, #4359).
    """
    if not isinstance(entry, dict) or entry.get("type") != "command":
        return False
    command = entry.get("command")
    return isinstance(command, str) and _is_graphify_hook_command(command)


def _strip_graphify_hooks(groups: "list") -> "list":
    """Drop graphify's own hook entries from *groups*, keeping everything else.

    Only the individual entries graphify installed are removed, so a user
    command sharing graphify's group survives and a group is dropped only once
    removal leaves it with no hooks. Non-dict groups and non-list ``hooks`` are
    passed through untouched, and a group without a graphify entry is never
    rewritten. This replaces the old group-level ``"graphify" in str(group)``
    filter, which removed whole groups (and other tools' commands in them) and
    any unrelated group whose command path happened to contain the word (#4359).
    """
    kept: "list" = []
    for group in groups:
        if not isinstance(group, dict):
            kept.append(group)
            continue
        entries = group.get("hooks")
        if not isinstance(entries, list):
            kept.append(group)
            continue
        remaining = [e for e in entries if not _is_graphify_hook_entry(e)]
        if len(remaining) == len(entries):
            kept.append(group)  # nothing of ours in this group
        elif remaining:
            kept.append({**group, "hooks": remaining})
        # else: the group held only graphify commands -- drop it entirely.
    return kept
def _skill_registration(skill_path: str = "~/.claude/skills/graphify/SKILL.md") -> str:
    # Heading is "# graphify" (H1) to match _SKILL_REGISTRATION_MARKER, which
    # _register_always_on_block anchors its idempotent replace-or-append on.
    return (
        "# graphify\n"
        f"- **graphify** (`{skill_path}`) "
        "- any input to knowledge graph. Trigger: `/graphify`\n"
        "When the user types `/graphify`, use the installed graphify skill "
        "or instructions before doing anything else.\n"
    )
def _shown_path(path: Path) -> str:
    """Name *path* for install/uninstall output, plus the file it points to when it
    is a symlink. Writing through a symlinked CLAUDE.md edits the target, so
    printing only the link hid which file was changed (#3805)."""
    if path.is_symlink():
        return f"{path} -> {path.resolve()}"
    return str(path)
def _register_always_on_block(target: Path, prefix: str, registration: str) -> None:
    """Idempotently add or refresh an always-on registration in *target*, degrading
    instead of raising.

    Uses _replace_or_append_section (the same marker-anchored helper claude_install
    and gemini_install already use, here with the H1 boundary_prefix so it stays
    paired with _remove_claude_skill_registration's own H1 match) rather than a
    bare append, so a stale or edited block gets refreshed on re-install instead
    of the bare "graphify" substring check silently treating any unrelated
    mention of the word as already-registered and skipping every re-run (#3668).

    Written through the shared _read_keep_newline/_write_keep_newline pair, so an
    existing file's own line endings survive the read-modify-write: a plain
    read_text/write_text round-trip turns a bare-LF file into CRLF on Windows (and
    a CRLF file into LF elsewhere) just to append a few lines (#3668/#4360).

    The skill files are copied before this runs, so a *target* that cannot be
    read or written must not abort an otherwise-complete install (#3474). That
    happens whenever the dotfile is managed declaratively -- nix/home-manager
    symlinks ``~/.claude/CLAUDE.md`` into a read-only /nix/store, and chezmoi or
    stow with read-only sources leave the same shape.
    """
    try:
        existed = target.exists()
        content, newline = _read_keep_newline(target) if existed else ("", "\n")
        new_content = _replace_or_append_section(
            content, _SKILL_REGISTRATION_MARKER, registration, boundary_prefix="# "
        )
        if existed and new_content == content:
            print(f"{prefix}already registered (no change)")
        elif existed:
            _write_keep_newline(target, new_content, newline)
            print(f"{prefix}skill registered in {_shown_path(target)}")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            _write_keep_newline(target, new_content, newline)
            print(f"{prefix}created at {_shown_path(target)}")
    except OSError as exc:
        print(f"{prefix}skipped: {exc.__class__.__name__}: {exc}", file=sys.stderr)
        print(
            f"  hint: the skill files were installed; add the graphify block to "
            f"{target} manually to finish always-on registration",
            file=sys.stderr,
        )
_PLATFORM_CONFIG: dict[str, dict] = {
    "claude": {
        "skill_file": "skill.md",
        "skill_dst": Path(".claude") / "skills" / "graphify" / "SKILL.md",
        "claude_md": True,
        "skill_refs": "claude",
    },
    "codex": {
        "skill_file": "skill-codex.md",
        "skill_dst": Path(".codex") / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "codex",
    },
    "opencode": {
        "skill_file": "skill-opencode.md",
        "skill_dst": Path(".config") / "opencode" / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "opencode",
    },
    "kilo": {
        "skill_file": "skill-kilo.md",
        "skill_dst": Path(".config") / "kilo" / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "kilo",
    },
    "aider": {
        # Monolith: aider ships the full SKILL.md inline, no references/ sidecar.
        "skill_file": "skill-aider.md",
        "skill_dst": Path(".aider") / "graphify" / "SKILL.md",
        "claude_md": False,
    },
    "copilot": {
        "skill_file": "skill-copilot.md",
        "skill_dst": Path(".copilot") / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "copilot",
    },
    "claw": {
        "skill_file": "skill-claw.md",
        "skill_dst": Path(".openclaw") / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "claw",
    },
    "droid": {
        "skill_file": "skill-droid.md",
        "skill_dst": Path(".factory") / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "droid",
    },
    "trae": {
        "skill_file": "skill-trae.md",
        "skill_dst": Path(".trae") / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "trae",
    },
    "trae-cn": {
        # Reuses trae's split bundle (same skill body + references).
        "skill_file": "skill-trae.md",
        "skill_dst": Path(".trae-cn") / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "trae",
    },
    "hermes": {
        # Reuses claw's split bundle.
        "skill_file": "skill-claw.md",
        "skill_dst": Path(".hermes") / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "claw",
    },
    "kiro": {
        "skill_file": "skill-kiro.md",
        "skill_dst": Path(".kiro") / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "kiro",
    },
    "pi": {
        "skill_file": "skill-pi.md",
        "skill_dst": Path(".pi") / "agent" / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "pi",
    },
    "codebuddy": {
        # Reuses claude's split bundle (shares skill.md).
        "skill_file": "skill.md",
        "skill_dst": Path(".codebuddy") / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "claude",
    },
    "antigravity": {
        # Rides claude's split bundle (shares skill.md).
        "skill_file": "skill.md",
        "skill_dst": Path(".agents") / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "claude",
    },
    "antigravity-windows": {
        # Rides windows' split bundle.
        "skill_file": "skill-windows.md",
        "skill_dst": Path(".agents") / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "windows",
    },
    "windows": {
        "skill_file": "skill-windows.md",
        "skill_dst": Path(".claude") / "skills" / "graphify" / "SKILL.md",
        "claude_md": True,
        "skill_refs": "windows",
    },
    "kimi": {
        # Reuses claude's split bundle (shares skill.md).
        "skill_file": "skill.md",
        "skill_dst": Path(".kimi") / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "claude",
    },
    "minimax": {
        # Reuses claude's split bundle (shares skill.md).
        "skill_file": "skill.md",
        "skill_dst": Path(".minimax") / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "claude",
    },
    "amp": {
        # Amp searches .agents/skills (project) and ~/.config/agents/skills (user),
        # not .amp/skills. The user-scope path is set in _platform_skill_destination.
        "skill_file": "skill-amp.md",
        "skill_dst": Path(".agents") / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "amp",
    },
    "agents": {
        # The generic cross-framework Agent-Skills target. Global: ~/.agents/skills
        # (the spec's user-global location, read by `npx skills` and compliant
        # frameworks); project: ./.agents/skills. The CLI accepts `skills` as an
        # alias (see _canonical_platform). Ships its own rendered bundle.
        "skill_file": "skill-agents.md",
        "skill_dst": Path(".agents") / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "agents",
    },
    "dsh": {
        # DeepSeek Harness (dsh). Skills are discovered at <root>/.dsh/skills
        # (project) and ~/.dsh/skills (user); _platform_skill_destination honours
        # $DSH_HOME for the user scope. The skill alone is inert on dsh: the
        # guard arrives through a mounted hook bridge, so `graphify dsh install`
        # also writes .dsh/hooks.json and a cordis overlay (see _dsh_install).
        "skill_file": "skill-dsh.md",
        "skill_dst": Path(".dsh") / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
        "skill_refs": "dsh",
    },
    "devin": {
        # Monolith: devin ships the full SKILL.md inline, no references/ sidecar.
        "skill_file": "skill-devin.md",
        # User scope: ~/.config/devin/skills/graphify/SKILL.md
        # Project scope: .devin/skills/graphify/SKILL.md (overridden in _platform_skill_destination)
        "skill_dst": Path(".config") / "devin" / "skills" / "graphify" / "SKILL.md",
        "claude_md": False,
    },
}
# CLI-only platform aliases, resolved to a real _PLATFORM_CONFIG key before
# dispatch. `skills` is the friendly alias for the generic `agents` platform
# (the Agent-Skills ecosystem calls them "skills").
_PLATFORM_ALIASES: dict[str, str] = {"skills": "agents"}
def _canonical_platform(platform_name: str) -> str:
    """Resolve a CLI platform alias to its real _PLATFORM_CONFIG key."""
    return _PLATFORM_ALIASES.get(platform_name, platform_name)
def _replace_or_append_section(
    content: str, marker: str, new_section: str, boundary_prefix: str = "## "
) -> str:
    """Idempotently update or append a graphify-owned section in shared files.

    If no line is exactly ``marker`` (the heading, at column 0), append
    ``new_section`` to the end (with a blank-line separator if there's existing
    content).

    If a real ``marker`` heading exists, replace the existing section in place.
    The section runs from that heading to the line before the next
    ``boundary_prefix`` heading (default the next H2), or to EOF if none
    follows. This lets older installs receive the updated copy without users
    having to uninstall and reinstall (issue #580).

    ``boundary_prefix`` must match whatever level ``marker`` itself is (``"# "``
    for an H1 marker, the default ``"## "`` for an H2 one) — mirrors
    ``_remove_marker_section``'s own ``boundary_prefix`` so an insert and its
    matching removal agree on where a section ends (#3668).

    The heading is matched only when a line *is* exactly ``marker`` (after
    stripping surrounding whitespace), never as a substring. Matching ``##
    graphify`` inside a bullet or an inline reference used to anchor the replace
    on that mention and delete every line from there to the next heading,
    silently destroying hand-curated content (#1688). When several exact
    headings exist, the last one is used, since graphify's section is appended.
    """
    lines = content.split("\n")
    starts = [i for i, line in enumerate(lines) if line.strip() == marker]
    if not starts:
        if content.strip():
            return content.rstrip() + "\n\n" + new_section.lstrip()
        return new_section.lstrip()

    start = starts[-1]
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].startswith(boundary_prefix):
            end = j
            break

    head = "\n".join(lines[:start]).rstrip()
    tail = "\n".join(lines[end:]).lstrip()
    section = new_section.strip()

    parts: list[str] = []
    if head:
        parts.append(head)
    parts.append(section)
    if tail:
        parts.append(tail)
    out = "\n\n".join(parts)
    if not out.endswith("\n"):
        out += "\n"
    return out


def _remove_marker_section(content: str, marker: str, boundary_prefix: str = "## ") -> "str | None":
    """Remove every section whose heading line is exactly ``marker``.

    The heading is matched only when a line *is* exactly ``marker`` (after
    stripping surrounding whitespace), never as a substring. The old uninstall
    regex ``## graphify`` was unanchored, so it matched inside a user's
    ``### graphify`` heading and deleted hand-written content (#2062) — the same
    class of bug the install side hardened against in #1688. Each section runs to
    the line before the next ``boundary_prefix`` heading (default the next H2) or
    EOF, mirroring ``_replace_or_append_section``. All exact-heading sections are
    removed (pre-#1688 installs could leave duplicates).

    Returns None when no exact ``marker`` line exists — the caller must then leave
    the file untouched. This doubles as the guard: a substring mention (a bullet,
    an inline reference, a deeper ``###`` heading) never triggers a strip.
    """
    lines = content.split("\n")
    removed = False
    while True:
        starts = [i for i, line in enumerate(lines) if line.strip() == marker]
        if not starts:
            break
        start = starts[-1]
        end = len(lines)
        for j in range(start + 1, len(lines)):
            if lines[j].startswith(boundary_prefix):
                end = j
                break
        head = "\n".join(lines[:start]).rstrip()
        tail = "\n".join(lines[end:]).lstrip()
        merged = head + "\n\n" + tail if head and tail else (head or tail)
        lines = merged.split("\n")
        removed = True
    if not removed:
        return None
    return "\n".join(lines).rstrip()


def _read_keep_newline(path: Path) -> "tuple[str, str]":
    """Read *path* as UTF-8 and return ``(text, newline)``.

    ``text`` uses bare ``\n`` internally, so the section helpers
    (``_replace_or_append_section`` / ``_remove_marker_section``) work on it
    unchanged, and ``newline`` is the file's own dominant line ending (``"\r\n"``
    or ``"\n"``) so a later write can put it back.

    ``Path.read_text`` opens in universal-newline mode and folds every ``\r\n``
    to ``\n``, so the file's convention is lost before the write side ever sees
    it; a plain ``write_text`` then re-emits the platform default and rewrites
    the WHOLE file's endings, turning an LF file into CRLF on Windows (or a CRLF
    file into LF on Linux) just to merge in a few lines (#4360). Reading the bytes
    and normalising here keeps the original ending to restore.
    """
    raw = path.read_bytes().decode("utf-8")
    newline = "\r\n" if "\r\n" in raw else "\n"
    return raw.replace("\r\n", "\n").replace("\r", "\n"), newline


def _write_keep_newline(path: Path, text: str, newline: str = "\n") -> None:
    """Write bare-``\n`` *text* using *newline* endings, without translation.

    ``newline=""`` stops ``write_text`` from translating on the way out; the one
    conversion from bare ``\n`` to the file's own ending happens here, so every
    install/uninstall writer shares a single line-ending contract (#4360). A file
    with no prior convention (a fresh install) is written with plain LF, matching
    what the other install writers already emit.
    """
    if newline != "\n":
        text = text.replace("\n", newline)
    path.write_text(text, encoding="utf-8", newline="")


_BANNER_LOGO = """\
     ▄▄▀█▀▄▄
 ▄▄▀▀  ▄█▄  ▀▀▄▄
██▀▀▀▀▀███▀▀▀▀▀▀▀    ▄█████▄                           ██       ██  ▄████
█ ▀▄  ▄▀            ██▀   ▀▀▀ ██▄███  ██████▄ ██▄████▄ ██▄████▄ ▄▄ █████  ██    ██
█   ███    ███▀▀█   ██  █████ ██▀     ▄▄▄▄▄██ ██▀  ▀██ ██▀  ▀██ ██  ██    ▀██  ██▀
█   ▀▀█▄   ▀▀▀▄ █   ██▄   ▄██ ██     ██▀▀▀▀██ ██▄  ▄██ ██    ██ ██  ██     ▀█▄▄█▀
█      ███     ▀█    ▀████▀██ ██     ▀██████▀ ██▀████▀ ██    ██ ██  ██      ▀██▀
▀██▀▀▀▀▀█▀▀▀▀▀██▀                             ██                           ▄██
   ▀▀▄▄ █ ▄▄▀▀                                ██                          ██▀
       ▀▀▀"""


def _print_banner() -> None:
    """Green graphify logo banner on graphify install. TTY-only, never raises."""
    if not sys.stdout.isatty():
        return
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetConsoleMode(
                ctypes.windll.kernel32.GetStdHandle(-11), 7
            )
        G = "\033[38;2;17;141;79m"
        D = "\033[2m"
        R = "\033[0m"
        lines = [f"  {G}{line}{R}" for line in _BANNER_LOGO.splitlines()]
        # Version sits after the wordmark baseline, like the old banner.
        lines[6] += f"  {D}{__version__}{R}"
        print("\n" + "\n".join(lines) + "\n")
    except Exception:
        pass
def install(
    platform: str = "claude",
    *,
    project: bool = False,
    project_dir: Path | None = None,
    strict: bool = False,
) -> None:
    """Install the graphify integration for *platform*.

    A dsh install that cannot resolve a mountable bridge exits 2 rather than
    claiming success; `graphify dsh doctor --fix` is the command that adds it.
    """
    _print_banner()
    dsh_active = True
    platform = _canonical_platform(platform)
    if platform == "gemini":
        gemini_install(project_dir=project_dir, project=project)
        return
    if platform == "cursor":
        _cursor_install(Path("."))
        return
    # On Windows, antigravity needs the PowerShell skill, not the bash one
    if platform == "antigravity" and sys.platform == "win32":
        platform = "antigravity-windows"
    if platform not in _PLATFORM_CONFIG:
        print(
            f"error: unknown platform '{platform}'. Choose from: {', '.join(_PLATFORM_CONFIG)}, gemini, cursor",
            file=sys.stderr,
        )
        sys.exit(1)

    cfg = _PLATFORM_CONFIG[platform]
    project_dir = project_dir or Path(".")
    skill_dst = _copy_skill_file(platform, project=project, project_dir=project_dir)

    if platform == "kilo":
        # Kilo Code also supports a native /graphify command file.
        command_src = Path(__file__).parent / "command-kilo.md"
        if not command_src.exists():
            print(
                f"error: command-kilo.md not found in package - reinstall graphify",
                file=sys.stderr,
            )
            sys.exit(1)
        command_dst = Path.home() / ".config" / "kilo" / "command" / "graphify.md"
        command_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(command_src, command_dst)
        print(f"  command installed ->  {command_dst}")

    if cfg["claude_md"]:
        # Register in the matching Claude Code scope. Honor CLAUDE_CONFIG_DIR
        # for the global (non-project) case, same as _platform_skill_destination
        # does for the skill copy path (#527) -- this always-on registration
        # path was missed by that fix (#2694).
        if project:
            # Never create .claude/CLAUDE.md beside an AGENTS.md Claude Code reads:
            # it would hide that AGENTS.md. Register in the AGENTS.md instead.
            claude_md = _claude_instructions_file(project_dir)
            if claude_md.name != "AGENTS.md":
                claude_md = project_dir / ".claude" / "CLAUDE.md"
            skill_ref = ".claude/skills/graphify/SKILL.md"
        elif os.environ.get("CLAUDE_CONFIG_DIR"):
            config_dir = Path(os.environ["CLAUDE_CONFIG_DIR"])
            claude_md = config_dir / "CLAUDE.md"
            skill_ref = str(config_dir / "skills" / "graphify" / "SKILL.md")
        else:
            claude_md = Path.home() / ".claude" / "CLAUDE.md"
            skill_ref = "~/.claude/skills/graphify/SKILL.md"
        _register_always_on_block(
            claude_md, "  CLAUDE.md        ->  ", _skill_registration(skill_ref)
        )

    if platform == "codebuddy":
        # Register in ~/.codebuddy/CODEBUDDY.md (CodeBuddy only)
        _register_always_on_block(
            Path.home() / ".codebuddy" / "CODEBUDDY.md",
            "  CODEBUDDY.md     ->  ",
            _skill_registration("~/.codebuddy/skills/graphify/SKILL.md"),
        )

    if platform == "opencode":
        _install_opencode_plugin(_opencode_dir(project=project, project_dir=project_dir))

    if platform == "dsh":
        # A dsh install is skill + hook config + composition overlay, or it is
        # inert: dsh reads no hook file on its own, so the wiring here is what
        # makes the guard fire (see _write_dsh_wiring). Blocking follows the same
        # `--strict` opt-in Claude Code uses, never automatic.
        dsh_active = _write_dsh_wiring(project_dir, project=project, strict=strict)

    if project:
        _print_project_git_add_hint([_project_scope_root(skill_dst, project_dir)])

    _dsh_require_active(dsh_active)

    print()
    print("Done. Open your AI coding assistant and type:")
    print()
    print("  /graphify .")
    print()
    print("Prefer a hosted version? Graphify Cloud has a free plan, no card required:")
    print("https://app.graphify.com/signup?utm_source=cli&utm_medium=terminal&utm_campaign=oss&utm_content=install")
    print()
def _print_install_usage() -> None:
    platforms = ", ".join([*_PLATFORM_CONFIG, "gemini", "cursor"])
    print("Usage: graphify install [--project] [--strict] [--platform P|P]")
    print(f"Platforms: {platforms}")
    print("  --strict  block the first raw Read or dedicated Grep per session "
          "unless recently oriented with `graphify query` "
          "(Claude Code project hooks only; needs --project; Bash/Glob stay advisory). "
          "DeepSeek Harness accepts it at either scope, with the same one-shot "
          "policy; a plain dsh install only advises.")
_CLAUDE_MD_MARKER = "## graphify"
_CODEBUDDY_MD_MARKER = "## graphify"
_AGENTS_MD_MARKER = "## graphify"
_GEMINI_MD_MARKER = "## graphify"
# Deliberately H1, not H2 like the markers above: this one anchors the SKILL
# registration block _register_always_on_block writes into .claude/CLAUDE.md
# (or CODEBUDDY.md), a different section from the "always-on instructions"
# block the H2 markers above anchor. Kept at H1 specifically so it can never
# collide with a genuine user-authored "## graphify" heading elsewhere in the
# same file (#2062) — _remove_claude_skill_registration matches on this same
# constant so the two stay in sync.
_SKILL_REGISTRATION_MARKER = "# graphify"
def _gemini_hook(project: bool = False) -> dict:
    """Gemini CLI BeforeTool hook, resolved to a shell-agnostic `graphify` call.

    A project-scoped install emits the bare command, since .gemini/settings.json
    is then committed and an installing machine's path is wrong there (#3129).
    """
    exe = _quote_hook_path(_resolve_graphify_exe(project=project))
    return {
        "matcher": "read_file|list_directory",
        "hooks": [{"type": "command", "command": f"{exe} hook-guard gemini"}],
    }
def _warn_shadowing_agents_skill() -> None:
    """Gemini CLI prefers ~/.agents/skills over ~/.gemini/skills for a skill of
    the same name. Before #2800 a Windows gemini install wrote there, so an old
    copy can hide the one just installed. It may belong to the `agents`
    platform, so point at it rather than delete it."""
    shadow = _platform_skill_destination("agents")
    if shadow.exists():
        print(f"  note: Gemini CLI loads {shadow} ahead of this install. If an older")
        print("        `graphify install --platform gemini` wrote it, delete that folder;")
        print("        if you use the `agents` platform, keep it.")
def gemini_install(project_dir: Path | None = None, *, project: bool = False) -> None:
    """Copy skill file, write GEMINI.md section, and install BeforeTool hook."""
    project_dir = project_dir or Path(".")
    skill_dst = _copy_skill_file("gemini", project=project, project_dir=project_dir)
    if not project:
        _warn_shadowing_agents_skill()

    target = project_dir / "GEMINI.md"

    if target.exists():
        content, newline = _read_keep_newline(target)
        new_content = _replace_or_append_section(
            content, _GEMINI_MD_MARKER, _always_on("gemini-md")
        )
    else:
        content, newline = "", "\n"
        new_content = _always_on("gemini-md")

    if target.exists() and new_content == content:
        print(f"graphify already configured in {target.resolve()} (no change)")
    else:
        # The file's own line ending is restored on write, so its existing
        # content is never re-translated (#3668/#4360).
        _write_keep_newline(target, new_content, newline)
        print(f"graphify section written to {target.resolve()}")

    # Always re-install the Gemini hook so an older payload (e.g. pre-issue-#580
    # wording) is replaced on upgrade.
    _install_gemini_hook(project_dir, project=project)
    if project:
        _print_project_git_add_hint([_project_scope_root(skill_dst, project_dir), project_dir / "GEMINI.md", project_dir / ".gemini"])
    print()
    print("Gemini CLI will now check the knowledge graph before answering")
    print("codebase questions and rebuild it after code changes.")
def _refuse_to_modify(settings_path: Path) -> "NoReturn":
    """Abort a hook install rather than clobber a config file we can't parse (#2167)."""
    print(
        f"[graphify] refusing to modify {settings_path}: not valid JSON "
        "(fix or move it and re-run)",
        file=sys.stderr,
    )
    sys.exit(1)
def _read_settings_for_merge(settings_path: Path) -> dict:
    """Load an existing settings/hooks JSON file for a read-modify-write merge.

    A missing file yields a fresh ``{}`` (first install). An existing file that
    cannot be parsed as a JSON object aborts via ``_refuse_to_modify`` instead of
    silently falling back to ``{}`` — the old fallback rewrote the whole file and
    destroyed every setting the user had (#2167). Reads with ``utf-8-sig`` so a
    UTF-8 BOM (the most likely parse-error trigger, same class as #2163) is
    tolerated rather than fatal.
    """
    if not settings_path.exists():
        return {}
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        settings = None
    if not isinstance(settings, dict):
        _refuse_to_modify(settings_path)
    return settings
def _write_settings_with_backup(settings_path: Path, settings: dict) -> None:
    """Serialize ``settings`` to ``settings_path``, backing up the previous file.

    Skips the write entirely when the output is identical to what is on disk
    (idempotent re-install: no backup churn, no mtime churn). Otherwise copies
    the existing file to ``<name>.graphify-bak`` (single rolling backup) before
    overwriting, so one bad merge can never destroy the user's config (#2167).
    """
    output = json.dumps(settings, indent=2)
    if settings_path.exists():
        if settings_path.read_text(encoding="utf-8") == output:
            return
        backup = settings_path.with_name(settings_path.name + ".graphify-bak")
        shutil.copy2(settings_path, backup)
    settings_path.write_text(output, encoding="utf-8")
def _install_gemini_hook(project_dir: Path, project: bool = False) -> None:
    settings_path = project_dir / ".gemini" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings = _read_settings_for_merge(settings_path)
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        _refuse_to_modify(settings_path)
    before_tool = hooks.setdefault("BeforeTool", [])
    if not isinstance(before_tool, list):
        _refuse_to_modify(settings_path)
    hooks["BeforeTool"] = _strip_graphify_hooks(before_tool)
    hooks["BeforeTool"].append(_gemini_hook(project=project))
    _write_settings_with_backup(settings_path, settings)
    print("  .gemini/settings.json  ->  BeforeTool hook registered")
def _uninstall_gemini_hook(project_dir: Path) -> None:
    settings_path = project_dir / ".gemini" / "settings.json"
    if not settings_path.exists():
        return
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return
    before_tool = settings.get("hooks", {}).get("BeforeTool", [])
    if not isinstance(before_tool, list):
        return
    filtered = _strip_graphify_hooks(before_tool)
    if filtered == before_tool:
        return
    settings["hooks"]["BeforeTool"] = filtered
    _write_settings_with_backup(settings_path, settings)
    print("  .gemini/settings.json  ->  BeforeTool hook removed")
def gemini_uninstall(project_dir: Path | None = None, *, project: bool = False, remove_user_skill: bool | None = None) -> None:
    """Remove the graphify section from GEMINI.md, uninstall hook, and remove skill file.

    Scope rules (#2215): a bare call removes the user-global skill; passing
    ``project_dir`` (or ``project=True``) scopes skill removal to that project
    and leaves the global tree untouched, unless ``remove_user_skill=True``
    explicitly opts back into the global delete (as ``uninstall_all`` does).
    """
    explicit_dir = project_dir is not None
    project_dir = project_dir or Path(".")
    if remove_user_skill is None:
        remove_user_skill = not project and not explicit_dir
    if project or (explicit_dir and not remove_user_skill):
        _remove_skill_file("gemini", project=True, project_dir=project_dir)
    if remove_user_skill:
        _remove_skill_file("gemini", project=False)

    target = project_dir / "GEMINI.md"
    if not target.exists():
        print("No GEMINI.md found in current directory - nothing to do")
        return
    content, newline = _read_keep_newline(target)
    cleaned = _remove_marker_section(content, _GEMINI_MD_MARKER)
    if cleaned is None:
        print("graphify section not found in GEMINI.md - nothing to do")
        return
    # A symlink stays: writing through it cleans the file it points to.
    if cleaned or target.is_symlink():
        _write_keep_newline(target, cleaned + "\n", newline)
        print(f"graphify section removed from {target.resolve()}")
    else:
        target.unlink()
        print(f"GEMINI.md was empty after removal - deleted {target.resolve()}")
    _uninstall_gemini_hook(project_dir)
_VSCODE_INSTRUCTIONS_MARKER = "## graphify"
def _vscode_skill_destination() -> Path:
    """Skill path written by ``graphify vscode install``.

    The same directory as the ``copilot`` platform's user-scope skill, but with
    the VS Code variant of SKILL.md, so the version stamp there cannot tell which
    of the two is installed.
    """
    return Path.home() / ".copilot" / "skills" / "graphify" / "SKILL.md"
def vscode_install(project_dir: Path | None = None) -> None:
    """Install graphify skill for VS Code Copilot Chat + write .github/copilot-instructions.md."""
    skill_src = Path(__file__).parent / "skill-vscode.md"
    refs_bundle = "vscode"
    if not skill_src.exists():
        skill_src = Path(__file__).parent / "skill-copilot.md"
        refs_bundle = "copilot"
    skill_dst = _vscode_skill_destination()
    with _skill_lock(skill_dst.parent):
        skill_dst.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(skill_dst.parent),
            prefix=f".{skill_dst.name}.",
            suffix=".tmp",
        )
        tmp_dst = Path(tmp_name)
        fd_closed = False
        try:
            with os.fdopen(fd, "wb") as dst_fh:
                fd_closed = True
                with open(skill_src, "rb") as src_fh:
                    shutil.copyfileobj(src_fh, dst_fh)
            shutil.copymode(skill_src, tmp_dst)
            _os_replace_with_fallback(tmp_dst, skill_dst)
        finally:
            if not fd_closed:
                with contextlib.suppress(OSError):
                    os.close(fd)
            with contextlib.suppress(OSError):
                tmp_dst.unlink(missing_ok=True)
        # Progressive-capable: install the packaged references/ sidecar when present.
        refs_src = Path(__file__).parent / "skills" / refs_bundle / "references"
        if refs_src.exists():
            _install_skill_references(skill_dst, refs_src)
            print(f"  references       ->  {skill_dst.parent / 'references'}")
        else:
            orphan_refs = skill_dst.parent / "references"
            if orphan_refs.exists():
                shutil.rmtree(orphan_refs)
        _write_version_stamp(skill_dst, __version__)
        print(f"  skill installed  ->  {skill_dst}")

    instructions = (project_dir or Path(".")) / ".github" / "copilot-instructions.md"
    instructions.parent.mkdir(parents=True, exist_ok=True)
    if instructions.exists():
        content, newline = _read_keep_newline(instructions)
        new_content = _replace_or_append_section(
            content, _VSCODE_INSTRUCTIONS_MARKER, _always_on("vscode-instructions")
        )
        if new_content == content:
            print(f"  {instructions}  ->  already configured (no change)")
        else:
            _write_keep_newline(instructions, new_content, newline)
            print(f"  {instructions}  ->  graphify section {'updated' if _VSCODE_INSTRUCTIONS_MARKER in content else 'added'}")
    else:
        _write_keep_newline(instructions, _always_on("vscode-instructions"))
        print(f"  {instructions}  ->  created")

    print()
    print(
        "VS Code Copilot Chat configured. Type /graphify in the chat panel to build the graph."
    )
    print("Note: for GitHub Copilot CLI (terminal), use: graphify copilot install")
def vscode_uninstall(project_dir: Path | None = None) -> None:
    """Remove graphify VS Code Copilot Chat skill and .github/copilot-instructions.md section."""
    skill_dst = _vscode_skill_destination()
    with _skill_lock(skill_dst.parent):
        if skill_dst.exists():
            skill_dst.unlink()
            print(f"  skill removed    ->  {skill_dst}")
        version_file = skill_dst.parent / ".graphify_version"
        if version_file.exists():
            version_file.unlink()
        refs_dir = skill_dst.parent / "references"
        if refs_dir.exists():
            shutil.rmtree(refs_dir)
        for d in (
            skill_dst.parent,
            skill_dst.parent.parent,
            skill_dst.parent.parent.parent,
        ):
            try:
                d.rmdir()
            except OSError:
                break

    instructions = (project_dir or Path(".")) / ".github" / "copilot-instructions.md"
    if not instructions.exists():
        return
    content, newline = _read_keep_newline(instructions)
    cleaned = _remove_marker_section(content, _VSCODE_INSTRUCTIONS_MARKER)
    if cleaned is None:
        return
    # A symlink stays: writing through it cleans the file it points to.
    if cleaned or instructions.is_symlink():
        _write_keep_newline(instructions, cleaned + "\n", newline)
        print(f"  graphify section removed from {instructions}")
    else:
        instructions.unlink()
        print(f"  {instructions}  ->  deleted (was empty after removal)")
_ANTIGRAVITY_RULES_PATH = Path(".agents") / "rules" / "graphify.md"
_ANTIGRAVITY_WORKFLOW_PATH = Path(".agents") / "workflows" / "graphify.md"
# Names no SKILL.md location on purpose: this constant is shared by the global and
# project-scoped installs, which put the skill in different places, so any hardcoded
# path dangles for the other scope. Antigravity resolves the skill by frontmatter name.
_ANTIGRAVITY_WORKFLOW = """\
---
name: graphify
description: Turn any folder of files into a navigable knowledge graph
---

# Workflow: graphify

Follow the graphify skill to run the full pipeline.

If no path argument is given, use `.` (current directory).
"""
def _kiro_install(project_dir: Path) -> None:
    """Write graphify skill + steering file for Kiro IDE/CLI."""
    project_dir = project_dir or Path(".")

    # Skill file + references/ sidecar + .graphify_version stamp via the shared
    # progressive-disclosure helper.  Previously this used a bare write_text that
    # bypassed _copy_skill_file, so the references/ dir and version stamp were
    # never written even though kiro declares skill_refs: "kiro" (#1142).
    _copy_skill_file("kiro", project=True, project_dir=project_dir)

    # Steering file → .kiro/steering/graphify.md (always-on)
    steering_dir = project_dir / ".kiro" / "steering"
    steering_dir.mkdir(parents=True, exist_ok=True)
    steering_dst = steering_dir / "graphify.md"
    if steering_dst.exists() and steering_dst.read_text(encoding="utf-8") == _always_on("kiro-steering"):
        print(f"  .kiro/steering/graphify.md  ->  already configured (no change)")
    else:
        # File is wholly graphify-owned. Overwrite on upgrade so older
        # report-first wording does not silently linger (issue #580).
        action = "updated" if steering_dst.exists() else "written"
        steering_dst.write_text(_always_on("kiro-steering"), encoding="utf-8")
        print(f"  .kiro/steering/graphify.md  ->  always-on steering {action}")

    print()
    print("Kiro will now read the knowledge graph before every conversation.")
    print("Use /graphify to build or update the graph.")
def _kiro_uninstall(project_dir: Path) -> None:
    """Remove graphify skill + steering file for Kiro."""
    project_dir = project_dir or Path(".")
    removed = []

    # Skill + .graphify_version + references/ sidecar + empty-dir walk.
    skill_dst = _platform_skill_destination("kiro", project=True, project_dir=project_dir)
    if _remove_skill_file("kiro", project=True, project_dir=project_dir):
        removed.append(str(skill_dst.relative_to(project_dir)))

    steering_dst = project_dir / ".kiro" / "steering" / "graphify.md"
    if steering_dst.exists():
        steering_dst.unlink()
        removed.append(str(steering_dst.relative_to(project_dir)))

    print("Removed: " + (", ".join(removed) if removed else "nothing to remove"))
def _antigravity_finalize(skill_dst: Path, project_dir: Path) -> None:
    """Write Antigravity's always-on layer next to an installed skill.

    Injects the native tool-discovery YAML frontmatter into *skill_dst*, then
    writes ``.agents/rules/graphify.md`` and ``.agents/workflows/graphify.md``
    under *project_dir*. Shared by the global ``antigravity install`` and the
    project-scoped ``install --project --platform antigravity`` paths, so both lay
    down the rules/workflows that the uninstall path already expects to remove.
    """
    # Inject YAML frontmatter for native Antigravity tool discovery.
    if skill_dst.exists():
        content = skill_dst.read_text(encoding="utf-8")
        if not content.startswith("---\n"):
            frontmatter = "---\nname: graphify-manager\ndescription: Rebuild the code graph or perform manual CLI queries when MCP server is offline.\n---\n\n"
            skill_dst.write_text(frontmatter + content, encoding="utf-8")

    # .agents/rules/graphify.md
    rules_path = project_dir / _ANTIGRAVITY_RULES_PATH
    rules_path.parent.mkdir(parents=True, exist_ok=True)
    if rules_path.exists():
        existing = rules_path.read_text(encoding="utf-8")
        if _always_on("antigravity-rules").strip() != existing.strip():
            rules_path.write_text(_always_on("antigravity-rules"), encoding="utf-8")
            print(f"graphify rule updated at {rules_path.resolve()}")
        else:
            print(f"graphify rule already configured at {rules_path.resolve()} (no change)")
    else:
        rules_path.write_text(_always_on("antigravity-rules"), encoding="utf-8")
        print(f"graphify rule written to {rules_path.resolve()}")

    # .agents/workflows/graphify.md
    wf_path = project_dir / _ANTIGRAVITY_WORKFLOW_PATH
    wf_path.parent.mkdir(parents=True, exist_ok=True)
    if wf_path.exists():
        existing = wf_path.read_text(encoding="utf-8")
        if _ANTIGRAVITY_WORKFLOW.strip() != existing.strip():
            wf_path.write_text(_ANTIGRAVITY_WORKFLOW, encoding="utf-8")
            print(f"graphify workflow updated at {wf_path.resolve()}")
        else:
            print(f"graphify workflow already configured at {wf_path.resolve()} (no change)")
    else:
        wf_path.write_text(_ANTIGRAVITY_WORKFLOW, encoding="utf-8")
        print(f"graphify workflow written to {wf_path.resolve()}")
def _antigravity_install(project_dir: Path) -> None:
    """Install graphify for Google Antigravity (global skill + .agents/rules + .agents/workflows)."""
    # Copy the skill to ~/.gemini/config/skills/graphify/SKILL.md (global), then
    # lay down the always-on rules/workflows under the project dir.
    install(platform="antigravity")
    _antigravity_finalize(_platform_skill_destination("antigravity"), project_dir)

    print()
    print("Antigravity will now check the knowledge graph before answering")
    print("codebase questions. Run /graphify first to build the graph.")
    print()
    print(
        "To enable full MCP architecture navigation, add this to ~/.gemini/antigravity/mcp_config.json:"
    )
    print('  "graphify": {')
    print('    "command": "uv",')
    print(
        '    "args": ["run", "--with", "graphifyy", "--with", "mcp", "-m", "graphify.serve", "${workspace.path}/graphify-out/graph.json"]'
    )
    print("  }")
def _antigravity_uninstall(project_dir: Path, *, project: bool = False) -> None:
    """Remove graphify Antigravity rules, workflow, and skill files."""
    # Remove rules file
    rules_path = project_dir / _ANTIGRAVITY_RULES_PATH
    if rules_path.exists():
        rules_path.unlink()
        print(f"graphify rule removed from {rules_path.resolve()}")
    else:
        print("No graphify Antigravity rule found - nothing to do")

    # Remove workflow file
    wf_path = project_dir / _ANTIGRAVITY_WORKFLOW_PATH
    if wf_path.exists():
        wf_path.unlink()
        print(f"graphify workflow removed from {wf_path.resolve()}")

    # Remove skill file
    skill_dst = _platform_skill_destination("antigravity", project=project, project_dir=project_dir)
    with _skill_lock(skill_dst.parent):
        if skill_dst.exists():
            skill_dst.unlink()
            print(f"graphify skill removed from {skill_dst}")
        version_file = skill_dst.parent / ".graphify_version"
        if version_file.exists():
            version_file.unlink()
        refs_dir = skill_dst.parent / "references"
        if refs_dir.exists():
            shutil.rmtree(refs_dir)
        for d in (
            skill_dst.parent,
            skill_dst.parent.parent,
            skill_dst.parent.parent.parent,
        ):
            try:
                d.rmdir()
            except OSError:
                break
_CURSOR_RULE_PATH = Path(".cursor") / "rules" / "graphify.mdc"
_CURSOR_RULE = """\
---
description: graphify knowledge graph context
alwaysApply: true
---

This project has a graphify knowledge graph at graphify-out/.

**MANDATORY: Before using Read, Grep, Glob, or Bash to explore the codebase, you MUST run graphify first:**
- `graphify query "<question>"` — scoped subgraph for any codebase or architecture question
- `graphify path "<A>" "<B>"` — dependency path between two symbols
- `graphify explain "<concept>"` — all nodes related to a concept

This applies to YOU and to every subagent you spawn. Include this rule explicitly in every subagent prompt that involves code exploration. Do not skip graphify because files are "already known" or because you are executing a plan — the graph surfaces cross-file dependencies and INFERRED edges that grep and Read cannot find.

Only use Read/Grep/Glob directly when:
1. graphify has already oriented you and you need to modify or debug specific lines
2. `graphify-out/graph.json` does not exist yet

- If `graphify-out/wiki/index.md` exists, navigate it instead of reading raw files
- Read `graphify-out/GRAPH_REPORT.md` only for broad architecture review when query/path/explain do not surface enough context
- After modifying code files, run `graphify update .` to keep the graph current (AST-only, no API cost)
"""
def _cursor_install(project_dir: Path) -> None:
    """Write .cursor/rules/graphify.mdc with alwaysApply: true."""
    rule_path = (project_dir or Path(".")) / _CURSOR_RULE_PATH
    rule_path.parent.mkdir(parents=True, exist_ok=True)
    if rule_path.exists() and rule_path.read_text(encoding="utf-8") == _CURSOR_RULE:
        print(f"graphify rule at {rule_path} already configured (no change)")
        return
    # File is wholly graphify-owned. Overwrite on upgrade so older
    # report-first wording does not silently linger (issue #580).
    action = "updated" if rule_path.exists() else "written"
    rule_path.write_text(_CURSOR_RULE, encoding="utf-8")
    print(f"graphify rule {action} at {rule_path.resolve()}")
    print()
    print("Cursor will now always include the knowledge graph context.")
    print("Run /graphify . first to build the graph if you haven't already.")
def _cursor_uninstall(project_dir: Path) -> None:
    """Remove .cursor/rules/graphify.mdc."""
    rule_path = (project_dir or Path(".")) / _CURSOR_RULE_PATH
    if not rule_path.exists():
        print("No graphify Cursor rule found - nothing to do")
        return
    rule_path.unlink()
    print(f"graphify Cursor rule removed from {rule_path.resolve()}")
# Devin CLI — .windsurf/rules/graphify.md (always-on context)
# Devin reads .windsurf/rules/*.md files the same way Windsurf IDE does.
_DEVIN_RULES_PATH = Path(".windsurf") / "rules" / "graphify.md"
_DEVIN_RULES = """\
## graphify

This project has a graphify knowledge graph at graphify-out/.

Rules:
- For codebase or architecture questions, when `graphify-out/graph.json` exists, first run `graphify query "<question>"` (or `graphify path "<A>" "<B>"` / `graphify explain "<concept>"`). These return a scoped subgraph, usually much smaller than `GRAPH_REPORT.md` or raw grep output.
- If graphify-out/wiki/index.md exists, navigate it instead of reading raw files
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context
- After modifying code files in this session, run `graphify update .` to keep the graph current (AST-only, no API cost)
"""
def _devin_rules_install(project_dir: Path) -> None:
    """Write .windsurf/rules/graphify.md for always-on Devin context."""
    rules_path = (project_dir or Path(".")) / _DEVIN_RULES_PATH
    rules_path.parent.mkdir(parents=True, exist_ok=True)
    if rules_path.exists() and rules_path.read_text(encoding="utf-8") == _DEVIN_RULES:
        print(f"  {rules_path}  ->  already configured (no change)")
        return
    action = "updated" if rules_path.exists() else "written"
    rules_path.write_text(_DEVIN_RULES, encoding="utf-8")
    print(f"  rules {action}  ->  {rules_path}")
def _devin_rules_uninstall(project_dir: Path) -> None:
    """Remove .windsurf/rules/graphify.md."""
    rules_path = (project_dir or Path(".")) / _DEVIN_RULES_PATH
    if not rules_path.exists():
        return
    rules_path.unlink()
    print(f"  rules removed  ->  {rules_path}")
_KILO_PLUGIN_JS = """\
// graphify Kilo plugin
// Injects a knowledge graph reminder before bash tool calls when the graph exists.
import { existsSync } from "fs";
import { join } from "path";

export const GraphifyPlugin = async ({ directory }) => {
  let reminded = false;

  return {
    "tool.execute.before": async (input, output) => {
      if (reminded) return;
      if (!existsSync(join(directory, "graphify-out", "graph.json"))) return;

      if (input.tool === "bash") {
        // Separate with ';' not '&&' — Windows PowerShell 5.1 rejects '&&' as a
        // statement separator ("not a valid statement separator"), which broke
        // the first bash command in every OpenCode session on Windows (#1646).
        // ';' works in PowerShell 5.1, Bash, and POSIX shells alike.
        output.args.command =
          'echo "[graphify] Knowledge graph available. Read graphify-out/GRAPH_REPORT.md for god nodes and architecture context before searching files." ; ' +
          output.args.command;
        reminded = true;
      }
    },
  };
};
"""
_KILO_PLUGIN_PATH = Path(".kilo") / "plugins" / "graphify.js"
_KILO_CONFIG_JSON_PATH = Path(".kilo") / "kilo.json"
_KILO_CONFIG_JSONC_PATH = Path(".kilo") / "kilo.jsonc"
def _strip_json_comments(raw: str) -> str:
    """Remove JSONC-style comments while leaving string content intact."""
    result: list[str] = []
    in_string = False
    escaped = False
    line_comment = False
    block_comment = False
    i = 0

    while i < len(raw):
        ch = raw[i]
        nxt = raw[i + 1] if i + 1 < len(raw) else ""

        if line_comment:
            if ch == "\n":
                line_comment = False
                result.append(ch)
            i += 1
            continue

        if block_comment:
            if ch == "*" and nxt == "/":
                block_comment = False
                i += 2
            else:
                i += 1
            continue

        if in_string:
            result.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == "/" and nxt == "/":
            line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            block_comment = True
            i += 2
            continue

        result.append(ch)
        if ch == '"':
            in_string = True
        i += 1

    return re.sub(r",(\s*[}\]])", r"\1", "".join(result))
def _load_json_like(config_file: Path) -> dict:
    if not config_file.exists():
        return {}
    try:
        raw = config_file.read_text(encoding="utf-8")
        if config_file.suffix == ".jsonc":
            raw = _strip_json_comments(raw)
        loaded = json.loads(raw)
    except (OSError, json.JSONDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}
def _read_json_like_for_merge(config_file: Path) -> dict:
    """JSON/JSONC counterpart of ``_read_settings_for_merge`` (#2167).

    A missing file yields ``{}``. An existing file that does not parse as a JSON
    object aborts via ``_refuse_to_modify`` instead of falling back to ``{}`` -
    that fallback made the installer rewrite the user's config with only
    graphify's entry. Reads with ``utf-8-sig`` so a UTF-8 BOM is tolerated.
    """
    if not config_file.exists():
        return {}
    try:
        raw = config_file.read_text(encoding="utf-8-sig")
        if config_file.suffix == ".jsonc":
            raw = _strip_json_comments(raw)
        loaded = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        loaded = None
    if not isinstance(loaded, dict):
        _refuse_to_modify(config_file)
    return loaded
def _kilo_config_path(project_dir: Path) -> Path:
    kilo_dir = (project_dir or Path(".")) / ".kilo"
    json_path = kilo_dir / _KILO_CONFIG_JSON_PATH.name
    if json_path.exists():
        return json_path
    jsonc_path = kilo_dir / _KILO_CONFIG_JSONC_PATH.name
    if jsonc_path.exists():
        return jsonc_path
    return json_path
def _kilo_config_write_path(project_dir: Path) -> Path:
    """Write automated Kilo edits to kilo.json so existing JSONC stays untouched."""
    kilo_dir = (project_dir or Path(".")) / ".kilo"
    return kilo_dir / _KILO_CONFIG_JSON_PATH.name
def _install_kilo_plugin(project_dir: Path) -> None:
    """Write graphify.js plugin and register it without rewriting user JSONC."""
    config_file = _kilo_config_path(project_dir)
    # Read (and refuse an unparseable config) before writing anything, so a
    # refused install leaves no half-registered plugin behind.
    config = _read_json_like_for_merge(config_file)

    plugin_file = project_dir / _KILO_PLUGIN_PATH
    plugin_file.parent.mkdir(parents=True, exist_ok=True)
    plugin_file.write_text(_KILO_PLUGIN_JS, encoding="utf-8")
    print(f"  {_KILO_PLUGIN_PATH}  ->  tool.execute.before hook written")

    write_config_file = _kilo_config_write_path(project_dir)
    write_config_file.parent.mkdir(parents=True, exist_ok=True)
    plugins = config.get("plugin")
    if not isinstance(plugins, list):
        plugins = []
        config["plugin"] = plugins
    entry = plugin_file.resolve().as_uri()
    if entry not in plugins:
        plugins.append(entry)
        write_config_file.write_text(json.dumps(config, indent=2), encoding="utf-8")
        print(f"  {write_config_file.relative_to(project_dir)}  ->  plugin registered")
    else:
        print(
            f"  {config_file.relative_to(project_dir)}  ->  plugin already registered (no change)"
        )
def _uninstall_kilo_plugin(project_dir: Path) -> None:
    """Remove graphify.js plugin and deregister it without rewriting user JSONC."""
    plugin_file = project_dir / _KILO_PLUGIN_PATH
    if plugin_file.exists():
        plugin_file.unlink()
        print(f"  {_KILO_PLUGIN_PATH}  ->  removed")

    config_file = _kilo_config_path(project_dir)
    if not config_file.exists():
        return
    write_config_file = _kilo_config_write_path(project_dir)
    config = _load_json_like(config_file)
    plugins = config.get("plugin", [])
    if not isinstance(plugins, list):
        plugins = []
    entry = plugin_file.resolve().as_uri()
    if entry in plugins:
        config["plugin"] = [plugin for plugin in plugins if plugin != entry]
        if not config["plugin"]:
            config.pop("plugin")
        write_config_file.parent.mkdir(parents=True, exist_ok=True)
        write_config_file.write_text(json.dumps(config, indent=2), encoding="utf-8")
        print(
            f"  {write_config_file.relative_to(project_dir)}  ->  plugin deregistered"
        )
# OpenCode tool.execute.before plugin — fires before every tool call.
# Injects a graph reminder into shell command output when graph.json exists.
_OPENCODE_PLUGIN_JS = """\
// graphify OpenCode plugin
// Injects a knowledge graph reminder before the first shell command of a
// session when the graph exists.
//
// One file for both runtimes. OpenCode 2 reads `id` and `setup()` from the
// default export; OpenCode 1 (1.3.4 and later) reads `server()` from it. Each
// ignores the other's function. Nothing is imported from an opencode package:
// a plain file in .opencode/plugins/ cannot resolve one.
//
// IMPORTANT: keep the reminder string free of backticks and $(...) constructs.
// The hook prepends `echo "<reminder>" ; <cmd>` to the user's shell command;
// backticks inside the double-quoted echo trigger command substitution,
// which both corrupts tool output and silently executes the very graphify
// command we are only suggesting. Plain words render fine in opencode's TUI.
import { existsSync } from "fs";
import { join } from "path";

// ';' not '&&' — Windows PowerShell 5.1 rejects '&&' as a statement
// separator, breaking the first shell command of the session (#1646).
const REMINDER =
  'echo "[graphify] knowledge graph at graphify-out/. For focused questions, run graphify query with your question (scoped subgraph, usually much smaller than GRAPH_REPORT.md) instead of grepping raw files. Read GRAPH_REPORT.md only for broad architecture context." ; ';

const hasGraph = (directory) => existsSync(join(directory, "graphify-out", "graph.json"));

// A project and a directory above it (often ~) can each hold a copy of this
// file, and OpenCode loads both. OpenCode 2 fails the second plugin with the
// same id ("Duplicate plugin ID"), so the id carries this file's location. The
// copies share one record of who was reminded, so a command gets one reminder.
const location = [...import.meta.url].reduce((hash, ch) => (Math.imul(hash, 31) + ch.charCodeAt(0)) >>> 0, 7);
const reminded = (globalThis.__graphifyReminded ??= new Set());

export default {
  id: `graphify-${location.toString(16)}`,

  // OpenCode 2: the command tool is "shell", and one server outlives many
  // sessions, so the reminder is tracked per session.
  async setup(ctx) {
    await ctx.tool.hook("execute.before", (event) => {
      if (event.tool !== "shell" || typeof event.input?.command !== "string") return;
      if (reminded.has(event.sessionID)) return;
      if (!hasGraph(ctx.location.directory)) return;

      event.input = { ...event.input, command: REMINDER + event.input.command };
      reminded.add(event.sessionID);
    });
  },

  // OpenCode 1: the command tool is "bash", and the server lives as long as
  // the session, so the reminder is tracked per project directory.
  async server({ directory }) {
    return {
      "tool.execute.before": async (input, output) => {
        if (input.tool !== "bash" || typeof output.args?.command !== "string") return;
        if (reminded.has(directory)) return;
        if (!hasGraph(directory)) return;

        output.args.command = REMINDER + output.args.command;
        reminded.add(directory);
      },
    };
  },
};
"""
_OPENCODE_PLUGIN_PATH = Path(".opencode") / "plugins" / "graphify.js"
_OPENCODE_CONFIG_PATH = Path(".opencode") / "opencode.json"


def _opencode_dir(*, project: bool, project_dir: Path | None = None) -> Path:
    """OpenCode's config dir: <project>/.opencode, or ~/.config/opencode globally.

    OpenCode loads plugins from <dir>/plugins/ in both. The global dir has no
    .opencode/ segment, so it cannot be built by joining _OPENCODE_PLUGIN_PATH
    onto a base the way the project one is (#3398).
    """
    if project:
        return (project_dir or Path(".")) / ".opencode"
    return Path.home() / ".config" / "opencode"
# First line of every plugin graphify has written, back to the first one (#71).
_OPENCODE_PLUGIN_HEADER = "// graphify OpenCode plugin"
def _opencode_plugin_is_v1_only(body: str) -> bool:
    """True for a graphify plugin written before the OpenCode 2 entrypoint.

    Releases up to 0.9.74 exported a named ``GraphifyPlugin`` function and
    nothing else. OpenCode 2 needs a default export, so it rejects the file
    with "Plugin must export a default definition" (#3554, #3732).
    """
    return body.startswith(_OPENCODE_PLUGIN_HEADER) and "export default" not in body
def _opencode_config_names_plugin(opencode_dir: Path) -> bool:
    """True when opencode.json still mentions the bare plugin path."""
    try:
        raw = (opencode_dir / _OPENCODE_CONFIG_PATH.name).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return f'"{_OPENCODE_PLUGIN_PATH.as_posix()}"' in raw
def _drop_opencode_config_entry(opencode_dir: Path) -> bool:
    """Remove the plugin entry older releases wrote into opencode.json.

    The entry was the bare path ``.opencode/plugins/graphify.js``. OpenCode
    loads every file in ``.opencode/plugins/`` on its own, so the entry was
    never needed, and OpenCode 2 reads a bare path as an npm package name and
    fails to install it (#3732). Returns True when the config changed.
    """
    config_file = opencode_dir / _OPENCODE_CONFIG_PATH.name
    entry = _OPENCODE_PLUGIN_PATH.as_posix()
    try:
        raw = config_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    try:
        config = json.loads(raw)
    except ValueError:
        # OpenCode accepts comments in this file, json does not. Rewriting it
        # would drop them, so say what to remove instead.
        if f'"{entry}"' in raw:
            print(
                f"  {config_file}  ->  not plain JSON, left as is; "
                f'remove "{entry}" from its plugin list by hand'
            )
        return False
    if not isinstance(config, dict):
        return False
    changed = False
    for key in ("plugin", "plugins"):
        plugins = config.get(key)
        if isinstance(plugins, list) and entry in plugins:
            config[key] = [p for p in plugins if p != entry]
            if not config[key]:
                config.pop(key)
            changed = True
    if changed:
        # ensure_ascii=False: keep the user's non-ASCII values readable.
        _write_text_atomic(config_file, json.dumps(config, indent=2, ensure_ascii=False))
    return changed
def _install_opencode_plugin(opencode_dir: Path) -> None:
    """Write graphify.js into <opencode_dir>/plugins/, where OpenCode discovers it.

    ``opencode_dir`` comes from _opencode_dir. Both files are replaced
    atomically. The CLI refresh can run this while OpenCode is watching them,
    and it must never see half a plugin.
    """
    plugin_file = opencode_dir / _OPENCODE_PLUGIN_PATH.relative_to(".opencode")
    _write_text_atomic(plugin_file, _OPENCODE_PLUGIN_JS)
    print(f"  {plugin_file}  ->  tool.execute.before hook written")

    if _drop_opencode_config_entry(opencode_dir):
        print(f"  {opencode_dir / _OPENCODE_CONFIG_PATH.name}  ->  stale plugin entry removed")
def _uninstall_opencode_plugin(opencode_dir: Path) -> None:
    """Remove graphify.js plugin and deregister from opencode.json."""
    plugin_file = opencode_dir / _OPENCODE_PLUGIN_PATH.relative_to(".opencode")
    if plugin_file.exists():
        plugin_file.unlink()
        print(f"  {plugin_file}  ->  removed")

    if _drop_opencode_config_entry(opencode_dir):
        print(f"  {opencode_dir / _OPENCODE_CONFIG_PATH.name}  ->  plugin deregistered")


_HOOK_EXE_VERSION_RE = re.compile(r"\b(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.\-]+)?)")
# One probe and one warning per executable path per process: an install resolves
# the exe once per artifact it writes, and a probe costs a whole interpreter start.
_HOOK_EXE_VERSIONS: "dict[str, str | None]" = {}
_HOOK_EXE_WARNED: "set[str]" = set()


def _reported_exe_version(exe: str) -> str | None:
    """The version *exe* reports for itself, or None when it cannot be asked."""
    if exe in _HOOK_EXE_VERSIONS:
        return _HOOK_EXE_VERSIONS[exe]
    reported: str | None = None
    try:
        done = subprocess.run(
            [exe, "--version"], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        done = None
    if done is not None and done.returncode == 0:
        match = _HOOK_EXE_VERSION_RE.search(done.stdout or "") or _HOOK_EXE_VERSION_RE.search(
            done.stderr or ""
        )
        if match:
            reported = match.group(1)
    _HOOK_EXE_VERSIONS[exe] = reported
    return reported


def _is_this_install(exe: str) -> bool:
    """Whether *exe* lives beside the interpreter running this install.

    A console script in ``sys.executable``'s own directory imports the package
    installed in that same environment, so it is this install by construction.
    Probing it would spawn a subprocess on every install and make the answer
    depend on the caller's PATH for no information.

    Compare the unresolved absolute paths: a virtualenv's ``bin/python`` is a
    symlink to the base interpreter, so resolving it would leave the venv and
    never match the console script beside it.
    """
    try:
        return Path(os.path.abspath(exe)).parent == Path(os.path.abspath(sys.executable)).parent
    except (OSError, ValueError):
        return False


def _warn_if_hook_exe_is_stale(exe: str) -> None:
    """Warn when the hooks would run a graphify other than this one.

    `_resolve_graphify_exe` prefers whatever `graphify` PATH resolves to, which
    need not be the package running this install: a stale pip copy, an older
    pipx/uv tool, or a wrapper script earlier on PATH. Such a copy predates
    whatever this install writes, so its guard answers the way it always did -
    or prints nothing at all for a subcommand it does not have - while the
    install reports success. The result is a guard that fires and does nothing,
    which is worse than no guard, because nothing tells the user.

    Only a *mismatch* is reported, and only once per path: an unreachable or
    unparsable executable, and a package whose own version is unknown, say
    nothing, since no claim can be made about them with confidence.
    """
    if not exe or exe == "graphify" or exe in _HOOK_EXE_WARNED:
        return
    if not os.path.isabs(exe) or __version__ == "unknown" or _is_this_install(exe):
        return
    reported = _reported_exe_version(exe)
    if reported is None or reported == __version__:
        return
    _HOOK_EXE_WARNED.add(exe)
    print(
        f"  warning: hooks point at {exe} (graphify {reported}), not this install "
        f"(graphify {__version__}). That copy predates the hooks being written, so "
        "its guard may answer nothing - or only advise - where these hooks expect it "
        "to act; put the directory of this graphify first on PATH, or re-run the "
        "install from the copy you want wired.",
        file=sys.stderr,
    )


def _resolve_graphify_exe(project: bool = False) -> str:
    """Return the absolute path to the graphify executable, with forward slashes.

    With *project* set, return the bare ``graphify`` command instead. A
    project-scoped install writes hook config the installer then tells the user
    to commit, so an absolute path resolved from the installing machine is wrong
    for every other clone: it names a directory that does not exist there, and
    the drive letter and ``.EXE`` casing do not even survive between two Windows
    checkouts. A committed hook refers to ``graphify`` the way it would refer to
    ``git`` or ``node``, and PATH resolves it per machine (#3129).

    Falls back to bare 'graphify' if resolution fails. Using an absolute path
    ensures the hook works in environments where the venv Scripts/ directory is
    not on PATH (e.g. VS Code Codex extension on Windows).

    The path is normalized to forward slashes so it survives every shell that
    runs the hook command. On Windows, Claude Code runs command-type hooks
    through Git Bash by default, where an unquoted backslash is an escape
    character: a raw ``C:\\Users\\me\\graphify.EXE`` collapses to
    ``C:Usersmegraphify.EXE: command not found`` and the guard silently fails.
    Forward slashes are accepted by Git Bash, cmd.exe, and PowerShell alike, and
    ``.replace`` is a no-op on POSIX where paths already use forward slashes.
    """
    import shutil
    if project:
        # The committed config spells the bare `graphify` command, which resolves
        # through PATH when the hook fires - the same trap as user scope, so name
        # the mismatch here too rather than ship a silently inert guard.
        offered = shutil.which("graphify")
        if offered:
            _warn_if_hook_exe_is_stale(offered.replace("\\", "/"))
        return "graphify"
    found = shutil.which("graphify")
    if not found:
        # Derive from sys.executable: same Scripts/ (Windows) or bin/ (Unix) dir
        scripts_dir = Path(sys.executable).parent
        for name in ("graphify.exe", "graphify"):
            candidate = scripts_dir / name
            if candidate.exists():
                found = str(candidate)
                break
    exe = (found or "graphify").replace("\\", "/")
    if found:
        # Whatever PATH offered is what every written hook will run; if it is not
        # this install, say so now rather than let a silently inert guard ship.
        _warn_if_hook_exe_is_stale(exe)
    return exe


def _install_codex_hook(project_dir: Path, project: bool = False) -> None:
    """Add graphify PreToolUse hook to .codex/hooks.json.

    A project-scoped install emits the bare command, since .codex/hooks.json is
    then committed and an installing machine's path is wrong there (#3129).
    """
    hooks_path = project_dir / ".codex" / "hooks.json"
    hooks_path.parent.mkdir(parents=True, exist_ok=True)

    existing = _read_settings_for_merge(hooks_path)

    # A resolved path with spaces or shell syntax must be quoted, or every
    # shell that runs the hook command (Git Bash, cmd.exe, sh) word-splits it
    # or expands it before the guard can fire.
    graphify_exe = _quote_hook_path(_resolve_graphify_exe(project=project))
    hook_entry = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [{"type": "command", "command": f"{graphify_exe} hook-check"}],
                }
            ]
        }
    }

    hooks = existing.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        _refuse_to_modify(hooks_path)
    pre_tool = hooks.setdefault("PreToolUse", [])
    if not isinstance(pre_tool, list):
        _refuse_to_modify(hooks_path)
    hooks["PreToolUse"] = _strip_graphify_hooks(pre_tool)
    hooks["PreToolUse"].extend(hook_entry["hooks"]["PreToolUse"])
    _write_settings_with_backup(hooks_path, existing)
    print(
        f"  .codex/hooks.json  ->  PreToolUse hook registered ({graphify_exe} hook-check"
        " - intentional no-op; Codex Desktop rejects additionalContext on PreToolUse,"
        " so graph guidance comes from AGENTS.md)"
    )


def _uninstall_codex_hook(project_dir: Path) -> None:
    """Remove graphify PreToolUse hook from .codex/hooks.json."""
    hooks_path = project_dir / ".codex" / "hooks.json"
    if not hooks_path.exists():
        return
    try:
        existing = json.loads(hooks_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return
    pre_tool = existing.get("hooks", {}).get("PreToolUse", [])
    if not isinstance(pre_tool, list):
        return
    filtered = _strip_graphify_hooks(pre_tool)
    if filtered == pre_tool:
        return
    existing["hooks"]["PreToolUse"] = filtered
    _write_settings_with_backup(hooks_path, existing)
    print(f"  .codex/hooks.json  ->  PreToolUse hook removed")
# --- DeepSeek Harness (dsh) ---------------------------------------------------
#
# dsh reads no hook file on its own. Its Claude-Code bridge
# (@deepseek-ai/dsh-hooks-claude-code) must be mounted as a composition row whose
# `configPath` points at a Claude-shaped hooks.json, so a dsh install writes three
# things - the skill, that hooks.json, and a cordis overlay that mounts the
# bridge - and printing the activation command is what makes them live.
_DSH_BRIDGE_PACKAGE = "@deepseek-ai/dsh-hooks-claude-code"
# Pinned, never `latest`: the published latest dist-tag lags the repository
# (0.0.1-rc.5 vs 0.2.3-alpha.3), and the old bridge predates the event contract
# these hooks rely on. dsh matches the bridge's exact peer versions and disables
# a bridge that does not match the running dsh line at mount, so this must track
# dsh's current line.
_DSH_BRIDGE_VERSION = "0.2.3-alpha.3"
_DSH_BRIDGE_SPEC = f"{_DSH_BRIDGE_PACKAGE}@{_DSH_BRIDGE_VERSION}"
# dsh's hook parser reads `timeout` as SECONDS (it maps to timeoutSec), unlike
# Claude Code's milliseconds.
_DSH_HOOK_TIMEOUT_SECONDS = 10
_DSH_OVERLAY_NAME = "graphify.cordis.yml"
# Stable composition row id: `dsh --dump-config` and uninstall both address the
# bridge by this id, so it must never change.
_DSH_OVERLAY_ID = "graphify-hooks"
_DSH_FENCE_START = "# >>> graphify"
_DSH_FENCE_END = "# <<< graphify"


def _dsh_home() -> Path:
    """dsh's home (skills, sessions, machine-wide patch layer); $DSH_HOME relocates it."""
    return Path(os.environ.get("DSH_HOME") or (Path.home() / ".dsh"))


def _dsh_hooks_path(project: bool = False, project_dir: Path | None = None) -> Path:
    """Where this install scope's Claude-shaped hook config lives."""
    if project:
        return (project_dir or Path(".")) / ".dsh" / "hooks.json"
    return _dsh_home() / "hooks.json"


# Characters safe to leave unquoted in a hook command word on the shells the
# hosts run hooks through. Anything else - whitespace, quotes, `$`, backticks,
# `;`, `&`, globs, `%` - is something one of those shells acts on, so the path
# is quoted even when it would word-split fine unquoted (PR #5443 review: an
# unquoted `$` in a path expanded before the guard ran).
_HOOK_PATH_SAFE = re.compile(r"[A-Za-z0-9_./:@+\-,]+")


def _quote_hook_path(path: str) -> str:
    """Quote one executable path inside a hook command string.

    The hook config holds a single command string that the host runs through its
    shell, so a path with a space word-splits unless it is quoted, and a path
    carrying shell syntax expands or splits even without one. Double quotes
    group the word and make `;`, `&` and globs literal; POSIX shells still
    expand `$` and a backtick inside them, so escape those (and the two
    characters double quotes treat specially) for a POSIX host. On Windows,
    cmd.exe and PowerShell read double quotes but have no common escape for an
    expanding `$`/`%` inside them; a Windows install path with those characters
    is left to the host's own quoting. Only the escape for an embedded quote
    differs between the platforms, so pick the dialect of the running host.
    """
    if _HOOK_PATH_SAFE.fullmatch(path):
        return path
    if sys.platform == "win32":
        inner = path.replace('"', '""')
    else:
        inner = re.sub(r'([\\$`"])', r"\\\1", path)
    return f'"{inner}"'


def _dsh_exe(project: bool) -> str:
    """The command prefix the hook config spells, quoted for the host shell.

    A project-scoped config is committed, so it names the bare `graphify` command
    and PATH resolves it per machine; a user-scoped one names the resolved path.
    """
    return _quote_hook_path(_resolve_graphify_exe(project=project))


def _dsh_pretooluse_hooks(strict: bool, project: bool) -> "list[dict]":
    """dsh's guard hooks: lowercase matchers, seconds timeout, opt-in blocking.

    Matchers are literal, case-sensitive pipe alternatives in the Claude dialect
    (`pattern.split('|').includes(query)`), and dsh registers its tools as
    `read`/`grep`/`glob`/`bash` - a capitalized matcher fires on nothing.

    The flags mirror Claude Code exactly: a plain install writes no blocking flag
    (advisory only) and `--strict` appends `--strict`. There is no second policy
    for the second host, so the one-shot deny behind that flag is the whole of
    both hosts' enforcement.
    """
    exe = _dsh_exe(project)
    flags = " --strict" if strict else ""

    def _group(matcher: str, kind: str) -> dict:
        return {"matcher": matcher,
                "hooks": [{"type": "command", "command": f"{exe} hook-guard {kind}{flags}",
                           "timeout": _DSH_HOOK_TIMEOUT_SECONDS}]}

    return [_group("bash|grep", "search"), _group("read|glob", "read")]


def _dsh_sessionstart_hooks(project: bool = False) -> "list[dict]":
    """dsh's SessionStart hook: orient every start source, reset after a compaction.

    `hook-guard session` is host-neutral - it states the graph for any source and
    clears the nudge/deny budget only when the source is `compact` - so dsh gets
    the one line on startup/resume/clear as well, which Claude Code's
    compact-only hook cannot do.
    """
    return [{
        "matcher": "startup|resume|clear|compact",
        "hooks": [{"type": "command", "command": f"{_dsh_exe(project)} hook-guard session",
                   "timeout": _DSH_HOOK_TIMEOUT_SECONDS}],
    }]


def _install_dsh_hooks(hooks_path: Path, *, strict: bool, project: bool) -> None:
    """Merge graphify's guard hooks into a dsh hooks.json, keeping user entries."""
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    settings = _read_settings_for_merge(hooks_path)
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        _refuse_to_modify(hooks_path)
    pre_tool = hooks.setdefault("PreToolUse", [])
    if not isinstance(pre_tool, list):
        _refuse_to_modify(hooks_path)
    session_start = hooks.setdefault("SessionStart", [])
    if not isinstance(session_start, list):
        _refuse_to_modify(hooks_path)
    hooks["PreToolUse"] = _strip_graphify_hooks(pre_tool) + _dsh_pretooluse_hooks(strict, project)
    hooks["SessionStart"] = _strip_graphify_hooks(session_start) + _dsh_sessionstart_hooks(project)
    _write_settings_with_backup(hooks_path, settings)
    state = "strict (one deny per session)" if strict else "advisory only"
    print(f"  {hooks_path}  ->  PreToolUse hooks registered (bash|grep, read|glob; {state})")
    print(f"  {hooks_path}  ->  SessionStart hook registered (startup|resume|clear|compact)")
    if not strict:
        # "No enforcement" must be a visible choice, not a surprise: name the flag
        # that switches this install to the same one-shot deny Claude Code gets.
        print("  advisory install: re-run with --strict to block the first raw read or grep per session")


def _uninstall_dsh_hooks(hooks_path: Path) -> bool:
    """Drop graphify's own hook entries from a dsh hooks.json, keeping the rest."""
    if not hooks_path.exists():
        return False
    try:
        settings = json.loads(hooks_path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return False
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    if not isinstance(hooks, dict):
        return False
    removed = False
    for event in ("PreToolUse", "SessionStart"):
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        filtered = _strip_graphify_hooks(groups)
        if filtered != groups:
            hooks[event] = filtered
            removed = True
    if removed:
        _write_settings_with_backup(hooks_path, settings)
        print(f"  {hooks_path}  ->  graphify hooks removed")
    return removed


def _dsh_overlay_rows(hooks_path: Path, *, project: bool) -> str:
    """The cordis patch row that mounts the hook bridge over *hooks_path*.

    `configPath` is process-level in the bridge and resolves against the launch
    cwd, so a committed project overlay keeps it relative (it must work from a
    clone), while a home-layer fence names the absolute path, since dsh may be
    started anywhere. `projectDir` is set only for the project overlay: the home
    layer leaves it unset so the bridge falls back to each session's own cwd and
    the guard answers for whichever repo is open.
    """
    if project:
        config_path = "./.dsh/hooks.json"
    else:
        config_path = hooks_path.as_posix()
    lines = [
        "- insert:",
        f"  - id: {_DSH_OVERLAY_ID}",
        f"    name: '{_DSH_BRIDGE_PACKAGE}'",
        "    config:",
        # json.dumps emits a YAML double-quoted scalar and escapes an embedded
        # quote, backslash or newline: $DSH_HOME decides this path, and an
        # unescaped one would rewrite the row rather than name a file.
        f"      configPath: {json.dumps(config_path)}",
    ]
    if project:
        lines.append("      projectDir: .")
    return "\n".join(lines) + "\n"


def _read_dsh_patch(path: Path) -> "str | None":
    """The shared patch layer's text, or None when it cannot be read as UTF-8.

    One policy for every reader: a file graphify cannot parse is not graphify's
    to rewrite. The writers leave it untouched rather than treat a failed read
    as an empty file and replace the user's configuration with graphify's block.
    """
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _install_dsh_overlay(
    project_dir: Path, *, project: bool, hooks_path: Path
) -> "tuple[Path, bool]":
    """Write the project overlay whole, or fence graphify's block into the home layer.

    The second element is whether this scope's overlay now carries graphify's
    mount row: False when the home patch was left untouched (an incomplete fence
    or an unreadable file), which the caller must not report as an active install.
    """
    rows = _dsh_overlay_rows(hooks_path, project=project)
    if project:
        overlay = project_dir / ".dsh" / _DSH_OVERLAY_NAME
        overlay.parent.mkdir(parents=True, exist_ok=True)
        _write_text_atomic(overlay, rows)
        print(f"  overlay          ->  {overlay}")
        return overlay, True
    patch_path = _dsh_home() / "cordis.patch.yml"
    fence_present = _write_dsh_fence(patch_path, rows)
    suffix = "graphify fence" if fence_present else "graphify fence NOT written"
    print(f"  overlay          ->  {patch_path} ({suffix})")
    return patch_path, fence_present


def _write_dsh_fence(patch_path: Path, rows: str) -> bool:
    """Replace or append only graphify's fenced block in a shared patch layer.

    The home patch is the user's own configuration, free to carry comments and
    formatting a YAML round-trip would destroy, so the block is edited as text and
    nothing outside the fence is touched. A partial or hand-mangled fence is left
    alone and the block printed for the user to place: guessing where it ends
    would rewrite someone's file. Returns whether the block is now in the file;
    an unreadable patch is likewise left untouched, never replaced by the block
    alone, and the caller fails the install rather than claim an active guard.
    """
    block = f"{_DSH_FENCE_START}\n{rows}{_DSH_FENCE_END}\n"
    existing = _read_dsh_patch(patch_path) if patch_path.exists() else ""
    if existing is None:
        print(f"error: cannot read {patch_path}; leaving it untouched.", file=sys.stderr)
        return False
    lines = existing.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.strip() == _DSH_FENCE_START]
    ends = [i for i, line in enumerate(lines) if line.strip() == _DSH_FENCE_END]
    if len(starts) == 1 and len(ends) == 1 and ends[0] > starts[0]:
        content = "".join(lines[: starts[0]] + [block] + lines[ends[0] + 1:])
    elif starts or ends:
        print(f"note: {patch_path} carries an incomplete graphify fence; leaving it untouched.")
        print("Add this block to that file by hand:")
        print(block)
        return False
    else:
        content = existing
        if content and not content.endswith("\n"):
            content += "\n"
        content += block
    patch_path.parent.mkdir(parents=True, exist_ok=True)
    _write_text_atomic(patch_path, content)
    return True


def _remove_dsh_fence(patch_path: Path) -> bool:
    """Remove graphify's fenced block from a shared patch layer, if well-formed."""
    if not patch_path.exists():
        return False
    existing = _read_dsh_patch(patch_path)
    if existing is None:
        return False
    lines = existing.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.strip() == _DSH_FENCE_START]
    ends = [i for i, line in enumerate(lines) if line.strip() == _DSH_FENCE_END]
    if len(starts) != 1 or len(ends) != 1 or ends[0] < starts[0]:
        return False
    content = "".join(lines[: starts[0]] + lines[ends[0] + 1:])
    if content == existing:
        return False
    _write_text_atomic(patch_path, content)
    print(f"  overlay          ->  {patch_path} (graphify fence removed)")
    return True


# A profile can name the bridge and still be unable to mount it: `declared` means
# package.json has the dependency but node_modules carries no copy, and only `ok`
# is a version dsh can actually load. `stale` is a copy older than the pin, which
# predates the event contract these hooks rely on.
_DSH_BRIDGE_OK = "ok"
_DSH_BRIDGE_STALE = "stale"
_DSH_BRIDGE_DECLARED = "declared"
_DSH_BRIDGE_MISSING = "missing"
_DSH_BRIDGE_INCOMPATIBLE = "incompatible"
_DSH_BRIDGE_UNVERIFIED = "unverified"


class _DshBridgeStatus(NamedTuple):
    """One profile's bridge state and the phrase the reports print for it."""
    state: str
    version: str
    reason: str = ""


def _dsh_version_key(version: str) -> tuple[int, int, int, int, tuple[str, ...]] | None:
    """Sortable semver key, or None when *version* is not a comparable release.

    Only releases and prereleases of the form `MAJOR.MINOR.PATCH[-pre]` compare;
    a dist-tag, git spec or garbage returns None so the caller reports the bridge
    as unverified instead of inventing an ordering for it.
    """
    match = re.fullmatch(
        r"v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?",
        version.strip(),
    )
    if not match:
        return None
    major, minor, patch, prerelease = match.groups()
    if prerelease is None:
        # A release outranks every prerelease of the same core (0.2.3 > 0.2.3-rc.1).
        return (int(major), int(minor), int(patch), 1, ())
    parts = tuple(
        f"{int(part):010d}" if part.isdigit() else part for part in prerelease.split(".")
    )
    return (int(major), int(minor), int(patch), 0, parts)


_NPM_VERSION = r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?"


def _dsh_runtime_version() -> str | None:
    """The running dsh's version, or None when `dsh --version` cannot be read.

    dsh disables a plugin whose declared dsh requirements the running version
    does not satisfy, so the bridge is only usable while its peers match this.
    A missing or unlaunchable `dsh` is not an error: the caller then trusts the
    pin alone.
    """
    exe = shutil.which("dsh")
    if exe is None:
        return None
    command = [exe, "--version"]
    if sys.platform == "win32" and exe.lower().endswith((".cmd", ".bat")):
        command = [os.environ.get("COMSPEC", "cmd.exe"), "/c", *command]
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    match = re.search(rf"\bv?({_NPM_VERSION})", completed.stdout)
    return match.group(1) if match else None


def _dsh_installed_bridge_manifest(profile_dir: Path) -> dict | None:
    """The bridge manifest actually present in a profile's node_modules."""
    manifest = (
        profile_dir
        / "node_modules"
        / "@deepseek-ai"
        / "dsh-hooks-claude-code"
        / "package.json"
    )
    try:
        data = json.loads(manifest.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _dsh_bridge_requirements(manifest: dict) -> "dict[str, str] | None":
    """The dsh requirements dsh checks on a plugin, or None when unreadable.

    Mirrors dsh's `unmetRequirements`: an own ``engines.dsh`` range decides
    alone; otherwise every ``@deepseek-ai/dsh`` / ``@deepseek-ai/dsh-*`` peer is
    a requirement. Malformed fields are refused rather than guessed - dsh
    disables a plugin whose requirements it cannot validate.
    """
    if "engines" in manifest:
        engines = manifest["engines"]
        if not isinstance(engines, dict):
            return None
        if "dsh" in engines:
            requirement = engines["dsh"]
            return {"engines.dsh": requirement} if isinstance(requirement, str) else None
    if "peerDependencies" not in manifest:
        return {}
    peers = manifest["peerDependencies"]
    if not isinstance(peers, dict):
        return None
    requirements: dict[str, str] = {}
    for name, requirement in peers.items():
        if name != "@deepseek-ai/dsh" and not name.startswith("@deepseek-ai/dsh-"):
            continue
        if not isinstance(requirement, str):
            return None
        requirements[name] = requirement
    return requirements


def _dsh_requirement_satisfied(version: str, requirement: str) -> "bool | None":
    """Whether *version* meets an npm range as dsh evaluates it.

    dsh calls `semver.satisfies(runtime, range, {includePrerelease: true})`.
    The forms dsh plugins declare are covered: `*`, an exact version,
    comparators, `^`, `~`, space-separated AND and `||` alternatives. A form
    this cannot evaluate returns None, so the caller reports the bridge as
    unconfirmed instead of guessing either way.
    """
    got = _dsh_version_key(version)
    if got is None:
        return None
    alternatives = [alt.strip() for alt in requirement.split("||")]
    if not alternatives or any(not alt for alt in alternatives):
        return None
    answers: list[bool] = []
    for alternative in alternatives:
        if " - " in alternative:
            return None
        answer = True
        for token in alternative.split():
            met = _dsh_comparator_satisfied(got, token)
            if met is None:
                return None
            answer = answer and met
        answers.append(answer)
    return any(answers)


def _dsh_comparator_satisfied(
    got: tuple[int, int, int, int, tuple[str, ...]], token: str
) -> "bool | None":
    if token in ("*", "x", "X"):
        return True
    if token.startswith("workspace:"):
        # dsh substitutes the running version for peer workspace specs; any
        # other workspace form is unmet, as dsh treats it.
        return True if token in ("workspace:^", "workspace:~", "workspace:*") else None
    if token.startswith("^"):
        return _dsh_caret_satisfied(got, token[1:])
    if token.startswith("~"):
        return _dsh_tilde_satisfied(got, token[1:])
    match = re.fullmatch(r"(<=|>=|<|>|=)?\s*(.+)", token)
    if not match:
        return None
    operator, raw = match.groups()
    want = _dsh_version_key(raw)
    if want is None:
        return None
    if operator == ">=":
        return got >= want
    if operator == ">":
        return got > want
    if operator == "<=":
        return got <= want
    if operator == "<":
        return got < want
    return got == want  # `=x.y.z` and a bare version


def _dsh_caret_satisfied(
    got: tuple[int, int, int, int, tuple[str, ...]], raw: str
) -> "bool | None":
    if raw in ("", "*", "x", "X"):
        return True
    want = _dsh_version_key(raw)
    if want is None:
        return None
    major, minor, patch = want[0], want[1], want[2]
    if major > 0:
        upper = _dsh_version_key(f"{major + 1}.0.0")
    elif minor > 0:
        upper = _dsh_version_key(f"0.{minor + 1}.0")
    else:
        upper = _dsh_version_key(f"0.0.{patch + 1}")
    return upper is not None and want <= got < upper


def _dsh_tilde_satisfied(
    got: tuple[int, int, int, int, tuple[str, ...]], raw: str
) -> "bool | None":
    if raw in ("", "*", "x", "X"):
        return True
    want = _dsh_version_key(raw)
    if want is None:
        return None
    upper = _dsh_version_key(f"{want[0]}.{want[1] + 1}.0")
    return upper is not None and want <= got < upper


def _dsh_declared_bridge_spec(manifest: Path) -> str | None:
    """The spec a profile's package.json declares for the bridge, if any."""
    try:
        data = json.loads(manifest.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    for key in ("dependencies", "optionalDependencies", "devDependencies"):
        deps = data.get(key)
        if isinstance(deps, dict) and _DSH_BRIDGE_PACKAGE in deps:
            spec = deps[_DSH_BRIDGE_PACKAGE]
            return spec if isinstance(spec, str) else ""
    return None


def _dsh_bridge_report() -> dict[str, _DshBridgeStatus]:
    """Per dsh profile: whether dsh can mount the bridge, and the reason.

    A declared dependency is not a mounted plugin, so this reads the installed
    `package.json` rather than trusting the declaration: an old or half-installed
    bridge is exactly the state that makes the guard silently inert. A bridge
    newer than the pin is not automatically usable either: dsh disables a
    bridge whose declared dsh requirements the running version misses, so when
    `dsh --version` answers, that is the check; when it does not, only the pin
    itself is confirmed (#5443).
    """
    report: dict[str, _DshBridgeStatus] = {}
    runtime = _dsh_runtime_version()
    pinned_key = _dsh_version_key(_DSH_BRIDGE_VERSION)
    for manifest in sorted((_dsh_home() / "profiles").glob("*/package.json")):
        name = manifest.parent.name
        spec = _dsh_declared_bridge_spec(manifest)
        if spec is None:
            report[name] = _DshBridgeStatus(_DSH_BRIDGE_MISSING, "", "not declared")
            continue
        installed_manifest = _dsh_installed_bridge_manifest(manifest.parent)
        installed = installed_manifest.get("version") if installed_manifest else None
        if not (isinstance(installed, str) and installed):
            report[name] = _DshBridgeStatus(
                _DSH_BRIDGE_DECLARED, spec,
                "declared in package.json, not installed on disk",
            )
            continue
        installed_key = _dsh_version_key(installed)
        if installed_key is None or pinned_key is None:
            report[name] = _DshBridgeStatus(
                _DSH_BRIDGE_UNVERIFIED, installed,
                f"{installed} is not a comparable version",
            )
            continue
        if installed_key < pinned_key:
            report[name] = _DshBridgeStatus(
                _DSH_BRIDGE_STALE, installed,
                f"{installed} is older than the pinned {_DSH_BRIDGE_VERSION}",
            )
            continue
        if runtime is not None:
            status = _dsh_compatibility_status(installed, installed_manifest, runtime)
            report[name] = status
            continue
        if installed_key == pinned_key:
            report[name] = _DshBridgeStatus(_DSH_BRIDGE_OK, installed, "usable")
        else:
            report[name] = _DshBridgeStatus(
                _DSH_BRIDGE_UNVERIFIED, installed,
                f"{installed} is newer than the pinned {_DSH_BRIDGE_VERSION}, "
                "and the running dsh version is unknown",
            )
    return report


def _dsh_compatibility_status(
    installed: str, manifest: dict, runtime: str
) -> _DshBridgeStatus:
    """Apply dsh's own requirements check to one installed bridge."""
    requirements = _dsh_bridge_requirements(manifest)
    if requirements is None:
        return _DshBridgeStatus(
            _DSH_BRIDGE_UNVERIFIED, installed,
            f"{installed} declares dsh requirements graphify cannot validate",
        )
    unmet: dict[str, str] = {}
    unknown: dict[str, str] = {}
    for dependency, requirement in requirements.items():
        satisfied = _dsh_requirement_satisfied(runtime, requirement)
        if satisfied is None:
            unknown[dependency] = requirement
        elif not satisfied:
            unmet[dependency] = requirement
    if unknown:
        rendered = ", ".join(f"{dep} {req}" for dep, req in sorted(unknown.items()))
        return _DshBridgeStatus(
            _DSH_BRIDGE_UNVERIFIED, installed,
            f"{installed} declares dsh requirements graphify cannot evaluate "
            f"({rendered}) against {runtime}",
        )
    if unmet:
        rendered = ", ".join(f"{dep} {req}" for dep, req in sorted(unmet.items()))
        return _DshBridgeStatus(
            _DSH_BRIDGE_INCOMPATIBLE, installed,
            f"{installed} requires {rendered}, but the running dsh is {runtime}",
        )
    return _DshBridgeStatus(_DSH_BRIDGE_OK, installed, "usable")


# A profile name is read from a directory name and then becomes an argv word -
# and, on Windows, a word cmd.exe re-parses - so anything outside a plain path
# segment is refused rather than handed to a shell.
_DSH_PROFILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")


def _dsh_usable_profiles(
    report: dict[str, _DshBridgeStatus]
) -> list[tuple[str, str]]:
    """The profiles whose installed bridge dsh can mount."""
    return [(name, status.version) for name, status in report.items()
            if status.state == _DSH_BRIDGE_OK]


def _dsh_blocking_profiles(report: dict[str, _DshBridgeStatus]) -> list[str]:
    """The profiles whose installed bridge is not `ok`, so it cannot mount."""
    return [name for name, status in report.items()
            if status.state != _DSH_BRIDGE_OK]


def _dsh_activation_hint(profile: str | None = None) -> str:
    """The exact command that adds the pinned bridge to a profile."""
    return f"dsh plugin --profile {profile or '<name>'} add {_DSH_BRIDGE_SPEC}"


def _report_dsh_bridge(
    *, project: bool, overlay: Path, overlay_present: bool = True
) -> bool:
    """Report bridge state and how to activate; True when a profile mounts the bridge.

    The return covers the bridge alone: the caller combines it with whether this
    scope's overlay was written. ``overlay_present`` only decides which home-layer
    guidance is printed - a refused patch write must not claim the layer applies.
    Profiles are named rather than left as `<name>`: dsh boots one profile per
    run, and adding the bridge to a different one leaves the guard absent with no
    visible error.
    """
    def _line(label: str, value: str) -> None:
        print(f"  {label:<17} ->  {value}")

    report = _dsh_bridge_report()
    usable = _dsh_usable_profiles(report)
    print()
    _line("hook bridge", f"{_DSH_BRIDGE_SPEC} (pinned)")
    for name, version in usable:
        _line("bridge resolved", f"dsh profile '{name}' (installed {version})")
    if not usable:
        _line("NOT ACTIVE", "no dsh profile resolves a mountable bridge")
    for name, status in report.items():
        if status.state == _DSH_BRIDGE_STALE:
            _line("bridge stale", f"dsh profile '{name}' has {status.reason}")
            print(f"  {'':<21}run: {_dsh_activation_hint(name)}")
        elif status.state == _DSH_BRIDGE_DECLARED:
            _line("bridge unverified", f"dsh profile '{name}' has the bridge declared "
                  f"({status.version or 'a spec'}), with no installed copy")
            # `install` would install whatever the profile declares - possibly
            # the stale `latest` this report just called inert - so name the
            # pinned add that doctor uses instead.
            print(f"  {'':<21}run: {_dsh_activation_hint(name)}")
        elif status.state == _DSH_BRIDGE_INCOMPATIBLE:
            _line("bridge incompatible", f"dsh profile '{name}' has {status.reason}")
            print(f"  {'':<21}dsh disables it at mount; install the bridge release")
            print(f"  {'':<21}whose @deepseek-ai/dsh peers match the running dsh.")
        elif status.state == _DSH_BRIDGE_UNVERIFIED:
            _line("bridge unconfirmed", f"dsh profile '{name}' has {status.reason}")
            print(f"  {'':<21}run `dsh --version`, then install the matching bridge")
            print(f"  {'':<21}release, or install the pinned {_DSH_BRIDGE_SPEC}.")
    if not usable:
        missing = [name for name, status in report.items()
                   if status.state == _DSH_BRIDGE_MISSING]
        if missing:
            print("  add it to the profile you launch (`dsh --profile <name>`):")
            for name in missing:
                print(f"    {_dsh_activation_hint(name)}")
        elif not report:
            print("  no dsh profile exists yet; run `dsh` once to create one, then add the")
            print(f"  bridge to it: {_dsh_activation_hint()}")
        print("  a bare `latest` is older and predates the event contract these hooks use.")
        print("  or run `graphify dsh doctor --fix` to add it and repair the rest of the wiring.")
    print()
    if project:
        print("Mount the overlay from the repo root, then restart dsh:")
        print(f"    dsh --patch {overlay.as_posix()}")
        print("(the overlay is process-level: a session launched elsewhere will not see it).")
    elif overlay_present:
        print("The home patch layer applies to every dsh profile - restart dsh to load it.")
    else:
        print(f"The home patch at {overlay} was not updated; resolve the note above, then "
              "re-run the install.")
    return bool(usable)


def _dsh_read_text(path: Path) -> str:
    """Best-effort text read for the doctor; unreadable reads as empty."""
    text = _read_dsh_patch(path)
    return "" if text is None else text


def _dsh_hooks_map(hooks_path: Path) -> dict | None:
    """The `hooks` object of a dsh hooks.json, or None when it is not Claude-shaped."""
    try:
        settings = json.loads(_dsh_read_text(hooks_path))
    except json.JSONDecodeError:
        return None
    if not isinstance(settings, dict):
        return None
    hooks = settings.get("hooks")
    return hooks if isinstance(hooks, dict) else None


def _dsh_hook_state(hooks_path: Path) -> "tuple[int, bool]":
    """(graphify PreToolUse groups, graphify SessionStart group present)."""
    hooks = _dsh_hooks_map(hooks_path)
    if hooks is None:
        return 0, False

    def _has_guard(entries: object, needle: str) -> bool:
        return isinstance(entries, list) and any(
            isinstance(entry, dict) and needle in str(entry.get("command", ""))
            for entry in entries
        )

    groups = 0
    pre_tool = hooks.get("PreToolUse")
    if isinstance(pre_tool, list):
        groups = sum(
            1
            for group in pre_tool
            if isinstance(group, dict) and _has_guard(group.get("hooks"), "hook-guard")
        )
    session_start = hooks.get("SessionStart")
    has_session = isinstance(session_start, list) and any(
        isinstance(group, dict) and _has_guard(group.get("hooks"), "hook-guard session")
        for group in session_start
    )
    return groups, has_session


def _dsh_strict_state(hooks_path: Path) -> bool:
    """Whether an existing graphify hook setup enables the one-shot deny."""
    hooks = _dsh_hooks_map(hooks_path)
    if hooks is None:
        return False
    for groups in hooks.values():
        if not isinstance(groups, list):
            continue
        for group in groups:
            entries = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(entries, list):
                continue
            for entry in entries:
                command = str(entry.get("command", "")) if isinstance(entry, dict) else ""
                if "hook-guard" in command and command.rstrip().endswith("--strict"):
                    return True
    return False


def _dsh_repair_bridge() -> bool:
    """Add the pinned bridge to every profile that cannot mount it.

    The doctor's core fix. dsh boots exactly one profile per run and graphify
    cannot know which, so every profile present is repaired rather than guessing
    the launched one. Returns whether every profile now resolves a mountable
    bridge (False when no profile exists or `dsh` is unavailable).
    """
    report = _dsh_bridge_report()
    if not report:
        print("  cannot repair    ->  no dsh profile exists yet; run `dsh` once, then "
              "re-run `graphify dsh doctor --fix`")
        return False
    blocking = _dsh_blocking_profiles(report)
    if not blocking:
        return True
    exe = shutil.which("dsh")
    if exe is None:
        print("  cannot repair    ->  `dsh` is not on PATH; run:")
        for name in blocking:
            print(f"    {_dsh_activation_hint(name)}")
        return False
    repaired = True
    for name in blocking:
        status = report[name]
        if not _DSH_PROFILE_NAME.match(name):
            print(f"  cannot repair    ->  profile name {name!r} is not a plain path "
                  "segment; add the bridge to it by hand", file=sys.stderr)
            repaired = False
            continue
        if status.state in (_DSH_BRIDGE_INCOMPATIBLE, _DSH_BRIDGE_UNVERIFIED):
            # Neither state is a fault the pin can repair: dsh would disable the
            # pin on a different line too, and an unconfirmed newer bridge needs
            # the runtime's own version, not a downgrade.
            print(f"  {'cannot repair':<21} ->  profile '{name}': {status.reason}; "
                  "install the bridge release that matches the running dsh")
            repaired = False
            continue
        label = f"repair '{name}'"
        print(f"  {label:<21} ->  {status.reason}; dsh plugin --profile {name} add "
              f"{_DSH_BRIDGE_SPEC}")
        command = [exe, "plugin", "--profile", name, "add", _DSH_BRIDGE_SPEC]
        if sys.platform == "win32" and exe.lower().endswith((".cmd", ".bat")):
            # CreateProcess cannot launch a batch shim; go through the command shell.
            command = [os.environ.get("COMSPEC", "cmd.exe"), "/c", *command]
        try:
            completed = subprocess.run(command)
        except OSError as error:
            # A shim that cannot be launched (missing interpreter, permission)
            # is a repair that failed, not a crash out of the doctor.
            print(f"  repair failed    ->  could not run {exe}: {error}", file=sys.stderr)
            repaired = False
            continue
        if completed.returncode != 0:
            print(f"  repair failed    ->  `dsh plugin add` failed for profile '{name}'",
                  file=sys.stderr)
            repaired = False
    return repaired


def _dsh_repair_wiring(project_dir: Path, *, project: bool) -> None:
    """Rewrite one scope's skill, hook config and overlay from the install writers.

    Merges rather than replaces, so a user's own hook entries survive, and keeps
    the existing `--strict` choice instead of silently changing the policy.
    """
    hooks_path = _dsh_hooks_path(project=project, project_dir=project_dir)
    strict = _dsh_strict_state(hooks_path)
    _copy_skill_file("dsh", project=project, project_dir=project_dir)
    _install_dsh_hooks(hooks_path, strict=strict, project=project)
    _install_dsh_overlay(project_dir, project=project, hooks_path=hooks_path)


def _dsh_diagnose(project_dir: Path) -> dict:
    """Collect the doctor's observations without writing anything."""
    rows: list[tuple[str, str]] = []
    problems: list[str] = []
    warnings: list[str] = []
    mounts: list[str] = []
    incomplete = False
    report = _dsh_bridge_report()
    usable = _dsh_usable_profiles(report)

    rows.append(("dsh home", str(_dsh_home())))
    rows.append(("profiles", ", ".join(sorted(report)) if report
                 else "none under $DSH_HOME/profiles"))
    if not report:
        problems.append("no dsh profile exists yet; run `dsh` once to create one")
    for name, status in report.items():
        if status.state == _DSH_BRIDGE_OK:
            rows.append((f"bridge '{name}'", f"{status.version} (ok)"))
        elif status.state == _DSH_BRIDGE_STALE:
            rows.append((f"bridge '{name}'", f"{status.version} (stale: older than "
                         f"pinned {_DSH_BRIDGE_VERSION})"))
        elif status.state == _DSH_BRIDGE_INCOMPATIBLE:
            rows.append((f"bridge '{name}'", f"{status.reason} (dsh disables it)"))
        elif status.state == _DSH_BRIDGE_UNVERIFIED:
            rows.append((f"bridge '{name}'", status.reason))
        elif status.state == _DSH_BRIDGE_DECLARED:
            rows.append((f"bridge '{name}'", status.reason))
        else:
            rows.append((f"bridge '{name}'", f"{status.reason}; "
                         f"{_dsh_activation_hint(name)}"))

    project_overlay = project_dir / ".dsh" / _DSH_OVERLAY_NAME
    home_patch = _dsh_home() / "cordis.patch.yml"
    overlay_text = _dsh_read_text(project_overlay) if project_overlay.exists() else ""
    if f"id: {_DSH_OVERLAY_ID}" in overlay_text and _DSH_BRIDGE_PACKAGE in overlay_text:
        mounts.append("project")
        rows.append(("project overlay", f"{project_overlay.as_posix()} (mounts "
                     f"{_DSH_OVERLAY_ID})"))
    elif project_overlay.exists():
        rows.append(("project overlay", f"{project_overlay.as_posix()} (no "
                     f"{_DSH_OVERLAY_ID} row)"))
    else:
        rows.append(("project overlay", "absent"))
    patch_text = _dsh_read_text(home_patch) if home_patch.exists() else ""
    if (_DSH_FENCE_START in patch_text and f"id: {_DSH_OVERLAY_ID}" in patch_text
            and _DSH_BRIDGE_PACKAGE in patch_text):
        mounts.append("home")
        rows.append(("home patch", f"{home_patch.as_posix()} (mounts {_DSH_OVERLAY_ID})"))
    else:
        rows.append(("home patch", "no graphify fence" if home_patch.exists()
                     else "not mounted"))

    for scope in mounts:
        project = scope == "project"
        hooks_path = _dsh_hooks_path(project=project, project_dir=project_dir)
        skill = (project_dir / ".dsh" / "skills" / "graphify" / "SKILL.md") if project else (
            _dsh_home() / "skills" / "graphify" / "SKILL.md"
        )
        groups, has_session = _dsh_hook_state(hooks_path)
        rows.append((f"{scope} hooks", f"{groups} PreToolUse group(s), SessionStart "
                     f"{'wired' if has_session else 'missing'}"))
        if groups < 2 or not has_session or not skill.exists():
            incomplete = True
        if groups < 2:
            problems.append(f"{scope} hooks at {hooks_path} lack both graphify PreToolUse groups")
        if not has_session:
            problems.append(f"{scope} hooks at {hooks_path} lack the graphify SessionStart hook")
        if not skill.exists():
            # The skill is what the agent reads; a mounted overlay without it
            # points the guard at an agent that has no instructions, so this is
            # a problem, not a warning the verdict can carry at exit 0.
            problems.append(f"{scope} skill absent at {skill}")

    exe = shutil.which("graphify")
    rows.append(("graphify on PATH", exe or "not found"))
    if "project" in mounts and exe is None:
        problems.append("project hooks name a bare `graphify`, which resolves nowhere on PATH")

    for name, status in report.items():
        if status.state in (_DSH_BRIDGE_OK, _DSH_BRIDGE_MISSING):
            continue
        detail = {
            _DSH_BRIDGE_STALE: "stale",
            _DSH_BRIDGE_DECLARED: "declared but not installed",
            _DSH_BRIDGE_INCOMPATIBLE: "incompatible with the running dsh",
            _DSH_BRIDGE_UNVERIFIED: "unconfirmed",
        }.get(status.state, "unusable")
        if usable:
            warnings.append(f"profile '{name}' bridge is {detail}; launching it gets no guard")
        else:
            problems.append(f"profile '{name}' bridge is {detail}")
    if not usable and report:
        problems.append("no dsh profile resolves a mountable bridge")
    if not mounts:
        problems.append("nothing mounts graphify-hooks")
    elif len(mounts) > 1:
        problems.append("both scopes mount graphify-hooks, so the guard runs twice per tool call")

    return {"rows": rows, "problems": problems, "warnings": warnings,
            "mounts": mounts, "incomplete": incomplete, "usable": bool(usable),
            "bridge": report}


def _print_dsh_verdict(diagnosis: dict, project_dir: Path) -> None:
    print()
    if not diagnosis["problems"]:
        if diagnosis["mounts"] == ["project"]:
            overlay = project_dir / ".dsh" / _DSH_OVERLAY_NAME
            print(f"  verdict          ->  ACTIVE; launch `dsh --patch "
                  f"{overlay.as_posix()}` and restart")
        else:
            print("  verdict          ->  ACTIVE via the home layer; restart dsh")
    else:
        print("  verdict          ->  NOT ACTIVE")
        for problem in diagnosis["problems"]:
            print(f"                      - {problem}")
    for warning in diagnosis["warnings"]:
        print(f"  warning          ->  {warning}")


def _dsh_doctor(project_dir: Path | None = None, *, fix: bool = False) -> int:
    """Diagnose the dsh wiring; repair it only when `fix` is true.

    The default is read-only: it reports the wiring and writes nothing, for CI
    and post-upgrade audits. With `fix=True` the repairs are additive and
    idempotent: the pinned bridge is added to every profile that cannot mount
    it, and the active scope's skill, hook config and overlay are rewritten by
    the same writers `graphify dsh install` uses (user hook entries and the
    existing --strict choice survive). A double mount is reported but never
    silently removed: which scope to keep is the user's call.
    """
    project_dir = project_dir or Path(".")
    diagnosis = _dsh_diagnose(project_dir)
    print("graphify dsh doctor" + ("" if fix else " (read-only)"))
    for label, value in diagnosis["rows"]:
        print(f"  {label:<21} ->  {value}")

    if not fix:
        _print_dsh_verdict(diagnosis, project_dir)
        if diagnosis["problems"]:
            print("  next             ->  re-run `graphify dsh doctor --fix` to repair")
        return 0 if not diagnosis["problems"] else 1

    repaired = False
    # Every profile is repaired, not only the case where none is usable: dsh
    # boots one profile per run, so a stale sibling is still a launch that gets
    # no guard even when another profile resolves the bridge.
    if _dsh_blocking_profiles(diagnosis["bridge"]) or not diagnosis["bridge"]:
        _dsh_repair_bridge()
        repaired = True
    if not diagnosis["mounts"]:
        print(f"  {'repair wiring':<21} ->  writing the project scope (.dsh/)")
        _dsh_repair_wiring(project_dir, project=True)
        repaired = True
    elif len(diagnosis["mounts"]) == 1 and diagnosis["incomplete"]:
        scope = diagnosis["mounts"][0]
        print(f"  {'repair wiring':<21} ->  rewriting the {scope} scope")
        _dsh_repair_wiring(project_dir, project=scope == "project")
        repaired = True

    if repaired:
        print()
        print("  re-checking after repair ...")
        diagnosis = _dsh_diagnose(project_dir)
        for label, value in diagnosis["rows"]:
            print(f"  {label:<21} ->  {value}")
    _print_dsh_verdict(diagnosis, project_dir)
    return 0 if not diagnosis["problems"] else 1


def _dsh_other_scope_mount(project: bool, project_dir: Path) -> Path | None:
    """The other scope's overlay, when it already mounts the same bridge row.

    dsh applies the home patch layer to every profile, and a ``--patch`` overlay
    composes on top of it - so installing both scopes mounts TWO bridge instances
    with the same row id (``--dump-config`` lists both, which is also what a
    duplicate id looks like). The guard then runs twice per tool call and the
    orienting line is injected twice. The scopes are alternatives, not layers, so
    a second one is worth naming.
    """
    if project:
        home_patch = _dsh_home() / "cordis.patch.yml"
        text = _read_dsh_patch(home_patch) if home_patch.exists() else None
        if text is not None and _DSH_FENCE_START in text:
            return home_patch
        return None
    overlay = (project_dir or Path(".")) / ".dsh" / _DSH_OVERLAY_NAME
    return overlay if overlay.exists() else None


def _dsh_require_active(active: bool) -> None:
    """Fail the install when the wiring cannot be mounted.

    dsh reads no hook file on its own, so a successful exit here would hide an
    inert guard from scripts and users alike. ``active`` is false both when no
    profile resolves a usable bridge and when this scope's overlay was not
    written (an incomplete fence or an unreadable home patch).
    """
    if active:
        return
    print("dsh install is NOT active yet: resolve the problem above (or run "
          "`graphify dsh doctor --fix`), then relaunch dsh", file=sys.stderr)
    sys.exit(2)


def _write_dsh_wiring(
    project_dir: Path, *, project: bool = False, strict: bool = False
) -> bool:
    """Write dsh's hook config and composition overlay; the skill is copied separately.

    ``strict`` is passed through verbatim: unset means the advisory install, and a
    strict dsh install is the same one-shot deny a strict Claude Code install gets.
    Returns whether the wiring is active: a dsh profile resolves a mountable
    bridge AND this scope's overlay carries graphify's mount row. A bridge alone
    is not enough - when the home patch is left untouched (an incomplete fence or
    an unreadable file), graphify cannot vouch that dsh mounts the row, so the
    caller must fail the install instead of reporting success over an inert guard.
    """
    hooks_path = _dsh_hooks_path(project=project, project_dir=project_dir)
    _install_dsh_hooks(hooks_path, strict=strict, project=project)
    overlay, overlay_present = _install_dsh_overlay(
        project_dir, project=project, hooks_path=hooks_path
    )
    active = _report_dsh_bridge(
        project=project, overlay=overlay, overlay_present=overlay_present
    )
    other = _dsh_other_scope_mount(project, project_dir)
    if other:
        print(
            f"  note: {other} already mounts {_DSH_OVERLAY_ID} for the other scope, and "
            "dsh composes a --patch overlay on top of the home layer: the guard would "
            "run twice per tool call. Keep one scope - remove that mount, or uninstall "
            "the other.",
            file=sys.stderr,
        )
    return active and overlay_present


def _dsh_install(
    project_dir: Path | None = None, *, project: bool = False, strict: bool = False
) -> None:
    """`graphify dsh install`: skill, hook config and overlay in one run.

    Exits 2 when the wiring cannot be mounted: no profile resolves the bridge,
    or the home patch's fence was left untouched (incomplete or unreadable), in
    which case the files are written but the guard is inert, and a success
    status would hide that from scripts and users. `graphify dsh doctor --fix`
    is the command that repairs it.
    """
    project_dir = project_dir or Path(".")
    _copy_skill_file("dsh", project=project, project_dir=project_dir)
    active = _write_dsh_wiring(project_dir, project=project, strict=strict)
    print()
    _dsh_require_active(active)
    if strict:
        print("dsh will redirect the first raw source read or grep per session to the knowledge graph.")
    else:
        print("dsh will point the agent at the knowledge graph before source reads (advisory).")


def _dsh_uninstall(
    project_dir: Path | None = None, *, project: bool = False, report_missing: bool = True
) -> None:
    """Remove the skill, graphify's hook entries and the overlay for this scope.

    `report_missing=False` (``graphify uninstall``) stays silent on a machine that
    never installed dsh, so the all-platforms sweep does not nag about it.
    """
    project_dir = project_dir or Path(".")
    removed = _remove_skill_file("dsh", project=project, project_dir=project_dir)
    removed = _uninstall_dsh_hooks(_dsh_hooks_path(project=project, project_dir=project_dir)) or removed
    if project:
        overlay = project_dir / ".dsh" / _DSH_OVERLAY_NAME
        if overlay.exists():
            overlay.unlink()
            print(f"  overlay          ->  {overlay} removed")
            removed = True
    else:
        removed = _remove_dsh_fence(_dsh_home() / "cordis.patch.yml") or removed
    if not removed and report_missing:
        print("nothing to remove")


def _agents_install(project_dir: Path, platform: str, project: bool = False) -> None:
    """Write the graphify section to the local AGENTS.md for always-on platforms."""
    target = (project_dir or Path(".")) / "AGENTS.md"

    if target.exists():
        content, newline = _read_keep_newline(target)
        new_content = _replace_or_append_section(
            content, _AGENTS_MD_MARKER, _always_on("agents-md")
        )
    else:
        content, newline = "", "\n"
        new_content = _always_on("agents-md")

    if target.exists() and new_content == content:
        print(f"graphify already configured in {target.resolve()} (no change)")
    else:
        _write_keep_newline(target, new_content, newline)
        print(f"graphify section written to {target.resolve()}")

    if platform == "codex":
        _install_codex_hook(project_dir or Path("."), project=project)
    elif platform == "opencode":
        _install_opencode_plugin(_opencode_dir(project=True, project_dir=project_dir))
    elif platform == "kilo":
        _install_kilo_plugin(project_dir or Path("."))

    print()
    print(
        f"{platform.capitalize()} will now check the knowledge graph before answering"
    )
    print("codebase questions and rebuild it after code changes.")
    if platform not in ("codex", "opencode", "kilo"):
        print()
        print("Note: unlike Claude Code, there is no PreToolUse hook equivalent for")
        print(
            f"{platform.capitalize()} — the AGENTS.md rules are the always-on mechanism."
        )
def _amp_legacy_cleanup() -> None:
    """Best-effort removal of the pre-fix ~/.amp/skills/graphify install dir.

    Older graphify versions wrote the Amp skill to ~/.amp/skills, which Amp does
    not search. Clean it up on install so a stale, never-loaded copy does not
    linger. Failures are ignored (the new path is what matters).
    """
    legacy = Path.home() / ".amp" / "skills" / "graphify"
    if legacy.exists():
        shutil.rmtree(legacy, ignore_errors=True)
        if not legacy.exists():
            print(f"  legacy removed   ->  {legacy}")
def _amp_install(project_dir: Path | None = None) -> None:
    """User-scope Amp install: skill into ~/.config/agents/skills + AGENTS.md."""
    _amp_legacy_cleanup()
    _copy_skill_file("amp")
    _agents_install(project_dir or Path("."), "amp")
def _amp_uninstall(project_dir: Path | None = None) -> None:
    """User-scope Amp uninstall: remove the skill and the AGENTS.md section."""
    removed = _remove_skill_file("amp")
    if removed:
        print("skill removed")
    _agents_uninstall(project_dir or Path("."), platform="amp")
def _agents_platform_install(project_dir: Path | None = None) -> None:
    """`graphify agents install`: skill into ~/.agents/skills + AGENTS.md.

    The amp-twin of the generic Agent-Skills target. Mirrors _amp_install but
    lands the skill at the spec's user-global ~/.agents/skills (set in
    _platform_skill_destination). Wiring AGENTS.md keeps it honest with the
    rendered hooks reference, which points at `graphify agents install`. The bare
    `graphify install --platform agents` path stays skill-only (via install()),
    exactly as amp's `--platform amp` does.
    """
    _copy_skill_file("agents")
    _agents_install(project_dir or Path("."), "agents")
def _agents_platform_uninstall(project_dir: Path | None = None) -> None:
    """`graphify agents uninstall`: remove the skill and the AGENTS.md section."""
    removed = _remove_skill_file("agents")
    if removed:
        print("skill removed")
    _agents_uninstall(project_dir or Path("."), platform="agents")
def _project_install(
    platform_name: str, project_dir: Path | None = None, strict: bool = False
) -> None:
    """Install platform skill/config files in the current project."""
    project_dir = project_dir or Path(".")
    platform_name = _canonical_platform(platform_name)
    if platform_name in ("claude", "windows"):
        # Section first: the registration install() writes would otherwise be an
        # existing .claude/CLAUDE.md that claude_install then picks over CLAUDE.md.
        target = claude_install(project_dir, strict=strict, project=True)
        install(platform=platform_name, project=True, project_dir=project_dir)
        _print_project_git_add_hint([project_dir / ".claude", target])
    elif platform_name == "gemini":
        gemini_install(project_dir, project=True)
    elif platform_name == "dsh":
        # Blocking is opt-in here exactly as it is for Claude Code: `--strict`
        # turns on the one-shot deny, and without it the guard only advises. The
        # install itself still wires skill + hooks + overlay, so an advisory
        # install is oriented by the SessionStart line rather than silent.
        _dsh_install(project_dir, project=True, strict=strict)
        _print_project_git_add_hint([project_dir / ".dsh"])
    elif platform_name == "cursor":
        _cursor_install(project_dir)
        _print_project_git_add_hint([project_dir / ".cursor"])
    elif platform_name == "kiro":
        _kiro_install(project_dir)
        _print_project_git_add_hint([project_dir / ".kiro"])
    elif platform_name in ("aider", "amp", "codex", "opencode", "claw", "droid", "trae", "trae-cn", "hermes"):
        skill_dst = _copy_skill_file(platform_name, project=True, project_dir=project_dir)
        _agents_install(project_dir, platform_name, project=True)
        hint_paths = [_project_scope_root(skill_dst, project_dir), project_dir / "AGENTS.md"]
        if platform_name == "opencode":
            hint_paths.append(project_dir / ".opencode")
        elif platform_name == "codex":
            hint_paths.append(project_dir / ".codex")
        _print_project_git_add_hint(hint_paths)
    elif platform_name == "devin":
        skill_dst = _copy_skill_file("devin", project=True, project_dir=project_dir)
        _devin_rules_install(project_dir)
        _print_project_git_add_hint([_project_scope_root(skill_dst, project_dir), project_dir / ".windsurf"])
    elif platform_name == "antigravity":
        # Project-scoped: skill in .agents/skills/ PLUS the .agents/rules +
        # .agents/workflows always-on layer (previously this path wrote only the
        # skill, leaving the rules/workflows the uninstall path removes unset).
        skill_dst = _copy_skill_file("antigravity", project=True, project_dir=project_dir)
        _antigravity_finalize(skill_dst, project_dir)
        _print_project_git_add_hint([_project_scope_root(skill_dst, project_dir), project_dir / ".agents"])
    elif platform_name in ("copilot", "pi", "kimi", "minimax", "agents"):
        # Skill-only project install: drop SKILL.md (+ references) at the scope
        # root. `agents` -> ./.agents/skills/graphify/SKILL.md.
        skill_dst = _copy_skill_file(platform_name, project=True, project_dir=project_dir)
        _print_project_git_add_hint([_project_scope_root(skill_dst, project_dir)])
    else:
        install(platform=platform_name, project=True, project_dir=project_dir)
def _project_uninstall(platform_name: str, project_dir: Path | None = None) -> None:
    """Remove project-scoped platform skill/config files only."""
    project_dir = project_dir or Path(".")
    platform_name = _canonical_platform(platform_name)
    if platform_name in ("claude", "windows"):
        _remove_skill_file(platform_name, project=True, project_dir=project_dir)
        claude_uninstall(project_dir, project=True)
    elif platform_name == "gemini":
        gemini_uninstall(project_dir, project=True)
    elif platform_name == "dsh":
        _dsh_uninstall(project_dir, project=True)
    elif platform_name == "cursor":
        _cursor_uninstall(project_dir)
    elif platform_name == "kiro":
        _kiro_uninstall(project_dir)
    elif platform_name in ("aider", "amp", "codex", "opencode", "claw", "droid", "trae", "trae-cn", "hermes"):
        _remove_skill_file(platform_name, project=True, project_dir=project_dir)
        _agents_uninstall(project_dir, platform=platform_name)
        if platform_name == "codex":
            _uninstall_codex_hook(project_dir)
    elif platform_name == "antigravity":
        _antigravity_uninstall(project_dir, project=True)
    elif platform_name == "devin":
        removed = _remove_skill_file("devin", project=True, project_dir=project_dir)
        _devin_rules_uninstall(project_dir)
        if not removed:
            print("nothing to remove")
    elif platform_name in ("copilot", "pi", "kimi", "minimax", "agents"):
        removed = _remove_skill_file(platform_name, project=True, project_dir=project_dir)
        if not removed:
            print("nothing to remove")
    elif platform_name == "codebuddy":
        # project=True keeps `uninstall --project` project-scoped; previously
        # this deleted the user-global codebuddy skill (#2215).
        codebuddy_uninstall(project_dir, project=True)
    else:
        _remove_skill_file(platform_name, project=True, project_dir=project_dir)
def _project_uninstall_all(project_dir: Path | None = None) -> None:
    """Remove project-scoped install files without touching user-scope installs."""
    project_dir = project_dir or Path(".")
    print("Uninstalling project-scoped graphify files...\n")
    for platform_name in _PLATFORM_CONFIG:
        _project_uninstall(platform_name, project_dir)
    for platform_name in ("gemini", "cursor"):
        _project_uninstall(platform_name, project_dir)
    print("\nDone.")
def _agents_uninstall(project_dir: Path, platform: str = "") -> None:
    """Remove the graphify section from the local AGENTS.md."""
    target = (project_dir or Path(".")) / "AGENTS.md"

    if not target.exists():
        print("No AGENTS.md found in current directory - nothing to do")
        if platform == "opencode":
            _uninstall_opencode_plugin(_opencode_dir(project=True, project_dir=project_dir))
        elif platform == "kilo":
            _uninstall_kilo_plugin(project_dir or Path("."))
        return

    content, newline = _read_keep_newline(target)
    cleaned = _remove_marker_section(content, _AGENTS_MD_MARKER)
    if cleaned is None:
        print("graphify section not found in AGENTS.md - nothing to do")
        if platform == "opencode":
            _uninstall_opencode_plugin(_opencode_dir(project=True, project_dir=project_dir))
        elif platform == "kilo":
            _uninstall_kilo_plugin(project_dir or Path("."))
        return

    # A symlink stays: writing through it cleans the file it points to.
    if cleaned or target.is_symlink():
        _write_keep_newline(target, cleaned + "\n", newline)
        print(f"graphify section removed from {target.resolve()}")
    else:
        target.unlink()
        print(f"AGENTS.md was empty after removal - deleted {target.resolve()}")

    if platform == "opencode":
        _uninstall_opencode_plugin(_opencode_dir(project=True, project_dir=project_dir))
    elif platform == "kilo":
        _uninstall_kilo_plugin(project_dir or Path("."))
def _kilo_uninstall_global() -> list[str]:
    removed = []
    command_dst = Path.home() / ".config" / "kilo" / "command" / "graphify.md"
    if command_dst.exists():
        command_dst.unlink()
        removed.append(f"command removed: {command_dst}")
    try:
        command_dst.parent.rmdir()
    except OSError:
        pass

    skill_dst = Path.home() / _PLATFORM_CONFIG["kilo"]["skill_dst"]
    with _skill_lock(skill_dst.parent):
        if skill_dst.exists():
            skill_dst.unlink()
            removed.append(f"skill removed: {skill_dst}")
        version_file = skill_dst.parent / ".graphify_version"
        if version_file.exists():
            version_file.unlink()
        refs_dir = skill_dst.parent / "references"
        if refs_dir.exists():
            shutil.rmtree(refs_dir)
        for d in (
            skill_dst.parent,
            skill_dst.parent.parent,
            skill_dst.parent.parent.parent,
        ):
            try:
                d.rmdir()
            except OSError:
                break

    return removed
def _kilo_install(project_dir: Path) -> None:
    """Install native Kilo skill + command globally and always-on project wiring locally."""
    install(platform="kilo")
    _agents_install(project_dir or Path("."), "kilo")
def _kilo_uninstall(project_dir: Path) -> None:
    """Remove Kilo always-on project wiring and global skill/command files."""
    _agents_uninstall(project_dir or Path("."), platform="kilo")
    removed = _kilo_uninstall_global()
    print("; ".join(removed) if removed else "nothing to remove")
# Claude Code's project instruction files, in the order it prefers them. Its
# default instructionFiles mode ("claude-md-or-agents-md") reads AGENTS.md only
# when no CLAUDE.md-style file exists in the project or any directory above it.
_CLAUDE_MD_FILES = ("CLAUDE.md", ".claude/CLAUDE.md")
_CLAUDE_MD_BLOCKERS = (*_CLAUDE_MD_FILES, "CLAUDE.local.md")
_CLAUDE_AGENTS_MD_FILES = ("AGENTS.md", ".claude/AGENTS.md")


def _claude_instructions_file(project_dir: Path) -> Path:
    """The file Claude Code reads project instructions from, for `claude install`.

    An existing CLAUDE.md (or .claude/CLAUDE.md) wins. With no CLAUDE.md-style
    file in the project or any directory above it, Claude Code reads the
    project's AGENTS.md instead, so that file is returned: creating a CLAUDE.md
    beside it would hide it, and every AGENTS.md above it, from Claude Code.
    Otherwise a new CLAUDE.md, as before. Claude Code's user-level CLAUDE.md
    ($CLAUDE_CONFIG_DIR/CLAUDE.md, default ~/.claude/CLAUDE.md) is user memory
    and blocks nothing, even when it sits in an ancestor. Claude Code's
    non-default modes (settings `instructionFiles`) are not read: the default decides.
    """
    for name in _CLAUDE_MD_FILES:
        if (project_dir / name).is_file():
            return project_dir / name
    user_md = (Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "CLAUDE.md").resolve()
    resolved = project_dir.resolve()
    blockers = (d / name for d in (resolved, *resolved.parents) for name in _CLAUDE_MD_BLOCKERS)
    if not any(b.is_file() and b.resolve() != user_md for b in blockers):
        for name in _CLAUDE_AGENTS_MD_FILES:
            if (project_dir / name).is_file():
                return project_dir / name
    return project_dir / "CLAUDE.md"


def claude_install(project_dir: Path | None = None, strict: bool = False, project: bool = False) -> Path:
    """Write the graphify section to the file Claude Code reads: CLAUDE.md, or
    the project's AGENTS.md when Claude Code reads that instead. Returns that file."""
    target = _claude_instructions_file(project_dir or Path("."))
    # AGENTS.md takes the AGENTS.md block, a superset of the CLAUDE.md one, so a
    # Claude install never strips lines other AGENTS.md readers rely on.
    block = _always_on("agents-md" if target.name == "AGENTS.md" else "claude-md")

    if target.exists():
        content, newline = _read_keep_newline(target)
        new_content = _replace_or_append_section(content, _CLAUDE_MD_MARKER, block)
    else:
        content, newline = "", "\n"
        new_content = block

    if target.exists() and new_content == content:
        print(f"graphify already configured in {target.resolve()} (no change)")
    else:
        _write_keep_newline(target, new_content, newline)
        print(f"graphify section written to {target.resolve()}")

    # Always re-install the Claude Code PreToolUse hook so an old hook
    # payload (e.g. pre-issue-#580 wording) is replaced on upgrade.
    _install_claude_hook(project_dir or Path("."), strict=strict, project=project)

    print()
    print("Claude Code will now check the knowledge graph before answering")
    print("codebase questions and rebuild it after code changes.")
    if strict:
        print("Strict mode: Read and dedicated Grep share one block per session")
        print("unless recently oriented with `graphify query`; Bash/Glob stay advisory.")
        print("Toggle with GRAPHIFY_HOOK_STRICT=0.")
    return target
def _install_claude_hook(project_dir: Path, strict: bool = False, project: bool = False) -> None:
    """Add graphify PreToolUse hook to .claude/settings.json.

    A project-scoped install emits the bare command, since .claude/settings.json
    is then committed and an installing machine's path is wrong there (#3129).
    """
    settings_path = project_dir / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)

    settings = _read_settings_for_merge(settings_path)

    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        _refuse_to_modify(settings_path)
    pre_tool = hooks.setdefault("PreToolUse", [])
    if not isinstance(pre_tool, list):
        _refuse_to_modify(settings_path)

    session_start = hooks.setdefault("SessionStart", [])
    if not isinstance(session_start, list):
        _refuse_to_modify(settings_path)

    hooks["PreToolUse"] = _strip_graphify_hooks(pre_tool)
    hooks["PreToolUse"].extend(_claude_pretooluse_hooks(strict=strict, project=project))
    hooks["SessionStart"] = _strip_graphify_hooks(session_start)
    hooks["SessionStart"].extend(_claude_sessionstart_hooks(project=project))
    _write_settings_with_backup(settings_path, settings)
    _mode = " (strict)" if strict else ""
    print(f"  .claude/settings.json  ->  PreToolUse hooks registered (Bash|Grep search + Read/Glob){_mode}")
    print("  .claude/settings.json  ->  SessionStart hook registered (compact: resets the nudge budget)")
def _uninstall_claude_hook(project_dir: Path) -> None:
    """Remove the graphify PreToolUse hook from .claude/settings.json and its
    local-only sibling .claude/settings.local.json.

    A user may relocate the hook into settings.local.json so it is not committed
    to a shared repo, so uninstall has to clean whichever file holds it (#1731).
    """
    claude_dir = project_dir / ".claude"
    for name in ("settings.json", "settings.local.json"):
        _strip_graphify_hook(claude_dir / name)
def _strip_graphify_hook(settings_path: Path) -> None:
    """Drop graphify PreToolUse and SessionStart hooks from a single Claude
    settings file, if present."""
    if not settings_path.exists():
        return
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return
    hooks = settings.get("hooks", {})
    if not isinstance(hooks, dict):
        return
    removed = []
    for event in ("PreToolUse", "SessionStart"):
        groups = hooks.get(event, [])
        if not isinstance(groups, list):
            continue
        filtered = _strip_graphify_hooks(groups)
        if filtered != groups:
            hooks[event] = filtered
            removed.append(event)
    if not removed:
        return
    _write_settings_with_backup(settings_path, settings)
    for event in removed:
        print(f"  .claude/{settings_path.name}  ->  {event} hook removed")


def _unsafe_purge_reason(out: Path, project_dir: Path) -> str | None:
    """Why ``rmtree(out)`` must not run for ``--purge``, or None when it is safe.

    The output dir may legitimately live outside the project (an absolute
    ``GRAPHIFY_OUT``), so this only rejects targets whose deletion would take
    the project, the home directory, or a filesystem root with it.
    """
    target = out.resolve()
    project = project_dir.resolve()
    home = Path.home().resolve()
    if target == project or target in project.parents:
        return "the project folder or one of its parents"
    if target == home or target in home.parents:
        return "your home folder or one of its parents"
    if target == Path(target.anchor):
        return "a filesystem root"
    return None


def uninstall_all(project_dir: Path | None = None, purge: bool = False) -> None:
    """Remove graphify from every platform detected in the current project."""
    pd = project_dir or Path(".")
    out = pd / _GRAPHIFY_OUT
    if purge:
        # Checked before any uninstaller runs, so a refused purge changes nothing.
        reason = _unsafe_purge_reason(out, pd)
        if reason:
            print(
                f"error: refusing --purge: {out.resolve()} is {reason}. "
                "Nothing was changed. Check the GRAPHIFY_OUT environment variable.",
                file=sys.stderr,
            )
            sys.exit(1)
    print("Uninstalling graphify from all detected platforms...\n")

    # Skill-file / config-section uninstallers. remove_user_skill=True keeps the
    # historical `graphify uninstall` behavior: global skill delete plus md/hook
    # cleanup at the project dir (#2215).
    claude_uninstall(pd, remove_user_skill=True)
    codebuddy_uninstall(pd, remove_user_skill=True)
    gemini_uninstall(pd, remove_user_skill=True)
    vscode_uninstall(pd)
    _cursor_uninstall(pd)
    _kiro_uninstall(pd)
    _antigravity_uninstall(pd)
    # AGENTS.md covers: codex, aider, opencode, claw, droid, trae, trae-cn, hermes, copilot
    _agents_uninstall(pd)
    # `install --platform X` drops a user-scope skill (~/.codex/skills,
    # ~/.config/agents/skills for amp, ~/.agents/skills, ...) that the AGENTS.md
    # cleanup above does not touch, so remove every platform's.
    for platform_name in _PLATFORM_CONFIG:
        _remove_skill_file(platform_name)
    # Kilo's global command sits outside its skill dir.
    for line in _kilo_uninstall_global():
        print(f"  {line}")
    _uninstall_opencode_plugin(_opencode_dir(project=True, project_dir=pd))
    # `graphify install --platform opencode` writes the plugin here (#3398).
    _uninstall_opencode_plugin(_opencode_dir(project=False))
    _uninstall_codex_hook(pd)
    # dsh's hook config and patch-layer fence sit outside the skill dir, so the
    # skill loop above does not reach them.
    _dsh_uninstall(report_missing=False)

    # Git hook
    try:
        from graphify.hooks import uninstall as hook_uninstall
        result = hook_uninstall(pd)
        if result:
            print(result)
    except Exception:
        pass

    if purge:
        import shutil as _shutil
        if out.exists():
            _shutil.rmtree(out)
            print(f"\n  {_GRAPHIFY_OUT}/  ->  deleted (--purge)")
        else:
            print(f"\n  {_GRAPHIFY_OUT}/  ->  not found (nothing to purge)")

    print("\nDone. Run 'pip uninstall graphifyy' to remove the package itself.")
def claude_uninstall(project_dir: Path | None = None, *, project: bool = False, remove_user_skill: bool | None = None) -> None:
    """Remove the graphify skill tree (SKILL.md + references/) and the graphify
    section from CLAUDE.md and its local-only variants, plus the PreToolUse hook.

    Mirrors gemini_uninstall: the bare `graphify uninstall` and `graphify claude
    uninstall` must remove the installed skill, not just strip CLAUDE.md, or the
    progressive-disclosure tree (SKILL.md + references/) is orphaned (#1121).

    A user may relocate the section/hook into the local-only files Claude Code
    supports so they are not committed to a shared repo, so uninstall also cleans
    CLAUDE.local.md, .claude/CLAUDE.local.md and .claude/settings.local.json (#1731).

    Scope rules (#2215): a bare call removes the user-global skill; passing
    ``project_dir`` (or ``project=True``) scopes skill removal to that project
    and leaves the global tree untouched, unless ``remove_user_skill=True``
    explicitly opts back into the global delete (as ``uninstall_all`` does).
    """
    explicit_dir = project_dir is not None
    project_dir = project_dir or Path(".")
    if remove_user_skill is None:
        remove_user_skill = not project and not explicit_dir
    if project or (explicit_dir and not remove_user_skill):
        _remove_skill_file("claude", project=True, project_dir=project_dir)
        # The registration names the project skill just removed.
        _remove_claude_skill_registration(project_dir)
    if remove_user_skill:
        _remove_skill_file("claude", project=False)
        # Without the skill, the global registration names a file that no longer
        # exists, and Claude Code reads it in every session.
        _remove_skill_registration(
            _claude_global_registration()[0], "  CLAUDE.md        ->  ", only_graphify_written=True
        )

    md_targets = [
        project_dir / "CLAUDE.md",
        project_dir / ".claude" / "CLAUDE.md",
        project_dir / "CLAUDE.local.md",
        project_dir / ".claude" / "CLAUDE.local.md",
    ]
    existing = [t for t in md_targets if t.exists()]
    removed_any = False
    for target in existing:
        # Not short-circuited: every present file must be cleaned, not just the first.
        if _strip_graphify_md_section(target):
            removed_any = True

    # `claude install` writes AGENTS.md when Claude Code reads it, but Codex and
    # other agents read the same section there: leave it, and say how to remove it.
    kept = []
    for name in _CLAUDE_AGENTS_MD_FILES:
        try:
            if _CLAUDE_MD_MARKER in (project_dir / name).read_text(encoding="utf-8", errors="replace"):
                kept.append(project_dir / name)
        except OSError:
            continue

    if kept:
        for agents_md in kept:
            print(f"graphify section in {agents_md} left in place: other agents read it too "
                  f"(`graphify codex uninstall` removes it)")
    elif not existing:
        print("No CLAUDE.md found in current directory - nothing to do")
    elif not removed_any:
        print("graphify section not found in CLAUDE.md - nothing to do")

    _uninstall_claude_hook(project_dir)
def _strip_graphify_md_section(target: Path) -> bool:
    """Strip the ## graphify section from one CLAUDE.md-style file.

    Returns True if a section was removed. Deletes the file if nothing else
    remains after removal.
    """
    try:
        content, newline = _read_keep_newline(target)
    except (OSError, UnicodeDecodeError):
        # An unreadable/undecodable CLAUDE.md-style file (e.g. non-UTF-8, or a
        # directory of that name) must not abort uninstall - nothing to strip.
        return False
    # Remove graphify's ## graphify section (heading matched exactly, never as a
    # substring of a user's ### graphify) from the marker to the next H2 or EOF.
    cleaned = _remove_marker_section(content, _CLAUDE_MD_MARKER)
    if cleaned is None:
        return False
    # A symlink stays: writing through it cleans the file it points to.
    if cleaned or target.is_symlink():
        _write_keep_newline(target, cleaned + "\n", newline)
        print(f"graphify section removed from {target.resolve()}")
    else:
        target.unlink()
        print(f"{target.name} was empty after removal - deleted {target.resolve()}")
    return True
def codebuddy_install(project_dir: Path | None = None) -> None:
    """Install the graphify skill and CODEBUDDY.md section for CodeBuddy."""
    _copy_skill_file("codebuddy", project=bool(project_dir), project_dir=project_dir)
    target = (project_dir or Path(".")) / "CODEBUDDY.md"

    if target.exists():
        content, newline = _read_keep_newline(target)
        new_content = _replace_or_append_section(
            content, _CODEBUDDY_MD_MARKER, _always_on("claude-md")
        )
    else:
        content, newline = "", "\n"
        new_content = _always_on("claude-md")

    if target.exists() and new_content == content:
        print(f"graphify already configured in {target.resolve()} (no change)")
    else:
        _write_keep_newline(target, new_content, newline)
        print(f"graphify section written to {target.resolve()}")

    # Also write CodeBuddy PreToolUse hook to .codebuddy/settings.json
    _install_codebuddy_hook(project_dir or Path("."))

    print()
    print("CodeBuddy will now check the knowledge graph before answering")
    print("codebase questions and rebuild it after code changes.")
def _install_codebuddy_hook(project_dir: Path) -> None:
    """Add graphify PreToolUse hook to .codebuddy/settings.json."""
    settings_path = project_dir / ".codebuddy" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)

    settings = _read_settings_for_merge(settings_path)

    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        _refuse_to_modify(settings_path)
    pre_tool = hooks.setdefault("PreToolUse", [])
    if not isinstance(pre_tool, list):
        _refuse_to_modify(settings_path)

    hooks["PreToolUse"] = _strip_graphify_hooks(pre_tool)
    hooks["PreToolUse"].extend(_claude_pretooluse_hooks())
    _write_settings_with_backup(settings_path, settings)
    print(f"  .codebuddy/settings.json  ->  PreToolUse hooks registered")
def _uninstall_codebuddy_hook(project_dir: Path) -> None:
    """Remove graphify PreToolUse hook from .codebuddy/settings.json."""
    settings_path = project_dir / ".codebuddy" / "settings.json"
    if not settings_path.exists():
        return
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return
    pre_tool = settings.get("hooks", {}).get("PreToolUse", [])
    if not isinstance(pre_tool, list):
        return
    filtered = _strip_graphify_hooks(pre_tool)
    if filtered == pre_tool:
        return
    settings["hooks"]["PreToolUse"] = filtered
    _write_settings_with_backup(settings_path, settings)
    print(f"  .codebuddy/settings.json  ->  PreToolUse hook removed")
def codebuddy_uninstall(project_dir: Path | None = None, *, project: bool = False, remove_user_skill: bool | None = None) -> None:
    """Remove the graphify skill tree (SKILL.md + references/) and the CODEBUDDY.md section.

    Scope rules (#2215): a bare call removes the user-global skill; passing
    ``project_dir`` (or ``project=True``) scopes skill removal to that project
    and leaves the global tree untouched, unless ``remove_user_skill=True``
    explicitly opts back into the global delete (as ``uninstall_all`` does).
    """
    explicit_dir = project_dir is not None
    project_dir = project_dir or Path(".")
    if remove_user_skill is None:
        remove_user_skill = not project and not explicit_dir
    if project or (explicit_dir and not remove_user_skill):
        _remove_skill_file("codebuddy", project=True, project_dir=project_dir)
    if remove_user_skill:
        _remove_skill_file("codebuddy", project=False)
        # Before the project-file checks below, which return early.
        _remove_skill_registration(
            _codebuddy_global_registration(), "  CODEBUDDY.md     ->  ", only_graphify_written=True
        )
    target = project_dir / "CODEBUDDY.md"

    if not target.exists():
        print("No CODEBUDDY.md found in current directory - nothing to do")
        return

    content, newline = _read_keep_newline(target)
    cleaned = _remove_marker_section(content, _CODEBUDDY_MD_MARKER)
    if cleaned is None:
        print("graphify section not found in CODEBUDDY.md - nothing to do")
        return

    # A symlink stays: writing through it cleans the file it points to.
    if cleaned or target.is_symlink():
        _write_keep_newline(target, cleaned + "\n", newline)
        print(f"graphify section removed from {target.resolve()}")
    else:
        target.unlink()
        print(f"CODEBUDDY.md was empty after removal - deleted {target.resolve()}")

    _uninstall_codebuddy_hook(project_dir or Path("."))


_CLI_INSTALL_COMMANDS = frozenset({
    "agents",
    "aider",
    "amp",
    "antigravity",
    "claude",
    "claw",
    "codebuddy",
    "codex",
    "copilot",
    "cursor",
    "devin",
    "droid",
    "dsh",
    "gemini",
    "hermes",
    "install",
    "kilo",
    "kiro",
    "opencode",
    "pi",
    "skills",
    "trae",
    "trae-cn",
    "uninstall",
    "vscode",
})


def dispatch_install_cli(cmd: str) -> bool:
    """Handle `graphify <install-command>` dispatch (install/uninstall + every
    per-platform install target). Returns True if cmd was an install command and
    was handled, False otherwise so the caller can continue its own dispatch.
    Moved verbatim from __main__.main().
    """
    if cmd not in _CLI_INSTALL_COMMANDS:
        return False
    if cmd == "install":
        # Default to windows platform on Windows, claude elsewhere
        default_platform = "windows" if platform.system() == "Windows" else "claude"
        selected_platform: str | None = None
        project_scope = False
        strict = False
        args = sys.argv[2:]
        i = 0
        while i < len(args):
            arg = args[i]
            if arg in ("-h", "--help"):
                _print_install_usage()
                return True
            if arg == "--project":
                project_scope = True
                i += 1
            elif arg == "--strict":
                strict = True
                i += 1
            elif arg.startswith("--platform="):
                candidate = arg.split("=", 1)[1]
                if selected_platform and selected_platform != candidate:
                    print("error: specify install platform only once", file=sys.stderr)
                    sys.exit(1)
                selected_platform = candidate
                i += 1
            elif arg == "--platform":
                if i + 1 >= len(args):
                    print("error: --platform requires a value", file=sys.stderr)
                    sys.exit(1)
                candidate = args[i + 1]
                if selected_platform and selected_platform != candidate:
                    print("error: specify install platform only once", file=sys.stderr)
                    sys.exit(1)
                selected_platform = candidate
                i += 2
            elif arg.startswith("-"):
                print(f"error: unknown install option '{arg}'", file=sys.stderr)
                sys.exit(1)
            else:
                if selected_platform and selected_platform != arg:
                    print("error: specify install platform only once", file=sys.stderr)
                    sys.exit(1)
                selected_platform = arg
                i += 1
        chosen_platform = selected_platform or default_platform
        if project_scope:
            _project_install(chosen_platform, Path("."), strict=strict)
        else:
            if strict and chosen_platform != "dsh":
                # dsh's hooks honour --strict at either scope (its install has no
                # project-only restriction), so the Claude-only advice does not
                # apply to it; every other platform needs --project for blocking.
                print(
                    "note: --strict applies to the project PreToolUse hook; run "
                    "`graphify install --project --strict` or `graphify claude install --strict`.",
                    file=sys.stderr,
                )
            install(platform=chosen_platform, strict=strict)
    elif cmd == "uninstall":
        args = sys.argv[2:]
        purge = "--purge" in args
        project_scope = "--project" in args
        selected_platform = None
        i = 0
        while i < len(args):
            arg = args[i]
            if arg in ("--purge", "--project"):
                i += 1
            elif arg.startswith("--platform="):
                selected_platform = arg.split("=", 1)[1]
                i += 1
            elif arg == "--platform":
                if i + 1 >= len(args):
                    print("error: --platform requires a value", file=sys.stderr)
                    sys.exit(1)
                selected_platform = args[i + 1]
                i += 2
            elif arg.startswith("-"):
                print(f"error: unknown uninstall option '{arg}'", file=sys.stderr)
                sys.exit(1)
            else:
                selected_platform = arg
                i += 1
        if project_scope:
            if selected_platform:
                _project_uninstall(selected_platform, Path("."))
            else:
                _project_uninstall_all(Path("."))
        else:
            uninstall_all(purge=purge)
    elif cmd == "claude":
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd == "install":
            _strict = "--strict" in sys.argv[3:]
            if "--project" in sys.argv[3:]:
                _project_install("claude", Path("."), strict=_strict)
            else:
                claude_install(strict=_strict)
        elif subcmd == "uninstall":
            if "--project" in sys.argv[3:]:
                _project_uninstall("claude", Path("."))
            else:
                claude_uninstall()
        else:
            print("Usage: graphify claude [install|uninstall]", file=sys.stderr)
            sys.exit(1)
    elif cmd == "codebuddy":
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd == "install":
            codebuddy_install()
        elif subcmd == "uninstall":
            codebuddy_uninstall()
        else:
            print("Usage: graphify codebuddy [install|uninstall]", file=sys.stderr)
            sys.exit(1)
    elif cmd == "gemini":
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd == "install":
            gemini_install(project=("--project" in sys.argv[3:]))
        elif subcmd == "uninstall":
            gemini_uninstall(project=("--project" in sys.argv[3:]))
        else:
            print("Usage: graphify gemini [install|uninstall]", file=sys.stderr)
            sys.exit(1)
    elif cmd == "dsh":
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        args = sys.argv[3:]
        project_scope = "--project" in args
        fix = "--fix" in args
        for arg in args:
            if arg in ("--project", "--strict", "--fix"):
                continue
            if arg.startswith("-"):
                print(f"error: unknown dsh option '{arg}'", file=sys.stderr)
                sys.exit(1)
            print(f"error: unexpected dsh argument '{arg}'", file=sys.stderr)
            sys.exit(1)
        if fix and subcmd != "doctor":
            print("error: --fix is only used by `graphify dsh doctor`", file=sys.stderr)
            sys.exit(1)
        if "--strict" in args and subcmd != "install":
            print("error: --strict is only used by `graphify dsh install`", file=sys.stderr)
            sys.exit(1)
        if subcmd == "install":
            # Blocking is opt-in, exactly as it is for Claude Code: without
            # `--strict` the guard only advises, and the install output names the
            # flag. Adding the bridge is doctor's job.
            _dsh_install(Path("."), project=project_scope, strict=("--strict" in args))
        elif subcmd == "uninstall":
            _dsh_uninstall(Path("."), project=project_scope)
        elif subcmd == "doctor":
            # Diagnose; --fix repairs.
            sys.exit(_dsh_doctor(Path("."), fix=fix))
        else:
            print(
                "Usage: graphify dsh [install|uninstall|doctor] [--project] "
                "[--strict] [--fix]",
                file=sys.stderr,
            )
            sys.exit(1)
    elif cmd == "cursor":
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd == "install":
            _cursor_install(Path("."))
        elif subcmd == "uninstall":
            _cursor_uninstall(Path("."))
        else:
            print("Usage: graphify cursor [install|uninstall]", file=sys.stderr)
            sys.exit(1)
    elif cmd == "vscode":
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd == "install":
            vscode_install()
        elif subcmd == "uninstall":
            vscode_uninstall()
        else:
            print("Usage: graphify vscode [install|uninstall]", file=sys.stderr)
            sys.exit(1)
    elif cmd == "copilot":
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd == "install":
            if "--project" in sys.argv[3:]:
                _project_install("copilot", Path("."))
            else:
                install(platform="copilot")
        elif subcmd == "uninstall":
            if "--project" in sys.argv[3:]:
                _project_uninstall("copilot", Path("."))
            else:
                removed = _remove_skill_file("copilot")
                print("skill removed" if removed else "nothing to remove")
        else:
            print("Usage: graphify copilot [install|uninstall]", file=sys.stderr)
            sys.exit(1)
    elif cmd == "kilo":
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd == "install":
            _kilo_install(Path("."))
        elif subcmd == "uninstall":
            _kilo_uninstall(Path("."))
        else:
            print("Usage: graphify kilo [install|uninstall]", file=sys.stderr)
            sys.exit(1)
    elif cmd == "kiro":
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd == "install":
            _kiro_install(Path("."))
        elif subcmd == "uninstall":
            _kiro_uninstall(Path("."))
        else:
            print("Usage: graphify kiro [install|uninstall]", file=sys.stderr)
            sys.exit(1)
    elif cmd == "devin":
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd == "install":
            if "--project" in sys.argv[3:]:
                _project_install("devin", Path("."))
            else:
                install(platform="devin")
        elif subcmd == "uninstall":
            if "--project" in sys.argv[3:]:
                _project_uninstall("devin", Path("."))
            else:
                removed = _remove_skill_file("devin")
                print("skill removed" if removed else "nothing to remove")
        else:
            print("Usage: graphify devin [install|uninstall]", file=sys.stderr)
            sys.exit(1)
    elif cmd == "pi":
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd == "install":
            if "--project" in sys.argv[3:]:
                _project_install("pi", Path("."))
            else:
                install("pi")
        elif subcmd == "uninstall":
            if "--project" in sys.argv[3:]:
                _project_uninstall("pi", Path("."))
            else:
                _remove_skill_file("pi")
        elif subcmd == "guard" and sys.argv[3:] in (["install"], ["uninstall"], ["path"]):
            # The native guard package ships inside the wheel; Pi owns its registration.
            package_path = Path(__file__).resolve().parent / "pi"
            if sys.argv[3] == "path":
                print(package_path)
                return True
            pi = shutil.which("pi")
            if not pi:
                print("error: install Pi (pi) and add it to PATH first", file=sys.stderr)
                sys.exit(1)
            import subprocess
            verb = "install" if sys.argv[3] == "install" else "remove"
            result = subprocess.run([pi, verb, str(package_path)], check=False)
            if result.returncode:
                sys.exit(result.returncode)
        else:
            print("Usage: graphify pi [install|uninstall] | graphify pi guard [install|uninstall|path]", file=sys.stderr)
            sys.exit(1)
    elif cmd == "amp":
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd == "install":
            if "--project" in sys.argv[3:]:
                _project_install("amp", Path("."))
            else:
                _amp_install(Path("."))
        elif subcmd == "uninstall":
            if "--project" in sys.argv[3:]:
                _project_uninstall("amp", Path("."))
            else:
                _amp_uninstall(Path("."))
        else:
            print("Usage: graphify amp [install|uninstall]", file=sys.stderr)
            sys.exit(1)
    elif cmd in ("agents", "skills"):
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd == "install":
            if "--project" in sys.argv[3:]:
                _project_install("agents", Path("."))
            else:
                _agents_platform_install(Path("."))
        elif subcmd == "uninstall":
            if "--project" in sys.argv[3:]:
                _project_uninstall("agents", Path("."))
            else:
                _agents_platform_uninstall(Path("."))
        else:
            print(f"Usage: graphify {cmd} [install|uninstall]", file=sys.stderr)
            sys.exit(1)
    elif cmd in ("aider", "codex", "opencode", "claw", "droid", "trae", "trae-cn", "hermes"):
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd == "install":
            if "--project" in sys.argv[3:]:
                _project_install(cmd, Path("."))
            else:
                _agents_install(Path("."), cmd)
        elif subcmd == "uninstall":
            if "--project" in sys.argv[3:]:
                _project_uninstall(cmd, Path("."))
            else:
                _agents_uninstall(Path("."), platform=cmd)
                if cmd == "codex":
                    _uninstall_codex_hook(Path("."))
        else:
            print(f"Usage: graphify {cmd} [install|uninstall]", file=sys.stderr)
            sys.exit(1)
    elif cmd == "antigravity":
        subcmd = sys.argv[2] if len(sys.argv) > 2 else ""
        if subcmd == "install":
            if "--project" in sys.argv[3:]:
                _project_install("antigravity", Path("."))
            else:
                _antigravity_install(Path("."))
        elif subcmd == "uninstall":
            if "--project" in sys.argv[3:]:
                _project_uninstall("antigravity", Path("."))
            else:
                _antigravity_uninstall(Path("."))
        else:
            print("Usage: graphify antigravity [install|uninstall]", file=sys.stderr)
            sys.exit(1)
    return True
