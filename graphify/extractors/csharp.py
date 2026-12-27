"""C# cross-file resolution.

The config-driven C# *extractor* (``extract_csharp`` → ``_extract_generic``)
still lives in ``graphify/extract.py``; per ``extractors/MIGRATION.md`` the
config-driven languages cannot be ported one-by-one until the shared
``_extract_generic`` core moves as its own coordinated batch. This module is
the C# home for the parts that *are* cleanly separable — today, the cross-file
type-reference resolver below — and is where ``extract_csharp`` will land when
the core migration happens.
"""
from __future__ import annotations

import html
from collections.abc import Iterable
from pathlib import Path

from graphify.extractors.base import _make_id
from graphify.paths import _path_proximity_winner
from graphify.rcfile import effective_suffix


def is_csharp_constructor_node(node: dict) -> bool:
    """A C# constructor node (instance, static or primary).

    A constructor carries its type's name but is reached only through `new`
    or a `: base(...)` / `: this(...)` initializer, never by that name, so the
    name-keyed call indexes leave it out.
    """
    metadata = node.get("metadata") or {}
    return (
        isinstance(metadata, dict)
        and metadata.get("kind") == "constructor"
        and effective_suffix(str(node.get("source_file") or "")) == ".cs"
    )


def is_csharp_explicit_interface_node(node: dict) -> bool:
    """A C# explicit interface implementation (``int IA.Get()``).

    It is reachable only through the interface, so the name-keyed call indexes
    leave it out; the interface member reaches it by dispatch.
    """
    metadata = node.get("metadata") or {}
    return (
        isinstance(metadata, dict)
        and bool(metadata.get("explicit_interface"))
        and effective_suffix(str(node.get("source_file") or "")) == ".cs"
    )


def _definition_sort_key(node: dict) -> tuple:
    """Deterministic order for duplicate definitions, compared by path segment.

    Comparing whole segments puts ``repo/...`` before ``repo-feature/...``
    (a plain string compare puts ``-`` before ``/``), so when nothing nearer
    decides, a reference from an unrelated folder binds to the canonical
    checkout rather than to a worktree twin.
    """
    return (
        str(node.get("source_file") or "").replace("\\", "/").split("/"),
        str(node.get("source_location") or ""),
        str(node.get("id") or ""),
    )


def _build_csharp_type_def_candidates(
    all_nodes: list[dict],
    all_edges: list[dict] | None = None,
) -> dict[tuple[str, str], list[tuple[str, str]]]:
    """Return ``(namespace, name) -> [(node_id, source_file), ...]`` C# type definitions.

    Candidates are sorted by source path segments, so element 0 is the
    deterministic default. A scan root can hold the same checkout twice (a repo and its
    worktree), giving a key several candidates.
    """
    non_type_ids: set[str] = set()

    if all_edges is not None:
        for edge in all_edges:
            rel = edge.get("relation")
            if rel in ("case_of", "defines", "method"):
                tgt = edge.get("_tgt") or edge.get("target")
                if isinstance(tgt, str):
                    non_type_ids.add(tgt)

    candidates: dict[tuple[str, str], list[dict]] = {}

    for node in all_nodes:
        if node.get("type") == "namespace":
            continue

        metadata = node.get("metadata") or {}
        if not isinstance(metadata, dict):
            metadata = {}

        if metadata.get("is_nested_type"):
            continue

        nid = node.get("id")
        label = node.get("label")

        if not (
            isinstance(nid, str)
            and nid
            and isinstance(label, str)
            and label
        ):
            continue

        if all_edges is not None and nid in non_type_ids:
            continue
        source_file = node.get("source_file")
        if not _is_cs_file(source_file) or node.get("file_type") != "code":
            continue
        if label.endswith(")") or label.startswith(".") or "." in label:
            continue
        namespace = metadata.get("namespace", "")
        if not isinstance(namespace, str):
            namespace = ""
        candidates.setdefault((namespace, label), []).append(node)

    return {
        key: [
            (node["id"], str(node.get("source_file") or ""))
            for node in sorted(nodes, key=_definition_sort_key)
        ]
        for key, nodes in candidates.items()
    }


def _build_csharp_type_def_index(
    all_nodes: list[dict],
    all_edges: list[dict] | None = None,
) -> dict[tuple[str, str], str]:
    """Return deterministic ``(namespace, name) -> node_id`` C# type definitions."""
    return {
        key: nodes[0][0]
        for key, nodes in _build_csharp_type_def_candidates(all_nodes, all_edges).items()
    }


def _pick_nearest_candidate(
    candidates: list[tuple[str, str]], referrer_file: str
) -> str:
    """Choose among twin definitions the one closest to ``referrer_file``.

    ``candidates`` is sorted, so element 0 is the default when proximity has no
    unique winner or there is nothing to compare against.
    """
    if len(candidates) > 1 and referrer_file:
        winner = _path_proximity_winner(referrer_file, dict(candidates))
        if winner:
            return winner
    return candidates[0][0]


def _with_context_definitions(all_nodes: list[dict], context: list[dict] | None) -> list[dict]:
    """Fresh nodes plus the unchanged corpus's; a fresh definition wins on an id clash."""
    if not context:
        return all_nodes
    defined = {n["id"] for n in all_nodes if n.get("id") and n.get("source_file")}
    return all_nodes + [n for n in context if n.get("id") and n["id"] not in defined]


def _strip_trailing_csharp_generic_args(target_fqn: str) -> str:
    target_fqn = target_fqn.strip()
    if not target_fqn.endswith(">"):
        return target_fqn
    depth = 0
    for index in range(len(target_fqn) - 1, -1, -1):
        char = target_fqn[index]
        if char == ">":
            depth += 1
        elif char == "<":
            depth -= 1
            if depth == 0:
                return target_fqn[:index].strip()
    return target_fqn


def _resolve_cross_file_csharp_imports(
    per_file: list[dict],
    paths: list[Path],
    all_nodes: list[dict],
    all_edges: list[dict],
    context_nodes: list[dict] | None = None,
    context_edges: list[dict] | None = None,
) -> None:
    """Re-point resolvable C# ``using`` import edges to canonical internal nodes.

    Namespace imports resolve only to canonical C# namespace nodes. Alias imports
    resolve only when the alias target's prefix is a known canonical namespace and
    the simple type name exists in the shared C# type-definition index. ``using
    static`` and nested type aliases remain deliberate gaps because they need
    member/nested-type modeling beyond this import pass.

    ``context_nodes``/``context_edges`` are the unchanged corpus of an
    incremental run: valid targets, never edited or returned.
    """
    _ = (per_file, paths)
    index_nodes = _with_context_definitions(all_nodes, context_nodes)
    index_edges = all_edges + context_edges if context_edges else all_edges
    namespace_id_by_label: dict[str, str] = {}
    namespace_candidates: dict[str, list[tuple[str, str]]] = {}
    for node in sorted(index_nodes, key=_definition_sort_key):
        if node.get("type") != "namespace":
            continue
        label = node.get("label")
        nid = node.get("id")
        if isinstance(label, str) and label and isinstance(nid, str) and nid:
            namespace_id_by_label.setdefault(label, nid)
            namespace_candidates.setdefault(label, []).append(
                (nid, str(node.get("source_file") or ""))
            )

    type_def_candidates = _build_csharp_type_def_candidates(index_nodes, index_edges)
    if not namespace_id_by_label and not type_def_candidates:
        return

    node_file_by_id = {
        node["id"]: str(node.get("source_file") or "")
        for node in all_nodes
        if isinstance(node.get("id"), str)
    }
    repointed_from: set[str] = set()
    for edge in all_edges:
        if edge.get("relation") != "imports":
            continue
        metadata = edge.get("metadata") or {}
        if not isinstance(metadata, dict):
            continue
        using_kind = metadata.get("using_kind")
        target_fqn = metadata.get("target_fqn")
        if not using_kind or not isinstance(target_fqn, str) or not target_fqn:
            continue

        resolved = None
        if using_kind == "namespace":
            candidates = namespace_candidates.get(target_fqn)
            if candidates:
                resolved = _pick_nearest_candidate(
                    candidates, node_file_by_id.get(edge.get("source"), "")
                )
        elif using_kind == "alias":
            base_fqn = _strip_trailing_csharp_generic_args(html.unescape(target_fqn))
            prefix, sep, name = base_fqn.rpartition(".")
            if sep and prefix in namespace_id_by_label:
                type_candidates = type_def_candidates.get((prefix, name))
                if type_candidates:
                    resolved = _pick_nearest_candidate(
                        type_candidates, node_file_by_id.get(edge.get("source"), "")
                    )

        old_target = edge.get("target")
        if resolved and resolved != old_target:
            edge["target"] = resolved
            if isinstance(old_target, str) and old_target:
                repointed_from.add(old_target)

    if not repointed_from:
        return

    still_referenced: set[str] = set()
    for edge in all_edges:
        still_referenced.add(edge.get("source"))
        still_referenced.add(edge.get("target"))
    all_nodes[:] = [
        node for node in all_nodes
        if node.get("id") not in repointed_from or node.get("id") in still_referenced
    ]


_DOTNET_SOURCE_EXTS = (".cs", ".razor", ".cshtml")


def _is_cs_file(value: object) -> bool:
    return isinstance(value, str) and effective_suffix(value) == ".cs"


def _is_dotnet_source_file(value: object) -> bool:
    return isinstance(value, str) and effective_suffix(value) in _DOTNET_SOURCE_EXTS


def _metadata(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _is_plain_csharp_name(text: str) -> bool:
    return bool(text) and not any(ch in text for ch in ".()") and not any(
        ch.isspace() for ch in text
    )


def bare_csharp_method_label(label: object, source_file: object) -> str | None:
    """Return the ``.Name()`` resolver form of a C# method label, else ``None``.

    Accepts both the extractor's bare ``.Name()`` and the owner-qualified
    ``Owner.Name()`` display form the graph build assigns (#4883). Extraction
    emits, and call resolution, interface dispatch, and the method-ghost index
    match on, the bare form, so anything reading labels back from a persisted
    graph normalizes through here. C# method and type names never contain a
    dot (an explicit interface implementation is still labeled ``.Build()``),
    so the split is unambiguous.
    """
    if not _is_cs_file(source_file) or not isinstance(label, str):
        return None
    if not label.endswith("()"):
        return None
    owner, dot, name = label[:-2].rpartition(".")
    if not dot or not _is_plain_csharp_name(name):
        return None
    if owner and not _is_plain_csharp_name(owner):
        return None
    return f".{name}()"


def bare_csharp_method_labels_in_nodes(nodes: list[dict]) -> list[dict]:
    """Copy of *nodes* with owner-qualified C# method labels reverted to ``.Name()``.

    Nodes that need no change are returned as-is; changed nodes are shallow
    copies, so the caller's list and dicts are never mutated.
    """
    out: list[dict] = []
    for node in nodes:
        label = node.get("label")
        bare = bare_csharp_method_label(label, node.get("source_file"))
        out.append(node if bare is None or bare == label else {**node, "label": bare})
    return out


def csharp_method_label_reassignments(
    nodes: Iterable[tuple[object, dict]],
    method_edges: Iterable[tuple[object, object]],
) -> dict[str, str]:
    """Return ``{method_id: "Owner.Name()"}`` display labels for C# methods (#4883).

    *nodes* are ``(id, attrs)`` pairs and *method_edges* are ``(owner_id,
    method_id)`` pairs from ``method`` edges. A method with zero or several
    distinct owner labels, or an owner whose label is not a plain type name,
    is omitted and keeps its bare ``.Name()`` label. Derived from the bare form,
    so applying it to already-qualified labels is a no-op.
    """
    owner_label_by_id: dict[str, str] = {}
    bare_by_id: dict[str, str] = {}
    for nid, attrs in nodes:
        if not isinstance(nid, str) or not isinstance(attrs, dict):
            continue
        label = attrs.get("label")
        source_file = attrs.get("source_file")
        if not isinstance(label, str) or not _is_cs_file(source_file):
            continue
        if _is_plain_csharp_name(label):
            owner_label_by_id[nid] = label
            continue
        bare = bare_csharp_method_label(label, source_file)
        if bare is not None:
            bare_by_id[nid] = bare

    owner_labels_by_method: dict[str, set[str | None]] = {}
    for owner, method in method_edges:
        if isinstance(owner, str) and isinstance(method, str) and method in bare_by_id:
            owner_labels_by_method.setdefault(method, set()).add(owner_label_by_id.get(owner))

    out: dict[str, str] = {}
    for method, owner_labels in owner_labels_by_method.items():
        if len(owner_labels) != 1:
            continue
        owner_label = next(iter(owner_labels))
        if owner_label is not None:
            out[method] = f"{owner_label}{bare_by_id[method]}"
    return out


class CsharpNameResolver:
    """Namespace/using/alias-aware C# simple-name resolution.

    Factored out of ``_resolve_csharp_type_references`` so the member-call pass
    (``_resolve_csharp_member_calls`` in ``graphify/extract.py``) can type a
    receiver with the same scoping rules the type-reference side already applies
    (the core of #1620), instead of bailing on any corpus-wide bare-name clash.

    Built from graph-stamped facts only: the ``(namespace, name)`` type-definition
    index plus the per-file ``using``/alias import edges (each carrying its lexical
    scope — ``("file", None)`` applies file-wide; ``("namespace", scope_id)``
    applies only where ``scope_id`` is in the referencing node's ``scope_chain``).
    """

    def __init__(self, all_nodes: list[dict], all_edges: list[dict]) -> None:
        self.node_by_id: dict[str, dict] = {
            node["id"]: node
            for node in all_nodes
            if isinstance(node.get("id"), str) and node.get("id")
        }
        self.type_def_candidates = _build_csharp_type_def_candidates(all_nodes, all_edges)
        self.known_namespaces = {
            node.get("label")
            for node in all_nodes
            if node.get("type") == "namespace" and isinstance(node.get("label"), str)
        }
        # Every namespace a C# file declares, with its enclosing namespaces:
        # `namespace A.B.C` declares `A` and `A.B` too.
        self.declared_namespaces: set[str] = set()
        for node in all_nodes:
            label = node.get("label")
            if (
                node.get("type") == "namespace"
                and isinstance(label, str)
                and label
                and _is_cs_file(node.get("source_file"))
            ):
                parts = label.split(".")
                for i in range(1, len(parts) + 1):
                    self.declared_namespaces.add(".".join(parts[:i]))

        self.namespace_usings_by_file: dict[str, list[tuple[str, str, str | None]]] = {}
        self.aliases_by_file: dict[str, dict[str, list[tuple[str, str, str | None]]]] = {}
        self.static_usings_by_file: dict[str, list[tuple[str, str, str | None]]] = {}
        self.nested_types_by_holder: dict[str, dict[str, str]] = {}
        self.base_types_by_holder: dict[str, list[str]] = {}
        # Lexical nesting, for simple-name lookup in enclosing types (C# 7.6.1):
        # nested type -> the type that declares it, and member -> its owning type.
        self.holder_of_type: dict[str, str] = {}
        self.owner_of_member: dict[str, str] = {}
        self._holder_nid_cache: dict[tuple[str, str], str | None] = {}

        for edge in all_edges:
            if edge.get("relation") != "imports":
                continue
            source_node = self.node_by_id.get(edge.get("source"))
            if not (
                source_node
                and isinstance(source_node.get("label"), str)
                and _is_dotnet_source_file(source_node.get("label"))
            ):
                continue
            source_file = source_node.get("source_file")
            if not _is_dotnet_source_file(source_file):
                continue
            metadata = _metadata(edge.get("metadata"))
            target_fqn = metadata.get("target_fqn")
            if not isinstance(target_fqn, str) or not target_fqn:
                continue
            scope_kind = metadata.get("scope_kind") or "file"
            scope_id = metadata.get("scope_id")
            using_kind = metadata.get("using_kind")
            if using_kind == "namespace":
                entry = (target_fqn, scope_kind, scope_id)
                bucket = self.namespace_usings_by_file.setdefault(source_file, [])
                if entry not in bucket:
                    bucket.append(entry)
            elif using_kind == "alias":
                alias = metadata.get("alias")
                if isinstance(alias, str) and alias:
                    entry = (target_fqn, scope_kind, scope_id)
                    bucket = self.aliases_by_file.setdefault(source_file, {}).setdefault(alias, [])
                    if entry not in bucket:
                        bucket.append(entry)
            elif using_kind == "static":
                entry = (target_fqn, scope_kind, scope_id)
                bucket = self.static_usings_by_file.setdefault(source_file, [])
                if entry not in bucket:
                    bucket.append(entry)

        nested_candidates: dict[tuple[str, str], dict[str, dict]] = {}
        for edge in all_edges:
            if edge.get("relation") == "inherits":
                holder_nid, base_nid = edge.get("source"), edge.get("target")
                if (
                    isinstance(holder_nid, str) and isinstance(base_nid, str)
                    and _is_cs_file(self.node_by_id.get(holder_nid, {}).get("source_file"))
                ):
                    self.base_types_by_holder.setdefault(holder_nid, []).append(base_nid)
            if edge.get("relation") == "method":
                owner_nid, member_nid = edge.get("source"), edge.get("target")
                if isinstance(owner_nid, str) and isinstance(member_nid, str):
                    self.owner_of_member.setdefault(member_nid, owner_nid)
                continue
            if edge.get("relation") != "contains":
                continue
            target_nid = edge.get("target")
            if not isinstance(target_nid, str) or not target_nid:
                continue
            target_node = self.node_by_id.get(target_nid)
            if not (
                target_node
                and target_node.get("file_type") == "code"
                and _metadata(target_node.get("metadata")).get("is_nested_type") is True
            ):
                continue
            label = target_node.get("label")
            if not isinstance(label, str) or not label:
                continue
            holder_nid = edge.get("source")
            if not isinstance(holder_nid, str) or not holder_nid:
                continue
            nested_candidates.setdefault((holder_nid, label), {})[target_nid] = target_node
            self.holder_of_type.setdefault(target_nid, holder_nid)

        for (holder_nid, label), node_dict in nested_candidates.items():
            canonical_nid = sorted(
                node_dict.values(),
                key=lambda n: (
                    str(n.get("source_file") or ""),
                    str(n.get("source_location") or ""),
                    str(n.get("id") or ""),
                ),
            )[0]["id"]
            self.nested_types_by_holder.setdefault(holder_nid, {})[label] = canonical_nid
        self.nested_type_labels = {
            label for nested in self.nested_types_by_holder.values() for label in nested
        }

    @staticmethod
    def _namespace(node: dict | None) -> str:
        metadata = _metadata((node or {}).get("metadata"))
        namespace = metadata.get("namespace", "")
        return namespace if isinstance(namespace, str) else ""

    @staticmethod
    def _scope_chain(node: dict) -> list[str]:
        chain = _metadata(node.get("metadata")).get("scope_chain")
        return chain if isinstance(chain, list) else []

    def _using_in_scope(self, scope_kind: str, scope_id: str | None, source_node: dict) -> bool:
        if scope_kind == "file":
            return True
        return scope_id is not None and scope_id in self._scope_chain(source_node)

    def _scopes_for(self, source_node: dict, source_file: str) -> list[str]:
        def _append_unique(items: list[str], value: str) -> None:
            if value not in items:
                items.append(value)

        scopes: list[str] = []
        _append_unique(scopes, self._namespace(source_node))
        _append_unique(scopes, "")
        for namespace, scope_kind, scope_id in self.namespace_usings_by_file.get(source_file, []):
            if self._using_in_scope(scope_kind, scope_id, source_node):
                _append_unique(scopes, namespace)
        return scopes

    def visible_namespaces(self, source_node: dict, source_file: str) -> list[set[str]]:
        """Namespaces visible to extension-method lookup, innermost level first.

        C# 12.8.10.3: for each enclosing namespace declaration — innermost first,
        ending with the compilation unit — consider that namespace and the
        ``using namespace`` directives declared at that level. A file-level
        using belongs to the compilation unit, so it is only considered at the
        outermost level; that is why an extension declared in an inner namespace
        wins over one imported at the top of the file (#4828).

        A namespace-scoped using is treated as visible at every level inside it.
        That is coarser than the spec but only ever adds candidates at a deeper
        level than the directive's own, and the caller drops ties.
        """
        chain = [part for part in self._namespace(source_node).split(".") if part]
        usings = self.namespace_usings_by_file.get(source_file, [])
        levels: list[set[str]] = []
        for i in range(len(chain), -1, -1):
            visible = {".".join(chain[:i])}
            for target_fqn, scope_kind, scope_id in usings:
                if scope_kind == "file":
                    if i == 0:
                        visible.add(target_fqn)
                elif self._using_in_scope(scope_kind, scope_id, source_node):
                    visible.add(target_fqn)
            levels.append(visible)
        return levels

    def _lookup_type(self, key: tuple[str, str], source_file: str) -> str | None:
        """Type id for ``(namespace, name)``, preferring the referrer's own checkout.

        A repo and its worktree hold twin copies of every type. The default
        candidate is the lowest source file, and ``-`` sorts before ``/``, so
        ``repo-feature/...`` would otherwise beat ``repo/...`` for everyone.
        """
        candidates = self.type_def_candidates.get(key)
        if not candidates:
            return None
        return _pick_nearest_candidate(candidates, source_file)

    def _resolve_alias(self, label: str, source_node: dict, source_file: str) -> str | None:
        hits = set()
        for target_fqn, scope_kind, scope_id in self.aliases_by_file.get(source_file, {}).get(label, []):
            if not self._using_in_scope(scope_kind, scope_id, source_node):
                continue
            base_fqn = _strip_trailing_csharp_generic_args(html.unescape(target_fqn))
            namespace, sep, simple_name = base_fqn.rpartition(".")
            if not sep:
                simple_name = namespace
                namespace = ""
            if not simple_name:
                continue
            hit = self._lookup_type((namespace, simple_name), source_file)
            if hit:
                hits.add(hit)
        return next(iter(hits)) if len(hits) == 1 else None

    def _resolve_nested_type(self, holder_nid: str, name: str) -> str | None:
        hits: set[str] = set()
        seen: set[str] = set()
        frontier = [holder_nid]
        while frontier:
            nid = frontier.pop()
            if nid in seen:
                continue
            seen.add(nid)
            node = self.node_by_id.get(nid)
            if not node or not _is_cs_file(node.get("source_file")):
                return None
            declared = self.nested_types_by_holder.get(nid, {}).get(name)
            if declared:
                hits.add(declared)
                continue
            frontier.extend(self.base_types_by_holder.get(nid, ()))
        return next(iter(hits)) if len(hits) == 1 else None

    def _enclosing_type_chain(self, source_node: dict) -> list[str]:
        """The types lexically enclosing ``source_node``, innermost first.

        For a member (method, constructor, ...) the chain starts at its owning type,
        for a type at the type itself: a field typed with the type's own nested type
        names that nested type. (A base list that named one of the type's own nested
        types would be a circular base, which C# rejects.)
        """
        nid = source_node.get("id")
        if not isinstance(nid, str):
            return []
        current = self.owner_of_member.get(nid, nid)
        chain = [current]
        seen = {current}
        while (holder := self.holder_of_type.get(current)) is not None and holder not in seen:
            chain.append(holder)
            seen.add(holder)
            current = holder
        return chain

    def _nested_type_hits(self, holder_nid: str, name: str) -> set[str] | None:
        """Nested types called ``name`` declared on ``holder_nid`` or inherited from its bases.

        None when the base walk reaches a type outside the corpus: the name may be
        declared there, so the lookup cannot tell.
        """
        hits: set[str] = set()
        seen: set[str] = set()
        frontier = [holder_nid]
        while frontier:
            nid = frontier.pop()
            if nid in seen:
                continue
            seen.add(nid)
            node = self.node_by_id.get(nid)
            if not node or not _is_cs_file(node.get("source_file")):
                return None
            declared = self.nested_types_by_holder.get(nid, {}).get(name)
            if declared:
                hits.add(declared)
                continue
            frontier.extend(self.base_types_by_holder.get(nid, ()))
        return hits

    def _resolve_in_enclosing_types(self, label: str, source_node: dict) -> tuple[str | None, bool]:
        """Resolve a simple type name against the nested types of the enclosing types.

        C# looks a simple name up in each enclosing type (and the types it inherits
        from) before it looks at namespaces, innermost first. So inside ``Outer`` a
        sibling nested type ``Base`` wins over a namespace-level ``Base``. Same
        verdict shape as ``resolve_type_name``.

        A level whose base chain leaves the corpus may declare the name out of
        sight; it is skipped and the walk goes on outward, as the namespace lookup
        after it would make the same assumption.
        """
        for holder_nid in self._enclosing_type_chain(source_node):
            hits = self._nested_type_hits(holder_nid, label)
            if hits is None:
                continue
            if len(hits) == 1:
                return next(iter(hits)), True
            if hits:
                return None, True
        return None, False

    def _resolve_holder_nid(self, target_fqn: str, source_file: str = "") -> str | None:
        base_fqn = _strip_trailing_csharp_generic_args(html.unescape(target_fqn)).strip()
        if not base_fqn:
            return None
        cache_key = (base_fqn, source_file)
        if cache_key in self._holder_nid_cache:
            return self._holder_nid_cache[cache_key]

        prefix, sep, name = base_fqn.rpartition(".")
        if not sep:
            nid = self._lookup_type(("", base_fqn), source_file)
            self._holder_nid_cache[cache_key] = nid
            return nid

        top_hit = self._lookup_type((prefix, name), source_file)
        if top_hit:
            self._holder_nid_cache[cache_key] = top_hit
            return top_hit

        parent_nid = self._resolve_holder_nid(prefix, source_file)
        if parent_nid:
            nested_hit = self._resolve_nested_type(parent_nid, name)
            if nested_hit:
                self._holder_nid_cache[cache_key] = nested_hit
                return nested_hit

        self._holder_nid_cache[cache_key] = None
        return None

    def resolve_type_name(
        self, label: str, source_node: dict, source_file: str
    ) -> tuple[str | None, bool]:
        """Resolve a simple type name to a definition node id, with a verdict.

        Returns ``(node_id, decisive)``:
          * ``(nid, True)`` — exactly one in-scope definition (or alias target).
          * ``(None, True)`` — the name is claimed by this file's scoping (an
            alias, or >1 in-scope candidates): genuinely ambiguous/unresolvable,
            the caller must NOT fall back to a looser corpus-wide match.
          * ``(None, False)`` — scoping knows nothing about the name; a caller
            may fall back (e.g. to the corpus-wide unique bare-name match).
        """
        if label.startswith("global::"):
            return self._resolve_holder_nid(label.removeprefix("global::"), source_file), True
        if "." in label:
            first, _, rest = label.partition(".")
            holder, decisive = self.resolve_type_name(first, source_node, source_file)
            if holder:
                for segment in rest.split("."):
                    holder = self._resolve_nested_type(holder, segment)
                    if holder is None:
                        break
                return holder, True
            if decisive and first not in self.aliases_by_file.get(source_file, {}):
                return None, True
            qualifier, _, name = label.rpartition(".")
            qualified = self.resolve_qualified(name, qualifier, source_node, source_file)
            if qualified:
                return qualified, True
            return (None if decisive else self._resolve_holder_nid(label, source_file)), True
        # Enclosing types come before anything a namespace declaration brings in,
        # `using` aliases included.
        enclosing_hit, enclosing_decisive = self._resolve_in_enclosing_types(label, source_node)
        if enclosing_decisive:
            return enclosing_hit, True
        if label in self.aliases_by_file.get(source_file, {}):
            return self._resolve_alias(label, source_node, source_file), True
        candidates: list[str] = []
        for namespace in self._scopes_for(source_node, source_file):
            hit = self._lookup_type((namespace, label), source_file)
            if hit and hit not in candidates:
                candidates.append(hit)
        for target_fqn, scope_kind, scope_id in self.static_usings_by_file.get(source_file, []):
            if self._using_in_scope(scope_kind, scope_id, source_node):
                holder_nid = self._resolve_holder_nid(target_fqn, source_file)
                if holder_nid:
                    hit = self.nested_types_by_holder.get(holder_nid, {}).get(label)
                    if hit and hit not in candidates:
                        candidates.append(hit)
        if len(candidates) == 1:
            return candidates[0], True
        if candidates:
            return None, True

        ns = self._namespace(source_node)
        if "." in ns:
            parts = ns.split(".")
            for i in range(len(parts) - 1, 0, -1):
                hit = self._lookup_type((".".join(parts[:i]), label), source_file)
                if hit:
                    return hit, True

        return None, False

    def resolve_receiver_type_path(
        self, segments: list[str], source_node: dict, source_file: str
    ) -> str | None:
        """The one type a dotted call receiver names, else None.

        ``segments`` is the receiver as written (``["Audio", "Mixer"]``,
        ``["Acme", "Systems", "Audio", "Mixer"]``); the caller has already
        ruled out a local, parameter, field or property named like the head.
        A head that is a type or alias in scope makes the rest a nested-type
        or alias path, by the rules of :meth:`resolve_type_name`. Otherwise
        the head is a namespace, looked up in each enclosing namespace of the
        caller from the innermost outwards, as C# does: the first level that
        declares it binds, and a type missing there is not looked for further
        out. A head that is both a type and a namespace here, or that any
        nested type in the corpus is named like (whether the head would
        otherwise read as a type or as a namespace), is left unresolved, since
        that precedence is not modelled.
        """
        if len(segments) < 2 or not all(segments):
            return None
        head = segments[0]
        if head in self.nested_type_labels:
            # A nested type of the caller's own, enclosing or base type hides
            # both an outer type and a namespace of that name. Nested types
            # are not in the scoped index, so that lookup cannot be made here.
            return None
        namespace_parts = [part for part in self._namespace(source_node).split(".") if part]
        head_is_namespace = False
        namespace_type: str | None = None
        for i in range(len(namespace_parts), -1, -1):
            if ".".join(namespace_parts[:i] + [head]) in self.declared_namespaces:
                head_is_namespace = True
                namespace_type = self._resolve_holder_nid(
                    ".".join(namespace_parts[:i] + segments), source_file
                )
                break
        head_type, decisive = self.resolve_type_name(head, source_node, source_file)
        if head_type or decisive:
            if head_is_namespace:
                return None
            resolved, _decisive = self.resolve_type_name(
                ".".join(segments), source_node, source_file
            )
            return resolved
        if not head_is_namespace:
            return None
        return namespace_type

    def static_using_holders(self, source_node: dict, source_file: str) -> list[str]:
        """Type ids of the ``using static`` directives in scope at ``source_node``."""
        holders: list[str] = []
        for target_fqn, scope_kind, scope_id in self.static_usings_by_file.get(source_file, []):
            if self._using_in_scope(scope_kind, scope_id, source_node):
                holder = self._resolve_holder_nid(target_fqn, source_file)
                if holder and holder not in holders:
                    holders.append(holder)
        return holders

    def resolve_label(self, label: str, source_node: dict, source_file: str) -> str | None:
        resolved, _decisive = self.resolve_type_name(label, source_node, source_file)
        return resolved

    def resolve_qualified(
        self, label: str, qualifier: object, source_node: dict, source_file: str
    ) -> str | None:
        # Sound qualified resolution: an in-scope alias for Q shadows the namespace Q. For a qualified
        # ref Q.label, look up (alias_target_namespace, label). If no in-scope alias, fall through to an
        # exact known namespace. Dangle on ambiguity / no hit / unknown qualifier.
        if not isinstance(qualifier, str) or not qualifier:
            return None
        in_scope = [
            entry for entry in self.aliases_by_file.get(source_file, {}).get(qualifier, [])
            if self._using_in_scope(entry[1], entry[2], source_node)
        ]
        if in_scope:
            hits = set()
            for target_fqn, _scope_kind, _scope_id in in_scope:
                alias_ns = _strip_trailing_csharp_generic_args(html.unescape(target_fqn))
                hit = self._lookup_type((alias_ns, label), source_file)
                if hit:
                    hits.add(hit)
            return next(iter(hits)) if len(hits) == 1 else None
        if qualifier in self.known_namespaces:
            return self._lookup_type((qualifier, label), source_file)
        return None


def _resolve_csharp_type_references(
    per_file: list[dict],
    paths: list[Path],
    all_nodes: list[dict],
    all_edges: list[dict],
    context_nodes: list[dict] | None = None,
    context_edges: list[dict] | None = None,
) -> None:
    """Arbitrate all C# ``inherits``/``implements``/``references`` targets.

    The extractor emits provisional same-file bindings and sourceless stubs. This
    pass is the single soundness gate: it uses only graph-stamped namespace/import
    facts, keeps a binding only when the referenced simple name resolves to one
    in-scope real type definition, and otherwise leaves the edge on a dangling stub.

    ``context_nodes``/``context_edges`` are the unchanged corpus of an
    incremental run. Without them a re-extracted file could bind only to types
    declared in the same batch, and every other base and type reference became
    a stub. They widen the index only: never edited or returned.
    """
    _ = (per_file, paths)

    resolver = CsharpNameResolver(
        _with_context_definitions(all_nodes, context_nodes),
        all_edges + context_edges if context_edges else all_edges,
    )
    node_by_id = resolver.node_by_id
    aliases_by_file = resolver.aliases_by_file

    def _resolve_label(label: str, source_node: dict, source_file: str) -> str | None:
        return resolver.resolve_label(label, source_node, source_file)

    def _resolve_qualified(label: str, qualifier: object, source_node: dict, source_file: str) -> str | None:
        return resolver.resolve_qualified(label, qualifier, source_node, source_file)

    def _is_placeholder(node: dict | None) -> bool:
        return bool(node) and not node.get("source_file")

    def _is_csharp_relevant_target(node: dict) -> bool:
        if node.get("type") == "namespace":
            return True
        source_file = node.get("source_file")
        return not source_file or _is_cs_file(source_file)

    def _label_for_type_ref_target(target_node: dict, source_file: str) -> str | None:
        label = target_node.get("label")
        if not isinstance(label, str) or not label:
            return None
        if not label.endswith(".cs"):
            return label

        stem = label[:-3]
        for alias in aliases_by_file.get(source_file, {}):
            if alias.lower() == stem.lower() or _make_id(alias) == _make_id(stem):
                return alias
        return stem or None

    # One canonical sourceless stub per undeclared type NAME, shared across every
    # file that references it (#4247). An external type the corpus uses but never
    # declares (`List`, `System.Type`, Unity's `VisualElement`) used to get a
    # separate per-file placeholder (`a_cs_list`, `b_cs_list`, ...) because the
    # extractor mints one provisional placeholder per file and the arbiter kept
    # whichever one each edge already pointed at. Coalesce them all onto a single
    # name-keyed stub so a query for the type returns one node that connects the
    # files sharing it.
    canonical_stub_by_label: dict[str, str] = {}

    def _canonical_stub_matches(nid: object, label: str) -> bool:
        node = node_by_id.get(nid)
        return _is_placeholder(node) and node.get("label") == label

    def _dangling_stub_id(label: str, current_target: object) -> str:
        cached = canonical_stub_by_label.get(label)
        if cached is not None:
            return cached

        stub_id = _make_id(label)
        # Never shadow a real (sourced) node or a differently-labelled node; a
        # placeholder already keyed by this bare name is reused as the canonical.
        if stub_id in node_by_id and not _canonical_stub_matches(stub_id, label):
            stub_id = _make_id("csharp_type_ref", label)
            suffix = 2
            while stub_id in node_by_id and not _canonical_stub_matches(stub_id, label):
                stub_id = _make_id("csharp_type_ref", label, str(suffix))
                suffix += 1

        if stub_id not in node_by_id:
            node = {
                "id": stub_id,
                "label": label,
                "file_type": "code",
                "source_file": "",
                "source_location": "",
            }
            all_nodes.append(node)
            node_by_id[stub_id] = node
        canonical_stub_by_label[label] = stub_id
        return stub_id

    REPOINT_RELATIONS = {"implements", "inherits", "references"}
    repointed_from: set[str] = set()
    for edge in all_edges:
        if edge.get("relation") not in REPOINT_RELATIONS:
            continue
        source_file = edge.get("source_file")
        if not _is_dotnet_source_file(source_file):
            continue
        source_node = node_by_id.get(edge.get("source"))
        target_node = node_by_id.get(edge.get("target"))
        if not source_node or not target_node:
            continue
        if not _is_csharp_relevant_target(target_node):
            continue
        metadata = _metadata(edge.get("metadata"))
        label = metadata.get("ref_token") or _label_for_type_ref_target(target_node, source_file)
        if not label:
            continue
        if metadata.get("qualified"):
            resolved = _resolve_qualified(label, metadata.get("ref_qualifier"), source_node, source_file)
        else:
            resolved = _resolve_label(label, source_node, source_file)
        target = edge.get("target")
        desired = resolved or _dangling_stub_id(label, target)
        if desired != target:
            edge["target"] = desired
            if isinstance(target, str) and _is_placeholder(target_node):
                repointed_from.add(target)

    if not repointed_from:
        return

    still_referenced: set[str] = set()
    for edge in all_edges:
        still_referenced.add(edge.get("source"))
        still_referenced.add(edge.get("target"))
    all_nodes[:] = [
        node for node in all_nodes
        if node.get("id") not in repointed_from or node.get("id") in still_referenced
    ]
