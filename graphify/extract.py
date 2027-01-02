"""Deterministic structural extraction from source code using tree-sitter. Outputs nodes+edges dicts."""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import posixpath
import re
import sys
import textwrap
import functools
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Any, Callable, Iterable

from .cache import load_cached, save_cached
from .cargo_introspect import package_name
from .ids import STYLESHEET_REFERENCE_PREFIX, label_key, label_name
from .security import redact_secrets
from .mcp_ingest import extract_mcp_config, is_mcp_config_path
from .manifest_ingest import extract_package_manifest, is_package_manifest_path
from .resolver_registry import (
    LanguageResolver,
    register as register_language_resolver,
    run_language_resolvers,
)
from .ruby_resolution import resolve_ruby_member_calls
from .csharp_dispatch import resolve_csharp_interface_dispatch
from .go_dispatch import resolve_go_interface_dispatch
from .kotlin_dispatch import resolve_kotlin_interface_dispatch
from .java_dispatch import resolve_java_interface_dispatch
from .swift_dispatch import resolve_swift_protocol_dispatch
from .blood_dispatch import resolve_blood_dispatch_calls
from .pascal_class_resolution import resolve_pascal_base_classes
from .dfm_resolution import resolve_dfm_handlers
from .pascal_resolution import resolve_pascal_inherited_calls
from .pascal_singleton_resolution import resolve_pascal_singleton_calls
from .cpp_resolution import CppTypeLookup
from .markdown_resolution import MARKDOWN_MENTION_SUFFIXES, resolve_markdown_mentions
from .extractors.laravel.authzkeys import AUTHZ_KEYS_RESOLVER as _LARAVEL_AUTHZ_KEYS_RESOLVER
from .extractors.laravel.data import DATA_RESOLVER as _LARAVEL_DATA_RESOLVER
from .extractors.laravel import (
    LANGUAGE_RESOLVER as _LARAVEL_ROUTES_RESOLVER,
    RUNTIME_RESOLVER as _LARAVEL_RUNTIME_RESOLVER,
    WEB_RESOLVER as _LARAVEL_WEB_RESOLVER,
    clear_scan_context as _laravel_clear_scan_context,
    set_scan_context as _laravel_set_scan_context,
)

# --- migrated to graphify/extractors/ (see graphify/extractors/MIGRATION.md) ---
from graphify.rcfile import (
    activate_language_overrides,
    cache_salt,
    effective_suffix,
    get_language_overrides,
    set_language_overrides,
)
from graphify.extractors.engine import _cpp_is_header_guard, _cpp_qualified_matches, _js_import_is_type_only
from graphify.extractors.typescript_tags import _TS_TYPED_TAG_END_RE, mask_ts_tag_type_arguments
from graphify.extractors.base import (  # noqa: F401
    _LANGUAGE_BUILTIN_GLOBALS,
    _PYTHON_BUILTIN_NAMES,
    _file_stem,
    _make_id,
    _read_source_bytes,
    _read_source_text,
    _read_text,
    active_scan_root,
    set_active_scan_root,
)
from graphify.extractors.apex import extract_apex  # noqa: F401
from graphify.extractors.bash import extract_bash  # noqa: F401
from graphify.extractors.blade import extract_blade  # noqa: F401
from graphify.extractors.cobol import extract_cobol, resolve_cobol_copybook_performs  # noqa: F401
from graphify.extractors.liquid import extract_liquid  # noqa: F401
from graphify.extractors.css import extract_css  # noqa: F401
from graphify.extractors.shopify_theme_json import (  # noqa: F401
    extract_shopify_theme_json,
    is_shopify_theme_json_path,
)
from graphify.extractors.csharp import (
    CsharpNameResolver,
    _is_cs_file,
    _is_dotnet_source_file,
    _resolve_cross_file_csharp_imports,
    _resolve_csharp_type_references,
    bare_csharp_method_labels_in_nodes,
    is_csharp_constructor_node,
    is_csharp_explicit_interface_node,
)
from graphify.extractors.dart import extract_dart  # noqa: F401
from graphify.extractors.dm import extract_dm, extract_dmf, extract_dmi, extract_dmm  # noqa: F401
from graphify.extractors.elixir import extract_elixir  # noqa: F401
from graphify.extractors.erlang import extract_erlang, resolve_erlang_remote_calls  # noqa: F401
from graphify.extractors.fortran import _cpp_preprocess, extract_fortran  # noqa: F401
from graphify.extractors.go import _GO_PREDECLARED_FUNCS, extract_go  # noqa: F401
from graphify.extractors.json_config import extract_json  # noqa: F401
from graphify.extractors.yaml_config import extract_yaml  # noqa: F401
from graphify.extractors.commonlisp import extract_commonlisp  # noqa: F401
from graphify.extractors.markdown import extract_markdown, _MD_LINK_INDEX_CACHE  # noqa: F401
from graphify.extractors.ocaml import extract_ocaml  # noqa: F401
from graphify.extractors.pascal_forms import extract_delphi_form, extract_lazarus_form  # noqa: F401
from graphify.extractors.powershell import extract_powershell, extract_powershell_manifest  # noqa: F401
from graphify.extractors.r import extract_r, resolve_r_sourced_calls  # noqa: F401
from graphify.extractors.razor import extract_razor  # noqa: F401
from graphify.extractors.robot import extract_robot  # noqa: F401
from graphify.extractors.rust import extract_rust  # noqa: F401
from graphify.extractors.sln import extract_sln  # noqa: F401
from graphify.extractors.solidity import (  # noqa: F401
    extract_solidity,
    resolve_solidity_inherited_calls,
    resolve_solidity_type_references,
)
from graphify.extractors.sql import _norm_ident as _sql_norm_ident, extract_sql  # noqa: F401
from graphify.extractors.terraform import extract_terraform, prepare_terraform, resolve_terraform_modules  # noqa: F401
from graphify.extractors.verilog import extract_verilog  # noqa: F401
from graphify.extractors.vbnet import extract_vbnet, resolve_vbnet_calls, resolve_vbnet_partial_calls  # noqa: F401
from graphify.extractors.zig import extract_zig  # noqa: F401
from graphify.extractors.blood import extract_blood as _extract_blood_regex  # noqa: F401
from graphify.extractors.blood_ts import extract_blood  # noqa: F401
from graphify.security import sanitize_metadata
from graphify.paths import disambiguate_ambiguous_candidates

from graphify.extractors.models import LanguageConfig, _JS_CACHE_BYPASS_SUFFIXES, _NamespaceExportFact, _StarExportFact, _SymbolAliasFact, _SymbolDeclarationFact, _SymbolExportFact, _SymbolImportFact, _SymbolResolutionFacts, _SymbolUseFact, _WORKSPACE_PACKAGE_CACHE  # noqa: E402,F401

from graphify.extractors.resolution import (  # noqa: E402,F401
    _DECLDEF_HEADER_SUFFIXES,
    _DECLDEF_IMPL_SUFFIXES,
    _EXPORT_CONDITION_PRIORITY,
    _HTML_SCRIPT_TAG_RE,
    _JS_INDEX_FILES,
    _JS_PRIMITIVE_TYPES,
    _JS_RESOLVE_EXTS,
    _NON_JS_SCRIPT_TYPE_RE,
    _JS_CONFIG_DIR_CACHE,
    _PACKAGE_IMPORTS_CACHE,
    _SCAN_ROOT_NAMESPACE_CACHE,
    _TSCONFIG_ALIAS_CACHE,
    _TSCONFIG_BASEURL_CACHE,
    _VUE_SCRIPT_LANG_RE,
    _VUE_SCRIPT_RE,
    _WORKSPACE_MANIFEST_NAMES,
    _WORKSPACE_ROOT_DIR_CACHE,
    _GO_MODULE_DIR_CACHE,
    _apply_symbol_resolution_facts,
    _augment_symbol_resolution_edges,
    _cached_realpath,
    _cached_source_key,
    _collect_js_symbol_resolution_facts,
    _collect_python_symbol_resolution_facts,
    _contained_in_package,
    _decldef_class_stem,
    _disambiguate_colliding_node_ids,
    _find_workspace_root,
    _go_import_path_for_file,
    _is_python_package_dir,
    _is_type_like_definition,
    _is_absolute_path_str,
    _js_call_identifier,
    _js_default_export_name,
    _js_default_import_name,
    _js_export_clause,
    _js_export_statement_is_star,
    _js_exported_declaration_names,
    _js_lexical_aliases,
    _js_module_specifier,
    _js_named_specifiers,
    _js_namespace_export_name,
    _normalize_js_split_from_clause,
    _js_source_path,
    _js_top_level_function_bodies,
    _load_tsconfig_aliases,
    _load_tsconfig_base_url,
    _load_workspace_packages,
    _match_tsconfig_alias,
    _merge_decl_def_classes,
    _merge_cpp_forward_classes,
    _merge_cpp_member_declarations,
    _cpp_reconciliation_paths,
    _cpp_source_key,
    _cpp_exact_includes,
    _cpp_include_path,
    _fold_go_types_into_context,
    _python_under_type_checking,
    _python_branches,
    _python_import_stays_bound,
    _python_module_bindings,
    _merge_go_package_types,
    _node_disambiguation_source_key,
    _package_entry_candidates,
    _parse_js_tree,
    _parse_python_tree,
    _pascal_class_stem_cache,
    _pascal_project_root,
    _pascal_resolve_class,
    _pascal_resolve_unit,
    _pascal_unit_cache,
    _pnpm_workspace_globs,
    _python_call_identifier,
    _python_import_from_module,
    _python_imported_names,
    _python_top_level_function_bodies,
    _read_tsconfig_aliases,
    _resolve_c_include_path,
    _resolve_cross_file_imports,
    _resolve_cross_file_java_imports,
    _resolve_export_target,
    _resolve_go_type_references,
    _resolve_java_type_references,
    _resolve_php_type_references,
    _resolve_js_import_path,
    _resolve_js_import_target,
    _resolve_js_module_path,
    _resolve_lua_import_target,
    _resolve_cached,
    _probe_python_module_candidate,
    _PYTHON_STDLIB_MODULE_NAMES,
    _resolve_python_module_path,
    _resolve_python_namespace_dir,
    _resolve_tsconfig_alias,
    _resolve_workspace_import,
    _source_key,
    _strip_jsonc,
    _svelte_mask_non_script,
    _ts_collect_type_refs,
    _ts_heritage_clause_entries,
    _ts_walk_class_members,
    _VUE_SCRIPT_LANG_RE as _SCRIPT_LANG_RE,
    _vue_mask_non_script,
    _walk_js_tree,
    _walk_python_tree,
    _workspace_globs,
)

from graphify.symbol_resolution import _rust_crate_root, resolve_bash_source_edges, rust_scoped_call_survivors  # noqa: E402

from graphify.extractors.engine import PYTEST_FIXTURE_UNTYPED, REFERENCE_CONTEXTS, _CSHARP_TYPE_PARAMETER_SCOPE_DECLARATIONS, _C_PRIMITIVE_TYPE_NODES, _JAVA_ANNOTATION_NOISE, _JAVA_BUILTIN_TYPES, _JAVA_TYPE_PARAMETER_SCOPE_DECLARATIONS, _JS_FUNCTION_VALUE_TYPES, _JS_SCOPE_BOUNDARY, _PYTHON_ANNOTATION_NOISE, _PYTHON_TYPE_CONTAINERS, _RUBY_CLASS_FACTORIES, _c_collect_type_refs, _cpp_collect_type_refs, _cpp_declarator_name, _cpp_local_var_types, _csharp_attribute_names, _csharp_classify_base, _csharp_collect_type_refs, _csharp_extra_walk, _csharp_namespace_id, _csharp_namespace_name, _csharp_pick_overload, _csharp_pre_scan_interfaces, _csharp_type_parameters_in_scope, _dynamic_import_js, _extract_generic, _get_parser, _find_body, _find_require_call, _first_fitting_overload, _get_cpp_func_name, _java_annotation_names, _java_collect_type_refs, _java_extra_walk, _java_type_parameters_in_scope, _js_collect_pattern_idents, _js_dispatch_value_idents, _js_extra_walk, _js_local_bound_names, _js_member_assignment_target, _js_module_bound_names, _kotlin_collect_type_refs, _kotlin_function_return_type_node, _kotlin_property_type_node, _kotlin_user_type_name, _php_collect_type_refs, _php_method_return_type_node, _php_name_text, _python_collect_assignment_targets, _python_collect_param_refs, _python_collect_type_refs, _python_local_bound_names, _python_module_bound_names, _python_param_names, _read_csharp_type_name, _require_imports_js, _ruby_const_last_name, _ruby_extra_walk, _ruby_local_class_bindings, _ruby_new_class_name, _scala_collect_type_refs, _semantic_reference_edge, _source_location, _swift_classify_base, _swift_collect_type_refs, _swift_constructor_type, _swift_declaration_keyword, _swift_extra_walk, _swift_local_var_types, _swift_pre_scan, _swift_property_name, _swift_property_type_node, _swift_receiver_name, _swift_user_type_name, _ts_decorator_name, _ts_descendant_decorators, _ts_emit_decorator_edges, _ts_extra_walk, _ts_method_name, _ts_receiver_type_table, take_python_parse  # noqa: E402,F401

from graphify.extractors.pascal import _PAS_BEGIN_END_TOKEN_RE, _PAS_CALL_RE, _PAS_END_SEMI_RE, _PAS_IMPL_HEADER_RE, _PAS_KEYWORDS, _PAS_METHOD_DECL_RE, _PAS_MODULE_RE, _PAS_TOKEN_RE, _PAS_TYPE_HEADER_RE, _PAS_USES_RE, _extract_pascal_regex, _pascal_find_body, _pascal_split_bases, _pascal_split_sections, _pascal_split_uses, _pascal_strip_comments, extract_pascal  # noqa: E402,F401

from graphify.extractors.objc import (  # noqa: E402,F401
    _OBJC_ENUM_TRAILER_RE,
    _objc_category_base_stem,
    _objc_enum_text,
    _objc_local_var_types,
    extract_objc,
)

from graphify.extractors.julia import extract_julia  # noqa: E402,F401

_RECURSION_LIMIT = 10_000

# Language built-in globals that AST may classify as call targets when used as
# constructors or coercion functions (e.g. String(x), Number(x), Boolean(x)).
# Without this filter they become god-nodes accumulating spurious edges from
# every call site. Filter applied at same-file and cross-file resolution.
# See issue #726.


def _raise_recursion_limit() -> None:
    if sys.getrecursionlimit() < _RECURSION_LIMIT:
        sys.setrecursionlimit(_RECURSION_LIMIT)


def _redact_rationale_labels(result: dict) -> dict:
    """Redact credential shapes from every rationale node label.

    Rationale labels are free text copied out of comments and docstrings, so
    this runs on every extractor's output (before it is cached) rather than
    relying on each language extractor to call ``redact_secrets`` itself.
    """
    for node in result.get("nodes") or ():
        label = node.get("label")
        if node.get("file_type") == "rationale" and isinstance(label, str):
            node["label"] = redact_secrets(label)
    return result


def _safe_extract(
    extractor: Callable, path: Path, *, scan_root: Path | None = None
) -> dict:
    try:
        if extractor is extract_python:
            return _redact_rationale_labels(extractor(path, root=scan_root))
        return _redact_rationale_labels(extractor(path))
    except RecursionError:
        print(f"  warning: skipped {path} (recursion limit exceeded)", file=sys.stderr, flush=True)
        return {"nodes": [], "edges": [], "error": "recursion_limit_exceeded"}
    except Exception as e:
        if os.environ.get("GRAPHIFY_DEBUG"):
            import traceback
            traceback.print_exc(file=sys.stderr)
        print(f"  warning: skipped {path} ({type(e).__name__}: {e})", file=sys.stderr, flush=True)
        return {"nodes": [], "edges": [], "error": f"{type(e).__name__}: {e}"}


def _file_node_id(rel_path: Path) -> str:
    """File-level node ID matching the skill.md spec: ``{parent_dir}_{stem}`` —
    one parent directory level, no extension. ``rel_path`` MUST be relative to
    the project root so top-level files collapse to a bare stem (``setup.py`` ->
    ``setup``) instead of picking up the root directory name. This must equal the
    ID semantic subagents generate, or AST and semantic extraction split a file
    into two disconnected ghost nodes (#1033)."""
    return _make_id(_file_stem(rel_path))


def _python_absolute_import_alias_files(paths, root) -> tuple[dict[str, set[str]], set[str]]:
    """Map importable absolute module ids to their scanned file paths.

    A file can be importable from more than one sys.path root inside the scan
    root (for example ``a/src/pkg/mod.py`` as either ``pkg.mod`` or
    ``src.pkg.mod``). Probe each in-root, non-package ancestor the same way the
    shared resolver does. Keeping every candidate lets the extraction passes
    fail closed when the same absolute module name identifies multiple files.
    """
    try:
        root = Path(root).resolve()
    except OSError:
        root = Path(root)

    package_dirs: dict[Path, bool] = {}

    def _is_package(path: Path) -> bool:
        if path not in package_dirs:
            package_dirs[path] = (path / "__init__.py").is_file()
        return package_dirs[path]

    aliases: dict[str, set[str]] = {}
    scan_root_aliases: set[str] = set()
    for raw_path in paths:
        p = Path(raw_path)
        if p.suffix.lower() != ".py":
            # _resolve_python_module_path probes .py, not a lone .pyi file.
            continue
        try:
            p = _resolve_cached(p)
            rel = p.relative_to(root)
        except (ValueError, OSError, RuntimeError):
            continue

        module_path = p.parent if p.name == "__init__.py" else p.with_suffix("")
        candidate_roots = [root]
        for ancestor in p.parents:
            if ancestor == root:
                break
            try:
                ancestor.relative_to(root)
            except ValueError:
                break
            if not _is_package(ancestor):
                candidate_roots.append(ancestor)

        for candidate_root in candidate_roots:
            try:
                module_rel = module_path.relative_to(candidate_root)
            except ValueError:
                continue
            if not module_rel.parts or not all(part.isidentifier() for part in module_rel.parts):
                continue
            module_name = ".".join(module_rel.parts)
            candidate = candidate_root.joinpath(*module_rel.parts)
            try:
                hit = _probe_python_module_candidate(candidate)
                if hit is None or _resolve_cached(hit) != p:
                    continue
            except (OSError, RuntimeError):
                continue
            module_id = _make_id(module_name)
            aliases.setdefault(module_id, set()).add(str(p))
            if candidate_root == root:
                # The shared resolver probes the scan root before importer
                # ancestors. A unique root hit is therefore authoritative even
                # if a nested, independently importable tree has the same name.
                scan_root_aliases.add(module_id)
    return aliases, scan_root_aliases


def _suppress_ambiguous_python_imports(
    edges: list[dict],
    nodes: list[dict],
    raw_calls: list[dict],
    ambiguous_modules: set[str],
    module_alias_files: dict[str, set[str]],
    root: Path,
) -> None:
    """Keep ambiguous Python imports dangling instead of choosing one file.

    The transient module name is also consumed by the symbol-level resolvers;
    removing it here prevents a direct file edge and any later inferred symbol
    or call edge from binding to an arbitrary same-named package. A plain
    ``import helper`` resolved to a scanned loose sibling in the importer's own
    non-package directory is an exception: that directory-local target is
    unambiguous even when another loose directory has its own ``helper.py``.
    """
    node_ids = {n.get("id") for n in nodes if isinstance(n, dict)}
    ambiguous_bindings_by_file: dict[str, set[str]] = {}
    ambiguous_all_call_files: set[str] = set()

    def _is_resolved_loose_sibling(edge: dict, module_id: str) -> bool:
        """Trust only a concrete, scanned same-directory target for a bare import."""
        target_file = edge.get("target_file")
        source_file = edge.get("source_file")
        if not target_file or not source_file:
            return False
        candidates = module_alias_files.get(module_id, set())
        if not candidates:
            return False
        try:
            source_path = Path(source_file)
            if not source_path.is_absolute():
                source_path = root / source_path
            source_path = _resolve_cached(source_path)
            target_path = _resolve_cached(target_file)
            if target_path.parent != source_path.parent:
                return False
            if (source_path.parent / "__init__.py").is_file() or (
                source_path.parent / "__init__.pyi"
            ).is_file():
                return False
            return any(_resolve_cached(candidate) == target_path for candidate in candidates)
        except (OSError, RuntimeError):
            return False

    def _root_relative_source_file(source_file: str) -> str:
        """Scan-root-relative POSIX form of ``source_file`` for id hashing."""
        if not source_file:
            return ""
        path = Path(source_file)
        if not path.is_absolute():
            return path.as_posix()
        try:
            return path.relative_to(root).as_posix()
        except ValueError:
            pass
        try:
            return path.resolve().relative_to(root).as_posix()
        except (OSError, RuntimeError, ValueError):
            pass
        try:
            return os.path.relpath(str(path), str(root)).replace("\\", "/")
        except ValueError:
            return path.name  # different Windows drive: no relative path

    kept_edges: list[dict] = []
    for edge in edges:
        if not isinstance(edge, dict):
            kept_edges.append(edge)
            continue
        module_name = edge.pop("_python_import_module", None)
        bindings = edge.pop("_python_import_bindings", [])
        is_module_binding = edge.pop("_python_import_module_binding", False)
        if is_module_binding is True:
            edge["_python_plain_import"] = True
            if isinstance(module_name, str) and module_name and "." not in module_name:
                # `import pkg` binds `pkg`; `import pkg.sub` binds `pkg` too, not
                # `sub`, so only an undotted import binds its target's own name.
                edge["_python_plain_import_undotted"] = True
            elif isinstance(module_name, str) and "." in module_name and not edge.get("local_alias"):
                # `import pkg.sub` binds `pkg`, so code reaches the module by its
                # whole dotted path, `pkg.sub.f()` (#6161).
                edge["_python_plain_import_dotted"] = module_name
        marker_only = edge.pop("_python_import_marker_only", False)
        if not module_name:
            if not marker_only:
                kept_edges.append(edge)
            continue
        if not marker_only and edge.get("relation") not in ("imports", "imports_from"):
            kept_edges.append(edge)
            continue
        module_id = _make_id(module_name)
        module_is_ambiguous = module_id in ambiguous_modules
        if (
            module_is_ambiguous
            and is_module_binding
            and "." not in module_name
            and _is_resolved_loose_sibling(edge, module_id)
        ):
            module_is_ambiguous = False
        if is_module_binding:
            if module_is_ambiguous:
                ambiguous_bindings_by_file.setdefault(
                    str(edge.get("source_file", "")), set()
                ).update(local for _, local in bindings)
        else:
            for imported, local in bindings:
                if imported == "*":
                    module_prefix = _make_id(module_name) + "_"
                    if (
                        module_is_ambiguous
                        or any(name.startswith(module_prefix) for name in ambiguous_modules)
                    ):
                        ambiguous_all_call_files.add(
                            str(edge.get("source_file", ""))
                        )
                    continue
                if (
                    module_is_ambiguous
                    or _make_id(f"{module_name}.{imported}") in ambiguous_modules
                ):
                    ambiguous_bindings_by_file.setdefault(
                        str(edge.get("source_file", "")), set()
                    ).add(local)
        if marker_only:
            continue
        if not module_is_ambiguous:
            kept_edges.append(edge)
            continue
        # A raw dotted alias could itself belong to an unrelated real node. Use
        # a stable, node-less id so the graph builder drops the unresolved edge
        # instead of fabricating a link to that node. The id is hashed only
        # from checkout-independent material: at this point source_file and the
        # importer's node id still embed the absolute scan root, so the same
        # commit built in two directories would mint different ids (#5044).
        # The root-relative file, the import's location and the module name
        # already identify the import site uniquely.
        identity = "\0".join((
            str(module_name),
            _root_relative_source_file(str(edge.get("source_file", ""))),
            str(edge.get("source_location", "")),
        ))
        target = _make_id(f"ambiguous_python_import_{hashlib.sha1(identity.encode()).hexdigest()[:12]}")
        while target in node_ids:
            target += "_"
        edge["target"] = target
        edge.pop("target_file", None)
        kept_edges.append(edge)

    edges[:] = kept_edges

    for raw_call in raw_calls:
        source_file = str(raw_call.get("source_file", ""))
        if source_file in ambiguous_all_call_files:
            raw_call["_ambiguous_python_import"] = True
            continue
        bindings = ambiguous_bindings_by_file.get(source_file)
        if not bindings:
            continue
        callee = str(raw_call.get("callee", ""))
        receiver = str(raw_call.get("receiver", ""))
        receiver_root = receiver.split(".", 1)[0]
        if callee in bindings or receiver_root in bindings:
            raw_call["_ambiguous_python_import"] = True


def _namespace_src_module_parts(parts: tuple[str, ...]) -> tuple[str, ...] | None:
    """Module path of a file in a PEP 420 namespace package under a `src/` root.

    `parts` is the file's path relative to the scan root. Returns the parts after
    the nearest `src` directory when the module sits at least one directory below
    it (`airflow/sql/hooks/sql.py`), else None. A loose `src/helpers.py` is left
    alone: its bare name is as likely a third-party import. So is a namespace
    named like a stdlib module, which a bare import means first (#4261)."""
    dirs = parts[:-1]
    if "src" not in dirs:
        return None
    after = parts[len(dirs) - dirs[::-1].index("src"):]
    if len(after) < 2 or after[0] in _PYTHON_STDLIB_MODULE_NAMES:
        return None
    return after


def _repoint_python_package_imports(paths, all_nodes, all_edges, root) -> None:
    """Repoint Python absolute-import edges to the real file node under a nested
    (e.g. ``src/``) package root (#2072).

    Absolute imports target an id derived from the dotted module path
    (``_make_id('pkg.mod')`` -> ``pkg_mod``), but file-node ids are
    scan-root-relative (``src_pkg_mod`` when the code lives under ``src/``), so
    the edge dangles and is silently dropped — the graph loses most ``imports``
    edges purely because of where the scan started. Build an alias map from the
    dotted-module id to the real file-node id by detecting each ``.py`` file's
    package root (the contiguous run of ancestor dirs carrying a Python initializer)
    and rewrite matching ``imports``/``imports_from`` edge targets. Guards: never
    shadow an existing node id, and drop an alias claimed by more than one file
    (ambiguous -> leave dangling, as before). Files whose package root IS the
    scan root are skipped (ids already coincide)."""
    try:
        root = Path(root).resolve()
    except OSError:
        root = Path(root)
    node_ids = {n.get("id") for n in all_nodes if isinstance(n, dict)}
    alias_to_files: dict[str, set[str]] = {}
    for p in paths:
        if effective_suffix(p).lower() not in (".py", ".pyi"):
            continue
        try:
            rel = _resolve_cached(p).relative_to(root)
        except (ValueError, OSError):
            continue
        parts = rel.parts
        if len(parts) < 2:
            continue  # top-level file: scan-root-relative id already matches
        d = _resolve_cached(p).parent
        levels = 0
        # Bounded by the number of dirs between the file and the scan root, so a
        # pathological `/__init__.py` chain can't loop forever.
        while levels < len(parts) - 1 and _is_python_package_dir(d):
            levels += 1
            d = d.parent
        if levels == 0:
            # No initializer above the file: a PEP 420 namespace package, or a
            # loose module. Under a `src/` layout the import root is that `src/`,
            # so `pkgsql/src/airflow/sql/hooks/sql.py` is `airflow.sql.hooks.sql`
            # even though no directory carries an `__init__.py`. Without this a
            # monorepo of namespace distributions dropped every cross-distribution
            # import, and with it inherited `self.method()` calls.
            mod_parts = _namespace_src_module_parts(parts)
            if mod_parts is None:
                continue  # loose module, not under a src/ root
        else:
            mod_parts = parts[-(levels + 1):]  # package dirs + the file itself
        if len(mod_parts) == len(parts):
            continue  # package root == scan root: file-node id already coincides
        file_node = _file_node_id(rel)
        alias = _make_id(str(Path(*mod_parts).with_suffix("")))
        alias_to_files.setdefault(alias, set()).add(file_node)
        if (
            p.stem == "__init__"
            and effective_suffix(p) in (".py", ".pyi")
            and len(mod_parts) > 1
        ):
            # `import pkg` / `from pkg import x` targets the package-dir id.
            pkg_alias = _make_id(str(Path(*mod_parts[:-1])))
            alias_to_files.setdefault(pkg_alias, set()).add(file_node)
    alias_map = {
        a: next(iter(fs))
        for a, fs in alias_to_files.items()
        if len(fs) == 1 and a not in node_ids
    }
    if not alias_map:
        return
    for e in all_edges:
        # Only repoint edges emitted from a Python file: a non-Python import edge
        # (e.g. C# `using Pkg.Mod;`, Java/Go dotted imports) can have a dangling
        # target string that coincides with a Python alias, and repointing it
        # would fabricate a cross-language import edge (#2072 review).
        if (
            isinstance(e, dict)
            and e.get("relation") in ("imports", "imports_from")
            and effective_suffix(str(e.get("source_file", ""))).lower() in (".py", ".pyi")
        ):
            tgt = e.get("target")
            if tgt in alias_map:
                e["target"] = alias_map[tgt]


def _repoint_python_sibling_imports(paths, all_nodes, all_edges, root) -> None:
    """Repoint Python sibling-import edges to the real file node in directories
    without a Python package initializer (#3430).

    When a Python file below the scan root lives in a non-package directory
    (no package initializer in its immediate parent), plain imports of same-directory
    modules (e.g. `scripts/main.py: import greeter`) target a bare name (`greeter`),
    while the real file node is scan-root-relative (`scripts_greeter`). Because
    the directory is not a package, `_repoint_python_package_imports` skips it
    (levels == 0), leaving the edge dangling and causing downstream member calls
    (`greeter.greet()`) to be dropped.

    This pass is strictly importer-directory-local:
    - Only applies when the importing file's parent directory has no package initializer.
    - Resolves only to unambiguous same-directory candidate modules in the scanned corpus.
    - Never builds a global alias map and never searches outside the importer's directory.
    - Preserves local aliases (e.g. `import greeter as g`).
    """
    try:
        root = Path(root).resolve()
    except OSError:
        root = Path(root)

    node_ids = {n.get("id") for n in all_nodes if isinstance(n, dict)}

    # Index corpus modules by directory for non-package directories only.
    # dir_path -> {module_name_id: set_of_file_node_ids}
    dir_siblings: dict[Path, dict[str, set[str]]] = {}
    for p in paths:
        if effective_suffix(p).lower() not in (".py", ".pyi"):
            continue
        try:
            p_res = _resolve_cached(p)
            rel = p_res.relative_to(root)
        except (ValueError, OSError):
            continue

        file_node = _file_node_id(rel)
        if file_node not in node_ids:
            continue

        if p_res.stem == "__init__" and effective_suffix(p_res) in (".py", ".pyi"):
            # Sibling package directory inside parent_dir (parent_dir / subpkg / __init__.py)
            pkg_dir = p_res.parent
            parent_dir = pkg_dir.parent
            # A loose package named like a stdlib module (e.g. `logging/`) must not
            # capture a bare `import logging`, which means the stdlib module (#4261).
            if pkg_dir.name in _PYTHON_STDLIB_MODULE_NAMES:
                continue
            if not _is_python_package_dir(parent_dir, (".py", ".pyi")):
                mod_key = _make_id(pkg_dir.name)
                dir_siblings.setdefault(parent_dir, {}).setdefault(mod_key, set()).add(file_node)
            continue

        d = p_res.parent
        # PEP 328 guard: if the directory is a package, implicit relative imports
        # are forbidden in Python 3. Do not index packages as loose sibling directories.
        if _is_python_package_dir(d, (".py", ".pyi")):
            continue

        # A loose module named like a stdlib module (e.g. `logging.py`) must not
        # capture a bare `import logging`, which means the stdlib module (#4261).
        if p_res.stem in _PYTHON_STDLIB_MODULE_NAMES:
            continue

        mod_key = _make_id(p_res.stem)
        dir_siblings.setdefault(d, {}).setdefault(mod_key, set()).add(file_node)

    # Require an unambiguous single candidate per module name in that directory.
    dir_alias_map: dict[Path, dict[str, str]] = {
        d: {
            mod: next(iter(fns))
            for mod, fns in mod_map.items()
            if len(fns) == 1
        }
        for d, mod_map in dir_siblings.items()
    }

    if not dir_alias_map:
        return

    for e in all_edges:
        if not (
            isinstance(e, dict)
            and e.get("relation") in ("imports", "imports_from")
            and effective_suffix(str(e.get("source_file", ""))).lower() in (".py", ".pyi")
        ):
            continue

        sf = e.get("source_file")
        if not sf:
            continue
        try:
            sf_path = Path(sf)
            if not sf_path.is_absolute():
                sf_path = _resolve_cached(root / sf_path)
            else:
                sf_path = _resolve_cached(sf_path)
        except OSError:
            continue

        imp_dir = sf_path.parent
        aliases = dir_alias_map.get(imp_dir)
        if not aliases:
            continue

        tgt = e.get("target")
        if tgt in aliases:
            repointed = aliases[tgt]
            if repointed != e.get("source"):
                e["target"] = repointed


def _repoint_python_sys_path_imports(per_file, all_nodes, all_edges, root) -> None:
    """Repoint Python plain-import edges targeting modules in directories dynamically
    added to sys.path via sys.path.insert / sys.path.append (#5253).

    When a script in a subdirectory (e.g. `src/skills/s/scripts/c.py`) adds another
    non-package directory to sys.path (`sys.path.insert(0, '../../bin')`), a subsequent
    plain import (`import b`) resolves at runtime to `src/bin/b.py`. Repointing the
    import edge here to the canonical file node ID ensures downstream member calls
    (`b.f()`) bind to the function node (`b.f`) in `_resolve_python_member_calls`,
    preventing callers from collapsing onto the file node itself.
    """
    if not per_file or not any(r and r.get("_python_sys_path_entries") for r in per_file):
        return

    node_ids = {n.get("id") for n in all_nodes if isinstance(n, dict)}
    file_node_by_path: dict[Path, str] = {}
    for n in all_nodes:
        if not isinstance(n, dict):
            continue
        sf = n.get("source_file") or ""
        if not sf or effective_suffix(sf).lower() not in (".py", ".pyi"):
            continue
        nid = n.get("id")
        if not isinstance(nid, str):
            continue
        lbl = str(n.get("label", ""))
        rel_name = Path(sf).name
        if lbl != rel_name:
            continue
        try:
            p = Path(sf)
            if not p.is_absolute():
                p = (root / p).resolve()
            else:
                p = p.resolve()
            file_node_by_path[p] = nid
        except (ValueError, OSError):
            continue

    try:
        root_path = Path(root).resolve()
    except OSError:
        root_path = Path(root)

    for r in per_file:
        if not r or not r.get("_python_sys_path_entries"):
            continue
        sf = ""
        for n in r.get("nodes", []):
            if n.get("source_file"):
                sf = str(n["source_file"])
                break
        if not sf:
            continue
        try:
            sf_p = Path(sf)
            if not sf_p.is_absolute():
                sf_p = (root_path / sf_p).resolve()
            else:
                sf_p = sf_p.resolve()
        except OSError:
            continue

        file_dir = sf_p.parent
        target_dirs: list[Path] = []
        for entry in r["_python_sys_path_entries"]:
            curr = file_dir
            while True:
                try:
                    cand_dir = (curr / entry).resolve()
                    if cand_dir.is_dir() and cand_dir not in target_dirs:
                        target_dirs.append(cand_dir)
                except OSError:
                    pass
                if curr == root_path or curr == curr.parent:
                    break
                curr = curr.parent
            try:
                cand_dir = (root_path / entry).resolve()
                if cand_dir.is_dir() and cand_dir not in target_dirs:
                    target_dirs.append(cand_dir)
            except OSError:
                pass

        if not target_dirs:
            continue

        for e in all_edges:
            if not (
                isinstance(e, dict)
                and e.get("relation") in ("imports", "imports_from")
                and str(e.get("source_file", "")) == sf
            ):
                continue
            tgt = e.get("target")
            if tgt in node_ids:
                continue
            if not isinstance(tgt, str):
                continue
            if tgt in _PYTHON_STDLIB_MODULE_NAMES:
                continue

            hits = set()
            for td in target_dirs:
                py_cand = td / f"{tgt}.py"
                pyi_cand = td / f"{tgt}.pyi"
                pkg_cand = td / tgt / "__init__.py"
                hit_nid = (
                    file_node_by_path.get(py_cand)
                    or file_node_by_path.get(pyi_cand)
                    or file_node_by_path.get(pkg_cand)
                )
                if hit_nid is not None and hit_nid != e.get("source"):
                    hits.add(hit_nid)
            if len(hits) == 1:
                e["target"] = next(iter(hits))



SEMANTIC_RELATIONS = frozenset({
    "inherits", "implements", "mixes_in", "embeds", "references",
    "calls", "imports", "imports_from", "re_exports", "contains", "method",
})


# Condition keys consulted when resolving an `exports` target, in priority
# order. `default` is Node's catch-all and must be consulted LAST so a more
# specific condition (source/import/module/etc.) wins when several match.


# ── LanguageConfig dataclass ─────────────────────────────────────────────────


# ── Generic helpers ───────────────────────────────────────────────────────────


# Scalar builtins and test-mock names that appear as type annotations but carry
# no useful semantic meaning as graph nodes (#1147). Suppressed at the annotation
# walker level so they are never created as nodes or emitted as edges.


# java.lang (auto-imported) plus the ubiquitous java.util / java.io / java.time /
# java.util.{stream,function,concurrent} / java.math / java.nio.file types that
# appear as field, parameter, return, and generic-argument annotations. They never
# resolve to a project node, so emitting `references` edges to them is pure noise
# (mirrors _GO_PREDECLARED_TYPES / _PYTHON_ANNOTATION_NOISE). Suppressed at the
# type-ref walker so they are never created as nodes or emitted as edges. The
# boxed-scalar/`void` primitives are already dropped by grammar node type above;
# these are the class/interface names the grammar reports as identifiers.


# ── C / C++ type-ref helpers ─────────────────────────────────────────────────


# ── Scala type-ref helpers ───────────────────────────────────────────────────


def _resolve_name(node, source: bytes, config: LanguageConfig) -> str | None:
    """Get the name from a node using config.name_field, falling back to child types."""
    if config.resolve_function_name_fn is not None:
        # For C/C++ where the name is inside a declarator
        return None  # caller handles this separately
    n = node.child_by_field_name(config.name_field)
    if n:
        return _read_text(n, source)
    for child in node.children:
        if child.type in config.name_fallback_child_types:
            return _read_text(child, source)
    return None


# ── Import handlers ───────────────────────────────────────────────────────────

def _python_import_bindings(node, source: bytes) -> list[tuple[str, str]]:
    """Return (imported name, local binding) pairs from a Python import node."""
    bindings: list[tuple[str, str]] = []
    past_import = False
    for child in node.children:
        if child.type == "import":
            past_import = True
            continue
        if not past_import:
            continue
        if child.type == "dotted_name":
            imported = _read_text(child, source)
            bindings.append((imported, imported.split(".")[-1]))
        elif child.type == "aliased_import":
            name_node = child.child_by_field_name("name")
            alias_node = child.child_by_field_name("alias")
            if name_node is None:
                continue
            imported = _read_text(name_node, source)
            local = _read_text(alias_node, source) if alias_node is not None else imported.split(".")[-1]
            bindings.append((imported, local))
        elif child.type == "wildcard_import":
            bindings.append(("*", "*"))
    return bindings


def _missing_relative_module_name(attempted: Path, root: Path, raw: str) -> str:
    """Dotted module name, relative to ``root``, of an unresolved relative import.

    ``attempted`` is the file the import would have named (``pkg/missing.py`` or
    ``pkg/__init__.py``). Falls back to ``ref:`` + the raw specifier when the
    import climbs above the scan root, so the id never carries an absolute path.
    """
    try:
        rel = attempted.relative_to(root)
    except ValueError:
        return f"ref:{raw}"
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts) if parts else f"ref:{raw}"


# The last file's module-level bindings, shared by its import statements:
# (source, bindings), swapped as one tuple so a concurrent reader never mixes files.
_PY_MODULE_BINDINGS_MEMO: list = [(None, {})]


def _python_import_rebound(node, name: str, source: bytes) -> "str | None":
    """How a later module-level statement rebinds ``name`` after import ``node``:
    "always" when one does on every path (`import m as M` then `class M:`), so
    ``name`` no longer names the module once the module has run; "branch" when
    only a statement in another branch of an ``if``/``match`` around the import
    does, so either may be bound; None when the import stays bound. An import in
    a function or class, or under ``TYPE_CHECKING``, is never flagged; the
    try/except rules are those of ``_python_import_stays_bound``."""
    root = node.parent
    while root is not None and root.type != "module":
        if root.type in ("function_definition", "class_definition"):
            return None
        root = root.parent
    if root is None or _python_under_type_checking(node, source):
        return None
    memo_source, bindings = _PY_MODULE_BINDINGS_MEMO[0]
    if memo_source is not source:
        bindings = _python_module_bindings(root, source)
        _PY_MODULE_BINDINGS_MEMO[0] = (source, bindings)
    if _python_import_stays_bound(node, name, source, bindings):
        return None
    branches = _python_branches(node)
    same_path = [b for b in bindings.get(name, ())
                 if not any(branches.get(statement, block) != block
                            for statement, block in _python_branches(b).items())]
    if _python_import_stays_bound(node, name, source, {name: same_path}):
        return "branch"
    return "always"


def _import_python(
    node, source: bytes, file_nid: str, stem: str, edges: list, str_path: str,
    scope_stack: list[str] | None = None, scan_root: Path | None = None,
) -> None:
    t = node.type
    # _resolve_cached, not Path.resolve(): both of these are per-FILE constants
    # asked for once per import statement, and on Windows each one is an
    # nt._getfinalpathname walk -- 7,413 resolves, 8.5 s of a 384.5 s cold
    # in-process extraction of graphify's own source. Same per-run memo (keyed
    # by path plus cwd, cleared at the top of extract()) the symbol-resolution
    # passes use, and it raises exactly like Path.resolve().
    current_path = Path(str_path)
    try:
        current_path = _resolve_cached(current_path)
    except OSError:
        pass
    root = Path(scan_root) if scan_root is not None else current_path.parent
    try:
        root = _resolve_cached(root)
    except OSError:
        pass
    # Imports under `if TYPE_CHECKING:` never run, so they are stamped `type_only`
    # like TS `import type`: find_import_cycles skips them, the edge stays (#3159).
    type_only = _python_under_type_checking(node, source)
    if t == "import_statement":
        for child in node.children:
            if child.type in ("dotted_name", "aliased_import"):
                raw = _read_text(child, source)
                raw_module, _, raw_alias = raw.partition(" as ")
                module_name = raw_module.strip().lstrip(".")
                local_binding = raw_alias.strip() if raw_alias else module_name.split(".")[0]
                target_path = _resolve_python_module_path(
                    module_name, current_path, root, level=0
                )
                # Keep the target-file stamp even for a nested sys.path root so
                # incremental extraction can canonicalize imports whose target
                # is not in this batch. The corpus-wide ambiguity guard runs
                # before symbol resolution and clears this edge when another
                # scanned file claims the same absolute module name.
                if target_path is not None:
                    try:
                        if target_path.resolve() == current_path:
                            target_path = None
                    except OSError:
                        pass
                tgt_nid = (
                    _make_id(str(target_path))
                    if target_path is not None
                    else _make_id(module_name)
                )
                edge = {
                    "source": file_nid,
                    "target": tgt_nid,
                    "relation": "imports",
                    "context": "import",
                    "confidence": "EXTRACTED",
                    "source_file": str_path,
                    "source_location": f"L{node.start_point[0] + 1}",
                    "weight": 1.0,
                    "_python_import_module": module_name,
                    "_python_import_bindings": [(module_name, local_binding)],
                    "_python_import_module_binding": True,
                }
                if target_path is not None:
                    edge["target_file"] = str(target_path)
                if raw_alias:
                    # `import pkg.mod as alias` binds the local name `alias`, not
                    # `mod`'s own stem, to the module -- stash it so the cross-file
                    # member-call resolver can match `alias.func()` against this
                    # edge instead of dropping it (#2082).
                    edge["local_alias"] = raw_alias.strip()
                if type_only:
                    edge["type_only"] = True
                rebound = _python_import_rebound(node, local_binding, source)
                if rebound:
                    edge["_python_import_rebound"] = rebound
                edges.append(edge)
    elif t == "import_from_statement":
        module_node = node.child_by_field_name("module_name")
        if module_node:
            raw = _read_text(module_node, source)
            target_path: "Path | None" = None
            if raw.startswith("."):
                # Relative import - resolve to full path so IDs match file node IDs
                dots = len(raw) - len(raw.lstrip("."))
                module_name = raw.lstrip(".")
                target_path = _resolve_python_module_path(
                    module_name, current_path, root, level=dots
                )
                missing = False
                if target_path is None:
                    base = current_path.parent
                    for _ in range(dots - 1):
                        base = base.parent
                    rel = (module_name.replace(".", "/") + ".py") if module_name else "__init__.py"
                    target_path = base / rel
                    missing = not target_path.is_file()
                if missing:
                    # No file behind the import: minting the id from the
                    # attempted absolute path bakes the checkout location (and
                    # OS username) into the graph, and the root-relative id
                    # remap never rewrites it. Use the dotted module name
                    # relative to the scan root, the id an unresolved absolute
                    # import of the same module already gets.
                    tgt_nid = _make_id(_missing_relative_module_name(target_path, root, raw))
                else:
                    tgt_nid = _make_id(str(target_path))
            else:
                # Use the shared scan-root-aware resolver for absolute imports.
                # It stops at the corpus boundary and handles package roots the
                # same way as symbol resolution. A namespace package has no file
                # node of its own; the corpus pass will emit edges to any
                # imported submodules that exist on disk.
                target_path = _resolve_python_module_path(raw, current_path, root, level=0)
                if target_path is None and _resolve_python_namespace_dir(
                    raw, current_path, root, level=0
                ) is not None:
                    # Namespace packages have no file node for the named
                    # package, but their imported names can still bind to
                    # ambiguous submodules. Carry a private marker so the
                    # corpus-wide guard can suppress false symbol/call edges;
                    # it is removed before any graph resolver sees the edges.
                    edges.append({
                        "source": file_nid,
                        "target": "",
                        "relation": "_python_import_marker",
                        "source_file": str_path,
                        "_python_import_module": raw,
                        "_python_import_bindings": _python_import_bindings(node, source),
                        "_python_import_marker_only": True,
                    })
                    return
                if target_path is not None:
                    try:
                        if target_path.resolve() == current_path:
                            # Do not turn an import of the current file into a
                            # self-loop.
                            target_path = None
                    except OSError:
                        pass
                tgt_nid = _make_id(str(target_path)) if target_path is not None else _make_id(raw)
            edge = {
                "source": file_nid,
                "target": tgt_nid,
                "relation": "imports_from",
                "context": "import",
                "confidence": "EXTRACTED",
                "source_file": str_path,
                "source_location": f"L{node.start_point[0] + 1}",
                "weight": 1.0,
            }
            if not raw.startswith("."):
                edge["_python_import_module"] = raw
                edge["_python_import_bindings"] = _python_import_bindings(node, source)
            # Stamp the resolved target file (mirroring _import_js, #1814) so
            # the #2169 remap pass can canonicalize this edge's target on an
            # incremental run where the target file itself is not in the
            # batch — without it the target keeps an absolute-path-derived id
            # that matches no node in the merged graph and dangles (#2213).
            # Existence-gated: a speculative import of a nonexistent sibling
            # must stay dangling, exactly as before. The stamp is transient
            # and popped before graph.json ships.
            if target_path is not None:
                try:
                    if target_path.is_file():
                        edge["target_file"] = str(target_path)
                except OSError:
                    pass
            if type_only:
                edge["type_only"] = True
            edges.append(edge)
            # `from pkg import mod` / `from . import mod` can bind a submodule file
            # (`pkg/mod.py` or `pkg/mod/__init__.py`) even when `pkg/__init__.py`
            # is empty; emit an edge to the submodule so `mod.fn()` resolves.
            sub_dots = (len(raw) - len(raw.lstrip("."))) if raw.startswith(".") else 0
            sub_base = raw.lstrip(".") if sub_dots else raw
            for imported, local in _python_import_bindings(node, source):
                if imported == "*":
                    continue
                sub_name = f"{sub_base}.{imported}" if sub_base else imported
                sub_path = _resolve_python_module_path(
                    sub_name, current_path, root, level=sub_dots
                )
                if sub_path is None:
                    continue
                try:
                    if not sub_path.is_file() or sub_path.resolve() == current_path:
                        continue
                except OSError:
                    continue
                if target_path is not None and sub_path == target_path:
                    continue
                sub_edge = {
                    "source": file_nid,
                    "target": _make_id(str(sub_path)),
                    "relation": "imports_from",
                    "context": "import",
                    "confidence": "EXTRACTED",
                    "source_file": str_path,
                    "source_location": f"L{node.start_point[0] + 1}",
                    "weight": 1.0,
                    "target_file": str(sub_path),
                }
                if local != imported:
                    sub_edge["local_alias"] = local
                    rebound = _python_import_rebound(node, local, source)
                    if rebound:
                        sub_edge["_python_import_rebound"] = rebound
                if not raw.startswith("."):
                    sub_edge["_python_import_module"] = sub_name
                    sub_edge["_python_import_bindings"] = [(imported, local)]
                if type_only:
                    sub_edge["type_only"] = True
                edges.append(sub_edge)


def _import_js(node, source: bytes, file_nid: str, stem: str, edges: list, str_path: str, scope_stack: list[str] | None = None) -> None:
    is_reexport = node.type == "export_statement"
    # Only handle export_statement if it has a `from` clause (re-export).
    # Pure exports like `export const x = 1` or `export { localVar }` have no source module.
    if is_reexport:
        has_from = any(child.type == "from" or (_read_text(child, source) == "from") for child in node.children if child.type in ("from", "identifier"))
        if not has_from:
            return

    # `import type {...} from` / `export type {...} from` are erased by the
    # TypeScript compiler: no runtime emit, no module-graph edge. The
    # dependency is still real for "what references this type", so the edge is
    # stamped `type_only` rather than dropped, and Import Cycles excludes it
    # the way it already excludes deferred `import(...)` (#1241) - on the
    # reporter's corpus all 3 reported cycles closed only through these
    # (#3123). The grammar keeps `import type from './x'` (a default binding
    # NAMED type) distinct: there `type` sits inside the import_clause, not as
    # a bare keyword child of the statement. A mixed `import { type B, C }`
    # stays a runtime edge - C is a runtime import.
    is_type_only = any(
        child.type == "type" and not child.is_named for child in node.children
    )
    resolved_path: "Path | None" = None
    module_string = None
    for child in node.children:
        if child.type == "string":
            module_string = child
            break
        if child.type == "import_require_clause":
            # TS import-equals form: `import x = require("./m")`. The module
            # string sits inside the clause, not on the import_statement
            # itself, so the direct-child scan above never sees it.
            module_string = next(
                (sub for sub in child.children if sub.type == "string"), None
            )
            break
    if module_string is not None:
        raw = _read_text(module_string, source).strip("'\"` ")
        resolved = _resolve_js_import_target(raw, str_path)
        if resolved is not None:
            tgt_nid, resolved_path = resolved
            # `_resolve_js_import_path` returns the attempted path when no
            # local file exists. Static ES imports must treat that as unresolved
            # rather than minting a checkout-specific target ID (#2457).
            try:
                is_file = resolved_path is not None and resolved_path.is_file()
            except OSError:
                is_file = False
            if resolved_path is not None and not is_file:
                tgt_nid = _make_id("ref", raw)
                resolved_path = None
            edge = {
                "source": file_nid,
                "target": tgt_nid,
                "relation": "imports_from",
                "context": "re-export" if is_reexport else "import",
                "confidence": "EXTRACTED",
                "source_file": str_path,
                "source_location": f"L{node.start_point[0] + 1}",
                "weight": 1.0,
            }
            # Stamp the resolved target file so a same-basename cross-extension
            # sibling (foo.ts importing/re-exporting ./foo.mjs) keys its target salt
            # by the TARGET's file rather than the importer's. Both files collapse to
            # the base id `foo`; without this the salted lookup mis-points the target
            # back onto the importer's own variant, a phantom self-loop (#1814).
            if resolved_path is not None:
                edge["target_file"] = str(resolved_path)
            if is_type_only:
                edge["type_only"] = True
            edges.append(edge)

    # Emit symbol-level edges for named imports/re-exports from local/aliased files.
    # e.g. `import { Foo, type Bar } from './bar'` → file → Foo, file → Bar (EXTRACTED)
    # e.g. `export { Foo } from './bar'` → file → Foo (re_exports edge)
    # Uses the same _make_id(target_stem, name) key that _extract_generic emits when
    # defining the symbol, so these edges wire importers directly to existing symbol nodes.
    if resolved_path is not None:
        target_stem = _file_stem(resolved_path)
        line = node.start_point[0] + 1

        if is_reexport:
            # Handle: export { foo, bar } from './module'
            #         export { default as baz } from './module'
            for child in node.children:
                if child.type == "export_clause":
                    for spec in child.children:
                        if spec.type == "export_specifier":
                            # The exported name is the local name from the source module
                            name_node = spec.child_by_field_name("name")
                            if name_node:
                                sym = _read_text(name_node, source)
                                if sym == "default":
                                    continue  # skip default re-exports for ID matching
                                edges.append({
                                    **({"type_only": True} if is_type_only else {}),
                                    "source": file_nid,
                                    "target": _make_id(target_stem, sym),
                                    "relation": "re_exports",
                                    "context": "re-export",
                                    "confidence": "EXTRACTED",
                                    "source_file": str_path,
                                    "source_location": f"L{line}",
                                    "weight": 1.0,
                                    # Which file this symbol target was synthesized
                                    # from, so the id-remap post-pass can repoint a
                                    # target the candidates rewrite never learns —
                                    # a barrel defines no symbols (#1983). Transient,
                                    # stripped at build like the #1814 stamp.
                                    "target_file": str(resolved_path),
                                })
        else:
            # Handle: import { Foo, type Bar } from './bar'
            for child in node.children:
                if child.type == "import_clause":
                    for sub in child.children:
                        if sub.type == "named_imports":
                            for spec in sub.children:
                                if spec.type == "import_specifier":
                                    name_node = spec.child_by_field_name("name")
                                    if name_node:
                                        sym = _read_text(name_node, source)
                                        edges.append({
                                            "source": file_nid,
                                            "target": _make_id(target_stem, sym),
                                            "relation": "imports",
                                            "context": "import",
                                            "confidence": "EXTRACTED",
                                            "source_file": str_path,
                                            "source_location": f"L{line}",
                                            "weight": 1.0,
                                            # See the re_exports stamp above (#1983).
                                            "target_file": str(resolved_path),
                                        })


def _import_java(node, source: bytes, file_nid: str, stem: str, edges: list, str_path: str, scope_stack: list[str] | None = None) -> None:
    def _walk_scoped(n) -> str:
        parts: list[str] = []
        cur = n
        while cur:
            if cur.type == "scoped_identifier":
                name_node = cur.child_by_field_name("name")
                if name_node:
                    parts.append(_read_text(name_node, source))
                cur = cur.child_by_field_name("scope")
            elif cur.type == "identifier":
                parts.append(_read_text(cur, source))
                break
            else:
                break
        parts.reverse()
        return ".".join(parts)

    for child in node.children:
        if child.type in ("scoped_identifier", "identifier"):
            path_str = _walk_scoped(child)
            module_name = path_str.split(".")[-1].strip("*").strip(".") or (
                path_str.split(".")[-2] if len(path_str.split(".")) > 1 else path_str
            )
            if module_name:
                tgt_nid = _make_id(module_name)
                edges.append({
                    "source": file_nid,
                    "target": tgt_nid,
                    "relation": "imports",
                    "context": "import",
                    "confidence": "EXTRACTED",
                    "source_file": str_path,
                    "source_location": f"L{node.start_point[0] + 1}",
                    "weight": 1.0,
                })
            break


def _import_c(node, source: bytes, file_nid: str, stem: str, edges: list, str_path: str, scope_stack: list[str] | None = None) -> None:
    for child in node.children:
        if child.type in ("string_literal", "system_lib_string", "string"):
            raw = _read_text(child, source).strip('"<> ')
            # Quoted includes: try to resolve to a real file so the target ID
            # matches the node ID _extract_generic creates for that file.
            if child.type != "system_lib_string":
                resolved = _resolve_c_include_path(raw, str_path)
                if resolved is not None:
                    tgt_nid = _make_id(str(resolved))
                    parent = node.parent
                    unconditional = True
                    while parent is not None:
                        if parent.type.startswith("preproc_") and not _cpp_is_header_guard(parent, source):
                            unconditional = False
                        parent = parent.parent
                    edges.append({
                        "source": file_nid,
                        "target": tgt_nid,
                        "relation": "imports",
                        "context": "import",
                        "confidence": "EXTRACTED",
                        "source_file": str_path,
                        "source_location": f"L{node.start_point[0] + 1}",
                        "weight": 1.0,
                        # Stamp the resolved target, mirroring _import_python (#1814):
                        # without it, an include whose header lives outside this
                        # batch's paths keeps the raw absolute-path id no later pass
                        # ever learns to relativize (#2243).
                        "target_file": str(resolved),
                        "_cpp_include_proof": unconditional,
                    })
                    break
            module_name = raw.split("/")[-1].split(".")[0]
            if module_name:
                tgt_nid = _make_id(module_name)
                edge_dict = {
                    "source": file_nid,
                    "target": tgt_nid,
                    "relation": "imports",
                    "context": "import",
                    "confidence": "EXTRACTED",
                    "source_file": str_path,
                    "source_location": f"L{node.start_point[0] + 1}",
                    "weight": 1.0,
                }
                # Angle includes are tagged too (#5218): a directory-qualified
                # one (`<liba/Bus.h>`) can then resolve to a corpus header in
                # _resolve_c_include_edges, and an unresolved standard header
                # (`<functional>`) stays out of the bare-stem alias index.
                edge_dict["metadata"] = sanitize_metadata({
                    "raw_include": raw,
                    "include_kind": "quoted" if child.type != "system_lib_string" else "angle",
                })
                edges.append(edge_dict)
            break


def _import_csharp(node, source: bytes, file_nid: str, stem: str, edges: list, str_path: str, scope_stack: list[str] | None = None) -> None:
    text = _read_text(node, source).strip().rstrip(";")
    if text.startswith("global "):
        text = text[len("global "):].strip()
    if not text.startswith("using"):
        return
    body = text[len("using"):].strip()
    using_kind, alias, target_fqn = "namespace", None, body
    if body.startswith("static "):
        using_kind, target_fqn = "static", body[len("static "):].strip()
    elif "=" in body:
        lhs, rhs = body.split("=", 1)
        using_kind, alias, target_fqn = "alias", lhs.strip(), rhs.strip()
    if not target_fqn:
        return
    edges.append({
        "source": file_nid,
        "target": _make_id(target_fqn),
        "relation": "imports",
        "context": "import",
        "confidence": "EXTRACTED",
        "source_file": str_path,
        "source_location": f"L{node.start_point[0] + 1}",
        "weight": 1.0,
        "metadata": sanitize_metadata({k: v for k, v in
            {"using_kind": using_kind, "alias": alias, "target_fqn": target_fqn,
             "scope_kind": "namespace" if scope_stack else "file",
             "scope_id": scope_stack[-1] if scope_stack else None}.items() if v is not None}),
    })


def _import_kotlin(node, source: bytes, file_nid: str, stem: str, edges: list, str_path: str, scope_stack: list[str] | None = None) -> None:
    # Grammar 1.1.0 (PyPI tree_sitter_kotlin) emits an `import` node whose
    # children are the `import` keyword and a `qualified_identifier` (the dotted
    # path), optionally followed by `.` `*` (wildcard) or `as` + `identifier`
    # (alias). There is no `path` field. Older forks emit `import_header` with a
    # `path` field or a bare `identifier` child; keep those branches so the
    # extractor works across grammar generations (#2526, adapted from PR #2531
    # by @Mustaqeem66).
    path_node = node.child_by_field_name("path")
    if path_node is None:
        path_node = next(
            (c for c in node.children if c.type == "qualified_identifier"), None
        )
    if path_node is not None:
        raw = _read_text(path_node, source).strip()
    else:
        raw = next(
            (_read_text(c, source).strip() for c in node.children
             if c.type == "identifier"),
            "",
        )
    if not raw:
        return
    # Wildcard (`import a.b.*`): imports a whole package, not a symbol. The last
    # path segment is a PACKAGE name, so a symbol-level edge would dangle on (or
    # collide with) an unrelated node that happens to share the package's name.
    if raw.endswith(".*") or raw == "*" or any(c.type == "*" for c in node.children):
        return
    # Alias (`import a.b.C as D`): the alias is the identifier child after `as`.
    alias = None
    saw_as = False
    for child in node.children:
        if not saw_as:
            saw_as = child.type == "as"
        elif child.type in ("identifier", "simple_identifier"):
            alias = _read_text(child, source).strip() or None
            break
    module_name = raw.split(".")[-1].strip()
    if not module_name:
        return
    # Target is the bare last segment for now; _resolve_kotlin_import_targets
    # rewrites it to the real node id via the target_fqn stamped here, once the
    # per-file package index exists. Unresolved targets stay dangling like other
    # languages' external imports.
    edges.append({
        "source": file_nid,
        "target": _make_id(module_name),
        "relation": "imports",
        "context": "import",
        "confidence": "EXTRACTED",
        "source_file": str_path,
        "source_location": f"L{node.start_point[0] + 1}",
        "weight": 1.0,
        "metadata": sanitize_metadata({k: v for k, v in
            {"target_fqn": raw, "alias": alias}.items() if v is not None}),
    })


def _import_scala(node, source: bytes, file_nid: str, stem: str, edges: list, str_path: str, scope_stack: list[str] | None = None) -> None:
    for child in node.children:
        if child.type in ("stable_id", "identifier"):
            raw = _read_text(child, source)
            module_name = raw.split(".")[-1].strip("{} ")
            if module_name and module_name != "_":
                tgt_nid = _make_id(module_name)
                edges.append({
                    "source": file_nid,
                    "target": tgt_nid,
                    "relation": "imports",
                    "context": "import",
                    "confidence": "EXTRACTED",
                    "source_file": str_path,
                    "source_location": f"L{node.start_point[0] + 1}",
                    "weight": 1.0,
                })
            break


def _import_php(node, source: bytes, file_nid: str, stem: str, edges: list, str_path: str, scope_stack: list[str] | None = None) -> None:
    # `node` is a namespace_use_clause: `Client` or `Client as HttpClient`,
    # whose children are the qualified/bare name, then (if present) `as`
    # and the alias name, in that order. An aliased clause used to always
    # target the bare imported name ("Client"), ignoring the alias
    # entirely -- so two files importing the SAME external class under
    # DIFFERENT local aliases (a real pattern: disambiguating two
    # same-named classes from different namespaces) produced two
    # DIFFERENT stub targets for one class, and _resolve_php_type_references
    # (which resolves a stub via the file's own alias -> FQN map, keyed by
    # the alias when the import has one) could never find this one under
    # its bare-name-derived key, leaving the edge stuck on an unresolved,
    # never-repointed stub (#3421). The alias, when present, is also what
    # the rest of the file actually references (a parameter typed
    # `HttpClient`, not `Client`), so preferring it here keeps this edge's
    # target consistent with those reference edges too.
    saw_as = False
    module_name = None
    for child in node.children:
        if child.type == "as":
            saw_as = True
            continue
        if child.type in ("qualified_name", "name", "identifier"):
            bare = _read_text(child, source).split("\\")[-1].strip()
            if saw_as:
                module_name = bare
                break  # the alias name always comes last; nothing more to see
            if module_name is None:
                module_name = bare
    if module_name:
        tgt_nid = _make_id(module_name)
        edges.append({
            "source": file_nid,
            "target": tgt_nid,
            "relation": "imports",
            "context": "import",
            "confidence": "EXTRACTED",
            "source_file": str_path,
            "source_location": f"L{node.start_point[0] + 1}",
            "weight": 1.0,
        })


# ── C/C++ function name helpers ───────────────────────────────────────────────

def _get_c_func_name(node, source: bytes) -> str | None:
    """Recursively unwrap declarator to find the innermost identifier (C)."""
    if node.type == "identifier":
        return _read_text(node, source)
    decl = node.child_by_field_name("declarator")
    if decl:
        return _get_c_func_name(decl, source)
    for child in node.children:
        if child.type == "identifier":
            return _read_text(child, source)
    return None


# ── JS/TS extra walk for arrow functions ──────────────────────────────────────


# Node types whose value is a callable, for the JS/TS assignment / class-field
# / function-expression forms below. Older tree-sitter-javascript grammars
# label a function expression `function`; current ones use `function_expression`.


# ── TS extra walk for namespace / module declarations ─────────────────────────


# ── C# extra walk for namespace declarations ──────────────────────────────────


# ── Swift extra walk for enum cases ──────────────────────────────────────────


# ── Java extra walk for enum constants ───────────────────────────────────────


# ── Language configs ──────────────────────────────────────────────────────────

_PYTHON_CONFIG = LanguageConfig(
    ts_module="tree_sitter_python",
    class_types=frozenset({"class_definition"}),
    function_types=frozenset({"function_definition"}),
    import_types=frozenset({"import_statement", "import_from_statement"}),
    call_types=frozenset({"call"}),
    call_function_field="function",
    call_accessor_node_types=frozenset({"attribute"}),
    call_accessor_field="attribute",
    call_accessor_object_field="object",
    function_boundary_types=frozenset({"function_definition"}),
    import_handler=_import_python,
)

_JS_CONFIG = LanguageConfig(
    ts_module="tree_sitter_javascript",
    class_types=frozenset({"class_declaration"}),
    function_types=frozenset({"function_declaration", "generator_function_declaration", "method_definition"}),
    import_types=frozenset({"import_statement", "export_statement"}),
    call_types=frozenset({"call_expression", "new_expression", "jsx_opening_element", "jsx_self_closing_element"}),
    call_function_field="function",
    call_accessor_node_types=frozenset({"member_expression"}),
    call_accessor_field="property",
    call_accessor_object_field="object",
    # `function_expression` belongs here so UNTRACKED inline/nested expressions
    # reach walk_calls' existing closure handler, which already names the type
    # (`_JS_CLOSURE_TYPES`). Without it the gate never opens, so such an
    # expression's parameters and locals never fold into extra_locals for its
    # subtree and read as by-name references (#2241 family). A top-level
    # `const f = function (…) {}` is tracked via its declarator and was already
    # fine; the inline/nested forms are what this covers.
    function_boundary_types=frozenset({"function_declaration", "generator_function_declaration", "arrow_function", "method_definition", "function_expression", "generator_function"}),
    import_handler=_import_js,
)

_TS_CONFIG = LanguageConfig(
    ts_module="tree_sitter_typescript",
    ts_language_fn="language_typescript",
    class_types=frozenset({
        "class_declaration",
        "abstract_class_declaration",  # TS abstract class
        "interface_declaration",   # parity with Java/C#
        "enum_declaration",        # named enums
        "type_alias_declaration",  # named type aliases
    }),
    # `abstract_method_signature`: an abstract class's method is a contract
    # declaration exactly like an `interface`'s `method_signature` (already
    # captured) — a subclass must implement it. Without it the abstract method
    # was dropped, so the base of an `abstract class` sat in the graph with only
    # its concrete methods and no node for the overridden contract.
    function_types=frozenset({"function_declaration", "generator_function_declaration", "method_definition", "method_signature", "abstract_method_signature"}),
    import_types=frozenset({"import_statement", "export_statement"}),
    call_types=frozenset({"call_expression", "new_expression"}),
    call_function_field="function",
    call_accessor_node_types=frozenset({"member_expression"}),
    call_accessor_field="property",
    call_accessor_object_field="object",
    # `function_expression`: see the note on the JS config above.
    function_boundary_types=frozenset({"function_declaration", "generator_function_declaration", "arrow_function", "method_definition", "function_expression", "generator_function"}),
    import_handler=_import_js,
)

# .tsx files must use the TSX grammar (JSX-aware), not the plain TypeScript grammar.
# tree-sitter-typescript ships two languages: language_typescript (for .ts) and
# language_tsx (for .tsx). Parsing .tsx with language_typescript silently fails on
# JSX expressions, dropping any call_expression nested inside JSX (e.g. {fmtDate(x)}).
_TSX_CONFIG = LanguageConfig(
    ts_module="tree_sitter_typescript",
    ts_language_fn="language_tsx",
    class_types=_TS_CONFIG.class_types,
    function_types=_TS_CONFIG.function_types,
    import_types=_TS_CONFIG.import_types,
    # JSX component usage (`<Comp />`) renders Comp; extracted like a call.
    call_types=_TS_CONFIG.call_types | {"jsx_opening_element", "jsx_self_closing_element"},
    call_function_field=_TS_CONFIG.call_function_field,
    call_accessor_node_types=_TS_CONFIG.call_accessor_node_types,
    call_accessor_field=_TS_CONFIG.call_accessor_field,
    call_accessor_object_field=_TS_CONFIG.call_accessor_object_field,
    function_boundary_types=_TS_CONFIG.function_boundary_types,
    import_handler=_TS_CONFIG.import_handler,
)

_JAVA_CONFIG = LanguageConfig(
    ts_module="tree_sitter_java",
    # record_declaration shares class_declaration's name/body/interfaces fields,
    # so it becomes a first-class type node instead of an isolated file (#1373).
    # Enums and annotation declarations use the same name/body contract.
    class_types=frozenset({
        "class_declaration", "interface_declaration", "record_declaration",
        "enum_declaration", "annotation_type_declaration",
    }),
    function_types=frozenset({"method_declaration", "constructor_declaration"}),
    import_types=frozenset({"import_declaration"}),
    # object_creation_expression (`new Foo(...)`) is handled by a dedicated Java
    # branch in walk_calls below — its callee is in the `type` field, not `name`.
    call_types=frozenset({"method_invocation", "object_creation_expression"}),
    call_function_field="name",
    call_accessor_node_types=frozenset(),
    function_boundary_types=frozenset({"method_declaration", "constructor_declaration"}),
    import_handler=_import_java,
)

_GROOVY_CONFIG = LanguageConfig(
    ts_module="tree_sitter_groovy",
    # enum_declaration shares the name/body contract, so a Groovy enum becomes a
    # first-class type node with its constants (via _java_extra_walk) instead of
    # being dropped along with everything it declares (#Java enum parity).
    class_types=frozenset({"class_declaration", "interface_declaration", "enum_declaration"}),
    function_types=frozenset({"method_declaration", "constructor_declaration"}),
    import_types=frozenset({"import_declaration"}),
    call_types=frozenset({"method_invocation"}),
    call_function_field="name",
    call_accessor_node_types=frozenset(),
    function_boundary_types=frozenset({"method_declaration", "constructor_declaration"}),
    import_handler=_import_java,
)

_C_CONFIG = LanguageConfig(
    ts_module="tree_sitter_c",
    class_types=frozenset(),
    function_types=frozenset({"function_definition"}),
    import_types=frozenset({"preproc_include"}),
    call_types=frozenset({"call_expression"}),
    call_function_field="function",
    call_accessor_node_types=frozenset({"field_expression"}),
    call_accessor_field="field",
    function_boundary_types=frozenset({"function_definition"}),
    import_handler=_import_c,
    resolve_function_name_fn=_get_c_func_name,
)

_CPP_CONFIG = LanguageConfig(
    ts_module="tree_sitter_cpp",
    # enum_specifier is a class-like container: an `enum` / `enum class` owns a
    # set of enumerators. Its name and body sit on the same `name`/`body` fields
    # as struct_specifier (type_identifier + enumerator_list), so it gets a node
    # and a body walk; the enumerators are emitted by _cpp_extra_walk (the C++
    # parity of Java #1719 / Swift / Scala enums). union_specifier is likewise a
    # class-like container with the identical name/body fields (type_identifier +
    # field_declaration_list), so a `union { ... }` becomes a type node with its
    # data members instead of being dropped along with everything it declares.
    class_types=frozenset({
        "class_specifier", "struct_specifier", "enum_specifier", "union_specifier",
    }),
    function_types=frozenset({"function_definition"}),
    import_types=frozenset({"preproc_include"}),
    call_types=frozenset({"call_expression"}),
    call_function_field="function",
    call_accessor_node_types=frozenset({"field_expression", "qualified_identifier"}),
    call_accessor_field="field",
    function_boundary_types=frozenset({"function_definition"}),
    import_handler=_import_c,
    resolve_function_name_fn=_get_cpp_func_name,
)

def _ruby_sanitize_method_name(name: str) -> str:
    """Encode trailing Ruby method suffixes (!, ?, =) into safe node ID components (#3077)."""
    if not name:
        return name
    if name.endswith("!"):
        return f"{name[:-1]}_bang"
    if name.endswith("?"):
        return f"{name[:-1]}_pred"
    if name.endswith("="):
        return f"{name[:-1]}_eq"
    return name


_RUBY_CONFIG = LanguageConfig(
    ts_module="tree_sitter_ruby",
    # `module Foo` is a container node just like `class Foo` in tree-sitter's
    # Ruby grammar (name in a `constant` child, body in `body_statement`), so it
    # gets a node and its methods attach via `method` (#1640). Without it, plain
    # utility/`module_function` modules produced no node and their methods hung
    # off the file via `contains` with dot-less labels.
    class_types=frozenset({"class", "module"}),
    function_types=frozenset({"method", "singleton_method"}),
    import_types=frozenset(),
    call_types=frozenset({"call"}),
    call_function_field="method",
    call_accessor_node_types=frozenset(),
    name_fallback_child_types=("constant", "scope_resolution", "identifier"),
    body_fallback_child_types=("body_statement",),
    function_boundary_types=frozenset({"method", "singleton_method"}),
    sanitize_symbol_name_fn=_ruby_sanitize_method_name,
)

_CSHARP_CONFIG = LanguageConfig(
    ts_module="tree_sitter_c_sharp",
    class_types=frozenset({
        "class_declaration",
        "interface_declaration",
        "enum_declaration",
        "struct_declaration",
        "record_declaration",
        # A `delegate` is a named type. Without it the declaration was dropped,
        # yet in-file references to the delegate type (a `BinOp` field/parameter)
        # still ran through `ensure_named_node` and minted a *sourceless* stub —
        # a provenance violation (a real in-file type losing to a sourceless god
        # node). It has a `name` field and no body, so it emits a clean empty
        # type node that those references bind to.
        "delegate_declaration",
    }),
    function_types=frozenset({"method_declaration"}),
    import_types=frozenset({"using_directive"}),
    # `object_creation_expression` joins the invocation node so `new Foo(...)`
    # links the constructing method to Foo, the way Java has since #1373.
    call_types=frozenset({"invocation_expression", "object_creation_expression"}),
    call_function_field="function",
    call_accessor_node_types=frozenset({"member_access_expression"}),
    call_accessor_field="name",
    body_fallback_child_types=("declaration_list",),
    function_boundary_types=frozenset({"method_declaration"}),
    import_handler=_import_csharp,
)

_KOTLIN_CONFIG = LanguageConfig(
    # `type_alias` is `typealias ClickHandler = (Int) -> Unit`. Without it the
    # declaration was dropped, yet an in-file field/parameter typed as the alias
    # still resolved its name through `ensure_named_node` and minted a
    # *sourceless* stub — a real in-file type losing to a sourceless god node
    # (provenance). Scala and TypeScript already model type aliases as nodes; the
    # alias has an `identifier` name (covered by `name_fallback_child_types`) and
    # no body, so it emits a clean empty type node those references bind to.
    ts_module="tree_sitter_kotlin",
    class_types=frozenset({"class_declaration", "object_declaration", "type_alias"}),
    function_types=frozenset({"function_declaration"}),
    # Grammar 1.1.0 (PyPI tree_sitter_kotlin) names the import node `import`;
    # older forks use `import_header`. Accept both (#2526).
    import_types=frozenset({"import_header", "import"}),
    call_types=frozenset({"call_expression"}),
    call_function_field="",
    call_accessor_node_types=frozenset({"navigation_expression"}),
    call_accessor_field="",
    # Different tree-sitter-kotlin grammar versions name plain identifier
    # nodes differently: PyPI's `tree_sitter_kotlin` uses `identifier`,
    # older forks use `simple_identifier`. Accept both so the extractor
    # works across grammar generations.
    name_fallback_child_types=("simple_identifier", "identifier"),
    body_fallback_child_types=("function_body", "class_body", "enum_class_body"),
    function_boundary_types=frozenset({"function_declaration"}),
    import_handler=_import_kotlin,
)

_SCALA_CONFIG = LanguageConfig(
    ts_module="tree_sitter_scala",
    # traits are class-like containers with their own heritage (extends / with),
    # so they need a node and the heritage walk just like classes and objects.
    # Scala 3 `enum` is a class-like container too: it owns methods and a set of
    # cases, so it needs a node and a body walk like the others (its cases are
    # emitted by _scala_extra_walk, the parity of Java #1719 / Kotlin #1738).
    # A Scala 3 `given ... with` instance is a class-like container: its `def`s
    # belong to the given instance, not to file scope (where they leak and collide
    # with same-named trait methods, #4130). Its body is a `with_template_body`.
    class_types=frozenset({"class_definition", "object_definition", "trait_definition", "enum_definition", "given_definition"}),
    # `function_declaration` is a bodyless `def area: Double` — a deferred
    # (abstract) method. In a `trait` or `abstract class` it is the contract a
    # subclass must implement, exactly like Java/C#/TS abstract methods. Only
    # `function_definition` (a `def` WITH a body) was a function type, so every
    # abstract member was dropped: a pure-interface trait had no method nodes at
    # all, and a concrete method calling a deferred one had no target to link to.
    function_types=frozenset({"function_definition", "function_declaration"}),
    import_types=frozenset({"import_declaration"}),
    call_types=frozenset({"call_expression"}),
    call_function_field="",
    call_accessor_node_types=frozenset({"field_expression"}),
    call_accessor_field="field",
    name_fallback_child_types=("identifier",),
    # an enum wraps its members in `enum_body` rather than a `template_body`,
    # so the body walk needs it to reach the enum's methods and cases; a
    # `given ... with` instance wraps its members in a `with_template_body`.
    body_fallback_child_types=("template_body", "enum_body", "with_template_body"),
    function_boundary_types=frozenset({"function_definition"}),
    import_handler=_import_scala,
)

_PHP_CONFIG = LanguageConfig(
    ts_module="tree_sitter_php",
    ts_language_fn="language_php",
    # interfaces/enums/traits are class-like containers whose heritage
    # (extends/implements) and members must be captured, same as classes.
    class_types=frozenset({
        "class_declaration",
        "interface_declaration",
        "enum_declaration",
        "trait_declaration",
    }),
    function_types=frozenset({"function_definition", "method_declaration", "anonymous_function", "arrow_function"}),
    import_types=frozenset({"namespace_use_clause"}),
    # object_creation_expression joins the dispatch set so `new Foo(...)` links
    # the constructing method to Foo (engine has a dedicated PHP branch: the
    # class sits in a bare name/qualified_name child, not a field) - the PHP
    # twin of Java #1373 / C# #2997 (#3115).
    # nullsafe_member_call_expression is `$obj?->method()` (PHP 8.0): the same
    # object/name/arguments fields as `$obj->method()`, so the same branch.
    call_types=frozenset({"function_call_expression", "member_call_expression", "nullsafe_member_call_expression", "scoped_call_expression", "class_constant_access_expression", "object_creation_expression"}),
    static_prop_types=frozenset({"scoped_property_access_expression"}),
    helper_fn_names=frozenset({"config"}),
    container_bind_methods=frozenset({"bind", "singleton", "scoped", "instance"}),
    event_listener_properties=frozenset({"listen", "subscribe"}),
    call_function_field="function",
    call_accessor_node_types=frozenset({"member_call_expression"}),
    call_accessor_field="name",
    name_fallback_child_types=("name",),
    # enums wrap their members in an enum_declaration_list rather than a
    # declaration_list, so the body walk needs it to reach enum methods/cases.
    body_fallback_child_types=("declaration_list", "compound_statement", "enum_declaration_list"),
    function_boundary_types=frozenset({"function_definition", "method_declaration", "anonymous_function", "arrow_function"}),
    import_handler=_import_php,
)


def _import_lua(node, source: bytes, file_nid: str, stem: str, edges: list, str_path: str, scope_stack: list[str] | None = None) -> None:
    """Extract the module from a Lua ``require('module')`` call."""
    text = _read_text(node, source)
    import re
    m = re.search(r"""require\s*[\('"]\s*['"]?([^'")\s]+)""", text)
    if m:
        raw_module = m.group(1)
        if raw_module:
            tgt_nid = _resolve_lua_import_target(raw_module, str_path)
            if tgt_nid:
                edges.append({
                    "source": file_nid,
                    "target": tgt_nid,
                    "relation": "imports",
                    "context": "import",
                    "confidence": "EXTRACTED",
                    "confidence_score": 1.0,
                    "source_file": str_path,
                    "source_location": str(node.start_point[0] + 1),
                    "weight": 1.0,
                })


_LUA_CONFIG = LanguageConfig(
    ts_module="tree_sitter_lua",
    ts_language_fn="language",
    class_types=frozenset(),
    function_types=frozenset({"function_declaration"}),
    call_types=frozenset({"function_call"}),
    call_function_field="name",
    call_accessor_node_types=frozenset({"method_index_expression"}),
    # A colon call `obj:method()` parses as a method_index_expression whose callee
    # lives in the `method` field and whose receiver lives in the `table` field —
    # not the `name`/`object` fields the dot-access languages use (#3991).
    call_accessor_field="method",
    call_accessor_object_field="table",
    name_fallback_child_types=("identifier", "method_index_expression"),
    body_fallback_child_types=("block",),
    function_boundary_types=frozenset({"function_declaration"}),
    import_handler=_import_lua,
)


def _import_swift(node, source: bytes, file_nid: str, stem: str, edges: list, str_path: str, scope_stack: list[str] | None = None) -> list[tuple[str, str]]:
    """Emit module-level ``imports`` edges and report the imported modules.

    A Swift ``import CoreKit`` names a module, not a file path, so — unlike the
    file-resolving JS/TS handlers — there is no existing node for the edge to
    point at. The returned ``(id, label)`` pairs let the extractor materialize a
    ``type=module`` anchor node so the edge survives; without it ``build_from_json``
    prunes every Swift import edge as a dangling/external reference (#1327).
    """
    modules: list[tuple[str, str]] = []
    for child in node.children:
        if child.type == "identifier":
            raw = _read_text(child, source)
            tgt_nid = _make_id(raw)
            edges.append({
                "source": file_nid,
                "target": tgt_nid,
                "relation": "imports",
                "context": "import",
                "confidence": "EXTRACTED",
                "source_file": str_path,
                "source_location": f"L{node.start_point[0] + 1}",
                "weight": 1.0,
            })
            modules.append((tgt_nid, raw))
            break
    return modules


_SWIFT_CONFIG = LanguageConfig(
    ts_module="tree_sitter_swift",
    class_types=frozenset({"class_declaration", "protocol_declaration"}),
    # `protocol_function_declaration` is the body-less method requirement inside a
    # `protocol { ... }`; tree-sitter-swift gives it its own node type rather than
    # reusing `function_declaration`, so without it a protocol's method contract
    # is dropped and the protocol becomes an empty node.
    # `macro_declaration` is the Swift 5.9 `macro stringify(...) = #externalMacro(...)`
    # form (freestanding or attached). It has no `name` field — the name is a bare
    # `simple_identifier` child, already covered by `name_fallback_child_types` — so
    # without it the whole declaration (and its `#name` call sites) was dropped.
    function_types=frozenset({"function_declaration", "protocol_function_declaration", "init_declaration", "deinit_declaration", "subscript_declaration", "macro_declaration"}),
    import_types=frozenset({"import_declaration"}),
    # `macro_invocation` is a freestanding macro call `#stringify(...)`; it is not a
    # `call_expression`, so it needs its own callee branch in walk_calls.
    call_types=frozenset({"call_expression", "macro_invocation"}),
    call_function_field="",
    call_accessor_node_types=frozenset({"navigation_expression"}),
    call_accessor_field="",
    name_fallback_child_types=("simple_identifier", "type_identifier", "user_type"),
    body_fallback_child_types=("class_body", "protocol_body", "function_body", "enum_class_body"),
    function_boundary_types=frozenset({"function_declaration", "protocol_function_declaration", "init_declaration", "deinit_declaration", "subscript_declaration"}),
    import_handler=_import_swift,
)

# ── Ruby local type inference (for member-call resolution) ─────────────────────


# `Const = <factory>(...)` shapes that define a lightweight class named after the
# constant. tree-sitter parses each as an `assignment`, not a `class`, so the
# generic class branch never saw them (#1640).


# ── Generic extractor ─────────────────────────────────────────────────────────


# ── Python rationale extraction ───────────────────────────────────────────────

_RATIONALE_PREFIXES = ("# NOTE:", "# IMPORTANT:", "# HACK:", "# WHY:", "# RATIONALE:", "# TODO:", "# FIXME:")


def _shorten_rationale_label(text: str, width: int = 80) -> str:
    """Collapse whitespace and truncate ``text`` to ``width`` chars for a
    rationale node label, cutting on a word boundary rather than mid-word.
    Shared by the Python and JS/TS rationale extractors (#2206).

    ``textwrap.shorten`` collapses to just the placeholder when the first
    "word" alone exceeds ``width`` (e.g. a docstring/comment that opens with
    an unbroken URL) -- that would emit a content-free label, so fall back to
    a plain character truncation of the normalized text in that case.
    """
    # Redact BEFORE shortening: truncating first could cut a token mid-way and
    # leave an unredactable prefix in the label.
    text = redact_secrets(text)
    label = textwrap.shorten(text, width=width, placeholder="…")
    if label in ("", "…"):
        flat = " ".join(text.split())
        label = flat if len(flat) <= width else flat[: width - 1] + "…"
    return label


def _is_autogenerated_python(source: bytes) -> bool:
    """Return True if this Python file is auto-generated and its module docstring is noise.

    Covers: Alembic/Flask-Migrate revisions, Django migrations, protobuf/gRPC/OpenAPI stubs.
    Module docstrings in these files are change annotations or boilerplate, not rationale.
    """
    head = source[:2048].decode("utf-8", errors="replace")
    # Generic generated-file markers (protobuf, gRPC, OpenAPI codegen, etc.)
    if any(m in head for m in ("DO NOT EDIT", "@generated", "Generated by the protocol buffer")):
        return True
    # Alembic / Flask-Migrate revision files
    if (re.search(r"^revision\s*[:=]", head, re.MULTILINE)
            and "def upgrade(" in head
            and "down_revision" in head):
        return True
    # Django migrations
    if "class Migration(migrations.Migration)" in head and "operations" in head:
        return True
    return False


def _extract_python_rationale(path: Path, result: dict, parsed=None) -> None:
    """Post-pass: extract docstrings and rationale comments from Python source.
    Mutates result in-place by appending to result['nodes'] and result['edges'].

    ``parsed`` is the ``(source, tree)`` ``extract_python`` already has for this
    file; see ``engine.take_python_parse``. Without it this re-reads and
    re-parses the file, which made every .py in the corpus parse twice (6.6 s of
    a 102.6 s profiled extraction of graphify's own source, for 748 files).
    """
    if parsed is not None:
        source, tree = parsed
        root = tree.root_node
    else:
        try:
            import tree_sitter_python as tspython
            from tree_sitter import Language, Parser
            language = Language(tspython.language())
            parser = Parser(language)
            source = _read_source_bytes(path, warn=False)
            tree = parser.parse(source)
            root = tree.root_node
        except Exception:
            return

    # Extract dynamic sys.path modifications (#5253): sys.path.insert / sys.path.append
    sys_path_entries: list[str] = []
    for stmt in root.children:
        if stmt.type != "expression_statement":
            continue
        for child in stmt.children:
            if child.type == "call":
                fn = child.child_by_field_name("function")
                if fn and fn.type == "attribute":
                    attr = fn.child_by_field_name("attribute")
                    obj = fn.child_by_field_name("object")
                    if attr and obj and obj.type == "attribute":
                        sub_attr = obj.child_by_field_name("attribute")
                        sub_obj = obj.child_by_field_name("object")
                        if (
                            source[sub_obj.start_byte:sub_obj.end_byte] == b"sys"
                            and source[sub_attr.start_byte:sub_attr.end_byte] == b"path"
                            and source[attr.start_byte:attr.end_byte] in (b"insert", b"append")
                        ):
                            args = child.child_by_field_name("arguments")
                            if args:
                                for a in args.children:
                                    if a.type in ("string", "concatenated_string"):
                                        val = source[a.start_byte:a.end_byte].decode("utf-8", errors="replace")
                                        val = val.strip("\"'")
                                        if val:
                                            sys_path_entries.append(val)
    if sys_path_entries:
        result["_python_sys_path_entries"] = sys_path_entries

    stem = _file_stem(path)
    str_path = str(path)
    nodes = result["nodes"]
    edges = result["edges"]
    seen_ids = {n["id"] for n in nodes}
    file_nid = _make_id(str(path))

    def _get_docstring(body_node) -> tuple[str, int] | None:
        """A docstring is the first STATEMENT in a module/class/function body.

        A leading `comment` node — the shebang line essentially every
        executable script starts with, a coding-declaration or license
        header, or any ordinary comment — is not a statement: tree-sitter
        still parses it as a sibling child of the body, but Python's own
        docstring rule skips right over it. The old unconditional `break`
        after the first loop iteration stopped at that comment instead of
        looking past it, so a module docstring behind a shebang (or any
        leading comment) was silently never found (#3312).
        """
        if not body_node:
            return None
        for child in body_node.children:
            if child.type == "comment":
                continue
            if child.type == "expression_statement":
                for sub in child.children:
                    if sub.type in ("string", "concatenated_string"):
                        text = source[sub.start_byte:sub.end_byte].decode("utf-8", errors="replace")
                        text = text.strip("\"'").strip('"""').strip("'''").strip()
                        if len(text) > 20:
                            return text, child.start_point[0] + 1
            break
        return None

    def _add_rationale(text: str, line: int, parent_nid: str) -> None:
        # Normalize whitespace before truncating, not after: slicing raw text
        # first can land mid-word, leave a run of literal spaces where a
        # newline + indentation used to be, or end on a "." that turns into
        # an Obsidian "..md" filename once export.py appends the extension.
        label = _shorten_rationale_label(text)
        rid = _make_id(stem, "rationale", str(line))
        if rid not in seen_ids:
            seen_ids.add(rid)
            nodes.append({
                "id": rid,
                "label": label,
                "file_type": "rationale",
                "source_file": str_path,
                "source_location": f"L{line}",
            })
        edges.append({
            "source": rid,
            "target": parent_nid,
            "relation": "rationale_for",
            "confidence": "EXTRACTED",
            "source_file": str_path,
            "source_location": f"L{line}",
            "weight": 1.0,
        })

    # Module-level docstring — skip for auto-generated files (Alembic, Django
    # migrations, protobuf stubs, etc.) whose module docstrings are revision
    # annotations, not architectural rationale.
    if not _is_autogenerated_python(source):
        ds = _get_docstring(root)
        if ds:
            _add_rationale(ds[0], ds[1], file_nid)

    # Class and function docstrings
    def walk_docstrings(node, parent_nid: str) -> None:
        t = node.type
        if t == "class_definition":
            name_node = node.child_by_field_name("name")
            body = node.child_by_field_name("body")
            if name_node and body:
                class_name = source[name_node.start_byte:name_node.end_byte].decode("utf-8", errors="replace")
                nid = _make_id(parent_nid, class_name) if parent_nid != file_nid else _make_id(stem, class_name)
                ds = _get_docstring(body)
                if ds:
                    _add_rationale(ds[0], ds[1], nid)
                for child in body.children:
                    walk_docstrings(child, nid)
            return
        if t == "function_definition":
            name_node = node.child_by_field_name("name")
            body = node.child_by_field_name("body")
            if name_node and body:
                func_name = source[name_node.start_byte:name_node.end_byte].decode("utf-8", errors="replace")
                nid = _make_id(parent_nid, func_name) if parent_nid != file_nid else _make_id(stem, func_name)
                ds = _get_docstring(body)
                if ds:
                    _add_rationale(ds[0], ds[1], nid)
            return
        for child in node.children:
            walk_docstrings(child, parent_nid)

    walk_docstrings(root, file_nid)

    # Rationale comments (# NOTE:, # IMPORTANT:, etc.)
    source_text = source.decode("utf-8", errors="replace")
    for lineno, line_text in enumerate(source_text.splitlines(), start=1):
        stripped = line_text.strip()
        if any(stripped.startswith(p) for p in _RATIONALE_PREFIXES):
            _add_rationale(stripped, lineno, file_nid)


# ── TypeScript import type normalization (#3154) ──────────────────────────────
# tree-sitter-typescript misparses `import(...)` types used inside explicit call-
# expression type arguments (e.g. `f<typeof import("mod")>()` or
# `f<import("mod").Foo>()`) as binary comparison expressions (`<` and `>`).
# The trailing `();` generates an ERROR node, leaving an open `binary_expression`
# that absorbs subsequent declarations as anonymous `function_expression` or `class`
# expressions, silently dropping them from extraction. Normalizing `import(...)`
# within generic call type arguments `<...>(...)` to a valid type identifier of
# identical byte length keeps AST parsing clean while preserving source offsets.

_TS_IMPORT_CALL_RE = re.compile(
    rb"\bimport\s*\(\s*['\"][^'\"\r\n]+['\"]\s*\)"
)


def _ts_import_is_code(root: Any, start: int) -> bool:
    """Return whether an import-call match starts in executable source.

    Regex matching is only used to locate a literal specifier; comments,
    strings, regular expressions, and template text must never be fed into the
    structural masking pass.  A template substitution is executable again, so
    it is the one exception to the ``template_string`` guard.
    """
    node = root.descendant_for_byte_range(start, start + 1)
    if node is None:
        # A malformed tree can leave a byte range uncovered. Treat it as code
        # and let the structural pass decide whether it belongs to a type list;
        # never turn an uncertain lexical result into a crash.
        return True
    in_template_substitution = False
    while node is not None:
        if node.type == "comment" or node.type in ("string", "regex", "regex_pattern"):
            return False
        if node.type == "template_substitution":
            in_template_substitution = True
        elif node.type == "template_string" and not in_template_substitution:
            return False
        node = node.parent
    return True


def _ts_type_argument_ranges(root: Any, *, call_only: bool) -> list[tuple[int, int]]:
    """Collect byte ranges tree-sitter already parsed as type arguments."""
    ranges: list[tuple[int, int]] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "type_arguments":
            parent = node.parent
            if not call_only or (
                parent is not None and parent.type in ("call_expression", "new_expression")
            ):
                ranges.append((node.start_byte, node.end_byte))
        stack.extend(node.children)
    return ranges


# Sorted type-argument ranges prepared for lookup: (starts, spans, prefix_max_end).
# See _ts_build_range_index. A real alias, not a string: quoting the right-hand
# side would make this a `str` value, which type checkers reject as a type.
_TsRangeIndex = tuple[list[int], list[tuple[int, int]], list[int]]


def _ts_ranges_containing(
    ranges: _TsRangeIndex, offset: int
) -> list[tuple[int, int]]:
    """Return the ranges in ``ranges`` that contain ``offset``.

    Scanning the full range list for every match made
    :func:`_normalize_ts_import_types` O(matches x ranges); on a large monorepo
    file with thousands of generic calls and thousands of ``import(...)`` types
    that quadratic blowup pinned a worker at 100% CPU with no output and no file
    I/O, so extraction never finished (#3359).

    Every range containing ``offset`` must start at or before it, so binary-search
    to the last such start and walk left. A range that ends before ``offset`` is
    not itself a hit but must not stop the walk -- a closed sibling can sit inside
    an enclosing range that does contain ``offset``. The index's running maximum of
    ends (``prefix_max_end``) gives the correct stop: once no range at or before
    this position reaches past ``offset``, none of the remaining ones can.
    """
    starts, spans, prefix_max_end = ranges
    hits: list[tuple[int, int]] = []
    index = bisect_right(starts, offset) - 1
    while index >= 0 and prefix_max_end[index] > offset:
        start, end = spans[index]
        if end > offset:
            hits.append((start, end))
        index -= 1
    hits.reverse()
    return hits


def _ts_build_range_index(root: Any, *, call_only: bool) -> _TsRangeIndex:
    """Index :func:`_ts_type_argument_ranges` for :func:`_ts_ranges_containing`.

    Returns the ranges sorted by start, split into a bare ``starts`` list for
    :func:`bisect_right`, plus a prefix-maximum of ``end`` values so a lookup can
    tell when no earlier range can still reach a given offset.
    """
    spans = sorted(_ts_type_argument_ranges(root, call_only=call_only))
    starts = [start for start, _ in spans]
    prefix_max_end: list[int] = []
    running = -1
    for _, end in spans:
        running = max(running, end)
        prefix_max_end.append(running)
    return starts, spans, prefix_max_end


def _ts_error_nodes(root: Any) -> list[Any]:
    """Return parser error nodes without depending on a grammar's error name."""
    errors: list[Any] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "ERROR" or node.is_error:
            errors.append(node)
        stack.extend(node.children)
    return errors


def _ts_mask_candidate_is_malformed(
    original_root: Any,
    masked_range: tuple[int, int],
    errors: list[Any],
) -> bool:
    """Tell whether a masked generic is backed by an actual parse failure.

    A valid runtime comparison can have the same token shape as a generic call
    after the import is replaced (``a < import("x") > (a)``).  Tree-sitter
    exposes the opening ``<`` as a binary operator in the original tree for
    both forms, so the structural second pass alone cannot distinguish them.
    Only repair that ambiguity when the original parser has an error adjacent
    to the candidate's closing angle; that is the signature of the known
    ``import(...)``-type grammar failure.  Valid comparisons, including ones
    nested in another call's arguments, remain byte-for-byte untouched.
    """
    start, end = masked_range
    opener = original_root.descendant_for_byte_range(start, start + 1)
    if opener is None or opener.type != "<":
        # A grammar that already gives us a structural type_arguments node is
        # safe to normalize; no binary/comparison ambiguity is present.
        return True
    if opener.parent is None or opener.parent.type != "binary_expression":
        return True

    # A malformed generic's ERROR starts at the closing `>` (or at the call
    # punctuation immediately following it). Keep this window deliberately
    # narrow so an unrelated syntax error elsewhere cannot authorize masking a
    # valid runtime comparison.
    for error in errors:
        if error.start_byte <= end + 2 and error.end_byte >= end - 1:
            return True
    return False


_TS_EXPORT_TYPE_STAR_RE = re.compile(rb"\bexport\s+(type)\s*\*")


def _normalize_ts_export_type_star(source: bytes) -> bytes | None:
    """Rewrite ``export type * from "..."`` to a plain ``export * from "..."``.

    TS 5.0's type-only star re-export has no equivalent in tree-sitter-typescript
    0.23 (the latest release as of #3942): the grammar raises an ERROR on the
    ``type`` keyword in this position and the whole file is dropped, losing
    every symbol, not just the one statement. The construct is erased at
    compile time, the same as ``import type`` / ``export type { X }``, so the
    graph only needs the re-export edge, not the type-only distinction —
    blank out ``type`` (keeping every other byte and offset identical) so the
    grammar parses the ordinary, already-supported ``export * from "..."``
    form instead. Unlike ``import(...)``, this prefix is never ambiguous with
    a runtime expression, so no AST-based disambiguation pass is needed here.
    """
    matches = list(_TS_EXPORT_TYPE_STAR_RE.finditer(source))
    if not matches:
        return None
    masked = bytearray(source)
    for match in matches:
        start, end = match.span(1)
        masked[start:end] = b" " * (end - start)
    return bytes(masked)


def _normalize_ts_import_types(source: bytes, *, tsx: bool = False) -> bytes | None:
    """Rewrite only syntactic TypeScript ``import(...)`` type arguments.

    The first implementation of #3154 used a ``<...>`` regular expression.
    In semicolon-less code that expression could span two comparison
    operators, so a *runtime* dynamic import was blanked before parsing.  A
    temporary, byte-preserving mask lets tree-sitter identify the actual
    ``type_arguments`` node without asking it to parse the known-invalid
    ``import(...)`` call-site form.  We then rewrite only placeholders inside
    call/new-expression type arguments.  Keeping every replacement the same
    byte length preserves source offsets and line locations.
    """
    raw_matches = list(_TS_IMPORT_CALL_RE.finditer(source))
    if not raw_matches:
        return None

    # tree-sitter is already a required TypeScript dependency for extraction.
    # If it cannot be loaded here, leave the source untouched; the normal AST
    # path will report its own dependency/parser error rather than applying an
    # unsafe textual guess.
    try:
        import tree_sitter_typescript as ts_typescript
        from tree_sitter import Language, Parser

        language_factory = (
            ts_typescript.language_tsx if tsx else ts_typescript.language_typescript
        )
        parser = Parser(Language(language_factory()))
        original_root = parser.parse(source).root_node
    except Exception:
        return None

    matches = [
        match for match in raw_matches
        if _ts_import_is_code(original_root, match.start())
    ]
    if not matches:
        return None

    # If the original tree already has a type_arguments node around a match,
    # its syntax is parseable as written. This includes the grammar's deliberate
    # comparison-vs-generic ambiguity (`a < b, import("...") > (d)`); retaining
    # that source is essential because it is a runtime expression, not a type.
    original_type_ranges = _ts_build_range_index(original_root, call_only=False)
    matches = [
        match for match in matches
        if not _ts_ranges_containing(original_type_ranges, match.start())
    ]
    if not matches:
        return None

    def placeholder(match: "re.Match[bytes]") -> bytes:
        # Keep CR/LF bytes intact. The first byte becomes an ordinary type
        # identifier and the remaining bytes are padding, so every downstream
        # byte offset remains identical to the user's source.
        matched = match.group(0)
        return b"T" + re.sub(rb"[^\r\n]", b" ", matched[1:])

    masked = bytearray(source)
    for match in matches:
        masked[match.start():match.end()] = placeholder(match)

    root = parser.parse(bytes(masked)).root_node

    # Only call/new-expression type arguments need this workaround. Ordinary
    # type annotations already parse ``import(...)`` correctly and should keep
    # their native AST shape. A range from an outer call's type_arguments also
    # covers nested generic arguments.
    type_argument_ranges = _ts_build_range_index(root, call_only=True)
    errors = _ts_error_nodes(original_root)

    # `type_argument_ranges` is an index tuple, so test the spans it holds --
    # the tuple itself is always truthy.
    if not type_argument_ranges[1]:
        return None

    norm = bytearray(source)
    changed = False
    for match in matches:
        containing_ranges = _ts_ranges_containing(type_argument_ranges, match.start())
        if containing_ranges and any(
            _ts_mask_candidate_is_malformed(original_root, candidate, errors)
            for candidate in containing_ranges
        ):
            norm[match.start():match.end()] = placeholder(match)
            changed = True
    return bytes(norm) if changed else None


# ── Public API ────────────────────────────────────────────────────────────────

def extract_python(path: Path, *, root: Path | None = None) -> dict:
    """Extract classes, functions, and imports from a .py file via tree-sitter AST."""
    result = _extract_generic(path, _PYTHON_CONFIG, scan_root=root, preserve_call_sites=True)
    # Taken unconditionally: the slot must not outlive the call that filled it.
    parsed = take_python_parse(str(path))
    if "error" not in result:
        _extract_python_rationale(path, result, parsed)
    return result


_TS_TYPED_TAG_RE = re.compile(
    rb"(?<![A-Za-z0-9_$])(?P<tag>[A-Za-z_$][A-Za-z0-9_$]*)"
    rb"(?P<types><\s*\{[^{}]*\}\s*\[\s*\]\s*>)(?=\s*`)"
)
_TS_QUALIFIED_IMPORT_TYPE_RE = re.compile(
    rb"\bimport\s*\(\s*['\"][^'\"\r\n]+['\"]\s*\)\s*\."
    rb"(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)(?=\s*<)"
)


def _normalize_ts_tag_and_import_annotations(source: bytes, *, tsx: bool = False) -> bytes | None:
    """Repair two parser gaps without changing runtime expressions or byte offsets.

    Typed tagged templates can be parsed as comparisons or cause a syntax
    error. Import-qualified generic annotations can also hide later
    declarations. Mask only confirmed type syntax for extraction, preserving
    the original line and byte positions.
    """
    endings = list(_TS_TYPED_TAG_END_RE.finditer(source))
    tags = list(_TS_TYPED_TAG_RE.finditer(source))
    imports = list(_TS_QUALIFIED_IMPORT_TYPE_RE.finditer(source))
    if not endings and not tags and not imports:
        return None
    try:
        import tree_sitter_typescript as ts_typescript
        from tree_sitter import Language, Parser
        factory = ts_typescript.language_tsx if tsx else ts_typescript.language_typescript
        parser = Parser(Language(factory()))
        original = parser.parse(source).root_node
    except Exception:
        return None
    tagged_source = mask_ts_tag_type_arguments(source, parser, original, endings)

    # A missing token at the tagged template's backtick distinguishes the
    # grammar failure from a correctly parsed expression elsewhere in the file.
    missing = []
    stack = [original] if original.has_error and tags else []
    while stack:
        node = stack.pop()
        if node.is_missing:
            missing.append(node.start_byte)
        stack.extend(node.children)

    candidates = []
    for match in tags:
        start, end = match.span('types')
        backtick = source.find(b'`', end)
        if (backtick >= 0 and any(end <= pos <= backtick for pos in missing)
                and _ts_import_is_code(original, match.start('tag'))):
            candidates.append((start, end, match.start('tag'), 'tag'))
    if original.has_error:
        for match in imports:
            if _ts_import_is_code(original, match.start()):
                candidates.append((match.start(), match.start('name'), match.start('name'), 'annotation'))
    if not candidates:
        return tagged_source

    masked = bytearray(tagged_source or source)
    for start, end, _, _ in candidates:
        masked[start:end] = re.sub(rb'[^\r\n]', b' ', source[start:end])
    recovered = parser.parse(bytes(masked)).root_node
    accepted = []
    for start, end, anchor, kind in candidates:
        node = recovered.descendant_for_byte_range(anchor, anchor + 1)
        while node is not None:
            if kind == 'annotation' and node.type == 'type_annotation':
                accepted.append((start, end))
                break
            if kind == 'tag' and node.type == 'call_expression':
                arguments = node.child_by_field_name('arguments')
                if arguments is not None and arguments.type == 'template_string':
                    accepted.append((start, end))
                break
            node = node.parent
    if not accepted:
        return tagged_source
    result = bytearray(tagged_source or source)
    for start, end in accepted:
        result[start:end] = masked[start:end]
    return bytes(result)


def extract_js(path: Path) -> dict:
    """Extract classes, functions, arrow functions, and imports from a .js/.ts/.tsx/.mts/.cts file."""
    suffix = effective_suffix(path).lower()
    is_ts = suffix in (".ts", ".tsx", ".mts", ".cts")
    if suffix == ".tsx":
        config = _TSX_CONFIG
    elif suffix in (".ts", ".mts", ".cts"):
        config = _TS_CONFIG
    else:
        config = _JS_CONFIG
    source_override = None
    type_only_import_offsets: set[int] = set()
    try:
        source = _read_source_bytes(path)
        working = _normalize_js_split_from_clause(source) or source
        if is_ts:
            working = _normalize_ts_export_type_star(working) or working
            normalized = _normalize_ts_import_types(working, tsx=suffix == ".tsx")
            if normalized is not None:
                type_only_import_offsets.update(
                    match.start() for match in _TS_IMPORT_CALL_RE.finditer(working)
                    if normalized[match.start():match.start() + 6] != b'import'
                )
            working = normalized if normalized is not None else working
            before_annotations = working
            normalized = _normalize_ts_tag_and_import_annotations(
                before_annotations, tsx=suffix == ".tsx"
            )
            if normalized is not None:
                type_only_import_offsets.update(
                    match.start() for match in _TS_QUALIFIED_IMPORT_TYPE_RE.finditer(before_annotations)
                    if normalized[match.start():match.start() + 6] != b'import'
                )
            working = normalized if normalized is not None else working
        source_override = working if working is not source else None
    except OSError:
        pass
    result = _extract_generic(path, config, source_override=source_override)
    if "error" not in result:
        _extract_js_rationale(path, result)
        _rescue_js_dynamic_imports(path, result, type_only_import_offsets=type_only_import_offsets)
    return result


def _rescue_js_dynamic_imports(
    path: Path, result: dict, *, type_only_import_offsets: set[int] | None = None
) -> None:
    """Recover ``import('…')`` edges the AST pass does not emit for plain JS/TS.

    tree-sitter models ``await import('x')`` as a ``call_expression``, not an
    ``import_statement``, so the specifier only reaches the graph when
    ``walk_calls`` visits that call — which it never does at module scope
    (only function bodies are walked for calls). The Svelte/Astro/Vue
    extractors already patch the same gap by regex because their AST pass
    fails wholesale; plain ``.ts``/``.js`` was left out on the reasoning that
    its AST pass "works". It works for STATIC imports; dynamic ones outside a
    walked body fell through silently (#2575), and because they cluster under
    hub modules the loss compounds with ``affected`` traversal depth.

    Dedupe: a dynamic import the AST pass DID capture is already in the graph
    as an ``imports_from`` edge marked ``deferred`` (``_dynamic_import_js``).
    Re-emitting it here as a second ``dynamic_import`` edge would state the
    same fact twice, so a match whose resolved target already has a deferred
    edge FROM THIS FILE'S NODE is skipped. The source check matters: the AST
    pass anchors the edge on the enclosing function when the ``import()`` is
    written inside one, and that is a different fact from "this file depends on
    that module" — the only one file-level traversal can use (#2584).

    Regex false positives in comments/strings are the precedented trade of
    the Svelte/Vue rescues; a ``//``-prefix guard covers the common case.
    """
    try:
        import re as _re
        src = _read_source_text(path, warn=False)
        if not _re.search(r"(?<!\w)import\s*\(", src):  # cheap bail — most files have none
            return
        type_only_positions: set[int] = set()
        if effective_suffix(path).lower() in (".ts", ".tsx", ".mts", ".cts"):
            from tree_sitter import Language, Parser
            import tree_sitter_typescript as ts_typescript

            raw_source = _read_source_bytes(path, warn=False)
            factory = (ts_typescript.language_tsx if effective_suffix(path).lower() == ".tsx"
                       else ts_typescript.language_typescript)
            root = Parser(Language(factory())).parse(raw_source).root_node
            type_only_import_offsets = set(type_only_import_offsets or ())
            type_only_import_offsets.update(
                match.start() for match in _TS_IMPORT_CALL_RE.finditer(raw_source)
                if _js_import_is_type_only(
                    root.descendant_for_byte_range(match.start(), match.start() + 1)
                )
            )
        if type_only_import_offsets:
            # The AST uses UTF-8 bytes with original line endings, whereas the
            # rescue pass reads text with universal-newline translation. Map
            # offsets in one pass so CRLF, BOM and non-ASCII text stay aligned.
            raw_source = _read_source_bytes(path, warn=False)
            cursor = position = 0
            for offset in sorted(type_only_import_offsets):
                if offset < cursor or raw_source[offset:offset + 6] != b'import':
                    continue
                segment = raw_source[cursor:offset].decode('utf-8')
                position += len(segment.replace('\r\n', '\n').replace('\r', '\n'))
                type_only_positions.add(position)
                cursor = offset
        existing_ids = {n["id"] for n in result.get("nodes", [])}
        file_node_id = _make_id(str(path))
        aliases = _load_tsconfig_aliases(path.parent)
        base_url = _load_tsconfig_base_url(path.parent)
        deferred_ids: set[str] = set()
        deferred_files: set[str] = set()
        rescued_targets: set[str] = set()
        for e in result.get("edges", []):
            # Only a FILE-level deferred edge makes the rescue redundant (#2584).
            #
            # `_dynamic_import_js` emits `caller_nid -> target`, and `caller_nid` is this
            # file's node only when the `import()` sits at module scope. Written inside a
            # function it is that function's node — a different fact, at a granularity
            # `affected` does not walk. Matching on target alone treated the two as one and
            # skipped the rescue, so a dynamic import inside a function ended up with no
            # file-level edge at all. The reverse walk then reached the enclosing function
            # and stopped: the only edge pointing at it is `contains`, deliberately kept out
            # of DEFAULT_AFFECTED_RELATIONS.
            #
            # Measured on a ~700-file TS repo: `affected --depth 3` returned 39 of 49 truly
            # affected files (recall 0.80, precision 1.00) and deeper traversal did not help,
            # which is a dead end rather than a depth limit. It stayed hidden because the
            # usual case still resolves — when the next importer imports that exact symbol
            # by name there IS an edge into the function. Switch that importer to
            # `import * as ns` or a side-effect `import './dyn'` and the same graph goes
            # silent.
            if (e.get("deferred") and e.get("relation") == "imports_from"
                    and e.get("source") == file_node_id):
                deferred_ids.add(e.get("target"))
                tf = e.get("target_file")
                if tf:
                    try:
                        deferred_files.add(str(Path(tf).resolve()))
                    except OSError:
                        deferred_files.add(str(tf))
        # `(?<!\w)` so `fooimport('x')` and `_import('x')` do not match. The
        # backtick alternative mirrors _dynamic_import_js's template-string
        # handling: a literal `import(`./x`)` resolves, `${`-substituted ones
        # are excluded (no `$` in the class) as statically unresolvable.
        for m in _re.finditer(
            r"""(?<!\w)import\s*\(\s*(?:'([^'\n]+)'|"([^"\n]+)"|`([^`$\n]+)`)\s*\)""",
            src,
        ):
            # TypeScript import types are not executable import() calls.
            # Regex offsets are characters, while tree-sitter offsets are bytes.
            if m.start() in type_only_positions:
                continue
            raw = m.group(1) or m.group(2) or m.group(3)
            if not raw:
                continue
            line_start = src.rfind("\n", 0, m.start()) + 1
            if "//" in src[line_start:m.start()]:
                continue  # line-commented-out import
            resolution = _resolve_rescued_specifier(path, raw, aliases, base_url)
            if resolution is None:
                continue
            node_id, _stub_sf, resolved_file, _is_external = resolution
            # AST-captured already: same resolved target id, same resolved
            # on-disk file, or the engine's ref-namespaced external id.
            if node_id in deferred_ids or _make_id("ref", raw) in deferred_ids:
                continue
            if resolved_file is not None:
                try:
                    if str(resolved_file.resolve()) in deferred_files:
                        continue
                except OSError:
                    pass
            # One file depending on one module is one file-level fact, however many
            # call sites defer it. Pre-existing (two module-scope `import('./x')` in one
            # file already emitted two identical edges on v8), but #2584 routes every
            # in-function dynamic import through here too, which would turn an edge case
            # into the common one — a hub module deferred from eight functions of the same
            # file would carry eight identical arrows.
            emit_key = str(resolved_file.resolve()) if resolved_file is not None else raw
            if emit_key in rescued_targets:
                continue
            rescued_targets.add(emit_key)
            _emit_rescued_import(
                result, existing_ids, file_node_id, path, raw,
                "dynamic_import", aliases, base_url,
            )
    except Exception:
        pass


# ── JS/TS rationale + doc-reference extraction ────────────────────────────────
#
# Parity with _extract_python_rationale: Python files get rationale nodes from
# docstrings and `# NOTE:`-style comments, but JS/TS comments were discarded
# entirely. That silently drops two high-value signals in mixed corpora:
#   1. rationale comments (`// NOTE:`, `// WHY:`, ...) — same as Python;
#   2. architecture-decision references (`ADR-0011`, `RFC 793`) that teams
#      conventionally cite in file/function headers. These are the natural
#      join points between code and design docs in the same graph — without
#      them, code<->ADR edges never form even when the code cites the ADR.

_JS_RATIONALE_PREFIXES = (
    "// NOTE:", "// IMPORTANT:", "// HACK:", "// WHY:", "// RATIONALE:",
    "// TODO:", "// FIXME:",
    "* NOTE:", "* IMPORTANT:", "* HACK:", "* WHY:", "* RATIONALE:",
    "* TODO:", "* FIXME:",
)

# Doc-reference tokens worth first-classing as graph nodes. Deliberately
# conservative: ADR-NNNN (Architecture Decision Records, any zero padding)
# and RFC NNNN / RFC-NNNN.
_JS_DOC_REF_RE = re.compile(r"\b(ADR[- ]?\d{1,5}|RFC[- ]?\d{1,5})\b", re.IGNORECASE)

# Only look for doc references inside comments, not string literals or code.
_JS_COMMENT_LINE_RE = re.compile(r"^\s*(//|/\*|\*)")


def _extract_js_rationale(path: Path, result: dict) -> None:
    """Post-pass: extract rationale comments and doc references from JS/TS source.
    Mutates result in-place by appending to result['nodes'] and result['edges'].
    """
    try:
        source_text = _read_source_text(path, warn=False)
    except Exception:
        return

    stem = _file_stem(path)
    str_path = str(path)
    nodes = result["nodes"]
    edges = result["edges"]
    seen_ids = {n["id"] for n in nodes}
    file_nid = _make_id(str(path))
    seen_doc_refs: set[str] = set()

    def _add_rationale(text: str, line: int) -> None:
        # Normalize whitespace before truncating, not after: slicing raw text
        # first can land mid-word, leave a run of literal spaces where a
        # newline + indentation used to be, or end on a "." that turns into
        # an Obsidian "..md" filename once export.py appends the extension.
        label = _shorten_rationale_label(text)
        rid = _make_id(stem, "rationale", str(line))
        if rid not in seen_ids:
            seen_ids.add(rid)
            nodes.append({
                "id": rid,
                "label": label,
                "file_type": "rationale",
                "source_file": str_path,
                "source_location": f"L{line}",
            })
        edges.append({
            "source": rid,
            "target": file_nid,
            "relation": "rationale_for",
            "confidence": "EXTRACTED",
            "source_file": str_path,
            "source_location": f"L{line}",
            "weight": 1.0,
        })

    def _add_doc_ref(token: str, line: int) -> None:
        # Normalize "adr 11" / "ADR-0011" spellings to a canonical "ADR-0011"
        # style label so references to the same document collapse to one node.
        kind, num = re.match(r"([A-Za-z]+)[- ]?(\d+)", token).groups()
        kind = kind.upper()
        label = f"{kind}-{num.zfill(4)}" if kind == "ADR" else f"{kind}-{num}"
        if label in seen_doc_refs:
            return
        seen_doc_refs.add(label)
        rid = _make_id("docref", label)
        if rid not in seen_ids:
            seen_ids.add(rid)
            nodes.append({
                "id": rid,
                "label": label,
                "file_type": "doc_ref",
                "source_file": str_path,
                "source_location": f"L{line}",
            })
        edges.append({
            "source": file_nid,
            "target": rid,
            "relation": "cites",
            "confidence": "EXTRACTED",
            "source_file": str_path,
            "source_location": f"L{line}",
            "weight": 1.0,
        })

    for lineno, line_text in enumerate(source_text.splitlines(), start=1):
        stripped = line_text.strip()
        if any(stripped.startswith(p) for p in _JS_RATIONALE_PREFIXES):
            _add_rationale(stripped.lstrip("/* "), lineno)
        if _JS_COMMENT_LINE_RE.match(line_text):
            for m in _JS_DOC_REF_RE.finditer(stripped):
                _add_doc_ref(m.group(1), lineno)


def _resolve_rescued_specifier(
    path: Path,
    raw: str,
    aliases,
    base_url,
) -> "tuple[str, str, Path | None, bool] | None":
    """Resolve a regex-rescued import specifier the way ``_import_js`` does.

    Returns ``(node_id, stub_source_file, resolved_file, is_external)`` — ``resolved_file``
    is the target as a real on-disk file, or None when the specifier is
    external or dangling. Returns None when no target can be minted at all
    (empty bare-import segment). Split out of :func:`_emit_rescued_import` so
    :func:`_rescue_js_dynamic_imports` can resolve a match FIRST and skip
    specifiers the AST pass already emitted, without duplicating the
    resolution rules.
    """
    if raw.startswith("."):
        # Strip ?query / #fragment before resolving, as bundlers do and as the
        # static-import path already does (#4860). Without this a cache-busting
        # `import('./app.js?v=1')` misses on disk and mints a phantom stub whose
        # id collides with the real `app.js` file node (#5906).
        specifier = raw.split("#", 1)[0].split("?", 1)[0]
        resolved = _resolve_js_module_path(
            Path(os.path.normpath(path.parent / specifier))
        )
        resolved_file = resolved if resolved is not None and resolved.is_file() else None
        return _make_id(str(resolved)), str(resolved), resolved_file, False
    # Check tsconfig.json path aliases (e.g. "$lib/" -> "src/lib/",
    # "@/" -> "src/") before treating as external. Mirrors _import_js
    # logic so alias imports resolve to the same file node IDs the
    # extractor creates (#701).
    resolved_alias = _resolve_tsconfig_alias(raw, aliases, base_url=base_url)
    if resolved_alias is not None:
        resolved_alias = _resolve_js_module_path(resolved_alias)
        resolved_file = (resolved_alias if resolved_alias is not None
                         and resolved_alias.is_file() else None)
        return _make_id(str(resolved_alias)), str(resolved_alias), resolved_file, False
    # Unmapped `@/` project-root convention fallback (#3357).
    if raw.startswith("@/"):
        resolved_unmapped = _resolve_js_module_path(raw, path.parent)
        if resolved_unmapped is not None and resolved_unmapped.is_file():
            return _make_id(str(resolved_unmapped)), str(resolved_unmapped), resolved_unmapped, False
    # Bare/scoped import (node_modules) - anchor to the PACKAGE, not the path
    # leaf: `lodash/fp/map` is a dependency on `lodash`, and `@a/utils` and
    # `@b/utils` are different packages that share a leaf.
    parts = raw.split("/")
    module_name = "/".join(parts[:2]) if raw.startswith("@") and len(parts) >= 2 else parts[0]
    if not module_name:
        return None
    return _make_id(module_name), module_name, None, True


def _emit_rescued_import(
    result: dict,
    existing_ids: set,
    file_node_id: str,
    path: Path,
    raw: str,
    relation: str,
    aliases,
    base_url,
) -> None:
    """Shared edge/stub emit for the Svelte/Astro/Vue regex-rescue import passes.

    Resolves the specifier the same way ``_import_js`` does — relative paths and
    tsconfig aliases both go through :func:`_resolve_js_module_path` so
    extensionless specifiers probe real on-disk extensions (``../lib/content``
    -> ``content.ts``) instead of a naive ``.js``->``.ts`` suffix swap.

    When the resolved target is a real file on disk, mirror ``_import_js``:
    emit ONLY the edge, stamped with ``target_file``, and mint no stub node.
    The #2169 canonicalization loop in :func:`extract` reads the stamp and
    repoints the edge at the real file node's canonical id. Minting a stub
    here would carry an absolute-path-derived id when the input path is
    absolute — a ghost node (e.g. ``private_tmp_..._src_lib_content``)
    duplicating the real ``src_lib_content`` node and clobbering its label on
    dedupe (#2195). Stub nodes are still minted for unresolved specifiers
    (externals, not-yet-created files) so prior behavior is preserved.
    """
    resolution = _resolve_rescued_specifier(path, raw, aliases, base_url)
    if resolution is None:
        return
    node_id, stub_source_file, resolved_file, is_external = resolution
    edge = {
        "source": file_node_id, "target": node_id,
        "relation": relation, "confidence": "EXTRACTED",
        "source_file": str(path),
    }
    if resolved_file is not None:
        # Real file on disk: edge only (no stub node), stamped so the #2169
        # canonicalization pass repoints it at the real node (#2195).
        edge["target_file"] = str(resolved_file)
        result.setdefault("edges", []).append(edge)
        return
    if node_id in existing_ids:
        # Edge target already a real node - just add the edge, don't add a node.
        result.setdefault("edges", []).append(edge)
        return
    stub: dict = {
        "id": node_id, "label": raw,
        "file_type": "code", "source_file": stub_source_file,
        "confidence": "EXTRACTED",
    }
    if is_external:
        # A bare/scoped specifier names a MODULE, not a path: the same package
        # imported from N files is one node, and it is the same package a
        # manifest in the corpus declares under that name. Mark it the way Swift
        # module anchors are marked (#1327) — `file_type=code` keeps build.py
        # validation happy, `type=module` exempts it from id-disambiguation — so
        # it collapses with that declaration instead of being salted apart from
        # it. Without this the salt renames the node and every importing edge is
        # left on the dead id, so a declared dependency silently loses all of its
        # inbound edges while an undeclared one keeps them (#3084).
        stub["type"] = "module"
        # For an external, `stub_source_file` is the package name (see
        # _resolve_rescued_specifier) — and the node IS that package, so name it
        # that way. `lodash/fp/map` and `lodash/debounce` are one `lodash` node,
        # and neither subpath should end up titling it.
        stub["label"] = stub_source_file
    result.setdefault("nodes", []).append(stub)
    result.setdefault("edges", []).append(edge)
    existing_ids.add(node_id)


def extract_svelte(path: Path) -> dict:
    """Extract imports and symbols from .svelte files: script-block AST + template regex fallback.

    The AST pass parses only the ``<script>`` bodies, blanking the markup and
    style regions so line numbers still line up — the same masking
    :func:`extract_vue` and :func:`extract_astro` use. Feeding the whole file to
    the JS grammar made the template a top-level ERROR at line 1, so every
    ``.svelte`` file was flagged as a syntax error and no symbol inside
    ``<script>`` (functions, classes, runes) was ever reached; only imports
    survived, via the regex rescue below (#3928).

    The grammar follows the first block's declared ``lang`` (``js``/``jsx``→JS,
    ``ts`` or unset→TS, a superset of JS), matching Svelte's own default. Both
    ``<script>`` and ``<script module>`` / ``<script context="module">`` blocks
    are parsed. A ``<script>`` carrying a non-JS ``type`` (``application/ld+json``
    and the like) is masked out rather than parsed as code.

    Svelte template syntax like {#await import('./X.svelte')} lives in the markup
    layer and is invisible to the JS parser, so a regex pass covers those
    dynamic imports.
    """
    try:
        src = _read_source_text(path)
    except OSError as e:
        return {"nodes": [], "edges": [], "error": str(e)}

    masked, lang = _svelte_mask_non_script(src)
    config = _JS_CONFIG if lang in ("js", "jsx") else _TS_CONFIG
    masked_bytes = masked.encode("utf-8")
    if config is _TS_CONFIG:
        masked_bytes = _normalize_ts_import_types(masked_bytes) or masked_bytes

    result = _extract_generic(path, config, source_override=masked_bytes)
    try:
        import re as _re
        existing_ids = {n["id"] for n in result.get("nodes", [])}
        # Source file node ID must match the one _extract_generic creates:
        # _make_id(str(path)) - single arg, no stem prefix. Otherwise the source
        # endpoint is a phantom node and build_from_json drops the edge (#701).
        file_node_id = _make_id(str(path))
        aliases = _load_tsconfig_aliases(path.parent)
        base_url = _load_tsconfig_base_url(path.parent)
        for m in _re.finditer(r"""import\(\s*['"]([^'"]+)['"]\s*\)""", src):
            raw = m.group(1)
            if not raw:
                continue
            # Resolution + emit shared with the static pass below: relative
            # paths and tsconfig aliases probe real on-disk extensions (#716,
            # #701), and a target that IS a real file emits an edge stamped
            # with target_file instead of an absolute-id ghost stub (#2195).
            _emit_rescued_import(
                result, existing_ids, file_node_id, path, raw,
                "dynamic_import", aliases, base_url,
            )
        # Static imports inside <script> blocks (#713). The masked AST pass now
        # reaches these import_statement nodes itself, so this is a fallback for
        # a script body the grammar still cannot parse. An import both passes
        # resolve yields the same (source, target, relation) edge twice, which
        # build.dedupe_edges collapses — same as the Astro path (#3902).
        script_re = _re.compile(
            r"<script\b[^>]*>([\s\S]*?)</script\s*>", _re.IGNORECASE
        )
        static_import_re = _re.compile(
            r"""import\s+(?:[^'"`;]+?\s+from\s+)?['"]([^'"]+)['"]"""
        )
        for script_match in script_re.finditer(src):
            script_body = script_match.group(1)
            for m in static_import_re.finditer(script_body):
                raw = m.group(1)
                if not raw:
                    continue
                _emit_rescued_import(
                    result, existing_ids, file_node_id, path, raw,
                    "imports_from", aliases, base_url,
                )
    except Exception:
        pass
    return result


_ASTRO_FRONTMATTER_RE = re.compile(r"\A\s*---[^\S\r\n]*\r?\n([\s\S]*?)\r?\n---")
_ASTRO_SCRIPT_RE = _HTML_SCRIPT_TAG_RE
_ASTRO_NON_JS_TYPE_RE = _NON_JS_SCRIPT_TYPE_RE


def _astro_mask_non_script(src: str) -> str:
    """Blank everything in a ``.astro`` file except frontmatter and JS ``<script>`` bodies.

    Every character outside those regions becomes a space (``\\r``/``\\n`` are kept),
    so AST locations match the original file. Scripts with a non-JS ``type``
    (``application/ld+json`` and the like) are blanked too: their bodies are not
    statements and would only add parse errors.
    """
    keep: list[tuple[int, int]] = []
    fm = _ASTRO_FRONTMATTER_RE.match(src)
    if fm:
        keep.append((fm.start(1), fm.end(1)))
    for m in _ASTRO_SCRIPT_RE.finditer(src, fm.end() if fm else 0):
        if not _ASTRO_NON_JS_TYPE_RE.search(m.group(1)):
            keep.append((m.start(2), m.end(2)))
    chars = [c if c in "\r\n" else " " for c in src]
    for start, end in keep:
        chars[start:end] = src[start:end]
        # End a trailing // comment before terminating the statement, as in
        # the Svelte masker. U+2028 keeps source line numbers unchanged; its
        # three UTF-8 bytes replace three ASCII bytes from the closing tag.
        # Frontmatter ends at a preserved newline and needs no terminator.
        if end < len(chars) and chars[end] == " ":
            chars[end:end + 4] = ["\u2028", ";", "", ""]
    return "".join(chars)


def extract_astro(path: Path) -> dict:
    """Extract imports from .astro files: frontmatter (TS) + template regex fallback.

    Astro files start with a ``---\\n...\\n---`` frontmatter block of TypeScript
    setup code (where almost all imports live), followed by an HTML-with-expressions
    template body, and optionally ``<script>`` blocks for client-side JS. Tree-sitter
    only sees the file usefully through the frontmatter — feeding the whole file to
    the JS parser produces a top-level ERROR node because the template is not valid
    JS, so ``import_statement`` nodes are never reached and static imports are
    silently dropped (#850). Mirrors :func:`extract_svelte` — same regex-rescue
    approach, scanning the frontmatter block and any client-side ``<script>`` blocks
    for static and dynamic imports.

    The AST pass parses only the frontmatter and JS ``<script>`` bodies with the TS
    grammar (Astro's default), blanking everything else so line numbers still
    line up — the same masking as :func:`_vue_mask_non_script`. Parsing the whole
    file flagged every template as a syntax error and dropped frontmatter symbols.
    """
    try:
        src = _read_source_text(path)
    except OSError:
        return {"nodes": [], "edges": []}
    masked = _astro_mask_non_script(src).encode("utf-8")
    masked = _normalize_ts_import_types(masked) or masked
    result = _extract_generic(path, _TS_CONFIG, source_override=masked)
    try:
        import re as _re
        src = _read_source_text(path, warn=False)
        existing_ids = {n["id"] for n in result.get("nodes", [])}
        file_node_id = _make_id(str(path))
        aliases = _load_tsconfig_aliases(path.parent)
        base_url = _load_tsconfig_base_url(path.parent)
        # Dynamic imports anywhere in the file: `import('./X.astro')` is legal in
        # frontmatter setup code and inside expression slots.
        for m in _re.finditer(r"""import\(\s*['"]([^'"]+)['"]\s*\)""", src):
            raw = m.group(1)
            if not raw:
                continue
            _emit_rescued_import(
                result, existing_ids, file_node_id, path, raw,
                "dynamic_import", aliases, base_url,
            )
        # Static imports: scan the `---...---` frontmatter at the file head plus any
        # client-side <script> blocks. Both are TS/JS regions but live inside a file
        # the JS tree-sitter parser cannot validate as a whole.
        frontmatter_re = _re.compile(
            r"\A\s*---\s*\r?\n([\s\S]*?)\r?\n---\s*(?:\r?\n|\Z)"
        )
        script_re = _re.compile(
            r"<script\b[^>]*>([\s\S]*?)</script\s*>", _re.IGNORECASE
        )
        static_import_re = _re.compile(
            r"""import\s+(?:[^'"`;]+?\s+from\s+)?['"]([^'"]+)['"]"""
        )
        regions: list[str] = []
        fm = frontmatter_re.search(src)
        if fm:
            regions.append(fm.group(1))
        for script_match in script_re.finditer(src):
            regions.append(script_match.group(1))
        for region in regions:
            for m in static_import_re.finditer(region):
                raw = m.group(1)
                if not raw:
                    continue
                _emit_rescued_import(
                    result, existing_ids, file_node_id, path, raw,
                    "imports_from", aliases, base_url,
                )
    except Exception:
        pass
    return result


# EJS spells a tag `<%` (code), `<%_` (code, whitespace-slurp), `<%=`/`<%-`
# (escaped/unescaped output) or `<%#` (comment); `<%%` is an escaped literal
# `<%`. Only the code bodies and inline `<script>` bodies are JS statements a
# grammar can read — markup and output expressions are not, so a `.ejs` file fed
# whole to the JS grammar is one top-level ERROR that loses every symbol (the
# `.svelte` lesson of #3928).
_EJS_SCRIPT_TAG_RE = _HTML_SCRIPT_TAG_RE
_EJS_INCLUDE_RE = re.compile(
    r"""<%(?:_|[-=])?\s*include\s*\(\s*['"]([^'"]+)['"]"""
)


def _ejs_mask_non_script(src: str) -> str:
    """Blank an EJS template down to the JavaScript a parser can read.

    Keeps the bodies of code tags (``<% %>`` / ``<%_ %>``) and of JS ``<script>``
    blocks; markup, ``<%# %>`` comments and ``<%= %>``/``<%- %>`` output
    expressions become spaces, with ``\\r``/``\\n`` preserved so AST line
    numbers and byte offsets still match the original file. An output tag inside
    a ``<script>`` body is replaced by a length-preserving ``0`` so the
    surrounding statement still parses (``const x = <%- data %>;``).
    """
    n = len(src)
    keep = bytearray(n)        # 1 where the character is JS we want to parse
    neutralize = bytearray(n)  # 1 inside an output tag that sits in kept JS

    for m in _EJS_SCRIPT_TAG_RE.finditer(src):
        if _NON_JS_SCRIPT_TYPE_RE.search(m.group(1)):
            continue
        for p in range(m.start(2), m.end(2)):
            keep[p] = 1

    i = 0
    while True:
        j = src.find("<%", i)
        if j < 0:
            break
        if j + 2 < n and src[j + 2] == "%":  # `<%%` — a literal `<%`
            for p in range(j, min(j + 3, n)):
                keep[p] = 0
            i = j + 3
            continue
        marker = src[j + 2] if j + 2 < n else ""
        close = src.find("%>", j + 2)
        if close < 0:
            break
        # The `<%` … `%>` delimiters are never JS, even inside a <script> body.
        for p in (j, j + 1, close, close + 1):
            if p < n:
                keep[p] = 0
        if marker in ("=", "-"):
            for p in range(j + 2, close):
                if keep[p]:
                    neutralize[p] = 1
        elif marker == "#":
            for p in range(j, close + 2):
                keep[p] = 0
        else:
            # Code tag (`<%` or `<%_`): its body is real JS.
            body_start = j + 3 if marker == "_" else j + 2
            if marker == "_":
                keep[j + 2] = 0  # the `<%_` whitespace-slurp modifier
            for p in range(body_start, close):
                keep[p] = 1
        i = close + 2

    out: list[str] = []
    in_output = False
    for p in range(n):
        c = src[p]
        if c in "\r\n":
            out.append(c)
            in_output = False
        elif not keep[p]:
            out.append(" ")
            in_output = False
        elif neutralize[p]:
            out.append(" " if in_output else "0")
            in_output = True
        else:
            out.append(c)
            in_output = False
    return "".join(out)


def _emit_ejs_include(
    result: dict,
    existing_ids: set,
    file_node_id: str,
    path: Path,
    raw: str,
    line: int,
) -> None:
    """Emit the template-composition edge for ``<%- include('partial') %>``.

    EJS resolves an include relative to the including template, so probe the
    template's own directory through :func:`_resolve_js_import_path` — which,
    now that ``.ejs`` is a JS resolve extension, appends ``.ejs``/``index.ejs``
    the way EJS itself does. A relative hit is stamped with ``target_file`` so
    the #2169 canonicalization pass repoints it at the real template node; a
    bare/views-root include that cannot be resolved keeps a stub node, so the
    edge is never dropped.
    """
    base = Path(os.path.normpath(path.parent / raw))
    resolved = _resolve_js_import_path(base)
    edge = {
        "source": file_node_id, "relation": "includes", "confidence": "EXTRACTED",
        "source_file": str(path), "source_location": f"L{line}",
    }
    if resolved.is_file():
        edge["target"] = _make_id(str(resolved))
        edge["target_file"] = str(resolved)
        result.setdefault("edges", []).append(edge)
        return
    node_id = _make_id(raw)
    if node_id not in existing_ids:
        existing_ids.add(node_id)
        result.setdefault("nodes", []).append({
            "id": node_id, "label": raw, "file_type": "code",
            "source_file": str(path), "source_location": f"L{line}",
            "confidence": "EXTRACTED",
        })
    edge["target"] = node_id
    result.setdefault("edges", []).append(edge)


def extract_ejs(path: Path) -> dict:
    """Extract imports, symbols, and `include()` composition from an EJS template.

    EJS is HTML carrying ``<% %>`` scriptlets and inline ``<script>`` blocks, so
    the whole file is not JS: fed to the JS grammar it becomes a top-level ERROR
    and every symbol inside a scriptlet is lost (``_ejs_mask_non_script`` keeps
    only the JS regions, preserving line numbers). The AST pass then reads the
    template's real JavaScript — ``require``/``import`` edges, functions,
    classes — and two regex passes add what no JS grammar can see: dynamic
    ``import('./X')`` calls written in a scriptlet, and the EJS
    ``<%- include('partial') %>`` composition edge an Express view graph is
    built on (#3811, #2511).
    """
    try:
        src = _read_source_text(path)
    except OSError as e:
        return {"nodes": [], "edges": [], "error": str(e)}

    masked = _ejs_mask_non_script(src).encode("utf-8")
    masked = _normalize_ts_import_types(masked) or masked
    result = _extract_generic(path, _TS_CONFIG, source_override=masked)

    try:
        existing_ids = {n["id"] for n in result.get("nodes", [])}
        file_node_id = _make_id(str(path))
        aliases = _load_tsconfig_aliases(path.parent)
        base_url = _load_tsconfig_base_url(path.parent)
        for m in re.finditer(r"""import\(\s*['"]([^'"]+)['"]\s*\)""", src):
            if m.group(1):
                _emit_rescued_import(
                    result, existing_ids, file_node_id, path, m.group(1),
                    "dynamic_import", aliases, base_url,
                )
        for m in _EJS_INCLUDE_RE.finditer(src):
            if m.group(1):
                _emit_ejs_include(
                    result, existing_ids, file_node_id, path, m.group(1),
                    src.count("\n", 0, m.start()) + 1,
                )
    except Exception:
        pass
    return result


# The open-tag matcher skips over quoted attribute values so a `>` inside one
# (e.g. Vue 3.3+ generic components: `<script setup lang="ts"
# generic="T extends Record<string, unknown>">`) doesn't prematurely end the tag.


def extract_vue(path: Path) -> dict:
    """Extract imports, symbols, and type refs from a ``.vue`` SFC.

    Masks the non-``<script>`` regions and parses the script with the grammar
    its ``lang`` implies (``tsx``→TSX, ``js``/``jsx``→JS, ``ts`` or unset→TS;
    TS is a superset of JS so it is a safe default). A regex pass then recovers
    ``import('…')`` dynamic imports the AST does not edge.
    """
    try:
        src = _read_source_text(path)
    except OSError:
        return {"nodes": [], "edges": []}

    masked, lang = _vue_mask_non_script(src)
    if lang == "tsx":
        config = _TSX_CONFIG
    elif lang in ("js", "jsx"):
        config = _JS_CONFIG
    else:  # "ts" or unspecified — default to the TS grammar (superset of JS)
        config = _TS_CONFIG
    masked_bytes = masked.encode("utf-8")
    masked_bytes = _normalize_js_split_from_clause(masked_bytes) or masked_bytes
    if config in (_TS_CONFIG, _TSX_CONFIG):
        masked_bytes = _normalize_ts_import_types(
            masked_bytes, tsx=config is _TSX_CONFIG
        ) or masked_bytes

    result = _extract_generic(path, config, source_override=masked_bytes)

    # Dynamic `import('…')` calls aren't edged by the AST pass; recover by regex,
    # mirroring extract_svelte/extract_astro.
    try:
        existing_ids = {n["id"] for n in result.get("nodes", [])}
        file_node_id = _make_id(str(path))
        aliases = _load_tsconfig_aliases(path.parent)
        base_url = _load_tsconfig_base_url(path.parent)
        for m in re.finditer(r"""import\(\s*['"]([^'"]+)['"]\s*\)""", src):
            raw = m.group(1)
            if not raw:
                continue
            _emit_rescued_import(
                result, existing_ids, file_node_id, path, raw,
                "dynamic_import", aliases, base_url,
            )
    except Exception:
        pass
    return result


def extract_java(path: Path) -> dict:
    """Extract classes, interfaces, methods, constructors, and imports from a .java file."""
    return _extract_generic(path, _JAVA_CONFIG)


def _is_spock_file(path: Path, ts_result: dict) -> bool:
    """Return True when the file contains Spock-style ``def "feature"()`` methods
    that tree-sitter-groovy cannot parse, detected by checking the raw source."""
    import re as _re
    _SPOCK_FEATURE_RE = _re.compile(r"""^\s*def\s+[\"']""", _re.MULTILINE)
    try:
        return bool(_SPOCK_FEATURE_RE.search(_read_source_text(path, warn=False)))
    except OSError:
        return False


def _extract_spock_fallback(path: Path, ts_result: dict) -> dict:
    """Regex-based fallback for Spock spec files where tree-sitter-groovy cannot parse
    ``def "feature name"()`` methods. Merges import edges from the tree-sitter pass
    (which survive reliably) with class and feature-method nodes extracted via regex.
    """
    import re as _re
    source = _read_source_text(path, warn=False)
    str_path = str(path)
    stem = _file_stem(path)

    # Only keep the file node from the tree-sitter pass (guaranteed present and
    # correctly IDed) plus all import edges.  All other ts nodes are discarded to
    # avoid orphaned method/constructor nodes whose parent edges were dropped.
    file_node = next((n for n in ts_result.get("nodes", []) if n.get("label") == path.name), None)
    nodes: list[dict] = [file_node] if file_node else []
    edges: list[dict] = [e for e in ts_result.get("edges", []) if e.get("context") == "import"]
    seen_ids: set[str] = {n["id"] for n in nodes}

    def _add_node(nid: str, label: str, line: int) -> None:
        if nid not in seen_ids:
            seen_ids.add(nid)
            nodes.append({
                "id": nid,
                "label": label,
                "file_type": "code",
                "source_file": str_path,
                "source_location": f"L{line}",
            })

    def _add_edge(src: str, tgt: str, relation: str, line: int,
                  confidence: str = "EXTRACTED") -> None:
        edges.append({
            "source": src,
            "target": tgt,
            "relation": relation,
            "confidence": confidence,
            "source_file": str_path,
            "source_location": f"L{line}",
            "weight": 1.0,
        })

    lines_text = source.splitlines()

    # Extract class declarations
    class_re = _re.compile(r"^\s*(?:[\w@]+\s+)*class\s+(\w+)")
    # Extract Spock feature methods: def "..." () or def '...' ()
    # Two separate capture groups per quote style so apostrophes inside
    # double-quoted names (e.g. "shouldn't") are captured correctly.
    feature_re = _re.compile(r"""^\s*def\s+(?:\"([^\"]+)\"|'([^']+)')\s*\(""")
    # Extract plain def methods (non-string names) as well
    plain_method_re = _re.compile(r"""^\s*def\s+(\w+)\s*\(""")

    current_class_nid: str | None = None
    file_nid = _make_id(str_path)

    # Ensure the file node exists (tree-sitter pass may have emitted it)
    if file_nid not in seen_ids:
        _add_node(file_nid, path.name, 1)

    for lineno, line_text in enumerate(lines_text, start=1):
        cm = class_re.match(line_text)
        if cm:
            class_name = cm.group(1)
            class_nid = _make_id(stem, class_name)
            _add_node(class_nid, class_name, lineno)
            _add_edge(file_nid, class_nid, "contains", lineno)
            current_class_nid = class_nid
            continue

        if current_class_nid is None:
            continue

        fm = feature_re.match(line_text)
        if fm:
            method_name = fm.group(1) or fm.group(2)
            method_label = f'"{method_name}"'
            method_nid = _make_id(current_class_nid, method_name)
            _add_node(method_nid, method_label, lineno)
            _add_edge(current_class_nid, method_nid, "method", lineno)
            continue

        pm = plain_method_re.match(line_text)
        if pm:
            method_name = pm.group(1)
            if method_name not in ("if", "while", "for", "switch", "catch"):
                method_label = f".{method_name}()"
                method_nid = _make_id(current_class_nid, method_name)
                _add_node(method_nid, method_label, lineno)
                _add_edge(current_class_nid, method_nid, "method", lineno)

    return {"nodes": nodes, "edges": edges}


def extract_groovy(path: Path) -> dict:
    """Extract classes, methods, constructors, and imports from a .groovy/.gradle file.

    Falls back to a regex-based Spock extractor when tree-sitter-groovy cannot parse
    ``def "feature name"()`` methods (common in Spock specification classes).
    """
    result = _extract_generic(path, _GROOVY_CONFIG)
    if _is_spock_file(path, result):
        result = _extract_spock_fallback(path, result)
    return result


def extract_c(path: Path) -> dict:
    """Extract functions and includes from a .c/.h file."""
    return _extract_generic(path, _C_CONFIG)


# doctest / Catch2 name each test case with a string literal
# (``TEST_CASE("name")``), which tree-sitter-cpp cannot parse: the construct
# becomes an ERROR node and the whole test function is dropped from the graph
# (issue #2594). Recover the test cases with a regex fallback, mirroring the
# Spock handling of Groovy ``def "feature"()`` above. Scoped to doctest +
# Catch2, which share this string-named-macro surface.
#
# Only the top-level test-declaration macros are recovered as callable nodes.
# ``SUBCASE`` / ``SECTION`` are *nested* scopes inside a test body and
# ``TEST_SUITE`` is a grouping wrapper, not a test function — emitting them as
# file-contained nodes would fabricate wrong-granularity nodes and edges.
_CPP_STRING_TEST_MACROS = (
    "TEST_CASE", "TEST_CASE_TEMPLATE", "SCENARIO",
)
# The name group consumes C-string escapes (``\"``, ``\\``) so a test whose
# name embeds an escaped quote is captured whole, not truncated at the escape.
_CPP_STRING_TEST_RE = re.compile(
    r'^[ \t]*(?:' + "|".join(_CPP_STRING_TEST_MACROS) + r')\s*\(\s*"((?:[^"\\]|\\.)+)"',
    re.MULTILINE,
)


def _augment_cpp_string_tests(path: Path, result: dict) -> dict:
    """Append callable nodes for doctest/Catch2 string-named test cases that
    tree-sitter-cpp drops as ERROR nodes (issue #2594).

    The generic C++ pass still recovers the surrounding functions and include
    edges reliably, so this only adds the missing ``TEST_CASE("...")`` nodes and
    their ``contains`` edge from the file node — it does not rebuild the result.

    Matching is line-anchored raw text, mirroring the Spock fallback above; it is
    deliberately not comment/preprocessor aware (a ``TEST_CASE`` disabled behind
    a block comment or ``#if 0`` may still surface as a node, exactly as a
    commented Spock ``def "feature"()`` would).
    """
    try:
        source = _read_source_text(path, warn=False)
    except OSError:
        return result
    matches = list(_CPP_STRING_TEST_RE.finditer(source))
    if not matches:
        return result

    str_path = str(path)
    stem = _file_stem(path)
    file_nid = _make_id(str_path)
    # A test name that is all punctuation (TEST_CASE("***")) normalizes to empty,
    # so _make_id(stem, name) collapses onto this bare-stem id — colliding with
    # the file's namespace and silently swallowing every later such test under
    # one id (#1899). Detect that collapse and fall back to a line-positional id.
    stem_collapse_id = _make_id(stem)
    nodes = result.setdefault("nodes", [])
    edges = result.setdefault("edges", [])
    seen_ids = {n.get("id") for n in nodes}

    for m in matches:
        test_name = m.group(1)
        line = source.count("\n", 0, m.start()) + 1
        test_nid = _make_id(stem, test_name)
        if test_nid == stem_collapse_id:
            test_nid = _make_id(stem, "test", f"L{line}")
        if test_nid in seen_ids:
            continue
        seen_ids.add(test_nid)
        # Keep the raw test name as the label (mirroring the Spock fallback,
        # which labels feature methods with their quoted string name).
        nodes.append({
            "id": test_nid,
            "label": f'"{test_name}"',
            "file_type": "code",
            "source_file": str_path,
            "source_location": f"L{line}",
        })
        edges.append({
            "source": file_nid,
            "target": test_nid,
            "relation": "contains",
            "confidence": "EXTRACTED",
            "source_file": str_path,
            "source_location": f"L{line}",
            "weight": 1.0,
        })
    return result


# ── C++/CLI normalization (#2876) ────────────────────────────────────────────
# tree-sitter-cpp implements none of `ref class`, `Type^`, `Type%`, `gcnew` or
# `[assembly:…]`. The ERROR lands on the type header, which dissolves the whole
# class body — a 141-method .NET interop wrapper yielded 12 junk symbols. These
# rewrites map each spelling onto the nearest standard C++ one.

# Only files carrying one of these engage the rewrite, so plain C/C++/CUDA is
# parsed byte-for-byte as before. `^`/`%` alone are not markers: they are the
# ordinary XOR and modulo operators.
_CPP_CLI_MARKER_RE = re.compile(
    rb"\b(?:ref|value)\s+(?:class|struct)\b"
    rb"|\binterface\s+class\b"
    rb"|\bgcnew\b"
    rb"|\[\s*(?:assembly|module)\s*:"
)

# `public ref class Foo` / `value struct Bar` / `interface class Baz` → the
# access specifier goes too: it is not legal at namespace scope, and leaving it
# behind is what made recovery invent a stray `public` node.
_CPP_CLI_CLASS_RE = re.compile(
    rb"(?:\b(?:public|private|protected)\s+)?\b(?:ref|value)\s+(?=(?:class|struct)\b)"
    rb"|(?:\b(?:public|private|protected)\s+)?\binterface\s+(?=class\b)"
)
# Handle (`String^ s`) and tracking-reference (`int% n`) suffixes.
#
# `^` and `%` are also XOR and modulo, and `String^ s` is lexically identical to
# `a^ b` — attachment to the preceding token does not separate them, because
# `a% b` and `hash^ mask` are attached too. Rewriting on attachment alone
# corrupted those into `a  b` / `hash  mask`. So the rewrite is restricted to
# the two positions where an operator reading is impossible or implausible.
#
# 1. Followed by a token that cannot begin an operand: `f(String^, int)`,
#    `List<String^>`, `(String^)x`, `Object^;`. `a^,` is not valid C++, so
#    there is no arithmetic to lose here. `*` and `&` are deliberately NOT in
#    the set — `a^*p` and `a^&b` are valid XOR expressions, and `String^*` is
#    rare enough not to be worth trading for them.
_CPP_CLI_SUFFIX_UNAMBIGUOUS_RE = re.compile(rb"(?<=[A-Za-z0-9_>])[\^%](?=\s*[,)\]>;])")
# 2. A type-shaped left side followed by a declarator: `System::String^ s`,
#    `List<int>^ items`, `DataTable^ t`, `int% n`. Qualified names, a closing
#    generic bracket, .NET's PascalCase convention and the primitive value
#    types are all type positions; requiring one keeps lowercase operands like
#    `count% 2` and `hash^ mask` as arithmetic. A capitalized name must also
#    carry a lowercase letter, so SCREAMING_CASE constants stay arithmetic
#    too (`MASK^ value`); a lone capital is exempt for generic parameters
#    (`T^ x`). The type is captured and re-emitted so the substitution stays
#    byte-length preserving.
_CPP_CLI_SUFFIX_DECL_RE = re.compile(
    rb"(\b[A-Za-z_][A-Za-z0-9_]*(?:::[A-Za-z_][A-Za-z0-9_]*)+"   # System::String
    rb"|\b[A-Z][A-Za-z0-9_]*[a-z][A-Za-z0-9_]*"                   # String, DataTable
    rb"|\b[A-Z](?=[\^%])"                                        # T
    rb"|\b(?:bool|char|wchar_t|short|int|long|float|double|unsigned|signed)"
    rb"|>)"                                                      # List<int>^
    rb"[\^%](?=\s+[A-Za-z_])"
)
# `[assembly:AssemblyVersion("1.0")]` and friends.
_CPP_CLI_ATTR_RE = re.compile(rb"\[\s*(?:assembly|module)\s*:[^\[\]]*\]", re.S)


def _blank_keeping_newlines(m: "re.Match[bytes]") -> bytes:
    """Replace a match with spaces, but keep its line breaks.

    Byte length alone is not enough. Both the class-header and the attribute
    pattern can span lines — ``[assembly:AssemblyVersion(\\n  "1.0"\\n)]`` is
    ordinary formatting — and blanking a newline merges two source lines, which
    shifts the reported line number of every symbol below it. Preserving CR and
    LF in place keeps line and column stable as well as offset.
    """
    return re.sub(rb"[^\r\n]", b" ", m.group(0))


def _normalize_cpp_cli(source: bytes) -> bytes | None:
    """Rewrite C++/CLI spellings to standard C++ ones, or None if not C++/CLI.

    The rewrite is **byte-length preserving** — dropped tokens are overwritten
    with spaces, never deleted, and ``gcnew`` becomes ``new`` plus padding — and
    line breaks inside a removed token are kept, so every offset, line and
    column still points at the same place in the file on disk and reported
    source locations stay accurate (#2876).
    """
    if not _CPP_CLI_MARKER_RE.search(source):
        return None
    out = _CPP_CLI_CLASS_RE.sub(_blank_keeping_newlines, source)
    out = re.sub(rb"\bgcnew\b", b"new  ", out)
    out = _CPP_CLI_SUFFIX_UNAMBIGUOUS_RE.sub(b" ", out)
    out = _CPP_CLI_SUFFIX_DECL_RE.sub(rb"\1 ", out)
    return _CPP_CLI_ATTR_RE.sub(_blank_keeping_newlines, out)


_CPP_EXPORT_MACRO_RE = re.compile(
    # Match `class` or `struct`
    rb"(\b(?:class|struct)[ \t\r\n]+)"
    # Match one or more ALL-CAPS macros (stacked or single)
    rb"((?:[A-Z][A-Z0-9_]*[ \t\r\n]+)+)"
    # Negative lookahead: the matched class name cannot be exactly "final"
    rb"(?!final[ \t\r\n]*[:{])"
    # Match the actual class name (and optional final), ending with `:` or `{`
    rb"([A-Za-z_][A-Za-z0-9_]*(?:[ \t\r\n]+final)?[ \t\r\n]*)([:{])"
)


# Export macro leading a free-function or variable declaration (#5550):
# ``MYLIB_EXPORT uint64_t f(int);``, ``extern FOO_API int n;``. tree-sitter-cpp
# reads the macro as the return type and the real type as an ERROR, so the
# file reports a syntax error and a definition gains a phantom type node.
# The parse tree cannot tell which of two adjacent words is the macro
# (``DWORD WINAPI run()`` has the same shape the other way round), so only
# the conventional spellings are matched: a name ending in ``EXPORT`` or
# ``_API`` with a non-empty prefix, followed by another identifier.
_CPP_EXPORT_DECL_MACRO_RE = re.compile(
    rb"(?<![A-Za-z0-9_])[A-Z][A-Z0-9_]*(?:EXPORT|_API)(?![A-Za-z0-9_])"
    rb"(?=[ \t\r\n]+[A-Za-z_:])"
)


_CPP_ELABORATED_KEYWORD_TAIL_RE = re.compile(
    rb"\b(?:class|struct|union|enum)[ \t\r\n]+\Z"
)


def _blank_cpp_export_decl_macro(source: bytes, m: re.Match[bytes]) -> bytes:
    line_start = source.rfind(b"\n", 0, m.start()) + 1
    if source[line_start : m.start()].lstrip(b" \t").startswith(b"#"):
        return m.group(0)  # keep ``#define MYLIB_API ...`` intact
    if _CPP_ELABORATED_KEYWORD_TAIL_RE.search(
        source, max(0, m.start() - 64), m.start()
    ):
        # ``class MODULE_API var{1};`` names a type; the class/struct rule
        # already decided whether that word is a macro.
        return m.group(0)
    return b" " * len(m.group(0))


def _cpp_comment_and_literal_spans(source: bytes) -> list[tuple[int, int]]:
    """Return sorted spans occupied by C++ comments and literals."""
    spans: list[tuple[int, int]] = []
    pos = 0
    while match := _CPP_CONDITIONAL_TOKEN_RE.search(source, pos):
        pos = match.end()
        token_text = match.group(0)

        if match.group(1) is not None:
            end = source.find(b")" + match.group(1) + b'"', pos)
            pos = len(source) if end == -1 else end + len(match.group(1)) + 2
            spans.append((match.start(), pos))
            continue

        if match.group(2) is not None:
            directive_start = match.start()
            directive_spans = []
            for token in _CPP_DIRECTIVE_COMMENT_RE.finditer(token_text):
                text = token.group(0)
                if text[:1].isdigit():
                    continue
                start = directive_start + token.start()
                end = directive_start + token.end()
                directive_spans.append((token.start(), token.end()))
                spans.append((start, end))

            comment_start = token_text.find(b"/*")
            while comment_start != -1:
                if not any(start <= comment_start < end for start, end in directive_spans):
                    start = directive_start + comment_start
                    close = source.find(b"*/", start + 2)
                    pos = len(source) if close == -1 else close + 2
                    spans.append((start, pos))
                    break
                comment_start = token_text.find(b"/*", comment_start + 2)
            continue

        if token_text[:1].isdigit():
            continue
        if token_text.startswith((b'"', b"'")):
            if any(
                newline.group(0) == b"\r"
                or newline.start() == 0
                or token_text[newline.start() - 1] != ord(b"\\")
                for newline in re.finditer(rb"\r\n|\r|\n", token_text)
            ):
                pos = match.start() + 1
                continue
        spans.append((match.start(), pos))

    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _normalize_cpp_export_macros(source: bytes) -> bytes:
    """Blank an export macro between ``class``/``struct`` and the type name,
    and one leading a function or variable declaration (#5550). Matches inside
    comments and string, char, or raw string literals are left unchanged.

    Single ALL-CAPS identifier macros (and stacked ones) are handled.
    Note: paren-attribute macros like ``__declspec(dllexport)`` and
    ``__attribute__((visibility("default")))`` are currently unsupported,
    as well as template specializations (e.g. ``template<> class MODULE_API Widget<int>``).
    """
    if not (
        _CPP_EXPORT_MACRO_RE.search(source)
        or _CPP_EXPORT_DECL_MACRO_RE.search(source)
    ):
        return source

    excluded_spans = _cpp_comment_and_literal_spans(source)
    excluded_starts = [start for start, _ in excluded_spans]

    def is_excluded(start: int) -> bool:
        index = bisect_right(excluded_starts, start) - 1
        return index >= 0 and start < excluded_spans[index][1]

    def repl(m: re.Match[bytes]) -> bytes:
        start = m.start()
        if is_excluded(start):
            return m.group(0)

        # Check if preceded by `(` (e.g. range-based for loop `for(class MACRO var: items)`)
        idx = start - 1
        while idx >= 0 and source[idx] in b" \t\r\n":
            idx -= 1
        if idx >= 0 and source[idx] == ord(b"("):
            return m.group(0)

        # Check for brace initialization like `var{1}`
        if m.group(4) == b"{":
            end = m.end()
            idx_after = end
            while idx_after < len(source) and source[idx_after] in b" \t\r\n":
                idx_after += 1
            if idx_after < len(source):
                next_char = source[idx_after : idx_after + 1]
                if next_char in b"0123456789\"'-":
                    return m.group(0)

        # Blank the macro with spaces to preserve offsets, but KEEP NEWLINES!
        macro_text = m.group(2)
        blanked_macro = bytearray(macro_text)
        for i in range(len(blanked_macro)):
            if blanked_macro[i] not in b"\r\n":
                blanked_macro[i] = ord(b" ")

        return m.group(1) + bytes(blanked_macro) + m.group(3) + m.group(4)

    # Both rewrites preserve byte lengths, so the original token spans stay valid.
    source = _CPP_EXPORT_MACRO_RE.sub(repl, source)

    def repl_decl(m: re.Match[bytes]) -> bytes:
        if is_excluded(m.start()):
            return m.group(0)
        return _blank_cpp_export_decl_macro(source, m)

    return _CPP_EXPORT_DECL_MACRO_RE.sub(repl_decl, source)


_CPP_CONDITIONAL_TOKEN_RE = re.compile(
    rb'//(?:\\\r?\n|[^\r\n])*|/\*[\s\S]*?(?:\*/|\Z)'
    rb"|\b[0-9](?:[A-Za-z_0-9.]|'[A-Za-z_0-9])*"
    rb'|(?:u8|u|U|L)?R"([^ ()\\\t\v\f\r\n]{0,16})\('
    rb'|"(?:\\[\s\S]|[^"\\])*"|\'(?:\\[\s\S]|[^\'\\])*\''
    rb'|^[ \t\v\f]*#[ \t]*([A-Za-z_][A-Za-z_0-9]*)(?:\\\r?\n|[^\r\n])*',
    re.MULTILINE,
)
_CPP_CONDITIONAL_VARIANT_LIMIT = 32


def _cpp_conditional_tokens(source: bytes):
    pos = 0
    while match := _CPP_CONDITIONAL_TOKEN_RE.search(source, pos):
        pos = match.end()
        if match.group(1) is not None:
            end = source.find(b")" + match.group(1) + b'"', pos)
            pos = len(source) if end == -1 else end + len(match.group(1)) + 2
        yield match, pos


_CPP_DIRECTIVE_COMMENT_RE = re.compile(
    rb'(?:u8|u|U|L)?R"(?P<delimiter>[^ ()\\\t\v\f\r\n]{0,16})\('
    rb'[\s\S]*?\)(?P=delimiter)"'
    rb'|(?:u8|u|U|L)?"(?:\\[\s\S]|[^"\\])*"'
    rb"|\b[0-9](?:[A-Za-z_0-9.]|'[A-Za-z_0-9])*"
    rb"|(?:u8|u|U|L)?'(?:\\[\s\S]|[^'\\])*'"
    rb"|//(?:\\\r?\n|[^\r\n])*"
    rb"|(?P<comment>/\*[\s\S]*?\*/)"
)


def _blank_cpp_comment_keeping_splices(comment: bytes) -> bytes:
    """Blank a comment while preserving newlines and line-splice backslashes."""
    out = bytearray(comment)
    for index, byte in enumerate(out):
        if byte in b"\r\n":
            continue
        if byte == ord(b"\\") and comment[index + 1:index + 2] == b"\n":
            continue
        if byte == ord(b"\\") and comment[index + 1:index + 3] == b"\r\n":
            continue
        out[index] = ord(b" ")
    return bytes(out)


def _normalize_cpp_directive_comments(source: bytes) -> bytes:
    """Blank closed block comments inside ``define`` directive spans.

    Unterminated comments and comments spanning an unspliced newline are left
    unchanged.
    """
    if b"/*" not in source:
        return source
    out: bytearray | None = None
    for directive, _ in _cpp_conditional_tokens(source):
        if directive.group(2) != b"define":
            continue
        if source[max(0, directive.start() - 3):directive.start()].endswith(
            (b"\\\n", b"\\\r\n")
        ):
            continue
        text = directive.group()
        if b"/*" not in text:
            continue
        for token in _CPP_DIRECTIVE_COMMENT_RE.finditer(text):
            if token.group("comment") is None:
                continue
            if out is None:
                out = bytearray(source)
            start = directive.start() + token.start()
            end = directive.start() + token.end()
            out[start:end] = _blank_cpp_comment_keeping_splices(token.group())
    return bytes(out) if out is not None else source


def _cpp_conditional_groups(source: bytes) -> tuple[list[dict], str | None]:
    """Read conditional ranges only; never evaluate macros or open includes."""
    groups: list[dict] = []
    stack: list[dict] = []
    for match, _ in _cpp_conditional_tokens(source):
        word = match.group(2)
        if source[max(0, match.start() - 3):match.start()].endswith((b"\\\n", b"\\\r\n")):
            continue  # A physical line after a splice is not a directive line.
        if word not in (b"if", b"ifdef", b"ifndef", b"elif", b"else", b"endif"):
            continue
        text = match.group().strip()
        argument = re.sub(rb"/\*[\s\S]*?\*/|//[^\r\n]*", b"", text)
        argument = re.sub(rb"^#[ \t]*[A-Za-z_]+", b"", argument).strip()
        if ((word in (b"if", b"elif") and not argument)
                or (word in (b"ifdef", b"ifndef")
                    and not re.fullmatch(rb"[A-Za-z_][A-Za-z_0-9]*", argument))
                or (word in (b"else", b"endif") and argument)):
            return groups, "malformed conditional directive"
        line = source.count(b"\n", 0, match.start()) + 1
        branch = {"directive": text.decode("utf-8", errors="replace"),
                  "directive_line": line, "start_byte": match.end(),
                  "start_line": source.count(b"\n", 0, match.end()) + 2}
        if word in (b"if", b"ifdef", b"ifndef"):
            if len(groups) >= 128:
                return groups, "conditional-group limit exceeded"
            group = {"line": line, "start_byte": match.start(), "branches": [branch],
                     "directives": [(match.start(), match.end())]}
            if stack:
                group["parent"] = groups.index(stack[-1])
                group["parent_branch"] = len(stack[-1]["branches"]) - 1
            groups.append(group)
            stack.append(group)
            continue
        if not stack:
            return groups, "unbalanced conditional directives"
        group = stack[-1]
        if group.get("has_else"):
            if word != b"endif":
                return groups, "conditional branch after else"
        previous = group["branches"][-1]
        previous.update(end_byte=match.start(), end_line=line - 1)
        group["directives"].append((match.start(), match.end()))
        if word in (b"elif", b"else"):
            group["branches"].append(branch)
            group["has_else"] = word == b"else"
        else:
            if not group.get("has_else"):
                group["branches"].append({"directive": "#else (implicit)",
                    "directive_line": line, "start_byte": match.start(),
                    "end_byte": match.start(), "start_line": line, "end_line": line - 1,
                    "implicit": True})
            group["end_byte"] = match.end()
            stack.pop()
    return groups, "unbalanced conditional directives" if stack else None


def _cpp_expression_conditional_groups(source: bytes, groups: list[dict]) -> set[int]:
    """Find candidates lexically; recovered trees must later confirm the scope."""
    code = bytearray(source)
    for match, end in _cpp_conditional_tokens(source):
        code[match.start():end] = re.sub(rb"[^\r\n]", b" ", source[match.start():end])
    tokens = iter(re.finditer(rb"[A-Za-z_][A-Za-z_0-9]*|[^\s]", code))
    token = next(tokens, None)
    stack: list[tuple[bytes, bool]] = []
    previous = b""
    statement = 0
    selected = set()
    for index, group in enumerate(groups):
        while token is not None and token.start() < group["start_byte"]:
            value = token.group()
            if value in (b"(", b"[", b"{"):
                expression = value == b"("
                if value == b"{":
                    prefix = bytes(code[statement:token.start()])
                    expression = (previous in (b"=", b"return", b"co_return")
                        or (previous in (b",", b"{") and bool(stack) and stack[-1][1])
                        or ((re.fullmatch(rb"[A-Za-z_][A-Za-z_0-9]*|>|\]", previous) is not None)
                            and previous not in (b"else", b"try", b"do")
                            and not re.search(rb"\b(?:namespace|class|struct|enum|union|extern)\b", prefix)))
                    statement = token.end()
                stack.append((value, expression))
            elif value in (b")", b"]", b"}"):
                if stack:
                    stack.pop()
                if value == b"}":
                    statement = token.end()
            elif value == b";":
                statement = token.end()
            previous = value
            token = next(tokens, None)
        if (stack and stack[-1][1]) or group.get("parent") in selected:
            selected.add(index)
    return selected


def _recover_cpp_conditional_initializers(path: Path, source: bytes, original: dict) -> dict:
    """Recover expression directives with separate, bounded syntactic branch views.

    shortcut: branch-wise views do not enumerate configurations, use a compilation
    database and a real configured frontend when configuration semantics are needed.
    """
    if not original.get("parse_errors"):
        return original
    groups, problem = _cpp_conditional_groups(source)
    if not groups and not problem:
        return original
    coverage = {"schema": 1, "status": "unrecovered", "coverage": "branch-wise syntax",
                "conditions_evaluated": False, "combinations_enumerated": False,
                "recovered_from": original["parse_errors"]}

    def annotate(result: dict) -> dict:
        file_node = next((n for n in result.get("nodes", [])
                          if n.get("id") == _make_id(str(path))), None)
        if file_node is not None:
            file_node.setdefault("metadata", {})["cpp_conditional_recovery"] = coverage
        return result

    if problem:
        coverage["reason"] = problem
        return annotate(original)
    selected = _cpp_expression_conditional_groups(source, groups)
    if not selected:
        return original
    coverage["groups"] = [{k: v for k, v in g.items() if k not in ("directives", "has_else")}
                           | {"recovered": i in selected} for i, g in enumerate(groups)]
    choices = [tuple(0 for _ in groups)]
    for index in sorted(selected):
        for branch in range(len(groups[index]["branches"])):
            choice = list(choices[0])
            choice[index] = branch
            current = groups[index]
            while "parent" in current:
                parent = current["parent"]
                choice[parent] = current["parent_branch"]
                current = groups[parent]
            value = tuple(choice)
            if value not in choices:
                choices.append(value)
            if len(choices) > _CPP_CONDITIONAL_VARIANT_LIMIT:
                coverage["reason"] = "branch-view limit exceeded"
                return annotate(original)
    coverage["variant_count"] = len(choices)

    def active(index: int, choice: tuple[int, ...]) -> bool:
        current = groups[index]
        while "parent" in current:
            parent = current["parent"]
            if parent in selected and choice[parent] != current["parent_branch"]:
                return False
            current = groups[parent]
        return True

    coverage["views"] = [[{"group_line": groups[index]["line"], "branch": choice[index]}
                           for index in sorted(selected) if active(index, choice)] for choice in choices]
    from tree_sitter import Language, Parser

    parser = Parser(Language(importlib.import_module("tree_sitter_cpp").language()))
    for index in sorted(selected):
        for start, end in groups[index]["directives"][:-1]:
            head = source[start:end]
            if re.search(rb"#[ \t]*(?:if|ifdef|ifndef|elif)\b", head):
                head = re.sub(rb"(#[ \t]*)elif\b", rb"\1if", head)
                if parser.parse(head + b"\n#endif\n").root_node.has_error:
                    coverage["reason"] = "malformed conditional expression"
                    return annotate(original)
    merged: dict | None = None
    seen: dict[str, dict[str, int]] = {key: {} for key in ("nodes", "edges", "raw_calls")}
    node_ids: dict[str, dict] = {}
    for view_index, choice in enumerate(choices):
        view = bytearray(source)

        def blank(start: int, end: int) -> None:
            view[start:end] = re.sub(rb"[^\r\n]", b" ", source[start:end])

        for index in sorted(selected):
            group = groups[index]
            for start, end in group["directives"]:
                blank(start, end)
            for branch_index, branch in enumerate(group["branches"]):
                if branch_index != choice[index]:
                    blank(branch["start_byte"], branch["end_byte"])
        root = parser.parse(bytes(view)).root_node
        if root.has_error:
            coverage["reason"] = "a branch view still has parse errors"
            return annotate(original)
        for index in sorted(selected):
            if not active(index, choice):
                continue
            start = groups[index]["start_byte"]
            node = root.descendant_for_byte_range(start, start)
            while node is not None and node.type not in (
                "initializer_list", "argument_list", "compound_statement"
            ):
                node = node.parent
            if node is None or node.type == "compound_statement":
                coverage["reason"] = "a branch view falls outside initializer or argument syntax"
                return annotate(original)
        # Guard validation needs every call site, not a branch-dependent first call.
        result = _extract_generic(
            path, _CPP_CONFIG, source_override=bytes(view), preserve_call_sites=True,
        )
        if result.get("parse_errors") or result.get("error"):
            coverage["reason"] = "a branch view still has parse errors"
            return annotate(original)
        if merged is None:
            merged = {key: value for key, value in result.items() if key not in seen}
            merged.update({key: [] for key in seen})
        elif any(result.get(key) != merged.get(key)
                 for key in result.keys() | merged.keys() if key not in seen):
            coverage["reason"] = "branch views have incompatible resolver metadata"
            return annotate(original)
        for key in seen:
            for record in result.get(key, []):
                if key == "nodes":
                    previous = node_ids.setdefault(record["id"], record)
                    if previous != record:
                        coverage["reason"] = "branch views have conflicting symbol identities"
                        return annotate(original)
                signature = json.dumps(record, sort_keys=True)
                if signature not in seen[key]:
                    merged[key].append(record)
                seen[key][signature] = seen[key].get(signature, 0) | (1 << view_index)
    assert merged is not None
    coverage["status"] = "recovered"
    # The durable file range map also covers later resolver-created call edges.
    for key in seen:
        for record in merged[key]:
            location = re.match(r"L(\d+)", record.get("source_location") or "")
            line = int(location[1]) if location else 0
            guards = [(index, branch_index) for index, g in enumerate(groups)
                      for branch_index, branch in enumerate(g["branches"])
                      if branch["start_line"] <= line <= branch["end_line"]]
            expected = sum(1 << view_index for view_index, choice in enumerate(choices)
                           if all(choice[index] == branch for index, branch in guards if index in selected))
            if seen[key][json.dumps(record, sort_keys=True)] != expected:
                # A split callee/type may start before the guard choosing its name.
                coverage["status"] = "unrecovered"
                coverage["reason"] = "branch-spanning records lack source guard provenance"
                return annotate(original)
            conditions = [{"group_line": groups[index]["line"], "branch": branch}
                          for index, branch in guards]
            if conditions:
                record.setdefault("metadata", {})["cpp_conditions"] = conditions
    return annotate(merged)


def _stamp_cpp_condition_provenance(nodes: list[dict], edges: list[dict]) -> None:
    """Apply recovered source ranges to later resolver edges and parked callsites."""
    ranges: dict[str, list[tuple[int, int, int, int]]] = {}
    for node in nodes:
        metadata = node.get("metadata")
        coverage = metadata.get("cpp_conditional_recovery") if isinstance(metadata, dict) else None
        if not isinstance(coverage, dict) or coverage.get("status") != "recovered":
            continue
        sf = node.get("source_file")
        groups = coverage.get("groups")
        if not isinstance(sf, str) or not sf or not isinstance(groups, list):
            continue
        sf = PurePath(sf).as_posix()
        for group in groups:
            if (not isinstance(group, dict) or type(group.get("line")) is not int
                    or not isinstance(group.get("branches"), list)):
                continue
            for index, branch in enumerate(group["branches"]):
                if (not isinstance(branch, dict)
                        or any(type(branch.get(key)) is not int for key in ("start_line", "end_line"))):
                    continue
                ranges.setdefault(sf, []).append(
                    (branch["start_line"], branch["end_line"], group["line"], index)
                )
    if not ranges:
        return

    def stamp(record: dict, file_key: str, line_key: str) -> None:
        sf = PurePath(str(record.get(file_key) or "")).as_posix()
        location = re.match(r"L(\d+)", str(record.get(line_key) or ""))
        if sf not in ranges or location is None:
            return
        line = int(location[1])
        conditions = [{"group_line": group_line, "branch": branch}
                      for start, end, group_line, branch in ranges[sf] if start <= line <= end]
        if conditions:
            metadata = record.setdefault("metadata", {})
            if isinstance(metadata, dict):
                metadata["cpp_conditions"] = conditions

    for edge in edges:
        stamp(edge, "source_file", "source_location")
    for node in nodes:
        metadata = node.get("metadata")
        if isinstance(metadata, dict):
            for entry in metadata.get(UNRESOLVED_CALLS_KEY) or ():
                if isinstance(entry, dict) and entry.get("lang") == "cpp":
                    stamp(entry, "file", "line")


# A Qt QML registration macro standing on its own line. Named explicitly: a
# project's own QML_* functions are ordinary calls and must survive.
_CPP_QML_MACRO_RE = re.compile(
    rb'^[ \t]*QML_(?:'
    rb'ADDED_IN_MINOR_VERSION|ANONYMOUS|ATTACHED|'
    rb'CONSTRUCTIBLE_VALUE|CUSTOMPARSER|ELEMENT|EXTENDED|'
    rb'EXTENDED_NAMESPACE|FOREIGN|FOREIGN_NAMESPACE|'
    rb'IMPLEMENTS_INTERFACES|INTERFACE|NAMED_ELEMENT|'
    rb'NAMESPACE_EXTENDED|REMOVED_IN_MINOR_VERSION|'
    rb'SEQUENTIAL_CONTAINER|SINGLETON|STRUCTURED_VALUE|UNAVAILABLE|'
    rb'UNCREATABLE|VALUE_TYPE'
    rb')\b'
    rb'(?:[ \t]*\((?:[^()"\n]|"(?:\\.|[^"\\\n])*")*\))?'
    rb'[ \t]*;?(?=[ \t]*(?://|/\*|\r?$))',
    re.MULTILINE,
)


def _normalize_cpp_qml_macros(source: bytes) -> bytes:
    """Blank Qt's ``QML_*`` registration macros, preserving byte offsets.

    They expand to declarations but carry no ``;``, so tree-sitter-cpp can lose
    the whole enclosing class. Only a macro alone on its line (optionally
    followed by a comment) is matched; arguments that span lines or nest
    parentheses are unsupported.
    """
    if not _CPP_QML_MACRO_RE.search(source):
        return source

    excluded_spans = _cpp_comment_and_literal_spans(source)
    excluded_starts = [start for start, _ in excluded_spans]

    def repl(m: re.Match[bytes]) -> bytes:
        index = bisect_right(excluded_starts, m.start()) - 1
        if index >= 0 and m.start() < excluded_spans[index][1]:
            return m.group(0)
        return b" " * len(m.group(0))

    return _CPP_QML_MACRO_RE.sub(repl, source)


def extract_cpp(path: Path) -> dict:
    """Extract functions, classes, and includes from a .cpp/.cc/.cxx/.hpp file.

    Also handles Arduino sketches (#6134): a .ino file is parsed as plain C++,
    since setup()/loop() and the rest of the sketch body are standard C++ once
    the Arduino build step has prepended the implicit includes and prototypes.

    C++/CLI sources are normalized to standard C++ first (#2876); see
    :func:`_normalize_cpp_cli`.

    Recovers doctest/Catch2 ``TEST_CASE("name")`` test cases that tree-sitter-cpp
    drops as ERROR nodes (issue #2594), mirroring the Spock fallback for Groovy.
    """
    try:
        source = _read_source_bytes(path)
    except OSError:
        # Let _extract_generic report the read failure in its usual shape.
        return _augment_cpp_string_tests(path, _extract_generic(path, _CPP_CONFIG))
    source_override = _normalize_cpp_cli(source) or source
    source_override = _normalize_cpp_export_macros(source_override)
    source_override = _normalize_cpp_qml_macros(source_override)
    source_override = _normalize_cpp_directive_comments(source_override)
    result = _extract_generic(
        path, _CPP_CONFIG, source_override=source_override
    )
    result = _recover_cpp_conditional_initializers(path, source_override, result)
    return _augment_cpp_string_tests(path, result)


def extract_ruby(path: Path) -> dict:
    """Extract classes, methods, singleton methods, and calls from a .rb file."""
    return _extract_generic(path, _RUBY_CONFIG)


def _csharp_string_opener(source: bytes, i: int) -> "tuple[int, int, bool, bool]":
    """Read a possible string-literal opener at ``i``.

    Returns ``(prefix_end, quote_run, interpolated, verbatim)``. ``quote_run`` is
    0 when no string starts here, and ``prefix_end`` is always where the run of
    ``$``/``@`` characters stopped — the caller needs that even on a miss, so it
    can resume past the run instead of re-walking it from the next byte (a long
    run in malformed source would otherwise cost O(n^2)).

    C# lets the ``$`` and ``@`` prefixes appear in either order and repeat, and
    a raw string literal opens with a run of three or more quotes, so the prefix
    is read as a set of flags rather than matched as fixed spellings.
    """
    j = i
    interpolated = False
    verbatim = False
    while j < len(source):
        ch = source[j:j + 1]
        if ch == b"$":
            interpolated = True
        elif ch == b"@":
            verbatim = True
        else:
            break
        j += 1
    if source[j:j + 1] != b'"':
        return j, 0, interpolated, verbatim
    run = 0
    while source[j + run:j + run + 1] == b'"':
        run += 1
    return j, run, interpolated, verbatim


def _csharp_broken_escape_offsets(source: bytes) -> list[int]:
    """Offsets of the ``""`` pairs that trigger the #3376 grammar bug.

    A verbatim interpolated string whose text ends with an interpolation hole,
    then an escaped quote, then the terminator — the ``}`` ``""`` ``"``
    adjacency — is rejected by tree-sitter-c-sharp 0.23.5 even though it is
    valid C#. Every neighbouring spelling parses, so only that adjacency is
    reported here.

    The file is walked once so a ``$@"`` written inside a comment, a char
    literal or another string is never mistaken for code.
    """
    offsets: list[int] = []
    n = len(source)
    i = 0
    while i < n:
        if source.startswith(b"//", i):
            nl = source.find(b"\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if source.startswith(b"/*", i):
            end = source.find(b"*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if source[i:i + 1] == b"'":
            j = i + 1
            while j < n:
                if source[j:j + 1] == b"\\":
                    j += 2
                    continue
                if source[j:j + 1] in (b"'", b"\n"):
                    break
                j += 1
            i = j + 1
            continue
        quote, run, interpolated, verbatim = _csharp_string_opener(source, i)
        if run == 0:
            # No string opens here. Resume at the end of the `$`/`@` run rather
            # than at i + 1: re-walking a long run from every offset is what
            # makes a malformed file quadratic.
            i = quote if quote > i else i + 1
            continue
        if run >= 3:
            # Raw string literal: closed by a quote run of the same length.
            end = source.find(b'"' * run, quote + run)
            i = n if end == -1 else end + run
            continue
        if run == 2:
            i = quote + 2  # empty string literal
            continue
        j = quote + 1
        if verbatim:
            # `""` is the escape; a verbatim string may span lines.
            while j < n:
                if source.startswith(b'""', j):
                    j += 2
                    continue
                if source[j:j + 1] == b'"':
                    break
                j += 1
            if j < n and interpolated and j - 2 > quote and source[j - 2:j] == b'""' and source[j - 3:j - 2] == b"}":
                offsets.append(j - 2)
        else:
            while j < n:
                ch = source[j:j + 1]
                if ch == b"\\":
                    j += 2
                    continue
                if ch in (b'"', b"\n"):
                    break
                j += 1
        i = j + 1
    return offsets


def _normalize_csharp_verbatim_interpolation(source: bytes) -> bytes | None:
    """Neutralize the one verbatim-interpolated spelling the C# grammar rejects, or None.

    A verbatim interpolated string whose text ends with an interpolation hole,
    an escaped quote and then the terminator is valid C# — ``dotnet build``
    accepts it — but tree-sitter-c-sharp 0.23.5 rejects it, so it is partially
    extracted and every member after that line is silently missing from the
    graph. 0.23.5 is the newest release, so there is no grammar bump to take
    (#3376).

    Only the trailing ``""`` escape is overwritten, with two spaces. The
    rewrite is **byte-length preserving** — nothing is inserted or deleted and
    no line break is touched — so every offset, line and column still points at
    the same place in the file on disk and reported source locations stay
    accurate (the #2876 contract). The interpolation hole itself is kept, so
    identifiers referenced inside it still resolve.

    Returns None unless the file genuinely needs it AND the rewrite fixes it:
    a file that already parses is never touched, and if the masked source still
    has errors the original is used, leaving today's behaviour exactly as it is.
    """
    try:
        import tree_sitter_c_sharp as ts_c_sharp
        from tree_sitter import Language, Parser

        parser = Parser(Language(ts_c_sharp.language()))
    except Exception:
        return None
    try:
        if not parser.parse(source).root_node.has_error:
            return None
        offsets = _csharp_broken_escape_offsets(source)
        if not offsets:
            return None
        masked = bytearray(source)
        for start in offsets:
            masked[start:start + 2] = b"  "
        out = bytes(masked)
        if parser.parse(out).root_node.has_error:
            return None
    except Exception:
        return None
    return out


# Contextual keywords tree-sitter-c-sharp 0.23.5 reads as a keyword where C#
# reads a plain name (#5043).
_CSHARP_CONTEXTUAL_NAMES = frozenset(
    (b"partial", b"required", b"async", b"nint", b"nuint", b"with")
)
_CSHARP_ASSIGNMENT_OPERATORS = (
    b"<<=", b">>=", b"??=", b"+=", b"-=", b"*=", b"/=", b"%=", b"&=", b"|=", b"^=", b"++", b"--",
)
# What can follow one of those words only when it is a name: an operator, a
# member access, an index, or the end of an expression. As a keyword it is
# followed by a declaration, a type, `(` (an async lambda) or `{` (`with`).
_CSHARP_NAME_FOLLOWERS = frozenset(b"=+-*/%&|^<>!?.[;,)]}:")


def _csharp_word_byte(b: int) -> bool:
    return (
        b >= 0x80 or b == 0x5F or b == 0x40
        or 0x30 <= b <= 0x39 or 0x41 <= b <= 0x5A or 0x61 <= b <= 0x7A
    )


def _csharp_used_as_name(source: bytes, start: int, stop: int) -> bool:
    """Whether the contextual keyword at ``source[start:stop]`` stands where only a name can."""
    n = len(source)
    j = stop
    while j < n:
        if source[j] in b" \t\r\n":
            j += 1
        elif source.startswith((b"//", b"/*"), j):
            j = _csharp_token_end(source, j)
        else:
            break
    if j >= n or source.startswith(b"=>", j):
        return False
    if source[start:stop] in (b"nint", b"nuint"):
        # Also type keywords: `(nint)x`, `nint.MaxValue` and `List<nint>` are
        # types, so only an assignment to the name qualifies.
        return source.startswith(_CSHARP_ASSIGNMENT_OPERATORS, j) or source[j] == 0x3D
    if source[j] not in _CSHARP_NAME_FOLLOWERS:
        return False
    k = start - 1
    while k >= 0 and source[k] in b" \t\r\n":
        k -= 1
    # `obj.partial` is a member access the grammar already reads as a name.
    return k < 0 or source[k] != 0x2E


def _csharp_contextual_name_offsets(source: bytes) -> list[int]:
    """Offsets of the contextual keywords in ``source`` that stand where only a name can.

    The file is walked once, skipping comments, char literals and strings, so a
    word inside one is never reported. An ``@``-escaped name is already read as
    a name and is not reported either.
    """
    offsets: list[int] = []
    n = len(source)
    i = 0
    while i < n:
        end = _csharp_token_end(source, i)
        if end > i:
            i = end
            continue
        if not _csharp_word_byte(source[i]):
            i += 1
            continue
        stop = i + 1
        while stop < n and _csharp_word_byte(source[stop]):
            stop += 1
        if source[i:stop] in _CSHARP_CONTEXTUAL_NAMES and _csharp_used_as_name(source, i, stop):
            offsets.append(i)
        i = stop
    return offsets


def _escape_csharp_contextual_names(source: bytes) -> bytes | None:
    """Escape the contextual-keyword names the C# grammar rejects, or None.

    A local, parameter or field named ``partial``, ``required``, ``async``,
    ``nint``, ``nuint`` or ``with`` is valid C# -- ``dotnet build`` accepts it --
    but tree-sitter-c-sharp 0.23.5 reads the word as its keyword where a
    statement starts with it (``partial |= x;``, ``required.Add(1);``,
    ``async = 2;``, ``nint = 1;``) and ``with`` in ``var with = 1;`` (#5043).
    The statement becomes an ERROR, and when it is the last statement of an
    ``if`` block that an ``else`` block follows, the recovery takes the rest of
    the file with it, leaving only the file node.

    ``@name`` is the same identifier as ``name`` to the compiler, and the grammar
    reads it as a name. The ``@`` takes the place of a blank next to the name
    (the one after it, else the one before), so the rewrite is **byte-length
    preserving**: no line break moves and every reported line and column still
    points at the file on disk (the #2876 contract). An occurrence with no
    blank next to it is left as it is.

    The occurrences of one word are escaped together, so a local's declaration
    and its uses keep one spelling and a call on it still binds through its
    declared type. A word is left unescaped when the file parses without it, so
    a word the grammar already reads correctly everywhere keeps its spelling.
    Returns None unless the file has an error and the rewrite clears it; a file
    that still fails keeps today's behaviour exactly.
    """
    try:
        import tree_sitter_c_sharp as ts_c_sharp
        from tree_sitter import Language, Parser

        parser = Parser(Language(ts_c_sharp.language()))
    except Exception:
        return None
    try:
        if not parser.parse(source).root_node.has_error:
            return None
        by_word: dict[bytes, list[tuple[int, int, bytes]]] = {}
        for start in _csharp_contextual_name_offsets(source):
            stop = start
            while stop < len(source) and 0x61 <= source[stop] <= 0x7A:
                stop += 1
            word = source[start:stop]
            if source[stop:stop + 1] in (b" ", b"\t"):
                by_word.setdefault(word, []).append((start, stop + 1, b"@" + word))
            elif start and source[start - 1:start] in (b" ", b"\t"):
                by_word.setdefault(word, []).append((start - 1, stop, b"@" + word))
        if not by_word:
            return None
        out = bytearray(source)
        for spans in by_word.values():
            for lo, hi, escaped in spans:
                out[lo:hi] = escaped
        if parser.parse(bytes(out)).root_node.has_error:
            return None
        for spans in by_word.values():
            for lo, hi, _escaped in spans:
                out[lo:hi] = source[lo:hi]
            if parser.parse(bytes(out)).root_node.has_error:
                for lo, hi, escaped in spans:
                    out[lo:hi] = escaped
    except Exception:
        return None
    return bytes(out)


# Maps every byte but CR and LF to a space: blanking keeps lines and columns.
_CSHARP_BLANK_TABLE = bytes(b if b in (0x0A, 0x0D) else 0x20 for b in range(256))


def _csharp_token_end(source: bytes, i: int) -> int:
    """End (exclusive) of the comment, char or string literal opening at ``i``.

    Returns ``i`` when no such token opens there. A line-bounded token (a ``//``
    comment, a char literal, a regular string) stops *before* its newline, so
    the caller still sees the next line start. Holes of interpolated strings
    are walked as code, so a quote inside ``{...}`` does not end the string.
    """
    n = len(source)
    if source.startswith(b"//", i):
        nl = source.find(b"\n", i)
        return n if nl == -1 else nl
    if source.startswith(b"/*", i):
        end = source.find(b"*/", i + 2)
        return n if end == -1 else end + 2
    if source[i:i + 1] == b"'":
        j = i + 1
        while j < n and source[j:j + 1] not in (b"'", b"\n"):
            j += 2 if source[j:j + 1] == b"\\" else 1
        return j + 1 if source[j:j + 1] == b"'" else min(j, n)
    quote, run, interpolated, verbatim = _csharp_string_opener(source, i)
    if run == 0:
        return i
    if run >= 3:
        end = source.find(b'"' * run, quote + run)
        return n if end == -1 else end + run
    if run == 2:
        return quote + 2
    j = quote + 1
    while j < n:
        ch = source[j:j + 1]
        if verbatim and source.startswith(b'""', j):
            j += 2
        elif ch == b"\\" and not verbatim:
            j += 2
        elif ch == b'"':
            return j + 1
        elif ch == b"\n" and not verbatim:
            return j
        elif interpolated and source.startswith(b"{{", j):
            j += 2
        elif interpolated and ch == b"{":
            depth = 1
            j += 1
            while j < n and depth:
                end = _csharp_token_end(source, j)
                if end > j:
                    j = end
                    continue
                c = source[j:j + 1]
                depth += (c == b"{") - (c == b"}")
                j += 1
        else:
            j += 1
    return n


def _csharp_branch_balanced(text: bytearray, start: int, end: int) -> bool:
    """True when ``{}`` and ``()`` in ``text[start:end]`` each net to zero.

    Comments, char and string literals are skipped.
    """
    src = bytes(text[start:end])
    brace = paren = 0
    j = 0
    while j < len(src):
        tok = _csharp_token_end(src, j)
        if tok > j:
            j = tok
            continue
        ch = src[j:j + 1]
        brace += (ch == b"{") - (ch == b"}")
        paren += (ch == b"(") - (ch == b")")
        j += 1
    return brace == 0 and paren == 0


_CSHARP_NOT_A_TYPE = frozenset({
    b"return", b"new", b"await", b"throw", b"if", b"while", b"for", b"foreach",
    b"switch", b"case", b"using", b"lock", b"catch", b"when", b"is", b"as",
    b"in", b"out", b"ref", b"else", b"yield", b"nameof", b"typeof", b"sizeof",
    b"default", b"var", b"goto", b"fixed", b"checked", b"unchecked", b"and", b"or", b"not",
})


_CSHARP_MEMBER_DECL_RE = re.compile(
    rb"([A-Za-z_][A-Za-z0-9_]*|[>\]?*])\s+([A-Za-z_][A-Za-z0-9_]*)"
    rb"\s*(?:<[^<>(){};]*>)?\s*(\(|\{|=>)"
)


def _csharp_branch_member_sigs(text: bytearray, start: int, end: int) -> set[tuple[bytes, int]]:
    """(name, arity) of the members a branch declares at its own brace depth.

    A heuristic, not a parse: a declaration is an identifier preceded by a
    type-like token (an identifier that is not a statement keyword, or ``>``,
    ``]``, ``?``, ``*``) and followed by ``(`` (arity = top-level commas + 1, 0
    for ``()``) or by ``{``/``=>`` (a property or type, arity -1). Both branches
    of a group sit at the same place in the file, so a shared (name, arity)
    means the same member of the same type is declared twice.
    """
    src = bytes(text[start:end])
    # Mask comments and literals so they never look like code.
    masked = bytearray(src)
    j = 0
    while j < len(src):
        tok = _csharp_token_end(src, j)
        if tok > j:
            masked[j:tok] = src[j:tok].translate(_CSHARP_BLANK_TABLE)
            j = tok
        else:
            j += 1
    code = bytes(masked)
    depth_at = []
    d = 0
    for ch in code:
        depth_at.append(d)
        if ch == 0x7B:
            d += 1
        elif ch == 0x7D:
            d -= 1
    sigs: set[tuple[bytes, int]] = set()
    for m in _CSHARP_MEMBER_DECL_RE.finditer(code):
        if depth_at[m.start(2)] != 0 or m.group(1) in _CSHARP_NOT_A_TYPE:
            continue
        name = m.group(2)
        if m.group(3) != b"(":
            sigs.add((name, -1))
            continue
        k = m.end(3)
        level, angle, commas, empty = 1, 0, 0, True
        while k < len(code) and level:
            c = code[k:k + 1]
            if c in (b"(", b"[", b"{"):
                level += 1
            elif c in (b")", b"]", b"}"):
                level -= 1
            elif c == b"<":
                angle += 1
            elif c == b">":
                angle = max(0, angle - 1)
            elif c == b"," and level == 1 and angle == 0:
                commas += 1
            if level and not c.isspace():
                empty = False
            k += 1
        sigs.add((name, 0 if empty else commas + 1))
    return sigs


def _blank_csharp_preprocessor(source: bytes) -> bytes | None:
    """Blank C# preprocessor directives and the ``#if`` branches that derail parsing, or None.

    tree-sitter-c-sharp parses the raw text, directives and all branches
    together. Its error recovery around a directive can close the enclosing
    class early, so every later member loses its type owner, its field typing
    and its calls.

    Every directive line (``#if``/``#elif``/``#else``/``#endif``, and also
    ``#region``, ``#pragma``, ``#nullable``, ``#define`` ...) is blanked. The
    first branch of each ``#if`` group is always kept. A later ``#elif`` /
    ``#else`` branch is kept too, so members that exist only there (an
    older-framework fallback) stay in the graph (#2631), unless keeping it
    would derail the parse:

    * its ``{}`` or ``()`` do not net to zero on their own (``class A : B {``
      ``#else`` ``class A {``), or
    * it declares a member (name + arity) that a kept branch of the same group
      already declares (``void Write(Span<char> s)`` ``#else``
      ``void Write(string s)`` sharing one body).

    Nested groups are decided first, so an outer branch is judged on what is
    left of it. No symbols are evaluated. Measured against the compiler on
    Newtonsoft.Json, Dapper and AutoMapper.

    The rewrite is **byte-length preserving**: removed bytes become spaces and
    every ``\\n``/``\\r`` is kept, so every remaining byte keeps its line and
    column and source locations stay accurate (the #2876 contract).

    A ``#`` line inside a comment or a multi-line string is not a directive;
    comments and string literals are skipped while looking for line starts.
    Returns None when the file has no directive.
    """
    n = len(source)
    # (line_start, line_end, keyword) for every directive line.
    directives: list[tuple[int, int, bytes]] = []
    i = 0
    while i < n:
        # i is at a line start here.
        p = i
        while p < n and source[p:p + 1] in (b" ", b"\t", b"\v", b"\f"):
            p += 1
        if source[p:p + 1] == b"#":
            nl = source.find(b"\n", p)
            end = n if nl == -1 else nl
            k = p + 1
            while k < end and source[k:k + 1] in (b" ", b"\t"):
                k += 1
            w = k
            while w < end and source[w:w + 1].isalpha():
                w += 1
            directives.append((i, end, source[k:w]))
            i = end + 1
            continue
        # Walk the line as code; a comment or string may run past its end.
        j = p
        while j < n:
            ch = source[j:j + 1]
            if ch == b"\n":
                break
            end = _csharp_token_end(source, j)
            if end > j:
                j = end
            elif ch in (b"$", b"@"):
                # Resume past the whole `$`/`@` run (see _csharp_string_opener).
                j = max(j + 1, _csharp_string_opener(source, j)[0])
            else:
                j += 1
        i = j + 1
    if not directives:
        return None

    out = bytearray(source)

    def blank(start: int, end: int) -> None:
        out[start:end] = source[start:end].translate(_CSHARP_BLANK_TABLE)

    def keep(branch: int, bodies: list[tuple[int, int]], kept: list[int]) -> bool:
        if branch == 0:
            return True
        start, end = bodies[branch]
        if not _csharp_branch_balanced(out, start, end):
            return False
        sigs = _csharp_branch_member_sigs(out, start, end)
        return not any(sigs & _csharp_branch_member_sigs(out, *bodies[k]) for k in kept)

    # Each open #if group: the (directive start, directive end) of its #if and
    # of every #elif/#else seen so far.
    stack: list[list[tuple[int, int]]] = []

    def close(heads: list[tuple[int, int]], endif_start: int) -> None:
        bodies = [(heads[k][1], heads[k + 1][0] if k + 1 < len(heads) else endif_start)
                  for k in range(len(heads))]
        kept: list[int] = []
        for k in range(len(bodies)):
            if keep(k, bodies, kept):
                kept.append(k)
            else:
                blank(*bodies[k])

    for start, end, word in directives:
        blank(start, end)
        if word == b"if":
            stack.append([(start, end)])
        elif word in (b"elif", b"else") and stack:
            stack[-1].append((start, end))
        elif word == b"endif" and stack:
            close(stack.pop(), start)
    # An unterminated #if runs to the end of the file.
    while stack:
        close(stack.pop(), n)
    return bytes(out)


def extract_csharp(path: Path) -> dict:
    """Extract C# type declarations, methods, namespaces, and usings from a .cs file."""
    source_override = None
    try:
        # Decoded like every other read (#4145): the blanked bytes below become
        # the parse input, so raw Windows-1252 bytes here would bypass the
        # decoder whenever the file has a directive (a bare `#region` is enough).
        source = _read_source_bytes(path)
    except OSError:
        source = None
    if source is not None:
        source_override = _blank_csharp_preprocessor(source)
        source_override = _normalize_csharp_verbatim_interpolation(
            source_override or source
        ) or source_override
        source_override = _escape_csharp_contextual_names(
            source_override or source
        ) or source_override
    return _extract_generic(path, _CSHARP_CONFIG, source_override=source_override)


# tree-sitter-kotlin 1.1.0 (the bundled grammar) predates explicit backing
# fields (Kotlin 2.2, KEEP-278): a property written as
#     val state: StateFlow<S>
#         field = MutableStateFlow(S())
# collapses into an ERROR region that can swallow the rest of the file —
# one real-world case lost lines 74-1324 of a 1482-line file to a single
# `field =`, and with them every symbol after it. Blanking the `field`
# keyword (spaces, so line/column positions survive) turns the declaration
# into a plain initialized property, which the grammar does know; the
# symbol, its type references and the initializer's calls are preserved.
# Same contract as the Swift rewrite below (#3376): the rewrite is kept
# only when the whole file then parses cleanly; a file that already parses,
# or that still has errors afterwards, is left untouched. Only `field`
# tokens on lines intersecting an ERROR region are blanked, so the `field`
# assignments inside custom accessors — which the grammar parses fine —
# are never touched.
_KOTLIN_BACKING_FIELD_LINE = re.compile(rb"^([ \t]*)field([ \t]*=)")


def _kotlin_error_line_spans(root) -> list[tuple[int, int]]:
    """(first, last) 0-based line numbers covered by each ERROR node."""
    spans: list[tuple[int, int]] = []

    def walk(node) -> None:
        if node.type == "ERROR":
            spans.append((node.start_point[0], node.end_point[0]))
            return
        for child in node.children:
            walk(child)

    walk(root)
    return spans


def _normalize_kotlin_explicit_backing_fields(source: bytes):
    """Return ``(source, tree)`` for extraction, or None if Kotlin is unavailable.

    When the original parse has errors and blanking the explicit-backing-field
    ``field`` keywords inside the ERROR regions makes the file parse cleanly,
    the rewritten bytes and that clean tree are returned. Otherwise the
    original source and its already-parsed tree are returned, so a clean file
    is not parsed again.
    """
    parser, parser_error = _get_parser(
        _KOTLIN_CONFIG.ts_module, _KOTLIN_CONFIG.ts_language_fn
    )
    if parser is None or parser_error is not None:
        return None
    original = parser.parse(source)
    if not original.root_node.has_error:
        return source, original
    spans = _kotlin_error_line_spans(original.root_node)
    if not spans:
        return source, original
    error_lines: set[int] = set()
    for first, last in spans:
        error_lines.update(range(first, last + 1))
    lines = source.split(b"\n")
    changed = False
    for i, line in enumerate(lines):
        if i not in error_lines:
            continue
        m = _KOTLIN_BACKING_FIELD_LINE.match(line)
        if m:
            lines[i] = m.group(1) + b"     " + line[len(m.group(1)) + 5:]
            changed = True
    if not changed:
        return source, original
    fixed = b"\n".join(lines)
    fixed_tree = parser.parse(fixed)
    if fixed_tree.root_node.has_error:
        return source, original
    return fixed, fixed_tree


def extract_kotlin(path: Path) -> dict:
    """Extract classes, objects, functions, and imports from a .kt/.kts file."""
    try:
        source = _read_source_bytes(path)
    except OSError:
        return _extract_generic(path, _KOTLIN_CONFIG)
    # Same trailing-newline pad as `extract_swift`, so the reused tree
    # matches the source we pass as `source_override`.
    if source and not source.endswith(b"\n"):
        source = source + b"\n"
    prepared = _normalize_kotlin_explicit_backing_fields(source)
    if prepared is None:
        return _extract_generic(path, _KOTLIN_CONFIG, source_override=source)
    source, tree = prepared
    return _extract_generic(path, _KOTLIN_CONFIG, source_override=source, tree=tree)


def extract_scala(path: Path) -> dict:
    """Extract classes, objects, functions, and imports from a .scala file."""
    return _extract_generic(path, _SCALA_CONFIG)


_PHP_SCRIPT_RE = re.compile(
    r"<script\b(?:\"[^\"]*\"|'[^']*'|[^>\"'])*>([\s\S]*?)</script\s*>",
    re.IGNORECASE,
)


def _php_mask_to_script_blocks(src: str) -> tuple[str, bool]:
    """Blank everything outside inline ``<script>`` bodies, keeping line numbers.

    tree-sitter-php treats non-PHP spans (including inline ``<script>`` blocks)
    as opaque text, so JS declared there is invisible to the PHP grammar (#2320).
    Mirrors :func:`_vue_mask_non_script`'s approach: replace every character
    outside a script body with a space (preserving ``\\r``/``\\n`` so source
    locations still line up), leaving only the script content for a JS parse.
    A ``<script src="…"></script>`` with no body masks to an empty region,
    which parses as empty JS and contributes nothing — no special-casing needed.
    Returns ``(masked_source, had_script)``; the caller skips the JS pass
    entirely when ``had_script`` is False.
    """
    def _blank(s: str) -> str:
        return re.sub(r"[^\r\n]", " ", s)

    out: list[str] = []
    pos = 0
    had_script = False
    for m in _PHP_SCRIPT_RE.finditer(src):
        had_script = True
        out.append(_blank(src[pos:m.start(1)]))  # everything up to and including <script ...>
        out.append(m.group(1))                    # script body, verbatim
        out.append(_blank(src[m.end(1):m.end()]))  # </script> and any trailing part of the match
        pos = m.end()
    if not had_script:
        return src, False
    out.append(_blank(src[pos:]))
    return "".join(out), True


# tree-sitter-php (the pinned <0.25 and 0.25.1 alike) has no PHP 8.5 `(void)`
# cast and cannot parse a cast applied directly to `match (...)`: the statement
# becomes an ERROR node, can lose its call, and the file is reported as partially
# extracted (#4202). Blanking just the cast keeps the call or match after it.
_PHP_UNPARSED_CAST_RE = re.compile(
    rb"\(\s*void\s*\)|\(\s*(?:string|int|integer|float|double|real|bool|boolean"
    rb"|array|object|binary)\s*\)(?=\s*match\s*\()",
    re.IGNORECASE,
)
_PHP_NON_CODE = frozenset({"comment", "string", "encapsed_string", "heredoc", "nowdoc", "text"})


def _php_blank_unparsed_casts(source: bytes) -> bytes:
    """Blank `(void)` casts and casts on `match` to spaces, outside strings and
    comments, keeping every byte offset and line number (#4202)."""
    matches = list(_PHP_UNPARSED_CAST_RE.finditer(source))
    if not matches:
        return source
    import tree_sitter_php
    from tree_sitter import Language, Parser
    root = Parser(Language(tree_sitter_php.language_php())).parse(source).root_node
    out = bytearray(source)
    for m in matches:
        node = root.descendant_for_byte_range(m.start(), m.start() + 1)
        while node is not None and node.type not in _PHP_NON_CODE:
            node = node.parent
        if node is None:
            out[m.start():m.end()] = re.sub(rb"[^\r\n]", b" ", m.group())
    return bytes(out)


def extract_php(path: Path) -> dict:
    """Extract classes, functions, methods, namespace uses, and calls from a .php file.

    Also parses any inline ``<script>`` blocks as JavaScript (#2320): the PHP
    grammar sees those spans as opaque markup, so a page mixing PHP with
    client-side JS previously indexed only its PHP half. The JS pass masks
    everything else to blanks (preserving line numbers) and reuses the same
    file node id, so JS symbols land under the one file node like any other
    PHP symbol; a same-name PHP/JS collision (rare — different languages,
    same file) is resolved by keeping the PHP node, since PHP is the file's
    primary language, and dropping every JS edge that touches the id the
    dropped JS node would have used, so no edge from the discarded symbol
    is left to silently attach to the unrelated PHP node sharing its id.
    """
    try:
        source = _php_blank_unparsed_casts(_read_source_bytes(path))
    except Exception:
        source = None  # let _extract_generic read the file and report errors
    # Every call site, not one per pair: the build folds repeats into `also_seen`.
    result = _extract_generic(path, _PHP_CONFIG, source_override=source, preserve_call_sites=True)
    try:
        src = _read_source_text(path, warn=False)
        masked, had_script = _php_mask_to_script_blocks(src)
        if not had_script:
            return result
        js_result = _extract_generic(path, _JS_CONFIG, source_override=masked.encode("utf-8"))
        # The file node itself always collides by construction -- both passes
        # derive its id from the same path, on purpose, so JS symbols can
        # land under the one PHP file node. That expected collision must not
        # be treated as a dropped-symbol collision below, or every JS edge
        # sourced from the file node (i.e. every top-level JS symbol's own
        # `contains` edge) would be discarded along with it.
        file_node_id = result["nodes"][0]["id"] if result.get("nodes") else None
        existing_ids = {n["id"] for n in result.get("nodes", [])}
        colliding_ids: set = set()
        for n in js_result.get("nodes", []):
            if n["id"] in existing_ids:
                if n["id"] != file_node_id:
                    colliding_ids.add(n["id"])
                continue
            result.setdefault("nodes", []).append(n)
            existing_ids.add(n["id"])
        for e in js_result.get("edges", []):
            # A JS node dropped above for colliding with an existing PHP
            # node id must not leave its edges behind -- otherwise an edge
            # meant for the dropped JS symbol silently attaches to the
            # unrelated retained PHP node that happens to share its id.
            if e.get("source") in colliding_ids or e.get("target") in colliding_ids:
                continue
            result.setdefault("edges", []).append(e)
    except Exception:
        pass
    return result


# One level of balanced parens (e.g. `Foo #(Bar #(int))`) — bounded so malformed
# input cannot trigger pathological backtracking.


def extract_lua(path: Path) -> dict:
    """Extract functions, methods, require() imports, and calls from a .lua file."""
    return _extract_generic(path, _LUA_CONFIG)


# tree-sitter-swift 0.7.4 (the newest pin under ``>=0.7,<0.9``) reads a
# contextual-modifier identifier used as a value after ``return`` in a
# ``switch`` case body — ``return prefix + "a"``, ``return prefix.count`` —
# as a declaration modifier waiting for a declaration. The ``switch``
# collapses into ERROR nodes and the file is only partially extracted
# (#5006). Grouping the identifier with parentheses is valid Swift and
# restores a clean parse. The rewrite is kept only when it makes the
# whole file parse cleanly; a file that already parses, or that still has
# errors afterwards, is left untouched (the #3376 fail-closed contract).
# Inserting parentheses is not byte-length preserving; reported locations
# stay on the same line (``source_location`` is line-level).
_SWIFT_ERROR_MODIFIER_TYPES = frozenset({
    "function_modifier",
    "property_modifier",
    "inheritance_modifier",
    "ownership_modifier",
    "member_modifier",
    "visibility_modifier",
    "mutation_modifier",
    "prefix",
    "postfix",
    "infix",
    "open",
    "final",
    "public",
    "private",
    "internal",
    "fileprivate",
    "package",
    "distributed",
    "required",
    "convenience",
    "weak",
    "unowned",
    "mutating",
    "nonmutating",
    "override",
    "optional",
    "dynamic",
    "nonisolated",
    "isolated",
    "static",
    "class",
    "inout",
    "lazy",
    "indirect",
})


_SWIFT_SWITCH_CONTEXT_TYPES = frozenset({
    "switch_statement",
    "switch_entry",
    "switch",
})


def _swift_in_switch_context(node) -> bool:
    """True when ``node`` sits in a switch, including a broken switch parse."""
    current = node
    while current is not None:
        if current.type in ("switch_statement", "switch_entry"):
            return True
        # The #5006 grammar crash collapses `switch kind { ... }` into ERROR,
        # but the `switch` token or a `switch_entry` remains a direct child of
        # that ERROR (or of an enclosing node). Only direct children are
        # checked so a switch elsewhere in the file is not a match.
        for child in current.children:
            if child.type in _SWIFT_SWITCH_CONTEXT_TYPES:
                return True
        current = current.parent
    return False


def _swift_switch_modifier_ranges(root, source: bytes) -> list[tuple[int, int]]:
    """Byte ranges of modifier tokens misread as declarations under ERROR nodes."""
    ranges: list[tuple[int, int]] = []

    def walk(node) -> None:
        if (
            node.parent is not None
            and node.parent.type == "ERROR"
            and (node.type.endswith("_modifier") or node.type in _SWIFT_ERROR_MODIFIER_TYPES)
            and _swift_in_switch_context(node)
        ):
            start, end = node.start_byte, node.end_byte
            if 0 <= start < end <= len(source) and source[start:end].strip():
                ranges.append((start, end))
        for child in node.children:
            walk(child)

    walk(root)
    # A wrapper node and its keyword child can share a range; keep one.
    uniq: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for span in ranges:
        if span not in seen:
            seen.add(span)
            uniq.append(span)
    return uniq


def _normalize_swift_switch_modifier_idents(source: bytes):
    """Return ``(source, tree)`` for extraction, or None if Swift is unavailable.

    When the original parse has errors and wrapping modifier idents inside
    a switch case makes the file parse cleanly, the rewritten bytes and
    that clean tree are returned. Otherwise the original source and its
    already-parsed tree are returned, so a clean file is not parsed again.
    """
    parser, parser_error = _get_parser(
        _SWIFT_CONFIG.ts_module, _SWIFT_CONFIG.ts_language_fn
    )
    if parser is None or parser_error is not None:
        return None
    original = parser.parse(source)
    if not original.root_node.has_error:
        return source, original
    spans = _swift_switch_modifier_ranges(original.root_node, source)
    if not spans:
        return source, original
    # Insert from the end so earlier offsets stay valid. Collected spans
    # are disjoint identifier ranges (identical wrapper/keyword ranges are
    # deduped below); nested ranges do not occur, so original offsets stay
    # correct when inserting right-to-left.
    rewritten = bytearray(source)
    for start, end in sorted(spans, key=lambda s: s[0], reverse=True):
        rewritten[start:end] = b"(" + rewritten[start:end] + b")"
    fixed = bytes(rewritten)
    fixed_tree = parser.parse(fixed)
    if fixed_tree.root_node.has_error:
        return source, original
    return fixed, fixed_tree


def extract_swift(path: Path) -> dict:
    """Extract classes, structs, protocols, functions, imports, and calls from a .swift file."""
    try:
        source = _read_source_bytes(path)
    except OSError:
        return _extract_generic(path, _SWIFT_CONFIG)
    # Same trailing-newline pad as `_extract_generic`, so the reused tree
    # matches the source we pass as `source_override`.
    if source and not source.endswith(b"\n"):
        source = source + b"\n"
    prepared = _normalize_swift_switch_modifier_idents(source)
    if prepared is None:
        return _extract_generic(path, _SWIFT_CONFIG, source_override=source)
    source, tree = prepared
    return _extract_generic(path, _SWIFT_CONFIG, source_override=source, tree=tree)


# ── Julia extractor (custom walk) ────────────────────────────────────────────


# ── Go extractor (custom walk) ────────────────────────────────────────────────


# ── Rust extractor (custom walk) ──────────────────────────────────────────────

# Common Rust trait/stdlib method names that appear in virtually every codebase.
# Resolving these cross-file produces spurious INFERRED edges across crate
# boundaries (issue #908) — skip them from the unresolved-call queue entirely.


# ── Zig ───────────────────────────────────────────────────────────────────────


# ── PowerShell ────────────────────────────────────────────────────────────────


# ── PowerShell manifest (.psd1) ──────────────────────────────────────────────

# Keys in a .psd1 whose values are module names/paths we treat as imports.


# ── Cross-file import resolution ──────────────────────────────────────────────


def _canonicalize_csharp_namespace_nodes(all_nodes: list[dict], all_edges: list[dict]) -> None:
    """Collapse duplicate C# namespace node entries to one canonical node per label."""
    by_label: dict[str, list[dict]] = {}
    for node in all_nodes:
        if node.get("type") != "namespace":
            continue
        label = node.get("label")
        if isinstance(label, str):
            by_label.setdefault(label, []).append(node)

    remap: dict[str, str] = {}
    drop_node_ids: set[int] = set()
    for group in by_label.values():
        if len(group) < 2:
            continue
        canonical = sorted(
            group,
            key=lambda node: (
                str(node.get("source_file") or ""),
                str(node.get("source_location") or ""),
                str(node.get("id") or ""),
            ),
        )[0]
        canonical_id = canonical.get("id")
        for node in group:
            if node is canonical:
                continue
            drop_node_ids.add(id(node))
            dup_id = node.get("id")
            if isinstance(dup_id, str) and isinstance(canonical_id, str):
                remap[dup_id] = canonical_id

    if remap:
        for edge in all_edges:
            if edge.get("source") in remap:
                edge["source"] = remap[str(edge["source"])]
            if edge.get("target") in remap:
                edge["target"] = remap[str(edge["target"])]

    if drop_node_ids:
        all_nodes[:] = [node for node in all_nodes if id(node) not in drop_node_ids]


# Languages whose identifiers are case-insensitive, so cross-file name resolution
# may fold case. Everywhere else, case is semantic (`Path` the class vs `PATH` the
# env var are distinct) and folding manufactures false edges / super-hubs (#1581).
_CASE_INSENSITIVE_EXTS = frozenset({
    ".php", ".phtml", ".php3", ".php4", ".php5", ".php7", ".phps",  # PHP fns/classes
    ".sql",                                                          # SQL identifiers
    ".nim", ".nims", ".nimble",                                      # Nim (style-insensitive)
    ".cbl", ".cob", ".cobol", ".cpy",
    ".vb",
})


def _lang_is_case_insensitive(source_file: object) -> bool:
    """True when the file's language resolves identifiers case-insensitively (#1581)."""
    if not source_file:
        return False
    return effective_suffix(str(source_file)).lower() in _CASE_INSENSITIVE_EXTS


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
    ".ino": "native",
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
    ".sh": "shell", ".bash": "shell", ".zsh": "shell",
    ".ps1": "powershell", ".psm1": "powershell", ".psd1": "powershell",
}


def _is_yaml_source(source_file: object) -> bool:
    """Whether a node comes from a YAML file, whose keys the YAML extractor emits."""
    return bool(source_file) and effective_suffix(str(source_file)).lower() in (".yaml", ".yml")


def _lang_family(source_file: object) -> str | None:
    """Interop family of the file's language, or None when unknown/not code."""
    if not source_file:
        return None
    return _LANG_FAMILY_BY_EXT.get(effective_suffix(str(source_file)).lower())


# A language's own built-in throwable hierarchy, keyed by the interop family of
# the file that names it. `class FooApiException extends \Exception` in PHP means
# PHP's global `Exception`, so a same-named class defined in a file of ANOTHER
# family cannot be what it refers to (#2812). Scoped to built-in throwables on
# purpose: they are the names every language ships and every corpus subclasses,
# while a name a corpus commonly defines itself would suppress a real supertype
# edge. `_LANGUAGE_BUILTIN_GLOBALS` covers the adjacent call-target case and is
# deliberately separate — a flat set consulted at call sites, neither per-family
# nor consulted by supertype resolution.
_LANGUAGE_BUILTIN_BASE_CLASSES: dict[str, frozenset[str]] = {
    "php": frozenset({
        "Throwable", "Exception", "ErrorException", "Error", "TypeError",
        "ValueError", "ArgumentCountError", "ArithmeticError",
        "DivisionByZeroError", "RuntimeException", "LogicException",
        "InvalidArgumentException", "DomainException", "LengthException",
        "OutOfRangeException", "OutOfBoundsException", "RangeException",
        "OverflowException", "UnderflowException", "UnexpectedValueException",
        "BadFunctionCallException", "BadMethodCallException", "JsonException",
    }),
    "jvm": frozenset({
        "Throwable", "Exception", "RuntimeException", "Error",
        "IllegalArgumentException", "IllegalStateException",
        "UnsupportedOperationException", "IndexOutOfBoundsException",
        "NullPointerException", "IOException",
    }),
    "python": frozenset({
        "BaseException", "Exception", "ValueError", "TypeError", "KeyError",
        "IndexError", "RuntimeError", "NotImplementedError", "AttributeError",
        "OSError", "IOError", "StopIteration", "Warning", "UserWarning",
        "DeprecationWarning",
    }),
    "jsts": frozenset({
        "Error", "TypeError", "RangeError", "SyntaxError", "ReferenceError",
        "EvalError", "URIError", "AggregateError",
    }),
    "dotnet": frozenset({
        "Exception", "ApplicationException", "SystemException",
        "ArgumentException", "ArgumentNullException",
        "ArgumentOutOfRangeException", "InvalidOperationException",
        "NotImplementedException", "NotSupportedException",
    }),
    "ruby": frozenset({
        "Exception", "StandardError", "RuntimeError", "ArgumentError",
        "TypeError", "NameError", "NoMethodError", "IOError",
    }),
}

# Folded companion, for referrers whose language resolves identifiers
# case-insensitively (#1581) — PHP `extends \exception` names the same built-in
# as `extends \Exception`. Mirrors the `real_by_label` / `real_by_label_ci` pair.
_LANGUAGE_BUILTIN_BASE_CLASSES_CI: dict[str, frozenset[str]] = {
    family: frozenset(name.lower() for name in names)
    for family, names in _LANGUAGE_BUILTIN_BASE_CLASSES.items()
}


def _node_label_key(node: dict, fold: bool = False) -> str:
    label = str(node.get("label", "")).strip()
    # Keep underscores: they are significant identifier characters, so a private
    # `_Response` must not share a key with an external `Response` and absorb its
    # reference during stub rewiring (#4269). Only drop call/generic punctuation
    # (`()`, `<>`, `.`, whitespace) so `Foo()` and `Foo` still match.
    key = label_name(label)
    return key.lower() if fold else key


def _is_top_level_function_definition(node: dict) -> bool:
    """A free/top-level function def (label ``name()``), not a method or type.

    Methods carry a leading dot (``.foo()``) or a qualifier (``Class.foo()``);
    excluding those keeps a bare-name reference from binding to a receiver-scoped
    method, which the receiver-typed resolvers own (#1781).
    """
    label = str(node.get("label", "")).strip()
    return (
        node.get("file_type") == "code"
        and label.endswith(")")
        and not label.startswith(".")
        and "." not in label
    )


def _rewire_unique_stub_nodes(
    nodes: list[dict], edges: list[dict], root: Path | None = None,
    python_unresolved_imports: dict[Path, dict[str, str]] | None = None,
    python_module_alias_files: dict[str, set[str]] | None = None,
) -> None:
    """Map unresolved no-source stubs to a unique real definition with the same label."""
    scan_root = Path(root).resolve() if root is not None else None
    crate_by_dir: dict[Path, str | None] = {}

    def crate_of(source_file: str) -> str | None:
        """The crate a Rust file belongs to: its nearest Cargo.toml with a package
        name, looking no higher than the scan root. A file under none has no crate."""
        if not source_file:
            return None
        path = Path(source_file)
        if not path.is_absolute() and scan_root is not None:
            path = scan_root / path
        directory = path.parent
        walked: list[Path] = []
        crate: str | None = None
        while True:
            if directory in crate_by_dir:
                crate = crate_by_dir[directory]
                break
            walked.append(directory)
            manifest = directory / "Cargo.toml"
            if manifest.is_file() and (crate := package_name(manifest)):
                break
            if directory == scan_root or directory.parent == directory:
                break
            directory = directory.parent
        for seen in walked:  # every directory below a hit shares its crate
            crate_by_dir[seen] = crate
        return crate

    # The crates the corpus contains: a `use` naming one of these is an edge to
    # follow, anything else is a dependency outside the scan (#4699).
    workspace_crates: set[str] = set()
    for node in nodes:
        sf = str(node.get("source_file", ""))
        if sf.endswith(".rs") and (crate := crate_of(sf)):
            workspace_crates.add(crate)

    resolved_by_source: dict[str, Path] = {}

    def _source_path(source_file: object) -> Path:
        key = str(source_file or "")
        resolved = resolved_by_source.get(key)
        if resolved is None:
            path = Path(key)
            if not path.is_absolute() and scan_root is not None:
                path = scan_root / path
            resolved = resolved_by_source[key] = path.resolve()
        return resolved

    # The rewiring below only retargets edges; `nodes` never changes, so the
    # nodes at each resolved path can be found once instead of per edge (#5710).
    nodes_by_path: dict[Path, list[tuple[int, dict]]] | None = None

    def _nodes_at(*paths: Path) -> list[dict]:
        nonlocal nodes_by_path
        if nodes_by_path is None:
            nodes_by_path = {}
            for position, node in enumerate(nodes):
                nodes_by_path.setdefault(
                    _source_path(node.get("source_file")), []).append((position, node))
        hits = [hit for path in dict.fromkeys(paths) for hit in nodes_by_path.get(path, ())]
        return [node for _, node in sorted(hits, key=lambda hit: hit[0])]

    def _module_file_for_name(source_file: object, module: str) -> bool:
        path = Path(str(source_file or ""))
        if path.name == "mod.rs":
            return path.parent.name == module
        return path.stem == module

    def _module_file_nodes(directory: Path, module: str) -> list[dict]:
        expected = {
            (directory / f"{module}.rs").resolve(),
            (directory / module / "mod.rs").resolve(),
        }
        return [
            node for node in _nodes_at(*expected)
            if str(node.get("source_file", "")).endswith(".rs")
            and _module_file_for_name(node.get("source_file"), module)
            and node.get("label") == Path(str(node.get("source_file", ""))).name
            and _source_path(node.get("source_file")) in expected
        ]

    declared_modules_by_file: dict[Path, set[str]] = {}

    def _declared_external_modules(source_path: Path) -> set[str]:
        source_path = source_path.resolve()
        if source_path in declared_modules_by_file:
            return declared_modules_by_file[source_path]
        try:
            import tree_sitter_rust as tsrust
            from tree_sitter import Language, Parser

            source = source_path.read_bytes()
            tree = Parser(Language(tsrust.language())).parse(source)
        except Exception:
            declared_modules_by_file[source_path] = set()
            return declared_modules_by_file[source_path]
        declared_modules_by_file[source_path] = {
            _read_text(name, source)
            for child in tree.root_node.named_children
            if child.type == "mod_item"
            and child.child_by_field_name("body") is None
            and (name := child.child_by_field_name("name")) is not None
        }
        return declared_modules_by_file[source_path]

    def _module_nodes_from(
        base: Path, modules: list[str], parent_file: Path | None,
    ) -> list[dict]:
        """Follow a full Rust module path through `name.rs`/`name/mod.rs` files."""
        if not modules:
            if parent_file is None:
                return []
            return [
                node for node in _nodes_at(parent_file.resolve())
                if node.get("label") == parent_file.name
            ]
        if parent_file is None:
            return []
        current_base = base
        found: list[dict] = []
        for index, module in enumerate(modules):
            if module not in _declared_external_modules(parent_file):
                return []
            found = _module_file_nodes(current_base, module)
            if len(found) != 1:
                return []
            if index < len(modules) - 1:
                parent_file = _source_path(found[0].get("source_file"))
                current_base = (
                    parent_file.parent if parent_file.name == "mod.rs"
                    else parent_file.parent / parent_file.stem
                )
        return found

    def _super_parent_file(origin: str, crate_lib: Path | None) -> Path | None:
        source = _source_path(origin)
        if crate_lib is None or source == crate_lib:
            return None
        if source.parent == crate_lib.parent:
            return crate_lib
        containing_module = source.parent.name
        parents = _module_file_nodes(source.parent.parent, containing_module)
        if len(parents) == 1:
            return _source_path(parents[0].get("source_file"))
        return None

    libs_by_crate: dict[str, list[Path]] = {}

    def _lib_file_for_crate(crate: str, origin: str) -> Path | None:
        if crate not in libs_by_crate:
            libs_by_crate[crate] = [
                _source_path(node.get("source_file"))
                for node in nodes
                if node.get("label") == "lib.rs"
                and str(node.get("source_file", "")).endswith(".rs")
                and crate_of(str(node.get("source_file", ""))) == crate
            ]
        libs = libs_by_crate[crate]
        if len(libs) == 1:
            return libs[0]
        own_path = _source_path(origin)
        return own_path if own_path.name == "lib.rs" and crate_of(origin) == crate else None

    def _unmanifested_module_nodes(
        origin: str, modules: list[str], root_name: str,
    ) -> list[dict]:
        """Resolve only modules declared along the containing lib.rs module path."""
        source = _source_path(origin)
        directory = source.parent
        lib_path: Path | None = None
        while True:
            candidate = directory / "lib.rs"
            if candidate.is_file():
                lib_path = candidate.resolve()
                break
            if scan_root is not None and directory.resolve() == scan_root:
                break
            parent = directory.parent
            if parent == directory:
                break
            directory = parent
        if lib_path is None:
            return []

        current_file = lib_path
        current_base = lib_path.parent
        if root_name == "super":
            current_file = _super_parent_file(origin, lib_path)
            if current_file is None:
                return []
            current_base = source.parent.parent if source.name == "mod.rs" else source.parent
        elif root_name == "self":
            current_file = source
            current_base = (
                source.parent if source.name in ("lib.rs", "main.rs", "mod.rs")
                else source.parent / source.stem
            )
        for index, module in enumerate(modules):
            if module not in _declared_external_modules(current_file):
                return []
            found = _module_file_nodes(current_base, module)
            if len(found) != 1:
                return []
            if index < len(modules) - 1:
                current_file = _source_path(found[0].get("source_file"))
                current_base = (
                    current_file.parent if current_file.name == "mod.rs"
                    else current_file.parent / current_file.stem
                )
        return found if modules else [
            node for node in _nodes_at(lib_path)
        ]

    # A module import's final segment is not a Rust declaration label (the file
    # node is labelled `module.rs`), so symbol-name rewiring cannot reach it.
    # Resolve module-only paths for plain imports and grouped bindings through
    # the same declaration-aware file lookup.
    for edge in edges:
        info = edge.get("_rust_use_module_path")
        if not isinstance(info, dict):
            continue
        root_name = str(info.get("root", ""))
        segments = info.get("segments")
        if (
            not root_name or info.get("absolute")
            or not isinstance(segments, list)
            or not segments
            or not all(isinstance(item, str) for item in segments)
        ):
            continue
        origin = str(edge.get("source_file", ""))
        own = crate_of(origin) if origin.endswith(".rs") else None
        normalized_root = root_name.replace("-", "_")
        modules = list(segments[1:])
        local_root = False
        if root_name in ("crate", "self", "super"):
            if own is None:
                candidates = _unmanifested_module_nodes(origin, modules, root_name)
                if len(candidates) == 1 and isinstance(candidates[0].get("id"), str):
                    edge["target"] = candidates[0]["id"]
                continue
            target_crate = own
        elif own is not None and normalized_root == own:
            target_crate = own
        elif normalized_root in workspace_crates:
            target_crate = normalized_root
        elif own is None:
            candidates = _unmanifested_module_nodes(origin, modules, root_name)
            if len(candidates) == 1 and isinstance(candidates[0].get("id"), str):
                edge["target"] = candidates[0]["id"]
            continue
        elif root_name in _declared_external_modules(_source_path(origin)):
            # A leading segment declared beside this use is a local module path.
            target_crate = own
            modules = list(segments)
            local_root = True
        else:
            continue  # an external crate path must not bind to a local module

        if root_name == "super":
            source = _source_path(origin)
            crate_lib = _lib_file_for_crate(str(target_crate), origin)
            parent_file = _super_parent_file(origin, crate_lib)
            if parent_file is None:
                continue
            base = source.parent.parent if source.name == "mod.rs" else source.parent
        elif root_name == "self":
            source = _source_path(origin)
            parent_file = source
            base = (
                source.parent if source.name in ("lib.rs", "main.rs", "mod.rs")
                else source.parent / source.stem
            )
        elif local_root:
            source = _source_path(origin)
            parent_file = source
            base = (
                source.parent if source.name in ("lib.rs", "main.rs", "mod.rs")
                else source.parent / source.stem
            )
        else:
            lib_file = _lib_file_for_crate(str(target_crate), origin)
            if lib_file is None:
                continue
            parent_file = lib_file
            base = lib_file.parent
        candidates = _module_nodes_from(base, modules, parent_file)
        if len(candidates) == 1 and isinstance(candidates[0].get("id"), str):
            edge["target"] = candidates[0]["id"]

    # A crate can re-export another crate's item (`pub use core::Thing;`), so an
    # import that names the re-exporting crate reaches the defining one (#4699).
    # Keyed by (re-exporting crate, imported label) -> crates it re-exports from.
    reexports: dict[tuple[str, str], set[str]] = {}
    for edge in edges:
        info = edge.get("_rust_pub_use")
        if not isinstance(info, dict):
            # Nothing to do for a non-Rust edge; resolving its crate used to
            # happen first and cost a Path build + a walk-up probe per edge on
            # every corpus, Rust or not.
            continue
        owner = crate_of(str(edge.get("source_file", "")))
        if owner is None:
            continue
        root = str(info.get("root", ""))
        if root != "crate":
            reexports.setdefault((owner, str(info.get("label", ""))), set()).add(root)
    for _ in range(len(workspace_crates)):  # follow `pub use` chains across crates
        changed = False
        for (crate, label), targets in tuple(reexports.items()):
            more = {
                deep for root in tuple(targets)
                for deep in reexports.get((root, label), ())
            }
            if not more <= targets:
                targets |= more
                changed = True
        if not changed:
            break

    def in_stub_crate(stub: dict, candidates: list[dict]) -> list[dict]:
        """Keep the candidates that live in a crate the stub's `use` names.

        `_rust_use_roots` holds the first segment of every `use` binding the
        stub's name, with `crate` standing for this file's own crate. A stub
        with no Cargo.toml above it, or a candidate with none, keeps v8's
        label-only binding: without a manifest there is no crate to scope by.
        A crate the `use` names may re-export the item from another crate, so
        those crates count too — but only after the named crate itself, which
        always wins when it has the definition.
        """
        origin = str(stub.get("origin_file", ""))
        own = crate_of(origin) if origin.endswith(".rs") else None
        if own is None:
            return candidates
        roots = stub.get("_rust_use_roots") or ["crate"]
        label = str(stub.get("label", ""))
        named = {own if root == "crate" else root for root in roots} & workspace_crates
        allowed = set(named)
        for root in named:
            allowed |= reexports.get((root, label), set())

        def keep(crates: set[str]) -> list[dict]:
            return [
                candidate for candidate in candidates
                if not str(candidate.get("source_file", "")).endswith(".rs")
                or crate_of(str(candidate.get("source_file", ""))) in (crates | {None})
            ]

        scoped_named = keep(named)
        return scoped_named if len(scoped_named) == 1 else keep(allowed)

    real_by_label: dict[str, list[dict]] = {}       # exact-case type-like (all languages)
    real_by_label_ci: dict[str, list[dict]] = {}    # case-INSENSITIVE-language reals only
    func_by_label: dict[str, list[dict]] = {}       # top-level function defs (#1781)
    stubs: list[dict] = []

    for node in nodes:
        key = _node_label_key(node)
        if not key:
            continue
        if node.get("source_file"):
            if _is_type_like_definition(node):
                # Match stubs case-SENSITIVELY: a `Path` reference must not rewire to a
                # `PATH` env var (#1581). Fold only for genuinely case-insensitive
                # languages, where `foo` legitimately resolves to `Foo`.
                real_by_label.setdefault(key, []).append(node)
                if _lang_is_case_insensitive(node.get("source_file")):
                    real_by_label_ci.setdefault(
                        _node_label_key(node, fold=True), []).append(node)
            elif _is_top_level_function_definition(node):
                func_by_label.setdefault(key, []).append(node)
            continue
        if node.get("_cpp_std"):
            continue  # the standard library's own type: never a project symbol (#5219)
        stubs.append(node)
    # A stub whose id a definition already holds is that definition: an incremental
    # run sees both when the definition sits in an unchanged file. Rewiring it by
    # label would move the definition's own edges to a same-named neighbour.
    defined_ids = {node.get("id") for node in nodes if node.get("source_file")}
    stubs = [stub for stub in stubs if stub.get("id") not in defined_ids]

    # Language families referencing each stub, for the function-merge guard (#1781):
    # a cross-module `references` edge to a function used to dangle on a sourceless
    # name-only stub because functions were excluded as rewire targets. We now allow
    # a UNIQUE function definition to absorb it, but only when it shares a language
    # family with the stub's referrers — so a Python `get_db` reference can't bind to
    # a unique Go `get_db()` (mirrors the #1718/#1749 interop guard).
    stub_ids = {str(s.get("id")) for s in stubs if s.get("id")}
    stub_families: dict[str, set] = {}
    supertype_stub_ids: set[str] = set()  # stubs used as a base type — never a function
    _SUPERTYPE_RELATIONS = {"inherits", "implements", "extends"}
    for edge in edges:
        rel = edge.get("relation")
        for endpoint in ("source", "target"):
            nid = edge.get(endpoint)
            if nid in stub_ids:
                fam = _lang_family(edge.get("source_file"))
                if fam is not None:
                    stub_families.setdefault(str(nid), set()).add(fam)
                # A stub referenced as a supertype must resolve to a class/type,
                # not a same-named function (you don't inherit from a function).
                if endpoint == "target" and rel in _SUPERTYPE_RELATIONS:
                    supertype_stub_ids.add(str(nid))

    remap: dict[str, str] = {}
    # #5240: every crate's `use crate::…::X` points at the same bare stub id, but each
    # stub resolves within its own file's crate. A Rust edge takes its own file's
    # answer, so one crate's X is never handed to another crate.
    file_remap: dict[tuple[str, str], str | None] = {}
    for stub in stubs:
        stub_id = str(stub.get("id", ""))
        if not stub_id:
            continue
        module = stub.get("_python_annotation_module")
        if module:
            files = (python_module_alias_files or {}).get(_make_id(module), set())
            if len(files) == 1:
                matches = [
                    c for c in real_by_label.get(_node_label_key(stub), [])
                    if str(_resolve_cached(c["source_file"])) in files
                ]
                if len(matches) == 1:
                    remap[stub_id] = matches[0]["id"]
            continue
        qualifier = stub.get("_cpp_qualifier")
        if isinstance(qualifier, str) and qualifier:
            # #5219: `Clock::duration` binds only to a definition whose qualified
            # name ends with `Clock::duration`. A same-labelled node without that
            # qualifier (a field `duration` of an unrelated struct) is not it, and
            # no case-insensitive or function fallback applies.
            qualified = [
                c for c in real_by_label.get(_node_label_key(stub), [])
                if isinstance(c.get("_cpp_qualified"), str)
                and _cpp_qualified_matches(c["_cpp_qualified"], qualifier, str(stub.get("label", "")))
            ]
            target_id = qualified[0].get("id") if len(qualified) == 1 else None
            if isinstance(target_id, str) and target_id and target_id != stub_id:
                remap[stub_id] = target_id
            continue
        candidates = in_stub_crate(stub, real_by_label.get(_node_label_key(stub), []))
        if stub_families.get(stub_id):
            # A YAML mapping key (`command:` in a docker-compose file) is data,
            # not a definition code can name: a stub referenced from code never
            # binds to one, so a Typer `@app.command()` no longer lands on it.
            candidates = [c for c in candidates if not _is_yaml_source(c.get("source_file"))]
        if len(candidates) > 1 and all(
            _lang_family(c.get("source_file")) == "rust" for c in candidates
        ):
            # #4283: a Rust type with `impl` blocks in other files has one node per
            # file, but only its struct/enum/trait declaration carries
            # `_rust_declaration_count`. Exactly one declaration in total is one
            # type, so bind to it. Two or more (in separate nodes, or folded into
            # one node by same-file inline modules) stay ambiguous and keep the
            # stub, the same rule as the split-impl-block pass. The marker only
            # tells a Rust declaration from a Rust impl block, so a same-named
            # candidate in another language leaves the stub alone.
            declared = [c for c in candidates if c.get("_rust_declaration_count")]
            if len(declared) == 1 and declared[0].get("_rust_declaration_count") == 1:
                candidates = declared
        if len(candidates) != 1:
            # No unique exact type match — fall back to a case-insensitive match, but
            # only against case-insensitive-language definitions (so a case-sensitive
            # `PATH` can never absorb a `Path` reference).
            candidates = in_stub_crate(
                stub, real_by_label_ci.get(_node_label_key(stub, fold=True), []))
        if len(candidates) != 1:
            # #1781: no unique type — try a unique top-level FUNCTION definition,
            # gated by (a) the stub not being used as a supertype and (b) a
            # language-family match with the stub's referrers.
            fcands = in_stub_crate(stub, func_by_label.get(_node_label_key(stub), []))
            if len(fcands) == 1 and stub_id not in supertype_stub_ids:
                fams = stub_families.get(stub_id, set())
                cand_fam = _lang_family(fcands[0].get("source_file"))
                if not fams or cand_fam is None or cand_fam in fams:
                    candidates = fcands
        resolved: str | None = None
        if len(candidates) == 1:
            target_id = candidates[0].get("id")
            if isinstance(target_id, str) and target_id and target_id != stub_id:
                resolved = target_id
        origin = str(stub.get("origin_file", ""))
        if origin.endswith(".rs"):
            # Two stubs of one file that disagree leave that file's edges unbound.
            key = (stub_id, origin)
            file_remap[key] = resolved if file_remap.get(key, resolved) == resolved else None
        if resolved is not None:
            remap[stub_id] = resolved

    # SQL: a table no file defines is one table however many files read it, so the
    # per-file stubs of one name fold into a single node.
    sql_stubs: dict[str, list[str]] = {}
    real_by_id = {node.get("id"): node for node in nodes if node.get("source_file")}
    for stub in stubs:
        stub_id = str(stub.get("id", ""))
        if not stub_id or not str(stub.get("origin_file", "")).lower().endswith(".sql"):
            continue
        if _lang_family(real_by_id.get(remap.get(stub_id), {}).get("source_file")) not in (None, "sql"):
            del remap[stub_id]  # a same-named definition in another language is not this table
        if stub_id not in remap:
            sql_stubs.setdefault(_sql_norm_ident(str(stub.get("label", ""))), []).append(stub_id)
    for stub_ids in sql_stubs.values():
        survivor = min(stub_ids)  # not the first seen: that would follow the file order
        for stub_id in stub_ids:
            if stub_id != survivor:
                remap[stub_id] = survivor

    if not remap:
        return

    by_id = {node.get("id"): node for node in nodes if node.get("id")}
    csharp_scoped_relations = {"inherits", "implements", "references", "imports"}

    def _names_own_builtin_base(edge: dict, stub_id: str, remapped_id: str) -> bool:
        r"""#2812: `class FooApiException extends \Exception` names PHP's own global
        built-in, so a same-named class defined in another language cannot be what
        it refers to — yet the bare name was scoped by nothing and the unique
        TypeScript `Exception` absorbed the stub, leaving a PHP class inheriting
        from a TS one.

        Decided per EDGE rather than per stub: one sourceless `Exception` stub
        collects referrers from every language that names it, and the TypeScript
        referrers must still rewire onto the TypeScript class.

        `_cross_language_candidate` is the same per-edge rule for every label
        (#2207). A missing base stays on the stub instead of attaching to a
        same-named type in another language.
        """
        if edge.get("relation") not in _SUPERTYPE_RELATIONS:
            return False
        edge_fam = _lang_family(edge.get("source_file"))
        if edge_fam is None:
            return False
        label = str(by_id.get(stub_id, {}).get("label", "")).strip()
        if _lang_is_case_insensitive(edge.get("source_file")):
            builtins = _LANGUAGE_BUILTIN_BASE_CLASSES_CI.get(edge_fam, frozenset())
            label = label.lower()
        else:
            builtins = _LANGUAGE_BUILTIN_BASE_CLASSES.get(edge_fam, frozenset())
        if label not in builtins:
            return False
        target_fam = _lang_family(by_id.get(remapped_id, {}).get("source_file"))
        return target_fam is not None and target_fam != edge_fam

    def _cross_language_candidate(edge: dict, remapped_id: str) -> bool:
        """Refuse a unique candidate whose language family differs from the edge.

        Unknown families are left alone, matching the function-path guard.
        One stub can still rewire a same-family referrer.
        """
        edge_fam = _lang_family(edge.get("source_file"))
        cand_fam = _lang_family(by_id.get(remapped_id, {}).get("source_file"))
        return (
            edge_fam is not None
            and cand_fam is not None
            and edge_fam != cand_fam
        )

    def _scoped_by_a_use(stub: dict) -> bool:
        """A `use` that names this crate or a scanned crate vouches for the stub."""
        roots = stub.get("_rust_use_roots") or []
        return "crate" in roots or bool(set(roots) & workspace_crates)

    # A Rust stub bound by its label alone is a guess: no `use` that names a corpus
    # crate vouches for it (#4699).
    rust_by_name_only = {
        stub_id for stub_id in remap
        if str(by_id.get(stub_id, {}).get("origin_file", "")).endswith(".rs")
        and not _scoped_by_a_use(by_id.get(stub_id, {}))
    } - {edge.get("target") for edge in edges if edge.get("_rust_use_name")}

    for edge in edges:
        is_csharp_scoped_edge = (
            _is_dotnet_source_file(str(edge.get("source_file", "")))
            and edge.get("relation") in csharp_scoped_relations
        )
        source = edge.get("source")
        if source in remap:
            remapped_source = remap[str(source)]
            if not (
                is_csharp_scoped_edge
                and _is_cs_file(str(by_id.get(remapped_source, {}).get("source_file", "")))
            ) and not _cross_language_candidate(edge, remapped_source):
                edge["source"] = remapped_source
        target = edge.get("target")
        own_key = (str(target), str(edge.get("source_file", "")))
        if own_key in file_remap:
            remapped_target = file_remap[own_key]  # None: this file's stub found no match
        else:
            remapped_target = remap.get(str(target))
        if remapped_target is not None:
            # The importer may not see a package in another source root.
            # Only accept a fallback backed by the scanned module (#6158).
            if (
                python_unresolved_imports
                and edge.get("relation") == "references"
                and edge.get("context") in {"parameter_type", "return_type", "generic_arg"}
                and edge.get("source_file")
            ):
                bindings = python_unresolved_imports.get(_resolve_cached(edge["source_file"]), {})
                module = bindings.get(by_id.get(target, {}).get("label", ""))
                if module:
                    candidates = (python_module_alias_files or {}).get(_make_id(module), set())
                    candidate = by_id.get(remapped_target, {}).get("source_file")
                    if (
                        not candidate or len(candidates) != 1
                        or str(_resolve_cached(candidate)) not in candidates
                    ):
                        continue
            if not (
                is_csharp_scoped_edge
                and _is_cs_file(str(by_id.get(remapped_target, {}).get("source_file", "")))
            ) and not _names_own_builtin_base(
                edge, str(target), remapped_target
            ) and not _cross_language_candidate(edge, remapped_target):
                edge["target"] = remapped_target
                if target in rust_by_name_only:
                    edge["confidence"] = "INFERRED"

    referenced = {x for e in edges for x in (e.get("source"), e.get("target"))}
    drop_ids = {stub_id for stub_id in remap if stub_id not in referenced}
    nodes[:] = [node for node in nodes if node.get("id") not in drop_ids]


def _augment_js_reexport_edges(
    paths: list[Path],
    nodes: list[dict],
    edges: list[dict],
    root: Path,
) -> None:
    """Compatibility wrapper for the JS/TS symbol-resolution post-pass."""
    facts = _SymbolResolutionFacts()
    _collect_js_symbol_resolution_facts(paths, facts)
    _apply_symbol_resolution_facts(paths, nodes, edges, root, facts)


# Header / implementation file-extension pairing for the decl/def class merge.


def _remap_objc_field_tables(per_file: list, mapping: dict) -> None:
    """Rewrite objc_field_types["tables"] KEYS through an id remap (#3150).

    The #2591 field->type tables are the one extractor bucket keyed BY class
    node id. The #1529 passes rewrote node ids, edge endpoints,
    raw_calls[].caller_nid and swift_extensions[].nid but not these keys, so
    whenever a common absolute prefix was stripped (always via
    `graphify update <dir>`) the table keys went stale, every
    field_types_by_class.get(cls) missed, and [self.<field> ...] sends
    resolved to nothing - #2591 was inert through the CLI.
    """
    for result in per_file:
        ft = result.get("objc_field_types") if isinstance(result, dict) else None
        tables = ft.get("tables") if isinstance(ft, dict) else None
        if not isinstance(tables, dict):
            continue
        if any(k in mapping for k in tables):
            ft["tables"] = {mapping.get(k, k): v for k, v in tables.items()}


def _merge_swift_extensions(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Collapse cross-file Swift `extension Foo` nodes into the canonical `Foo`.

    tree-sitter-swift reuses `class_declaration` for both `class Foo` and
    `extension Foo`, and node ids carry the file stem, so each file that
    extends `Foo` produces its own `Foo` node. The match is done by label:
    when exactly one non-extension declaration shares the label, extension
    nodes redirect onto it. Extensions of types outside the corpus (no match)
    and ambiguous labels (more than one match) are left untouched — picking
    arbitrarily would invent edges.
    """
    extension_nids: set[str] = set()
    extension_labels: dict[str, str] = {}
    for result in per_file:
        for ext in result.get("swift_extensions", []) or []:
            extension_nids.add(ext["nid"])
            extension_labels[ext["nid"]] = ext["label"]

    if not extension_nids:
        return

    # A genuine Swift type is the target of a `contains` edge from its file node;
    # bare-reference shadow nodes (`let x: Foo`) carry a source_file but are NOT
    # contained, so excluding them keeps a stub from making a real type look
    # ambiguous — same predicate the Swift member-call resolver uses (#2538).
    contained = {e.get("target") for e in all_edges if e.get("relation") == "contains"}

    label_to_canonical: dict[str, list[str]] = {}
    for n in all_nodes:
        if n.get("id") in extension_nids:
            continue
        label = n.get("label")
        if not label:
            continue
        # The merge matches on label alone, so without a language gate
        # `extension Data` / `extension Store` — idiomatic Swift — would absorb a
        # same-named TypeScript or Python class in a polyglot repo and invent
        # cross-language edges. Restrict candidates to Swift's own family, which
        # keeps the intended Swift↔Objective-C folding, and skip builtin globals
        # the way the member-call resolvers do (#1726, #2147).
        if _lang_family(n.get("source_file")) != "native":
            continue
        if label in _LANGUAGE_BUILTIN_GLOBALS:
            continue
        if not (n.get("source_file") and n.get("id") in contained and _is_type_like_definition(n)):
            continue
        label_to_canonical.setdefault(label, []).append(n["id"])

    remap: dict[str, str] = {}
    for ext_nid in extension_nids:
        candidates = label_to_canonical.get(extension_labels[ext_nid], [])
        if len(candidates) != 1:
            continue
        canonical_nid = candidates[0]
        if canonical_nid != ext_nid:
            remap[ext_nid] = canonical_nid

    if not remap:
        return

    all_nodes[:] = [n for n in all_nodes if n.get("id") not in remap]

    # Each extension file's `contains` edge ends up pointing at the canonical
    # type — multiple files containing the same node is the intended shape:
    # the type owns the methods, the files own their slice. Self-loops are
    # dropped (e.g. an in-file extension method whose call already pointed at
    # the canonical type).
    def _key_of(e: dict, src: str, tgt: str) -> tuple:
        return (src, tgt, e.get("relation"), e.get("source_file"), e.get("source_location"))

    rewritten: list[dict] = []
    seen_keys: set[tuple] = set()
    for e in all_edges:
        src0, tgt0 = e.get("source"), e.get("target")
        src = remap.get(src0, src0)
        tgt = remap.get(tgt0, tgt0)
        if src == src0 and tgt == tgt0:
            # Untouched by the merge — keep verbatim. The key below ignores
            # confidence/weight/context, so deduping edges this pass never
            # rewrote prunes legitimate parallel edges emitted elsewhere in the
            # pipeline; one Swift extension in a polyglot repo was enough to
            # silently drop unrelated edges from other languages (#2538).
            seen_keys.add(_key_of(e, src0, tgt0))
            rewritten.append(e)
            continue
        if src == tgt:
            continue
        e["source"] = src
        e["target"] = tgt
        key = _key_of(e, src, tgt)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        rewritten.append(e)
    all_edges[:] = rewritten


def _merge_csharp_partial_class_nodes(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
    paths: list[Path],
    root: Path,
) -> None:
    """Collapse C# `partial class Foo` halves split across files into ONE node
    (#2332), without crossing assembly boundaries (#2411).

    The per-file extractor mints class ids with the file stem, so each file
    declaring `partial class Foo` produces its own `Foo` node: members split
    across the halves and cross-half calls don't resolve (two candidate types
    make every receiver-typed lookup bail as ambiguous). Group partial-stamped
    type nodes by (assembly, namespace, type path) — same-named types in
    different namespaces are distinct types, non-partial same-named types are
    separate declarations. The type path carries the enclosing types and each
    arity (`` Outer`1.Inner ``): nested ids omit the enclosing type, so the
    path is what keeps same-named nested types under different outers apart,
    and the arity keeps `Foo` and `Foo<T>` apart. The `partial` keyword only
    fuses declarations compiled into the SAME assembly, so the key also
    carries the nearest ancestor directory holding a
    `*.csproj`/`*.fsproj`/`*.vbproj` — same-named halves under
    different project dirs are genuinely distinct types and stay apart. Halves
    with NO project file on any ancestor (up to the scan root) all key to ""
    and still merge together, so single-project/snippet corpora behave exactly
    as before; the probe runs only for groups that are otherwise ambiguous.
    The canonical node is the sorted-first half by (source_file,
    source_location, id); every edge endpoint and raw-call caller is remapped
    onto it. Member node ids are left untouched — only the class-level nodes
    collapse.

    Must run AFTER _disambiguate_colliding_node_ids (so a half whose id collides
    with another file's node is already salted apart, and every edge still sits
    on its own half when it is rewired) and BEFORE _rewire_unique_stub_nodes /
    _resolve_csharp_type_references and the resolver registry, so every later
    pass sees one definition per partial type.
    """
    groups: dict[tuple[str, str], list[dict]] = {}
    for n in all_nodes:
        if not _is_cs_file(str(n.get("source_file", ""))):
            continue
        if n.get("file_type") != "code":
            continue
        md = n.get("metadata") or {}
        if not md.get("is_partial"):
            continue
        # `type_path` names the type with its enclosing types and arities
        # (`` Outer`1.Inner ``), so nested halves only meet under the same
        # outer and `Foo` / `Foo<T>` stay apart (#4249). A nested type whose
        # path is unknown stays unmerged: its label alone would join
        # same-named types under different outers.
        type_path = md.get("type_path")
        if not type_path:
            if md.get("is_nested_type"):
                continue
            type_path = n.get("label")
        if not type_path:
            continue
        groups.setdefault((str(md.get("namespace", "")), str(type_path)), []).append(n)

    if not any(len(members) >= 2 for members in groups.values()):
        return

    # Assembly probe (#2411). A node's `source_file` can be a bare filename at
    # this point (ambiguous across project dirs), so map nid -> scanned path
    # via per_file, which aligns 1:1 with `paths`.
    nid_to_path: dict[str, Path] = {}
    for result, path in zip(per_file, paths):
        for pn in result.get("nodes") or []:
            nid_to_path.setdefault(pn["id"], path)

    proj_exts = (".csproj", ".fsproj", ".vbproj")
    project_dirs: set[Path] = set()
    for p in paths:
        if p.suffix.lower() in proj_exts:
            try:
                project_dirs.add(p.resolve().parent)
            except OSError:
                pass
    try:
        stop = root.resolve()
    except OSError:
        stop = root
    dir_assembly: dict[Path, str] = {}

    def _assembly_of_dir(d: Path) -> str:
        """Nearest ancestor dir (self included) holding a project file, "" if
        none up to the scan root; memoized along the walked chain."""
        chain: list[Path] = []
        key = ""
        while True:
            cached = dir_assembly.get(d)
            if cached is not None:
                key = cached
                break
            chain.append(d)
            if d in project_dirs:
                key = str(d)
                break
            try:
                has_project = any(
                    c.suffix.lower() in proj_exts for c in d.iterdir()
                )
            except OSError:
                has_project = False
            if has_project:
                key = str(d)
                break
            if d == stop or d.parent == d:
                break
            d = d.parent
        for c in chain:
            dir_assembly[c] = key
        return key

    def _assembly_of_node(nid: str) -> str:
        path = nid_to_path.get(nid)
        if path is None:
            return ""
        try:
            d = path.resolve().parent
        except OSError:
            return ""
        return _assembly_of_dir(d)

    remap: dict[str, str] = {}
    for members in groups.values():
        if len(members) < 2:
            continue
        by_assembly: dict[str, list[dict]] = {}
        for n in members:
            by_assembly.setdefault(_assembly_of_node(n["id"]), []).append(n)
        for halves in by_assembly.values():
            if len(halves) < 2:
                continue
            halves.sort(key=lambda n: (
                str(n.get("source_file", "")),
                str(n.get("source_location", "")),
                str(n.get("id", "")),
            ))
            canonical_nid = halves[0]["id"]
            for other in halves[1:]:
                if other["id"] != canonical_nid:
                    remap[other["id"]] = canonical_nid

    if not remap:
        return

    all_nodes[:] = [n for n in all_nodes if n.get("id") not in remap]

    # Each half's file keeps a `contains` edge to the canonical type — multiple
    # files containing one node is the intended shape (same as the Swift
    # extension merge): the type owns the members, the files own their slice.
    # Only self-loops the merge itself creates are dropped, and only edges the
    # merge rewrote are deduped.
    def _key_of(e: dict, src: str | None, tgt: str | None) -> tuple:
        return (src, tgt, e.get("relation"), e.get("source_file"), e.get("source_location"))

    rewritten: list[dict] = []
    seen_keys: set[tuple] = set()
    for e in all_edges:
        src0, tgt0 = e.get("source"), e.get("target")
        src = remap.get(src0, src0)
        tgt = remap.get(tgt0, tgt0)
        if src == src0 and tgt == tgt0:
            # Untouched by the merge — keep verbatim. Dropping every self-loop
            # here erased recursive calls in every language of a repo holding
            # one partial class, and the dedup key below ignores confidence/
            # context, so it must not prune edges this pass never rewrote
            # (same rule as the Swift extension merge, #2538).
            seen_keys.add(_key_of(e, src0, tgt0))
            rewritten.append(e)
            continue
        if src == tgt and src0 != tgt0:
            # Two distinct halves collapsed into one node: a merge artifact.
            # A self-loop that existed before the merge is kept, rewired onto
            # the canonical node (same rule as deduplicate_entities, #3809).
            continue
        e["source"] = src
        e["target"] = tgt
        key = _key_of(e, src, tgt)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        rewritten.append(e)
    all_edges[:] = rewritten

    # raw_calls carry caller_nid, consumed by the member-call resolvers and the
    # cross-file call pass after this merge — a top-level raw call whose caller
    # is a merged-away class half must follow it onto the canonical node.
    for result in per_file:
        for rc in result.get("raw_calls", []) or []:
            cn = rc.get("caller_nid")
            if cn in remap:
                rc["caller_nid"] = remap[cn]
            eo = rc.get("evidence_owner")
            if eo in remap:
                rc["evidence_owner"] = remap[eo]


def _drop_java_lang_annotation_stubs(all_nodes: list[dict], all_edges: list[dict]) -> None:
    """Drop the attribute edges a Java file left on a `java.lang` marker stub (#5920).

    `@Override`, `@Deprecated` and the other annotations `java.lang` declares
    are seen by every Java file without an import. Unresolved, each is a
    sourceless stub that every overriding method in the corpus points at.
    Runs once type resolution is done, so only what is still a stub goes: a
    project annotation of the same name, declared in the file or its package
    or imported, resolved to its declaration and keeps the edge. A stub left
    with no edge goes too.
    """
    names = _JAVA_ANNOTATION_NOISE | {f"java.lang.{n}" for n in _JAVA_ANNOTATION_NOISE}
    stubs = {
        n["id"] for n in all_nodes
        if not n.get("source_file") and n.get("label") in names
    }
    if not stubs:
        return
    all_edges[:] = [
        e for e in all_edges
        if not (
            e.get("target") in stubs
            and e.get("relation") == "references"
            and e.get("context") == "attribute"
            and effective_suffix(str(e.get("source_file") or "")) == ".java"
        )
    ]
    used = {e.get("source") for e in all_edges} | {e.get("target") for e in all_edges}
    all_nodes[:] = [n for n in all_nodes if n.get("id") not in stubs or n["id"] in used]


def _drop_shadowed_csharp_partial_bases(all_nodes: list[dict], all_edges: list[dict]) -> None:
    """Drop a merged partial type's placeholder base when a real base of the
    same name sits next to it.

    Every half of a partial type may repeat the base list, and C# requires
    the halves to agree. Each half's base name is resolved in its own file's
    scope, so a half whose file the resolver cannot see the base from (a
    sibling nested base without `using static` for its holder, say) leaves a
    placeholder edge while another half binds the real type. After the merge
    the type then has two same-named bases, and lookups through the base chain
    bail as ambiguous. A placeholder spelled with the bare name is the
    unresolved spelling of the resolved base, so it goes. One written
    qualified (`Other.IFoo`) or through a `using` alias of that name can be a
    different type that only shares the simple name, so it stays. When several
    halves resolve the same real base, their edges collapse into one.
    """
    nodes_by_id = {str(n.get("id", "")): n for n in all_nodes}

    # `using X = ...;` aliases per file, from the import edges the C# extractor
    # emits (the same source the C# name resolver reads).
    aliases_by_file: dict[str, set[str]] = {}
    for e in all_edges:
        md = e.get("metadata")
        if not isinstance(md, dict) or md.get("using_kind") != "alias":
            continue
        alias = md.get("alias")
        src_node = nodes_by_id.get(str(e.get("source", ""))) or {}
        if isinstance(alias, str) and alias:
            aliases_by_file.setdefault(str(src_node.get("source_file", "")), set()).add(alias)

    def _is_partial_cs(nid: str) -> bool:
        n = nodes_by_id.get(nid) or {}
        return (
            str(n.get("source_file", "")).endswith(".cs")
            and bool((n.get("metadata") or {}).get("is_partial"))
        )

    real_bases: dict[str, set[str]] = {}
    for e in all_edges:
        if e.get("relation") not in ("inherits", "implements"):
            continue
        src = str(e.get("source", ""))
        if not _is_partial_cs(src):
            continue
        tgt = nodes_by_id.get(str(e.get("target", ""))) or {}
        if tgt.get("source_file"):
            real_bases.setdefault(src, set()).add(str(tgt.get("label", "")))
    if not real_bases:
        return

    def _shadowed(e: dict) -> bool:
        if e.get("relation") not in ("inherits", "implements"):
            return False
        names = real_bases.get(str(e.get("source", "")))
        if not names:
            return False
        tgt = nodes_by_id.get(str(e.get("target", ""))) or {}
        label = str(tgt.get("label", ""))
        if tgt.get("source_file") or label not in names:
            return False
        md = e.get("metadata")
        if isinstance(md, dict) and md.get("qualified"):
            return False
        return label not in aliases_by_file.get(str(e.get("source_file", "")), set())

    # Halves that both resolve the base leave one edge each to the same real
    # type; after the merge that is one base, so keep one edge.
    seen_bases: set[tuple[str, str, str]] = set()

    def _repeated(e: dict) -> bool:
        if e.get("relation") not in ("inherits", "implements"):
            return False
        src = str(e.get("source", ""))
        if src not in real_bases:
            return False
        key = (str(e.get("relation")), src, str(e.get("target", "")))
        if key in seen_bases:
            return True
        seen_bases.add(key)
        return False

    all_edges[:] = [e for e in all_edges if not _shadowed(e) and not _repeated(e)]


UNRESOLVED_CALLS_KEY = "unresolved_calls"
_MAX_PARKED_CALLS_PER_NODE = 64


def _fold_repeat_call_site(edge: dict, raw_call: dict, confidence: str, score: float) -> None:
    """Keep a resolved repeat's provenance without adding another dependency."""
    from .build import _fold_also_seen

    _fold_also_seen(edge, {
        "confidence": confidence,
        "confidence_score": score,
        "source_file": raw_call.get("source_file", ""),
        "source_location": raw_call.get("source_location"),
    })


def _park_unresolved_member_call(
    caller_node: dict | None,
    callee: str,
    receiver_type: str,
    lang: str,
    raw_call: dict,
) -> None:
    """Keep a member call whose receiver type is declared nowhere in this corpus.

    A single-repo build can only bind ``obj.method()`` when the receiver's type is
    declared in the same build, so a call into another repository is dropped with
    the receiver type already in hand and nothing about it reaches ``graph.json``
    — the one artifact ``merge-graphs`` and ``global add`` consume. Parking the
    pair on the caller node lets a merged graph finish the edge (#3152).

    The payload carries names only, never node ids: ids are rewritten by the
    remaps and again by the repo prefixing, and a stale id inside metadata would
    fail silently (#3150 was that bug). Names survive every rewrite.
    """
    if not caller_node or not callee or not receiver_type:
        return
    metadata = caller_node.setdefault("metadata", {})
    if not isinstance(metadata, dict):
        return
    parked = metadata.setdefault(UNRESOLVED_CALLS_KEY, [])
    if not isinstance(parked, list) or len(parked) >= _MAX_PARKED_CALLS_PER_NODE:
        return
    callee, receiver_type = str(callee), str(receiver_type)
    # The argument count tells overloads of one name apart after the merge
    # (#5251); calls without one (most languages) keep the old key.
    arity = raw_call.get("arity")
    arity = arity if isinstance(arity, int) and not isinstance(arity, bool) else None
    for previous in parked:
        if (
            isinstance(previous, dict)
            and previous.get("callee") == callee
            and previous.get("receiver_type") == receiver_type
            and previous.get("arity") == arity
        ):
            return
    entry: dict[str, object] = {"callee": callee, "receiver_type": receiver_type, "lang": lang}
    if arity is not None:
        entry["arity"] = arity
    location = raw_call.get("source_location")
    if location:
        entry["line"] = str(location)
    call_file = raw_call.get("source_file")
    if call_file:
        entry["file"] = str(call_file)
    parked.append(entry)


def _resolve_swift_member_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Resolve cross-file Swift member calls (``recv.method()``) to the real
    definition of the receiver's type (#1356).

    The shared cross-file call pass drops every ``is_member_call`` because a bare
    method name (``update``) collides across the corpus and inflates god-nodes
    (#543/#1219). Swift extractors record the receiver of each member call and a
    per-file ``name -> type`` table (``swift_type_table``); this pass uses them to
    type the receiver, then emits an edge ONLY when that type name resolves to
    exactly one definition. A type-qualified call (``Type.staticMethod()``) is
    EXTRACTED (the type is named explicitly in source); an instance call typed via
    local inference (``obj.method()``) is INFERRED. The shared-pass member-call drop
    stays intact: this is purely additive and fires only on receiver-typed Swift calls.

    Must run after id-disambiguation so node ids and caller_nids are final.
    """
    type_table_by_file: dict[str, dict[str, str]] = {}
    for result in per_file:
        tt = result.get("swift_type_table")
        if tt and tt.get("path"):
            type_table_by_file[tt["path"]] = tt.get("table", {})
    _key = label_key

    # A genuine Swift type is the target of a `contains` edge from its file node.
    # Bare type references create a same-label shadow node (via ensure_named_node)
    # that carries a source_file but is NOT contained; excluding non-contained
    # nodes keeps that shadow from making a real type name look ambiguous.
    contained = {e.get("target") for e in all_edges if e.get("relation") == "contains"}

    # Type name -> definition node ids (real, source-backed, type-like defs only).
    # len != 1 is the god-node guard: an ambiguous type name bails.
    type_def_nids: dict[str, list[str]] = {}
    top_level_type_nids: dict[str, list[str]] = {}
    node_by_id: dict[str, dict] = {}
    for n in all_nodes:
        node_by_id[n.get("id")] = n
        if (str(n.get("source_file", "")).lower().endswith(".swift")
                and n.get("id") in contained and _is_type_like_definition(n)):
            type_def_nids.setdefault(_key(n.get("label", "")), []).append(n["id"])
            path = (n.get("metadata") or {}).get("type_path", n.get("label", ""))
            if "." not in path:
                top_level_type_nids.setdefault(_key(n.get("label", "")), []).append(n["id"])

    type_ids = {nid for definitions in type_def_nids.values() for nid in definitions}
    lexical_parents: dict[str, str] = {}
    nested_types: dict[tuple[str, str], set[str]] = {}
    for edge in all_edges:
        parent, child = edge.get("source"), edge.get("target")
        if not isinstance(parent, str) or not isinstance(child, str) or parent not in type_ids:
            continue
        if edge.get("relation") == "contains" and child in type_ids:
            lexical_parents[child] = parent
            nested_types.setdefault(
                (parent, _key(node_by_id[child].get("label", ""))), set(),
            ).add(child)
        elif edge.get("relation") == "method":
            lexical_parents[child] = parent

    def scoped_type_definitions(name: str, caller: str) -> list[str]:
        if "." in name:
            first, _, rest = name.partition(".")
            definitions = scoped_type_definitions(first, caller)
            for segment in rest.split("."):
                if len(definitions) != 1:
                    return []
                definitions = sorted(nested_types.get((definitions[0], _key(segment)), ()))
            return definitions
        scope = lexical_parents.get(caller)
        seen: set[str] = set()
        while scope and scope not in seen:
            seen.add(scope)
            nested = nested_types.get((scope, _key(name)))
            if nested:
                return sorted(nested)
            if _key(node_by_id[scope].get("label", "")) == _key(name):
                return [scope]
            scope = lexical_parents.get(scope)
        return top_level_type_nids.get(_key(name), [])

    # (type_node_id, method_key) -> method_node_id, from `method` edges.
    method_index: dict[tuple[str, str], str] = {}
    # (type_node_id, exact name) -> method ids: the folded key joins `bar` /
    # `_bar` / `Bar`, which are separate member nodes of one type.
    exact_methods: dict[tuple[str, str], set[str]] = {}
    for e in all_edges:
        if e.get("relation") != "method":
            continue
        src, tgt = e.get("source"), e.get("target")
        tnode = node_by_id.get(tgt)
        if tnode is not None:
            label = str(tnode.get("label", ""))
            method_index[(src, _key(label))] = tgt
            if src and tgt:
                exact_methods.setdefault(
                    (src, label.removesuffix("()").lstrip(".")), set()).add(tgt)

    def _member(type_nid: str, name: str) -> str | None:
        exact = exact_methods.get((type_nid, name), set())
        if len(exact) == 1:
            return next(iter(exact))
        return method_index.get((type_nid, _key(name)))

    # #2561: pending factory bindings (`let x = Factory.make()`) are label-only —
    # resolve each against the factory method's marked plain return type
    # (`swift_plain_return` on the return_type references edge) and fold the
    # result into the declaring file's table so the raw-call loop below types
    # `x.method()` through the existing INFERRED path. Every step is
    # exactly-one guarded; any failure leaves the receiver untyped (no edge,
    # never a wrong one). setdefault: an explicit annotation wins.
    factory_by_file: dict[str, dict] = {}
    for result in per_file:
        tt = result.get("swift_type_table")
        if tt and tt.get("path") and tt.get("factory"):
            factory_by_file[tt["path"]] = tt["factory"]
    if factory_by_file:
        # method nid -> marked plain-return target nids (must be exactly one).
        return_targets_by_method: dict[str, set[str]] = {}
        for e in all_edges:
            if (e.get("relation") == "references"
                    and e.get("context") == "return_type"
                    and (e.get("metadata") or {}).get("swift_plain_return")):
                return_targets_by_method.setdefault(
                    e.get("source"), set()).add(e.get("target"))
        for path, pending in factory_by_file.items():
            # Copy before folding: the resolved label is corpus-dependent and
            # must not leak back into the per-file result.
            table = dict(type_table_by_file.get(path, {}))
            type_table_by_file[path] = table
            for receiver, bind in pending.items():
                try:
                    factory_type, factory_method = bind
                except (TypeError, ValueError):
                    continue
                if factory_type in _LANGUAGE_BUILTIN_GLOBALS:
                    continue
                factory_defs = type_def_nids.get(_key(factory_type), [])
                if len(factory_defs) != 1:
                    continue
                method_nid = _member(factory_defs[0], factory_method)
                if method_nid is None:
                    continue
                targets = return_targets_by_method.get(method_nid, set())
                if len(targets) != 1:
                    continue
                tnode = node_by_id.get(next(iter(targets)))
                ret_label = str(tnode.get("label", "")) if tnode else ""
                if not ret_label or ret_label in _LANGUAGE_BUILTIN_GLOBALS:
                    continue
                if len(type_def_nids.get(_key(ret_label), [])) != 1:
                    continue
                table.setdefault(receiver, ret_label)

    all_raw_calls: list[dict] = []
    for result in per_file:
        all_raw_calls.extend(result.get("raw_calls", []))

    existing_pairs = {(e.get("source"), e.get("target")) for e in all_edges}
    for rc in all_raw_calls:
        if (not rc.get("is_member_call")
                or not str(rc.get("source_file", "")).lower().endswith(".swift")):
            continue
        receiver = rc.get("receiver")
        callee = rc.get("callee")
        caller = rc.get("caller_nid")
        if not receiver or not callee or not caller:
            continue
        # Determine the receiver's type. An upper-cased receiver is itself a type
        # (Type.staticMethod(), Singleton.shared.x()); otherwise look it up in the
        # declaring file's local type table.
        if receiver[:1].isupper():
            type_name = receiver
            # `Type().method()` is typed by inference, like `let t = Type()`.
            type_qualified = not rc.get("swift_new_receiver")
        else:
            type_name = type_table_by_file.get(rc.get("source_file", ""), {}).get(receiver)
            type_qualified = False
        if not type_name:
            continue
        # A builtin receiver type (Data, NSLock, DispatchQueue, ...) must not
        # resolve to a same-named user symbol — the cross-file CALL resolver and
        # the TS/Python member-call resolvers already skip these globals (#1726);
        # do the same for Swift (#2147).
        if type_name in _LANGUAGE_BUILTIN_GLOBALS:
            continue
        type_defs = scoped_type_definitions(type_name, caller)
        if not type_defs:
            # Declared nowhere here — in a multi-repo setup that usually means "in
            # a repo this build does not contain", so park it for the merge
            # (#3152). This resolver shares `all_raw_calls` with every other
            # language and Swift raw_calls carry no `lang` tag, so the parked
            # entry's language comes from the declaring file's suffix.
            if str(rc.get("source_file", "")).lower().endswith(".swift"):
                _park_unresolved_member_call(
                    node_by_id.get(caller), callee, type_name, "swift", rc,
                )
            continue
        if len(type_defs) != 1:  # ambiguous -> bail (god-node guard)
            continue
        type_nid = type_defs[0]
        method_nid = _member(type_nid, callee)
        if method_nid is None and rc.get("swift_new_receiver"):
            continue  # the construction already links the caller to the type
        target = method_nid or type_nid
        relation = "calls" if method_nid else "references"
        if target == caller or (caller, target) in existing_pairs:
            continue
        existing_pairs.add((caller, target))
        # A type-qualified call (`Type.staticMethod()`) names the receiver type
        # explicitly in source, so it is an exact reference — EXTRACTED, matching
        # the Python qualified-class-method pass (#1533). An instance call whose
        # receiver type came from local inference (`obj.method()`) stays INFERRED.
        all_edges.append({
            "source": caller,
            "target": target,
            "relation": relation,
            "context": "call",
            "confidence": "EXTRACTED" if type_qualified else "INFERRED",
            "confidence_score": 1.0 if type_qualified else 0.85,
            "source_file": rc.get("source_file", ""),
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })


@functools.lru_cache(maxsize=131072)
def _source_file_stem(source_file: str) -> str:
    """``Path(source_file).stem`` memoized.

    ``_module_stem_key`` runs this once per edge endpoint (176k calls on the
    graphify corpus) over a few thousand distinct source paths. Pure string
    transform; no invalidation needed.
    """
    return Path(source_file).stem


def _stamp_python_fixture_paths(per_file: "list[dict | None]", root: Path) -> None:
    """Repo-relative locations for the pytest-fixture arm of
    _resolve_python_member_calls. A re-extracted file carries absolute paths while
    an unchanged file's context node (changed-files rebuild) is repo-relative; the
    arm walks directories, so it gets one form. In memory only: results were cached
    before resolution."""
    memo: dict[str, str] = {}

    def rel(source_file: str) -> str:
        cached = memo.get(source_file)
        if cached is not None:
            return cached
        path = Path(source_file)
        if not _is_absolute_path_str(source_file):
            result = path.as_posix()
        else:
            try:
                result = path.resolve().relative_to(root).as_posix()
            except (OSError, ValueError):
                result = path.as_posix()
        memo[source_file] = result
        return result

    for result in per_file:
        if not result:
            continue
        for rc in result.get("raw_calls", []):
            if rc.get("_python_fixture_param") and rc.get("source_file"):
                rc["_python_test_file"] = rel(str(rc["source_file"]))
        located = {n["id"]: rel(str(n["source_file"])) for n in result.get("nodes", [])
                   if n.get("_py_fixture") and n.get("source_file")}
        if located:
            result["_python_fixture_files"] = located


def _resolve_python_member_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Resolve cross-file Python qualified class-method calls (``ClassName.method()``)
    to the class-qualified method node (#1446).

    The shared cross-file call pass drops every ``is_member_call`` because a bare
    method name (``log``) collides across the corpus and inflates god-nodes
    (#543/#1219). That guard is right for *instance* calls (``obj.method()``) but
    misses *class-qualified* calls (``ClassName.method()``), where the receiver is
    an explicitly-named class — an exact, unambiguous reference. This pass uses the
    receiver captured by the extractor, and when it is a capitalized name resolving
    to exactly one class node that owns the called method, emits an EXTRACTED
    ``calls`` edge. Purely additive (only member calls the shared pass skipped),
    with a single-definition god-node guard.

    Must run after id-disambiguation so node ids and caller_nids are final.
    """
    _key = label_key

    def _is_python_file(source_file: object) -> bool:
        # The effective suffix honours a `.graphifyrc` language override. Only a
        # suffix another extractor owns is rejected: an extensionless file (a
        # shebang script), an unknown suffix, or a raw call that names no file
        # passes, as before the gate.
        suffix = effective_suffix(str(source_file or ""))
        if suffix.lower() in (".py", ".pyi"):
            return True
        return suffix not in _DISPATCH and suffix.lower() not in _DISPATCH

    node_by_id: dict[str, dict] = {n.get("id"): n for n in all_nodes}

    # A class owns methods: it is the source of one or more `method` edges. Index
    # class label -> owning class node ids (len != 1 is the god-node guard), and
    # (class_node_id, method_key) -> method_node_id.
    class_def_nids: dict[str, list[str]] = {}
    method_index: dict[tuple[str, str], list[str]] = {}
    owner_of: dict[str, str] = {}
    for e in all_edges:
        if e.get("relation") != "method":
            continue
        src, tgt = e.get("source"), e.get("target")
        if src and tgt:
            owner_of[tgt] = src
        cnode = node_by_id.get(src)
        # Only Python classes are candidates: a Swift `Inner` must not trip the
        # single-definition guard for a Python `Inner`.
        if cnode is not None and _is_python_file(cnode.get("source_file")):
            class_def_nids.setdefault(_key(cnode.get("label", "")), []).append(src)
        tnode = node_by_id.get(tgt)
        if tnode is not None:
            slot = method_index.setdefault((src, _key(tnode.get("label", ""))), [])
            if tgt not in slot:
                slot.append(tgt)

    def _method_of(cls: str, callee: str) -> "str | None":
        # The key folds case and drops `_`, so `run()` and `_run()` of one class
        # share it; Python names are exact. Among several, the one named exactly
        # `callee` is the call's target, and none or two of them is no edge, as
        # in the module arm below (#4577).
        hits = method_index.get((cls, _key(callee)), [])
        if len(hits) > 1:
            hits = [
                m for m in hits
                if str(node_by_id.get(m, {}).get("label", "")).strip().lstrip(".").removesuffix("()") == callee
            ]
        return hits[0] if len(hits) == 1 else None

    # A class with N methods produced N entries; collapse to a unique set. (No
    # early return when there are no classes: the module arm below resolves
    # `module.func()` where the callable is a plain function, not a method.)
    for k in list(class_def_nids):
        class_def_nids[k] = sorted(set(class_def_nids[k]))

    all_raw_calls: list[dict] = []
    for result in per_file:
        all_raw_calls.extend(result.get("raw_calls", []))

    # Module-alias arm index (#1883): `module.func()` where `module` is imported.
    # Key on stable node ids, not source_file strings (source_file is relativized
    # by the CLI id-remap pass but raw_calls keep their original path, so a string
    # join would miss under an explicit cache_root). The `imports` edge's source
    # is the caller's own file node; `contains` maps a file node to its children.
    contains_children: dict[str, dict[str, list[str]]] = {}
    # The same children by exact name, for a folded key several of them share.
    contains_exact: dict[tuple[str, str], list[str]] = {}
    file_of_node: dict[str, str] = {}
    for e in all_edges:
        if e.get("relation") == "contains":
            src, tgt = e.get("source"), e.get("target")
            tnode = node_by_id.get(tgt)
            if tnode is not None:
                label = str(tnode.get("label", ""))
                contains_children.setdefault(src, {}).setdefault(
                    _key(label), []).append(tgt)
                contains_exact.setdefault((src, label.strip("()").lstrip(".")), []).append(tgt)
                file_of_node[tgt] = src
    imported_by_filenode: dict[str, set[str]] = {}
    # Local alias bound by `as` on a specific import edge (#2082): `from pkg import
    # mod as alias` / `import pkg.mod as alias` bind `alias`, not `mod`'s own stem,
    # to the module in the importing file. Keyed by (importing file, target module)
    # so two files aliasing the same module differently each match their own.
    import_alias_by_filenode: dict[str, dict[str, str]] = {}
    # The same aliases as written, for matching a capitalized receiver exactly:
    # Python names are case-sensitive, so `import m as config` never binds `Config`.
    import_alias_exact_by_filenode: dict[str, dict[str, set[str]]] = {}
    # Plain `import Pkg` targets whose binding is still in place once the module
    # has run, for matching a capitalized receiver (see import_alias_exact_by_filenode).
    plain_bound_by_filenode: dict[str, set[str]] = {}
    # Names a module-level import binds in one branch of an `if`/`match` and a
    # class, def or assignment rebinds in another: either may be bound, so a
    # capitalized receiver of that name gets no edge (#6427).
    branch_bound_names_by_filenode: dict[str, set[str]] = {}
    plain_branch_by_filenode: dict[str, set[str]] = {}  # the same, for a plain `import Pkg`
    # The extractor flags the import edge it emits; the corpus pass can emit a
    # second edge for the same statement (`from pkg import mod as M`) without the
    # flag, so the flag is looked up by statement: file, target, bound name, line.
    rebound_by_statement: dict[tuple, str] = {}
    for e in all_edges:
        flag = e.get("_python_import_rebound")
        if flag and e.get("relation") in ("imports", "imports_from"):
            rebound_by_statement[(e.get("source"), e.get("target"),
                                  e.get("local_alias") or "", e.get("source_location"))] = flag

    def _rebound(e: dict) -> "str | None":
        return e.get("_python_import_rebound") or rebound_by_statement.get(
            (e.get("source"), e.get("target"), e.get("local_alias") or "", e.get("source_location")))
    # Targets of a plain, unaliased, undotted `import pkg` or an unaliased
    # `from pkg import Mod` / `from . import Mod` submodule import in each file.
    # Only these unaliased forms bind a module or package under its own name:
    # `import pkg.sub` binds `pkg`, not `sub`, and `from pkg import Cls` binds
    # the symbol rather than the module.
    plain_imported_by_filenode: dict[str, set[str]] = {}
    # Targets of an unaliased dotted `import pkg.sub`, by the path it spells: the
    # file then calls `pkg.sub.f()` with that whole path as the receiver (#6161).
    dotted_imported_by_filenode: dict[str, dict[str, set[str]]] = {}
    # Names a package __init__.py binds by re-export (`from .core import Engine`,
    # `from .core import helper as assist`), to the defining symbols, so
    # `pkg.Engine()` resolves although __init__.py does not contain Engine.
    reexports_by_filenode: dict[str, dict[str, set[str]]] = {}
    external_plain_imports: dict[str, dict[str, list[str]]] = {}
    submodule_plain_candidates: list[tuple[str, str]] = []
    for e in all_edges:
        reexport_names = e.get("_python_reexport_names")
        if e.get("relation") == "imports" and isinstance(reexport_names, list):
            src, target = e.get("source"), e.get("target")
            if isinstance(src, str) and isinstance(target, str):
                for name in reexport_names:
                    reexports_by_filenode.setdefault(src, {}).setdefault(name, set()).add(target)
        if e.get("relation") in ("imports", "imports_from"):
            imported_by_filenode.setdefault(e.get("source"), set()).add(e.get("target"))
            alias = e.get("local_alias")
            if alias:
                import_alias_by_filenode.setdefault(e.get("source"), {})[e.get("target")] = _key(alias)
                rebound = _rebound(e)
                if not rebound:
                    import_alias_exact_by_filenode.setdefault(e.get("source"), {}).setdefault(
                        e.get("target"), set()).add(str(alias))
                elif rebound == "branch" and isinstance(e.get("source"), str):
                    branch_bound_names_by_filenode.setdefault(e["source"], set()).add(str(alias))
        if (
            e.get("relation") == "imports_from"
            and e.get("context") == "submodule_import"
            and not e.get("local_alias")
        ):
            src, target = e.get("source"), e.get("target")
            if isinstance(src, str) and isinstance(target, str):
                submodule_plain_candidates.append((src, target))
        if e.get("relation") == "imports" and e.get("_python_plain_import") is True:
            src, target = e.get("source"), e.get("target")
            if not isinstance(src, str) or not isinstance(target, str):
                continue
            if not e.get("local_alias") and e.get("_python_plain_import_undotted") is True:
                plain_imported_by_filenode.setdefault(src, set()).add(target)
                rebound = _rebound(e)
                if not rebound:
                    plain_bound_by_filenode.setdefault(src, set()).add(target)
                elif rebound == "branch":
                    plain_branch_by_filenode.setdefault(src, set()).add(target)
            dotted = e.get("_python_plain_import_dotted")
            if isinstance(dotted, str) and dotted:
                dotted_imported_by_filenode.setdefault(src, {}).setdefault(dotted, set()).add(target)
            if target in node_by_id or target in contains_children or target in file_of_node:
                continue
            binding = e.get("local_alias") or target
            if isinstance(binding, str):
                external_plain_imports.setdefault(src, {}).setdefault(binding, []).append(target)

    def _module_stem_key(nid: str) -> str:
        n = node_by_id.get(nid)
        if not n:
            return ""
        sf = n.get("source_file") or ""
        stem = _source_file_stem(sf) if sf else ""
        if stem == "__init__":
            # A package is never bound under the name `__init__` (folded: `init`);
            # see _package_key for the one import form that binds its name.
            return ""
        return _key(stem or n.get("label", ""))

    def _package_key(nid: str) -> str:
        # `import pkg` binds `pkg` to pkg/__init__.py: the package's name is its
        # directory's. Only consulted for a plain, unaliased, undotted import of `nid`.
        sf = node_by_id.get(nid, {}).get("source_file") or ""
        if not sf or _source_file_stem(sf) != "__init__":
            return ""
        return _key(Path(sf).parent.name)

    def _bound_module_name(nid: str) -> str:
        # The name, as written, that an unaliased `import x` binds to `nid`: the
        # module's file stem, or the package's directory for pkg/__init__.py.
        sf = node_by_id.get(nid, {}).get("source_file") or ""
        if not sf:
            return ""
        stem = _source_file_stem(sf)
        return Path(sf).parent.name if stem == "__init__" else stem

    if submodule_plain_candidates:
        init_file_by_dir: dict[str, str] = {}
        for nid in (*contains_children, *reexports_by_filenode):
            if nid in file_of_node or nid in owner_of:
                continue
            sf = node_by_id.get(nid, {}).get("source_file") or ""
            if sf and _source_file_stem(sf) == "__init__":
                init_file_by_dir[Path(sf).parent.as_posix()] = nid
        for src, target in submodule_plain_candidates:
            mod_name = _bound_module_name(target)
            if not mod_name:
                continue
            # A local definition of the same name in the importing file shadows
            # the imported submodule (e.g. `from pkg import Mod` + `class Mod`).
            if contains_exact.get((src, mod_name)):
                continue
            # In Python, `from pkg import Mod` binds a symbol defined or
            # re-exported by `pkg/__init__.py` before falling back to `pkg/Mod.py`.
            target_sf = node_by_id.get(target, {}).get("source_file") or ""
            if target_sf:
                target_path = Path(target_sf)
                pkg_dir = (
                    target_path.parent.parent
                    if _source_file_stem(target_sf) == "__init__"
                    else target_path.parent
                ).as_posix()
                pkg_init = init_file_by_dir.get(pkg_dir)
                if pkg_init is not None and (
                    contains_exact.get((pkg_init, mod_name))
                    or any(
                        r != target
                        for r in reexports_by_filenode.get(pkg_init, {}).get(mod_name, ())
                    )
                ):
                    continue
            plain_imported_by_filenode.setdefault(src, set()).add(target)
            # #6427 split the plain-import maps: the capitalized-receiver arm reads
            # plain_bound_by_filenode, not plain_imported_by_filenode, so an
            # unaliased `from pkg import CapMod` submodule must be recorded here too
            # or `CapMod.run()` stays unresolved. The candidate already cleared the
            # local-class and package-class precedence guards above, so binding it is
            # safe; a branch-conditional rebind of a submodule name is not tracked
            # (an unsupported corner, as for other submodule-import edge cases).
            plain_bound_by_filenode.setdefault(src, set()).add(target)

    existing_pairs = {(e.get("source"), e.get("target")) for e in all_edges}
    # A dispatch-table value is only pre-empted by an edge that already says the
    # caller reaches the target. An `imports` edge from the file to the same symbol
    # is expected and must not hide it (the generic resolver's call_like_pairs).
    call_like_pairs = {
        (e.get("source"), e.get("target")) for e in all_edges
        if e.get("relation") in ("calls", "indirect_call")
    }
    call_edges = {}
    for edge in all_edges:
        if edge.get("relation") in ("calls", "indirect_call"):
            call_edges.setdefault((edge.get("source"), edge.get("target"), edge["relation"]), edge)
    # A method hangs off its class (`method` edge), not its file (`contains`), so
    # the typed-receiver arm finds a method caller's file through its class.
    method_class: dict[str, str] = {}
    for e in all_edges:
        src, tgt = e.get("source"), e.get("target")
        if e.get("relation") == "method" and isinstance(src, str) and isinstance(tgt, str):
            method_class[tgt] = src

    # pytest fixture nodes by name, for the fixture arm, with their repo-relative
    # file: stamped on re-extracted files (_stamp_python_fixture_paths), already
    # relative on an unchanged file's context node.
    fixture_locations: dict[str, str] = {}
    for result in per_file:
        fixture_locations.update(result.get("_python_fixture_files") or {})
    fixtures_by_name: dict[str, list[tuple[str, dict]]] = {}
    for n in all_nodes:
        if n.get("_py_fixture") and n.get("source_file"):
            where = fixture_locations.get(n["id"]) or str(n["source_file"]).replace("\\", "/")
            name = str(n.get("label", "")).strip().lstrip(".").removesuffix("()")
            fixtures_by_name.setdefault(name, []).append((where, n))

    def _nearest_fixture(test_file: str, name: str) -> dict | None:
        # pytest's order: the module itself, then the conftest.py of its
        # directory and of each directory above it; the nearest one wins.
        candidates = fixtures_by_name.get(name, [])
        if not test_file or not candidates:
            return None
        here = [n for where, n in candidates if where == test_file]
        directory = test_file
        while not here:
            parent = posixpath.dirname(directory)
            if parent == directory:
                return None
            directory = parent
            conftest = posixpath.join(directory, "conftest.py") if directory else "conftest.py"
            here = [n for where, n in candidates if where == conftest]
            if not directory:
                break
        if here:
            return here[0] if len(here) == 1 else None
        return None

    def _file_node(nid: str) -> "str | None":
        # Climb `contains` / `method` parents to the top, which is the file: a
        # nested function's `contains` parent is its enclosing function, not the
        # file, so stopping at the first parent compared a function to a file.
        seen: set[str] = set()
        parent: "str | None" = None
        while nid and nid not in seen:
            seen.add(nid)
            up = file_of_node.get(nid) or method_class.get(nid)
            if not up:
                return parent
            parent = nid = up
        return None

    def _typed_receiver_class(caller: str, receiver_type: str, exact_label: bool = False) -> "str | None":
        # The one class named `receiver_type` that the caller's file defines,
        # imports by name, or reaches through a module it imports (#2553); else None.
        class_nids = class_def_nids.get(_key(receiver_type), [])
        if exact_label:
            class_nids = [nid for nid in class_nids
                          if node_by_id[nid].get("label") == receiver_type]
        caller_file = _file_node(caller)
        if len(class_nids) != 1 or caller_file is None:
            return None
        cls = class_nids[0]
        imported = imported_by_filenode.get(caller_file, set())
        cls_file = _file_node(cls)
        if cls_file == caller_file or cls in imported or (cls_file is not None and cls_file in imported):
            return cls
        return None

    def _module_holds(module: str, cls: str) -> bool:
        # Whether `from module import Cls` in a function can mean `cls`: the module
        # is the class's own file or a package around it. A relative import never
        # leaves the corpus, so only the dotted part is compared.
        wanted = [part for part in module.split(".") if part]
        path = re.split(r"[\\/]", str(node_by_id[cls].get("source_file", "")).rpartition(".")[0])
        return any(path[i:i + len(wanted)] == wanted for i in range(len(path) - len(wanted) + 1))

    resolved_call_sites: dict[tuple[str, tuple[int, ...]], set[str]] = {}

    def _module_member(module: str, callee: str) -> "str | None":
        # The single definition `callee` names in an imported module, else None.
        children = contains_children.get(module, {}).get(_key(callee), [])
        if len(children) > 1:
            # The key folds case and drops `_`, so `dataclass_schema()` and
            # `class DataclassSchema` share it; Python names are exact. Among
            # them, the one named exactly `callee` is the call's target.
            children = contains_exact.get((module, callee), [])
        reexported = reexports_by_filenode.get(module, {}).get(callee)
        if reexported:
            # Recorded only when __init__.py leaves exactly this name bound to the
            # import (see _python_import_stays_bound). That beats its own
            # definitions: one of the same name was rebound by the import, and any
            # other matched only by the folded key (`pkg.engine()` is not the
            # package's own `class Engine`).
            children = sorted(t for t in reexported if t in node_by_id)
        return children[0] if len(children) == 1 else None  # absent or ambiguous -> None

    def _emit_call(
        caller: str, target_nid: "str | None", rc: dict, inferred: bool = False
    ) -> None:
        if not target_nid or target_nid == caller:
            return
        target_file = node_by_id.get(target_nid, {}).get("source_file")
        if target_file and not _is_python_file(target_file):
            # Python callers bind Python definitions only: `Inner.go()` in a .py
            # file must not reach a Swift `Inner`, nor `SwiftArray.make()` a
            # Swift node labelled `Swift.Array`. Stubs and external modules
            # carry no file.
            return
        if rc.get("indirect"):
            # `module.func` listed in a dispatch table: referenced as a value, not
            # invoked, so the same INFERRED `indirect_call` the bare-name path emits,
            # and only to a real callable, never a class used as a value (#2137).
            if (caller, target_nid) in call_like_pairs:
                previous = call_edges.get((caller, target_nid, "indirect_call"))
                if previous is not None:
                    _fold_repeat_call_site(previous, rc, "INFERRED", 0.85)
                return
            if not node_by_id.get(target_nid, {}).get("_callable") or node_by_id.get(target_nid, {}).get("_callable_class"):
                return
            call_like_pairs.add((caller, target_nid))
            existing_pairs.add((caller, target_nid))
            all_edges.append({
                "source": caller,
                "target": target_nid,
                "relation": "indirect_call",
                "context": rc.get("context", "collection"),
                "confidence": "INFERRED",
                "confidence_score": 0.85,
                "source_file": rc.get("source_file", ""),
                "source_location": rc.get("source_location"),
                "weight": 1.0,
            })
            call_edges[(caller, target_nid, "indirect_call")] = all_edges[-1]
            return
        if rc.get("_python_attr_read"):
            # An attribute read only runs a property getter, and only the one it
            # spells: _key() folds `_items` into `items`, so compare the name.
            target = node_by_id.get(target_nid, {})
            label = str(target.get("label", "")).strip().lstrip(".").removesuffix("()")
            if not target.get("_py_property") or label != rc.get("callee"):
                return
        elif rc.get("_python_call_site"):
            # Record the precise producer before pair deduplication. A same-line
            # argument call must never stand in for the assigned factory itself.
            site = (caller, tuple(rc["_python_call_site"]))
            resolved_call_sites.setdefault(site, set()).add(target_nid)
        if (caller, target_nid) in existing_pairs:
            previous = call_edges.get((caller, target_nid, "calls"))
            if previous is not None and not rc.get("_python_attr_read"):
                _fold_repeat_call_site(previous, rc, "INFERRED" if inferred else "EXTRACTED",
                                       0.85 if inferred else 1.0)
            return
        existing_pairs.add((caller, target_nid))
        if not rc.get("_python_attr_read"):
            call_like_pairs.add((caller, target_nid))
        # EXTRACTED: a qualified call (`ClassName.method()` or `module.func()`) is
        # an explicit, unambiguous static reference resolved to exactly one
        # definition (each arm applies a single-definition god-node guard).
        # INFERRED: a typed-receiver arm (a `self.X` field from its binding (#2860),
        # or an annotated/constructor-bound local), where the receiver's class came
        # from the binding rather than the call itself.
        all_edges.append({
            "source": caller,
            "target": target_nid,
            # A property read runs the getter but is not a call site: `references`,
            # as for C# member reads (#3120), so call-graph queries stay calls only.
            "relation": "references" if rc.get("_python_attr_read") else "calls",
            "context": "property_read" if rc.get("_python_attr_read") else "call",
            "confidence": "INFERRED" if inferred else "EXTRACTED",
            "confidence_score": 0.85 if inferred else 1.0,
            "source_file": rc.get("source_file", ""),
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })
        if not rc.get("_python_attr_read"):
            call_edges[(caller, target_nid, "calls")] = all_edges[-1]

    # A changed-files rebuild resolves only its own batch, so a base class that lives
    # in an unchanged file is still a name stub here, while a full build has already
    # rewired it to the unique definition. Run that same rewire on COPIES of the
    # inherits edges so both builds walk the same chain; the real edges are untouched.
    inherits_edges = [dict(e) for e in all_edges if e.get("relation") == "inherits"]
    if any(not node_by_id.get(str(e.get("target")), {}).get("source_file") for e in inherits_edges):
        _rewire_unique_stub_nodes(list(all_nodes), inherits_edges)
    bases_of: dict[str, list[str]] = {}
    for e in inherits_edges:
        src, tgt = e.get("source"), e.get("target")
        if isinstance(src, str) and isinstance(tgt, str):
            bases_of.setdefault(src, [])
            if tgt not in bases_of[src]:
                bases_of[src].append(tgt)

    def _inherited_method(caller: str, callee: str, skip_own: bool) -> "str | None":
        # `self.m()` / `cls.m()` / `super().m()` whose `m` lives on a base class in
        # another file: the in-file pass only walks bases declared in the same file.
        # Walk a single-inheritance chain only; stop (no edge) at a class with two
        # or more bases (MRO order across files is not modelled), a base the edge
        # list cannot show, or a base outside the corpus. The caller's own base must
        # also be defined in or imported by the caller's file. Further hops trust the
        # `inherits` edges: a changed-files rebuild carries an unchanged class's
        # inherits edges but not its imports, and both builds must walk alike.
        # The first class owning `m` wins, as in the MRO.
        cls = method_class.get(caller)
        seen: set[str] = set()
        first_hop = True
        while cls and cls not in seen:
            seen.add(cls)
            if not skip_own:
                hit = _method_of(cls, callee)
                if hit:
                    return hit
            skip_own = False
            if (node_by_id.get(cls, {}).get("metadata") or {}).get("python_opaque_bases"):
                return None
            bases = bases_of.get(cls, [])
            if len(bases) != 1 or bases[0] == cls:
                return None
            base = bases[0]
            cls_file, base_file = _file_node(cls), _file_node(base)
            if cls_file is None or base_file is None or not node_by_id.get(base, {}).get("source_file"):
                return None
            if first_hop:
                imported = imported_by_filenode.get(cls_file, set())
                if not (base_file == cls_file or base in imported or base_file in imported):
                    return None
            first_hop = False
            cls = base
        return None

    factory_receivers: list[dict] = []
    # Dispatch-table values (`indirect`) go last, so a direct call to the same target
    # claims the pair as `calls` whichever comes first in the body. Both halves keep
    # their source order.
    for rc in [r for r in all_raw_calls if not r.get("indirect")] + [r for r in all_raw_calls if r.get("indirect")]:
        if rc.get("_ambiguous_python_import"):
            continue
        if not rc.get("is_member_call"):
            continue
        if not _is_python_file(rc.get("source_file")):
            # Python callers only: a Swift `Inner.go()` must not bind a Python
            # `Inner`, nor `SwiftArray.make()` a Swift `Swift.Array`; other
            # languages bind their member calls in their own passes.
            continue
        receiver = rc.get("receiver")
        callee = rc.get("callee")
        caller = rc.get("caller_nid")
        # A dispatch-table `module.func` value takes the module arm only: its
        # receiver is a bare name the extractor already checked is not a local.
        if rc.get("indirect") and not (receiver and callee and caller):
            continue
        if not rc.get("indirect") and receiver in ("self", "cls", "super") and callee and caller and not rc.get("_python_super_args"):
            target = _inherited_method(caller, callee, skip_own=receiver == "super")
            if target:
                # Same rule as the in-file base walk (_self_call_target), across files.
                _emit_call(caller, target, rc)
                continue
        attr_type = rc.get("_python_self_attr_type")
        if attr_type and callee and caller and not rc.get("indirect"):
            # `self.X.m()` with X bound to one class (#2860): only a unique class
            # the caller's own file defines or imports, and only if it owns `m`.
            class_nids = class_def_nids.get(_key(attr_type), [])
            caller_file = file_of_node.get(owner_of.get(caller, ""))
            if len(class_nids) == 1 and caller_file is not None and (
                    file_of_node.get(class_nids[0]) == caller_file
                    or class_nids[0] in imported_by_filenode.get(caller_file, ())):
                method_nid = _method_of(class_nids[0], callee)
                _emit_call(caller, method_nid, rc, inferred=True)
            continue
        ctor_type = rc.get("_python_ctor_receiver")
        if ctor_type and not receiver and callee and caller and not rc.get("indirect"):
            # `Cls().m()` / `mod.Cls().m()`: the receiver is a fresh instance of the
            # class its constructor names, typed and gated as the local bound by
            # `obj = Cls()` is in the typed-receiver arm below.
            cls = _typed_receiver_class(caller, ctor_type)
            ctor_module = rc.get("_python_ctor_module")
            if cls is not None and (not ctor_module or _module_holds(ctor_module, cls)):
                _emit_call(caller, _method_of(cls, callee), rc, inferred=True)
            continue
        dotted = rc.get("_python_dotted_receiver")
        if dotted and not receiver and callee and caller and not rc.get("indirect"):
            # Dotted module arm (#6161): `pkg.sub.f()` after an unaliased
            # `import pkg.sub` in the caller's file. The receiver spells the
            # imported module's whole path, and the extractor found `pkg` bound
            # by nothing but a module-level import; anything else fails closed.
            caller_file = _file_node(caller)
            mods = sorted(dotted_imported_by_filenode.get(caller_file or "", {}).get(dotted, ()))
            mods = [t for t in mods
                    if (t in contains_children or t in reexports_by_filenode) and t not in file_of_node]
            # `import x.y as pkg` also binds `pkg`, to some other module.
            root_aliased = _key(dotted.split(".", 1)[0]) in import_alias_by_filenode.get(
                caller_file or "", {}).values()
            if rc.get("_python_receiver_shadowed") is False and len(mods) == 1 and not root_aliased:
                _emit_call(caller, _module_member(mods[0], callee), rc)
            continue
        if not receiver or not callee or not caller:
            continue
        if rc.get("_python_receiver_factory"):
            factory_receivers.append(rc)
            continue
        # External modules have no parsed member definition. The extractor's
        # present-false lexical fact and one exact plain import are both needed;
        # older cached facts, from-imports, and ambiguous bindings fail closed.
        if rc.get("_python_receiver_shadowed") is False:
            caller_file = file_of_node.get(caller)
            targets = (external_plain_imports.get(caller_file, {}).get(receiver, [])
                       if caller_file is not None else [])
            if len(targets) == 1:
                _emit_call(caller, targets[0], rc)
                continue
            if targets:
                continue
        if rc.get("_python_fixture_param"):
            # Fixture arm: `runner.invoke()` in a test whose parameter `runner` is a
            # pytest fixture. pytest's lookup: the caller's own module, then the
            # conftest.py of its directory and of each directory above it; the
            # nearest definition wins, a typed or not. Its returned class goes
            # through the typed-receiver gate below, judged from the FIXTURE's
            # file, which is the one importing the class.
            fixture = _nearest_fixture(str(rc.get("_python_test_file") or ""), receiver)
            fixture_type = fixture.get("_py_fixture") if fixture is not None else None
            if fixture is not None and fixture_type and fixture_type != PYTEST_FIXTURE_UNTYPED:
                class_nids = class_def_nids.get(_key(fixture_type), [])
                fixture_file = _file_node(fixture["id"])
                if len(class_nids) == 1 and fixture_file is not None:
                    cls = class_nids[0]
                    imported = imported_by_filenode.get(fixture_file, set())
                    cls_file = _file_node(cls)
                    if cls_file == fixture_file or cls in imported or (cls_file is not None and cls_file in imported):
                        _emit_call(caller, _method_of(cls, callee), rc, inferred=True)
            continue
        receiver_type = rc.get("receiver_type")
        if receiver_type and (not receiver[:1].isupper() or rc.get("_python_module_instance")):
            # Typed-receiver arm: `request.read()` where the extractor typed the
            # local or parameter `request` from an annotation (`request: Request`)
            # or a constructor binding (`client = Client(...)`, `with Client() as
            # client`). Same origin gate as the TypeScript arm (#2553): the class
            # must be the only class of that name AND be defined in the caller's
            # file, imported by name into it, or inside a module it imports;
            # otherwise emit nothing. The method must be the class's own. A typed
            # local is never an imported module, so the module arm is skipped.
            cls = _typed_receiver_class(caller, receiver_type, bool(rc.get("_python_module_instance")))
            if cls is not None:
                _emit_call(caller, _method_of(cls, callee), rc, inferred=True)
            continue
        if rc.get("_python_receiver_local"):
            # The receiver is a parameter or local of the caller (`def load(config):
            # config.get()`), so it names a value, not the imported module or class
            # it shares a name with. Its type is unknown here: no edge (#6163).
            continue
        # Module arm (#1883): the receiver may be an imported module. Resolve it
        # against the modules imported into the caller's own file (so `self`/`obj`/
        # local instances, which are not imported modules, never match), then to
        # the single callable that module contains. A receiver also matches the
        # local alias bound on that import edge (#2082), so an aliased import
        # resolves the same as the bare name.
        rkey = _key(receiver)
        caller_file = _file_node(caller)
        if caller_file is None and rc.get("indirect") and caller in imported_by_filenode and caller not in file_of_node:
            caller_file = str(caller)  # a module-level dispatch table: the caller IS the file
        file_aliases = import_alias_by_filenode.get(caller_file, {})
        plain_imports = plain_imported_by_filenode.get(caller_file or "", set())
        imported_mods = [t for t in imported_by_filenode.get(caller_file, ())
                         if (t in contains_children or t in reexports_by_filenode)
                         and t not in file_of_node]
        if receiver[:1].isupper():
            # A capitalized receiver names a module only when the caller's file
            # binds that exact name to it: `import mathlib as M`, `from pkg import
            # mod as M`, `import Config` or `import Pkg` (#6400). Python names are
            # case-sensitive, so `import m as config` / `import config` never bind
            # `Config`, and `from Engine import Engine` binds the class, not the
            # module Engine.py: both stay class references. A binding a later
            # module-level `class M:` / `def M():` / `M = ...` replaces is left out
            # of both maps (#6427).
            exact_aliases = import_alias_exact_by_filenode.get(caller_file or "", {})
            if receiver in branch_bound_names_by_filenode.get(caller_file or "", ()) or any(
                _bound_module_name(t) == receiver
                for t in plain_branch_by_filenode.get(caller_file or "", ())
            ):
                continue  # module or a same-named definition, depending on the branch
            plain_bound = plain_bound_by_filenode.get(caller_file or "", set())
            mods = [t for t in imported_mods
                    if receiver in exact_aliases.get(t, ())
                    or (t in plain_bound and _bound_module_name(t) == receiver)]
        else:
            mods = [t for t in imported_mods
                    if _module_stem_key(t) == rkey or file_aliases.get(t) == rkey
                    or (t in plain_imports and _package_key(t) == rkey)]
        if receiver[:1].isupper() and not mods:
            if rc.get("indirect"):
                continue
            # Class arm (#1446): a capitalized receiver is a class reference; an
            # instance (`self`, `obj`) never collides with a same-spelled class.
            class_nids = class_def_nids.get(rkey, [])
            if len(class_nids) != 1:  # absent or ambiguous -> bail (god-node guard)
                continue
            _emit_call(caller, _method_of(class_nids[0], callee), rc)
            continue
        if len(mods) != 1:  # not an imported module, or ambiguous -> bail
            continue
        _emit_call(caller, _module_member(mods[0], callee), rc)

    # A local bound to a uniquely resolved method call may take the method's
    # scalar return annotation. Container/union/unknown return types do not name
    # one class here, and rebinding/shadowing was already rejected by the extractor.
    return_classes: dict[str, set[str]] = {}
    class_ids = {nid for group in class_def_nids.values() for nid in group}
    for edge in all_edges:
        if edge.get("relation") == "references" and edge.get("context") == "return_type":
            # The AST must also identify one scalar class. Looking only at
            # reference edges would misread `Task | int` as Task: builtins have
            # no class node and are deliberately omitted from type references.
            if not node_by_id.get(edge["source"], {}).get("_py_return_type"):
                continue
            return_classes.setdefault(edge["source"], set()).add(edge["target"])
    for rc in factory_receivers:
        site = (rc["caller_nid"], tuple(rc["_python_receiver_factory"]))
        producers = resolved_call_sites.get(site, set())
        if len(producers) != 1:
            continue
        classes = return_classes.get(next(iter(producers)), set())
        if len(classes) != 1:
            continue
        cls = next(iter(classes))
        if cls in class_ids:
            # method_index is list-valued since #4734; resolve the exact-spelled
            # method via _method_of rather than passing the raw candidate list.
            _emit_call(rc["caller_nid"], _method_of(cls, rc["callee"]), rc, inferred=True)


# Every suffix the TS/JS extractors claim, so a pure-ESM (`.mjs`) repo still activates
# the member-call resolver below.
_JS_TS_SUFFIXES = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")


def _resolve_typescript_member_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Resolve cross-file TS/JS member calls via constructor-injection type tables (#1316).

    ``this.repo.findById()`` drops out in the shared cross-file pass because bare
    ``findById`` collides across the corpus (god-node guard).  TS constructors with
    parameter-property modifiers (``private repo: IUserRepository``) produce a
    per-file type table mapping field names to their declared types.  This pass
    looks up the receiver field's type, finds a single-definition class/interface
    owning a method with the callee name, and emits a ``calls`` edge — EXTRACTED
    when the receiver names the type in source (``Type.method()``), INFERRED when
    the type came from the table (the Swift/C#/Java tiering).

    Origin gate (#2553): a name-only match is not evidence the caller can even
    see the matched type. ``import type { Repo } from 'external-pkg'`` plus
    ``this.repo.save()`` must not fabricate an edge to an unrelated local
    ``class Repo`` in another file. The matched type must be origin-verified:
    defined in the caller's own file, a named import of the caller's file, or
    contained in a module the caller's file imports. Otherwise EMIT NOTHING —
    a false call edge is worse than a missing one (the C++ resolver's bar).

    A receiver typed to a class this corpus declares nowhere is parked on the caller
    for a merged graph to finish (#3152); the gate above never sees it, since it only
    vets a name that did match locally.
    """
    _key = label_key

    type_table_by_file: dict[str, dict[str, str]] = {}
    factory_by_file: dict[str, dict[str, tuple[str, str]]] = {}
    static_returns: dict[tuple[str, str], str] = {}
    for result in per_file:
        tt = result.get("ts_type_table")
        if not tt:
            continue
        if tt.get("path"):
            type_table_by_file[tt["path"]] = tt.get("table", {})
            factory = tt.get("factory")
            if factory:
                factory_by_file[tt["path"]] = {k: tuple(v) for k, v in factory.items()}
        for key, ret in (tt.get("static_returns") or {}).items():
            cls, _sep, method = str(key).partition("\x00")
            static_returns.setdefault((cls, method), ret)
    # A class node carries its static returns too (`_ts_static_returns`), so a
    # changed-files rebuild that did not re-extract the declaring file still
    # sees them through the unchanged class's resolution-context node.
    for n in all_nodes:
        returns = n.get("_ts_static_returns")
        if not isinstance(returns, dict):
            continue
        for cls, methods in returns.items():
            if not isinstance(methods, dict):
                continue
            for method, ret in methods.items():
                if isinstance(ret, str) and ret:
                    static_returns.setdefault((str(cls), str(method)), ret)
    # Class fields live on class nodes (`_ts_fields`). One id can carry several
    # nodes (`class UsecaseVisitor` and `const usecaseVisitor` fold together), so
    # gather the fields of every node with that id.
    ts_fields_by_id: dict[tuple[str, bool], dict[str, str]] = {}
    for n in all_nodes:
        for static, attr in ((False, "_ts_fields"), (True, "_ts_static_fields")):
            for fname, ftype in (n.get(attr) or {}).items():
                ts_fields_by_id.setdefault((str(n.get("id")), static), {}).setdefault(fname, ftype)
    has_legacy_receiver_evidence = bool(type_table_by_file or ts_fields_by_id or factory_by_file)

    def _names_its_type(call: dict) -> bool:
        # `Type.method()` names the receiver's type in source, so it needs no type
        # table. In `this.Type.method()`, Type is a field regardless of case.
        receiver = call.get("receiver")
        return (isinstance(receiver, str) and receiver[:1].isupper()
                and not call.get("ts_this_field")
                and _lang_family(call.get("source_file")) == "jsts")

    if not has_legacy_receiver_evidence and not any(
        call.get("_ts_property_receiver") or call.get("_ts_property_path")
        or call.get("_ts_super")
        or call.get("_ts_this")
        or call.get("_ts_new_receiver")
        or (call.get("is_member_call") and _names_its_type(call))
        for result in per_file for call in result.get("raw_calls", ())
    ):
        return

    contained = {e.get("target") for e in all_edges if e.get("relation") == "contains"}

    # Only the JS/TS interop family declares a type this receiver can hold (SFC script
    # blocks included). A same-named class in another language must neither answer nor
    # hide from the parking branch that nothing local declares the name.
    type_def_nids: dict[str, list[str]] = {}
    node_by_id: dict[str, dict] = {}
    for n in all_nodes:
        node_by_id[n.get("id")] = n
        if (_lang_family(n.get("source_file")) == "jsts"
                and n.get("id") in contained and _is_type_like_definition(n)):
            type_def_nids.setdefault(_key(n.get("label", "")), []).append(n["id"])

    method_index: dict[tuple[str, str], str] = {}
    # Exact member name -> node. `_key` drops `_`/`$`/`#`, and since #4475
    # `updateHash` / `_updateHash` are two nodes of one class, so the exact
    # name is tried first and `_key` stays the fallback.
    method_exact: dict[tuple[str, str], str] = {}
    # Keys more than one member normalizes to: the fallback can't tell them apart.
    method_key_ambiguous: set[tuple[str, str]] = set()
    class_of_method: dict[str, str] = {}
    for e in all_edges:
        if e.get("relation") != "method":
            continue
        src, tgt = e.get("source"), e.get("target")
        tnode = node_by_id.get(tgt)
        if tnode is not None:
            key = (src, _key(tnode.get("label", "")))
            if method_index.get(key, tgt) != tgt:
                method_key_ambiguous.add(key)
            method_index[key] = tgt
            method_exact[(src, str(tnode.get("label", "")).removesuffix("()").removeprefix("."))] = tgt
        if isinstance(src, str) and isinstance(tgt, str):
            class_of_method[tgt] = src

    # Factory receivers (#2023): `const x = Ident.method()` named no local type
    # during the per-file walk, so the walk instead recorded it into
    # `ts_type_table.factory` (file-scoped) against `static_returns` (corpus-wide,
    # keyed by (class name, method name)). Both sides must still name exactly one
    # class — the same single-definition guard every table lookup below uses —
    # before the binding is folded into the owning file's table, so `x.method()`
    # resolves through the unchanged lookup that follows. Mirrors the Swift
    # factory-receiver pass (#2561).
    if factory_by_file:
        for path, pending in factory_by_file.items():
            table = dict(type_table_by_file.get(path, {}))
            type_table_by_file[path] = table
            for receiver, bind in pending.items():
                try:
                    factory_type, factory_method = bind
                except (TypeError, ValueError):
                    continue
                if len(type_def_nids.get(_key(factory_type), [])) != 1:
                    continue
                ret_type = static_returns.get((factory_type, factory_method))
                if not ret_type or len(type_def_nids.get(_key(ret_type), [])) != 1:
                    continue
                table.setdefault(receiver, ret_type)

    # Origin maps (#2553), built like the Python resolver's module arm: key on
    # stable NODE ids, not source_file strings (raw_calls keep their original
    # pre-relativization paths, so a string join would miss under an explicit
    # cache_root). ``contains`` maps a node to its file node; a member call's
    # caller is usually a METHOD node, which hangs off its class via a ``method``
    # edge instead, so fold those through to the owning class's file.
    file_of_node: dict[str, str] = {}
    for e in all_edges:
        if e.get("relation") == "contains":
            file_of_node[e.get("target")] = e.get("source")
    for e in all_edges:
        if e.get("relation") == "method":
            owner_file = file_of_node.get(e.get("source"))
            if owner_file is not None:
                file_of_node.setdefault(e.get("target"), owner_file)
    # A property alias requires an exact type binding. Keep named symbol
    # imports distinct from the weaker module-import evidence used elsewhere.
    imported_by_filenode: dict[str, set[str]] = {}
    module_imports_by_filenode: dict[str, set[str]] = {}
    symbol_imports_by_filenode: dict[str, set[str]] = {}
    for e in all_edges:
        if e.get("relation") in ("imports", "imports_from"):
            imported_by_filenode.setdefault(e.get("source"), set()).add(e.get("target"))
        if e.get("relation") == "imports_from":
            source, target = e.get("source"), e.get("target")
            if isinstance(source, str) and isinstance(target, str):
                module_imports_by_filenode.setdefault(source, set()).add(target)
        if e.get("relation") == "imports":
            source, target = e.get("source"), e.get("target")
            if isinstance(source, str) and isinstance(target, str):
                symbol_imports_by_filenode.setdefault(source, set()).add(target)

    def outer_file(nid: str) -> str | None:
        file = file_of_node.get(nid)
        enclosing: set[str] = set()
        while file is not None and file in file_of_node and file not in enclosing:
            enclosing.add(file)
            file = file_of_node[file]
        return file if file not in enclosing else None

    def exact_property_type(reference, file: str | None) -> str | None:
        if not isinstance(reference, (list, tuple)) or len(reference) != 2 or file is None:
            return None
        name, imported = reference
        if not isinstance(name, str) or not isinstance(imported, bool):
            return None
        candidates = {nid for nid in type_def_nids.get(_key(name), ()) if node_by_id[nid].get("label") == name and (
            nid in symbol_imports_by_filenode.get(file, ()) if imported else file_of_node.get(nid) == file
        )}
        return next(iter(candidates)) if len(candidates) == 1 else None

    def property_path_receiver(property_path, caller: str):
        shape, path = property_path
        file = outer_file(caller)
        for property_name, guarded in path:
            if not isinstance(shape, dict):
                owner = exact_property_type(shape, file)
                if owner is None:
                    return None
                # Imports in a property annotation belong to its declaration's file.
                file = outer_file(owner)
                shape = node_by_id[owner].get("_ts_property_shape")
            binding = shape.get(property_name) if isinstance(shape, dict) else None
            if not isinstance(binding, list) or len(binding) != 2:
                return None
            optional, shape = binding
            if not isinstance(optional, bool) or (optional and not guarded):
                return None
        return (shape, file) if exact_property_type(shape, file) else None

    # `class B extends A`: a field A declares is B's too. Bases are matched by
    # their node, else by a unique class of that label carrying fields.
    bases: dict[str, list[str]] = {}
    for e in all_edges:
        if e.get("relation") == "inherits":
            bases.setdefault(str(e.get("source")), []).append(str(e.get("target")))
    field_classes_by_key: dict[str, list[str]] = {}
    for n in all_nodes:
        if ((n.get("_ts_fields") or n.get("_ts_static_fields"))
                and n["id"] not in field_classes_by_key.get(_key(n.get("label", "")), [])):
            field_classes_by_key.setdefault(_key(n.get("label", "")), []).append(n["id"])

    def _field_type(class_nid: str, field: str, static: bool, depth: int = 0) -> tuple[str, str] | None:
        # (field type, the class that declares the field)
        found = ts_fields_by_id.get((class_nid, static), {}).get(field)
        if found:
            return found, class_nid
        if depth >= 8:
            return None
        for base in bases.get(class_nid, []):
            base_nid = base if (base, static) in ts_fields_by_id else None
            if base_nid is None:
                same = field_classes_by_key.get(_key(node_by_id.get(base, {}).get("label", "")), [])
                base_nid = same[0] if len(same) == 1 else None
            hit = _field_type(base_nid, field, static, depth + 1) if base_nid else None
            if hit:
                return hit
        return None

    def _lookup_method(type_nid: str, callee_name: str, *, allow_fuzzy: bool = True) -> tuple[str | None, bool]:
        method_nid = method_exact.get((type_nid, callee_name))
        if method_nid is not None:
            return method_nid, True
        if allow_fuzzy and (type_nid, _key(callee_name)) not in method_key_ambiguous:
            return method_index.get((type_nid, _key(callee_name))), False
        return None, False

    def _resolve_super_method(owner_nid: str, callee_name: str) -> str | None:
        seen = {owner_nid}
        level = list(dict.fromkeys(b for b in bases.get(owner_nid, ()) if b not in seen))
        while level:
            seen.update(level)
            hits: set[str] = set()
            for base_nid in level:
                method_nid, exact = _lookup_method(base_nid, callee_name)
                if not method_nid:
                    continue
                method_node = node_by_id.get(method_nid, {})
                if (not exact and str(method_node.get("label", "")).lstrip(".").startswith("#")
                        and not callee_name.startswith("#")
                        and not method_node.get("_ts_public_twin")):
                    continue
                hits.add(method_nid)
            if hits:
                return hits.pop() if len(hits) == 1 else None
            level = list(dict.fromkeys(
                nb for b in level for nb in bases.get(b, ()) if nb not in seen
            ))
        return None

    def _resolve_inherited_method(owner_nid: str, callee_name: str, *, is_static: bool = False) -> str | None:
        seen: set[str] = set()
        level = [owner_nid]
        while level:
            seen.update(level)
            hits: set[str] = set()
            for cls_nid in level:
                method_nid = method_exact.get((cls_nid, callee_name))
                exact = method_nid is not None
                if not exact and (cls_nid, _key(callee_name)) not in method_key_ambiguous:
                    method_nid = method_index.get((cls_nid, _key(callee_name)))
                if not method_nid:
                    continue
                method_node = node_by_id.get(method_nid, {})
                if bool(method_node.get("_ts_static_method")) != is_static:
                    continue
                if (not exact and str(method_node.get("label", "")).lstrip(".").startswith("#")
                        and not callee_name.startswith("#")
                        and not method_node.get("_ts_public_twin")):
                    continue
                hits.add(method_nid)
            if hits:
                return hits.pop() if len(hits) == 1 else None
            level = list(dict.fromkeys(
                nb for c in level for nb in bases.get(c, ()) if nb not in seen
            ))
        return None

    all_raw_calls: list[dict] = []
    for result in per_file:
        all_raw_calls.extend(result.get("raw_calls", []))

    existing_pairs = {(e.get("source"), e.get("target")) for e in all_edges}
    for rc in all_raw_calls:
        if not rc.get("is_member_call"):
            continue
        receiver = rc.get("receiver")
        callee = rc.get("callee")
        caller = rc.get("caller_nid")
        property_path = rc.get("_ts_property_path")
        property_receiver = rc.get("_ts_property_receiver")
        if not (receiver or property_path or property_receiver) or not callee or not caller:
            continue
        if rc.get("_ts_super") or rc.get("_ts_this"):
            if _lang_family(rc.get("source_file")) != "jsts":
                continue
            owner_nid = class_of_method.get(caller)
            if owner_nid is None:
                continue
            if rc.get("_ts_super"):
                method_nid = _resolve_super_method(owner_nid, str(callee))
            else:
                method_nid = _resolve_inherited_method(
                    owner_nid, str(callee), is_static=bool(rc.get("ts_static_this")),
                )
            if not method_nid or method_nid == caller or (caller, method_nid) in existing_pairs:
                continue
            existing_pairs.add((caller, method_nid))
            all_edges.append({
                "source": caller,
                "target": method_nid,
                "relation": "calls",
                "context": "call",
                "confidence": "EXTRACTED",
                "confidence_score": 1.0,
                "source_file": rc.get("source_file", ""),
                "source_location": rc.get("source_location"),
                "weight": 1.0,
            })
            continue
        property_file = None
        if property_path is not None:
            hit = property_path_receiver(property_path, caller)
            if hit is None:
                continue
            property_receiver, property_file = hit
        if property_receiver is None and not has_legacy_receiver_evidence and not _names_its_type(rc):
            continue
        declaring_nid: str | None = None
        if property_receiver is not None:
            type_name, _ = property_receiver
            type_qualified = False
        elif not receiver:
            continue
        elif rc.get("_ts_new_receiver"):
            if rc.get("_js_type_receiver_shadowed") or rc.get("_ts_new_namespace_shadowed"):
                continue  # a parameter, local, or external import shadows the ctor/namespace
            type_name = receiver
            type_qualified = False
        elif _names_its_type(rc):
            if rc.get("_js_type_receiver_shadowed"):
                continue  # a parameter or local of that name, not the class
            type_name = receiver
            type_qualified = True  # the receiver names the type in source
        else:
            type_qualified = False
            type_name = None
            owner_nid = class_of_method.get(caller) if rc.get("ts_this_field") else None
            if owner_nid is not None:
                # `this.x` in a method of a known class reads that class's fields
                # (declared, parameter properties, constructor assignments), then
                # its base classes': the file table would hand it another class's
                # field or a local that merely shares the name.
                hit = _field_type(owner_nid, str(receiver), bool(rc.get("ts_static_this")))
                type_name, declaring_nid = hit if hit else (None, None)
            elif rc.get("ts_this_field") and receiver[:1].isupper():
                # Only a known class can type a capitalized field. A parameter
                # or local named Host says nothing about `this.Host`.
                continue
            else:
                type_name = type_table_by_file.get(rc.get("source_file", ""), {}).get(receiver)
        if not type_name:
            continue
        # A builtin global receiver type (Date, Promise, Map, ...) must not resolve
        # to a user symbol. _key() casefolds, so `x: Date; x.getTime()` would bind
        # the caller to a same-named user `class DATE` in another file, inventing
        # phantom `references[call]` edges and a false god node (#1726). The
        # cross-file CALL resolver already skips these globals; do the same here.
        if type_name in _LANGUAGE_BUILTIN_GLOBALS:
            continue
        type_defs = type_def_nids.get(_key(type_name), [])
        if not type_defs:
            # Table-typed only: an uppercase receiver also matches namespace aliases and
            # default imports, and node_modules is unscanned, so those are npm names.
            # The caller's family stands in for the `lang` tag TS raw_calls do not carry.
            if (property_receiver is None and not type_qualified
                    and not (rc.get("_ts_new_receiver") and type_name[:1].isupper())
                    and _lang_family(rc.get("source_file")) == "jsts"):
                _park_unresolved_member_call(
                    node_by_id.get(caller), callee, type_name, "typescript", rc,
                )
            continue
        # Origin gate (#2553): the caller's file must actually see the matched
        # type — same file, a named import of the type, or a module import of
        # the type's file. Otherwise a third-party type name that happens to
        # collide with a local class fabricates an edge; emit nothing.
        # The same gate also picks among same-named definitions: `Context` can be
        # a class in one file and an interface in two others, and the caller's
        # import says which one its `c: Context` means. Exactly one visible
        # definition is required; none or several still emit nothing.
        # An inherited field's type is judged from the file declaring the field:
        # `class Child extends Base` need not import what `Base` holds.
        caller_file = file_of_node.get(declaring_nid or caller)
        imported = imported_by_filenode.get(caller_file, set())
        mod_imported = module_imports_by_filenode.get(caller_file, set())

        def _visible(nid: str) -> bool:
            type_file = file_of_node.get(nid)
            if rc.get("_ts_new_namespace"):
                return (
                    (caller_file is not None and caller_file == type_file)
                    or (type_file is not None and type_file in mod_imported)
                )
            return (
                (caller_file is not None and caller_file == type_file)
                or nid in imported
                or (type_file is not None and type_file in imported)
            )

        if property_receiver is not None:
            # Nested functions have a `contains` edge from their lexical
            # owner. Imports belong to the outermost file node.
            target = exact_property_type(property_receiver, property_file or outer_file(caller))
            visible = [target] if target is not None else []
        else:
            visible = [nid for nid in type_defs if _visible(nid)]
        if len(visible) != 1:
            continue
        type_nid = visible[0]
        if (rc.get("_ts_destructured_method")
                and callee not in node_by_id[type_nid].get("_ts_required_direct_methods", ())):
            continue
        method_nid = method_exact.get((type_nid, str(callee)))
        exact = method_nid is not None
        if (property_receiver is None and not exact
                and (type_nid, _key(callee)) not in method_key_ambiguous):
            method_nid = method_index.get((type_nid, _key(callee)))
        if not method_nid:
            # Receiver typed, but the type has no such method. The old fallback
            # (a `references` edge to the type node) was another fabrication
            # vector; skip instead, matching the C# resolver.
            continue
        # `foo` and `#foo` share a node labeled after the first one declared. A
        # public `c.foo()` reaches a `#foo`-labeled node only when the class also
        # declares a public `foo` (the node is marked); otherwise its `foo` comes
        # from elsewhere and the private method is not the target.
        method_node = node_by_id.get(method_nid, {})
        if type_qualified and (method_node.get("metadata") or {}).get("kind") == "type_alias_method":
            continue
        if (not exact and str(method_node.get("label", "")).lstrip(".").startswith("#")
                and not str(callee).startswith("#")
                and not method_node.get("_ts_public_twin")):
            continue
        if method_nid == caller or (caller, method_nid) in existing_pairs:
            continue
        existing_pairs.add((caller, method_nid))
        # `Type.method()` names the receiver type explicitly in source —
        # EXTRACTED; a receiver typed via the constructor-injection/local table
        # is inference — INFERRED (the Swift/C#/Java ternary).
        all_edges.append({
            "source": caller,
            "target": method_nid,
            "relation": "calls",
            "context": "call",
            "confidence": "EXTRACTED" if type_qualified else "INFERRED",
            "confidence_score": 1.0 if type_qualified else 0.85,
            "source_file": rc.get("source_file", ""),
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })


def _attach_cpp_out_of_line_methods(
    nodes: list[dict], edges: list[dict], raw_calls: list[dict], *,
    context_nodes: list[dict] | None = None, context_edges: list[dict] | None = None,
) -> None:
    """Attach qualified definitions only to a unique explicitly included owner."""
    by_id = {n["id"]: n for n in context_nodes or []}
    by_id.update({n["id"]: n for n in nodes})
    basenames = {str(n["source_file"]): "" for n in by_id.values() if n.get("source_file")}
    basenames = {sf: Path(sf).name for sf in basenames}
    file_ids = {str(n["source_file"]): n["id"] for n in by_id.values()
                if n.get("source_file") and n.get("label") == basenames[str(n["source_file"])]}
    imports: dict[str, set[str]] = {}
    class_files: dict[str, str] = {}
    members: dict[str, set[str]] = {}
    already_owned = set()
    for edge in edges + (context_edges or []):
        source, target = edge.get("source"), edge.get("target")
        if not isinstance(source, str) or not isinstance(target, str):
            continue
        if edge.get("relation") == "imports":
            imports.setdefault(source, set()).add(target)
        elif edge.get("relation") == "contains" and by_id.get(target, {}).get("_callable_class"):
            class_files[target] = source
        elif edge.get("relation") in {"method", "defines"}:
            label = str(by_id.get(target, {}).get("label", ""))
            if label.startswith(".") and label.endswith("()"):
                members.setdefault(source, set()).add(label[1:-2])
                already_owned.add(target)
    by_name: dict[str, list[str]] = {}
    for owner in members:
        identity = by_id.get(owner, {}).get("_cpp_qualified")
        if isinstance(identity, str) and identity:
            by_name.setdefault(identity, []).append(owner)
    visible_members: dict[str, set[str]] = {}
    for node in nodes:
        label = str(node.get("label", ""))
        sf = str(node.get("source_file", ""))
        if (node["id"] in already_owned or not label.endswith("()") or "::" not in label
                or Path(sf).suffix.lower() not in {".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".hxx", ".cu", ".ino"}):
            continue
        qualified = node.get("_cpp_qualified")
        if not isinstance(qualified, str) or "::" not in qualified:
            continue
        scope, method = qualified.rsplit("::", 1)
        own_file = file_ids.get(sf)
        if own_file is None:
            continue
        visible = imports.get(own_file, set()) | {own_file}
        candidates = [owner for owner in by_name.get(scope, ())
                      if method in members[owner] and class_files.get(owner) in visible]
        if not candidates:
            continue
        visible_members[node["id"]] = set().union(*(members[c] for c in candidates))
        if len(candidates) == 1:
            edges.append({"source": candidates[0], "target": node["id"], "relation": "method",
                          "confidence": "EXTRACTED", "source_file": sf,
                          "source_location": node.get("source_location"), "weight": 1.0})
    for call in raw_calls:
        caller = call.get("caller_nid")
        if not isinstance(caller, str):
            continue
        if (call.get("lang") == "cpp" and not call.get("is_member_call")
                and call.get("callee") in visible_members.get(caller, set())):
            # Keep the global bare-name pass out, including an ambiguous owner.
            # The receiver resolver can bind only after the ownership edge exists.
            call["is_member_call"] = True
            call["receiver"] = "this"


def _resolve_cpp_member_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Resolve cross-file C++ member calls (``f.bar()``, ``f->bar()``,
    ``Foo::bar()``, ``this->bar()``) to the real definition of the receiver's type
    (#1547).

    The shared cross-file pass drops every ``is_member_call`` because a bare method
    name (``bar``) collides across the corpus and inflates god-nodes (#543/#1219).
    The C++ extractor records lexical receiver bindings, access chains and
    class-scoped field types. Older scoped-call records also use a per-file
    ``var -> ClassName`` table (``cpp_type_table``).
    This pass types the receiver, then emits an edge ONLY when that type resolves
    to exactly ONE definition (the god-node guard).

    Receiver typing, by precision tier:
      * ``Foo::bar()`` — the scope ``Foo`` names the type explicitly -> EXTRACTED.
      * ``this->bar()`` — the receiver is the caller's own enclosing class -> EXTRACTED.
      * ``f.bar()`` / ``f->bar()`` and field chains — declared receiver types -> INFERRED.
    A receiver whose type can't be inferred locally is SKIPPED (no guess): a false
    call edge is worse than a missing one. The ``_merge_decl_def_classes`` pass has
    already folded each header/impl class pair into one node, so a paired class is a
    single definition and clears the single-definition guard.

    Must run after id-disambiguation so node ids and caller_nids are final.
    """
    type_table_by_file: dict[str, dict[str, str]] = {}
    for result in per_file:
        tt = result.get("cpp_type_table")
        if tt and tt.get("path"):
            type_table_by_file[tt["path"]] = tt.get("table", {})

    _key = label_key

    # A genuine C++ type is the target of a `contains` edge from its file node;
    # bare-reference shadow nodes (ensure_named_node stubs) are not contained, so
    # excluding non-contained nodes keeps them from making a real type ambiguous.
    contained = {e.get("target") for e in all_edges if e.get("relation") == "contains"}

    qualified_callable_nids: dict[str, list[str]] = {}
    type_def_nids: dict[str, list[str]] = {}
    node_by_id: dict[str, dict] = {}
    for n in all_nodes:
        node_by_id[n.get("id")] = n
        if n.get("source_file") and n.get("id") in contained and _is_type_like_definition(n):
            type_def_nids.setdefault(_key(n.get("label", "")), []).append(n["id"])
        qname = n.get("_cpp_qualified")
        if isinstance(qname, str) and "::" in qname and n.get("_callable") and n.get("id") in contained:
            qualified_callable_nids.setdefault(qname, []).append(n["id"])

    def _resolve_cpp_namespace_callee(receiver: str, callee: str, call_scope: str) -> str | None:
        if receiver.startswith("::"):
            cands = qualified_callable_nids.get(f"{receiver.lstrip(':')}::{callee}", [])
            return cands[0] if len(cands) == 1 else None
        scope_parts = [p for p in call_scope.split("::") if p]
        for depth in range(len(scope_parts), -1, -1):
            prefix = "::".join([*scope_parts[:depth], receiver])
            cands = qualified_callable_nids.get(f"{prefix}::{callee}", [])
            if cands:
                return cands[0] if len(cands) == 1 else None
        return None

    # (type_node_id, method_key) -> method_node_id, and caller -> enclosing type
    # (the owning class) for `this->` calls. A C++ class owns its members via
    # `method` edges (out-of-line definitions) AND `defines` edges (in-class
    # declarations, which the extractor models as fields); index both so a header-
    # declared `void bar();` resolves. `method` wins when a key has both.
    method_index: dict[tuple[str, str], str] = {}
    enclosing_type: dict[str, str] = {}
    for rel in ("defines", "method"):
        for e in all_edges:
            if e.get("relation") != rel:
                continue
            src, tgt = e.get("source"), e.get("target")
            tnode = node_by_id.get(tgt)
            if tnode is None:
                continue
            enclosing_type.setdefault(tgt, src)
            method_index[(src, _key(tnode.get("label", "")))] = tgt

    # Qualified label ("Class::method()") -> node id(s), for a Foo::bar() call
    # whose callee exists ONLY as this fallback shape with no `defines`/`method`
    # edge to its class at all (#2348). A macro-heavy class body (Unreal's
    # UCLASS()/GENERATED_BODY()) can defeat the bundled grammar's error recovery
    # badly enough that the in-class declaration is never parsed as a member;
    # the out-of-line .cpp definition then has nothing to attach to, so the
    # extractor falls back to a qualified-labeled node contained by its FILE
    # instead of a bare-labeled one contained by its class. method_index can
    # never find that node (it only indexes defines/method targets), so this is
    # a second-chance lookup by the exact qualified label, still guarded by
    # exactly-one-candidate.
    qualified_method_nids: dict[str, list[str]] = {}
    for n in all_nodes:
        label = str(n.get("label", ""))
        if n.get("source_file") and label.endswith("()") and "::" in label:
            qualified_method_nids.setdefault(label, []).append(n["id"])

    # Receiver chains use literal, case-sensitive identities, including namespaces.
    exact_methods: dict[tuple[str, str], set[str]] = {}
    type_lookup = CppTypeLookup(all_nodes, all_edges)
    for rel in ("defines", "method"):
        grouped: dict[tuple[str, str], set[str]] = {}
        for e in all_edges:
            target_node = node_by_id.get(e.get("target", ""), {})
            label = target_node.get("label", "")
            if e.get("relation") == rel and label.endswith("()"):
                name = label.removesuffix("()").lstrip(".").rsplit("::", 1)[-1]
                grouped.setdefault((e["source"], name), set()).add(e["target"])
        exact_methods.update(grouped)

    def resolve_chain(rc: dict) -> str | None:
        chain = rc["cpp_receiver_chain"]
        if not chain:
            return None
        root_name = chain[0][0]
        owner = enclosing_type.get(rc["caller_nid"], "")
        owner_node = node_by_id.get(owner, {})
        scope = owner_node.get("_cpp_qualified") or rc.get("cpp_receiver_scope", "")
        if root_name == "this":
            name = owner_node.get("_cpp_qualified", "") + "*"
        elif "cpp_receiver_type" in rc:
            name = rc["cpp_receiver_type"]
        else:
            field_owner = type_lookup.member_owner(owner, root_name, "field") if owner else None
            if not isinstance(field_owner, str):
                return None
            owner_node = node_by_id[field_owner]
            scope = owner_node.get("_cpp_qualified", "")
            name = owner_node.get("_cpp_fields", {}).get(root_name, "")
        source = rc.get("source_file", "")
        use_source = source
        use_position = rc.get("cpp_call_byte", 0)
        position = rc.get("cpp_receiver_byte", rc.get("cpp_call_byte", 0))
        if root_name != "this" and "cpp_receiver_type" not in rc:
            source = owner_node.get("source_file", source)
            position = owner_node.get("_cpp_field_positions", {}).get(root_name, position)
        type_nid = ""
        for index, (member, operator) in enumerate(chain):
            if index:
                field_owner = type_lookup.member_owner(type_nid, member, "field")
                if not isinstance(field_owner, str):
                    return None
                owner_node = node_by_id[field_owner]
                name = owner_node.get("_cpp_fields", {}).get(member, "")
                scope = owner_node.get("_cpp_qualified", "")
                source = owner_node.get("source_file", source)
                position = owner_node.get("_cpp_field_positions", {}).get(member, 0)
            type_nid = type_lookup.resolve(name, scope, source, position, operator,
                                          use_source=use_source, use_position=use_position)
            if type_nid is None:
                return None
        return type_nid

    def chain_park_name(rc: dict) -> str | None:
        """The bare receiver-type name of a SINGLE-element C++ chain, so a call
        onto a typed local whose class is declared in no local file can still be
        PARKED for the cross-repo merge instead of dropped (#3152). A multi-hop
        chain is not a single parkable name, and `this`/field roots are in-repo."""
        chain = rc["cpp_receiver_chain"]
        if len(chain) != 1 or "cpp_receiver_type" not in rc:
            return None
        name = re.sub(r"\b(const|volatile)\b", "", rc["cpp_receiver_type"]).strip()
        identifier = r"(?:::)?[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*"
        if chain[0][1] == "->":
            smart = re.fullmatch(rf"std::(?:unique_ptr|shared_ptr)\s*<\s*({identifier})\s*>", name)
            if smart:
                name = smart[1]
            elif name.endswith("*"):
                name = name[:-1].strip()
            else:
                return None
        name = name.removeprefix("::")
        return name if re.fullmatch(r"[A-Za-z_]\w*", name) else None

    all_raw_calls: list[dict] = []
    for result in per_file:
        all_raw_calls.extend(result.get("raw_calls", []))

    existing_pairs = {(e.get("source"), e.get("target")) for e in all_edges}
    for rc in all_raw_calls:
        if not rc.get("is_member_call"):
            continue
        receiver = rc.get("receiver")
        callee = rc.get("callee")
        caller = rc.get("caller_nid")
        if not receiver or not callee or not caller:
            continue
        src_file = rc.get("source_file", "")
        # Only resolve C++ raw_calls (other languages share the raw_calls list;
        # a `.h` may route to either extract_cpp or extract_objc by content, so the
        # extractor-stamped `lang` tag — not the suffix — is the unambiguous gate).
        if rc.get("lang") != "cpp":
            continue
        # Determine the receiver's type and the resulting confidence.
        qualified_fallback_label: str | None = None
        ns_target: str | None = None
        if "cpp_receiver_chain" in rc:
            type_nid = resolve_chain(rc)
            if type_nid is None:
                # A single-element chain whose receiver type is known but declared
                # in no local file is a cross-repo candidate: park it by type name
                # for the merge to finish, as the non-chain receiver path does
                # below — otherwise a typed local calling into another repo is
                # silently dropped (#3152 regression from the chain resolver).
                park_name = chain_park_name(rc)
                owner = node_by_id.get(enclosing_type.get(caller, ""), {})
                alias = park_name is not None and type_lookup.is_alias(
                    park_name, owner.get("_cpp_qualified") or rc.get("cpp_receiver_scope", ""),
                    src_file,
                    rc.get("cpp_receiver_byte", rc.get("cpp_call_byte", 0)),
                )
                if park_name is not None and not alias and not type_def_nids.get(_key(park_name)):
                    _park_unresolved_member_call(
                        node_by_id.get(caller), callee, park_name, "cpp", rc,
                    )
                continue
            type_qualified = receiver == "this" and len(rc["cpp_receiver_chain"]) == 1
        elif rc.get("cpp_scoped_call"):
            type_nid = type_lookup.resolve(
                receiver, rc.get("cpp_call_scope", ""), src_file,
                rc.get("cpp_call_byte", 0), ".",
            )
            if type_nid is None:
                alias = type_lookup.is_alias(
                    receiver, rc.get("cpp_call_scope", ""), src_file,
                    rc.get("cpp_call_byte", 0),
                )
                if not alias:
                    ns_target = _resolve_cpp_namespace_callee(
                        receiver, callee, rc.get("cpp_call_scope", ""),
                    )
                if ns_target is not None:
                    type_qualified = True
                else:
                    if receiver[:1].isupper() and not alias and not type_def_nids.get(_key(receiver)):
                        _park_unresolved_member_call(node_by_id.get(caller), callee, receiver, "cpp", rc)
                    continue
            else:
                qualified_fallback_label = f"{receiver}::{callee}()"
                type_qualified = True
        elif receiver == "this":
            # this->bar(): receiver is the caller's own enclosing class.
            type_nid = enclosing_type.get(caller)
            if not type_nid:
                continue
            type_qualified = True
        elif receiver[:1].isupper():
            # Foo::bar(): the type is named explicitly in source.
            qualified_fallback_label = f"{receiver}::{callee}()"
            type_defs = type_def_nids.get(_key(receiver), [])
            if len(type_defs) == 1:
                type_nid = type_defs[0]
                type_qualified = True
            else:
                # A capitalized receiver is very often a VARIABLE - the
                # parameter `T` in `ParamRef(const Thing& T)`, the field
                # `Inner` - not a type name (#3215). When no unique type of
                # that name exists, fall back to the file's var->type table
                # exactly like the lowercase arm before giving up.
                type_name = type_table_by_file.get(src_file, {}).get(receiver)
                if not type_name:
                    if not type_defs:
                        # Declared nowhere here (and not a locally-typed
                        # variable either), which in a multi-repo setup usually
                        # means "in a repo this build does not contain" (#3152).
                        # `Foo::bar()` is also the shape of a namespace-qualified
                        # free function, so the merge side's guards do the
                        # deciding: it acts only when exactly one other repo
                        # declares a `Foo` owning exactly one `bar`.
                        _park_unresolved_member_call(
                            node_by_id.get(caller), callee, receiver, "cpp", rc,
                        )
                    continue  # ambiguous types, no local variable -> bail
                type_defs = type_def_nids.get(_key(type_name), [])
                if len(type_defs) != 1:  # ambiguous or absent -> bail
                    continue
                type_nid = type_defs[0]
                type_qualified = False
        else:
            # f.bar() / f->bar(): type the receiver via the file's local table.
            type_name = type_table_by_file.get(src_file, {}).get(receiver)
            if not type_name:
                continue
            type_defs = type_def_nids.get(_key(type_name), [])
            if not type_defs:
                _park_unresolved_member_call(
                    node_by_id.get(caller), callee, type_name, "cpp", rc,
                )
                continue
            if len(type_defs) != 1:  # ambiguous -> bail (god-node guard)
                continue
            type_nid = type_defs[0]
            type_qualified = False
        if ns_target is not None:
            target = ns_target
            relation = "calls"
        else:
            if "cpp_receiver_chain" in rc or rc.get("cpp_scoped_call"):
                methods = exact_methods.get((type_nid, callee), set())
                method_nid = next(iter(methods)) if len(methods) == 1 else None
            else:
                # The folded key joins `bar` / `_bar` / `bar_` / `Bar`, which are
                # separate member nodes of one class: the exact spelling wins when
                # the type has exactly one member so named.
                methods = exact_methods.get((type_nid, callee), set())
                method_nid = (next(iter(methods)) if len(methods) == 1
                              else method_index.get((type_nid, _key(callee))))
            if method_nid is None:
                inherited_owner = type_lookup.member_owner(type_nid, callee, "method")
                if isinstance(inherited_owner, str) and inherited_owner != type_nid:
                    methods = exact_methods.get((inherited_owner, callee), set())
                    method_nid = next(iter(methods)) if len(methods) == 1 else None
            if method_nid is None and qualified_fallback_label is not None:
                candidates = qualified_method_nids.get(qualified_fallback_label, [])
                if len(candidates) == 1:
                    method_nid = candidates[0]
            target = method_nid or type_nid
            relation = "calls" if method_nid else "references"
        if target == caller or (caller, target) in existing_pairs:
            continue
        existing_pairs.add((caller, target))
        all_edges.append({
            "source": caller,
            "target": target,
            "relation": relation,
            "context": "call",
            "confidence": "EXTRACTED" if type_qualified else "INFERRED",
            "confidence_score": 1.0 if type_qualified else 0.85,
            "source_file": src_file,
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })
        if isinstance(rc.get("metadata"), dict):
            all_edges[-1]["metadata"] = dict(rc["metadata"])


# C# predefined/BCL type names that are never declared in the scanned corpus.
# A receiver of one of these types can still be the target of an extension method
# (`this string`), so the extractor now stamps the type name (#4828) — but the
# type is not a cross-repo candidate, so a failed instance lookup must not park it
# as one (#3152).
# Member names a BCL type owns. A receiver whose type is *not* declared in the
# corpus could be a BCL type, and if it is, an instance method of that name beats
# any extension. Without a BCL symbol table the graph cannot prove the negative,
# so these names are never bound through an out-of-corpus receiver (#4828). A
# generic (`this T`) or `this object` declaration is still subject to this rule.
_CSHARP_BCL_MEMBER_NAMES = frozenset({
    "Add", "Any", "Cast", "Clear", "Compare", "CompareTo", "Concat", "Contains",
    "CopyTo", "Count", "Dispose", "Equals", "First", "ForEach", "Format",
    "GetEnumerator", "GetHashCode", "GetType", "GetValue", "IndexOf", "Insert",
    "Join", "Keys", "Last", "Length", "Parse", "Remove", "Replace", "Select",
    "Split", "Substring", "ToArray", "ToDictionary", "ToLower", "ToList",
    "ToString", "ToUpper", "Trim", "TryParse", "Values", "Where",
})

_CSHARP_WELL_KNOWN_TYPES = frozenset({
    "bool", "byte", "char", "decimal", "double", "dynamic", "float", "int",
    "long", "nint", "nuint", "object", "sbyte", "short", "string", "uint",
    "ulong", "ushort", "void",
})

# A C# keyword type and its System type are one type: `bool` is `Boolean`, so a
# `bool` receiver matches `this Boolean` and a `Boolean` receiver `this bool`.
_CSHARP_KEYWORD_TYPE_ALIASES = {
    "bool": "Boolean", "byte": "Byte", "sbyte": "SByte", "char": "Char",
    "decimal": "Decimal", "double": "Double", "float": "Single", "int": "Int32",
    "uint": "UInt32", "nint": "IntPtr", "nuint": "UIntPtr", "long": "Int64",
    "ulong": "UInt64", "short": "Int16", "ushort": "UInt16",
    "object": "Object", "string": "String",
}
_CSHARP_SYSTEM_TYPE_KEYWORDS = {v: k for k, v in _CSHARP_KEYWORD_TYPE_ALIASES.items()}

# Keyword value types own no `Value` member, so `x.Value` on one can only be
# `Nullable<T>.Value` (`char? c; c.Value`), whose type is T itself.
_CSHARP_KEYWORD_VALUE_TYPES = frozenset(_CSHARP_KEYWORD_TYPE_ALIASES) - {"object", "string"}


def _csharp_keyword_type(name: str) -> str:
    """The C# keyword spelling of a built-in type name, else ``name`` unchanged."""
    name = name.removeprefix("global::")
    bare = name[len("System."):] if name.startswith("System.") else name
    return _CSHARP_SYSTEM_TYPE_KEYWORDS.get(bare, bare if bare in _CSHARP_KEYWORD_TYPE_ALIASES else name)


def _csharp_overload_index(nodes: list[dict], edges: list[dict]) -> dict:
    """Method nodes by id and their owning type, for C# methods with an arity."""
    node_by_id = {n.get("id"): n for n in nodes}
    return {
        "node": node_by_id,
        "owner": {
            e.get("target"): e.get("source") for e in edges
            if e.get("relation") == "method"
            and "arity" in ((node_by_id.get(e.get("target")) or {}).get("metadata") or {})
            and not is_csharp_constructor_node(node_by_id.get(e.get("target")) or {})
            and not is_csharp_explicit_interface_node(node_by_id.get(e.get("target")) or {})
        },
    }


def _csharp_collapse_overloads(candidates: list[str], argc: object, index: dict) -> list[str]:
    """Fold the overloads of one C# method among ``candidates`` into one (#4584).

    Overloads of a name on one type are separate nodes, so a bare-name lookup
    sees them as rival definitions and, all in one file, no tie-breaker can
    choose. The call's argument count picks the overload when exactly one fits;
    otherwise the first declared one that fits it stands for the name (the
    first declared at all when none fits, as when the overloads were a single
    node, #5920). ``index`` is ``_csharp_overload_index``.
    """
    owner = index["owner"]
    groups: dict[tuple, list[str]] = {}
    for c in candidates:
        groups.setdefault((owner[c],) if c in owner else (None, c), []).append(c)
    if len(groups) == len(candidates):
        return candidates
    keep: set[str] = set()
    for members in groups.values():
        if len(members) == 1:
            keep.add(members[0])
            continue
        overloads = [index["node"][m] for m in members]
        call_argc = argc if isinstance(argc, int) else None
        picked = (_csharp_pick_overload(overloads, call_argc)
                  or _first_fitting_overload(overloads, call_argc))
        keep.add(picked["id"] if picked is not None else members[0])
    return [c for c in candidates if c in keep]


def _resolve_csharp_member_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Resolve C# member calls (``recv.Method()``) to the receiver's declared type
    (#1609), namespace-aware (#1620).

    The shared cross-file pass drops every ``is_member_call`` because a bare method
    name collides across the corpus — and for C# an in-file bare match silently
    mis-bound ``_server.Save()`` to an unrelated ``Cache.Save()``. The C# extractor
    records each member call's receiver and stamps ``receiver_type`` on the raw
    call from a METHOD-scoped ``name -> Type`` table of class fields/properties
    plus the declaring method's params/locals (#2299 — per-method like Java, so a
    name rebound in a different method never poisons this one; same-method
    conflicts and untypable rebindings are still POISONED, so a shadowing local of
    a different type produces no edge rather than a wrong one). This pass resolves
    the stamped type name with the same namespace/using/alias scoping machinery the
    type-reference pass uses (``CsharpNameResolver``), so a class name duplicated
    across namespaces still binds to the one in scope; only when scoping knows
    nothing about the name does it fall back to the corpus-wide unique bare-name
    match (the god-node guard). An untypable/ambiguous receiver is skipped — never
    a guess.

    Receiver typing, by precision tier:
      * ``this.M()`` — receiver is the caller's own enclosing class -> EXTRACTED.
      * ``base.M()`` — the caller's single resolvable base class -> EXTRACTED.
      * ``Type.M()`` (capitalized) — the type is named explicitly in source -> EXTRACTED.
      * ``recv.M()`` / ``this.recv.M()`` — ``recv`` typed via the extractor's
        method-scoped field/property/param/local table (``receiver_type`` on the
        raw call) -> INFERRED.

    A method not declared on the receiver's type is looked up through its
    ``inherits`` chain; a chain containing an unresolvable (out-of-corpus) base
    poisons the lookup — the method may live there, so no edge is emitted.

    Must run after id-disambiguation so node ids and caller_nids are final.
    """
    def _key(label: str) -> str:
        # Case and `_` are part of a C# name: `Put` and `_Put` are two
        # methods, so `this.Put()` must not bind to `_Put` (#4415). Only the
        # label decoration (`.Put()`) goes.
        return re.sub(r"\W+", "", str(label))

    contained = {e.get("target") for e in all_edges if e.get("relation") == "contains"}

    type_def_nids: dict[str, list[str]] = {}
    node_by_id: dict[str, dict] = {}
    for n in all_nodes:
        node_by_id[n.get("id")] = n
        if n.get("source_file") and n.get("id") in contained and _is_type_like_definition(n):
            type_def_nids.setdefault(_key(n.get("label", "")), []).append(n["id"])

    # Namespace/using/alias-aware simple-name resolution, shared with the C#
    # type-reference pass (which has already arbitrated inherits/implements/
    # references targets by the time the resolver registry runs).
    resolver = CsharpNameResolver(all_nodes, all_edges)

    # (type_node_id, method_key) -> method_node_id, and caller -> enclosing type.
    # C# owns its methods via `method` edges.
    method_index: dict[tuple[str, str], str] = {}
    method_peers: dict[tuple[str, str], list[dict]] = {}
    enclosing_type: dict[str, str] = {}
    for e in all_edges:
        if e.get("relation") == "defines" and e.get("context") == "field":
            # A property/indexer whose accessors make calls is a caller in
            # its type, like a method; it is never a method_index target.
            owner, member = e.get("source"), e.get("target")
            if _is_cs_file(e.get("source_file")) and isinstance(owner, str) and isinstance(member, str):
                enclosing_type.setdefault(member, owner)
            continue
        if e.get("relation") != "method":
            continue
        src, tgt = e.get("source"), e.get("target")
        tnode = node_by_id.get(tgt)
        if tnode is None:
            continue
        enclosing_type.setdefault(tgt, src)
        if is_csharp_constructor_node(tnode):
            continue  # owns its calls (enclosing_type), but is never `x.Name()`
        if is_csharp_explicit_interface_node(tnode):
            continue  # `int IA.Get()` owns its calls, but is reached only through IA
        if (tnode.get("metadata") or {}).get("kind") == "operator":
            continue  # `operator +` is never written as a call name
        # Overloads share a key: the first declared one stands for the name,
        # and the call's argument count picks among them below (#4584).
        method_key = (src, _key(tnode.get("label", "")))
        method_index.setdefault(method_key, tgt)
        method_peers.setdefault(method_key, []).append(tnode)

    # Base-class chain from `inherits` edges (C# files only). The type-reference
    # pass has already re-pointed each resolvable base to its real definition and
    # left unresolvable ones on dangling sourceless stubs — a stub target marks
    # the derived type's base chain as UNRESOLVED (poison: an inherited-member
    # lookup through it must bail, the member may be declared out of corpus).
    bases_of: dict[str, list[str]] = {}
    unresolved_base: set[str] = set()
    for e in all_edges:
        if e.get("relation") != "inherits":
            continue
        src_file = e.get("source_file")
        if not _is_cs_file(src_file):
            continue
        src, tgt = e.get("source"), e.get("target")
        if not (isinstance(src, str) and isinstance(tgt, str)):
            continue
        tnode = node_by_id.get(tgt)
        if tnode is None or not tnode.get("source_file"):
            unresolved_base.add(src)
        else:
            bucket = bases_of.setdefault(src, [])
            if tgt not in bucket:
                bucket.append(tgt)

    def _method_on_type_or_bases(type_nid: str, callee_key: str) -> str | None:
        """The method's definition on the type or its resolvable base chain.

        A type that declares the method directly wins (overrides shadow the
        base). Otherwise walk `inherits` upward; an unresolved base anywhere the
        walk actually reaches poisons the lookup (no edge), as does anything
        other than exactly one declaration found.
        """
        hits: set[str] = set()
        seen: set[str] = set()
        frontier = [type_nid]
        while frontier:
            nid = frontier.pop()
            if nid in seen:
                continue
            seen.add(nid)
            method_nid = method_index.get((nid, callee_key))
            if method_nid:
                hits.add(method_nid)
                continue  # an override shadows anything above it
            if nid in unresolved_base:
                return None  # the method may live on the out-of-corpus base
            frontier.extend(bases_of.get(nid, []))
        return next(iter(hits)) if len(hits) == 1 else None

    def _resolve_type_name_nid(type_name: str | None, caller_node: dict | None,
                               src_file: str) -> str | None:
        """Resolve a declared type name to exactly one definition node id.

        Namespace/using/alias scoping first (so `Svc` duplicated across
        namespaces binds to the one in scope); when scoping is decisive but
        ambiguous, bail. Only when scoping knows nothing about the name fall
        back to the corpus-wide unique bare-name match (which also covers
        nested types, absent from the scoped index).
        """
        if not type_name:
            return None
        if caller_node is not None:
            resolved, decisive = resolver.resolve_type_name(
                type_name, caller_node, src_file
            )
            if resolved:
                return resolved
            if decisive:
                return None
        type_defs = type_def_nids.get(_key(type_name), [])
        return type_defs[0] if len(type_defs) == 1 else None

    def _park_if_absent(type_name: str | None, caller_node: dict | None, rc: dict) -> None:
        """Park a call whose receiver type is declared nowhere in this corpus (#3152).

        ``_resolve_type_name_nid`` collapses "absent", "ambiguous" and "scoping was
        decisive" into one ``None``, and only the first is a cross-repo candidate,
        so re-check the bare-name index instead of trusting the ``None``.

        A well-known BCL name is NOT a cross-repo candidate: ``string``/``int``
        receivers are typed now that extension methods need their declared type
        (#4828), and parking every ``x.ToString()`` would stamp a useless
        ``unresolved_calls`` payload on most caller nodes in a .NET corpus.
        """
        if type_name and not type_def_nids.get(_key(type_name)):
            if str(type_name).lower() in _CSHARP_WELL_KNOWN_TYPES:
                return
            _park_unresolved_member_call(
                caller_node, rc.get("callee"), type_name, "csharp", rc,
            )

    # Field/property declared types per class, for `x.F.M()` (#4246).
    class_fields = _bind_member_field_tables(per_file, all_nodes, lang="csharp")
    # Calls in a field or property initializer are attributed to the type itself.
    type_nids = {nid for nids in type_def_nids.values() for nid in nids}

    def _field_type_nid(type_nid: str, field: str) -> str | None:
        """The declared type of ``field`` on ``type_nid`` or its base chain.

        Same rules as the method lookup: an unresolved base the walk reaches,
        more than one declaration, or an array/list-typed field (``F[i]`` would
        be the element, ``F`` itself is not) yields None.
        """
        hits: set[tuple[str, str]] = set()
        seen: set[str] = set()
        frontier = [type_nid]
        while frontier:
            nid = frontier.pop()
            if nid in seen:
                continue
            seen.add(nid)
            fields = class_fields.get(nid, {})
            if field in fields:
                if field + "[]" in fields:
                    return None
                hits.add((nid, fields[field]))
                continue
            if nid in unresolved_base:
                return None
            frontier.extend(bases_of.get(nid, []))
        if len(hits) != 1:
            return None
        owner_nid, field_type = next(iter(hits))
        owner = node_by_id.get(owner_nid)
        return _resolve_type_name_nid(
            field_type, owner, (owner or {}).get("source_file", "")
        )

    # A nested type's enclosing type: its static members are in scope too.
    outer_type_of = {
        nested: holder
        for holder, nested_by_label in resolver.nested_types_by_holder.items()
        for nested in nested_by_label.values()
    }

    def _head_is_visible_value(head: str, caller: str, caller_node: dict | None,
                               src_file: str) -> bool:
        """Whether a field/property named ``head`` is in scope at the caller.

        The extractor already rules out the caller's locals, parameters and its
        own type's members; a base type, an enclosing type or a ``using
        static`` type declared in another file is only known here. Any of them
        declaring ``head`` makes ``head.X`` a member access on a value, never a
        namespace or type path.
        """
        owner = enclosing_type.get(caller) or (caller if caller in type_nids else None)
        frontier = [owner] if owner else []
        if caller_node is not None:
            frontier.extend(resolver.static_using_holders(caller_node, src_file))
        seen: set[str] = set()
        while frontier:
            nid = frontier.pop()
            if nid in seen:
                continue
            seen.add(nid)
            if head in class_fields.get(nid, {}):
                return True
            frontier.extend(bases_of.get(nid, []))
            if nid in outer_type_of:
                frontier.append(outer_type_of[nid])
        return False

    def _receiver_path_type(path: list[str], caller: str, caller_node: dict | None,
                            src_file: str, *, member_only: bool) -> tuple[str | None, bool]:
        """The type of a dotted receiver: ``(type id, named in source)``.

        ``path`` is a qualified type path (``Audio.Mixer``,
        ``Acme.Systems.Audio.Mixer``), optionally followed by one static member
        (``...Mixer.Instance``) whose declared type is the receiver's. The
        whole path naming a type is a static call on it (``member_only`` rules
        that out for a ``var`` initializer, which is a value). If both readings
        resolve, nothing is guessed.
        """
        if caller_node is None or _head_is_visible_value(path[0], caller, caller_node, src_file):
            return None, False
        whole = None
        if not member_only:
            whole = resolver.resolve_receiver_type_path(path, caller_node, src_file)
        via_member = None
        if len(path) >= 3:
            owner = resolver.resolve_receiver_type_path(path[:-1], caller_node, src_file)
            if owner:
                via_member = _field_type_nid(owner, path[-1])
        if whole and via_member:
            return None, False
        if whole:
            return whole, True
        return via_member, False

    # Method return types per class, for `var v = R.M<A>()` (#4266).
    method_returns = _bind_member_field_tables(per_file, all_nodes, lang="csharp_returns")

    def _call_return_type_nid(call: list, caller: str, caller_node: dict | None,
                              src_file: str) -> str | None:
        """The type a ``var`` gets from ``R.M<A>()``: M's declared return type.

        M must resolve to exactly one declaration (after matching the number of
        explicit type arguments); a return type that is M's own type parameter
        takes the call-site type argument. Anything unknown yields None.
        """
        recv, method, targs = call
        if recv == "this" or not recv:
            owner = enclosing_type.get(caller) or (caller if caller in type_nids else None)
        else:
            owner = _resolve_type_name_nid(recv, caller_node, src_file)
        method_nid = _method_on_type_or_bases(owner, _key(method)) if owner else None
        decl_type = enclosing_type.get(method_nid) if method_nid else None
        decls = method_returns.get(decl_type, {}).get(method) if decl_type else None
        if not isinstance(decls, list):
            return None
        if targs:
            decls = [d for d in decls if d[1] == len(targs)]
        if len(decls) != 1:
            return None  # missing or an overload we can't choose
        ret = decls[0][0]
        if isinstance(ret, str) and ret.startswith("#"):
            idx = int(ret[1:])
            ret = targs[idx] if idx < len(targs) else None  # inferred: no guess
            return _resolve_type_name_nid(ret, caller_node, src_file)
        decl_node = node_by_id.get(decl_type or "")
        return _resolve_type_name_nid(
            ret, decl_node, (decl_node or {}).get("source_file", "")
        )

    all_raw_calls: list[dict] = []
    for result in per_file:
        all_raw_calls.extend(result.get("raw_calls", []))

    existing_pairs = {(e.get("source"), e.get("target")) for e in all_edges}
    for rc in all_raw_calls:
        if rc.get("lang") != "csharp" or not rc.get("is_member_call"):
            continue
        receiver = rc.get("receiver")
        callee = rc.get("callee")
        caller = rc.get("caller_nid")
        chain = rc.get("receiver_chain") or []
        receiver_path = rc.get("receiver_path") or []
        if not (receiver or chain or receiver_path) or not callee or not caller:
            continue
        src_file = rc.get("source_file", "")
        caller_node = node_by_id.get(caller)
        if not receiver:
            # x.F.M() -> [type of x, "F"]; xs[i].M() -> [element type].
            type_nid = None
            if chain:
                type_nid = _resolve_type_name_nid(chain[0], caller_node, src_file)
                for field in chain[1:]:
                    if not type_nid:
                        break
                    type_nid = _field_type_nid(type_nid, field)
            type_qualified = False
            if not type_nid and receiver_path:
                # `Acme.Audio.Mixer.Reset()` / `Acme.Audio.Mixer.Instance.Play()`:
                # a qualified type path, then at most one static member.
                type_nid, type_qualified = _receiver_path_type(
                    receiver_path, caller, caller_node, src_file, member_only=False,
                )
            if not type_nid:
                continue
        elif receiver == "this":
            type_nid = enclosing_type.get(caller) or (caller if caller in type_nids else None)
            if not type_nid:
                continue
            type_qualified = True
        elif receiver == "base":
            enclosing = enclosing_type.get(caller) or (caller if caller in type_nids else None)
            if not enclosing or enclosing in unresolved_base:
                continue
            bases = bases_of.get(enclosing, [])
            if len(bases) != 1:  # no base, or can't tell which — bail
                continue
            type_nid = bases[0]
            type_qualified = True
        elif rc.get("receiver_var_chain"):
            # `var a = T.P; a.M()` (#5376): `a` has the declared type of P.
            var_chain = rc["receiver_var_chain"]
            type_nid = _resolve_type_name_nid(var_chain[0], caller_node, src_file)
            for field in var_chain[1:]:
                if not type_nid:
                    break
                type_nid = _field_type_nid(type_nid, field)
            if not type_nid:
                continue
            type_qualified = False
        elif rc.get("receiver_var_path"):
            # `var a = Acme.Audio.Mixer.Instance; a.M()`: `a` has the declared
            # type of the static member at the end of the qualified path.
            type_nid, _named = _receiver_path_type(
                rc["receiver_var_path"], caller, caller_node, src_file, member_only=True,
            )
            if not type_nid:
                continue
            type_qualified = False
        elif receiver[:1].isupper():
            # Type.M() — the type is named explicitly. A field/property/local of
            # that name in scope shadows the type (`IStore Store => ...;
            # Store.Save()`, #3797), so the receiver's declared type from the
            # table wins when known; otherwise fall back to the type name.
            type_name = rc.get("receiver_type")
            type_nid = _resolve_type_name_nid(type_name, caller_node, src_file)
            if not type_nid:
                type_nid = _resolve_type_name_nid(receiver, caller_node, src_file)
                if not type_nid:
                    _park_if_absent(type_name or receiver, caller_node, rc)
                    continue
            type_qualified = True
        elif rc.get("receiver_call") and not rc.get("receiver_type"):
            type_nid = _call_return_type_nid(
                rc["receiver_call"], caller, caller_node, src_file
            )
            if not type_nid:
                continue
            type_qualified = False
        elif rc.get("receiver_type"):
            type_name = rc["receiver_type"]
            type_nid = _resolve_type_name_nid(type_name, caller_node, src_file)
            if not type_nid:  # ambiguous or absent -> bail (god-node guard)
                _park_if_absent(type_name, caller_node, rc)
                continue
            type_qualified = False
        elif rc.get("receiver_undeclared"):
            # `_Pair.Make()` / `pair.Create()`: no local, parameter, field or
            # property of that name is in scope, so the receiver names a type
            # like `Type.M()` above, only not Pascal-cased. Bind only when it
            # resolves to exactly one declared type; never park it, since an
            # undeclared lowercase name is as likely a namespace or alias.
            # A field or property inherited from a base class is not in this
            # type's own table either (`_store.Write()` with `_store` declared
            # on the base); member lookup comes before type lookup, so try the
            # base chain first.
            enclosing = enclosing_type.get(caller) or (caller if caller in type_nids else None)
            type_nid = _field_type_nid(enclosing, receiver) if enclosing else None
            if type_nid:
                type_qualified = False
            else:
                type_nid = _resolve_type_name_nid(receiver, caller_node, src_file)
                if not type_nid:
                    continue
                type_qualified = True
        else:
            continue
        method_nid = _method_on_type_or_bases(type_nid, _key(callee))
        if not method_nid:
            continue  # receiver typed, but the type has no such method — skip
        peers = method_peers.get((enclosing_type.get(method_nid), _key(callee)), [])
        if len(peers) > 1:
            picked = _csharp_pick_overload(peers, rc.get("arity"))
            if picked is not None:
                method_nid = picked["id"]
        if method_nid == caller or (caller, method_nid) in existing_pairs:
            continue
        existing_pairs.add((caller, method_nid))
        all_edges.append({
            "source": caller,
            "target": method_nid,
            "relation": "calls",
            "context": "call",
            "confidence": "EXTRACTED" if type_qualified else "INFERRED",
            "confidence_score": 1.0 if type_qualified else 0.85,
            "source_file": src_file,
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })


def _resolve_csharp_extension_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Bind C# extension-method calls (``recv.Ext()``) to their declaration (#4828).

    An extension invocation is static dispatch: the receiver is the first
    argument of a method declared on a *static class*, not a member of the
    receiver's type. ``_resolve_csharp_member_calls`` therefore cannot see it —
    it looks the name up on the receiver's type and its base chain, and an
    extension lives on a sibling type — so a widely used helper had no callers
    in the graph and looked dead.

    The declaration side now records ``extended_type`` (plus arity and a
    type-parameter marker) on the extension node; this pass joins call sites to
    it. Every rule is a C# resolution rule, and anything unprovable is dropped:

      * the receiver's declared type must be in the corpus and its base chain
        fully resolved — an out-of-corpus base may declare an *instance* member
        of that name, which always wins over an extension;
      * the receiver type must declare no instance member of that name;
      * the declaring static class's namespace must be visible at the call site,
        walking the enclosing namespace declarations outward (a file-level
        ``using`` belongs to the compilation unit, so an inner-namespace
        extension wins);
      * the extended type must be the receiver's type or one of its resolved
        base types or interfaces;
      * the declaration must accept the call's argument count, using the same
        ``arity``/``min_arity`` facts #4584 already records (the receiver is one
        parameter short of the call);
      * more than one surviving declaration is ambiguous and binds nothing.

    An open generic (``this T``) or ``this object`` declaration applies to any
    receiver, but only when no exact/base match exists — C# prefers the
    non-generic candidate.

    A receiver whose type the corpus never declares (``string``, ``int``, a
    third-party type) cannot have its instance members enumerated, so the
    instance-wins rule is replaced by two conservative proofs: the member name
    is not one a BCL type owns (``ToString``, ``GetValue``, …), and no regular
    method anywhere in the corpus has that name. Such an edge is INFERRED 0.75,
    one tier below a receiver whose declaration table typed it.

    A chained receiver (``v.ToString().Mask()``) has no type at all: typing it
    needs the inner call's return type, which for a BCL call the corpus does not
    know. The same two proofs apply, with no type-compatibility filter — only a
    name that is unique enough to survive them binds (``v.ToString().Mask()``
    does; anything named like an ordinary member does not). A capitalized
    untyped receiver is a type name (``Convert.ToInt32(x)``), never a value an
    extension can apply to, so it is skipped.

    A keyword type and its System type are one type (``bool`` receiver,
    ``this Boolean``), unless the corpus declares a type of that name. And
    ``x.Value`` on a keyword value type can only be ``Nullable<T>.Value``
    (``char? c; c.Value.IsWs()``), so its type is T.
    """
    def _key(label: str) -> str:
        # Case and `_` are part of a C# name (#4415); drop only the `.M()` decoration.
        return re.sub(r"\W+", "", str(label))

    node_by_id: dict[str, dict] = {n.get("id"): n for n in all_nodes}
    contained = {e.get("target") for e in all_edges if e.get("relation") == "contains"}

    type_def_nids: dict[str, list[str]] = {}
    for nid in contained:
        n = node_by_id.get(nid)
        if (
            n is not None
            and _is_cs_file(n.get("source_file"))
            and _is_type_like_definition(n)
        ):
            type_def_nids.setdefault(_key(n.get("label", "")), []).append(nid)

    resolver = CsharpNameResolver(all_nodes, all_edges)

    # Extension declarations, by the name a call site spells.
    ext_by_name: dict[str, list[dict]] = {}
    method_owner: dict[str, str] = {}
    method_index: dict[tuple[str, str], list[str]] = {}
    for e in all_edges:
        if e.get("relation") != "method":
            continue
        owner, method_nid = e.get("source"), e.get("target")
        mnode = node_by_id.get(method_nid)
        if mnode is None or not _is_cs_file(mnode.get("source_file")):
            continue
        method_owner.setdefault(method_nid, owner)
        method_index.setdefault((owner, _key(mnode.get("label", ""))), []).append(method_nid)
        meta = mnode.get("metadata") or {}
        arity = meta.get("arity")
        if not meta.get("extension") or not isinstance(arity, int):
            continue
        low = meta.get("min_arity")
        ext_by_name.setdefault(_key(mnode.get("label", "")), []).append({
            "method": method_nid,
            "extended": str(meta.get("extended_type") or ""),
            "ext_arity": meta.get("extended_type_arity") or 0,
            "is_type_param": bool(meta.get("extended_is_type_param")),
            "arity": arity,
            "low": low if isinstance(low, int) else arity,
            "variadic": bool(meta.get("variadic")),
            "namespace": str(meta.get("namespace") or ""),
        })
    if not ext_by_name:
        return

    # `ext_by_name` covers only extension declarations; this is every *other*
    # C# method name, used to prove a name is not an ordinary member (#4828).
    ext_method_ids = {d["method"] for decls in ext_by_name.values() for d in decls}
    regular_method_names = {
        key
        for (_owner, key), mids in method_index.items()
        for mid in mids
        if mid not in ext_method_ids
    }

    # Supertype graph. A target with no source_file is a placeholder for a type
    # the corpus never declares: the chain through it is UNRESOLVED.
    supers: dict[str, set[str]] = {}
    for e in all_edges:
        if e.get("relation") not in ("inherits", "implements"):
            continue
        if not _is_cs_file(e.get("source_file")):
            continue
        src, tgt = e.get("source"), e.get("target")
        if isinstance(src, str) and isinstance(tgt, str):
            supers.setdefault(src, set()).add(tgt)

    closure_cache: dict[str, tuple[set[str], bool]] = {}

    def _closure(nid: str) -> tuple[set[str], bool]:
        cached = closure_cache.get(nid)
        if cached is not None:
            return cached
        out: set[str] = set()
        unresolved = False
        stack = [nid]
        while stack:
            cur = stack.pop()
            if cur in out:
                continue
            out.add(cur)
            for sup in supers.get(cur, ()):
                snode = node_by_id.get(sup)
                if snode is None or not snode.get("source_file"):
                    unresolved = True
                    continue
                stack.append(sup)
        closure_cache[nid] = (out, unresolved)
        return out, unresolved

    def _resolve_type_nid(type_name: str | None, caller_node: dict | None,
                          src_file: str) -> tuple[str | None, bool]:
        """(definition nid, decisive). ``(None, True)`` means ambiguous or
        scoping-known-and-unresolvable; ``(None, False)`` means declared nowhere
        in this corpus — the out-of-corpus rung."""
        if not type_name:
            return None, False
        if caller_node is not None:
            resolved, decisive = resolver.resolve_type_name(
                type_name, caller_node, src_file
            )
            if resolved:
                return resolved, True
            if decisive:
                if (type_name.removeprefix("global::").startswith("System.")
                        and _csharp_keyword_type(type_name) in _CSHARP_KEYWORD_TYPE_ALIASES
                        and (type_name.startswith("global::")
                             or "System" not in resolver.aliases_by_file.get(src_file, {}))):
                    return None, False
                return None, True
        hits = type_def_nids.get(_key(type_name), [])
        if len(hits) == 1:
            return hits[0], True
        return None, bool(hits)

    def _same_type(extended: str, recv_name: str) -> bool:
        """Whether an extension's ``this`` type names the receiver's type.

        ``bool`` and ``Boolean`` are one type, unless the corpus declares a
        type of either name (then it is that type, not System's).
        """
        if _key(extended) == _key(recv_name):
            return True
        if type_def_nids.get(_key(extended)) or type_def_nids.get(_key(recv_name)):
            return False
        kw = _csharp_keyword_type(extended)
        return kw in _CSHARP_KEYWORD_TYPE_ALIASES and kw == _csharp_keyword_type(recv_name)

    existing_pairs = {(e.get("source"), e.get("target")) for e in all_edges}
    for result in per_file:
        for rc in result.get("raw_calls") or []:
            if rc.get("lang") != "csharp" or not rc.get("is_member_call"):
                continue
            caller = rc.get("caller_nid")
            callee = rc.get("callee")
            argc = rc.get("arity")
            receiver = rc.get("receiver")
            chain = rc.get("receiver_chain") or []
            if not caller or not callee or not isinstance(argc, int):
                continue
            if receiver == "base":
                continue  # base.M() is nominal dispatch, never an extension
            src_file = str(rc.get("source_file") or "")
            caller_node = node_by_id.get(caller)
            if caller_node is None:
                continue

            recv_name = rc.get("receiver_type")
            if (not recv_name and len(chain) == 2 and chain[1] == "Value"
                    and _csharp_keyword_type(chain[0]) in _CSHARP_KEYWORD_VALUE_TYPES
                    and not type_def_nids.get(_key(chain[0]))):
                # `char? c; c.Value.IsWs()`: a keyword value type has no `Value`
                # member, so this is Nullable<T>.Value, typed T.
                chain = chain[:1]
            if not recv_name and chain:
                if len(chain) > 1:
                    if rc.get("receiver_path") != chain:
                        # `x.F.M()` needs F's declared type, not x's: fail closed
                        # rather than bind the extension to the root's type.
                        continue
                    # `T.P.Ext()` (#5376 records `[T, P]` as both chain and
                    # path): T names a type, not a value, so there is no root
                    # type to bind wrongly. Treat the receiver as untyped, like
                    # the qualified `Ns.T.P.Ext()` and like before #5376.
                else:
                    recv_name = chain[0]
            if not recv_name and receiver == "this":
                owner = method_owner.get(caller)
                owner_node = node_by_id.get(owner) if owner else None
                recv_name = (owner_node or {}).get("label")

            candidates = ext_by_name.get(_key(callee))
            if not candidates:
                continue

            closure: set[str] = set()
            if not recv_name:
                # A capitalized untyped receiver is a type named in source
                # (`Convert.ToInt32(x)`), not a value an extension applies to.
                if receiver and not rc.get("receiver_type") and str(receiver)[:1].isupper():
                    continue
                roc = True
            else:
                recv_nid, decisive = _resolve_type_nid(recv_name, caller_node, src_file)
                if recv_nid is None and decisive:
                    continue  # the receiver's own type is ambiguous here
                roc = recv_nid is None  # receiver type declared nowhere in the corpus

            if not roc:
                closure, unresolved = _closure(recv_nid)
                if unresolved:
                    # An out-of-corpus base may declare this name as an instance
                    # member, which beats any extension. Not provable: no edge.
                    continue
                if any(method_index.get((owner, _key(callee))) for owner in closure):
                    continue  # an instance member (or an override) wins
            else:
                # Instance members of an undeclared type cannot be enumerated;
                # refuse a name a BCL type owns, and a name any regular method
                # in the corpus already spells.
                if callee in _CSHARP_BCL_MEMBER_NAMES:
                    continue
                if _key(callee) in regular_method_names:
                    continue

            for visible in resolver.visible_namespaces(caller_node, src_file):
                at_level = [d for d in candidates if d["namespace"] in visible]
                if at_level:
                    candidates = at_level
                    break
            else:
                continue

            if not recv_name:
                # No type to be compatible with: the guarded name rules above are
                # the whole proof, and a tie stays unbound.
                applicable = candidates
            else:
                exact = [
                    d for d in candidates
                    if not d["is_type_param"] and _same_type(d["extended"], recv_name)
                ]
                inherited = []
                if not roc:
                    inherited = [
                        d for d in candidates
                        if not d["is_type_param"]
                        and _key(d["extended"]) in {
                            _key((node_by_id.get(c) or {}).get("label", "")) for c in closure
                        }
                    ]
                applicable = exact or inherited
                if not applicable:
                    applicable = [
                        d for d in candidates
                        if d["is_type_param"] or d["extended"].lower() in ("object", "dynamic")
                    ]
            if not applicable:
                continue

            fits = [
                d for d in applicable
                if d["low"] <= argc and (argc <= d["arity"] - 1 or d["variadic"])
            ]
            if len(fits) != 1:
                continue  # no declaration accepts this call shape, or ambiguous

            method_nid = fits[0]["method"]
            if method_nid == caller or (caller, method_nid) in existing_pairs:
                continue
            existing_pairs.add((caller, method_nid))
            all_edges.append({
                "source": caller,
                "target": method_nid,
                "relation": "calls",
                "context": "call",
                "confidence": "INFERRED",
                # 0.85 when the extractor's declaration table typed the receiver;
                # 0.75 when the receiver's type is out of corpus (or absent) and
                # the binding rests on the BCL/regular-name guards — the discrete
                # INFERRED rubric in references/extraction-spec.md.
                "confidence_score": 0.75 if roc else 0.85,
                "source_file": src_file,
                "source_location": rc.get("source_location"),
                "weight": 1.0,
            })


def _bind_member_field_tables(
    per_file: list[dict],
    all_nodes: list[dict],
    *,
    lang: str,
) -> dict[str, dict[str, str]]:
    """Bind the exported per-file field tables (#3151) to class node ids.

    Entries are keyed by class label + source_file so they survive every id
    remap; here they are matched back to the one class node carrying that
    label (disambiguated by source_file basename when several share it).
    An entry that stays ambiguous binds nothing - guessing would attach a
    field table to the wrong class.
    """
    by_label: dict[str, list[dict]] = {}
    for n in all_nodes:
        if n.get("label") and n.get("source_file"):
            by_label.setdefault(str(n["label"]), []).append(n)
    bound: dict[str, dict[str, str]] = {}
    for result in per_file:
        for entry in (result.get("member_field_tables") or []):
            if not isinstance(entry, dict) or entry.get("lang") != lang:
                continue
            label, fields = entry.get("class_label"), entry.get("fields")
            if not label or not isinstance(fields, dict):
                continue
            candidates = by_label.get(str(label), [])
            if entry.get("type_path"):
                candidates = [
                    n for n in candidates
                    if (n.get("metadata") or {}).get("type_path") == entry["type_path"]
                    and (n.get("metadata") or {}).get("namespace", "") == entry.get("namespace", "")
                ]
            if len(candidates) > 1:
                sf = str(entry.get("source_file") or "")
                exact = [n for n in candidates if str(n.get("source_file")) == sf]
                if len(exact) == 1:
                    candidates = exact
                else:
                    # the node's source_file may have been relativized since
                    # the entry was written; the basename still identifies it
                    base = os.path.basename(sf)
                    candidates = [
                        n for n in candidates
                        if os.path.basename(str(n.get("source_file"))) == base
                    ]
            if len(candidates) != 1:
                continue
            merged = bound.setdefault(candidates[0]["id"], {})
            for fname, tname in fields.items():
                if merged.get(fname) not in (None, tname):
                    merged.pop(fname, None)  # cross-shard conflict: no guess
                else:
                    merged[fname] = tname
    return bound


# Static methods every PHP enum gets implicitly (`cases()` on all, `from`/`tryFrom`
# on backed ones); they have no method node, so a call binds to the enum itself.
_PHP_ENUM_BUILTIN_STATICS = frozenset({"from", "tryfrom", "cases"})


def _resolve_php_member_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    r"""Resolve PHP ``ClassName::method()`` / ``self::``/``static::``/``parent::``
    static calls against the receiver's class (#3872).

    The shared engine's PHP branch used to treat ``scoped_call_expression`` as a
    bare function call named after the *scope* (``Helper::format()`` bound the
    callee name to ``"Helper"``), so the cross-file bare-name pass silently
    resolved every static call to whichever node happened to share the class's
    label — almost always the class definition itself — instead of the actual
    method, and did so with the generic import-evidence confidence gate even
    though the receiver class is named explicitly in source. The engine now
    captures the real method name as the callee and the scope text as the
    receiver and marks it a member call; this resolver binds it to the class's
    actual method node, mirroring ``_resolve_java_member_calls``.

    ``self::``/``static::`` and ``$this->`` resolve to the enclosing class (exact
    — the keyword names it as unambiguously as a literal class name would).
    ``parent::`` resolves through a single `inherits` edge from the enclosing
    class. Whatever the scope, the method is looked up the `inherits` chain
    level by level: the nearest class that provides it wins (its own method,
    else one from a trait it uses), and a tie on that level binds nothing. Each call site gets its own edge, so a repeat call
    keeps its line (the build folds it into `also_seen`). A
    ``$var::method()`` dynamic scope is left unresolved — PHP has no
    declared-type table for it to resolve against, and guessing would risk the
    same over-connection the #543/#1219 guard exists to prevent. Every other
    scope is treated as a class reference regardless of case (PHP class and
    method names are case-insensitive) or namespace qualification (a
    fully-qualified ``\App\Models\User::method()`` or ``App\Models\User::``
    matches the class's own unqualified label by its last segment).
    """
    def key(label: str) -> str:
        return str(label).strip().removeprefix(".").removesuffix("()").lower()

    def class_key(name: str) -> str:
        return str(name).strip().lstrip("\\").rsplit("\\", 1)[-1].lower()

    contained = {edge.get("target") for edge in all_edges
                 if edge.get("relation") == "contains"}
    node_by_id = {node.get("id"): node for node in all_nodes}

    type_def_nids: dict[str, list[str]] = {}
    for node in all_nodes:
        if (
            _lang_family(node.get("source_file")) == "php"
            and node.get("id") in contained
            and _is_type_like_definition(node)
        ):
            type_def_nids.setdefault(class_key(node.get("label", "")), []).append(node["id"])

    php_type_nids = {nid for nids in type_def_nids.values() for nid in nids}

    method_index: dict[tuple[str, str], set[str]] = {}
    enclosing_type: dict[str, str] = {}
    for edge in all_edges:
        if edge.get("relation") != "method":
            continue
        owner, method = edge.get("source"), edge.get("target")
        method_node = node_by_id.get(method)
        if method_node is None:
            continue
        enclosing_type.setdefault(method, owner)
        method_index.setdefault((owner, key(method_node.get("label", ""))), set()).add(method)

    inherits_bases: dict[str, list[str]] = {}
    used_traits: dict[str, list[str]] = {}
    for edge in all_edges:
        if edge.get("relation") == "inherits":
            inherits_bases.setdefault(edge["source"], []).append(edge["target"])
        elif edge.get("relation") == "mixes_in":
            used_traits.setdefault(edge["source"], []).append(edge["target"])

    # A raw call cached before receivers were typed per call has no
    # `php_receiver_type`; its file's cached result still carries the flat
    # per-file table that typed it then, so it resolves as it did before.
    legacy_type_tables: dict[str, dict[str, str]] = {}
    for result in per_file:
        tt = result.get("php_type_table")
        if tt and tt.get("path"):
            legacy_type_tables[str(tt["path"])] = tt.get("table", {})

    # A closure's node hangs off the file, not the class, so `enclosing_type`
    # does not know it. Its `self::`/`static::`/`parent::` and `$this` are the
    # class of the method it is declared in (#6080), found here through the
    # labels and lines the extractor recorded for both nodes.
    node_by_ref: dict[tuple[str, str, str], str | None] = {}
    for node in all_nodes:
        ref = (str(node.get("source_file", "")), str(node.get("label", "")),
               str(node.get("source_location", "")))
        node_by_ref[ref] = None if ref in node_by_ref else node.get("id")
    closure_scopes: dict[str, list[dict]] = {}
    for result in per_file:
        scopes = result.get("php_closure_scopes") or {}
        path = str(scopes.get("path", ""))
        file_nodes = result.get("nodes") or []

        def node_id(ref: list) -> str | None:
            # The node at the recorded position in this file's node list (ids
            # may since have been salted in place), if it still has that label
            # and line; otherwise the only node with them, if there is one.
            label, location = str(ref[0]), str(ref[1])
            index = ref[2] if len(ref) > 2 else None
            if isinstance(index, int) and 0 <= index < len(file_nodes):
                node = file_nodes[index]
                if (str(node.get("label", "")) == label
                        and str(node.get("source_location", "")) == location):
                    return node.get("id")
            return node_by_ref.get((path, label, location))

        for scope in scopes.get("closures", []):
            own, parent = node_id(scope["closure"]), node_id(scope["parent"])
            if own and parent:
                closure_scopes.setdefault(own, []).append({**scope, "parent": parent})

    def scope_at(caller: str, line: int | None) -> dict | None:
        # Route closures with one label share a node, also with one at file
        # level that has no record: the closure whose lines hold the call is the
        # context. None (the call is in the file-level one), or several that
        # disagree (one line holds both, or no line is known), and nothing is.
        records = closure_scopes[caller]
        if line is not None:
            records = [r for r in records
                       if not r.get("lines") or r["lines"][0] <= line <= r["lines"][1]]
        if not records:
            return None
        keys = ("parent", "no_this", "in_trait", "rebound")
        first = records[0]
        if any(tuple(r.get(k) for k in keys) != tuple(first.get(k) for k in keys) for r in records[1:]):
            return None
        return first

    def class_of(caller: str, receiver: str, line: int | None = None) -> str | None:
        # Up through nested closures to the method. `self::`/`parent::` keep the
        # class unless a closure's scope is rebound; `static::` and `$this` follow
        # the bound object, so any rebinding loses them. A closure that is, or
        # sits in, something `static` has no `$this`. In a trait every one of
        # them names the class that uses the trait, which may override the
        # trait's method, so a closure there resolves nothing.
        seen: set[str] = set()
        while caller in closure_scopes and caller not in seen:
            seen.add(caller)
            scope = scope_at(caller, line)
            if scope is None:
                return None
            if scope.get("in_trait"):
                return None
            rebound = scope.get("rebound")
            if rebound == "scope" or (rebound and receiver in ("static", "this")):
                return None
            if receiver == "this" and scope.get("no_this"):
                return None
            caller = scope["parent"]
        return enclosing_type.get(caller)

    enum_nids = {edge.get("source") for edge in all_edges if edge.get("relation") == "case_of"}

    def provided_by(type_nid: str, name: str) -> set[str]:
        # PHP precedence: the class's own method, then its traits' (nearest
        # `use` first, through traits that use traits), then the parent's.
        level, seen = [type_nid], {type_nid}
        while level:
            found: set[str] = set()
            for nid in level:
                found |= method_index.get((nid, name), set())
            if found:
                return found
            traits = [t for nid in level for t in used_traits.get(nid, []) if t not in seen]
            seen.update(traits)
            level = list(dict.fromkeys(traits))
        return set()

    def declared_from(type_nid: str, name: str) -> str | None:
        # The nearest class up the `inherits` chain that provides NAME wins; two
        # on that nearest level tie and bind nothing, as in Java.
        level, seen = [type_nid], {type_nid}
        while level:
            found: set[str] = set()
            for nid in level:
                found |= provided_by(nid, name)
            if found:
                return next(iter(found)) if len(found) == 1 else None
            bases = [base for nid in level for base in inherits_bases.get(nid, []) if base not in seen]
            seen.update(bases)
            level = list(dict.fromkeys(bases))
        return None

    # One edge per call site, not per pair: the build folds a repeated pair into
    # `also_seen`, so a second call to the same method keeps its line.
    existing_sites = {(edge.get("source"), edge.get("target"), edge.get("source_location"))
                      for edge in all_edges}
    for result in per_file:
        for raw_call in result.get("raw_calls", []):
            if not raw_call.get("is_member_call"):
                continue
            # A remapped extension (`.graphifyrc` `language.inc=php`) is PHP too.
            if _lang_family(raw_call.get("source_file")) != "php":
                continue
            receiver = raw_call.get("receiver")
            callee = raw_call.get("callee")
            caller = raw_call.get("caller_nid")
            if not receiver or not callee or not caller:
                continue

            inferred = False
            receiver_lower = receiver.lower()
            scoped = raw_call.get("php_scoped")
            location = str(raw_call.get("source_location") or "")
            line = int(location[1:]) if location[:1] == "L" and location[1:].isdigit() else None
            # `self::`/`static::`/`parent::` are keywords only as a `::` scope: a
            # `$parent->m()` or `$this->parent->m()` receiver is a variable or
            # property like any other, typed below. class_of() is closure-aware,
            # so these resolve even inside a closure.
            if scoped and receiver_lower in ("self", "static"):
                type_nid = class_of(caller, receiver_lower, line)
                if not type_nid:
                    continue
            elif scoped and receiver_lower == "parent":
                bases = inherits_bases.get(class_of(caller, "parent", line) or "", [])
                if len(bases) != 1:
                    continue
                type_nid = bases[0]
            elif (receiver_lower == "this" and not scoped
                  and raw_call.get("php_this", receiver == "this")):
                # `$this->m()`: the enclosing class, exact like `self::`.
                type_nid = class_of(caller, "this", line)
                if not type_nid:
                    continue
            elif not raw_call.get("php_scoped") and not receiver.startswith("$"):
                # Instance receiver (`$g->m()`, `$this->prop->m()`): the engine
                # typed it from declarations in the call's own scope
                # (_php_receiver_types_at_calls), never the call site, so this rung
                # is INFERRED. An untyped, union or longer-chain receiver has no
                # type ("") and stays unresolved rather than guessing a class name.
                if "php_receiver_type" in raw_call:
                    typed = raw_call["php_receiver_type"] or None
                else:
                    typed = legacy_type_tables.get(
                        str(raw_call.get("source_file", "")), {}).get(receiver)
                if typed is None:
                    continue
                inferred = True
                type_defs = type_def_nids.get(class_key(typed), [])
                if not type_defs:
                    _park_unresolved_member_call(
                        node_by_id.get(caller), callee, typed, "php", raw_call,
                    )
                    continue
                if len(type_defs) != 1:
                    continue
                type_nid = type_defs[0]
            elif not receiver.startswith("$") and "php_scope_nid" in raw_call:
                # Bound by `_resolve_php_type_references` with PHP name rules (use
                # alias / same namespace / leading `\`); empty = names no in-corpus
                # type, so no edge (a same-named class elsewhere is a decoy).
                scope_nid = raw_call["php_scope_nid"]
                if not scope_nid or scope_nid not in php_type_nids:
                    continue
                type_nid = scope_nid
            elif not receiver.startswith("$"):
                type_defs = type_def_nids.get(class_key(receiver), [])
                if not type_defs:
                    _park_unresolved_member_call(
                        node_by_id.get(caller), callee, receiver, "php", raw_call,
                    )
                    continue
                if len(type_defs) != 1:
                    continue
                type_nid = type_defs[0]
            else:
                # Dynamic scope ($var::method()) — no declared-type table to
                # resolve against; leave unresolved rather than guess.
                continue

            method_nid = declared_from(type_nid, key(callee))
            if (
                method_nid is None
                and not inferred
                and type_nid in enum_nids
                and key(callee) in _PHP_ENUM_BUILTIN_STATICS
            ):
                # `Status::from($v)` / `tryFrom` / `cases()` are implicit on every
                # backed/pure enum, so there is no method node: bind to the enum.
                method_nid = type_nid
            site = (caller, method_nid, raw_call.get("source_location"))
            if method_nid is None or method_nid == caller or site in existing_sites:
                continue
            existing_sites.add(site)
            all_edges.append({
                "source": caller,
                "target": method_nid,
                "relation": "calls",
                "context": "call",
                "confidence": "INFERRED" if inferred else "EXTRACTED",
                # Table-typed receiver -> the discrete INFERRED rung (0.85);
                # a source-named class scope stays EXTRACTED (1.0).
                "confidence_score": 0.85 if inferred else 1.0,
                "source_file": raw_call.get("source_file", ""),
                "source_location": raw_call.get("source_location"),
                "weight": 1.0,
            })


def _resolve_php_class_constant_refs(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    r"""Resolve PHP ``Scope::MEMBER`` accesses to enum-case / class nodes.

    ``Status::Active``, ``Status::Active->label()`` and ``match ($x) { Status::Draft => .. }``
    all parse as a ``class_constant_access_expression``. The extractor parks each one
    (``raw_calls`` entries tagged ``php_const_ref``); here the scope is resolved against the corpus' type
    definitions (``self``/``static`` -> enclosing class; any other name by the PHP name
    rules `_resolve_php_type_references` applies per file - ``use`` alias, same namespace,
    leading-``\`` FQCN - stored on the entry as ``php_scope_nid``; only a file that pass
    did not cover falls back to the unique type with that unqualified name,
    case-insensitively because PHP class names are), and the member is matched
    **case-sensitively** - PHP constants and enum cases are case-sensitive.

    * member is a case of the scope enum -> ``references_constant`` edge to the case node
    * otherwise (a ``const`` - not a node - or an unknown member) -> the same relation to
      the scope type itself
    * unresolved or ambiguous scope -> nothing. Source names the class, so the edge is
      EXTRACTED; no guessing.

    This is the only emitter for ``Scope::MEMBER`` (``Foo::class`` is the extractor's);
    one access yields exactly one edge.
    """
    def class_key(name: str) -> str:
        return str(name).strip().lstrip("\\").rsplit("\\", 1)[-1].lower()

    contained = {edge.get("target") for edge in all_edges
                 if edge.get("relation") == "contains"}
    type_def_nids: dict[str, list[str]] = {}
    for node in all_nodes:
        if (
            _lang_family(node.get("source_file")) == "php"
            and node.get("id") in contained
            and _is_type_like_definition(node)
        ):
            type_def_nids.setdefault(class_key(node.get("label", "")), []).append(node["id"])

    node_by_id = {node.get("id"): node for node in all_nodes}
    type_nids = {nid for nids in type_def_nids.values() for nid in nids}
    enclosing_type = {
        edge["target"]: edge["source"] for edge in all_edges
        if edge.get("relation") == "method"
    }
    cases_of: dict[str, dict[str, str]] = {}
    for edge in all_edges:
        if edge.get("relation") != "case_of":
            continue
        case_node = node_by_id.get(edge.get("target"))
        if case_node is not None:
            cases_of.setdefault(edge["source"], {}).setdefault(
                str(case_node.get("label", "")), case_node["id"])

    existing = {(e.get("source"), e.get("target"), e.get("relation")) for e in all_edges}
    for result in per_file:
        for ref in result.get("raw_calls", []):
            if not ref.get("php_const_ref"):
                continue
            caller, scope, member = ref.get("caller_nid"), ref.get("receiver"), ref.get("const_name")
            if not caller or not scope or not member or caller not in node_by_id:
                continue
            if scope.startswith("$"):
                continue
            if scope.lower() in ("self", "static"):
                # A method's owner; a property default / constant initializer is
                # attributed to the class node itself.
                type_nid = enclosing_type.get(caller)
                if type_nid is None and caller in type_nids:
                    type_nid = caller
            elif scope.lower() == "parent":
                continue
            elif "php_scope_nid" in ref:
                # Bound by `_resolve_php_type_references` with PHP name rules (use
                # alias / same namespace / leading `\`); empty = names no in-corpus
                # type, so no edge (a same-named type elsewhere is a decoy).
                type_nid = ref["php_scope_nid"] or None
                if type_nid not in type_nids:
                    type_nid = None
            else:
                # The name pass did not cover this file (no parser, or a
                # multi-namespace file): only a unique unqualified name binds.
                defs = type_def_nids.get(class_key(scope), [])
                type_nid = defs[0] if len(defs) == 1 else None
            if not type_nid:
                continue
            target = cases_of.get(type_nid, {}).get(member, type_nid)
            if target == caller or (caller, target, "references_constant") in existing:
                continue
            existing.add((caller, target, "references_constant"))
            all_edges.append({
                "source": caller,
                "target": target,
                "relation": "references_constant",
                "confidence": "EXTRACTED",
                "confidence_score": 1.0,
                "source_file": ref.get("source_file", ""),
                "source_location": ref.get("source_location"),
                "weight": 1.0,
            })


def _resolve_java_member_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Resolve Java member calls against the receiver's declared type.

    Explicit type receivers, ``this`` and ``super`` are exact. Fields declared on the
    caller's class plus method parameters and explicit locals are inferred from
    the extractor's method-scoped type table. A missing or ambiguous receiver
    type is skipped rather than falling back to a bare method-name match.

    A bare `m()` or `field.m()` the caller's file could not bind names a member
    the class inherits from a supertype in another file: the nearest supertype
    declaring it is the target, and a tie on one level binds nothing.

    A receiver that is itself a call (`builder().size(3).build()`), a `new T()`
    or a cast is typed step by step from the declared return types the
    extractor put on method nodes (`_java_ret`). A class-qualified static
    field (`Service.INSTANCE.get()`, and `Service.INSTANCE.other().m()`) is
    the same walk: the field's declared type on that class, including one
    inherited from a superclass, types the next step. A local, parameter, or
    field that shadows the class name is not that class. An instance field
    accessed as `Type.field` is not.

    A method reference (`svc::run`) is typed the same way and links as an
    INFERRED ``indirect_call``. It has no argument list, so an overloaded name
    binds nothing.
    """
    def key(label: str) -> str:
        return str(label).strip().removeprefix(".").removesuffix("()")

    contained = {edge.get("target") for edge in all_edges
                 if edge.get("relation") == "contains"}
    node_by_id = {node.get("id"): node for node in all_nodes}

    type_def_nids: dict[str, list[str]] = {}
    for node in all_nodes:
        if (
            node.get("source_file")
            and node.get("id") in contained
            and _is_type_like_definition(node)
        ):
            type_def_nids.setdefault(key(node.get("label", "")), []).append(node["id"])

    method_index: dict[tuple[str, str], set[str]] = {}
    enclosing_type: dict[str, str] = {}
    for edge in all_edges:
        if edge.get("relation") != "method":
            continue
        owner, method = edge.get("source"), edge.get("target")
        method_node = node_by_id.get(method)
        if method_node is None:
            continue
        enclosing_type.setdefault(method, owner)
        method_index.setdefault((owner, key(method_node.get("label", ""))), set()).add(method)
    # A field initializer or an initializer block is credited to its class, so
    # the class itself is the caller and encloses its own calls.
    for type_nids in type_def_nids.values():
        for type_nid in type_nids:
            enclosing_type.setdefault(type_nid, type_nid)

    def _one(hits: set[str] | list[str], argc: object) -> str | None:
        """The single method ``hits`` name, else None. Several overloads of one
        class are one method: the one the call's argument count fits when
        exactly one does (#5251), else the first declared (below). Overloads in
        different classes stay ambiguous, as the same-name rule has always
        treated them."""
        if len(hits) == 1:
            return next(iter(hits))
        owners = {enclosing_type.get(h) for h in hits}
        if len(owners) != 1 or not isinstance(argc, int):
            return None
        def _line(h: str) -> int:
            loc = str((node_by_id.get(h) or {}).get("source_location") or "")
            return int(loc[1:]) if loc[1:].isdigit() else 0

        fits = []
        for h in hits:
            meta = (node_by_id.get(h) or {}).get("metadata") or {}
            arity = meta.get("arity")
            if (isinstance(arity, int) and meta.get("min_arity", arity) <= argc
                    and (argc <= arity or meta.get("variadic"))):
                fits.append(h)
        if len(fits) == 1:
            return fits[0]
        # Several fit (`run(String)` / `run(int)`) or none does: the first
        # declared overload stands for the name, as it did when overloads were
        # one node, and as the same-file walk and the bare-name fallback pick.
        # Never one whose arity cannot take the call when another can: a
        # 2-argument call does not mean `build(A)` (#5920).
        return min(fits or hits, key=lambda h: (_line(h), h))

    existing_pairs = {(edge.get("source"), edge.get("target")) for edge in all_edges}
    # Inherited fields (#3151): a field declared on a superclass - possibly in
    # another file - types a `this.<field>` receiver in the subclass. Safe
    # because `this.` names a field by construction; no local can shadow it.
    # The per-file tables ride the results keyed by class label + source_file
    # (never node id, see #3150); bind each to its class node, ambiguity skips.
    inherits_bases: dict[str, list[str]] = {}
    supertypes: dict[str, list[str]] = {}
    enum_constants: dict[tuple[str, str], str] = {}
    for edge in all_edges:
        if edge.get("relation") == "inherits":
            inherits_bases.setdefault(edge["source"], []).append(edge["target"])
        if edge.get("relation") in ("inherits", "implements"):
            supertypes.setdefault(edge["source"], []).append(edge["target"])
        if edge.get("relation") == "case_of":
            src, tgt = edge.get("source"), edge.get("target")
            tgt_node = node_by_id.get(tgt)
            if src and tgt and tgt_node is not None and tgt_node.get("label"):
                enum_constants[(src, str(tgt_node["label"]))] = tgt
    class_fields = _bind_member_field_tables(per_file, all_nodes, lang="java")
    static_fields = _bind_member_field_tables(per_file, all_nodes, lang="java_static")
    qualified_types: dict[str, list[str]] = {}
    for node in all_nodes:
        identity = node.get("_java_type")
        if not isinstance(identity, dict) or node.get("id") not in contained:
            continue
        qualified = ".".join(
            part for part in (identity.get("package"), identity.get("path")) if part
        )
        qualified_types.setdefault(qualified, []).append(node["id"])

    def _inherited_field_type(
        class_nid: str | None,
        field: str,
        bases: dict[str, list[str]] = inherits_bases,
        tables: dict[str, dict[str, str]] | None = None,
    ) -> tuple[str, str] | None:
        fields = class_fields if tables is None else tables
        seen: set = set()
        queue = [class_nid]
        while queue:
            cls = queue.pop(0)
            if not cls or cls in seen:
                continue
            seen.add(cls)
            hit = fields.get(cls, {}).get(field)
            if hit:
                return hit, cls
            queue.extend(bases.get(cls, []))
        return None

    def _inherited_method(class_nid: str, callee_key: str, argc: object = None) -> str | None:
        # Java's "class wins": a method declared up the superclass chain beats
        # an interface default, whatever the depth. Only then the interfaces,
        # level by level. The class itself was searched in-file.
        seen = {class_nid}
        chain: list[str] = []
        cls = class_nid
        while len(parents := [b for b in inherits_bases.get(cls, []) if b not in seen]) == 1:
            cls = parents[0]
            seen.add(cls)
            chain.append(cls)
        for nid in chain:
            source_file = node_by_id.get(nid, {}).get("source_file")
            if source_file and _lang_family(source_file) != "jvm":
                return None
            declared = method_index.get((nid, callee_key))
            if declared:
                return _one(declared, argc)
        level = list(dict.fromkeys(
            base for nid in [class_nid, *chain] for base in supertypes.get(nid, []) if base not in seen
        ))
        while level:
            hits: set[str] = set()
            for nid in level:
                seen.add(nid)
                source_file = node_by_id.get(nid, {}).get("source_file")
                if source_file and _lang_family(source_file) != "jvm":
                    return None
                hits |= method_index.get((nid, callee_key), set())
            if hits:
                return _one(hits, argc)
            level = list(dict.fromkeys(
                base for nid in level for base in supertypes.get(nid, []) if base not in seen
            ))
        return None

    def _emit(caller: str, method_nid: str, raw_call: dict, exact: bool) -> None:
        existing_pairs.add((caller, method_nid))
        # `svc::run` hands the method over to be called later, as an
        # `indirect_call` does in the other languages (#1566).
        indirect = bool(raw_call.get("indirect"))
        exact = exact and not indirect
        all_edges.append({
            "source": caller,
            "target": method_nid,
            "relation": "indirect_call" if indirect else "calls",
            "context": raw_call.get("context", "argument") if indirect else "call",
            "confidence": "EXTRACTED" if exact else "INFERRED",
            "confidence_score": 1.0 if exact else 0.85,
            "source_file": raw_call.get("source_file", ""),
            "source_location": raw_call.get("source_location"),
            "weight": 1.0,
        })

    def _jvm_bases(type_nid: str) -> list[str] | None:
        bases = inherits_bases.get(type_nid, [])
        for base in bases:
            family = _lang_family(node_by_id.get(base, {}).get("source_file"))
            if base == type_nid or family != "jvm":
                return None
        return bases

    def _method_on_type_or_bases(type_nid: str, callee_key: str, argc: object = None) -> str | None:
        hits: set[str] = set()
        seen: set[str] = set()
        frontier = [type_nid]
        while frontier:
            nid = frontier.pop()
            if nid in seen:
                continue
            seen.add(nid)
            declared = method_index.get((nid, callee_key))
            if declared:
                hits |= declared
                continue
            bases = _jvm_bases(nid)
            if bases is None:
                return None
            frontier.extend(bases)
        return _one(hits, argc)

    def _type_named(name: str, near: str | None) -> str | None:
        name = key(name)
        owner = enclosing_type.get(near or "", near)
        context = node_by_id.get(owner, {}).get("_java_type", {})
        package = context.get("package", "")

        def lookup(qualified: str) -> list[str]:
            return qualified_types.get(qualified, [])

        def unique(defs: list[str] | set[str]) -> str | None:
            return next(iter(defs)) if len(defs) == 1 else None

        first, dot, rest = name.partition(".")

        def member_types(scope: str, member: str) -> set[str]:
            hits: set[str] = set()
            seen: set[str] = set()
            frontier = [scope]
            while frontier:
                nid = frontier.pop()
                if nid in seen:
                    continue
                seen.add(nid)
                identity = node_by_id.get(nid, {}).get("_java_type", {})
                if not identity:
                    continue
                qualified = ".".join(
                    part for part in (identity.get("package"), identity.get("path"), member) if part
                )
                declared = lookup(qualified)
                if declared:
                    hits.update(declared)
                else:
                    frontier.extend(supertypes.get(nid, []))
            return hits

        def nested_type(defs: list[str] | set[str], suffix: str) -> str | None:
            target = unique(defs)
            for member in suffix.split(".") if suffix else []:
                if target is None:
                    return None
                target = unique(member_types(target, member))
            return target

        path = context.get("path", "")
        while path:
            scope_name = ".".join(part for part in (package, path) if part)
            scopes = lookup(scope_name)
            if path.rsplit(".", 1)[-1] == first:
                return nested_type(scopes, rest)
            members = {nid for scope in scopes for nid in member_types(scope, first)}
            if members:
                return nested_type(members, rest)
            path = path.rpartition(".")[0]
        imports = context.get("imports", [])
        explicit = [
            imported for imported in imports
            if not imported.endswith(".*") and imported.rsplit(".", 1)[-1] == first
        ]
        if explicit:
            imported_hits = {
                nid for imported in explicit
                for nid in lookup(imported)
            }
            return nested_type(imported_hits, rest)
        for qualified in dict.fromkeys((".".join(part for part in (package, name) if part), name)):
            parts = qualified.split(".")
            for length in range(1, len(parts) + 1):
                if hits := lookup(".".join(parts[:length])):
                    return nested_type(hits, ".".join(parts[length:]))
        wildcard_hits = {
            nid for imported in imports if imported.endswith(".*")
            for nid in lookup(imported[:-1] + first)
        }
        if wildcard_hits:
            return nested_type(wildcard_hits, rest)
        if dot or imports:
            return None
        defs = type_def_nids.get(name, [])
        return unique(defs)

    def _chain_type(chain: list, caller: str, depth: int = 0) -> str | None:
        kind = chain[0] if chain and depth <= 16 else None
        if kind == "type":
            return _type_named(chain[1], caller)
        if kind == "field_type":
            declared = _inherited_field_type(enclosing_type.get(caller), chain[1], supertypes)
            return _type_named(*declared) if declared else None
        if kind == "this":
            return enclosing_type.get(caller)
        if kind == "super":
            bases = _jvm_bases(enclosing_type.get(caller, ""))
            return bases[0] if bases and len(bases) == 1 else None
        if kind == "call":
            owner = (enclosing_type.get(caller) if chain[2] is None
                     else _chain_type(chain[2], caller, depth + 1))
            method_nid = (
                _method_on_type_or_bases(owner, key(chain[1]), chain[3] if len(chain) > 3 else None)
                if owner else None
            )
            returned = node_by_id.get(method_nid or "", {}).get("_java_ret")
            return _type_named(returned, method_nid) if returned else None
        if kind == "field":
            # `Type.FIELD` — the static field's declared type, then the chain
            # continues (`Type.FIELD.other().m()`). Not an instance field.
            owner = _chain_type(chain[2], caller, depth + 1)
            declared = (
                _inherited_field_type(owner, chain[1], tables=static_fields) if owner else None
            )
            if declared:
                return _type_named(*declared)
            if owner and (owner, chain[1]) in enum_constants:
                return owner
            return None
        return None

    for result in per_file:
        constructor_pairs: set[tuple[str, str]] | None = None
        # One edge survives per pair, so direct calls go before method references.
        for raw_call in sorted(result.get("raw_calls", []), key=lambda c: bool(c.get("indirect"))):
            if raw_call.get("lang") != "java":
                continue
            receiver = raw_call.get("receiver")
            callee = raw_call.get("callee")
            caller = raw_call.get("caller_nid")
            if raw_call.get("java_constructor"):
                # Constructors belong to the named type and are never inherited.
                # An implicit constructor is represented by the type itself.
                owner_id = _type_named(callee, caller)
                if owner_id:
                    name = callee.rsplit(".", 1)[-1]
                    constructors = {
                        nid for nid in method_index.get((owner_id, name), ())
                        if (node_by_id[nid].get("metadata") or {}).get("kind") == "constructor"
                    }
                    target = _one(constructors, raw_call.get("arity")) if constructors else owner_id
                    # A return-type reference can share the implicit constructor's endpoints.
                    if constructor_pairs is None:
                        constructor_pairs = {
                            (e["source"], e["target"]) for e in result.get("edges", [])
                            if e.get("relation") == "calls"
                        }
                    if target and target != caller and (caller, target) not in constructor_pairs:
                        constructor_pairs.add((caller, target))
                        _emit(caller, target, raw_call, True)
                continue
            if not raw_call.get("is_member_call"):
                class_nid = enclosing_type.get(caller)
                method_nid = _inherited_method(class_nid, key(callee), raw_call.get("arity")) if class_nid and callee else None
                # `new Base()` names a constructor, which is not inherited.
                owner = node_by_id.get(enclosing_type.get(method_nid or ""), {})
                if (method_nid and method_nid != caller and key(owner.get("label", "")) != key(callee)
                        and (caller, method_nid) not in existing_pairs):
                    _emit(caller, method_nid, raw_call, True)
                continue
            chain = raw_call.get("java_receiver_chain")
            qualified_type = raw_call.get("java_qualified_type")
            if (chain or qualified_type) and not receiver and callee and caller:
                type_nid = _chain_type(chain, caller) if chain else None
                if not type_nid and qualified_type and not _inherited_field_type(
                    enclosing_type.get(caller), qualified_type.split(".", 1)[0], supertypes,
                ):
                    # `demo.Svc::stat`: no such field, so a package or outer type.
                    type_nid = _type_named(qualified_type, caller)
                    if not type_nid and "." in qualified_type:
                        owner_name, const_name = qualified_type.rsplit(".", 1)
                        owner = _type_named(owner_name, caller)
                        if owner and (owner, const_name) in enum_constants:
                            type_nid = owner
                method_nid = _method_on_type_or_bases(type_nid, key(callee), raw_call.get("arity")) if type_nid else None
                if method_nid and method_nid != caller and (caller, method_nid) not in existing_pairs:
                    _emit(caller, method_nid, raw_call, False)
                continue
            if not receiver or not callee or not caller:
                continue

            exact = False
            if receiver == "this":
                type_nid = enclosing_type.get(caller)
                exact = True
                if not type_nid:
                    continue
            elif receiver == "super":
                superclasses = _jvm_bases(enclosing_type.get(caller, ""))
                if not superclasses or len(superclasses) != 1:
                    continue
                type_nid = superclasses[0]
                exact = True
            else:
                type_name = raw_call.get("receiver_type")
                type_context = caller
                if field_name := raw_call.get("receiver_field"):
                    declared = _inherited_field_type(enclosing_type.get(caller), field_name, supertypes)
                    if not declared:
                        continue
                    type_name, type_context = declared
                if not type_name and raw_call.get("receiver_unbound"):
                    declared = _inherited_field_type(enclosing_type.get(caller), receiver, supertypes)
                    if declared:
                        type_name, type_context = declared
                if not type_name and receiver[:1].isupper():
                    type_name = receiver
                    exact = True
                if not type_name and receiver.startswith("this."):
                    declared = _inherited_field_type(
                        enclosing_type.get(caller), receiver[len("this."):]
                    )
                    if declared:
                        type_name, type_context = declared
                if not type_name:
                    continue
                type_nid = _type_named(type_name, type_context)
                if not type_nid and not type_def_nids.get(key(type_name.rsplit(".", 1)[-1])):
                    # The type is declared nowhere in this corpus, which in a
                    # multi-repo setup usually means "in a repo this build does
                    # not contain" rather than "does not exist" — park it for the
                    # merge (#3152). An ambiguous name (>1 declaration) is a
                    # local ambiguity that merging only widens, so it stays
                    # dropped, exactly as the guard below already decided.
                    # A method reference is not parked: the merge links what it
                    # parks as a direct call.
                    if not raw_call.get("indirect"):
                        _park_unresolved_member_call(
                            node_by_id.get(caller), callee, type_name, "java", raw_call,
                        )
                    continue
                if not type_nid:
                    continue

            method_nid = _method_on_type_or_bases(type_nid, key(callee), raw_call.get("arity"))
            if not method_nid or method_nid == caller or (caller, method_nid) in existing_pairs:
                continue
            _emit(caller, method_nid, raw_call, exact)


def _resolve_objc_member_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Resolve cross-file Objective-C message sends (``[recv sel]``) to the real
    definition of the receiver's type (#1556).

    The ObjC extractor keeps its same-file selector matching (alloc/init refs,
    dot-syntax accesses, @selector) and additionally emits ``raw_calls`` for every
    message send, with the receiver and the reconstructed selector as the callee.
    This pass types the receiver and emits a cross-file ``calls`` edge ONLY when the
    type resolves to exactly ONE definition (the god-node guard).

    Receiver typing:
      * ``self`` / ``super`` — the caller's own enclosing class -> EXTRACTED.
      * Capitalized receiver (``[Foo new]``) — the type named explicitly -> EXTRACTED.
      * ``[f doThing]`` — ``f`` typed via the file's ``Foo *f`` local table -> INFERRED.
      * ``[self.bar doIt]`` / ``[_ivarBar doIt]`` — the field typed via the class's
        ``@property``/ivar table (locals shadow fields for the bare-identifier
        form) -> INFERRED. Only the exact ``self.<field>`` receiver shape is
        captured; a dotted receiver like ``Foo.shared`` is never passed through,
        because ``_key`` would strip the dot and collide with a real ``FooShared``.
    An uninferable receiver is SKIPPED (no guess), so an ambiguous selector across
    classes never fans out. A receiver typed to a class this corpus declares nowhere
    is parked on the caller for a merged graph to finish (#3152).
    ``_merge_decl_def_classes`` folds each @interface/@impl
    pair into one node, so a paired class clears the single-definition guard.
    ``@protocol`` declarations are excluded from the receiver-type index: a protocol
    is a contract, not a message receiver, and ObjC keeps protocol and class names in
    separate namespaces, so a same-named pair used to both mis-bind a message to the
    protocol's declaration and, when a real class existed, trip the god-node guard.

    Must run after id-disambiguation so node ids and caller_nids are final.
    """
    type_table_by_file: dict[str, dict[str, str]] = {}
    for result in per_file:
        tt = result.get("objc_type_table")
        if tt and tt.get("path"):
            type_table_by_file[tt["path"]] = tt.get("table", {})

    # #1556: cross-file `field -> ClassName` tables merged per class nid (the
    # .h/.m pair share one id, preserved by _merge_decl_def_classes, so the header's
    # @property entries and the impl's ivar entries land in one table). A cross-file
    # conflict on the same (class, field) drops the entry — no guess.
    field_types_by_class: dict[str, dict[str, str]] = {}
    field_conflicts: set[tuple[str, str]] = set()
    for result in per_file:
        ft = result.get("objc_field_types")
        if not ft:
            continue
        for cls_nid, tbl in (ft.get("tables") or {}).items():
            merged = field_types_by_class.setdefault(cls_nid, {})
            for field, tname in tbl.items():
                if (cls_nid, field) in field_conflicts:
                    continue
                prev = merged.get(field)
                if prev is None:
                    merged[field] = tname
                elif prev != tname:
                    del merged[field]
                    field_conflicts.add((cls_nid, field))

    _key = label_key

    contained = {e.get("target") for e in all_edges if e.get("relation") == "contains"}

    def _is_protocol_declaration(n: dict) -> bool:
        """A ``@protocol`` declaration, which the ObjC extractor labels ``<Name>``.

        A protocol is a contract, never a message receiver, so it must not be a
        receiver-typing candidate. It stays a valid target for `implements`; only
        this pass's type index excludes it.
        """
        label = str(n.get("label", "")).strip()
        return label.startswith("<") and label.endswith(">")

    type_def_nids: dict[str, list[str]] = {}
    node_by_id: dict[str, dict] = {}
    for n in all_nodes:
        node_by_id[n.get("id")] = n
        if (n.get("source_file") and n.get("id") in contained
                and _is_type_like_definition(n) and not _is_protocol_declaration(n)):
            type_def_nids.setdefault(_key(n.get("label", "")), []).append(n["id"])

    method_index: dict[tuple[str, str], str] = {}
    enclosing_type: dict[str, str] = {}
    for e in all_edges:
        if e.get("relation") != "method":
            continue
        src, tgt = e.get("source"), e.get("target")
        enclosing_type.setdefault(tgt, src)
        tnode = node_by_id.get(tgt)
        if tnode is not None:
            # Strip the method sigil only. Case and underscores are significant
            # when a header and implementation declare similar selectors.
            method_index[(src, str(tnode.get("label", "")).lstrip("+-"))] = tgt

    all_raw_calls: list[dict] = []
    for result in per_file:
        all_raw_calls.extend(result.get("raw_calls", []))

    existing_pairs = {(e.get("source"), e.get("target")) for e in all_edges}
    # A @property declared on a superclass types [self.<field> ...] in the
    # subclass too (#3151): walk the inherits chain, nearest table first.
    _objc_bases: dict[str, list[str]] = {}
    for e in all_edges:
        if e.get("relation") == "inherits":
            _objc_bases.setdefault(e["source"], []).append(e["target"])

    def _field_type_up_chain(cls, receiver):
        seen: set = set()
        queue = [cls]
        while queue:
            c = queue.pop(0)
            if not c or c in seen:
                continue
            seen.add(c)
            hit = field_types_by_class.get(c, {}).get(receiver)
            if hit:
                return hit
            queue.extend(_objc_bases.get(c, []))
        return None

    def _park_absent(caller: str, callee: str, type_name: str, rc: dict) -> None:
        """Park a typed receiver whose class is declared nowhere here (#3152).

        A builtin type (NSString, DispatchQueue, ...) is not what another repo
        declares, so parking one would only let a same-named user class answer it.
        """
        if type_name in _LANGUAGE_BUILTIN_GLOBALS:
            return
        _park_unresolved_member_call(node_by_id.get(caller), callee, type_name, "objc", rc)

    def _defines_selector(n: dict | None) -> bool:
        """The node is a method DEFINITION, not just a declaration.

        An @implementation lives in a ``.m``/``.mm``; a merged decl/def node keeps
        the impl site in ``definition_file`` while its own ``source_file`` is the
        header. A header-only node is a bare declaration.
        """
        if not n:
            return False
        if n.get("definition_file"):
            return True
        return Path(str(n.get("source_file", ""))).suffix.lower() in (".m", ".mm")

    def _resolve_member_target(type_defs: list[str], callee: str):
        """Target node + relation for a selector sent to ``type_defs`` (or (None, None)).

        One candidate: the selector's method, else the class node (``references``).
        Several candidates with the same class name are a class split across
        directories or categories that ``_merge_decl_def_classes`` left unmerged
        (its fold is dir-local, #1556). Union their members and bind the selector
        only when exactly ONE candidate DEFINES it — two unrelated same-named
        classes that both define it stay ambiguous, so the god-node guard holds.
        """
        if len(type_defs) == 1:
            mnid = method_index.get((type_defs[0], callee))
            return (mnid, "calls") if mnid else (type_defs[0], "references")
        defs = {m for t in type_defs
                if (m := method_index.get((t, callee))) is not None
                and _defines_selector(node_by_id.get(m))}
        if len(defs) == 1:
            return (next(iter(defs)), "calls")
        return (None, None)

    for rc in all_raw_calls:
        if not rc.get("is_member_call"):
            continue
        receiver = rc.get("receiver")
        callee = rc.get("callee")
        caller = rc.get("caller_nid")
        if not receiver or not callee or not caller:
            continue
        src_file = rc.get("source_file", "")
        if rc.get("lang") != "objc":
            continue
        if rc.get("receiver_kind") == "self_field":
            # `[self.bar doIt]`: the extractor stamped the BARE field name; type it
            # via the caller's own class's @property/ivar table. Checked before the
            # capitalized arm so a capitalized field never reads as a class name.
            cls = enclosing_type.get(caller)
            type_name = _field_type_up_chain(cls, receiver) if cls else None
            if not type_name:
                continue
            type_defs = type_def_nids.get(_key(type_name), [])
            if not type_defs:
                _park_absent(caller, callee, type_name, rc)
                continue
            type_qualified = False
        elif receiver in ("self", "super"):
            enc = enclosing_type.get(caller)
            if not enc:
                continue
            type_defs = [enc]
            type_qualified = True
        elif receiver[:1].isupper() and not rc.get("objc_local_type"):
            type_defs = type_def_nids.get(_key(receiver), [])
            if not type_defs:
                _park_absent(caller, callee, receiver, rc)
                continue
            type_qualified = True
        else:
            # Locals shadow fields: the file's `Foo *f` local table first, then the
            # enclosing class's @property/ivar table (covers `[_ivarBar doIt]`).
            type_name = rc.get("objc_local_type") or type_table_by_file.get(src_file, {}).get(receiver)
            if not type_name:
                cls = enclosing_type.get(caller)
                type_name = _field_type_up_chain(cls, receiver) if cls else None
            if not type_name:
                continue
            type_defs = type_def_nids.get(_key(type_name), [])
            if not type_defs:
                _park_absent(caller, callee, type_name, rc)
                continue
            type_qualified = False
        target, relation = _resolve_member_target(type_defs, callee)
        if target is None:
            continue
        if target == caller or (caller, target) in existing_pairs:
            continue
        existing_pairs.add((caller, target))
        all_edges.append({
            "source": caller,
            "target": target,
            "relation": relation,
            "context": "call",
            "confidence": "EXTRACTED" if type_qualified else "INFERRED",
            "confidence_score": 1.0 if type_qualified else 0.85,
            "source_file": src_file,
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })


def _kotlin_package_index(per_file: list[dict]) -> dict[str, list[dict]]:
    """Group per-file results by the Kotlin package they declare.

    ``kotlin_package`` is stamped by the generic engine from the file's
    ``package_header`` (see extractors/engine.py); every node in the file
    inherits it. Files with no package header contribute nothing.
    """
    pkg_results: dict[str, list[dict]] = {}
    for result in per_file:
        pkg = result.get("kotlin_package")
        if pkg:
            pkg_results.setdefault(pkg, []).append(result)
    return pkg_results


_JVM_NAME_SUFFIXES = frozenset({".java", ".kt", ".kts"})
_JAVA_IMPORT_RE = re.compile(
    r"(?m)^\s*import\s+(?:static\s+)?([\w.]+)\s*;"
)


def _jvm_package_name(path: Path, result: dict) -> tuple[str, str] | None:
    """Return ``(source_file, package)`` for a JVM file, or None.

    Kotlin already stamps ``kotlin_package`` on the per-file result. Java has
    no equivalent field, so read the one package declaration directly. The
    declaration is a single line and does not need a second tree-sitter parse.
    """
    suffix = effective_suffix(path).lower()
    if suffix in (".kt", ".kts"):
        source_file = next(
            (n.get("source_file") for n in result.get("nodes", []) if n.get("source_file")),
            str(path),
        )
        return str(source_file), str(result.get("kotlin_package") or "")
    if suffix != ".java":
        return None
    source_file = next(
        (n.get("source_file") for n in result.get("nodes", []) if n.get("source_file")),
        str(path),
    )
    try:
        text = _read_source_text(path, warn=False)
    except OSError:
        text = ""
    match = re.search(r"(?m)^\s*package\s+([\w.]+)\s*;", text)
    return str(source_file), match.group(1) if match else ""


def _jvm_imports_by_file(path: Path, result: dict) -> dict[str, str]:
    """simple name -> written FQN, for imports in one Java/Kotlin file."""
    imports: dict[str, str] = {}
    suffix = effective_suffix(path).lower()
    if suffix in (".kt", ".kts"):
        for edge in result.get("edges", []):
            if edge.get("relation") != "imports":
                continue
            md = edge.get("metadata") or {}
            fqn = md.get("target_fqn")
            if fqn:
                imports[str(md.get("alias") or str(fqn).split(".")[-1])] = str(fqn)
        return imports
    if suffix != ".java":
        return imports
    try:
        text = _read_source_text(path, warn=False)
    except OSError:
        return imports
    for match in _JAVA_IMPORT_RE.finditer(text):
        body = match.group(1).strip()
        if body.endswith(".*") or "." not in body:
            continue
        simple = body.split(".")[-1]
        if simple and simple[0].isupper():
            imports[simple] = body
    return imports


def _resolve_jvm_references(
    per_file: list[dict],
    paths: list[Path],
    all_nodes: list[dict],
    all_edges: list[dict],
    context_nodes: list[dict] | None = None,
    root: Path | None = None,
) -> None:
    """Resolve Java/Kotlin type references through one JVM-wide symbol index.

    Java and Kotlin share package names and class names. The language-specific
    resolvers each build an index from one extension, so a Kotlin import of a
    Java class never sees the Java class, and a Java import of a Kotlin class
    is parked as external. Build the package/name index once over both
    languages and repoint only when the written FQN names exactly one sourced
    type node.

    This runs before the shared call-evidence pass: a Kotlin member call can
    only bind to a Java method after the import edge reaches the Java class.
    """
    by_fqn: dict[str, list[str]] = {}
    pkg_by_file: dict[str, str] = {}
    imports_by_file: dict[str, dict[str, str]] = {}

    for path, result in zip(paths, per_file):
        package_entry = _jvm_package_name(path, result)
        if package_entry is None:
            continue
        source_file, package = package_entry
        pkg_by_file[source_file] = package
        imports_by_file[source_file] = _jvm_imports_by_file(path, result)
        for node in result.get("nodes", []):
            node_source = str(node.get("source_file") or "")
            if node_source != source_file:
                continue
            if not _is_type_like_definition(node):
                continue
            label = str(node.get("label", "")).strip()
            if not label:
                continue
            fqn = f"{package}.{label}" if package else label
            by_fqn.setdefault(fqn, []).append(str(node["id"]))

    # An incremental run re-extracts only changed files; the unchanged corpus
    # arrives as read-only context. Index its types too, or a supertype in an
    # unchanged file never resolves and the edge keeps the extractor's
    # provisional relation (a bare Kotlin supertype stays `implements`).
    context_by_id: dict[str, dict] = {}
    context_pkg: dict[str, str] = {}
    for node in context_nodes or []:
        source_file = str(node.get("source_file") or "")
        if (effective_suffix(source_file).lower() not in _JVM_NAME_SUFFIXES
                or not node.get("id") or not _is_type_like_definition(node)):
            continue
        if source_file not in context_pkg:
            path = Path(source_file)
            if not path.is_absolute() and root is not None:
                path = root / path
            try:
                text = _read_source_text(path, warn=False)
            except OSError:
                text = ""
            match = re.search(r"(?m)^\s*package\s+([\w.]+)", text)
            context_pkg[source_file] = match.group(1) if match else ""
        package = context_pkg[source_file]
        label = str(node.get("label", "")).strip()
        by_fqn.setdefault(f"{package}.{label}" if package else label, []).append(str(node["id"]))
        context_by_id[str(node["id"])] = node

    if not by_fqn:
        return

    node_by_id = {**context_by_id, **{str(n.get("id")): n for n in all_nodes if n.get("id")}}
    repoint = {"imports", "inherits", "extends", "implements", "references"}
    for edge in all_edges:
        if edge.get("relation") not in repoint:
            continue
        source_file = str(edge.get("source_file") or "")
        if effective_suffix(source_file).lower() not in _JVM_NAME_SUFFIXES:
            continue
        target = str(edge.get("target") or "")
        if not target:
            continue
        target_node = node_by_id.get(target) or {}
        fqn = str((edge.get("metadata") or {}).get("target_fqn") or "")
        simple = ""
        supertype = edge.pop("_kotlin_supertype", None)
        if supertype:
            if "." in supertype:
                fqn = supertype
            else:
                package = pkg_by_file.get(source_file, "")
                local = f"{package}.{supertype}" if package else supertype
                fqn = imports_by_file.get(source_file, {}).get(supertype, local)
        if not fqn:
            label = str(target_node.get("label") or "")
            if target_node and not target_node.get("source_file") and "." in label:
                fqn = label
            elif label and not target_node.get("source_file"):
                simple = label
            else:
                for name in imports_by_file.get(source_file, {}):
                    if _make_id(name) == target:
                        simple = name
                        break
            if not fqn and simple:
                fqn = imports_by_file.get(source_file, {}).get(simple, "")
                if not fqn:
                    package = pkg_by_file.get(source_file, "")
                    fqn = f"{package}.{simple}" if package else simple
        if not fqn:
            continue
        candidates = by_fqn.get(fqn, [])
        if len(candidates) != 1:
            continue
        candidate = candidates[0]
        if supertype and node_by_id.get(candidate, {}).get("_kotlin_class"):
            edge["relation"] = "inherits"
        if candidate == target:
            continue
        # Keep the file-level import edge so `affected <File>` still reaches
        # importers. A bare import target has no node yet; replace a resolved
        # stub, but add the class edge when the target is only a local claim.
        if edge.get("relation") == "imports" and not target_node:
            resolved = dict(edge)
            resolved["target"] = candidate
            all_edges.append(resolved)
        else:
            edge["target"] = candidate


def _resolve_kotlin_import_targets(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Rewrite Kotlin ``imports`` edge targets from the bare last segment to the
    node the written FQN actually names (#2526).

    ``_import_kotlin`` emits ``file --imports--> _make_id(last_segment)`` with
    the full dotted path stamped as ``metadata.target_fqn``. That target dangles
    (node ids carry a file-stem prefix), so build pruned every Kotlin import and
    the import-evidence promotion in the shared call pass never fired. Here the
    per-file ``kotlin_package`` declarations index each package's importable
    (non-member) symbols by exact label; an edge whose ``target_fqn`` splits
    into a known package P plus a Name defined exactly ONCE in P is rewritten to
    that node id. The FQN is written verbatim in source, so the match is exact —
    confidence stays EXTRACTED. Anything else (external dependency, ambiguous
    name) is left untouched and dangles like other languages' external imports.

    Must run BEFORE the shared call pass builds its import-evidence index (it is
    invoked directly in extract(), not via the tail registry run).
    """
    pkg_results = _kotlin_package_index(per_file)
    # package fqn -> {importable label -> [node ids]}. Member labels (leading
    # dot) are not importable as `P.Name`, and sourceless reference stubs are
    # not definitions; both are excluded so they can't shadow the real symbol.
    pkg_symbols: dict[str, dict[str, set[str]]] = {}
    for pkg, results in pkg_results.items():
        by_label = pkg_symbols.setdefault(pkg, {})
        for result in results:
            for n in result.get("nodes", []):
                if not n.get("source_file") or n.get("type") == "namespace":
                    continue
                label = str(n.get("label", ""))
                if not label or label.startswith("."):
                    continue
                by_label.setdefault(label.strip("()"), set()).add(n["id"])
    for node in all_nodes:
        if not str(node.get("source_file", "")).endswith((".kt", ".kts")):
            continue
        metadata = node.get("metadata") or {}
        package = metadata.get("namespace")
        label = str(node.get("label", ""))
        if package and label and not label.startswith(".") and node.get("type") != "namespace":
            pkg_symbols.setdefault(package, {}).setdefault(
                metadata.get("type_path", label.strip("()")), set(),
            ).add(node["id"])
    for e in all_edges:
        if e.get("relation") != "imports":
            continue
        if not str(e.get("source_file", "")).endswith((".kt", ".kts")):
            continue
        fqn = (e.get("metadata") or {}).get("target_fqn", "")
        pkg, _, name = str(fqn).rpartition(".")
        if not pkg or not name:
            continue
        candidates = pkg_symbols.get(pkg, {}).get(name, set())
        if len(candidates) == 1:  # single-candidate guard: never fabricate
            e["target"] = next(iter(candidates))


_C_FAMILY_HEADER_EXTS = frozenset({".h", ".hpp", ".hh", ".hxx", ".cuh", ".inl"})


def _resolve_c_include_edges(
    edges: list[dict],
    resolution_nodes: list[dict],
    root: Path | None = None,
) -> None:
    """Resolve unresolved C/C++/ObjC include edges to matching header file nodes (#4354, #5218).

    When a quoted #include / #import is outside the including file's directory,
    _resolve_c_include_path cannot resolve it, so per-file extraction emits a
    fallback edge targeting a bare stem ID with metadata={"raw_include": ..., "include_kind": "quoted"}.
    This pass runs after canonical node IDs and collision disambiguation are
    established, but before import-evidence indexing.

    Resolution rules:
    1. Only processes unresolved quoted or angle includes (metadata.include_kind
       is "quoted" or "angle" and metadata.raw_include is present). An angle
       include is considered only when it has a directory component
       (`<liba/Bus.h>`); a bare `<name>` is left alone (#5218).
    2. Explicit relative (./ or ../) or absolute paths that failed sibling
       resolution are never resolved via corpus fallback.
    3. Matches the full include path as a path suffix, not merely the basename
       when the include contains directory components.
    4. Prefers exact-case matches over case-insensitive matches.
    5. If no exact-case candidate exists, falls back to case-insensitive matching.
    6. If multiple candidates remain, uses longest-shared-directory-prefix as a
       tie-breaker. Resolves only when one candidate has a strictly greater score
       than all others; ties remain unresolved. This is a heuristic and does not
       claim to reproduce compiler include-order semantics.
    7. Resolved edges point to the canonical target file node ID.
    8. Unresolved edges remain untouched for external stub creation.
    """
    if not edges or not resolution_nodes:
        return

    headers_by_basename: dict[str, list[tuple[dict, str]]] = {}
    headers_by_basename_ci: dict[str, list[tuple[dict, str]]] = {}

    for n in resolution_nodes:
        if n.get("type") == "namespace" or n.get("file_type") == "rationale":
            continue
        sf = n.get("source_file")
        if not sf:
            continue
        sf_str = str(sf)
        sf_p = Path(sf_str)
        if sf_p.suffix.lower() not in _C_FAMILY_HEADER_EXTS:
            continue
        if n.get("label") != sf_p.name:
            continue
        if not n.get("id"):
            continue

        sf_key = _source_key(sf_str, root) if root else sf_str
        cand_path = sf_key.replace("\\", "/").rstrip("/")
        basename = cand_path.split("/")[-1]

        headers_by_basename.setdefault(basename, []).append((n, cand_path))
        headers_by_basename_ci.setdefault(basename.lower(), []).append((n, cand_path))

    if not headers_by_basename:
        return

    def _shared_dir_prefix_len(p1_parts: list[str], p2_parts: list[str]) -> int:
        score = 0
        for a, b in zip(p1_parts, p2_parts):
            if a == b:
                score += 1
            else:
                break
        return score

    for e in edges:
        if e.get("relation") != "imports":
            continue
        md = e.get("metadata")
        if not isinstance(md, dict):
            continue
        include_kind = md.get("include_kind")
        if include_kind not in ("quoted", "angle"):
            continue
        raw = md.get("raw_include")
        if not raw or not isinstance(raw, str):
            continue

        raw_norm = raw.replace("\\", "/").strip()
        if not raw_norm:
            continue
        # An angle include without a directory (`<functional>`, `<config.h>`)
        # names no path to match, so a same-named project header is not
        # evidence for it (#5218).
        if include_kind == "angle" and "/" not in raw_norm:
            continue

        if raw_norm.startswith(("./", "../", "/")):
            continue
        try:
            if Path(raw).is_absolute():
                continue
        except Exception:
            pass

        target_base = raw_norm.split("/")[-1]
        if not target_base:
            continue

        exact_cands = headers_by_basename.get(target_base, [])
        matches = [
            (node, cand_path) for node, cand_path in exact_cands
            if cand_path == raw_norm or cand_path.endswith("/" + raw_norm)
        ]

        if not matches:
            ci_cands = headers_by_basename_ci.get(target_base.lower(), [])
            raw_norm_lower = raw_norm.lower()
            matches = [
                (node, cand_path) for node, cand_path in ci_cands
                if cand_path.lower() == raw_norm_lower or cand_path.lower().endswith("/" + raw_norm_lower)
            ]

        if not matches:
            continue

        winner_node: dict | None = None
        if len(matches) == 1:
            winner_node = matches[0][0]
        else:
            imp_sf = str(e.get("source_file", ""))
            imp_key = _source_key(imp_sf, root) if root else imp_sf
            imp_path = imp_key.replace("\\", "/").rstrip("/")
            imp_parts = imp_path.split("/")[:-1]

            scored: list[tuple[int, dict]] = []
            for node, cand_path in matches:
                cand_parts = cand_path.split("/")[:-1]
                score = _shared_dir_prefix_len(imp_parts, cand_parts)
                scored.append((score, node))

            max_score = max(s[0] for s in scored)
            top_matches = [node for score, node in scored if score == max_score]
            if len(top_matches) == 1:
                winner_node = top_matches[0]
            else:
                winner_node = None

        if winner_node is not None:
            e["target"] = winner_node["id"]
            e.pop("target_file", None)


def _resolve_csharp_constructor_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Link a C# construction to the constructor overload it runs.

    `new X(a, b)` already has a `calls` edge to the type X (in-file or from
    the shared/qualified passes). This adds one to the X constructor whose
    parameter count fits two arguments, and links a constructor's
    `: this(...)` to its own type's overload and `: base(...)` to its base
    type's. Additive: the edge to the type stays.

    Fail closed, never a guess across types or overloads:
      * the type is the one the caller's own `calls` edges already bound for
        that name; none, or two types with the name, gives no edge;
      * `: base(...)` needs exactly one resolvable `inherits` target, and no
        unresolved (out-of-corpus) base;
      * exactly one non-static constructor (explicit or primary) must accept
        the argument count (``_csharp_pick_overload``); a type with no
        declared constructor gets no edge.
    """
    records = [
        rc for result in per_file if isinstance(result, dict)
        for rc in result.get("raw_calls", []) or []
        if rc.get("lang") == "csharp"
        and (rc.get("csharp_ctor_site") or rc.get("csharp_ctor_init"))
    ]
    if not records:
        return
    node_by_id = {n.get("id"): n for n in all_nodes}
    ctors_of: dict[str, list[dict]] = {}
    owner_of: dict[str, str] = {}
    for e in all_edges:
        if e.get("relation") != "method":
            continue
        tnode = node_by_id.get(e.get("target"))
        type_nid = e.get("source")
        if tnode is None or not isinstance(type_nid, str) or not is_csharp_constructor_node(tnode):
            continue
        owner_of.setdefault(tnode["id"], type_nid)
        bucket = ctors_of.setdefault(type_nid, [])
        if all(c["id"] != tnode["id"] for c in bucket):
            bucket.append(tnode)

    def _pick(type_nid: str | None, argc: object) -> dict | None:
        ctors = [
            c for c in ctors_of.get(type_nid or "", [])
            if (c.get("metadata") or {}).get("signature") != "static"
        ]
        if not ctors or not isinstance(argc, int):
            return None
        return _csharp_pick_overload(ctors, argc)

    def _bare(label: object) -> str:
        return re.sub(r"\W+", "", str(label or ""))

    # caller -> bare type name -> {type nid: confidence of the `new` edge}
    built: dict[str, dict[str, dict[str, str]]] = {}
    callers = {rc.get("caller_nid") for rc in records if rc.get("csharp_ctor_site")}
    for e in all_edges:
        if e.get("relation") != "calls" or e.get("source") not in callers:
            continue
        tnode = node_by_id.get(e.get("target"))
        if tnode is None or tnode["id"] in owner_of or not tnode.get("source_file"):
            continue
        built.setdefault(e["source"], {}).setdefault(_bare(tnode.get("label")), {})[
            tnode["id"]
        ] = str(e.get("confidence") or "INFERRED")

    bases_of: dict[str, set[str]] = {}
    unresolved_base: set[str] = set()
    for e in all_edges:
        derived = e.get("source")
        if (e.get("relation") != "inherits" or not isinstance(derived, str)
                or not _is_cs_file(e.get("source_file"))):
            continue
        tnode = node_by_id.get(e.get("target"))
        if tnode is None or not tnode.get("source_file"):
            unresolved_base.add(derived)
        else:
            bases_of.setdefault(derived, set()).add(tnode["id"])

    existing = {
        (e.get("source"), e.get("target")) for e in all_edges if e.get("relation") == "calls"
    }
    for rc in records:
        caller = rc.get("caller_nid")
        if not caller:
            continue
        confidence = "EXTRACTED"
        if rc.get("csharp_ctor_site"):
            types = built.get(caller, {}).get(rc["csharp_ctor_site"], {})
            if len(types) != 1:
                continue
            type_nid, confidence = next(iter(types.items()))
        elif rc.get("csharp_ctor_init") == "this":
            type_nid = owner_of.get(caller)
        else:
            owner = owner_of.get(caller)
            bases = bases_of.get(owner or "", set())
            if owner is None or owner in unresolved_base or len(bases) != 1:
                continue
            type_nid = next(iter(bases))
        target = _pick(type_nid, rc.get("arity"))
        if target is None or target["id"] == caller or (caller, target["id"]) in existing:
            continue
        existing.add((caller, target["id"]))
        all_edges.append({
            "source": caller,
            "target": target["id"],
            "relation": "calls",
            "context": "call",
            "confidence": confidence,
            "confidence_score": 1.0 if confidence == "EXTRACTED" else 0.85,
            "source_file": rc.get("source_file", ""),
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })


def _resolve_csharp_qualified_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Resolve C# constructions that name their namespace (#2997).

    `new Infra.Data.Cache()` reaches the shared pass as the bare name `Cache`,
    so a second `Cache` in another namespace makes it ambiguous and it gets no
    edge, even though the source says which one it means. The reference paths
    (field, property, parameter, return) already honour the qualifier through
    `CsharpNameResolver`; this is the construction twin, built the way
    `_resolve_kotlin_qualified_calls` handles the same shape in Kotlin.

    The prefix must equal a declared namespace exactly. A partially qualified
    `new Data.Cache()` under `using Infra;` stays unresolved rather than
    guessing at the using directives in scope. Exactly one candidate produces an
    edge; zero or several leave the call alone. The pass is additive: an
    ambiguous bare name never had an edge to overwrite.
    """
    raw = [
        rc
        for result in per_file
        for rc in result.get("raw_calls", [])
        if rc.get("lang") == "csharp" and rc.get("qualified_prefix")
        and rc.get("callee") and rc.get("caller_nid")
    ]
    if not raw:
        return

    # (namespace, type name) -> nids, over sourced type declarations only, so a
    # sourceless stub minted for a dangling reference cannot win the match.
    by_namespace: dict[tuple[str, str], list[str]] = {}
    for n in all_nodes:
        if not n.get("_callable_class") or not n.get("source_file"):
            continue
        namespace = str((n.get("metadata") or {}).get("namespace") or "")
        label = str(n.get("label", "")).strip("()")
        if namespace and label:
            by_namespace.setdefault((namespace, label), []).append(n["id"])
    if not by_namespace:
        return

    # Scoped to `calls`: a method that both takes a type as a parameter and
    # constructs it already has a `references` edge to it, and that edge says
    # nothing about whether the construction was resolved.
    existing_pairs = {
        (e.get("source"), e.get("target"))
        for e in all_edges
        if e.get("relation") == "calls"
    }
    for rc in raw:
        candidates = by_namespace.get((rc["qualified_prefix"], rc["callee"]), [])
        if len(candidates) != 1:
            continue
        caller = rc["caller_nid"]
        tgt = candidates[0]
        if tgt == caller or (caller, tgt) in existing_pairs:
            continue
        existing_pairs.add((caller, tgt))
        all_edges.append({
            "source": caller,
            "target": tgt,
            "relation": "calls",
            "context": "call",
            "confidence": "EXTRACTED",  # the namespace is written verbatim in source
            "confidence_score": 1.0,
            "source_file": rc.get("source_file", ""),
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })


def _resolve_kotlin_qualified_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Resolve Kotlin fully-qualified call expressions (#2550).

    ``com.example.nav.NavGraph()`` parses to a nested navigation_expression
    chain; the engine flattens it and stamps the raw_call with
    ``qualified_prefix="com.example.nav"`` + ``lang="kotlin"`` when EVERY chain
    segment is a plain identifier. The shared pass skips member calls, so these
    raw_calls produced no edge at all — this pass is strictly additive.

    Resolution, guarded by exactly-one-candidate at every step:
      * prefix == a declared package FQN P -> candidates are P's top-level
        callables (functions/classes the file node `contains`) named callee;
      * prefix == P + "." + TypeName where TypeName is a class/object declared
        in P -> candidates are that type's methods (`method` edges, `.callee()`
        label).
    Zero or 2+ candidates -> no edge. The FQN is written verbatim in source, so
    a unique match is EXTRACTED.
    """
    pkg_results = _kotlin_package_index(per_file)
    if not pkg_results:
        return
    raw = [
        rc
        for result in per_file
        for rc in result.get("raw_calls", [])
        if rc.get("lang") == "kotlin" and rc.get("qualified_prefix")
        and rc.get("callee") and rc.get("caller_nid")
    ]
    if not raw:
        return

    node_by_id: dict[str, dict] = {n.get("id"): n for n in all_nodes}
    contains_by_source: dict[str, list[str]] = {}
    methods_by_type: dict[str, list[str]] = {}
    for e in all_edges:
        rel = e.get("relation")
        if rel == "contains":
            contains_by_source.setdefault(e.get("source"), []).append(e.get("target"))
        elif rel == "method":
            methods_by_type.setdefault(e.get("source"), []).append(e.get("target"))

    # package fqn -> {name -> [top-level callable nids]} and
    # package fqn -> {name -> [top-level type nids]} (classes/objects).
    pkg_callables: dict[str, dict[str, list[str]]] = {}
    pkg_types: dict[str, dict[str, list[str]]] = {}
    for pkg, results in pkg_results.items():
        callables = pkg_callables.setdefault(pkg, {})
        types = pkg_types.setdefault(pkg, {})
        for result in results:
            file_nid = next(
                (n["id"] for n in result.get("nodes", [])
                 if n.get("source_file")
                 and n.get("label") == Path(str(n["source_file"])).name),
                None,
            )
            if file_nid is None:
                continue
            for tgt in contains_by_source.get(file_nid, []):
                n = node_by_id.get(tgt)
                if n is None or not n.get("source_file"):
                    continue
                name = str(n.get("label", "")).strip("()")
                if not name or name.startswith("."):
                    continue
                if n.get("_callable"):
                    callables.setdefault(name, []).append(tgt)
                if n.get("_callable_class"):
                    types.setdefault(name, []).append(tgt)

    existing_pairs = {(e.get("source"), e.get("target")) for e in all_edges}
    for rc in raw:
        prefix = rc["qualified_prefix"]
        callee = rc["callee"]
        caller = rc["caller_nid"]
        candidates: list[str] = []
        if prefix in pkg_callables:
            # `P.callee()` — a top-level function or class constructor in P.
            candidates = pkg_callables[prefix].get(callee, [])
        else:
            # `P.Type.callee()` — a method of a class/object declared in P.
            pkg, _, type_name = prefix.rpartition(".")
            type_nids = pkg_types.get(pkg, {}).get(type_name, []) if pkg else []
            if len(type_nids) == 1:
                wanted = f".{callee}"
                candidates = [
                    m for m in methods_by_type.get(type_nids[0], [])
                    if str(node_by_id.get(m, {}).get("label", "")).strip("()") == wanted
                ]
        if len(candidates) != 1:  # zero or ambiguous -> no edge (god-node guard)
            continue
        tgt = candidates[0]
        if tgt == caller or (caller, tgt) in existing_pairs:
            continue
        existing_pairs.add((caller, tgt))
        all_edges.append({
            "source": caller,
            "target": tgt,
            "relation": "calls",
            "context": "call",
            "confidence": "EXTRACTED",  # the FQN is written verbatim in source
            "confidence_score": 1.0,
            "source_file": rc.get("source_file", ""),
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })


def _resolve_kotlin_enum_constant_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Resolve Kotlin method calls on enum constants (`Status.OK.log()` / `pkg.Status.OK.log()`)."""
    raw = [
        rc
        for result in per_file
        for rc in result.get("raw_calls", [])
        if rc.get("lang") == "kotlin" and rc.get("qualified_prefix")
        and "." in str(rc["qualified_prefix"]) and rc.get("callee") and rc.get("caller_nid")
    ]
    if not raw:
        return

    node_by_id: dict[str, dict] = {n.get("id"): n for n in all_nodes}
    enum_constants: set[tuple[str, str]] = set()
    enums_by_name: dict[str, list[str]] = {}
    methods_by_type: dict[str, list[str]] = {}
    contains_by_source: dict[str, list[str]] = {}
    seen_enums: set[str] = set()
    for e in all_edges:
        rel = e.get("relation")
        src, tgt = e.get("source"), e.get("target")
        if rel == "case_of" and src and tgt:
            tgt_label = str(node_by_id.get(tgt, {}).get("label", ""))
            if tgt_label:
                enum_constants.add((src, tgt_label))
                if src not in seen_enums:
                    seen_enums.add(src)
                    enum_label = str(node_by_id.get(src, {}).get("label", ""))
                    if enum_label:
                        enums_by_name.setdefault(enum_label, []).append(src)
        elif rel == "method" and src and tgt:
            methods_by_type.setdefault(src, []).append(tgt)
        elif rel == "contains" and src and tgt:
            contains_by_source.setdefault(src, []).append(tgt)

    if not enum_constants:
        return

    pkg_enums: dict[str, dict[str, list[str]]] = {}
    for pkg, results in _kotlin_package_index(per_file).items():
        by_name = pkg_enums.setdefault(pkg, {})
        for result in results:
            file_nid = next(
                (n["id"] for n in result.get("nodes", [])
                 if n.get("source_file")
                 and n.get("label") == Path(str(n["source_file"])).name),
                None,
            )
            if file_nid is None:
                continue
            for tgt in contains_by_source.get(file_nid, []):
                if tgt in seen_enums:
                    enum_label = str(node_by_id.get(tgt, {}).get("label", ""))
                    if enum_label:
                        by_name.setdefault(enum_label, []).append(tgt)

    existing_pairs = {(e.get("source"), e.get("target")) for e in all_edges}
    for rc in raw:
        owner_part, _, const_name = str(rc["qualified_prefix"]).rpartition(".")
        if "." in owner_part:
            pkg, _, type_name = owner_part.rpartition(".")
            enum_candidates = pkg_enums.get(pkg, {}).get(type_name, [])
        else:
            enum_candidates = enums_by_name.get(owner_part, [])
        matching_enums = [eid for eid in enum_candidates if (eid, const_name) in enum_constants]
        if len(matching_enums) != 1:
            continue
        wanted = f".{rc['callee']}"
        method_candidates = [
            m for m in methods_by_type.get(matching_enums[0], [])
            if str(node_by_id.get(m, {}).get("label", "")).strip("()") == wanted
        ]
        if len(method_candidates) != 1:
            continue
        tgt = method_candidates[0]
        caller = rc["caller_nid"]
        if tgt == caller or (caller, tgt) in existing_pairs:
            continue
        existing_pairs.add((caller, tgt))
        all_edges.append({
            "source": caller,
            "target": tgt,
            "relation": "calls",
            "context": "call",
            "confidence": "EXTRACTED",
            "confidence_score": 1.0,
            "source_file": rc.get("source_file", ""),
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })


def _resolve_rust_self_member_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Resolve cross-file Rust `self.method()` calls (#2234).

    The shared cross-file pass drops every is_member_call — a bare method name
    (``log``) has no import evidence and collides with any top-level function
    named ``log`` in the corpus (#543/#1219). Rust is the only member-call-heavy
    language with no recovery pass behind that guard: `self.apply_block()`
    inside `impl Foo { .. }` types the receiver as `Foo` syntactically, no
    inference needed, but nothing used that signal. rust.py now records that
    type on each self-call raw_call as `rust_self_type`; this pass matches it.

    Unlike the Kotlin/Swift equivalents, this does NOT require the type name to
    resolve to exactly one node: Rust routinely splits `impl Foo { .. }` across
    as many files as it likes (one struct can have a dozen impl blocks scattered
    through a crate), and rust.py mints a SEPARATE graph node per (file, type
    name) pair rather than merging them, so requiring a single node would
    refuse the exact split-impl-block shape this issue is about. Instead,
    every node carrying the type's bare label pools its methods together, and
    a call resolves only when exactly one method across the WHOLE pool matches
    the callee name — two impl blocks (however many files apart) defining the
    same method name still bail, a real ambiguity rather than a false one.

    Pooling across every same-labeled node is only safe when they are all
    impl blocks for ONE real type; it must not also fire when the bare name is
    shared by two UNRELATED types, which would link a call to a method that
    only exists on the wrong one (concretely: one type overrides a trait
    method the other relies on the default for, so only the override gets an
    explicit method node). A struct/enum/trait DECLARATION gets a `contains`
    edge from its file; an impl block never does. So the type name itself is
    treated as ambiguous, and pooling skipped entirely, whenever 2+ nodes
    sharing the bare label are real declarations rather than impl blocks.

    Only `self.` receivers are handled: a non-self receiver needs local type
    inference this pass does not attempt, left for a future extension.

    Simple unbounded generic impls use a persisted owner/arity marker instead
    of their parameter-spelling-sensitive labels (`Bucket<T>` vs `Bucket<U>`).
    That path additionally requires exactly one bare declaration and never
    falls back to bare-label pooling when marker context is missing.
    """
    raw = [
        rc
        for result in per_file
        for rc in result.get("raw_calls", [])
        if rc.get("rust_self_type") and rc.get("callee") and rc.get("caller_nid")
    ]
    if not raw:
        return

    node_by_id: dict[str, dict] = {n.get("id"): n for n in all_nodes}
    nids_by_label: dict[str, list[str]] = {}
    nids_by_rust_impl_key: dict[str, list[str]] = {}
    for n in all_nodes:
        if str(n.get("source_file") or "").endswith(".rs"):
            nids_by_label.setdefault(n.get("label", ""), []).append(n.get("id"))
            impl_key = n.get("_rust_impl_key")
            if isinstance(impl_key, str) and impl_key:
                nids_by_rust_impl_key.setdefault(impl_key, []).append(n.get("id"))

    # Pooling methods across every same-labeled node is safe when they are all
    # impl blocks for ONE real type spread across files, but not when the bare
    # name is shared by two UNRELATED types (#2234 follow up) -- pooling would
    # then link a call to a method on the wrong one whenever the caller's own
    # type happens to lack that method (a trait default the caller relies on
    # but never overrides, most concretely). The two shapes differ in exactly
    # one place: a struct/enum/trait DECLARATION gets a `contains` edge from
    # its file, an impl block never does (rust.py adds a node for the impl's
    # type but no such edge). So 2+ declarations sharing a bare name means the
    # name itself is genuinely ambiguous; 0 or 1 means every same-labeled node
    # -- however many files its impl blocks are spread across -- is safe to
    # pool, which is the split-impl-block shape this pass exists for.
    declared_type_count: dict[str, int] = {}
    generic_declared_type_count: dict[str, int] = {}
    contains_targets = {e.get("target") for e in all_edges if e.get("relation") == "contains"}
    for label, nids in nids_by_label.items():
        declared_type_count[label] = sum(1 for nid in nids if nid in contains_targets)
        generic_declared_type_count[label] = sum(
            count
            for nid in nids
            if isinstance(
                count := node_by_id.get(nid, {}).get("_rust_declaration_count"),
                int,
            )
            and not isinstance(count, bool)
            and count > 0
        )

    # (impl/type node id, bare method name) -> method node id(s), from `method`
    # edges. A set, not a single overwritten value: two distinct method nodes
    # sharing both a source and a stripped label (however unlikely) must still
    # surface as an ambiguity below rather than silently keeping whichever one
    # was seen last.
    method_index: dict[tuple[str, str], set[str]] = {}
    for e in all_edges:
        if e.get("relation") != "method":
            continue
        src, tgt = e.get("source"), e.get("target")
        tnode = node_by_id.get(tgt)
        if tnode is not None:
            name = str(tnode.get("label", "")).strip("()").lstrip(".")
            method_index.setdefault((src, name), set()).add(tgt)

    # Scoped to `calls`: a caller that already has a DIFFERENT relation to the
    # same target (e.g. a `references` edge from also naming the type in a
    # parameter) says nothing about whether a call to it was resolved, and
    # must not suppress one.
    existing_pairs = {
        (e.get("source"), e.get("target"))
        for e in all_edges
        if e.get("relation") == "calls"
    }
    for rc in raw:
        caller = rc["caller_nid"]
        callee = rc["callee"]
        self_type = rc["rust_self_type"]
        impl_key = rc.get("rust_self_impl_key")
        if isinstance(impl_key, str) and impl_key:
            # A generic owner/arity marker proves family identity only with one
            # declaration in the corpus. Never fall back to bare-label pooling
            # when persisted marker context is absent or ambiguous.
            if generic_declared_type_count.get(self_type, 0) != 1:
                continue
            owner_nids = nids_by_rust_impl_key.get(impl_key, [])
        else:
            if declared_type_count.get(self_type, 0) >= 2:
                continue  # two unrelated types share this bare name
            owner_nids = nids_by_label.get(self_type, [])
        candidates: set[str] = set()
        for nid in owner_nids:
            candidates |= method_index.get((nid, callee), set())
        if len(candidates) != 1:  # zero or ambiguous -> no edge (god-node guard)
            continue
        tgt = next(iter(candidates))
        if tgt == caller or (caller, tgt) in existing_pairs:
            continue
        existing_pairs.add((caller, tgt))
        all_edges.append({
            "source": caller,
            "target": tgt,
            "relation": "calls",
            "context": "call",
            "confidence": "EXTRACTED",  # `self` inside `impl Foo` types it explicitly
            "confidence_score": 1.0,
            "source_file": rc.get("source_file", ""),
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })


def _rust_mod_path_matches(mod_segments: list[str], cand_file: str) -> bool:
    """Match Rust module path segments right-to-left against a `.rs` file path."""
    last = mod_segments[-1]
    path = Path(cand_file)
    if last == "crate":
        return path.stem in ("lib", "main")
    if last in ("super", "self"):
        return False
    if path.stem == last:
        cursor = path.parent
    elif path.stem == "mod" and path.parent.name == last:
        cursor = path.parent.parent
    else:
        return False
    for seg in reversed(mod_segments[:-1]):
        if seg in ("crate", "super", "self"):
            break
        if cursor.name != seg:
            return False
        cursor = cursor.parent
    return True


def _resolve_rust_associated_fn_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Resolve Rust associated function calls (`Type::make()`, `crate::util::Type::make()`)
    and struct-literal receiver calls (`Type {}.method()`, `(&Type {}).method()`)."""
    raw = [
        rc
        for result in per_file
        for rc in result.get("raw_calls", [])
        if (
            (rc.get("is_scoped_call") and rc.get("scope_qualifier"))
            or rc.get("rust_receiver_qualifier")
        )
        and rc.get("callee")
        and rc.get("caller_nid")
        and str(rc.get("source_file", "")).endswith(".rs")
    ]
    chain_raw = [
        rc
        for result in per_file
        for rc in result.get("raw_calls", [])
        if rc.get("rust_chain_factory_callee")
        and rc.get("callee")
        and rc.get("caller_nid")
        and str(rc.get("source_file", "")).endswith(".rs")
    ]
    if not raw and not chain_raw:
        return

    node_by_id: dict[str, dict] = {n.get("id"): n for n in all_nodes}
    contains_targets = {e.get("target") for e in all_edges if e.get("relation") == "contains"}
    crate_nodes: dict[tuple[str, str], list[str]] = {}
    crate_decls: dict[tuple[str, str], list[str]] = {}
    nid_to_file: dict[str, str] = {}
    for n in all_nodes:
        sfile = str(n.get("source_file") or "")
        if not sfile.endswith(".rs"):
            continue
        nid = n.get("id")
        if not nid:
            continue
        nid_to_file[nid] = sfile
        crate = _rust_crate_root(sfile)
        label = str(n.get("label", ""))
        crate_nodes.setdefault((crate, label), []).append(nid)
        if nid in contains_targets:
            crate_decls.setdefault((crate, label), []).append(nid)

    method_index: dict[tuple[str, str], set[str]] = {}
    imported_targets_by_file: dict[str, set[str]] = {}
    file_nid_by_path: dict[str, str] = {}
    for n in all_nodes:
        sfile = str(n.get("source_file") or "")
        if sfile.endswith(".rs") and n.get("label") == Path(sfile).name:
            file_nid_by_path[sfile] = str(n.get("id", ""))
    file_path_by_nid = {v: k for k, v in file_nid_by_path.items()}
    for e in all_edges:
        rel = e.get("relation")
        src, tgt = e.get("source"), e.get("target")
        if rel == "method":
            tnode = node_by_id.get(tgt)
            if tnode is not None:
                name = str(tnode.get("label", "")).strip("()").lstrip(".")
                method_index.setdefault((src, name), set()).add(tgt)
        elif rel == "imports_from" and src in file_path_by_nid and tgt:
            imported_targets_by_file.setdefault(file_path_by_nid[src], set()).add(tgt)

    existing_pairs = {
        (e.get("source"), e.get("target"))
        for e in all_edges
        if e.get("relation") == "calls"
    }
    for rc in raw:
        qualifier = rc.get("scope_qualifier") or rc.get("rust_receiver_qualifier") or ""
        segments = [
            s.split("<", 1)[0].strip()
            for s in str(qualifier).split("::")
        ]
        segments = [s for s in segments if s]
        if not segments:
            continue
        type_name = segments[-1]
        if not type_name[:1].isupper() or type_name == "Self":
            continue
        caller_file = str(rc.get("source_file", ""))
        crate = _rust_crate_root(caller_file)
        mod_segments = segments[:-1]
        decls = crate_decls.get((crate, type_name), [])
        all_type_nodes = crate_nodes.get((crate, type_name), [])
        if mod_segments:
            matching_decls = [
                nid for nid in decls
                if _rust_mod_path_matches(mod_segments, nid_to_file.get(nid, ""))
            ]
            if len(matching_decls) != 1:
                continue
            if len(decls) <= 1:
                owner_nids = all_type_nodes
            else:
                decl_file = nid_to_file.get(matching_decls[0], "")
                owner_nids = [
                    nid for nid in all_type_nodes
                    if nid_to_file.get(nid, "") == decl_file
                ]
        else:
            if len(decls) != 1:
                continue
            decl_nid = decls[0]
            decl_file = nid_to_file.get(decl_nid, "")
            imported = imported_targets_by_file.get(caller_file, set())
            if decl_file != caller_file and decl_nid not in imported and file_nid_by_path.get(decl_file) not in imported:
                continue
            owner_nids = all_type_nodes
        callee = rc["callee"]
        candidates: set[str] = set()
        for nid in owner_nids:
            candidates |= method_index.get((nid, callee), set())
        if len(candidates) != 1:
            continue
        target = next(iter(candidates))
        caller = rc["caller_nid"]
        if target == caller or (caller, target) in existing_pairs:
            continue
        existing_pairs.add((caller, target))
        all_edges.append({
            "source": caller,
            "target": target,
            "relation": "calls",
            "context": "call",
            "confidence": "EXTRACTED",
            "confidence_score": 1.0,
            "source_file": caller_file,
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })

    if not chain_raw:
        return

    called_by_caller: dict[str, list[str]] = {}
    for src, tgt in existing_pairs:
        called_by_caller.setdefault(src, []).append(tgt)

    def _resolve_scoped_owners(qualifier: str, caller_file: str) -> list[str]:
        segments = [
            s.split("<", 1)[0].strip()
            for s in str(qualifier).split("::")
        ]
        segments = [s for s in segments if s]
        if not segments:
            return []
        type_name = segments[-1]
        if not type_name[:1].isupper() or type_name == "Self":
            return []
        crate = _rust_crate_root(caller_file)
        mod_segments = segments[:-1]
        decls = crate_decls.get((crate, type_name), [])
        all_type_nodes = crate_nodes.get((crate, type_name), [])
        if mod_segments:
            matching_decls = [
                nid for nid in decls
                if _rust_mod_path_matches(mod_segments, nid_to_file.get(nid, ""))
            ]
            if len(matching_decls) != 1:
                return []
            if len(decls) <= 1:
                return all_type_nodes
            decl_file = nid_to_file.get(matching_decls[0], "")
            return [
                nid for nid in all_type_nodes
                if nid_to_file.get(nid, "") == decl_file
            ]
        if len(decls) != 1:
            return []
        decl_nid = decls[0]
        decl_file = nid_to_file.get(decl_nid, "")
        imported = imported_targets_by_file.get(caller_file, set())
        if decl_file != caller_file and decl_nid not in imported and file_nid_by_path.get(decl_file) not in imported:
            return []
        return all_type_nodes

    for rc in chain_raw:
        caller = rc["caller_nid"]
        caller_file = str(rc.get("source_file", ""))
        f_callee = rc["rust_chain_factory_callee"]
        f_qual = rc.get("rust_chain_factory_qualifier", "")
        factory_targets: set[str] = set()
        if f_qual:
            for nid in _resolve_scoped_owners(f_qual, caller_file):
                factory_targets |= method_index.get((nid, f_callee), set())
        else:
            for tgt in called_by_caller.get(caller, ()):
                tnode = node_by_id.get(tgt)
                if tnode is not None and str(tnode.get("label", "")).strip("()") == f_callee:
                    factory_targets.add(tgt)
        if len(factory_targets) != 1:
            continue
        factory_nid = next(iter(factory_targets))
        ret_type = node_by_id.get(factory_nid, {}).get("_rust_ret")
        if not isinstance(ret_type, str) or not ret_type:
            continue
        crate = _rust_crate_root(caller_file)
        decls = crate_decls.get((crate, ret_type), [])
        all_type_nodes = crate_nodes.get((crate, ret_type), [])
        if len(decls) == 1:
            owner_nids = all_type_nodes
        elif len(decls) > 1:
            factory_file = nid_to_file.get(factory_nid, "")
            file_decls = [nid for nid in decls if nid_to_file.get(nid, "") == factory_file]
            if len(file_decls) != 1:
                continue
            owner_nids = [nid for nid in all_type_nodes if nid_to_file.get(nid, "") == factory_file]
        else:
            continue
        callee = rc["callee"]
        candidates: set[str] = set()
        for nid in owner_nids:
            candidates |= method_index.get((nid, callee), set())
        if len(candidates) != 1:
            continue
        target = next(iter(candidates))
        if target == caller or (caller, target) in existing_pairs:
            continue
        existing_pairs.add((caller, target))
        all_edges.append({
            "source": caller,
            "target": target,
            "relation": "calls",
            "context": "call",
            "confidence": "INFERRED",
            "confidence_score": 0.85,
            "source_file": caller_file,
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })


def _resolve_go_member_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Resolve Go member calls (``g.Greet()``) through the receiver's declared type.

    Local bindings carry their receiver type; only unbound names may fall back to
    package variables. Fields resolve through their owning struct. Always INFERRED:
    the method target comes from the receiver's declared type.

    Names are matched case-sensitively, unlike the sibling resolvers. Go exports by
    capitalisation, so `Run` and `run` on one type are two different methods with two
    different visibilities, and folding them would pick whichever came last.

    A receiver typed to a type this corpus declares nowhere is parked on the caller for
    a merged graph to finish (#3152).

    A package-qualified type (`plugins.Client`, `*svc.Greeter`), the usual shape of a
    dependency injected from another package, resolves through the caller's import of
    that package: only a declaration whose file sits at the imported path qualifies.
    """
    raw = [
        rc
        for result in per_file
        for rc in result.get("raw_calls", [])
        if rc.get("language") == "go" and rc.get("is_member_call")
        and rc.get("member_receiver") and rc.get("callee") and rc.get("caller_nid")
    ]
    if not raw:
        return
    package_vars_by_file: dict[str, dict[str, str | None]] = {}
    imports_by_file: dict[str, dict[str, str]] = {}
    package_path_by_file: dict[str, str] = {}
    func_returns_by_pkg: dict[tuple[str, str], tuple[str, str] | None] = {}
    for result in per_file:
        tt = result.get("go_type_table")
        if tt and tt.get("path"):
            package_vars_by_file[tt["path"]] = tt.get("package_vars", {})
            imports_by_file[tt["path"]] = result.get("go_imports") or {}
            pkg_path = tt.get("package_path")
            if pkg_path:
                package_path_by_file[tt["path"]] = pkg_path
                for fname, ret_type in (tt.get("func_returns") or {}).items():
                    if "." in ret_type:
                        rpkg, _, rbare = ret_type.rpartition(".")
                        val = (rpkg, rbare)
                    else:
                        val = (pkg_path, ret_type)
                    key = (pkg_path, fname)
                    if key not in func_returns_by_pkg:
                        func_returns_by_pkg[key] = val
                    elif func_returns_by_pkg[key] != val:
                        func_returns_by_pkg[key] = None

    def _key(label: object) -> str:
        return str(label or "").strip().removeprefix(".").removesuffix("()")

    # A Go type node id folds in the package directory, so two packages declaring the
    # same name stay separate candidates until package evidence narrows the lookup.
    # Only Go declarations count: `_callable_class` is corpus-wide, so a same-named Java
    # class would both answer a Go receiver and hide that nothing local declares it.
    type_def_nids: dict[str, list[str]] = {}
    node_by_id: dict[str, dict] = {}
    # Owner fields may be declared in a sibling file. Duplicate owner declarations
    # provide no unique field type.
    fields_by_type: dict[str, list[dict[str, str]]] = {}
    # A Go type node id folds in only the package directory's name, which says nothing
    # about the import path (`api/v1` and `web/v1` even share one); the files that declare
    # the node do, so a node keeps every path it is declared at.
    package_paths_by_nid: dict[str, set[str]] = {}
    # Every field of a struct, typed or not, embedded types included: a field hides a
    # method of the same name that an embedded type would promote.
    field_names_by_type: dict[str, set[str]] = {}
    for n in all_nodes:
        node_by_id[n.get("id")] = n
        if n.get("_callable_class") and _lang_family(n.get("source_file")) == "go":
            type_def_nids.setdefault(_key(n.get("label", "")), []).append(n["id"])
            if n.get("_go_package_path"):
                package_paths_by_nid.setdefault(n["id"], set()).add(n["_go_package_path"])
        for struct_nid, fields in (n.get("_go_fields") or {}).items():
            fields_by_type.setdefault(struct_nid, []).append(fields)
        if isinstance(n.get("_go_field_names"), list):
            field_names_by_type.setdefault(n["id"], set()).update(n["_go_field_names"])

    def same_package_types(label: str, caller_package: str | None) -> list[str]:
        candidates = type_def_nids.get(_key(label), [])
        if caller_package:
            scoped = [nid for nid in candidates
                      if caller_package in package_paths_by_nid.get(nid, ())]
            if scoped:
                return scoped
        return candidates

    method_index: dict[tuple[str, str], list[str]] = {}
    for e in all_edges:
        if e.get("relation") != "method":
            continue
        tnode = node_by_id.get(e.get("target"))
        if tnode is not None:
            method_index.setdefault(
                (e.get("source"), _key(tnode.get("label", ""))), []).append(e["target"])

    # `type Server struct{ Base }` / `struct{ *Base }` / `interface{ Reader }`: the
    # extractor already points each embed at the embedded type's node.
    embeds_by_type: dict[str, list[str]] = {}
    for e in all_edges:
        src, tgt = e.get("source"), e.get("target")
        if e.get("relation") == "embeds" and isinstance(src, str) and isinstance(tgt, str):
            embeds_by_type.setdefault(src, []).append(tgt)

    def declared_go_type(nid: str) -> bool:
        n = node_by_id.get(nid)
        return bool(n and n.get("_callable_class") and _lang_family(n.get("source_file")) == "go")

    def promoted_methods(type_nid: str, name: str) -> list[str]:
        """Go's selector rule: `x.f` is the `f` at the shallowest embedding depth, and
        is illegal unless exactly one `f` sits there. Each level counts the paths that
        reach a type, so the same type embedded twice at one depth stays ambiguous. A
        field of that name at the level hides the method; fail closed on it.

        An embedded type this corpus does not declare (`sync.Mutex`, `fmt.Stringer`)
        has unknown fields and methods. Beside the match it is harmless: a second `f`
        at that depth would not compile. Shallower, its own `f` would win, so a match
        below one is dropped."""
        seen = {type_nid}
        level = {type_nid: 1}
        opaque_above = False
        while level:
            nxt: dict[str, int] = {}
            for nid, paths in level.items():
                for embedded in embeds_by_type.get(nid, ()):
                    if embedded not in seen:
                        nxt[embedded] = min(2, nxt.get(embedded, 0) + paths)
            seen.update(nxt)
            level = nxt
            found = [m for nid, paths in level.items()
                     for m in method_index.get((nid, name), []) * paths]
            hidden = any(name in field_names_by_type.get(nid, ()) for nid in level)
            if found or hidden:
                return found if len(found) == 1 and not hidden and not opaque_above else []
            opaque_above = opaque_above or not all(declared_go_type(nid) for nid in level)
        return []

    existing_pairs = {(e.get("source"), e.get("target")) for e in all_edges}
    # One edge survives per pair, so direct calls must take priority over method values.
    for rc in sorted(raw, key=lambda call: bool(call.get("indirect"))):
        receiver, callee, caller = rc["member_receiver"], rc["callee"], rc["caller_nid"]
        caller_package = package_path_by_file.get(rc.get("source_file", ""))
        # The enclosing method's own receiver is typed by its declaration (the
        # scoped `receiver_type`), which already covers params and locals. A field
        # receiver is typed from its owning struct's declaration instead.
        type_name = rc.get("receiver_type")
        from_sibling = False
        if rc.get("field_owner"):
            type_name = None
            owner_defs = same_package_types(rc["field_owner"], caller_package)
            declared = fields_by_type.get(owner_defs[0], []) if len(owner_defs) == 1 else []
            if len(declared) == 1:
                type_name = declared[0].get(receiver)
                from_sibling = True
        elif not type_name and not rc.get("receiver_bound"):
            type_name = package_vars_by_file.get(rc.get("source_file", ""), {}).get(receiver)
        factory_hit: tuple[str, str] | None = None
        if not type_name and rc.get("_go_receiver_factory"):
            try:
                pkg_alias, func_name = rc["_go_receiver_factory"]
            except (TypeError, ValueError):
                pkg_alias, func_name = None, ""
            target_pkg = (
                imports_by_file.get(rc.get("source_file", ""), {}).get(pkg_alias)
                if pkg_alias else caller_package
            )
            if target_pkg and func_name:
                factory_hit = func_returns_by_pkg.get((target_pkg, func_name))
        if factory_hit is not None:
            ret_pkg, ret_bare = factory_hit
            if not ret_bare or ret_bare in _LANGUAGE_BUILTIN_GLOBALS:
                continue
            type_defs = [
                nid for nid in type_def_nids.get(_key(ret_bare), [])
                if ret_pkg in package_paths_by_nid.get(nid, ())
            ]
        elif not type_name or type_name in _LANGUAGE_BUILTIN_GLOBALS:
            continue
        elif "." in type_name:
            # `pkg.T`: bind only to the `T` declared at the path this file imports `pkg`
            # from. That is exact import evidence, so it also settles two packages that
            # both declare `T`. No match means stdlib or a module outside this corpus,
            # which stays unresolved as before rather than being parked. A sibling file's
            # field already carries the import path in place of `pkg`.
            if from_sibling:
                import_path, _, bare = type_name.rpartition(".")
            else:
                alias, _, bare = type_name.partition(".")
                import_path = imports_by_file.get(rc.get("source_file", ""), {}).get(alias)
            type_defs = [nid for nid in type_def_nids.get(_key(bare), [])
                         if import_path and import_path in package_paths_by_nid.get(nid, ())]
            if not type_defs:
                continue
        else:
            # A bare name is a same-package reference (Go requires a qualifier
            # for anything else), so two packages that both declare a type of
            # this name must not collide into one corpus-wide ambiguity (#5242):
            # narrow to the caller's own package when that is known, the same
            # import evidence the qualified branch above already insists on.
            type_defs = same_package_types(type_name, caller_package)
        if not type_defs:
            # Declared nowhere here — usually "in a repo this build does not contain",
            # so park it for the merge (#3152). The extractor's language tag already
            # says who is asking, so no suffix sniff is needed. A method value is not
            # parked: `f(x.y)` may just as well pass a field, which is no call at all.
            if not rc.get("indirect"):
                _park_unresolved_member_call(node_by_id.get(caller), callee, type_name, "go", rc)
            continue
        if len(type_defs) != 1:  # ambiguous -> bail (god-node guard)
            continue
        targets = method_index.get((type_defs[0], _key(callee)), [])
        if not targets and _key(callee) not in field_names_by_type.get(type_defs[0], ()):
            # Not declared on the type itself: a method promoted from an embedded
            # type (`type Server struct{ Base }` + `s.Log()` -> `Base.Log`).
            targets = promoted_methods(type_defs[0], _key(callee))
        if len(targets) != 1:
            continue
        target = targets[0]
        if target == caller or (caller, target) in existing_pairs:
            continue
        existing_pairs.add((caller, target))
        indirect = bool(rc.get("indirect"))
        all_edges.append({
            "source": caller,
            "target": target,
            # A method value (`routing.Wrap(s.Handle)`) hands the method over to be
            # called later, as an `indirect_call` does in the other languages (#1566).
            "relation": "indirect_call" if indirect else "calls",
            "context": rc.get("context", "argument") if indirect else "call",
            "confidence": "INFERRED",
            # The rubric's discrete INFERRED scale (references/extraction-spec.md):
            # a single-definition type-table hit is the high-confidence rung.
            "confidence_score": 0.85,
            "source_file": rc.get("source_file", ""),
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })


def _resolve_elixir_import_targets(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Resolve Elixir cross-file alias/import/require/use edges (#2556).

    extract_elixir mints a module's own node id with the defining file's stem
    (``_make_id(stem, module_name)``) but an alias/import/require/use target
    with just the bare module name (``_make_id(module_name)``) — the two can
    only ever match when a module refers to itself, so almost every
    cross-file reference was silently dropped as dangling at build time
    (13% of edges on a real 900-file project).

    Exact match only, per the issue's own finding: id-suffix matching
    (``application`` latching onto ``..._oauthapplications_update_application``)
    produced wrong resolutions in testing on a real corpus; matching a
    module's own id (already exact, since both sides run through the same
    ``_make_id``) needs no heuristics. A name matching zero modules is left
    exactly as extracted — the generic external-reference handling already
    turns an unresolved bare id into a leaf stub, the correct outcome for a
    genuinely external (stdlib/hex) name. A name matching 2+ modules (e.g.
    two files each defining the same module name, most likely a genuine
    corpus oddity) also leaves the edge alone rather than guessing.
    """
    # Index only top-level modules. extract_elixir marks them with
    # `_elixir_module`; a nested `defmodule` (labeled with its bare inner name)
    # is left unmarked so it cannot capture an unrelated `use <Name>` from
    # another file (#3603 follow-up). The marker is carried across incremental
    # rebuilds via the resolution-context allow-list in watch.py / cli.py, so
    # this gate keeps working on the `graphify update` / watch path.
    node_by_id: dict[str, dict] = {}
    module_nids_by_bare_id: dict[str, list[str]] = {}
    for n in all_nodes:
        node_by_id[n["id"]] = n
        if not n.get("_elixir_module"):
            continue
        label = str(n.get("label") or "")
        if not label:
            continue
        module_nids_by_bare_id.setdefault(_make_id(label), []).append(n["id"])
    if not module_nids_by_bare_id:
        return

    node_ids = set(node_by_id)
    for e in all_edges:
        if (
            e.get("relation") != "imports"
            or e.get("context") != "import"
            or not str(e.get("source_file") or "").endswith((".ex", ".exs"))
        ):
            continue
        tgt = e.get("target")
        if tgt in node_ids:
            continue  # already resolves (e.g. a module referring to itself)
        candidates = module_nids_by_bare_id.get(tgt, [])
        if len(candidates) != 1:
            continue
        target_nid = candidates[0]
        # A module aliasing/importing another module defined in the SAME file
        # would retarget the `file -> target` import edge onto a node the file
        # already `contains`, and the non-multi graph keeps one edge per pair,
        # silently overwriting the structural `contains` edge (#3603 follow-up).
        # Leave those alone.
        target_node = node_by_id.get(target_nid)
        if target_node is not None and str(target_node.get("source_file") or "") == str(
            e.get("source_file") or ""
        ):
            continue
        e["target"] = target_nid


def _resolve_elixir_qualified_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Resolve Elixir remote calls that name their module (#4206).

    extract_elixir expands the receiver of `App.Accounts.get_user(id)` /
    `Accounts.get_user(id)` (through the caller's `alias` table and
    `__MODULE__`) and stamps it on the raw_call as ``elixir_module``; calls
    into a module of the same file are linked there already. The shared pass
    skips member calls, so this pass is strictly additive, like
    `_resolve_csharp_qualified_calls`.

    The module must match exactly one top-level module in the corpus and the
    function must be one of its own defs. A module outside the corpus (Ecto's
    `Repo`, `Enum`, `Map`) gets no edge rather than a same-named guess.
    """
    raw = [
        rc
        for result in per_file
        for rc in result.get("raw_calls", [])
        if rc.get("elixir_module") and rc.get("callee") and rc.get("caller_nid")
    ]
    if not raw:
        return

    module_nids: dict[str, list[str]] = {}
    labels: dict[str, str] = {}
    for n in all_nodes:
        labels[n["id"]] = str(n.get("label") or "")
        if n.get("_elixir_module") and n.get("source_file"):
            module_nids.setdefault(labels[n["id"]], []).append(n["id"])
    defs: dict[tuple[str, str], str] = {}
    for e in all_edges:
        if e.get("relation") == "method":
            name = labels.get(e.get("target", ""), "")
            if name.endswith("()"):
                defs.setdefault((e["source"], name[:-2]), e["target"])

    existing_pairs = {
        (e.get("source"), e.get("target"))
        for e in all_edges
        if e.get("relation") == "calls"
    }
    for rc in raw:
        candidates = module_nids.get(rc["elixir_module"], [])
        if len(candidates) != 1:
            continue
        caller = rc["caller_nid"]
        tgt = defs.get((candidates[0], rc["callee"]))
        if tgt is None or tgt == caller or (caller, tgt) in existing_pairs:
            continue
        existing_pairs.add((caller, tgt))
        all_edges.append({
            "source": caller,
            "target": tgt,
            "relation": "calls",
            "context": "call",
            "confidence": "EXTRACTED",  # the module is written in source
            "confidence_score": 1.0,
            "source_file": rc.get("source_file", ""),
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })


def _jvm_scope_index(
    all_nodes: list[dict], all_edges: list[dict]
) -> tuple[dict[str, str], dict[str, list[str]], dict[str, str], set[str]]:
    """Per-corpus tables for deciding which classes a bare Kotlin/Java call can reach.

    Returns ``(owner_of, bases_of, enclosing_of, sourceless)``: method id ->
    declaring class, class -> its ``inherits`` targets, nested class -> its
    enclosing class, and the ids of nodes with no ``source_file`` (the stubs
    left for classes declared outside the corpus).
    """
    owner_of: dict[str, str] = {}
    bases_of: dict[str, list[str]] = {}
    enclosing_of: dict[str, str] = {}
    for e in all_edges:
        rel = e.get("relation")
        if rel == "method":
            owner_of[e["target"]] = e["source"]
        elif rel == "inherits":
            bases_of.setdefault(e["source"], []).append(e["target"])
        elif rel == "contains":
            enclosing_of[e["target"]] = e["source"]
    sourceless = {n["id"] for n in all_nodes if not n.get("source_file")}
    return owner_of, bases_of, enclosing_of, sourceless


def _jvm_reachable_candidates(
    candidates: list[str],
    caller: str,
    callee: str,
    index: tuple[dict[str, str], dict[str, list[str]], dict[str, str], set[str]],
    imported_symbols: set[str],
) -> list[str]:
    """Drop bare-call candidates the caller's class cannot reach (#4935).

    A bare ``getString(1)`` can name a member of the caller's own class, of a
    superclass, or of an enclosing class. When a class in that chain extends a
    class outside the corpus, an unresolved base may declare the member, and
    the corpus-wide name match then binds the call to a same-named method of an
    unrelated class (``Activity.getString`` became ``Prefs.getString``). In that
    case keep only candidates that are not class members, that belong to the
    chain, or that the file imports by name (``import pkg.Obj.member``,
    ``import static``). A caller whose chain is fully in the corpus is left
    alone, so a receiver lambda such as ``with(p) { getString() }`` keeps the
    edge it has today.
    """
    owner_of, bases_of, enclosing_of, sourceless = index
    chain: set[str] = set()
    todo = [owner_of.get(caller, caller)]
    external_base = False
    while todo:
        cls = todo.pop()
        if cls in chain:
            continue
        chain.add(cls)
        for base in bases_of.get(cls, ()):
            if base in sourceless:
                external_base = True
            else:
                todo.append(base)
        if cls in enclosing_of:
            todo.append(enclosing_of[cls])
    if not external_base:
        return candidates
    imported_by_name = _make_id(callee) in imported_symbols
    return [
        c for c in candidates
        if c not in owner_of or owner_of[c] in chain or c in imported_symbols or imported_by_name
    ]


def _kotlin_reference_candidates(
    candidates: list[str],
    caller: str,
    callee: str,
    index: tuple[dict[str, str], dict[str, list[str]]],
    imported_symbols: set[str],
    same_file: set[str],
) -> list[str]:
    """What a Kotlin `::name` in ``caller`` can mean: the method nearest up its
    class's supertypes, else a top-level function (the caller's file first) or a
    member the file imports. Another class's method is never in scope.

    ``index`` is method id -> declaring class and class -> its supertypes.
    """
    owner_of, supertypes = index
    seen: set[str] = set()
    level = [owner_of[caller]] if caller in owner_of else []
    while level:
        seen.update(level)
        if hits := [c for c in candidates if owner_of.get(c) in level]:
            return hits if len(hits) == 1 else []
        level = list(dict.fromkeys(b for c in level for b in supertypes.get(c, ()) if b not in seen))
    imported_by_name = _make_id(callee) in imported_symbols
    in_scope = [c for c in candidates if c not in owner_of or c in imported_symbols or imported_by_name]
    return [c for c in in_scope if c in same_file] or in_scope


def _resolve_kotlin_member_calls(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Resolve Kotlin object/class-qualified member calls across files (#1698).

    ``Receiver.method()`` (exactly two navigation segments, a capitalized
    receiver — an object singleton or a class/companion member) resolves
    in-file through the engine's own bare-name lookup, so a call reaches
    ``raw_calls`` here only when that lookup already failed: the receiver and
    the callee are declared in different files. The shared cross-file pass
    skips every ``is_member_call`` unconditionally (a bare method name like
    ``log`` collides across the corpus and inflates god-nodes, #543/#1219),
    and Kotlin deliberately never stamps ``member_receiver`` for this shape
    either (see ``extractors/engine.py``), so nothing else can ever answer it.

    A bare call shadowed by a callback can also reach this pass. Only a
    uniquely resolved class incompatible with the argument lets the call
    fall back to a method of the caller's own class (#6232).

    Guarded by exactly-one-candidate at both steps, the same god-node guard
    ``_resolve_kotlin_qualified_calls`` uses just above: a receiver name
    matching 2+ declared types, or a method name matching 2+ methods of the
    matched type, yields no edge. The receiver names the type explicitly in
    source, so a unique match is EXTRACTED (mirrors the type-qualified case
    in ``_resolve_swift_member_calls``, #1356).
    """
    raw = [
        rc
        for result in per_file
        for rc in result.get("raw_calls", [])
        if rc.get("lang") == "kotlin"
        and (
            rc.get("kotlin_object_receiver")
            or rc.get("kotlin_receiver_type")
            or rc.get("kotlin_super")
            or rc.get("kotlin_callback_inputs")
        )
        and rc.get("callee") and rc.get("caller_nid")
    ]
    if not raw:
        return

    node_by_id: dict[str, dict] = {n.get("id"): n for n in all_nodes}
    callback_callers = {rc["caller_nid"] for rc in raw if rc.get("kotlin_callback_inputs")}
    callback_owners: dict[str, str] = {}
    local_calls: dict[tuple[str, str], dict] = {}
    methods_by_type: dict[str, list[str]] = {}
    owner_of_method: dict[str, str] = {}
    bases_by_type: dict[str, list[str]] = {}
    for e in all_edges:
        rel = e.get("relation")
        if rel == "method":
            methods_by_type.setdefault(e.get("source"), []).append(e.get("target"))
            if e.get("target") and e.get("source"):
                owner_of_method.setdefault(e["target"], e["source"])
            if e.get("target") in callback_callers:
                callback_owners[e["target"]] = e["source"]
        elif rel in ("inherits", "implements") and e.get("source") and e.get("target"):
            bases_by_type.setdefault(e["source"], []).append(e["target"])
        elif callback_callers and rel == "calls" and e.get("source") in callback_callers:
            local_calls[e["source"], e["target"]] = e

    # Receiver name -> declaring type node ids, scoped to Kotlin-sourced
    # definitions only (a same-named type in another language must not
    # answer a Kotlin call). len != 1 is the god-node guard.
    types_by_name: dict[str, list[str]] = {}
    for n in all_nodes:
        if not n.get("_callable_class"):
            continue
        sf = str(n.get("source_file") or "")
        if _lang_family(sf) != "jvm":
            continue
        name = str(n.get("label", ""))
        if name:
            types_by_name.setdefault(name, []).append(n["id"])

    type_ids = {nid for definitions in types_by_name.values() for nid in definitions}
    callback_imports: dict[tuple[str, str], set[str]] = {
        (rc["source_file"], name.replace("`", "")): set()
        for rc in raw for name in rc.get("kotlin_callback_inputs", ())
    }
    imported_types: dict[str, dict[str, set[str]]] = {}
    for edge in all_edges:
        if edge.get("relation") != "imports":
            continue
        source_file = str(edge.get("source_file") or "")
        if not source_file.endswith((".kt", ".kts")):
            continue
        fqn = (edge.get("metadata") or {}).get("target_fqn")
        if isinstance(fqn, str) and fqn and not fqn.endswith(".*"):
            local_name = (edge.get("metadata") or {}).get("alias") or fqn.rsplit(".", 1)[-1]
            key = (source_file, local_name.strip("`"))
            if key in callback_imports:
                callback_imports[key].add(fqn.replace("`", ""))
            imported_types.setdefault(source_file, {}).setdefault(
                local_name, set(),
            ).add(edge["target"])

    def callback_classes(rc: dict, caller: dict) -> list[tuple[str, str]]:
        # Record every potential dependency before testing applicability. Even
        # the first class that rules out a callback can later become an alias.
        package = ((caller.get("metadata") or {}).get("namespace") or "").replace("`", "")
        watched = caller.setdefault("_kotlin_callback_inputs", [])
        classes = []
        for raw_name in rc["kotlin_callback_inputs"]:
            name = raw_name.replace("`", "")
            imports = callback_imports[rc["source_file"], name]
            if len(imports) > 1:
                continue
            if imports:
                name = next(iter(imports))
            namespace, dot, label = name.rpartition(".")
            if label not in watched:
                watched.append(label)
            classes.append((namespace if dot or imports else package, label))
        return classes

    def unique_class(package: str, label: str) -> bool:
        matches = []
        for spelling in (label, f"`{label}`"):
            for nid in types_by_name.get(spelling, []):
                md = node_by_id[nid].get("metadata") or {}
                if md.get("type_path") == spelling and (md.get("namespace") or "").replace("`", "") == package:
                    matches.append(nid)
        return len(matches) == 1 and bool(node_by_id[matches[0]].get("_kotlin_class"))

    existing_pairs = {(e.get("source"), e.get("target")) for e in all_edges}
    for rc in raw:
        callee = rc["callee"]
        caller = rc["caller_nid"]
        if rc.get("kotlin_super"):
            owner_nid = owner_of_method.get(caller)
            if not owner_nid:
                continue
            wanted = f".{callee}"
            seen_bases: set[str] = {owner_nid}
            frontier = [b for b in bases_by_type.get(owner_nid, []) if b not in seen_bases]
            seen_bases.update(frontier)
            candidates: list[str] = []
            while frontier:
                level_hits: list[str] = []
                next_frontier: list[str] = []
                for base_nid in frontier:
                    level_hits.extend(
                        m for m in methods_by_type.get(base_nid, [])
                        if str(node_by_id.get(m, {}).get("label", "")).strip("()") == wanted
                    )
                    for nb in bases_by_type.get(base_nid, []):
                        if nb not in seen_bases:
                            seen_bases.add(nb)
                            next_frontier.append(nb)
                if level_hits:
                    candidates = level_hits
                    break
                frontier = next_frontier
            if len(candidates) != 1:
                continue
            tgt = candidates[0]
            if tgt == caller or (caller, tgt) in existing_pairs:
                continue
            existing_pairs.add((caller, tgt))
            all_edges.append({
                "source": caller,
                "target": tgt,
                "relation": "calls",
                "context": "call",
                "confidence": "EXTRACTED",
                "confidence_score": 1.0,
                "source_file": rc.get("source_file", ""),
                "source_location": rc.get("source_location"),
                "weight": 1.0,
            })
            continue
        if inputs := rc.get("kotlin_callback_inputs"):
            owner = callback_owners.get(caller)
            if not owner:
                continue
            classes = callback_classes(rc, node_by_id[caller])
            if not any(unique_class(package, label) for package, label in classes):
                continue
            type_nids = [owner]
        else:
            receiver = rc.get("kotlin_object_receiver") or rc["kotlin_receiver_type"]
            type_nids = types_by_name.get(receiver, [])
            explicit = imported_types.get(rc.get("source_file", ""), {}).get(receiver)
            if explicit is not None:
                type_nids = sorted(explicit & type_ids)
            if not type_nids:
                # Object/class declared nowhere here — usually in a repo this build does
                # not contain, so park it for the merge (#3152/#3388). A builtin receiver
                # (String.format, ...) never crosses a repo boundary.
                if receiver not in _LANGUAGE_BUILTIN_GLOBALS:
                    _park_unresolved_member_call(
                        node_by_id.get(caller), callee, receiver, "kotlin", rc)
                continue
        if len(type_nids) != 1:
            continue
        wanted = f".{callee}"
        # Overloads share one node id (the id has no parameter types), so the
        # type holds one ``method`` edge per declaration to the same target.
        # Count distinct ids, or an overloaded method reads as ambiguous (#4935).
        candidates = list(dict.fromkeys(
            m for m in methods_by_type.get(type_nids[0], [])
            if str(node_by_id.get(m, {}).get("label", "")).strip("()") == wanted
        ))
        # Overloads of a Java method are one node each since #5251, and a Kotlin
        # call site carries no argument count to choose between them. The first
        # declared stands for the name, as it did when they were one node, but
        # which overload runs is a guess, so the edge is INFERRED.
        overloaded = not inputs and len(candidates) > 1 and all(
            isinstance((node_by_id.get(c, {}).get("metadata") or {}).get("arity"), int)
            for c in candidates
        )
        if overloaded:
            candidates.sort(key=lambda c: (
                int(str(node_by_id[c].get("source_location") or "L0")[1:] or 0)
                if str(node_by_id[c].get("source_location") or "L0")[1:].isdigit() else 0,
                c,
            ))
        elif len(candidates) != 1:
            continue
        tgt = candidates[0]
        # Kotlin stores the first call per pair. A later explicit this.f()
        # may already have claimed it while the bare f() waited for its type.
        if inputs and (prior := local_calls.get((caller, tgt))):
            if int(rc["source_location"][1:]) < int(prior["source_location"][1:]):
                prior["source_location"] = rc["source_location"]
            continue
        if tgt == caller or (caller, tgt) in existing_pairs:
            continue
        existing_pairs.add((caller, tgt))
        all_edges.append({
            "source": caller,
            "target": tgt,
            "relation": "calls",
            "context": "call",
            "confidence": "INFERRED" if overloaded else "EXTRACTED",
            "confidence_score": 0.85 if overloaded else 1.0,
            "source_file": rc.get("source_file", ""),
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })


# Kotlin import-target resolution runs EARLY (directly in extract(), before the
# shared call pass builds its import-evidence index) — registering it in the
# tail registry would rewrite the targets after promotion already read them.
# It still uses the registry's LanguageResolver/driver for the suffix gate and
# failure isolation.
_KOTLIN_IMPORT_TARGET_RESOLVER = LanguageResolver(
    "kotlin_import_targets", frozenset({".kt", ".kts"}), _resolve_kotlin_import_targets
)


# Register the cross-file, language-specific member-call resolvers into the shared
# registry (framework lives in graphify.resolver_registry). A new language plugs in
# by adding one register() call below — no edits to extract()'s body. Order
# preserved from the prior inlined wiring: Swift (#1356) before Python (#1446).
register_language_resolver(
    LanguageResolver("terraform_modules", frozenset({".tf"}), resolve_terraform_modules)
)
register_language_resolver(
    LanguageResolver("swift_member_calls", frozenset({".swift"}), _resolve_swift_member_calls)
)
register_language_resolver(
    LanguageResolver("python_member_calls", frozenset({".py"}), _resolve_python_member_calls)
)
# Ruby type-aware member-call resolution (Class.new + typed var.method). Lives in
# graphify.ruby_resolution; registered here as a second consumer of the framework.
register_language_resolver(
    LanguageResolver("ruby_member_calls", frozenset({".rb", ".rake"}), resolve_ruby_member_calls)
)
register_language_resolver(
    LanguageResolver("typescript_member_calls", frozenset(_JS_TS_SUFFIXES),
                     _resolve_typescript_member_calls)
)
# C++ (#1547) and ObjC (#1556) receiver-typed member-call resolution. `.h` is in
# both suffix sets because it routes to extract_cpp or extract_objc by content; the
# resolvers each claim only their own raw_calls via the extractor-stamped `lang`.
register_language_resolver(
    LanguageResolver(
        "cpp_member_calls",
        frozenset({".cpp", ".cc", ".cxx", ".hpp", ".cu", ".cuh", ".metal", ".h", ".ino"}),
        _resolve_cpp_member_calls,
    )
)
register_language_resolver(
    LanguageResolver(
        "objc_member_calls",
        frozenset({".m", ".mm", ".h"}),
        _resolve_objc_member_calls,
    )
)
# C# receiver-typed member-call resolution (#1609): `field/param/local.Method()`
# bound to the receiver's declared type instead of a bare same-named match.
register_language_resolver(
    LanguageResolver("csharp_member_calls", frozenset({".cs"}), _resolve_csharp_member_calls)
)
# C# extension-method calls (#4828): `recv.Ext()` where Ext is a `this`-parameter
# method on a static class. Runs after the nominal pass so an instance member has
# already won, and adds only the calls that pass could not bind.
register_language_resolver(
    LanguageResolver("csharp_extension_calls", frozenset({".cs"}), _resolve_csharp_extension_calls)
)
register_language_resolver(
    LanguageResolver("java_member_calls", frozenset({".java"}), _resolve_java_member_calls)
)
register_language_resolver(
    LanguageResolver("php_member_calls", frozenset({".php"}), _resolve_php_member_calls)
)
register_language_resolver(
    LanguageResolver("php_class_constant_refs", frozenset({".php"}), _resolve_php_class_constant_refs)
)
# Laravel route modelling (graphify.extractors.laravel): route nodes plus
# handled_by / uses_middleware edges. A no-op unless the scan root is a Laravel
# project; the scan root reaches it through _laravel_set_scan_context below.
register_language_resolver(_LARAVEL_ROUTES_RESOLVER)
# Inertia page edges + props contract + route('name') links; needs the route nodes above.
register_language_resolver(_LARAVEL_WEB_RESOLVER)
# Eloquent relations / casts / model statics, migration tables, validation rules, Filament.
register_language_resolver(_LARAVEL_DATA_RESOLVER)
# Commands / scheduler / jobs / events / listeners / observers / container bindings.
register_language_resolver(_LARAVEL_RUNTIME_RESOLVER)
# Gate/policy abilities, config keys and translation keys; reads the route nodes above.
register_language_resolver(_LARAVEL_AUTHZ_KEYS_RESOLVER)
register_language_resolver(
    LanguageResolver("rust_self_member_calls", frozenset({".rs"}), _resolve_rust_self_member_calls)
)
register_language_resolver(
    LanguageResolver(
        "rust_associated_fn_calls", frozenset({".rs"}), _resolve_rust_associated_fn_calls
    )
)
register_language_resolver(
    LanguageResolver("vbnet_partial_calls", frozenset({".vb"}), resolve_vbnet_calls)
)
register_language_resolver(
    LanguageResolver("r_sourced_calls", frozenset({".r", ".R"}), resolve_r_sourced_calls)
)
register_language_resolver(
    LanguageResolver(
        "cobol_copybook_performs",
        # Both cases, as for R: the gate compares suffixes as written, and
        # mainframe source is often delivered as `PROG.CBL` with `BOOK.CPY`.
        frozenset({
            ".cbl", ".cob", ".cobol", ".cpy", ".CBL", ".COB", ".COBOL", ".CPY",
        }),
        resolve_cobol_copybook_performs,
    )
)
register_language_resolver(
    LanguageResolver(
        "solidity_type_references", frozenset({".sol"}), resolve_solidity_type_references
    )
)
# Runs after the type pass: it walks the `inherits` edges that pass binds.
register_language_resolver(
    LanguageResolver(
        "solidity_inherited_calls", frozenset({".sol"}), resolve_solidity_inherited_calls
    )
)
register_language_resolver(
    LanguageResolver(
        "erlang_remote_calls",
        frozenset({".erl", ".hrl", ".escript"}),
        resolve_erlang_remote_calls,
    )
)
register_language_resolver(
    LanguageResolver(
        "elixir_import_targets",
        frozenset({".ex", ".exs"}),
        _resolve_elixir_import_targets,
    )
)
register_language_resolver(
    LanguageResolver(
        "elixir_qualified_calls",
        frozenset({".ex", ".exs"}),
        _resolve_elixir_qualified_calls,
    )
)
# Pascal/Delphi base-class resolution: the per-file extractor can only find a
# base class by filename convention (`TFooBar` -> `FooBar.pas`), so every class
# declared in a differently-named unit arrives as one private stub per
# inheriting file. Lives in graphify.pascal_class_resolution, and is registered
# BEFORE the inherited-call resolver below, which walks the `inherits` chain
# this pass repairs.
register_language_resolver(
    LanguageResolver(
        "pascal_base_classes",
        frozenset({".pas", ".pp", ".dpr", ".dpk", ".inc"}),
        resolve_pascal_base_classes,
    )
)
# Pascal/Delphi cross-file inherited-method-call resolution: a call from a
# manual descendant class to a method it inherits from an ancestor declared
# in a DIFFERENT file (the common generated-base/manual-descendant split,
# e.g. Sistec's Th0Xxx/Th5Xxx) falls outside the per-file extractor's own
# scope. Lives in graphify.pascal_resolution; registered here as a consumer
# of the framework, same as the Ruby resolver above.
register_language_resolver(
    LanguageResolver(
        "pascal_inherited_calls",
        frozenset({".pas", ".pp", ".dpr", ".dpk", ".inc"}),
        resolve_pascal_inherited_calls,
    )
)
# Pascal/Delphi global-singleton call resolution: `DM.Open`, where `DM` is a
# unit-level `var` holding a data module or form -- the idiom most Delphi
# applications are built on. The per-file pass drops the qualifier and looks
# the member name up in the CALLER's scope, so the call is left unresolved (or
# bound to a same-named method of the calling class). Lives in
# graphify.pascal_singleton_resolution. Registered after the inherited-call
# resolver so it walks an `inherits` chain any earlier pass has finished with.
register_language_resolver(
    LanguageResolver(
        "pascal_singleton_calls",
        frozenset({".pas", ".pp", ".dpr", ".dpk", ".inc"}),
        resolve_pascal_singleton_calls,
    )
)
# Delphi/Lazarus form-to-unit resolution: a form (.dfm/.lfm) and the unit that
# implements it are extracted independently, so the form's class node and its
# `OnClick = Handler` stubs sit disconnected from the real class and methods in
# the sibling .pas. Lives in graphify.dfm_resolution; gated on the FORM
# suffixes, since a corpus of units with no forms has nothing to pair.
register_language_resolver(
    LanguageResolver(
        "dfm_form_handlers",
        frozenset({".dfm", ".lfm"}),
        resolve_dfm_handlers,
    )
)
# Kotlin fully-qualified call resolution (#2550): `com.pkg.Fn()` /
# `com.pkg.Object.method()` raw_calls the shared pass skips (member calls with
# no receiver). Runs in the tail registry like the other member-call resolvers;
# its sibling import-target pass runs earlier (see _KOTLIN_IMPORT_TARGET_RESOLVER).
register_language_resolver(
    LanguageResolver(
        "kotlin_qualified_calls", frozenset({".kt", ".kts"}), _resolve_kotlin_qualified_calls
    )
)
register_language_resolver(
    LanguageResolver(
        "kotlin_enum_constant_calls",
        frozenset({".kt", ".kts"}),
        _resolve_kotlin_enum_constant_calls,
    )
)
# Kotlin object/class-qualified member calls resolved across files (#1698):
# `Receiver.method()` where the receiver's object/class is declared in another
# file. Same god-node guard as kotlin_qualified_calls; runs in the tail registry.
register_language_resolver(
    LanguageResolver(
        "kotlin_member_calls", frozenset({".kt", ".kts"}), _resolve_kotlin_member_calls
    )
)
# Go receiver-typed member-call resolution: `g.Greet()` where the method is declared in
# another file. The shared pass skips member calls, so these had no edge unless the bare
# method name happened to match a symbol in the caller's own file.
register_language_resolver(
    LanguageResolver("go_member_calls", frozenset({".go"}), _resolve_go_member_calls)
)
# C# qualified construction (#2997): `new A.B.Cache()` arrives as the bare name,
# so a colliding `Cache` elsewhere makes it ambiguous. Runs in the tail registry
# beside csharp_member_calls and matches the prefix against declared namespaces.
register_language_resolver(
    LanguageResolver(
        "csharp_qualified_calls", frozenset({".cs"}), _resolve_csharp_qualified_calls
    )
)
# C# constructors (`new X(a, b)`, `: base(...)`, `: this(...)`): the overload
# that runs, picked by argument count once the constructed type is bound.
# Runs after csharp_qualified_calls so every `new` has its type edge.
register_language_resolver(
    LanguageResolver(
        "csharp_constructor_calls", frozenset({".cs"}), _resolve_csharp_constructor_calls
    )
)
# C# member-level interface dispatch (#3003): a call through an injected
# dependency lands on the interface's method, so the implementation sits in the
# graph unreachable from the call site. Lives in graphify.csharp_dispatch;
# registered here as a consumer of the framework, like the Pascal resolver.
register_language_resolver(
    LanguageResolver(
        "csharp_interface_dispatch", frozenset({".cs"}), resolve_csharp_interface_dispatch
    )
)
# Swift member-level protocol dispatch: the Swift twin of the C# pass above. A
# call through an injected `Store` lands on the protocol's requirement (#3673)
# and the conformer's method sits unreachable from it. Lives in
# graphify.swift_dispatch; the mechanism is shared via graphify.interface_dispatch.
register_language_resolver(
    LanguageResolver(
        "swift_protocol_dispatch", frozenset({".swift"}), resolve_swift_protocol_dispatch
    )
)
# Blood qualified-call dispatch: the tree-sitter extractor keeps the full dotted
# path of a member/path call, so `Cart.new()` binds to the type's constructor
# method and `std.num.by_key()` to the function declared in that namespace. Lives
# in graphify.blood_dispatch; binds only unambiguous targets (a wrong edge is
# worse than a missing one).
register_language_resolver(
    LanguageResolver(
        "blood_dispatch", frozenset({".blood"}), resolve_blood_dispatch_calls
    )
)
# Go member-level interface dispatch: the same edge, but Go types satisfy an
# interface implicitly, so graphify.go_dispatch infers the implementers from
# method sets before handing them to graphify.interface_dispatch.
register_language_resolver(
    LanguageResolver(
        "go_interface_dispatch", frozenset({".go"}), resolve_go_interface_dispatch
    )
)
# Kotlin member-level interface dispatch: the C#/Swift pass for Kotlin interfaces.
register_language_resolver(
    LanguageResolver(
        "kotlin_interface_dispatch", frozenset({".kt", ".kts"}), resolve_kotlin_interface_dispatch
    )
)
# Java member-level interface dispatch: the C# pass's edge for `.java`. The Java
# extractor already emits `implements` and interface `method` edges, so
# graphify.java_dispatch only fixes the suffix gate over graphify.interface_dispatch.
register_language_resolver(
    LanguageResolver(
        "java_interface_dispatch", frozenset({".java"}), resolve_java_interface_dispatch
    )
)
# Markdown code-span mentions (`Widget`, `mod.py::Widget::render`) become
# heading --references--> symbol edges once every file is extracted and ids are
# final. Lives in graphify.markdown_resolution; the shared call pass above skips
# these raw_calls so a mention is never mistaken for a call.
register_language_resolver(
    LanguageResolver(
        "markdown_mentions", MARKDOWN_MENTION_SUFFIXES, resolve_markdown_mentions
    )
)


# Inline markdown link: [text](target "optional title"). The negative lookbehind
# excludes images (![alt](src)), handled separately by _MD_IMAGE_RE (#1057).
# The target stops at whitespace/closing paren so an optional "title" after the
# URL is dropped; an optional <...> wrapper is too.
# Reference-style link definition line: [label]: target "optional title"
# Obsidian-style wikilink: [[target]] / [[target|alias]] / [[target#anchor]].

# Extensions graphify creates document file nodes for. A link to one of these
# resolves to that file's node; a link to a code file is a deferred citation
# resolve_markdown_mentions mints once the corpus is known (#4804), and an
# embedded image (![alt](src)) is cited the same deferred way against
# whatever image-type nodes the semantic/vision pass extracted from it (#1057).


# ── Pascal / Delphi extractor ─────────────────────────────────────────────────


# Size cap for project XML files we parse with stdlib ElementTree.
# Real .csproj/.fsproj/.vbproj/.lpk files are well under 2 MiB; anything
# larger is either malformed or hostile.
_PROJECT_XML_MAX_BYTES = 2 * 1024 * 1024


def _project_xml_is_safe(src: bytes) -> bool:
    """Reject XML that declares DTDs or entities.

    Stdlib ``xml.etree.ElementTree`` does not cap entity expansion, so a
    crafted project file could trigger a billion-laughs style DoS. External
    entity resolution is already disabled by pyexpat defaults, but rejecting
    ``<!DOCTYPE`` / ``<!ENTITY`` outright is defense in depth.

    Legitimate MSBuild and Lazarus package files never contain a DOCTYPE
    or ENTITY declaration, so this is a zero-false-positive screen.
    """
    # Only the prolog can hold a DTD/internal subset, but be conservative
    # and scan the full byte range -- these formats use ASCII tags so a
    # case-insensitive substring match is sufficient.
    lowered = src.lower()
    return b"<!doctype" not in lowered and b"<!entity" not in lowered


def extract_lazarus_package(path: Path) -> dict:
    """Extract package metadata from Lazarus .lpk package files (XML format).

    .lpk is an XML file listing the package name, required dependencies,
    and the Pascal units that belong to the package.

    Produces nodes for:
    - The package file itself
    - The package (by name)
    - Each required package (dependency)
    - Each listed unit file (resolved to path-based IDs where possible)

    Produces edges for:
    - file --contains--> package
    - package --imports--> required dependency (context: "import")
    - package --contains--> listed unit
    """
    try:
        import xml.etree.ElementTree as ET
        src = path.read_bytes()
    except OSError as e:
        return {"nodes": [], "edges": [], "error": str(e)}

    if len(src) > _PROJECT_XML_MAX_BYTES:
        return {"nodes": [], "edges": [], "error": "package file too large"}
    if not _project_xml_is_safe(src):
        return {"nodes": [], "edges": [],
                "error": "refusing XML with DOCTYPE/ENTITY declaration"}

    try:
        xml_root = ET.fromstring(src)
    except Exception as e:
        return {"nodes": [], "edges": [], "error": str(e)}

    str_path = str(path)
    stem = _file_stem(path)
    nodes: list[dict] = []
    edges: list[dict] = []
    seen_ids: set[str] = set()

    def add_node(nid: str, label: str) -> None:
        if nid not in seen_ids:
            seen_ids.add(nid)
            nodes.append({
                "id": nid, "label": label, "file_type": "code",
                "source_file": str_path, "source_location": "L1",
            })

    def add_edge(src: str, tgt: str, relation: str, context: str | None = None) -> None:
        edge: dict[str, Any] = {
            "source": src, "target": tgt, "relation": relation,
            "confidence": "EXTRACTED", "source_file": str_path,
            "source_location": "L1", "weight": 1.0,
        }
        if context:
            edge["context"] = context
        edges.append(edge)

    file_nid = _make_id(str(path))
    add_node(file_nid, path.name)

    name_elem = xml_root.find(".//Package/Name")
    pkg_name = name_elem.get("Value") if name_elem is not None else path.stem
    pkg_nid = _make_id(stem, pkg_name)
    add_node(pkg_nid, pkg_name)
    add_edge(file_nid, pkg_nid, "contains")

    # Required packages → imports edges
    for item in xml_root.findall(".//RequiredPkgs/"):
        dep_elem = item.find("PackageName")
        if dep_elem is not None:
            dep_name = dep_elem.get("Value", "")
            if dep_name:
                dep_nid = _make_id(dep_name)
                add_node(dep_nid, dep_name)
                add_edge(pkg_nid, dep_nid, "imports", context="import")

    # Listed units → contains edges, resolved to path-based IDs where possible
    for item in xml_root.findall(".//Files/"):
        unit_elem = item.find("UnitName")
        if unit_elem is not None:
            unit_name = unit_elem.get("Value", "")
            if unit_name:
                unit_nid = _pascal_resolve_unit(path, unit_name)
                add_node(unit_nid, unit_name)
                add_edge(pkg_nid, unit_nid, "contains")

    return {"nodes": nodes, "edges": edges, "input_tokens": 0, "output_tokens": 0}


# ── Main extract and collect_files ────────────────────────────────────────────


def _check_tree_sitter_version() -> None:
    """Raise a clear error if tree-sitter is too old for the new Language API."""
    try:
        from tree_sitter import LANGUAGE_VERSION
    except ImportError:
        raise ImportError(
            "tree-sitter is not installed. Run: pip install 'tree-sitter>=0.23.0'"
        )
    # Language API v2 starts at LANGUAGE_VERSION 14
    if LANGUAGE_VERSION < 14:
        import tree_sitter as _ts
        raise RuntimeError(
            f"tree-sitter {getattr(_ts, '__version__', 'unknown')} is too old. "
            f"graphify requires tree-sitter >= 0.23.0 (Language API v2). "
            f"Run: pip install --upgrade tree-sitter"
        )


# ── .NET project files (.sln, .slnx, .csproj, .razor) ───────────────────────


def extract_slnx(path: Path) -> dict:
    """Extract projects and inter-project dependencies from a .slnx file.

    .slnx is the XML-based replacement for the legacy .sln format. Projects
    are listed as ``<Project Path="..."/>`` elements (optionally nested inside
    ``<Folder>`` elements) and build-order dependencies as ``<BuildDependency
    Project="..."/>`` children. Unlike .sln there are no GUIDs -- projects are
    identified by their path.
    """
    import xml.etree.ElementTree as ET

    try:
        src = path.read_bytes()
    except OSError:
        return {"nodes": [], "edges": [], "error": f"cannot read {path}"}

    if len(src) > _PROJECT_XML_MAX_BYTES:
        return {"nodes": [], "edges": [], "error": "project file too large"}
    if not _project_xml_is_safe(src):
        return {"nodes": [], "edges": [],
                "error": "refusing XML with DOCTYPE/ENTITY declaration"}

    try:
        tree = ET.fromstring(src)
    except ET.ParseError as e:
        return {"nodes": [], "edges": [], "error": f"XML parse error: {e}"}

    file_nid = _make_id(str(path))
    str_path = str(path)
    nodes: list[dict] = [{"id": file_nid, "label": path.name, "file_type": "code",
                          "source_file": str_path, "source_location": None}]
    edges: list[dict] = []
    seen_ids: set[str] = set()
    seen_ids.add(file_nid)

    ns = ""
    if tree.tag.startswith("{"):
        ns = tree.tag.split("}")[0] + "}"

    def _resolve(proj_path: str) -> str:
        proj_path = proj_path.replace("\\", "/")
        try:
            return str((path.parent / proj_path).resolve())
        except Exception:
            return proj_path

    # First pass: collect projects (anywhere in the tree, incl. <Folder>).
    project_nids: set[str] = set()
    for proj in tree.iter(f"{ns}Project"):
        proj_path = proj.get("Path")
        if not proj_path:
            continue
        abs_proj = _resolve(proj_path)
        proj_nid = _make_id(abs_proj)
        if proj_nid and proj_nid not in seen_ids:
            seen_ids.add(proj_nid)
            label = Path(proj_path).stem
            nodes.append({"id": proj_nid, "label": label,
                          "file_type": "code", "source_file": abs_proj,
                          "source_location": None})
            edges.append({"source": file_nid, "target": proj_nid,
                          "relation": "contains", "confidence": "EXTRACTED",
                          "source_file": str_path, "weight": 1.0})
        if proj_nid:
            project_nids.add(proj_nid)

    # Second pass: build-order dependencies between known projects.
    for proj in tree.iter(f"{ns}Project"):
        proj_path = proj.get("Path")
        if not proj_path:
            continue
        from_nid = _make_id(_resolve(proj_path))
        for dep in proj.iter(f"{ns}BuildDependency"):
            dep_path = dep.get("Project")
            if not dep_path:
                continue
            to_nid = _make_id(_resolve(dep_path))
            if (from_nid and to_nid and from_nid != to_nid
                    and to_nid in project_nids):
                edges.append({"source": from_nid, "target": to_nid,
                              "relation": "imports", "confidence": "EXTRACTED",
                              "source_file": str_path, "weight": 1.0})

    return {"nodes": nodes, "edges": edges}


def extract_csproj(path: Path) -> dict:
    """Extract packages, project refs, and target framework from a .csproj/.fsproj/.vbproj."""
    import xml.etree.ElementTree as ET

    try:
        src = path.read_bytes()
    except OSError:
        return {"nodes": [], "edges": [], "error": f"cannot read {path}"}

    if len(src) > _PROJECT_XML_MAX_BYTES:
        return {"nodes": [], "edges": [], "error": "project file too large"}
    if not _project_xml_is_safe(src):
        return {"nodes": [], "edges": [],
                "error": "refusing XML with DOCTYPE/ENTITY declaration"}

    try:
        tree = ET.fromstring(src)
    except ET.ParseError as e:
        return {"nodes": [], "edges": [], "error": f"XML parse error: {e}"}

    file_nid = _make_id(str(path))
    str_path = str(path)
    nodes: list[dict] = [{"id": file_nid, "label": path.name, "file_type": "code",
                          "source_file": str_path, "source_location": None}]
    edges: list[dict] = []
    seen_ids: set[str] = set()
    seen_ids.add(file_nid)

    ns = ""
    root_tag = tree.tag
    if root_tag.startswith("{"):
        ns = root_tag.split("}")[0] + "}"

    def find_all(tag: str):
        return tree.iter(f"{ns}{tag}")

    for tf in find_all("TargetFramework"):
        if tf.text:
            fw_nid = _make_id("framework", tf.text.strip())
            if fw_nid and fw_nid not in seen_ids:
                seen_ids.add(fw_nid)
                nodes.append({"id": fw_nid, "label": tf.text.strip(),
                              "file_type": "concept", "source_file": str_path,
                              "source_location": None})
                edges.append({"source": file_nid, "target": fw_nid,
                              "relation": "references", "confidence": "EXTRACTED",
                              "source_file": str_path, "weight": 1.0})

    for tf in find_all("TargetFrameworks"):
        if tf.text:
            for fw in tf.text.strip().split(";"):
                fw = fw.strip()
                if fw:
                    fw_nid = _make_id("framework", fw)
                    if fw_nid and fw_nid not in seen_ids:
                        seen_ids.add(fw_nid)
                        nodes.append({"id": fw_nid, "label": fw,
                                      "file_type": "concept", "source_file": str_path,
                                      "source_location": None})
                        edges.append({"source": file_nid, "target": fw_nid,
                                      "relation": "references", "confidence": "EXTRACTED",
                                      "source_file": str_path, "weight": 1.0})

    for pkg in find_all("PackageReference"):
        name = pkg.get("Include") or pkg.get("include") or ""
        version = pkg.get("Version") or pkg.get("version") or ""
        if not name:
            continue
        pkg_nid = _make_id("nuget", name)
        label = f"{name} ({version})" if version else name
        if pkg_nid and pkg_nid not in seen_ids:
            seen_ids.add(pkg_nid)
            nodes.append({"id": pkg_nid, "label": label,
                          "file_type": "code", "source_file": str_path,
                          "source_location": None})
        edges.append({"source": file_nid, "target": pkg_nid,
                      "relation": "imports", "confidence": "EXTRACTED",
                      "source_file": str_path, "weight": 1.0})

    for proj in find_all("ProjectReference"):
        ref_path = proj.get("Include") or proj.get("include") or ""
        if not ref_path:
            continue
        ref_path_norm = ref_path.replace("\\", "/")
        try:
            abs_ref = str((path.parent / ref_path_norm).resolve())
        except Exception:
            abs_ref = ref_path_norm
        proj_nid = _make_id(abs_ref)
        if proj_nid and proj_nid not in seen_ids:
            seen_ids.add(proj_nid)
            proj_label = Path(ref_path_norm).name
            nodes.append({"id": proj_nid, "label": proj_label,
                          "file_type": "code", "source_file": abs_ref,
                          "source_location": None})
        edges.append({"source": file_nid, "target": proj_nid,
                      "relation": "imports", "confidence": "EXTRACTED",
                      "source_file": str_path, "weight": 1.0})

    sdk = tree.get("Sdk") or ""
    if sdk:
        sdk_nid = _make_id("sdk", sdk)
        if sdk_nid and sdk_nid not in seen_ids:
            seen_ids.add(sdk_nid)
            nodes.append({"id": sdk_nid, "label": sdk,
                          "file_type": "concept", "source_file": str_path,
                          "source_location": None})
            edges.append({"source": file_nid, "target": sdk_nid,
                          "relation": "references", "confidence": "EXTRACTED",
                          "source_file": str_path, "weight": 1.0})

    return {"nodes": nodes, "edges": edges}


def _xml_local_name(name: str) -> str:
    return name.rsplit("}", 1)[-1] if name.startswith("{") else name


# A .NET event handler has the signature `(object sender, <T>EventArgs e)`. Used
# to tell a real event handler in the code-behind apart from an ordinary method
# whose name a XAML attribute value happens to match. Tolerates `object?`, a
# namespace-qualified args type, and a generic `EventArgs<T>`.
_EVENT_HANDLER_SIGNATURE_RE = re.compile(
    r"\(\s*object\??\s+\w+\s*,\s*[\w.]*EventArgs(?:<[^>]*>)?\s+\w+\s*\)"
)

# XAML attribute names that carry free-form strings or identifiers and never name
# an event handler. They are skipped when matching attribute values to code-behind
# methods so e.g. Content="Save" or Tag="Refresh" can't fabricate an event edge.
_XAML_NON_EVENT_ATTRS = frozenset({
    "Name", "Content", "Text", "Title", "Tag", "ToolTip", "Header",
    "Class", "Key", "Uid", "DataContext", "Style", "Source",
})

# A handler attribute value is a bare method name (e.g. Click="Save_Click"), not
# markup, a path, or a sentence. Used to skip values like "{Binding ...}" or
# free-form content before looking them up as code-behind methods.
_XAML_IDENT_RE = re.compile(r"[A-Za-z_]\w*")
_XAML_DESIGN_INSTANCE_TYPE_RE = re.compile(
    r"\bType\s*=\s*(?:\{x:Type\s+)?(?P<type>[\w.:+]+)"
)


def _xaml_markup_extension(value: str) -> tuple[str, str] | None:
    value = value.strip()
    if not (value.startswith("{") and value.endswith("}")):
        return None
    inner = value[1:-1].strip()
    if not inner or inner.startswith("}"):
        return None
    name, _, args = inner.partition(" ")
    return name, args.strip()


def _xaml_split_markup_args(args: str) -> list[str]:
    parts: list[str] = []
    start = 0
    depth = 0
    for idx, ch in enumerate(args):
        if ch == "{":
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(args[start:idx].strip())
            start = idx + 1
    tail = args[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _xaml_static_resource_key(value: str) -> str | None:
    markup = _xaml_markup_extension(value)
    if not markup:
        return None
    name, args = markup
    if name != "StaticResource":
        return None
    for part in _xaml_split_markup_args(args):
        if "=" not in part:
            return part.strip() or None
        key, resource = part.split("=", 1)
        if key.strip() == "ResourceKey":
            return resource.strip() or None
    return None


def _xaml_binding_refs(value: str) -> tuple[str | None, str | None]:
    markup = _xaml_markup_extension(value)
    if not markup:
        return None, None
    name, args = markup
    if name != "Binding":
        return None, None

    path_ref = None
    converter_ref = None
    for part in _xaml_split_markup_args(args):
        if not part:
            continue
        if "=" not in part:
            if path_ref is None:
                path_ref = part.strip()
            continue
        key, raw_value = part.split("=", 1)
        key = key.strip()
        raw_value = raw_value.strip()
        if key == "Path":
            path_ref = raw_value
        elif key == "Converter":
            converter_ref = _xaml_static_resource_key(raw_value)

    if path_ref and ("{" in path_ref or "}" in path_ref):
        path_ref = None
    return path_ref or None, converter_ref or None


def _xaml_codebehind_path(path: Path) -> Path | None:
    expected = path.with_suffix(path.suffix + ".cs")
    if expected.exists():
        return expected
    try:
        # On a case-sensitive filesystem more than one sibling can match
        # case-insensitively (App.xaml.cs alongside app.xaml.CS), and iterdir()
        # yields them in filesystem order. Picking whichever came first made
        # the resolved codebehind -- and so the symbols and edges extracted
        # from it -- depend on directory layout rather than on the inputs.
        #
        # key=name rather than a bare sorted(): WindowsPath comparison is
        # case-insensitive, so sorting the paths themselves leaves two
        # case-variant names comparing equal and a stable sort hands back the
        # original filesystem order, which is the thing being fixed.
        for sibling in sorted(path.parent.iterdir(), key=lambda p: p.name):
            if sibling.name.casefold() == expected.name.casefold():
                return sibling
    except OSError:
        return None
    return None


def _xaml_codebehind_symbols(
    path: Path,
    class_name: str | None,
) -> tuple[dict | None, dict[str, dict], list[dict]]:
    codebehind = _xaml_codebehind_path(path)
    if not codebehind:
        return None, {}, []
    result = extract_csharp(codebehind)
    if result.get("error"):
        return None, {}, []

    class_simple = class_name.rsplit(".", 1)[-1] if class_name else None
    class_node = None
    if class_simple:
        for node in result.get("nodes", []):
            if node.get("label") == class_simple:
                class_node = node
                break

    class_method_edges: list[dict] = []
    if class_node:
        class_id = class_node.get("id")
        for edge in result.get("edges", []):
            if edge.get("source") == class_id and edge.get("relation") == "method":
                class_method_edges.append(edge)
    method_ids = {edge.get("target") for edge in class_method_edges} if class_node else None

    # Only methods with a .NET event-handler signature -- (object sender,
    # <T>EventArgs e) -- are eligible to be wired to a XAML attribute as an
    # event. Without this gate, any attribute whose value happens to match a
    # method name (e.g. Content="Save" next to a business method Save()) would
    # produce a spurious "event" edge. The C# extractor does not record the
    # parameter list on method nodes, so we read it from the code-behind source
    # at the method's recorded line.
    try:
        cb_lines = _read_source_text(codebehind, warn=False).splitlines()
    except OSError:
        cb_lines = []

    def _has_event_handler_signature(node: dict) -> bool:
        loc = str(node.get("source_location") or "")
        m = re.match(r"L(\d+)", loc)
        if not m or not cb_lines:
            return False
        start = int(m.group(1)) - 1
        # Join a few lines so a signature split across lines still matches.
        snippet = " ".join(cb_lines[start:start + 3])
        return _EVENT_HANDLER_SIGNATURE_RE.search(snippet) is not None

    methods: dict[str, dict] = {}
    for node in result.get("nodes", []):
        if method_ids is not None and node.get("id") not in method_ids:
            continue
        label = str(node.get("label", ""))
        if label.startswith(".") and label.endswith("()") and _has_event_handler_signature(node):
            methods[label.strip("()").lstrip(".")] = node
    return class_node, methods, class_method_edges


def _xaml_type_simple_name(type_ref: str) -> str | None:
    type_ref = type_ref.strip().strip("{}")
    if not type_ref:
        return None
    type_ref = type_ref.split(",", 1)[0].strip()
    if type_ref.startswith("x:Type "):
        type_ref = type_ref[len("x:Type "):].strip()
    if ":" in type_ref:
        type_ref = type_ref.rsplit(":", 1)[-1]
    if "." in type_ref:
        type_ref = type_ref.rsplit(".", 1)[-1]
    if "+" in type_ref:
        type_ref = type_ref.rsplit("+", 1)[-1]
    return type_ref if _XAML_IDENT_RE.fullmatch(type_ref) else None


def _xaml_explicit_viewmodel_names(tree) -> tuple[bool, list[str]]:
    has_data_context = False
    names: list[str] = []
    for elem in tree.iter():
        elem_type = _xml_local_name(elem.tag)
        if elem_type.endswith(".DataContext") or elem_type == "DataContext":
            has_data_context = True
            for child in list(elem):
                vm_name = _xaml_type_simple_name(_xml_local_name(child.tag))
                if vm_name and vm_name not in names:
                    names.append(vm_name)
        for key, value in elem.attrib.items():
            if _xml_local_name(key) != "DataContext" or not value:
                continue
            has_data_context = True
            match = _XAML_DESIGN_INSTANCE_TYPE_RE.search(value)
            if match:
                vm_name = _xaml_type_simple_name(match.group("type"))
                if vm_name and vm_name not in names:
                    names.append(vm_name)
    return has_data_context, names


def _xaml_prism_autowire_viewmodel(tree) -> bool:
    for elem in tree.iter():
        for key, value in elem.attrib.items():
            if (
                _xml_local_name(key).endswith("ViewModelLocator.AutoWireViewModel")
                and value.strip().lower() == "true"
            ):
                return True
    return False


def _xaml_inferred_viewmodel_names(view_name: str | None) -> list[str]:
    if not view_name:
        return []
    names: list[str] = []

    def add(name: str) -> None:
        if name.endswith("ViewModel") and name not in names:
            names.append(name)

    if view_name == "MainWindow":
        add("MainWindowViewModel")
        add("MainViewModel")
    for suffix in ("UserControl", "View", "Page", "Control"):
        if view_name.endswith(suffix) and len(view_name) > len(suffix):
            add(view_name[:-len(suffix)] + "ViewModel")
            break
    return names


def _xaml_project_root(path: Path) -> Path:
    project_markers = (".csproj", ".fsproj", ".vbproj", ".sln", ".slnx")
    root = path.parent
    for directory in (path.parent, *path.parent.parents):
        try:
            if any(child.suffix in project_markers for child in directory.iterdir()):
                root = directory
                break
        except OSError:
            continue
    active_root = active_scan_root()
    if active_root is None:
        return root
    boundary = active_root.resolve()
    try:
        root.resolve().relative_to(boundary)
        return root
    except ValueError:
        return boundary


def _xaml_csharp_class_nodes(path: Path) -> dict[str, list[dict]]:
    from graphify.detect import _is_ignored, _is_noise_dir, _load_graphifyignore
    root = _xaml_project_root(path)
    cache_key = str(root.resolve()) if active_scan_root() is not None else None
    if cache_key and cache_key in _XAML_CSHARP_CLASS_CACHE:
        return _XAML_CSHARP_CLASS_CACHE[cache_key]
    classes: dict[str, list[dict]] = {}
    patterns = _load_graphifyignore(root)
    ignore_cache: dict[Path, bool] = {}
    # Prune noise/hidden dirs DURING traversal (not after) so the scan never
    # descends into node_modules/.venv/.git/build/..., and CAP the number of
    # directories visited. rglob("*.cs") used to walk the entire tree first,
    # which on a mis-resolved or huge root (e.g. a .xaml under a shared temp dir
    # or a giant monorepo, where _xaml_project_root climbs to a broad ancestor)
    # scanned millions of paths and effectively hung. A real .NET project sits
    # well under the cap; a runaway root is bounded to a fast, partial scan
    # instead of hanging.
    import os as _os
    _DIR_CAP = 20000
    cs_files: list[Path] = []
    visited = 0
    try:
        for dirpath, dirnames, filenames in _os.walk(root):
            dirnames[:] = [
                d for d in dirnames if not d.startswith(".") and not _is_noise_dir(d)
            ]
            for fn in filenames:
                if fn.endswith(".cs"):
                    cs_files.append(Path(dirpath) / fn)
            visited += 1
            if visited >= _DIR_CAP:
                break
    except OSError:
        return classes
    cs_files.sort()
    for cs_path in cs_files:
        if patterns and _is_ignored(cs_path, root, patterns, _cache=ignore_cache):
            continue
        result = extract_csharp(cs_path)
        if result.get("error"):
            continue
        for node in result.get("nodes", []):
            label = str(node.get("label", ""))
            if not label.endswith("ViewModel") or not _XAML_IDENT_RE.fullmatch(label):
                continue
            if node.get("source_file"):
                classes.setdefault(label, []).append(node)
    if cache_key:
        _XAML_CSHARP_CLASS_CACHE[cache_key] = classes
    return classes


def _xaml_pascal_name(name: str) -> str | None:
    name = name.strip().lstrip("_")
    if name.startswith("m_"):
        name = name[2:]
    return name[:1].upper() + name[1:] if _XAML_IDENT_RE.fullmatch(name) else None


_XAML_TOOLKIT_FIELD_RE = re.compile(r"\b(?P<name>_?m?_?[A-Za-z_]\w*)\s*(?:=.*)?;")
_XAML_TOOLKIT_METHOD_RE = re.compile(r"\b(?P<name>[A-Za-z_]\w*)\s*\(")
_XAML_CSHARP_CLASS_CACHE: dict[str, dict[str, list[dict]]] = {}


def _xaml_communitytoolkit_members(vm_node: dict) -> tuple[dict[str, dict], list[dict]]:
    source_file = vm_node.get("source_file")
    vm_id = vm_node.get("id")
    if not source_file or not vm_id:
        return {}, []
    try:
        # errors="replace" so a non-UTF8 code-behind can't raise UnicodeDecodeError
        # and abort the whole extract_xaml (matches every other reader here).
        lines = _read_source_text(Path(source_file), warn=False).splitlines()
    except OSError:
        return {}, []

    members: dict[str, dict] = {}
    edges: list[dict] = []

    def add_member(label: str, line_no: int, context: str) -> None:
        nid = _make_id(vm_id, label)
        members[label] = {
            "id": nid,
            "label": label,
            "file_type": "code",
            "source_file": source_file,
            "source_location": f"L{line_no}",
        }
        edges.append({
            "source": vm_id,
            "target": nid,
            "relation": "defines",
            "confidence": "INFERRED",
            "source_file": source_file,
            "source_location": f"L{line_no}",
            "weight": 1.0,
            "context": context,
        })

    pending: tuple[str, int] | None = None
    for line_no, line in enumerate(lines, 1):
        remainder = line.split("]", 1)[1].strip() if "]" in line else ""
        if "[" in line and "ObservableProperty" in line:
            pending = ("property", line_no)
            if not remainder:
                continue
            line = remainder
        if "[" in line and "RelayCommand" in line:
            pending = ("command", line_no)
            if not remainder:
                continue
            line = remainder
        if not pending or not line.strip() or line.lstrip().startswith("["):
            continue

        kind, attr_line = pending
        pending = None
        if kind == "property":
            match = _XAML_TOOLKIT_FIELD_RE.search(line)
            label = _xaml_pascal_name(match.group("name")) if match else None
            if label:
                add_member(label, attr_line, "communitytoolkit_observable_property")
        else:
            match = _XAML_TOOLKIT_METHOD_RE.search(line)
            if match:
                method = match.group("name").removesuffix("Async")
                add_member(f"{method}Command", attr_line, "communitytoolkit_relay_command")

    return members, edges


def extract_xaml(path: Path) -> dict:
    """Extract WPF/XAML structure, bindings, x:Class, and event handler references."""
    import xml.etree.ElementTree as ET

    try:
        src = path.read_bytes()
    except OSError:
        return {"nodes": [], "edges": [], "error": f"cannot read {path}"}

    if len(src) > _PROJECT_XML_MAX_BYTES:
        return {"nodes": [], "edges": [], "error": "xaml file too large"}
    if not _project_xml_is_safe(src):
        return {"nodes": [], "edges": [],
                "error": "refusing XML with DOCTYPE/ENTITY declaration"}

    try:
        tree = ET.fromstring(src)
    except ET.ParseError as e:
        return {"nodes": [], "edges": [], "error": f"XML parse error: {e}"}

    text = src.decode("utf-8", errors="replace")
    lines = text.splitlines()
    str_path = str(path)
    stem = _file_stem(path)
    file_nid = _make_id(str(path))
    root_type = _xml_local_name(tree.tag)
    root_nid = _make_id(stem, root_type)
    nodes: list[dict] = []
    edges: list[dict] = []
    seen_ids: set[str] = set()
    seen_edges: set[tuple[str, str, str, str | None]] = set()

    def line_for(value: str | None) -> int:
        if value:
            for idx, line in enumerate(lines, 1):
                if value in line:
                    return idx
        return 1

    def add_node(
        nid: str,
        label: str,
        line: int | None,
        *,
        file_type: str = "code",
        source_file: str = str_path,
    ) -> None:
        if nid in seen_ids:
            return
        seen_ids.add(nid)
        nodes.append({
            "id": nid, "label": label, "file_type": file_type,
            "source_file": source_file,
            "source_location": f"L{line}" if line else None,
        })

    def add_existing_node(node: dict | None) -> None:
        if not node:
            return
        nid = node.get("id")
        if not nid or nid in seen_ids:
            return
        seen_ids.add(nid)
        nodes.append(dict(node))

    def add_edge(
        src_nid: str,
        tgt_nid: str,
        relation: str,
        line: int,
        *,
        context: str | None = None,
        source_file: str = str_path,
        confidence: str = "EXTRACTED",
    ) -> None:
        key = (src_nid, tgt_nid, relation, context)
        if key in seen_edges:
            return
        seen_edges.add(key)
        edge = {
            "source": src_nid, "target": tgt_nid, "relation": relation,
            "confidence": confidence, "source_file": source_file,
            "source_location": f"L{line}", "weight": 1.0,
        }
        if context:
            edge["context"] = context
        edges.append(edge)

    def add_existing_edge(edge: dict) -> None:
        key = (edge.get("source"), edge.get("target"), edge.get("relation"), edge.get("context"))
        if key in seen_edges:
            return
        seen_edges.add(key)
        edges.append(dict(edge))

    add_node(file_nid, path.name, 1)
    add_node(root_nid, root_type, 1)
    add_edge(file_nid, root_nid, "contains", 1)

    class_name = None
    for key, value in tree.attrib.items():
        if _xml_local_name(key) == "Class" and value:
            class_name = value.strip()
            break

    class_node, codebehind_methods, class_method_edges = _xaml_codebehind_symbols(path, class_name)
    if class_name:
        if class_node:
            class_nid = class_node["id"]
            add_existing_node(class_node)
        else:
            class_label = class_name.rsplit(".", 1)[-1]
            class_nid = _make_id(stem, class_label)
            add_node(class_nid, class_label, line_for(class_name))
        add_edge(root_nid, class_nid, "references", line_for(class_name), context="x_class")

    has_data_context, vm_names = _xaml_explicit_viewmodel_names(tree)
    prism_autowire = _xaml_prism_autowire_viewmodel(tree)
    vm_confidence = "EXTRACTED"
    if not has_data_context:
        view_name = class_name.rsplit(".", 1)[-1] if class_name else None
        view_name = view_name or (path.stem if prism_autowire else None)
        vm_names = _xaml_inferred_viewmodel_names(view_name)
        vm_confidence = "INFERRED"
    generated_members: dict[str, dict] = {}
    generated_member_edges: list[dict] = []
    if vm_names:
        csharp_classes = _xaml_csharp_class_nodes(path)
        vm_candidates = []
        for vm_name in vm_names:
            vm_candidates.extend(csharp_classes.get(vm_name, []))
        by_id = {node.get("id"): node for node in vm_candidates if node.get("id")}
        if len(by_id) == 1:
            vm_node = next(iter(by_id.values()))
            add_existing_node(vm_node)
            add_edge(
                root_nid,
                vm_node["id"],
                "references",
                line_for(vm_node["label"]),
                context="view_model",
                confidence=vm_confidence,
            )
            generated_members, generated_member_edges = _xaml_communitytoolkit_members(vm_node)
            for member in generated_members.values():
                add_existing_node(member)
            for member_edge in generated_member_edges:
                add_existing_edge(member_edge)

    for elem in tree.iter():
        elem_type = _xml_local_name(elem.tag)
        elem_name = None
        for key, value in elem.attrib.items():
            if _xml_local_name(key) == "Name" and value:
                elem_name = value.strip()
                break
        owner_nid = root_nid
        if elem_name:
            owner_nid = _make_id(stem, elem_name)
            add_node(owner_nid, elem_name, line_for(elem_name))
            add_edge(root_nid, owner_nid, "contains", line_for(elem_name))
            type_nid = _make_id("xaml", elem_type)
            add_node(type_nid, elem_type, line_for(elem_name), file_type="concept")
            add_edge(owner_nid, type_nid, "references", line_for(elem_name), context="type")

        for key, value in elem.attrib.items():
            value = value or ""
            # Event wiring: an attribute references a handler only when its local
            # name isn't a known free-form/identity property, its value is a bare
            # identifier (a method name, not markup or a sentence), and the matched
            # code-behind method actually has an event-handler signature (the gate
            # in _xaml_codebehind_symbols). This stops Content="Save" / Tag="..."
            # from fabricating event edges against same-named ordinary methods.
            attr_local = _xml_local_name(key)
            if attr_local not in _XAML_NON_EVENT_ATTRS and _XAML_IDENT_RE.fullmatch(value):
                method = codebehind_methods.get(value)
                if method:
                    add_existing_node(method)
                    add_edge(owner_nid, method["id"], "references", line_for(value), context="event")
                    for method_edge in class_method_edges:
                        if method_edge.get("target") == method["id"]:
                            add_existing_node(class_node)
                            add_existing_edge(method_edge)
                            break
            binding_path, binding_converter = _xaml_binding_refs(value)
            if binding_path:
                bind_nid = _make_id("binding", binding_path)
                add_node(bind_nid, binding_path, line_for(value), file_type="concept")
                binding_context = (
                    "binding_command"
                    if attr_local == "Command" or attr_local.endswith(".Command")
                    else "binding_path"
                )
                add_edge(owner_nid, bind_nid, "references", line_for(value), context=binding_context)
                generated_member = generated_members.get(binding_path)
                if generated_member:
                    add_existing_node(generated_member)
                    add_edge(
                        owner_nid,
                        generated_member["id"],
                        "references",
                        line_for(value),
                        context=binding_context,
                        confidence="INFERRED",
                    )
            if binding_converter:
                converter_nid = _make_id("binding_converter", binding_converter)
                add_node(converter_nid, binding_converter, line_for(value), file_type="concept")
                add_edge(owner_nid, converter_nid, "references", line_for(value), context="binding_converter")
            if elem_type == "Binding" and attr_local == "Path":
                direct_path = value.strip()
                if direct_path and "{" not in direct_path and "}" not in direct_path:
                    bind_nid = _make_id("binding", direct_path)
                    add_node(bind_nid, direct_path, line_for(value), file_type="concept")
                    add_edge(owner_nid, bind_nid, "references", line_for(value), context="binding_path")
            if elem_type == "Binding" and attr_local == "Converter":
                direct_converter = _xaml_static_resource_key(value)
                if direct_converter:
                    converter_nid = _make_id("binding_converter", direct_converter)
                    add_node(converter_nid, direct_converter, line_for(value), file_type="concept")
                    add_edge(owner_nid, converter_nid, "references", line_for(value), context="binding_converter")

    return {"nodes": nodes, "edges": edges}


# Config/manifest JSON filenames the structural extractor understands. Anything
# else (eval fixtures, datasets, GeoJSON, API dumps) is *data* and must NOT be
# AST-walked into per-key nodes — that floods the graph with orphan key-nodes
# and near-duplicate communities (#1224). Data JSON is left to the LLM semantic
# pass instead. Matched case-insensitively against the bare filename.

# Top-level keys that prove a JSON object is a config/manifest the extractor can
# draw *cross-file* edges from (deps, extends chains, schema refs).


# ── DM (BYOND DreamMaker) extractor ──────────────────────────────────────────
# DM identity is path-based (`/datum/object/proc/New()`), not block-based, so
# the generic class-body walker doesn't fit well.


# ── DMI (BYOND icon files) ────────────────────────────────────────────────────
# .dmi is a PNG with a tEXt/zTXt "Description" chunk containing BYOND state
# metadata. We want the icon state names (icon_state = "X" in DM code
# references them).


# ── DMM (BYOND map files) ─────────────────────────────────────────────────────
# A .dmm starts with a tile dictionary — each "key" = (type, type{var=val}, ...)
# names one or more types that compose a tile — then a grid. We only need the
# dictionary section: every type path referenced is a `uses` edge.


# ── DMF (BYOND interface forms) ───────────────────────────────────────────────


# Head tokens in an HCL traversal that are meta/builtins, not references to a
# block defined in the corpus (count.index, each.key, self.*, path.module, ...).


_DISPATCH: dict[str, Any] = {
    ".py": extract_python,
    ".js": extract_js,
    ".jsx": extract_js,
    ".mjs": extract_js,
    ".cjs": extract_js,
    ".ts": extract_js,
    ".tsx": extract_js,
    ".mts": extract_js,
    ".cts": extract_js,
    ".go": extract_go,
    ".rs": extract_rust,
    ".r": extract_r,
    ".sol": extract_solidity,
    ".java": extract_java,
    ".groovy": extract_groovy,
    ".gradle": extract_groovy,
    ".c": extract_c,
    ".h": extract_c,
    ".cpp": extract_cpp,
    ".cc": extract_cpp,
    ".cxx": extract_cpp,
    ".hpp": extract_cpp,
    ".cu": extract_cpp,
    ".cuh": extract_cpp,
    ".metal": extract_cpp,
    ".ino": extract_cpp,
    ".rb": extract_ruby, ".rake": extract_ruby,
    ".cs": extract_csharp,
    ".cbl": extract_cobol,
    ".cob": extract_cobol,
    ".cobol": extract_cobol,
    ".cpy": extract_cobol,
    ".liquid": extract_liquid,
    ".css": extract_css,
    ".vb": extract_vbnet,
    ".kt": extract_kotlin,
    ".kts": extract_kotlin,
    ".scala": extract_scala,
    ".php": extract_php,
    ".swift": extract_swift,
    ".lua": extract_lua,
    ".luau": extract_lua,
    ".toc": extract_lua,
    ".zig": extract_zig,
    ".blood": extract_blood,
    ".ps1": extract_powershell,
    ".psm1": extract_powershell,
    ".psd1": extract_powershell_manifest,
    ".ex": extract_elixir,
    ".exs": extract_elixir,
    ".erl": extract_erlang,
    ".hrl": extract_erlang,
    ".escript": extract_erlang,
    ".m": extract_objc,
    ".mm": extract_objc,
    ".jl": extract_julia,
    ".f": extract_fortran,
    ".F": extract_fortran,
    ".f90": extract_fortran,
    ".F90": extract_fortran,
    ".f95": extract_fortran,
    ".F95": extract_fortran,
    ".f03": extract_fortran,
    ".F03": extract_fortran,
    ".f08": extract_fortran,
    ".F08": extract_fortran,
    ".vue": extract_vue,
    ".svelte": extract_svelte,
    ".astro": extract_astro,
    ".ejs": extract_ejs,
    ".dart": extract_dart,
    ".ml": extract_ocaml,
    ".mli": extract_ocaml,
    ".lisp": extract_commonlisp,
    ".cl": extract_commonlisp,
    ".lsp": extract_commonlisp,
    ".asd": extract_commonlisp,
    ".v": extract_verilog,
    ".sv": extract_verilog,
    ".svh": extract_verilog,
    ".vh": extract_verilog,
    ".sql": extract_sql,
    ".md": extract_markdown,
    ".mdx": extract_markdown,
    ".qmd": extract_markdown,
    ".skill": extract_markdown,
    ".pas": extract_pascal,
    ".pp": extract_pascal,
    ".dpr": extract_pascal,
    ".dpk": extract_pascal,
    ".lpr": extract_pascal,
    ".inc": extract_pascal,
    ".dfm": extract_delphi_form,
    ".lfm": extract_lazarus_form,
    ".lpk": extract_lazarus_package,
    ".sh": extract_bash,
    ".bash": extract_bash,
    ".zsh": extract_bash,
    ".json": extract_json,
    ".yaml": extract_yaml,
    ".yml": extract_yaml,
    ".tf": extract_terraform,
    ".tfvars": extract_terraform,
    ".hcl": extract_terraform,
    ".dm": extract_dm,
    ".dme": extract_dm,
    ".dmi": extract_dmi,
    ".dmm": extract_dmm,
    ".dmf": extract_dmf,
    ".sln": extract_sln,
    ".slnx": extract_slnx,
    ".csproj": extract_csproj,
    ".fsproj": extract_csproj,
    ".vbproj": extract_csproj,
    ".xaml": extract_xaml,
    ".razor": extract_razor,
    ".cshtml": extract_razor,
    ".robot": extract_robot,
    ".resource": extract_robot,
    ".cls": extract_apex,
    ".trigger": extract_apex,
}


# Extensions whose extractor depends on an optional-dependency extra
# (pyproject [project.optional-dependencies]) and hard-fails without it,
# rather than falling back like Pascal does. Used by the #1745 warning in
# extract() to tell the user which extra restores the language.
_EXTRA_FOR_EXTENSION = {
    ".vb": "vbnet",
    ".r": "r",
    ".sol": "solidity",
    ".erl": "erlang",
    ".hrl": "erlang",
    ".escript": "erlang",
    ".sql": "sql",
    ".tf": "terraform",
    ".tfvars": "terraform",
    ".hcl": "terraform",
    ".dm": "dm",
    ".dme": "dm",
    ".ml": "ocaml",
    ".mli": "ocaml",
    ".lisp": "commonlisp",
    ".cl": "commonlisp",
    ".lsp": "commonlisp",
    ".asd": "commonlisp",
    ".robot": "robot",
    ".resource": "robot",
}

# Substrings an extractor's error carries to classify why a dependency-backed
# file contributed nothing, used by the #1745 warning in extract(). A grammar
# that is present but fails to load (#2602) must not be reported as missing —
# the "install the extra" hint would be a no-op.
_DEP_MISSING_MARKER = "not installed"
_DEP_LOAD_FAILED_MARKER = "failed to load"


# Extensionless executables (CLI entry points like `devctl` or `manage`) carry
# their language in the shebang, not the suffix. detect.classify_file already
# routes them to the CODE path via _shebang_interpreter; _get_extractor must
# honor the same signal or these files are classified as code and then silently
# dropped by extraction. Only interpreters with a real extractor are mapped —
# detect's wider set (perl, fish, tcsh, Rscript) stays unmapped and skipped.
_SHEBANG_DISPATCH: dict[str, Any] = {
    "python": extract_python,
    "python2": extract_python,
    "python3": extract_python,
    "bash": extract_bash,
    "sh": extract_bash,
    "dash": extract_bash,
    "zsh": extract_bash,
    "ksh": extract_bash,
    "node": extract_js,
    "nodejs": extract_js,
    "ruby": extract_ruby,
    "lua": extract_lua,
    "php": extract_php,
    "julia": extract_julia,
    "Rscript": extract_r,
}


# ObjC-only directives. They are illegal in C and C++, so finding one in a `.h`
# file is a near-zero-false-positive signal that the header is Objective-C (and so
# belongs to extract_objc, not extract_c). `@property` is deliberately excluded: it
# doubles as a Doxygen comment command and ObjC properties only ever live inside an
# @interface/@protocol anyway, so the stronger directives already cover them.
#
# `#import` is included because an ObjC *bridging* header is often nothing but
# `#import "X.h"` lines with no @interface (#1556). Routed to extract_c it parses
# `#import` as a `preproc_call` (not `preproc_include`), so every import edge is
# dropped and the header is isolated. `#import` is an ObjC-only directive (illegal
# in C and C++), so this won't hijack genuine C/C++ headers, and extract_objc
# resolves quoted imports via _resolve_c_include_path.
# Bytes the header sniffers inspect. read_bytes()[:N] loads the whole file first,
# which is a full-file read and allocation per call (#4978).
_SNIFF_BYTES = 256 * 1024

_OBJC_HEADER_MARKERS = (b"@interface", b"@protocol", b"@implementation", b"@import", b"#import")


def _sniff_head(path: Path, head: bytes | None = None) -> bytes:
    """First _SNIFF_BYTES of ``path``, or ``head`` when the caller already read it."""
    if head is not None:
        return head
    try:
        with open(path, "rb") as fh:
            return fh.read(_SNIFF_BYTES)
    except OSError:
        return b""


def _is_objc_header(path: Path, head: bytes | None = None) -> bool:
    """Whether a `.h` file is Objective-C rather than C/C++ (#1475).

    `.h` is shared by C, C++, and ObjC; the suffix map routes it to extract_c,
    which silently drops every @interface/@protocol/@property/method (1 node, 0
    edges). Sniffing for an ObjC-only directive reroutes genuine ObjC headers to
    extract_objc while leaving every C/C++ header on its existing extractor.
    """
    data = _sniff_head(path, head)
    return any(marker in data for marker in _OBJC_HEADER_MARKERS)


# C++-only signals. None of these are valid in a plain C header, so finding one
# in a `.h` is a high-confidence signal the header is C++ (#1547). The C grammar
# has no class_specifier, so a `class Foo { ... };` header routed to extract_c
# loses the class and its method prototypes (a junk `foo_foo` node + a sourceless
# `class` stub); routing to extract_cpp recovers the real type. Kept CONSERVATIVE:
# a plain C header with none of these stays on extract_c. ObjC sniffing keeps
# priority (an ObjC header can legitimately contain `::`/`class` inside an inline
# C++ block when compiled as Objective-C++). `extern "C"` covers the common
# C-API header guarded by `#ifdef __cplusplus`: the C grammar rejects the
# linkage block and the whole header extracts zero symbols.
_CPP_HEADER_MARKERS = (
    b"class ", b"namespace ", b"template", b"::",
    b"public:", b"private:", b"protected:", b'extern "C"',
)


def _is_foundation_enum_header(head: bytes) -> bool:
    """Recognize headers containing only Foundation enum typedefs and directives."""
    # Splice continuations first so a macro definition or line comment cannot
    # expose a fake typedef. Leave mixed C headers with their existing parser.
    text = _objc_enum_text(head)
    text = re.sub(rb"^[ \t]*#[^\n]*", b"", text, flags=re.MULTILINE)
    wrapped = re.fullmatch(rb"\s*NS_ASSUME_NONNULL_BEGIN\b(.*)\bNS_ASSUME_NONNULL_END\s*", text, re.DOTALL)
    if wrapped:
        text = wrapped[1]
    text = _OBJC_ENUM_TRAILER_RE.sub(b"};", text)
    return re.fullmatch(
        rb"\s*(?:typedef\s+NS_(?:ENUM|OPTIONS|CLOSED_ENUM)\s*"
        rb"\(\s*\w+(?:\s+\w+)*\s*,\s*\w+\s*\)\s*\{[^{}]*\}\s*;\s*)+",
        text,
    ) is not None


def _is_objc_source(path: Path) -> bool:
    """Whether a `.m` file is Objective-C rather than MATLAB/Octave (#1702).

    `.m` is shared by Objective-C implementation files and MATLAB (also Octave).
    The suffix map routes `.m` to extract_objc unconditionally, which force-parses
    MATLAB through the Objective-C tree-sitter grammar and emits garbage nodes/edges
    (worse than skipping). A genuine ObjC `.m` always carries an ObjC directive
    (@implementation/@interface/@import/#import); MATLAB has none of them. Reuses
    the same marker set as the `.h` sniff. `.mm` is unambiguously Objective-C++ and
    is not sniffed.
    """
    return _is_objc_header(path)


def _is_cpp_header(path: Path, head: bytes | None = None) -> bool:
    """Whether a `.h` file is C++ rather than plain C (#1547).

    Mirrors `_is_objc_header`: sniffs for a C++-only token. Used only to reroute
    a `.h` from extract_c to extract_cpp when no ObjC marker is present (ObjC has
    priority). Conservative by construction — a plain C header matches nothing
    here and keeps its existing extract_c routing.
    """
    data = _sniff_head(path, head)
    return any(marker in data for marker in _CPP_HEADER_MARKERS)


def _get_extractor(path: Path, *, sniff_headers: bool = True) -> Any | None:
    """Return the correct extractor function for a file, or None if unsupported.

    ``sniff_headers=False`` answers the weaker question "does any extractor own
    this file" without reading it, for callers that only test for None (the #4978
    reconcile loop). It is NOT interchangeable with the default: a C++ header
    asked this way resolves to extract_c, which loses the class. Never use it to
    pick a grammar for an actual parse.
    """
    if path.name.lower().endswith(".blade.php"):
        return extract_blade
    # MCP config files (.mcp.json, claude_desktop_config.json, ...) are routed
    # by filename before generic .json dispatch so they get MCP-aware nodes
    # (servers, commands, packages, env vars) instead of opaque JSON keys.
    if is_mcp_config_path(path):
        return extract_mcp_config
    # Shopify theme templates, section groups and settings_schema.json (inside a
    # theme root) place sections; routed before generic .json so a `$schema` key
    # does not send them to the config walker.
    if is_shopify_theme_json_path(path):
        return extract_shopify_theme_json
    # Package manifests (apm.yml, pyproject.toml, go.mod, pom.xml) → a canonical
    # package node + depends_on edges, by filename before generic suffix dispatch
    # (#1377). apm.yml would otherwise be a .yml document handled by the LLM.
    if is_package_manifest_path(path):
        return extract_package_manifest
    # A project-declared remap (.graphifyrc `language.inc=php`, #2961) wins
    # over every sniff below: the user has said what the extension means in
    # this repo, so a remapped `.h`/`.m` also skips the C++/ObjC probes.
    remapped = effective_suffix(path)
    if remapped != path.suffix:
        return _DISPATCH.get(remapped) or _DISPATCH.get(remapped.lower())
    # `.h` is C/C++/ObjC-ambiguous; route Objective-C headers to extract_objc
    # (the suffix map sends `.h` to extract_c, which can't read @interface etc.).
    # ObjC sniffing has priority over the C++ sniff: an Objective-C++ header can
    # contain both `@interface` and inline C++ (`::`), and it must parse as ObjC.
    suffix = path.suffix
    if suffix not in _DISPATCH and suffix.lower() in _DISPATCH:
        suffix = suffix.lower()
    if suffix == ".h":
        if not sniff_headers:
            # Every .h dialect resolves to a non-None extractor, so a caller that
            # only asks "is it None" does not need to read the file (#4978).
            return _DISPATCH.get(".h")
        head = _sniff_head(path)
        if _is_objc_header(path, head):
            return extract_objc
        # Check the complete enum-only shape before the raw C++ markers,
        # which can also occur in prose inside a header comment.
        if b"NS_" in head and _is_foundation_enum_header(head):
            return extract_objc
        # A C++ class header routed to extract_c loses the class entirely (the C
        # grammar has no class_specifier). Reroute to extract_cpp (#1547).
        if _is_cpp_header(path, head):
            return extract_cpp
    # `.m` is Objective-C OR MATLAB. extract_objc unconditionally would force-parse
    # MATLAB through the ObjC grammar into garbage (#1702). Route to extract_objc
    # only when the file actually looks like Objective-C; otherwise leave it without
    # an extractor (surfaced by the no-AST-extractor warning, #1689) rather than
    # mis-parsed. `.mm` is unambiguously Objective-C++ and stays on extract_objc.
    if suffix == ".m" and not _is_objc_source(path):
        return None
    # Extensionless files: resolve by shebang, mirroring detect.classify_file.
    # Without this, detect labels e.g. `#!/usr/bin/env bash` CLIs as code but
    # extraction returns no extractor and the file silently contributes nothing.
    if not suffix:
        from graphify.detect import _shebang_interpreter
        interp = _shebang_interpreter(path)
        if interp is not None:
            return _SHEBANG_DISPATCH.get(interp)
    return _DISPATCH.get(suffix)


def _safe_extract_with_xaml_root(extractor, path: Path, root: Path) -> dict:
    # Publish the in-flight scan root on extractors.base (the correct import
    # direction) so root-dependent extractors — Markdown link resolution, the
    # XAML C# project clamp — can read it without reaching back into this module
    # (#3666). Despite the XAML-era name this wraps every extractor.
    #
    # One scan root per run, but this runs per FILE, and on Windows resolve() is
    # an nt._getfinalpathname walk every time: 1,804 resolves and 3.6 s of a
    # 168.6 s cold in-process extraction of grafana-slice. Same per-run memo as
    # the rest of extract(), so the answer is still recomputed once per run.
    previous_root = set_active_scan_root(_resolve_cached(root))
    try:
        return _safe_extract(extractor, path, scan_root=root)
    finally:
        set_active_scan_root(previous_root)


def _worker_init(language_overrides: dict[str, str]) -> None:
    """Pool initializer. Under ``spawn`` a worker re-imports the package and
    starts with no overrides; hand it the parent's so `_get_extractor` and the
    cache key agree across processes (#2961)."""
    set_language_overrides(language_overrides)


def _extract_single_file(
    args: tuple,
    *,
    refresh_astro_cache: bool = False,
    refresh_paths: "frozenset[str]" = frozenset(),
) -> tuple[int, dict]:
    """Worker function for parallel extraction. Runs in a subprocess.

    Must be at module level (not a closure) so it can be pickled by
    ProcessPoolExecutor.

    Args:
        args: (index, path_str, root_str, cache_location_str) tuple. ``root``
            anchors hash keys / node ids / the XAML boundary; ``cache_location``
            is where the cache dir is written, decoupled per #1774. A legacy
            3-tuple (no cache_location) is still accepted for back-compat.

    Returns:
        (index, result_dict) so results can be placed back in order.
    """
    if len(args) == 4:
        idx, path_str, root_str, cache_location_str = args
    else:  # legacy 3-tuple: location == anchor
        idx, path_str, root_str = args
        cache_location_str = root_str
    path = Path(path_str)
    root = Path(root_str)
    cache_location = Path(cache_location_str)
    _raise_recursion_limit()
    suffix = effective_suffix(path)
    bypass_cache = suffix in _JS_CACHE_BYPASS_SUFFIXES

    # Check cache first (avoid re-extraction)
    if (
        not bypass_cache
        and not (refresh_astro_cache and suffix == ".astro")
        and os.path.abspath(path_str) not in refresh_paths
    ):
        cached = load_cached(path, root, cache_root=cache_location, salt=cache_salt(path))
        if cached is not None:
            return idx, cached

    extractor = _get_extractor(path)
    if extractor is None:
        return idx, {"nodes": [], "edges": []}

    result = _safe_extract_with_xaml_root(extractor, path, root)
    # Never cache a zero-node result for an extractable file. Every supported
    # source produces at least a file node, so an empty node list is anomalous
    # (e.g. a transient batch/parallel hiccup). Caching it makes the empty
    # byte-stable across runs and silently blinds affected/explain to and
    # through the file (#1666); skipping the write lets a rerun self-heal.
    # An intentional decline or virtual workspace root (result.get("skipped"))
    # is cached so repeat runs do not re-extract and re-report it (#3910).
    if not bypass_cache and "error" not in result and (result.get("nodes") or result.get("skipped")):
        save_cached(path, result, root, cache_root=cache_location, salt=cache_salt(path))
    return idx, result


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


# Uncached source bytes that make one more extraction worker worth starting.
# Extraction runs at roughly 0.5-1 MB/s per core, and a worker costs a process
# start plus its own grammar loads (~0.4 s with spawn). Measured on 4 cores
# against requests/flask/click/jsoup/caddy/vuejs-core: at 0.5 MB per worker the
# whole run is as fast as one worker per core with spawn (worst +0.1 s) and at
# most 0.3 s slower with fork, while 0.75-1 MB costs up to 0.8 s.
_BYTES_PER_WORKER = 500_000


def _default_max_workers(uncached_work: list[tuple[int, Path]]) -> int:
    """Worker count for the extraction pool when the caller passed none.

    GRAPHIFY_MAX_WORKERS (``--max-workers`` sets it too) wins, bounded by the
    number of files, exactly as before. Otherwise start one worker per
    ``_BYTES_PER_WORKER`` of uncached source, capped at the CPU count. A big
    job still gets every core (the old cap of 8 cost a 32-thread box 4x,
    #792); a small one no longer starts a process per core that each load
    graphify and the grammars for under a second of work.
    """
    env_raw = os.environ.get("GRAPHIFY_MAX_WORKERS", "").strip()
    if env_raw:
        try:
            v = int(env_raw)
        except ValueError:
            v = 0
        if v > 0:
            return min(v, len(uncached_work))
    total_bytes = 0
    for _, path in uncached_work:
        try:
            total_bytes += os.path.getsize(path)
        except OSError:
            pass
    by_size = -(-total_bytes // _BYTES_PER_WORKER)  # ceil
    return max(1, min(os.cpu_count() or 4, len(uncached_work), by_size))


def _extract_parallel(
    uncached_work: list[tuple[int, Path]],
    per_file: list[dict | None],
    root: Path,
    max_workers: int | None,
    total_files: int,
    cache_location: Path | None = None,
    *,
    refresh_astro_cache: bool = False,
    refresh_paths: "frozenset[str]" = frozenset(),
) -> bool:
    """Extract uncached files in parallel using ProcessPoolExecutor.

    Returns True if the pool ran to completion. Returns False if the pool
    failed in a recoverable way (typically Windows-spawn without an
    ``if __name__ == "__main__"`` guard in the calling script, which causes
    BrokenProcessPool); the caller should fall back to sequential extraction.
    """
    import concurrent.futures

    if max_workers is None:
        max_workers = _default_max_workers(uncached_work)

    # Windows ProcessPoolExecutor hard-caps at 61 workers (CPython limitation
    # tied to WaitForMultipleObjects). Clamp here so every path — auto-compute,
    # GRAPHIFY_MAX_WORKERS, and --max-workers — stays valid on >61-core boxes
    # (issue #1298). Guard against 0 from an empty work list.
    if sys.platform == "win32":
        max_workers = min(max_workers, 61)
    max_workers = max(max_workers, 1)

    # A one-worker pool buys no parallelism: it still pays process spawn plus an
    # IPC round trip per file, and it is the one residual case where the parent's
    # rebuild watchdog (os._exit) can orphan a worker that is mid-task. The
    # Windows post-commit hook exports GRAPHIFY_MAX_WORKERS=1, so this is the
    # default there. Hand the work back so the caller extracts sequentially in
    # this process instead (#2173).
    if max_workers == 1:
        return False

    # root anchors hash keys / node ids / XAML boundary; cache_location is where
    # the cache dir is written (defaults to root when not decoupled) (#1774).
    root_str = str(root)
    cache_loc_str = str(cache_location if cache_location is not None else root)
    work_items = [(idx, str(path), root_str, cache_loc_str) for idx, path in uncached_work]
    extract_file: Callable[[tuple], tuple[int, dict]] = _extract_single_file
    if refresh_astro_cache or refresh_paths:
        from functools import partial
        extract_file = partial(
            _extract_single_file,
            refresh_astro_cache=refresh_astro_cache,
            refresh_paths=refresh_paths,
        )

    done_count = 0
    failed: list[int] = []  # positions into uncached_work whose future failed
    _PROGRESS_INTERVAL = 100
    try:
        with concurrent.futures.ProcessPoolExecutor(
            max_workers=max_workers,
            initializer=_worker_init,
            initargs=(get_language_overrides(),),
        ) as pool:
            futures = {
                pool.submit(extract_file, item): pos
                for pos, item in enumerate(work_items)
            }
            for future in concurrent.futures.as_completed(futures):
                try:
                    idx, result = future.result()
                    per_file[idx] = result
                except concurrent.futures.process.BrokenProcessPool:
                    # #2444: a pool that dies while results are being consumed
                    # raises BrokenProcessPool from every pending future. It
                    # must reach the pool-level handler below (which returns
                    # False so the caller falls back to sequential), not be
                    # swallowed here per-future — that left the remaining
                    # per_file slots empty and silently dropped the files.
                    raise
                except Exception as exc:
                    pos = futures[future]
                    print(
                        f"  warning: worker failed for {work_items[pos][1]}: {exc}",
                        file=sys.stderr, flush=True,
                    )
                    failed.append(pos)
                done_count += 1
                if (
                    total_files >= _PROGRESS_INTERVAL
                    and done_count % _PROGRESS_INTERVAL == 0
                ):
                    print(
                        f"  AST extraction: {done_count}/{len(uncached_work)} uncached files "
                        f"({done_count * 100 // len(uncached_work)}%) [{max_workers} workers]",
                        flush=True,
                    )
    except concurrent.futures.process.BrokenProcessPool:
        # On Windows (spawn start method) the worker subprocesses re-import the
        # caller's __main__. Inline invocations like `python -c "..."` have no
        # __main__ guard, so worker bootstrap raises and the pool dies before
        # any work completes. Fall back to in-process sequential extraction —
        # slower but correct.
        print(
            "  warning: parallel extraction failed (BrokenProcessPool); "
            "falling back to sequential. On Windows this usually means the "
            'caller is missing an `if __name__ == "__main__":` guard. Pass '
            "parallel=False to extract() to skip the pool entirely.",
            flush=True,
        )
        return False
    except OSError as exc:
        # The pool could not even start. On macOS, leaked POSIX semaphores
        # exhaust kern.posix.sem.max and sem_open fails with ENOSPC ("No space
        # left on device", disk nowhere near full). Sequential needs no pool.
        print(
            f"  warning: parallel extraction unavailable ({exc}); "
            "falling back to sequential.",
            flush=True,
        )
        return False
    if failed:
        # #2445: retry per-future failures once, in-process, instead of leaving
        # their per_file slots None (which the defensive fill downstream turned
        # into well-formed empties — silent data loss). This is bounded, not a
        # loop: _extract_sequential goes through _safe_extract, which converts
        # a second failure into an error-carrying result.
        _extract_sequential(
            [uncached_work[pos] for pos in failed],
            per_file, root, total_files, cache_location,
        )
    if total_files >= _PROGRESS_INTERVAL:
        # Report the same denominator the intermediate lines used (uncached files
        # actually processed this run), not total_files — switching to the full
        # corpus made the count jump upward at the end (cached hits + files with no
        # extractor never entered uncached_work), which read as inconsistent (#1693).
        _done = len(uncached_work)
        print(
            f"  AST extraction: {_done}/{_done} uncached files (100%) [{max_workers} workers]",
            flush=True,
        )
    return True


def _extract_sequential(
    uncached_work: list[tuple[int, Path]],
    per_file: list[dict | None],
    root: Path,
    total_files: int,
    cache_location: Path | None = None,
) -> None:
    """Extract uncached files sequentially (fallback for small batches)."""
    _PROGRESS_INTERVAL = 100
    for work_idx, (idx, path) in enumerate(uncached_work):
        if (
            total_files >= _PROGRESS_INTERVAL
            and work_idx % _PROGRESS_INTERVAL == 0
            and work_idx > 0
        ):
            print(
                f"  AST extraction: {work_idx}/{len(uncached_work)} uncached files ({work_idx * 100 // len(uncached_work)}%)",
                flush=True,
            )
        extractor = _get_extractor(path)
        if extractor is None:
            per_file[idx] = {"nodes": [], "edges": []}
            continue
        bypass_cache = effective_suffix(path) in _JS_CACHE_BYPASS_SUFFIXES
        # XAML boundary anchors on `root` (the corpus), not the cache location.
        result = _safe_extract_with_xaml_root(extractor, path, root)
        # See _extract_single_file: don't cache an anomalous zero-node result (#1666),
        # but cache intentional declines/virtual manifests carrying `skipped` (#3910).
        if not bypass_cache and "error" not in result and (result.get("nodes") or result.get("skipped")):
            save_cached(path, result, root, cache_root=cache_location, salt=cache_salt(path))
        per_file[idx] = result
    if total_files >= _PROGRESS_INTERVAL:
        # Consistent denominator with the intermediate lines (#1693).
        _done = len(uncached_work)
        print(f"  AST extraction: {_done}/{_done} uncached files (100%)", flush=True)


_PARALLEL_THRESHOLD = 20


def _with_resolution_context(all_nodes: list[dict], context: list[dict] | None) -> list[dict]:
    """Fresh nodes plus the unchanged corpus's, as a full build would see them.

    A fresh node wins on an id collision, except a sourceless stub: `alloc.Manager`
    in an edited file mints the stub `alloc_manager`, the id of `Manager` declared
    in the unchanged `alloc/manager.go`. A full build sees both, so the context
    definition is kept next to the stub rather than hidden by it.
    """
    if not context:
        return all_nodes
    defined = {n["id"] for n in all_nodes if n.get("source_file")}
    return all_nodes + [n for n in context if n.get("id") and n["id"] not in defined]


# Languages where constructing an object (`new Foo()`, `Foo()`, `Foo.new`) is
# extracted as a `calls` edge onto the class node, and where moving that edge
# onto the class's explicit constructor (the Java rule, #1373) makes "who calls
# this constructor" answerable and lets a call-chain reach what the constructor
# body itself calls. Keyed by source-file suffix -> the constructor method's
# bare name. Java and C# resolve a construction to the constructor in their own
# passes (and C# deliberately keeps the class edge beside it), so they carry no
# bare class-target construction edge for this pass and are excluded here.
_CONSTRUCTION_CTOR_NAME_BY_SUFFIX = {
    ".py": "__init__", ".pyi": "__init__",
    ".js": "constructor", ".jsx": "constructor",
    ".mjs": "constructor", ".cjs": "constructor",
    ".ts": "constructor", ".tsx": "constructor",
    ".mts": "constructor", ".cts": "constructor",
    ".php": "__construct", ".phtml": "__construct",
    ".rb": "initialize", ".rake": "initialize",
}


def _redirect_construction_calls_to_constructors(
    all_nodes: list[dict], all_edges: list[dict],
    context_nodes: list[dict] | None = None,
    context_edges: list[dict] | None = None,
) -> None:
    """Move a construction `calls` edge from the class onto its constructor.

    In Python/JS/TS/PHP/Ruby a `new Foo()` / `Foo()` / `Foo.new` is extracted as
    a `calls` edge onto the class node ``Foo``. When ``Foo`` declares an explicit
    constructor (``__init__``, ``constructor``, ``__construct``, ``initialize``),
    the call actually runs that constructor, so the edge is retargeted onto it:
    the constructor's callers become discoverable and a call-chain can reach what
    the constructor itself calls. A class with no written constructor keeps the
    class edge (there is nothing to move it to). Mirrors the Java rule (#1373);
    Java/C# are handled in their own passes and carry no edge for this one.

    ``context_nodes``/``context_edges`` are the saved graph of files left
    unchanged by an incremental rebuild. The class and its `method` edge can sit
    there while only the caller's file is re-extracted, so the class -> ctor map
    is built from the context too; without it an incremental rebuild would leave
    the class edge that a full rebuild moves, and the two would disagree (#3989
    neighbourhood: incremental must match full).
    """
    by_id = {n["id"]: n for n in (*all_nodes, *(context_nodes or [])) if n.get("id")}

    # class node id -> its constructor method node id, built from the structural
    # `method` edge (class -> `.<ctor>()`). Scoped to the languages above by the
    # class node's effective suffix, including project language overrides.
    ctor_of_class: dict[str, str] = {}
    for e in (*all_edges, *(context_edges or [])):
        if e.get("relation") != "method":
            continue
        cls = by_id.get(e.get("source"))
        method = by_id.get(e.get("target"))
        if cls is None or method is None:
            continue
        # JS/TS static constructor() is called via Box.constructor(), never new Box().
        if method.get("_ts_static_method"):
            continue
        sf = cls.get("source_file")
        if not sf:
            continue
        ctor_name = _CONSTRUCTION_CTOR_NAME_BY_SUFFIX.get(effective_suffix(str(sf)).lower())
        if ctor_name and method.get("label") == f".{ctor_name}()":
            ctor_of_class[e["source"]] = e["target"]
        elif ctor_name == "__construct":
            # PHP also accepts mixed ASCII case. Keep the original node label.
            label = method.get("label")
            if isinstance(label, str) and label.isascii() and label.lower() == ".__construct()":
                ctor_of_class[e["source"]] = e["target"]

    if not ctor_of_class:
        return

    # The graph builder folds distinct sites into also_seen. Only collapse
    # copies of the same site here, including explicit constructor calls.
    def site(edge: dict, target: str) -> tuple:
        return (edge["source"], target, edge.get("source_file"), edge.get("source_location"))

    existing_calls = {
        site(e, e["target"]) for e in all_edges if e.get("relation") == "calls"
    }
    dropped: list[int] = []
    for i, e in enumerate(all_edges):
        if e.get("relation") != "calls":
            continue
        ctor = ctor_of_class.get(e.get("target"))
        if ctor is None or ctor == e.get("source"):
            # No explicit constructor to move onto, or the move would make the
            # constructor call itself (a self-loop); leave the class edge as is.
            continue
        key = site(e, ctor)
        if key in existing_calls:
            dropped.append(i)
            continue
        e["target"] = ctor
        existing_calls.add(key)
    for i in reversed(dropped):
        del all_edges[i]


def extract(
    paths: list[Path],
    cache_root: Path | None = None,
    *,
    root: Path | None = None,
    parallel: bool = True,
    max_workers: int | None = None,
    resolution_context_nodes: list[dict] | None = None,
    resolution_context_edges: list[dict] | None = None,
    release_parse_memo: bool = False,
    refresh_astro_cache: bool = False,
    refresh_paths: "Iterable[Path] | None" = None,
    resolution_context_stub_ids: "Iterable[str] | None" = None,
) -> dict:
    """Extract AST nodes and edges from a list of code files.

    Two-pass process:
    1. Per-file structural extraction (classes, functions, imports)
    2. Cross-file import resolution: turns file-level imports into
       class-level INFERRED edges (DigestAuth --uses--> Response)

    Args:
        paths: files to extract from
        root: explicit anchor for source_file relativization, node ids, and
            symbol resolution. Pass the SCAN root whenever the cache lives
            somewhere else (`--out`); without it the anchor falls back to
            cache_root and every scanned file reads as out-of-root (#1941).
        cache_root: explicit root for graphify-out/cache/ (overrides the
            inferred common path prefix). Pass Path('.') when running on a
            subdirectory so the cache stays at ./graphify-out/cache/.
            Anchors ids/source_file only as a fallback when `root` is unset.
        parallel: if True and there are >= _PARALLEL_THRESHOLD uncached files,
            use ProcessPoolExecutor for multi-core extraction.
        max_workers: max subprocess count. Defaults to GRAPHIFY_MAX_WORKERS
            if set, else one worker per _BYTES_PER_WORKER of uncached source
            up to cpu_count; always bounded by len(uncached_work).
        resolution_context_nodes: read-only AST nodes from files that are NOT
            being extracted this run (an incremental rebuild's unchanged
            corpus, #2406). They extend the cross-file resolution indexes —
            the shared direct-call pass's label/file indexes, the
            indirect_call callable guard (via the persisted `_callable` /
            `_callable_class` markers, #2438), and the member-call resolvers
            run by `run_language_resolvers` (#2437) — so a changed caller can
            still bind `foo()`, `obj.method()`, or `submit(handler)` to an
            unchanged callee. JS/TS resolution may read unchanged modules for
            export facts. Context nodes are never mutated or returned. Raw calls
            come only from `paths`, so emitted edges are owned by re-extracted files.
        resolution_context_edges: structural resolver edges from the same
            unchanged corpus (#2437). These map receiver types to their methods
            and preserve inheritance evidence for language-specific resolvers.
            Read-only, same contract as
            resolution_context_nodes: they widen the resolvers' view but only
            fresh results are appended to the returned nodes/edges.
        release_parse_memo: no effect; kept so existing callers still work.
            Python resolution no longer memoizes parsed trees, so there is
            nothing to release.
        refresh_astro_cache: reparse Astro files after a JS/TS resolver input
            changes. Fresh results replace the ordinary per-file AST cache.
        refresh_paths: files to parse even on an AST cache hit. An incremental
            run passes the unchanged files it re-extracts because a neighbour
            changed: a cache entry is keyed on the file's own content, so a hit
            would replay how its imports resolved before that change (an import
            of a module added since stays on its placeholder). Fresh results
            replace the cached ones.
        resolution_context_stub_ids: bare ids of sourceless stubs that a file
            NOT being extracted this run holds salted with its path (a type
            two files reference, `a_swift_int` / `b_swift_int`). A stub of the
            same id from `paths` is salted too, as it would be had both files
            been extracted together.
    """
    paths = [Path(p) for p in paths]
    _refresh = frozenset(os.path.abspath(p) for p in (refresh_paths or ()))
    if resolution_context_nodes:
        # Persisted C# method labels carry their owner (#4883); the resolvers
        # match the bare `.Name()` form a fresh extraction produces.
        resolution_context_nodes = bare_csharp_method_labels_in_nodes(resolution_context_nodes)
    anchor_root = Path(root) if root is not None else None
    _check_tree_sitter_version()
    _raise_recursion_limit()
    # Workspace package manifests/globs can change during watch or repeated extraction.
    _WORKSPACE_PACKAGE_CACHE.clear()
    # tsconfig/jsconfig compilerOptions are the same kind of state: keyed by
    # config path with no mtime component, so an edit to `paths` or `baseUrl`
    # was never observed again for the life of the process. `graphify watch`
    # and the MCP server both call extract() repeatedly in one process, so
    # every rebuild after the edit kept resolving through the stale alias map.
    # Clearing per run, not per file, leaves within-run caching intact.
    _TSCONFIG_ALIAS_CACHE.clear()
    _TSCONFIG_BASEURL_CACHE.clear()
    _PACKAGE_IMPORTS_CACHE.clear()
    # Directory-keyed probes: nearest tsconfig/jsconfig, nearest
    # workspace root, nearest go.mod. Each is a pure function of the directory
    # and the tree within a run, so clearing per run keeps watch/MCP honest
    # while collapsing the per-file ancestor walks to one per directory.
    _JS_CONFIG_DIR_CACHE.clear()
    _WORKSPACE_ROOT_DIR_CACHE.clear()
    _GO_MODULE_DIR_CACHE.clear()
    _XAML_CSHARP_CLASS_CACHE.clear()
    _MD_LINK_INDEX_CACHE.clear()
    _SCAN_ROOT_NAMESPACE_CACHE.clear()
    # Path-resolution memoization (#3500) is keyed by path (plus the cwd for a
    # relative path) with no mtime component, so — like the alias caches above —
    # a symlink repoint or a path that starts/stops existing between rebuilds in
    # a long-lived `graphify watch` / MCP process would otherwise replay a stale
    # result. Clear per run.
    _cached_realpath.cache_clear()
    _cached_source_key.cache_clear()

    # Infer a common root for cache keys (use first diverging segment, not sum of all matches)
    try:
        if not paths:
            root = Path(".")
        elif len(paths) == 1:
            root = paths[0].parent
        else:
            min_parts = min(len(p.parts) for p in paths)
            common_len = 0
            for i in range(min_parts):
                if len({p.parts[i] for p in paths}) == 1:
                    common_len += 1
                else:
                    break
            root = Path(*paths[0].parts[:common_len]) if common_len else Path(".")
    except Exception:
        root = Path(".")
    # An explicit anchor wins. cache_root is only a fallback anchor: it happens to
    # equal the scan root for the no---out CLI path and for watch, but with --out it
    # is the OUTPUT dir, and letting it anchor made every scanned file "out-of-root"
    # -> _portable_out_of_root_sf() -> bare basename for the whole corpus (#1941).
    if anchor_root is not None:
        root = anchor_root
    elif cache_root is not None:
        root = cache_root
    walked_root = Path(os.path.abspath(root))
    root = root.resolve()
    if resolution_context_nodes:
        expanded = _cpp_reconciliation_paths(paths, resolution_context_nodes, root)
        if len(expanded) != len(paths):
            paths = expanded
            refreshed = {_cpp_source_key(p, root) for p in paths}
            resolution_context_nodes = [n for n in resolution_context_nodes
                                        if _cpp_source_key(n.get("source_file", ""), root) not in refreshed]
            resolution_context_edges = [e for e in resolution_context_edges or []
                                        if _cpp_source_key(e.get("source_file", ""), root) not in refreshed]
    python_scan_paths = list(paths)
    for context_node in resolution_context_nodes or []:
        source_file = context_node.get("source_file")
        if not source_file or Path(source_file).suffix.lower() != ".py":
            continue
        context_path = Path(source_file)
        if not context_path.is_absolute():
            context_path = root / context_path
        if context_path.is_file():
            python_scan_paths.append(context_path)
    python_module_alias_files, scan_root_aliases = _python_absolute_import_alias_files(
        python_scan_paths, root
    )
    ambiguous_python_modules = {
        module_id
        for module_id, module_paths in python_module_alias_files.items()
        if len(module_paths) > 1 and module_id not in scan_root_aliases
    }

    # Project-level extension->language declarations (#2961). detect() has
    # usually activated them for this root already; a direct library caller
    # (the skill runbook, the MCP server, the issue's own repro) gets them here.
    _overrides = activate_language_overrides(root)
    if _overrides:
        print(
            "  language overrides (.graphifyrc): "
            + ", ".join(f"{k} -> {v}" for k, v in sorted(_overrides.items())),
            flush=True,
        )

    # #1774: the cache is an OUTPUT, so when no explicit cache_root is given it is
    # written under the current working directory — never `root` (the inferred
    # common parent of the inputs), which would drop graphify-out/ inside a
    # read-only or foreign corpus. `root` still anchors the content-hash keys,
    # node ids, symbol resolution, and the XAML project-scan boundary; only the
    # cache directory's location diverges from it.
    cache_location = (cache_root if cache_root is not None else Path(".")).resolve()
    total = len(paths)

    # Phase 1: separate cached hits from uncached work
    per_file: list[dict | None] = [None] * total
    uncached_work: list[tuple[int, Path]] = []
    cache_hits = 0
    no_extractor = 0

    for i, path in enumerate(paths):
        if _get_extractor(path) is None:
            per_file[i] = {"nodes": [], "edges": []}
            no_extractor += 1
            continue
        suffix = effective_suffix(path)
        if (
            suffix not in _JS_CACHE_BYPASS_SUFFIXES
            and not (refresh_astro_cache and suffix == ".astro")
            and os.path.abspath(path) not in _refresh
        ):
            cached = load_cached(path, root, cache_root=cache_location, salt=cache_salt(path))
            if cached is not None:
                per_file[i] = cached
                cache_hits += 1
                continue
        uncached_work.append((i, path))

    # Report the hit rate against the file TOTAL. The "(100%)" on the progress
    # lines below counts progress through the uncached work, and reads as a
    # cache-hit rate, which it is not (#4740).
    if total:
        print(
            f"  AST cache: {cache_hits}/{total} files served from cache "
            f"({cache_hits * 100 // total}%); {len(uncached_work)} to extract"
            + (f"; {no_extractor} without an extractor" if no_extractor else ""),
            flush=True,
        )

    # Phase 2: extract uncached files (parallel or sequential)
    if uncached_work:
        # Skip the pool up front when spawn workers could not re-import our
        # __main__ (stdin's `<stdin>`) — otherwise every worker dies on bootstrap and
        # the run is a wall of BrokenProcessPool tracebacks before falling back to
        # the same sequential path anyway. This is exactly what SKILL.md's stdin
        # invocation triggers on Windows (#3669).
        if (
            parallel
            and len(uncached_work) >= _PARALLEL_THRESHOLD
            and _spawn_cannot_reimport_main()
        ):
            print(
                "  note: running AST extraction sequentially — a parallel pool "
                "needs an importable __main__ to relaunch workers, which a stdin "
                "(`… | python -`) invocation does not have. "
                "Write the step to a .py file (or pass parallel=False) to silence "
                "this.",
                file=sys.stderr,
                flush=True,
            )
            parallel = False
        ran_parallel = False
        if parallel and len(uncached_work) >= _PARALLEL_THRESHOLD:
            refresh_options: dict = {"refresh_astro_cache": True} if refresh_astro_cache else {}
            if _refresh:
                refresh_options["refresh_paths"] = _refresh
            ran_parallel = _extract_parallel(
                uncached_work, per_file, root, max_workers, total, cache_location, **refresh_options
            )
        if not ran_parallel:
            # #2444: only re-extract what the pool didn't finish. A pool that
            # breaks mid-run has already filled some per_file slots; redoing
            # the whole batch would throw that work away.
            _extract_sequential(
                [(i, p) for (i, p) in uncached_work if per_file[i] is None],
                per_file, root, total, cache_location,
            )

    # Fill any remaining None slots. With the #2444/#2445 handling above this
    # is unreachable; the error marker keeps any regression loud (and out of
    # the caches/#1666 paths) instead of letting a dropped file masquerade as
    # a legitimately-empty one.
    for i in range(total):
        if per_file[i] is None:
            per_file[i] = {
                "nodes": [], "edges": [],
                "error": "internal: no extraction result produced",
            }

    # #1666: surface any source file an extractor accepted but that produced zero
    # nodes (not even a file node). Such a file is silently absent from the graph,
    # so affected/explain are blind to and through it with no other signal.
    _empty_sources: list[str] = []
    for i, _p in enumerate(paths):
        _res = per_file[i] or {}
        if _res.get("nodes") or _res.get("error") or _res.get("skipped"):
            continue
        if _get_extractor(_p) is not None:
            _empty_sources.append(str(_p))
    if _empty_sources:
        _shown = ", ".join(Path(x).name for x in _empty_sources[:5])
        _more = f" (+{len(_empty_sources) - 5} more)" if len(_empty_sources) > 5 else ""
        print(
            f"  warning: {len(_empty_sources)} source file(s) produced zero nodes and "
            f"are absent from the graph: {_shown}{_more}. A re-run will retry them "
            f"(empties are no longer cached); if it persists, please report the "
            f"file(s) (#1666).",
            file=sys.stderr, flush=True,
        )

    # #2543: collect sources that must NOT be stamped as up-to-date in the
    # incremental manifest. Two cases:
    #   - extractor returned an error (missing optional extra, parse failure, …)
    #   - extractor exists but produced zero nodes (#1666 empty-source set)
    # The CLI drops these from the stamped file set and clears any prior
    # hashes so the next run retries them after the user installs the extra
    # (or the transient failure self-heals) without deleting graphify-out/.
    _failed_sources: list[str] = []
    _failed_seen: set[str] = set()
    # A file the extractor declined by design is stamped (not a failure) yet has
    # zero nodes in the graph, which is exactly the shape the #2543 heal re-queues
    # forever (#2879 fixed only the failed-source path). Record them so the
    # manifest can mark the emptiness intentional and the heal can leave them be.
    _skipped_sources: list[str] = []
    _skipped_seen: set[str] = set()
    for i, _p in enumerate(paths):
        _res = per_file[i] or {}
        _key = str(_p)
        if _res.get("error"):
            if _key not in _failed_seen:
                _failed_sources.append(_key)
                _failed_seen.add(_key)
            # Do not let a failed producer's partial payload overwrite saved
            # definitions later when the successful files are merged.
            per_file[i] = {"nodes": [], "edges": [], "error": _res["error"]}
            continue
        if _res.get("skipped"):
            # The extractor declined this file by design (data JSON, #1224), so
            # zero nodes is the intended outcome rather than a failure. Marking
            # it failed keeps it out of the incremental manifest and re-queues
            # it on every subsequent run, forever (#2879).
            if _key not in _skipped_seen:
                _skipped_sources.append(_key)
                _skipped_seen.add(_key)
            continue
        if (not _res.get("nodes")) and _get_extractor(_p) is not None:
            if _key not in _failed_seen:
                _failed_sources.append(_key)
                _failed_seen.add(_key)

    # #1689: a file counted as code (extension in CODE_EXTENSIONS) but with no AST
    # extractor wired up (e.g. .ets — there is no ArkTS dispatch) silently
    # contributes zero nodes. The #1666 warning above deliberately skips these (it
    # only fires when an extractor exists), so surface them explicitly, grouped by
    # extension, rather than reporting success as if the language were mapped.
    from graphify.detect import CODE_EXTENSIONS as _CODE_EXTS
    _no_extractor: dict[str, int] = {}
    for _p in paths:
        _ext = effective_suffix(_p).lower()
        if _ext in _CODE_EXTS and _get_extractor(_p) is None:
            _no_extractor[_ext] = _no_extractor.get(_ext, 0) + 1
    if _no_extractor:
        _by_count = ", ".join(
            f"{ext} ({n})" for ext, n in sorted(_no_extractor.items(), key=lambda kv: (-kv[1], kv[0]))
        )
        _tot = sum(_no_extractor.values())
        print(
            f"  warning: {_tot} file(s) are classified as code but graphify has no AST "
            f"extractor for their language, so they contributed nothing to the graph: "
            f"{_by_count}. Please open an issue to request support for these (#1689).",
            file=sys.stderr, flush=True,
        )

    # #1745: an extractor IS wired up for these files but bailed out because its
    # dependency is missing (e.g. .sql needs tree-sitter-sql from the [sql]
    # extra). Neither warning above fires — #1666 skips results that carry an
    # error, #1689 only covers files with no extractor — so the graph builds
    # "successfully" while every such file silently contributes nothing.
    # Surface them grouped by extension, naming the extra that provides the
    # dependency when there is one.
    _missing_dep_count: dict[str, int] = {}
    _missing_dep_error: dict[str, str] = {}
    for i, _p in enumerate(paths):
        _err = (per_file[i] or {}).get("error") or ""
        if _DEP_MISSING_MARKER in _err or _DEP_LOAD_FAILED_MARKER in _err:
            _ext = effective_suffix(_p).lower()
            _missing_dep_count[_ext] = _missing_dep_count.get(_ext, 0) + 1
            _missing_dep_error.setdefault(_ext, _err)
    for _ext, _n in sorted(_missing_dep_count.items(), key=lambda kv: (-kv[1], kv[0])):
        _extra = _EXTRA_FOR_EXTENSION.get(_ext)
        _err_text = _missing_dep_error[_ext]
        if _extra and _DEP_MISSING_MARKER in _err_text:
            # Genuinely absent optional extra — point the user at the install.
            _reason = _err_text.split(". ")[0]
            _hint = f' Install it with: pip install "graphifyy[{_extra}]"'
            _cause = "a dependency is missing"
        else:
            # Either no known extra, or the grammar is present but failed to
            # load (#2602): surface the real error and never suggest reinstall.
            _reason = _err_text
            _hint = ""
            _cause = ("a dependency is missing" if _DEP_MISSING_MARKER in _err_text
                      else "a dependency failed to load")
        print(
            f"  warning: {_n} {_ext} file(s) contributed nothing to the graph "
            f"because {_cause}: {_reason}.{_hint} (#1745)",
            file=sys.stderr, flush=True,
        )

    # #2551: a file the parser ACCEPTED but only with ERROR recovery (e.g. the
    # Kotlin grammar rejecting one-line `class C { val x }` bodies, or Luau
    # syntax the Lua grammar can't parse, #2520) extracts partially — sometimes
    # to nothing but the file node — with no other signal. Neither warning
    # above fires (nodes exist, no error marker), so surface it explicitly,
    # naming the error region's line so the user can find the construct.
    _syntax_error_files: list[tuple[str, int | None]] = []
    for i, _p in enumerate(paths):
        _res = per_file[i] or {}
        _pe = _res.get("parse_errors")
        if not _pe:
            continue
        # #2610/#2599: gate the #2551 warning on plausible symbol loss.
        # tree-sitter-typescript sets has_error on tiny fully-recovered errors
        # (a `&` in a JSX string attr; a semicolon-less `in_*` interface
        # member) that extract completely — stay silent. Warn only when
        # nothing beyond the file node extracted, or an ERROR region
        # dissolved multiple lines (the genuine #2551 Kotlin one-line-body /
        # #2520 Luau case). `multiline_error` is absent from pre-fix cached
        # results, so those fall back to the file-node-only arm.
        if len(_res.get("nodes", [])) <= 1 or _pe.get("multiline_error"):
            try:
                _rel = os.path.relpath(str(_p), str(root)).replace("\\", "/")
            except ValueError:
                # Included files may live on another Windows drive. A display
                # warning must not discard the graph recovered by the parser.
                _rel = _p.as_posix()
            # Symbols recovered from the file, excluding its own file node. This
            # is what separates the two cases the warning otherwise blurs: a file
            # that contributed nothing but its file node is a total loss, while
            # one that yielded most of its symbols and lost an ERROR region is
            # partial. "May be partially extracted" rendered both identically.
            _kept = max(len(_res.get("nodes", [])) - 1, 0)
            _line = _pe.get("lossy_error_line") or _pe.get("first_error_line")
            _syntax_error_files.append((_rel, _line, _kept))
            # Fork addition (kayb28/graphify-fork): persist the same record on
            # the file node, so it survives into graph.json. The stderr warning
            # below is transient — once the build scrolls away, every query
            # surface presents the incomplete map as if it were whole. The
            # file node is the one whose label is the file's basename and
            # whose source_file names this file (absolute or root-relative).
            for _n in _res.get("nodes", []):
                _sf = str(_n.get("source_file") or "").replace("\\", "/")
                if _n.get("label") != Path(_rel).name:
                    continue
                if _sf == _rel or _sf.endswith("/" + _rel):
                    _n["partial_extraction"] = {
                        "error_line": _line,
                        "symbols_extracted": _kept,
                    }
    if _syntax_error_files:
        def _describe_syntax_error(rel: str, line: "int | None", kept: int) -> str:
            _where = f"error region at line {line}" if line else "syntax error"
            _got = "no symbols extracted" if kept == 0 else f"{kept} symbol(s) extracted"
            return f"{rel} ({_where}, {_got})"

        _shown = ", ".join(
            _describe_syntax_error(*f) for f in _syntax_error_files[:5]
        )
        _more = (
            f" (+{len(_syntax_error_files) - 5} more)"
            if len(_syntax_error_files) > 5 else ""
        )
        # No issue reference here. This message used to end in "(#2551)" for
        # EVERY language, and #2551 is closed and Kotlin-specific ("bundled
        # grammar rejects one-line type bodies"). It was the only lead the
        # message offered, so a reader following it landed on a resolved problem
        # in another language and concluded their own was already tracked
        # (#2788). The file, the line and the symbol count are the actionable
        # part; a single hardcoded number cannot be right for every grammar.
        print(
            f"  warning: {len(_syntax_error_files)} file(s) had syntax errors and "
            f"may be partially extracted: {_shown}{_more}",
            file=sys.stderr, flush=True,
        )

    # #3946: a code file that parses CLEANLY (no parse_errors — distinct from
    # the #2551/#2599 case just above, where _syntax_error_files already
    # explains the loss) but yields NOTHING beyond its own bare file node often
    # is a plain data literal the AST extractor has nothing to model
    # (`const BANK = [...]`). It silently entered the graph as a bare,
    # zero-edge node, indistinguishable from a legitimately symbol-free file.
    #
    # Scope this to EXACTLY one node (the unconditional file node, engine.py):
    # - `== 1`, not `<= 1`, so the 0-node domain stays owned by #1666 (zero
    #   nodes / retry) and is not double-reported with contradictory advice;
    # - skip `skipped` (#1224/#2879 intentional data declines, like #1666) and
    #   no-extractor files (#1689 already reports those as unsupported code);
    # - skip empty/whitespace-only files (an empty `__init__.py`, `py.typed`)
    #   — there is nothing to model, so the warning would be pure noise.
    # The message stays neutral ("no symbols"): a def-less script or thin
    # module is symbol-less *code*, not necessarily data.
    _symbolless_files: list[tuple[str, int]] = []
    for i, _p in enumerate(paths):
        _res = per_file[i] or {}
        if _res.get("parse_errors") or _res.get("error") or _res.get("skipped"):
            continue
        if _get_extractor(_p) is None:
            continue
        if len(_res.get("nodes", [])) != 1:
            continue
        try:
            _size = _p.stat().st_size
            if not _p.read_text(encoding="utf-8", errors="ignore").strip():
                continue  # empty / whitespace-only: nothing to model, no signal
        except OSError:
            _size = 0
        try:
            _display_path = os.path.relpath(str(_p), str(root)).replace("\\", "/")
        except ValueError:
            _display_path = _p.as_posix()
        _symbolless_files.append((_display_path, _size))
    if _symbolless_files:
        _total_bytes = sum(size for _, size in _symbolless_files)
        _total_mb = _total_bytes / (1024 * 1024)
        _shown_sl = ", ".join(rel for rel, _ in _symbolless_files[:5])
        _more_sl = (
            f" (+{len(_symbolless_files) - 5} more)"
            if len(_symbolless_files) > 5 else ""
        )
        print(
            f"  warning: {len(_symbolless_files)} code file(s) yielded no symbols "
            f"({_total_mb:.2f} MB) — a data file, or source this extractor models "
            f"no symbols for: {_shown_sl}{_more_sl}",
            file=sys.stderr, flush=True,
        )

    for path, result in zip(paths, per_file):
        if path.suffix in (".tf", ".tfvars", ".hcl"):
            prepare_terraform(result, path, root)

    all_nodes: list[dict] = []
    all_edges: list[dict] = []
    all_raw_calls: list[dict] = []
    for result in per_file:
        all_nodes.extend(result.get("nodes", []))
        all_edges.extend(result.get("edges", []))
        all_raw_calls.extend(result.get("raw_calls", []))
    # Newly introduced pairs have no persisted proof group yet. Reparse only
    # exact-identity candidates from the caller's permitted unchanged corpus.
    cpp_names = {n.get("_cpp_qualified") for n in all_nodes
                 if n.get("_cpp_class_kind") in {"forward", "definition"}}
    member_files: dict[str, set[str]] = {}
    for node in all_nodes:
        if node.get("_cpp_member_records"):
            member_files.setdefault(node.get("_cpp_qualified", ""), set()).add(
                _cpp_source_key(node.get("source_file", ""), root))
    includes = _cpp_exact_includes([*all_nodes, *(resolution_context_nodes or [])],
                                  [*all_edges, *(resolution_context_edges or [])], root) if member_files else {}
    present = {_cpp_source_key(p, root) for p in paths}
    candidates = {_cpp_source_key(n.get("source_file", ""), root)
                  for n in resolution_context_nodes or []
                  if n.get("_cpp_class_kind") in {"forward", "definition"}
                  and n.get("_cpp_qualified") in cpp_names}
    for node in resolution_context_nodes or []:
        if node.get("_cpp_member_records"):
            candidate = _cpp_source_key(node.get("source_file", ""), root)
            if any(_cpp_include_path(includes, source, candidate) or _cpp_include_path(includes, candidate, source)
                   for source in member_files.get(node.get("_cpp_qualified", ""), ())):
                candidates.add(candidate)
    additions = [root / sf for sf in sorted(candidates - present - {""}) if (root / sf).is_file()]
    if additions:
        expanded = _cpp_reconciliation_paths(paths + additions, resolution_context_nodes or [], root)
        refreshed = {_cpp_source_key(p, root) for p in expanded}
        return extract(
            expanded, cache_root=cache_root, root=root, parallel=parallel,
            max_workers=max_workers,
            resolution_context_nodes=[n for n in resolution_context_nodes or []
                                      if _cpp_source_key(n.get("source_file", ""), root) not in refreshed],
            resolution_context_edges=[e for e in resolution_context_edges or []
                                      if _cpp_source_key(e.get("source_file", ""), root) not in refreshed],
            release_parse_memo=release_parse_memo,
            resolution_context_stub_ids=resolution_context_stub_ids,
        )
    # Function / method / class def ids for the cross-file indirect_call callable
    # guard. Built from the `_callable` node marker AFTER the id-remap / disambiguation
    # passes below (which rewrite node ids), so it can never go stale — see the
    # marker set in the per-file extractor. Populated just before the pass that uses it.
    callable_nids: set[str] = set()

    _suppress_ambiguous_python_imports(
        all_edges, all_nodes, all_raw_calls, ambiguous_python_modules,
        python_module_alias_files, root,
    )
    python_unresolved_imports = _augment_symbol_resolution_edges(
        paths, all_nodes, all_edges, root,
        ambiguous_python_modules=ambiguous_python_modules,
        resolution_context_nodes=resolution_context_nodes,
        raw_calls=all_raw_calls,
        ts_callable_scopes={
            path: (result.get("_ts_owned_callable_bodies", {}), result.get("_ts_local_call_offsets", []),
                   result.get("_ts_import_alias_calls", []),
                   result.get("_ts_local_alias_calls", []))
            for path, result in zip(paths, per_file)
            if result and (result.get("_ts_owned_callable_bodies") or result.get("_ts_local_call_offsets")
                           or result.get("_ts_local_alias_calls"))
        },
    )

    # Merge a header-declared class (and its methods) with its sibling-impl
    # definition into ONE node (C/C++/ObjC #1547/#1556). Runs BEFORE the id-remap
    # below: a header symbol and its impl counterpart share an id only while both
    # still carry the raw file-stem prefix; the per-file prefix remap then diverges
    # them (foo_h vs foo_cpp), so the collapse must happen first. Collapsing here
    # also means disambiguation sees one source_file per id and won't split them.
    _merge_decl_def_classes(all_nodes, all_edges)

    # Same fold for a Go package's type, which every file declaring a method on it mints
    # again under one id; also before disambiguation, which would otherwise split them.
    _merge_go_package_types(all_nodes, all_edges)
    if resolution_context_nodes:
        _fold_go_types_into_context(all_nodes, all_edges, root, resolution_context_nodes,
                                    resolution_context_edges or [])

    # Remap file node IDs from absolute-path-derived to the canonical
    # {parent_dir}_{stem} spec form so (a) graph.json edge endpoints are stable
    # across machines (#502) and (b) AST file nodes match the IDs semantic
    # subagents generate (#1033). Resolve before relativizing so paths passed in
    # relative form still anchor to the (resolved) root.
    id_remap: dict[str, str] = {}
    # Input files that minted each old file-level id key (resolved paths) (#4449). A key
    # names its owner's file node; a symbol of ANOTHER file that merely spells the same
    # string (``const sql`` in x.mjs next to x.sql) must not follow it.
    id_owner: dict[str, set[Path]] = {}
    # A target OUTSIDE the scan root (an out-of-root ProjectReference/.sln/bash
    # `source`/#include/relative import) can't be made relative to root; leaving
    # it absolute leaked the scan path including the OS username into a
    # committed graph.json (#1899). Fall back to a walk-up relative form, or the
    # bare basename when that would still embed foreign path segments (a
    # far-away or cross-drive target). Shared below by both the target_file
    # remap loop (edges with no node of their own, #2243) and the node-level
    # relativization pass further down (#1899/#2195).
    def _portable_out_of_root_sf(p: Path) -> str:
        try:
            rel = os.path.relpath(str(p), str(root)).replace("\\", "/")
        except ValueError:
            return p.name  # different Windows drive: no relative path exists
        updepth = 0
        for seg in rel.split("/"):
            if seg == "..":
                updepth += 1
            else:
                break
        # More than a couple of walk-ups means the target lives well outside the
        # corpus; its ancestor dirs would embed foreign (possibly user-named)
        # segments, so collapse to the basename.
        return p.name if updepth > 3 else rel

    # Symbol node IDs embed the file stem as a prefix (_file_node_id of the path
    # the extractor saw). For a root-level file that stem picks up the absolute
    # parent directory name, so a symbol becomes <rootdir>_main_run while the
    # file node is correctly relativized to main and the skill.md spec wants
    # main_run -- splitting the symbol into AST/semantic ghosts (#1096). Relativize
    # the symbol prefix the same way, gated by source_file so two files sharing a
    # prefix can't cross-contaminate. Keyed by resolved path -> (old_pref, new_pref).
    # Each file maps from up to TWO old prefixes — the input-form prefix
    # _file_node_id(path) and the absolute-resolved-form prefix
    # _file_node_id(path.resolve()). Alias/workspace imports resolve specifiers
    # through .resolve(), so their edge targets are keyed off the ABSOLUTE form;
    # when inputs are relative the two forms differ and absolute-derived targets
    # would otherwise orphan (#1529). Stored as a list so the symbol-prefix remap
    # below can try both (identical forms collapse to one — a no-op).
    prefix_remap: dict[Path, list[tuple[str, str]]] = {}
    # Canonical stem plus every prefix form a file's symbol ids may appear
    # under, keyed by resolved path — consumed by the target_file-guided
    # barrel repoint below (#1983). Unlike prefix_remap this records ALL
    # in-root files, not just those whose prefix changed.
    stem_forms: dict[Path, tuple[str, list[str]]] = {}
    # Canonicalize edge-target files too, not just this batch's inputs (#2169).
    # On an incremental run `paths` is only the CHANGED files, so a changed
    # file's cross-file import/re-export edges keep absolute-path-derived
    # target ids the remap below never learns — they match no node in the
    # merged graph and silently dangle. The target_file stamp (set at edge
    # emit time) names each resolved target, so registering id_remap /
    # stem_forms for those in-root files as well lets the edge remap and the
    # target_file-guided repoint pass fix them exactly as on a full scan.
    remap_paths: list[Path] = list(paths)
    # The remap below resolves the same few hundred file paths once per input,
    # once per stamped edge and once per node (tens of thousands of calls on a
    # mid-size repo). Resolve each distinct path once; a hit returns the same
    # Path the call would, and a path that raises is never stored.
    _resolve_memo: dict[str, Path] = {}

    def _resolved(p: "str | Path") -> Path:
        key = str(p)
        hit = _resolve_memo.get(key)
        if hit is None:
            hit = _resolve_cached(p)
            _resolve_memo[key] = hit
        return hit

    def _walked(p: str | Path) -> Path:
        path = Path(os.path.abspath(p))
        if walked_root != root and path.is_relative_to(walked_root):
            return root / path.relative_to(walked_root)
        return path

    def _stylesheet_file_sources(nodes: list[dict], anchor: Path) -> set[Path]:
        from .build import _is_file_node_label

        sources: set[Path] = set()
        for node in nodes:
            source_file = node.get("source_file")
            if not isinstance(source_file, str) or not source_file.lower().endswith(".css"):
                continue
            if not _is_file_node_label(node.get("label"), source_file):
                continue
            try:
                sources.add(_resolved(anchor / source_file))
            except (OSError, RuntimeError):
                continue
        return sources

    _remap_seen: set[Path] = set()
    for _p in paths:
        try:
            _remap_seen.add(_resolved(_p))
        except (OSError, RuntimeError):
            pass
    indexed_stylesheets: set[Path] | None = None
    stylesheet_symbol_edges: set[int] = set()
    for edge_index, _e in enumerate(all_edges):
        _tf = _e.get("target_file")
        if not _tf:
            continue
        _raw_tp = Path(_tf)
        try:
            _tp = _resolved(_raw_tp)
        except (OSError, RuntimeError):
            continue
        _rel = _e.get("relation")
        is_stylesheet = _raw_tp.suffix.lower() == ".css"
        # CSS extraction indexes selectors, not named JS exports. The
        # file-level import preserves the dependency at the same source site.
        if (
            is_stylesheet
            and _rel in ("imports", "re_exports")
            and _e.get("context") in ("import", "re-export")
            and _lang_family(_e.get("source_file")) == "jsts"
            and effective_suffix(_raw_tp) == ".css"
        ):
            stylesheet_symbol_edges.add(edge_index)
            continue
        if is_stylesheet and (
            _rel == "imports_from" or (_rel == "re_exports" and _e.get("context") == "export")
        ):
            # CSS extraction may decline a file. Its extensionless ID would
            # then pick up an unrelated node, such as a same-named TSX sibling.
            if indexed_stylesheets is None:
                indexed_stylesheets = (
                    _stylesheet_file_sources(all_nodes, Path())
                    | _stylesheet_file_sources(resolution_context_nodes or [], root)
                )
            if _tp not in indexed_stylesheets:
                ref_path = (
                    _tp.relative_to(root).as_posix()
                    if _tp.is_relative_to(root)
                    else _portable_out_of_root_sf(_tp)
                )
                _e["target"] = STYLESHEET_REFERENCE_PREFIX + ref_path
                _e.pop("target_file")
                continue
        if _tp in _remap_seen:
            # Already covered: either the target is in this batch (its input
            # form is the same form the extractors minted ids from, and the
            # per-path loop registers both that and the resolved form) or an
            # earlier stamped edge registered it. Re-appending it here would
            # re-run its per-path iteration AFTER later batch files and could
            # flip the last-writer of a colliding old-id key.
            continue
        _remap_seen.add(_tp)
        try:
            _tp.relative_to(root)
        except ValueError:
            # Out-of-root target: `_file_node_id` (used below for in-root
            # targets) needs a root-relative path, so it cannot help here.
            # No node stands for this target either (target_file-stamped
            # edges intentionally mint no stub node, #2195), so unlike an
            # out-of-root node the belt-and-braces pass below never learns
            # this id from anywhere — without registering it here the raw
            # scan-path slug survives in the edge forever (#2243). Give it
            # the same portable "ext_" id an out-of-root node would get; a
            # target that does not actually exist on disk stays dangling,
            # exactly as before.
            try:
                if _tp.is_file():
                    ext_new_id = _make_id("ext", _portable_out_of_root_sf(_tp))
                    id_remap[_make_id(str(_tp))] = ext_new_id
                    if _raw_tp != _tp:
                        id_remap[_make_id(str(_raw_tp))] = ext_new_id
                    # Bash entrypoint endpoints suffix the file-level id with
                    # "__entry" (script-invocation `calls` edges,
                    # extractors/bash.py); register the suffixed forms too so
                    # an out-of-root invoked script canonicalizes instead of
                    # keeping the absolute scan-path slug (#2243).
                    id_remap.setdefault(
                        _make_id(str(_tp)) + "__entry", ext_new_id + "__entry")
                    if _raw_tp != _tp:
                        id_remap.setdefault(
                            _make_id(str(_raw_tp)) + "__entry",
                            ext_new_id + "__entry")
            except OSError:
                pass
            continue
        try:
            if not _tp.is_file():
                # Speculatively-resolved target that doesn't exist (e.g. an
                # import of a not-yet-created sibling): keep its raw id
                # dangling, exactly as before, so no false canonical edge is
                # fabricated toward a nonexistent file.
                continue
        except OSError:
            continue
        remap_paths.append(_tp)
        # Also register the AS-STAMPED (unresolved) form. The edge target id
        # was minted from the stamped path exactly as written (e.g.
        # ``str(base / rel)`` for a Python relative import), which under a
        # symlinked root (macOS /tmp -> /private/tmp) or relative inputs
        # differs from the resolved form; the per-path loop below derives the
        # old ids from whichever Path it is given, so a missing form would
        # leave the edge target unmapped and dangling.
        if _raw_tp != _tp:
            _remap_seen.add(_raw_tp)
            remap_paths.append(_raw_tp)
    if stylesheet_symbol_edges:
        all_edges[:] = [edge for i, edge in enumerate(all_edges) if i not in stylesheet_symbol_edges]
    # Nodes this batch emits for a file that is NOT in it, such as the
    # code-behind class a XAML file embeds from Foo.xaml.cs. In a full scan the
    # other file is in `paths` and the loop below canonicalizes that node's
    # scan-path id. On an incremental run that edits only Foo.xaml it was never
    # registered, so the absolute path leaked into the persisted id.
    for _n in all_nodes:
        _sf = _n.get("source_file")
        if not _sf or not isinstance(_sf, str):
            continue
        _raw_sp = Path(_sf)
        try:
            _sp = _resolved(_raw_sp)
        except (OSError, RuntimeError):
            continue
        if _sp in _remap_seen:
            continue
        _remap_seen.add(_sp)
        try:
            _sp.relative_to(root)
            if not _sp.is_file():
                continue
        except (ValueError, OSError):
            continue
        remap_paths.append(_sp)
        if _raw_sp != _sp:
            _remap_seen.add(_raw_sp)
            remap_paths.append(_raw_sp)
    real_paths = {_walked(path) for path in remap_paths if _walked(path) == _resolved(path)}
    for path in remap_paths:
        old_id = _make_id(str(path))
        walked = _walked(path)
        path_abs = _resolved(path)
        try:
            path_abs.relative_to(root)
        except ValueError:
            continue
        try:
            rel = walked.relative_to(root)
        except ValueError:
            rel = path_abs.relative_to(root)
        new_id = _file_node_id(rel)
        if old_id != new_id:
            id_remap[old_id] = new_id
            id_owner.setdefault(old_id, set()).add(path_abs)
        # A link must not claim the resolved ID or stem of an indexed target.
        # Keep the resolved spelling when there is no separately indexed owner.
        owns_resolved = walked == path_abs or path_abs not in real_paths
        old_id_abs = _make_id(str(path_abs))
        if owns_resolved and old_id_abs != new_id:
            id_remap[old_id_abs] = new_id
            id_owner.setdefault(old_id_abs, set()).add(path_abs)
        old_prefs: list[tuple[str, str]] = []
        old_pref = _file_node_id(path)
        if old_pref != new_id:
            old_prefs.append((old_pref, new_id))
        old_pref_abs = _file_node_id(path_abs)
        if not owns_resolved:
            # Cached results can retain the absolute spelling of the alias.
            alias_pref = _file_node_id(walked)
            if alias_pref != new_id and alias_pref != old_pref:
                old_prefs.append((alias_pref, new_id))
        if owns_resolved and old_pref_abs != new_id and old_pref_abs != old_pref:
            old_prefs.append((old_pref_abs, new_id))
        # An ObjC category (`Foo+Cat.h`) keys its class node and methods off the
        # BASE stem `Foo`, so they fold into `Foo.h`'s class (#1556). Those ids
        # start with the base stem's prefix, not this file's, so register it as
        # well, after the file's own prefixes, or they keep the absolute-path form
        # and the checkout location leaks into the graph (#502).
        if "+" in rel.name:
            rel_stem = _file_stem(rel)
            base_rel = _objc_category_base_stem(rel_stem)
            if base_rel != rel_stem:
                new_base = _make_id(base_rel)
                for _form in ((path, path_abs) if owns_resolved else (path,)):
                    old_base = _make_id(_objc_category_base_stem(_file_stem(_form)))
                    if old_base != new_base and (old_base, new_base) not in old_prefs:
                        old_prefs.append((old_base, new_base))
        # Bash entrypoint node ids append "__entry" to the file-level id
        # (extractors/bash.py), so a script-invocation edge endpoint minted
        # from an out-of-batch target path keeps a suffixed absolute-derived
        # id neither the plain id_remap key above nor the source_file-gated
        # prefix pass below (nodes only) can reach on an incremental run
        # (#2243). Register the suffixed forms, preserving the extension tail
        # exactly as the prefix remap yields for in-batch entry nodes
        # (`c.sh` -> `c_sh__entry`): new prefix + the tail of the minted id.
        entry_forms = [(old_id, old_pref)]
        if owns_resolved:
            entry_forms.append((old_id_abs, old_pref_abs))
        for _old, _pref in entry_forms:
            if not _old.startswith(_pref):
                continue
            _entry_new = new_id + _old[len(_pref):] + "__entry"
            _entry_old = _old + "__entry"
            if _entry_old != _entry_new:
                id_remap.setdefault(_entry_old, _entry_new)
        if old_prefs:
            prefix_remap[walked] = old_prefs
            if owns_resolved:
                prefix_remap[path_abs] = old_prefs
        prefixes = [old_pref_abs, old_pref, new_id] if owns_resolved else [old_pref, new_id]
        stem_forms[walked] = (new_id, prefixes)
        if owns_resolved:
            stem_forms[path_abs] = (new_id, prefixes)
    # A key is contested when a node of a different file carries it as one of that
    # file's OWN symbol ids (id starts with a stem prefix of its file). ``held`` lists
    # the files that carry such a node. Every other key renames exactly as before
    # (#1529, #2169, #2243) (#4449).
    contested: set[str] = set()
    held: dict[str, set[Path]] = {}
    for _n in all_nodes:
        _k, _sf = _n.get("id"), _n.get("source_file")
        if _k in id_remap and _k in id_owner and _sf and _resolved(_sf) not in id_owner[_k]:
            _forms = stem_forms.get(_walked(_sf)) or stem_forms.get(_resolved(_sf))
            if _forms and any(_k.startswith(_f + "_") for _f in _forms[1]):
                contested.add(_k)
                held.setdefault(_k, set()).add(_resolved(_sf))

    def _remapped(nid, owner_sf):
        """id_remap[nid], or None to keep nid. A contested key stays on an item whose
        file holds its own node with that id and did not mint the key; everything else
        (the owner's file, or a file that only REFERS to the owner) renames as before."""
        new = id_remap.get(nid)
        if new is None or nid not in contested:
            return new
        try:
            if not owner_sf:
                return new
            f = _resolved(owner_sf)
            if f in id_owner[nid]:
                return new
            return None if f in held[nid] else new
        except (OSError, RuntimeError):
            return new

    if id_remap:
        for n in all_nodes:
            _new = _remapped(n.get("id"), n.get("source_file"))
            if _new is not None:
                n["id"] = _new
        for e in all_edges:
            _sf = e.get("source_file")
            _new = _remapped(e.get("source"), _sf)
            if _new is not None:
                e["source"] = _new
            _new = _remapped(e.get("target"), e.get("target_file") or _sf)
            if _new is not None:
                e["target"] = _new
        # raw_calls carry caller_nid, consumed by the cross-file call pass far
        # below (after this remap). A module-TOP-LEVEL indirect_call/callback
        # records the FILE-level id as its caller — the id minted from the
        # absolute input path that this very remap just rewrote on the file
        # node. Without rewriting the raw_calls too, the emitted
        # indirect_call edge keeps the machine-specific absolute-derived
        # source and matches no node in the graph (#2231). Mirrors the
        # sym_remap raw_calls rewrite in the prefix pass below.
        for rc in all_raw_calls:
            _new = _remapped(rc.get("caller_nid"), rc.get("source_file"))
            if _new is not None:
                rc["caller_nid"] = _new
            if rc.get("evidence_owner"):
                _new_eo = _remapped(rc.get("evidence_owner"), rc.get("source_file"))
                if _new_eo is not None:
                    rc["evidence_owner"] = _new_eo
        # swift_extensions[].nid is the same kind of id carrier as caller_nid
        # above (cache.py remaps both), consumed by _merge_swift_extensions far
        # below. Left stale it matches no node, so whether the extension merge
        # runs at all depends on the FORM of the paths handed to extract() —
        # relative input already yields the post-remap slug, absolute input does
        # not (#2538). Remap it here so both agree.
        for _path, result in zip(paths, per_file):
            for ext in result.get("swift_extensions", []) or []:
                _new = _remapped(ext.get("nid"), _path)
                if _new is not None:
                    ext["nid"] = _new
        # objc_field_types["tables"] is keyed BY class node id - the one bucket
        # the #1529 rewrites missed (#3150).
        if contested:
            for _path, result in zip(paths, per_file):
                _remap_objc_field_tables(
                    [result], {k: v for k, v in id_remap.items()
                               if k not in contested or _remapped(k, _path) is not None})
        else:
            _remap_objc_field_tables(per_file, id_remap)
    if prefix_remap:
        sym_remap: dict[str, str] = {}
        edge_alias_candidates: dict[str, set[str]] = {}
        for n in all_nodes:
            sf = n.get("source_file")
            if not sf:
                continue
            # Package nodes carry a canonical name-keyed id (pkg_<name>) that must
            # stay identical across every manifest that references the package, so
            # they are exempt from the file-stem prefix remap (#1377), like the
            # type=module anchors (#1327).
            if n.get("type") == "package":
                continue
            try:
                entry = prefix_remap.get(_walked(sf))
                if entry is None and _resolved(sf) not in real_paths:
                    entry = prefix_remap.get(_resolved(sf))
            except Exception:
                continue
            if entry is None:
                continue
            nid = n.get("id", "")
            # Try both the input-form and absolute-form prefixes for this file
            # (#1529). source_file gating above already prevents cross-file
            # contamination, so the first matching prefix wins.
            canonical_nid: str | None = None
            for old_pref, new_pref in entry:
                if nid.startswith(old_pref + "_"):
                    canonical_nid = new_pref + nid[len(old_pref):]
                    if canonical_nid != nid:
                        sym_remap[nid] = canonical_nid
                    break
                if nid.startswith(new_pref + "_"):
                    canonical_nid = nid
                    break
            if canonical_nid is None:
                continue
            # Named alias imports/re-exports can retain an absolute-prefixed target
            # when the symbol node is already canonical. Record every old form
            # so a redundant import edge or dangling re-export target can be fixed
            # without globally reinterpreting an id that another real node may own.
            for old_pref, new_pref in entry:
                if not canonical_nid.startswith(new_pref + "_"):
                    continue
                old_nid = old_pref + canonical_nid[len(new_pref):]
                if old_nid != canonical_nid:
                    edge_alias_candidates.setdefault(old_nid, set()).add(canonical_nid)
        if sym_remap:
            for n in all_nodes:
                if n.get("id") in sym_remap:
                    n["id"] = sym_remap[n["id"]]
            for e in all_edges:
                if e.get("source") in sym_remap:
                    e["source"] = sym_remap[e["source"]]
                if e.get("target") in sym_remap:
                    e["target"] = sym_remap[e["target"]]
            # raw_calls carry caller_nid (a symbol id) consumed by the cross-file
            # call pass below, after this remap — rewrite it too or those edges
            # would dangle on their (stale) source.
            for rc in all_raw_calls:
                cn = rc.get("caller_nid")
                if cn in sym_remap:
                    rc["caller_nid"] = sym_remap[cn]
                eo = rc.get("evidence_owner")
                if eo in sym_remap:
                    rc["evidence_owner"] = sym_remap[eo]
            # Same for swift_extensions[].nid (see the id_remap pass above).
            for result in per_file:
                for ext in result.get("swift_extensions", []) or []:
                    en = ext.get("nid")
                    if en in sym_remap:
                        ext["nid"] = sym_remap[en]
            _remap_objc_field_tables(per_file, sym_remap)
        if edge_alias_candidates:
            def _edge_key(edge: dict) -> bytes:
                # target_file is a transient stamp (#1814/#1983); exclude it
                # from twin identity or an alias edge (stamped) never matches
                # the canonical twin the shared resolver emits (unstamped).
                # A digest, since one key per edge in the corpus is kept at once.
                return hashlib.blake2b(json.dumps(
                    {k: v for k, v in edge.items() if k != "target_file"},
                    sort_keys=True, separators=(",", ":"), default=str,
                ).encode(), digest_size=16).digest()
            edge_key_counts = Counter(_edge_key(edge) for edge in all_edges)
            owned_node_ids = {node.get("id") for node in all_nodes}
            deduped_edges: list[dict] = []
            for edge in all_edges:
                if edge.get("relation") == "re_exports":
                    candidates = edge_alias_candidates.get(edge.get("target", ""), set())
                    if len(candidates) == 1 and edge.get("target") not in owned_node_ids:
                        edge["target"] = next(iter(candidates))
                    deduped_edges.append(edge)
                    continue
                candidates = (
                    edge_alias_candidates.get(edge.get("target", ""), set())
                    if edge.get("relation") == "imports"
                    else set()
                )
                if len(candidates) == 1:
                    candidate = next(iter(candidates))
                    twin_key = _edge_key({**edge, "target": candidate})
                    # Drop only when the shared resolver emitted the exact
                    # canonical twin. Otherwise the target may be a legitimate
                    # owned node id.
                    if edge_key_counts[twin_key]:
                        if edge.get("target") in owned_node_ids:
                            edge_key_counts[twin_key] -= 1
                        continue
                deduped_edges.append(edge)
            all_edges[:] = deduped_edges
            del edge_key_counts, owned_node_ids, deduped_edges, edge_alias_candidates

    # Repoint symbol-level alias edges that resolve THROUGH a barrel (#1983
    # follow-up). The candidates rewrite above learns old→canonical forms only
    # from symbols a file DEFINES; a barrel defines nothing, so a re-export or
    # named import that resolves to one keeps an absolute-prefixed, dangling
    # target no rewrite ever learns. Use the target_file stamp to decompose
    # such a target into (canonical file stem, symbol), follow the barrel's own
    # already-canonical re_exports edge to the defining symbol — iterating so
    # multi-hop barrel chains resolve one hop per pass — and, when no chain
    # leads to a real node, canonicalize the prefix anyway so a checkout path
    # never survives in an edge target.
    if stem_forms:
        owned_ids = {n.get("id") for n in all_nodes}

        def _decompose(target: str, tf: str) -> "tuple[str, str] | None":
            try:
                forms = stem_forms.get(_walked(tf)) or stem_forms.get(_resolved(tf))
            except (OSError, RuntimeError):
                return None
            if not forms:
                return None
            canonical, prefixes = forms
            for pref in prefixes:
                if pref and target.startswith(pref + "_"):
                    return canonical, target[len(pref) + 1:]
            return None

        # (canonical file id, symbol) → set of owned targets, learned from
        # symbol-level re_exports edges that already point at a real node. A set
        # (not last-write-wins): when a barrel re-exports the SAME local name
        # from two different modules (`export {x} from './a'; export {x as y}
        # from './b'` — both key on local name `x`), the key becomes ambiguous
        # and must NOT be guessed, or we fabricate a wrong edge. Ambiguous keys
        # resolve to None so the edge falls to the dangling-canonical fallback
        # (dropped at build), while the shared resolver's correct edge survives.
        chain: dict[tuple[str, str], set] = {}

        def _resolve1(key) -> "str | None":
            targets = chain.get(key)
            return next(iter(targets)) if targets and len(targets) == 1 else None

        def _learn(e: dict) -> None:
            tf = e.get("target_file")
            if not tf or e.get("target") not in owned_ids:
                return
            dec = _decompose(e.get("target", ""), tf)
            if dec is not None:
                chain.setdefault((e.get("source"), dec[1]), set()).add(e["target"])

        for e in all_edges:
            if e.get("relation") == "re_exports":
                _learn(e)

        pending = [
            e for e in all_edges
            if e.get("relation") in ("re_exports", "imports")
            and e.get("target_file")
            and e.get("target") not in owned_ids
        ]
        for _ in range(8):  # bounded: each pass resolves one barrel hop
            progressed = False
            still: list[dict] = []
            for e in pending:
                dec = _decompose(e.get("target", ""), e["target_file"])
                resolved_target = _resolve1((dec[0], dec[1])) if dec else None
                if resolved_target is None:
                    still.append(e)
                    continue
                e["target"] = resolved_target
                if e.get("relation") == "re_exports":
                    # This barrel's edge now feeds the next hop. Learn it
                    # directly — decomposing the repointed target against this
                    # edge's own target_file would fail, since the target now
                    # carries the DEFINING file's stem, not the barrel's.
                    chain.setdefault((e.get("source"), dec[1]), set()).add(resolved_target)
                progressed = True
            pending = still
            if not progressed:
                break
        for e in pending:
            dec = _decompose(e.get("target", ""), e["target_file"])
            if dec is not None:
                e["target"] = f"{dec[0]}_{dec[1]}"

    # Repoint Python absolute imports onto the real file nodes under a nested
    # (src/) package root before the resolver/import-evidence passes run, so the
    # graph is identical regardless of scan root (#2072).
    _repoint_python_package_imports(paths, all_nodes, all_edges, root)
    _repoint_python_sibling_imports(paths, all_nodes, all_edges, root)
    _repoint_python_sys_path_imports(per_file, all_nodes, all_edges, root)
    _merge_swift_extensions(per_file, all_nodes, all_edges)
    # Salt colliding ids apart BEFORE the C# partial merge. The merge rewires the
    # edges of every half onto the canonical half's id; if that id collides with
    # another file's node (`Spec.cs` next to `_Spec.cs`, `Cfg/Helpers.cs` next to
    # `Cfg_Helpers.cs`), the disambiguation would look those rewired edges up by
    # their own source_file, i.e. the file of the half they came from, not of the
    # canonical half; it would miss and leave them on a dead id. Run first, it
    # splits only genuinely distinct nodes; the merge then joins the halves by
    # type path, whatever their (salted) ids.
    _disambiguate_colliding_node_ids(
        all_nodes, all_edges, all_raw_calls, root, context_nodes=resolution_context_nodes,
        context_stub_ids=resolution_context_stub_ids,
    )
    _merge_csharp_partial_class_nodes(per_file, all_nodes, all_edges, paths, root)
    _canonicalize_csharp_namespace_nodes(all_nodes, all_edges)
    # PHP namespace/use disambiguation must run BEFORE the unique-stub rewire:
    # the false merge (#1923) happens inside the rewire when a bare-name stub
    # matches a unique internal class from a different namespace.
    _php_exts = {".php", ".phtml", ".php3", ".php4", ".php5", ".php7", ".phps"}
    _php_sel = [
        (r, p) for r, p in zip(per_file, paths)
        if effective_suffix(p).lower() in _php_exts and not p.name.lower().endswith(".blade.php")
    ]
    if _php_sel:
        try:
            _resolve_php_type_references(
                [r for r, _ in _php_sel], [p for _, p in _php_sel], all_nodes, all_edges,
                resolution_context_nodes, root,
            )
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning("PHP type-reference resolution failed, skipping: %s", exc)
    # Java package/import disambiguation must likewise run BEFORE the rewire
    # (#2504): an EXTERNAL import (`org.springframework.stereotype.Component`)
    # leaves a bare `Component` stub that the rewire would collapse onto the only
    # internal class with that simple name, manufacturing a false hub. Parking
    # such references on an FQN-labeled stub first prevents the merge, and
    # import-exact resolution of internal references (#1318/#1744) still applies.
    _java_sel = [(r, p) for r, p in zip(per_file, paths) if effective_suffix(p) == ".java"]
    if _java_sel:
        try:
            _resolve_java_type_references(
                [r for r, _ in _java_sel], [p for _, p in _java_sel], all_nodes, all_edges
            )
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning("Java type-reference resolution failed, skipping: %s", exc)
    # Resolve internal Go pkg.Type references exactly and park external ones
    # before the generic bare-label stub rewire can manufacture a collision.
    _go_sel = [(r, p) for r, p in zip(per_file, paths) if effective_suffix(p) == ".go"]
    if _go_sel:
        try:
            _resolve_go_type_references(
                [r for r, _ in _go_sel], [p for _, p in _go_sel],
                all_nodes, all_edges, root,
                resolution_context_nodes, resolution_context_edges,
            )
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning(
                "Go type-reference resolution failed, skipping: %s", exc
            )
    # Cross-file Python import resolution and type-reference repointing (#3252)
    py_paths = [p for p in paths if effective_suffix(p) == ".py"]
    if py_paths:
        py_results = [r for r, p in zip(per_file, paths) if effective_suffix(p) == ".py"]
        try:
            cross_file_edges = _resolve_cross_file_imports(
                py_results, py_paths, all_nodes, all_edges,
                ambiguous_python_modules=ambiguous_python_modules,
                context_nodes=resolution_context_nodes,
                root=walked_root,
            )
            all_edges.extend(cross_file_edges)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning("Cross-file import resolution failed, skipping: %s", exc)
    # An incremental build re-extracts only the changed files, so the rewire also
    # needs the unchanged ones as candidates, or it resolves less than a full build.
    _fresh_ids = {n.get("id") for n in all_nodes}
    # #4439: a Rust `use` reached its declaration only when a type annotation had left
    # a sourceless node under the same id. Lend the rewire one for each imported name
    # that has none; they are not kept, so an unresolved import dangles as before.
    # One per importing file, not per name (#5240). Another file's stub resolves
    # within that file's crate, so it cannot answer for this one.
    _real_ids = {n.get("id") for n in all_nodes if n.get("source_file")}
    _stubbed = {(n.get("id"), n.get("origin_file")) for n in all_nodes if not n.get("source_file")}
    _use_stubs = {
        (e["target"], e.get("source_file")): {
            "id": e["target"], "label": e["_rust_use_name"], "file_type": "code",
            "source_file": "", "origin_file": e.get("source_file"),
            "_rust_use_roots": ["crate"],
        }
        for e in all_edges
        if e.get("_rust_use_name", "").isidentifier() and e["target"] not in _real_ids
        and (e["target"], e.get("source_file")) not in _stubbed
    }
    _rewire_view = _with_resolution_context(
        all_nodes + list(_use_stubs.values()), resolution_context_nodes)
    _rewire_unique_stub_nodes(
        _rewire_view, all_edges, root, python_unresolved_imports, python_module_alias_files,
    )
    _kept = {id(n) for n in _rewire_view} - {id(n) for n in _use_stubs.values()}
    all_nodes[:] = [n for n in all_nodes if id(n) in _kept]

    # Cross-file Java import resolution
    java_paths = [p for p in paths if effective_suffix(p) == ".java"]
    if java_paths:
        java_results = [r for r, p in zip(per_file, paths) if effective_suffix(p) == ".java"]
        try:
            all_edges.extend(_resolve_cross_file_java_imports(java_results, java_paths))
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning("Java cross-file import resolution failed, skipping: %s", exc)
        _drop_java_lang_annotation_stubs(all_nodes, all_edges)

    # Cross-file C# type-reference resolution: re-point dangling inherits/implements/
    # references edges left on shadow stubs, disambiguating same-named types by the
    # referencing file's `using` directives + enclosing namespace (mirrors Java #1318).
    _DOTNET_TYPE_EXTS = {".cs", ".razor", ".cshtml"}
    cs_paths = [p for p in paths if effective_suffix(p).lower() in _DOTNET_TYPE_EXTS]
    if cs_paths:
        cs_results = [r for r, p in zip(per_file, paths) if effective_suffix(p).lower() in _DOTNET_TYPE_EXTS]
        try:
            _resolve_csharp_type_references(cs_results, cs_paths, all_nodes, all_edges)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning("C# type-reference resolution failed, skipping: %s", exc)
        try:
            _resolve_cross_file_csharp_imports(cs_results, cs_paths, all_nodes, all_edges)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning("C# cross-file import resolution failed, skipping: %s", exc)
        _drop_shadowed_csharp_partial_bases(all_nodes, all_edges)

    # Cross-file Bash source-backed call resolution: a call to a function defined
    # in a file this one `source`s is left unresolved by the per-file extractor
    # (it only links calls to same-file functions, #2141). Match each bash raw_call
    # against functions in the sourced files and emit the calls edge — scoped to
    # the source relationship, so a call to an external command never binds to a
    # same-named function in an unsourced file. Runs after the id-remap passes
    # above so caller_nids and function node ids are final; dedups the source
    # edge the extractor already emitted via existing_edges.
    # Selecting by filename suffix alone missed extensionless scripts:
    # _SHEBANG_DISPATCH routes a `#!/usr/bin/env bash` file with no extension to
    # extract_bash, so its functions get indexed, but a suffix-only filter left it
    # out of this pass and calls into it never resolved (#2171). Select by shape
    # too — the bash extractor tags every node it emits with
    # metadata.language == "bash" — while keeping the suffix check so an empty
    # .sh file (no nodes to inspect) still participates.
    def _looks_like_bash(result: object) -> bool:
        if not isinstance(result, dict):
            return False
        if result.get("bash_sources"):
            return True
        nodes = result.get("nodes")
        if not isinstance(nodes, list):
            return False
        for n in nodes:
            if not isinstance(n, dict):
                continue
            md = n.get("metadata")
            if isinstance(md, dict) and md.get("language") == "bash":
                return True
        return False

    sh_pairs = [
        (r, p) for r, p in zip(per_file, paths)
        if p.suffix in (".sh", ".bash", ".zsh") or _looks_like_bash(r)
    ]
    if sh_pairs:
        sh_results = [r for r, _ in sh_pairs]
        sh_paths = [p for _, p in sh_pairs]
        try:
            all_edges.extend(
                resolve_bash_source_edges(
                    sh_results,
                    sh_paths,
                    root,
                    existing_edges=all_edges,
                    context_nodes=resolution_context_nodes,
                    context_edges=resolution_context_edges,
                )
            )
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning("Bash cross-file call resolution failed, skipping: %s", exc)

    # Cross-file call resolution for all languages
    # Each extractor saved unresolved calls in raw_calls. Now that we have all
    # nodes from all files, resolve any callee that exists in another file.
    # Build name → ALL matching node IDs so we can skip ambiguous common names
    # (e.g. "log", "execute", "find") that appear in multiple files — resolving
    # those inflates god_nodes ranking with spurious cross-file edges.
    # Build label -> node_id index for cross-file call resolution.
    # Skip rationale nodes (their labels are docstring text, not callable
    # identifiers, and they were polluting matches for short names — #563).
    global_label_to_nids: dict[str, list[str]] = {}      # exact-case (all languages)
    global_label_to_nids_ci: dict[str, list[str]] = {}   # case-INSENSITIVE-language nodes
    # #2406: on an incremental rebuild only the CHANGED files are parsed, so
    # `all_nodes` alone cannot see a callee that lives in an unchanged file and
    # every changed->unchanged DIRECT call silently vanished (while the file-level
    # `imports` edge survived, because the JS/Python symbol-resolution pass
    # reads the import TARGET off disk instead of off the node list). Extend the
    # resolution indexes — and ONLY the indexes — with the caller-supplied
    # unchanged-corpus nodes. Fresh nodes win on id collision, nothing is
    # appended to `all_nodes`, and raw_calls still come solely from `paths`, so
    # the emitted edges remain sourced by the re-extracted files.
    #
    # Scope: this list feeds the shared direct-call loop below, the
    # indirect_call callable guard (#2438, via the persisted `_callable` /
    # `_callable_class` markers), and — together with resolution_context_edges —
    # the member-call resolvers run by run_language_resolvers (#2437).
    resolution_nodes = _with_resolution_context(all_nodes, resolution_context_nodes)
    _merge_cpp_forward_classes(all_nodes, all_edges, all_raw_calls, resolution_nodes,
                               resolution_context_edges or [], root)
    resolution_nodes = _with_resolution_context(all_nodes, resolution_context_nodes)
    _merge_cpp_member_declarations(all_nodes, all_edges, all_raw_calls, resolution_nodes,
                                   resolution_context_edges or [], root)
    resolution_nodes = _with_resolution_context(all_nodes, resolution_context_nodes)
    # A PHP enum case is a case-SENSITIVE constant and never a call target. PHP
    # function names are case-insensitive, so the folded index below would let
    # an unresolved global helper `app()` bind to `TargetAddressType::APP`.
    # (Other languages' enum members can be callable constructors - Swift
    # payload cases, Rust variants - so this stays PHP-only.)
    _php_case_nids = {
        e.get("target")
        for e in (*all_edges, *(resolution_context_edges or ()))
        if e.get("relation") == "case_of"
    }
    # The call pass below already refuses to bind a bare PHP call to a method (#6374).
    # Methods stay out of the index as well, so a method spelled exactly like the call
    # does not stop the case-insensitive lookup from finding the function it names
    # (`fetch()` -> `function Fetch()` next to an unrelated `->fetch()`).
    _php_method_nids = {
        e.get("target")
        for e in (*all_edges, *(resolution_context_edges or ()))
        if e.get("relation") == "method"
    }
    # Single fused pass over resolution_nodes building three indexes that were
    # formerly three independent full scans (global_label_to_nids[_ci],
    # callable_nids, class_nids). No node mutation happens between the original
    # scans, so one pass is behaviourally identical.
    #   - callable_nids: callable-def ids for the indirect_call callable guard,
    #     read from the `_callable` marker on the FINAL (post-remap) nodes — so a
    #     callback resolves only to a real function/method/class, never a
    #     same-named data symbol, and the guard never goes stale when node ids
    #     were relativized/disambiguated above (#1566). Read from
    #     `resolution_nodes`, not `all_nodes` (#2438): an unchanged callee's
    #     context node carries the marker persisted in graph.json, so an
    #     incremental rebuild keeps resolving callbacks into unchanged files
    #     while data symbols stay excluded.
    #   - class_nids: class defs are callable only via their constructor; they
    #     are frequently passed as descriptive values (`select(Model)`, exception
    #     tuples), not invoked. Excluded from the indirect_call guard below to
    #     avoid false edges (#2137).
    # The callable/class markers are read for EVERY node (no rationale/namespace
    # or C#-constructor skip), so they are collected before the label-index skips.
    callable_nids: set[str] = set()
    class_nids: set[str] = set()
    for n in resolution_nodes:
        if n.get("_callable"):
            callable_nids.add(n["id"])
        if n.get("_callable_class"):
            class_nids.add(n["id"])
        if n.get("file_type") == "rationale" or n.get("type") == "namespace":
            continue
        if (
            (n.get("id") in _php_case_nids or n.get("id") in _php_method_nids)
            and _lang_family(n.get("source_file")) == "php"
        ):
            continue
        # A C# constructor is named like its type but never called by name;
        # an explicit interface implementation is called only through the interface.
        # TypeScript alias signatures require a typed receiver.
        if (is_csharp_constructor_node(n) or is_csharp_explicit_interface_node(n)
                or (n.get("metadata") or {}).get("kind") in ("type_alias_method", "ts_scoped_callable")):
            continue
        raw = n.get("label", "")
        normalised = raw.strip("()").lstrip(".")
        if normalised:
            # Case is semantic in most languages, so index (and match, below) by exact
            # case — folding collapses `Path` (class) into `PATH` (env var) and makes a
            # single shell variable the #1 god-node (#1581). Only case-insensitive
            # languages (PHP/SQL/Nim) also get a folded key for legitimate fold-matching.
            global_label_to_nids.setdefault(normalised, []).append(n["id"])
            if _lang_is_case_insensitive(n.get("source_file")):
                global_label_to_nids_ci.setdefault(normalised.lower(), []).append(n["id"])

    # JVM name resolution: Java and Kotlin share one package/type namespace.
    # Run before the Kotlin-only resolver and before call evidence is built.
    _resolve_jvm_references(per_file, paths, all_nodes, all_edges,
                            context_nodes=resolution_context_nodes, root=root)

    # Kotlin import targets (#2526): rewrite each `imports` edge from the bare
    # last-segment id to the node its written FQN names, via the per-file
    # package declarations. Runs HERE — after the id-remap/disambiguation passes
    # (ids are final) but before the import-evidence index just below reads the
    # edges — so genuine imported calls get promoted INFERRED -> EXTRACTED. The
    # tail registry run (run_language_resolvers below) would be too late.
    run_language_resolvers(
        paths, per_file, resolution_nodes, all_edges,
        resolvers=[_KOTLIN_IMPORT_TARGET_RESOLVER],
    )

    # C/C++/ObjC quoted include resolution (#4354): resolve quoted include edges
    # outside the including file's directory to canonical header file nodes.
    # Runs after node-ID disambiguation and before import-evidence indexing.
    try:
        _resolve_c_include_edges(all_edges, resolution_nodes, root)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("C include resolution failed, skipping: %s", exc)

    # Build evidence index from import edges so cross-file calls backed by an
    # explicit import statement can be promoted from INFERRED to EXTRACTED.
    # Direct symbol imports (`import { foo }` / `const { foo } = require()`) are
    # the strongest evidence — caller's file_id has an `imports` edge directly to
    # the callee's symbol id. Module imports (`imports_from`) are weaker but still
    # confirm the caller pulled in the callee's source file.
    file_to_symbol_imports: dict[str, set[str]] = {}
    file_to_module_imports: dict[str, set[str]] = {}
    # Fused single pass over all_edges. Besides the import-evidence maps this also
    # builds `existing_pairs` and `call_like_pairs` (formerly two more full edge
    # scans further down). all_edges is not mutated between here and their former
    # build sites, so the fused maps are identical:
    #   - existing_pairs: every (source, target) edge, used (and extended) by the
    #     direct-call loop below as a dedup set.
    #   - call_like_pairs: call-like pairs only, for the indirect_call dedup — an
    #     `imports` edge from a file to the symbol it imports is EXPECTED and must
    #     not suppress an indirect_call to that same symbol (JS/TS named imports
    #     create such an edge). A C# `new X()` uses it too: a `references` edge
    #     from the caller's signature to X is no call and must not suppress it.
    existing_pairs: set[tuple] = set()
    call_like_pairs: set[tuple] = set()
    call_edges: dict[tuple, dict] = {}
    for e in all_edges:
        rel = e.get("relation")
        existing_pairs.add((e["source"], e["target"]))
        if rel in ("calls", "indirect_call"):
            call_like_pairs.add((e["source"], e["target"]))
            call_edges.setdefault((e["source"], e["target"], rel), e)
        if rel == "imports":
            file_to_symbol_imports.setdefault(e["source"], set()).add(e["target"])
        elif rel == "imports_from" and not e.get("_rust_use_binding"):
            file_to_module_imports.setdefault(e["source"], set()).add(e["target"])

    # Map each node back to its containing file node id so we can ask
    # "did the caller's file import the callee's file?"
    # A node and its file node share the exact same ``source_file`` string, and a
    # file node is the one whose label is the basename (``add_node(file_nid,
    # path.name)``). Resolving file membership by that shared string is robust
    # against the path-resolution/symlink mismatch that makes
    # ``relative_to(root.resolve())`` throw and fall back to a non-matching
    # absolute-derived id — which would spuriously fail import evidence and (with
    # the #1659 JS/TS gate below) drop a legitimately-imported call.
    sf_to_file_nid: dict[str, str] = {}
    for n in resolution_nodes:
        sf = n.get("source_file")
        if sf and n.get("label") == Path(str(sf)).name:
            sf_to_file_nid.setdefault(str(sf), n["id"])
    nid_to_file_nid: dict[str, str] = {}
    # nid -> raw source_file string, for the ambiguous-name tie-breakers below
    # (test/non-test classification + path proximity). Kept separate from the
    # file-node-id map because tie-breaking compares the actual file paths.
    _rust_nid_to_label: "dict[str, str] | None" = None
    nid_to_source_file: dict[str, str] = {}
    # nid -> label, so a resolved Rust call target can be told apart from a
    # constructor: a function/method node is labelled `name()` / `.name()`, a
    # data definition (struct/enum/trait) carries the bare name. A cross-file
    # `Foo(x)` onto a bare-name node constructs a value; it is not a function
    # call and must not count as one. Built in the SAME pass as the file-node
    # maps (formerly a separate full scan); unlike nid_to_source_file it covers
    # every id-bearing node, so it is set before the no-source_file skip.
    nid_to_label: dict[str, str] = {}
    for n in resolution_nodes:
        _nid = n.get("id")
        if _nid:
            nid_to_label[_nid] = str(n.get("label", ""))
        sf = n.get("source_file")
        if not sf:
            continue
        nid_to_source_file[n["id"]] = str(sf)
        fnid = sf_to_file_nid.get(str(sf))
        if fnid is not None:
            nid_to_file_nid[n["id"]] = fnid
            continue
        # Fallback (no file node found for this source_file): derive it the old
        # way from the relativized path.
        sf_path = Path(sf)
        try:
            sf_rel = sf_path.relative_to(root) if sf_path.is_absolute() else sf_path
        except ValueError:
            sf_rel = sf_path
        nid_to_file_nid[n["id"]] = _file_node_id(sf_rel)

    # existing_pairs, nid_to_label and call_like_pairs are built above in their
    # fused passes (edge pass and the file-node node pass).
    # JS/TS/JSX modules have no implicit cross-module scope: a call into another
    # file is real ONLY if the caller imported it. So a cross-file call from one
    # of these files with no import evidence is gated below (#1659).
    _JS_TS_CALL_SUFFIXES = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
    _go_module_cache: dict[Path, str | None] = {}
    # Enum members (`case_of`) and fields/properties (`defines`) are never what a
    _attach_cpp_out_of_line_methods(
        all_nodes, all_edges, all_raw_calls,
        context_nodes=resolution_context_nodes, context_edges=resolution_context_edges,
    )

    # C# `new X()` constructs. Same exclusion the C# type-definition index uses
    # (#3815); without it a `new List<T>()` binds to an enum member named `List`.
    # Fused: one pass over all_edges builds both _member_nids and _method_nids
    # (an edge relation is a single value, so the two sets never overlap), then a
    # second pass folds the context edges into _method_nids. This replaces a
    # second full all_edges scan plus the `all_edges + list(...)` concatenation.
    _member_nids: set = set()
    _method_nids: set = set()
    for e in all_edges:
        rel = e.get("relation")
        if rel in ("case_of", "defines"):
            _member_nids.add(e.get("target"))
        elif rel == "method":
            _method_nids.add(e.get("target"))
    for e in (resolution_context_edges or []):
        if e.get("relation") == "method":
            _method_nids.add(e.get("target"))
    # Top-level Elixir module names per file, for scoping unqualified Elixir
    # calls below. Read from `resolution_nodes` so an unchanged file's modules
    # stay visible on an incremental rebuild (`_elixir_module` is carried by the
    # resolution-context allow-list).
    _elixir_modules_by_file: dict[str, set[str]] = {}
    for n in resolution_nodes:
        if n.get("_elixir_module") and n.get("source_file"):
            _elixir_modules_by_file.setdefault(str(n["source_file"]), set()).add(
                str(n.get("label", ""))
            )
    _csharp_stub_resolver: CsharpNameResolver | None = None  # built on first use
    _csharp_method_owner: dict[str, str] | None = None  # method nid -> type nid, built on first use
    _csharp_member_owner: dict[str, str] | None = None  # property/indexer nid -> type nid, ditto
    _csharp_outer_type: dict[str, str] | None = None  # nested type nid -> outer type label, built on first use
    _csharp_overload_cache: dict = {}  # filled on first use (#4584)
    _jvm_index = None  # built on first Kotlin/Java bare call (#4935)
    _kotlin_reference_index = None  # built on first deferred Kotlin `::name`
    _module_contains = None
    for rc in all_raw_calls:
        if rc.get("_ambiguous_python_import") or rc.get("_python_unresolved_alias_reference"):
            continue
        callee = rc.get("callee", "")
        if not callee:
            continue
        python_import_files: set[Path] | None = None
        if binding := rc.get("_python_import_binding"):
            callee, module_name, target_file = binding
            python_import_files = (
                {_resolve_cached(target_file)} if target_file is not None
                else {Path(p) for p in python_module_alias_files.get(_make_id(module_name), ())}
            )
        if callee in _LANGUAGE_BUILTIN_GLOBALS:
            continue
        # Skip member-call callees: obj.log() → "log" has no import evidence
        # and collides with any top-level function named "log" in the corpus.
        if rc.get("is_member_call"):
            continue
        # Skip Ruby include/extend/prepend mixin markers: they carry a module
        # name as `callee` but are not calls — the Ruby resolver turns them into
        # `mixes_in` edges. Letting the shared pass emit a `calls` edge here would
        # both mislabel the relation and block the mixes_in emit as a dup (#1668).
        if rc.get("is_mixin"):
            continue
        # Bash calls are resolved only by resolve_bash_source_edges (run above),
        # which scopes resolution to the files a script actually `source`s. The
        # global name match here would bind a bash call to any same-named function
        # in an unsourced file (an INFERRED phantom edge) and would resolve calls
        # to external commands that merely share a name with a function elsewhere
        # in the corpus — exactly what #2141 must not do.
        if rc.get("language") == "bash":
            continue
        # A Markdown code span names a symbol, it does not call one. The
        # markdown_mentions resolver turns it into a `references` edge with the
        # cited file as evidence; a global name match here would mint a `calls`
        # edge from a heading to whatever shares the name.
        if rc.get("language") == "markdown":
            continue
        # A Solidity name is visible only through the caller contract's own
        # bases; resolve_solidity_inherited_calls binds those. A corpus-wide
        # name match would link `_transfer()` to any contract's `_transfer`.
        if rc.get("solidity_call"):
            continue
        # A COBOL paragraph name is visible only inside its own program: the
        # program's file and the copybooks it copies.
        # resolve_cobol_copybook_performs binds those. A corpus-wide name match
        # would link `PERFORM INIT` to any program's INIT paragraph.
        if rc.get("cobol_perform"):
            continue
        # A Go predeclared function is never a cross-file call: the extractor
        # already drops bare `append(s, x)` (extractors/go.py), so this is the
        # backstop for Go raw_calls minted on any other path. Language-gated
        # rather than folded into _LANGUAGE_BUILTIN_GLOBALS because `new`,
        # `close` and `delete` are ordinary method names elsewhere (#2296).
        if rc.get("language") == "go" and callee in _GO_PREDECLARED_FUNCS:
            continue
        # Rust module-qualified call (`module::function()`), enqueued by
        # extractors/rust.py with its qualifier path. Historically these were
        # dropped at extraction because BARE last-segment lookup across crate
        # boundaries produced spurious INFERRED edges (#908) — which made the
        # dominant idiomatic intra-crate call form invisible (a real caller of
        # `scan_substrate::accumulate_observations` showed 0 dependents while
        # grep found it). Resolve strictly by the qualifier instead — the
        # candidate's file path must match it (see rust_scoped_call_survivors);
        # require exactly one survivor or skip, and never fall through to the
        # bare-name tie-breakers below, so the #908 guard is preserved.
        # EXTRACTED because the module is named explicitly in source — same
        # reasoning as the qualified-class-method passes (#1446/#1533).
        if rc.get("is_scoped_call"):
            if _rust_nid_to_label is None:
                _rust_nid_to_label = {
                    str(n.get("id")): str(n.get("label", "")) for n in resolution_nodes
                }
            _survivors = rust_scoped_call_survivors(
                str(rc.get("scope_qualifier", "")).strip(),
                global_label_to_nids.get(callee, []),
                nid_to_source_file,
                caller_file=str(rc.get("source_file", "")),
                nid_to_label=_rust_nid_to_label,
            )
            if len(_survivors) != 1:
                continue
            _tgt = _survivors[0]
            _caller = rc["caller_nid"]
            if _tgt == _caller or (_caller, _tgt) in existing_pairs:
                continue
            existing_pairs.add((_caller, _tgt))
            all_edges.append({
                "source": _caller,
                "target": _tgt,
                "relation": "calls",
                "context": "call",
                "confidence": "EXTRACTED",
                "confidence_score": 1.0,
                "source_file": rc.get("source_file", ""),
                "source_location": rc.get("source_location"),
                "weight": 1.0,
            })
            continue
        # Exact-case match first (case is semantic). Fold only when the CALLING
        # file's language is case-insensitive, and only against the folded index of
        # case-insensitive-language definitions — so a Python `Path()` call can never
        # resolve to a shell `PATH` node (#1581).
        candidates = global_label_to_nids.get(callee, [])
        if not candidates and _lang_is_case_insensitive(rc.get("source_file")):
            candidates = global_label_to_nids_ci.get(callee.lower(), [])
        if python_import_files is not None:
            candidates = [
                candidate for candidate in candidates
                if _js_source_path(nid_to_source_file.get(candidate, ""), root) in python_import_files
            ]
            direct_matches = [
                candidate for candidate in candidates
                if _walked(root / nid_to_source_file.get(candidate, "")) in python_import_files
            ]
            if direct_matches:
                candidates = direct_matches
            if rc.get("indirect"):
                if _module_contains is None:
                    _module_contains = {
                        (edge["source"], edge["target"])
                        for edge in all_edges + list(resolution_context_edges or [])
                        if edge.get("relation") == "contains"
                    }
                candidates = [
                    candidate for candidate in candidates
                    if (nid_to_file_nid.get(candidate), candidate) in _module_contains
                ]
                if len(candidates) != 1:
                    continue
        if rc.get("language") == "go" or _lang_family(rc.get("source_file")) in ("jsts", "php"):
            # Go, JS/TS, and PHP bare calls never reach class/type methods (methods
            # always require a receiver such as `this.m()`, `obj.m()`, or `$obj->m()`, #6298).
            candidates = [candidate for candidate in candidates if candidate not in _method_nids]
        elif (
            not rc.get("is_member_call")
            and (
                str(rc.get("source_file", "")).endswith(".swift")
                or (
                    not rc.get("kotlin_function_reference")
                    and (
                        rc.get("lang") in ("java", "csharp")
                        or str(rc.get("source_file", "")).endswith(
                            (".java", ".cs", ".scala", ".cpp", ".cc", ".cxx", ".hpp", ".h", ".cu", ".cuh")
                        )
                    )
                )
            )
        ):
            # In Swift, _self_call_target already checked the caller's own type
            # and in-file bases; free functions cannot reach class methods (#6375).
            # For Java/C#/Scala/C++, _lexical_call_target already checked the
            # caller's own class, in-file bases, and enclosing classes (#6358).
            # The C++ family also covers inline methods in headers (.h/.cu/.cuh),
            # where the engine still parses with tree_sitter_cpp. Any same-file
            # method that still reaches this fallback belongs to an unrelated
            # class and must not bind by bare name alone.
            rc_sf = str(rc.get("source_file", ""))
            candidates = [
                candidate for candidate in candidates
                if not (candidate in _method_nids and nid_to_source_file.get(candidate) == rc_sf)
            ]
        if not candidates:
            continue
        # A bare Kotlin call has no `lang` tag and no argument count; it can still
        # reach a Java class's overloads (a subclass calling `run(1)`), so the JVM
        # family collapses them too and the first declared stands for the name.
        if (
            (rc.get("lang") in ("csharp", "java") or _lang_family(rc.get("source_file")) == "jvm")
            and not rc.get("csharp_new")
            and len(candidates) > 1
        ):
            if not _csharp_overload_cache:
                _csharp_overload_cache.update(_csharp_overload_index(
                    resolution_nodes, all_edges + list(resolution_context_edges or [])
                ))
            candidates = _csharp_collapse_overloads(
                candidates, rc.get("arity"), _csharp_overload_cache
            )
        if rc.get("csharp_new") or rc.get("lang") == "csharp":
            # An enum member or a field/property is never a valid call target
            # either — not just never what `new X()` constructs. A bare call
            # whose name happens to collide with a same-named enum case (a
            # delegate-typed field invoked next to an enum sharing its name,
            # #4245) bound to the case instead of getting no edge/deferring to
            # raw_calls resolution that could reject it on its own grounds.
            candidates = [c for c in candidates if c not in _member_nids]
            if rc.get("csharp_new"):
                # Nor does `new X()` construct a method that shares X's name:
                # without this every `new List<T>()` in the corpus binds to a
                # `List()` method as an INFERRED hub.
                if _csharp_method_owner is None:
                    _csharp_method_owner = {
                        e["target"]: e["source"] for e in all_edges
                        if e.get("relation") == "method"
                    }
                candidates = [c for c in candidates if c not in _csharp_method_owner]
            if not candidates:
                continue
        # A call rescued from an annotation stub (#3888): the caller's own file
        # names this type without defining it, and before the rescue the call
        # got no edge at all. A same-named class elsewhere is only the target
        # with evidence: an import (checked below) or, for C#, the namespace /
        # `using` scope. `new List<int>()` under `using System.Collections.Generic`
        # must not bind to an unrelated `Other.List`.
        stub_scope_hit = False
        if rc.get("via_stub") and rc.get("lang") == "csharp":
            if _csharp_stub_resolver is None:
                _csharp_stub_resolver = CsharpNameResolver(all_nodes, all_edges)
            caller_node = _csharp_stub_resolver.node_by_id.get(rc.get("caller_nid", ""))
            scoped = (
                _csharp_stub_resolver.resolve_label(callee, caller_node, str(rc.get("source_file", "")))
                if caller_node is not None else None
            )
            if scoped in candidates:
                candidates = [scoped]
                stub_scope_hit = True
        # Cross-language guard: never bind a call to a definition in a different
        # language family. Name-only matching was resolving a TSX callback passed
        # by name to a same-named Kotlin method in the Android half of the repo
        # (and a Python call to a Kotlin fun) — phantom edges the extraction spec
        # explicitly forbids. Candidates whose family is unknown (no source_file,
        # non-code nodes) are kept, preserving the previous permissive behavior;
        # real interop pairs (Kotlin↔Java, C↔C++↔ObjC, JS↔TS) share a family and
        # still resolve.
        caller_family = _lang_family(rc.get("source_file"))
        if caller_family is not None:
            candidates = [
                c for c in candidates
                if (candidate_family := _lang_family(nid_to_source_file.get(c))) is None
                or candidate_family == caller_family
            ]
            if not candidates:
                continue
        # Imported Go selectors carry exact package evidence. External package
        # calls yield no internal candidate instead of binding by bare name.
        go_exact_import = False
        if rc.get("language") == "go" and rc.get("import_path"):
            import_path = str(rc["import_path"])
            candidates = [
                candidate for candidate in candidates
                if _go_import_path_for_file(
                    nid_to_source_file.get(candidate, ""), root, _go_module_cache
                ) == import_path
            ]
            if not candidates:
                continue
            go_exact_import = True
        # An unqualified Elixir call can only reach the caller's own module
        # (resolved in-file by the extractor), Kernel, or a module imported or
        # used in the caller's lexical scope (the extractor records those as
        # `elixir_call_scope`). A same-named def in any other module is out of
        # scope: binding to it by name landed every migration's `table(:users)`
        # (Ecto.Migration, pulled in by `use`) on an unrelated Phoenix
        # component's `table/1` and made it the top god node (#4001).
        elixir_call_scope = rc.get("elixir_call_scope")
        if elixir_call_scope is not None:
            scope = set(elixir_call_scope)
            candidates = [
                candidate for candidate in candidates
                if _elixir_modules_by_file.get(nid_to_source_file.get(candidate, ""), set()) & scope
            ]
            if not candidates:
                continue
        caller = rc["caller_nid"]
        # Resolve the caller's file via the raw_call's own source_file string,
        # which is stable regardless of any caller_nid remap. An indirect
        # callback's caller_nid is the file node, whose id may have been
        # relativized after the raw_call was recorded, so a caller_nid lookup can
        # miss and (with the #1659 gate) drop a legitimately-imported callback.
        caller_file_nid = (
            sf_to_file_nid.get(str(rc.get("source_file", "")))
            or nid_to_file_nid.get(caller)
        )
        imported_symbols = file_to_symbol_imports.get(caller_file_nid, set())
        imported_modules = file_to_module_imports.get(caller_file_nid, set())
        if rc.get("kotlin_function_reference"):
            if _kotlin_reference_index is None:
                owner_of: dict[str, str] = {}
                supertypes: dict[str, list[str]] = {}
                for e in all_edges + list(resolution_context_edges or []):
                    if e.get("relation") == "method":
                        owner_of[e["target"]] = e["source"]
                    elif e.get("relation") in ("inherits", "implements"):
                        supertypes.setdefault(e["source"], []).append(e["target"])
                _kotlin_reference_index = (owner_of, supertypes)
            candidates = _kotlin_reference_candidates(
                candidates, caller, callee, _kotlin_reference_index, imported_symbols,
                {c for c in candidates
                 if nid_to_source_file.get(c) == str(rc.get("source_file", "")) and c not in _kotlin_reference_index[0]},
            )
            if not candidates:
                continue
        elif caller_family == "jvm":
            if _jvm_index is None:
                _jvm_index = _jvm_scope_index(all_nodes, all_edges)
            candidates = _jvm_reachable_candidates(
                candidates, caller, callee, _jvm_index, imported_symbols
            )
            if not candidates:
                continue

        def _has_import_evidence(candidate_id: str) -> bool:
            # Direct symbol import (`import { foo }`) is the strongest evidence:
            # the caller's file has an `imports` edge straight to this symbol.
            # A module import (`import './helper.js'`) confirms the caller pulled
            # in the file the candidate lives in.
            candidate_file_nid = nid_to_file_nid.get(candidate_id)
            return (
                candidate_id in imported_symbols
                or (candidate_file_nid is not None and candidate_file_nid in imported_modules)
            )

        # C#: an unqualified call binds to a member of the caller's own type
        # first. The extractor already does that in-file (#4252), but a partial
        # type's halves live in different files: after the merge they are one
        # type, and a same-named method elsewhere must not hide the other half's
        # member. Exactly one own-type candidate binds; a tie (overloads) falls
        # through to the generic tie-breakers unchanged.
        # A type calls for itself in a field or property initializer: its
        # `method` edge to the callee does not stand for that call.
        own_type_matches: list[str] = []
        type_calls_itself = False
        if rc.get("lang") == "csharp" and not rc.get("csharp_new"):
            if _csharp_method_owner is None:
                _csharp_method_owner = {
                    e["target"]: e["source"] for e in all_edges
                    if e.get("relation") == "method"
                }
            if _csharp_member_owner is None:
                # A property/indexer accessor's call: its type is the owner.
                _csharp_member_owner = {
                    e["target"]: e["source"] for e in all_edges
                    if e.get("relation") == "defines" and e.get("context") == "field"
                }
            caller_owner = _csharp_method_owner.get(caller, _csharp_member_owner.get(caller, caller))
            own_type_matches = [
                c for c in candidates if _csharp_method_owner.get(c) == caller_owner
            ]
            type_calls_itself = caller_owner == caller and bool(own_type_matches)

        if len(candidates) == 1:
            tgt = candidates[0]
            has_import_evidence = go_exact_import or _has_import_evidence(tgt)
        elif len(own_type_matches) == 1:
            tgt = own_type_matches[0]
            has_import_evidence = True
        else:
            # Ambiguous name (defined in 2+ files). Don't bail outright (#1219):
            # if the caller has explicit import evidence pointing at exactly one
            # of the candidates, that named import disambiguates unambiguously.
            # Prefer direct symbol-import matches; fall back to module-import
            # matches only when they too collapse to a single target. Without a
            # unique evidence-backed pick we skip, preserving the #543 guard
            # against over-connecting common short names (log, execute, find).
            symbol_matches = [c for c in candidates if c in imported_symbols]
            if len(symbol_matches) == 1:
                tgt = symbol_matches[0]
                has_import_evidence = True
            else:
                module_matches = [
                    c for c in candidates
                    if (cf := nid_to_file_nid.get(c)) is not None and cf in imported_modules
                ]
                if len(module_matches) == 1:
                    tgt = module_matches[0]
                    # Module-level import evidence only proves the caller pulled in
                    # the callee's source file, not that it imported this specific
                    # symbol. Promoting to EXTRACTED here falsely certifies a
                    # same-named symbol that was never actually imported (#2945).
                    has_import_evidence = False
                else:
                    # No unique import evidence. Instead of dropping the edge
                    # outright (which let a single same-named test mock erase the
                    # real call graph, #1553), apply the shared god-node
                    # tie-breakers (non-test preference, then path proximity).
                    # Resolve only if exactly one candidate survives; otherwise
                    # the #543/#1219 guard still holds and we skip.
                    # A qualified C# construction (`new Outer.Slot()`) names
                    # which Slot it means, and a proximity guess over the bare
                    # name ignores that: it takes the one Slot nested in a type
                    # called Outer, or no edge. A namespace qualifier matches no
                    # outer type and is left to _resolve_csharp_qualified_calls.
                    if rc.get("csharp_new") and rc.get("qualified_prefix"):
                        if _csharp_outer_type is None:
                            labels = {n["id"]: str(n.get("label", "")) for n in all_nodes}
                            _csharp_outer_type = {
                                e["target"]: labels.get(e["source"], "")
                                for e in all_edges if e.get("relation") == "contains"
                            }
                        outer = str(rc["qualified_prefix"]).rsplit(".", 1)[-1]
                        nested = [c for c in candidates if _csharp_outer_type.get(c) == outer]
                        if len(nested) != 1:
                            continue
                        tgt = nested[0]
                    else:
                        tgt = disambiguate_ambiguous_candidates(
                            candidates,
                            {c: nid_to_source_file.get(c, "") for c in candidates},
                            rc.get("source_file", ""),
                        )
                        if tgt is None:
                            continue
                    has_import_evidence = False
        # #4989: Python bare names resolve through the caller module's own
        # bindings. A builtin-named callee is only a project symbol when the
        # caller's file imports that exact symbol. Module-import evidence (the
        # caller imported some other name from the file defining a same-named
        # class) must NOT count: it used to promote `raise NotImplementedError`
        # to EXTRACTED against a package class the file never bound (#2945 is
        # the same distinction for confidence, this is the binding condition).
        # Without a direct import the name is the builtin, so prefer no edge.
        if (
            effective_suffix(str(rc.get("source_file", ""))) == ".py"
            and callee in _PYTHON_BUILTIN_NAMES
            and tgt not in imported_symbols
        ):
            continue
        # A source-less candidate is an unresolved external stub, not a
        # project-defined callable. It can remain a target of type/reference
        # edges, but a name-only call must not turn it into a cross-file calls
        # hub (#3156). Source-backed project definitions continue normally.
        if not nid_to_source_file.get(tgt):
            continue
        if rc.get("indirect"):
            # Cross-file indirect dispatch: a callback passed BY NAME
            # (`from .h import fn; pool.submit(fn)`, or listed in a dispatch
            # table). Resolved through the same single-definition / import-evidence
            # candidate logic as a direct call, but emitted as a distinct INFERRED
            # `indirect_call` and ONLY when the target is a real callable def —
            # never a same-named data symbol. Stays INFERRED even with import
            # evidence: the name is referenced as a value here, not invoked. Dedup
            # is call-aware (an existing direct `calls` edge pre-empts it; a benign
            # `imports` edge to the same symbol does NOT suppress it).
            if tgt != caller and (caller, tgt) not in call_like_pairs and tgt in callable_nids and tgt not in class_nids:
                call_like_pairs.add((caller, tgt))
                all_edges.append({
                    "source": caller,
                    "target": tgt,
                    "relation": "indirect_call",
                    "context": rc.get("context", "argument"),
                    "confidence": "INFERRED",
                    # 0.85, not 0.8: the rubric in references/extraction-spec.md
                    # is a discrete set {0.55, 0.65, 0.75, 0.85, 0.95} and 0.8 is
                    # not in it. Same tier, same meaning ("strong inference"),
                    # now a value the documented scale actually contains (#2813).
                    "confidence_score": 0.85,
                    "source_file": rc.get("source_file", ""),
                    "source_location": rc.get("source_location"),
                    "weight": 1.0,
                })
                call_edges[(caller, tgt, "indirect_call")] = all_edges[-1]
            elif (previous := call_edges.get((caller, tgt, "indirect_call"))) is not None:
                _fold_repeat_call_site(previous, rc, "INFERRED", 0.85)
            continue
        # #1659: a JS/TS DIRECT call with no import evidence is almost always an
        # unrelated same-named export in a package that was never imported — a
        # phantom cross-package edge (a 14-package monorepo had `platform` and
        # `sidecar` shown as depending on `registry-protocol` purely because it
        # exported generically-named symbols). JS/TS modules have no implicit
        # cross-module scope, so leave it unresolved rather than binding by name
        # alone. Other languages keep the #1553 single-candidate resolution:
        # C/C++ headers, Ruby autoload, and same-package implicit scope
        # legitimately call across files without an explicit import. Scoped to
        # direct calls: the indirect_call path above is already conservative
        # (INFERRED, callable-target-gated) and independent of import evidence.
        if not has_import_evidence and effective_suffix(str(rc.get("source_file", ""))) in _JS_TS_CALL_SUFFIXES:
            continue
        if rc.get("via_stub") and not (has_import_evidence or stub_scope_hit):
            continue
        # A C# `new X()` from a method that also names X in its signature
        # already has a `references` edge to X; only a call-like edge makes
        # this one redundant.
        # A JS/TS call in a module-level anonymous closure has the file node as its
        # caller (#3124), and the file node always has an `imports` edge to a
        # symbol it imports. The import is not the call, so it must not pre-empt it.
        js_file_call = (
            caller == caller_file_nid
            and effective_suffix(str(rc.get("source_file", ""))) in _JS_TS_CALL_SUFFIXES
        )
        taken = (
            call_like_pairs
            if rc.get("csharp_new") or type_calls_itself or js_file_call
            else existing_pairs
        )
        if tgt != caller and (caller, tgt) not in taken:
            existing_pairs.add((caller, tgt))
            call_like_pairs.add((caller, tgt))
            # Promote to EXTRACTED when there's a direct import edge from the
            # caller's file pointing at either the callee symbol itself or the
            # file the callee lives in.
            if has_import_evidence:
                confidence = "EXTRACTED"
                confidence_score = 1.0
            else:
                confidence = "INFERRED"
                # 0.85 rather than 0.8 — the rubric's INFERRED set is discrete
                # and does not contain 0.8 (#2813).
                confidence_score = 0.85
            _tgt_label = nid_to_label.get(tgt, "")
            is_rust_constructor = bool(
                str(rc.get("source_file", "")).endswith(".rs")
                and _tgt_label
                and not _tgt_label.endswith(")")
            )
            all_edges.append({
                "source": caller,
                "target": tgt,
                "relation": "references" if is_rust_constructor else "calls",
                "context": "constructor" if is_rust_constructor else "call",
                "confidence": confidence,
                "confidence_score": confidence_score,
                "source_file": rc.get("source_file", ""),
                "source_location": rc.get("source_location"),
                "weight": 1.0,
            })
            if not is_rust_constructor:
                call_edges[(caller, tgt, "calls")] = all_edges[-1]
        elif tgt != caller and (previous := call_edges.get((caller, tgt, "calls"))) is not None:
            _fold_repeat_call_site(previous, rc, "EXTRACTED" if has_import_evidence else "INFERRED",
                                   1.0 if has_import_evidence else 0.85)

    # Go: repoint intra-module `imports_from` edges from the synthetic
    # `go_pkg_<import path>` sink onto the imported package's file nodes.
    # extractors/go.py mints the sink from the raw import string with no module
    # lookup, so the edge never reaches a file and `affected` / reachability miss
    # every consumer that arrives through an import. The inverse mapping is one
    # dict away: _go_import_path_for_file (used above to bind qualified calls to
    # the exact package) gives every Go file its canonical import path. Stdlib
    # and external imports have no file here and stay sinks by design. (#3746)
    go_pkg_files: dict[str, list[str]] = {}
    for sf, fnid in sf_to_file_nid.items():
        if not sf.endswith(".go"):
            continue
        import_path = _go_import_path_for_file(sf, root, _go_module_cache)
        if import_path:
            go_pkg_files.setdefault(import_path, []).append(fnid)
    if go_pkg_files:
        go_pkg_sink_ids = {_make_id("go", "pkg", ip): ip for ip in go_pkg_files}
        rewritten_edges: list[dict] = []
        for e in all_edges:
            import_path = (
                go_pkg_sink_ids.get(e.get("target", ""))
                if e.get("relation") == "imports_from"
                else None
            )
            if import_path is None:
                rewritten_edges.append(e)
                continue
            for fnid in go_pkg_files[import_path]:
                if fnid == e["source"] or (e["source"], fnid) in existing_pairs:
                    continue
                repointed = dict(e)
                repointed["target"] = fnid
                rewritten_edges.append(repointed)
                existing_pairs.add((e["source"], fnid))
        all_edges[:] = rewritten_edges

    # Cross-file, language-specific member-call resolution. Runs after the shared
    # call pass so node ids/caller_nids are final; each pass is additive (only the
    # receiver-typed/qualified calls the shared pass skipped) with its own
    # single-definition god-node guard. Registered in graphify.resolver_registry so
    # a new language plugs in without editing this body (#1356 Swift, #1446 Python).
    #
    # #2437: on an incremental rebuild the resolvers must also see the unchanged
    # corpus — its nodes (types/methods, from resolution_nodes above) and its
    # persisted contains/method edges (resolution_context_edges) — or the
    # single-definition guards bail on every changed->unchanged member call. Run
    # them over SCRATCH lists that include the context, then keep only the fresh
    # results: raw_calls come solely from `paths`, so nothing sourced by an
    # unchanged file is ever emitted, and the ambiguity guards count the same
    # candidates a full build would (the context is the whole unchanged corpus).
    _stamp_python_fixture_paths(per_file, root)
    _laravel_set_scan_context(root)
    try:
        if resolution_context_nodes or resolution_context_edges:
            _rl_nodes = list(resolution_nodes)
            # A changed `_test.go` that declares a method on an unchanged file's Go struct
            # mints its own node for it, which `_fold_go_types_into_context` leaves alone
            # and which shadows the declaration's above. The field names live only on the
            # declaration (they hide promoted methods), so lend them to the scratch copy.
            _ctx_field_names = {
                n["id"]: n["_go_field_names"] for n in resolution_context_nodes or []
                if n.get("id") and isinstance(n.get("_go_field_names"), list)
            }
            if _ctx_field_names:
                _rl_nodes = [
                    {**n, "_go_field_names": _ctx_field_names[n["id"]]}
                    if n.get("id") in _ctx_field_names and not n.get("_go_field_names") else n
                    for n in _rl_nodes
                ]
            _rl_edges = all_edges + list(resolution_context_edges or [])
            _n0, _e0 = len(_rl_nodes), len(_rl_edges)
            _rl_before = list(_rl_nodes)
            run_language_resolvers(paths, per_file, _rl_nodes, _rl_edges)
            # A resolver may swap a node for an annotated copy in place (the Laravel props contract
            # and missing-key reports do), which the scratch list alone would swallow: carry each
            # swapped slot back onto the fresh node it replaced.
            _swapped = {
                id(old): new for old, new in zip(_rl_before, _rl_nodes[:_n0]) if old is not new
            }
            if _swapped:
                all_nodes[:] = [_swapped.get(id(n), n) for n in all_nodes]
            all_nodes.extend(_rl_nodes[_n0:])
            all_edges.extend(_rl_edges[_e0:])
        else:
            run_language_resolvers(paths, per_file, all_nodes, all_edges)
    finally:
        _laravel_clear_scan_context()
    # Records a resolver superseded (the legacy Blade stubs the Laravel view pass replaced).
    all_nodes[:] = [n for n in all_nodes if not n.get("_drop")]
    all_edges[:] = [e for e in all_edges if not e.get("_drop")]
    # Every call is resolved. Half of the corpus's rows are these.
    del all_raw_calls, per_file

    # A Rust `use` group keeps one edge per binding; its v8 edge only served the calls above.
    all_edges[:] = [e for e in all_edges if not e.pop("_rust_use_group", False)]
    # A PHP `Foo::class` the resolver could not tie to a declaration (or to an
    # explicit `use` import) still carries its written name: drop it rather than
    # keep a guessed edge. Unresolved type hints keep their legacy stub edge.
    all_edges[:] = [
        e for e in all_edges
        if not (e.get("_php_raw") and e.get("relation") == "references_constant")
    ]
    # A `use crate::m::f;` edge still pointing at its bare item placeholder
    # (`f`) after the resolution pass above never found `m`'s file this run.
    # An incremental rebuild later that adds exactly that file needs this
    # path to widen out to this edge's own importer (#5725), since a bare
    # item placeholder never otherwise carries its module name. Keep
    # `_rust_use_module_path` on such an edge instead of stripping it
    # unconditionally; a RESOLVED edge (real node id as its target) has
    # nothing left to widen toward, so it is stripped as before.
    # resolution_nodes, not all_nodes: on an incremental run the latter holds
    # only this run's changed files, so a target already resolved to a node
    # from the UNCHANGED corpus would otherwise look unresolved and keep the
    # path info forever.
    resolved_ids = {n["id"] for n in resolution_nodes if isinstance(n.get("id"), str) and n.get("source_file")}
    for e in all_edges:
        e.pop("_php_raw", None)
        e.pop("_rust_use_binding", None)
        e.pop("_rust_use_name", None)
        e.pop("_rust_pub_use", None)
        if e.get("target") in resolved_ids:
            e.pop("_rust_use_module_path", None)
    for n in all_nodes:
        n.pop("_rust_use_roots", None)

    # Relativize source_file fields so paths are portable across machines (#555).
    # When the node's id was itself minted from the absolute path, remap it to a
    # portable id and rewrite the edge endpoints that reference it.
    # ``_portable_out_of_root_sf`` is defined above, by ``id_remap`` (#2243).
    ext_id_remap: dict[str, str] = {}
    # General backstop closing the absolute-id leak CLASS (#2231/#2243): any
    # producer that minted an id or edge endpoint as _make_id(<absolute path>)
    # and was reached by no earlier remap (module-top-level raw_calls before
    # #2231, unstamped edges, regex-rescue stubs #2195, ...) still leaks the
    # machine/scan-path slug here. Instead of pattern-matching only the item's
    # OWN id, LEARN the absolute-derived key forms (as-written and resolved)
    # of every file that appears in the batch from the nodes' source_file, map
    # them to the file's canonical id — _file_node_id(rel) in-root, the
    # #1899/#2250 "ext" recipe out-of-root — and rewrite every node id and
    # edge endpoint through that map. Only absolute-derived ids are renamed to
    # their canonical form; a key already owned by a real (differently-minted)
    # node is never remapped, so no edge is fabricated toward a node it did
    # not already reference.
    owned_ids = {n.get("id") for n in all_nodes}
    # sf string -> (relativized source_file, canonical id, absolute-derived
    # key forms). Cached so the path work (resolve() hits the filesystem)
    # runs once per file, not once per node.
    _sf_forms: dict[str, tuple[str, str, tuple[str, ...]]] = {}

    def _sf_entry(sf: str, sf_path: Path) -> tuple[str, str, tuple[str, ...]]:
        cached = _sf_forms.get(sf)
        if cached is not None:
            return cached
        try:
            rel = sf_path.relative_to(root)
        except ValueError:
            # `root` was resolved above but sf_path was not: under a symlinked
            # scan path (macOS /var -> /private/var, a symlinked checkout) the
            # raw form is never "under" root, and the out-of-root branch kept
            # only the basename, so every page.tsx read as one file (#4624).
            # Retry with the DIRECTORY resolved before calling it out-of-root.
            # Only the parent: resolving the file itself would follow a file
            # symlink onto its target and merge the two sources (#2832).
            try:
                rel = (_resolved(sf_path.parent) / sf_path.name).relative_to(root)
            except (ValueError, OSError, RuntimeError):
                rel = None
        if rel is None:
            portable = _portable_out_of_root_sf(sf_path)
            canonical_id = _make_id("ext", portable)
            new_sf = portable
        else:
            # In-root: the same canonical repo-relative form the real file
            # node uses (_file_node_id), so the scan root can never leak into
            # a persisted id. Real file nodes were already remapped by the
            # #2169 pass, so only leftover absolute-derived ids match below
            # (belt-and-braces for #2195 regex-rescue stubs and friends).
            canonical_id = _file_node_id(rel)
            new_sf = rel.as_posix()
        try:
            sf_resolved = _resolve_cached(sf_path)
        except (OSError, RuntimeError):
            sf_resolved = sf_path
        # Learn the STEM (extension-dropped) forms too: symbol producers mint
        # compound ids as _make_id(_file_stem(path), name), so a node-less
        # absolute-derived endpoint arrives as <stem-key>_<symbol> and only
        # the stem prefix can identify the file it came from (#2262).
        key_set = {_make_id(str(sf_path)), _make_id(_file_stem(sf_path))}
        if _walked(sf_path) == sf_resolved or sf_resolved not in real_paths:
            key_set.update({_make_id(str(sf_resolved)), _make_id(_file_stem(sf_resolved))})
        keys = tuple(key_set)
        entry = (new_sf, canonical_id, keys)
        _sf_forms[sf] = entry
        return entry

    additional_evidence = [
        evidence for edge in all_edges if isinstance(edge.get("also_seen"), list)
        for evidence in edge["also_seen"] if isinstance(evidence, dict)
    ]
    for item in all_nodes + all_edges + additional_evidence:
        sf = item.get("source_file")
        if sf:
            sf_path = Path(sf)
            if sf_path.is_absolute():
                new_sf, canonical_id, keys = _sf_entry(str(sf), sf_path)
                if "id" in item:
                    for key in keys:
                        if key == canonical_id or key in ext_id_remap:
                            continue
                        if key in owned_ids and item.get("id") != key:
                            # The key is a real node's id minted some other way —
                            # renaming it (or edges onto it) would corrupt the graph.
                            # The node that owns it registers it itself when its own
                            # id IS the absolute-derived form (#2195 stub).
                            continue
                        ext_id_remap[key] = canonical_id
                item["source_file"] = new_sf
        df = item.get("definition_file")
        if df:
            df_path = Path(df)
            if df_path.is_absolute():
                new_df, _, _ = _sf_entry(str(df), df_path)
                item["definition_file"] = new_df
        # A parked member call records the call-SITE file (the .m), which differs
        # from the caller node's own source_file (often the .h) and so is not
        # relativized by the source_file arm above. Left absolute it leaks the
        # checkout path into graph.json and into the cross-repo edge built from it
        # (#3152 parking carries names only for the same reason). Relativize it
        # here, where the canonical source_file form is already computed.
        md = item.get("metadata")
        if isinstance(md, dict):
            for _pc in md.get(UNRESOLVED_CALLS_KEY) or ():
                _pf = isinstance(_pc, dict) and _pc.get("file")
                if _pf and Path(_pf).is_absolute():
                    _pc["file"], _, _ = _sf_entry(str(_pf), Path(_pf))

    if ext_id_remap:
        # Bash entrypoint ids are the file-level id + "__entry"
        # (extractors/bash.py); rewrite the suffixed form of any learned key
        # the same way so a script-invocation endpoint can't keep the slug.
        _ENTRY = "__entry"

        def _canon(nid: str) -> str:
            if nid in ext_id_remap:
                return ext_id_remap[nid]
            if nid.endswith(_ENTRY) and nid[: -len(_ENTRY)] in ext_id_remap:
                return ext_id_remap[nid[: -len(_ENTRY)]] + _ENTRY
            if nid not in owned_ids:
                # Node-less suffixed-compound endpoint (#2262): an id minted
                # as _make_id(<absolute stem>, <symbol>) by a producer that
                # never materialized the node. No node ever registers it, so
                # rewrite by longest learned prefix: the endpoint stays
                # dangling (no node is fabricated) but becomes
                # machine-portable. Ids owned by real nodes are never
                # touched (guard above), and only absolute-path-derived
                # prefixes are in ext_id_remap, so ordinary ids can't match.
                idx = nid.rfind("_")
                while idx > 0:
                    canonical = ext_id_remap.get(nid[:idx])
                    if canonical is not None:
                        return canonical + nid[idx:]
                    idx = nid.rfind("_", 0, idx)
            return nid

        for n in all_nodes:
            if n.get("id"):
                n["id"] = _canon(n["id"])
        for e in all_edges:
            if e.get("source"):
                e["source"] = _canon(e["source"])
            if e.get("target"):
                e["target"] = _canon(e["target"])

    # origin_file is an internal disambiguation hint (#1462): the colliding-id pass
    # above reads it to keep same-named cross-file stubs distinct, after which nothing
    # consumes it. Drop it from the returned nodes so it never ships into graph.json as
    # an absolute, machine-specific path — the same "no absolute paths in output"
    # contract that relativizes source_file just above (#555, #932). The per-file AST
    # cache keeps its own copy, which is what the colliding-id pass reads on a cache hit.
    for n in all_nodes:
        n.pop("origin_file", None)
    # `_callable` / `_callable_class` are deliberately NOT popped (#2438): they
    # persist into graph.json — the same underscore-provenance precedent as
    # `_origin` below — so an incremental rebuild can hand them back as
    # resolution context and the indirect_call callable guard keeps working for
    # targets in unchanged files. Callability is never inferred from a persisted
    # label (that would reintroduce the #1566/#2137 data-symbol false positives);
    # a graph written before the markers existed simply fails closed until its
    # files are re-extracted.

    # local_alias is a transient import-resolution hint (#2082), same shape as
    # target_file (#1814): it exists only so the module arm of
    # _resolve_python_member_calls (run above via run_language_resolvers) can
    # match an aliased receiver against the import edge it came from. Nothing
    # reads it after that pass runs, so drop it here rather than let an internal
    # local variable name ship into graph.json. Popped post-resolution, unlike
    # target_file (which _disambiguate_colliding_node_ids pops earlier in the
    # pipeline) — local_alias must survive until run_language_resolvers has run,
    # so it cannot be popped at that earlier point without breaking the fix.
    for e in all_edges:
        e.pop("local_alias", None)
        e.pop("_python_plain_import", None)
        e.pop("_python_plain_import_undotted", None)
        e.pop("_python_plain_import_dotted", None)
        e.pop("_python_import_rebound", None)
        # `_python_reexport_names` is deliberately NOT popped, like `_callable`
        # and `_cpp_include_proof`: an incremental rebuild hands it back on an
        # unchanged package __init__.py's import edges as resolution context,
        # so a changed file's `pkg.Name()` resolves as in a full build.

    # Tag AST provenance so the incremental watch rebuild can distinguish
    # AST-extracted nodes from semantic/LLM nodes. On a full re-extraction
    # the watcher drops any AST-marked node missing from the fresh output
    # even when its source file still exists (#1116). Edges carry the same
    # marker so edge eviction can be tier-scoped: re-extracting a source
    # replaces its AST edges without evicting the semantic edges the AST
    # pass cannot regenerate (#1865).
    for n in all_nodes:
        n["_origin"] = "ast"
    for e in all_edges:
        e["_origin"] = "ast"

    # Canonicalize source_file to POSIX on every node AND edge (#2625).
    #
    # Extractors build source_file from the Path they were handed, so a run
    # given RELATIVE inputs keeps the native separator on Windows. Only the
    # relativizing branch of _sf_entry above ever calls as_posix(), so a single
    # extraction could emit `src\lib\content.ts` and `src/pages/index.astro`
    # side by side. source_file is compared as a STRING downstream
    # (build._norm_source_file keying, _derive_prune_root, dedup, and
    # analyze.find_import_cycles, which matches an edge's source_file against a
    # node's by equality), so two spellings are two different files — the
    # fragmentation of #683, and the reason the CLI path (which passes an
    # explicit root) looked correct while the library entry point did not.
    #
    # Safe as a final pass: ids are minted through make_id, which collapses
    # every non-word character — `\` and `/` alike — to `_`, so canonicalizing
    # the separator here cannot desync an id from its source_file.
    #
    # PurePath is the NATIVE flavour on purpose: on POSIX a backslash is a legal
    # filename character and must be left alone, so this only rewrites paths on
    # the platform where `\` is actually a separator.
    for _item in (*all_nodes, *all_edges, *additional_evidence):
        _sf = _item.get("source_file")
        if _sf and "\\" in str(_sf):
            _item["source_file"] = PurePath(_sf).as_posix()
        _df = _item.get("definition_file")
        if _df and "\\" in str(_df):
            _item["definition_file"] = PurePath(_df).as_posix()

    # Move each Python/JS/TS/PHP/Ruby construction edge from the class onto its
    # explicit constructor (the Java rule, #1373). Runs on the fully resolved
    # edge list so both same-file and cross-file constructions are covered; the
    # resolution context supplies the class -> ctor map for files an incremental
    # rebuild left unchanged, so incremental and full rebuilds agree.
    _redirect_construction_calls_to_constructors(
        all_nodes, all_edges, resolution_context_nodes, resolution_context_edges
    )

    from .build import _fold_also_seen
    for edge in all_edges:
        if "also_seen" in edge:
            _fold_also_seen(edge, {})

    _stamp_cpp_condition_provenance(all_nodes, all_edges)

    # A sourceless stub can share its id with a definition in an unchanged file:
    # `v1.Node` and `Node` in `v1/types.go` are both `v1_node`. A full build keeps
    # the definition, but a returned stub replaced it when merged into the graph.
    if resolution_context_nodes:
        defined = {n.get("id") for n in resolution_context_nodes if n.get("source_file")}
        all_nodes[:] = [n for n in all_nodes if n.get("source_file") or n.get("id") not in defined]

    return {
        "nodes": all_nodes,
        "edges": all_edges,
        "input_tokens": 0,
        "output_tokens": 0,
        # Surfaces failed/empty AST sources to the CLI so the incremental
        # manifest does not freeze them as processed (#2543). Callers that
        # only read nodes/edges ignore this key.
        "failed_sources": _failed_sources,
        # Surfaces files the extractor declined by design (zero nodes but not a
        # failure) so the manifest can mark the emptiness intentional and the
        # #2543 heal stops re-queuing them every incremental (#2879).
        "skipped_sources": _skipped_sources,
        # Successful extraction (including deliberate declines) authorizes
        # replacement. A failed source must keep its last good contribution,
        # not turn a dispatch attempt into permission to delete it (#3411).
        "extracted_sources": [str(p) for p in paths if str(p) not in _failed_seen],
    }


# Keys of an extract() result that only steer the current run (#2543, #3411).
# They hold the absolute paths of this run's inputs, so a writer that dumps the
# raw extraction as graph.json (--no-cluster) must leave them out: they put the
# checkout path and OS username into the graph, and differ between the first
# build and a rebuild of the same tree.
RUN_ONLY_EXTRACTION_KEYS = frozenset({"extracted_sources", "failed_sources", "skipped_sources"})


def collect_files(target: Path, *, follow_symlinks: bool = False, root: Path | None = None) -> list[Path]:
    containment_root = root if root is not None else target
    from graphify.detect import _resolves_under_root
    if target.is_file():
        return [target] if _resolves_under_root(target, containment_root) else []
    _EXTENSIONS = set(_DISPATCH.keys())
    from graphify.detect import (
        _is_ignored,
        _is_installed_graphify_file,
        _is_noise_dir,
        _load_graphifyignore,
    )
    ignore_root = root if root is not None else target
    patterns = _load_graphifyignore(ignore_root)
    # Shared across all _is_ignored calls in this scan so ancestor-directory
    # results are memoised instead of re-evaluated per file.
    ignore_cache: dict[Path, bool] = {}

    def _ignored(p: Path) -> bool:
        return bool(patterns and _is_ignored(p, ignore_root, patterns, _cache=ignore_cache))

    if not follow_symlinks:
        # The old rglob filter rejected paths with a noise component anywhere,
        # including components of target itself — preserve that.
        if any(_is_noise_dir(part) for part in target.parts):
            return []
        # When negation (!) patterns exist, skip directory-level ignore pruning
        # so negated files inside ignored dirs can still be reached (same
        # conservatism as detect's scan walk).
        has_negation = any(pat.startswith("!") for _, pat in patterns)
        results: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(target):
            dp = Path(dirpath)
            dirnames[:] = [
                d for d in dirnames
                if not _is_noise_dir(d, dp)  # pass parent so "env"/"*_env" is marker-gated (#2058)
                and (has_negation or not _ignored(dp / d))
            ]
            for fname in filenames:
                p = dp / fname
                suffix = p.suffix
                if (suffix in _EXTENSIONS or suffix.lower() in _EXTENSIONS) and not _ignored(p) and not _is_installed_graphify_file(p) and _resolves_under_root(p, containment_root):
                    results.append(p)
        return sorted(results)
    # Walk with symlink following + cycle detection
    results = []
    for dirpath, dirnames, filenames in os.walk(target, followlinks=True):
        if os.path.islink(dirpath):
            real = os.path.realpath(dirpath)
            parent_real = os.path.realpath(os.path.dirname(dirpath))
            if parent_real == real or parent_real.startswith(real + os.sep):
                dirnames.clear()
                continue
        dp = Path(dirpath)
        dirnames[:] = [
            d for d in dirnames
            if not _is_noise_dir(d, dp)  # pass parent so "env"/"*_env" is marker-gated (#2058)
            and (not (dp / d).is_symlink() or _resolves_under_root(dp / d, containment_root))
        ]
        for fname in filenames:
            p = dp / fname
            suffix = p.suffix
            if (suffix in _EXTENSIONS or suffix.lower() in _EXTENSIONS) and not _ignored(p) and not _is_installed_graphify_file(p) and _resolves_under_root(p, containment_root):
                results.append(p)
    return sorted(results)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python -m graphify.extract <file_or_dir> ...", file=sys.stderr)
        sys.exit(1)

    paths: list[Path] = []
    for arg in sys.argv[1:]:
        paths.extend(collect_files(Path(arg)))

    result = extract(paths)
    print(json.dumps(result, indent=2))
