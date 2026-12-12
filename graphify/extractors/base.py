# DO NOT import from graphify.extract here — direction is extract.py → extractors/ only.
from __future__ import annotations

import os
import sys
from contextvars import ContextVar
from pathlib import Path

from graphify.ids import _file_stem, make_id  # noqa: F401  (_file_stem re-exported)
from graphify.paths import take_preread_bytes as _take_preread_bytes
from graphify.rcfile import effective_suffix

# Ambient scan root of the extraction in flight. extract.py's
# _safe_extract_with_xaml_root sets it around every per-file extraction; the
# extractors that need the corpus boundary read it (Markdown link resolution and
# the XAML C# project-root clamp). It lives here rather than in graphify.extract
# so those extractors read it in the correct import direction (extract.py ->
# extractors/, never back), per MIGRATION.md invariant #4 — the old
# function-local `import graphify.extract` + getattr(..., None) was a package ->
# parent dependency that also failed silently if the module global were renamed
# (#3666). None outside extract().
#
# A ContextVar rather than a module global: extraction runs concurrently
# (ThreadPoolExecutor in tests, process pools in production), and a plain
# global lets overlapping save/restore pairs interleave — the second call
# saves the first one's root and restores it last, leaving the ambient root
# set after extract() returns (#4602). ContextVar gives every thread (and
# async task) its own value, so save/restore pairs nest correctly without a
# lock.
#
# Semantic note: because the value is context-local, a root set on one
# thread is NOT visible to worker threads spawned mid-extraction. Every
# real call path sets and reads the root inside the same pool worker
# (_safe_extract_with_xaml_root runs inside the worker; the scan root also
# travels to workers as an explicit `root` parameter, not via this
# global), so no production path crosses the boundary. If a future
# extractor needs cross-thread visibility, propagate explicitly with
# contextvars.copy_context() at the dispatch site.
_ACTIVE_SCAN_ROOT: "ContextVar[Path | None]" = ContextVar(
    "_ACTIVE_SCAN_ROOT", default=None
)


def set_active_scan_root(root: "Path | None") -> "Path | None":
    """Set the in-flight scan root, returning the previous value so the caller
    can restore it — extraction nests (a XAML shard re-enters extract())."""
    previous = _ACTIVE_SCAN_ROOT.get()
    _ACTIVE_SCAN_ROOT.set(root)
    return previous


def active_scan_root() -> "Path | None":
    """The scan root of the extraction in flight, or None outside extract().

    A direct ``extract_markdown()`` / ``extract_xaml()`` call (no surrounding
    ``extract()``) sees None and the root-dependent behavior stays off."""
    return _ACTIVE_SCAN_ROOT.get()

# Language built-in globals that AST may classify as call targets when used as
# constructors or coercion functions (e.g. String(x), Number(x), Boolean(x)).
# Without this filter they become god-nodes accumulating spurious edges from
# every call site. Filter applied at same-file and cross-file resolution.
# See issue #726.
_LANGUAGE_BUILTIN_GLOBALS: frozenset[str] = frozenset({
    # JavaScript / TypeScript ECMAScript built-ins
    "String", "Number", "Boolean", "Object", "Array", "Symbol", "BigInt",
    "Date", "RegExp", "Error", "TypeError", "RangeError", "SyntaxError",
    "ReferenceError", "EvalError", "URIError",
    "Promise", "Map", "Set", "WeakMap", "WeakSet", "JSON", "Math",
    "Reflect", "Proxy", "Intl",
    "parseInt", "parseFloat", "isNaN", "isFinite",
    "encodeURIComponent", "decodeURIComponent", "encodeURI", "decodeURI",
    # Browser / Node common globals
    "URL", "URLSearchParams", "FormData", "Blob", "File",
    "Headers", "Request", "Response", "AbortController", "AbortSignal",
    "TextEncoder", "TextDecoder", "console",
    # Python built-in callables
    "str", "int", "float", "bool", "list", "dict", "set", "tuple", "bytes",
    "len", "range", "enumerate", "zip", "map", "filter", "sum", "min", "max",
    "print", "open", "isinstance", "type", "super", "sorted", "reversed",
    "any", "all", "abs", "round", "next", "iter", "hash", "id", "repr",
    "callable", "getattr", "setattr", "hasattr", "delattr", "vars", "dir",
    # Swift standard library / Foundation / SwiftUI (#2147). Value-type
    # initializers (Data(x), Int(x), UUID()) and protocol conformance targets
    # appear from virtually every file of a Swift codebase, exactly like the
    # ECMAScript constructors above. String/Date/URL/Error are already listed.
    "Int", "Int8", "Int16", "Int32", "Int64",
    "UInt", "UInt8", "UInt16", "UInt32", "UInt64",
    "Double", "Float", "Bool", "Character",
    "Sendable", "Codable", "Decodable", "Encodable", "Equatable", "Hashable",
    "Identifiable", "Comparable", "CaseIterable", "RawRepresentable",
    "CustomStringConvertible", "CustomDebugStringConvertible", "AnyObject",
    "LocalizedError",
    "Data", "UUID", "Decimal", "Calendar", "Locale", "TimeZone", "Bundle",
    "IndexPath", "IndexSet", "NotificationCenter", "UserDefaults",
    "FileManager", "URLSession", "URLRequest", "URLComponents",
    "JSONDecoder", "JSONEncoder", "DateFormatter", "NumberFormatter",
    "ISO8601DateFormatter",
    "NSObject", "NSString", "NSError", "NSLock", "NSAttributedString",
    "DispatchQueue", "DispatchGroup", "OperationQueue", "RunLoop",
    "View", "Color", "Font",
})

# Python's own builtin namespace, deliberately kept separate from
# ``_LANGUAGE_BUILTIN_GLOBALS``. That set is consulted at extraction time for a
# bare call, where dropping the raw call is correct for a true builtin but also
# throws away the evidence needed to resolve a legitimate imported class that
# merely shares a builtin's name (#4989). This set is only consulted after a
# cross-file candidate has been found, and only to require a direct import
# binding before accepting it: in Python a bare name resolves to the builtin
# unless the module binds it itself, so `raise NotImplementedError` in a file
# that never imports anything must not link to a package class named
# ``NotImplementedError``. Fixed rather than derived from ``dir(builtins)`` so
# extraction stays deterministic across interpreter versions.
_PYTHON_BUILTIN_NAMES: frozenset[str] = frozenset({
    "ArithmeticError", "AssertionError", "AttributeError", "BaseException",
    "BaseExceptionGroup", "BlockingIOError", "BrokenPipeError", "BufferError",
    "BytesWarning", "ChildProcessError", "ConnectionAbortedError", "ConnectionError",
    "ConnectionRefusedError", "ConnectionResetError", "DeprecationWarning", "EOFError",
    "Ellipsis", "EncodingWarning", "EnvironmentError", "Exception", "ExceptionGroup",
    "False", "FileExistsError", "FileNotFoundError", "FloatingPointError",
    "FutureWarning", "GeneratorExit", "IOError", "ImportError", "ImportWarning",
    "IndentationError", "IndexError", "InterruptedError", "IsADirectoryError",
    "KeyError", "KeyboardInterrupt", "LookupError", "MemoryError",
    "ModuleNotFoundError", "NameError", "None", "NotADirectoryError", "NotImplemented",
    "NotImplementedError", "OSError", "OverflowError", "PendingDeprecationWarning",
    "PermissionError", "ProcessLookupError", "RecursionError", "ReferenceError",
    "ResourceWarning", "RuntimeError", "RuntimeWarning", "StopAsyncIteration",
    "StopIteration", "SyntaxError", "SyntaxWarning", "SystemError", "SystemExit",
    "TabError", "TimeoutError", "True", "TypeError", "UnboundLocalError",
    "UnicodeDecodeError", "UnicodeEncodeError", "UnicodeError", "UnicodeTranslateError",
    "UnicodeWarning", "UserWarning", "ValueError", "Warning", "ZeroDivisionError",
    "abs", "aiter", "all", "anext", "any", "ascii", "bin", "bool", "breakpoint",
    "bytearray", "bytes", "callable", "chr", "classmethod", "compile", "complex",
    "copyright", "credits", "delattr", "dict", "dir", "divmod", "enumerate", "eval",
    "exec", "exit", "filter", "float", "format", "frozenset", "getattr", "globals",
    "hasattr", "hash", "help", "hex", "id", "input", "int", "isinstance", "issubclass",
    "iter", "len", "license", "list", "locals", "map", "max", "memoryview", "min",
    "next", "object", "oct", "open", "ord", "pow", "print", "property", "quit", "range",
    "repr", "reversed", "round", "set", "setattr", "slice", "sorted", "staticmethod",
    "str", "sum", "super", "tuple", "type", "vars", "zip",
})


def _make_id(*parts: str) -> str:
    return make_id(*parts)


def _read_text(node, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


_UTF32_BOMS = (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")
# Fixed, not the host locale: extraction must give the same graph on every
# machine (CONTRIBUTING: deterministic extraction).
_SOURCE_FALLBACK_ENCODINGS = ("cp1252", "latin-1")
_warned_source_encodings: set[str] = set()


def _read_source_bytes(path: Path, *, warn: bool = True) -> bytes:
    """Read a source file as the UTF-8 bytes tree-sitter parses.

    tree-sitter treats its input as UTF-8. Raw bytes in another encoding were
    parsed as-is: a UTF-16 file (interleaved NUL bytes) produced no nodes at
    all, and a Windows-1252 identifier was cut at its first non-UTF-8 byte
    (``CaféOrder`` came out as ``Order``) — both silently.

    Valid UTF-8, with or without a BOM, is returned byte-for-byte, so node ids,
    byte offsets and cache keys for those files are unchanged. A UTF-16 or
    UTF-32 file with a BOM is decoded exactly and re-encoded as UTF-8. Anything
    else is decoded as cp1252, then latin-1 (which cannot fail), so names come
    out whole; line numbers are unchanged in every case. ``warn`` names the file
    once per process on that last, guessed path — pass ``warn=False`` from
    secondary passes that re-read a file the extractor already read.
    """
    # Reuse the bytes cache.file_hash() just read for the cache key, when the
    # current context holds them for this path, so a cold build reads the file
    # once instead of twice (#perf). Falls back to a disk read for any path the
    # key hash did not read (warm stat fastpath, direct extractor calls, tests).
    raw = _take_preread_bytes(path)
    if raw is None:
        raw = path.read_bytes()
    if raw.isascii():
        return raw
    try:
        raw.decode("utf-8")
        return raw
    except UnicodeDecodeError:
        pass
    for boms, encoding in ((_UTF32_BOMS, "utf-32"), (_UTF16_BOMS, "utf-16")):
        if raw.startswith(boms):
            try:
                return raw.decode(encoding).encode("utf-8")
            except UnicodeDecodeError:
                continue  # FF FE 00 00 is also UTF-16-LE: BOM + U+0000
    for encoding in _SOURCE_FALLBACK_ENCODINGS:
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        key = str(path)
        if warn and key not in _warned_source_encodings:
            _warned_source_encodings.add(key)
            print(
                f"[graphify] WARNING: {path} is not valid UTF-8; read it as {encoding}. "
                "Re-save it as UTF-8 if names in the graph look wrong.",
                file=sys.stderr,
            )
        return text.encode("utf-8")
    return raw  # unreachable: latin-1 decodes every byte


def _read_source_text(path: Path, *, warn: bool = True) -> str:
    """``_read_source_bytes`` as text, for extractors that work on ``str``.

    Matches ``path.read_text(encoding="utf-8")`` exactly for every valid UTF-8
    file, including its universal-newline translation (``\\r\\n`` and a lone
    ``\\r`` both become ``\\n``) and a kept BOM, so regex extractors see the same
    text they always did.
    """
    text = _read_source_bytes(path, warn=warn).decode("utf-8")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _file_node_id(rel_path: Path) -> str:
    """File-level node ID matching the skill.md spec: ``{parent_dir}_{stem}`` —
    one parent directory level, no extension. ``rel_path`` MUST be relative to
    the project root so top-level files collapse to a bare stem (``setup.py`` ->
    ``setup``) instead of picking up the root directory name. This must equal the
    ID semantic subagents generate, or AST and semantic extraction split a file
    into two disconnected ghost nodes (#1033)."""
    return _make_id(_file_stem(rel_path))


# Language interop families for cross-file call resolution. A call in one language
# can never bind by name to a definition in another family — a TSX component does
# not invoke a Kotlin method, and a Python function does not invoke a Java one.
# Families are grouped by REAL interop so legitimate cross-language resolution
# keeps working: Kotlin/Java/Scala/Groovy share the JVM, C/C++/Objective-C/CUDA
# share headers and symbols (Swift bridges to Objective-C), and JS/TS variants
# (plus Vue/Svelte/Astro SFC script blocks) compile into one module graph.
# Extensions absent from this map (docs, configs, unknown languages) resolve to
# no family and are never filtered — same permissive default as before.
_LANG_FAMILY_BY_EXT: dict[str, str] = {
    # JS/TS module graph (SFCs embed JS/TS)
    ".js": "jsts", ".jsx": "jsts", ".mjs": "jsts", ".cjs": "jsts",
    ".ts": "jsts", ".tsx": "jsts", ".mts": "jsts", ".cts": "jsts",
    ".vue": "jsts", ".svelte": "jsts", ".astro": "jsts", ".ejs": "jsts",
    # JVM interop
    ".java": "jvm", ".kt": "jvm", ".kts": "jvm",
    ".scala": "jvm", ".groovy": "jvm", ".gradle": "jvm",
    # C-family: shared headers, Objective-C/C++ mix, Swift↔ObjC bridging
    ".c": "native", ".h": "native", ".cpp": "native", ".cc": "native",
    ".cxx": "native", ".hpp": "native", ".cu": "native", ".cuh": "native",
    ".metal": "native", ".m": "native", ".mm": "native", ".swift": "native",
    # Single-language families
    ".py": "python",
    ".go": "go",
    ".rs": "rust",
    ".cbl": "cobol", ".cob": "cobol", ".cobol": "cobol", ".cpy": "cobol",
    ".liquid": "liquid",
    ".r": "r",
    ".sol": "solidity",
    ".erl": "erlang", ".hrl": "erlang", ".escript": "erlang",
    ".rb": "ruby", ".rake": "ruby",
    ".php": "php", ".phtml": "php", ".php3": "php", ".php4": "php",
    ".php5": "php", ".php7": "php", ".phps": "php",
    ".cs": "dotnet", ".vb": "dotnet", ".razor": "dotnet", ".cshtml": "dotnet", ".xaml": "dotnet",
    ".lua": "lua", ".luau": "lua",
    ".zig": "zig",
    ".ex": "elixir", ".exs": "elixir",
    ".jl": "julia",
    ".dart": "dart",
    ".sql": "sql",
    ".sh": "shell", ".bash": "shell",
    ".ps1": "powershell", ".psm1": "powershell", ".psd1": "powershell",
}


def _lang_family(source_file: object) -> str | None:
    """Interop family of the file's language, or None when unknown/not code."""
    if not source_file:
        return None
    return _LANG_FAMILY_BY_EXT.get(effective_suffix(str(source_file)).lower())


def _spawn_cannot_reimport_main() -> bool:
    """True when a spawn-based process pool cannot bootstrap because the caller's
    ``__main__`` names a file that does not exist — stdin (``… | python -``),
    whose ``__file__`` is ``<stdin>``.

    Under the spawn start method (the Windows default, and macOS since 3.8) each
    worker re-imports the parent's ``__main__`` by its ``__file__`` path. For a
    stdin caller that path is bogus (``<stdin>``), so every worker dies during
    bootstrap and the pool raises ``BrokenProcessPool`` before any work is done.
    A ``python -c`` or REPL ``__main__`` has no ``__file__`` at all, and spawn
    then imports nothing in the worker (``multiprocessing.spawn.
    get_preparation_data`` only sets ``init_main_from_path`` when ``__file__``
    is present), so the pool works there and must not be skipped.

    Until a pool or ``set_start_method`` fixes it, ``get_start_method(
    allow_none=True)`` is ``None`` even where the default is spawn (macOS), so
    the platform default is read without fixing it in place: otherwise the first
    extraction of a stdin caller on macOS starts the pool it should skip. The shipped SKILL.md pipes a heredoc into the interpreter,
    so on Windows this is the common path, not an edge case — detecting it up
    front lets the caller run sequentially without a wall of worker tracebacks
    (#3669). A script WITH a real ``__main__`` file but no ``if __name__ ==
    "__main__"`` guard is a different failure this does not (and cannot) catch
    here; that one still surfaces via the ``BrokenProcessPool`` fallback.

    A ``__main__`` that has a module spec is re-imported by NAME, never by path
    (``multiprocessing.spawn.get_preparation_data``), and a spec named
    ``__main__`` is skipped in the worker altogether. That covers ``python -m``
    and zip-based launchers, notably the ``graphify.exe`` console script pip/uv
    install on Windows, whose ``__file__`` (``...\\graphify.exe\\__main__.py``)
    is not a file on disk — reading it as a stdin caller ran every Windows CLI
    extraction on one core."""
    import multiprocessing

    method = multiprocessing.get_start_method(allow_none=True)
    if method is None:
        # The default context's method, the one a new pool will use. The first
        # entry of get_all_start_methods() is the platform default; reading it
        # leaves the start method unset for the caller.
        method = multiprocessing.get_all_start_methods()[0]
    if method != "spawn" and sys.platform != "win32":
        return False
    import __main__

    if getattr(getattr(__main__, "__spec__", None), "name", None) is not None:
        return False
    main_file = getattr(__main__, "__file__", None)
    return main_file is not None and not os.path.isfile(main_file)


_RECURSION_LIMIT = 10_000


def _raise_recursion_limit() -> None:
    if sys.getrecursionlimit() < _RECURSION_LIMIT:
        sys.setrecursionlimit(_RECURSION_LIMIT)
