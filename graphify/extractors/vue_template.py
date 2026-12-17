"""Vue SFC ``<template>`` component usage extraction and Nuxt auto-import resolution.

Extracts component tags (PascalCase and kebab-case) from ``<template>`` blocks
of ``.vue`` files, resolves them through the SFC's ``<script>``/``<script setup>``
bindings (including barrel re-exports, ``defineAsyncComponent``, Options API
``components``, and ``#components``), and falls back to ``.nuxt/components.d.ts``
/ Nuxt ``components/`` naming conventions for auto-imported components.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
import json
from pathlib import Path
import re

from graphify.extractors.base import _make_id, _read_source_text, _read_text, active_scan_root
from graphify.extractors.resolution import (
    _js_default_import_name,
    _js_has_type_keyword,
    _js_module_specifier,
    _js_named_specifiers,
    _js_source_path,
    _resolve_js_module_path,
    _vue_mask_non_script,
)
from graphify.paths import resolve_cached as _resolve_cached
from graphify.rcfile import effective_suffix

_VUE_TEMPLATE_LANG_RE = re.compile(
    r"""\blang\s*=\s*['"]?([A-Za-z0-9_+-]+)['"]?""", re.IGNORECASE
)
_TAG_NAME_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_.:-]*)(?=[\s/>])")
_BLOCK_OPEN_RE = re.compile(r"<(script|style)\b", re.IGNORECASE)
_TEMPLATE_OPEN_RE = re.compile(r"<template(?=[\s/>])", re.IGNORECASE)
_TEMPLATE_CLOSE_RE = re.compile(r"</template(?=[\s>])", re.IGNORECASE)

_COMPONENTS_DTS_RE = re.compile(
    r"""(?:export\s+)?(?:const\s+)?['"]?([A-Za-z_][A-Za-z0-9_]*)['"]?\s*:\s*typeof\s+import\(\s*['"]([^'"]+)['"]\s*\)"""
)
_NUXT_CONFIG_NAMES = (
    "nuxt.config.ts",
    "nuxt.config.js",
    "nuxt.config.mjs",
    "nuxt.config.mts",
)
_COMPONENTS_DTS_CANDIDATES = (
    Path(".nuxt/components.d.ts"),
    Path("components.d.ts"),
    Path("src/components.d.ts"),
    Path("types/components.d.ts"),
)
_VUE_MODE_SUFFIXES = (".client", ".server")
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])|([A-Z])([A-Z][a-z])")


@dataclass(frozen=True)
class _VueBinding:
    kind: str  # "module_import" | "nuxt_virtual" | "local_symbol" | "external"
    target_path: Path | None
    imported_name: str
    line: int
    local_name: str = ""


@dataclass(frozen=True)
class _VueScriptBindings:
    imports: dict[str, _VueBinding]
    bound_names: set[str]


@dataclass(frozen=True)
class _NuxtComponentDir:
    path: Path
    path_prefix: bool = True
    prefix: str = ""


def _advance_quoted_gt(src: str, pos: int, n: int) -> tuple[int, bool]:
    """Scan from inside an HTML/Vue open tag to its closing unquoted ``>``."""
    i = pos
    last_non_ws = ""
    while i < n:
        ch = src[i]
        if ch in ("'", '"'):
            end_q = src.find(ch, i + 1)
            if end_q == -1:
                return n, False
            last_non_ws = ch
            i = end_q + 1
            continue
        if ch == ">":
            return i + 1, last_non_ws == "/"
        if not ch.isspace():
            last_non_ws = ch
        i += 1
    return n, False


def _skip_mustache(src: str, pos: int, n: int) -> int:
    """Advance past a ``{{ ... }}`` interpolation respecting JS string literals."""
    i = pos + 2
    while i < n:
        ch = src[i]
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            while i < n:
                c = src[i]
                if c == "\\":
                    i += 2
                    continue
                if c == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == "}" and i + 1 < n and src[i + 1] == "}":
            return i + 2
        i += 1
    return n


def _is_vue_component_tag(tag: str) -> bool:
    """True for PascalCase or kebab-case Vue component tags; skips intrinsic/member/ns tags."""
    if not tag or "." in tag or ":" in tag:
        return False
    first = tag[0]
    if first.isupper() or first == "_":
        return True
    return first.islower() and "-" in tag


def _scan_template_body(
    src: str,
    pos: int,
    n: int,
    newlines: list[int],
    out: list[tuple[str, int]],
    *,
    emit: bool,
) -> int:
    """Scan inside a top-level ``<template>`` block, tracking nested ``<template>`` tags."""
    depth = 1
    while pos < n and depth > 0:
        next_lt = src.find("<", pos)
        next_brace = src.find("{{", pos)
        if next_lt == -1 and next_brace == -1:
            return n
        if next_brace != -1 and (next_lt == -1 or next_brace < next_lt):
            pos = _skip_mustache(src, next_brace, n)
            continue
        pos = next_lt
        if src.startswith("<!--", pos):
            end_c = src.find("-->", pos + 4)
            pos = end_c + 3 if end_c != -1 else n
            continue
        if src.startswith("</", pos):
            if _TEMPLATE_CLOSE_RE.match(src, pos):
                depth -= 1
            gt = src.find(">", pos + 2)
            pos = gt + 1 if gt != -1 else n
            continue
        if pos + 1 < n and (src[pos + 1].isalpha() or src[pos + 1] == "_"):
            m = _TAG_NAME_RE.match(src, pos + 1)
            if m is None:
                pos += 1
                continue
            raw_tag = m.group(1)
            tag_end, self_closing = _advance_quoted_gt(src, m.end(), n)
            if raw_tag.lower() == "template":
                if not self_closing:
                    depth += 1
            elif emit and _is_vue_component_tag(raw_tag):
                line = bisect_right(newlines, pos) + 1
                out.append((raw_tag, line))
            pos = tag_end
            continue
        pos += 1
    return pos


def extract_vue_template_tags(src: str) -> list[tuple[str, int]]:
    """Return ``(tag_name, 1_based_line)`` for component tags in ``<template>`` blocks."""
    out: list[tuple[str, int]] = []
    n = len(src)
    newlines = [i for i, ch in enumerate(src) if ch == "\n"]
    pos = 0
    while pos < n:
        next_lt = src.find("<", pos)
        if next_lt == -1:
            break
        pos = next_lt
        if src.startswith("<!--", pos):
            end_c = src.find("-->", pos + 4)
            pos = end_c + 3 if end_c != -1 else n
            continue
        block_m = _BLOCK_OPEN_RE.match(src, pos)
        if block_m:
            block_tag = block_m.group(1).lower()
            open_end, self_closing = _advance_quoted_gt(src, block_m.end(), n)
            if self_closing:
                pos = open_end
                continue
            close_re = re.compile(rf"</{block_tag}\s*>", re.IGNORECASE)
            close_m = close_re.search(src, open_end)
            pos = close_m.end() if close_m else n
            continue
        if _TEMPLATE_OPEN_RE.match(src, pos):
            attr_start = pos + len("<template")
            open_end, self_closing = _advance_quoted_gt(src, attr_start, n)
            if self_closing:
                pos = open_end
                continue
            attrs = src[attr_start:open_end]
            lang_m = _VUE_TEMPLATE_LANG_RE.search(attrs)
            emit = lang_m is None or lang_m.group(1).lower() == "html"
            pos = _scan_template_body(src, open_end, n, newlines, out, emit=emit)
            continue
        pos += 1
    return out


def _kebab_to_pascal(tag: str) -> str:
    return "".join(part[:1].upper() + part[1:] for part in tag.split("-") if part)


def _vue_component_key(name: str) -> str:
    return name.replace("-", "").lower()


def _match_component_name(raw_tag: str, mapping: dict[str, object]) -> object | None:
    """Match a PascalCase or kebab-case template tag against ``mapping`` keys."""
    if raw_tag in mapping:
        return mapping[raw_tag]
    if "-" in raw_tag:
        pascal = _kebab_to_pascal(raw_tag)
        if pascal in mapping:
            return mapping[pascal]
        camel = pascal[:1].lower() + pascal[1:]
        if camel in mapping:
            return mapping[camel]
    folded = _vue_component_key(raw_tag)
    hits = [val for key, val in mapping.items() if _vue_component_key(key) == folded]
    if len(hits) == 1:
        return hits[0]
    return None


def _is_bound_name(raw_tag: str, bound_names: set[str]) -> bool:
    if raw_tag in bound_names:
        return True
    if "-" in raw_tag:
        pascal = _kebab_to_pascal(raw_tag)
        camel = pascal[:1].lower() + pascal[1:]
        if pascal in bound_names or camel in bound_names:
            return True
    return False


def _collect_pattern_identifiers(node, source: bytes, out: set[str]) -> None:
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur is None:
            continue
        if cur.type == "identifier":
            name = _read_text(cur, source)
            if name:
                out.add(name)
            continue
        if cur.type == "pair":
            stack.append(cur.child_by_field_name("value"))
            continue
        if cur.type in ("shorthand_property_identifier_pattern", "shorthand_property_identifier"):
            name = _read_text(cur, source)
            if name:
                out.add(name)
            continue
        stack.extend(cur.children)


def _find_inline_dynamic_import(node, source: bytes) -> str | None:
    """Extract module specifier from ``defineAsyncComponent(() => import('...'))`` or ``() => import('...')``."""
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur is None:
            continue
        if cur.type == "call_expression":
            fn = cur.child_by_field_name("function")
            if fn is not None and fn.type == "import":
                args = cur.child_by_field_name("arguments")
                if args is not None:
                    for ch in args.children:
                        if ch.type == "string":
                            raw = _read_text(ch, source).strip("'\"` ")
                            if raw:
                                return raw
        stack.extend(cur.children)
    return None


def _parse_vue_script_root(masked: str, lang: str | None):
    try:
        from tree_sitter import Language, Parser
        if lang == "tsx":
            import tree_sitter_typescript as tstypescript
            language = Language(tstypescript.language_tsx())
        elif lang in ("js", "jsx"):
            import tree_sitter_javascript as tsjavascript
            language = Language(tsjavascript.language())
        else:
            import tree_sitter_typescript as tstypescript
            language = Language(tstypescript.language_typescript())
        source_bytes = masked.encode("utf-8")
        return source_bytes, Parser(language).parse(source_bytes).root_node
    except Exception:
        return None


def _resolve_vue_import_specifier(
    raw: str,
    path: Path,
    *,
    boundary: Path | None = None,
) -> Path | None:
    target_path = _resolve_js_module_path(raw, path.parent)
    if target_path is not None:
        try:
            if target_path.is_file():
                return _resolve_cached(target_path)
        except OSError:
            pass
    # Nuxt alias fallback when `.nuxt/tsconfig.json` has not been generated yet.
    if raw.startswith(("~/", "@/", "~~/", "@@/")):
        is_root_alias = raw.startswith(("~~/", "@@/"))
        subpath = raw[3:] if is_root_alias else raw[2:]
        if subpath:
            scan_boundary = boundary if boundary is not None else active_scan_root()
            nuxt_root = _find_nuxt_project_root(path.parent, boundary=scan_boundary)
            if nuxt_root is not None:
                roots = [nuxt_root] if is_root_alias else [nuxt_root / "app", nuxt_root]
                for base in roots:
                    cand = _resolve_js_module_path(base / subpath)
                    if cand is not None:
                        try:
                            if cand.is_file():
                                return _resolve_cached(cand)
                        except OSError:
                            pass
    return None


def extract_vue_script_bindings(
    src: str,
    path: Path,
    *,
    boundary: Path | None = None,
) -> _VueScriptBindings:
    """Collect runtime component bindings and shadowed names from ``<script>`` blocks."""
    imports: dict[str, _VueBinding] = {}
    bound_names: set[str] = set()
    masked, lang = _vue_mask_non_script(src)
    parsed = _parse_vue_script_root(masked, lang)
    if parsed is None:
        return _VueScriptBindings(imports, bound_names)
    source_bytes, root_node = parsed

    for node in root_node.named_children:
        if node.type == "import_statement":
            if _js_has_type_keyword(node):
                continue
            raw_module = _js_module_specifier(node, source_bytes)
            if not raw_module:
                continue
            line = node.start_point[0] + 1
            if raw_module == "#components":
                type_specs = set(_js_named_specifiers(node, source_bytes, "import_specifier", type_only=True))
                for imported_name, local_name in _js_named_specifiers(node, source_bytes, "import_specifier"):
                    if (imported_name, local_name) in type_specs:
                        continue
                    imports[local_name] = _VueBinding("nuxt_virtual", None, imported_name, line, local_name)
                    bound_names.add(local_name)
                continue
            resolved = _resolve_vue_import_specifier(raw_module, path, boundary=boundary)
            kind = "module_import" if resolved is not None else "external"
            type_specs = set(_js_named_specifiers(node, source_bytes, "import_specifier", type_only=True))
            for imported_name, local_name in _js_named_specifiers(node, source_bytes, "import_specifier"):
                if (imported_name, local_name) in type_specs:
                    continue
                imports[local_name] = _VueBinding(kind, resolved, imported_name, line, local_name)
                bound_names.add(local_name)
            default_local = _js_default_import_name(node, source_bytes)
            if default_local is not None:
                imports[default_local] = _VueBinding(kind, resolved, "default", line, default_local)
                bound_names.add(default_local)
            # Namespace import (`import * as UI from '...'`) shadows bare name
            for ch in node.children:
                if ch.type == "import_clause":
                    for sub in ch.children:
                        if sub.type == "namespace_import":
                            ns_id = next((g for g in sub.children if g.type == "identifier"), None)
                            if ns_id is not None:
                                ns_name = _read_text(ns_id, source_bytes)
                                if ns_name:
                                    bound_names.add(ns_name)
            continue

        if node.type in ("lexical_declaration", "variable_declaration"):
            line = node.start_point[0] + 1
            for child in node.children:
                if child.type != "variable_declarator":
                    continue
                name_node = child.child_by_field_name("name")
                val_node = child.child_by_field_name("value")
                if name_node is None:
                    continue
                if name_node.type == "identifier":
                    local_name = _read_text(name_node, source_bytes)
                    if not local_name:
                        continue
                    bound_names.add(local_name)
                    dyn_spec = _find_inline_dynamic_import(val_node, source_bytes) if val_node else None
                    if dyn_spec:
                        resolved = _resolve_vue_import_specifier(dyn_spec, path, boundary=boundary)
                        kind = "module_import" if resolved is not None else "external"
                        imports[local_name] = _VueBinding(kind, resolved, "default", line, local_name)
                    else:
                        imports[local_name] = _VueBinding("local_symbol", _resolve_cached(path), local_name, line, local_name)
                else:
                    _collect_pattern_identifiers(name_node, source_bytes, bound_names)
            continue

        if node.type in ("function_declaration", "generator_function_declaration", "class_declaration"):
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                local_name = _read_text(name_node, source_bytes)
                if local_name:
                    bound_names.add(local_name)
                    imports[local_name] = _VueBinding(
                        "local_symbol", _resolve_cached(path), local_name, node.start_point[0] + 1, local_name
                    )
            continue

        if node.type == "export_statement":
            # Options API: `export default { components: { Child, Alias: Other } }`
            # or `export default defineComponent({ components: { ... } })`.
            obj_node = _find_options_object(node)
            if obj_node is not None:
                _extract_options_components(
                    obj_node, source_bytes, path, imports, bound_names, boundary=boundary
                )

    return _VueScriptBindings(imports, bound_names)


def _find_options_object(export_node):
    for child in export_node.children:
        if child.type == "object":
            return child
        if child.type == "call_expression":
            args = child.child_by_field_name("arguments")
            if args is not None:
                for arg in args.children:
                    if arg.type == "object":
                        return arg
    return None


def _extract_options_components(
    obj_node,
    source_bytes: bytes,
    path: Path,
    imports: dict[str, _VueBinding],
    bound_names: set[str],
    *,
    boundary: Path | None = None,
) -> None:
    for prop in obj_node.children:
        if prop.type != "pair":
            continue
        key_node = prop.child_by_field_name("key")
        val_node = prop.child_by_field_name("value")
        if key_node is None or val_node is None or val_node.type != "object":
            continue
        key_name = _read_text(key_node, source_bytes).strip("'\"")
        if key_name != "components":
            continue
        for entry in val_node.children:
            if entry.type != "pair":
                continue
            c_key = entry.child_by_field_name("key")
            c_val = entry.child_by_field_name("value")
            if c_key is None or c_val is None:
                continue
            comp_name = _read_text(c_key, source_bytes).strip("'\"")
            if not comp_name:
                continue
            bound_names.add(comp_name)
            if c_val.type == "identifier":
                target_ident = _read_text(c_val, source_bytes)
                if target_ident in imports:
                    imports[comp_name] = imports[target_ident]
            else:
                dyn_spec = _find_inline_dynamic_import(c_val, source_bytes)
                if dyn_spec:
                    resolved = _resolve_vue_import_specifier(dyn_spec, path, boundary=boundary)
                    kind = "module_import" if resolved is not None else "external"
                    imports[comp_name] = _VueBinding(kind, resolved, "default", entry.start_point[0] + 1, comp_name)


def _is_nuxt_root(directory: Path) -> bool:
    for name in _NUXT_CONFIG_NAMES:
        if (directory / name).is_file():
            return True
    if (directory / ".nuxt").is_dir():
        return True
    pkg = directory / "package.json"
    if pkg.is_file():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(data, dict):
                for section in ("dependencies", "devDependencies"):
                    deps = data.get(section)
                    if isinstance(deps, dict) and any(k in deps for k in ("nuxt", "nuxt3", "@nuxt/kit")):
                        return True
        except Exception:
            pass
    return False


def _has_components_dts(directory: Path) -> Path | None:
    for rel in _COMPONENTS_DTS_CANDIDATES:
        cand = directory / rel
        if cand.is_file():
            return cand
    return None


def _find_nuxt_project_root(start_dir: Path, boundary: Path | None = None) -> Path | None:
    cur = _resolve_cached(start_dir)
    bound = _resolve_cached(boundary) if boundary is not None else None
    while True:
        if bound is not None and not cur.is_relative_to(bound):
            return None
        if _has_components_dts(cur) is not None or _is_nuxt_root(cur):
            return cur
        if bound is not None and cur == bound:
            return None
        if cur.parent == cur:
            return None
        cur = cur.parent


def _parse_components_dts(dts_path: Path, valid_files: set[Path]) -> dict[str, Path]:
    """Parse ``.nuxt/components.d.ts`` or ``components.d.ts`` into ``{CompName: resolved_vue_path}``."""
    try:
        text = dts_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return {}
    mapping: dict[str, Path] = {}
    base_dir = dts_path.parent
    for m in _COMPONENTS_DTS_RE.finditer(text):
        comp_name, raw_target = m.group(1), m.group(2)
        if not comp_name or not raw_target:
            continue
        candidate = _resolve_js_module_path(raw_target, base_dir)
        if candidate is None:
            continue
        try:
            resolved = _resolve_cached(candidate)
        except (OSError, RuntimeError):
            continue
        if resolved in valid_files:
            mapping.setdefault(comp_name, resolved)
    return mapping


def _split_nuxt_segment(segment: str) -> list[str]:
    """Split a directory or file stem segment into PascalCase words like Nuxt's scanner."""
    spaced = _CAMEL_BOUNDARY_RE.sub(
        lambda m: f"{m.group(1) or m.group(3)} {m.group(2) or m.group(4)}",
        segment,
    )
    parts: list[str] = []
    for token in re.split(r"[^A-Za-z0-9]+", spaced):
        if token:
            parts.append(token[:1].upper() + token[1:])
    return parts


def _nuxt_component_name(rel_parts: tuple[str, ...], *, path_prefix: bool, prefix: str) -> str | None:
    """Compute Nuxt's auto-imported component name for ``rel_parts`` under a components dir."""
    if not rel_parts:
        return None
    filename = rel_parts[-1]
    if not filename.lower().endswith(".vue"):
        return None
    stem = filename[:-4]
    for mode_suffix in _VUE_MODE_SUFFIXES:
        if stem.lower().endswith(mode_suffix):
            stem = stem[: -len(mode_suffix)]
            break
    if not stem:
        return None
    dir_parts = list(rel_parts[:-1])
    if stem.lower() == "index" and dir_parts:
        if not path_prefix:
            raw_parts = _split_nuxt_segment(dir_parts[-1])
            prefix_parts = _split_nuxt_segment(prefix) if prefix else []
            return "".join(prefix_parts + raw_parts) or None
        file_parts: list[str] = []
    else:
        file_parts = _split_nuxt_segment(stem)

    if not path_prefix:
        prefix_parts = _split_nuxt_segment(prefix) if prefix else []
        return "".join(prefix_parts + file_parts) or None

    prefix_parts = _split_nuxt_segment(prefix) if prefix else []
    for seg in dir_parts:
        prefix_parts.extend(_split_nuxt_segment(seg))

    # Deduplicate overlapping suffix of prefix_parts with prefix of file_parts (case-insensitive)
    lower_prefix = [p.lower() for p in prefix_parts]
    lower_file = [p.lower() for p in file_parts]
    overlap = 0
    max_ov = min(len(lower_prefix), len(lower_file))
    for k in range(max_ov, 0, -1):
        if lower_prefix[-k:] == lower_file[:k]:
            overlap = k
            break
    combined = prefix_parts + file_parts[overlap:]
    return "".join(combined) or None


def _resolve_nuxt_config_dir(raw_path: str, proj_root: Path, src_dir: str | None) -> list[Path]:
    raw = raw_path.strip()
    if not raw:
        return []
    if raw.startswith(("~~/", "@@/")):
        return [_resolve_cached(proj_root / raw[3:])]
    if raw.startswith(("~/", "@/")):
        sub = raw[2:]
        candidates: list[Path] = []
        if src_dir:
            candidates.append(_resolve_cached(proj_root / src_dir / sub))
        elif (proj_root / "app").is_dir():
            candidates.append(_resolve_cached(proj_root / "app" / sub))
        candidates.append(_resolve_cached(proj_root / sub))
        return candidates
    return [_resolve_cached(proj_root / raw)]


def _parse_nuxt_config_components(
    proj_root: Path,
) -> tuple[bool, list[_NuxtComponentDir]]:
    """Read ``components`` configuration (including ``pathPrefix: false``) from ``nuxt.config.*``."""
    cfg_path = next((proj_root / n for n in _NUXT_CONFIG_NAMES if (proj_root / n).is_file()), None)
    if cfg_path is None:
        return True, []
    try:
        src = _read_source_text(cfg_path, warn=False)
        from tree_sitter import Language, Parser
        import tree_sitter_typescript as tstypescript
        language = Language(tstypescript.language_typescript())
        source_bytes = src.encode("utf-8")
        root_node = Parser(language).parse(source_bytes).root_node
    except Exception:
        return True, []

    config_obj = None
    for child in root_node.named_children:
        if child.type == "export_statement":
            config_obj = _find_options_object(child)
            if config_obj is not None:
                break
    if config_obj is None:
        return True, []

    src_dir: str | None = None
    components_val = None
    for prop in config_obj.children:
        if prop.type != "pair":
            continue
        k = prop.child_by_field_name("key")
        v = prop.child_by_field_name("value")
        if k is None or v is None:
            continue
        key_name = _read_text(k, source_bytes).strip("'\"")
        if key_name == "srcDir" and v.type == "string":
            src_dir = _read_text(v, source_bytes).strip("'\" ").strip("/")
        elif key_name == "components":
            components_val = v

    if components_val is None:
        return True, []
    if components_val.type == "false":
        return False, []
    if components_val.type == "true":
        return True, []

    entries: list[object] = []
    if components_val.type == "array":
        entries = list(components_val.named_children)
    elif components_val.type == "object":
        for prop in components_val.children:
            if prop.type == "pair":
                k = prop.child_by_field_name("key")
                v = prop.child_by_field_name("value")
                if k and v and _read_text(k, source_bytes).strip("'\"") == "dirs" and v.type == "array":
                    entries = list(v.named_children)
                    break

    dirs: list[_NuxtComponentDir] = []
    for item in entries:
        if item.type == "string":
            raw_p = _read_text(item, source_bytes).strip("'\" ")
            for cand in _resolve_nuxt_config_dir(raw_p, proj_root, src_dir):
                dirs.append(_NuxtComponentDir(cand, True, ""))
        elif item.type == "object":
            raw_p = ""
            path_prefix = True
            prefix = ""
            for prop in item.children:
                if prop.type != "pair":
                    continue
                k = prop.child_by_field_name("key")
                v = prop.child_by_field_name("value")
                if k is None or v is None:
                    continue
                key_name = _read_text(k, source_bytes).strip("'\"")
                if key_name == "path" and v.type == "string":
                    raw_p = _read_text(v, source_bytes).strip("'\" ")
                elif key_name == "pathPrefix":
                    if v.type == "false":
                        path_prefix = False
                    elif v.type == "true":
                        path_prefix = True
                elif key_name == "prefix" and v.type == "string":
                    prefix = _read_text(v, source_bytes).strip("'\" ")
            if raw_p:
                for cand in _resolve_nuxt_config_dir(raw_p, proj_root, src_dir):
                    dirs.append(_NuxtComponentDir(cand, path_prefix, prefix))
    return True, dirs


def _build_project_component_map(
    proj_root: Path,
    vue_files: set[Path],
) -> dict[str, Path]:
    """Build ``{ComponentName: vue_file_path}`` for one Nuxt/Vue project root."""
    mapping: dict[str, Path] = {}
    dts_path = _has_components_dts(proj_root)
    if dts_path is not None:
        mapping.update(_parse_components_dts(dts_path, vue_files))

    if not _is_nuxt_root(proj_root):
        return mapping

    enabled, configured_dirs = _parse_nuxt_config_components(proj_root)
    if not enabled:
        return mapping

    default_dirs: list[_NuxtComponentDir] = [
        _NuxtComponentDir(_resolve_cached(proj_root / "components"), True, ""),
        _NuxtComponentDir(_resolve_cached(proj_root / "app" / "components"), True, ""),
    ]
    layers_dir = proj_root / "layers"
    if layers_dir.is_dir():
        try:
            for layer in sorted(layers_dir.iterdir()):
                if layer.is_dir():
                    default_dirs.append(_NuxtComponentDir(_resolve_cached(layer / "components"), True, ""))
                    default_dirs.append(_NuxtComponentDir(_resolve_cached(layer / "app" / "components"), True, ""))
        except OSError:
            pass

    scan_dirs = configured_dirs + default_dirs
    # Sort longest path first so a specific override like `~/components/ui` wins over `~/components`.
    scan_dirs_sorted = sorted(scan_dirs, key=lambda d: len(d.path.parts), reverse=True)

    discovered: dict[str, list[Path]] = {}
    for vue_path in sorted(vue_files):
        if not vue_path.is_relative_to(proj_root):
            continue
        matched_dir = next((d for d in scan_dirs_sorted if vue_path.is_relative_to(d.path)), None)
        if matched_dir is None:
            continue
        rel_parts = vue_path.relative_to(matched_dir.path).parts
        comp_name = _nuxt_component_name(
            rel_parts,
            path_prefix=matched_dir.path_prefix,
            prefix=matched_dir.prefix,
        )
        if not comp_name:
            continue
        discovered.setdefault(comp_name, []).append(vue_path)
        discovered.setdefault(f"Lazy{comp_name}", []).append(vue_path)

    for comp_name, candidates in discovered.items():
        if comp_name not in mapping and len(candidates) == 1:
            mapping[comp_name] = candidates[0]
    return mapping


def prepare_vue_template_extraction(
    src: str,
    path: Path,
    file_node_id: str,
    result: dict,
) -> None:
    """Extract ``<template>`` component tags and emit direct ``.vue`` import edges."""
    tags = extract_vue_template_tags(src)
    if not tags:
        return
    bindings = extract_vue_script_bindings(src, path)
    deferred: list[tuple[str, int]] = []
    direct_edges: dict[str, dict] = {}
    from graphify.build import _fold_also_seen

    for raw_tag, line in tags:
        matched = _match_component_name(raw_tag, bindings.imports)
        if isinstance(matched, _VueBinding) and matched.kind == "module_import" and matched.target_path is not None:
            if effective_suffix(matched.target_path) == ".vue" and matched.imported_name == "default":
                tgt_id = _make_id(str(matched.target_path))
                if tgt_id != file_node_id:
                    ev = {
                        "confidence": "EXTRACTED",
                        "confidence_score": 1.0,
                        "source_file": str(path),
                        "source_location": f"L{line}",
                    }
                    if tgt_id in direct_edges:
                        _fold_also_seen(direct_edges[tgt_id], ev)
                    else:
                        edge = {
                            "source": file_node_id,
                            "target": tgt_id,
                            "target_file": str(matched.target_path),
                            "relation": "calls",
                            "context": "template",
                            "confidence": "EXTRACTED",
                            "confidence_score": 1.0,
                            "source_file": str(path),
                            "source_location": f"L{line}",
                            "weight": 1.0,
                        }
                        direct_edges[tgt_id] = edge
                        result.setdefault("edges", []).append(edge)
                continue
        deferred.append((raw_tag, line))

    if deferred:
        result["_vue_template_state"] = (deferred, bindings)


def resolve_vue_template_calls(
    paths: list[Path],
    per_file: list[dict],
    resolution_nodes: list[dict],
    all_edges: list[dict],
    root: Path,
    *,
    vue_import_origins: dict[tuple[Path, str], tuple[Path, str]],
    existing_pairs: set[tuple],
    call_like_pairs: set[tuple],
    call_edges: dict[tuple, dict],
) -> None:
    """Resolve barrel/symbol/Nuxt-auto-imported ``<template>`` component tags across the corpus."""
    pending_files = [
        (path, res.pop("_vue_template_state"))
        for path, res in zip(paths, per_file)
        if res and "_vue_template_state" in res
    ]
    if not pending_files:
        return

    from graphify.build import _fold_also_seen, _is_file_node_label

    file_nid_by_resolved: dict[Path, str] = {}
    symbol_nid_by_key: dict[tuple[Path, str], str] = {}
    vue_files: set[Path] = set()

    for node in resolution_nodes:
        nid = node.get("id")
        sf = node.get("source_file")
        if not nid or not sf or node.get("file_type") == "rationale":
            continue
        resolved_sf = _js_source_path(str(sf), root)
        if resolved_sf is None:
            continue
        if effective_suffix(resolved_sf) == ".vue":
            vue_files.add(resolved_sf)
        label = str(node.get("label") or "").strip()
        if _is_file_node_label(label, str(sf)):
            file_nid_by_resolved.setdefault(resolved_sf, str(nid))
            continue
        if label.startswith("."):
            continue
        bare = label[:-2] if label.endswith("()") else label
        if bare and "." not in bare:
            symbol_nid_by_key.setdefault((resolved_sf, bare), str(nid))

    project_root_cache: dict[Path, Path | None] = {}
    component_maps: dict[Path, dict[str, Path]] = {}

    def _component_map_for(vue_path: Path) -> dict[str, Path]:
        parent = _resolve_cached(vue_path.parent)
        if parent not in project_root_cache:
            project_root_cache[parent] = _find_nuxt_project_root(parent, boundary=root)
        proj_root = project_root_cache[parent]
        if proj_root is None:
            return {}
        if proj_root not in component_maps:
            component_maps[proj_root] = _build_project_component_map(proj_root, vue_files)
        return component_maps[proj_root]

    for path, state in pending_files:
        deferred_tags, bindings = state
        resolved_self = _resolve_cached(path)
        caller_nid = file_nid_by_resolved.get(resolved_self)
        if not caller_nid:
            continue
        comp_map: dict[str, Path] | None = None

        for raw_tag, line in deferred_tags:
            target_nid: str | None = None
            confidence = "EXTRACTED"
            score = 1.0

            matched = _match_component_name(raw_tag, bindings.imports)
            if isinstance(matched, _VueBinding):
                if matched.kind == "external":
                    continue
                if matched.kind == "nuxt_virtual":
                    if comp_map is None:
                        comp_map = _component_map_for(resolved_self)
                    target_vue = _match_component_name(matched.imported_name, comp_map)
                    if isinstance(target_vue, Path):
                        target_nid = file_nid_by_resolved.get(target_vue)
                elif matched.kind == "local_symbol" and matched.target_path is not None:
                    target_nid = symbol_nid_by_key.get((matched.target_path, matched.imported_name))
                elif matched.kind == "module_import" and matched.target_path is not None:
                    lookup_key = matched.local_name or raw_tag
                    origin = vue_import_origins.get((resolved_self, lookup_key))
                    if origin is None:
                        origin = (matched.target_path, matched.imported_name)
                    origin_path, origin_symbol = origin
                    origin_path = _resolve_cached(origin_path)
                    if effective_suffix(origin_path) == ".vue":
                        target_nid = file_nid_by_resolved.get(origin_path)
                    else:
                        target_nid = symbol_nid_by_key.get((origin_path, origin_symbol))
                        if target_nid is None and origin_symbol == "default":
                            target_nid = file_nid_by_resolved.get(origin_path)
            else:
                if _is_bound_name(raw_tag, bindings.bound_names):
                    continue
                if comp_map is None:
                    comp_map = _component_map_for(resolved_self)
                target_vue = _match_component_name(raw_tag, comp_map)
                if isinstance(target_vue, Path):
                    target_nid = file_nid_by_resolved.get(target_vue)
                    confidence = "INFERRED"
                    score = 0.85

            if not target_nid or target_nid == caller_nid:
                continue

            if (caller_nid, target_nid, "calls") in call_edges:
                _fold_also_seen(
                    call_edges[(caller_nid, target_nid, "calls")],
                    {
                        "confidence": confidence,
                        "confidence_score": score,
                        "source_file": str(path),
                        "source_location": f"L{line}",
                    },
                )
            elif (caller_nid, target_nid, "indirect_call") in call_edges:
                # Direct component render in <template> supersedes an indirect_call
                # (e.g. `components: { CustomBadge }` in Options API).
                ind_edge = call_edges.pop((caller_nid, target_nid, "indirect_call"))
                ind_edge.pop("also_seen", None)
                ind_edge["relation"] = "calls"
                ind_edge["context"] = "template"
                ind_edge["confidence"] = confidence
                ind_edge["confidence_score"] = score
                ind_edge["source_file"] = str(path)
                ind_edge["source_location"] = f"L{line}"
                call_edges[(caller_nid, target_nid, "calls")] = ind_edge
            elif (caller_nid, target_nid) not in call_like_pairs:
                edge = {
                    "source": caller_nid,
                    "target": target_nid,
                    "relation": "calls",
                    "context": "template",
                    "confidence": confidence,
                    "confidence_score": score,
                    "source_file": str(path),
                    "source_location": f"L{line}",
                    "weight": 1.0,
                }
                all_edges.append(edge)
                existing_pairs.add((caller_nid, target_nid))
                call_like_pairs.add((caller_nid, target_nid))
                call_edges[(caller_nid, target_nid, "calls")] = edge
