"""Cross-file resolver for Django URL route declarations.

``extract._stamp_django_url_routes`` mints raw_calls stamped with the route
facts of a ``urls.py`` file (``route_pattern`` / ``route_target`` /
``route_kind``, keys from :mod:`graphify.http_endpoints`). This pass composes
them across files: an ``include("api.urls")`` prefixes every ``path()`` stamp
in the one corpus file whose path ends ``api/urls.py`` (recursively for nested
includes, depth-capped, cycle-safe), each composed pattern mints-or-joins one
shared ``http_endpoint`` node, and the view the route names — resolved through
the urls.py's own import edges, never a bare same-name guess — gets a
``serves`` edge.

Fail-closed everywhere (house rule: a guessed relation is worse than a missing
one): a ``route_target`` module with zero or several candidate files, a view
name that is absent or ambiguous, and a ``re_path`` regex all mint at most an
endpoint node plus a name-only fact parked on it (``unresolved_view`` /
``unresolved_route``) and NO edge; a route whose parent include is ambiguous,
cyclic or too deep is skipped entirely — its true URL is unprovable, and a
bare compose would claim a root mount the evidence contradicts. A URLconf
mounted under several prefixes composes at EACH mount — every incoming
include entry is a real mount, not an ambiguity. Only stamps
from the current per-file batch are read, so every emitted edge is sourced by
a freshly extracted file (the incremental contract of the resolver registry).
Include prefixes are the one piece of context a child may inherit: each
include declaration is persisted as a ``urlconf_includes`` fact on the
parent's file node, and a batch reads those facts back from the (unchanged)
context nodes — a child-only incremental edit still composes its parent's
prefix, and a re-extracted parent replaces its own facts, so a removed
include stops prefixing at the next build.
"""
from __future__ import annotations

import posixpath

from .http_endpoints import (
    HTTP_RELATION_SERVES,
    KEY_ROUTE_KIND,
    KEY_ROUTE_PATTERN,
    KEY_ROUTE_TARGET,
    KEY_URLCONF_INCLUDES,
    ROUTE_KIND_INCLUDE,
    ROUTE_KIND_PATH,
    ROUTE_KIND_RE_PATH,
    edge_key_index,
    endpoint_edge,
    endpoint_index,
    find_or_mint_endpoint,
    normalize_pattern,
    park_endpoint_meta,
)

_MAX_INCLUDE_DEPTH = 8


def _posix(source_file: object) -> str:
    return str(source_file or "").replace("\\", "/")


def _member_of(label: object) -> str:
    """`devices()` / `.devices()` -> `devices`; any other label stays itself
    (a label without the call parens is a data/class node, never a view)."""
    text = str(label or "").strip()
    if text.startswith("."):
        text = text[1:]
    if text.endswith("()"):
        text = text[:-2]
    return text


def _is_file_node(node: dict) -> bool:
    """A corpus file node carries the file's basename as label (the shape both
    `_extract_generic` and the id remap leave on it); def/class nodes never do."""
    sf = node.get("source_file")
    if not sf:
        return False
    return str(node.get("label", "")) == posixpath.basename(_posix(sf))


def _module_suffix(module: str) -> str | None:
    """`api.urls` -> `api/urls.py` (dots to posix separators)."""
    parts = [part for part in module.split(".") if part]
    if not parts:
        return None
    return "/".join(parts) + ".py"


def _has_corpus_suffix(sf: str, suffix: str) -> bool:
    """`sf` is the suffix or ends with `<separator><suffix>` — a leading
    segment boundary, so `wapi/urls.py` does NOT match `api/urls.py`."""
    return sf == suffix or sf.endswith("/" + suffix)


def resolve_django_routes(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Compose Django url routes across files, mint endpoint nodes and serve
    edges. Mutates ``all_nodes`` / ``all_edges`` in place; idempotent (the
    duplicate-edge guard makes a second pass over the same batch a no-op)."""
    # Route stamps come only from the fresh per-file batch (urls.py extractions
    # mint them); context nodes contribute candidates, never stamps.
    stamps_by_file: dict[str, list[dict]] = {}
    for result in per_file:
        for rc in result.get("raw_calls") or []:
            kind = rc.get(KEY_ROUTE_KIND)
            if kind not in (ROUTE_KIND_PATH, ROUTE_KIND_RE_PATH, ROUTE_KIND_INCLUDE):
                continue
            if not rc.get("source_file"):
                continue
            if KEY_ROUTE_PATTERN not in rc:
                continue
            stamps_by_file.setdefault(_posix(rc["source_file"]), []).append(rc)
    if not stamps_by_file:
        return

    # Corpus indexes: file nodes (include targets and the urls.py's own anchor),
    # candidate modules per file (import edges carry the file node, a def node
    # for `from .views import devices`, or a foreign module sink id with no node
    # at all), and the function defs each file/module node contains.
    file_node_ids: dict[str, str] = {}
    node_by_id: dict[str, dict] = {}
    for node in all_nodes:
        if isinstance(node, dict) and node.get("id"):
            node_by_id[node["id"]] = node
            sf = _posix(node.get("source_file"))
            if sf and _is_file_node(node) and sf not in file_node_ids:
                file_node_ids[sf] = node["id"]
    import_targets: dict[str, list[tuple[str, "str | None"]]] = {}
    contained_defs: dict[str, dict[str, list[str]]] = {}
    for edge in all_edges:
        if not isinstance(edge, dict):
            continue
        relation = edge.get("relation")
        if relation in ("imports", "imports_from"):
            # (target id, local_alias or None): `from . import views as v`
            # carries its alias as transient edge metadata (#2082 marker), and
            # a dotted route target spells the module by that alias.
            alias = edge.get("local_alias")
            import_targets.setdefault(str(edge.get("source")), []).append(
                (str(edge.get("target")),
                 alias if isinstance(alias, str) and alias else None)
            )
        elif relation == "contains":
            parent = contained_defs.setdefault(str(edge.get("source")), {})
            child = node_by_id.get(str(edge.get("target")))
            if child is not None:
                parent.setdefault(_member_of(child.get("label")), []).append(child["id"])

    # include composition: every include stamp maps its module literal to
    # EXACTLY ONE corpus file (posix suffix match); zero candidates map to no
    # file at all, and >1 (ambiguous) records the suffix so the main loop
    # skips every file it could name — a bare compose would claim a root
    # mount the evidence contradicts.
    corpus_files = set(file_node_ids)
    include_into: dict[str, list[tuple[str, str]]] = {}

    def _record_include(child_sf: str, entry: tuple[str, str]) -> None:
        entries = include_into.setdefault(child_sf, [])
        # The same parent listed twice (a fresh stamp and the fact persisted
        # from an earlier build) must not read as two conflicting include
        # sites — collapse identical entries.
        if entry not in entries:
            entries.append(entry)

    fresh_facts: dict[str, list[dict]] = {sf: [] for sf in stamps_by_file}
    ambiguous_suffixes: set[str] = set()
    for sf, stamps in stamps_by_file.items():
        for rc in stamps:
            if rc.get(KEY_ROUTE_KIND) != ROUTE_KIND_INCLUDE:
                continue
            target = rc.get(KEY_ROUTE_TARGET)
            suffix = _module_suffix(str(target)) if target else None
            if suffix is None:
                continue
            pattern = str(rc.get(KEY_ROUTE_PATTERN) or "")
            matches = sorted(csf for csf in corpus_files if _has_corpus_suffix(csf, suffix))
            if len(matches) == 1:
                _record_include(matches[0], (sf, pattern))
            elif len(matches) > 1:
                # Ambiguous: the included file cannot be identified, so
                # neither its prefix nor its routes can — the main loop skips
                # every corpus file this suffix could name (a bare compose
                # would claim a root mount the evidence contradicts).
                ambiguous_suffixes.add(suffix)
            fact = {
                "pattern": pattern,
                "module": str(target),
                "source_file": sf,
                "source_location": rc.get("source_location"),
            }
            if fact not in fresh_facts[sf]:
                fresh_facts[sf].append(fact)

    # Persist the fresh facts on the parents' file nodes: a later child-only
    # incremental run carries the child's stamps but not the parent's, and the
    # fact on the node is what lets it compose the prefix. A re-extracted
    # parent is authoritative — its list is replaced, not appended to (an
    # include removed from it disappears with this write). A parent re-
    # extracted to zero route stamps emits no batch entry and keeps its
    # previous facts until the next full rebuild.
    for sf, facts in fresh_facts.items():
        nid = file_node_ids.get(sf)
        node = node_by_id.get(nid) if nid else None
        if node is None:
            continue  # no file node in this graph to anchor the fact on
        node.setdefault("metadata", {})[KEY_URLCONF_INCLUDES] = facts

    # Facts persisted by earlier builds (the context nodes of an incremental
    # run): the same compose-time uniqueness guards apply, and identical
    # entries with the fresh stamps collapse in ``_record_include``.
    for node in all_nodes:
        if not isinstance(node, dict):
            continue
        facts = (node.get("metadata") or {}).get(KEY_URLCONF_INCLUDES)
        if not facts:
            continue
        for fact in facts:
            if not isinstance(fact, dict):
                continue
            module = fact.get("module")
            suffix = _module_suffix(str(module)) if module else None
            if suffix is None:
                continue
            matches = sorted(csf for csf in corpus_files if _has_corpus_suffix(csf, suffix))
            if len(matches) == 1:
                _record_include(
                    matches[0],
                    (str(fact.get("source_file") or ""), str(fact.get("pattern") or "")),
                )
            elif len(matches) > 1:
                # The fact's module now matches several corpus files: the
                # include is ambiguous for those candidates exactly as a fresh
                # stamp's would be — their routes are skipped too, never
                # composed bare at the root.
                ambiguous_suffixes.add(suffix)
    prefix_memo: dict[str, "list[list[str]]"] = {}

    def _canonical_corpus_path(sf: str) -> str:
        """Fresh stamps carry absolute paths while stored context nodes carry
        root-relative ones (the shapes flip across builds): a fact recorded
        when the parent was fresh must still be found by a later run's chain
        lookup. A unique suffix match wins; anything ambiguous stays as
        written and the chain fails closed."""
        if sf in corpus_files:
            return sf
        cands = sorted(csf for csf in corpus_files
                       if sf.endswith("/" + csf) or csf.endswith("/" + sf))
        return cands[0] if len(cands) == 1 else sf

    def _prefix_chains(sf_raw: str, seen: frozenset) -> "list[list[str]] | None":
        """Every proven prefix chain above one urls.py file, outermost first.

        A URLconf mounted under several prefixes composes at EACH of them:
        every incoming include entry is a real mount (a module string that
        matches several candidate files never reaches this index — it parks in
        ``ambiguous_suffixes`` instead). None = no path is provable (every
        path cycles or hits the depth cap); the caller skips the route — a
        bare compose would claim a root mount the evidence contradicts."""
        sf = _canonical_corpus_path(sf_raw)
        if sf in prefix_memo:
            return prefix_memo[sf]
        if sf in seen or len(seen) >= _MAX_INCLUDE_DEPTH:
            result: "list[list[str]] | None" = None
        else:
            incoming = include_into.get(sf)
            if not incoming:
                # a top-level urls.py (or a parent outside the batch)
                chains: list[list[str]] = [[]]
            else:
                chains = []
                for parent_sf, pattern in sorted(incoming):
                    parent_chains = _prefix_chains(parent_sf, seen | {sf})
                    if parent_chains is None:
                        continue  # this mount is unprovable; another may not be
                    chains.extend([*parent_chain, pattern] for parent_chain in parent_chains)
            result = sorted(chains) if chains else None
        if result is not None:
            # Only proven chains are memoized: a failure depends on the
            # requesting path (seen/depth) while the key does not — caching
            # None would poison every shallow caller of a shared ancestor.
            # Residual (review-noted, pre-existing): in a genuinely CYCLIC
            # include graph a proven set can be pruned by the first caller's
            # seen — a missed chain there, never a wrong edge; cyclic URLconfs
            # are invalid in Django, and top-level resolution stays
            # authoritative for the routes it composes.
            prefix_memo[sf] = result
        return result

    existing = edge_key_index(all_edges)
    # One {id: node} index for the whole run: the per-call scan of the full
    # node list (incremental context included) was quadratic in calls × nodes.
    endpoint_idx = endpoint_index(all_nodes)
    for sf in sorted(stamps_by_file):
        urls_nid = file_node_ids.get(sf, "")
        for rc in stamps_by_file[sf]:
            kind = rc.get(KEY_ROUTE_KIND)
            if kind == ROUTE_KIND_INCLUDE:
                continue
            pattern = str(rc.get(KEY_ROUTE_PATTERN) or "")
            chains = _prefix_chains(sf, frozenset())
            if chains is None or any(
                _has_corpus_suffix(sf, fx) for fx in ambiguous_suffixes
            ):
                # The true URL is unprovable: a cyclic or too-deep parent
                # chain, or an ambiguous parent include. Skip the route
                # entirely — minting it bare would claim a root mount the
                # evidence contradicts and bind a view at a URL the route
                # never has.
                continue
            # Compose outermost-first: every include pattern segment plus the
            # route itself, separator-normalized on both sides of the join —
            # `path("api/", include("api.urls"))` + `"devices"` → `api/devices`.
            # A URLconf mounted under several prefixes composes at each.
            for chain in chains:
                composed = "/".join(
                    part.strip("/") for part in [*chain, pattern] if part.strip("/")
                )
                normalized, has_placeholder = normalize_pattern(composed)
                endpoint = find_or_mint_endpoint(
                    all_nodes,
                    normalized=normalized,
                    has_placeholder=has_placeholder,
                    source_file=sf,
                    source_location=rc.get("source_location"),
                    origin="backend",
                    index=endpoint_idx,
                )
                if kind == ROUTE_KIND_RE_PATH:
                    # A regex route normalizes to its literal shape only by luck;
                    # park the untrusted raw pattern and never bind a view.
                    park_endpoint_meta(endpoint, "unresolved_route", composed)
                    continue
                target = rc.get(KEY_ROUTE_TARGET)
                if not target:
                    continue  # route with no view written — nothing to bind, park nothing
                view_id = _resolve_view(
                    str(target), urls_nid, node_by_id, import_targets, contained_defs,
                )
                if view_id is None:
                    park_endpoint_meta(endpoint, "unresolved_view", str(target))
                    continue
                key = (endpoint["id"], view_id, HTTP_RELATION_SERVES)
                if key in existing:
                    continue
                existing.add(key)
                all_edges.append(endpoint_edge(
                    source=endpoint["id"],
                    target=view_id,
                    relation=HTTP_RELATION_SERVES,
                    source_file=sf,
                    source_location=rc.get("source_location"),
                ))


def _resolve_view(
    target: str,
    urls_nid: str,
    node_by_id: dict[str, dict],
    import_targets: dict[str, list[tuple[str, "str | None"]]],
    contained_defs: dict[str, dict[str, list[str]]],
) -> "str | None":
    """The node id of the view a route names, or None (fail closed).

    ``views.devices``: the module token must be imported by the urls.py itself
    (an ``imports``/``imports_from`` edge to a file node spelled ``views.py``
    or a module node spelled ``views``), and exactly one def with the member
    name must live under that module. A bare ``devices`` must be a def the
    urls.py imports (``from .views import devices``) or a def the urls.py
    declares itself. Everything else — classes (``DeviceView`` labels carry no
    call parens), missing or duplicated names, and same-named defs only
    elsewhere in the corpus — resolves to nothing.
    """
    if not urls_nid:
        return None
    candidates: list[str] = []
    if "." in target:
        module_token, member = target.rsplit(".", 1)
        if not module_token or not member:
            return None
        for imported, alias in import_targets.get(urls_nid, []):
            node = node_by_id.get(imported)
            if node is None:
                continue  # a foreign module sink id with no corpus node
            # `views.py` (file node) and `views` (module node) both spell a
            # single-token module; an aliased import (`from . import views as
            # v`) spells it by the alias on the edge's transient marker.
            stem = posixpath.splitext(str(node.get("label") or ""))[0]
            if stem == module_token or alias == module_token:
                candidates.extend(contained_defs.get(imported, {}).get(member, []))
            elif _has_corpus_suffix(
                _posix(node.get("source_file")),
                "/".join(module_token.split(".")) + ".py",
            ):
                # A package-qualified token (`api.views.devices`): the import
                # edge's own target file path carries the package, so the
                # suffix identifies it — still import evidence, never a
                # corpus-wide name search. Several matching targets stay
                # ambiguous and park the route.
                candidates.extend(contained_defs.get(imported, {}).get(member, []))
    else:
        # A bare name: the urls.py imported that def itself (edge target is the
        # def node), else the urls.py declares it locally. A same-named def
        # ANYWHERE ELSE in the corpus is a guess — the module's fail-closed
        # rule refuses it: an un-imported bare target is stale or synthetic,
        # and a confident serves edge to the wrong view is worse than a park.
        for imported, _alias in import_targets.get(urls_nid, []):
            node = node_by_id.get(imported)
            if node is not None and _member_of(node.get("label")) == target:
                candidates.append(imported)
        if not candidates:
            candidates.extend(contained_defs.get(urls_nid, {}).get(target, []))
    unique = sorted(set(candidates))
    return unique[0] if len(unique) == 1 else None
