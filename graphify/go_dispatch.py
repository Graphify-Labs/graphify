"""Member-level interface dispatch for Go.

`d.provider.GetWithDataSource()` where `provider` is a `pluginContextProvider`
resolves to the interface's own `.GetWithDataSource()` requirement, because that
is what the call site names. The concrete `Provider.GetWithDataSource()` is a
separate node, and nothing joins the two, so a directed walk stops at the
interface — the Go twin of the C# gap #3003 closed.

C# and Swift feed `graphify.interface_dispatch` with the `implements` edges
their extractors read off a declaration. Go has no such declaration: a type
implements an interface by having its methods. So this pass infers the pairs
from method sets and hands them to the shared mechanism, which does the rest
(per-method `dispatches_to` at INFERRED, 0.85 / 0.75 / 0.65 by implementer
count, the single-owner guard). The inferred `implements` pairs only feed the
mechanism; they are not added to the graph.

A named type T implements interface I here when T's methods (value and
pointer receivers alike: the extractor hangs both off T's node) include every
method name I requires. When both signatures are available, their parameter
counts, result counts and variadic flags must also agree. A parameter or
result rules out a match only when both types are known and differ. Other guards:

- Both ends are declared in a `.go` file, as in the C# and Swift passes.
- An interface with no methods (`interface{}`, `any`) or only a type set is
  skipped: every type satisfies the first, and the second is a generics
  constraint, not something a call goes through.
- An interface that embeds another is used only when every embedded interface
  is declared in the corpus, with its methods counted in. `io.Reader` and
  other external interfaces have unknown methods, so such an interface is
  skipped rather than matched on part of its method set.
- An unexported method name (`run()`) can only be implemented in the
  interface's own package, so only types in the same directory count.
- An interface matched by more than `_MAX_IMPLICIT_IMPLEMENTERS` types is
  skipped. A lone common name (`Close`, `String`) can match unrelated types
  even with the same signature. The builtin
  `error` and `fmt.Stringer` are not in the corpus, so they never match; a
  local redeclaration of either is matched like any other interface.

Struct embedding is not followed: a type whose method comes from an embedded
field does not own that method node, so it is not matched.
"""
from __future__ import annotations

from pathlib import PurePath

from graphify.extractors.go import _GO_PREDECLARED_TYPES
from graphify.interface_dispatch import (
    declared_in,
    method_label,
    resolve_interface_dispatch,
)

_GO_SUFFIXES = (".go",)

# Past this many structural implementers an interface is skipped, not truncated:
# which ten to keep would be arbitrary.
_MAX_IMPLICIT_IMPLEMENTERS = 10

_MethodShape = tuple[int | str | None, ...]
_BUILTIN_ALIASES = {"byte": "uint8", "rune": "int32"}


def _method_shape(node: dict, package: PurePath, shadowed: set[tuple[PurePath, str]]) -> _MethodShape | None:
    """Resolve predeclared aliases only after seeing sibling files in the package."""
    shape = node.get("_go_method_shape")
    if not isinstance(shape, list) or len(shape) < 3 or not all(isinstance(v, int) for v in shape[:3]):
        return None
    normalized = shape[:3]
    for slot in shape[3:]:
        if not isinstance(slot, str):
            normalized.append(None)
            continue
        name = slot.lstrip("*[]")
        canonical = _BUILTIN_ALIASES.get(name, name)
        normalized.append(None if (package, name) in shadowed else slot.removesuffix(name) + canonical)
    return tuple(normalized)


def _compatible(required: _MethodShape | None, provided: _MethodShape | None) -> bool:
    if required is None or provided is None:
        return True
    # Older graphs have only the first three entries (counts and variadic flag).
    # Unknown slots do not prevent comparing the other positions.
    return all(a is None or b is None or a == b for a, b in zip(required, provided))


def _is_go_interface(node: dict | None) -> bool:
    meta = (node or {}).get("metadata")
    return isinstance(meta, dict) and meta.get("language") == "go" and meta.get("kind") == "interface"


def refreshed_go_methods(result: dict, context_nodes: list[dict], context_edges: list[dict]) -> set[str]:
    """The Go pass recomputes dispatch across fresh AND unchanged methods.

    The saved edge belongs to the implementation file. When only an interface
    changes, a now-incompatible edge would otherwise survive both merge paths.
    Only retire old edges within this run's live, successfully resolved scope.
    """
    if not context_nodes or result.get("failed_sources") or result.get("skipped_sources"):
        return set()
    from graphify.rcfile import effective_suffix

    if not any(effective_suffix(p) in _GO_SUFFIXES for p in result.get("extracted_sources", ())):
        return set()
    # The resolver also matches methods by name when an old graph or an
    # incomplete declaration supplies no signature. Use the same ownership edges.
    method_ids = {
        edge.get("target") for edges in (context_edges, result["edges"]) for edge in edges
        if edge.get("relation") == "method"
    }
    return {
        node["id"] for nodes in (context_nodes, result["nodes"]) for node in nodes
        if node["id"] in method_ids and declared_in(node, _GO_SUFFIXES) and method_label(node)
    }


def resolve_go_interface_dispatch(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Link each Go interface method to the methods of every type that satisfies the interface."""
    interfaces = {n.get("id"): n for n in all_nodes if _is_go_interface(n) and declared_in(n, _GO_SUFFIXES)}
    if not interfaces:
        return
    node_by_id = {n.get("id"): n for n in all_nodes}

    fresh_dirs = {
        table["path"]: PurePath(table["dispatch_dir"]) for result in per_file
        if (table := result.get("go_type_table")) and table.get("dispatch_dir")
    }

    def package_of(node: dict) -> PurePath:
        source = node["source_file"]
        return fresh_dirs.get(source) or PurePath(source).parent

    shadowed = {
        (package_of(n), n["label"]) for n in all_nodes
        if n.get("_callable_class") and n.get("label") in _GO_PREDECLARED_TYPES and declared_in(n, _GO_SUFFIXES)
    }

    methods: dict[str, dict[str, _MethodShape | None]] = {}
    embeds: dict[str, set[str]] = {}
    type_set_constrained: set[str] = set()
    for e in all_edges:
        rel, source = e.get("relation"), e.get("source")
        if rel == "method":
            mnode = node_by_id.get(e.get("target"))
            if mnode is not None and declared_in(mnode, _GO_SUFFIXES) and method_label(mnode):
                shape = _method_shape(mnode, package_of(mnode), shadowed)
                methods.setdefault(source, {})[method_label(mnode)] = shape
        elif source in interfaces and rel == "embeds":
            embeds.setdefault(source, set()).add(e.get("target"))
        elif source in interfaces and rel == "references" and e.get("context") == "type_constraint":
            type_set_constrained.add(source)

    def required(iface: str, visiting: frozenset[str] = frozenset()) -> set[tuple[str, _MethodShape | None]] | None:
        # None: the method set is not fully known (an embedded interface outside
        # the corpus, or an embedding cycle, which Go rejects anyway).
        # Embedding may repeat a method under an alias. Keep both signatures
        # so an unknown slot cannot overwrite a known one in either order.
        requirements = set(methods.get(iface, {}).items())
        for embedded in embeds.get(iface, ()):
            if embedded not in interfaces or embedded in visiting:
                return None
            inner = required(embedded, visiting | {iface})
            if inner is None:
                return None
            requirements.update(inner)
        return requirements

    candidates = {
        owner: provided for owner, provided in methods.items()
        if owner not in interfaces and declared_in(node_by_id.get(owner), _GO_SUFFIXES)
    }
    inferred: list[dict] = []
    for iface, iface_node in interfaces.items():
        if iface in type_set_constrained or not methods.get(iface):
            continue
        needed = required(iface)
        if not needed:
            continue
        package = package_of(iface_node)
        names = {name for name, _ in needed}
        same_package_only = any(not name[:1].isupper() for name in names)
        impls = [
            owner for owner, provided in candidates.items()
            if names <= provided.keys()
            and all(_compatible(shape, provided[name]) for name, shape in needed)
            and (not same_package_only or package_of(node_by_id[owner]) == package)
        ]
        if 0 < len(impls) <= _MAX_IMPLICIT_IMPLEMENTERS:
            inferred.extend({"source": impl, "target": iface, "relation": "implements"} for impl in impls)
    if not inferred:
        return

    # The shared resolver reads `implements` from the edge list it is given and
    # appends its `dispatches_to` edges to that list; keep only the latter.
    edges = all_edges + inferred
    resolve_interface_dispatch(per_file, all_nodes, edges, suffixes=_GO_SUFFIXES)
    all_edges.extend(edges[len(all_edges) + len(inferred):])
