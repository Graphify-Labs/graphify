"""resolution — moved verbatim from graphify/extract.py."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable, cast
from pathlib import Path
from graphify.extractors.models import LanguageConfig, _JS_CACHE_BYPASS_SUFFIXES, _NamespaceExportFact, _StarExportFact, _SymbolAliasFact, _SymbolDeclarationFact, _SymbolExportFact, _SymbolImportFact, _SymbolResolutionFacts, _SymbolUseFact, _WORKSPACE_PACKAGE_CACHE  # noqa: E402,F401
from graphify.extractors.models import _TsCallableScopeFacts
from graphify.extractors.base import (  # noqa: F401
    _LANGUAGE_BUILTIN_GLOBALS,
    _PYTHON_BUILTIN_NAMES,
    _file_stem,
    _make_id,
    _read_source_bytes,
    _read_source_text,
    _read_text,
)
from graphify.extractors.python_scope import _python_param_names, _python_param_shadow_checker
from graphify.extractors.typescript_tags import _TS_TYPED_TAG_END_RE, mask_ts_tag_type_arguments
from graphify.ids import normalize_id
from graphify.rcfile import effective_suffix, get_language_overrides, set_language_overrides
import bisect
import functools
import hashlib
import json
import os
import re
import sys
from collections import deque


_TSCONFIG_ALIAS_CACHE: dict[str, dict[str, list[str]]] = {}

# compilerOptions.baseUrl per config path, as an absolute dir (#2153).
_TSCONFIG_BASEURL_CACHE: "dict[str, Path | None]" = {}

_WORKSPACE_MANIFEST_NAMES = ("pnpm-workspace.yaml", "package.json")

# Nearest package.json `imports` map (Node subpath imports), keyed by the
# resolved start directory. Same lifetime rule as _TSCONFIG_ALIAS_CACHE: no
# mtime component, so extract() clears it per run.
_PACKAGE_IMPORTS_CACHE: "dict[str, tuple[Path, dict] | None]" = {}

# Nearest tsconfig/jsconfig walk result per resolved start directory.
# Every JS/TS resolution asked the same question and each miss probed two names
# per ancestor; read-only for a run, cleared per extract().
_JS_CONFIG_DIR_CACHE: "dict[str, tuple[Path, Path] | None]" = {}

# Nearest pnpm/npm workspace root per resolved start directory, same
# lifetime as _JS_CONFIG_DIR_CACHE.
_WORKSPACE_ROOT_DIR_CACHE: "dict[str, Path | None]" = {}

# Go module (go.mod directory, module path) per source directory.
# The walk probes go.mod at every ancestor for every file; the answer depends
# only on the directory and the tree, so one probe per directory per run.
_GO_MODULE_DIR_CACHE: "dict[Path, tuple[Path | None, str | None]]" = {}

_JS_RESOLVE_EXTS = (".ts", ".tsx", ".mts", ".cts", ".svelte", ".ejs", ".js", ".jsx", ".mjs", ".cjs")

_JS_INDEX_FILES = ("index.ts", "index.tsx", "index.svelte", "index.ejs", "index.js", "index.jsx", "index.mjs")

def _declared_language_suffixes(target_exts: tuple[str, ...]) -> tuple[str, ...]:
    """Return declared literal suffixes for these languages in deterministic order."""
    # Mapping keys must be single suffixes, never relative path fragments.
    suffixes = [
        source_ext
        for source_ext, target_ext in get_language_overrides().items()
        if target_ext in target_exts
        and Path(f"x{source_ext}").suffix == source_ext
    ]
    return tuple(sorted(suffixes))


def _resolve_js_import_path(candidate: Path) -> Path:
    """Resolve a JS/TS/Svelte import target to a local file when it exists."""
    candidate = Path(os.path.normpath(candidate))
    try:
        if candidate.is_file():
            return candidate
    except OSError:
        return candidate

    # TS ESM convention: imports often spell .js/.jsx while source is .ts/.tsx.
    if candidate.suffix == ".js":
        for ts_candidate in (
            candidate.with_suffix(".ts"),
            candidate.with_suffix(".tsx"),
        ):
            if ts_candidate.is_file() and effective_suffix(ts_candidate) in _JS_CACHE_BYPASS_SUFFIXES:
                return ts_candidate
    elif candidate.suffix == ".jsx":
        tsx_candidate = candidate.with_suffix(".tsx")
        if tsx_candidate.is_file() and effective_suffix(tsx_candidate) in _JS_CACHE_BYPASS_SUFFIXES:
            return tsx_candidate

    declared_exts = _declared_language_suffixes(_JS_RESOLVE_EXTS)

    # Append extensions to the full filename, which covers extensionless imports,
    # multi-dot helpers, and Svelte 5 rune files like Foo.svelte.ts.
    # Native suffixes retain precedence over declared ones.
    for ext in _JS_RESOLVE_EXTS + declared_exts:
        with_ext = candidate.parent / f"{candidate.name}{ext}"
        if with_ext.is_file() and effective_suffix(with_ext) in _JS_CACHE_BYPASS_SUFFIXES:
            return with_ext

    # Only fall back to directory indexes after file candidates lose, native
    # index names before declared ones.
    if candidate.is_dir():
        for index_name in _JS_INDEX_FILES:
            index_candidate = candidate / index_name
            if index_candidate.is_file() and effective_suffix(index_candidate) in _JS_CACHE_BYPASS_SUFFIXES:
                return index_candidate
        for ext in declared_exts:
            index_candidate = candidate / f"index{ext}"
            if index_candidate.is_file():
                return index_candidate

    # Tried last so a path that resolves to an implementation keeps its target.
    declaration = candidate.parent / f"{candidate.name}.d.ts"
    if declaration.is_file() and effective_suffix(declaration) in _JS_CACHE_BYPASS_SUFFIXES:
        return declaration
    if candidate.is_dir():
        declaration_index = candidate / "index.d.ts"
        if declaration_index.is_file() and effective_suffix(declaration_index) in _JS_CACHE_BYPASS_SUFFIXES:
            return declaration_index

    return candidate

def _strip_jsonc(text: str) -> str:
    """Strip // line comments, /* */ block comments, and trailing commas from JSONC.

    Preserves string contents (including // and /* inside strings) by skipping over
    quoted spans first. Required for tsconfig.json files generated by SvelteKit,
    NestJS, Vite, T3, Astro, etc., which use JSONC by default (#700).
    """
    # Remove block and line comments while leaving string literals untouched.
    pattern = re.compile(
        r'"(?:\\.|[^"\\])*"'    # double-quoted string (with escapes)
        r"|/\*.*?\*/"           # /* block comment */
        r"|//[^\n]*",           # // line comment
        re.DOTALL,
    )

    def _replace(match: re.Match) -> str:
        token = match.group(0)
        if token.startswith('"'):
            return token
        return ""

    stripped = pattern.sub(_replace, text)
    # Remove trailing commas before } or ] (allowing whitespace between).
    stripped = re.sub(r",(\s*[}\]])", r"\1", stripped)
    return stripped

def _read_tsconfig_aliases(tsconfig: Path, base_dir: Path, seen: set) -> dict[str, list[str]]:
    """Recursively read path aliases from a tsconfig, following extends chains
    and `references` project links (the solution-file layout, #3745).

    Child config paths override parent. Circular extends/references are detected
    via seen set.
    npm package configs (e.g. @tsconfig/svelte) are skipped since they're not on disk.
    Handles JSONC (comments + trailing commas) which is the default tsconfig format
    for SvelteKit, NestJS, Vite, T3, Astro, etc. (#700).
    """
    if str(tsconfig) in seen:
        return {}
    seen.add(str(tsconfig))
    try:
        raw = tsconfig.read_text(encoding="utf-8")
    except Exception as e:
        print(f"  warning: could not read {tsconfig} ({type(e).__name__}: {e})", file=sys.stderr, flush=True)
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        try:
            data = json.loads(_strip_jsonc(raw))
        except json.JSONDecodeError as e:
            print(f"  warning: failed to parse {tsconfig} as JSON/JSONC ({e.msg} at line {e.lineno} col {e.colno})", file=sys.stderr, flush=True)
            return {}
    except Exception as e:
        print(f"  warning: failed to parse {tsconfig} ({type(e).__name__}: {e})", file=sys.stderr, flush=True)
        return {}

    if not isinstance(data, dict):
        return {}

    aliases: dict[str, list[str]] = {}
    # `extends` may be a string or, since TypeScript 5.0, an array of paths.
    # For an array, parents are processed in order with later entries
    # overriding earlier ones; the extending config (paths below) overrides
    # all parents. Without the list branch, an array `extends` raised
    # `AttributeError: 'list' object has no attribute 'startswith'`, which
    # _safe_extract turned into a skip of the whole file.
    extends = data.get("extends")
    if isinstance(extends, str):
        extends_list = [extends]
    elif isinstance(extends, list):
        extends_list = [e for e in extends if isinstance(e, str)]
    else:
        extends_list = []
    for ext in extends_list:
        # Skip scoped npm package configs (e.g. @tsconfig/svelte) — not on disk.
        if not ext or ext.startswith("@"):
            continue
        extended_path = _resolve_cached((base_dir / ext))
        if not extended_path.suffix:
            extended_path = extended_path.with_suffix(".json")
        if extended_path.exists():
            aliases.update(_read_tsconfig_aliases(extended_path, extended_path.parent, seen))

    # `references` — the solution-file / `tsc -b` layout (Vite, React, many
    # monorepos): the root tsconfig.json is a solution file (`"files": []` with
    # `references: [{path: ...}]`) that carries no `paths` of its own; every
    # compilerOptions.paths block lives in a referenced project config
    # (tsconfig.app.json, tsconfig.node.json, …). `extends` is not involved, so
    # without following references the walk-up finds the solution file, sees no
    # paths and no extends, and stops — every alias import then silently gets no
    # edge (#3745). Merge each referenced config like an additional parent (the
    # referencing config's own `paths` below still override), guarded by the same
    # `seen` set that already protects extends against cycles. A reference `path`
    # may name a directory (resolved to its tsconfig.json, per `tsc -b`) or a file.
    references = data.get("references")
    if isinstance(references, list):
        for ref in references:
            if not isinstance(ref, dict):
                continue
            ref_path = ref.get("path")
            if not isinstance(ref_path, str) or not ref_path:
                continue
            referenced = _resolve_cached(base_dir / ref_path)
            if referenced.is_dir():
                referenced = referenced / "tsconfig.json"
            elif not referenced.suffix:
                referenced = referenced.with_suffix(".json")
            if referenced.exists():
                aliases.update(_read_tsconfig_aliases(referenced, referenced.parent, seen))

    # tsconfig `paths` are resolved relative to `baseUrl` (itself relative to
    # the tsconfig's directory), not the tsconfig directory directly. Honoring
    # baseUrl is required for the common monorepo / NestJS layout where
    # baseUrl points at a subdirectory, e.g. baseUrl "./src" with
    # "@services/*": ["services/*"] must resolve to <dir>/src/services rather
    # than <dir>/services. Defaults to "." so configs without baseUrl (paths
    # relative to the tsconfig dir, the TS 4.1+ behavior) keep working.
    raw_co = data.get("compilerOptions")
    compiler_options = raw_co if isinstance(raw_co, dict) else {}
    raw_base_url = compiler_options.get("baseUrl")
    base_url = raw_base_url if isinstance(raw_base_url, str) and raw_base_url else "."
    paths_base = base_dir / base_url
    raw_paths = compiler_options.get("paths")
    paths = raw_paths if isinstance(raw_paths, dict) else {}
    for alias, targets in paths.items():
        if not isinstance(targets, list) or not targets:
            continue
        # Keep ALL targets in declared order — tsc tries each until one resolves
        # on disk. Discarding the fallbacks (#1531) misresolved/dropped imports
        # whose file lived at a non-first target. Preserve wildcard tokens in
        # both sides until the resolver substitutes the captured segment, then
        # normalizes the concrete path (#927). Empty/non-string entries are skipped.
        target_patterns = [
            str(paths_base / t)
            for t in targets
            if isinstance(t, str) and t
        ]
        if target_patterns:
            aliases[alias] = target_patterns

    return aliases

def _read_json_config(path: Path) -> "dict | None":
    """Parse a tsconfig/jsconfig as JSON, falling back to JSONC (#2153).

    Mirrors the read/parse handling in `_read_tsconfig_aliases`; returns None on
    any unreadable or unparseable file so a malformed config degrades to "no
    baseUrl" instead of raising.
    """
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for candidate in (raw, _strip_jsonc(raw)):
        try:
            data = json.loads(candidate)
        except Exception:
            continue
        return data if isinstance(data, dict) else None
    return None

def _find_js_config(start_dir: Path) -> "tuple[Path, Path] | None":
    """Nearest tsconfig.json/jsconfig.json walking up from start_dir.

    `jsconfig.json` is the plain-JS spelling of the same file (already indexed by
    json_config.py) and was never probed here, so a Rails/webpacker project that
    configures resolution in jsconfig.json got no aliases at all (#2153).
    tsconfig.json wins when both sit in one directory, matching tsc and editors,
    which consult jsconfig.json only when there is no tsconfig.json.

    Memoized per start directory. Every JS/TS file resolution
    asked this the same question, and each miss walks every ancestor probing two
    names: 166k ``exists()`` calls on a 1.8k-file Go+TS slice. The answer is a
    pure function of the directory and the tree, and extract() clears the memo
    per run so config edits in a long-lived watch/MCP process are still seen.
    """
    try:
        key = str(_resolve_cached(start_dir))
    except OSError:
        key = str(start_dir)
    if key in _JS_CONFIG_DIR_CACHE:
        return _JS_CONFIG_DIR_CACHE[key]
    current = Path(key)
    found: "tuple[Path, Path] | None" = None
    for candidate in [current, *current.parents]:
        for name in ("tsconfig.json", "jsconfig.json"):
            config = candidate / name
            if config.exists():
                found = (config, candidate)
                break
        if found is not None:
            break
    _JS_CONFIG_DIR_CACHE[key] = found
    return found

def _load_tsconfig_aliases(start_dir: Path) -> dict[str, list[str]]:
    """Walk up from start_dir to find tsconfig/jsconfig.json and return compilerOptions.paths aliases.

    Follows extends chains so SvelteKit/Nuxt/NestJS inherited aliases are included,
    and `references` so a Vite/`tsc -b` solution-file root reaches the per-project
    `paths` (#3745).
    Returns a dict mapping alias patterns to ordered resolved target patterns;
    wildcard tokens remain intact for substitution during resolution (#927).
    Result is cached by config path string. The cache has no mtime/content
    component, so extract() clears it per run (#2917); do not assume the entry
    survives a config edit within a long-lived process.
    """
    found = _find_js_config(start_dir)
    if found is None:
        return {}
    config, candidate = found
    key = str(config)
    if key not in _TSCONFIG_ALIAS_CACHE:
        _TSCONFIG_ALIAS_CACHE[key] = _read_tsconfig_aliases(config, candidate, seen=set())
    return _TSCONFIG_ALIAS_CACHE[key]

def _load_tsconfig_base_url(start_dir: Path) -> "Path | None":
    """`compilerOptions.baseUrl` of the nearest config, as an absolute directory.

    baseUrl was only ever used as the base that `paths` targets resolve against,
    so a config declaring baseUrl and NO paths yielded an empty alias map and
    every non-relative import went unresolved (#2153). Exposed separately so it
    can act as a resolution root of last resort, after all declared aliases miss.
    Returns None when no config declares baseUrl. Cached by config path with no
    mtime component, so extract() clears it per run (#2917).
    """
    found = _find_js_config(start_dir)
    if found is None:
        return None
    config, candidate = found
    key = str(config)
    if key not in _TSCONFIG_BASEURL_CACHE:
        base_url = None
        data = _read_json_config(config)
        if data is not None:
            raw_co = data.get("compilerOptions")
            raw_base = raw_co.get("baseUrl") if isinstance(raw_co, dict) else None
            if isinstance(raw_base, str) and raw_base:
                base_url = Path(os.path.normpath(candidate / raw_base))
        _TSCONFIG_BASEURL_CACHE[key] = base_url
    return _TSCONFIG_BASEURL_CACHE[key]

def _match_tsconfig_alias(raw: str, pattern: str) -> "tuple[tuple[int, int], str, bool] | None":
    """Return (specificity, captured text, is_wildcard) when pattern matches raw.

    Exact aliases win first. Wildcard aliases follow TypeScript's longest-prefix
    rule. The final branch preserves Graphify's existing support for treating a
    non-wildcard alias as a directory prefix, but only after real wildcard matches.
    """
    if "*" in pattern:
        if pattern.count("*") != 1:
            return None
        prefix, suffix = pattern.split("*", 1)
        if not raw.startswith(prefix) or not raw.endswith(suffix):
            return None
        end = len(raw) - len(suffix) if suffix else len(raw)
        if end < len(prefix):
            return None
        return (1, -len(prefix)), raw[len(prefix):end], True

    if raw == pattern:
        return (0, -len(pattern)), "", False

    prefix = pattern.rstrip("/")
    if prefix and raw.startswith(prefix + "/"):
        return (2, -len(prefix)), raw[len(prefix):].lstrip("/"), False
    return None

def _resolve_tsconfig_alias(raw: str, aliases: dict[str, list[str]],
                            base_url: "Path | None" = None) -> "Path | None":
    """Resolve `raw` against the most specific matching tsconfig alias pattern.

    Within that pattern, try targets in declared order and return the first whose
    candidate resolves to a real file. If none exist, return the first candidate
    so existing phantom/external-edge behavior stays unchanged.

    `base_url` is a resolution root of last resort, tried only when NO declared
    alias matches (#2153). It must not participate in the specificity contest:
    a bare `*` alias would score (1, 0) and so beat a declared non-wildcard
    directory-prefix alias at (2, -len), silently shadowing it and regressing
    #1269. Unlike the alias path this returns a candidate only when it is a real
    file on disk, so a genuine external package (`import React from 'react'`)
    still resolves to nothing instead of a fabricated <baseUrl>/react edge.
    """
    best: "tuple[tuple[int, int], str, bool, list[str]] | None" = None
    for pattern, targets in aliases.items():
        match = _match_tsconfig_alias(raw, pattern)
        if match is None:
            continue
        specificity, captured, is_wildcard = match
        if best is None or specificity < best[0]:
            best = specificity, captured, is_wildcard, targets

    if best is None:
        if base_url is not None:
            candidate = Path(os.path.normpath(base_url / raw))
            resolved = _resolve_js_import_path(candidate)
            try:
                if resolved.is_file():
                    return resolved
            except OSError:
                pass
        return None

    _, captured, is_wildcard, targets = best
    first = None
    for target in targets:
        if is_wildcard:
            # TypeScript substitutes only when the matched star is non-empty.
            substituted = target.replace("*", captured, 1) if captured else target
            cand = Path(os.path.normpath(substituted))
        else:
            cand = Path(target)
            if captured:
                cand = Path(os.path.normpath(cand / captured))
        resolved = _resolve_js_import_path(cand)
        try:
            if resolved.is_file():
                return resolved
        except OSError:
            pass
        if first is None:
            first = cand
    return first

def _find_workspace_root(start_dir: Path) -> Path | None:
    try:
        key = str(_resolve_cached(start_dir))
    except OSError:
        key = str(start_dir)
    if key in _WORKSPACE_ROOT_DIR_CACHE:
        return _WORKSPACE_ROOT_DIR_CACHE[key]
    current = Path(key)
    found: Path | None = None
    for candidate in [current, *current.parents]:
        if (candidate / "pnpm-workspace.yaml").exists():
            found = candidate
            break
        package_json = candidate / "package.json"
        if package_json.is_file():
            try:
                data = json.loads(package_json.read_text(encoding="utf-8"))
            except Exception:
                continue
            if "workspaces" in data:
                found = candidate
                break
    _WORKSPACE_ROOT_DIR_CACHE[key] = found
    return found

def _pnpm_workspace_globs(workspace_file: Path) -> list[str]:
    globs: list[str] = []
    in_packages = False
    for raw_line in workspace_file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("packages:"):
            in_packages = True
            continue
        if in_packages and line.startswith("-"):
            value = line[1:].strip()
            if value[:1] in ("'", '"'):
                # Quoted: the value ends at the closing quote, so a `# comment` after it is dropped.
                end = value.find(value[0], 1)
                if end < 0:
                    continue
                value = value[1:end].strip()
            else:
                # Unquoted: a `#` only starts a comment after whitespace.
                value = re.split(r"(?:^|\s)#", value, maxsplit=1)[0].strip()
            if value and not value.startswith("!"):
                globs.append(value)
            continue
        if in_packages and not raw_line.startswith((" ", "\t")):
            break
    return globs

def _workspace_globs(root: Path) -> list[str]:
    pnpm_workspace = root / "pnpm-workspace.yaml"
    if pnpm_workspace.exists():
        return _pnpm_workspace_globs(pnpm_workspace)

    package_json = root / "package.json"
    try:
        data = json.loads(package_json.read_text(encoding="utf-8"))
    except Exception:
        return []

    workspaces = data.get("workspaces")
    if isinstance(workspaces, list):
        return [item for item in workspaces if isinstance(item, str) and not item.startswith("!")]
    if isinstance(workspaces, dict):
        packages = workspaces.get("packages")
        if isinstance(packages, list):
            return [item for item in packages if isinstance(item, str) and not item.startswith("!")]
    return []

def _load_workspace_packages(start_dir: Path) -> dict[str, Path]:
    root = _find_workspace_root(start_dir)
    if root is None:
        return {}
    manifest_mtimes = tuple(
        (name, (root / name).stat().st_mtime_ns)
        for name in _WORKSPACE_MANIFEST_NAMES
        if (root / name).is_file()
    )
    key = str((root, manifest_mtimes))
    if key in _WORKSPACE_PACKAGE_CACHE:
        return _WORKSPACE_PACKAGE_CACHE[key]

    packages: dict[str, Path] = {}
    for pattern in _workspace_globs(root):
        try:
            package_dirs: list[Path] = [root] if pattern in (".", "./") else list(root.glob(pattern))
        except (ValueError, NotImplementedError) as e:
            print(f"  warning: skipped workspace glob {pattern!r} ({type(e).__name__}: {e})", file=sys.stderr, flush=True)
            continue
        for package_dir in package_dirs:
            manifest = package_dir / "package.json"
            if not manifest.is_file():
                continue
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except Exception:
                continue
            name = data.get("name")
            if isinstance(name, str) and name:
                packages[name] = package_dir
    _WORKSPACE_PACKAGE_CACHE[key] = packages
    return packages

# `types` is LAST. It is a declaration-only condition that normally points into
# `dist/`, which is build output and not part of the corpus, so letting it win
# creates an edge to a node that does not exist while the runtime target the
# source actually lives behind is skipped (#3487). This is the order #1308
# specified when the exports map was added; the tuple had `types` ahead of
# `require`/`default` instead.
_EXPORT_CONDITION_PRIORITY = (
    "source", "import", "module", "svelte", "require", "default", "types",
)

# Conditions a bundler opts into per platform. `react-native` is a custom
# condition, so it is honoured only for an importer that is itself native — a
# web importer resolves the same specifier through `default`, or the native file
# is attributed to code that never imports it (#3487).
_PLATFORM_EXPORT_CONDITIONS = {"native": ("react-native",)}

_PLATFORM_SUFFIXES = ("web", "native", "ios", "android")

# Whole-path-segment hints only: `apps/mobile/src` is native, `packages/web-utils`
# is not web, so segment-wide matching keeps this from firing on package names.
_PLATFORM_PATH_HINTS = (
    ("native", ("native", "mobile", "ios", "android", "react-native")),
    ("web", ("web", "browser", "desktop", "electron")),
)

def _importer_platform(start_dir: Path) -> str | None:
    """Best-effort platform of the importing file, from its directory path.

    Exports conditions and platform-suffixed files are chosen per importer
    (#3487), and `start_dir` is the importer's directory — the filename itself
    is not available at this point, so a platform-named segment is the signal.
    Returns None when nothing distinguishes the importer, which leaves every
    platform at the same priority afterwards."""
    for part in reversed(start_dir.parts):
        segment = part.lower()
        for platform, hints in _PLATFORM_PATH_HINTS:
            if segment in hints:
                return platform
    return None

def _platform_variants(candidate: Path, platform: str | None) -> list[Path]:
    """Platform-suffixed siblings of an `exports` target, importer's first.

    `"./controls/*": {"default": "./src/controls/*.tsx"}` names `BottomNav.tsx`,
    which does not exist — the real files are `BottomNav.web.tsx` and
    `BottomNav.native.tsx`, and a bundler finds them through its platform list.
    The importer's own platform wins; the rest stay in a fixed order so an
    ambiguous importer resolves deterministically rather than dropping the edge
    entirely (#3487)."""
    order = [p for p in (platform,) if p in _PLATFORM_SUFFIXES]
    order.extend(p for p in _PLATFORM_SUFFIXES if p not in order)
    return [
        candidate.parent / f"{candidate.stem}.{p}{candidate.suffix}"
        for p in order
    ]

def _resolve_export_targets(value: Any, platform: str | None = None) -> list[str]:
    """Every target an `exports` value offers, in preference order.

    Keeping the whole list rather than the first match lets a target that is
    not on disk fall through to the next condition instead of dropping the
    import: a package whose `import`/`default`/`types` split across `dist/` and
    `src/` still resolves to the one target that is real source (#3487).
    Only conditions in _EXPORT_CONDITION_PRIORITY are considered, plus the
    platform's own conditions when the importer has a platform."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        targets: list[str] = []
        for cond in (*_PLATFORM_EXPORT_CONDITIONS.get(platform or "", ()),
                     *_EXPORT_CONDITION_PRIORITY):
            v = value.get(cond)
            if isinstance(v, (str, dict)):
                targets.extend(_resolve_export_targets(v, platform))
        return targets
    return []

def _resolve_export_target(value: Any) -> str | None:
    """Resolve an `exports` map value (string or condition object) to a
    relative target string, honouring _EXPORT_CONDITION_PRIORITY for objects
    and recursing into nested condition objects."""
    targets = _resolve_export_targets(value)
    return targets[0] if targets else None

def _contained_in_package(resolved: Path, package_dir: Path) -> bool:
    """Guard against `exports` targets that escape the package directory
    (e.g. "./evil": "../../../etc/passwd"). Only accept paths that stay
    within package_dir after resolution."""
    try:
        return _resolve_cached(resolved).is_relative_to(_resolve_cached(package_dir))
    except ValueError:
        return False

def _exports_candidates(
    package_dir: Path,
    targets: list[str],
    platform: str | None,
) -> list[Path]:
    """Turn ordered `exports` targets into ordered on-disk candidates.

    Each target is followed by its platform-suffixed siblings, so a target that
    is absent falls through to the platform split next to it. Targets that
    escape the package directory are rejected (#1308 security guard)."""
    candidates: list[Path] = []
    for target in targets:
        candidate = package_dir / target
        if not _contained_in_package(candidate, package_dir):
            continue
        candidates.append(candidate)
        candidates.extend(_platform_variants(candidate, platform))
    return candidates

_BUILD_OUTPUT_SUFFIXES = (".d.ts", ".d.mts", ".d.cts", ".js", ".mjs", ".cjs")

def _with_source_twins(
    package_dir: Path, candidates: list[Path], *, root_entry: bool = False
) -> list[Path]:
    """Follow `exports` that point only into build output back to the source.

    `"exports": {".": {"import": "./dist/index.js"}}` never names `src/`, and
    `dist/` is usually ignored and outside the corpus, so the import either
    became an external stub or did not resolve at all (#4485). Append each
    build-output target's source twin (`dist/sub.js` -> `src/sub`) and, for the
    root entry, `src/index` / `index` as the `main` path already does (#3834).
    They go last: _resolve_workspace_import prefers a file outside build output,
    so the source wins when it exists and the build file stays the fallback."""
    extra: list[Path] = []
    for candidate in candidates:
        try:
            rel = candidate.relative_to(package_dir)
        except ValueError:
            continue
        if len(rel.parts) < 2 or not _is_build_output_dir(rel.parts[0]):
            continue
        name = rel.name
        for suffix in _BUILD_OUTPUT_SUFFIXES:
            if name.endswith(suffix):
                name = name[: -len(suffix)]
                break
        inner = rel.parts[1:-1]
        # tsc without `rootDir` keeps the `src/` level (`dist/src/sub.js`),
        # so dropping only the build dir gave `src/src/sub` (#5956).
        if inner and inner[0] == "src":
            inner = inner[1:]
        extra.append(package_dir / "src" / Path(*inner) / name)
    if root_entry:
        extra += [package_dir / "src/index", package_dir / "index"]
    return candidates + [path for path in dict.fromkeys(extra) if path not in candidates]

def _package_entry_candidates(
    package_dir: Path,
    subpath: str,
    platform: str | None = None,
) -> list[Path]:
    manifest = package_dir / "package.json"
    manifest_data: dict[str, Any] = {}
    try:
        manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
    except Exception:
        pass

    if subpath:
        # Consult the package's `exports` subpath map before the bare-path
        # fallback (#1308): "./browser" -> conditions -> file, plus single
        # wildcard "./*" patterns. Every matching condition is kept in
        # preference order, so one whose target is not on disk does not take
        # the whole import down with it (#3487). Targets that escape the
        # package dir are rejected; resolution then falls through to the bare
        # path.
        exports = manifest_data.get("exports")
        if isinstance(exports, dict):
            subpath_key = "./" + subpath
            targets = _resolve_export_targets(exports.get(subpath_key), platform)
            if targets:
                candidates = _exports_candidates(package_dir, targets, platform)
                if candidates:
                    return _with_source_twins(package_dir, candidates)
            else:
                for pattern, pattern_value in exports.items():
                    if "*" in pattern and pattern.count("*") == 1:
                        prefix, suffix = pattern.split("*", 1)
                        if (subpath_key.startswith(prefix)
                                and (not suffix or subpath_key.endswith(suffix))):
                            matched = subpath_key[len(prefix):len(subpath_key) - len(suffix) if suffix else None]
                            wildcard_targets = [
                                resolved.replace("*", matched)
                                for resolved in _resolve_export_targets(pattern_value, platform)
                                if "*" in resolved
                            ]
                            if wildcard_targets:
                                candidates = _exports_candidates(
                                    package_dir, wildcard_targets, platform
                                )
                                if candidates:
                                    return _with_source_twins(package_dir, candidates)
        return [package_dir / subpath]

    exports = manifest_data.get("exports")
    if isinstance(exports, str):
        return _with_source_twins(package_dir, [package_dir / exports], root_entry=True)
    if isinstance(exports, dict):
        dot_targets = _resolve_export_targets(exports.get("."), platform)
        if dot_targets:
            return _with_source_twins(
                package_dir,
                _exports_candidates(package_dir, dot_targets, platform),
                root_entry=True,
            )

    candidates: list[Path] = []
    for key in ("svelte", "module", "main", "types"):
        value = manifest_data.get(key)
        if isinstance(value, str):
            candidates.append(package_dir / value)
    candidates.append(package_dir / "src/index")
    candidates.append(package_dir / "index")
    return candidates

_BUILD_OUTPUT_DIRS = frozenset({"dist", "build", "target", "out", "dist-protected"})


def _is_build_output_dir(name: str) -> bool:
    """True for a build-output folder name, including a dot-prefixed one.

    Some workspaces build into `.build/` or `.dist/` so the output hides next
    to the source (#5956). Without this the built file counted as source and
    beat `src/`, so cross-package calls ended at a file outside the corpus."""
    return name in _BUILD_OUTPUT_DIRS or (
        name.startswith(".") and name[1:] in _BUILD_OUTPUT_DIRS
    )

def _is_build_output_path(path: Path, package_dir: Path) -> bool:
    """True if path points into a known build-output directory within package_dir."""
    try:
        rel = _resolve_cached(path).relative_to(_resolve_cached(package_dir))
        return bool(rel.parts and _is_build_output_dir(rel.parts[0]))
    except ValueError:
        return False

def _resolve_workspace_import(raw: str, start_dir: Path) -> Path | None:
    packages = _load_workspace_packages(start_dir)
    platform = _importer_platform(start_dir)
    for package_name, package_dir in packages.items():
        if raw == package_name:
            subpath = ""
        elif raw.startswith(package_name + "/"):
            subpath = raw[len(package_name) + 1:]
        else:
            continue
        build_fallback: Path | None = None
        declaration_fallback: Path | None = None
        for candidate in _package_entry_candidates(package_dir, subpath, platform):
            resolved = _resolve_js_import_path(candidate)
            if resolved.is_file():
                # A declaration the entry did not name yields to source or build output.
                if resolved != candidate and resolved.name.endswith(".d.ts"):
                    if declaration_fallback is None:
                        declaration_fallback = resolved
                    continue
                if _is_build_output_path(resolved, package_dir):
                    if build_fallback is None:
                        build_fallback = resolved
                else:
                    return resolved
        if build_fallback is not None or declaration_fallback is not None:
            return build_fallback or declaration_fallback
    return None

def _find_js_project_anchor(start_dir: Path) -> Path:
    """Discover the project root anchor for unmapped JS/TS convention aliases (#3357).

    Walks upward from start_dir looking for:
    1. Nearest directory containing package.json or pnpm-workspace.yaml
    2. Nearest directory containing a VCS marker (_find_vcs_root)
    3. Fallback: start_dir itself
    """
    from graphify.detect import _find_vcs_root

    current = _resolve_cached(start_dir)
    home = Path.home()

    for candidate in [current, *current.parents]:
        if candidate == home:
            break
        if (candidate / "package.json").is_file() or (candidate / "pnpm-workspace.yaml").is_file():
            return candidate

    vcs_root = _find_vcs_root(start_dir)
    if vcs_root is not None:
        return vcs_root

    return current


def _load_package_imports(start_dir: Path) -> "tuple[Path, dict] | None":
    """Nearest package.json `imports` map walking up from start_dir.

    Node subpath imports (https://nodejs.org/api/packages.html#subpath-imports):
    keys start with `#`, values are relative targets or condition objects, and
    the map applies to every file inside that package. AdonisJS 6 scaffolds
    `"#services/*": "./app/services/*.js"` and imports through it everywhere;
    without this map ~90% of an Adonis app's imports resolved to nothing and
    `affected` saw only the handful of files using relative paths. Unlike
    tsconfig `paths`, a nested tsconfig (e.g. `inertia/tsconfig.json`) cannot
    shadow it, which matches how Node and tsc actually resolve these.

    Returns (package_dir, imports) or None. The nearest package.json wins even
    when it has no `imports` (Node never walks past the enclosing package).
    """
    current = _resolve_cached(start_dir)
    key = str(current)
    if key in _PACKAGE_IMPORTS_CACHE:
        return _PACKAGE_IMPORTS_CACHE[key]
    result: "tuple[Path, dict] | None" = None
    for candidate in [current, *current.parents]:
        manifest = candidate / "package.json"
        if manifest.is_file():
            data = _read_json_config(manifest)
            imports = data.get("imports") if isinstance(data, dict) else None
            if isinstance(imports, dict) and imports:
                result = (candidate, imports)
            break
    _PACKAGE_IMPORTS_CACHE[key] = result
    return result

def _match_subpath_import(raw: str, pattern: str) -> "tuple[int, str, bool] | None":
    """Node semantics for an `imports` key: exact match, or a single `*` wildcard.

    Stricter than _match_tsconfig_alias on purpose: `#utils` must NOT match
    `#utils/x` (Node treats a non-wildcard key as an exact specifier). Returns
    (specificity, captured, is_wildcard); lower specificity wins, longest
    literal prefix first among wildcards, mirroring Node's pattern ranking.
    """
    if "*" in pattern:
        if pattern.count("*") != 1:
            return None
        prefix, suffix = pattern.split("*", 1)
        if not raw.startswith(prefix) or not raw.endswith(suffix):
            return None
        end = len(raw) - len(suffix) if suffix else len(raw)
        if end < len(prefix):
            return None
        return -len(prefix), raw[len(prefix):end], True
    if raw == pattern:
        return -(len(pattern) + 1_000_000), "", False
    return None

def _resolve_package_import(raw: str, start_dir: Path) -> "Path | None":
    """Resolve a `#subpath` specifier through package.json `imports` to a local file.

    Only local targets (`./…`) are followed: a value naming an external package
    (`"#dep": "dep-node-native"`) is a third-party dependency and must keep the
    existing external-reference behavior in _resolve_js_import_target.
    """
    if not raw.startswith("#"):
        return None
    loaded = _load_package_imports(start_dir)
    if loaded is None:
        return None
    package_dir, imports = loaded
    best: "tuple[int, str, bool, object] | None" = None
    for pattern, value in imports.items():
        if not isinstance(pattern, str) or not pattern.startswith("#"):
            continue
        match = _match_subpath_import(raw, pattern)
        if match is None:
            continue
        specificity, captured, is_wildcard = match
        if best is None or specificity < best[0]:
            best = (specificity, captured, is_wildcard, value)
    if best is None:
        return None
    _, captured, is_wildcard, value = best
    target = _resolve_export_target(value)
    if not isinstance(target, str) or not target.startswith("./"):
        return None
    if is_wildcard:
        target = target.replace("*", captured, 1) if captured else target
    candidate = Path(os.path.normpath(package_dir / target))
    resolved = _resolve_js_import_path(candidate)
    return resolved if resolved.is_file() else None

def _resolve_js_module_path(raw: str | Path, start_dir: Path | None = None) -> Path | None:
    """Resolve a JS/TS module path or specifier to a local source file.

    With a Path argument this preserves the path-based helper API used by
    import-extension tests. With a string plus start_dir it resolves JS/TS
    module specifiers including relative paths, tsconfig aliases, and workspace
    packages.
    """
    if isinstance(raw, Path):
        return _resolve_js_import_path(raw)
    if start_dir is None:
        return _resolve_js_import_path(Path(raw))
    if raw.startswith("."):
        # Strip ?query / #fragment before resolving, as bundlers do (#4860).
        specifier = raw.split("#", 1)[0].split("?", 1)[0]
        return _resolve_js_import_path(start_dir / specifier)

    aliases = _load_tsconfig_aliases(start_dir)
    hit = _resolve_tsconfig_alias(raw, aliases,
                                  base_url=_load_tsconfig_base_url(start_dir))
    # A matching alias whose targets all miss on disk yields a phantom
    # candidate. tsc then falls back to normal module resolution, so keep
    # the phantom only as a last resort and let package imports and workspace
    # packages resolve first: a catch-all `"*": ["./*"]` alias must not cut an
    # app off from its workspace packages (#5714).
    alias_fallback: Path | None = None
    if hit is not None:
        alias_path = _resolve_js_import_path(hit)
        try:
            if alias_path.is_file():
                return alias_path
        except OSError:
            pass
        alias_fallback = alias_path

    # Node subpath imports (`#services/foo` via package.json `imports`). Tried
    # after tsconfig `paths` so an explicit alias keeps precedence (#1269).
    if raw.startswith("#"):
        hit = _resolve_package_import(raw, start_dir)
        if hit is not None:
            return hit

    workspace_hit = _resolve_workspace_import(raw, start_dir)
    if workspace_hit is not None:
        return workspace_hit

    if alias_fallback is not None:
        return alias_fallback

    # Unmapped `@/` project-root convention fallback (#3357).
    # Active ONLY when NO tsconfig.json or jsconfig.json exists anywhere in the upward tree.
    if raw.startswith("@/") and _find_js_config(start_dir) is None:
        subpath = raw[2:]
        if subpath:
            anchor = _find_js_project_anchor(start_dir)
            if (anchor / "src").is_dir():
                cand = _resolve_js_import_path(anchor / "src" / subpath)
                if cand.is_file():
                    return cand
            cand = _resolve_js_import_path(anchor / subpath)
            if cand.is_file():
                return cand

    return None

def _resolve_js_import_target(raw: str, str_path: str) -> "tuple[str, Path | None] | None":
    """Resolve a JS/TS import path string to (target_nid, resolved_path).

    Handles relative paths, tsconfig path aliases, workspace packages, and
    bare/scoped imports.
    Returns None if `raw` is empty.
    """
    if not raw:
        return None
    resolved_path = _resolve_js_module_path(raw, Path(str_path).parent)
    if resolved_path is not None:
        return _make_id(str(resolved_path)), resolved_path
    module_name = raw.split("/")[-1]
    if not module_name:
        return None
    # Unresolved: relative/absolute, tsconfig-alias and workspace resolution have
    # all run and failed, so this is an external package (or a dangling local
    # path). Namespace the id with the "ref" prefix — the J-4 convention already
    # used for tsconfig `extends`/`$ref` externals — so it can NEVER collapse to
    # the same _make_id as a local file/symbol node. Without it, the bare
    # last-segment id (e.g. "tailwindcss/colors" -> "colors") collides with any
    # unrelated local file of that stem via build.py's pre-migration alias index,
    # producing a confident (EXTRACTED) cross-language phantom imports_from edge
    # (#1638). The ref-namespaced target has no node, so build drops it as an
    # external reference — the correct outcome for a third-party import.
    #
    # Namespace on the PACKAGE root, not the raw specifier (#3595): a package
    # subpath import ("next/image") named the whole specifier, so it minted
    # "ref:next/image" while package.json's own dependency node for the same
    # package is "ref:next" (json_config.py keys that node off the bare
    # dependency name). The two could never match, so every subpath import
    # dangled even though the bare package import resolved fine. A scoped
    # package's root is its first two segments ("@scope/pkg"); anything else
    # is its first segment alone.
    if raw.startswith("@"):
        package_root = "/".join(raw.split("/")[:2])
    else:
        package_root = raw.split("/")[0]
    return _make_id("ref", package_root), None

def _resolve_c_include_path(raw: str, str_path: str) -> "Path | None":
    """Resolve a quoted #include path to a real file on disk.

    Searches relative to the including file's directory. Returns None for
    system headers (<...>) or paths that don't exist on disk.
    """
    if not raw:
        return None
    candidate = _resolve_cached((Path(str_path).parent / raw))
    if candidate.is_file():
        return candidate
    return None

def _resolve_lua_import_target(raw_module: str, str_path: str) -> str:
    """Resolve a Lua require() module name to a node id.

    Lua module names use dots as path separators: `require("pkg.b")` looks for
    `pkg/b.lua` (or `pkg/b/init.lua`) relative to a package root. We probe the
    importing file's directory and walk upward looking for a matching file on
    disk; if found, the returned id matches the file node id `_extract_generic`
    assigns to that file (`_make_id(str(path))`), so the edge lands on a real
    node. When nothing matches, fall back to `_make_id` of the full dotted
    module name so cross-file resolution can still complete via the symbol
    resolution pass instead of dropping the edge entirely (#1075).
    """
    if not raw_module:
        return ""
    rel = raw_module.replace(".", "/")
    try:
        start_dir = Path(str_path).parent
    except Exception:
        start_dir = None
    if start_dir is not None:
        probe = start_dir
        # Walk up a few levels so requires from nested files still resolve when
        # the package root is above the importing file.
        for _ in range(6):
            for suffix in (".lua", ".luau"):
                cand = probe / f"{rel}{suffix}"
                if cand.is_file():
                    return _make_id(str(cand))
            for suffix in (".lua", ".luau"):
                cand = probe / rel / f"init{suffix}"
                if cand.is_file():
                    return _make_id(str(cand))
            if probe.parent == probe:
                break
            probe = probe.parent
    return _make_id(raw_module)

_VUE_SCRIPT_RE = re.compile(
    r"""(<script\b(?:"[^"]*"|'[^']*'|[^>"'])*>)([\s\S]*?)(</script\s*>)""",
    re.IGNORECASE,
)

_VUE_SCRIPT_LANG_RE = re.compile(
    r"""\blang\s*=\s*['"]?([A-Za-z]+)['"]?""", re.IGNORECASE
)

def _vue_mask_non_script(src: str) -> tuple[str, str | None]:
    """Blank everything outside ``<script>`` bodies, keeping ``\\r``/``\\n``.

    Replaces template/style/tags with spaces so a JS/TS grammar sees only the
    script, while preserved newlines keep line numbers accurate. Returns
    ``(masked_source, lang)``; ``lang`` is the first block's declared ``lang``.
    """
    def _blank(s: str) -> str:
        return re.sub(r"[^\r\n]", " ", s)

    out: list[str] = []
    pos = 0
    lang: str | None = None
    for m in _VUE_SCRIPT_RE.finditer(src):
        out.append(_blank(src[pos:m.start()]))  # markup/style before this block
        out.append(_blank(m.group(1)))           # <script …> open tag
        out.append(m.group(2))                   # script body, verbatim
        out.append(_blank(m.group(3)))           # </script> close tag
        pos = m.end()
        if lang is None:
            lang_m = _VUE_SCRIPT_LANG_RE.search(m.group(1))
            if lang_m:
                lang = lang_m.group(1).lower()
    out.append(_blank(src[pos:]))
    return "".join(out), lang


_HTML_SCRIPT_TAG_RE = re.compile(
    r"<script\b((?:\"[^\"]*\"|'[^']*'|[^>\"'])*)>([\s\S]*?)</script\s*>",
    re.IGNORECASE,
)
_NON_JS_SCRIPT_TYPE_RE = re.compile(
    r"""\btype\s*=\s*["']?(?!module\b|text/javascript\b|application/javascript\b)""",
    re.IGNORECASE,
)


def _svelte_mask_non_script(src: str) -> tuple[str, str | None]:
    """Blank everything in a ``.svelte`` file except JS ``<script>`` bodies.

    Every character outside those bodies becomes a space (``\\r``/``\\n`` are
    kept), so AST locations match the original file. Scripts with a non-JS
    ``type`` (``application/ld+json`` and the like) are blanked too: their
    bodies are not statements and would only add parse errors. Returns
    ``(masked_source, lang)``; ``lang`` is the first JS block's declared
    ``lang``. Mirrors :func:`_astro_mask_non_script`.
    """
    chars = [c if c in "\r\n" else " " for c in src]
    lang: str | None = None
    for m in _HTML_SCRIPT_TAG_RE.finditer(src):
        if _NON_JS_SCRIPT_TYPE_RE.search(m.group(1)):
            continue
        start, end = m.start(2), m.end(2)
        chars[start:end] = src[start:end]
        # Terminate the region in place of the closing `</script`, so two scripts
        # on one line don't run together. U+2028 is a JS line terminator, so it
        # ends a trailing `//` comment that would otherwise swallow the next
        # block; the `;` after it then ends the statement (inside the comment it
        # would be inert). U+2028 is not a newline, so line numbers hold, and its
        # 3 UTF-8 bytes replace 3 ASCII ones, so byte offsets do too.
        chars[end:end + 4] = ["\u2028", ";", "", ""]
        if lang is None:
            lang_m = _VUE_SCRIPT_LANG_RE.search(m.group(1))
            if lang_m:
                lang = lang_m.group(1).lower()
    return "".join(chars), lang


from graphify.paths import (  # noqa: E402,F401  (re-exported; one memo for every phase)
    _cached_realpath,
    _is_absolute_path_str,
    _memo_cwd,
    resolve_cached as _resolve_cached,
)


@functools.lru_cache(maxsize=65536)
def _cached_source_key(source_file: str, root_str: str, _cwd: str) -> str:
    """Resolve-and-relativize one source path, memoized (#perf).

    ``_resolve_cached(Path)`` walks the path through ``nt._getfinalpathname`` /
    ``readlink`` syscalls, and ``_disambiguate_colliding_node_ids`` calls
    ``_source_key`` once per node, per edge endpoint and per raw_call — tens
    of thousands of calls for a few hundred distinct ``source_file`` strings.
    On a 364-file corpus this pass alone spent 15s (34% of a sequential
    extract) re-resolving the same strings. ``_cwd`` is part of the key
    because a relative ``source_file`` resolves against the current working
    directory, so a chdir between calls must miss the cache rather than
    replay a stale resolution.
    """
    source_path = Path(source_file)
    try:
        return str(_resolve_cached(source_path).relative_to(root_str))
    except Exception:
        return str(source_path)


def _source_key(source_file: str, root: Path) -> str:
    if not source_file:
        return ""
    return _cached_source_key(source_file, str(root), _memo_cwd(source_file))

def _node_disambiguation_source_key(node: dict, root: Path) -> str:
    source_file = str(node.get("source_file", ""))
    if source_file:
        return _source_key(source_file, root)
    return _source_key(str(node.get("origin_file", "")), root)

def _retarget_imports_to_context_file_nodes(
    nodes: list[dict],
    edges: list[dict],
    root: Path,
    context_nodes: "list[dict] | None",
) -> None:
    """Point imports of out-of-batch files at those files' persisted file-node ids.

    Only edges carrying the transient ``target_file`` stamp are touched, and
    only when the stamped file has no node in this batch and exactly one
    persisted file node, so nothing is guessed.
    """
    if not context_nodes:
        return
    from graphify.build import _is_file_node_label

    batch_sources = {_node_disambiguation_source_key(node, root) for node in nodes}
    file_ids: dict[str, set[str]] = {}
    for node in context_nodes:
        source = str(node.get("source_file") or "")
        nid = node.get("id")
        if not isinstance(nid, str) or not _is_file_node_label(node.get("label"), source):
            continue
        key = _source_key(str(root / source), root)
        if key and key not in batch_sources:
            file_ids.setdefault(key, set()).add(nid)
    if not file_ids:
        return
    from graphify.extract import _file_node_id

    for edge in edges:
        target_file = edge.get("target_file")
        if not target_file or edge.get("relation") not in ("imports", "imports_from", "re_exports", "references"):
            continue
        key = _source_key(str(target_file), root)
        ids = file_ids.get(key)
        if not ids or len(ids) != 1:
            continue
        # Only the file-level edge: a symbol import (`import { a } from
        # './index'`) carries the same stamp but targets the symbol.
        if edge.get("target") == _file_node_id(Path(key)):
            edge["target"] = next(iter(ids))


def _disambiguate_colliding_node_ids(
    nodes: list[dict],
    edges: list[dict],
    raw_calls: list[dict],
    root: Path,
    context_nodes: "list[dict] | None" = None,
    context_stub_ids: "Iterable[str] | None" = None,
) -> None:
    """Rewrite only colliding node IDs, using source path as the disambiguator.

    Module anchor nodes (#1327) are exempt: ``import CoreKit`` from three files
    yields three ``type=module`` nodes with the same id but different
    source_files. Those are the *same* module, not distinct same-named symbols,
    so they must collapse to one shared node — disambiguating them by path would
    scatter a single module across N file-qualified duplicates.

    ``context_nodes`` are the persisted nodes of files an incremental run does
    not re-extract. A full build salts ``foo.h``'s file node to ``foo_h_foo``
    because ``foo.c`` also yields ``foo``; when only an includer is
    re-extracted, neither file is in this batch, so nothing collides here and
    the include would stay on the bare ``foo`` a full build never uses. An
    import edge whose stamped target file is outside the batch therefore takes
    the id that file's file node already has.

    ``context_stub_ids`` are the bare ids of sourceless stubs such a file holds
    salted (``b_swift_int`` for a type ``Int`` two files reference). A batch
    stub with one of these ids collides with it just as it would in a full
    build, so it is salted with its own path even when it is alone in the batch.
    """
    _retarget_imports_to_context_file_nodes(nodes, edges, root, context_nodes)
    by_id: dict[str, list[dict]] = {}
    # Files whose copy of a node an earlier merge folded into it (Go, #5304). Their
    # edges still name the shared pre-salt id keyed by their OWN path, so they must
    # follow the node they were folded into. Transient: always consumed here.
    folded_files: dict[int, list[str]] = {}
    for node in nodes:
        folded = node.pop("_go_folded_files", None)
        if folded:
            folded_files[id(node)] = folded
        if node.get("type") in ("module", "namespace"):
            continue
        nid = node.get("id")
        if isinstance(nid, str) and nid:
            by_id.setdefault(nid, []).append(node)

    remap: dict[tuple[str, str], str] = {}
    ambiguous_ids: set[str] = set()
    taken_stub_ids = frozenset(context_stub_ids or ())
    for old_id, group in by_id.items():
        source_keys = {_node_disambiguation_source_key(node, root) for node in group}
        if len(group) < 2 or len(source_keys) < 2:
            # Alone in this batch, but a file outside it holds the same stub.
            if old_id not in taken_stub_ids or any(n.get("source_file") for n in group):
                continue
        ambiguous_ids.add(old_id)
        # Salt the colliding id with the *path* it came from. The naive salt is
        # ``_make_id(source_key, old_id)`` — source_key is the raw repo-relative
        # path. But _make_id collapses every separator, so two DISTINCT paths
        # whose only difference is a separator-vs-inner-punctuation swap
        # (``a/b/c.md`` vs ``a.b/c.md``, ``foo/bar_baz.md`` vs ``foo_bar/baz.md``)
        # normalize to the SAME salted id and still collide (#1522 — the residual
        # of #1504 the 0.9.0 full-path stem didn't reach). When that happens,
        # append a short stable hash of the *raw* source_key, which IS injective
        # over distinct paths, so the colliders separate. Computed in code from
        # source_file (never trusted from the LLM), so AST↔semantic parity holds.
        naive: dict[str, str] = {}  # source_key -> _make_id(source_key, old_id)
        for source_key in source_keys:
            if source_key:
                naive[source_key] = _make_id(source_key, old_id)
        # source_keys that, after normalization, are not unique among themselves.
        seen: dict[str, int] = {}
        for nid in naive.values():
            seen[nid] = seen.get(nid, 0) + 1
        needs_hash = {sk for sk, nid in naive.items() if seen.get(nid, 0) > 1}
        for node in group:
            source_key = _node_disambiguation_source_key(node, root)
            if not source_key:
                continue
            if source_key in needs_hash:
                salt = hashlib.sha1(source_key.encode("utf-8")).hexdigest()[:6]
                new_id = _make_id(source_key, old_id, salt)
            else:
                new_id = naive.get(source_key) or _make_id(source_key, old_id)
            remap[(old_id, source_key)] = new_id
            if new_id != old_id:
                node["id"] = new_id
        for node in group:
            for folded_file in folded_files.get(id(node), ()):
                folded_key = _source_key(folded_file, root)
                if folded_key and folded_key not in source_keys:
                    remap.setdefault((old_id, folded_key), node["id"])

    if not remap:
        # No colliding ids to salt apart, but the transient `target_file` hint an
        # importer stamps on every resolved import (#1814) still has to be dropped
        # here — this early exit skips the edge loop below, so without it a
        # non-colliding import would carry its absolute path into graph.json.
        for edge in edges:
            edge.pop("target_file", None)
        return

    unambiguous_remaps: dict[str, str] = {}
    for old_id, group in by_id.items():
        if old_id in ambiguous_ids:
            continue
        candidates = {
            node["id"] for node in group
            if isinstance(node.get("id"), str) and node["id"] != old_id
        }
        if len(candidates) == 1:
            unambiguous_remaps[old_id] = next(iter(candidates))

    # #1475: an unhinted native include targets the header variant, even
    # when its own implementation file has the same original ID.
    from graphify.extract import _lang_family

    header_suffixes = {".h", ".hpp", ".hh", ".hxx"}
    header_remaps: dict[str, str] = {}
    file_remaps: dict[tuple[str, str], set[str]] = {}
    for old_id in ambiguous_ids:
        for node in by_id[old_id]:
            source = _node_disambiguation_source_key(node, root)
            new_id = remap.get((old_id, source))
            if not source or not new_id:
                continue
            if Path(source).suffix.lower() in header_suffixes:
                header_remaps.setdefault(old_id, new_id)
            family = _lang_family(source)
            if family and node.get("label") == Path(source).name:
                file_remaps.setdefault((old_id, family), set()).add(new_id)

    for edge in edges:
        edge_source_key = _source_key(str(edge.get("source_file", "")), root)
        source_key = (edge.get("source", ""), edge_source_key)
        # An import/re-export edge's target is a FILE node that can collapse with a
        # same-basename cross-extension sibling (foo.ts vs foo.mjs, #1814). Keying
        # its target salt by the IMPORTER's own source_file mis-points it back at the
        # importer's variant (a self-loop). When the emitter stamped the resolved
        # target file, key the target salt by THAT file so the salt lands on the
        # correct sibling. Generalizes the #1475 C/ObjC header carve-out (below) to
        # every language and to re_exports. `pop` it as we consume it: this is the
        # hint's only reader, and its absolute path must not persist into graph.json.
        target_file = edge.pop("target_file", None)
        if target_file and edge.get("relation") in ("imports", "imports_from", "re_exports", "references"):
            target_edge_key = _source_key(str(target_file), root)
        else:
            target_edge_key = edge_source_key
        target_key = (edge.get("target", ""), target_edge_key)
        if source_key in remap:
            edge["source"] = remap[source_key]
        elif edge.get("source") in unambiguous_remaps:
            edge["source"] = unambiguous_remaps[str(edge["source"])]
        target = str(edge.get("target", ""))
        if (not target_file and target in header_remaps
                and edge.get("relation") in ("imports", "imports_from")):
            family = _lang_family(edge_source_key)
            if family == "native" or effective_suffix(edge_source_key) in header_suffixes:
                edge["target"] = header_remaps[target]
            elif family:
                candidates = file_remaps.get((target, family), set())
                if len(candidates) == 1:
                    edge["target"] = next(iter(candidates))
        elif target_key in remap:
            edge["target"] = remap[target_key]
        elif edge.get("target") in unambiguous_remaps:
            edge["target"] = unambiguous_remaps[str(edge["target"])]

    for raw_call in raw_calls:
        call_source_key = _source_key(str(raw_call.get("source_file", "")), root)
        caller_key = (raw_call.get("caller_nid", ""), call_source_key)
        if caller_key in remap:
            raw_call["caller_nid"] = remap[caller_key]
        elif raw_call.get("caller_nid") in unambiguous_remaps:
            raw_call["caller_nid"] = unambiguous_remaps[str(raw_call["caller_nid"])]
        if raw_call.get("evidence_owner"):
            eo_key = (raw_call.get("evidence_owner", ""), call_source_key)
            if eo_key in remap:
                raw_call["evidence_owner"] = remap[eo_key]
            elif raw_call.get("evidence_owner") in unambiguous_remaps:
                raw_call["evidence_owner"] = unambiguous_remaps[str(raw_call["evidence_owner"])]

def _is_type_like_definition(node: dict) -> bool:
    # An anonymous class owns its methods, but its label names the base type.
    if node.get("type") == "namespace" or node.get("_java_anonymous"):
        return False
    label = str(node.get("label", "")).strip()
    if not label:
        return False
    if label.endswith(")") or label.startswith("."):
        return False
    # A dotted label names a namespace or module in most languages, but a SQL
    # table is `schema.name`: it is a type-like definition a reference can bind to.
    if "." in label and not str(node.get("source_file", "")).lower().endswith(".sql"):
        return False
    return node.get("file_type") == "code"

def _js_source_path(source_file: str, root: Path) -> Path | None:
    if not source_file:
        return None
    path = Path(source_file)
    if not _is_absolute_path_str(source_file):
        path = root / path
    try:
        return _resolve_cached(path)
    except Exception:
        return path

def _apply_symbol_resolution_facts(
    paths: list[Path],
    nodes: list[dict],
    edges: list[dict],
    root: Path,
    facts: _SymbolResolutionFacts,
    resolution_context_nodes: list[dict] | None = None,
    raw_calls: list[dict] | None = None,
) -> None:
    """Apply language-provided import/export/use facts to graph edges."""
    if not (
        facts.declarations
        or facts.imports
        or facts.aliases
        or facts.exports
        or facts.star_exports
        or facts.namespace_exports
        or facts.uses
        or facts.module_imports
    ):
        for edge in edges:
            edge.pop("_require_imported_name", None)
            edge.pop("_require_target_file", None)
        return

    # Every node, edge and new edge maps its source_file to a resolved path. A
    # corpus has far fewer files than nodes and edges, so resolve each string once.
    js_source_path = functools.cache(functools.partial(_js_source_path, root=root))

    path_by_resolved: dict[Path, Path] = {}
    real_inputs: set[Path] = set()
    alias_targets: set[Path] = set()
    for path in paths:
        resolved = _resolve_cached(path)
        if _resolve_cached(path.parent) / path.name == resolved:
            real_inputs.add(resolved)
            path_by_resolved[resolved] = path
        else:
            alias_targets.add(resolved)
            path_by_resolved.setdefault(resolved, path)
    coindexed_targets = alias_targets & real_inputs
    source_file_id = {resolved: _make_id(str(path)) for resolved, path in path_by_resolved.items()}

    def reexport_file_target(path: Path) -> tuple[str, str]:
        resolved = _resolve_cached(path)
        stored = path_by_resolved.get(resolved, resolved)
        try:
            target_is_file = resolved.is_file()
        except OSError:
            target_is_file = False
        if not target_is_file:
            try:
                relative = resolved.relative_to(root)
            except ValueError:
                pass
            else:
                identity = relative.as_posix()
                salt = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:12]  # nosec
                return (
                    _make_id("unresolved_reexport", _file_stem(relative), salt),
                    str(stored),
                )
        return _make_id(str(stored)), str(stored)

    symbol_nodes: dict[tuple[Path, str], str] = {}
    context_symbol_ids: set[str] = set()
    # Member nodes (`.method()` labels) share their bare name with top-level
    # symbols once the leading dot is stripped. A module can only re-export
    # top-level bindings, so a star-export walk must never bind an imported
    # name to a class/interface member (#3436). Track those keys separately
    # and never let a member shadow a same-named top-level symbol.
    member_symbol_keys: set[tuple[Path, str]] = set()

    # Structural alias signatures and factory-local callables aren't module bindings.
    if resolution_context_nodes:
        _fresh_node_ids = {n.get("id") for n in nodes if n.get("id")}
        _fresh_paths = {_resolve_cached(p) for p in paths}
        for node in resolution_context_nodes:
            nid = node.get("id")
            if (not nid or nid in _fresh_node_ids
                    or (node.get("metadata") or {}).get("kind") in ("type_alias_method", "ts_scoped_callable")):
                continue
            source_path = js_source_path(str(node.get("source_file", "")))
            if source_path is None or source_path in _fresh_paths:
                continue
            raw_label = str(node.get("label", "")).strip()
            label = raw_label.strip("()").lstrip(".")
            if not label:
                continue
            key = (source_path, label)
            if raw_label.startswith("."):
                if key in symbol_nodes:
                    continue
                member_symbol_keys.add(key)
            else:
                member_symbol_keys.discard(key)
            symbol_nodes[key] = str(nid)
            context_symbol_ids.add(str(nid))

    for node in nodes:
        if (node.get("metadata") or {}).get("kind") in ("type_alias_method", "ts_scoped_callable"):
            continue
        source_file = str(node.get("source_file", ""))
        source_path = js_source_path(source_file)
        if source_path is None:
            continue
        if source_path in coindexed_targets:
            walked_file = root / source_file
            if _resolve_cached(walked_file.parent) / walked_file.name != source_path:
                continue  # A co-indexed alias does not own the target's symbols.
        raw_label = str(node.get("label", "")).strip()
        label = raw_label.strip("()").lstrip(".")
        if not label or not node.get("id"):
            continue
        key = (source_path, label)
        if raw_label.startswith("."):
            if key in symbol_nodes:
                continue
            member_symbol_keys.add(key)
        else:
            member_symbol_keys.discard(key)
        symbol_nodes[key] = str(node["id"])

    def ensure_symbol_node(path: Path, name: str, line: int) -> str:
        resolved_path = _resolve_cached(path)
        existing = symbol_nodes.get((resolved_path, name))
        if existing is not None:
            return existing
        node_id = _make_id(_file_stem(path), name)
        symbol_nodes[(resolved_path, name)] = node_id
        nodes.append({
            "id": node_id,
            "label": name,
            "file_type": "code",
            "source_file": str(path),
            "source_location": f"L{line}",
        })
        return node_id

    # #4854: a reference to an imported name can be minted before the imported
    # declaration is known, as a sourceless stub (or as this file's own id when
    # the name equals the extension). Bind it to the declaration in the target
    # file, keyed by (path, name) so two modules may declare the same symbol.
    if facts.imports:
        declared: dict[tuple[Path, str], str] = {}
        for node in nodes:
            node_path = js_source_path(str(node.get("source_file") or ""))
            if node_path is None:
                continue
            label = str(node.get("label") or "").strip()
            if not label or label.startswith("."):
                continue
            bare = label[:-2] if label.endswith("()") else label
            if "." in bare:
                continue
            declared.setdefault((node_path, normalize_id(bare)), node["id"])
        node_by_id = {node.get("id"): node for node in nodes}
        refs_by_source: dict[Path, list[dict]] = {}
        for edge in edges:
            if edge.get("relation") != "references":
                continue
            edge_source = js_source_path(str(edge.get("source_file") or ""))
            if edge_source is not None:
                refs_by_source.setdefault(edge_source, []).append(edge)
        for fact in facts.imports:
            if effective_suffix(fact.file_path).lower() not in (
                ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"
            ):
                continue
            source_path = _resolve_cached(fact.file_path)
            target_path = _resolve_cached(fact.target_path)
            names = {normalize_id(fact.imported_name), normalize_id(fact.local_name)}
            target_nid = next(
                (declared[(target_path, name)] for name in names
                 if (target_path, name) in declared),
                None,
            )
            if not target_nid:
                continue
            for edge in refs_by_source.get(source_path, ()):
                if edge.get("target") == target_nid:
                    continue
                node = node_by_id.get(edge.get("target"))
                if node is None or node.get("source_file"):
                    continue
                stub_label = normalize_id(
                    str(node.get("label") or "").strip("()").lstrip(".")
                )
                if stub_label in names:
                    edge["target"] = target_nid

    # Keyed by the emitting file as well: two files whose ids collide (`a-b/x.ts`
    # and `a/b/x.ts` both make `a_b_x`) share `source` until
    # _disambiguate_colliding_node_ids salts them by source_file, so without the
    # file the second file's identical edge was dropped as a duplicate of the
    # first, and which file kept it depended on processing order.
    existing_edges = {
        (
            str(edge.get("source")),
            str(edge.get("target")),
            str(edge.get("relation")),
            str(edge.get("context") or ""),
            js_source_path(str(edge.get("source_file") or "")),
        ): edge
        for edge in edges
    }

    def add_edge(
        source: str, target: str, relation: str, context: str, line: int, source_path: Path,
        target_file: str | None = None, local_alias: str | None = None, type_only: bool = False,
        python_reexport_name: str | None = None, deferred: bool = False,
        keep_call_site: bool = False,
    ) -> None:
        key = (source, target, relation, context or "", js_source_path(str(source_path)))
        if key in existing_edges:
            if keep_call_site:
                from graphify.build import _fold_also_seen

                _fold_also_seen(existing_edges[key], {
                    "confidence": "EXTRACTED",
                    "source_file": str(source_path),
                    "source_location": f"L{line}",
                })
            # One edge per symbol, but `from .core import helper` and `from .core
            # import helper as assist` bind two names to it: keep them all.
            if python_reexport_name is not None:
                names = existing_edges[key].setdefault("_python_reexport_names", [])
                if python_reexport_name not in names:
                    names.append(python_reexport_name)
            return
        edge: dict = {
            "source": source,
            "target": target,
            "relation": relation,
            "context": context,
            "confidence": "EXTRACTED",
            "source_file": str(source_path),
            "source_location": f"L{line}",
            "weight": 1.0,
        }
        # A re-export edge's target is a FILE node that can collapse with a
        # same-basename cross-extension sibling; stamp the resolved target file so
        # the id-disambiguation salt is keyed by the TARGET, not the importer (#1814).
        if target_file is not None:
            edge["target_file"] = target_file
        # The local name this import bound in the importing file, when it differs
        # from the target's own name (`from pkg import mod as alias`) -- lets the
        # cross-file member-call resolver match `alias.func()` (#2082).
        if local_alias is not None:
            edge["local_alias"] = local_alias
        # The names a package __init__.py binds for a re-exported symbol (its local
        # names, so `as` aliases count): lets the module arm resolve `pkg.Name()`
        # to the defining symbol. Persisted, so an incremental rebuild can hand it
        # back as resolution context for an unchanged __init__.py.
        if python_reexport_name is not None:
            edge["_python_reexport_names"] = [python_reexport_name]
        # Erased at compile time (#3123): Import Cycles skips these edges.
        if type_only:
            edge["type_only"] = True
        if deferred:
            edge["deferred"] = True
        existing_edges[key] = edge
        edges.append(edge)

    for declaration in facts.declarations:
        ensure_symbol_node(declaration.file_path, declaration.name, declaration.line)

    # Keyed by scope_id (None = module level, else the plain id of the function
    # an import is local to), so a function-local Python import's alias binds
    # only a use whose own scope_id matches, instead of every same-named call
    # anywhere in the file (#5421's second, deferred scenario). JS/TS imports
    # never set scope_id, so every alias they contribute lives under the same
    # None key as before -- this is purely additive for them.
    local_aliases_by_file: dict[Path, dict[str, dict[str | None, tuple[Path, str]]]] = {}
    for import_fact in facts.imports:
        file_path = _resolve_cached(import_fact.file_path)
        local_aliases_by_file.setdefault(file_path, {}).setdefault(
            import_fact.local_name, {}
        )[import_fact.scope_id] = (
            _resolve_cached(import_fact.target_path),
            import_fact.imported_name,
        )

    def _local_alias(file_path: Path, name: str, scope_id: str | None) -> tuple[Path, str] | None:
        by_scope = local_aliases_by_file.get(file_path, {}).get(name)
        if not by_scope:
            return None
        if scope_id is not None and scope_id in by_scope:
            return by_scope[scope_id]
        return by_scope.get(None)

    pending_aliases_by_file: dict[Path, list[_SymbolAliasFact]] = {}
    for alias_fact in facts.aliases:
        pending_aliases_by_file.setdefault(_resolve_cached(alias_fact.file_path), []).append(alias_fact)

    for file_path, aliases in pending_aliases_by_file.items():
        local_aliases = local_aliases_by_file.setdefault(file_path, {})
        changed = True
        while changed:
            changed = False
            for alias_fact in aliases:
                if None in local_aliases.get(alias_fact.alias, {}):
                    continue
                origin = local_aliases.get(alias_fact.target_name, {}).get(None)
                if origin is not None:
                    local_aliases.setdefault(alias_fact.alias, {})[None] = origin
                    changed = True

    named_exports_by_file: dict[Path, dict[str, tuple[Path, str]]] = {}
    export_origins: dict[tuple[Path, str], set[tuple[Path, str]]] = {}
    star_exports_by_file: dict[Path, list[Path]] = {}
    value_export_origins: dict[tuple[Path, str], set[tuple[Path, str]]] = {}
    value_star_exports_by_file: dict[Path, list[Path]] = {}
    has_scoped_import_calls = any(use.scoped_import is not None for use in facts.uses)
    value_imports: dict[tuple[Path, str], set[tuple[Path, str]]] = {}
    value_aliases: dict[tuple[Path, str], set[tuple[Path, str]]] = {}
    if has_scoped_import_calls:
        for binding in facts.imports:
            if binding.runtime_module_binding:
                key = (_resolve_cached(binding.file_path), binding.local_name)
                value_imports.setdefault(key, set()).add((_resolve_cached(binding.target_path), binding.imported_name))
        for file_path, alias, target in facts.js_module_value_aliases:
            path = _resolve_cached(file_path)
            value_aliases.setdefault((path, alias), set()).add((path, target))

    def value_local_imports(key: tuple[Path, str]) -> set[tuple[Path, str]]:
        pending = [key]
        seen: set[tuple[Path, str]] = set()
        origins: set[tuple[Path, str]] = set()
        while pending:
            binding = pending.pop()
            if binding in seen:
                continue
            seen.add(binding)
            origins.update(value_imports.get(binding, ()))
            pending.extend(value_aliases.get(binding, ()))
        return origins

    for star_fact in facts.star_exports:
        source_path = _resolve_cached(star_fact.file_path)
        target_path = _resolve_cached(star_fact.target_path)
        star_exports_by_file.setdefault(source_path, []).append(target_path)
        if has_scoped_import_calls and not star_fact.type_only:
            value_star_exports_by_file.setdefault(source_path, []).append(target_path)
        source_id = source_file_id.get(source_path)
        if source_id is not None:
            target_id, target_file = reexport_file_target(target_path)
            add_edge(
                source_id,
                target_id,
                "re_exports",
                "export",
                star_fact.line,
                star_fact.file_path,
                target_file=target_file,
                type_only=star_fact.type_only,
            )

    for namespace_fact in facts.namespace_exports:
        source_path = _resolve_cached(namespace_fact.file_path)
        target_path = _resolve_cached(namespace_fact.target_path)
        key = (source_path, namespace_fact.exported_name)
        if not namespace_fact.type_only:
            if has_scoped_import_calls:
                value_export_origins.setdefault(key, set()).add(key)
            export_origins.setdefault(key, set()).add(key)
        named_exports_by_file.setdefault(source_path, {})[
            namespace_fact.exported_name
        ] = key
        source_id = source_file_id.get(source_path)
        if source_id is not None:
            namespace_id = ensure_symbol_node(
                namespace_fact.file_path,
                namespace_fact.exported_name,
                namespace_fact.line,
            )
            add_edge(
                source_id,
                namespace_id,
                "contains",
                "namespace_export",
                namespace_fact.line,
                namespace_fact.file_path,
            )
            target_id, target_file = reexport_file_target(target_path)
            add_edge(
                source_id,
                target_id,
                "re_exports",
                "export",
                namespace_fact.line,
                namespace_fact.file_path,
                target_file=target_file,
                type_only=namespace_fact.type_only,
            )

    for export_fact in facts.exports:
        file_path = _resolve_cached(export_fact.file_path)
        export_key = (file_path, export_fact.exported_name)
        if has_scoped_import_calls and not (export_fact.type_only or export_fact.type_declaration):
            if export_fact.target_path is not None and export_fact.target_name is not None:
                runtime_origins = {(_resolve_cached(export_fact.target_path), export_fact.target_name)}
            elif export_fact.local_name is not None:
                local_key = (file_path, export_fact.local_name)
                runtime_origins = value_local_imports(local_key) or {local_key}
            else:
                runtime_origins = set()
            value_export_origins.setdefault(export_key, set()).update(runtime_origins)
        origin: tuple[Path, str] | None = None
        if export_fact.target_path is not None and export_fact.target_name is not None:
            origin = (_resolve_cached(export_fact.target_path), export_fact.target_name)
        elif export_fact.local_name is not None:
            origin = _local_alias(file_path, export_fact.local_name, None)
            if origin is None and (file_path, export_fact.local_name) in symbol_nodes:
                origin = (file_path, export_fact.local_name)
        if origin is None:
            # An explicit export remains evidence even when extraction did not
            # materialize its binding. Do not mistake it for an absent export.
            if export_fact.local_name is not None:
                origin = (file_path, export_fact.local_name)
                export_origins.setdefault(export_key, set()).add(origin)
            continue
        export_origins.setdefault(export_key, set()).add(origin)
        named_exports_by_file.setdefault(file_path, {})[export_fact.exported_name] = origin
        if origin[0] != file_path:
            source_id = source_file_id.get(file_path)
            if source_id is not None:
                target_id, target_file = reexport_file_target(origin[0])
                add_edge(
                    source_id,
                    target_id,
                    "re_exports",
                    "export",
                    export_fact.line,
                    export_fact.file_path,
                    target_file=target_file,
                    type_only=export_fact.type_only,
                )

    def resolve_exported_origin(target_path: Path, imported_name: str, seen: set[tuple[Path, str]] | None = None) -> tuple[Path, str]:
        target_path = _resolve_cached(target_path)
        key = (target_path, imported_name)
        if seen is None:
            seen = set()
        if key in seen:
            return key
        seen.add(key)
        origin = named_exports_by_file.get(target_path, {}).get(imported_name)
        if origin is not None:
            return resolve_exported_origin(origin[0], origin[1], seen)
        for star_target in star_exports_by_file.get(target_path, []):
            star_key = (star_target, imported_name)
            if star_key in symbol_nodes and star_key not in member_symbol_keys:
                return star_key
            resolved = resolve_exported_origin(star_target, imported_name, seen)
            if resolved in symbol_nodes and resolved not in member_symbol_keys:
                return resolved
        return key

    def exported_candidates(
        key: tuple[Path, str], seen: frozenset[tuple[Path, str]], *, values_only: bool = False,
    ) -> tuple[set[tuple[Path, str]], bool]:
        # Distinguish a cycle cutoff from an absent export. A cycle contributes
        # no origin; a named export of an unrepresented binding remains unknown.
        if key in seen:
            return set(), True
        seen = seen | {key}
        origins = value_export_origins.get(key) if values_only else export_origins.get(key)
        candidates: set[tuple[Path, str]] = set()
        cyclic = False
        if origins is None:
            if values_only and key[1] == "default":
                return candidates, cyclic
            stars = value_star_exports_by_file if values_only else star_exports_by_file
            for path in stars.get(key[0], []):
                branch, branch_cyclic = exported_candidates((path, key[1]), seen, values_only=values_only)
                candidates.update(branch)
                cyclic |= branch_cyclic
            return candidates, cyclic
        for origin in origins:
            if origin == key or (values_only and origin[0] == key[0]):
                candidates.add(origin)
            else:
                branch, branch_cyclic = exported_candidates(origin, seen, values_only=values_only)
                candidates.update(branch)
                cyclic |= branch_cyclic
                if not values_only and not branch and not branch_cyclic:
                    candidates.add(origin)
        return candidates, cyclic

    # A destructured `require` names the immediate barrel's symbol. When that
    # target is not a node (the barrel defines nothing), follow the barrel to
    # the file that declares the symbol, so cross-file call resolution sees
    # import evidence instead of a dangling barrel reference.
    for edge in edges:
        imported_name = edge.pop("_require_imported_name", None)
        target_file = edge.pop("_require_target_file", None)
        if edge.get("relation") != "imports" or not imported_name or not target_file:
            continue
        origin_path, origin_symbol = resolve_exported_origin(
            Path(str(target_file)), str(imported_name)
        )
        target_id = symbol_nodes.get((origin_path, origin_symbol))
        if target_id is None or edge.get("target") == target_id:
            continue
        edge["target"] = target_id
        edge["target_file"] = str(path_by_resolved.get(origin_path, origin_path))

    # The structural extractor names the immediate barrel's symbol. Resolve
    # that exact authored export site through the shared import/export facts,
    # including `import {x}; export {x}` bridges with no local declaration.
    export_sites: dict[tuple[Path, str, Path], list[_SymbolExportFact]] = {}
    for export_fact in facts.exports:
        if export_fact.target_path is not None and export_fact.target_name is not None:
            site = (
                _resolve_cached(export_fact.file_path),
                f"L{export_fact.line}",
                _resolve_cached(export_fact.target_path),
            )
            export_sites.setdefault(site, []).append(export_fact)
    owned_ids = {node.get("id") for node in nodes} | context_symbol_ids
    for edge in edges:
        if edge.get("relation") != "re_exports" or edge.get("target") in owned_ids:
            continue
        target_file = edge.get("target_file")
        source_path = js_source_path(str(edge.get("source_file", "")))
        if not target_file or source_path is None:
            continue
        target_path = Path(target_file)
        site = (source_path, str(edge.get("source_location", "")), _resolve_cached(target_path))
        for export_fact in export_sites.get(site, []):
            expected = _make_id(_file_stem(target_path), export_fact.target_name)
            if edge.get("target") != expected:
                continue
            candidates, _ = exported_candidates(
                (_resolve_cached(cast(Path, export_fact.target_path)), export_fact.target_name), frozenset()
            )
            if len(candidates) == 1:
                origin = next(iter(candidates))
                target_id = symbol_nodes.get(origin)
                if target_id in owned_ids:
                    edge["target"] = target_id
                    edge["target_file"] = str(path_by_resolved.get(origin[0], origin[0]))
            break

    # A stable named import can make a callable available through ordinary
    # modules. Use the exact binding, ahead of the name-based call fallback.
    python_module_exports = facts.python_module_reexports
    callable_ids = {
        node["id"] for node in (*nodes, *(resolution_context_nodes or ())) if node.get("_callable")
    } if python_module_exports and raw_calls else set()
    python_dependencies: dict[str, set[Path]] = {}
    for call in raw_calls or ():
        if not call.get("_python_stable_from_import") or call.get("_ambiguous_python_import"):
            continue
        name, _, target_file = call["_python_import_binding"]
        origin = (_resolve_cached(target_file), name)
        if origin[0].stem == "__init__" or (origin not in python_module_exports and origin in symbol_nodes):
            continue  # Ordinary direct imports already have their own resolution.
        seen: set[tuple[Path, str]] = set()
        while origin in python_module_exports and origin not in seen:
            seen.add(origin)
            origin = python_module_exports[origin]
        source_path = Path(call["source_file"])
        if source_id := source_file_id.get(_resolve_cached(source_path)):
            # Even an unresolved binding can become a re-export on the next
            # edit. Save its exact path so the caller is refreshed then too.
            dependencies = python_dependencies.setdefault(source_id, set())
            dependencies.add(origin[0])
            dependencies.update(path for path, _ in seen)
        target_id = symbol_nodes.get(origin)
        if (not seen or origin in seen or target_id is None
                or origin not in facts.python_module_callable_bindings
                or origin in member_symbol_keys or target_id not in callable_ids):
            continue
        add_edge(
            call["caller_nid"], target_id, "calls", "call",
            int(call["source_location"].removeprefix("L")), source_path,
            target_file=str(path_by_resolved.get(origin[0], origin[0])),
            keep_call_site=True,
        )
    if python_dependencies:
        root_resolved = _resolve_cached(root)
        for node in nodes:
            if dependencies := python_dependencies.get(node["id"]):
                node["_python_reexport_dependencies"] = sorted(
                    path.relative_to(root_resolved).as_posix()
                    for path in dependencies if path.is_relative_to(root_resolved)
                )

    unresolved_package_imports: list[tuple[str, Path, Path, int]] = []
    for import_fact in facts.imports:
        source_id = source_file_id.get(_resolve_cached(import_fact.file_path))
        if source_id is None:
            continue
        origin_path, origin_symbol = resolve_exported_origin(
            import_fact.target_path,
            import_fact.imported_name,
        )
        target_id = symbol_nodes.get((origin_path, origin_symbol))
        if target_id is None:
            # A local `from pkg import f` has no module-level import edge. If
            # f is unresolved (e.g. a wildcard re-export), keep the dependency
            # on the indexed package so a later explicit export refreshes it.
            if import_fact.scope_id is not None and import_fact.target_path.name == "__init__.py":
                package = _resolve_cached(import_fact.target_path)
                if package != _resolve_cached(import_fact.file_path):
                    unresolved_package_imports.append(
                        (import_fact.scope_id, package, import_fact.file_path, import_fact.line)
                    )
            continue
        add_edge(
            source_id,
            target_id,
            "imports",
            "import",
            import_fact.line,
            import_fact.file_path,
            python_reexport_name=import_fact.local_name if import_fact.python_reexport else None,
        )

    if raw_calls and (
        any(
            fact.imported_name in ("default", "*")
            and effective_suffix(fact.file_path) in _JS_CACHE_BYPASS_SUFFIXES
            for fact in facts.imports
        )
        or any(
            not ns_fact.type_only
            and effective_suffix(ns_fact.file_path) in _JS_CACHE_BYPASS_SUFFIXES
            for ns_fact in facts.namespace_exports
        )
    ):
        default_imports = {
            (_resolve_cached(fact.file_path), fact.local_name): _resolve_cached(fact.target_path)
            for fact in facts.imports
            if fact.imported_name == "default"
            and effective_suffix(fact.file_path) in _JS_CACHE_BYPASS_SUFFIXES
        }
        namespace_imports = {
            (_resolve_cached(fact.file_path), fact.local_name): _resolve_cached(fact.target_path)
            for fact in facts.imports
            if fact.imported_name == "*"
            and effective_suffix(fact.file_path) in _JS_CACHE_BYPASS_SUFFIXES
        }
        namespace_export_targets = {
            (_resolve_cached(ns_fact.file_path), ns_fact.exported_name): _resolve_cached(ns_fact.target_path)
            for ns_fact in facts.namespace_exports
            if not ns_fact.type_only
            and effective_suffix(ns_fact.file_path) in _JS_CACHE_BYPASS_SUFFIXES
        }
        if namespace_export_targets:
            for fact in facts.imports:
                if (
                    fact.imported_name in ("*", "default")
                    or effective_suffix(fact.file_path) not in _JS_CACHE_BYPASS_SUFFIXES
                ):
                    continue
                origin_candidates, _ = exported_candidates(
                    (_resolve_cached(fact.target_path), fact.imported_name),
                    frozenset(),
                )
                if len(origin_candidates) == 1:
                    origin = next(iter(origin_candidates))
                    if origin in namespace_export_targets:
                        namespace_imports.setdefault(
                            (_resolve_cached(fact.file_path), fact.local_name),
                            namespace_export_targets[origin],
                        )
        member_nodes: dict[tuple[Path, str, str], set[str]] = {}
        # Every id this loop collects is already gated on _callable (below), so
        # it doubles as the namespace branch's own non-callable guard (#5144):
        # m.handler() must not resolve to an exported object literal just
        # because exactly one symbol named "handler" exists.
        callable_node_ids: set[str] = set()
        fresh_paths = {_resolve_cached(path) for path in paths}
        for node in nodes + [
            node for node in resolution_context_nodes or []
            if js_source_path(str(node.get("source_file", ""))) not in fresh_paths
        ]:
            if not node.get("_callable"):
                continue
            callable_node_ids.add(str(node["id"]))
            source_path = js_source_path(str(node.get("source_file", "")))
            if source_path is None:
                continue
            key = (source_path, str(node.get("label", "")), str(node.get("source_location", "")))
            member_nodes.setdefault(key, set()).add(str(node["id"]))
        default_members: dict[Path, dict[str, tuple[str, str]]] = {}
        for call in raw_calls:
            if (not call.get("is_member_call") or call.get("_js_construct") or call.get("ts_this_field")):
                continue
            source_path = js_source_path(str(call.get("source_file", "")))
            if source_path is None:
                continue
            receiver = str(call.get("receiver") or "")
            callee = str(call.get("callee") or "")
            if not receiver or not callee:
                continue
            if (source_path, receiver) in namespace_imports:
                if call.get("_js_receiver_shadowed"):
                    continue
                target_path = namespace_imports[(source_path, receiver)]
                candidates, _ = exported_candidates((target_path, callee), frozenset())
                if len(candidates) == 1:
                    origin_path, origin_symbol = next(iter(candidates))
                    target_id = symbol_nodes.get((origin_path, origin_symbol))
                    if target_id is not None and target_id in callable_node_ids:
                        add_edge(
                            call["caller_nid"], target_id, "calls", "call",
                            int(str(call["source_location"]).removeprefix("L")),
                            Path(call["source_file"]), target_file=str(target_path),
                        )
                        continue
            if call.get("_js_receiver_shadowed"):
                continue
            target_path = default_imports.get((source_path, receiver))
            if target_path is None:
                continue
            if target_path not in default_members:
                default_members[target_path] = _js_default_object_members(target_path)
            member = default_members[target_path].get(callee)
            if member is None:
                continue
            targets = member_nodes.get((target_path, *member), set())
            if len(targets) != 1:
                continue
            add_edge(
                call["caller_nid"], next(iter(targets)), "calls", "call",
                int(str(call["source_location"]).removeprefix("L")),
                Path(call["source_file"]), target_file=str(target_path),
            )

    # The structural extractor names the imported symbol on the immediate barrel,
    # which defines nothing, so its edge dangles and build mints an external stub
    # beside the edge the loop above added to the defining symbol (#4486). Drop
    # it once that import resolved through the barrel to a node the corpus owns.
    # A chain that ends outside the corpus keeps its edge, as before.
    import_sites: dict[tuple[Path, str, Path], list[_SymbolImportFact]] = {}
    for import_fact in facts.imports:
        site = (
            _resolve_cached(import_fact.file_path),
            f"L{import_fact.line}",
            _resolve_cached(import_fact.target_path),
        )
        import_sites.setdefault(site, []).append(import_fact)
    superseded: set[int] = set()
    for edge in edges:
        if edge.get("relation") != "imports" or edge.get("target") in owned_ids:
            continue
        target_file = edge.get("target_file")
        source_path = js_source_path(str(edge.get("source_file", "")))
        if not target_file or source_path is None:
            continue
        target_path = Path(target_file)
        site = (source_path, str(edge.get("source_location", "")), _resolve_cached(target_path))
        for import_fact in import_sites.get(site, []):
            if edge.get("target") != _make_id(_file_stem(target_path), import_fact.imported_name):
                continue
            # Only a single candidate: a barrel exporting one name from two modules
            # leaves the edge on the barrel rather than guess (#2034).
            barrel_key = (_resolve_cached(import_fact.target_path), import_fact.imported_name)
            # An unchanged module can declare the name itself (`export const A = B`).
            # Its stored id is not the raw id compared with owned_ids above.
            if symbol_nodes.get(barrel_key) in context_symbol_ids and barrel_key not in member_symbol_keys:
                break
            candidates, _ = exported_candidates(barrel_key, frozenset())
            if len(candidates) == 1:
                origin = next(iter(candidates))
                if origin != barrel_key and symbol_nodes.get(origin) in owned_ids:
                    superseded.add(id(edge))
            break
    if superseded:
        edges[:] = [edge for edge in edges if id(edge) not in superseded]

    # #1146: emit file-to-file imports_from edges for package-form submodule imports.
    # #3777: retract provisional `imports_from` AST edges whose package ID coincided
    # with a same-named sibling module file (e.g. `from nettacker import logger`
    # emitting a provisional edge to `nettacker.py`).
    provisional_by_loc: dict[tuple[Path, str], list[dict]] = {}
    for edge in edges:
        if edge.get("relation") == "imports_from" and edge.get("context") == "import":
            src = js_source_path(str(edge.get("source_file", "")))
            loc = edge.get("source_location")
            if src is not None and loc:
                provisional_by_loc.setdefault((src, loc), []).append(edge)

    retracted_edge_ids: set[int] = set()
    for from_path, to_path, line, local_name in facts.module_imports:
        try:
            from_rel = from_path.relative_to(root)
            to_rel = to_path.relative_to(root)
        except ValueError:
            continue
        source_id = _make_id(_file_stem(from_rel))
        target_id = _make_id(_file_stem(to_rel))

        from_canon = _resolve_cached(from_path)
        pkg_dir = to_path.parent
        candidate_targets: set[str] = set()
        try:
            pkg_rel = pkg_dir.relative_to(root)
            candidate_targets.add(_make_id(".".join(pkg_rel.parts)))
            candidate_targets.add(_make_id(_file_stem(pkg_rel)))
            candidate_targets.add(_make_id(str(pkg_rel)))
        except ValueError:
            pass
        candidate_targets.add(_make_id(str(pkg_dir)))
        candidate_targets.add(_make_id(str(pkg_dir.with_suffix(".py"))))
        try:
            from_rel_parent = from_path.parent.relative_to(root)
            candidate_targets.add(_make_id(str(from_rel_parent.with_suffix(".py"))))
        except ValueError:
            pass
        # Deliberately NOT adding the package `__init__.py` id form: since #3729,
        # a legitimate `from pkg import sub` resolves its provisional edge to the
        # real `pkg/__init__.py` node, which is a correct package-dependency edge
        # (the package's __init__ runs on import) and must survive alongside the
        # submodule edge we add below. Only the *module-file* collision ids
        # (`pkg` / `pkg.py`, the #3777 phantom) are retraction candidates.

        loc_str = f"L{line}"
        loc_candidates = [
            e for e in provisional_by_loc.get((from_canon, loc_str), [])
            if id(e) not in retracted_edge_ids
        ]
        matched_edge = None
        for edge in loc_candidates:
            if edge.get("target") in candidate_targets:
                matched_edge = edge
                break
        # Retract ONLY on a genuine module-collision candidate match. The old
        # `len(loc_candidates) == 1` blind fallback over-retracted: since #3729 a
        # legitimately-resolved `from pkg import sub` edge (target `pkg/__init__.py`)
        # is the sole edge at its line and is NOT a collision, so the fallback
        # would wrongly drop it. A real #3777 phantom always matches by its
        # module-file id above, so no fallback is needed (#3784 follow-up).

        if matched_edge is not None:
            retracted_edge_ids.add(id(matched_edge))
            existing_edges.pop((
                str(matched_edge.get("source")),
                str(matched_edge.get("target")),
                str(matched_edge.get("relation")),
                str(matched_edge.get("context") or ""),
                js_source_path(str(matched_edge.get("source_file") or "")),
            ), None)

        add_edge(
            source_id, target_id, "imports_from", "submodule_import", line, from_path,
            local_alias=local_name if local_name != to_path.stem else None,
        )

    if retracted_edge_ids:
        edges[:] = [e for e in edges if id(e) not in retracted_edge_ids]

    # #2262 producer guard: never emit a `calls` use-edge from a source id
    # that owns no node. All node appends (ensure_symbol_node, declarations,
    # namespace exports) happened above, so the owned set is complete here.
    # A node-less caller id can never be canonicalized by the extract()
    # remaps (they learn only from nodes), so an absolute-derived one would
    # leak the machine/scan-path slug into the edge source. Reattribute the
    # edge to the caller's FILE node — the true file-level dependency
    # survives, and the file id is exactly what the #2231 remap
    # canonicalizes — or drop it when no file node id is available.
    owned = {str(n.get("id")) for n in nodes}
    scoped_call_targets: set[tuple[Path, str]] = set()
    has_scoped_local_calls = any(use.scoped_local_function for use in facts.uses)
    if has_scoped_import_calls or has_scoped_local_calls:
        for node in (*nodes, *(resolution_context_nodes or ())):
            if not node.get("_callable"):
                continue
            path = js_source_path(str(node.get("source_file") or ""))
            label = str(node.get("label") or "").strip().strip("()").lstrip(".")
            if node.get("_callable_class"):
                # A same-named TypeScript type and function share an id. The
                # generic class marker alone cannot rule out the function.
                line = str(node.get("source_location") or "").removeprefix("L")
                if not line.isdigit() or (path, label, int(line)) not in facts.js_module_function_lines:
                    continue
            if path is not None and symbol_nodes.get((path, label)) == node.get("id"):
                scoped_call_targets.add((path, label))

    # Group the nodes `_collision_aware` may pick by the plain id they belong
    # to, once, in node order: a node under its own id, and an
    # underscore-collision salted node (`<plain>_<6 hex>`, see below) also under
    # its plain id. Scanning every node id for each use fact was
    # O(uses x nodes) and never finished on large repos.
    _salt_rx = re.compile(r"[0-9a-f]{6}")
    collision_groups: dict[str, list[tuple[dict, bool]]] = {}
    for n in nodes:
        nid = n.get("id")
        if not isinstance(nid, str):
            continue
        collision_groups.setdefault(nid, []).append((n, False))
        if len(nid) >= 7 and nid[-7] == "_" and _salt_rx.fullmatch(nid[-6:]):
            collision_groups.setdefault(nid[:-7], []).append((n, True))

    def _collision_aware(source_id: str, file_path: Path, line: int) -> str:
        """The declaration node a top-level ``def``'s call actually belongs to.

        ``make_id`` strips the underscore edges off each part, so ``_main`` and
        ``main`` mint one plain id. The engine salts the colliding pair apart
        (#3302) and leaves only the unique public spelling — ``main()`` — on the
        plain id, while a ``def`` collected by name here can only carry the plain
        id. So every call inside ``_main`` was being credited to ``main`` (#4994).

        The declarations sharing that plain id sit on distinct lines, so the one
        enclosing the call line is the caller. Anything the line cannot settle
        (no candidates, or several) keeps ``source_id`` unchanged, which is what
        this pass did before.
        """
        group = collision_groups.get(source_id, ())
        # Without a salted sibling every candidate carries ``source_id`` itself,
        # so the answer is ``source_id`` whatever the line says.
        if not any(salted for _, salted in group):
            return source_id
        candidates = [n for n, salted in group if not salted or (
            # Only an underscore-collision salt (`_underscore_salted_nid`, a
            # 6-char sha1 hex) is a sibling spelling of the same def. A plain
            # alphanumeric suffix is a child node id (`classid_methodname`), so
            # matching it would wrongly steal a class member's edge (e.g. a
            # type-annotated field's reference) onto a preceding method.
            js_source_path(str(n.get("source_file") or "")) == file_path
        )]
        if len(candidates) < 2:
            return source_id

        def _start(node: dict) -> int:
            try:
                return int(str(node.get("source_location") or "").removeprefix("L"))
            except ValueError:
                return 0

        enclosing = [n for n in candidates if _start(n) <= line]
        if not enclosing:
            return source_id
        return str(max(enclosing, key=_start)["id"])

    if unresolved_package_imports:
        from graphify.build import _is_file_node_label

        # A stored initializer can have a directory-qualified label (#2032).
        # Require an indexed file at the exact path, including on a warm run.
        package_ids: dict[Path, set[str]] = {p: set() for _, p, _, _ in unresolved_package_imports}
        for (path, label), nid in symbol_nodes.items():
            if path in package_ids and _is_file_node_label(label, str(path)):
                package_ids[path].add(nid)
        for scope_id, package, source_path, line in unresolved_package_imports:
            caller = _collision_aware(scope_id, _resolve_cached(source_path), line)
            if caller in owned and len(package_ids[package]) == 1:
                # Keep the dependency local to this function. Deferred imports
                # don't establish a module-load cycle or bind a sibling's call.
                add_edge(
                    caller, next(iter(package_ids[package])), "imports_from", "import", line, source_path,
                    target_file=str(path_by_resolved.get(package, package)), deferred=True,
                )

    for use_fact in facts.uses:
        file_path = _resolve_cached(use_fact.file_path)
        if use_fact.scoped_local_function:
            # A `const alias = localFn` call: localFn must be exactly one
            # module-level function declaration, already indexed as a callable.
            decl_lines = {entry_line for entry_path, entry_name, entry_line
                          in facts.js_module_function_lines
                          if entry_path == file_path and entry_name == use_fact.local_name}
            if len(decl_lines) != 1 or use_fact.source_id not in owned:
                continue
            origin = (file_path, use_fact.local_name)
            if origin in scoped_call_targets and origin not in member_symbol_keys:
                add_edge(use_fact.source_id, symbol_nodes[origin], use_fact.relation,
                         use_fact.context, use_fact.line, use_fact.file_path,
                         target_file=str(path_by_resolved.get(origin[0], origin[0])))
            continue
        if use_fact.scoped_import is not None:
            candidates, _ = exported_candidates(use_fact.scoped_import, frozenset(), values_only=True)
            if len(candidates) != 1 or use_fact.source_id not in owned:
                continue
            origin = next(iter(candidates))
            if origin in scoped_call_targets and origin not in member_symbol_keys:
                add_edge(use_fact.source_id, symbol_nodes[origin], use_fact.relation,
                         use_fact.context, use_fact.line, use_fact.file_path,
                         target_file=str(path_by_resolved.get(origin[0], origin[0])))
            continue
        target_id = None
        unresolved_origin = _local_alias(file_path, use_fact.local_name, use_fact.source_id)
        if unresolved_origin is not None:
            origin_path, origin_symbol = resolve_exported_origin(*unresolved_origin)
            target_id = symbol_nodes.get((origin_path, origin_symbol))
        if target_id is None and use_fact.relation in ("inherits", "implements"):
            if "." in use_fact.local_name:
                ns_name, _, member_name = use_fact.local_name.partition(".")
                ns_alias = _local_alias(file_path, ns_name, use_fact.source_id)
                if ns_alias is not None and ns_alias[1] == "*":
                    origin_path, origin_symbol = resolve_exported_origin(ns_alias[0], member_name)
                    target_id = symbol_nodes.get((origin_path, origin_symbol))
            else:
                # Same-file fallback for HERITAGE only: a base declared in the same
                # file (`class X extends Y`, `interface A extends B`) has no import
                # alias, so resolve it directly against the file's own symbol nodes.
                # Scoped to heritage because same-file calls/uses already resolve via
                # the dedicated call-graph pass; widening this would duplicate those
                # edges. Import resolution still takes precedence (#1095).
                target_id = symbol_nodes.get((file_path, use_fact.local_name))
        if target_id is None:
            continue
        source_id = _collision_aware(use_fact.source_id, file_path, use_fact.line)
        # Structural walking can omit named-function-local declarations while
        # materializing callback-local ones. Only actual node ownership decides
        # whether a type relationship has a represented source declaration.
        if use_fact.relation in ("inherits", "implements", "references") and source_id not in owned:
            continue
        if use_fact.relation == "calls" and source_id not in owned:
            source_id = source_file_id.get(file_path)
            if source_id is None:
                continue
        add_edge(
            source_id,
            target_id,
            use_fact.relation,
            use_fact.context,
            use_fact.line,
            use_fact.file_path,
        )

def _parse_js_tree(path: Path):
    try:
        from tree_sitter import Language, Parser
        suffix = effective_suffix(path)
        if suffix in (".vue", ".svelte"):
            # Blank component markup before parsing the script bodies.
            mask = _vue_mask_non_script if suffix == ".vue" else _svelte_mask_non_script
            masked, lang = mask(_read_source_text(path, warn=False))
            source = masked.encode("utf-8")
            use_ts = lang not in ("js", "jsx")
        else:
            source = _read_source_bytes(path, warn=False)
            use_ts = suffix in (".ts", ".mts", ".cts")
        if suffix == ".tsx":
            # .tsx must use the JSX-aware TSX grammar, mirroring the engine's
            # _TSX_CONFIG (ts_language_fn="language_tsx"). Parsing .tsx with
            # language_typescript misparses JSX, and tree-sitter's error
            # recovery floats nested arrow components up to top level —
            # _js_top_level_function_bodies then mints caller ids for callers
            # that own no node, leaking absolute-path slugs into calls-edge
            # sources (#2262).
            import tree_sitter_typescript as tstypescript
            language = Language(tstypescript.language_tsx())
        elif use_ts:
            import tree_sitter_typescript as tstypescript
            language = Language(tstypescript.language_typescript())
        else:
            import tree_sitter_javascript as tsjavascript
            language = Language(tsjavascript.language())
        parser = Parser(language)
        root = parser.parse(source).root_node
        if suffix in (".ts", ".tsx", ".mts", ".cts"):
            endings = list(_TS_TYPED_TAG_END_RE.finditer(source))
            if endings and (normalized := mask_ts_tag_type_arguments(source, parser, root, endings)):
                return normalized, parser.parse(normalized).root_node
        return source, root
    except Exception:
        return None

def _walk_js_tree(node, *, skip_ranges=()):
    # Pre-order walk with a TreeCursor, which skips building a ``.children``
    # list at every node. A cursor is bounded by the node it starts from, so
    # goto_parent() fails at ``node`` and a subtree walk never leaves it.
    cursor = node.walk()
    while True:
        current = cursor.node
        if not skip_ranges or (current.start_byte, current.end_byte) not in skip_ranges:
            yield current
            if cursor.goto_first_child():
                continue
        while not cursor.goto_next_sibling():
            if not cursor.goto_parent():
                return

def _js_module_specifier(node, source: bytes) -> str | None:
    source_node = node.child_by_field_name("source")
    if source_node is None and node.type != "export_statement":
        for child in node.children:
            if child.type == "string":
                source_node = child
                break
            # TS `import x = require("./m")`: the module string sits inside
            # import_require_clause, not as a direct child of import_statement
            # (same dig as `_import_js` in extract.py).
            if child.type == "import_require_clause":
                source_node = next(
                    (sub for sub in child.children if sub.type == "string"), None
                )
                break
    if source_node is None:
        return None
    raw = _read_text(source_node, source).strip()
    return raw.strip("'\"`") or None

def _js_named_specifiers(node, source: bytes, specifier_type: str, *, type_only: bool | None = None) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for child in _walk_js_tree(node):
        if child.type != specifier_type:
            continue
        if type_only is not None and _js_has_type_keyword(child) != type_only:
            continue
        name_node = child.child_by_field_name("name")
        if name_node is None:
            continue
        alias_node = child.child_by_field_name("alias")
        name = _read_text(name_node, source)
        exposed = _read_text(alias_node, source) if alias_node is not None else name
        if name and exposed:
            pairs.append((name, exposed))
    return pairs


def _js_has_type_keyword(node) -> bool:
    return any(child.type == "type" and not child.is_named for child in node.children)

def _js_export_clause(node):
    for child in node.children:
        if child.type == "export_clause":
            return child
    return None

def _js_export_statement_is_star(node) -> bool:
    return any(child.type == "*" for child in node.children)


def _js_export_statement_is_type_only(node, source: bytes) -> bool:
    if _js_has_type_keyword(node):
        return True
    # TypeScript 0.23 recovers `export type *` with an ERROR at `type`.
    return _js_export_statement_is_star(node) and any(
        child.type == "ERROR" and _read_text(child, source) == "type" for child in node.named_children
    )


def _js_in_owned_body(node, body_ranges: set[tuple[int, int]]) -> bool:
    while node is not None:
        if (node.start_byte, node.end_byte) in body_ranges:
            return True
        node = node.parent
    return False

def _js_namespace_export_name(node, source: bytes) -> str | None:
    for child in node.children:
        if child.type != "namespace_export":
            continue
        for sub in child.children:
            if sub.type == "identifier":
                return _read_text(sub, source) or None
    return None

def _js_lexical_aliases(node, source: bytes) -> list[tuple[str, str]]:
    aliases: list[tuple[str, str]] = []
    if node.type != "lexical_declaration":
        return aliases
    for child in node.children:
        if child.type != "variable_declarator":
            continue
        name_node = child.child_by_field_name("name")
        value_node = child.child_by_field_name("value")
        if (
            name_node is not None
            and value_node is not None
            and value_node.type in ("identifier", "type_identifier")
        ):
            aliases.append((_read_text(name_node, source), _read_text(value_node, source)))
    return aliases

def _js_exported_declaration_names(node, source: bytes) -> list[str]:
    names: list[str] = []
    declaration = node.child_by_field_name("declaration")
    if declaration is None:
        return names

    if declaration.type in ("lexical_declaration", "variable_declaration"):
        # Preserve legacy aggregate-pattern facts for identifier-valued lexical
        # declarations; individual destructured bindings are a separate feature.
        names.extend(alias for alias, _target in _js_lexical_aliases(declaration, source))
        for declarator in declaration.named_children:
            if declarator.type != "variable_declarator":
                continue
            name_node = declarator.child_by_field_name("name")
            if name_node is not None and name_node.type == "identifier":
                name = _read_text(name_node, source)
                if name not in names:
                    names.append(name)
        return names

    if declaration.type in (
        "class_declaration",
        "abstract_class_declaration",
        "interface_declaration",
        "type_alias_declaration",
        "function_declaration",
    ):
        name_node = declaration.child_by_field_name("name")
        if name_node is not None:
            names.append(_read_text(name_node, source))
    return names

def _js_default_import_name(node, source: bytes) -> str | None:
    """Local binding of a default import: the `Foo` in `import Foo from './x'`.

    The default binding is a bare identifier child of the import_clause (named
    imports live in a `named_imports` node, namespace imports in a
    `namespace_import` node), so it is also picked up from the mixed form
    `import Foo, { Bar } from './x'`.
    """
    for child in node.children:
        if child.type == "import_clause":
            for sub in child.children:
                if sub.type == "identifier":
                    return _read_text(sub, source)
    return None

def _js_namespace_import_name(node, source: bytes) -> str | None:
    """Local binding of a namespace import: the `Foo` in `import * as Foo from './x'`."""
    for child in node.children:
        if child.type == "import_clause":
            for sub in child.children:
                if sub.type == "namespace_import":
                    for nested in sub.children:
                        if nested.type == "identifier":
                            return _read_text(nested, source) or None
        elif child.type == "namespace_import":
            for sub in child.children:
                if sub.type == "identifier":
                    return _read_text(sub, source) or None
    return None

def _js_default_export_name(node, source: bytes) -> str | None:
    """Local name of a default export, or None for anonymous defaults.

    Handles `export default class Foo {}`, `export default function foo() {}`,
    `export default abstract class Foo {}` (name on the `declaration` field) and
    `export default Foo` (an identifier on the `value` field). Anonymous defaults
    (`export default class {}`, `export default {...}`) have no resolvable symbol
    and return None; the members of an anonymous default object are resolved
    separately by :func:`_js_default_object_members`.
    """
    if not any(child.type == "default" for child in node.children):
        return None
    declaration = node.child_by_field_name("declaration")
    if declaration is not None:
        name_node = declaration.child_by_field_name("name")
        return _read_text(name_node, source) if name_node is not None else None
    value = node.child_by_field_name("value")
    if value is not None and value.type == "identifier":
        return _read_text(value, source)
    return None

def _js_default_object_members(path: Path) -> dict[str, tuple[str, str]]:
    """Static methods of a direct default-exported object that resolve to an
    existing node. Only members we can bind to a real node are returned."""
    parsed = _parse_js_tree(path)
    if parsed is None:
        return {}
    source, root_node = parsed
    for node in root_node.named_children:
        if node.type != "export_statement" or not any(
            child.type == "default" for child in node.children
        ):
            continue
        value = node.child_by_field_name("value")
        if value is None or value.type != "object":
            continue
        members: dict[str, tuple[str, str]] = {}
        seen: set[str] = set()
        for prop in value.named_children:
            if prop.type == "comment":
                continue
            key = prop.child_by_field_name("name") or prop.child_by_field_name("key")
            # A spread or computed key can override any method, so do not add an
            # edge on the strength of a same-named node alone.
            if key is None or key.type not in ("property_identifier", "string"):
                return {}
            raw_name = _read_text(key, source)
            if "\\" in raw_name:
                return {}
            name = raw_name[1:-1] if key.type == "string" else raw_name
            if name in seen:
                members.pop(name, None)
                continue
            seen.add(name)
            if prop.type == "method_definition" and not any(
                child.type in ("get", "set") for child in prop.children
            ):
                members[name] = (f"{raw_name}()", f"L{prop.start_point[0] + 1}")
        return members
    return {}


def _js_top_level_function_bodies(path: Path, root_node, source: bytes) -> list[tuple[str, object]]:
    bodies: list[tuple[str, object]] = []
    stem = _file_stem(path)
    # A top-level `export function f(){}` / `export const g = () => {}` is an
    # export_statement WRAPPING the declaration, not a bare program child, so
    # scanning only direct children missed every exported function — and the
    # calls inside them never became `uses` facts, so an aliased-import call
    # (`import { bar as baz }; baz()`) never resolved through the import table
    # (#3346). Unwrap a non-re-export export_statement to its inner declaration
    # so exported and non-exported functions are treated identically.
    top_nodes: list = []
    for node in root_node.children:
        if node.type == "export_statement" and not any(
            c.type == "string" for c in node.children  # `export ... from '...'` is a re-export
        ):
            top_nodes.extend(
                c for c in node.children
                if c.type in ("function_declaration", "lexical_declaration")
            )
        else:
            top_nodes.append(node)
    for node in top_nodes:
        if node.type == "function_declaration":
            name_node = node.child_by_field_name("name")
            body = node.child_by_field_name("body")
            if name_node is not None and body is not None:
                bodies.append((_make_id(stem, _read_text(name_node, source)), body))
            continue
        if node.type != "lexical_declaration":
            continue
        for child in node.children:
            if child.type != "variable_declarator":
                continue
            name_node = child.child_by_field_name("name")
            value_node = child.child_by_field_name("value")
            if (
                name_node is not None
                and value_node is not None
                and value_node.type == "arrow_function"
            ):
                bodies.append((_make_id(stem, _read_text(name_node, source)), value_node))
    return bodies

def _js_call_identifier(node, source: bytes) -> str | None:
    if node.type != "call_expression":
        return None
    function_node = node.child_by_field_name("function")
    if function_node is None:
        for child in node.children:
            if child.is_named:
                function_node = child
                break
    if function_node is not None and function_node.type in ("identifier", "type_identifier"):
        return _read_text(function_node, source)
    return None

_JS_PRIMITIVE_TYPES = frozenset({
    "string", "number", "boolean", "any", "unknown", "void", "never",
    "object", "null", "undefined", "bigint", "symbol", "this",
})

def _is_js_dotted_identifier(text: str) -> bool:
    return bool(text) and all(
        part.replace("$", "_").isidentifier() for part in text.split(".")
    )


def _ts_heritage_clause_entries(clause_node, source: bytes) -> list[str]:
    """Return base/interface type names from an extends_clause or implements_clause."""
    out: list[str] = []
    for child in clause_node.children:
        if not child.is_named:
            continue
        if child.type in ("identifier", "type_identifier", "nested_type_identifier", "member_expression"):
            name = _read_text(child, source)
            if _is_js_dotted_identifier(name):
                out.append(name)
        elif child.type == "generic_type":
            name_node = child.child_by_field_name("name")
            if name_node is None:
                for sub in child.children:
                    if sub.type in ("type_identifier", "nested_type_identifier", "identifier", "member_expression"):
                        name_node = sub
                        break
            if name_node is not None:
                text = _read_text(name_node, source)
                if _is_js_dotted_identifier(text):
                    out.append(text)
    return out

_TS_GENERIC_DECL_TYPES = frozenset({
    "class_declaration",
    "abstract_class_declaration",
    "class",
    "interface_declaration",
    "method_definition",
    "method_signature",
    "abstract_method_signature",
    "function_declaration",
    "function_signature",
    "function_expression",
    "arrow_function",
    "type_alias_declaration",
})


def _ts_collect_type_param_names(decl_node, source: bytes) -> set[str]:
    names: set[str] = set()
    for child in decl_node.children:
        if child.type != "type_parameters":
            continue
        for param in child.children:
            if param.type != "type_parameter":
                continue
            name_node = param.child_by_field_name("name")
            if name_node is None:
                name_node = next((c for c in param.children if c.type == "type_identifier"), None)
            if name_node is not None:
                name = _read_text(name_node, source).strip()
                if name:
                    names.add(name)
    return names


def _ts_type_parameters_in_scope(node, source: bytes) -> frozenset[str]:
    names: set[str] = set()
    cur = node
    while cur is not None:
        if cur.type in _TS_GENERIC_DECL_TYPES:
            names.update(_ts_collect_type_param_names(cur, source))
        cur = cur.parent
    return frozenset(names)


def _ts_collect_type_refs(
    node,
    source: bytes,
    generic: bool,
    out: list[tuple[str, str]],
    skip: frozenset[str] = frozenset(),
) -> None:
    """Walk a TS type annotation tree; append (name, role) tuples.

    role is 'type' for the outermost type position and 'generic_arg' for entries
    that appear inside `type_arguments`.
    """
    if node is None:
        return
    t = node.type
    if t == "type_annotation":
        for c in node.children:
            if c.is_named:
                _ts_collect_type_refs(c, source, generic, out, skip)
        return
    if t in ("type_identifier", "identifier"):
        name = _read_text(node, source)
        if name and name not in _JS_PRIMITIVE_TYPES and name not in skip:
            out.append((name, "generic_arg" if generic else "type"))
        return
    if t == "nested_type_identifier":
        tail = _read_text(node, source).rsplit(".", 1)[-1]
        if tail and tail not in _JS_PRIMITIVE_TYPES:
            out.append((tail, "generic_arg" if generic else "type"))
        return
    if t == "generic_type":
        name_node = node.child_by_field_name("name")
        if name_node is not None:
            text = _read_text(name_node, source).rsplit(".", 1)[-1]
            unqualified = name_node.type != "nested_type_identifier"
            if text and text not in _JS_PRIMITIVE_TYPES and not (unqualified and text in skip):
                out.append((text, "generic_arg" if generic else "type"))
        else:
            for c in node.children:
                if c.type in ("type_identifier", "nested_type_identifier"):
                    text = _read_text(c, source).rsplit(".", 1)[-1]
                    unqualified = c.type == "type_identifier"
                    if text and text not in _JS_PRIMITIVE_TYPES and not (unqualified and text in skip):
                        out.append((text, "generic_arg" if generic else "type"))
                    break
        for c in node.children:
            if c.type == "type_arguments":
                for sub in c.children:
                    if sub.is_named:
                        _ts_collect_type_refs(sub, source, True, out, skip)
        return
    if node.is_named:
        for c in node.children:
            if c.is_named:
                _ts_collect_type_refs(c, source, generic, out, skip)

def _ts_walk_class_members(class_node, source: bytes, path: Path, class_nid: str,
                            facts: _SymbolResolutionFacts) -> None:
    """Emit type-relation and type-reference use facts for a class declaration node."""
    line = class_node.start_point[0] + 1
    for child in class_node.children:
        if child.type == "class_heritage":
            saw_clause = False
            for clause in child.children:
                if clause.type == "extends_clause":
                    saw_clause = True
                    for name in _ts_heritage_clause_entries(clause, source):
                        facts.uses.append(
                            _SymbolUseFact(path, class_nid, name, "inherits", "type",
                                           clause.start_point[0] + 1)
                        )
                elif clause.type == "implements_clause":
                    saw_clause = True
                    for name in _ts_heritage_clause_entries(clause, source):
                        facts.uses.append(
                            _SymbolUseFact(path, class_nid, name, "implements", "type",
                                           clause.start_point[0] + 1)
                        )
            if not saw_clause:
                # The JavaScript grammar carries the base directly under
                # class_heritage (`extends Base` -> [extends, identifier]) with no
                # extends_clause/implements_clause wrapper like the TypeScript
                # grammar. Treat the heritage node itself as the extends clause so
                # `class Derived extends Base {}` in a .js file still emits an
                # inherits edge. Mirrors the extends_type_clause branch below.
                for name in _ts_heritage_clause_entries(child, source):
                    facts.uses.append(
                        _SymbolUseFact(path, class_nid, name, "inherits", "type",
                                       child.start_point[0] + 1)
                    )
        elif child.type == "extends_type_clause":
            # Interface heritage (`interface A extends B, C`) is an
            # extends_type_clause node, NOT a class_heritage. Its base entries
            # are the same node types extends_clause holds, so the helper is
            # reusable. Without this branch interface inheritance is dropped (#1095).
            for name in _ts_heritage_clause_entries(child, source):
                facts.uses.append(
                    _SymbolUseFact(path, class_nid, name, "inherits", "type",
                                   child.start_point[0] + 1)
                )

    body = class_node.child_by_field_name("body")
    if body is None:
        return

    class_skip = _ts_type_parameters_in_scope(class_node, source)
    for member in body.children:
        m_line = member.start_point[0] + 1
        if member.type in ("method_definition", "method_signature", "abstract_method_signature"):
            name_node = member.child_by_field_name("name")
            if name_node is None:
                continue
            method_name = _read_text(name_node, source)
            method_nid = _make_id(class_nid, method_name)
            method_skip = _ts_type_parameters_in_scope(member, source)
            params = member.child_by_field_name("parameters")
            if params is not None:
                for p in params.children:
                    if p.type not in ("required_parameter", "optional_parameter"):
                        continue
                    type_anno = p.child_by_field_name("type")
                    if type_anno is None:
                        continue
                    refs: list[tuple[str, str]] = []
                    _ts_collect_type_refs(type_anno, source, False, refs, method_skip)
                    for name, role in refs:
                        ctx = "generic_arg" if role == "generic_arg" else "parameter_type"
                        facts.uses.append(
                            _SymbolUseFact(path, method_nid, name, "references", ctx, m_line)
                        )
            return_type = member.child_by_field_name("return_type")
            if return_type is not None:
                refs = []
                _ts_collect_type_refs(return_type, source, False, refs, method_skip)
                for name, role in refs:
                    ctx = "generic_arg" if role == "generic_arg" else "return_type"
                    facts.uses.append(
                        _SymbolUseFact(path, method_nid, name, "references", ctx, m_line)
                    )
        elif member.type in ("public_field_definition", "property_signature"):
            type_anno = None
            for c in member.children:
                if c.type == "type_annotation":
                    type_anno = c
                    break
            if type_anno is None:
                continue
            refs = []
            _ts_collect_type_refs(type_anno, source, False, refs, class_skip)
            for name, role in refs:
                ctx = "generic_arg" if role == "generic_arg" else "field"
                facts.uses.append(
                    _SymbolUseFact(path, class_nid, name, "references", ctx, m_line)
                )

def _js_require_call_and_specifier(value_node, source: bytes):
    """Return ``(call_node, raw_specifier)`` for a literal ``require('...')``
    (or ``require('...').x``), else ``None``.

    Name-checks the callee the same way ``_require_imports_js`` / ``_js_value_is_require``
    do, so a ``factory()`` call is never treated as an import (#4634).
    """
    if value_node is None:
        return None
    node = value_node
    if node.type == "member_expression":
        node = node.child_by_field_name("object")
        if node is None:
            return None
    if node.type != "call_expression":
        return None
    fn = node.child_by_field_name("function")
    if fn is None or fn.type != "identifier" or _read_text(fn, source) != "require":
        return None
    args = node.child_by_field_name("arguments")
    if args is None:
        return None
    raw = None
    for arg in args.children:
        if arg.type == "string":
            raw = _read_text(arg, source).strip("'\"` ")
            break
    if not raw:
        return None
    return node, raw


def _js_cjs_require_bindings(declarator, source: bytes) -> list[tuple[str, str]]:
    """``(local_name, imported_name)`` for a whole-module ``require`` declarator.

    Only ``const/let/var X = require('./m')`` (not ``require('./m').y`` or
    ``const { X } = require('./m')``). Those other forms already get structural
    ``imports`` edges from ``_require_imports_js``; minting SymbolImportFacts for
    them would also resolve call-uses through the symbol pass and regress the
    EXTRACTED ``confidence_score`` path for destructured requires (#4688 / #4634).
    Whole-module bindings are recorded as default imports, matching ESM
    ``import X from './m'``, as well as namespace imports for member calls (#5114).
    """
    value = declarator.child_by_field_name("value")
    if value is None or value.type != "call_expression":
        return []
    req = _js_require_call_and_specifier(value, source)
    if req is None:
        return []
    name_node = declarator.child_by_field_name("name")
    if name_node is None or name_node.type != "identifier":
        return []
    local = _read_text(name_node, source)
    if not local:
        return []
    return [(local, "*"), (local, "default")]


def _js_cjs_default_export_local(right, source: bytes) -> str | None:
    """Local name of a ``module.exports = <expr>`` RHS, if resolvable.

    Walks through chained assignments (``module.exports = exports = Foo``) to the
    final RHS — an intermediate ``exports = …`` left is not the exported binding.
    """
    node = right
    while node is not None and node.type == "assignment_expression":
        node = node.child_by_field_name("right")
    if node is None:
        return None
    if node.type == "identifier":
        return _read_text(node, source) or None
    if node.type in (
        "class", "class_declaration", "function", "function_declaration",
        "generator_function", "generator_function_declaration",
    ):
        name_node = node.child_by_field_name("name")
        if name_node is not None:
            return _read_text(name_node, source) or None
    return None


def _js_cjs_export_facts(node, source: bytes, path: Path) -> list[_SymbolExportFact]:
    """Export facts for CommonJS ``module.exports`` / ``exports.X`` assignments.

    Whole-module ``module.exports = Name`` is recorded as a default export so a
    ``const X = require('./m')`` import resolves through the same alias path as
    ESM ``import X from './m'`` (#4688). Named property assignments
    (``exports.Foo = …`` / ``module.exports.Foo = …``) become named exports.

    Bare ``exports = Name`` is intentionally ignored: in CommonJS that only
    rebinds the local ``exports`` binding and does not change what ``require()``
    returns (unlike ``module.exports = Name``).
    """
    if node.type != "expression_statement":
        return []
    assign = next((c for c in node.children if c.type == "assignment_expression"), None)
    if assign is None:
        return []
    left = assign.child_by_field_name("left")
    right = assign.child_by_field_name("right")
    if left is None or right is None:
        return []
    line = node.start_point[0] + 1
    left_str = _read_text(left, source)
    out: list[_SymbolExportFact] = []
    if left_str == "module.exports":
        local = _js_cjs_default_export_local(right, source)
        if local:
            out.append(
                _SymbolExportFact(path, "default", line, local_name=local)
            )
            # Also expose the binding under its own name so a same-named
            # ``require`` without a default walk still finds it, and so
            # ``module.exports = Generator`` remains visible as ``Generator``.
            if local != "default":
                out.append(
                    _SymbolExportFact(path, local, line, local_name=local)
                )
        elif right.type == "object":
            for prop in right.children:
                if prop.type == "shorthand_property_identifier":
                    name = _read_text(prop, source)
                    if name:
                        out.append(
                            _SymbolExportFact(path, name, line, local_name=name)
                        )
                elif prop.type == "method_definition":
                    name_node = prop.child_by_field_name("name")
                    if name_node is not None:
                        name = _read_text(name_node, source)
                        if name:
                            out.append(
                                _SymbolExportFact(path, name, line, local_name=name)
                            )
                elif prop.type == "pair":
                    key = prop.child_by_field_name("key")
                    val = prop.child_by_field_name("value")
                    if key is None:
                        continue
                    exported = _read_text(key, source)
                    local_name = None
                    if val is not None and val.type == "identifier":
                        local_name = _read_text(val, source) or None
                    if exported:
                        out.append(
                            _SymbolExportFact(
                                path, exported, line, local_name=local_name or exported
                            )
                        )
        return out
    if left.type != "member_expression":
        return []
    # exports.Foo = ...  /  module.exports.Foo = ...
    obj = left.child_by_field_name("object")
    prop = left.child_by_field_name("property")
    if obj is None or prop is None:
        return []
    exported = _read_text(prop, source)
    if not exported:
        return []
    obj_str = _read_text(obj, source)
    if obj_str not in ("exports", "module.exports"):
        return []
    local = _js_cjs_default_export_local(right, source) or exported
    out.append(_SymbolExportFact(path, exported, line, local_name=local))
    return out


# Node types the whole-tree passes of _collect_js_symbol_resolution_facts
# filter on.
_JS_FACT_NODE_TYPES = frozenset({
    "export_statement",
    "import_statement",
    "lexical_declaration",
    "variable_declaration",
    "expression_statement",
    "class_declaration",
    "abstract_class_declaration",
    "interface_declaration",
})


def _collect_js_module_value_bindings(path: Path, root_node, source: bytes, facts: _SymbolResolutionFacts) -> None:
    for statement in root_node.named_children:
        declaration = statement
        if statement.type == "export_statement":
            declaration = statement.child_by_field_name("declaration")
        if declaration is None:
            continue
        if declaration.type in ("function_declaration", "generator_function_declaration"):
            name_node = declaration.child_by_field_name("name")
            if name_node is not None:
                facts.js_module_function_lines.add((
                    path, _read_text(name_node, source), declaration.start_point[0] + 1,
                ))
        elif declaration.type == "lexical_declaration":
            kind = declaration.child_by_field_name("kind")
            if kind is not None and kind.type == "const":
                for alias, target in _js_lexical_aliases(declaration, source):
                    facts.js_module_value_aliases.add((path, alias, target))


def _js_facts_for_chunk_task(
    task: tuple[list[Path], dict[Path, _TsCallableScopeFacts], list[dict], bool],
) -> tuple[_SymbolResolutionFacts, list[_SymbolUseFact]]:
    """Pool task: the serial collector over one contiguous run of files."""
    paths, ts_callable_scopes, raw_calls, collect_runtime_bindings = task
    facts, member_facts = _SymbolResolutionFacts(), _SymbolResolutionFacts()
    _collect_js_symbol_resolution_facts(
        paths, facts, ts_callable_scopes=ts_callable_scopes, raw_calls=raw_calls,
        collect_runtime_bindings=collect_runtime_bindings, member_facts=member_facts,
    )
    return facts, member_facts.uses


def _js_facts_worker_init(language_overrides: dict[str, str]) -> None:
    """Pool initializer: spawned workers start with no overrides or raised recursion limit."""
    import gc

    from graphify.extract import _raise_recursion_limit

    set_language_overrides(language_overrides)
    _raise_recursion_limit()
    # A forked worker shares the parent's whole extraction heap. A cyclic
    # collection walking it would write to every inherited object and copy
    # those pages into the worker; none of it is garbage here.
    gc.freeze()


def _js_facts_parallel(
    js_paths: list[Path],
    ts_callable_scopes: dict[Path, _TsCallableScopeFacts],
    scope_calls: dict[str, list[dict]],
    collect_runtime_bindings: bool,
    workers: int,
) -> list[tuple[_SymbolResolutionFacts, list[_SymbolUseFact]]] | None:
    """Per-chunk JS/TS facts via a process pool, in ``js_paths`` order."""
    import concurrent.futures

    try:
        from graphify.extract import _spawn_cannot_reimport_main

        if _spawn_cannot_reimport_main():
            return None
    except Exception:
        pass
    # Each task ships only its own files' scopes and scoped calls. The corpus-wide
    # runtime-binding switch is decided here, not from a chunk's own scopes.
    size = max(1, -(-len(js_paths) // (workers * 4)))
    tasks = []
    for start in range(0, len(js_paths), size):
        chunk = js_paths[start:start + size]
        tasks.append((
            chunk,
            {path: ts_callable_scopes[path] for path in chunk if path in ts_callable_scopes},
            [call for name in dict.fromkeys(map(str, chunk)) for call in scope_calls.get(name, ())],
            collect_runtime_bindings,
        ))
    try:
        with concurrent.futures.ProcessPoolExecutor(
            max_workers=workers,
            initializer=_js_facts_worker_init,
            initargs=(get_language_overrides(),),
        ) as pool:
            return list(pool.map(_js_facts_for_chunk_task, tasks))
    except Exception:
        return None


def _collect_js_symbol_resolution_facts(
    paths: list[Path], facts: _SymbolResolutionFacts, *,
    ts_callable_scopes: dict[Path, _TsCallableScopeFacts] | None = None,
    raw_calls: list[dict] | None = None,
    exports_only: bool = False,
    collect_runtime_bindings: bool = False,
    member_facts: _SymbolResolutionFacts | None = None,
) -> None:
    js_paths = [
        path for path in paths
        if effective_suffix(path) in _JS_CACHE_BYPASS_SUFFIXES
    ]
    if not js_paths:
        return
    ts_callable_scopes = ts_callable_scopes or {}
    collect_runtime_bindings |= any(
        import_alias_calls or local_alias_calls
        for _, _, import_alias_calls, local_alias_calls in ts_callable_scopes.values()
    )
    scope_calls: dict[str, list[dict]] = {}
    if ts_callable_scopes:
        scoped_files = {str(path) for path in ts_callable_scopes}
        for call in raw_calls or ():
            source_file = call.get("source_file")
            if (source_file in scoped_files and not call.get("is_member_call")
                    and not call.get("indirect")):
                scope_calls.setdefault(source_file, []).append(call)

    # Class-member uses follow all call uses, so every fact list keeps the serial order:
    # chunks merge in path order, and the member uses of every chunk go last.
    workers = 1
    if not exports_only and member_facts is None:
        workers = _fact_workers(len(js_paths), "GRAPHIFY_JS_FACT_WORKERS")
    if workers > 1:
        results = _js_facts_parallel(
            js_paths, ts_callable_scopes, scope_calls, collect_runtime_bindings, workers,
        )
        if results is not None:
            member_uses: list[_SymbolUseFact] = []
            for chunk_facts, chunk_member_uses in results:
                _extend_symbol_resolution_facts(facts, chunk_facts)
                member_uses.extend(chunk_member_uses)
            facts.uses.extend(member_uses)
            return

    # One parse per file, dropped before the next: holding every file's source and syntax tree
    # across the passes held the whole corpus (1.9 GB on Next.js).
    defer_member_uses = member_facts is not None
    member_facts = member_facts if member_facts is not None else _SymbolResolutionFacts()
    for path in js_paths:
        parsed = _parse_js_tree(path)
        if parsed is None:
            continue
        source, root_node = parsed
        owned_bodies, local_offsets, import_alias_calls, local_alias_calls = ts_callable_scopes.get(
            path, ({}, [], [], []))
        scoped_imports: dict[str, list[tuple[Path, str]]] = {}
        if collect_runtime_bindings:
            _collect_js_module_value_bindings(_resolve_cached(path), root_node, source, facts)
        candidates = _walk_js_tree(root_node)
        if exports_only:
            # `export const A = B` nests its declaration in the export statement.
            # Without it, an alias to an imported B would be missed.
            candidates = [
                node for statement in root_node.named_children
                for node in (statement, statement.child_by_field_name("declaration"))
            ]
        indexed = [
            node for node in candidates
            if node is not None and node.type in _JS_FACT_NODE_TYPES
        ]

        for node in indexed:
            if node.type == "export_statement" and not exports_only:
                for name in _js_exported_declaration_names(node, source):
                    facts.declarations.append(
                        _SymbolDeclarationFact(path, name, node.start_point[0] + 1)
                    )

            if node.type == "expression_statement":
                facts.exports.extend(_js_cjs_export_facts(node, source, path))
                continue

            if node.type in ("lexical_declaration", "variable_declaration"):
                # CommonJS `const/let/var X = require('./m')` is an import alias,
                # not a local declaration. Without a SymbolImportFact here,
                # `class A extends X` has nothing to resolve through after #4634
                # stopped minting a shadow binding node (#4688).
                for child in node.children:
                    if child.type != "variable_declarator":
                        continue
                    bindings = _js_cjs_require_bindings(child, source)
                    if not bindings:
                        continue
                    req = _js_require_call_and_specifier(
                        child.child_by_field_name("value"), source
                    )
                    if req is None:
                        continue
                    _call, raw_module = req
                    target_path = _resolve_js_module_path(raw_module, path.parent)
                    if target_path is None:
                        continue
                    target_path = _resolve_cached(target_path)
                    line = node.start_point[0] + 1
                    for local_name, imported_name in bindings:
                        facts.imports.append(
                            _SymbolImportFact(
                                path,
                                local_name,
                                target_path,
                                imported_name,
                                line,
                            )
                        )
                continue

            if node.type != "import_statement":
                continue
            raw_module = _js_module_specifier(node, source)
            if raw_module is None:
                continue
            target_path = _resolve_js_module_path(raw_module, path.parent)
            if target_path is None:
                continue
            target_path = _resolve_cached(target_path)
            runtime_import = collect_runtime_bindings and node.parent == root_node and not _js_has_type_keyword(node)
            type_imports = (
                set(_js_named_specifiers(node, source, "import_specifier", type_only=True)) if runtime_import else set()
            )
            named_imports = _js_named_specifiers(node, source, "import_specifier")
            for imported_name, local_name in named_imports:
                runtime_binding = runtime_import and (imported_name, local_name) not in type_imports
                facts.imports.append(
                    _SymbolImportFact(
                        path,
                        local_name,
                        target_path,
                        imported_name,
                        node.start_point[0] + 1,
                        runtime_module_binding=runtime_binding,
                    )
                )
                if import_alias_calls and runtime_binding:
                    scoped_imports.setdefault(local_name, []).append((target_path, imported_name))
            default_local = _js_default_import_name(node, source)
            if default_local is not None:
                facts.imports.append(
                    _SymbolImportFact(
                        path,
                        default_local,
                        target_path,
                        "default",
                        node.start_point[0] + 1,
                        runtime_module_binding=runtime_import,
                    )
                )
                if import_alias_calls and runtime_import:
                    scoped_imports.setdefault(default_local, []).append((target_path, "default"))
            namespace_local = _js_namespace_import_name(node, source)
            if namespace_local is not None:
                facts.imports.append(
                    _SymbolImportFact(
                        path,
                        namespace_local,
                        target_path,
                        "*",
                        node.start_point[0] + 1,
                    )
                )
            # TS `import X = require("./m")` — same default-import shape as
            # `const X = require("./m")` (#4688).
            for child in node.children:
                if child.type != "import_require_clause":
                    continue
                local_node = next(
                    (c for c in child.children if c.type == "identifier"), None
                )
                if local_node is None:
                    continue
                local_name = _read_text(local_node, source)
                if local_name:
                    facts.imports.append(
                        _SymbolImportFact(
                            path,
                            local_name,
                            target_path,
                            "*",
                            node.start_point[0] + 1,
                        )
                    )
                    facts.imports.append(
                        _SymbolImportFact(
                            path,
                            local_name,
                            target_path,
                            "default",
                            node.start_point[0] + 1,
                        )
                    )

        skip_ranges = set(owned_bodies.values())
        for node in indexed:
            if node.type != "lexical_declaration" or (skip_ranges and _js_in_owned_body(node, skip_ranges)):
                continue
            for alias, target in _js_lexical_aliases(node, source):
                facts.aliases.append(
                    _SymbolAliasFact(path, alias, target, node.start_point[0] + 1)
                )

        for node in indexed:
            if node.type != "export_statement":
                continue

            raw_module = _js_module_specifier(node, source)
            export_clause = _js_export_clause(node)
            # `export type { X } from ...` / `export type * from ...`: the
            # statement-level `type` keyword is a bare anonymous child; the
            # default binding NAMED type sits inside the clause instead (#3123).
            stmt_type_only = _js_export_statement_is_type_only(node, source)
            if raw_module is not None:
                target_path = _resolve_js_module_path(raw_module, path.parent)
                if target_path is None:
                    continue
                target_path = _resolve_cached(target_path)
                namespace_name = _js_namespace_export_name(node, source)
                if namespace_name is not None:
                    facts.namespace_exports.append(
                        _NamespaceExportFact(
                            path,
                            namespace_name,
                            target_path,
                            node.start_point[0] + 1,
                            type_only=stmt_type_only,
                        )
                    )
                elif _js_export_statement_is_star(node):
                    facts.star_exports.append(
                        _StarExportFact(path, target_path, node.start_point[0] + 1,
                                        type_only=stmt_type_only)
                    )
                if export_clause is not None:
                    type_specifiers = set(_js_named_specifiers(export_clause, source, "export_specifier", type_only=True))
                    for original_name, exported_name in _js_named_specifiers(export_clause, source, "export_specifier"):
                        facts.exports.append(
                            _SymbolExportFact(
                                path,
                                exported_name,
                                node.start_point[0] + 1,
                                target_path=target_path,
                                target_name=original_name,
                                type_only=stmt_type_only or (original_name, exported_name) in type_specifiers,
                            )
                        )
                continue

            if export_clause is not None:
                type_specifiers = set(_js_named_specifiers(export_clause, source, "export_specifier", type_only=True))
                for local_name, exported_name in _js_named_specifiers(
                    export_clause, source, "export_specifier"
                ):
                    facts.exports.append(
                        _SymbolExportFact(
                            path,
                            exported_name,
                            node.start_point[0] + 1,
                            local_name=local_name,
                            type_only=stmt_type_only or (local_name, exported_name) in type_specifiers,
                        )
                    )
                continue

            declaration = node.child_by_field_name("declaration")
            type_declaration = declaration is not None and declaration.type in ("interface_declaration", "type_alias_declaration")
            for exported_name in _js_exported_declaration_names(node, source):
                facts.exports.append(
                    _SymbolExportFact(
                        path,
                        exported_name,
                        node.start_point[0] + 1,
                        local_name=exported_name,
                        type_declaration=type_declaration,
                    )
                )

            # `export default class Foo {}` / `export default foo` exposes the
            # symbol under the name "default"; record that so a default import
            # (imported_name="default") resolves to it. `export { X as default }`
            # is already handled via the export_clause path above.
            default_name = _js_default_export_name(node, source)
            if default_name is not None:
                facts.exports.append(
                    _SymbolExportFact(
                        path,
                        "default",
                        node.start_point[0] + 1,
                        local_name=default_name,
                    )
                )

        if exports_only:
            continue
        skip_calls = set(local_offsets)
        for source_id, body in _js_top_level_function_bodies(path, root_node, source):
            for node in _walk_js_tree(body, skip_ranges=skip_ranges):
                imported_name = _js_call_identifier(node, source)
                if imported_name is None or node.start_byte in skip_calls:
                    continue
                facts.uses.append(
                    _SymbolUseFact(
                        path,
                        source_id,
                        imported_name,
                        "calls",
                        "call",
                        node.start_point[0] + 1,
                    )
                )

        # The structural pass already walked each explicitly owned callable
        # with its correct caller and filtered shadowed lexical bindings.
        for call in scope_calls.get(str(path), ()):
            if call["caller_nid"] in owned_bodies:
                facts.uses.append(_SymbolUseFact(
                    path, call["caller_nid"], call["callee"], "calls", "call",
                    int(call["source_location"].removeprefix("L")),
                ))

        for caller_id, imported_name, line in import_alias_calls:
            origins = scoped_imports.get(imported_name, ())
            if len(origins) == 1:
                facts.uses.append(_SymbolUseFact(
                    path, caller_id, imported_name, "calls", "call", line, scoped_import=origins[0],
                ))

        for caller_id, target_name, line in local_alias_calls:
            facts.uses.append(_SymbolUseFact(
                path, caller_id, target_name, "calls", "call", line, scoped_local_function=True,
            ))

        stem = _file_stem(path)
        for node in indexed:
            if node.type not in (
                "class_declaration",
                "abstract_class_declaration",
                "interface_declaration",
            ):
                continue
            name_node = node.child_by_field_name("name")
            if name_node is None:
                continue
            class_name = _read_text(name_node, source)
            if not class_name:
                continue
            class_nid = _make_id(stem, class_name)
            _ts_walk_class_members(node, source, path, class_nid, member_facts)
    if not defer_member_uses:
        facts.uses.extend(member_facts.uses)

def _parse_python_tree(path: Path):
    """Parse one Python file to ``(source, root_node)``, or ``None`` on any error.

    Not memoized. Each resolution pass parses a file, walks it, and drops it
    before the next file, so only one tree is alive at a time. A shared memo
    (#3502) pinned up to 2,048 trees plus their cached ``Node`` wrappers
    (~775 MB on django) and still missed on every file of a corpus with more
    than 2,048 ``.py`` files, because the second pass walks in the same order
    as the first.
    """
    try:
        import tree_sitter_python as tspython
        from tree_sitter import Language, Parser
        source = _read_source_bytes(path, warn=False)
        parser = Parser(Language(tspython.language()))
        return source, parser.parse(source).root_node
    except Exception:
        return None

def _walk_python_tree(node, *, skip_nested_bodies: bool = False):
    """Preorder walk of a tree-sitter tree, iteratively.

    The recursive ``yield from`` form built one suspended generator frame per
    ancestor and re-propagated every node up the whole chain — ~25M frame
    resumptions on a 364-file corpus for ~2.8M actual nodes. An explicit stack
    yields each node exactly once in the identical preorder (children pushed
    reversed so the first child pops first).
    """
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        if skip_nested_bodies and current.type in ("function_definition", "class_definition", "lambda"):
            body = current.child_by_field_name("body")
            stack.extend(child for child in reversed(current.children) if child != body)
        else:
            stack.extend(reversed(current.children))

@functools.cache
def _python_reference_queries():
    """Compiled once: the nodes ``_resolve_cross_file_imports`` acts on.

    Capturing them in C replaces a Python walk over every node of every file.
    Captures are not returned in document order, so callers sort them.
    """
    import tree_sitter_python as tspython
    from tree_sitter import Language, Query
    language = Language(tspython.language())
    structure = Query(
        language,
        "(import_from_statement) @import (class_definition) @definition (function_definition) @definition",
    )
    return structure, Query(language, "(identifier) @identifier")

def _python_import_from_module(node, source: bytes) -> tuple[int, str] | None:
    level = 0
    module_name = ""
    for child in node.children:
        if child.type == "import":
            break
        if child.type == "relative_import":
            raw = _read_text(child, source)
            level = len(raw) - len(raw.lstrip("."))
            remainder = raw.lstrip(".")
            if remainder:
                module_name = remainder
            for sub in child.children:
                if sub.type == "dotted_name":
                    module_name = _read_text(sub, source)
        elif child.type == "dotted_name":
            module_name = _read_text(child, source)
    if level == 0 and not module_name:
        return None
    return level, module_name

def _python_import_in_function(node) -> bool:
    """True when an import statement sits inside a `def`, not at module or class level."""
    parent = node.parent
    while parent is not None and parent.type != "module":
        if parent.type == "function_definition":
            return True
        parent = parent.parent
    return False

def _python_imported_names(node, source: bytes) -> list[tuple[str, str]]:
    names: list[tuple[str, str]] = []
    past_import = False
    for child in node.children:
        if child.type == "import":
            past_import = True
            continue
        if not past_import:
            continue
        if child.type == "dotted_name":
            name = _read_text(child, source)
            names.append((name, name.split(".")[0 if node.type == "import_statement" else -1]))
        elif child.type == "aliased_import":
            name_node = child.child_by_field_name("name")
            alias_node = child.child_by_field_name("alias")
            if name_node is None:
                continue
            name = _read_text(name_node, source)
            local = _read_text(alias_node, source) if alias_node is not None else name.split(".")[-1]
            names.append((name, local))
    return names

def _is_python_package_dir(directory: Path, suffixes: tuple[str, ...] = (".py",)) -> bool:
    if any(
        (directory / f"__init__{suffix}").is_file()
        and effective_suffix(directory / f"__init__{suffix}") in suffixes
        for suffix in suffixes
    ):
        return True
    return any(
        (directory / f"__init__{suffix}").is_file()
        for suffix in _declared_language_suffixes(suffixes)
        if suffix not in suffixes
    )


def _probe_declared_python_module_candidate(candidate: Path) -> Path | None:
    for suffix in _declared_language_suffixes((".py",)):
        init_path = candidate / f"__init__{suffix}"
        if init_path.is_file():
            return init_path
        if candidate.name:
            module_path = candidate.with_suffix(suffix)
            if module_path.is_file():
                return module_path
    return None


def _probe_python_module_candidate(candidate: Path) -> Path | None:
    """Resolve native Python modules and packages before declared suffixes."""
    if candidate.is_dir():
        init_path = candidate / "__init__.py"
        if init_path.is_file() and effective_suffix(init_path) == ".py":
            return init_path
    if candidate.is_file():
        return candidate
    if not candidate.name:
        return _probe_declared_python_module_candidate(candidate)
    py_candidate = candidate.with_suffix(".py")
    if py_candidate.is_file() and effective_suffix(py_candidate) == ".py":
        return py_candidate
    return _probe_declared_python_module_candidate(candidate)


# Cache: scan root (resolved str) → dotted namespace prefix or ""
_SCAN_ROOT_NAMESPACE_CACHE: dict[str, str] = {}

def _infer_scan_root_namespace(root: Path) -> str:
    """Infer the dotted Python package namespace of the scan root.

    Walks upward from `root` collecting ancestor directory names as long as each
    ancestor contains an ``__init__.py``. Stops at the first ancestor without one
    (the true package boundary). Returns the dotted namespace prefix that should
    be stripped from absolute imports that reference the scan root's own modules.

    Example: root = /repo/Company/Apps/Jobs/Team, and Company/, Apps/, Jobs/
    each contain __init__.py → returns "Company.Apps.Jobs.Team".

    Returns "" when root is already at or above the package boundary.

    Cached per resolved root path string; cleared when resolution caches are
    cleared (extract() resets caches per run).
    """
    key = str(_resolve_cached(root))
    cached_ns = _SCAN_ROOT_NAMESPACE_CACHE.get(key)
    if cached_ns is not None:
        return cached_ns

    parts: list[str] = []
    current = _resolve_cached(root)
    # Include root's own name in the namespace
    parts.append(current.name)
    parent = current.parent

    while parent != current:  # stop at filesystem root
        if not (parent / "__init__.py").is_file():
            break
        parts.append(parent.name)
        current = parent
        parent = parent.parent

    if len(parts) <= 1:
        # Root itself is the package boundary (or root IS the top-level package).
        # Only return a namespace if the root's PARENT has __init__.py (meaning
        # root is nested inside a package chain).
        _SCAN_ROOT_NAMESPACE_CACHE[key] = ""
        return ""

    parts.reverse()
    namespace = ".".join(parts)
    _SCAN_ROOT_NAMESPACE_CACHE[key] = namespace
    return namespace


# Vendored set of Python standard-library top-level module names (union of the
# 3.10 and 3.13 `sys.stdlib_module_names`). A bare `import logging` almost always
# means the stdlib module, so a loose (non-package) local file named `logging.py`
# must NOT capture that import (#4261). This is a frozen constant, NOT the host's
# live `sys.stdlib_module_names`, so extraction is deterministic across machines
# and interpreter versions regardless of the Python running graphify. A deliberate
# package shadow (`logging/__init__.py`) is still resolved — only loose modules and
# namespace dirs are refused.
_PYTHON_STDLIB_MODULE_NAMES = frozenset({
    "abc", "aifc", "annotationlib", "antigravity", "argparse", "array", "ast", "asynchat",
    "asyncio", "asyncore", "atexit", "audioop", "base64", "bdb", "binascii", "bisect",
    "builtins", "bz2", "cProfile", "calendar", "cgi", "cgitb", "chunk", "cmath", "cmd",
    "code", "codecs", "codeop", "collections", "colorsys", "compileall", "compression",
    "concurrent", "configparser", "contextlib", "contextvars", "copy", "copyreg", "crypt",
    "csv", "ctypes", "curses", "dataclasses", "datetime", "dbm", "decimal", "difflib",
    "dis", "doctest", "email", "encodings", "ensurepip", "enum", "errno", "faulthandler",
    "fcntl", "filecmp", "fileinput", "fnmatch", "fractions", "ftplib", "functools", "gc",
    "genericpath", "getopt", "getpass", "gettext", "glob", "graphlib", "grp", "gzip",
    "hashlib", "heapq", "hmac", "html", "http", "idlelib", "imaplib", "imghdr", "imp",
    "importlib", "inspect", "io", "ipaddress", "itertools", "json", "keyword", "lib2to3",
    "linecache", "locale", "logging", "lzma", "mailbox", "mailcap", "marshal", "math",
    "mimetypes", "mmap", "modulefinder", "msilib", "msvcrt", "multiprocessing", "netrc",
    "nis", "nntplib", "nt", "ntpath", "nturl2path", "numbers", "opcode", "operator",
    "optparse", "os", "ossaudiodev", "pathlib", "pdb", "pickle", "pickletools", "pipes",
    "pkgutil", "platform", "plistlib", "poplib", "posix", "posixpath", "pprint", "profile",
    "pstats", "pty", "pwd", "py_compile", "pyclbr", "pydoc", "pydoc_data", "pyexpat",
    "queue", "quopri", "random", "re", "readline", "reprlib", "resource", "rlcompleter",
    "runpy", "sched", "secrets", "select", "selectors", "shelve", "shlex", "shutil",
    "signal", "site", "smtpd", "smtplib", "sndhdr", "socket", "socketserver", "spwd",
    "sqlite3", "sre_compile", "sre_constants", "sre_parse", "ssl", "stat", "statistics",
    "string", "stringprep", "struct", "subprocess", "sunau", "symtable", "sys", "sysconfig",
    "syslog", "tabnanny", "tarfile", "telnetlib", "tempfile", "termios", "textwrap", "this",
    "threading", "time", "timeit", "tkinter", "token", "tokenize", "tomllib", "trace",
    "traceback", "tracemalloc", "tty", "turtle", "turtledemo", "types", "typing",
    "unicodedata", "unittest", "urllib", "uu", "uuid", "venv", "warnings", "wave",
    "weakref", "webbrowser", "winreg", "winsound", "wsgiref", "xdrlib", "xml", "xmlrpc",
    "zipapp", "zipfile", "zipimport", "zlib", "zoneinfo",
})


# C and C++ standard library header names as written in an angle include
# (`<functional>`, `<stdio.h>`, `<cstdio>`). An unresolved angle include of one
# of these must not bind to a same-named project header through the bare-stem
# alias index, mirroring _PYTHON_STDLIB_MODULE_NAMES for `import logging`
# (#4261, #5218).
_C_STD_HEADERS = frozenset({
    "assert.h", "complex.h", "ctype.h", "errno.h", "fenv.h", "float.h",
    "inttypes.h", "iso646.h", "limits.h", "locale.h", "math.h", "setjmp.h",
    "signal.h", "stdalign.h", "stdarg.h", "stdatomic.h", "stdbit.h", "stdbool.h",
    "stdckdint.h", "stddef.h", "stdint.h", "stdio.h", "stdlib.h", "stdnoreturn.h",
    "string.h", "tgmath.h", "threads.h", "time.h", "uchar.h", "wchar.h", "wctype.h",
})
_CPP_STD_HEADERS = frozenset({
    "algorithm", "any", "array", "atomic", "barrier", "bit", "bitset", "charconv",
    "chrono", "codecvt", "compare", "complex", "concepts", "condition_variable",
    "coroutine", "debugging", "deque", "exception", "execution", "expected",
    "filesystem", "flat_map", "flat_set", "format", "forward_list", "fstream",
    "functional", "future", "generator", "hazard_pointer", "initializer_list",
    "inplace_vector", "iomanip", "ios", "iosfwd", "iostream", "istream", "iterator",
    "latch", "limits", "linalg", "list", "locale", "map", "mdspan", "memory",
    "memory_resource", "mutex", "new", "numbers", "numeric", "optional", "ostream",
    "print", "queue", "random", "ranges", "ratio", "rcu", "regex", "scoped_allocator",
    "semaphore", "set", "shared_mutex", "simd", "source_location", "span",
    "spanstream", "sstream", "stack", "stacktrace", "stdexcept", "stdfloat",
    "stop_token", "streambuf", "string", "string_view", "strstream", "syncstream",
    "system_error", "text_encoding", "thread", "tuple", "type_traits", "typeindex",
    "typeinfo", "unordered_map", "unordered_set", "utility", "valarray", "variant",
    "vector", "version",
    # <cxxx> forms of the C headers.
    "cassert", "ccomplex", "cctype", "cerrno", "cfenv", "cfloat", "cinttypes",
    "ciso646", "climits", "clocale", "cmath", "csetjmp", "csignal", "cstdalign",
    "cstdarg", "cstdbool", "cstddef", "cstdint", "cstdio", "cstdlib", "cstring",
    "ctgmath", "ctime", "cuchar", "cwchar", "cwctype",
})
C_STANDARD_INCLUDE_NAMES = _C_STD_HEADERS | _CPP_STD_HEADERS


def _resolve_python_module_path(module_name: str, current_path: Path, root: Path, level: int) -> Path | None:
    if level > 0:
        base = current_path.parent
        for _ in range(level - 1):
            base = base.parent
        candidate = base / module_name.replace(".", "/") if module_name else base
        return _probe_python_module_candidate(candidate)

    # Absolute import. Probe the scan root first (unchanged for the common
    # root-is-package-root layout), then walk up from the importing file toward
    # the root so a `src/` (or otherwise nested) package root resolves regardless
    # of where the scan started — `import pkg.mod` from src/pkg/app.py must find
    # src/pkg/mod.py whether the scan root is the repo or src/ (#2072). Mirrors
    # the upward walk already used for Lua (_resolve_lua_import_target, #1075).
    rel = module_name.replace(".", "/")
    # A bare absolute import whose top-level name is a stdlib module means the
    # stdlib module, not a loose same-named local file (e.g. a non-package
    # `scripts/logging.py` must not capture `import logging`, #4261). A deliberate
    # package shadow (`logging/__init__.py`) is a stronger signal of intent and is
    # still resolved; only loose .py modules and namespace dirs are refused.
    stdlib_shadow = module_name.split(".", 1)[0] in _PYTHON_STDLIB_MODULE_NAMES

    def _accept(candidate: Path | None) -> Path | None:
        if (
            candidate is not None
            and stdlib_shadow
            and candidate.name not in ("__init__.py", "__init__.pyi")
        ):
            return None
        return candidate

    hit = _accept(_probe_python_module_candidate(root / rel))
    if hit is not None:
        return hit

    # NEW: Scan-root namespace projection (#3843).
    # When the scan root is nested inside a package hierarchy
    # (e.g., root = Team/, namespace = Company.Apps.Jobs.Team),
    # an import like "Company.Apps.Jobs.Team.lib" fails the probe above
    # because root/Company/Apps/Jobs/Team/lib doesn't exist. Strip the
    # namespace prefix and re-probe relative to root.
    ns = _infer_scan_root_namespace(root)
    if ns and (module_name == ns or module_name.startswith(ns + ".")):
        stripped = module_name[len(ns) + 1:] if module_name != ns else ""
        if stripped:
            hit = _accept(_probe_python_module_candidate(root / stripped.replace(".", "/")))
            if hit is not None:
                return hit
        else:
            hit = _accept(_probe_python_module_candidate(root))
            if hit is not None:
                return hit

    for anc in current_path.parents:
        try:
            anc.relative_to(root)
        except ValueError:
            break  # left the scan root; stop walking up
        if anc == root:
            continue  # already probed root/rel above
        # Only probe sys.path-root candidates — dirs that are NOT themselves part
        # of a package. Probing a package dir would resolve an absolute
        # `from helpers import x` to a sibling in the current package (Python-2
        # implicit-relative semantics), fabricating edges to what may be an
        # external dependency (#2072 review). A src-layout root (src/, no
        # __init__.py) is still probed.
        if _is_python_package_dir(anc):
            continue
        cand = _accept(_probe_python_module_candidate(anc / rel))
        if cand is not None:
            return cand
    return None

def _resolve_python_namespace_dir(module_name: str, current_path: Path, root: Path, level: int) -> "Path | None":
    """The directory a ``from <module> import ...`` names when that module is a
    PEP 420 namespace package: a directory under the scan root with no
    ``__init__.py``. ``_resolve_python_module_path`` returns None for it (there is
    no module file to probe), so a package that omits ``__init__.py`` -- which
    ``python -m pkg.mod`` runs without complaint -- had every ``from . import
    sibling`` dropped whole, and with it every ``sibling.func()`` call the #1883
    module arm would otherwise have resolved: the most-called functions in such a
    repo carried in-degree 0. Mirrors that resolver's walk (relative base, then
    scan root, then sys.path-root ancestors) and returns only a directory that
    exists inside the root."""
    def _namespace(candidate: Path) -> "Path | None":
        if not candidate.is_dir() or _is_python_package_dir(candidate):
            return None
        try:
            _resolve_cached(candidate).relative_to(_resolve_cached(root))
        except ValueError:
            return None
        return candidate

    if level > 0:
        base = current_path.parent
        for _ in range(level - 1):
            base = base.parent
        return _namespace(base / module_name.replace(".", "/") if module_name else base)
    if not module_name:
        return None
    rel = module_name.replace(".", "/")
    hit = _namespace(root / rel)
    if hit is not None:
        return hit

    # NEW: Scan-root namespace projection (#3843).
    ns = _infer_scan_root_namespace(root)
    if ns and (module_name == ns or module_name.startswith(ns + ".")):
        stripped = module_name[len(ns) + 1:] if module_name != ns else ""
        if stripped:
            hit = _namespace(root / stripped.replace(".", "/"))
            if hit is not None:
                return hit
        else:
            hit = _namespace(root)
            if hit is not None:
                return hit
    for anc in current_path.parents:
        try:
            anc.relative_to(root)
        except ValueError:
            break  # left the scan root; stop walking up
        if anc == root or _is_python_package_dir(anc):
            continue  # root already probed; a package dir is not a sys.path root (#2072)
        hit = _namespace(anc / rel)
        if hit is not None:
            return hit
    return None

def _python_top_level_function_bodies(path: Path, root_node, source: bytes) -> list[tuple[str, object]]:
    """``(plain caller id, body)`` for every top-level ``def`` and every method of
    a top-level class, decorated or not.

    A decorated definition is wrapped in a ``decorated_definition`` node, and a
    method lives in its class body; skipping either dropped every aliased import
    call made there (``from m import f as g`` then ``g()``), which only these
    facts can resolve because the bare-name pass never matches ``g`` to ``f``.

    Deliberately the *unsalted* id: ``_apply_symbol_resolution_facts`` resolves
    the caller against the final graph, where the underscore-collision spread
    (#3302) is baked into the ids.
    """
    def definition(node):
        if node.type == "decorated_definition":
            return node.child_by_field_name("definition")
        return node

    bodies: list[tuple[str, object]] = []
    stem = _file_stem(path)
    for top in root_node.children:
        node = definition(top)
        if node is None:
            continue
        name_node = node.child_by_field_name("name")
        body = node.child_by_field_name("body")
        if name_node is None or body is None:
            continue
        name = _read_text(name_node, source)
        if node.type == "function_definition":
            bodies.append((_make_id(stem, name), body))
        elif node.type == "class_definition":
            for member in body.children:
                method = definition(member)
                if method is None or method.type != "function_definition":
                    continue
                method_name = method.child_by_field_name("name")
                method_body = method.child_by_field_name("body")
                if method_name is not None and method_body is not None:
                    bodies.append((_make_id(stem, name, _read_text(method_name, source)), method_body))
    return bodies

def _python_call_identifier(node, source: bytes) -> str | None:
    if node.type != "call":
        return None
    function_node = node.child_by_field_name("function")
    if function_node is not None and function_node.type == "identifier":
        return _read_text(function_node, source)
    return None


def _python_literal_boolean(
    node, source: bytes, values: dict[int, bool | None], flag: tuple[str, bool] | None = None,
) -> bool | None:
    """Read literal Booleans and proven flags along the short-circuit path."""
    pending = [node]
    while pending:
        current = pending[-1]
        if current.id in values:
            pending.pop()
            continue
        kind = current.type
        operand = None
        if kind == "parenthesized_expression":
            children = [child for child in current.named_children if child.type != "comment"]
            if len(children) == 1:
                operand = children[0]
        elif kind == "not_operator":
            operand = current.child_by_field_name("argument")
        elif kind == "boolean_operator":
            operand = current.child_by_field_name("left")
        value = kind == "true" if kind in ("true", "false") else None
        if kind == "identifier" and flag is not None and _read_text(current, source) == flag[0]:
            value = flag[1]
        if operand is not None:
            if operand.id not in values:
                pending.append(operand)
                continue
            value = values[operand.id]
        if value is not None and kind == "not_operator":
            value = not value
        if value is not None and kind == "boolean_operator":
            operator = current.child_by_field_name("operator")
            if operator is not None and operator.type == ("and" if value else "or"):
                right = current.child_by_field_name("right")
                if right is not None and right.id not in values:
                    pending.append(right)
                    continue
                value = values[right.id] if right is not None else None
        values[current.id] = value
        pending.pop()
    return values[node.id]


def _python_inert_definition_name(node, source: bytes) -> str | None:
    """A plain definition whose signature has no eager expressions."""
    if (node.type != "function_definition" or node.child_by_field_name("return_type") is not None
            or node.child_by_field_name("type_parameters") is not None):
        return None
    parameters = node.child_by_field_name("parameters")
    name = node.child_by_field_name("name")
    if (parameters is None or any(child.type not in ("identifier", "comment") for child in parameters.named_children)
            or name is None):
        return None
    text = _read_text(name, source)
    return text if text.isascii() else None


def _python_module_if_flag(node, source: bytes, module_bindings: dict[str, list]) -> tuple[str, bool] | None:
    """Read a direct module Boolean assignment across inert statements only."""
    statement = node.prev_named_sibling
    while statement is not None and statement.type != "expression_statement":
        if statement.type not in ("comment", "pass_statement") and _python_inert_definition_name(statement, source) is None:
            return None
        statement = statement.prev_named_sibling
    if statement is None or statement.named_child_count != 1:
        return None
    binding = statement.named_children[0]
    if binding.type != "assignment" or binding.child_by_field_name("type") is not None:
        return None
    left = binding.child_by_field_name("left")
    right = binding.child_by_field_name("right")
    if left is None or left.type != "identifier" or right is None:
        return None
    name = _read_text(left, source)
    if not name.isascii() or module_bindings.get(name) != [binding]:
        return None
    value = _python_literal_boolean(right, source, {})
    return (name, value) if value is not None else None


def _python_eager_calls(nodes, source: bytes, *, module_bindings: dict[str, list] | None = None):
    """Bare calls in straight-line expressions and definition-time expressions."""
    pending = list(nodes)
    # Reuse truth facts as the eager walk descends a chain of Boolean operands.
    boolean_values: dict[int, bool | None] = {}
    while pending:
        node = pending.pop()
        if node.type in (
            "expression_statement", "return_statement", "parenthesized_expression",
            "binary_operator", "unary_operator", "not_operator", "argument_list",
            "list", "tuple", "set", "dictionary", "pair", "decorated_definition", "decorator",
        ):
            pending.extend(node.named_children)
        elif node.type in ("boolean_operator", "if_statement"):
            condition = node.child_by_field_name("left" if node.type == "boolean_operator" else "condition")
            if condition is None:
                continue
            pending.append(condition)
            flag = None
            if (module_bindings is not None and node.type == "if_statement"
                    and node.parent is not None and node.parent.type == "module"):
                flag = _python_module_if_flag(node, source, module_bindings)
            value = _python_literal_boolean(condition, source, boolean_values, flag)
            if node.type == "boolean_operator":
                operator = node.child_by_field_name("operator")
                if value is not None and operator is not None and operator.type == ("and" if value else "or"):
                    right = node.child_by_field_name("right")
                    if right is not None:
                        pending.append(right)
                continue
            branch = None
            if value is True:
                branch = node.child_by_field_name("consequence")
            elif value is False:
                alternatives = node.children_by_field_name("alternative")
                if len(alternatives) == 1 and alternatives[0].type == "else_clause":
                    branch = alternatives[0].child_by_field_name("body")
            if branch is not None:
                pending.extend(branch.named_children)
        elif node.type in ("assignment", "keyword_argument", "default_parameter", "typed_default_parameter"):
            value = node.child_by_field_name("right" if node.type == "assignment" else "value")
            if value is not None:
                pending.append(value)
        elif node.type == "function_definition":
            parameters = node.child_by_field_name("parameters")
            if parameters is not None:
                pending.extend(parameters.named_children)
        elif (node.type == "class_definition" and node.parent is not None and node.parent.type == "module"
              and node.child_by_field_name("superclasses") is None
              and node.child_by_field_name("type_parameters") is None):
            body = node.child_by_field_name("body")
            if body is not None and not any(
                child.type in ("global_statement", "nonlocal_statement") for child in _walk_python_tree(body)
            ):
                bindings = _python_module_bindings(body, source)
                statements = (child for child in body.named_children if child.type == "expression_statement")
                for name, call in _python_eager_calls(statements, source):
                    if name not in bindings and not name.startswith("__"):
                        yield name, call
        elif node.type == "call":
            if (name := _python_call_identifier(node, source)) is not None:
                yield name, node
            arguments = node.child_by_field_name("arguments")
            if arguments is not None:
                pending.append(arguments)

@dataclass(frozen=True)
class _PythonImportBinding:
    target: tuple[str, str, str | None]
    stays_bound: bool
    line: int
    module_import_end: int | None


@dataclass(frozen=True)
class _PythonImportScopes:
    local_imports: dict[str, tuple[tuple[int, int, int, int], ...]]
    function_bodies: tuple[tuple[int, int], ...]
    pre_import_sites: frozenset[int] = frozenset()


def _python_single_binding_before(name: str, offset: int, bindings: dict[str, list]):
    prior = [binding for binding in bindings.get(name, ()) if binding.start_byte < offset]
    return prior[0] if len(prior) == 1 else None


def _python_eager_function_calls(definition, source: bytes):
    """Follow the straight-line prefix and directly invoked local definitions."""
    pending = [definition]
    seen: set[int] = set()
    while pending:
        function = pending.pop()
        if function.id in seen or any(child.type == "async" for child in function.children):
            continue
        seen.add(function.id)
        body = function.child_by_field_name("body")
        if body is None:
            continue
        statements = []
        helpers = {}
        body_statements = body.named_children
        first = next((statement for statement in body_statements if statement.type != "comment"), None)
        for statement in body_statements:
            if statement.type in ("comment", "pass_statement"):
                continue
            if statement == first and statement.type == "expression_statement" and statement.named_child_count == 1:
                literal = statement.named_children[0]
                if literal.type == "string" and literal.named_child_count:
                    opening = literal.named_children[0]
                    if opening.type == "string_start" and _read_text(opening, source).rstrip("'\"").lower() in ("", "r", "u"):
                        continue
            if not statements and (name := _python_inert_definition_name(statement, source)) is not None:
                helpers[name] = statement
                continue
            if statement.type not in ("expression_statement", "return_statement"):
                break
            statements.append(statement)
            # After local declarations, prove only calls in the first executable statement.
            if helpers or statement.type == "return_statement":
                break

        if not statements:
            continue
        scope_kinds = {node.type for node in _walk_python_tree(body, skip_nested_bodies=True)}
        if "yield" in scope_kinds:
            continue  # A generator call creates it without running its body.
        bindings = _python_module_bindings(body, source) if helpers else {}
        parameters = _python_param_names(function.child_by_field_name("parameters"), source) if helpers else set()
        can_follow_helpers = (
            bool(helpers) and not scope_kinds.intersection(("global_statement", "nonlocal_statement"))
            and all(name.isascii() for name in (*bindings, *parameters))
        )
        first_effect_end = body.end_byte
        if helpers or function != definition:
            # An earlier expression can change bindings before the next call.
            first_effect_end = min((
                node.end_byte for statement in statements
                for node in _walk_python_tree(statement, skip_nested_bodies=True)
                if node.type in ("call", "named_expression")
            ), default=first_effect_end)
        for name, call in _python_eager_calls(statements, source):
            if call.start_byte >= first_effect_end:
                continue
            yield name, call
            helper = helpers.get(name)
            if not can_follow_helpers or helper is None or bindings.get(name) != [helper] or name in parameters:
                continue
            arguments = call.child_by_field_name("arguments")
            if arguments is None or arguments.type != "argument_list":
                continue
            positional = [arg for arg in arguments.named_children if arg.type != "comment"]
            helper_params = _python_param_names(helper.child_by_field_name("parameters"), source)
            if len(positional) == len(helper_params) and all(
                arg.type in ("identifier", "integer", "float", "true", "false", "none") for arg in positional
            ):
                pending.append(helper)


def _python_calls_before_module_imports(
    root_node, source: bytes, module_bindings: dict[str, list],
    imported_names: dict[str, _PythonImportBinding], declared_globals: dict[int, set[str]],
) -> frozenset[int]:
    """Body calls reached by a direct module-load invocation before their import."""
    sites: set[int] = set()
    last_import = max(
        (b.module_import_end or 0 for b in imported_names.values() if b.stays_bound and b.target[2] is not None),
        default=0,
    )
    if not last_import:
        return frozenset()
    pre_import_statements = (node for node in root_node.named_children if node.start_byte < last_import)
    invocations = []
    global_binding_ends: dict[str, int] = {}
    for name, invocation in _python_eager_calls(pre_import_statements, source, module_bindings=module_bindings):
        if invocation.start_byte >= last_import:
            continue
        definition = _python_single_binding_before(name, invocation.start_byte, module_bindings)
        if definition is not None and definition.type == "assignment":
            statement = definition.parent
            left = definition.child_by_field_name("left")
            value = definition.child_by_field_name("right")
            if (statement is not None and statement.type == "expression_statement" and statement.parent == root_node
                    and left is not None and left.type == "identifier"
                    and value is not None and value.type == "identifier"
                    and definition.child_by_field_name("type") is None):
                # An alias captures the binding at assignment, before later rebinding.
                definition = _python_single_binding_before(
                    _read_text(value, source), definition.start_byte, module_bindings,
                )
        if definition is None or definition.type != "function_definition" or definition.parent != root_node:
            continue  # A decorated function's callable is unknown here.
        invocations.append((definition, invocation))
        if (names := declared_globals.get(definition.id)) and not any(child.type == "async" for child in definition.children):
            end: int = invocation.end_byte
            for global_name in names:
                global_binding_ends[global_name] = min(global_binding_ends.get(global_name, end), end)
    for definition, invocation in invocations:
        sites.update(
            call.start_byte for callee, call in _python_eager_function_calls(definition, source)
            if (binding := imported_names.get(callee)) is not None
            and binding.module_import_end is not None and invocation.start_byte < binding.module_import_end
            and callee not in _PYTHON_BUILTIN_NAMES
            # An argument call can finish before its containing invocation starts running.
            and global_binding_ends.get(callee, invocation.end_byte) >= invocation.end_byte
            and not any(b.start_byte < invocation.end_byte for b in module_bindings.get(callee, ()))
        )
    return frozenset(sites)


def _extend_symbol_resolution_facts(
    facts: _SymbolResolutionFacts, per_file: _SymbolResolutionFacts
) -> None:
    facts.declarations.extend(per_file.declarations)
    facts.imports.extend(per_file.imports)
    facts.aliases.extend(per_file.aliases)
    facts.exports.extend(per_file.exports)
    facts.star_exports.extend(per_file.star_exports)
    facts.namespace_exports.extend(per_file.namespace_exports)
    facts.uses.extend(per_file.uses)
    facts.module_imports.extend(per_file.module_imports)
    facts.python_unresolved_imports.update(per_file.python_unresolved_imports)
    facts.python_module_reexports.update(per_file.python_module_reexports)
    facts.python_module_callable_bindings.update(per_file.python_module_callable_bindings)
    facts.js_module_value_aliases.update(per_file.js_module_value_aliases)
    facts.js_module_function_lines.update(per_file.js_module_function_lines)


def _python_under_type_checking(node, source: bytes) -> bool:
    """True when ``node`` sits in the body of an ``if TYPE_CHECKING:`` block.

    Matches ``TYPE_CHECKING`` and ``<module>.TYPE_CHECKING`` (``typing.``,
    ``t.``, ``typing_extensions.``), also as one operand of ``and``
    (``if TYPE_CHECKING and DEBUG:``). Only the guarded body counts: the
    ``else:`` branch of the same ``if`` runs at import time, and so do the
    bodies of ``if not TYPE_CHECKING:`` and ``if TYPE_CHECKING or DEBUG:``.
    """
    child, parent = node, node.parent
    while parent is not None:
        if (
            parent.type in ("if_statement", "elif_clause")
            and parent.child_by_field_name("consequence") == child
            and _python_condition_needs_type_checking(parent.child_by_field_name("condition"), source)
        ):
            return True
        child, parent = parent, parent.parent
    return False


def _python_condition_needs_type_checking(cond, source: bytes) -> bool:
    """True when condition ``cond`` can hold only while ``TYPE_CHECKING`` is true."""
    while cond is not None and cond.type == "parenthesized_expression" and cond.named_child_count == 1:
        cond = cond.named_children[0]
    if cond is None:
        return False
    if cond.type == "attribute":
        cond = cond.child_by_field_name("attribute")
        return cond is not None and _read_text(cond, source) == "TYPE_CHECKING"
    if cond.type == "identifier":
        return _read_text(cond, source) == "TYPE_CHECKING"
    if cond.type == "boolean_operator":
        operator = cond.child_by_field_name("operator")
        return operator is not None and operator.type == "and" and any(
            _python_condition_needs_type_checking(cond.child_by_field_name(side), source)
            for side in ("left", "right")
        )
    return False


_PYTHON_TARGET_GROUPS = frozenset({
    "pattern_list", "tuple_pattern", "list_pattern", "list_splat_pattern",
    "tuple", "list", "expression_list", "parenthesized_expression", "list_splat",
    "as_pattern_target",
})


def _python_target_names(target, source: bytes) -> list[str]:
    """The plain names an assignment-like target binds: ``a`` and ``b`` in
    ``a, (b, x.y) = ...``. An attribute or subscript target binds none."""
    names: list[str] = []
    pending = [target]
    while pending:
        node = pending.pop()
        if node is None:
            continue
        if node.type == "identifier":
            names.append(_read_text(node, source))
        elif node.type in _PYTHON_TARGET_GROUPS:
            pending.extend(node.named_children)
    return names


def _python_module_bindings(root_node, source: bytes) -> dict[str, list]:
    """Module-level statements by each name they bind, those in ``if``/``try``/``for``/
    ``with`` blocks included: ``def``, ``class``, imports, assignments (``=``, ``+=``,
    ``:=``), ``for`` and ``with``/``except`` targets, ``match`` captures, ``del`` and
    ``type`` aliases. A bare annotation (``x: int``) binds nothing."""
    found: dict[str, list] = {}

    def bind(names, node) -> None:
        for name in names:
            found.setdefault(name, []).append(node)

    stack = [root_node]
    while stack:
        node = stack.pop()
        kind = node.type
        if kind in ("function_definition", "class_definition"):
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                bind([_read_text(name_node, source)], node)
            continue
        if kind == "lambda":
            continue  # its own scope, even for `:=`
        if kind == "assignment":
            if node.child_by_field_name("right") is not None:
                bind(_python_target_names(node.child_by_field_name("left"), source), node)
        elif kind in ("augmented_assignment", "for_statement", "type_alias_statement"):
            left = node.child_by_field_name("left")
            if left is not None and left.type == "type":  # `type helper = ...`
                left = left.named_children[0] if left.named_child_count else None
            if left is not None and left.type == "generic_type":  # `type Pair[T] = ...`
                left = left.named_children[0] if left.named_child_count else None
            bind(_python_target_names(left, source), node)
        elif kind == "named_expression":
            bind(_python_target_names(node.child_by_field_name("name"), source), node)
        elif kind == "as_pattern_target":
            bind(_python_target_names(node, source), node)
        elif kind == "delete_statement":
            bind([n for c in node.named_children for n in _python_target_names(c, source)], node)
        elif kind == "import_statement":
            for imported in node.children_by_field_name("name"):
                alias = imported.child_by_field_name("alias")
                if alias is not None:
                    bind([_read_text(alias, source)], node)
                elif imported.named_child_count:  # `import a.b` binds `a`
                    bind([_read_text(imported.named_children[0], source)], node)
        elif kind == "import_from_statement":
            bind([local for _, local in _python_imported_names(node, source)], node)
            if any(c.type == "wildcard_import" for c in node.children):
                bind(["*"], node)
        elif kind == "case_clause":
            bind(_python_match_captures(node, source), node)
        stack.extend(node.children)
    return found


def _python_match_captures(case_clause, source: bytes) -> list[str]:
    """The names a ``case`` pattern binds: ``helper`` in ``case helper:``,
    ``case [helper, *rest]:``, ``case {"k": helper}:``, ``case Point(x=helper):``
    and ``case ... as helper:``. A dotted value pattern (``Color.RED``), a class
    name and the wildcard ``_`` bind nothing."""
    names: list[str] = []
    pending = [c for c in case_clause.named_children if c.type == "case_pattern"]
    while pending:
        node = pending.pop()
        if node.type == "dotted_name":
            if node.named_child_count == 1:
                names.append(_read_text(node, source))
            continue
        if node.type in ("splat_pattern", "as_pattern"):
            names.extend(_read_text(c, source) for c in node.named_children if c.type == "identifier")
        children = node.named_children
        if node.type == "class_pattern" and children and children[0].type == "dotted_name":
            children = children[1:]  # the class being matched, not a capture
        pending.extend(children)
    return [name for name in names if name != "_"]


def _python_branches(node) -> dict[int, int]:
    """The branch ``node`` sits in, for each ``if`` or ``match`` around it: the
    statement's id -> the id of its ``if``/``elif``/``else`` or ``case`` block."""
    branches: dict[int, int] = {}
    while node is not None:
        parent = node.parent
        if node.type == "block" and parent is not None:
            if parent.type == "if_statement":
                branches[parent.id] = node.id
            elif parent.type in ("elif_clause", "else_clause") and (
                    parent.parent is not None and parent.parent.type == "if_statement"):
                branches[parent.parent.id] = node.id
            elif parent.type == "case_clause" and parent.parent is not None:
                branches[parent.parent.id] = node.id  # keyed by the `match` body
        node = parent
    return branches


def _python_import_stays_bound(node, name: str, source: bytes, bindings: dict[str, list]) -> bool:
    """True when import ``node`` is what leaves ``name`` bound once the module has run.

    Not for an import local to a function or class, nor one under ``TYPE_CHECKING``,
    which never runs. Any later binding of the name at module level (see
    ``_python_module_bindings``) rebinds it, except one under ``TYPE_CHECKING``, one
    in an ``except`` clause of the import's own ``try`` (that is the fallback for when
    the import fails, and so is an import in that ``except`` clause), and an import in
    another branch of the same ``if`` or ``match``: only one of the two runs, so both
    stay candidates.
    """
    if _python_under_type_checking(node, source):
        return False
    fallbacks: list[tuple[int, int]] = []
    scope, child = node.parent, node
    while scope is not None:
        if scope.type in ("function_definition", "class_definition"):
            return False
        if scope.type == "try_statement":
            fallbacks.extend((c.start_byte, c.end_byte) for c in scope.children
                             if c.type in ("except_clause", "except_group_clause"))
            body = scope.child_by_field_name("body")
            if child.type in ("except_clause", "except_group_clause") and body is not None and any(
                body.start_byte <= binding.start_byte < body.end_byte
                for binding in bindings.get(name, ())
            ):
                return False  # the fallback for an import in the `try` body, which runs first
        scope, child = scope.parent, scope
    branches = _python_branches(node)

    def other_branch(binding) -> bool:
        if binding.type not in ("import_statement", "import_from_statement"):
            return False
        return any(branches.get(statement, block) != block
                   for statement, block in _python_branches(binding).items())

    return not any(
        binding.start_byte > node.start_byte
        and not any(start <= binding.start_byte < end for start, end in fallbacks)
        and not _python_under_type_checking(binding, source)
        and not other_branch(binding)
        for binding in bindings.get(name, ())
    )


def _collect_python_facts_for_path(
    path: Path,
    root: Path,
    ambiguous_python_modules: set[str] | frozenset[str],
) -> tuple[_SymbolResolutionFacts, dict[str, _PythonImportBinding], _PythonImportScopes]:
    facts = _SymbolResolutionFacts()
    parsed = _parse_python_tree(path)
    if parsed is None:
        return facts, {}, _PythonImportScopes({}, ())
    source, root_node = parsed
    imported_names: dict[str, _PythonImportBinding] = {}
    unresolved: dict[str, str] = {}
    local_import_scopes: dict[str, list[tuple[int, int, int, int]]] = {}
    function_bodies: list[tuple[int, int]] = []
    top_level_bodies = _python_top_level_function_bodies(path, root_node, source)

    # A function-local import binds its name only inside that function's own
    # body, not the whole file: tag every import_from_statement found while
    # walking each top-level def/method body with that body's own (plain,
    # unsalted) id, the same id a bare call inside it gets as its
    # facts.uses source_id below. _apply_symbol_resolution_facts then binds
    # the alias only for a use whose source_id matches, so it cannot leak
    # into an unrelated sibling function's own same-named call (#5421's
    # second, deferred scenario -- distinct from local_import_scopes above,
    # which guards the separate raw_calls direct-call fallback for #5229).
    import_scope_by_node_id: dict[int, str] = {}
    for scope_source_id, body in top_level_bodies:
        for node in _walk_python_tree(body):
            if node.type == "import_from_statement":
                import_scope_by_node_id[node.id] = scope_source_id

    module_bindings = _python_module_bindings(root_node, source)
    static_module_imports = not root_node.has_error and "*" not in module_bindings
    file_path = _resolve_cached(path)
    if static_module_imports:
        for name, bindings in module_bindings.items():
            if len(bindings) != 1 or bindings[0].type not in ("function_definition", "class_definition"):
                continue
            parent = bindings[0].parent
            if parent is not None and parent.type == "decorated_definition":
                parent = parent.parent
            if parent == root_node:
                facts.python_module_callable_bindings.add((file_path, name))

    declared_globals: dict[int, set[str]] = {}
    generator_definitions: set[int] = set()
    for node in _walk_python_tree(root_node):
        if node.type == "function_definition":
            body = node.child_by_field_name("body")
            if body is not None:
                function_bodies.append((body.start_byte, body.end_byte))
        elif node.type in ("global_statement", "yield"):
            child, scope = node, node.parent
            while scope is not None:
                if (scope.type in ("function_definition", "lambda", "class_definition")
                        and scope.child_by_field_name("body") == child):
                    break
                child, scope = scope, scope.parent
            if scope is not None and scope.type == "function_definition" and scope.parent == root_node:
                if node.type == "yield":
                    generator_definitions.add(scope.id)
                else:
                    declared_globals.setdefault(scope.id, set()).update(
                        _read_text(name, source) for name in node.named_children if name.type == "identifier"
                    )
        imported_pairs: list[tuple[str, str]] = []
        if node.type in ("import_statement", "import_from_statement"):
            imported_pairs = _python_imported_names(node, source)
            scope = node.parent
            while scope is not None and scope.type not in (
                "module", "function_definition", "class_definition", "lambda",
            ):
                scope = scope.parent
            if scope is not None and scope.type == "function_definition":
                for _, local in imported_pairs:
                    local_import_scopes.setdefault(local, []).append(
                        (scope.start_byte, scope.end_byte, scope.start_point[0] + 1, scope.end_point[0] + 1)
                    )
        if node.type != "import_from_statement":
            continue
        module = _python_import_from_module(node, source)
        if module is None:
            continue
        level, module_name = module
        if level == 0 and _make_id(module_name) in ambiguous_python_modules:
            continue
        target_path = _resolve_python_module_path(module_name, path, root, level)
        if node.parent is not None and node.parent.type == "module":
            external = level == 0 and bool(module_name) and target_path is None
            for imported, local in imported_pairs:
                stays_bound = _python_import_stays_bound(
                    node, local, source, module_bindings,
                )
                if external and stays_bound:
                    unresolved[local] = module_name
                else:
                    unresolved.pop(local, None)
                imported_names[local] = _PythonImportBinding(
                    (imported, module_name if level == 0 else "",
                     str(target_path) if target_path is not None else None),
                    stays_bound, node.start_point[0] + 1,
                    node.end_byte if static_module_imports else None,
                )
        if target_path is not None:
            # #1146: `from pkg import submod` — if the target is a package
            # (__init__.py) and an imported name matches a submodule file on
            # disk, emit a file-level import edge to that submodule rather
            # than only to the package.
            pkg_dir = (
                target_path.parent
                if target_path.stem == "__init__" and effective_suffix(target_path) == ".py"
                else None
            )
        else:
            # A PEP 420 namespace package: the module names a directory with
            # no __init__.py, so there is no module file to resolve to, but
            # the names it imports can still be submodule files on disk.
            # Without this branch `from . import brain` in such a package
            # emitted nothing, and `brain.think()` never became an edge.
            pkg_dir = _resolve_python_namespace_dir(module_name, path, root, level)
            if pkg_dir is None:
                continue
        for imported_name, local_name in imported_pairs:
            line = node.start_point[0] + 1
            if pkg_dir is not None:
                sub_py = pkg_dir / f"{imported_name}.py"
                sub_pkg = pkg_dir / imported_name / "__init__.py"
                submodule = sub_py if sub_py.is_file() else (sub_pkg if sub_pkg.is_file() else None)
                if submodule is None:
                    submodule = _probe_declared_python_module_candidate(pkg_dir / imported_name)
                if submodule is not None:
                    imported_module = (
                        f"{module_name}.{imported_name}"
                        if module_name else imported_name
                    )
                    if (
                        level == 0
                        and _make_id(imported_module) in ambiguous_python_modules
                    ):
                        continue
                    if node.parent is not None and node.parent.type == "module":
                        # A namespace package has no file, but its submodule does.
                        unresolved.pop(local_name, None)
                    facts.module_imports.append((path, submodule, line, local_name))
                    continue
            if target_path is None:
                continue  # a namespace package owns no symbols of its own to bind
            is_package = path.stem == "__init__"
            if (not is_package and static_module_imports and node.parent == root_node
                    and not any(b.type in ("function_definition", "class_definition")
                                for b in module_bindings.get(local_name, ()))
                    and _python_import_stays_bound(node, local_name, source, module_bindings)):
                facts.python_module_reexports[(file_path, local_name)] = (_resolve_cached(target_path), imported_name)
            facts.imports.append(
                _SymbolImportFact(
                    path, local_name, target_path, imported_name, line,
                    import_scope_by_node_id.get(node.id),
                    python_reexport=is_package
                    and _python_import_stays_bound(node, local_name, source, module_bindings),
                )
            )
            if path.stem == "__init__" and not _python_import_in_function(node):
                # A function-local import in a package __init__ binds only inside that
                # function; it is not a package re-export (review of #5428).
                facts.exports.append(
                    _SymbolExportFact(
                        path,
                        local_name,
                        line,
                        target_path=target_path,
                        target_name=imported_name,
                    )
                )

    param_shadowed = _python_param_shadow_checker(source)
    for source_id, body in top_level_bodies:
        for node in _walk_python_tree(body):
            imported_name = _python_call_identifier(node, source)
            if imported_name is None:
                continue
            # A parameter named like an import hides it (#5418).
            if param_shadowed(node, imported_name):
                continue
            facts.uses.append(
                _SymbolUseFact(
                    path,
                    source_id,
                    imported_name,
                    "calls",
                    "call",
                    node.start_point[0] + 1,
                )
            )
    for definition_id in generator_definitions:
        declared_globals.pop(definition_id, None)
    scopes = _PythonImportScopes(
        {local: tuple(ranges) for local, ranges in local_import_scopes.items()},
        tuple(function_bodies),
        _python_calls_before_module_imports(root_node, source, module_bindings, imported_names, declared_globals)
        if static_module_imports and imported_names else frozenset(),
    )
    if unresolved and _resolve_cached(path).is_relative_to(_resolve_cached(root)):
        facts.python_unresolved_imports[_resolve_cached(path)] = unresolved
    return facts, imported_names, scopes


def _apply_python_import_bindings(
    path: Path,
    root_resolved: Path,
    calls_by_file: dict[Path, list[dict]],
    imported_names: dict[str, _PythonImportBinding],
    import_scopes: _PythonImportScopes,
) -> None:
    # Constrain bare-name fallback to the explicitly imported name and
    # module, including imports the fact resolver could not resolve (#5229).
    # Only unconditional top-level imports apply file-wide. For explicitly
    # supplied files outside the scan root, failure to resolve a module does
    # not establish that it is external; retain their existing fallback.
    resolved_path = _resolve_cached(path)
    if not resolved_path.is_relative_to(root_resolved):
        return
    for call in calls_by_file.get(resolved_path, []):
        name = call.get("callee")
        if not isinstance(name, str):
            continue
        binding = imported_names.get(name)
        if binding is None:
            continue
        scopes = import_scopes.local_imports.get(name, ())
        if call.get("indirect"):
            if binding.target[0] == name:
                continue
            location = str(call.get("source_location") or "").removeprefix("L")
            line = int(location) if location.isascii() and location.isdecimal() else 0
            module_scope = call["caller_nid"] == _make_id(str(path))
            if (
                not binding.stays_bound or binding.target[2] is None or not line
                or (module_scope and line <= binding.line)
                or any(first <= line <= last for _, _, first, last in scopes)
            ):
                call["_python_unresolved_alias_reference"] = True
                continue
        else:
            site = call.get("_python_call_site")
            if scopes and (not site or any(start <= site[0] < end for start, end, _, _ in scopes)):
                continue  # A nearer import shadows the module binding.
            if (site and binding.target[2] is not None and binding.stays_bound
                    and binding.module_import_end is not None):
                # Function bodies can run after module initialization. Eager
                # expressions still need the import to precede the call.
                start = site[0]
                if start >= binding.module_import_end or (
                    start not in import_scopes.pre_import_sites and any(
                        first <= start < last for first, last in import_scopes.function_bodies
                    )
                ):
                    call["_python_stable_from_import"] = True
        call["_python_import_binding"] = binding.target


# A spawn pool start is ~1-3 s on Windows (spawn + grammar import), so this
# fan-out only pays for itself above a few hundred Python files. Below that the
# serial pass is usually as fast or faster; measure with
# GRAPHIFY_PY_FACT_WORKERS=<n> to force a worker count on a smaller corpus.
# The JS/TS fan-out costs about the same per file, and shares this threshold
# (GRAPHIFY_JS_FACT_WORKERS forces its count).
_PY_FACTS_PARALLEL_MIN_FILES = 400


def _python_fact_workers(n_files: int) -> int:
    """Worker count for the Python fact fan-out; 1 means "stay in this process"."""
    return _fact_workers(n_files, "GRAPHIFY_PY_FACT_WORKERS")


def _fact_workers(n_files: int, env_var: str) -> int:
    """Worker count for a per-file fact fan-out; ``env_var`` forces a count."""
    raw = os.environ.get(env_var, "").strip()
    if raw:
        try:
            forced = int(raw)
        except ValueError:
            forced = 0
        if forced > 0:
            return max(1, min(forced, n_files))
    if n_files < _PY_FACTS_PARALLEL_MIN_FILES:
        return 1
    cpu = os.cpu_count() or 4
    # The Windows git hooks export GRAPHIFY_MAX_WORKERS=1 to keep rebuilds in one process.
    cap = os.environ.get("GRAPHIFY_MAX_WORKERS", "").strip()
    if cap.isdigit() and int(cap) > 0:
        cpu = min(cpu, int(cap))
    return max(1, min(cpu, n_files // 120))


_PY_FACT_WORKER_ROOT: Path | None = None
_PY_FACT_WORKER_AMBIGUOUS: frozenset[str] = frozenset()


def _python_facts_worker_init(
    language_overrides: dict[str, str],
    root_str: str,
    ambiguous_python_modules: frozenset[str],
) -> None:
    """Pool initializer: spawned workers start with no language overrides."""
    global _PY_FACT_WORKER_ROOT, _PY_FACT_WORKER_AMBIGUOUS
    set_language_overrides(language_overrides)
    _PY_FACT_WORKER_ROOT = Path(root_str)
    _PY_FACT_WORKER_AMBIGUOUS = ambiguous_python_modules


def _python_facts_for_file_task(
    path_str: str,
) -> tuple[_SymbolResolutionFacts, dict[str, _PythonImportBinding], _PythonImportScopes]:
    """Pool task: one file's Python facts plus raw-call binding metadata."""
    root = _PY_FACT_WORKER_ROOT or Path(".")
    return _collect_python_facts_for_path(
        Path(path_str),
        root,
        _PY_FACT_WORKER_AMBIGUOUS,
    )


def _python_facts_parallel(
    py_paths: list[Path],
    root: Path,
    ambiguous_python_modules: set[str],
    workers: int,
) -> list[tuple[_SymbolResolutionFacts, dict[str, _PythonImportBinding], _PythonImportScopes]] | None:
    """Per-file Python facts via a spawn pool, in ``py_paths`` order."""
    import concurrent.futures

    try:
        from graphify.extract import _spawn_cannot_reimport_main

        if _spawn_cannot_reimport_main():
            return None
    except Exception:
        # Import not available (or raised): the serial pass is always correct.
        pass
    try:
        with concurrent.futures.ProcessPoolExecutor(
            max_workers=workers,
            initializer=_python_facts_worker_init,
            initargs=(
                get_language_overrides(),
                str(root),
                frozenset(ambiguous_python_modules),
            ),
        ) as pool:
            chunksize = max(1, len(py_paths) // (workers * 4))
            return list(
                pool.map(
                    _python_facts_for_file_task,
                    [str(p) for p in py_paths],
                    chunksize=chunksize,
                )
            )
    except Exception:
        return None


def _collect_python_symbol_resolution_facts(
    paths: list[Path],
    root: Path,
    facts: _SymbolResolutionFacts,
    ambiguous_python_modules: set[str] | None = None,
    raw_calls: list[dict] | None = None,
) -> None:
    ambiguous_python_modules = ambiguous_python_modules or set()
    py_paths = [path for path in paths if effective_suffix(path) == ".py"]
    if not py_paths:
        return

    calls_by_file: dict[Path, list[dict]] = {}
    for call in raw_calls or []:
        source_file = call.get("source_file")
        if (source_file and not call.get("is_member_call")
                and (not call.get("indirect") or call.get("context") in ("assignment", "return"))):
            calls_by_file.setdefault(_resolve_cached(source_file), []).append(call)

    root_resolved = _resolve_cached(root)
    workers = _python_fact_workers(len(py_paths))
    if workers > 1:
        results = _python_facts_parallel(py_paths, root, ambiguous_python_modules, workers)
        if results is not None:
            for path, (per_file, imported_names, import_scopes) in zip(py_paths, results):
                _extend_symbol_resolution_facts(facts, per_file)
                _apply_python_import_bindings(
                    path,
                    root_resolved,
                    calls_by_file,
                    imported_names,
                    import_scopes,
                )
            return

    # One parse per file, dropped before the next (the same reason as the JS facts above).
    for path in py_paths:
        per_file, imported_names, import_scopes = _collect_python_facts_for_path(
            path,
            root,
            ambiguous_python_modules,
        )
        _extend_symbol_resolution_facts(facts, per_file)
        _apply_python_import_bindings(
            path,
            root_resolved,
            calls_by_file,
            imported_names,
            import_scopes,
        )

def _collect_js_reexport_context(
    paths: list[Path], root: Path, nodes: list[dict], facts: _SymbolResolutionFacts,
) -> None:
    """Read export facts from unchanged modules reachable from the fresh batch."""
    def export_targets(module: _SymbolResolutionFacts):
        for export in module.exports:
            if export.target_path is not None:
                yield export.target_path
        for export in (*module.star_exports, *module.namespace_exports):
            yield export.target_path

    collect_runtime_bindings = any(use.scoped_import is not None for use in facts.uses)
    pending = deque(import_fact.target_path for import_fact in facts.imports)
    pending.extend(export_targets(facts))
    if not pending:
        return

    from graphify.build import _is_file_node_label

    root = _resolve_cached(root)
    live_modules = set()
    for node in nodes:
        source = node.get("source_file")
        # A file node is the live inventory entry, including barrels without
        # any declarations of their own.
        if not source or not _is_file_node_label(node.get("label"), source):
            continue
        path = _js_source_path(source, root)
        if path is not None and path.is_relative_to(root) and effective_suffix(path) in _JS_CACHE_BYPASS_SUFFIXES:
            live_modules.add(path)
    if not live_modules:
        return

    seen = {_resolve_cached(path) for path in paths}
    while pending:
        path = pending.popleft()
        if path in seen or path not in live_modules:
            continue
        seen.add(path)
        exports = _SymbolResolutionFacts()
        _collect_js_symbol_resolution_facts(
            [path], exports, exports_only=True, collect_runtime_bindings=collect_runtime_bindings,
        )
        pending.extend(export_targets(exports))

        # A local re-export can name an imported binding, possibly through
        # const aliases. Follow those imports without walking ordinary
        # implementation dependencies of the unchanged module.
        bindings = {export.local_name for export in exports.exports if export.local_name is not None}
        aliases = {alias.alias: alias.target_name for alias in exports.aliases}
        runtime_aliases: dict[str, set[str]] = {}
        for _, alias, target in exports.js_module_value_aliases:
            runtime_aliases.setdefault(alias, set()).add(target)
        frontier = list(bindings)
        for name in frontier:
            alias_target = aliases.get(name)
            if alias_target is not None and alias_target not in bindings:
                bindings.add(alias_target)
                frontier.append(alias_target)
            for runtime_target in sorted(runtime_aliases.get(name, ())):
                if runtime_target not in bindings:
                    bindings.add(runtime_target)
                    frontier.append(runtime_target)
        imports = [entry for entry in exports.imports if entry.local_name in bindings]
        pending.extend(entry.target_path for entry in imports)

        facts.imports.extend(imports)
        facts.aliases.extend(exports.aliases)
        facts.exports.extend(exports.exports)
        facts.star_exports.extend(exports.star_exports)
        facts.namespace_exports.extend(exports.namespace_exports)
        facts.js_module_value_aliases.update(exports.js_module_value_aliases)
        facts.js_module_function_lines.update(exports.js_module_function_lines)


def _package_export_context(
    paths: list[Path], root: Path, nodes: list[dict], facts: _SymbolResolutionFacts,
    ambiguous_python_modules: set[str] | None,
) -> None:
    """Preserve package bindings when an initializer or its client is refreshed.

    An edited initializer can switch to an unchanged package, and its clients
    can import from several packages. Read just their reachable export bindings.
    The unchanged initializers retain ownership of their nodes and edges.
    """
    pending = [f.target_path for f in facts.imports if f.target_path.name == "__init__.py"]
    if not pending:
        return
    root = _resolve_cached(root)
    live: set[Path] = set()
    sources = {s for node in nodes if isinstance(s := node.get("source_file"), str)}
    for source in sources:
        if Path(source).name != "__init__.py":
            continue
        path = _resolve_cached(root / source)
        if path.is_relative_to(root):
            live.add(path)
    live.difference_update(_resolve_cached(p) for p in paths)
    while pending:
        path = _resolve_cached(pending.pop())
        if path not in live:
            continue
        live.remove(path)
        # The Python collector emits named bindings only. A wildcard alone
        # supplies no known symbol to follow, just as in a clean extraction.
        context, _, _ = _collect_python_facts_for_path(path, root, ambiguous_python_modules or set())
        facts.exports.extend(context.exports)
        pending.extend(e.target_path for e in context.exports if e.target_path is not None)


def _python_module_export_context(
    paths: list[Path], root: Path, nodes: list[dict], facts: _SymbolResolutionFacts,
    ambiguous_python_modules: set[str] | None, raw_calls: list[dict] | None,
) -> None:
    """Read only unchanged bindings reached by an eligible named call."""
    pending: list[tuple[Path, str]] = []
    for call in raw_calls or ():
        if call.get("_python_stable_from_import") and not call.get("_ambiguous_python_import"):
            name, _, target_file = call["_python_import_binding"]
            path = _resolve_cached(target_file)
            if path.stem != "__init__":
                pending.append((path, name))
    if not pending:
        return

    root = _resolve_cached(root)
    sources = {s for node in nodes if isinstance(s := node.get("source_file"), str)}
    live = {_resolve_cached(root / s) for s in sources if effective_suffix(Path(s)) == ".py"}
    live.difference_update(_resolve_cached(p) for p in paths)
    seen: set[tuple[Path, str]] = set()
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        path, _ = key
        if path in live and path.is_relative_to(root) and effective_suffix(path) == ".py":
            live.remove(path)
            context, _, _ = _collect_python_facts_for_path(path, root, ambiguous_python_modules or set())
            facts.python_module_callable_bindings.update(context.python_module_callable_bindings)
            facts.python_module_reexports.update(context.python_module_reexports)
        if origin := facts.python_module_reexports.get(key):
            pending.append(origin)


def _augment_symbol_resolution_edges(
    paths: list[Path],
    nodes: list[dict],
    edges: list[dict],
    root: Path,
    ambiguous_python_modules: set[str] | None = None,
    resolution_context_nodes: list[dict] | None = None,
    raw_calls: list[dict] | None = None,
    ts_callable_scopes: dict[Path, _TsCallableScopeFacts] | None = None,
) -> dict[Path, dict[str, str]]:
    facts = _SymbolResolutionFacts()
    _collect_js_symbol_resolution_facts(
        paths, facts, ts_callable_scopes=ts_callable_scopes, raw_calls=raw_calls,
    )
    if resolution_context_nodes:
        _collect_js_reexport_context(paths, root, resolution_context_nodes, facts)
    _collect_python_symbol_resolution_facts(
        paths, root, facts,
        ambiguous_python_modules=ambiguous_python_modules,
        raw_calls=raw_calls,
    )
    if resolution_context_nodes:
        _package_export_context(paths, root, resolution_context_nodes, facts, ambiguous_python_modules)
        _python_module_export_context(
            paths, root, resolution_context_nodes, facts, ambiguous_python_modules, raw_calls,
        )
        _apply_symbol_resolution_facts(
            paths, nodes, edges, root, facts,
            resolution_context_nodes=resolution_context_nodes,
            raw_calls=raw_calls,
        )
    elif raw_calls:
        _apply_symbol_resolution_facts(paths, nodes, edges, root, facts, raw_calls=raw_calls)
    else:
        _apply_symbol_resolution_facts(paths, nodes, edges, root, facts)
    return facts.python_unresolved_imports


def _resolve_cross_file_imports(
    per_file: list[dict],
    paths: list[Path],
    all_nodes: list[dict] | None = None,
    all_edges: list[dict] | None = None,
    ambiguous_python_modules: set[str] | None = None,
    context_nodes: list[dict] | None = None,
    root: Path | None = None,
) -> list[dict]:
    """
    Two-pass import resolution: turn file-level imports into class-level edges.

    Pass 1 - build a global map: class/function name → node_id, per stem.
    Pass 2 - for each `from .module import Name`, look up Name in the global
              map and add a direct INFERRED edge from each class in the
              importing file to the imported entity.

    This turns:
        auth.py --imports_from--> models.py          (obvious, filtered out)
    Into:
        DigestAuth --uses--> Response  [INFERRED]    (cross-file, interesting!)
        BasicAuth  --uses--> Request   [INFERRED]

    ``context_nodes`` are an incremental run's unchanged corpus (read-only).
    They join the Pass 1 map only, so a re-extracted importer still finds a
    class declared in a file that was not re-extracted; edges are emitted for
    ``per_file`` alone. A relative context ``source_file`` is anchored at
    ``root`` so its stem matches the absolute stems of ``per_file``.
    """
    try:
        import tree_sitter_python  # noqa: F401  (availability check only)
        from tree_sitter import QueryCursor
    except ImportError:
        return []
    ambiguous_python_modules = ambiguous_python_modules or set()

    # Pass 1: _file_stem(path) → {ClassName: node_id}
    # Keyed by directory-qualified stem (e.g. "auth_models") to avoid collisions
    # when multiple files share the same filename in different directories.
    # A secondary bare-stem index handles absolute imports where only the module
    # name is known — first writer wins when names collide (inherently ambiguous).
    stem_to_entities: dict[str, dict[str, str]] = {}
    bare_to_qualified: dict[str, str] = {}
    indexed: list[tuple[dict, Path]] = [
        (node, Path(node["source_file"]))
        for file_result in per_file
        for node in file_result.get("nodes", [])
        if node.get("source_file")
    ]
    for node in context_nodes or ():
        src = node.get("source_file")
        if not src or Path(src).suffix.lower() != ".py":
            continue
        src_path = Path(src)
        if root is not None and not src_path.is_absolute():
            src_path = root / src_path
        indexed.append((node, src_path))
    for node, src_path in indexed:
        fq_stem = _file_stem(src_path)
        label = node.get("label", "")
        nid = node.get("id", "")
        # Index class-level entities only. Function/method labels end in "()"
        # so are excluded by the `endswith(")")` filter; file nodes end in ".py";
        # private/internal labels start with "_"; rationale nodes carry
        # file_type=="rationale" and must never participate in cross-file
        # import resolution (#563).
        if (
            label
            and not label.endswith((")", ".py"))
            and "_" not in label[:1]
            and node.get("file_type") != "rationale"
        ):
            stem_to_entities.setdefault(fq_stem, {})[label] = nid
            if src_path.stem not in bare_to_qualified:
                bare_to_qualified[src_path.stem] = fq_stem
    # Every stem under each path suffix that follows a separator, so an
    # absolute import's suffix lookup is one dict hit instead of a scan of
    # every stem per import. Lists keep stem_to_entities order.
    stems_by_suffix: dict[str, list[str]] = {}
    for fq in stem_to_entities:
        for match in re.finditer(r"[/\\]", fq):
            stems_by_suffix.setdefault(fq[match.end():], []).append(fq)

    # Pass 2: for each file, find `from .X import A, B, C`, then attribute the
    # `uses` edge to the specific local symbol (class OR function) whose body
    # actually references the imported name — not to every class that merely
    # shares the file (#2652). The edge is anchored at the real reference, not
    # the import line, so `source_location` points at genuine corroboration.
    new_edges: list[dict] = []
    node_by_id = {node["id"]: node for node in all_nodes if node.get("id")} if all_nodes else {}
    repointed_from: set[str] = set()
    TYPE_REPOINT_RELATIONS = frozenset({"references", "inherits", "implements", "extends"})
    # The #3252 repoint below only ever touches an edge whose source_file belongs
    # to the importing file. Index the edges by source_file once, when the first
    # file needs it, instead of scanning all of them per file (files x edges,
    # #4980). Each entry keeps the edge's position in all_edges, so a file's
    # edges are visited in the same order as before.
    edges_by_source: dict[object, list[tuple[int, dict]]] = {}
    edges_indexed = False

    for file_result, path in zip(per_file, paths):
        str_path = str(path)
        file_srcs = {n.get("source_file") for n in file_result.get("nodes", []) if n.get("source_file")}
        file_srcs.add(str_path)
        file_srcs.add(path.as_posix())
        own_stems = {_file_stem(Path(s)) for s in file_srcs}

        # Map each local symbol (class or function) to its node id, keyed by the
        # bare symbol name. Function labels end in "()"; the file node ends in
        # ".py"; rationale nodes never import (#563). First writer wins on a
        # name collision (inherently ambiguous within a file).
        name_to_nid: dict[str, str] = {}
        for n in file_result.get("nodes", []):
            if n.get("source_file") != str_path or n.get("file_type") == "rationale":
                continue
            label = n.get("label", "")
            if not label or label.endswith(".py"):
                continue
            sym_name = label[:-2] if label.endswith("()") else label
            if sym_name and sym_name not in name_to_nid:
                name_to_nid[sym_name] = n["id"]
        if not name_to_nid:
            continue

        # Parse imports from this file. The tree is dropped before the next file.
        parsed = _parse_python_tree(path)
        if parsed is None:
            continue
        source, root_node = parsed

        # local_name -> target node id (local_name honours `import X as Y`, so a
        # reference to the alias in the body still attributes correctly).
        import_targets: dict[str, str] = {}
        # referenced name -> {source symbol nid: first reference line}
        ref_sources: dict[str, dict[str, int]] = {}

        def _text(n) -> str:
            return source[n.start_byte:n.end_byte].decode("utf-8", errors="replace")

        def resolve_import(node) -> None:
            # Find the module name - handles both absolute and relative imports.
            # Relative: `from .models import X` → relative_import → dotted_name
            # Absolute: `from models import X`  → module_name field
            # target_fq is the directory-qualified stem used as the key in
            # stem_to_entities. Relative imports are resolved exactly via the
            # importing file's directory; absolute imports fall back to the
            # bare-stem secondary index (first-writer-wins when names collide).
            target_fq: str | None = None
            absolute_module: str | None = None
            for child in node.children:
                if child.type == "relative_import":
                    prefix_text = ""
                    dotted_text = ""
                    for sub in child.children:
                        if sub.type == "import_prefix":
                            prefix_text = _text(sub)
                        elif sub.type == "dotted_name":
                            dotted_text = _text(sub)
                    dots = prefix_text.count(".") if prefix_text else 1
                    cur_dir = path.parent
                    for _ in range(dots - 1):
                        cur_dir = cur_dir.parent
                    if dotted_text:
                        candidate = cur_dir.joinpath(*dotted_text.split(".")).with_suffix(".py")
                    else:
                        candidate = cur_dir / "__init__.py"
                    target_fq = _file_stem(candidate)
                    break
                if child.type == "dotted_name" and target_fq is None:
                    dotted_name = _text(child)
                    absolute_module = dotted_name
                    if _make_id(dotted_name) in ambiguous_python_modules:
                        return
                    dotted_as_path = "/".join(dotted_name.split("."))
                    if dotted_as_path in stem_to_entities:
                        target_fq = dotted_as_path
                    else:
                        suffix_matches = stems_by_suffix.get(dotted_as_path, [])
                        if len(suffix_matches) == 1:
                            target_fq = suffix_matches[0]
                        else:
                            bare = dotted_name.split(".")[-1]
                            target_fq = bare_to_qualified.get(bare)

            if not target_fq or target_fq not in stem_to_entities:
                return
            if target_fq in own_stems:
                # A module cannot import its own names. Only the bare-stem fallback
                # lands here: `from werkzeug.wrappers import Request` inside a local
                # `wrappers.py` matched that very file, so `class Request(RequestBase)`
                # was rewired to inherit from itself.
                return

            # Imported names come AFTER the 'import' keyword token. For
            # `import X as Y` the target is found via X but the body uses Y.
            past_import_kw = False
            for child in node.children:
                if child.type == "import":
                    past_import_kw = True
                    continue
                if not past_import_kw:
                    continue
                imported_name: str | None = None
                local_name: str | None = None
                if child.type == "dotted_name":
                    imported_name = local_name = _text(child)
                elif child.type == "aliased_import":
                    name_node = child.child_by_field_name("name")
                    alias_node = child.child_by_field_name("alias")
                    if name_node is not None:
                        imported_name = _text(name_node)
                        local_name = _text(alias_node) if alias_node is not None else imported_name
                if not imported_name or not local_name:
                    continue
                if (
                    absolute_module is not None
                    and _make_id(f"{absolute_module}.{imported_name}")
                    in ambiguous_python_modules
                ):
                    continue
                tgt_nid = stem_to_entities[target_fq].get(imported_name)
                if tgt_nid:
                    import_targets[local_name] = tgt_nid

        structure_query, identifier_query = _python_reference_queries()
        structure = QueryCursor(structure_query).captures(root_node)
        # Imports never nest, so start order is the preorder a full walk visits
        # them in, which keeps import_targets' insertion and overwrite order.
        import_nodes = sorted(structure.get("import", ()), key=lambda n: n.start_byte)
        for node in import_nodes:
            resolve_import(node)

        # ref_sources is only read for imported names, so a file that imports
        # nothing resolvable needs no identifier pass at all.
        if import_targets:
            # Attribute a reference to the outermost definition that maps to a
            # local symbol: a class is a unit (a reference inside one of its
            # methods counts for the class, matching the documented
            # DigestAuth->Response edge), and a module-level function is its own
            # source. Definitions nested in an owner never override it; ones
            # nested in an unmapped definition still can. Trees nest properly,
            # so a start before the current owner's end means "inside it".
            owner_starts: list[int] = []
            owners: list[tuple[int, str]] = []
            for node in sorted(structure.get("definition", ()), key=lambda n: n.start_byte):
                if owners and node.start_byte < owners[-1][0]:
                    continue
                name_node = node.child_by_field_name("name")
                if name_node is None:
                    continue
                mapped = name_to_nid.get(_text(name_node))
                if mapped is not None:
                    owner_starts.append(node.start_byte)
                    owners.append((node.end_byte, mapped))
            # Identifiers inside an import statement are the import itself, not
            # a real use.
            import_starts = [node.start_byte for node in import_nodes]
            import_ends = [node.end_byte for node in import_nodes]
            references = []
            if owners:
                for node in QueryCursor(identifier_query).captures(root_node).get("identifier", ()):
                    name = _text(node)
                    if name not in import_targets:
                        continue
                    start = node.start_byte
                    owner = bisect.bisect_right(owner_starts, start) - 1
                    if owner < 0 or start >= owners[owner][0]:
                        continue
                    imp = bisect.bisect_right(import_starts, start) - 1
                    if imp >= 0 and start < import_ends[imp]:
                        continue
                    references.append((start, name, owners[owner][1], node.start_point[0] + 1))
            # Document order is the preorder of these leaves, so the first
            # reference per (name, owner) keeps its line and owner order.
            references.sort()
            for _, name, owner_nid, line in references:
                ref_sources.setdefault(name, {}).setdefault(owner_nid, line)

        for name, tgt_nid in import_targets.items():
            for src_nid, line in ref_sources.get(name, {}).items():
                if src_nid == tgt_nid:
                    continue
                new_edges.append({
                    "source": src_nid,
                    "target": tgt_nid,
                    "relation": "uses",
                    "confidence": "INFERRED",
                    # 0.95 = "direct structural evidence (named cross-file
                    # reference)" from the extraction-spec rubric, which is
                    # exactly what this edge is: a name this file imports, then
                    # references. Omitting the score entirely fell through to the
                    # 0.5 default the same rubric forbids outright (#2813).
                    "confidence_score": 0.95,
                    "source_file": str_path,
                    "source_location": f"L{line}",
                    "weight": 0.8,
                })

        # Repoint AST type-reference and inheritance edges from sourceless stubs
        # to the exact imported target definition (#3252).
        if all_edges and import_targets:
            if not edges_indexed:
                for position, edge in enumerate(all_edges):
                    edges_by_source.setdefault(edge.get("source_file"), []).append((position, edge))
                edges_indexed = True
            file_edges = sorted(
                (entry for src in file_srcs for entry in edges_by_source.get(src, ())),
                key=lambda entry: entry[0],
            )
            for _, edge in file_edges:
                if edge.get("relation") not in TYPE_REPOINT_RELATIONS:
                    continue
                tgt = edge.get("target")
                tgt_node = node_by_id.get(tgt)
                if not tgt_node or tgt_node.get("source_file"):
                    continue
                stub_label = tgt_node.get("label", "")
                resolved_id = import_targets.get(stub_label)
                if resolved_id and resolved_id != tgt:
                    edge["target"] = resolved_id
                    repointed_from.add(tgt)

    if all_nodes is not None and all_edges is not None and repointed_from:
        still_referenced = {e.get("source") for e in all_edges} | {e.get("target") for e in all_edges}
        all_nodes[:] = [
            node for node in all_nodes
            if node.get("id") not in repointed_from or node.get("id") in still_referenced
        ]

    return new_edges

_DECLDEF_HEADER_SUFFIXES = frozenset({".h", ".hpp", ".hh", ".hxx"})

_DECLDEF_IMPL_SUFFIXES = frozenset({".m", ".mm", ".cpp", ".cc", ".cxx", ".c", ".ino"})

def _cpp_source_key(source_file: str | Path, root: Path) -> str:
    """Portable source/proof identity; the permitted corpus is checked separately."""
    if not source_file:
        return ""
    try:
        path = _resolve_cached(root / source_file)
        try:
            return os.path.relpath(path, _resolve_cached(root)).replace("\\", "/")
        except ValueError:
            # No relative path to a root on another Windows drive; the absolute
            # path is still a distinct identity for the file.
            return path.as_posix()
    except (OSError, RuntimeError, ValueError):
        return ""


def _cpp_reconciliation_paths(
    paths: list[Path], nodes: list[dict], root: Path,
    available_paths: list[Path] | None = None,
    changed_paths: list[Path] | None = None,
) -> list[Path]:
    """Reparse a persisted forward group when one of its source/proof files changes."""
    groups = [set(n["_cpp_reconcile_files"]) for n in nodes if n.get("_cpp_reconcile_files")]
    if not groups:
        return paths
    selected = {_cpp_source_key(p, root) for p in [*paths, *(changed_paths or [])]} - {""}
    if not any(group & selected for group in groups):
        return paths
    available = available_paths if available_paths is not None else [
        *paths, *(Path(n["source_file"]) for n in nodes if n.get("source_file")),
    ]
    allowed = {_cpp_source_key(p, root) for p in available} - {""}
    changed = True
    while changed:
        changed = False
        for group in groups:
            if group & selected:
                additions = (group & allowed) - selected
                selected.update(additions)
                changed = changed or bool(additions)
    original = {_cpp_source_key(p, root) for p in paths}
    return paths + [root / sf for sf in sorted((selected & allowed) - original)
                    if (root / sf).is_file()]


def _cpp_exact_includes(resolution_nodes: list[dict], edges: list[dict], root: Path) -> dict[str, set[str]]:
    """Build equivalence evidence only from exact unconditional in-corpus includes."""
    by_id = {n["id"]: n for n in resolution_nodes}
    includes: dict[str, set[str]] = {}
    for edge in edges:
        if (edge.get("relation") != "imports" or not edge.get("_cpp_include_proof")
                or (edge.get("metadata") or {}).get("cpp_conditions")):
            continue
        source = _cpp_source_key(edge.get("source_file", ""), root)
        target_file = edge.get("target_file") or by_id.get(edge.get("target"), {}).get("source_file")
        if source and target_file:
            target = _cpp_source_key(target_file, root)
            if target:
                includes.setdefault(source, set()).add(target)

    return includes


def _cpp_include_path(includes: dict[str, set[str]], start: str, target: str) -> list[str]:
    if not start or not target:
        return []
    pending = [(start, [start])]
    visited = {start}
    for current, path in pending:
        if current == target:
            return path
        for following in sorted(includes.get(current, ())):
            if following not in visited:
                visited.add(following)
                pending.append((following, [*path, following]))
    return []


def _merge_cpp_forward_classes(
    nodes: list[dict], edges: list[dict], raw_calls: list[dict],
    resolution_nodes: list[dict], context_edges: list[dict], root: Path,
) -> None:
    """Fold plain class forwards only with one exactly named, include-reachable definition.

    Unlike sibling-stem decl/def folding, this pass has distinct IDs to rewire.
    Templates, nested/local/anonymous and conditional declarations stay separate;
    guessed include-path fallback is not equivalence evidence.
    """
    includes = _cpp_exact_includes(resolution_nodes, [*edges, *context_edges], root)

    groups: dict[str, list[dict]] = {}
    for node in resolution_nodes:
        qualified = node.get("_cpp_qualified")
        if node.get("_callable_class") and qualified:
            groups.setdefault(qualified, []).append(node)
    remap = {}
    fresh_objects = {id(n) for n in nodes}
    for group in groups.values():
        if any(n.get("_cpp_class_kind") not in {"forward", "definition"}
               or (n.get("metadata") or {}).get("cpp_conditions") for n in group):
            continue
        definitions = [n for n in group if n["_cpp_class_kind"] == "definition"]
        if len(definitions) != 1:
            continue
        keeper = definitions[0]
        # Context is read-only; affected groups are re-extracted above.
        if id(keeper) not in fresh_objects:
            continue
        definition_file = _cpp_source_key(keeper["source_file"], root)
        sites = []
        proof_files = {definition_file}
        for declaration in group:
            if declaration["_cpp_class_kind"] != "forward":
                continue
            declaration_file = _cpp_source_key(declaration["source_file"], root)
            path = (_cpp_include_path(includes, definition_file, declaration_file)
                    or _cpp_include_path(includes, declaration_file, definition_file))
            if not path:
                continue
            remap[declaration["id"]] = keeper["id"]
            sites.append({"source_file": declaration_file,
                          "source_location": declaration.get("source_location", "")})
            proof_files.update(path)
        if sites:
            keeper.setdefault("metadata", {})["cpp_declaration_sites"] = sorted(
                sites, key=lambda site: (site["source_file"], site["source_location"]),
            )
            keeper["_cpp_reconcile_files"] = sorted(proof_files)
    if remap:
        nodes[:] = [n for n in nodes if n["id"] not in remap]
        for edge in edges:
            for endpoint in ("source", "target"):
                edge[endpoint] = remap.get(edge.get(endpoint), edge.get(endpoint))
        for call in raw_calls:
            call["caller_nid"] = remap.get(call.get("caller_nid"), call.get("caller_nid"))


def _merge_cpp_member_declarations(
    nodes: list[dict], edges: list[dict], raw_calls: list[dict],
    resolution_nodes: list[dict], context_edges: list[dict], root: Path,
) -> None:
    """Unify only unique, exactly matching zero-argument members of one proven owner."""
    includes = _cpp_exact_includes(resolution_nodes, [*edges, *context_edges], root)
    owners: dict[str, list[dict]] = {}
    members: dict[str, list[dict]] = {}
    for node in resolution_nodes:
        if node.get("_callable_class") and node.get("_cpp_qualified"):
            owners.setdefault(node["_cpp_qualified"], []).append(node)
        for record in node.get("_cpp_member_records", []):
            members.setdefault(record["qualified"], []).append(node)
    owned = {(e.get("source"), e.get("target")) for e in [*edges, *context_edges]
             if e.get("relation") == "method"}
    fresh_objects = {id(n) for n in nodes}
    remap = {}
    merged_owners = {}
    for qualified, group in members.items():
        if "::" not in qualified or len(group) != 2:
            continue
        scope, name = qualified.rsplit("::", 1)
        classes = owners.get(scope, [])
        # A plain forward declares no members, so one that
        # _merge_cpp_forward_classes left unfolded (no include path to the
        # definition) is not a rival owner. Any other kind beside the single
        # definition (a second definition, a template or conditional class)
        # keeps the scope uncertain.
        definitions = [c for c in classes if c.get("_cpp_class_kind") == "definition"]
        if len(definitions) != 1 or any(
                c.get("_cpp_class_kind") not in {"forward", "definition"} for c in classes):
            continue
        owner = definitions[0]
        if any(len(n["_cpp_member_records"]) != 1
               or not n["_cpp_member_records"][0].get("signature")
               or (n.get("metadata") or {}).get("cpp_conditions") for n in group):
            continue
        declarations = [n for n in group if n["_cpp_member_records"][0]["kind"] == "declaration"]
        definitions = [n for n in group if n["_cpp_member_records"][0]["kind"] == "definition"]
        if len(declarations) != 1 or len(definitions) != 1:
            continue
        declaration, definition = declarations[0], definitions[0]
        if (id(declaration) not in fresh_objects or id(definition) not in fresh_objects
                or (owner["id"], declaration["id"]) not in owned
                or declaration["_cpp_member_records"][0]["signature"] != definition["_cpp_member_records"][0]["signature"]):
            continue
        declaration_file = _cpp_source_key(declaration["source_file"], root)
        definition_file = _cpp_source_key(definition["source_file"], root)
        path = _cpp_include_path(includes, definition_file, declaration_file)
        if not path:
            continue
        remap[definition["id"]] = declaration["id"]
        merged_owners[declaration["id"]] = owner["id"]
        # Store the impl's raw source_file, not the _cpp_source_key form. The key
        # is relpath'd against ``root`` (the cache/out root here, not the scan
        # root), so for an out-of-tree corpus it is a `../`-walk that the build's
        # _norm_source_file cannot re-anchor (it only relativizes absolute paths).
        # The sibling decl/def merge below stores the raw source_file for exactly
        # this reason, so definition_file normalizes to the same root as
        # source_file. The key form is still right for include-path proofs.
        declaration["definition_file"] = definition["source_file"]
        declaration["definition_location"] = definition.get("source_location", "")
        declaration["_cpp_reconcile_files"] = sorted(set(path) | set(owner.get("_cpp_reconcile_files", [])))
    if remap:
        by_id = {n["id"]: n for n in resolution_nodes}
        member_names: dict[str | None, set[str]] = {}
        for owner_id, member_id in owned:
            label = by_id.get(member_id, {}).get("label", "")
            if label.startswith(".") and label.endswith("()"):
                member_names.setdefault(owner_id, set()).add(label[1:-2])
        nodes[:] = [n for n in nodes if n["id"] not in remap]
        for edge in edges:
            for endpoint in ("source", "target"):
                edge[endpoint] = remap.get(edge.get(endpoint), edge.get(endpoint))
        for call in raw_calls:
            for key in ("caller_nid", "evidence_owner"):
                if key in call:
                    call[key] = remap.get(call[key], call[key])
            owner_id = merged_owners.get(call.get("caller_nid"))
            if (owner_id and not call.get("is_member_call")
                    and call.get("callee") in member_names.get(owner_id, ())):
                call["is_member_call"] = True
                call["receiver"] = "this"


def _decldef_class_stem(source_file: str) -> tuple[str, str] | None:
    """Return ``(dir, base_stem)`` for a header/impl source file, else None.

    The base stem strips an ObjC category suffix (``Foo+Cat.m`` -> ``Foo``) so a
    category implementation pairs with its ``Foo.h`` declaration. Files with an
    extension that is neither a header nor an impl extension return None and are
    never considered for the merge.
    """
    if not source_file:
        return None
    p = Path(source_file)
    suffix = p.suffix.lower()
    if suffix not in _DECLDEF_HEADER_SUFFIXES and suffix not in _DECLDEF_IMPL_SUFFIXES:
        return None
    stem = p.stem.split("+", 1)[0]  # ObjC category: Foo+Cat -> Foo
    if not stem:
        return None
    return (str(p.parent), stem)

def _source_stem(node: dict) -> str:
    """Filename stem of a node's ``source_file`` (``""`` when it has none)."""
    return Path(str(node.get("source_file", ""))).stem


def _merge_decl_def_classes(
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Merge a class (and its methods) declared in a header with its definition in
    a sibling impl file into ONE node, for C/C++/ObjC (#1547, #1556).

    A class declared in ``Foo.h`` (``class Foo`` / ``@interface Foo``) and defined
    in the sibling ``Foo.cpp`` / ``Foo.m`` (``@implementation Foo``, plus — after
    the C++ qualified-name fix — out-of-class method definitions ``Foo::bar``)
    produces TWO nodes per symbol. Both are keyed off the file *stem*, and
    ``_file_stem`` drops the extension, so the header symbol and its impl
    counterpart get the IDENTICAL id and differ only in ``source_file`` and label
    (the C++ def label is ``Foo::bar()`` vs the decl's ``bar``; the ObjC impl class
    label equals the interface's). Left alone, ``_disambiguate_colliding_node_ids``
    SPLITS those id-collisions apart by path, fragmenting one class into two def
    nodes — which then trips every resolver's single-definition god-node guard
    (``len(defs) != 1`` -> bail), cascading into lost .h<->.m/.cpp linkage and dead
    cross-file calls.

    This pass runs BEFORE disambiguation and collapses each such id-collision to
    ONE node — the header (declaration) variant, consistent with the #1475
    header_remaps direction — so disambiguation sees a single source_file per id
    and leaves it alone, and the downstream resolvers see ONE definition. Because
    the colliding nodes already share an id, no edge re-pointing is needed: every
    edge that referenced the impl symbol already points at the surviving id. We
    only drop the redundant duplicate node and prefer the header's label — but
    the dropped impl node's provenance is preserved on the survivor as
    ``definition_file`` / ``definition_location``, so the definition site is
    still reachable from the merged node.

    GOD-NODE GUARDS (false merges are the main risk):

      * Collapse fires ONLY when every node in an id-collision group comes from a
        SIBLING header/impl set — same directory, same base stem (ObjC categories
        ``Foo+Cat.m`` compare by the stem before ``+``), header extension paired
        with impl extension — AND the group contains exactly ONE header file.
      * Two unrelated ``class Logger`` in DIFFERENT directories never collide on id
        (the id embeds the full file stem / directory path), so they are never
        grouped and never merge. Two same-named classes in the SAME directory but
        different base stems likewise key to different ids. Any id-collision that
        is NOT a clean single-header sibling set is left untouched for
        disambiguation to split (the conservative default).

    The class and its method/field members fold in together: members are keyed
    ``_make_id(class_id, name)`` (ObjC) or, for an out-of-class C++ definition,
    ``_make_id(stem, "Foo::bar")`` which normalizes to the same id as the in-class
    member ``_make_id(class_id, "bar")``. So every decl/def member pair is itself an
    id-collision across the same sibling file set and collapses by the same rule.
    """
    # Group every code node by id, recording the distinct source files involved.
    by_id: dict[str, list[dict]] = {}
    for n in all_nodes:
        if n.get("file_type") != "code":
            continue
        nid = n.get("id")
        sf = str(n.get("source_file", ""))
        if not isinstance(nid, str) or not nid or not sf:
            continue
        by_id.setdefault(nid, []).append(n)

    # Actual C++ classes and their members need include/scope proof even when
    # sibling stems collide. Let disambiguation retain them before reconciliation.
    cpp_separate: set[str | None] = {nid for nid, group in by_id.items()
                    if sum("_cpp_class_kind" in n for n in group) > 1}
    while cpp_separate:
        children = {e.get("target") for e in all_edges if e.get("source") in cpp_separate
                    and e.get("relation") in {"method", "defines", "contains"}}
        if children <= cpp_separate:
            break
        cpp_separate.update(children)

    # Identify, per surviving id, which node to keep (header preferred). We can't
    # mutate all_nodes mid-scan, so collect a set of node object ids to drop.
    drop_objs: set[int] = set()
    merged_ids: set[str] = set()
    for nid, group in by_id.items():
        if len(group) < 2:
            continue
        if nid in cpp_separate:
            continue
        if any(record.get("zero_args") for n in group for record in n.get("_cpp_member_records", [])):
            continue
        # The distinct source files of this collision must form a clean sibling
        # header/impl set with exactly one header. Each file must parse as a
        # header/impl file (others -> bail), share one directory + base stem.
        sibling_keys: set[tuple[str, str]] = set()
        headers: list[dict] = []
        ok = True
        for node in group:
            sf = str(node.get("source_file", ""))
            ds = _decldef_class_stem(sf)
            if ds is None:
                ok = False
                break
            sibling_keys.add(ds)
            if Path(sf).suffix.lower() in _DECLDEF_HEADER_SUFFIXES:
                headers.append(node)
        if not ok:
            continue
        # All from one (dir, base_stem) sibling family. Pick the declaring header.
        # Usually there is exactly one. An ObjC class whose members are split across
        # categories has several (`Foo.h`, `Foo+Cat.h`) — fold those too, keeping the
        # BASE header (the stem with no `+`), or the lowest-sorting category header
        # when the base class lives outside the corpus (`NSString+Trim.h`). Two
        # NON-category headers still bail to disambiguation, as before, so an
        # unrelated `Foo.h` / `Foo.hpp` pair is untouched.
        if len(sibling_keys) != 1 or not headers:
            continue
        if len(headers) == 1:
            keeper = headers[0]
        else:
            base_headers = [h for h in headers if "+" not in _source_stem(h)]
            if len(base_headers) > 1:
                continue
            keeper = base_headers[0] if base_headers else min(headers, key=_source_stem)
        # The keeper is the DECLARATION, so without this the graph reports the
        # header as the symbol's only location and the definition site — the file
        # and line a reader actually wants — is discarded with the dropped node.
        # Recorded as separate attributes: the survivor's id, label and
        # source_file are untouched, so no existing graph is re-keyed, no edge
        # moves, and the single-definition guarantee downstream resolvers rely on
        # is unchanged. Chosen deterministically (lowest source_file, then
        # location) so an ObjC class whose members are split across several
        # category impls does not depend on node arrival order.
        impls = sorted(
            (n for n in group
             if n is not keeper
             and Path(str(n.get("source_file", ""))).suffix.lower()
             in _DECLDEF_IMPL_SUFFIXES),
            key=lambda n: (str(n.get("source_file", "")),
                           str(n.get("source_location", ""))),
        )
        if impls:
            definition = impls[0]
            if definition.get("source_file"):
                keeper["definition_file"] = definition["source_file"]
            if definition.get("source_location"):
                keeper["definition_location"] = definition["source_location"]

        for node in group:
            if node is not keeper:
                drop_objs.add(id(node))
                merged_ids.add(nid)

    if not drop_objs:
        return

    # Drop the redundant duplicate nodes. The surviving (header) node keeps its
    # own label/source_file (and now carries the impl's definition_file/
    # definition_location); edges are unchanged because the id is identical. Then
    # de-dup any now-identical edges (e.g. the impl file's `contains`/`method`
    # edge that duplicates the header's after the collapse). Only edges touching
    # a merged id are twins. Every other edge in the batch is left alone: two
    # unrelated files can still share raw ids here (sample.cu and sample.metal
    # both define Vec3), and disambiguation splits those apart only later, so a
    # batch-wide de-dup kept one file's edges and dropped the other's depending
    # on input order. It also dropped every self-loop, such as a recursive call.
    all_nodes[:] = [n for n in all_nodes if id(n) not in drop_objs]

    seen_keys: set[tuple] = set()
    rewritten: list[dict] = []
    for e in all_edges:
        src = e.get("source")
        tgt = e.get("target")
        if src not in merged_ids and tgt not in merged_ids:
            rewritten.append(e)
            continue
        if src == tgt:
            continue
        k = (src, tgt, e.get("relation"), e.get("context"))
        if e.get("relation") == "calls":
            # A repeat call site is not a merge twin; keep it for the build's `also_seen`.
            k += (e.get("source_file"), e.get("source_location"))
        if k in seen_keys:
            continue
        seen_keys.add(k)
        rewritten.append(e)
    all_edges[:] = rewritten


_GO_COMMENT_RE = re.compile(rb"//[^\n]*|/\*.*?\*/", re.DOTALL)
_GO_PACKAGE_RE = re.compile(rb"^\s*package\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)


def _go_package_clause(path: Path) -> str | None:
    """The package name a Go file's ``package`` clause declares, or None if unreadable."""
    try:
        source = _read_source_bytes(path, warn=False)
    except Exception:
        return None
    m = _GO_PACKAGE_RE.search(_GO_COMMENT_RE.sub(b" ", source))
    return m.group(1).decode("ascii") if m else None


def _fold_go_types_into_context(
    all_nodes: list[dict],
    all_edges: list[dict],
    root: Path,
    context_nodes: list[dict],
    context_edges: list[dict],
) -> None:
    """Drop a re-extracted copy of a Go type declared in an unchanged file.

    The incremental twin of :func:`_merge_go_package_types`: a file that only
    declares methods on a type mints the type's id again. In a full build the fold
    keeps the declaring file's node, salted by its path when another package
    declares the same name, and moves the copy's edges onto it. Re-extracted without
    that file, the copy took the declaration's place. A ``_test.go`` copy is left
    alone, as the fold reads its package clause before merging it.
    """
    from graphify.ids import make_id

    declared = {str(e.get("target", "")) for e in context_edges if e.get("relation") == "contains"}
    homes: dict[tuple[str, Path], str] = {}
    for n in context_nodes:
        nid, source = n.get("id"), str(n.get("source_file") or "")
        if nid not in declared or not source.endswith(".go"):
            continue
        prefix = make_id(Path(source).as_posix()) + "_"
        bare = nid[len(prefix):] if nid.startswith(prefix) and len(nid) > len(prefix) else nid
        homes[(bare, Path(os.path.abspath(root / source)).parent)] = nid
    if not homes:
        return
    fresh_declared = {str(e.get("target", "")) for e in all_edges if e.get("relation") == "contains"}

    moved: dict[tuple[str, str], str] = {}
    kept: list[dict] = []
    for n in all_nodes:
        source = str(n.get("source_file") or "")
        label = str(n.get("label", ""))
        home = None
        if (source.endswith(".go") and not source.endswith("_test.go") and label
                and "." not in label and "(" not in label and n.get("id") not in fresh_declared):
            home = homes.get((str(n.get("id")), Path(os.path.abspath(root / source)).parent))
        if home is None:
            kept.append(n)
        elif home != n.get("id"):
            moved[(n["id"], source)] = home
    all_nodes[:] = kept
    for e in all_edges:
        source = str(e.get("source_file") or "")
        for end in ("source", "target"):
            home = moved.get((str(e.get(end, "")), source))
            if home is not None:
                e[end] = home


def _merge_go_package_types(
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Merge a Go package's type declared in one file with the copies minted by the
    other files that declare methods on it into ONE node (#3399).

    ``extract_go`` keys a type on its package directory, so ``type Server`` in ``a.go``
    and ``func (s *Server) Close()`` in ``b.go`` mint the SAME id twice, differing only
    in ``source_file``. Left alone, ``_disambiguate_colliding_node_ids`` splits them
    apart by path, fragmenting one type into several partial nodes that each own some of
    its methods — the declaring file's node owning none of them — which every
    single-definition god-node guard downstream then reads as an ambiguity and bails on.
    This is the Go analogue of ``_merge_decl_def_classes`` and runs at the same point,
    before disambiguation.

    GOD-NODE GUARDS:

      * Only ``.go`` nodes in ONE directory — Go's package unit — fold together. The
        id folds in only the directory's NAME, so ``a/svc`` and ``b/svc`` collide on
        id while being different packages; those stay split from each other, and
        each directory's own copies fold separately (#5304).
      * A ``_test.go`` member folds only when its package clause names the same
        package as the group's other files (#5209). An internal test file
        (``package svc``) commonly adds test-only methods to a package type, while an
        external test package (``package svc_test``) shares the directory but declares
        types of its own; same-directory is not evidence of same package there, so a
        clause that differs or cannot be read keeps the group split.

    No edge re-pointing is needed here: the group already shares one id, so every edge
    already points at the survivor. The declaration site wins — the file holding
    ``type X``, the only one with a ``contains`` edge to it — and the dropped nodes'
    methods keep their own ``source_file``, so no location is lost with them.

    When the id still collides afterwards (another directory's package declares the
    same name), ``_disambiguate_colliding_node_ids`` salts each survivor by its own
    path and re-points edges by the path that EMITTED them, which for a dropped
    sibling's ``method`` edges is in no salt. The survivor therefore lists the files
    it absorbed in a transient ``_go_folded_files``, which that pass consumes so those
    edges follow it instead of staying on the dead bare id (#5304).
    """
    by_id: dict[str, list[dict]] = {}
    for n in all_nodes:
        nid = n.get("id")
        label = str(n.get("label", ""))
        if not isinstance(nid, str) or not nid or n.get("file_type") != "code":
            continue
        # A Go type name holds neither character, while every other label the extractor
        # mints does: `Run()`, `.Close()`, and the file node's own `a.go`.
        if not label or "." in label or "(" in label:
            continue
        if Path(str(n.get("source_file", ""))).suffix.lower() != ".go":
            continue
        by_id.setdefault(nid, []).append(n)

    declaring_files: dict[str, set[str]] = {}
    for e in all_edges:
        if e.get("relation") == "contains":
            declaring_files.setdefault(str(e.get("target", "")), set()).add(
                str(e.get("source_file", "")))

    drop_objs: set[int] = set()
    for nid, group in by_id.items():
        if len(group) < 2:
            continue
        # Fold each directory on its own: `alpha/` and `other/alpha/` share the id but
        # are two packages, and each may spread its own type over sibling files.
        by_dir: dict[Path, list[dict]] = {}
        for n in group:
            by_dir.setdefault(Path(str(n.get("source_file", ""))).parent, []).append(n)
        for dir_members in by_dir.values():
            # Go identifiers are case sensitive, so an exported `Service` and an
            # unexported `service` share this id only because ids fold case; split
            # the directory group back apart by the exact label before folding, or an
            # interface and its own implementing struct merge into one node and lose
            # every edge the other side of that pair carried (#6150).
            by_label: dict[str, list[dict]] = {}
            for n in dir_members:
                by_label.setdefault(str(n.get("label", "")), []).append(n)
            for members in by_label.values():
                if len(members) < 2:
                    continue
                files = [Path(str(n.get("source_file", ""))) for n in members]
                if any(f.name.endswith("_test.go") for f in files):
                    clauses = {_go_package_clause(f) for f in files}
                    if len(clauses) != 1 or None in clauses:
                        continue
                # A type whose declaring file is outside the corpus leaves the whole
                # group method-only; one node is still the answer, so fold on the
                # lowest path.
                declared = declaring_files.get(nid, set())
                candidates = [n for n in members
                              if str(n.get("source_file", "")) in declared] or members
                keeper = min(candidates, key=lambda n: (str(n.get("source_file", "")),
                                                        str(n.get("source_location", ""))))
                folded = keeper.setdefault("_go_folded_files", [])
                for node in members:
                    if node is not keeper:
                        drop_objs.add(id(node))
                        folded.append(str(node.get("source_file", "")))

    if drop_objs:
        all_nodes[:] = [n for n in all_nodes if id(n) not in drop_objs]

    # A file in ANOTHER package that names the type (`svc *alpha.Service` in a field,
    # parameter or return type) mints a sourceless `alpha.Service` stub, and
    # `_make_id` folds that label onto the very id the declaration carries
    # (`alpha_service`). The stub's origin_file then makes
    # `_disambiguate_colliding_node_ids` see two source paths and salt BOTH apart,
    # so the declaration's id changes while the `method` edges a sibling file emitted
    # (keyed by that sibling's own path, which is in neither salt) stay on the dead
    # bare id, and every member call through the type is dropped (#5304). Move such a
    # stub to an id of its own before that pass: it is still a qualified stub, so
    # `_resolve_go_type_references` re-points its edges through the referencing
    # file's import exactly as before; it just no longer collides with the
    # declaration it may well resolve to.
    stub_renames: dict[tuple[str, str], str] = {}
    for n in all_nodes:
        nid = n.get("id")
        label = str(n.get("label", ""))
        origin = str(n.get("origin_file", ""))
        if (nid in by_id and not n.get("source_file") and "." in label
                and Path(origin).suffix.lower() == ".go"):
            new_id = _make_id("go", "ref", label)
            stub_renames[(nid, origin)] = new_id
            n["id"] = new_id
    if stub_renames:
        for e in all_edges:
            renamed = stub_renames.get((str(e.get("target", "")), str(e.get("source_file", ""))))
            if renamed:
                e["target"] = renamed


def _resolve_cross_file_java_imports(
    per_file: list[dict],
    paths: list[Path],
) -> list[dict]:
    """Two-pass Java import resolution.

    Pass 1: build a global index {ClassName: [(node_id, package), ...]} across
    all Java nodes (packages come from a re-parse; node metadata doesn't carry
    them).
    Pass 2: re-parse each Java file; for every `import a.b.C;`, resolve C against
    the index, skipping candidates whose defining file declares a different
    package — an external `org.springframework.stereotype.Component` must not
    link to a local `com.example.model.Component` (#2504). Wildcard and stdlib
    imports produce no edge.
    """
    try:
        import tree_sitter_java as tsjava
        from tree_sitter import Language, Parser
    except ImportError:
        return []

    language = Language(tsjava.language())
    parser = Parser(language)

    # Pre-pass: declared package per source_file string and each file's imports,
    # so pass 2 needs no syntax tree: holding every tree held the whole corpus.
    imports_by_path: dict[str, list[tuple[str, str, int]]] = {}
    pkg_by_src: dict[str, str] = {}
    for path, file_result in zip(paths, per_file):
        try:
            source = _read_source_bytes(path, warn=False)
            tree = parser.parse(source)
        except Exception:
            continue
        imports_by_path[str(path)] = _java_import_rows(tree.root_node, source)
        pkg = ""
        for child in tree.root_node.children:
            if child.type == "package_declaration":
                pkg = _read_text(child, source).strip()[len("package"):].strip().rstrip(";").strip()
                break
        pkg_by_src[str(path)] = pkg
        for node in file_result.get("nodes", []):
            src = node.get("source_file")
            if src:
                pkg_by_src.setdefault(src, pkg)

    def _pkg_matches(imp_pkg: str, tgt_pkg: str) -> bool:
        if imp_pkg == tgt_pkg:
            return True
        # `import p.Outer.Inner` against a nested type defined in package p:
        # the leftover segments must all be type-like (uppercase-first), which
        # conventional lowercase external packages can never satisfy.
        if tgt_pkg:
            if not imp_pkg.startswith(tgt_pkg + "."):
                return False
            rest = imp_pkg[len(tgt_pkg) + 1:]
        else:
            rest = imp_pkg
        return bool(rest) and all(seg[:1].isupper() for seg in rest.split("."))

    # Pass 1: class-name → (node_id, package) index (only internal,
    # uppercase-starting names)
    name_to_ids: dict[str, list[tuple[str, str]]] = {}
    for file_result in per_file:
        for node in file_result.get("nodes", []):
            label = node.get("label", "")
            nid = node.get("id", "")
            src = node.get("source_file", "")
            if not label or not nid or not src:
                continue
            if label.endswith(")") or label.endswith(".java"):
                continue
            if not label[0].isalpha() or not label[0].isupper():
                continue
            name_to_ids.setdefault(label, []).append((nid, pkg_by_src.get(src, "")))

    # Pass 2: resolve imports to real node IDs
    new_edges: list[dict] = []
    seen_pairs: set[tuple[str, str]] = set()
    for path in paths:
        file_nid = _make_id(str(path))
        for last, imp_pkg, at_line in imports_by_path.get(str(path), ()):
            for tgt_nid, tgt_pkg in name_to_ids.get(last, []):
                if tgt_nid == file_nid:
                    continue
                if not _pkg_matches(imp_pkg, tgt_pkg):
                    continue
                key = (file_nid, tgt_nid)
                if key in seen_pairs:
                    continue
                seen_pairs.add(key)
                new_edges.append({
                    "source": file_nid,
                    "target": tgt_nid,
                    "relation": "imports",
                    "confidence": "EXTRACTED",
                    "confidence_score": 1.0,
                    "source_file": str(path),
                    "source_location": f"L{at_line}",
                    "weight": 1.0,
                })

    return new_edges


@functools.cache
def _java_declaration_query():
    import tree_sitter_java as tsjava
    from tree_sitter import Language, Query

    return Query(Language(tsjava.language()), "[(package_declaration) (import_declaration)] @decl")


def _java_declarations(root_node) -> list:
    """Every package and import declaration in a Java tree, in preorder.

    They are normally children of the root, but the grammar also accepts them as
    block statements and error recovery can leave them under an ERROR node, so
    the whole tree is searched. A query does that search in C: walking every node
    in Python cost seconds per pass on a large corpus.
    """
    from tree_sitter import QueryCursor

    nodes = [match[1]["decl"][0] for match in QueryCursor(_java_declaration_query()).matches(root_node)]
    return sorted(nodes, key=lambda n: (n.start_byte, -n.end_byte))


def _java_import_rows(root_node, source: bytes) -> list[tuple[str, str, int]]:
    """Each non-wildcard import in a Java tree as (name, package, line), in source order."""
    rows: list[tuple[str, str, int]] = []
    skip_end = 0  # nothing inside a skipped import is read
    for n in _java_declarations(root_node):
        if n.start_byte < skip_end:
            continue
        if n.type == "import_declaration":
            raw = _read_text(n, source).strip()
            body = raw[len("import"):].strip().rstrip(";").strip()
            if body.startswith("static "):
                body = body[len("static "):].strip()
            if body.endswith(".*"):
                skip_end = n.end_byte
                continue
            parts = body.split(".")
            last = parts[-1]
            imp_pkg = ".".join(parts[:-1])
            if last and last[0].islower() and len(parts) >= 2:
                last = parts[-2]
                imp_pkg = ".".join(parts[:-2])
            rows.append((last, imp_pkg, n.start_point[0] + 1))
    return rows


def _go_import_path_for_file(
    source_file: str | Path,
    root: Path,
    module_cache: dict[Path, str | None] | None = None,
) -> str | None:
    """Return the canonical Go import path for a source file inside a module."""
    cache = module_cache if module_cache is not None else {}
    path = Path(source_file)
    if not path.is_absolute():
        path = root / path
    try:
        directory = _resolve_cached(path).parent
    except OSError:
        directory = path.absolute().parent

    module_dir: Path | None = None
    module_path: str | None = None
    if directory in _GO_MODULE_DIR_CACHE:
        module_dir, module_path = _GO_MODULE_DIR_CACHE[directory]
    else:
        for candidate in (directory, *directory.parents):
            if candidate in cache:
                cached = cache[candidate]
                if cached:
                    module_dir, module_path = candidate, cached
                break
            go_mod = candidate / "go.mod"
            if not go_mod.is_file():
                continue
            try:
                match = re.search(
                    r"(?m)^\s*module\s+([^\s]+)",
                    go_mod.read_text(encoding="utf-8"),
                )
            except (OSError, UnicodeError):
                match = None
            module_dir = candidate
            module_path = match.group(1) if match else None
            cache[candidate] = module_path
            break
        _GO_MODULE_DIR_CACHE[directory] = (module_dir, module_path)

    if not module_dir or not module_path:
        return None
    try:
        relative_dir = directory.relative_to(module_dir)
    except ValueError:
        return None
    # A package vendored at `<module>/vendor/<path>` is imported as `<path>`.
    if relative_dir.parts[:1] == ("vendor",) and len(relative_dir.parts) > 1:
        return "/".join(relative_dir.parts[1:])
    suffix = relative_dir.as_posix()
    return module_path if suffix == "." else f"{module_path}/{suffix}"


def _resolve_go_type_references(
    per_file: list[dict],
    paths: list[Path],
    all_nodes: list[dict],
    all_edges: list[dict],
    root: Path,
    resolution_context_nodes: list[dict] | None = None,
    resolution_context_edges: list[dict] | None = None,
) -> None:
    """Resolve qualified Go types through aliases and exact module paths."""
    imports_by_file: dict[str, dict[str, str]] = {}
    actual_path_by_file: dict[str, Path] = {}
    for path, result in zip(paths, per_file):
        imports = result.get("go_imports") or {}
        for node in result.get("nodes", []):
            source_file = node.get("source_file")
            if source_file:
                imports_by_file[str(source_file)] = imports
                actual_path_by_file[str(source_file)] = path

    if not imports_by_file:
        return

    definition_nodes = all_nodes + (resolution_context_nodes or [])
    definition_edges = all_edges + (resolution_context_edges or [])
    contained = {edge.get("target") for edge in definition_edges
                 if edge.get("relation") == "contains"}
    module_cache: dict[Path, str | None] = {}
    fqn_to_ids: dict[str, list[str]] = {}
    for node in definition_nodes:
        source_file = str(node.get("source_file") or "")
        label = str(node.get("label") or "")
        nid = node.get("id")
        # Only a Go declaration can answer a Go import: a `.mockery.yaml` in the
        # same directory names the interfaces it mocks, which made them ambiguous.
        if (not source_file.endswith(".go") or not label or not nid or nid not in contained
                or not _is_type_like_definition(node)):
            continue
        actual_path = actual_path_by_file.get(source_file, Path(source_file))
        package_path = _go_import_path_for_file(actual_path, root, module_cache)
        if package_path:
            fqn_to_ids.setdefault(f"{package_path}.{label}", []).append(nid)

    qualified_stubs = {
        node["id"]: str(node.get("label") or "")
        for node in all_nodes
        if node.get("id") and not node.get("source_file")
        and "." in str(node.get("label") or "")
    }
    if not qualified_stubs:
        return

    node_ids = {node.get("id") for node in all_nodes if node.get("id")}
    external_stub_ids: dict[str, str] = {}
    new_nodes: list[dict] = []

    def external_stub(fqn: str) -> str:
        existing = external_stub_ids.get(fqn)
        if existing:
            return existing
        nid = _make_id("go", "type", fqn)
        if nid not in node_ids:
            new_nodes.append({
                "id": nid,
                "label": fqn,
                "file_type": "code",
                "source_file": "",
                "source_location": "",
            })
            node_ids.add(nid)
        external_stub_ids[fqn] = nid
        return nid

    repointed_from: set[str] = set()
    for edge in all_edges:
        if edge.get("relation") not in {"references", "embeds"}:
            continue
        target = edge.get("target")
        qualified = qualified_stubs.get(target)
        if not qualified:
            continue
        alias, _, type_name = qualified.rpartition(".")
        import_path = imports_by_file.get(
            str(edge.get("source_file") or ""), {}
        ).get(alias)
        if not import_path or not type_name:
            continue
        fqn = f"{import_path}.{type_name}"
        candidates = fqn_to_ids.get(fqn, [])
        edge["target"] = candidates[0] if len(candidates) == 1 else external_stub(fqn)
        repointed_from.add(str(target))

    if new_nodes:
        all_nodes.extend(new_nodes)

    if not repointed_from:
        return
    referenced = {endpoint for edge in all_edges
                  for endpoint in (edge.get("source"), edge.get("target"))}
    all_nodes[:] = [
        node for node in all_nodes
        if node.get("id") not in repointed_from or node.get("id") in referenced
    ]


def _resolve_java_type_references(
    per_file: list[dict],
    paths: list[Path],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Re-point dangling Java ``implements``/``inherits`` edges to the real
    definition, using the referencing file's ``import`` statements (+ package)
    for exact disambiguation.

    Cross-file type references resolve by bare name and fall back to a no-source
    "shadow" stub. ``_rewire_unique_stub_nodes`` repairs that only when the name
    is globally unique; when two packages define a same-named type it bails, so
    the ``implements`` edge stays stuck on the shadow node and the real interface
    is wrongly isolated (#1318). An ``import com.a.handler.AIResponseHandler``
    names the exact package, so it disambiguates where bare-name matching cannot.

    Mutates ``all_nodes``/``all_edges`` in place. Runs after id-disambiguation so
    target ids are final, but BEFORE ``_rewire_unique_stub_nodes`` (#2504): the
    rewire itself manufactures a false merge when the bare stub for an EXTERNAL
    import (``org.springframework.stereotype.Component``) collapses onto the
    only internal class with that simple name. References proven external by an
    explicit import are re-pointed to an FQN-labeled sourceless stub the
    bare-label rewire cannot collapse; references with no import/package facts
    are left untouched so the legacy unique-label rewire keeps handling plain
    same-package/default-package corpora (mirrors the PHP #1923 fix).
    """
    try:
        import tree_sitter_java as tsjava
        from tree_sitter import Language, Parser
    except ImportError:
        return

    language = Language(tsjava.language())
    parser = Parser(language)

    # package + simple-name->FQN imports, keyed by the source_file string the
    # file's own nodes use (so it matches edge/node source_file exactly).
    pkg_by_file: dict[str, str] = {}
    imports_by_file: dict[str, dict[str, str]] = {}
    for path, result in zip(paths, per_file):
        srcs = {n.get("source_file") for n in result.get("nodes", []) if n.get("source_file")}
        if not srcs:
            continue
        try:
            source = _read_source_bytes(path, warn=False)
            tree = parser.parse(source)
        except Exception:
            continue
        pkg = ""
        imps: dict[str, str] = {}
        skip_end = 0  # nothing inside a skipped import is read
        for n in _java_declarations(tree.root_node):
            if n.start_byte < skip_end:
                continue
            if n.type == "package_declaration":
                pkg = _read_text(n, source).strip()[len("package"):].strip().rstrip(";").strip()
            elif n.type == "import_declaration":
                body = _read_text(n, source).strip()[len("import"):].strip().rstrip(";").strip()
                if body.startswith("static "):
                    body = body[len("static "):].strip()
                if body.endswith(".*") or "." not in body:
                    skip_end = n.end_byte
                    continue
                simple = body.split(".")[-1]
                if simple and simple[0].isupper():
                    imps[simple] = body
        for s in srcs:
            pkg_by_file[s] = pkg
            imports_by_file[s] = imps

    # FQN (package.Class or package.Outer.Inner) -> definition node id, for
    # type-like defs with a source. Nested declarations need their containing
    # type path because qualified annotation references preserve it.
    fqn_to_id: dict[str, str] = {}
    node_by_id = {
        node.get("id"): node for node in all_nodes if node.get("id")
    }
    type_parent_by_id: dict[str, str] = {}
    # Types declared inside a method body: anonymous classes (`new Foo() {…}`,
    # labelled after their base type `Foo`) and local classes. Java gives them
    # no package-level name, so they must never claim `pkg.Label`; otherwise
    # `new Factory() {…}` in a test shadows the real `Factory` interface of the
    # same package, and which one wins depends on file order.
    method_local_ids: set[str] = set()
    method_local_parent: dict[str, str] = {}
    # Enum constants (`case_of`) are values, not types: `MyEnum.A` must not
    # answer for a class `A` referenced elsewhere in the package.
    enum_constant_ids: set[str] = set()
    for edge in all_edges:
        if edge.get("relation") == "case_of":
            enum_constant_ids.add(edge.get("target") or "")
            continue
        if edge.get("relation") != "contains":
            continue
        child = node_by_id.get(edge.get("target"))
        parent = node_by_id.get(edge.get("source"))
        if not child or not parent:
            continue
        child_src = child.get("source_file", "")
        parent_label = parent.get("label", "")
        if child_src and parent.get("source_file") == child_src and parent_label.endswith(")"):
            method_local_ids.add(child["id"])
            method_local_parent.setdefault(child["id"], parent["id"])
        if (
            child_src
            and parent.get("source_file") == child_src
            and parent_label[:1].isupper()
            and not parent_label.endswith(".java")
        ):
            type_parent_by_id[child["id"]] = parent["id"]

    for node in all_nodes:
        label = node.get("label", "")
        src = node.get("source_file", "")
        nid = node.get("id", "")
        if not (label and src and nid) or src not in pkg_by_file:
            continue
        if not label[:1].isupper() or label.endswith(")") or label.endswith(".java"):
            continue
        if nid in method_local_ids or nid in enum_constant_ids:
            continue
        pkg = pkg_by_file[src]
        if nid not in type_parent_by_id:
            # Only a top-level type is `pkg.Label`. A nested type is reachable
            # as `pkg.Outer.Inner` (registered below); keying it by its simple
            # name let two same-named nested types of one package (or a test
            # class's nested type) claim each other's references by file order.
            fqn_to_id.setdefault(f"{pkg}.{label}" if pkg else label, nid)
        type_path = [label]
        seen = {nid}
        parent_id = type_parent_by_id.get(nid)
        while parent_id and parent_id not in seen:
            seen.add(parent_id)
            parent = node_by_id[parent_id]
            type_path.append(parent["label"])
            parent_id = type_parent_by_id.get(parent_id)
        if len(type_path) > 1:
            nested_name = ".".join(reversed(type_path))
            fqn_to_id.setdefault(
                f"{pkg}.{nested_name}" if pkg else nested_name,
                nid,
            )

    # Shadow stubs: no source_file, type-like label. Dotted labels are included
    # for qualified inline annotations (`@com.example.anno.Loggable`), which the
    # engine mints with their full dotted name so a same-named local class can't
    # absorb them (#2504).
    stub_label: dict[str, str] = {
        node["id"]: node.get("label", "")
        for node in all_nodes
        if node.get("id") and not node.get("source_file")
        and (node.get("label", "")[:1].isupper() or "." in node.get("label", ""))
    }
    if not stub_label:
        return

    # `imports` is included so the file-level import edge that also lands on the
    # shadow stub gets re-pointed too, leaving the stub unreferenced (and dropped).
    # External/stdlib imports never resolve (no internal def / same-package match),
    # so their edges correctly stay on their stub. `references` (field/parameter/
    # return-type uses) is included so a cross-module reference to a same-named
    # class doesn't dangle on a sourceless phantom node when two packages define
    # the same simple name — the node itself survives with a path-scoped id, but
    # the reference must point at the RIGHT one (#1744). Mirrors the C# resolver,
    # whose REPOINT set already covers `references`.
    REPOINT_RELATIONS = {"implements", "inherits", "extends", "imports", "references"}

    node_ids = {n.get("id") for n in all_nodes if n.get("id")}
    external_stub_ids: dict[str, str] = {}
    new_nodes: list[dict] = []

    def _external_stub(fqn: str) -> str:
        nid = external_stub_ids.get(fqn)
        if nid:
            return nid
        nid = _make_id(fqn)
        if nid not in node_ids:
            new_nodes.append({
                "id": nid,
                "label": fqn,
                "file_type": "code",
                "source_file": "",
                "source_location": "",
            })
            node_ids.add(nid)
        external_stub_ids[fqn] = nid
        return nid

    # Owning type of a member (methods hang off their class by a `method` edge,
    # nested types by `contains`), so a reference made inside a nested type can
    # see the types declared around it.
    member_owner: dict[str, str] = {}
    for edge in all_edges:
        owner, member = edge.get("source"), edge.get("target")
        if edge.get("relation") == "method" and owner and member:
            member_owner.setdefault(member, owner)

    def _enclosing_type_paths(edge: dict) -> list[str]:
        """Dotted type paths enclosing the edge's source, innermost first."""
        src_id: str = edge.get("source") or ""
        start: str | None
        if edge.get("relation") in ("inherits", "implements", "extends"):
            # A supertype clause is resolved outside the declaring type's body.
            start = type_parent_by_id.get(src_id)
        elif src_id in fqn_ids or src_id in method_local_ids:
            start = src_id
        else:
            start = member_owner.get(src_id)
        chain: list[str] = []
        seen_ids: set[str] = set()
        while isinstance(start, str) and start and start not in seen_ids and start in node_by_id:
            seen_ids.add(start)
            if start in method_local_ids:
                # An anonymous/local class has no name to qualify by; its body
                # sees the types around the method that declares it.
                start = member_owner.get(method_local_parent.get(start, ""))
                continue
            chain.append(node_by_id[start].get("label", ""))
            start = type_parent_by_id.get(start)
        return [".".join(reversed(chain[i:])) for i in range(len(chain))]

    fqn_ids = set(fqn_to_id.values())
    repointed_from: set[str] = set()
    for edge in all_edges:
        if edge.get("relation") not in REPOINT_RELATIONS:
            continue
        tgt = edge.get("target")
        label = stub_label.get(tgt)
        if not label:
            continue
        ref_file = edge.get("source_file", "")
        if "." in label:
            # FQN-labeled stub (qualified inline annotation): resolve it against
            # the internal definitions; an external FQN stays parked as-is.
            resolved = fqn_to_id.get(label)
            if resolved and resolved != tgt:
                edge["target"] = resolved
                repointed_from.add(tgt)
            continue
        fqn = imports_by_file.get(ref_file, {}).get(label)
        if fqn:
            resolved = fqn_to_id.get(fqn)
            if resolved is None:
                # `import p.Outer.Inner`: strip trailing type-like segments to
                # find the defining package of an internal nested type.
                head = fqn.split(".")[:-1]
                while resolved is None and head and head[-1][:1].isupper():
                    head.pop()
                    resolved = fqn_to_id.get(".".join(head + [label]))
            if resolved is None:
                # Explicit import with no internal definition: proven EXTERNAL.
                # Park the edge on an FQN-labeled stub the bare-name rewire
                # cannot collapse onto a same-named local class (#2504 — this
                # is the Java counterpart of the PHP #1923 fix).
                edge["target"] = _external_stub(fqn)
                repointed_from.add(tgt)
                continue
        else:  # same-package reference (no explicit import)
            pkg = pkg_by_file.get(ref_file, "")
            # A simple name resolves in the enclosing types first, innermost
            # outward (JLS 6.4.1), then at package level.
            resolved = None
            for scope in _enclosing_type_paths(edge):
                resolved = fqn_to_id.get(f"{pkg}.{scope}.{label}" if pkg else f"{scope}.{label}")
                if resolved:
                    break
            if resolved is None:
                resolved = fqn_to_id.get(f"{pkg}.{label}" if pkg else label)
        if resolved and resolved != tgt:
            edge["target"] = resolved
            repointed_from.add(tgt)

    if new_nodes:
        all_nodes.extend(new_nodes)

    # Bare imported and inline-qualified annotation references can start on
    # different stubs, then converge on one source-backed node above. Collapse
    # only indistinguishable Java attribute-reference facts after that rewire.
    seen_attribute_refs: set[tuple] = set()
    deduped_edges: list[dict] = []
    for edge in all_edges:
        if (
            edge.get("relation") == "references"
            and edge.get("context") == "attribute"
            and edge.get("source_file", "") in pkg_by_file
        ):
            key = (
                edge.get("source"),
                edge.get("target"),
                edge.get("relation"),
                edge.get("context"),
                edge.get("source_file"),
                edge.get("source_location"),
            )
            if key in seen_attribute_refs:
                continue
            seen_attribute_refs.add(key)
        deduped_edges.append(edge)
    all_edges[:] = deduped_edges

    if not repointed_from:
        return

    # Drop shadow stubs that no edge references anymore.
    still_referenced: set[str] = set()
    for edge in all_edges:
        still_referenced.add(edge.get("source"))
        still_referenced.add(edge.get("target"))
    all_nodes[:] = [
        node for node in all_nodes
        if node.get("id") not in repointed_from or node.get("id") in still_referenced
    ]


_PHP_SUPERTYPE_RELATIONS = ("inherits", "implements", "mixes_in")
_PHP_REPOINT_RELATIONS = frozenset({"inherits", "implements", "mixes_in", "imports", "references"})


def _php_fqn_from_raw(raw: str, ns: str, uses: dict[str, str]) -> str:
    """Resolve a raw (possibly qualified) PHP class reference to an FQN.

    PHP name-resolution for class names:
      \\A\\B -> absolute: A\\B
      A\\B   -> first segment through the `use` map (group-prefix semantics),
                else relative to the current namespace
      B      -> `use` map, else current namespace (class names do NOT fall
                back to the global namespace)
    """
    raw = raw.strip()
    if raw.startswith("\\"):
        return raw[1:]
    if "\\" in raw:
        first, rest = raw.split("\\", 1)
        mapped = uses.get(first.lower())
        if mapped:
            return f"{mapped}\\{rest}"
        return f"{ns}\\{raw}" if ns else raw
    mapped = uses.get(raw.lower())
    if mapped:
        return mapped
    return f"{ns}\\{raw}" if ns else raw


def _resolve_php_type_references(
    per_file: list[dict],
    paths: list[Path],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Disambiguate PHP inherits/implements/mixes_in/imports/references targets
    using each file's ``namespace`` declaration and ``use`` imports (#1923).

    Mirrors ``_resolve_java_type_references`` (a re-parse pass), but MUST run
    BEFORE ``_rewire_unique_stub_nodes``: the false edge is manufactured by the
    rewire itself — a bare ``Page`` stub collapses onto the only internal class
    labeled ``Page`` even though the referencing file ``use``d a different
    namespace (``Filament\\Pages\\Page`` vs ``App\\Models\\Page``). References
    proven external by a ``use`` FQN or a qualified name are re-pointed to an
    FQN-labeled sourceless stub, which the bare-label rewire cannot collapse.
    References with no namespace facts are left untouched so the unique-label
    rewire keeps handling plain (non-namespaced) PHP as before.
    """
    try:
        import tree_sitter_php as tsphp
        from tree_sitter import Language, Parser
    except ImportError:
        return

    lang_fn = getattr(tsphp, "language_php", None) or getattr(tsphp, "language", None)
    if lang_fn is None:
        return
    language = Language(lang_fn())
    parser = Parser(language)

    ns_by_file: dict[str, str] = {}
    uses_by_file: dict[str, dict[str, str]] = {}                     # lower alias -> FQN
    raw_by_file: dict[str, dict[tuple[str, str], str | None]] = {}  # (relation, lower bare) -> raw | None(ambiguous)

    for path, result in zip(paths, per_file):
        srcs = {n.get("source_file") for n in result.get("nodes", []) if n.get("source_file")}
        if not srcs:
            continue
        try:
            source = _read_source_bytes(path, warn=False)
            tree = parser.parse(source)
        except Exception:
            continue

        namespaces: list[str] = []
        uses: dict[str, str] = {}
        raws: dict[tuple[str, str], str | None] = {}

        def _record_raw(relation: str, raw: str) -> None:
            bare = raw.rsplit("\\", 1)[-1].strip().lower()
            if not bare:
                return
            key = (relation, bare)
            if key in raws and raws[key] != raw:
                raws[key] = None  # e.g. `implements A\I, B\I` — never guess
            else:
                raws.setdefault(key, raw)

        def _record_use_clause(clause, prefix: str) -> None:
            target = None
            alias = None
            saw_as = False
            for c in clause.children:
                if c.type in ("function", "const"):
                    return  # not a class import
                if c.type == "as":
                    saw_as = True
                elif c.type in ("qualified_name", "name"):
                    if saw_as:
                        alias = _read_text(c, source)
                    elif target is None:
                        target = _read_text(c, source)
            if not target:
                return
            fqn = (f"{prefix}\\{target}" if prefix else target).lstrip("\\")
            key = (alias or fqn.rsplit("\\", 1)[-1]).strip().lower()
            if key:
                uses.setdefault(key, fqn)

        def walk(n) -> None:
            t = n.type
            if t == "namespace_definition":
                for c in n.children:
                    if c.type == "namespace_name":
                        namespaces.append(_read_text(c, source))
                        break
            elif t == "namespace_use_declaration":
                prefix = ""
                group = None
                for c in n.children:
                    if c.type == "namespace_name":
                        prefix = _read_text(c, source)          # group-use prefix
                    elif c.type == "namespace_use_group":
                        group = c
                    elif c.type == "namespace_use_clause":
                        _record_use_clause(c, "")
                if group is not None:
                    for c in group.children:
                        if c.type == "namespace_use_clause":
                            _record_use_clause(c, prefix)
                return
            elif t == "class_declaration":
                for child in n.children:
                    if child.type == "base_clause":
                        for sub in child.children:
                            if sub.type in ("name", "qualified_name"):
                                _record_raw("inherits", _read_text(sub, source))
                    elif child.type == "class_interface_clause":
                        for sub in child.children:
                            if sub.type in ("name", "qualified_name"):
                                _record_raw("implements", _read_text(sub, source))
                    elif child.type == "declaration_list":
                        for member in child.children:
                            if member.type != "use_declaration":
                                continue
                            for sub in member.children:
                                if sub.type in ("name", "qualified_name"):
                                    _record_raw("mixes_in", _read_text(sub, source))
            for child in n.children:
                walk(child)

        walk(tree.root_node)
        if len(set(namespaces)) > 1:
            continue  # multi-namespace file (PSR-1 violation): keep legacy behavior
        ns = namespaces[0] if namespaces else ""
        for s in srcs:
            ns_by_file[s] = ns
            uses_by_file[s] = uses
            raw_by_file[s] = raws

    if not ns_by_file:
        return

    # lower FQN -> definition node id (PHP class names are case-insensitive).
    fqn_to_id: dict[str, str] = {}
    for node in all_nodes:
        label = node.get("label", "")
        src = node.get("source_file", "")
        nid = node.get("id", "")
        if not (label and src and nid) or src not in ns_by_file:
            continue
        if label.endswith(")") or "." in label:  # methods / file nodes
            continue
        ns = ns_by_file[src]
        fqn = f"{ns}\\{label}" if ns else label
        fqn_to_id.setdefault(fqn.lower(), nid)

    node_ids = {n.get("id") for n in all_nodes if n.get("id")}
    stub_label: dict[str, str] = {
        n["id"]: n.get("label", "")
        for n in all_nodes
        if n.get("id") and not n.get("source_file") and n.get("label")
    }

    external_stub_ids: dict[str, str] = {}
    new_nodes: list[dict] = []

    def _external_stub(fqn: str) -> str:
        key = fqn.lower()
        nid = external_stub_ids.get(key)
        if nid:
            return nid
        nid = _make_id(fqn)
        if nid not in node_ids:
            new_nodes.append({
                "id": nid,
                "label": fqn,
                "file_type": "code",
                "source_file": "",
                "source_location": "",
            })
            node_ids.add(nid)
        external_stub_ids[key] = nid
        return nid

    repointed_from: set[str] = set()
    for edge in all_edges:
        relation = edge.get("relation")
        if relation not in _PHP_REPOINT_RELATIONS:
            continue
        ref_file = edge.get("source_file", "")
        if ref_file not in ns_by_file:
            continue
        tgt = edge.get("target")
        label = stub_label.get(tgt)
        uses = uses_by_file.get(ref_file, {})
        if not label and relation == "imports":
            label = next((alias for alias in uses if _make_id(alias) == tgt), "")
        if not label:
            continue
        bare = label.strip().lower()
        ns = ns_by_file[ref_file]

        raw = None
        if relation in _PHP_SUPERTYPE_RELATIONS:
            raw = raw_by_file.get(ref_file, {}).get((relation, bare))

        explicit = False
        if raw and "\\" in raw:
            fqn = _php_fqn_from_raw(raw, ns, uses)
            explicit = True
        elif bare in uses:
            fqn = uses[bare]
            explicit = True
        elif ns:
            fqn = f"{ns}\\{label}"
        else:
            continue  # no namespace facts: legacy unique-label rewire applies

        resolved = fqn_to_id.get(fqn.lower())
        if resolved and resolved != tgt:
            edge["target"] = resolved
            repointed_from.add(tgt)
        elif explicit and resolved is None:
            # Proven external: park the edge on an FQN-labeled stub the
            # bare-name rewire cannot collapse (this is the #1923 fix).
            edge["target"] = _external_stub(fqn)
            repointed_from.add(tgt)
        # non-explicit miss: leave the bare stub for the legacy rewire

    if new_nodes:
        all_nodes.extend(new_nodes)
    if not repointed_from:
        return

    still_referenced: set[str] = set()
    for edge in all_edges:
        still_referenced.add(edge.get("source"))
        still_referenced.add(edge.get("target"))
    all_nodes[:] = [
        n for n in all_nodes
        if n.get("id") not in repointed_from or n.get("id") in still_referenced
    ]


_pascal_unit_cache: dict[str, dict[str, str]] = {}

_pascal_class_stem_cache: dict[str, dict[str, str]] = {}  # root_key → {stem_lower: _file_stem}

def _pascal_project_root(from_path: Path) -> Path:
    """Return the highest ancestor directory that looks like a Pascal project root.

    Walks up the directory tree and tracks the topmost directory that:
      - is NOT a filesystem root (e.g. D:/, C:/, /)
      - has at least 2 .pas files OR at least 1 .dpr file as direct children

    The minimum-2 threshold avoids treating a level as the root just because a
    single stray .pas file was copied there.  The filesystem-root exclusion
    prevents overshoot on drives that have a stray file directly at D:/.

    Falls back to from_path.parent if nothing better is found.
    """
    best = from_path.parent
    current = from_path.parent
    for _ in range(12):
        if len(current.parts) <= 1:
            break  # never use a filesystem root (D:/, C:/, /)
        pas_count = sum(1 for _ in current.glob("*.pas"))
        dpr_count = sum(1 for _ in current.glob("*.dpr"))
        if pas_count >= 2 or dpr_count >= 1:
            best = current
        parent = current.parent
        if parent == current:
            break
        current = parent
    return best

def _pascal_resolve_unit(from_path: Path, unit_name: str) -> str:
    """Resolve a Pascal unit name to the graphify node ID of its source file.

    Scans all Pascal files under the project root (the highest ancestor that
    directly contains .pas/.dpr files) and returns _make_id(str(matched_path)).
    Result is cached per project root so the rglob runs at most once per
    project.  Falls back to _make_id(unit_name) for units not found on disk
    (e.g. standard RTL units like SysUtils, Windows).
    """
    root = _pascal_project_root(from_path)
    root_key = str(root)
    if root_key not in _pascal_unit_cache:
        unit_map: dict[str, str] = {}
        for ext in (".pas", ".pp", ".dpr", ".dpk", ".inc"):
            for f in root.rglob("*" + ext):
                unit_map[f.stem.lower()] = _make_id(str(f))
        _pascal_unit_cache[root_key] = unit_map
    return _pascal_unit_cache[root_key].get(unit_name.lower(), _make_id(unit_name))

def _pascal_resolve_class(from_path: Path, class_name: str) -> str | None:
    """Resolve a Pascal class/interface name to the node ID of its defining file's class node.

    Pascal convention: TFooBar is defined in FooBar.pas, IFooBar in FooBar.pas.
    Strips the leading T/I prefix, finds the file, and returns
    _make_id(_file_stem(found_file), class_name).

    Returns None when no matching file is found on disk (RTL, stdlib, or
    unconventionally-named class — caller should create a stub node).
    """
    prefix = class_name[:1]
    unit_name = class_name[1:] if prefix in ("T", "I") else class_name

    root = _pascal_project_root(from_path)
    root_key = str(root)
    if root_key not in _pascal_class_stem_cache:
        stem_map: dict[str, str] = {}
        for ext in (".pas", ".pp", ".dpr", ".dpk"):
            for f in root.rglob("*" + ext):
                stem_map[f.stem.lower()] = _file_stem(f)
        _pascal_class_stem_cache[root_key] = stem_map

    file_stem = _pascal_class_stem_cache[root_key].get(unit_name.lower())
    if file_stem:
        return _make_id(file_stem, class_name)
    return None
