"""Shared contract for HTTP endpoint linking.

Django ``urls.py`` route declarations and frontend ``fetch``/``axios`` call sites
never meet in a static call graph: the frontend issues a string literal
(``fetch('/api/devices')``) and the backend binds strings to views
(``path("devices", views.devices)``). ``_DISPATCH``-driven extractors therefore
stamp these literals onto ``raw_calls`` (established precedent: markdown raw_calls
carry ``language``/``path``/``qualifiers``; ``_dynamic_import_js`` reads
``import('...')`` string arguments), and two ``LanguageResolver`` passes consume the
stamps. Each pass mints one deterministic ``http_endpoint`` node per *normalized*
URL pattern with an id derived from the pattern's hash (terraform ``_scope_id``
precedent: ``make_id`` folds case and punctuation, which must not merge
``api/a-b`` with ``api/a_b``). A frontend call and the backend route that serves it
then meet at the same node instead of an unhopped gap.
"""
from __future__ import annotations

import hashlib
import re

from .ids import make_id

HTTP_ENDPOINT_TYPE = "http_endpoint"
HTTP_RELATION_CALLS = "calls_endpoint"
HTTP_RELATION_SERVES = "serves"
HTTP_CONTEXT = "http"

# Corpus suffixes the frontend resolver reacts to. ``_JS_TS_SUFFIXES`` (extract.py)
# deliberately omits .svelte/.vue/.astro, all of which route through the JS/TS
# configs via ``extract_svelte``/``extract_vue``/``extract_astro``; this set covers
# every web suffix whose extractor can stamp an HTTP call.
HTTP_CALL_SUFFIXES = frozenset(
    {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".svelte", ".vue", ".astro"}
)

# Plain global callees whose first string argument is a URL (config-gated on the
# JS/TS language configs so other languages never pay for the scan).
HTTP_GLOBAL_CALLEES = frozenset({"fetch"})

# Member calls (``receiver.method(...)``) whose first string argument is a URL. The
# receiver must also match ``HTTP_MEMBER_RECEIVERS``; anything else is not guessed.
HTTP_MEMBER_CALLEES = frozenset({"get", "post", "put", "patch", "delete", "request"})
HTTP_MEMBER_RECEIVERS = frozenset({"axios"})
# The member verbs whose callee name IS the HTTP method (``axios.post`` -> POST).
# ``request`` names no verb and is deliberately absent: its method (if any) comes
# from the init object, and an unstamped call defaults to GET — which is exactly
# ``axios.request``'s own default.
HTTP_VERB_METHODS = {
    "get": "GET",
    "post": "POST",
    "put": "PUT",
    "patch": "PATCH",
    "delete": "DELETE",
}

# raw_call stamp keys (names only, never node ids — parking-hall rule).
KEY_ROUTE_PATTERN = "route_pattern"
KEY_ROUTE_TARGET = "route_target"
KEY_ROUTE_KIND = "route_kind"
KEY_HTTP_URL = "http_url"
KEY_HTTP_METHOD = "http_method"

ROUTE_KIND_PATH = "path"
ROUTE_KIND_INCLUDE = "include"
ROUTE_KIND_RE_PATH = "re_path"

# Node-metadata key (not a raw_call stamp): resolver-written ``include()``
# facts on a urls.py file node — one entry per declaration (``pattern`` /
# ``module`` / ``source_file`` / ``source_location``), carried through the
# incremental context projection (watch.py/cli.py) so a child-only run can
# compose the parent's prefix without the parent's stamp in its batch.
KEY_URLCONF_INCLUDES = "urlconf_includes"

# A Django path converter: <name>, <int:pk>, <slug:x>, ... (no nesting in practice).
_DJANGO_ARG = re.compile(r"<[^<>]*>")
# A JS template substitution: ${...} (non-greedy to the closing brace).
_JS_TEMPLATE_ARG = re.compile(r"\$\{[^}]*\}")
# A regex named group: Python `(?P<name>...)` / `(?<name>...)`, JS `(?<name>...)`.
# The group stands in for one path segment, exactly like a placeholder; it is
# collapsed BEFORE query-string stripping (its `?` is regex syntax) and before
# the Django-converter regex below would otherwise half-eat `(?P<pk>...)` into a
# mangled `(?p{param}...)` that can never meet a frontend literal. The group
# body may nest one level of parentheses (`(?P<x>(\d+|y))`); deeper nesting
# stays intact and the route parks name-only, as re_path always does.
_REGEX_GROUP = re.compile(
    r"\(\?[a-z]?<[^>]*>(?:[^()]|\([^()]*\))*\)", re.IGNORECASE
)

_PLACEHOLDER = "{param}"


def normalize_pattern(raw: str) -> tuple[str, bool]:
    """Reduce a URL or route pattern to the canonical shared form.

    Returns ``(normalized, has_placeholder)``. Frontend literals and backend
    (composed) routes that describe the same endpoint normalize to the same string:
    query strings and fragments are dropped, leading/trailing slashes and regex
    anchors are stripped, paths keep their case (Django routing is
    case-sensitive — merging ``/admin/`` with ``/Admin/`` would link a call to
    a view that never serves it), and every kind of parameter
    placeholder (Django converters, regex named groups, JS template
    substitutions) collapses to one positional token, so ``/api/runs/${id}`` and
    ``api/`` + ``runs/<int:pk>`` match.
    """
    s = raw.strip()
    placeholder = False
    # Template substitutions collapse BEFORE query/fragment stripping: a `?`
    # or `#` inside `${...}` is pattern text, not a query separator.
    if "${" in s:
        s = _JS_TEMPLATE_ARG.sub(_PLACEHOLDER, s)
        placeholder = True
    # Named regex groups collapse for the same reason: the `?` of
    # `(?P<name>...)` / `(?<name>...)` is regex syntax, not a query start, and
    # the group stands in for one path segment, exactly like a placeholder.
    grouped = _REGEX_GROUP.sub(_PLACEHOLDER, s)
    if grouped != s:
        s = grouped
        placeholder = True
    s = s.split("?", 1)[0].split("#", 1)[0]
    s = s.lstrip("^").rstrip("$")
    s = s.strip("/")
    if "<" in s:
        s = _DJANGO_ARG.sub(_PLACEHOLDER, s)
        placeholder = True
    return s, placeholder or _PLACEHOLDER in s


def endpoint_id(normalized: str) -> str:
    """Deterministic node id for a normalized pattern, stable from both resolvers."""
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return make_id("http_endpoint", digest)


def endpoint_node(
    normalized: str,
    *,
    source_file: str,
    source_location: str | None,
    origin: str,
    methods: list[str] | tuple[str, ...] = (),
    has_placeholder: bool = False,
) -> dict:
    """Build the shared endpoint node (``file_type`` stays ``"code"`` so
    ``dedup`` never label-merges it with a namesake from another file)."""
    node: dict = {
        "id": endpoint_id(normalized),
        "label": f"/{normalized}" if normalized else "/",
        "file_type": "code",
        "type": HTTP_ENDPOINT_TYPE,
        "language": "http",
        "source_file": source_file,
        "metadata": {
            "http_endpoint": {
                "methods": sorted(set(methods)),
                "has_placeholder": has_placeholder,
                "origin": origin,
            }
        },
    }
    if source_location is not None:
        node["source_location"] = source_location
    return node


def endpoint_index(nodes: list[dict]) -> dict[str, dict]:
    """``{id: node}`` for the http_endpoint nodes in *nodes*, built ONCE per
    resolver run: ``find_or_mint_endpoint``'s per-call scan over the full node
    list (which includes the incremental context) is quadratic in calls ×
    nodes. Hand the index back as ``index=``; nodes minted during the run are
    added to it, keeping it in sync with *nodes*."""
    idx: dict[str, dict] = {}
    for node in nodes:
        if isinstance(node, dict) and node.get("type") == HTTP_ENDPOINT_TYPE:
            nid = node.get("id")
            if nid:
                idx[nid] = node
    return idx


def decode_url_escapes(text: str) -> str:
    """Decode the escapes JS string literals carry for URL text: ``\\/`` and
    ``\\\\`` (``'/api/x\\/y'`` === ``/api/x/y`` at runtime — stamping the
    escape spelling would mint an endpoint no frontend URL normalizes to).
    Every other escape stays as written: an unprovable spelling is left raw,
    fail-closed."""
    if "\\" not in text:
        return text
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n and text[i + 1] in "/\\":
            out.append(text[i + 1])
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def find_or_mint_endpoint(
    nodes: list[dict],
    *,
    normalized: str,
    has_placeholder: bool,
    source_file: str,
    source_location: str | None,
    origin: str,
    methods: list[str] | tuple[str, ...] = (),
    index: dict[str, dict] | None = None,
) -> dict:
    """Return the shared endpoint node, appending a new one only when absent.

    ``nodes`` includes incremental-rebuild context, so a re-extracted frontend file
    finds the endpoint a previous build minted. Enrichment is additive-only except
    that a backend claim upgrades the frontend's source of record: the resolver
    order (``django_routes`` before ``http_fetch_calls``) means the backend normally
    mints first and the frontend enriches observed methods in place.

    ``index`` (from :func:`endpoint_index`) turns the per-call node scan into a
    dict lookup; when given it must be built from *nodes* — this function adds
    minted nodes to it, so it stays in sync for the rest of the run.
    """
    nid = endpoint_id(normalized)
    if index is not None:
        node = index.get(nid)
    else:
        node = None
        for candidate in nodes:
            if isinstance(candidate, dict) and candidate.get("id") == nid:
                node = candidate
                break
    if node is not None:
        meta = node.setdefault("metadata", {}).setdefault("http_endpoint", {})
        # Sorted, deduplicated: the metadata must not depend on the arrival
        # order of the calls that observed each verb.
        meta["methods"] = sorted(set(meta.get("methods", [])) | set(methods))
        if origin == "backend" and meta.get("origin") != "backend":
            meta["origin"] = "backend"
            node["source_file"] = source_file
            # The location belongs to the source of record: a backend
            # claim without one must not keep the frontend's line number
            # pointing into another file.
            if source_location is None:
                node.pop("source_location", None)
            else:
                node["source_location"] = source_location
        return node
    fresh = endpoint_node(
        normalized,
        source_file=source_file,
        source_location=source_location,
        origin=origin,
        methods=methods,
        has_placeholder=has_placeholder,
    )
    nodes.append(fresh)
    if index is not None:
        index[nid] = fresh
    return fresh


def endpoint_edge(
    *,
    source: str,
    target: str,
    relation: str,
    source_file: str,
    source_location: str | None,
) -> dict:
    """Build an endpoint edge. Both endpoint relations are explicit in the source —
    the call site names the URL it fetches, the route names the view it serves — so
    both carry ``EXTRACTED``; the frontend↔backend meeting point is node identity,
    not an inferred edge."""
    edge: dict = {
        "source": source,
        "target": target,
        "relation": relation,
        "context": HTTP_CONTEXT,
        "confidence": "EXTRACTED",
        "confidence_score": 1.0,
        "source_file": source_file,
        "weight": 1.0,
    }
    if source_location is not None:
        edge["source_location"] = source_location
    return edge


def edge_key_index(edges: list[dict]) -> set[tuple[str, str, str]]:
    """Existing ``(source, target, relation)`` keys for the duplicate-edge guard
    (the swift resolver's ``existing_pairs`` pattern). ``validate`` guarantees all
    three keys on every edge, so direct indexing cannot raise."""
    return {(e["source"], e["target"], e["relation"]) for e in edges}


def park_endpoint_meta(node: dict, key: str, value: str) -> None:
    """Park a name-only fact on the endpoint node (parking-hall rule: names, never
    ids, so cache relocation and corpus id remaps cannot dangle)."""
    node.setdefault("metadata", {}).setdefault("http_endpoint", {})[key] = value
