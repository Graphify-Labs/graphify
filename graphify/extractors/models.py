"""models — moved verbatim from graphify/extract.py."""
from __future__ import annotations

from typing import Any, Callable
from pathlib import Path
from dataclasses import dataclass, field


_WORKSPACE_PACKAGE_CACHE: dict[str, dict[str, Path]] = {}

_JS_CACHE_BYPASS_SUFFIXES = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte", ".ejs"}
_TsCallableScopeFacts = tuple[dict[str, tuple[int, int]], list[int], list[tuple[str, str, int]], list[tuple[str, str, int]]]

@dataclass
class LanguageConfig:
    ts_module: str                                   # e.g. "tree_sitter_python"
    ts_language_fn: str = "language"                 # attr to call: e.g. tslang.language()

    class_types: frozenset = frozenset()
    function_types: frozenset = frozenset()
    import_types: frozenset = frozenset()
    call_types: frozenset = frozenset()
    static_prop_types: frozenset = frozenset()
    helper_fn_names: frozenset = frozenset()
    container_bind_methods: frozenset = frozenset()
    event_listener_properties: frozenset = frozenset()

    # Name extraction
    name_field: str = "name"
    name_fallback_child_types: tuple = ()

    # Body detection
    body_field: str = "body"
    body_fallback_child_types: tuple = ()   # e.g. ("declaration_list", "compound_statement")

    # Call name extraction
    call_function_field: str = "function"           # field on call node for callee
    call_accessor_node_types: frozenset = frozenset()  # member/attribute nodes
    call_accessor_field: str = "attribute"          # field on accessor for method name
    call_accessor_object_field: str = ""            # field on accessor for the receiver/object

    # Stop recursion at these types in walk_calls
    function_boundary_types: frozenset = frozenset()

    # Import handler: called for import nodes instead of generic handling
    import_handler: Callable | None = None

    # Optional custom name resolver for functions (C, C++ declarator unwrapping)
    resolve_function_name_fn: Callable | None = None

    # Optional symbol name sanitizer for node ID generation (e.g. Ruby suffixed methods)
    sanitize_symbol_name_fn: Callable[[str], str] | None = None

    # Extra label formatting for functions: if True, functions get "name()" label
    function_label_parens: bool = True

    # Extra walk hook called after generic dispatch (for JS arrow functions, C# namespaces, etc.)
    extra_walk_fn: Callable | None = None

@dataclass(frozen=True)
class _SymbolDeclarationFact:
    file_path: Path
    name: str
    line: int

@dataclass(frozen=True)
class _SymbolImportFact:
    file_path: Path
    local_name: str
    target_path: Path
    imported_name: str
    line: int
    # The plain (unsalted) id of the function this import is local to, or None
    # for a module-level import. Only Python sets this: a function-local
    # `from m import x` binds `x` inside that function alone, so its alias
    # must not resolve a same-named call made from an unrelated sibling
    # function (#5421's second, deferred scenario). JS/TS imports are always
    # module-level, so their facts leave this None and match as before.
    scope_id: str | None = None
    # Module-level ESM value import, used for scoped TypeScript call resolution.
    runtime_module_binding: bool = False
    offset: int | None = None

@dataclass(frozen=True)
class _SymbolAliasFact:
    file_path: Path
    alias: str
    target_name: str
    line: int

@dataclass(frozen=True)
class _SymbolExportFact:
    file_path: Path
    exported_name: str
    line: int
    local_name: str | None = None
    target_path: Path | None = None
    target_name: str | None = None
    # `export type { X } from ...`: erased at compile time, so the re-export
    # edge it produces is stamped type_only and excluded from Import Cycles
    # (#3123). The fact itself still participates in symbol resolution - a
    # type import resolved through a type-only barrel is itself type-only.
    type_only: bool = False
    # An inline interface or type alias never contributes a runtime binding.
    type_declaration: bool = False

@dataclass(frozen=True)
class _StarExportFact:
    file_path: Path
    target_path: Path
    line: int
    type_only: bool = False

@dataclass(frozen=True)
class _NamespaceExportFact:
    file_path: Path
    exported_name: str
    target_path: Path
    line: int
    type_only: bool = False

@dataclass(frozen=True)
class _SymbolUseFact:
    file_path: Path
    source_id: str
    local_name: str
    relation: str
    context: str
    line: int
    scoped_import: tuple[Path, str] | None = None
    # Same-file `const alias = localFn` call, resolved against
    # js_module_function_lines instead of import bindings.
    scoped_local_function: bool = False
    offset: int | None = None

@dataclass
class _SymbolResolutionFacts:
    declarations: list[_SymbolDeclarationFact] = field(default_factory=list)
    imports: list[_SymbolImportFact] = field(default_factory=list)
    aliases: list[_SymbolAliasFact] = field(default_factory=list)
    exports: list[_SymbolExportFact] = field(default_factory=list)
    star_exports: list[_StarExportFact] = field(default_factory=list)
    namespace_exports: list[_NamespaceExportFact] = field(default_factory=list)
    uses: list[_SymbolUseFact] = field(default_factory=list)
    js_module_value_aliases: set[tuple[Path, str, str]] = field(default_factory=set)
    js_module_function_lines: set[tuple[Path, str, int]] = field(default_factory=set)
    python_scope_parents: dict[tuple[Path, str], str] = field(default_factory=dict)
    python_scope_definitions: dict[tuple[Path, str], set[str]] = field(default_factory=dict)
    python_scope_globals: dict[tuple[Path, str], set[str]] = field(default_factory=dict)
    python_scope_nonlocals: dict[tuple[Path, str], set[str]] = field(default_factory=dict)
    python_scope_events: dict[tuple[Path, str, str], list[tuple[int, str]]] = field(default_factory=dict)
    python_scope_imports: dict[tuple[Path, str, str, int], tuple[Path, str] | None] = field(default_factory=dict)
    python_import_regions: dict[tuple[Path, str, str, int], tuple[int, int]] = field(default_factory=dict)
    python_scope_invocations: dict[tuple[Path, str, str], list[int]] = field(default_factory=dict)
    python_scope_escapes: dict[tuple[Path, str, str], list[int]] = field(default_factory=dict)
    python_module_import_offsets: dict[tuple[Path, str], int] = field(default_factory=dict)
    python_class_import_offsets: set[tuple[Path, int]] = field(default_factory=set)

    # File-to-file submodule imports from `from pkg import submod` (#1146).
    # Each entry is (importing_file, submodule_file, line, local_name) -- local_name
    # is the binding introduced in the importing file: the alias when `from pkg
    # import submod as alias` is used, otherwise the submodule's own name (#2082).
    module_imports: list[tuple[Path, Path, int, str]] = field(default_factory=list)
