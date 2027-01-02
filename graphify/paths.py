"""Single source of truth for the graphify output-directory name.

The output directory is ``graphify-out`` by default and overridable with the
``GRAPHIFY_OUT`` env var (worktrees or shared-output setups, #686). It accepts a
relative name (``"graphify-out-feature"``) or an absolute path
(``"/shared/graphify-out"``).

This used to be duplicated as an identical ``_GRAPHIFY_OUT`` constant in
``__main__``, ``cache``, and ``watch``, while ``security`` and ``callflow_html``
hardcoded the literal ``"graphify-out"`` and silently ignored the override
(#1423). Centralising it here keeps the name in one place. The value is read
once at import time, matching the previous per-module constants — set
``GRAPHIFY_OUT`` before the process starts (the normal worktree/shared-output
flow) and every reader honours it.
"""

from __future__ import annotations

import errno
import functools
import json
import os
import re
import stat
import sys
import tempfile
import threading
from pathlib import Path, PurePosixPath, PureWindowsPath


def _out_from_env() -> str:
    """``GRAPHIFY_OUT``, or ``"graphify-out"`` when it is unset, empty, or names
    the project itself / a parent of it.

    ``os.environ.get(key, default)`` only applies the default when the variable
    is missing, so ``GRAPHIFY_OUT=`` (a blank ``.env`` entry) used to yield
    ``""``: output landed in the project root and ``uninstall --purge`` deleted
    the whole project. ``.`` and ``..`` are never a valid output dir either.
    """
    value = (os.environ.get("GRAPHIFY_OUT") or "").strip()
    if not value:
        return "graphify-out"
    norm = os.path.normpath(value)
    if norm == "." or all(part == ".." for part in Path(norm).parts):
        print(
            f"warning: GRAPHIFY_OUT={value!r} points at the project or a parent "
            "of it; using 'graphify-out' instead",
            file=sys.stderr,
        )
        return "graphify-out"
    return value


GRAPHIFY_OUT = _out_from_env()


# --- Per-file raw-bytes handoff between the cache-key hash and the parse read ---
#
# On a cold build each source file was read from disk twice: once by
# cache.file_hash() to compute the SHA256 cache key, and again by
# extractors.base._read_source_bytes() to parse it. The two live in different
# call scopes (load_cached() runs before the extractor), so the bytes are passed
# between them through this one-slot, context-local handoff: file_hash() stashes
# the raw bytes it just read, and _read_source_bytes() consumes them for the same
# path, halving cold-build file I/O. The cache-key value is unchanged — it is the
# SHA256 of exactly these raw bytes, as before.
#
# A ContextVar, not a module global: extraction runs concurrently — a
# ThreadPoolExecutor in tests, process pools in production — and each thread
# starts with its own empty context, so a value stashed on one thread is never
# visible to another (mirrors extractors.base._ACTIVE_SCAN_ROOT). Single slot and
# keyed by path string: the last writer wins so memory stays bounded to one
# file's bytes, and a key mismatch simply re-reads from disk — another file's
# bytes can never be returned. On a warm build file_hash() takes its stat
# fastpath and never reads, so nothing is stashed and no eager read is forced.
from contextvars import ContextVar as _ContextVar

_PREREAD_RAW: "_ContextVar[tuple[str, bytes] | None]" = _ContextVar(
    "_PREREAD_RAW", default=None
)


def stash_preread_bytes(path: "str | Path", raw: "bytes | None") -> None:
    """Record just-read bytes of ``path`` or clear the slot for a streamed file."""
    _PREREAD_RAW.set(None if raw is None else (str(path), raw))


def take_preread_bytes(path: "str | Path") -> "bytes | None":
    """Return raw bytes stashed for ``path`` in this context, else ``None``."""
    slot = _PREREAD_RAW.get()
    if slot is not None and slot[0] == str(path):
        return slot[1]
    return None


def os_long_path(path: "str | Path") -> str:
    r"""Return an OS path string safe for open()/stat() on Windows long paths.

    On win32, paths longer than the legacy MAX_PATH (260 chars) are rejected by
    the plain file APIs unless prefixed with the extended-length marker ``\\?\``
    (which also requires a fully-qualified path). Without it, _md5_file /
    save_manifest / count_words silently fail to hash deeply-nested files, so
    their manifest entry never stabilizes and detect_incremental re-flags them
    as changed on every run (#1655), and cache entries under a deep root cannot
    be written at all. cache._normalize_path strips this prefix for stable
    KEYS; this adds it for I/O. Non-win32 and already-prefixed paths pass
    through unchanged.
    """
    if sys.platform != "win32":
        return str(path)
    s = str(path)
    if s.startswith("\\\\?\\"):
        return s
    try:
        s = os.path.abspath(s)  # \\?\ requires a fully-qualified path
    except Exception:
        return str(path)
    if s.startswith("\\\\"):
        # UNC share \\server\share -> \\?\UNC\server\share
        return "\\\\?\\UNC\\" + s[2:]
    return "\\\\?\\" + s


def os_replace_with_fallback(src: "str | Path", dst: "str | Path") -> None:
    """``os.replace(src, dst)``, falling back to a copy for a known set of
    Windows quirks (#3508) that raise even when ``src``/``dst`` are the same
    directory on the same drive: ``PermissionError`` (WinError 5/32 --
    destination briefly locked by another handle, antivirus, an open reader)
    and WinError 17 ("cannot move to a different disk drive", observed on some
    Windows/filesystem combinations despite textbook same-volume semantics).
    WinError 17 maps to a plain ``OSError`` in Python, not ``PermissionError``,
    so it's checked via ``winerror`` rather than the exception type. Any other
    failure is a real one and is re-raised.

    ``os.replace`` atomically swaps whatever sits at ``dst`` -- including a
    symlink, which it REPLACES in place rather than following (some callers,
    e.g. install.py's managed skill symlinks, #3286, rely on exactly this).
    A naive ``shutil.copy2(src, dst)`` does the opposite when ``dst`` is a
    symlink: opening it for writing follows the link and overwrites its
    TARGET's content instead. So the fallback copies to a fresh temp file in
    ``dst``'s directory first, renames whatever is currently at ``dst`` (link
    or file) aside as a backup rather than deleting it outright, and only
    then renames the temp copy into ``dst``'s place -- matching replace's
    "whatever was there is gone, a plain file replaces it" semantics. If that
    final rename fails, the backup is renamed straight back so a mid-swap
    failure leaves the original in place rather than leaving ``dst`` missing.
    """
    try:
        os.replace(src, dst)
        return
    except OSError as exc:
        if not isinstance(exc, PermissionError) and getattr(exc, "winerror", None) != 17:
            raise
    import shutil
    dst = os.fspath(dst)
    if os.path.normcase(os.path.abspath(os.fspath(src))) == os.path.normcase(os.path.abspath(dst)):
        # Replacing a path with itself needs no swap at all; the rename-aside-
        # then-back sequence below would rename src out from under itself via
        # the "back up dst" step and then crash unlinking a path that no
        # longer exists at the end.
        return
    dst_dir = os.path.dirname(dst) or "."
    fd, tmp_copy = tempfile.mkstemp(dir=dst_dir, prefix=".gfy-replace-", suffix=".tmp")
    os.close(fd)
    try:
        shutil.copy2(src, tmp_copy)
        backup = None
        if os.path.lexists(dst):
            bfd, backup = tempfile.mkstemp(dir=dst_dir, prefix=".gfy-replace-bak-", suffix=".tmp")
            os.close(bfd)
            os.unlink(backup)  # reserve the name only; rename needs it free on Windows
            os.rename(dst, backup)  # a plain rename moves a symlink itself, never its target
        try:
            os.rename(tmp_copy, dst)
        except BaseException:
            if backup is not None:
                try:
                    os.rename(backup, dst)
                except OSError:
                    if os.path.lexists(dst):
                        try:
                            os.unlink(backup)
                        except OSError:
                            pass
            raise
        if backup is not None:
            try:
                os.unlink(backup)
            except OSError:
                pass
    except BaseException:
        try:
            os.unlink(tmp_copy)
        except OSError:
            pass
        raise
    os.unlink(src)


# Bound for the mkstemp call below (#3646). On Windows, when the destination
# directory is held by antivirus, a backup tool, or a search indexer, the
# os.open() syscall INSIDE tempfile.mkstemp()'s own retry loop can block for a
# very long time rather than raising promptly -- this is not CPython looping
# fast and raising FileExistsError (that path is already bounded by TMP_MAX
# and handled), it's the underlying blocking call itself taking arbitrarily
# long to return, which no amount of Python-level exception handling around
# the call can bound. 30s matches the scale this codebase already uses for
# "an external thing might be stuck" bounds (detect.py/prs.py subprocess
# timeouts run 10-30s) -- long enough that a legitimate antivirus scan has
# time to finish, short enough that a genuinely stuck handle surfaces as an
# actionable error instead of `graphify update` looking hung forever.
_MKSTEMP_TIMEOUT_SECONDS = 30.0


def _bounded_mkstemp(directory: str, prefix: str, suffix: str, *, target: "str | Path", timeout: float):
    """``tempfile.mkstemp(dir=directory, prefix=prefix, suffix=suffix)``, bounded
    to ``timeout`` seconds instead of able to block forever (#3646).

    mkstemp's own retry loop (``_mkstemp_inner``) already handles the FAST
    case -- another process winning the same temp name raises
    ``FileExistsError`` and it just tries the next name, up to ``TMP_MAX``
    times. What it cannot handle is a SLOW case: the ``os.open()`` call inside
    that loop is a blocking syscall, and on Windows a directory held by
    antivirus, a backup tool, or a search indexer can make that single call
    itself hang indefinitely rather than returning any exception to retry on.
    No amount of catching more exception types fixes that -- the call just
    never returns -- so the only way to bound it from pure Python is to run it
    on a thread and stop waiting after ``timeout``.

    A thread, not ``signal.alarm``: this is reached on Windows, which has no
    ``SIGALRM`` (the file's other blocking-call bound, in ``hooks.py``'s
    rebuild watchdog, already falls back to a thread there for the same
    reason). The thread cannot be killed if it times out -- Python has no safe
    way to do that to a thread blocked in a syscall -- so a timeout leaves it
    running in the background (as a daemon, so it never blocks interpreter
    exit) and marks the result abandoned: if ``os.open()`` eventually does
    return, the late fd and temp file are closed and unlinked immediately
    rather than leaking a `.gfy-*.tmp` file into the destination directory
    forever, or a never-closed fd.

    On the normal, fast path this costs one thread spawn + join per atomic
    write and returns the exact same ``(fd, path)`` mkstemp would have given
    directly -- same temp file, same flags, same atomicity guarantees.
    """
    outcome: "dict[str, object]" = {}
    abandoned = threading.Event()

    def _call() -> None:
        try:
            fd, tmp = tempfile.mkstemp(dir=directory, prefix=prefix, suffix=suffix)
        except BaseException as exc:
            outcome["error"] = exc
            return
        if abandoned.is_set():
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return
        outcome["result"] = (fd, tmp)

    worker = threading.Thread(target=_call, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        abandoned.set()
        raise TimeoutError(
            f"timed out after {timeout:g}s creating a temp file for {target}; "
            f"{directory} may be held open by antivirus, a backup tool, or a "
            "search indexer -- check whether anything else has it locked"
        )
    if "error" in outcome:
        raise outcome["error"]
    return outcome["result"]


def _atomic_replace(path: "str | Path", write_fn) -> None:
    """Atomically replace ``path`` with content written by ``write_fn(f)``.

    Writes a temp file in the SAME directory, then ``os.replace``s it into place
    (an atomic rename on one filesystem). A process kill (SIGKILL/Ctrl-C), OOM, or
    ENOSPC mid-write leaves the previous file intact — the destination is
    untouched until the rename. This is NOT a power-loss durability guarantee:
    there is no fsync (matching the rest of the codebase), so an OS/hardware crash
    right after the rename can still expose unflushed bytes on some filesystems.
    The temp file is removed if the write fails.

    A symlinked destination is resolved first so the write goes THROUGH the link
    to its target (rather than replacing the link with a regular file), keeping
    the shared-output/worktree symlink setups this module documents working.

    The temp file itself is created through :func:`_bounded_mkstemp` rather than
    calling ``tempfile.mkstemp`` directly: on Windows a directory held by
    antivirus/backup/indexing software can make that call block indefinitely
    (#3646), and bounding it is the only way ``graphify update`` fails loudly,
    with an actionable path, instead of hanging with no output.
    """
    # Resolve symlinks so the temp lands on the target's filesystem (same-fs
    # atomic rename) and the replace writes through the link, not over it.
    real = Path(os.path.realpath(str(path)))
    real.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = _bounded_mkstemp(
        str(real.parent), ".gfy-", ".tmp", target=real, timeout=_MKSTEMP_TIMEOUT_SECONDS
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            write_fn(f)
        # mkstemp creates the temp file 0600; match the destination's existing
        # mode (or the umask default for a new file) so an atomic replace never
        # silently tightens a previously group/world-readable output to
        # owner-only. Best-effort — a chmod failure must not fail the write.
        try:
            mode = stat.S_IMODE(os.stat(real).st_mode)
        except OSError:
            umask = os.umask(0)
            os.umask(umask)
            mode = 0o666 & ~umask
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
        # On Windows os.replace refuses a read-only destination and the fallback
        # would rename it aside and clobber it. Refuse here instead, for this
        # generic write path only: install/cache callers of the fallback must
        # still be able to replace their own (possibly read-only) copies.
        if os.name == "nt" and real.is_file() and not os.access(real, os.W_OK):
            raise PermissionError(errno.EACCES, "destination is read-only", str(real))
        os_replace_with_fallback(tmp, str(real))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            # The temp was chmod'd to match the destination above, so when the
            # destination is read-only the temp is too — and Windows refuses to
            # unlink a read-only file. Clear the bit and retry, or every failed
            # write leaks a `.gfy-*.tmp` into the output directory.
            try:
                os.chmod(tmp, stat.S_IWRITE)
                os.unlink(tmp)
            except OSError:
                pass
        raise


def write_text_atomic(path: "str | Path", text: str) -> None:
    """Atomically write ``text`` (UTF-8) to ``path``. See :func:`_atomic_replace`."""
    _atomic_replace(path, lambda f: f.write(text))


def write_text_atomic_if_changed(path: "str | Path", text: str) -> bool:
    """Atomically write ``text`` only if it differs from what is already on disk;
    return ``True`` if a write happened, ``False`` if the file was left untouched.

    Exporters regenerate their whole page set on every ``graph.json`` change and
    used to rewrite every file unconditionally — tens of thousands of identical
    pages per run, which also fires inotify / re-index / sync on unchanged
    content (#3060). Skipping the atomic replace when nothing changed avoids the
    rename entirely, so mtime and inode are preserved.

    The comparison is on DECODED text, never bytes: :func:`write_text_atomic`
    writes in text mode and (on Windows) translates ``\\n`` to ``\\r\\n`` while
    :func:`Path.read_text` translates it back, so a byte compare would report
    every file as changed. A missing or non-UTF-8 destination counts as changed."""
    try:
        if Path(os.path.realpath(str(path))).read_text(encoding="utf-8") == text:
            return False
    except (OSError, UnicodeDecodeError):
        pass
    write_text_atomic(path, text)
    return True


_JSON_STREAM_THRESHOLD = 1024
_JSON_STREAM_CHUNK = 2048


def _write_json_payload(
    f,
    obj,
    *,
    indent: "int | None",
    ensure_ascii: bool,
    separators: "tuple[str, str] | None",
) -> None:
    """Encode ``obj`` using C-backed ``json.dumps`` while chunking large top-level lists."""
    if (
        indent is None
        and isinstance(obj, dict)
        and all(isinstance(k, str) for k in obj)
        and any(isinstance(v, list) and len(v) >= _JSON_STREAM_THRESHOLD for v in obj.values())
    ):
        item_sep, kv_sep = separators if separators is not None else (", ", ": ")
        f.write("{")
        for idx, (k, v) in enumerate(obj.items()):
            if idx:
                f.write(item_sep)
            f.write(json.dumps(k, ensure_ascii=ensure_ascii))
            f.write(kv_sep)
            if isinstance(v, list) and len(v) >= _JSON_STREAM_THRESHOLD:
                f.write("[")
                for start in range(0, len(v), _JSON_STREAM_CHUNK):
                    if start:
                        f.write(item_sep)
                    encoded = json.dumps(
                        v[start : start + _JSON_STREAM_CHUNK],
                        ensure_ascii=ensure_ascii,
                        separators=(item_sep, kv_sep),
                    )
                    f.write(encoded[1:-1])
                f.write("]")
            else:
                f.write(json.dumps(v, ensure_ascii=ensure_ascii, separators=separators))
        f.write("}")
        return
    f.write(json.dumps(obj, indent=indent, ensure_ascii=ensure_ascii, separators=separators))


def write_json_atomic(
    path: "str | Path", obj, *, indent: "int | None" = None, ensure_ascii: bool = True, compact: bool = False
) -> None:
    """Atomically write ``obj`` as JSON to ``path``, streaming large top-level lists
    in C-encoded chunks rather than materializing the whole string first (matters
    for very large graphs). ``ensure_ascii`` mirrors ``json.dump`` so callers that
    emit raw UTF-8 (non-ASCII labels/paths) keep byte-for-byte output. ``compact``
    writes one line with no padding after ``,``/``:`` (graph.json, #3413). See
    :func:`_atomic_replace`."""
    separators = (",", ":") if compact else None
    _atomic_replace(
        path,
        lambda f: _write_json_payload(
            f, obj, indent=indent, ensure_ascii=ensure_ascii, separators=separators
        ),
    )

# Directory segments that, when they appear as a whole path component, mark the
# whole path as a test location. Matched against path *segments* (not raw
# substrings) so "src/contest.py" / "latest/x.py" / "src/greatest/x.py" do NOT
# match — only a segment that *equals* one of these names (case-insensitively).
_TEST_DIR_SEGMENTS = frozenset({"tests", "test", "spec", "specs", "__tests__"})

# Filename patterns marking a file as a test, matched against the *filename*
# only (case-insensitive). These are conventions across ecosystems:
#   test_*.py            pytest / unittest
#   *_test.*             Go / Python / Rust
#   *.test.*             JS/TS (jest, vitest)
#   *.spec.* / *_spec.*  Jasmine / RSpec / Karma
#   *.Tests.ps1          PowerShell Pester
#   *Test.java / *Tests.cs (case-sensitive convention, handled below)
_TEST_FILENAME_PATTERNS = (
    re.compile(r"^test_.*", re.IGNORECASE),
    re.compile(r".*_test\..+$", re.IGNORECASE),
    re.compile(r".*\.test\..+$", re.IGNORECASE),
    re.compile(r".*\.spec\..+$", re.IGNORECASE),
    re.compile(r".*_spec\..+$", re.IGNORECASE),
    re.compile(r".*\.tests\.ps1$", re.IGNORECASE),
    # Java `FooTest.java` / `FooTests.java`, C# `FooTests.cs` style. Require an
    # uppercase-led `Test`/`Tests` immediately before the extension so plain
    # words like "greatest"/"contest.cs" do not match.
    re.compile(r".*Test\.java$"),
    re.compile(r".*Tests\.java$"),
    re.compile(r".*Tests\.cs$"),
)


def _is_test_path(path: str) -> bool:
    """Classify a source path as a test path (case-insensitive, segment-aware).

    Shared by extract.py and symbol_resolution.py so cross-file call resolution
    treats test mocks/stubs identically. A path is a test path when:
      * any whole path segment equals a known test dir name
        (``tests``/``test``/``spec``/``specs``/``__tests__``), or
      * the filename matches a known test-file naming convention.

    Conservative on purpose: matches segments/filenames, never raw substrings,
    so ``latest.py``, ``src/contest.py`` and ``src/greatest/x.py`` are NON-test.
    """
    if not path:
        return False
    # Accept both POSIX and Windows separators regardless of host OS so the
    # classifier is stable across the mixed paths that flow through extraction.
    norm = str(path).replace("\\", "/")
    pure = PurePosixPath(norm)
    segments = list(pure.parts)
    # Strip a leading drive/anchor segment (e.g. "C:/") that PureWindowsPath
    # would surface; with the manual "\\"->"/" swap above PurePosixPath keeps
    # the path body intact, but guard against a Windows drive embedded as a
    # segment just in case.
    for segment in segments:
        if segment.lower() in _TEST_DIR_SEGMENTS:
            return True
        # A drive-letter colon segment like "c:" is never a test dir.
    filename = pure.name
    if not filename:
        return False
    for pattern in _TEST_FILENAME_PATTERNS:
        if pattern.match(filename):
            return True
    return False


@functools.lru_cache(maxsize=65536)
def _parent_parts(source_file: str) -> tuple[str, ...]:
    """Segments of ``source_file``'s parent directory, POSIX-normalized.

    `_path_proximity_winner` compares every candidate's directory against the
    call site's, and an ambiguous name (``run``, ``get``) brings the same
    candidate files back on every call site, so the parse is memoized. Equal
    tuples here mean equal ``PurePosixPath(...).parent`` values.
    """
    return PurePosixPath(source_file.replace("\\", "/")).parent.parts


def _path_proximity_winner(call_site_file: str, candidate_files: dict[str, str]) -> str | None:
    """Pick the candidate whose source file is closest to the call site.

    ``candidate_files`` maps candidate id -> its source_file. Returns a single
    winning candidate id, or ``None`` when no proximity tier yields a unique
    winner. Tiers, in order:

      1. same file as the call site,
      2. same directory,
      3. longest common path-prefix (must be a strict, unique maximum).

    Used only as a secondary tie-break after the test/non-test filter, so the
    god-node guard still holds when proximity is genuinely ambiguous.
    """
    if not call_site_file:
        return None
    call_norm = str(call_site_file).replace("\\", "/")
    call_parts = _parent_parts(call_norm)

    # Tier 1: exact same file.
    same_file = [cid for cid, f in candidate_files.items()
                 if str(f).replace("\\", "/") == call_norm]
    if len(same_file) == 1:
        return same_file[0]
    if len(same_file) > 1:
        return None  # genuinely ambiguous within one file; bail

    # Tier 2: same directory.
    same_dir = [cid for cid, f in candidate_files.items()
                if _parent_parts(str(f)) == call_parts]
    if len(same_dir) == 1:
        return same_dir[0]
    if len(same_dir) > 1:
        return None

    # Tier 3: longest common path-prefix, computed over path segments. The
    # winner must be a strict unique maximum, else we bail (guard holds).
    def _common_prefix_len(f: str) -> int:
        parts = _parent_parts(str(f))
        n = 0
        for a, b in zip(call_parts, parts):
            if a != b:
                break
            n += 1
        return n

    scored = sorted(
        ((cid, _common_prefix_len(f)) for cid, f in candidate_files.items()),
        key=lambda kv: kv[1],
        reverse=True,
    )
    if not scored:
        return None
    best = scored[0][1]
    winners = [cid for cid, score in scored if score == best]
    if len(winners) == 1 and best > 0:
        return winners[0]
    return None


def disambiguate_ambiguous_candidates(
    candidates: list[str],
    candidate_files: dict[str, str],
    call_site_file: str,
) -> str | None:
    """Resolve an ambiguous bare-name call to one candidate, or ``None``.

    Shared god-node tie-breaker (#1553) used by both the inline cross-file call
    pass in ``extract.py`` and ``symbol_resolution.resolve_cross_file_raw_calls``
    so the heuristics stay aligned across languages. ``candidates`` is the list
    of node ids sharing the callee's name; ``candidate_files`` maps each id ->
    its source_file. Returns the surviving candidate id only when exactly one
    survives; otherwise ``None`` (caller keeps the god-node guard / ``continue``).

    Tie-breakers, in order:
      1. NON-TEST preference. Classify the call site and each candidate as
         test/non-test. When the call site is NON-test, drop test candidates.
         When the call site IS a test file, prefer test-local candidates
         (same file first, then any test candidate); fall back to the full set
         only if no test candidate exists.
      2. PATH PROXIMITY over whatever survived step 1.
    """
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]

    call_is_test = _is_test_path(call_site_file)
    test_cands = [c for c in candidates if _is_test_path(candidate_files.get(c, ""))]
    nontest_cands = [c for c in candidates if c not in set(test_cands)]

    if call_is_test:
        # Prefer a test-local definition (same file) first.
        call_norm = str(call_site_file).replace("\\", "/")
        same_file_test = [
            c for c in test_cands
            if str(candidate_files.get(c, "")).replace("\\", "/") == call_norm
        ]
        if len(same_file_test) == 1:
            return same_file_test[0]
        if test_cands:
            survivors = test_cands
        else:
            survivors = nontest_cands or candidates
    else:
        # Non-test call site: drop test mocks/stubs entirely.
        survivors = nontest_cands

    if len(survivors) == 1:
        return survivors[0]
    if not survivors:
        return None

    # Step 2: path proximity over the survivors.
    return _path_proximity_winner(
        call_site_file,
        {c: candidate_files.get(c, "") for c in survivors},
    )

# Bare directory name even when GRAPHIFY_OUT is an absolute path. Used by path
# guards that walk parents looking for the output directory by name.
GRAPHIFY_OUT_NAME = os.path.basename(os.path.normpath(GRAPHIFY_OUT))


def out_path(*parts: str) -> Path:
    """A path inside the configured output dir, e.g. ``out_path("cache")``.

    ``Path(GRAPHIFY_OUT) / ...`` resolves correctly for both a relative name
    ("graphify-out") and an absolute override ("/shared/graphify-out").
    """
    return Path(GRAPHIFY_OUT, *parts)


def graph_root_for(gp: Path) -> Path:
    """Resolve the selected graph's project without interpreting paths via CWD."""
    try:
        text = (gp.parent / ".graphify_root").read_text(encoding="utf-8-sig").strip()
        if text:
            root = Path(text)
            if root.is_absolute():
                try:
                    resolved = root.resolve()
                except RuntimeError:
                    pass  # Path resolution can report a symlink loop this way.
                else:
                    if resolved.is_dir():
                        return resolved
    except (OSError, UnicodeError, ValueError):
        pass

    # CLI-written absolute markers cover shared output. Otherwise strip only
    # an exact, traversal-free relative output suffix, never a CWD-resolved one.
    output = Path(GRAPHIFY_OUT)
    parts = output.parts
    if (parts and not output.is_absolute() and ".." not in parts
            and gp.parent.parts[-len(parts):] == parts):
        return gp.parent.parents[len(parts) - 1]
    return gp.parent


def default_graph_json() -> str:
    """Default ``graph.json`` path under the configured output dir.

    The package-wide fallback used by serve/build/benchmark/prs and the CLI read
    commands so a ``GRAPHIFY_OUT`` override is honoured everywhere, not just where
    the path is passed explicitly (#1423).
    """
    return str(out_path("graph.json"))


def is_absolute_any_platform(p: "str | Path | None") -> bool:
    """Whether *p* is absolute under POSIX **or** Windows rules.

    ``Path.is_absolute()`` and ``os.path.isabs()`` answer for the HOST os only,
    which is the wrong question for a path that was *stored* — a ``source_file``
    in ``graph.json``, a ``prune_sources`` entry, a cache key. Those travel
    between machines (build in Docker/CI, update on a Windows workstation, or
    the reverse), so the host's rules do not describe the string in hand:

    - On Windows, ``WindowsPath("/home/ci/repo/docs/a.md").is_absolute()`` is
      False — no drive letter — so a Linux-built graph's absolute paths read as
      relative and get baked into node IDs or joined under the scan root (#2618).
    - On POSIX, ``PosixPath("C:/Users/u/a.md").is_absolute()`` is False for the
      mirror-image reason (#2197, #1789).

    ``os.path.isabs`` is additionally not stable across supported interpreters:
    Python 3.13 changed ``ntpath.isabs`` so a path starting with a single slash
    is no longer absolute, where 3.10–3.12 said it was. The project supports
    >=3.10, so a guard written on it silently means different things per version.

    Answering for both platforms is the conservative choice for stored paths:
    treating a path as absolute at worst declines to relativize it (the string is
    kept as-is), whereas treating an absolute path as relative corrupts identity.
    Covers drive-letter, UNC, and POSIX-root forms with either separator.

    NOTE: this is for STORED/portable paths. Code resolving a path against the
    real local filesystem (``cli``, ``detect``, ``hooks``) must keep using
    ``Path.is_absolute()`` — there the host's rules are exactly right.
    """
    if not p:
        return False
    s = str(p)
    return PurePosixPath(s).is_absolute() or PureWindowsPath(s).is_absolute()


# Legacy Windows path ceiling. Unless long-path support is enabled *and* every
# consumer opts in, the ENTIRE path — drive, directories, filename, and the
# terminating NUL — must fit in MAX_PATH (260) characters, so the usable budget
# is 259. POSIX has no equivalent whole-path ceiling in practice; its limit is
# per-component (NAME_MAX, conventionally 255 bytes).
_WINDOWS_MAX_PATH = 260

# Floor for the stem budget below. A directory deep enough to push the budget
# under this cannot host readable filenames anyway; keep enough room for
# _cap_filename's "_" + 8-char digest so a truncated stem stays collision-safe
# and deterministic rather than degenerating into a bare prefix.
_MIN_STEM_BUDGET = 16


def _component_name_max(directory: "str | Path") -> int | None:
    """``PC_NAME_MAX`` (bytes per path component) of the filesystem holding
    ``directory``, or ``None`` when it cannot be determined.

    The export directory may not exist yet, so ask its nearest existing
    ancestor, which is on the same filesystem unless something is mounted in
    between.
    """
    path = Path(directory)
    for candidate in (path, *path.parents):
        try:
            name_max = os.pathconf(str(candidate), "PC_NAME_MAX")
        except FileNotFoundError:
            continue
        except (AttributeError, OSError, ValueError):
            return None
        return name_max if name_max > 0 else None
    return None


def stem_filename_budget(output_dir: "str | Path", *, reserve: int = 0, limit: int = 200) -> int:
    """Largest filename stem an exporter may write directly into ``output_dir``.

    Exporters cap note/article filenames so they stay under the filesystem's
    per-component limit (conventionally NAME_MAX=255 bytes, hence the 200
    default). That is the right question on POSIX and the wrong one on Windows,
    where the constraint is on the WHOLE path, not the component: a 200-char
    stem under a perfectly ordinary vault directory such as
    ``C:\\Users\\me\\projects\\svc\\graphify-out\\obsidian`` exceeds MAX_PATH and
    the write dies with ``FileNotFoundError``, aborting the export mid-vault.

    On POSIX it returns the smaller of ``limit`` and the target filesystem's
    real ``PC_NAME_MAX`` less ``reserve`` and the ``.md`` extension. Under the
    conventional 255 that is still ``limit``, so existing output is
    byte-for-byte stable; it only shrinks where the filesystem reports less,
    e.g. eCryptfs, whose filename encryption leaves ~143 bytes (#2109). On
    Windows it returns the smaller of ``limit`` and whatever still fits inside
    MAX_PATH once ``output_dir``, the separator, ``reserve`` (room for
    caller-added prefixes/collision suffixes) and the ``.md`` extension are
    accounted for.

    The Windows budget is a CHARACTER count, but callers that cap UTF-8 BYTES
    may pass it straight through: a string's UTF-8 length is never below its
    character length, so a byte-capped stem always satisfies the character
    ceiling too. The POSIX NAME_MAX budget is in BYTES, which a byte-capping
    caller meets exactly.
    """
    if os.name != "nt":
        name_max = _component_name_max(output_dir)
        if name_max is None:
            return limit
        room = name_max - reserve - len(".md")
        # The floor only applies where the filesystem has room for it; past
        # that, a shorter stem beats a name the filesystem rejects.
        if room < _MIN_STEM_BUDGET:
            return max(1, room)
        return max(_MIN_STEM_BUDGET, min(limit, room))
    try:
        base = os.path.abspath(str(output_dir))
    except (OSError, ValueError):
        return limit
    # An extended-length path ("\\?\C:\...", "\\?\UNC\...") opts out of MAX_PATH
    # entirely, so nothing needs shrinking.
    if base.startswith("\\\\?\\"):
        return limit
    budget = (_WINDOWS_MAX_PATH - 1) - len(base) - len(os.sep) - reserve - len(".md")
    return max(_MIN_STEM_BUDGET, min(limit, budget))


def nfc(s: str) -> str:
    """NFC-normalize a path string.

    macOS (HFS+/APFS) reports filenames in NFD while manifests, graph
    ``source_file`` entries and user input are typically NFC. Comparing raw
    strings makes the same file look like two different paths, so any path
    membership test must normalize BOTH sides (#2210, #2221/#2224).
    """
    import unicodedata
    return unicodedata.normalize("NFC", s)


def read_graph_json(path) -> dict:
    """A graph file's data with one copy of each string its rows repeat."""
    shared: dict[str, str] = {}

    def share(row: dict) -> dict:
        for field, value in row.items():
            if type(value) is str:
                row[field] = shared.setdefault(value, value)
        return row

    return json.loads(Path(path).read_text(encoding="utf-8"), object_hook=share)


def consumed(rows: list):
    """Each row in order, let go as it is taken, so a graph built from them never holds both."""
    rows.reverse()
    while rows:
        yield rows.pop()


def consumed_graph_rows(data: dict) -> dict:
    """``data`` for networkx to build a graph from once, stamped as ``restore_arc_direction`` stamps it."""
    for link in data["links"]:
        if isinstance(link, dict):
            link["_src"] = link.get("_src", link.get("source"))
            link["_tgt"] = link.get("_tgt", link.get("target"))
    return dict(data, nodes=consumed(data["nodes"]), links=consumed(data["links"]))


def restore_arc_direction(data: dict) -> dict:
    """Stamp each link's stored direction as ``_src``/``_tgt`` before loading.

    graph.json is written ``directed: false`` but carries true direction in arc
    order (#563), or in ``_src``/``_tgt`` markers on legacy canonicalized files.
    An undirected ``node_link_graph`` load re-orders endpoints by node-list
    position, so readers recover direction from these markers. Existing markers
    win (#2309). Same idiom as the query and merge-graphs loaders (#2261).
    """
    links = data.get("links")
    if not isinstance(links, list):
        return data
    return dict(data, links=[
        {**link, "_src": link.get("_src", link.get("source")), "_tgt": link.get("_tgt", link.get("target"))}
        if isinstance(link, dict) else link
        for link in links
    ])


def load_node_link_graph(path_or_data):
    """Load a graphify graph.json into a networkx graph, accepting both writers.

    The clustered writer stores edges under ``links`` (networkx's node-link
    default); the raw ``--no-cluster`` writer stores them under ``edges``.
    Consumers that call ``node_link_graph(data, edges="links")`` directly
    raise ``KeyError: 'links'`` on a raw graph (#2212) — the ``except
    TypeError`` fallback only covers old networkx without the ``edges``
    kwarg, not the missing key. Normalize before parsing, same idiom as
    affected.py/serve.py.

    Accepts a path (size-cap-checked via the security module, then parsed)
    or an already-parsed dict (no size check — the caller owns any cap).
    """
    from networkx.readwrite import json_graph
    data = path_or_data
    owned = not isinstance(data, dict)
    if owned:
        p = Path(data)
        from graphify.security import check_graph_file_size_cap  # lazy: security imports paths
        check_graph_file_size_cap(p)
        data = read_graph_json(p)
    if isinstance(data, dict) and "links" not in data and "edges" in data:
        data = dict(data, links=data["edges"])
    if isinstance(data, dict):
        data = consumed_graph_rows(data) if owned and isinstance(data.get("links"), list) else restore_arc_direction(data)
    return json_graph.node_link_graph(data, edges="links")


# Path.resolve() memo shared by detect(), the cache layer and extract() (#perf).
# Cleared at the start of every detect() and extract() run.
@functools.lru_cache(maxsize=65536)
def _is_absolute_path_str(path_str: str) -> bool:
    """``Path(path_str).is_absolute()`` memoized.

    ``_memo_cwd`` ran this on 418k calls in a build of graphify's own source,
    over a few thousand distinct source paths. Host path rules are fixed for
    the process, so the answer is a pure function of the string.
    """
    return Path(path_str).is_absolute()


def _memo_cwd(path_str: str) -> str:
    """The cwd part of a path-memo key: empty for an absolute path (#perf).

    An absolute path resolves the same from any working directory, so only a
    relative one keys on the cwd. That saves an ``os.getcwd()`` syscall on
    every memo hit. Host rules are the right ones here: a driveless ``\\x``
    on Windows depends on the current drive, and ``Path.is_absolute()``
    keeps it keyed on the cwd.
    """
    return "" if _is_absolute_path_str(path_str) else os.getcwd()


@functools.lru_cache(maxsize=65536)
def _cached_realpath(path_str: str, _cwd: str) -> Path:
    return Path(path_str).resolve()


def resolve_cached(path: "Path | str") -> Path:
    """``Path.resolve()`` with a per-path memo, cwd-keyed when relative (#perf).

    The symbol-resolution passes resolve the same few hundred corpus paths
    once per FACT — per import, per export, per use, per node — which on
    Windows walks ``nt._getfinalpathname`` every time: 44k resolve calls and
    ~15s of a sequential 364-file extract after the source-key memo alone.
    Results are stable within a run (files do not move mid-extract); the cwd
    is part of the key so a relative path resolved after a chdir misses the
    cache instead of replaying a stale answer. Raises exactly like
    ``Path.resolve()`` — callers keep their own try/except — and an
    exception is never cached.
    """
    path_str = str(path)
    return _cached_realpath(path_str, _memo_cwd(path_str))
