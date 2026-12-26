# MCP stdio server - exposes graph query tools to Claude and other agents
from __future__ import annotations
import json
import math
import os
import re
import sys
import unicodedata
import warnings
from array import array
from collections import OrderedDict
from pathlib import Path
import threading
from typing import NamedTuple
import networkx as nx
from networkx.readwrite import json_graph
from graphify.paths import consumed, read_graph_json
from graphify.security import sanitize_label, check_graph_file_size_cap, _CONTROL_CHAR_RE
from graphify.build import _CONFIDENCE_RANK, edge_datas, edge_evidence, has_parallel_links
from graphify.paths import default_graph_json as _default_graph_json, _is_test_path

try:
    with warnings.catch_warnings():
        # jieba/jieba-py carry invalid regex escapes that emit a SyntaxWarning on
        # compile; the message and line moved across Python versions (3.12 also
        # reworded it), so ignore the category wholesale here rather than pinning
        # a message/lineno. Under `-W error::SyntaxWarning` this keeps the import
        # from escalating to a fatal SyntaxError.
        warnings.simplefilter("ignore", SyntaxWarning)
        import jieba as _jieba  # type: ignore[import-untyped]
except (ImportError, SyntaxError):
    # A stray/broken jieba must never take down the whole server import.
    _jieba = None


class ToolError(Exception):
    """Raised by a tool handler to signal an error result.

    A normal string return is sent as an ordinary (successful) text result. A
    ToolError is instead turned into a tool result with ``isError: true`` so a
    client that only checks ``isError`` can tell a genuine failure — e.g. the
    ``gh`` CLI missing or a PR that cannot be resolved — from success.
    """


def _read_graph(graph_path: str) -> nx.Graph:
    """Load graph.json exactly as the MCP server does, raising on a bad path
    or file (ValueError, FileNotFoundError, json.JSONDecodeError) so a library
    caller such as the benchmark can handle it."""
    resolved = Path(graph_path).resolve()
    if resolved.suffix != ".json":
        raise ValueError(f"Graph path must be a .json file, got: {graph_path!r}")
    if not resolved.exists():
        raise FileNotFoundError(f"Graph file not found: {resolved}")
    check_graph_file_size_cap(resolved)
    safe = resolved
    data = read_graph_json(safe)
    if "links" not in data and "edges" in data:
        data = dict(data, links=data["edges"])
    # Stash the on-disk logical flag before the load-time override below:
    # `directed: True` exists only so renderers can recover stored arc
    # order (#2309); tools that care about logical direction (#2487) must
    # not mistake the override for graph truth.
    _logical_directed = bool(data.get("directed", False))
    data = {**data, "directed": True}
    # Repair files whose links hold parallel edges while the serialized flag says
    # otherwise (#4500): older writers restored original_links verbatim while
    # node_link_data derived "multigraph": false from the simple graph. Forced the
    # same way "directed" is forced above, so the load keeps every relationship
    # instead of collapsing parallel edges.
    if has_parallel_links(data.get("links"), directed=True):
        data = {**data, "multigraph": True}
    try:
        from graphify.build import graph_has_legacy_ids as _legacy
        from graphify.build import legacy_id_source_prefix as _legacy_prefix
        if _legacy(data.get("nodes", []), source_prefix=_legacy_prefix(safe)):
            print(
                "[graphify] note: this graph uses the pre-#1504 node-ID scheme; "
                "rebuild with `graphify extract --force` for path-qualified IDs.",
                file=sys.stderr,
            )
    except Exception:
        pass
    G = json_graph.node_link_graph(
        dict(data, nodes=consumed(data["nodes"]), links=consumed(data["links"])), edges="links",
    )
    G.graph["_logical_directed"] = _logical_directed
    # node_link_graph drops top-level keys other than data["graph"], so the
    # build commit export.to_json writes there is stashed by hand (#3354).
    _commit = data.get("built_at_commit")
    if isinstance(_commit, str) and _commit.strip():
        G.graph["_built_at_commit"] = _commit.strip()
    # Attach the work-memory overlay (derived sidecar next to graph.json) so
    # the query/MCP read surface can annotate NODE lines display-only. Empty
    # when no sidecar exists, leaving un-annotated output byte-identical.
    try:
        from graphify.reflect import load_learning_overlay as _llo
        G.graph["_learning_overlay"] = _llo(resolved)
    except Exception:
        G.graph["_learning_overlay"] = {}
    return G


def _load_graph(graph_path: str) -> nx.Graph:
    try:
        return _read_graph(graph_path)
    except json.JSONDecodeError as exc:
        print(f"error: graph.json is corrupted ({exc}). Re-run /graphify to rebuild.", file=sys.stderr)
        sys.exit(1)
    except (ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)


def _communities_from_graph(G: nx.Graph) -> dict[int, list[str]]:
    """Reconstruct community dict from community property stored on nodes."""
    communities: dict[int, list[str]] = {}
    for node_id, data in G.nodes(data=True):
        cid = data.get("community")
        if cid is not None:
            communities.setdefault(int(cid), []).append(node_id)
    return communities


def _max_server_contexts() -> int:
    """Return the project-context LRU capacity (default 8, minimum 1).

    ``GRAPHIFY_MAX_CONTEXTS`` overrides the default. Invalid or blank values
    use 8; zero and negative values clamp to 1, since each request needs a
    graph context. The server's configured default graph is pinned separately
    and does not count against this limit.
    """
    raw = os.environ.get("GRAPHIFY_MAX_CONTEXTS", "").strip()
    if not raw:
        return 8
    try:
        return max(1, int(raw))
    except ValueError:
        return 8


class _GraphContextCache:
    """Thread-safe graph contexts: one pinned default plus an LRU of projects."""

    def __init__(self, max_contexts: int):
        self._max_contexts = max_contexts
        self._entries: OrderedDict[str, dict] = OrderedDict()
        self._pinned: dict[str, dict] = {}
        self._lock = threading.Lock()
        # One in-flight build per (resolved_path, pinned); keyed separately
        # from `_entries`/`_pinned` so a rebuild in progress for one path
        # never blocks a lookup for another (#5177).
        self._loading: dict[tuple[str, bool], threading.Event] = {}

    def _load_entry(self, resolved_path: str, key: tuple[int, int]) -> dict:
        """Build one entry for an already-resolved path and known file key.

        ``_load_graph`` is also used by the CLI, where invalid input terminates
        the process. A client-supplied ``project_path`` must instead become a
        tool error, so the shared MCP server can continue serving other graphs.
        """
        try:
            graph = _load_graph(resolved_path)
        except SystemExit as exc:
            raise RuntimeError(f"could not load graph.json at {resolved_path}") from exc
        # Warm the index before exposing the graph so its first query does not
        # pay the expensive build cost.
        _get_trigram_index(graph)
        communities = _communities_from_graph(graph)
        entry = {
            "key": key,
            "G": graph,
            "communities": communities,
        }
        return entry

    def load(self, resolved_path: str, *, pinned: bool = False) -> tuple[nx.Graph, dict[int, list[str]]]:
        """Return a fresh context, retaining project contexts by LRU order.

        ``resolved_path`` is resolved by the caller, making this method the
        sole owner of file statting and cache-key construction.

        ``pinned=True`` is reserved for the server's configured default graph;
        it remains warm without consuming a project-cache slot.

        The actual rebuild (``_load_entry``, which parses graph.json and builds
        its trigram index) runs outside ``_lock`` so a slow reload of one path
        never blocks a request for another (#5177). While a rebuild for THIS
        path is already in flight, a caller that still has an old entry for it
        gets that stale entry back immediately rather than queuing behind the
        rebuild; a caller with no entry yet (the path's first ever load) has
        nothing stale to serve and waits for the one in-flight build instead
        of starting a redundant second one.
        """
        entries = self._pinned if pinned else self._entries
        loading_key = (resolved_path, pinned)
        with self._lock:
            try:
                stat_result = Path(resolved_path).stat()
            except FileNotFoundError:
                raise FileNotFoundError(f"graph.json not found: {resolved_path}") from None
            key = (stat_result.st_mtime_ns, stat_result.st_size)
            entry = entries.get(resolved_path)
            if entry is not None and entry["key"] == key:
                if not pinned:
                    self._entries.move_to_end(resolved_path)
                return entry["G"], entry["communities"]

            in_flight = self._loading.get(loading_key)
            if entry is not None and in_flight is not None:
                if not pinned:
                    self._entries.move_to_end(resolved_path)
                return entry["G"], entry["communities"]

            if in_flight is not None:
                wait_event, build_here = in_flight, False
            else:
                wait_event = threading.Event()
                self._loading[loading_key] = wait_event
                build_here = True

        if not build_here:
            wait_event.wait()
            # The build this thread waited on may belong to a key that was
            # already superseded by a newer write; recurse to either pick up
            # its result or (if it failed, or was already stale on arrival)
            # take a fresh run at loading/building it.
            return self.load(resolved_path, pinned=pinned)

        try:
            new_entry = self._load_entry(resolved_path, key)
        except BaseException:
            # Build failed: clear the in-flight marker and wake waiters so one
            # of them retries. The old entry (if any) is left untouched.
            with self._lock:
                self._loading.pop(loading_key, None)
                wait_event.set()
            raise

        with self._lock:
            entries[resolved_path] = new_entry
            if not pinned:
                self._entries.move_to_end(resolved_path)
                while len(self._entries) > self._max_contexts:
                    self._entries.popitem(last=False)
            # Clear the in-flight marker and wake waiters in the SAME lock block
            # that stores the entry. If these ran in a separate block, a woken
            # waiter could see neither a stored entry nor an in-flight marker in
            # the gap and start a second full rebuild, defeating single flight.
            self._loading.pop(loading_key, None)
            wait_event.set()
            return new_entry["G"], new_entry["communities"]


def _node_arg(arguments: dict) -> str:
    """The node identifier a lookup tool was called with.

    ``get_node``/``get_neighbors`` historically read ``arguments["label"]`` only, so a client that
    passes the node under ``node_id`` (or ``id``) — several of the agent frameworks graphify targets
    do — raised ``KeyError('label')`` instead of being served. Accept the common spellings; callers
    treat an empty string as "no identifier given" and answer with guidance rather than a traceback.
    """
    v = arguments.get("label") or arguments.get("node_id") or arguments.get("id") or ""
    return v if isinstance(v, str) else str(v)


def _int_arg(
    arguments: dict,
    key: str,
    default: int,
    *,
    min_val: int | None = None,
    max_val: int | None = None,
) -> int:
    """Extract an integer argument, treating None as default and optionally clamping."""
    raw = arguments.get(key)
    val = int(default if raw is None else raw)
    if min_val is not None and val < min_val:
        val = min_val
    if max_val is not None and val > max_val:
        val = max_val
    return val


def _safe_int_arg(
    arguments: dict,
    key: str,
    default: int,
    *,
    min_val: int | None = None,
    max_val: int | None = None,
) -> tuple[int | None, str | None]:
    """Like _int_arg(), but rejects bool and returns (None, error) on invalid values."""
    if isinstance(arguments.get(key), bool):
        return None, f"error: {key} must be an integer"
    try:
        return _int_arg(arguments, key, default, min_val=min_val, max_val=max_val), None
    except (TypeError, ValueError, OverflowError):
        return None, f"error: {key} must be an integer"


def _strip_diacritics(text: str | None) -> str:
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    if text.isascii():
        return text
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def _search_tokens(text: str) -> list[str]:
    """Split text into word tokens, stripping punctuation and diacritics.

    `_` is a separator, exactly like `-`. `\\w` counts underscore as a word
    character but not hyphen, so `graph_first_guard` stayed one token while the
    label `graph-first-guard.py` split into three — and the query matched
    nothing. Both the query and the node label pass through here, so splitting
    on `_` keeps the two sides consistent and snake_case lookups still resolve
    (their tokens simply match the same way). Found 2026-07-29: the graph could
    not find the underscore spelling of its own `local_id`.
    """
    return re.findall(r"[^\W_]+", _strip_diacritics(str(text)).lower())


def _has_chinese(text: str) -> bool:
    return any("一" <= ch <= "鿿" for ch in text)


def _segment_chinese(text: str) -> list[str]:
    """Segment Chinese text and keep the original term for exact matching."""
    if _jieba is not None:
        segments = [w for w in _jieba.cut(text) if len(w.strip()) > 0]
    else:
        segments = [text[i:i + 2] for i in range(len(text) - 1)] or [text]
    if len(text) > 1 and text not in segments:
        segments.append(text)
    return segments


def _is_searchable(term: str) -> bool:
    """True if term is Chinese, non-English, or an English word longer than 2 chars."""
    if all("a" <= ch <= "z" for ch in term):
        return len(term) > 2
    return True


# Question/filler words dropped from query terms so content words drive BFS
# seeding. Without this, "how does the frontier cache work" seeds on "how"/
# "the"/"work" (which prefix-match prose labels like "Working Principles" at 100x)
# instead of "frontier"/"cache", and lands in the wrong part of the graph. Applied
# to query terms only — node text is never filtered, so a symbol literally named
# `work` stays findable via explain/path. `work`/`works`/`working` are included
# because "how does X work" / "how X works" is the most common question phrasing.
# `get` is likewise a filler verb in questions ("how does X get authorized")
# that, unfiltered, exact-matches framework hubs such as a NestJS `Get` decorator
# import with the exact-match bonus (#4684); #1602 guards short low-degree leaves,
# not hubs.
#
# Non-English question words are just as damaging (#1900): in a mostly-English
# code corpus, German "wie"/"funktioniert" are rare, so they get HIGH IDF weight
# and out-seed the actual content noun by orders of magnitude. So this also
# carries a curated German set plus a trimmed French/Spanish/Portuguese/Italian
# set of question/filler words. Diacritics are kept intact (the query tokenizer
# does not NFKD-strip).
#
# Collision tradeoff: a few foreign stopwords are also English content words.
# We include high-German-value ones like "die"/"hat" (the all-stopword fallback
# in _query_terms and the unfiltered find_node path keep an English "die"/"hat"
# query workable), but deliberately OMIT "war"/"bald" (German was/soon) so
# English queries about "war" or "bald" are not clobbered. On the Romance side
# we likewise omit "comment" (FR how), "come" (IT how), "son"/"sin"/"con" (ES),
# and "pour"/"des" (FR) — all too common as English/code terms.
_QUERY_STOPWORDS = frozenset({
    # English
    "how", "what", "why", "when", "where", "which", "who", "whom", "whose",
    "does", "did", "is", "are", "was", "were", "be", "been", "being",
    "can", "could", "should", "would", "will", "shall", "may", "might", "must",
    "has", "have", "had", "the", "and", "but", "not", "for", "from", "with",
    "without", "into", "onto", "off", "that", "this", "these", "those", "there",
    "here", "its", "their", "them", "they", "about", "any", "all", "some",
    "work", "works", "working",
    "get", "gets", "got", "getting",
    # German (articles/conjunctions/question words/auxiliaries/prepositions)
    "der", "die", "das", "den", "dem", "ein", "eine", "und", "oder", "nicht",
    "wie", "wer", "wann", "wo", "warum", "wieso",
    "welche", "welcher", "welches",
    "ist", "sind", "wird", "wurde", "hat", "haben",
    "kann", "koennen", "können", "soll", "muss", "sich",
    "bei", "mit", "von", "fuer", "für", "ueber", "über", "nach", "aus",
    "gibt", "es",
    "funktioniert", "geaendert", "geändert", "aendert", "ändert",
    # French
    "pourquoi", "quand", "quel", "quelle", "quels", "quelles", "quoi",
    "qui", "que", "est", "sont", "fonctionne", "cette", "dans", "avec", "où",
    # Spanish
    "cómo", "como", "qué", "cuál", "cuáles", "cuándo", "dónde", "donde",
    "porque", "por", "para", "funciona", "está", "están", "hay",
    # Portuguese
    "qual", "quais", "quando", "onde", "são", "estão", "tem", "uma", "não",
    # Italian
    "perché", "cosa", "quale", "quali", "dove", "funziona", "sono", "che",
    "della",
})


def _query_terms(question: str) -> list[str]:
    """Split a query into searchable terms, segmenting Chinese text, then drop
    question/filler words (`_QUERY_STOPWORDS`, English plus common German/
    Romance-language fillers) so content words drive seeding. Falls back to the
    unfiltered terms if the query is all stopwords, so a question like "how does
    it work" or "wie funktioniert das" still seeds on something."""
    terms: list[str] = []
    for raw in question.split():
        if _has_chinese(raw):
            for seg in _segment_chinese(raw.lower().strip()):
                seg = seg.strip()
                if seg and _is_searchable(seg):
                    terms.append(seg)
        else:
            # Strip punctuation without touching Unicode characters (avoid NFKD mangling non-Latin scripts)
            for tok in re.findall(r"\w+", raw.lower()):
                if _is_searchable(tok):
                    terms.append(tok)
    content = [t for t in terms if t not in _QUERY_STOPWORDS]
    return content or terms


_EXACT_MATCH_BONUS = 1000.0
_PREFIX_MATCH_BONUS = 100.0
_SUBSTRING_MATCH_BONUS = 1.0
_SOURCE_MATCH_BONUS = 0.5
# The extraction spec stores the WHY of a concept as a `rationale` attribute
# on the node, not as a node of its own, so for a "why does X …" question that
# prose is often the only place the question's words occur (#2293). Score it
# as its own tier: below a label substring hit (the label still names the
# thing), above a source-path hit, and — like the source tier — never counted
# toward term coverage, so a long rationale adds recall without winning back
# an exact-label tier it did not earn.
_RATIONALE_MATCH_BONUS = 0.75
_ATTRIBUTE_MATCH_BONUS = 0.75

# A label may carry a leading qualifier that the query never repeats: a SQL
# function is `public.sweep_widget_state()`, a namespaced symbol is
# `fmt.Println`. The full-query tier below only fires on equal/prefix, so the
# qualifier alone defeats it and the per-token tiers take over — where an
# unrelated node whose *whole* label is one of the query's tokens outranks the
# intended one (#5080). Keep the bonus below the exact tier (the query is not
# the label) but well above the per-token exact tier it has to beat, and scale
# it by how small the qualifier is so `public.f()` (one token) is trusted more
# than `a.b.c.d.f()`.
_QUALIFIED_MATCH_BONUS = 500.0
_QUALIFIED_MAX_TOKENS = 4
# Separators that start a new segment of a qualified name.
_QUALIFIER_SEPARATORS = r"\.{1,}|::|/|\\|:|@"
# `sweep_widget_state()` and `sweep widget state` are the same name; strip these
# before comparing. `_search_tokens` already drops them from the inside.
_NAME_EDGES = "()[]{}"

_CAMEL_WORD_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")
# Only a separator or a lower->upper transition below the first character can
# leave a qualifier behind; plain `snake_case_name` cannot, so reject it early.
_QUALIFIER_MAYBE_RE = re.compile(r"[.::/\\:@]|[a-z0-9][A-Z]")
# File-extension segments (`.py`, `.md`) are not qualifiers: the tail of
# `lib/foo/bar.py` is `bar`, not `py`. Numbers are not names either (`3.14`).
_FILE_SUFFIX_RE = re.compile(r"^(?:py|pyi|js|jsx|ts|tsx|mjs|cjs|go|rs|java|kt|kts|c|h|cc|cpp|hpp|cs|rb|php|swift|scala|lua|sh|bash|sql|md|rst|txt|ya?ml|toml|json|ini|cfg|html?|css|scss|vue|svelte|ex|exs|erl|hs|ml|clj|dart|proto|graphql)$")


def _is_name_segment(segment: str) -> bool:
    """True if `segment` names something rather than being an extension or a number."""
    return bool(segment) and not segment.isdigit() and not _FILE_SUFFIX_RE.match(segment)


def _qualified_tail(norm_label: str) -> tuple[int, str] | None:
    """Split a label into `(qualifier_token_count, tail_key)`, or `None` if unqualified.

    `public.sweep_widget_state()` -> `(1, "sweep widget state")`: the tail is the
    part a query would actually name. Segments are split on punctuation, so
    `fmt.Println` -> `(1, "println")` and `App\\Http\\handle` -> `(2, "handle")`.
    The CamelCase fallback below only fires on a cased label (an inner lower->upper
    transition); the scorer's callers pass the already-lowercased `norm_label`, so
    in practice only the separator path runs — the fallback is defensive.
    """
    label = (norm_label or "").strip()
    # Cheap reject first: without a separator and without an inner capital there
    # is nothing to split. This is the common case on a whole-graph pass, and it
    # keeps the regex work off every plain identifier.
    if not _QUALIFIER_MAYBE_RE.search(label):
        return None
    parts = [p for p in re.split(_QUALIFIER_SEPARATORS, label) if p]
    # Drop trailing non-name segments (`lib/foo/bar.py` -> `lib`, `foo`, `bar`).
    while parts and not _is_name_segment(parts[-1]):
        parts.pop()
    if not parts:
        return None
    tail = parts[-1]
    if len(parts) > 1:
        head_tokens = len(_search_tokens(" ".join(parts[:-1])))
        if head_tokens:
            return head_tokens, _name_key(tail)
    # No separator: only a CamelCase qualifier can still leave one. Require at
    # least two words and an inner capital, so all-lower snake_case names are
    # left alone (they are already matched as one token run).
    words = _CAMEL_WORD_RE.findall(tail)
    if len(words) < 2 or not any(w[:1].isupper() for w in words[1:]):
        return None
    head_tokens = len(_search_tokens(" ".join(words[:-1])))
    if not head_tokens:
        return None
    return head_tokens, _name_key(words[-1])


def _name_key(text: str) -> str:
    """Token-joined form of an already-normalized name, for comparing two names.

    `norm_label` has been lowercased and had its diacritics stripped already, so
    splitting on non-alphanumerics is all `_search_tokens` would add here — and
    skipping the per-call Unicode normalization matters, this runs on the whole
    graph.
    """
    stripped = str(text or "").strip(_NAME_EDGES + " ").lower()
    return " ".join(re.findall(r"[^\W_]+", stripped))


def _flatten_attr_text(val, parts: list[str]) -> None:
    if isinstance(val, dict):
        for k, v in val.items():
            parts.append(str(k))
            _flatten_attr_text(v, parts)
    elif isinstance(val, (list, tuple)):
        for item in val:
            _flatten_attr_text(item, parts)
    elif val is not None:
        parts.append(str(val))


def _node_attributes_text(data: dict) -> tuple[str, str]:
    """The node's `attributes` key-value pairs normalized and tokenized for search."""
    attrs = data.get("attributes")
    if not isinstance(attrs, dict) or not attrs:
        return "", ""
    parts: list[str] = []
    _flatten_attr_text(attrs, parts)
    if not parts:
        return "", ""
    raw_text = " ".join(parts)
    norm = _strip_diacritics(raw_text).lower()
    tokens = " ".join(_search_tokens(norm))
    return norm, tokens



class _NodeFields(NamedTuple):
    """Every per-node normalized string the query path derives, computed once.

    `_score_query` used to rebuild the label's token form, the diacritic fold,
    the rationale and the attribute token form for *every visited node on every
    query*, and `_find_node_tiers` did a second, overlapping pass. None of those
    values depend on the query, so they are computed once per graph generation
    and read from here. Values are identical to the per-call helpers
    (`_strip_diacritics`, `_search_tokens`, `_node_rationale_text`,
    `_node_attributes_text`) by construction; only the recomputation is gone.
    The qualified-name split is *not* here: the trigram index never needs it and
    the scorer needs it only for the nodes it visits, so it is memoized lazily
    by `_node_qualified`.
    """
    norm_label: str
    bare_label: str
    label_tokens: str
    source: str
    source_tokens: str
    nid_lower: str
    nid_norm: str
    rationale: str
    attr_norm: str
    attr_tokens: str
    label_len: int


def _node_fields(G: nx.Graph) -> dict[str, _NodeFields]:
    """Per-node query fields, memoized on the graph object.

    Cached exactly like `_trigram_index` / `_idf_cache`, so a hot reload that
    swaps in a fresh graph object drops it automatically. The node-count guard
    keeps a graph that grew after the cache was built from serving stale rows
    (serve never mutates a loaded graph, but tests and embedders can).
    """
    cached = G.graph.get("_node_fields_cache")
    n = G.number_of_nodes()
    if cached is not None and cached[0] == n:
        return cached[1]
    fields: dict[str, _NodeFields] = {}
    for nid, data in G.nodes(data=True):
        raw_label = data.get("label") or ""
        label = raw_label if isinstance(raw_label, str) else str(raw_label)
        norm_label = data.get("norm_label") or _strip_diacritics(label).lower()
        raw_source = data.get("source_file") or ""
        source_file = raw_source if isinstance(raw_source, str) else str(raw_source)
        nid_str = nid if isinstance(nid, str) else str(nid)
        nid_lower = nid_str.lower()
        attr_norm, attr_tokens = _node_attributes_text(data)
        fields[nid] = _NodeFields(
            norm_label=norm_label,
            bare_label=norm_label.rstrip("()"),
            label_tokens=" ".join(_search_tokens(label)),
            source=source_file.lower(),
            source_tokens=" ".join(_search_tokens(source_file)),
            nid_lower=nid_lower,
            nid_norm=nid_lower if nid_str.isascii() else _strip_diacritics(nid_str).lower(),
            rationale=_node_rationale_text(data),
            attr_norm=attr_norm,
            attr_tokens=attr_tokens,
            label_len=len(label or nid_str),
        )
    G.graph["_node_fields_cache"] = (n, fields)
    return fields


_QUALIFIED_UNSET = object()


def _node_qualified(G: nx.Graph, nid: str, norm_label: str):
    """`_qualified_tail(norm_label)`, memoized per node on the graph.

    Only `_score_query`'s qualified-name tier reads this, and only for the nodes
    it actually visits. Computing it for the whole graph during `_node_fields`
    made a cold first query slower than v8 (the trigram index never uses it), so
    it is filled on demand instead.
    """
    cache = G.graph.get("_qualified_cache")
    if cache is None:
        cache = {}
        G.graph["_qualified_cache"] = cache
    value = cache.get(nid, _QUALIFIED_UNSET)
    if value is _QUALIFIED_UNSET:
        value = _qualified_tail(norm_label)
        cache[nid] = value
    return value


def _degree_data(G: nx.Graph) -> tuple[dict[str, int], int]:
    """Per-node degree and the BFS/DFS hub threshold, computed once per graph.

    Every query used to materialize `[G.degree(n) for n in G.nodes()]` and sort
    it just to pick the p99 hub threshold, then call `G.degree(n)` again per
    visited node (and again per rendered node in the sort key). The values
    depend only on the graph, so cache them like the trigram index. The
    node-count guard keeps a graph that grew after the cache was built from
    serving stale degrees; serve itself never mutates a loaded graph. (The
    guard deliberately does not call `number_of_edges()`: networkx computes it
    in O(N), and a guard must not cost a scan.)
    """
    cached = G.graph.get("_degree_cache")
    n = G.number_of_nodes()
    if cached is not None and cached[0] == n:
        return cached[1], cached[2]
    degrees = dict(G.degree())
    values = list(degrees.values())
    if values:
        values.sort()
        hub_threshold = max(50, values[int(len(values) * 0.99)])
    else:
        hub_threshold = 50
    G.graph["_degree_cache"] = (n, degrees, hub_threshold)
    return degrees, hub_threshold


def _compute_idf(G: nx.Graph, terms: list[str]) -> dict[str, float]:
    """IDF weights for query terms, cached in G.graph['_idf_cache'].

    Common terms like 'error' or 'exception' that match hundreds of nodes get
    low weights; rare identifiers like 'FooBarService' get high weights.
    Cache is stored on the graph object itself so it auto-invalidates when
    a hot-reload replaces G with a new object.
    """
    cache: dict[str, float] = G.graph.setdefault("_idf_cache", {})
    N = G.number_of_nodes() or 1
    uncached = [t for t in terms if t not in cache]
    if uncached:
        df: dict[str, int] = {t: 0 for t in uncached}
        # Document frequency is "term appears in norm_label". The trigram index
        # is a superset of that (it indexes every searchable field), so it can
        # skip the nodes that cannot match; the exact `in norm_label` test below
        # still decides. A short or common term makes `_trigram_candidates`
        # return None and the full scan runs exactly as before. IDF stays a
        # whole-graph statistic either way (#1431 invariant).
        fields = _node_fields(G)
        candidates = _trigram_candidates(G, uncached)
        node_ids = G.nodes() if candidates is None else candidates
        for nid in node_ids:
            norm_label = fields[nid].norm_label
            for t in uncached:
                if t in norm_label:
                    df[t] += 1
        for t in uncached:
            cache[t] = math.log(1 + N / (1 + df[t]))
    return {t: cache.get(t, math.log(1 + N)) for t in terms}


def _trigrams(text: str) -> set[str]:
    """Character trigrams of `text`; for <3-char text the whole string is the key."""
    if len(text) < 3:
        return {text} if text else set()
    return {text[i:i + 3] for i in range(len(text) - 2)}


def _node_rationale_text(data: dict) -> str:
    """The node's `rationale` attribute normalized like a label (diacritics
    folded, lower-cased) for substring matching. Semantic cleanup writes it as
    one string (several sources joined with blank lines); an extractor may hand
    over a list — join it. Missing or empty -> "" so callers can `if rationale`.
    """
    raw = data.get("rationale")
    if not raw:
        return ""
    if isinstance(raw, (list, tuple)):
        raw = " ".join(str(part) for part in raw if part)
    return _strip_diacritics(str(raw)).lower()


def _node_search_text(data: dict, nid: str) -> str:
    """Concatenate every field _score_nodes / _find_node match a query against, so
    one trigram index over this text is a complete candidate generator for both.

    - `rationale` (normalized via `_node_rationale_text`) feeds _score_nodes'
      rationale tier (#2293); appended last, and only when present, so every
      other field position is unchanged.

    - `norm_label` and `source_file` feed _score_nodes' per-term substring tiers.
    - `label_tokens` (the space-joined token form) feeds _find_node's
      `term in label_tokens` branch, where a multi-word `term` can span a token
      boundary that punctuation hides in `norm_label` (e.g. query "foo bar" matches
      label "foo.bar" only via its tokenized form).
    - `source_tokens` feeds _find_node's exact source-file path lookup, where a
      query like "app/api/example/route.ts" tokenizes to "app api example route ts".
    - `nid` feeds the whole-query `joined == nid_lower` tier.
    - a trailing diacritic-folded `nid` feeds _find_node's `norm_query == nid_norm`
      tier. Every query path folds through `_strip_diacritics` (NFKD), so a raw-only
      id field leaves the needle and the posting under different normal forms and
      the node is dropped before any predicate runs (#2467). Hangul is the common
      case: NFKD decomposes a syllable into conjoining jamo, which have combining
      class 0 and therefore survive the combining-character filter. The field is
      appended only when the fold actually differs, so the text an all-ASCII graph
      indexes — and every field position the other readers rely on — is unchanged.

    NUL separators stop a trigram from spanning two fields (a query never contains
    NUL, so a cross-field trigram can never be a real match).
    """
    norm_label = data.get("norm_label") or _strip_diacritics(data.get("label") or "").lower()
    label_tokens = " ".join(_search_tokens(data.get("label") or ""))
    source = (data.get("source_file") or "").lower()
    source_tokens = " ".join(_search_tokens(data.get("source_file") or ""))
    nid_text = str(nid).lower()
    fields = (norm_label, label_tokens, nid_text, source, source_tokens)
    if not nid_text.isascii():
        nid_folded = _strip_diacritics(str(nid)).lower()
        if nid_folded != nid_text:
            fields += (nid_folded,)
    rationale = _node_rationale_text(data)
    if rationale:
        fields += (rationale,)
    attr_norm, attr_tokens = _node_attributes_text(data)
    if attr_norm:
        fields += (attr_norm, attr_tokens)
    return "\x00".join(fields)


def _node_search_text_from_fields(f: "_NodeFields", nid: str) -> str:
    """`_node_search_text` fed from the per-node cache (same string, same order)."""
    parts = [f.norm_label, f.label_tokens, f.nid_lower, f.source, f.source_tokens]
    if f.nid_norm != f.nid_lower:
        parts.append(f.nid_norm)
    if f.rationale:
        parts.append(f.rationale)
    if f.attr_norm:
        parts.append(f.attr_norm)
        parts.append(f.attr_tokens)
    return "\x00".join(parts)


def _get_trigram_index(G: nx.Graph) -> dict:
    """Lazily build and cache a trigram -> node-position postings map on the graph.

    Cached on `G.graph` so it auto-invalidates when a hot-reload swaps in a
    fresh graph object, exactly like `_idf_cache`. `set_cache` memoizes per-trigram
    id-sets across queries within one graph generation.
    """
    idx = G.graph.get("_trigram_index")
    if idx is not None:
        return idx
    ids = list(G.nodes())
    fields = _node_fields(G)
    postings: dict[str, array] = {}
    for i, nid in enumerate(ids):
        for g in _trigrams(_node_search_text_from_fields(fields[nid], nid)):
            bucket = postings.get(g)
            if bucket is None:
                bucket = array("i")
                postings[g] = bucket
            bucket.append(i)
    idx = {"ids": ids, "postings": postings, "set_cache": {}}
    G.graph["_trigram_index"] = idx
    return idx


def _trigram_candidates(G: nx.Graph, needles: list[str], *, guard_frac: float = 0.10) -> list[str] | None:
    """Node IDs whose text could contain any `needle` as a substring, via the
    trigram index — a *superset* the caller then re-scores with the exact predicates.

    Returns candidates in graph-iteration order (so order-sensitive callers like
    _find_node stay byte-identical to a full scan), or **None** when the index isn't
    worth it — a needle is too short to trigram, or its rarest trigram is still
    common enough that the candidate set would approach the whole graph. The caller
    falls back to the full scan, preserving the never-worse contract. The guard is
    cheap: postings-length lookups only, no set intersection.
    """
    idx = _get_trigram_index(G)
    ids, postings, set_cache = idx["ids"], idx["postings"], idx["set_cache"]
    n = len(ids)
    if n == 0:
        return []
    needles = [s for s in needles if s]
    thresh = int(n * guard_frac)
    for s in needles:
        tgs = _trigrams(s)
        if not tgs or any(len(g) < 3 for g in tgs):
            return None  # too short to trigram-filter
        present = [len(postings[g]) for g in tgs if g in postings]
        if not present:
            continue  # this needle matches nothing — contributes no candidates
        if min(present) > thresh:
            return None  # rarest trigram still too common -> not worth the index
    cand: set[int] = set()
    for s in needles:
        sets: list[set] | None = []
        for g in _trigrams(s):
            bucket = postings.get(g)
            if bucket is None:
                sets = None  # a trigram absent everywhere -> needle matches nothing
                break
            cached = set_cache.get(g)
            if cached is None:
                cached = set(bucket)
                set_cache[g] = cached
            sets.append(cached)
        if not sets:
            continue
        sets.sort(key=len)  # intersect smallest-first
        hit = set(sets[0])
        for other in sets[1:]:
            hit &= other
            if not hit:
                break
        cand |= hit
    return [ids[i] for i in sorted(cand)]


class _QueryScores(NamedTuple):
    """Per-query scoring result, returned by the private `_score_query` helper.

    `ranked` is the existing ordered `(score, node_id)` ranking produced by the
    combined query scorer (the value `_score_nodes` always returned). When the
    caller asks for it via `collect_per_term_seeds=True`, `best_seed_by_term`
    additionally carries the winning node id for each normalized search token —
    the seed `_pick_seeds` would have picked for that token via the now-retired
    per-token `_score_nodes([token])` rescoring pass — computed in the *same*
    per-node traversal so the query path makes exactly one graph scoring pass
    regardless of query length. Empty when `collect_per_term_seeds=False`.
    """
    ranked: list[tuple[float, str]]
    best_seed_by_term: dict[str, str]
    # Terms of `best_seed_by_term`, strongest per-term match first (see `_pick_seeds`).
    term_order: tuple[str, ...] = ()


# Query seeding prefers source code over tests, docs and images. A test named
# after a bug repeats the question's words in its own name
# (``UsernameValidatorsTests``), so it wins the exact-label tier and takes the
# seed slots the source it tests should get; an image's own rich caption label
# (e.g. a golden-test render whose summary mentions the same terms as the
# question) does the same thing (#445). Only `query` applies this weight;
# `path`, `explain` and `_score_nodes` callers score exactly as before.
_QUERY_DEMOTE_WEIGHT = 0.3
_QUERY_TEST_WORDS = frozenset({"test", "tests", "testing", "testcase", "unittest"})
_QUERY_DOC_WORDS = frozenset({"doc", "docs", "documentation", "readme"})
_QUERY_DOC_SUFFIXES = (".md", ".rst", ".txt", ".yml", ".yaml", ".toml", ".cfg", ".ini", ".json")
_QUERY_DOC_DIRS = frozenset({"doc", "docs", "example", "examples"})


def _query_path_weight(terms: list[str], demote_docs: bool = True):
    """Score multiplier per node for `query`: tests, docs, images, config files
    and nodes without a source file count `_QUERY_DEMOTE_WEIGHT`, unless the
    question itself asks about tests (or docs); everything else counts 1.0."""
    words = {tok for t in terms for tok in _search_tokens(t)}
    keep_tests = bool(words & _QUERY_TEST_WORDS)
    keep_docs = (not demote_docs) or bool(words & _QUERY_DOC_WORDS)
    # Test/doc classification depends only on (path, file_type), and a corpus has
    # far fewer files than nodes (`_is_test_path` builds a Path object each call).
    # Memoize per file, not per node, inside this query's closure.
    class_cache: dict[tuple[str, str], tuple[bool, bool]] = {}

    def weight(data: dict) -> float:
        path = str(data.get("source_file") or "").replace("\\", "/")
        file_type = data.get("file_type")
        cls = class_cache.get((path, str(file_type or "")))
        if cls is None:
            parts = path.lower().split("/")
            test_like = (
                _is_test_path(path) or "testing" in parts[:-1] or parts[-1] == "conftest.py"
            )
            doc_like = (
                not path
                or file_type in ("document", "paper", "image")
                or parts[-1].endswith(_QUERY_DOC_SUFFIXES)
                or any(p in _QUERY_DOC_DIRS for p in parts[:-1])
            )
            cls = (test_like, doc_like)
            class_cache[(path, str(file_type or ""))] = cls
        test_like, doc_like = cls
        if not keep_tests and test_like:
            return _QUERY_DEMOTE_WEIGHT
        if not keep_docs and doc_like:
            return _QUERY_DEMOTE_WEIGHT
        return 1.0

    return weight


def _score_nodes(G: nx.Graph, terms: list[str]) -> list[tuple[float, str]]:
    """Combined query scorer returning the existing ranked `(score, node_id)` list.

    Backwards-compatible thin wrapper around `_score_query` for path, explain,
    tests, and every other caller that only needs the combined ranking. The
    per-term seed metadata computed by `_score_query` (when requested) is
    discarded here so existing callers see no API or runtime-cost change.
    """
    return _score_query(G, terms, collect_per_term_seeds=False).ranked


def _score_query(
    G: nx.Graph,
    terms: list[str],
    *,
    collect_per_term_seeds: bool,
    path_weight=None,
) -> _QueryScores:
    """Single-pass combined scorer that optionally also records the best seed
    for each normalized query token.

    The combined ranking is byte-identical to what `_score_nodes` produced
    before the refactor; `_score_nodes` is now a thin wrapper that asks for
    `collect_per_term_seeds=False` and returns only `.ranked`.

    When `collect_per_term_seeds=True`, the per-token singleton winner is
    computed alongside the combined score in the *same* per-node visit (it
    reuses the same `norm_label` / `label_tokens` / `source` already evaluated
    for the combined tier), so `_query_graph_text` can feed `best_seed_by_term`
    straight into `_pick_seeds` and skip the T additional whole-graph rescoring
    passes the old per-token `_score_nodes([token])` loop ran.

    Singleton-winner semantics match the legacy per-token path exactly. The
    score itself mirrors `_score_nodes([token])` with `n_terms == 1` (so the
    coverage term is 1 and the per-token tier is unscaled) plus the broader
    joined-singlet tier (which also checks `label_tokens` and `nid_lower`).
    Tie-break order is (1) highest singleton score, (2) highest graph degree,
    (3) shortest displayed label, (4) lexicographically smallest node id —
    exactly what `max(tied, key=degree)` over a sort by `(-score, label_len,
    nid)` produced in the legacy `_pick_seeds` per-token loop. The combined
    trigram candidate set (needles `norm_terms + [joined]`) is a superset of
    each per-token `[t]` candidate set, so iterating combined candidates
    discovers every non-zero singleton-score node for every term.
    """
    scored: list[tuple[float, str]] = []
    # Dedupe tokens, order-preserving (as _pick_seeds already does): a repeated
    # query word must not double-count every tier, and with coverage scaling
    # below it would also inflate the matched-term ratio (#1602).
    raw_terms = [tok for t in terms for tok in _search_tokens(t)]
    norm_terms = list(dict.fromkeys(raw_terms))
    n_terms = len(norm_terms)
    idf = _compute_idf(G, norm_terms)
    # Whole-query string for full-label matching (mirrors _find_node's `term`).
    joined = " ".join(norm_terms)
    # Weight the full-query bonus by the rarest constituent term so a specific
    # multi-word label still outweighs common-token noise; floor at 1.0.
    joined_w = max((idf.get(t, 1.0) for t in norm_terms), default=1.0)
    # Adjacent-term compounds (fork): consecutive query terms joined the way
    # an identifier joins them — "selection report" is how the label
    # SelectionReport tokenizes. Weighted by the rarer constituent, like the
    # whole-query needle above. Consumed by the compound tier in the loop.
    # Pairs come from the raw token sequence, NOT the deduped norm_terms:
    # dedup first would invent adjacencies the user never typed ("cache
    # lookup cache store" would pair "lookup" with "store"). Each distinct
    # pair still counts once, so a repeated pair cannot double its bonus.
    term_pairs: list[tuple[str, str, float]] = list(
        dict.fromkeys(
            (f"{a} {b}", f"{a}{b}", max(idf.get(a, 1.0), idf.get(b, 1.0)))
            for a, b in zip(raw_terms, raw_terms[1:])
        )
    )
    # Trigram prefilter: score only nodes whose text could match a term, falling
    # back to the whole graph when the index isn't selective. The result is
    # identical either way — the per-node scoring below is unchanged and a
    # non-candidate node always scores 0. (IDF above stays a whole-graph statistic.)
    candidate_ids = _trigram_candidates(G, norm_terms + ([joined] if joined else []))
    scoring_terms = norm_terms
    if candidate_ids is None and getattr(G, "_graphify_one_shot_query", False) and (
        index := G.graph.get("_trigram_index")
    ) is not None:
        # The full scan still honors the stock guard. A term with a missing
        # trigram cannot contribute to the literal per-term tiers, which only
        # check fields covered by this index. Keep every term in the coverage
        # denominator and preserve the separate whole-question score.
        postings = index["postings"]
        scoring_terms = [
            term for term in norm_terms
            if len(term) < 3 or all(gram in postings for gram in _trigrams(term))
        ]
    node_iter = (
        G.nodes(data=True) if candidate_ids is None
        else ((nid, G.nodes[nid]) for nid in candidate_ids)
    )
    # Per-token best tracking, only when the caller (the query path) wants the
    # seed metadata. The key tuple is the full multi-key tie-break
    # (`(-singleton_score, -degree, label_len, nid)`), so `min` over the
    # stored key mirrors the legacy `max(tied, key=degree)` over a
    # (-score, label_len, nid)-sorted term_scored list. `None` is comparable
    # as "smaller" than every tuple, so the first non-zero candidate seeds the
    # entry without a separate `if t not in best_by_term` branch.
    best_by_term: dict[str, tuple[tuple, str]] | None = (
        {} if collect_per_term_seeds else None
    )
    node_fields = _node_fields(G)
    degrees, _hub = _degree_data(G)
    for nid, data in node_iter:
        f = node_fields[nid]
        norm_label = f.norm_label
        bare_label = f.bare_label
        # Tokenized form of the label (punctuation stripped, same transform as the
        # query). norm_label may still carry punctuation like ':' or '-', which a
        # tokenized query can never equal; comparing token-joined forms on both
        # sides makes "uoce: dehumidifier driver" match query "uoce dehumidifier
        # driver".
        label_tokens = f.label_tokens
        source = f.source
        rationale = f.rationale
        attr_norm, attr_tokens = f.attr_norm, f.attr_tokens
        # `nid_lower` is needed both by the full-query tier (`if joined`) and by
        # the per-token singleton tier (joined-singlet exact-match check). When
        # neither runs (`joined` empty AND not collecting seeds) the cached value
        # is still free — it was computed once for the index, not per query.
        nid_lower = f.nid_lower if (joined or collect_per_term_seeds) else ""
        # `query` passes a per-node multiplier (tests/docs below source); it scales
        # the combined score and the per-term singleton alike, so the per-term
        # seed guarantee still holds but prefers a source node for each term.
        weight = path_weight(data) if path_weight is not None else 1.0
        score = 0.0
        # Full-query tier: a multi-word query that equals (or prefixes) the whole
        # label must dominate the per-token bag-of-words sums below, so `path`/
        # `query` resolve the same node `explain` does (via _find_node). Without
        # this, no single token equals a multi-word label, the per-token exact
        # tier never fires, and every node sharing the token set ties -> arbitrary
        # node-id sort -> wrong/disconnected endpoint -> false "No path found".
        if joined:
            if joined in (norm_label, bare_label, label_tokens, nid_lower):
                score += _EXACT_MATCH_BONUS * 10 * joined_w
            elif (
                norm_label.startswith(joined)
                or bare_label.startswith(joined)
                or label_tokens.startswith(joined)
            ):
                score += _PREFIX_MATCH_BONUS * 10 * joined_w
            else:
                # Qualified name: the label is `<qualifier>.<rest>` (or a
                # CamelCase variant) and the query names the rest. Ranking
                # below the exact tier — the label is not what was typed — but
                # above what the per-token tiers can add up to for a node whose
                # whole label is one query token (#5080).
                qualified = _node_qualified(G, nid, norm_label)
                if qualified is not None and qualified[0] <= _QUALIFIED_MAX_TOKENS:
                    qualifier_tokens, tail_key = qualified
                    if tail_key and tail_key == joined:
                        score += _QUALIFIED_MATCH_BONUS * joined_w / qualifier_tokens
        # Adjacent-compound tier (fork): a label fusing two adjacent query
        # terms into one identifier (SelectionReport for "selection report")
        # matches neither the full-query tier (the query has more words) nor
        # any per-term exact tier (no single term equals the compound), so
        # the per-term prefix/substring sums bury it under single-word exact
        # labels unrelated to the intent (a Filter class named "Selection").
        # An exact compound match scores between the two: below the
        # whole-query tier, above anything the per-term tiers can sum to
        # for a partial-coverage node. The prefix form sits at the per-term
        # exact tier's scale.
        for pair_spaced, pair_flat, pair_w in term_pairs:
            if pair_spaced == label_tokens or pair_flat in (norm_label, bare_label):
                score += _EXACT_MATCH_BONUS * 5 * pair_w
            elif label_tokens.startswith(pair_spaced) or norm_label.startswith(pair_flat):
                score += _PREFIX_MATCH_BONUS * 10 * pair_w
        # Term coverage (#1602): scale the per-term exact/prefix tiers by the
        # squared fraction of query terms the node's LABEL matches, so a lone
        # generic word that happens to equal a short label (query term "home"
        # vs. a home() leaf) cannot bury nodes that match several of the
        # query's terms. Squaring matters because the exact tier is 10x the
        # prefix tier: at linear coverage a 1-of-10-terms exact match still
        # outscores a 3-of-10 prefix+substring match. Single-term and
        # full-coverage queries are unchanged (coverage == 1), so identifier
        # lookups keep exact-match dominance. Source-file hits score but do
        # not count as coverage: a colliding leaf whose directory shares
        # tokens with the query (common near the intended target) must not
        # win back its exact tier via path fragments. The substring/source
        # bonuses and the full-query tier above stay unscaled.
        matched = 0
        tiered = 0.0
        for t in scoring_terms:
            w = idf.get(t, 1.0)
            # Per-tier contributions for this token, kept separate so the
            # singleton tracking below can reuse them without re-evaluating
            # the same predicates. Three-tier precedence: exact > prefix >
            # substring (take the strongest tier per term so a single term
            # cannot double-count).
            tier_value = 0.0
            substr_value = 0.0
            source_value = 0.0
            if t == norm_label or t == bare_label:
                tier_value = _EXACT_MATCH_BONUS * w
                matched += 1
            elif norm_label.startswith(t) or bare_label.startswith(t):
                tier_value = _PREFIX_MATCH_BONUS * w
                matched += 1
            elif t in norm_label:
                substr_value = _SUBSTRING_MATCH_BONUS * w
                score += substr_value
                matched += 1
            if t in source:
                source_value = _SOURCE_MATCH_BONUS * w
                score += source_value
            # Rationale tier (#2293): recall for "why" questions whose words
            # live only in the attribute. Adds to the score, not to `matched`.
            rationale_value = 0.0
            if rationale and t in rationale:
                rationale_value = _RATIONALE_MATCH_BONUS * w
                score += rationale_value
            # Attribute tier (#3625): recall for questions naming attributes or literal values.
            attr_value = 0.0
            if attr_norm and (t in attr_norm or t in attr_tokens):
                attr_value = _ATTRIBUTE_MATCH_BONUS * w
                score += attr_value
            tiered += tier_value
            if collect_per_term_seeds and best_by_term is not None:
                # Singleton score for [t] on this node, mirroring
                # `_score_nodes(G, [t])` exactly (n_terms == 1, no coverage
                # scaling). The joined-singlet tier is broader than the per-
                # token tier: it also checks `label_tokens` and `nid_lower`,
                # matching the legacy single-token `_score_nodes([t])` call
                # (where `joined == t`).
                if t in (norm_label, bare_label, label_tokens, nid_lower):
                    singleton = _EXACT_MATCH_BONUS * 10 * w
                elif (
                    norm_label.startswith(t)
                    or bare_label.startswith(t)
                    or label_tokens.startswith(t)
                ):
                    singleton = _PREFIX_MATCH_BONUS * 10 * w
                else:
                    singleton = 0.0
                singleton += tier_value + substr_value + source_value + rationale_value + attr_value
                singleton *= weight
                if singleton > 0:
                    # Tie-break key mirrors the legacy sort+max(degree):
                    # (-singleton, -degree, label_len, nid) — the minimum
                    # tuple wins, exactly matching max(tied, key=degree)
                    # over (label_len asc, nid asc)-sorted ties.
                    key = (-singleton, -degrees[nid], f.label_len, nid)
                    cur = best_by_term.get(t)
                    if cur is None or key < cur[0]:
                        best_by_term[t] = (key, nid)
        if tiered:
            score += tiered * (matched / n_terms) ** 2
        score *= weight
        if score > 0:
            scored.append((score, nid))
    # Sort by score desc; break ties toward the shorter label so a concise exact
    # match beats a longer superset that happens to share the same score.
    scored.sort(key=lambda s: (-s[0], node_fields[s[1]].label_len, s[1]))
    best_seed_by_term: dict[str, str] = {}
    term_order: tuple[str, ...] = ()
    if collect_per_term_seeds and best_by_term:
        best_seed_by_term = {t: nid for t, (_key, nid) in best_by_term.items()}
        # Strongest per-term winner first: the key is (-singleton score, -degree, label length, node id), and the
        # singleton score already carries the term's IDF weight, so a specific term's exact match leads and a
        # common term's substring hit trails. The term itself breaks remaining ties, so the order is deterministic.
        term_order = tuple(t for t, _ in sorted(best_by_term.items(), key=lambda kv: (kv[1][0], kv[0])))
    return _QueryScores(ranked=scored, best_seed_by_term=best_seed_by_term, term_order=term_order)


def _pick_scored_endpoint(G: nx.Graph, scored: list[tuple[float, str]], query: str) -> str:
    """Pick a path endpoint from a _score_nodes result, preferring full-token matches.

    The full-query tier in _score_nodes only fires when the query equals or
    prefixes a label, so a query that is a token *subset* of the intended label
    (query "Reject-everything judge" vs. label "Degenerate Reject-Everything
    Judge") gets no bonus, and a node prefix-matching one rare token (label
    "Rejection Summary") can out-score it on IDF alone. Committing to scored[0]
    then anchors the path on an unrelated — often disconnected — node and yields
    a false "No path found". Scan the score-ordered list and take the first
    candidate whose label contains EVERY query token; when the top candidate
    already full-matches, or no candidate does, this is exactly scored[0].

    `scored` must be non-empty (both callers return early on no match).
    """
    qtokens = set(_search_tokens(query))
    if not qtokens:
        return scored[0][1]
    for _score, nid in scored:
        if qtokens <= set(_search_tokens(G.nodes[nid].get("label") or nid)):
            return nid
    return scored[0][1]


def _pick_seeds(
    scored: list[tuple[float, str]],
    max_k: int = 3,
    gap_ratio: float = 0.2,
    *,
    G: "nx.Graph | None" = None,
    best_seed_by_term: dict[str, str] | None = None,
    term_order: "tuple[str, ...] | list[str] | None" = None,
) -> list[str]:
    """Select BFS seed nodes, stopping when score drops too far below the top.

    Prevents high-frequency noise terms (error, exception) from stealing seed
    slots from a dominant identifier match. When FooBarService scores 1000 and
    error nodes score 1.0, only FooBarService is seeded — the score gap is 99.9%
    which is well above the 20% threshold that would allow additional seeds.

    That same gap_ratio cutoff has a failure mode on multi-term natural-language
    queries: if one term happens to hit an EXACT label match on a node that is
    otherwise unrelated to the query's intent (e.g. a common word that is also
    used as an unrelated identifier or field name elsewhere in the corpus), it
    can outscore every SUBSTRING match on the query's other, actually-relevant
    terms by ~1000x (see `_EXACT_MATCH_BONUS` vs. `_SUBSTRING_MATCH_BONUS`).
    The 20%-gap cutoff then silently discards all of those substring-tier
    seeds, so the BFS traversal only ever explores the neighborhood of the one
    unrelated exact match — see #1445.

    When `G` and `best_seed_by_term` are supplied, this guarantees at least one
    seed per distinct query term that has any match at all, so one term's
    incidental collision cannot starve out the others. The per-token winners
    in `best_seed_by_term` are precomputed by `_score_query` (during the same
    traversal that produced `scored`) so this function no longer rescores the
    graph per term — see #1445 and the `_score_query` docstring. The #1766
    label cap yields to this guarantee only when the term is absent from the
    shared label, since a seeded same-label node then can't cover it (#5027).

    Coverage scaling in _score_nodes (#1602) now dampens a lone collision's
    exact tier on multi-term queries, which brings label-matching relevant
    nodes back inside the gap window; this per-term guarantee remains
    load-bearing for relevant nodes matched only via substrings, whose flat
    scores a dampened collision can still exceed.
    """
    if not scored:
        return []

    # Deduplicate seeds by (normalized) label so a generic, homonymous symbol —
    # e.g. dozens of route handlers all labelled `GET`/`POST`, or a `handler`
    # repeated across a framework — contributes at most one seed instead of
    # consuming every slot and flooding the BFS with near-identical neighborhoods
    # (#1766). The key mirrors _score_nodes' normalization so `GET`/`Get`/`get`
    # collapse together. When G is absent we can't read labels, so fall back to
    # the (unique) node id, which is a no-op — preserving the old behavior.
    def _seed_label_key(nid: str) -> str:
        if G is None:
            return nid
        data = G.nodes[nid]
        return (data.get("norm_label")
                or _strip_diacritics(data.get("label") or "").lower()) or nid

    top_score = scored[0][0]
    seeds: list[str] = []
    seen_labels: set[str] = set()
    for score, nid in scored:
        if len(seeds) >= max_k:
            break
        if seeds and score < top_score * gap_ratio:
            break
        key = _seed_label_key(nid)
        if key in seen_labels:
            continue
        seen_labels.add(key)
        seeds.append(nid)

    if G is not None and best_seed_by_term:
        # Guarantee one seed per distinct query term that has any match at all,
        # so an incidental exact match on one term cannot starve matches on
        # other terms (#1445). Iterate tokens in a deterministic sorted order
        # so seeds added by this loop have a stable order independent of dict
        # iteration — preserving the legacy `_pick_seeds(terms=...)` behavior
        # which iterated `sorted({tok ...})`. Per-token winners arrive
        # precomputed in `best_seed_by_term` from `_score_query`'s single
        # traversal, so `_pick_seeds` no longer rescoring the graph per term.
        # The per-label dedup cap also gates these additions, so the guarantee
        # cannot reintroduce a second copy of an already-seeded generic label
        # (#1766), unless the term is not in that label (#5027, see below).
        # With `term_order` (from `_score_query`), the guaranteed seeds follow the strength of each term's best
        # match, strongest first, so the seeds the renderer prints first are the strongest; without it, the
        # legacy sorted-term order.
        ordered_terms = [t for t in (term_order or ()) if t in best_seed_by_term]
        ordered_terms += sorted(t for t in best_seed_by_term if t not in set(ordered_terms))
        for term in ordered_terms:
            best_nid = best_seed_by_term[term]
            # Honor the same per-label cap so the per-term guarantee can't
            # reintroduce a second copy of an already-seeded generic label.
            # The cap applies only when `term` is in the label: then the
            # seeded twin matches `term` through that same label. Otherwise
            # this node won `term` via its path/rationale/attributes, the
            # twin may not match it at all, and dropping it would leave the
            # term with no seed (#5027).
            key = _seed_label_key(best_nid)
            if best_nid not in seeds and (key not in seen_labels or term not in key):
                seen_labels.add(key)
                seeds.append(best_nid)
    return seeds


# Verb-shaped tokens that express the RELATION a query asks about ("who calls
# X", "what uses Y") rather than a symbol to look up. `_query_terms` keeps them
# on purpose (a corpus can legitimately define an identifier named `calls`, see
# #1597), but they must not be handed a guaranteed seed slot in `_pick_seeds`:
# an incidental prefix match (e.g. "calls" prefixing `.callStoreWithAmount()`)
# would otherwise seat an unrelated decoy as a BFS root (#2507). Demotion
# happens at the `_query_graph_text` call site, so `_score_query`'s ranking —
# where such a verb can still win a seat on merit via the gap window — is
# untouched. Deliberately verbs only; relation NOUNS (module, field, return)
# stay eligible for the guarantee.
_RELATIONAL_INTENT_TERMS: frozenset[str] = frozenset({
    "call", "calls", "called", "caller", "callers",
    "invoke", "invokes", "invoked",
    "use", "uses", "used", "using",
    "import", "imports", "imported",
    "export", "exports", "exported",
    "extend", "extends", "extended",
    "implement", "implements", "implemented",
    "depend", "depends",
    "reference", "references", "referenced",
})


_CONTEXT_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("call", ("call", "calls", "called", "caller", "callers", "invoke", "invokes", "invoked")),
    ("import", ("import", "imports", "imported", "module", "modules")),
    ("field", ("field", "fields", "member", "members", "property", "properties")),
    ("parameter_type", ("parameter", "parameters", "param", "params", "argument", "arguments")),
    ("return_type", ("return", "returns", "returned")),
    ("generic_arg", ("generic", "generics", "template", "templates")),
)


_CONTEXT_FILTER_ALIASES: dict[str, str] = {
    "param": "parameter_type",
    "params": "parameter_type",
    "parameter": "parameter_type",
    "parameters": "parameter_type",
    "argument": "parameter_type",
    "arguments": "parameter_type",
    "arg": "parameter_type",
    "args": "parameter_type",
    "return": "return_type",
    "returns": "return_type",
    "returned": "return_type",
    "generic": "generic_arg",
    "generics": "generic_arg",
    "template": "generic_arg",
    "templates": "generic_arg",
    "annotation": "attribute",
    "annotations": "attribute",
    "decorator": "attribute",
    "decorators": "attribute",
    "calls": "call",
    "called": "call",
    "invoke": "call",
    "invocation": "call",
    "fields": "field",
    "property": "field",
    "properties": "field",
    "member": "field",
    "members": "field",
    "imports": "import",
    "imported": "import",
    "module": "import",
    "modules": "import",
    "exports": "export",
    "exported": "export",
    "inherit": "inherits",
    "inherited": "inherits",
    "inheritance": "inherits",
    "subclass": "inherits",
    "subclasses": "inherits",
    "superclass": "inherits",
    "implements": "implements",
    "implemented": "implements",
    "interface": "implements",
    "interfaces": "implements",
    "extends": "extends",
}

# Heritage relations, which a context filter matches by relation name as well as
# by context. They are the one structural family the extractors disagree on:
# TypeScript tags them `context="type"`, while C#, Java and Python emit them
# with no context at all, so a filter that only read `context` could never
# reach inheritance in those languages (#5178). `type` deliberately stays out
# of this set — it means the TypeScript context and nothing more, or a
# TypeScript graph would start losing edges from its other contexts.
_HERITAGE_RELATIONS = frozenset({"inherits", "implements", "extends"})

# Relations a `call` filter matches whatever their context. A `calls` edge's
# context says where the call was found, not whether it is one:
# `merge-graphs` finishes a member call into another repo as a `calls` edge
# with `context="cross_repo"` (#3152), so a filter that only read `context`
# dropped exactly the calls that cross a repository boundary from "who calls
# X". The shared-type links carry the same context but another relation, so
# they stay out.
_CONTEXT_RELATIONS: dict[str, frozenset[str]] = {"call": frozenset({"calls"})}


# Context names that have a 1:1 edge-relation counterpart. Used when a graph
# has `relation` but no `context` (the usual LLM-extracted shape, #2529).
_CONTEXT_TO_RELATION: dict[str, str] = {
    "call": "calls",
    "import": "imports",
    "export": "exports",
}


def _normalize_context_filters(filters: list[str] | None) -> list[str]:
    if not filters:
        return []
    normalized: list[str] = []
    seen: set[str] = set()
    for value in filters:
        key = _strip_diacritics(str(value)).strip().lower()
        if not key:
            continue
        key = _CONTEXT_FILTER_ALIASES.get(key, key)
        if key not in seen:
            seen.add(key)
            normalized.append(key)
    return normalized


def _infer_context_filters(question: str) -> list[str]:
    lowered = {
        _strip_diacritics(token).lower()
        for token in question.replace("?", " ").replace(",", " ").split()
    }
    inferred: list[str] = []
    for context, hints in _CONTEXT_HINTS:
        if any(hint in lowered for hint in hints):
            inferred.append(context)
    return inferred


def _resolve_context_filters(question: str, explicit_filters: list[str] | None = None) -> tuple[list[str], str | None]:
    normalized = _normalize_context_filters(explicit_filters)
    if normalized:
        return normalized, "explicit"
    inferred = _infer_context_filters(question)
    if inferred:
        return inferred, "heuristic"
    return [], None


def _edge_matches_context(data: dict, filters: set[str]) -> bool:
    """True when an edge belongs in a context-filtered traversal (#2529).

    Match the explicit ``context`` attribute first. A ``call`` filter also
    keeps every ``calls`` edge whatever context it carries (``cross_repo``
    from ``merge-graphs`` per #5257, ``bloc_event``, or any other) via
    ``_CONTEXT_RELATIONS``. A heritage filter likewise keeps
    ``inherits``/``implements``/``extends`` even when the edge carries another
    context (#5178). When ``context`` is absent (LLM-built graphs almost
    never set it), also match ``relation`` against the filter name and the
    1:1 ``call``/``calls`` mapping. An explicit other context still blocks
    that generic fallback, so an ``imports`` edge tagged ``bloc_event`` stays
    out of an ``import`` traversal.
    """
    ctx = data.get("context")
    if ctx in filters:
        return True
    rel = data.get("relation")
    if isinstance(rel, str) and rel and (
        rel in (filters & _HERITAGE_RELATIONS)
        or any(rel in _CONTEXT_RELATIONS.get(f, frozenset()) for f in filters)
    ):
        return True
    if ctx:
        # An explicit context that names another filter still blocks the
        # generic relation fallback. It does not apply to the relations matched
        # above: a ``calls`` edge tagged ``bloc_event`` is kept by a ``call``
        # filter (#5257).
        return False
    if not isinstance(rel, str) or not rel:
        return False
    if rel in filters:
        return True
    return any(_CONTEXT_TO_RELATION.get(f) == rel for f in filters)


def _filters_with_matching_edges(G: nx.Graph, filters: list[str]) -> list[str]:
    """Subset of ``filters`` that at least one edge in ``G`` actually matches."""
    if not filters:
        return []
    remaining = set(filters)
    present: set[str] = set()
    edge_iter = (
        (d for *_, d in G.edges(keys=True, data=True))
        if isinstance(G, (nx.MultiGraph, nx.MultiDiGraph))
        else (d for *_, d in G.edges(data=True))
    )
    for data in edge_iter:
        if not remaining:
            break
        for f in list(remaining):
            if _edge_matches_context(data, {f}):
                present.add(f)
                remaining.discard(f)
    return [f for f in filters if f in present]


def _seeds_have_incident_edges(G: nx.Graph, start_nodes: list[str]) -> bool:
    """True when at least one seed has a remaining incident edge."""
    for nid in start_nodes:
        if nid in G and G.degree(nid) > 0:
            return True
    return False


def _filter_graph_by_context(G: nx.Graph, context_filters: list[str] | None) -> nx.Graph:
    filters = set(_normalize_context_filters(context_filters))
    if not filters:
        return G
    H = G.__class__()
    H.add_nodes_from(G.nodes(data=True))
    if isinstance(G, (nx.MultiGraph, nx.MultiDiGraph)):
        for u, v, key, data in G.edges(keys=True, data=True):
            if _edge_matches_context(data, filters):
                H.add_edge(u, v, key=key, **data)
    else:
        for u, v, data in G.edges(data=True):
            if _edge_matches_context(data, filters):
                H.add_edge(u, v, **data)
    return H


def _complete_induced_edges(G: nx.Graph, visited: set[str], edges_seen: list[tuple]) -> None:
    """Append edges between visited nodes that the traversal never recorded (#2323).

    Both traversals only record an edge that *discovers* an unvisited neighbour,
    so what they return is a traversal tree, not the induced subgraph over the
    nodes they return. `_bfs` marks every seed visited up front, so an edge
    between two seeds can never be recorded — the reported symptom, where both
    endpoints render and the edge between them does not. It drops ordinary
    cross-edges for the same reason. `_dfs` appends on push rather than on
    visit, so it already captured those; its one gap is an edge between two
    non-seed hubs, since neither endpoint is ever expanded.

    Scans only edges incident to `visited`, so cost tracks the subgraph rather
    than the whole graph, bounded by O(2E) overall. A visited hub is rescanned
    in full even though the traversal deliberately did not expand it — that is
    unavoidable, since a hub-to-hub edge is exactly the case `_dfs` misses.
    `G` here is the context-filtered `traversal_graph` (see
    `_query_graph_text`), so a filtered-out relation cannot reappear.

    Self-loops are skipped. A recursive function legitimately carries one, but
    neither traversal has ever recorded one (`n` is always already visited when
    its own self-loop is examined), and surfacing them is a separate output
    change from the missing edges reported here.

    Dedup keys on the ordered pair for directed graphs and the unordered pair
    otherwise: on a DiGraph `u->v` and `v->u` are genuinely distinct edges
    (mutual recursion, circular imports), and collapsing them would drop a real
    one. On a multigraph the traversal still records one entry per pair; the
    renderer expands it into one line per parallel edge (`_subgraph_to_text`,
    #4500).

    Traversal edges keep their discovery order; completions are appended after.
    """
    directed = G.is_directed()

    def _key(u: str, v: str):
        return (u, v) if directed else frozenset((u, v))

    seen = {_key(u, v) for u, v in edges_seen}
    # sorted() so the appended order can't shift run-to-run with CPython's
    # per-process string-hash seed, the same reason the renderer sorts (#1753).
    for u, v in G.edges(sorted(visited, key=str)):
        if u == v or v not in visited:
            continue
        key = _key(u, v)
        if key in seen:
            continue
        seen.add(key)
        edges_seen.append((u, v))


def _traversal_index(G: nx.Graph):
    """Integer-indexed adjacency for BFS/DFS, cached once per graph object.

    `adj[i]` is the position list for `G.neighbors(ids[i])`, in the exact order
    networkx yields neighbours (insertion order), so traversal order — and thus
    the rendered edge order — is unchanged. Walking ints instead of string ids
    through networkx views removes a dict lookup and a view construction per
    visited neighbour, which dominated BFS on the large graph. Cached like the
    trigram index, guarded by the node count (`number_of_edges()` is O(N) in
    networkx, so it must never appear in a cache guard).
    """
    cached = G.graph.get("_adj_index")
    n = G.number_of_nodes()
    if cached is not None and cached[0] == n:
        return cached[1]
    ids = list(G.nodes())
    pos = {nid: i for i, nid in enumerate(ids)}
    adj = [[pos[nb] for nb in G.neighbors(nid)] for nid in ids]
    degrees, _hub = _degree_data(G)
    deg_list = [degrees[nid] for nid in ids]
    index = (ids, pos, adj, deg_list)
    G.graph["_adj_index"] = (n, index)
    return index


def _complete_induced_edges_indexed(
    ids: list[str],
    adj: list[list[int]],
    directed: bool,
    visited: set[int],
    edges_seen: list[tuple[int, int]],
) -> None:
    """`_complete_induced_edges` over integer positions.

    Same scan, same order, same dedupe: nodes in `sorted(visited)` string order,
    neighbours in insertion order, and the same ordered/unordered key set the
    string version builds (`G.edges(nbunch)` itself does not dedupe — the key
    set is the only filter, which is why a directed mutual edge keeps both
    directions). Only the data structure walked is different.
    """
    seen: set[tuple[int, int]] = set()
    if directed:
        for u, v in edges_seen:
            seen.add((u, v))
    else:
        for u, v in edges_seen:
            seen.add((u, v) if u < v else (v, u))
    for ui in sorted(visited, key=lambda idx: str(ids[idx])):
        for vi in adj[ui]:
            if vi == ui or vi not in visited:
                continue
            key = (ui, vi) if directed else ((ui, vi) if ui < vi else (vi, ui))
            if key in seen:
                continue
            seen.add(key)
            edges_seen.append((ui, vi))


def _bfs(G: nx.Graph, start_nodes: list[str], depth: int) -> tuple[set[str], list[tuple]]:
    # Hub threshold: nodes above this degree are not expanded as transit.
    # p99 of degree distribution, floored at 50 to avoid over-blocking small graphs.
    hub_threshold = _degree_data(G)[1]
    ids, pos, adj, deg_list = _traversal_index(G)
    start_idx = [pos[n] for n in start_nodes]
    seed_set = set(start_idx)
    visited: set[int] = set(start_idx)
    # Ordered, not sets: iterating a set of node ids follows the per-process
    # string-hash seed, so the EDGE lines (and which of them survive the token
    # budget) changed from run to run. Seeds go in ranked order, and each
    # level in the order it was discovered.
    frontier = list(dict.fromkeys(start_idx))
    edges_seen: list[tuple[int, int]] = []
    for _ in range(depth):
        next_frontier: dict[int, None] = {}
        for n in frontier:
            # Don't expand through high-degree hubs (except seeds - a hub that
            # is the starting node should still be explored).
            if n not in seed_set and deg_list[n] >= hub_threshold:
                continue
            for neighbor in adj[n]:
                if neighbor not in visited:
                    next_frontier[neighbor] = None
                    edges_seen.append((n, neighbor))
        visited.update(next_frontier)
        frontier = list(next_frontier)
    _complete_induced_edges_indexed(ids, adj, G.is_directed(), visited, edges_seen)
    return {ids[i] for i in visited}, [(ids[u], ids[v]) for u, v in edges_seen]


def _dfs(G: nx.Graph, start_nodes: list[str], depth: int) -> tuple[set[str], list[tuple]]:
    hub_threshold = _degree_data(G)[1]
    ids, pos, adj, deg_list = _traversal_index(G)
    start_idx = [pos[n] for n in start_nodes]
    seed_set = set(start_idx)
    visited: set[int] = set()
    edges_seen: list[tuple[int, int]] = []
    stack = [(n, 0) for n in reversed(start_idx)]
    while stack:
        node, d = stack.pop()
        if node in visited or d > depth:
            continue
        visited.add(node)
        if node not in seed_set and deg_list[node] >= hub_threshold:
            continue
        for neighbor in adj[node]:
            if neighbor not in visited:
                stack.append((neighbor, d + 1))
                edges_seen.append((node, neighbor))
    _complete_induced_edges_indexed(ids, adj, G.is_directed(), visited, edges_seen)
    return {ids[i] for i in visited}, [(ids[u], ids[v]) for u, v in edges_seen]


def _subgraph_to_text(G: nx.Graph, nodes: set[str], edges: list[tuple], token_budget: int = 2000, *, seeds: list[str] | None = None, scores: dict[str, float] | None = None) -> str:
    """Render subgraph as text, cutting at token_budget (approx 3 chars/token).

    seeds: exact-match nodes rendered first before the degree-sorted expansion,
    so the queried symbol always appears at the top of the output.

    scores: `query`'s node scores. When given, the answer is file-first: seeds
    and then the other nodes are grouped by file, best-scoring file first.
    """
    char_budget = token_budget * 3
    degrees, _hub = _degree_data(G)
    # Work-memory overlay (derived sidecar) stashed on the graph at load time.
    # Empty when no sidecar exists, so un-annotated output stays byte-identical.
    overlay = getattr(G, "graph", {}).get("_learning_overlay") or None
    seed_set = set(seeds or [])
    seed_hits = [n for n in (seeds or []) if n in nodes]
    # Rank non-seed nodes by hop distance from the seeds so the node that answers
    # the query (a direct hit or its close neighbors) survives the budget cut
    # instead of being pushed past it by incidental high-degree hubs (#BUG2). BFS
    # discovery order was discarded upstream (_bfs returns a set), so recompute
    # layers here over BOTH edge directions. Deterministic: neighbor iteration is
    # insertion-ordered and the sort key ends in str(n) (no hash-order).
    def _adj(n):
        if G.is_directed():
            yield from G.successors(n)
            yield from G.predecessors(n)
        else:
            yield from G.neighbors(n)
    dist: dict[str, int] = {n: 0 for n in seed_hits}
    frontier, hop = seed_hits, 0
    while frontier:
        hop += 1
        nxt = []
        for n in frontier:
            for nb in _adj(n):
                if nb in nodes and nb not in dist:
                    dist[nb] = hop
                    nxt.append(nb)
        frontier = nxt
    if scores:
        # File-first (query only): rank files by their best-scoring node in the
        # answer, then list the seeds, and after them the other nodes, file by
        # file (best file first), by score, then by hop and degree as before.
        # Nodes the question did not match keep the old order after every
        # matched file.
        file_best: dict[str, float] = {}
        for n in nodes:
            sc = scores.get(n, 0.0)
            if sc > 0:
                f = str(G.nodes[n].get("source_file") or "")
                if sc > file_best.get(f, 0.0):
                    file_best[f] = sc
        file_rank = {f: i for i, (f, _) in enumerate(sorted(file_best.items(), key=lambda kv: (-kv[1], kv[0])))}
        unranked = len(file_rank)

        def _order(n: str):
            f = str(G.nodes[n].get("source_file") or "")
            sc = scores.get(n, 0.0)
            fr = file_rank.get(f, unranked) if sc > 0 else unranked
            return (fr, -sc, dist.get(n, 1 << 30), -degrees[n], str(n))

        seed_hits = sorted(seed_hits, key=_order)
        ordered = seed_hits + sorted(nodes - seed_set, key=_order)
    else:
        ordered = seed_hits + sorted(
            nodes - seed_set,
            key=lambda n: (dist.get(n, 1 << 30), -degrees[n], str(n)),
        )
    # NODE lines depend only on the node (and the static learning overlay), never
    # on the query, so render each once per graph generation and reuse it. A
    # truncated query used to build a line for every visited node and discard
    # all but the first few dozen; on the 70k-node grafana graph that was most of
    # a warm query. The node-count guard mirrors the other per-graph caches.
    n_nodes = G.number_of_nodes()
    cached_lines = G.graph.get("_node_line_cache")
    # Keyed to the overlay object as well: the sidecar is attached to G.graph
    # after load (and tests reassign it), so a line rendered with no overlay must
    # not be reused once one appears.
    if (
        cached_lines is not None
        and cached_lines[0] == n_nodes
        and cached_lines[1] is overlay
    ):
        line_cache = cached_lines[2]
    else:
        line_cache = {}
        G.graph["_node_line_cache"] = (n_nodes, overlay, line_cache)

    def _node_line(nid: str) -> str:
        cached = line_cache.get(nid)
        if cached is not None:
            return cached
        d = G.nodes[nid]
        # Every LLM-derived field passes through sanitize_label before being
        # concatenated into MCP tool output (F-010): an attacker who controls a
        # corpus document can otherwise inject ANSI escapes, fake graphify-out
        # log lines, or prompt-injection markup into the model's context via
        # source_file / source_location / community.
        # The learning= suffix is appended INSIDE the bracket and BEFORE the
        # budget check below, so it counts in char_budget accounting.
        entry = overlay.get(str(nid)) if overlay else None
        learning_suffix = ""
        if entry:
            status = sanitize_label(str(entry.get("status", "")))
            if status:
                learning_suffix = f" learning={status}{':stale' if entry.get('stale') else ''}"
        attrs = d.get("attributes")
        attrs_suffix = ""
        if isinstance(attrs, dict) and attrs:
            pairs = []
            for k, v in sorted(attrs.items()):
                if isinstance(v, (dict, list)):
                    v_str = json.dumps(v, sort_keys=True)
                elif isinstance(v, str):
                    v_str = f'"{v}"'
                elif isinstance(v, bool):
                    v_str = "true" if v else "false"
                elif v is None:
                    v_str = "null"
                else:
                    v_str = str(v)
                if len(v_str) > 60:
                    v_str = v_str[:57] + "..."
                pairs.append(f"{k}={v_str}")
                if len(pairs) >= 10:
                    pairs.append("...")
                    break
            attrs_summary = ", ".join(pairs)
            if len(attrs_summary) > 200:
                attrs_summary = attrs_summary[:197] + "..."
            attrs_suffix = f" attrs={{{sanitize_label(attrs_summary)}}}"
        line = (
            f"NODE {sanitize_label(d.get('label', nid))} "
            f"[src={sanitize_label(str(d.get('source_file', '')))} "
            f"loc={sanitize_label(str(d.get('source_location', '')))} "
            f"community={sanitize_label(str(d.get('community_name') or d.get('community', '')))}"
            f"{learning_suffix}"
            f"{attrs_suffix}]"
        )
        line_cache[nid] = line
        return line

    node_lines = [_node_line(nid) for nid in ordered]
    node_chars = sum(len(l) + 1 for l in node_lines)
    total_nodes = len(node_lines)

    def _edge_lines() -> list[str]:
        out: list[str] = []
        for u, v in edges:
            if u in nodes and v in nodes:
                # One EDGE line per relationship: on a multigraph a pair can
                # carry several edges (e.g. contains + calls), each with its
                # own metadata (#4500). The traversal records one entry per
                # pair; expanding here keeps every relationship visible.
                for d in edge_datas(G, u, v):
                    # (u, v) is BFS/DFS visit order, not necessarily the true edge
                    # direction: on an undirected graph G.neighbors() walks callers
                    # and callees alike, so a caller->callee edge renders backwards
                    # whenever the callee is visited first. _src/_tgt (stashed on the
                    # edge data by the `query` CLI loader) carry the real direction;
                    # fall back to (u, v) for graphs/edges that don't set them.
                    src = d.get("_src", u)
                    tgt = d.get("_tgt", v)
                    # Guard against a stray/dangling _src/_tgt (hand-edited or adversarial
                    # graph.json): only trust them when they name exactly this edge's
                    # endpoints, else fall back to (u, v). Without this, G.nodes[src]
                    # would KeyError on an unknown id (#2080 review).
                    if {src, tgt} != {u, v}:
                        src, tgt = u, v
                    context = d.get("context")
                    context_suffix = f" context={sanitize_label(str(context))}" if context else ""
                    # The relation SITE (call/import/reference line in the source's
                    # file), not a def line — so "who calls X" cites a clickable call
                    # location, not the caller's def (#BUG1).
                    _loc = str(d.get("source_location") or "")
                    at_suffix = (
                        f" at={sanitize_label(str(d.get('source_file') or ''))}:{sanitize_label(_loc)}"
                        if _loc else ""
                    )
                    line = (
                        f"EDGE {sanitize_label(G.nodes[src].get('label', src))} "
                        f"--{sanitize_label(str(d.get('relation', '')))} "
                        f"[{sanitize_label(str(d.get('confidence', '')))}{context_suffix}]--> "
                        f"{sanitize_label(G.nodes[tgt].get('label', tgt))}{at_suffix}"
                    )
                    out.append(line)
        return out

    if node_chars - 1 > char_budget and total_nodes:
        # The char budget runs out inside the node block, so no EDGE line can
        # reach the output or the shown-node count. Decide truncation from the
        # node block alone instead of rendering every edge first (the old path
        # built them all and then cut above them).
        node_block = "\n".join(node_lines)
        cut_at = node_block[:char_budget].rfind("\n")
        cut_at = cut_at if cut_at > 0 else char_budget
        # Never cut the seed nodes: they render first, so if the budget lands
        # inside the seed block, extend the cut to cover it. The symbol the
        # question named must always be in the answer (#BUG2). Seeds are bounded
        # (_pick_seeds max_k + one per term), so the overshoot is a few lines.
        # `min(seed_block_end, len(output))` is provably `seed_block_end` here:
        # every seed is a node line and the node block is already longer than
        # the budget.
        if seed_hits:
            seed_block_end = sum(len(node_lines[i]) + 1 for i in range(len(seed_hits))) - 1
            cut_at = max(cut_at, seed_block_end)
        shown_nodes = node_block[:cut_at].count("\nNODE ") + (1 if node_block.startswith("NODE ") else 0)
        cut_count = total_nodes - shown_nodes
        if cut_count > 0:
            # Same notice the general path below emits, with the same numbers:
            # `len(output)` is `node_chars - 1` when no edge line exists and at
            # least `node_chars` otherwise, which is all `min()` needs.
            edge_present = any(u in nodes and v in nodes for u, v in edges)
            output_len = node_chars if edge_present else node_chars - 1
            full_budget = (min(node_chars, output_len) + 2) // 3
            return (
                f"[!] TRUNCATED: showing {shown_nodes} of {total_nodes} nodes "
                f"(~{token_budget}-token budget). The answer may be among the "
                f"{cut_count} cut nodes — raise the token budget to {full_budget} to get "
                f"all {total_nodes} (CLI: --budget {full_budget}, MCP: "
                f"token_budget={full_budget}). To narrow the result, lower the traversal depth "
                f"or get_node for a specific symbol.\n\n"
                + node_block[:cut_at]
                + f"\n... (truncated — {cut_count} more nodes cut by ~{token_budget}-token budget)"
            )

    lines = node_lines + _edge_lines()
    output = "\n".join(lines)
    if len(output) > char_budget:
        cut_at = output[:char_budget].rfind("\n")
        cut_at = cut_at if cut_at > 0 else char_budget
        # Never cut the seed nodes: they render first, so if the budget lands
        # inside the seed block, extend the cut to cover it. The symbol the
        # question named must always be in the answer (#BUG2). Seeds are bounded
        # (_pick_seeds max_k + one per term), so the overshoot is a few lines.
        if seed_hits:
            seed_block_end = sum(len(lines[i]) + 1 for i in range(len(seed_hits))) - 1
            cut_at = max(cut_at, min(seed_block_end, len(output)))
        shown_nodes = output[:cut_at].count("\nNODE ") + (1 if output.startswith("NODE ") else 0)
        cut_count = total_nodes - shown_nodes
        # Nodes render before edges, so a char-budget overflow whose cut lands
        # past the last NODE line drops only trailing edges — no whole node is
        # lost. Announcing "showing N of N nodes … among the 0 cut nodes" then
        # reads as a false truncation warning that teaches an agent to distrust a
        # complete answer and burn follow-up narrowing calls for nodes that were
        # never cut (#2601). When every node is shown the answer is complete, so
        # edges are never dropped either (returning output[:cut_at] here would
        # silently truncate them) — but that completeness guarantee is exactly
        # why a query can quietly cost 4-6x its requested budget once the last
        # node crosses the fit line (#2784): the check above only ever compared
        # the FULL output (nodes+edges) against char_budget, so this branch was
        # already known to be over budget, yet said nothing about it. Report the
        # real size instead of silence — still the complete, non-truncated
        # answer, just an honest one.
        if cut_count == 0:
            # Reached only inside `len(output) > char_budget`, so every node
            # fits but the full nodes+edges output does not: an honest
            # over-budget notice, never a truncation.
            total_edges = sum(1 for l in lines if l.startswith("EDGE "))
            est_tokens = len(output) // 3
            return (
                f"[i] Complete answer over budget: all {total_nodes} nodes and "
                f"{total_edges} edges shown (~{est_tokens} tokens vs the "
                f"requested ~{token_budget}-token budget). Edges are never "
                f"dropped once every node fits, so this is already the full "
                f"answer — raising --budget further will not shrink it. Use a smaller "
                f"traversal depth or get_node for a specific "
                f"symbol to reduce size instead.\n\n"
            ) + output
        # Prominent notice at the TOP so a truncated answer can never be mistaken
        # for a complete one — silence used to read as absence (#BUG2). The
        # notice + end marker sit OUTSIDE char_budget by design (two bounded
        # wrapper lines, like the existing end marker).
        # Smallest budget whose cut keeps every NODE line; past that, edges are never dropped.
        full_budget = (min(node_chars, len(output)) + 2) // 3
        output = (
            f"[!] TRUNCATED: showing {shown_nodes} of {total_nodes} nodes "
            f"(~{token_budget}-token budget). The answer may be among the "
            f"{cut_count} cut nodes — raise the token budget to {full_budget} to get "
            f"all {total_nodes} (CLI: --budget {full_budget}, MCP: "
            f"token_budget={full_budget}). To narrow the result, lower the traversal depth "
            f"or get_node for a specific symbol.\n\n"
            + output[:cut_at]
            + f"\n... (truncated — {cut_count} more nodes cut by ~{token_budget}-token budget)"
        )
    return output


def _cut_lines_to_budget(lines: list[str], token_budget: int, narrow_hint: str) -> str:
    """Render pre-built lines under the same ~3-chars/token budget rule as
    _subgraph_to_text; over-budget output is cut at a line boundary with a count and a
    narrowing hint instead of flooding the caller's context window."""
    output = "\n".join(lines)
    char_budget = token_budget * 3
    if len(output) <= char_budget:
        return output
    cut_at = output[:char_budget].rfind("\n")
    cut_at = cut_at if cut_at > 0 else char_budget
    kept = output[:cut_at]
    shown = kept.count("\n") + 1
    cut_count = len(lines) - shown
    full_budget = (len(output) + 2) // 3
    # Announce truncation at the TOP as well, matching _subgraph_to_text — a
    # bottom-only marker reads as silence/absence (the BUG-2 fix rationale). The
    # notice sits outside char_budget by design (one bounded wrapper line).
    return (
        f"[!] TRUNCATED: showing {shown} of {len(lines)} lines "
        f"(~{token_budget}-token budget). Raise the token budget to {full_budget} "
        f"to get all {len(lines)} (token_budget={full_budget}). {narrow_hint}\n\n"
        + kept
        + f"\n... (truncated — {cut_count} more lines cut by ~{token_budget}-token budget. "
        + narrow_hint
        + ")"
    )


def _display_graph_path(graph_path: str) -> str:
    """Render a graph path for the query header.

    Relative to the CWD when it sits underneath it — `graphify-out/graph.json`,
    which is the ordinary case and stays short. Absolute otherwise, because a
    graph outside the directory you are standing in is precisely the situation
    the header exists to make visible (#2789). Always POSIX separators so the
    line reads the same on either platform. Falls back to the path as given if
    it cannot be resolved; this is a display helper and must never be the reason
    a query fails.
    """
    try:
        p = Path(graph_path).resolve()
        try:
            return p.relative_to(Path.cwd().resolve()).as_posix()
        except ValueError:
            return p.as_posix()
    except (OSError, RuntimeError, ValueError):
        return str(graph_path)


def _traversal_view(G: nx.Graph) -> nx.Graph:
    """Undirected copy of `G` for BFS/DFS, with true direction kept per edge.

    `_load_graph` forces `directed: True` so renderers can recover stored arc
    order (#2309), and on a DiGraph `G.neighbors()` yields successors only. The
    query traversals rely on `neighbors()`, so a seed with no outgoing edges — a
    leaf function that is only ever called, imported and contained — expanded
    to nothing: `query_graph` over MCP answered with the seed alone while the
    CLI `query`, which loads the same file undirected, returned the callers,
    the test and the neighbouring modules. Every other MCP tool was unaffected:
    `get_neighbors` walks successors and predecessors explicitly, and
    `shortest_path` builds its own graph from `_src`/`_tgt`.

    Mirrors the CLI loader: traverse undirected, stash `_src`/`_tgt` on each
    edge so `_subgraph_to_text` still renders caller->callee regardless of the
    side the traversal reached the edge from. Markers already present on an
    edge win, for the same reason as in the CLI (#2309). An undirected input is
    returned as-is, so the CLI path is unchanged.

    Mutual arcs `u->v` and `v->u` (mutual recursion, a circular import) fold
    into one undirected edge on a plain `DiGraph` input, the later one winning
    — the same fold the CLI loader performs when `json_graph.node_link_graph`
    reads the undirected on-disk graph into an `nx.Graph`, which is what keeps
    the two surfaces' output identical. The renderer shows one edge per pair
    in any case. On a `MultiDiGraph` input the copy is a `MultiGraph` and the
    stored keys are not carried over: a key is unique per unordered pair on an
    undirected multigraph, so mutual arcs that happen to share a key would
    fold there too; letting networkx assign the keys keeps both, and nothing
    downstream reads the key.

    Built once per graph object and cached on `G.graph`, like the trigram index.
    It used to be rebuilt on every query, copying every edge of the graph, which
    was most of a warm `query_graph` call. Sharing it is safe because nothing
    downstream writes to it: `_filter_graph_by_context` builds a new graph when
    a filter applies, and the traversals and the renderer only read. A hot
    reload swaps in a fresh `G`, so a cached view never outlives its graph.
    """
    if not G.is_directed():
        return G
    cached = G.graph.get("_traversal_view")
    if cached is not None:
        return cached
    H = nx.MultiGraph() if G.is_multigraph() else nx.Graph()
    H.graph.update(G.graph)
    # Structure-dependent caches are keyed to the graph they were built from.
    # `H` folds arc pairs into undirected edges, so its degree sequence and
    # neighbour lists are not G's; drop the inherited ones instead of trusting
    # the (node, edge) guard, which could match by coincidence.
    H.graph.pop("_degree_cache", None)
    H.graph.pop("_adj_index", None)
    H.add_nodes_from(G.nodes(data=True))
    for u, v, d in G.edges(data=True):
        H.add_edge(u, v, **{**d, "_src": d.get("_src", u), "_tgt": d.get("_tgt", v)})
    G.graph["_traversal_view"] = H
    return H

_QUERY_NO_MATCH = "No matching nodes found."


def _query_graph_text(
    G: nx.Graph,
    question: str,
    *,
    mode: str = "bfs",
    depth: int = 3,
    token_budget: int = 2000,
    context_filters: list[str] | None = None,
    graph_path: str | None = None,
    seeds: list[str] | None = None,
    seed_root: Path | None = None,
    demote_docs: bool = True,
) -> str:
    if not isinstance(question, str):
        return "error: question must be a string"
    # Explicit start nodes: an external ranker -- embeddings, a learned
    # retriever, grep -- can choose where the traversal begins instead of the
    # question's keyword matches. Each value resolves exactly as `affected`
    # resolves its seed (node id, unique label, or repo-relative / absolute file
    # path; `seed_root` anchors absolute paths), so there is one interpretation
    # of a node reference. Fail closed: a value that does not resolve to exactly
    # one node is reported and skipped, never guessed.
    unresolved: list[str] = []
    ambiguous_refusals: list[str] = []
    if seeds:
        from graphify.affected import resolve_seed
        start_nodes: list[str] = []
        for value in seeds:
            nid = resolve_seed(G, value, seed_root)
            if nid is None:
                refusal = _query_name_refusal(G, value)
                if refusal:
                    if refusal not in ambiguous_refusals:
                        ambiguous_refusals.append(refusal)
                elif value not in unresolved:
                    unresolved.append(value)
            elif nid not in start_nodes:
                start_nodes.append(nid)
        if not start_nodes:
            # An ambiguous --seed is a refusal, not a miss (#4511). Exit code
            # is decided by the CLI from the message prefix.
            if ambiguous_refusals:
                return "\n".join(ambiguous_refusals)
            return "No unique node match for --seed: " + ", ".join(seeds)
        return _render_query(G, question, start_nodes, mode=mode, depth=depth, token_budget=token_budget,
                             context_filters=context_filters, graph_path=graph_path, given=True, unresolved=unresolved)
    # A question that is itself the exact name of several nodes is refused,
    # matching `explain` and `path` (#4511). A sentence, or a bare keyword that
    # only prefix/substring-matches labels, is not an ambiguous node name and
    # falls through to keyword scoring (#4517).
    _refusal = _query_name_refusal(G, question)
    if _refusal:
        return _refusal
    terms = _query_terms(question)
    # One graph scoring pass produces both the combined ranking (used to drive
    # the gap-based seed selection below) and the per-token singleton winners
    # (used by _pick_seeds' per-term guarantee). Previously this was T+1 passes
    # — one combined + one per query token — re-walking the whole graph each
    # time; on a 100k-node, three-term benchmark ~71% of scoring time was
    # spent in those redundant per-term passes.
    qs = _score_query(
        G,
        terms,
        collect_per_term_seeds=True,
        path_weight=_query_path_weight(terms, demote_docs=demote_docs),
    )
    # Relational-intent verbs ("calls", "uses", ...) describe the relation the
    # question asks about, not a symbol to seed from; drop them from the
    # per-term seed GUARANTEE so an incidental verb match cannot seat a decoy
    # BFS root (#2507). They keep their place in `qs.ranked`, so a genuine
    # identifier named after a verb can still win a seat on merit via the gap
    # window — and when the query consists ONLY of intent words (bare "calls"),
    # the guarantee is left intact so such an identifier stays reachable.
    best_seed_by_term = qs.best_seed_by_term
    intent = {t for t in best_seed_by_term if t in _RELATIONAL_INTENT_TERMS}
    if intent and any(t not in _RELATIONAL_INTENT_TERMS for t in terms):
        best_seed_by_term = {
            t: nid for t, nid in best_seed_by_term.items() if t not in intent
        }
    start_nodes = _pick_seeds(qs.ranked, G=G, best_seed_by_term=best_seed_by_term, term_order=qs.term_order)
    if not start_nodes:
        return _QUERY_NO_MATCH
    return _render_query(G, question, start_nodes, mode=mode, depth=depth, token_budget=token_budget,
                         context_filters=context_filters, graph_path=graph_path,
                         scores={nid: sc for sc, nid in qs.ranked})


def _render_query(
    G: nx.Graph,
    question: str,
    start_nodes: list[str],
    *,
    mode: str,
    depth: int,
    token_budget: int,
    context_filters: list[str] | None,
    graph_path: str | None,
    given: bool = False,
    unresolved: list[str] | None = None,
    scores: dict[str, float] | None = None,
) -> str:
    resolved_filters, filter_source = _resolve_context_filters(question, context_filters)
    view = _traversal_view(G)
    discard_note: str | None = None
    if resolved_filters and filter_source == "heuristic":
        # Ordinary English words ("modules", "template", "return") match
        # _CONTEXT_HINTS. Applying a filter the graph cannot satisfy — or that
        # leaves every seed edgeless — collapses BFS to the seeds and reads as
        # a confident empty answer (#2529). Explicit --context stays as asked.
        usable = _filters_with_matching_edges(view, resolved_filters)
        if not usable:
            discard_note = (
                f"Context: {', '.join(resolved_filters)} "
                f"(heuristic, discarded: no matching edges)"
            )
            resolved_filters = []
            filter_source = None
        else:
            resolved_filters = usable
    traversal_graph = _filter_graph_by_context(view, resolved_filters)
    if (
        filter_source == "heuristic"
        and resolved_filters
        and not _seeds_have_incident_edges(traversal_graph, start_nodes)
    ):
        discard_note = (
            f"Context: {', '.join(resolved_filters)} "
            f"(heuristic, discarded: no matching edges from seeds)"
        )
        resolved_filters = []
        filter_source = None
        traversal_graph = view
    nodes, edges = _dfs(traversal_graph, start_nodes, depth) if mode == "dfs" else _bfs(traversal_graph, start_nodes, depth)
    header_parts = [
        f"Traversal: {mode.upper()} depth={depth}",
        f"Start{' (given)' if given else ''}: {[G.nodes[n].get('label', n) for n in start_nodes]}",
    ]
    if unresolved:
        header_parts.append(f"Unresolved seeds (skipped): {unresolved}")
    # Name the graph this answer came from. `graphify-out/` resolves against the
    # CWD, so running a query from a parent project while thinking about a
    # vendored subproject silently answers from the wrong corpus — the output is
    # well-formed and confidently wrong, and nothing in it said which graph was
    # opened (#2789). Shown relative when the graph is under the CWD (the normal
    # case, and short), absolute when it is not — which is exactly the case worth
    # noticing. The node count travels with it because "355 nodes" vs "3178
    # nodes" is often the first thing that looks wrong.
    if graph_path:
        header_parts.insert(0, f"Graph: {_display_graph_path(graph_path)} "
                               f"({G.number_of_nodes()} nodes)")
    if discard_note:
        header_parts.append(discard_note)
    elif resolved_filters:
        # A filter that selects nothing used to answer with the seed alone and
        # no hint, which reads as "these symbols are unrelated" (#5178).
        label = f"Context: {', '.join(resolved_filters)} ({filter_source}"
        if not traversal_graph.number_of_edges():
            label += ", matched 0 edges"
        header_parts.append(label + ")")
    header_parts.append(f"{len(nodes)} nodes found")
    header = " | ".join(header_parts) + "\n\n"
    # Pass the seeds so the queried symbol renders first and survives truncation
    # (#BUG2): a branch merge had silently dropped this argument, leaving the
    # seed-first ordering as dead code.
    return header + _subgraph_to_text(traversal_graph, nodes, edges, token_budget, seeds=start_nodes, scores=scores)


def _resolve_path_scoped_symbol(G: nx.Graph, path_part: str, symbol_part: str) -> list[str]:
    """Nodes whose source_file matches path_part and label/id matches symbol_part.

    Backs the `path::Symbol` query form (#3485): a bare path resolves to the
    FILE node (`_find_node_tiers`'s own `source_exact` tier, which prefers
    the file over its members once #2032-disambiguated), and a bare symbol
    name can be ambiguous across files -- the same-named local declaration
    guard from #3176 exists for exactly that case, and its own suggested
    retry ("the repo-relative path") pointed at a form that resolved to the
    wrong node or nothing at all, since no prior tier combined a path with
    a label. This combines both constraints in one query, so a specific
    symbol in a specific file is reachable without needing its opaque id.
    """
    path_tokens = " ".join(_search_tokens(path_part))
    norm_path_query = _strip_diacritics(path_part).lower().strip()
    symbol_term = " ".join(_search_tokens(symbol_part))
    norm_symbol_query = _strip_diacritics(symbol_part).lower().strip()
    if not (path_tokens or norm_path_query) or not (symbol_term or norm_symbol_query):
        return []
    candidate_ids = _trigram_candidates(G, [symbol_term, norm_symbol_query])
    node_iter = (
        G.nodes(data=True) if candidate_ids is None
        else ((nid, G.nodes[nid]) for nid in candidate_ids)
    )
    matches: list[str] = []
    for nid, d in node_iter:
        source_file = d.get("source_file") or ""
        source_tokens = " ".join(_search_tokens(source_file))
        norm_source = _strip_diacritics(source_file).lower().strip()
        if not (
            source_tokens == path_tokens
            or norm_source == norm_path_query
            or (norm_path_query and norm_source.endswith("/" + norm_path_query))
            or (path_tokens and source_tokens.endswith(" " + path_tokens))
        ):
            continue
        norm_label = d.get("norm_label") or _strip_diacritics(d.get("label") or "").lower()
        bare_label = norm_label.rstrip("()")
        label_tokens = " ".join(_search_tokens(d.get("label") or ""))
        nid_lower = nid.lower()
        if (
            symbol_term == norm_label or symbol_term == bare_label
            or symbol_term == label_tokens or symbol_term == nid_lower
            or norm_symbol_query == norm_label or norm_symbol_query == bare_label
        ):
            matches.append(nid)
    return matches


def _label_has_literal_exact_match(G: nx.Graph, term: str, norm_query: str) -> bool:
    """Does the RAW, unsplit query already exact-match some node's own label/id?

    Mirrors the `exact` tier's own condition below, run early and standalone so
    `_find_node_tiers` can tell a literal `::`-bearing label (Rust modules, C++
    namespaces) from a deliberately path-scoped query before choosing between
    them. A real label essentially never equals a whole `path::symbol` string
    verbatim, so this is a safe way to prefer the literal interpretation
    whenever one genuinely exists.
    """
    candidate_ids = _trigram_candidates(G, [term, norm_query])
    node_iter = (
        G.nodes(data=True) if candidate_ids is None
        else ((nid, G.nodes[nid]) for nid in candidate_ids)
    )
    for nid, d in node_iter:
        norm_label = d.get("norm_label") or _strip_diacritics(d.get("label") or "").lower()
        bare_label = norm_label.rstrip("()")
        label_tokens = " ".join(_search_tokens(d.get("label") or ""))
        nid_lower = nid.lower()
        nid_norm = nid_lower if nid.isascii() else _strip_diacritics(nid).lower()
        if (
            term == norm_label or term == bare_label or term == label_tokens or term == nid_lower
            or norm_query == norm_label or norm_query == bare_label or norm_query == nid_norm
        ):
            return True
    return False


# `pkg.mod.func`, `pkg.mod.func()` or `pkg.mod:func` (#4366).
_PY_QUALIFIED_RE = re.compile(r"^([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)[.:]([A-Za-z_]\w*)(?:\(\))?$")


def _resolve_python_qualified(G: nx.Graph, label: str) -> list[str]:
    """Nodes named by a dotted Python symbol such as `pkg.mod.func` (#4366)."""
    qualified = _PY_QUALIFIED_RE.match(label.strip())
    if not qualified:
        return []
    module_path = qualified.group(1).replace(".", "/")
    for path_part in (f"{module_path}.py", f"{module_path}/__init__.py"):
        scoped = _resolve_path_scoped_symbol(G, path_part, qualified.group(2))
        if scoped:
            return scoped
    return []


# Owner -> member relations a `Type.Member` query walks: `method` for methods,
# `defines` for fields and C++ in-class declarations, `contains` for nested types.
_TYPE_MEMBER_RELATIONS = frozenset({"method", "defines", "contains"})

# `Type.Member`, `Outer.Inner.Member` or `Type.Member()` (#4884).
_QUALIFIED_MEMBER_RE = re.compile(r"^([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\.([A-Za-z_]\w*)(?:\(\))?$")


def _symbol_name(d: dict) -> str:
    """A node's label folded to its bare name, so the member `.Build()` reads `build`."""
    norm_label = d.get("norm_label") or _strip_diacritics(d.get("label") or "").lower()
    return norm_label.strip().removeprefix(".").removesuffix("()")


def _split_qualified_member(label: str) -> tuple[list[str], str] | None:
    """`(owner chain, member)` of a `Type.Member` query, folded, or None for another form."""
    qualified = _QUALIFIED_MEMBER_RE.match(label.strip())
    if not qualified:
        return None
    owners = [_strip_diacritics(p).lower() for p in qualified.group(1).split(".")]
    return owners, _strip_diacritics(qualified.group(2)).lower()


def _named_nodes(G: nx.Graph, name: str) -> list[str]:
    candidate_ids = _trigram_candidates(G, [name])
    node_iter = (
        G.nodes(data=True) if candidate_ids is None
        else ((nid, G.nodes[nid]) for nid in candidate_ids)
    )
    return [nid for nid, d in node_iter if _symbol_name(d) == name]


def _membership_neighbors(G: nx.Graph, nid: str, *, members: bool) -> list[str]:
    """The members of *nid* (``members=True``) or the nodes that own it.

    Direction comes from the edge's `_src`/`_tgt` markers (#2309, and the CLI
    loaders that read a graph undirected stamp them on every link), else from
    the stored arc of a directed graph. An undirected edge without markers says
    nothing about which end owns the other, so it is skipped: counting it both
    ways would let a member pose as its type's owner.
    """
    if isinstance(G, nx.DiGraph):
        edges = list(G.out_edges(nid, data=True)) + list(G.in_edges(nid, data=True))
    else:
        edges = list(G.edges(nid, data=True))
    found: dict[str, None] = {}
    for u, v, d in edges:
        if d.get("relation") not in _TYPE_MEMBER_RELATIONS:
            continue
        if "_src" in d and "_tgt" in d:
            owner, member = d["_src"], d["_tgt"]
        elif isinstance(G, nx.DiGraph):
            owner, member = u, v
        else:
            continue
        if (owner if members else member) != nid:
            continue
        other = member if members else owner
        if other != nid:
            found.setdefault(other)
    return list(found)


def _enclosed_by(G: nx.Graph, nid: str, outer: list[str]) -> bool:
    """Is *nid* nested in types named by *outer*, outermost first?"""
    if not outer:
        return True
    return any(
        _symbol_name(G.nodes[parent]) == outer[-1] and _enclosed_by(G, parent, outer[:-1])
        for parent in _membership_neighbors(G, nid, members=False)
    )


def _qualified_member_owners(G: nx.Graph, qualifiers: list[str]) -> list[str]:
    """Nodes named `qualifiers[-1]` that own members, nested as the rest of the chain says."""
    return [
        owner for owner in _named_nodes(G, qualifiers[-1])
        if _membership_neighbors(G, owner, members=True)
        and _enclosed_by(G, owner, qualifiers[:-1])
    ]


def _members_named(G: nx.Graph, owners: list[str], member: str) -> list[str]:
    hits: dict[str, None] = {}
    for owner in owners:
        for nid in _membership_neighbors(G, owner, members=True):
            if _symbol_name(G.nodes[nid]) == member:
                hits.setdefault(nid)
    return list(hits)


def _names_source_file(G: nx.Graph, label: str) -> bool:
    """Is *label* a file name (`utils.py`) or path some node was extracted from?

    Case-insensitive, like the `source_exact` tier's own path match.
    """
    def fold(text: str) -> str:
        return _strip_diacritics(text.strip().replace("\\", "/")).lower()

    query = fold(label)
    for _nid, d in G.nodes(data=True):
        source = fold(str(d.get("source_file") or ""))
        if source and (source == query or source.endswith("/" + query)):
            return True
    return False


def _resolve_qualified_member(G: nx.Graph, label: str) -> list[str]:
    """Member nodes named by `Type.Member` through their declaring type (#4884).

    A file name such as `config.json` has the same shape, and names the file
    even when a `Config` type declares a `Json` member, so it resolves nothing.
    A namespace qualifier (`Acme.Io.Type.Member`) matches nothing either: the
    file, not the namespace node, owns the type, so only enclosing types can
    qualify it.
    """
    split = _split_qualified_member(label)
    if not split or _names_source_file(G, label):
        return []
    qualifiers, member = split
    return _members_named(G, _qualified_member_owners(G, qualifiers), member)


def _no_member_match_message(G: nx.Graph, label: str) -> str | None:
    """Refusal for a `Type.Member` endpoint whose type declares no such member (#4884).

    Scoring the query instead lands on the type itself, so a path to the type
    reads as a path to the member. Returns None when the query is a node's own
    id or label, or a file name, or when no type of that name owns members:
    those keep their ordinary match. Same-named members of a type with that bare
    name (a namespace-qualified query, say) are listed for a retry.
    """
    split = _split_qualified_member(label)
    if not split:
        return None
    term = " ".join(_search_tokens(label))
    norm_query = _strip_diacritics(label).lower().strip()
    if _label_has_literal_exact_match(G, term, norm_query) or _names_source_file(G, label):
        return None
    qualifiers, member = split
    bare_owners = _qualified_member_owners(G, qualifiers[-1:])
    if not bare_owners:
        return None
    owner_text, _, member_text = label.strip().removesuffix("()").rpartition(".")
    msg = (
        f"No node matching '{sanitize_label(label)}' found; no type "
        f"'{sanitize_label(owner_text)}' declares '{sanitize_label(member_text)}'."
    )
    near = _members_named(G, bare_owners, member)
    if near:
        listing = "\n".join(
            f"  {G.nodes[n].get('source_file') or G.nodes[n].get('label') or n}\n    id: {n}"
            for n in near
        )
        msg += f"\n{listing}\nRetry with the full node id."
    return msg


def _find_node_tiers(
    G: nx.Graph, label: str
) -> tuple[list[str], list[str], list[str], list[str]]:
    """Return match tiers in precedence order: (source_exact, exact, prefix, substring).

    Split out of `_find_node` so callers that must not guess between equally-good
    matches can inspect the winning tier alone. `_find_node` flattens these, and
    its consumers take `[0]` — which resolves by graph-iteration order when one
    tier holds several nodes from different files. See `find_node_ambiguity`.
    """
    term = " ".join(_search_tokens(label))
    # Punctuation-preserving normalized query. `term` tokenizes on \w+ (so
    # "blockStream.ts" -> "blockstream ts", space where the '.' was), but a node's
    # stored `norm_label` keeps punctuation ("blockstream.ts"). Matching only via
    # `term`/`label_tokens` works when the node label tokenizes the same way, but is
    # fragile if `label` and `norm_label` diverge. `norm_query` matches `norm_label`
    # symmetrically so an exactly-typed punctuated label always resolves (#1704).
    # `nid_norm` below extends that symmetry to node ids, which keep their
    # punctuation too and are compared raw against the tokenized `term` (#2467).
    norm_query = _strip_diacritics(str(label)).lower().strip()

    # `path::Symbol` restricts the label match to nodes defined in that
    # file (#3485) -- checked before the ordinary tiers below so a
    # deliberately path-scoped query never falls back to guessing among
    # same-named symbols in other files. Returned as source_exact (the
    # tier `find_node_ambiguity` already treats as maximally specific) so
    # existing callers need no changes; an empty result falls through to
    # ordinary matching rather than reporting no match outright, in case
    # "::" is meaningful some other way to a caller this was not designed
    # for. Skipped when the raw label already literally matches a node (a
    # native `::`-bearing label, e.g. Rust modules or C++ namespaces) so that
    # an unrelated file whose path happens to resemble the label's prefix
    # cannot hijack a query that was never meant to be path-scoped.
    if "::" in label and not _label_has_literal_exact_match(G, term, norm_query):
        path_part, _, symbol_part = label.partition("::")
        path_part, symbol_part = path_part.strip(), symbol_part.strip()
        if path_part and symbol_part:
            scoped = _resolve_path_scoped_symbol(G, path_part, symbol_part)
            if scoped:
                scoped, ctors = _split_own_constructors(G, symbol_part, scoped)
                return scoped, [], ctors, []

    # A dotted Python symbol (`pkg.mod.func`, or the `pkg.mod:func` entry-point
    # form) names a module path plus a symbol. Tokenized as-is it matches no
    # label, so map it onto the `path::symbol` lookup above: `pkg/mod.py` (or
    # `pkg/mod/__init__.py`), suffix-matched so a `src/` layout still resolves
    # (#4366). Nothing found falls through to the ordinary tiers.
    if _PY_QUALIFIED_RE.match(label.strip()) and not _label_has_literal_exact_match(G, term, norm_query):
        scoped = _resolve_python_qualified(G, label)
        if scoped:
            return scoped, [], [], []

    if not term:
        return [], [], [], []
    source_exact: list[str] = []
    exact: list[str] = []
    prefix: list[str] = []
    substring: list[str] = []
    # Trigram prefilter (graph-iteration order preserved so exact/prefix/substring
    # ordering — and thus matches[0] — is byte-identical to the full scan).
    candidate_ids = _trigram_candidates(G, [term, norm_query])
    node_iter = (
        G.nodes(data=True) if candidate_ids is None
        else ((nid, G.nodes[nid]) for nid in candidate_ids)
    )
    node_fields = _node_fields(G)
    for nid, d in node_iter:
        f = node_fields[nid]
        norm_label = f.norm_label
        bare_label = f.bare_label
        label_tokens = f.label_tokens
        source_tokens = f.source_tokens
        nid_lower = f.nid_lower
        # `_strip_diacritics` is the identity on ASCII, so the NFKD fold is only
        # paid for ids that actually carry non-ASCII text.
        nid_norm = f.nid_norm
        if term == source_tokens:
            source_exact.append(nid)
        elif (
            term == norm_label or term == bare_label or term == label_tokens or term == nid_lower
            or norm_query == norm_label or norm_query == bare_label or norm_query == nid_norm
        ):
            exact.append(nid)
        elif (
            norm_label.startswith(term)
            or bare_label.startswith(term)
            or label_tokens.startswith(term)
            or nid_lower.startswith(term)
            or norm_label.startswith(norm_query)
            or bare_label.startswith(norm_query)
        ):
            prefix.append(nid)
        elif term in norm_label or term in label_tokens or norm_query in norm_label:
            substring.append(nid)

    # `Type.Member` names a member through its declaring type (#4884). The
    # member's own label is `.Build()`, so no tier above matched it and scoring
    # picked the type. Tried only once no node's own id, label or source path
    # matched exactly, so those keep precedence. Returned as the exact tier, so
    # several members under that name (one per implementing type, or overloads)
    # are refused with their candidates rather than one of them guessed.
    if not (source_exact or exact):
        members = _resolve_qualified_member(G, label)
        if members:
            return [], members, [], []

    # The tiers fold case, so in a case-sensitive language `Run` and `run` (two
    # symbols the extractor keeps apart, #2779) tie in `exact` and every lookup is
    # refused, even one spelled exactly like one of them. When the tie is only
    # case and exactly one label is written as queried, it wins; the others stay
    # reachable one tier down. Mutually exclusive with the `Type.Member` block
    # above (that fires only when `exact` is empty), so order does not matter.
    if len(exact) > 1:
        def _bare(nid: str) -> str:
            return str(G.nodes[nid].get("label") or "").strip().lstrip(".").removesuffix("()")
        wanted = str(label).strip().lstrip(".").removesuffix("()")
        same_case = [nid for nid in exact if _bare(nid) == wanted]
        if len(same_case) == 1 and all(_bare(nid).lower() == wanted.lower() for nid in exact):
            prefix = [nid for nid in exact if nid != same_case[0]] + prefix
            exact = same_case

    # `Impl` names the class, not also the constructor that shares its name.
    exact, ctors = _split_own_constructors(G, label, exact)
    prefix = ctors + prefix

    if source_exact:
        query_basename = _strip_diacritics(Path(label).name).lower()
        preferred = []
        for nid in source_exact:
            if str(G.nodes[nid].get("source_location", "")) != "L1":
                continue
            # File-node label is the bare basename OR a directory-qualified form
            # from the #2032 disambiguation pass (e.g. "process-order/index.ts").
            lbl = _strip_diacritics(str(G.nodes[nid].get("label") or "")).lower()
            if lbl == query_basename or lbl.endswith("/" + query_basename):
                preferred.append(nid)
        if len(preferred) == 1:
            source_exact = preferred + [nid for nid in source_exact if nid != preferred[0]]

    return source_exact, exact, prefix, substring


def _split_own_constructors(
    G: nx.Graph, symbol: str, tier: list[str]
) -> tuple[list[str], list[str]]:
    """``(tier without them, constructors)``: the constructors in *tier* whose own type is in it too.

    A Java or C# constructor carries its type's name, so the bare name `Impl`
    (or `Impl.java::Impl`) tied the class with its constructor and every lookup
    was refused (#5920). The name means the type; its constructors move one
    tier down and stay reachable by `Impl.Impl` or their node id. A query
    written as a call or member (`.Impl()`) is left as it was.
    """
    if len(tier) < 2 or symbol.strip().startswith(".") or "(" in symbol:
        return tier, []
    in_tier = set(tier)
    ctors = [
        nid for nid in tier
        if (G.nodes[nid].get("metadata") or {}).get("kind") == "constructor"
        and any(owner in in_tier for owner in _membership_neighbors(G, nid, members=False))
    ]
    if not ctors:
        return tier, []
    return [nid for nid in tier if nid not in ctors], ctors


def _find_node(G: nx.Graph, label: str) -> list[str]:
    """Return node IDs whose label or ID matches the search term (diacritic-insensitive).

    Results are ordered by precedence: exact source-file path match first, then
    exact (label/ID) match, then prefix match, then substring match. Node-ID exact
    matches are grouped with label exact matches.
    """
    source_exact, exact, prefix, substring = _find_node_tiers(G, label)
    return source_exact + exact + prefix + substring


def find_node_ambiguity(G: nx.Graph, label: str) -> list[str]:
    """Return rival candidates when the winning match tier spans several source files.

    `_find_node` ranks matches but never reports that a tie was broken, so callers
    taking `[0]` present one arbitrary file as the answer. Two workspaces that each
    define `MetricsPort` put both nodes in the same `exact` tier, separated only by
    `G.nodes()` iteration order — reorder the graph and the same query answers with
    a different file, equally confidently.

    Returns one representative node id per distinct file (repo plus source file)
    when the winning tier is split that way, else `[]`. Several matches *within one file* (a file
    node plus its members) are ordinary precedence, not ambiguity, and return `[]`.

    `_disambiguate_file_node_labels` (#2032) already relabels colliding *file*
    nodes; this covers the symbol case it does not reach.
    """
    for tier in _find_node_tiers(G, label):
        if tier:
            return _rivals_across_files(G, tier)
    return []


def _rivals_across_files(G: nx.Graph, tier: list[str]) -> list[str]:
    """One node id per distinct file in *tier*, or `[]` for a single file.

    A file is its repo plus its source_file. A merged graph keeps source_file relative
    to each repo, so two repos that both have `dup.py` hold two files, not one (#4512).
    A single-repo graph has no `repo` attribute and groups by source_file alone.
    """
    by_file: dict[tuple[str, str], str] = {}
    for nid in tier:
        data = G.nodes[nid]
        file_id = (str(data.get("repo") or ""), str(data.get("source_file") or ""))
        by_file.setdefault(file_id, nid)
    return list(by_file.values()) if len(by_file) > 1 else []


def _near_miss_message(G: nx.Graph, label: str, hits: list[str], *, limit: int = 5) -> str:
    """`No exact match`, then the substring matches that are the closest names (#3917).

    A substring tier means the query sits *inside* a label (`mailcontroller` ->
    `EmailController`), so a hit is a search result, not the symbol the caller
    named. Listing them, labelled as substring hits, lets the caller retry with
    the real name instead of trusting a different node as the answer.
    """
    listing = []
    for nid in hits[:limit]:
        d = G.nodes[nid]
        name = sanitize_label(str(d.get("label") or nid))
        where = " ".join(
            part for part in (str(d.get("source_file") or "").strip(),
                              str(d.get("source_location") or "").strip()) if part
        )
        listing.append(f"  {name}" + (f"  {sanitize_label(where)}" if where else ""))
    if len(hits) > limit:
        listing.append(f"  ... and {len(hits) - limit} more")
    example = sanitize_label(str(G.nodes[hits[0]].get("label") or hits[0]))
    source = str(G.nodes[hits[0]].get("source_file") or "").strip()
    example_form = f"{sanitize_label(source)}::{example}" if source else example
    return (
        f"No exact match for '{sanitize_label(label)}'. These names contain it, "
        f"but none is called that:\n"
        + "\n".join(listing)
        + f"\nRetry with the exact label, a path::symbol form (e.g. {example_form}), "
        "or the full node id."
    )


def _resolve_single_node(G: nx.Graph, label: str) -> tuple[str | None, str | None]:
    """Shared node resolution for the `explain` CLI command and the get_node /
    get_neighbors MCP tools.

    Returns ``(node_id, None)`` when *label* resolves to a single winner via the
    tiered `_find_node` ranking, or ``(None, message)`` when there is no match or
    the winning tier holds several nodes, in different files or in one, as the
    `path` endpoints refuse them. Routing both tools through this keeps get_node
    from silently returning a `G.nodes()` iteration-order match for a hub name
    while get_neighbors reports the same lookup as ambiguous (#ADR-0001).

    A prefix match still resolves: the caller started typing the real name
    (`Email` -> `EmailController`). A substring match does not: the query sits
    in the middle of an unrelated label (`MailController` -> `EmailController`),
    which is a search hit, so it comes back as a near miss with suggestions
    instead of a different node presented as the answer (#3917).

    A node id names exactly one node, so it resolves before any ranking: the
    refusals tell the caller to retry with the id, and an id that tokenizes
    like a source path must not lose to that file's node (#5343).
    """
    if label in G:
        return label, None
    source_exact, exact, prefix, substring = _find_node_tiers(G, label)
    if not (source_exact or exact or prefix):
        if not substring:
            return None, f"No node matching '{label}' found."
        return None, _near_miss_message(G, label, substring)
    tier = source_exact or exact or prefix
    refusal = _tier_refusal(G, label, tier, file_query=bool(source_exact) and "::" not in label)
    if refusal:
        return None, refusal
    return tier[0], None


def _query_name_refusal(G: nx.Graph, label: str) -> str | None:
    """Refuse a `query`/`--seed` value only when it is a literal node NAME that
    matches several nodes, not when it is merely a search keyword.

    `query` doubles as keyword search, so a bare term that prefix- or
    substring-matches several labels (`client` -> `AlphaClient`, `BetaClient`) is a
    legitimate exploratory search and must still score, not be refused. Only an
    EXACT-tier tie (the term is itself the name of two or more nodes, as in #4511's
    `.nonce()`) is a genuinely ambiguous node reference and gets the same refusal
    `explain`/`path` give. Returns the refusal message, or None to fall through to
    scoring. (`explain`/`path`/get_node keep using `_resolve_single_node`, where a
    prefix shorthand still resolves but a substring hit is a near miss, not an answer.)
    """
    source_exact, exact, _prefix, _substring = _find_node_tiers(G, label)
    tier = source_exact or exact
    if not tier:
        return None
    refusal = _tier_refusal(G, label, tier,
                            file_query=bool(source_exact) and "::" not in label)
    return refusal if _is_ambiguity_refusal(refusal) else None


def _tier_refusal(G: nx.Graph, label: str, tier: list[str], *, file_query: bool) -> str | None:
    """Refusal message when the winning *tier* names more than one node, else None.

    Shared by `explain`, get_node / get_neighbors and the `path` endpoints so all
    of them refuse the same lookups. A file-path query is the one exception: its
    tier is the file node followed by its members, which is precedence, not a tie.
    """
    rivals = _rivals_across_files(G, tier)
    if rivals:
        return _ambiguity_message(G, label, rivals)
    # A dotted Python symbol's tier is symbols, not a file followed by its
    # members, so a function and a same-named method in one module tie (#4366).
    if file_query and len(tier) > 1 and tier == _resolve_python_qualified(G, label):
        file_query = False
    if len(tier) > 1 and not file_query:
        return _same_file_ambiguity_message(G, label, tier)
    return None


_AMBIGUOUS = "Ambiguous: "


def _is_ambiguity_refusal(message: str | None) -> bool:
    """True for a refusal that lists candidates, False for a miss (no node matched)."""
    return message is not None and message.startswith(_AMBIGUOUS)


def _ambiguity_message(G: nx.Graph, label: str, rivals: list[str]) -> str:
    # Name the repo only when the candidates span several: that is when the bare path is
    # not enough to tell them apart (#4512). One repo, or a graph with no `repo`, keeps
    # the plain path.
    several_repos = len({str(G.nodes[r].get("repo") or "") for r in rivals}) > 1

    def where(r: str) -> str:
        source = G.nodes[r].get("source_file") or ""
        repo = G.nodes[r].get("repo")
        return f"{repo}/{source}" if several_repos and repo and source else source

    listing = "\n".join(f"  {where(r) or r}\n    id: {r}" for r in rivals)
    # The example names the matched node's own label: echoing the query would
    # nest a path-scoped one (`index.ts::foo()`) behind a second path.
    symbol = G.nodes[rivals[0]].get("label") or label
    sources = [str(G.nodes[r].get("source_file") or "") for r in rivals]
    if any(sources.count(src) > 1 for src in sources if src):
        # The same path in two repos: `<path>::symbol` matches both, so it would be a
        # dead end. Only the node id tells them apart.
        retry = ("Retry with the full node id: the same path exists in more than one repo, "
                 "so a path cannot tell them apart.")
    else:
        retry = (f"Retry with path::symbol using one of the paths above (e.g. "
                 f"<path>::{symbol}) or the full node id.")
    return (
        f"{_AMBIGUOUS}'{label}' matches {len(rivals)} nodes in different files.\n"
        f"{listing}\n"
        f"{retry}"
    )


def _same_file_ambiguity_message(G: nx.Graph, label: str, hits: list[str]) -> str:
    source = G.nodes[hits[0]].get("source_file")
    where = f"in {source}" if source else "with no source file"
    listing = "\n".join(
        f"  {G.nodes[h].get('source_location') or G.nodes[h].get('label', h)}\n    id: {h}"
        for h in hits
    )
    return (
        f"{_AMBIGUOUS}'{label}' matches {len(hits)} nodes {where}.\n"
        f"{listing}\n"
        f"Retry with the full node id."
    )


def _no_scoped_match_message(G: nx.Graph, path_part: str, symbol_part: str) -> str:
    """Refusal for a `file::symbol` endpoint whose file defines no such symbol (#4264).

    Fail closed like `explain` instead of scoring the bare name across other
    files, and name the files that DO define the symbol so the user can retarget.
    """
    symbol_term = " ".join(_search_tokens(symbol_part))
    norm_symbol_query = _strip_diacritics(symbol_part).lower().strip()
    others: set[str] = set()
    for _nid, d in G.nodes(data=True):
        norm_label = d.get("norm_label") or _strip_diacritics(d.get("label") or "").lower()
        bare_label = norm_label.rstrip("()")
        label_tokens = " ".join(_search_tokens(d.get("label") or ""))
        if (
            symbol_term == norm_label or symbol_term == bare_label
            or symbol_term == label_tokens
            or norm_symbol_query == norm_label or norm_symbol_query == bare_label
        ):
            sf = d.get("source_file") or ""
            if sf:
                others.add(sf)
    msg = (
        f"No node matching '{path_part}::{symbol_part}' found; "
        f"{path_part} defines no '{symbol_part}'."
    )
    if others:
        msg += "\n" + "\n".join(f"  defined in {s}" for s in sorted(others))
    return msg


def _resolve_path_endpoint(
    G: nx.Graph, query: str
) -> tuple[str | None, list[tuple[float, str]], str | None]:
    """Resolve one endpoint of the `path` CLI / `shortest_path` tool (#3913).

    A hit in `_find_node`'s exact tiers — the `path::symbol` form, a full node
    id, an exact label or source path — names the node outright, so it is used
    as-is, and refused with the candidate list when it spans several files (the
    answer `explain` gives). Scoring alone tokenized those forms instead: the
    path half of `path::symbol` pulled the route to the file node, and an id's
    tokens to its containing class. Only a query without an exact hit falls
    through to `_score_nodes`, which ranks the multi-word and partial labels
    the tiers cannot.

    Several hits in one file are refused too, unless the query is a file path
    (whose tier is the file node followed by its members): two same-named
    symbols of one file were split by graph order behind a score-tie warning,
    and `path::symbol` cannot separate them — only the node id can.

    A name made of words the graph doesn't know is a miss, not the top of a
    weak ranking (#5079): `explain` already answers "No node matching" for it,
    and routing from the closest-sounding label instead prints a path through
    a symbol nobody asked about.

    An exact node-id key wins outright: it cannot name another node, so the
    tier match below must not turn it into an ambiguity with a label whose
    tokens normalize to the same words (#5361) — the same precedence
    `_resolve_single_node` gives an id for `explain` (#5343).

    Returns ``(node_id, scored, None)``, where ``scored`` is empty unless the
    score fallback picked the node; ``(None, [], message)`` when ambiguous; and
    ``(None, [], None)`` when nothing matches.
    """
    if query in G:
        return query, [], None
    source_exact, exact, _, _ = _find_node_tiers(G, query)
    hits = source_exact or exact
    if hits:
        # A `path::symbol` hit also lands in `source_exact`; only a plain path
        # query makes that tier a file lookup.
        refusal = _tier_refusal(
            G, query, hits, file_query=bool(source_exact) and "::" not in query
        )
        if refusal:
            return None, [], refusal
        return hits[0], [], None
    # A deliberately file-scoped endpoint (`file::symbol`) that matched no symbol
    # in that file must NOT fall back to scoring the bare name across other files
    # (#4264) — that reintroduces the cross-file guess the qualifier forbids. Fail
    # closed like `explain`. A native `::` label (Rust/C++) that matched resolves
    # via the exact tier above (hits non-empty) and never reaches here.
    path_part, sep, symbol_part = query.partition("::")
    if sep and path_part.strip() and symbol_part.strip():
        return None, [], _no_scoped_match_message(G, path_part.strip(), symbol_part.strip())
    # Likewise a `Type.Member` endpoint whose type exists but declares no such
    # member: scoring it resolves to the type, and the route printed to the type
    # reads as a route to the member (#4884).
    no_member = _no_member_match_message(G, query)
    if no_member:
        return None, [], no_member
    terms = [t.lower() for t in query.split()]
    scored = _score_nodes(G, terms)
    if not scored:
        return None, [], None
    if not _query_uses_known_words(G, terms):
        return None, [], None
    return _pick_scored_endpoint(G, scored, query), scored, None


def _query_uses_known_words(G: nx.Graph, terms: list[str]) -> bool:
    """Whether every word of the query occurs in some node's name.

    Scoring ranks by token overlap, so a made-up name still finds candidates:
    `zzqqxx_no_such_symbol_9137` matches `no_such_symbol_helper()` on `no`,
    `symbol` and `helper`, and the route through that symbol prints as if it
    were the one asked for (#5079). The scored fallback is only honest when
    the query is at least partly in the graph's vocabulary, so each token has
    to occur somewhere — then the query shares a word with what it routes
    through (`Rejection judge` -> `Rejection Summary`, its tokens once said
    whole). A token that appears nowhere (`zzqqxx`, `9137`) means the name the
    caller asked for isn't in the graph, which is what `explain` reports too.

    Looser than `explain`'s resolution on purpose: there any substring hit is
    a "near miss" worth refusing with suggestions, but `path` answers with a
    route rather than a name, and a caller still typing (`draft-generator` for
    `draft-generator.ts`) needs the score fallback's ranking.

    One pass per token, each stopping at the first node that carries it; the
    vocabulary is `_search_tokens` pieces of labels and ids, the same split the
    scorer uses.
    """
    tokens = list(dict.fromkeys(tok for t in terms for tok in _search_tokens(t)))
    if not tokens:
        return False
    # A query is usually rejected on its first unknown word (~a fifth of a score
    # pass on a 60k-node graph), and nothing is memoised on a shared graph.
    for token in tokens:
        for nid, d in G.nodes(data=True):
            if token in _search_tokens(nid) or token in _search_tokens(d.get("label") or ""):
                break
        else:
            return False
    return True


def _safe_sort_nodes(nodes) -> list:
    items = list(nodes)
    try:
        items.sort()
    except TypeError:
        items.sort(key=lambda n: (type(n).__qualname__, str(n)))
    return items


def _safe_sort_edges(edges: list[tuple]) -> list[tuple]:
    try:
        edges.sort()
    except TypeError:
        edges.sort(
            key=lambda e: (
                (type(e[0]).__qualname__, str(e[0])),
                (type(e[1]).__qualname__, str(e[1])),
            )
        )
    return edges


def _path_search_graph(G: nx.Graph, undirected: bool) -> nx.Graph:
    """The sorted, materialized graph `_shortest_path_text` searches.

    Deterministic path (#2074): the hash-seeded undirected view picked an
    arbitrary route among equal-length paths, so the search runs on a graph
    built from sorted node and edge lists, which makes the chosen path
    canonical. Serve's shared G is left untouched (its degree feeds query-seed
    tie-breaks).

    Built once per graph object and direction mode, and cached on `G.graph`
    like the trigram index: rebuilding it from every edge was nearly all of a
    `shortest_path` call. Only `nx.shortest_path` reads it, and a hot reload
    swaps in a fresh `G`, so a cached graph never outlives its source.
    """
    cache = G.graph.setdefault("_path_search_graphs", {})
    cached = cache.get(undirected)
    if cached is not None:
        return cached
    sorted_nodes = _safe_sort_nodes(G.nodes)
    if undirected:
        H = nx.Graph()
        H.add_nodes_from(sorted_nodes)
        edges: list[tuple] = []
        for u, v in G.edges():
            try:
                pair = (u, v) if u <= v else (v, u)
            except TypeError:
                ku = (type(u).__qualname__, str(u))
                kv = (type(v).__qualname__, str(v))
                pair = (u, v) if ku <= kv else (v, u)
            edges.append(pair)
        H.add_edges_from(_safe_sort_edges(edges))
    else:
        # Directed by default (#2487). True direction is NOT raw arc
        # order: legacy canonicalized files persist a flipped arc with
        # _src/_tgt markers (#2309), so build the digraph from _src/_tgt
        # (falling back to the loaded arc) rather than to_directed().
        H = nx.DiGraph()
        H.add_nodes_from(sorted_nodes)
        fwd_edges: list[tuple] = []
        rev_contains: list[tuple] = []
        for u, v, d in G.edges(data=True):
            src = d.get("_src", u)
            tgt = d.get("_tgt", v)
            fwd_edges.append((src, tgt))
            # A `contains` edge only runs file -> symbol; there is no stored
            # edge back out to the containing file, so a route that reaches a
            # symbol (via an `imports`/`calls`/`references` hop) can never
            # continue on to the file that defines it, and a file-to-file
            # dependency routed through a shared symbol finds no path at all
            # even though both halves exist (#3878). Add the implied reverse hop
            # for traversal only — the printed segment still recovers the real
            # stored `contains` edge and its true direction from G below.
            if d.get("relation") == "contains":
                rev_contains.append((tgt, src))
        H.add_edges_from(_safe_sort_edges(fwd_edges))
        if rev_contains:
            H.add_edges_from(_safe_sort_edges(rev_contains))
    cache[undirected] = H
    return H


def _path_weakest(hop_datas: list[list[dict]]):
    """The weakest hop of a path, or None when no hop carries confidence.

    Each hop is ranked by the weakest evidence it carries (`_CONFIDENCE_RANK`,
    then the lowest `confidence_score`; a missing score never counts as weaker
    than a present one). EXTRACTED is 1.0 by definition, so its score is neither
    ranked nor printed, matching the per-hop tags. Returns
    `(key, hop, rel, conf, score)` where `key` sorts weakest-first.
    """
    weakest = None
    for hop, datas in enumerate(hop_datas, 1):
        for d in datas or [{}]:
            for ev in edge_evidence(d):
                conf = ev.get("confidence")
                score = ev.get("confidence_score")
                if (
                    conf == "EXTRACTED"
                    or not isinstance(score, (int, float))
                    or isinstance(score, bool)
                    or not math.isfinite(score)
                ):
                    score = None
                rank = _CONFIDENCE_RANK.get(str(conf), 0)
                key = (rank, score is None, score or 0.0, hop)
                if weakest is None or key < weakest[0]:
                    weakest = (key, hop, d.get("relation") or "related", conf if rank else None, score)
    return weakest


def _path_confidence_line(hop_datas: list[list[dict]]) -> str:
    """Overall confidence of a path: its weakest hop (#4885).

    A path is only as sure as its least certain hop (see `_path_weakest`). A hop
    with no recognised confidence tag ranks below AMBIGUOUS and makes the whole
    path unknown.
    """
    weakest = _path_weakest(hop_datas)
    if weakest is None:
        return ""
    _, hop, rel, conf, score = weakest
    if conf is None:
        return f"Path confidence: unknown (hop {hop}: {rel} has no confidence tag)"
    score_str = f", score {score:g}" if score is not None else ""
    return f"Path confidence: {conf} (weakest hop {hop}: {rel}{score_str})"


# Enough equal-length routes to find the weakest among them without letting a
# pathological graph enumerate an exponential number of shortest paths (#4881).
_MAX_SHORTEST_PATHS = 256


def _path_hop_datas(G: nx.Graph, path_nodes: list[str]) -> list[list[dict]]:
    """Per-hop edge-data lists for a node path, honouring `_src` direction
    markers (#2309) the same way the path renderer does."""
    hop_datas: list[list[dict]] = []
    for i in range(len(path_nodes) - 1):
        u, v = path_nodes[i], path_nodes[i + 1]
        fwd, bwd = [], []
        for a, b in ((u, v), (v, u)):
            if G.has_edge(a, b):
                for d in edge_datas(G, a, b):
                    (fwd if d.get("_src", a) == u else bwd).append(d)
        hop_datas.append(fwd or bwd)
    return hop_datas


def _path_confidence_key(hop_datas: list[list[dict]]):
    """Sortable, weakest-first key for a whole path. A path that carries no
    confidence evidence at all is 'unknown' and sorts below any tagged path."""
    weakest = _path_weakest(hop_datas)
    return weakest[0] if weakest is not None else (-1, True, 0.0, 0)


def _path_hub_penalty(G: nx.Graph, path_nodes: list[str]) -> int:
    """Count of intermediate hops this path passes through a sourceless hub
    node (#5153): a node with no `source_file`, almost always a stdlib/
    third-party import stub that hundreds of unrelated files import. Such a
    node carries no semantic claim about how the two endpoints relate, so a
    route through it is a true shortest path but not a meaningful one — the
    weakest-hop tiebreak alone cannot tell it apart from a route of plain
    `imports`/`contains` edges between real files, since both can carry the
    identical EXTRACTED confidence on every hop. Endpoints are never counted:
    the caller explicitly asked about them, hub-ness or not.
    """
    penalty = 0
    for nid in path_nodes[1:-1]:
        if not G.nodes[nid].get("source_file"):
            penalty += 1
    return penalty


def _weakest_shortest_path(search_graph: nx.Graph, G: nx.Graph, src_nid: str, tgt_nid: str):
    """Among all shortest paths `src_nid` -> `tgt_nid`, the most conservative one.

    A path is only as sure as its weakest hop, so when several routes tie on
    length the reported confidence should reflect the weakest of them, not an
    arbitrary route networkx happens to return first (#4881). A route through
    a sourceless import hub (`_path_hub_penalty`) is preferred away from
    first, since it is "shortest" by accident of degree rather than by
    carrying any claim about the two endpoints (#5153); the weakest-hop rule
    then still breaks any further tie among the remaining, equally
    hub-free routes. Enumeration is bounded by `_MAX_SHORTEST_PATHS`. Raises
    `nx.NetworkXNoPath` / `nx.NodeNotFound` exactly like `nx.shortest_path`,
    so callers keep their existing error handling. Returns `(path_nodes,
    n_routes, capped)`.
    """
    paths: list[list[str]] = []
    for p in nx.all_shortest_paths(search_graph, src_nid, tgt_nid):
        paths.append(p)
        if len(paths) > _MAX_SHORTEST_PATHS:
            break
    capped = len(paths) > _MAX_SHORTEST_PATHS
    if capped:
        paths = paths[:_MAX_SHORTEST_PATHS]
    chosen = min(
        paths,
        key=lambda p: (_path_hub_penalty(G, p), _path_confidence_key(_path_hop_datas(G, p))),
    )
    return chosen, len(paths), capped


def _confidence_tag(d: dict) -> str:
    """An edge's confidence label, with its stored score when it carries one.

    Renders ``INFERRED 0.75`` for a scored non-EXTRACTED edge (#4882).
    EXTRACTED is 1.0 by definition, so it stays bare; a missing, boolean or
    non-finite score keeps the bare label rather than printing a guess.
    """
    conf = str(d.get("confidence") or "")
    score = d.get("confidence_score")
    if (
        conf and conf != "EXTRACTED"
        and isinstance(score, (int, float)) and not isinstance(score, bool)
        and math.isfinite(score)
    ):
        return f"{conf} {score:.2f}"
    return conf


def _import_cycles_text(G: nx.Graph, arguments: dict) -> str:
    """Body of the `import_cycles` MCP tool (module-level so tests can call it
    without an mcp install)."""
    from graphify.analyze import find_import_cycles, format_import_cycles_text

    for key, default, min_val in (("max_cycle_length", 5, 1), ("top_n", 20, 0)):
        if isinstance(arguments.get(key), bool):
            return f"error: {key} must be an integer"
    try:
        max_cycle_length = _int_arg(arguments, "max_cycle_length", 5, min_val=1)
    except (TypeError, ValueError, OverflowError):
        return "error: max_cycle_length must be an integer"
    try:
        top_n = _int_arg(arguments, "top_n", 20, min_val=0)
    except (TypeError, ValueError, OverflowError):
        return "error: top_n must be an integer"
    cycles = find_import_cycles(G, max_cycle_length=max_cycle_length, top_n=top_n)
    return format_import_cycles_text(cycles)


def _shortest_path_text(G: nx.Graph, arguments: dict) -> str:
    """Body of the `shortest_path` MCP tool (module-level so tests can call it
    without an mcp install).

    Directed by default (#2487): the returned path must follow stored
    caller→callee direction; pass ``undirected=True`` to ignore it.
    """
    src_nid, src_scored, src_err = _resolve_path_endpoint(G, arguments["source"])
    if src_err:
        return src_err
    if src_nid is None:
        return f"No node matching source '{arguments['source']}' found."
    tgt_nid, tgt_scored, tgt_err = _resolve_path_endpoint(G, arguments["target"])
    if tgt_err:
        return tgt_err
    if tgt_nid is None:
        return f"No node matching target '{arguments['target']}' found."
    # Ambiguity guard: when both queries resolve to the same node, the
    # shortest path is trivially zero hops, which is almost never what the
    # caller wanted (see bug #828).
    if src_nid == tgt_nid:
        return (
            f"'{arguments['source']}' and '{arguments['target']}' both resolved to "
            f"the same node '{src_nid}'. Use a more specific label or the exact node ID."
        )
    warnings: list[str] = []
    for name, scored, nid in (
        ("source", src_scored, src_nid),
        ("target", tgt_scored, tgt_nid),
    ):
        # Only meaningful when the raw score head is what got picked — a
        # full-token override was chosen on token coverage, not score.
        if len(scored) >= 2 and nid == scored[0][1]:
            top, runner = scored[0][0], scored[1][0]
            if top > 0 and (top - runner) / top < 0.10:
                warnings.append(
                    f"warning: {name} match was ambiguous "
                    f"(top score {top:g}, runner-up {runner:g})"
                )
    max_hops = _int_arg(arguments, "max_hops", 8, min_val=1)
    undirected = bool(arguments.get("undirected", False))
    try:
        path_nodes, n_routes, routes_capped = _weakest_shortest_path(
            _path_search_graph(G, undirected), G, src_nid, tgt_nid
        )
    except (nx.NetworkXNoPath, nx.NodeNotFound):
        src_label = G.nodes[src_nid].get("label", src_nid)
        tgt_label = G.nodes[tgt_nid].get("label", tgt_nid)
        if undirected:
            return f"No path found between '{src_label}' and '{tgt_label}'."
        return (
            f"No directed path found between '{src_label}' and '{tgt_label}'. "
            "Retry with undirected=true to search ignoring edge direction."
        )
    hops = len(path_nodes) - 1
    if hops > max_hops:
        return f"Path exceeds max_hops={max_hops} ({hops} hops found)."
    segments = []
    hop_datas: list[list[dict]] = []
    for i in range(len(path_nodes) - 1):
        u, v = path_nodes[i], path_nodes[i + 1]
        # Report the actual stored relation(s), never a fabricated `calls`;
        # fall back to an honest "related" when the edge has no relation (#2074).
        # Direction truth lives in the per-link _src/_tgt markers (#2309): a
        # legacy canonicalized file can persist a flipped arc, so classify each
        # hop by _src (falling back to the arc tail) instead of raw arc order.
        fwd, bwd = [], []
        for a, b in ((u, v), (v, u)):
            if G.has_edge(a, b):
                for d in edge_datas(G, a, b):
                    (fwd if d.get("_src", a) == u else bwd).append(d)
        datas = fwd or bwd
        hop_datas.append(datas)
        forward = bool(fwd)
        rels = sorted({str(d.get("relation")) for d in datas if d.get("relation")})
        rel = "/".join(rels) if rels else "related"
        confs = sorted({_confidence_tag(e) for d in datas for e in edge_evidence(d) if e.get("confidence")})
        conf_str = f" [{'/'.join(confs)}]" if confs else ""
        if i == 0:
            raw_u = G.nodes[u].get("label")
            segments.append(str(u) if raw_u is None or raw_u == "" else str(raw_u))
        raw_v = G.nodes[v].get("label")
        v_label = str(v) if raw_v is None or raw_v == "" else str(raw_v)
        if forward:
            segments.append(f"--{rel}{conf_str}--> {v_label}")
        else:
            segments.append(f"<--{rel}{conf_str}-- {v_label}")
    prefix = ("\n".join(warnings) + "\n") if warnings else ""
    summary = _path_confidence_line(hop_datas)
    if n_routes > 1 and summary:
        # Several routes tie on length; the confidence shown is the weakest of
        # them (#4881), so it never overstates how sure the connection is.
        summary += f" (weakest of {'256+' if routes_capped else n_routes} equal-length routes)"
    return (
        prefix + f"Shortest path ({hops} hops):\n  " + " ".join(segments)
        + (f"\n{summary}" if summary else "")
    )


def _filter_blank_stdin() -> None:
    """Filter blank lines from stdin before MCP reads it.

    Some MCP clients (Claude Desktop, etc.) send blank lines between JSON
    messages. The MCP stdio transport tries to parse every line as a
    JSONRPCMessage, so a bare newline triggers a Pydantic ValidationError.
    This installs an OS-level pipe that relays stdin while dropping blanks.
    """
    r_fd, w_fd = os.pipe()
    saved_fd = os.dup(sys.stdin.fileno())

    def _relay() -> None:
        try:
            with open(saved_fd, "rb") as src, open(w_fd, "wb") as dst:
                for line in src:
                    if line.strip():
                        dst.write(line)
                        dst.flush()
        except Exception:
            pass

    threading.Thread(target=_relay, daemon=True).start()
    os.dup2(r_fd, sys.stdin.fileno())
    os.close(r_fd)
    sys.stdin = open(0, "r", closefd=False)


def _community_header(cid: int, community_name) -> str:
    # Header for get_community: "Community N — Name", matching get_node / query
    # output which read the community_name attribute to_json writes onto nodes.
    # Skip the name when it is just the "Community N" placeholder (written for
    # unnamed communities) so the header never reads "Community 12 — Community 12";
    # also falls back to the bare id when there is no name. Name is sanitised
    # (F-010) like every other LLM-derived field.
    base = f"Community {cid}"
    if community_name:
        clean = sanitize_label(str(community_name))
        if clean and clean != base:
            return f"{base} — {clean}"
    return base


def _neighbor_lines(G: nx.Graph, nid: str, rel_filter: str = "") -> list[str]:
    """One output line per relationship incident to ``nid``.

    Parallel edges between the same pair each render as their own line with
    their own metadata (#4500); ``edge_data()`` would return only the first.
    """
    def _edge_at(d: dict) -> str:
        # Edge location = the relation SITE (call/import line) in the source
        # node's file, not a def line (#BUG1).
        loc = str(d.get("source_location") or "")
        return (
            f" at={sanitize_label(str(d.get('source_file') or ''))}:{sanitize_label(loc)}"
            if loc else ""
        )
    lines: list[str] = []
    for nb in G.successors(nid):
        for d in edge_datas(G, nid, nb):
            rel = d.get("relation", "")
            if rel_filter and rel_filter not in rel.lower():
                continue
            lines.append(
                f"  --> {sanitize_label(G.nodes[nb].get('label', nb))} "
                f"[{sanitize_label(str(rel))}] [{sanitize_label(_confidence_tag(d))}]{_edge_at(d)}"
            )
    for nb in G.predecessors(nid):
        for d in edge_datas(G, nb, nid):
            rel = d.get("relation", "")
            if rel_filter and rel_filter not in rel.lower():
                continue
            lines.append(
                f"  <-- {sanitize_label(G.nodes[nb].get('label', nb))} "
                f"[{sanitize_label(str(rel))}] [{sanitize_label(_confidence_tag(d))}]{_edge_at(d)}"
            )
    return lines


def _build_server(graph_path: str):
    """Build the configured low-level MCP Server (shared by every transport).

    All graph query tools and resources are registered here over a single
    ``mcp.server.Server`` instance; the caller picks the transport (stdio or
    Streamable HTTP) and runs it. Hot-reload of graph.json works the same way
    regardless of transport, since reloads happen inside the tool handlers.
    """
    try:
        from mcp.server import Server
        from mcp import types
    except ImportError as e:
        raise ImportError('mcp not installed. Run: pip install "graphifyy[mcp]"') from e
    try:
        from mcp.types import AnyUrl
    except ImportError:
        # mcp >= 2.0 dropped the AnyUrl re-export; it was always pydantic's
        # AnyUrl (pydantic is an mcp dependency, so this import cannot miss).
        from pydantic import AnyUrl

    from graphify import paths as _paths

    # Graph contexts comprise one pinned configured default plus a bounded LRU
    # of project_path graphs. This preserves the configured graph's warm index
    # while preventing a shared server from retaining every project it serves.
    _default_graph_path = str(Path(graph_path).resolve())
    _ctx_cache = _GraphContextCache(_max_server_contexts())

    def _load_ctx(path: str):
        """Return the current default or project graph context as a tool error.

        Unlike ``_load_graph``, this never lets a missing or corrupt client
        graph terminate the MCP process; it raises so other projects remain
        available on the same server.
        """
        resolved_path = str(Path(path).resolve())
        return _ctx_cache.load(resolved_path, pinned=resolved_path == _default_graph_path)

    def _resolve_graph_path(project_path) -> str:
        """Map an optional project_path to a concrete graph.json path. ``None``
        keeps the server's default graph (backward-compatible); a project_path
        resolves to ``<project_path>/<GRAPHIFY_OUT>/graph.json``, honouring the
        GRAPHIFY_OUT override so worktree/shared-output setups keep working."""
        if not project_path:
            return _default_graph_path
        return str(Path(project_path) / _paths.GRAPHIFY_OUT / "graph.json")

    # Active per-request context, rebound by _select_graph() and read by the tool
    # handlers below. No lock needed on the hot path: _select_graph and the
    # handler run in one synchronous stretch of each call_tool coroutine (no
    # await between them), so a concurrent call never observes a half-applied
    # swap.
    active_graph_path = _default_graph_path
    try:
        G, communities = _load_ctx(_default_graph_path)
    except (FileNotFoundError, RuntimeError):
        # No default graph at startup → run as a pure multi-project server. Tools
        # then require project_path; a call without one gets a clear error rather
        # than the process refusing to start (which is what _load_graph would do).
        G, communities = None, {}

    def _select_graph(project_path) -> None:
        nonlocal G, communities, active_graph_path
        path = _resolve_graph_path(project_path)
        G, communities = _load_ctx(path)
        active_graph_path = str(Path(path).resolve())

    async def _warm_graph(project_path) -> None:
        """Load (or reload) the target graph in a worker thread (#5371).

        ``_ctx_cache.load`` parses graph.json and builds its trigram index,
        which takes seconds on a large graph. Run on the event loop, it stops
        every other request, so the stale entry ``load`` hands concurrent
        callers during a rebuild (#5177) was never reachable. After this
        returns, ``_select_graph`` is a cache hit, or gets the current
        entry while another call's rebuild is still in flight.

        Only the load leaves the loop. ``_select_graph`` and the handler still
        run with no await between them, so the shared ``G`` cannot be rebound
        by another call in the middle of a handler.
        """
        # Imported here: the CLI imports this module without the `mcp` extra.
        import anyio

        await anyio.to_thread.run_sync(_load_ctx, _resolve_graph_path(project_path))

    # NOTE: no decorators here — the handlers below are plain coroutines,
    # bound to the Server at the END of this function in a version-aware way:
    # mcp 1.x exposes the @server.list_tools()/... decorator API, mcp 2.x
    # replaced it with on_list_tools=/... constructor callbacks.
    async def list_tools() -> list[types.Tool]:
        _tools = [
            types.Tool(
                name="query_graph",
                description="Search the knowledge graph using BFS or DFS. Returns relevant nodes and edges as text context.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "question": {"type": "string", "description": "Natural language question or keyword search"},
                        "mode": {"type": "string", "enum": ["bfs", "dfs"], "default": "bfs",
                                 "description": "bfs=broad context, dfs=trace a specific path"},
                        "depth": {"type": "integer", "default": 3, "description": "Traversal depth (1-6)"},
                        "token_budget": {"type": "integer", "default": 2000, "description": "Max output tokens"},
                        "context_filter": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional explicit edge-context filter, e.g. ['call', 'field']",
                        },
                        "demote_docs": {
                            "type": "boolean",
                            "default": True,
                            "description": "Rank source code above docs/config (default). Set false for a docs-first corpus so documents are not soft-demoted.",
                        },
                        "seeds": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Optional explicit start nodes (node id, unique label, or file path), "
                                "like `graphify query --seed`. Skips keyword matching; a value that "
                                "does not resolve to exactly one node is reported, never guessed."
                            ),
                        },
                    },
                    "required": ["question"],
                },
            ),
            types.Tool(
                name="affected",
                description=(
                    "Reverse traversal: list the nodes that would be impacted by changing a node "
                    "(callers, importers, referencing files). Like `graphify affected`."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "target": {"type": "string", "description": "Node id, unique label, or file path"},
                        "depth": {"type": "integer", "default": 2, "description": "Reverse traversal depth"},
                        "relations": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional relation filter; defaults to the same set as the CLI",
                        },
                    },
                    "required": ["target"],
                },
            ),
            types.Tool(
                name="get_node",
                description="Get full details for a specific node by label or ID.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "label": {"type": "string", "description": "Node label or ID to look up"},
                        "node_id": {"type": "string", "description": "Alias for label (node id)"},
                    },
                },
            ),
            types.Tool(
                name="get_section",
                description=(
                    "Return the text of a Markdown section (a heading node, with its "
                    "subsections) or a whole Markdown page, read from the source "
                    "file. Use it instead of opening the .md file after query_graph "
                    "or get_node lands on a heading."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "label": {"type": "string",
                                  "description": "Heading label, node ID, or 'path/file.md::Heading' "
                                                 "when several files share the heading"},
                        "node_id": {"type": "string", "description": "Alias for label (node id)"},
                        "max_chars": {"type": "integer", "default": 8000,
                                      "description": "Cap on returned characters"},
                    },
                },
            ),
            types.Tool(
                name="get_neighbors",
                description="Get all direct neighbors of a node with edge details.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "label": {"type": "string"},
                        "node_id": {"type": "string", "description": "Alias for label (node id)"},
                        "relation_filter": {"type": "string", "description": "Optional: filter by relation type"},
                        "token_budget": {"type": "integer", "default": 2000, "description": "Max output tokens"},
                    },
                },
            ),
            types.Tool(
                name="get_community",
                description="Get all nodes in a community by community ID.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "community_id": {"type": "integer", "description": "Community ID (0-indexed by size)"},
                        "token_budget": {"type": "integer", "default": 2000, "description": "Max output tokens"},
                    },
                    "required": ["community_id"],
                },
            ),
            types.Tool(
                name="god_nodes",
                description="Return the most connected nodes - the core abstractions of the knowledge graph.",
                inputSchema={"type": "object", "properties": {
                    "top_n": {"type": "integer", "default": 10},
                    "exclude_hubs_percentile": {"type": "number",
                                                "description": "Suppress nodes whose degree exceeds this percentile (0-100) of the degree distribution, matching cluster()'s hub exclusion"},
                }},
            ),
            types.Tool(
                name="graph_stats",
                description="Return summary statistics: node count, edge count, communities, confidence breakdown.",
                inputSchema={"type": "object", "properties": {}},
            ),
            types.Tool(
                name="shortest_path",
                description=(
                    "Find the shortest path between two concepts in the knowledge graph. "
                    "Follows stored edge direction by default; set undirected=true to ignore it. "
                    "Ends with the path's confidence, which is that of its weakest hop."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "source": {"type": "string", "description": "Source concept label or keyword"},
                        "target": {"type": "string", "description": "Target concept label or keyword"},
                        "max_hops": {"type": "integer", "default": 8, "description": "Maximum hops to consider"},
                        "undirected": {"type": "boolean", "default": False,
                                       "description": "Ignore stored edge direction when searching"},
                    },
                    "required": ["source", "target"],
                },
            ),
            types.Tool(
                name="import_cycles",
                description="Detect circular import dependencies at the file level (shortest cycles first).",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "max_cycle_length": {"type": "integer", "default": 5, "description": "Maximum cycle length to report"},
                        "top_n": {"type": "integer", "default": 20, "description": "Maximum number of cycles to return"},
                    },
                },
            ),
            types.Tool(
                name="list_prs",
                description=(
                    "List open GitHub PRs with CI status, review state, and graph impact "
                    "(which communities each PR touches, blast radius). Use this before starting "
                    "work to check if a PR already covers the area you're about to change."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "base": {"type": "string", "description": "Base branch to filter PRs by (auto-detected if omitted)"},
                        "repo": {"type": "string", "description": "GitHub repo (owner/repo). Defaults to current repo."},
                    },
                },
            ),
            types.Tool(
                name="get_pr_impact",
                description=(
                    "Get detailed graph impact for a specific PR: which files it changes, "
                    "which knowledge-graph communities are affected, and how many nodes are touched. "
                    "Use this to assess merge risk or check for overlap with your current work."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "pr_number": {"type": "integer", "description": "PR number to analyse"},
                        "repo": {"type": "string", "description": "GitHub repo (owner/repo). Defaults to current repo."},
                    },
                    "required": ["pr_number"],
                },
            ),
            types.Tool(
                name="triage_prs",
                description=(
                    "Return all actionable open PRs (correct base, not stale) with full graph impact data "
                    "so you can reason about review priority, merge order, and conflict risk. "
                    "Call this when the user asks 'what PRs should I review?' or 'what's ready to merge?'"
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "base": {"type": "string", "description": "Base branch to filter PRs by (auto-detected if omitted)"},
                        "repo": {"type": "string", "description": "GitHub repo (owner/repo). Defaults to current repo."},
                    },
                },
            ),
        ]
        # Multi-project support: every tool accepts an optional project_path.
        # Injected here (rather than repeated in 11 literal schemas) so the set
        # stays in lockstep as tools are added. Omitting it keeps the historical
        # single-graph behaviour, so this is purely additive for existing callers.
        for _t in _tools:
            # The constructor accepts the camelCase alias in both majors, but
            # attribute access is inputSchema on mcp 1.x and input_schema on 2.x.
            _schema = getattr(_t, "inputSchema", None)
            if _schema is None:
                _schema = _t.input_schema
            _schema.setdefault("properties", {})["project_path"] = {
                "type": "string",
                "description": (
                    "Absolute path to a project directory containing "
                    "graphify-out/graph.json. Optional — defaults to the graph "
                    "this server was started with."
                ),
            }
        return _tools

    def _tool_query_graph(arguments: dict) -> str:
        import time as _time
        from graphify import querylog
        question = arguments.get("question")
        if not isinstance(question, str):
            return "error: question must be a string"
        mode = arguments.get("mode") or "bfs"
        depth, err = _safe_int_arg(arguments, "depth", 3, min_val=1, max_val=6)
        if err is not None:
            return err
        budget, err = _safe_int_arg(arguments, "token_budget", 2000, min_val=1)
        if err is not None:
            return err
        context_filter = arguments.get("context_filter")
        raw_demote = arguments.get("demote_docs")
        demote_docs = True if raw_demote is None else raw_demote
        if isinstance(demote_docs, str):
            demote_docs = demote_docs.lower() not in ("false", "0", "no")
        seeds = arguments.get("seeds")
        if isinstance(seeds, str):
            seeds = [seeds]
        if seeds is not None and (
            not isinstance(seeds, list) or not all(isinstance(s, str) and s.strip() for s in seeds)
        ):
            return "error: seeds must be a list of non-empty strings (node id, label or file path)"
        _t0 = _time.perf_counter()
        result = _query_graph_text(
            G,
            question,
            mode=mode,
            depth=depth,
            token_budget=budget,
            context_filters=context_filter,
            graph_path=str(active_graph_path),
            seeds=seeds or None,
            seed_root=_graph_root(),
            demote_docs=demote_docs,
        )
        querylog.log_query(
            kind="mcp_query",
            question=question,
            corpus=str(active_graph_path),
            result=result,
            mode=mode,
            depth=depth,
            token_budget=budget,
            duration_ms=(_time.perf_counter() - _t0) * 1000,
        )
        return result

    def _graph_root() -> Path:
        # Same rule as the CLI: <root>/<GRAPHIFY_OUT_NAME>/graph.json -> <root>;
        # a graph outside that layout falls back to its own directory. Shared
        # with the CLI so a shared/nested GRAPHIFY_OUT or a `.graphify_root`
        # marker resolves file-path targets and seeds the same way.
        from graphify.paths import graph_root_for

        return graph_root_for(Path(active_graph_path).resolve())

    def _tool_affected(arguments: dict) -> str:
        from graphify.affected import (
            DEFAULT_AFFECTED_RELATIONS,
            format_affected,
            resolve_seed_outcome,
        )

        target = arguments.get("target")
        if not isinstance(target, str) or not target.strip():
            return "Provide a target (node id, label or file path)."
        depth, err = _safe_int_arg(arguments, "depth", 2, min_val=1, max_val=6)
        if err is not None:
            return err
        relations = arguments.get("relations")
        if isinstance(relations, str):
            relations = [relations]
        if relations is not None and (
            not isinstance(relations, list) or not all(isinstance(r, str) for r in relations)
        ):
            return "error: relations must be a list of strings"
        root = _graph_root()
        seed, rivals = resolve_seed_outcome(G, target, root)
        if seed is None:
            if rivals:
                return _ambiguity_message(G, target, rivals)
            return f"No unique node match for {target}"
        return format_affected(
            G,
            target,
            relations=relations or DEFAULT_AFFECTED_RELATIONS,
            depth=depth,
            root=root,
            seed=seed,
        )

    def _tool_get_node(arguments: dict) -> str:
        from graphify.sections import is_section_node as _is_section_node

        raw = _node_arg(arguments)
        if not raw:
            return "Provide a node label or id (accepted keys: label, node_id, id)."
        label = raw
        nid, err = _resolve_single_node(G, label)
        if err:
            return err
        d = G.nodes[nid]
        attrs = d.get("attributes")
        attrs_line = []
        if isinstance(attrs, dict) and attrs:
            raw_attrs = json.dumps(attrs, sort_keys=True)
            if len(raw_attrs) > 1000:
                raw_attrs = raw_attrs[:997] + "..."
            attrs_line = [f"  Attributes: {_CONTROL_CHAR_RE.sub('', raw_attrs)}"]
        # Sanitise every LLM-derived field before concatenation (F-010).
        return "\n".join([
            f"Node: {sanitize_label(d.get('label', nid))}",
            f"  ID: {sanitize_label(nid)}",
            f"  Source: {sanitize_label(str(d.get('source_file', '')))} {sanitize_label(str(d.get('source_location', '')))}",
            # A C/C++/ObjC symbol declared in a header and defined in the sibling
            # impl file is ONE node keyed to the header, so Source alone points at
            # the declaration. Name where it is implemented too, when known.
            *([f"  Defined in: {sanitize_label(str(d.get('definition_file', '')))} "
               f"{sanitize_label(str(d.get('definition_location', '')))}"]
              if d.get("definition_file") else []),
            *(["  Section: get_section returns this Markdown section's text"]
              if _is_section_node(d) else []),
            f"  Type: {sanitize_label(str(d.get('file_type', '')))}",
            f"  Community: {sanitize_label(str(d.get('community_name') or d.get('community', '')))}",
            f"  Degree: {G.degree(nid)}",
            *attrs_line,
        ])

    def _tool_get_section(arguments: dict) -> str:
        from graphify.sections import (
            DEFAULT_MAX_CHARS,
            format_section,
            read_section,
            resolve_section_query,
            section_root,
        )

        raw = _node_arg(arguments)
        if not raw:
            return "Provide a node label or id (accepted keys: label, node_id, id)."
        nid, err = resolve_section_query(G, raw)
        if nid is None:
            return err
        d = G.nodes[nid]
        max_chars, err = _safe_int_arg(arguments, "max_chars", DEFAULT_MAX_CHARS, min_val=1)
        if err is not None:
            return err
        section, reason = read_section(d, section_root(Path(active_graph_path)), max_chars)
        if section is None:
            return sanitize_label(reason)
        return format_section(section, sanitize_label(d.get("label", nid)))

    def _tool_get_neighbors(arguments: dict) -> str:
        raw = _node_arg(arguments)
        if not raw:
            return "Provide a node label or id (accepted keys: label, node_id, id)."
        label = raw
        rel_filter = (arguments.get("relation_filter") or "").lower()
        nid, err = _resolve_single_node(G, label)
        if err:
            return err
        lines = [f"Neighbors of {sanitize_label(G.nodes[nid].get('label', nid))}:"]
        lines.extend(_neighbor_lines(G, nid, rel_filter))
        budget, err = _safe_int_arg(arguments, "token_budget", 2000, min_val=1)
        if err is not None:
            return err
        return _cut_lines_to_budget(
            lines, budget, "Narrow with relation_filter or use get_node for a specific symbol"
        )

    def _tool_get_community(arguments: dict) -> str:
        raw_cid = arguments.get("community_id")
        if raw_cid is None or isinstance(raw_cid, bool):
            return "error: community_id must be an integer"
        try:
            cid = int(raw_cid)
        except (TypeError, ValueError, OverflowError):
            return "error: community_id must be an integer"
        nodes = communities.get(cid, [])
        if not nodes:
            return f"Community {cid} not found."
        header = _community_header(cid, G.nodes[nodes[0]].get("community_name"))
        lines = [f"{header} ({len(nodes)} nodes):"]
        for n in nodes:
            d = G.nodes[n]
            # Sanitise label and source_file (F-010).
            lines.append(
                f"  {sanitize_label(d.get('label', n))} "
                f"[{sanitize_label(str(d.get('source_file', '')))}]"
            )
        budget, err = _safe_int_arg(arguments, "token_budget", 2000, min_val=1)
        if err is not None:
            return err
        return _cut_lines_to_budget(
            lines, budget, "Raise token_budget or use get_node for specific members"
        )

    def _tool_god_nodes(arguments: dict) -> str:
        from graphify.analyze import god_nodes as _god_nodes
        _pct = arguments.get("exclude_hubs_percentile")
        pct_val: float | None = None
        if _pct is not None:
            if isinstance(_pct, bool):
                return "error: exclude_hubs_percentile must be a number"
            try:
                pct_val = float(_pct)
            except (TypeError, ValueError, OverflowError):
                return "error: exclude_hubs_percentile must be a number"
            if not math.isfinite(pct_val):
                return "error: exclude_hubs_percentile must be a finite number"
            if pct_val < 0 or pct_val > 100:
                return "error: exclude_hubs_percentile must be between 0 and 100"
        top_n, err = _safe_int_arg(arguments, "top_n", 10, min_val=0)
        if err is not None:
            return err
        nodes = _god_nodes(
            G, top_n=top_n,
            exclude_hubs_percentile=pct_val,
        )
        lines = ["God nodes (most connected):"]
        lines += [f"  {i}. {n['label']} - {n['degree']} edges" for i, n in enumerate(nodes, 1)]
        return "\n".join(lines)

    def _tool_graph_stats(_: dict) -> str:
        confs = [d.get("confidence", "EXTRACTED") for _, _, d in G.edges(data=True)]
        total = len(confs) or 1
        return (
            f"Nodes: {G.number_of_nodes()}\n"
            f"Edges: {G.number_of_edges()}\n"
            f"Communities: {len(communities)}\n"
            f"EXTRACTED: {round(confs.count('EXTRACTED')/total*100)}%\n"
            f"INFERRED: {round(confs.count('INFERRED')/total*100)}%\n"
            f"AMBIGUOUS: {round(confs.count('AMBIGUOUS')/total*100)}%\n"
            f"{_build_commit_line()}"
        )

    def _build_commit_line() -> str:
        """Which commit the graph was built from, and whether HEAD has moved on.

        An MCP client cannot stat graph.json, so this is its only staleness
        signal (#3354). HEAD is read at query time from the repo holding the
        graph (the same anchor export.to_json stamps from); no git or no repo
        just drops the HEAD comparison. Empty when the graph has no commit.
        """
        commit = getattr(G, "graph", {}).get("_built_at_commit")
        if not commit:
            return ""
        from graphify.export import _git_head
        head = _git_head(Path(active_graph_path).parent)
        if not head:
            return f"Built at commit: {commit}\n"
        if head == commit:
            return f"Built at commit: {commit} (matches HEAD)\n"
        return (
            f"Built at commit: {commit}\n"
            f"HEAD is {head[:7]}, graph built at {commit[:7]}: graph may be stale\n"
        )

    def _tool_shortest_path(arguments: dict) -> str:
        return _shortest_path_text(G, arguments)

    def _tool_import_cycles(arguments: dict) -> str:
        return _import_cycles_text(G, arguments)

    def _tool_list_prs(arguments: dict) -> str:
        from graphify.prs import fetch_prs, fetch_worktrees, format_prs_text, _detect_default_branch
        repo = arguments.get("repo") or None
        # When the MCP server is started outside the graph's repo, gh must be
        # pointed at that repo via cwd (or --repo). See #5535.
        gh_cwd = None if repo else _graph_root()
        base = arguments.get("base") or _detect_default_branch(repo, cwd=gh_cwd)
        try:
            prs = fetch_prs(repo=repo, base=base, cwd=gh_cwd)
        except RuntimeError as e:
            raise ToolError(f"Error: {e}") from e
        worktrees = fetch_worktrees(cwd=gh_cwd)
        for pr in prs:
            pr.worktree_path = worktrees.get(pr.branch)
        return format_prs_text(prs, base)

    def _tool_get_pr_impact(arguments: dict) -> str:
        from graphify.prs import fetch_pr_files, compute_pr_impact, _gh, _parse_ci
        raw_pr = arguments.get("pr_number")
        if raw_pr is None or isinstance(raw_pr, bool):
            return "error: pr_number must be a positive integer"
        try:
            number = int(raw_pr)
        except (TypeError, ValueError, OverflowError):
            return "error: pr_number must be a positive integer"
        if number < 1:
            return "error: pr_number must be a positive integer"
        repo = arguments.get("repo") or None
        gh_cwd = None if repo else _graph_root()
        # Use gh pr view directly — works for any base branch, not just the default
        view_args = ["pr", "view", str(number), "--json",
                     "title,headRefName,baseRefName,author,isDraft,reviewDecision,statusCheckRollup,updatedAt"]
        if repo:
            view_args += ["--repo", repo]
        pr_data = _gh(*view_args, cwd=gh_cwd)
        if pr_data is None:
            raise ToolError(f"PR #{number} not found or gh not authenticated.")
        files = fetch_pr_files(number, repo, cwd=gh_cwd)
        if not files:
            return f"PR #{number}: no changed files found (may require gh auth)."
        comms, nodes = compute_pr_impact(files, G)
        ci = _parse_ci(pr_data.get("statusCheckRollup") or [])
        lines = [
            f"PR #{number}: {pr_data['title']}",
            f"CI: {ci}  Review: {pr_data.get('reviewDecision') or 'none'}",
            f"Base: {pr_data['baseRefName']}  Author: {(pr_data.get('author') or {}).get('login', '?')}",
            f"\nGraph impact: {nodes} nodes across {len(comms)} communities",
            f"Communities touched: {comms}",
            f"Files changed ({len(files)}):",
        ]
        lines += [f"  {f}" for f in files[:20]]
        if len(files) > 20:
            lines.append(f"  … and {len(files) - 20} more")
        return "\n".join(lines)

    def _tool_triage_prs(arguments: dict) -> str:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        from graphify.prs import fetch_prs, fetch_worktrees, fetch_pr_files, compute_pr_impact, _STATUS_ORDER, _detect_default_branch
        repo = arguments.get("repo") or None
        gh_cwd = None if repo else _graph_root()
        base = arguments.get("base") or _detect_default_branch(repo, cwd=gh_cwd)
        try:
            prs = fetch_prs(repo=repo, base=base, cwd=gh_cwd)
        except RuntimeError as e:
            raise ToolError(f"Error: {e}") from e
        worktrees = fetch_worktrees(cwd=gh_cwd)
        for pr in prs:
            pr.worktree_path = worktrees.get(pr.branch)
        actionable = [p for p in prs if p.base_branch == base and p.status not in ("WRONG-BASE", "STALE")]
        if not actionable:
            return f"No actionable PRs targeting {base}."
        # Fetch diffs concurrently then compute graph impact using in-memory G
        workers = min(8, len(actionable))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            future_to_pr = {
                pool.submit(fetch_pr_files, pr.number, repo, gh_cwd): pr
                for pr in actionable
            }
            for fut in as_completed(future_to_pr):
                pr = future_to_pr[fut]
                try:
                    files = fut.result()
                except Exception:
                    files = []
                if files:
                    pr.files_changed = files
                    pr.communities_touched, pr.nodes_affected = compute_pr_impact(files, G)
        header = (
            f"Actionable PRs targeting {base}: {len(actionable)}\n"
            "Rank these by review priority. Higher blast_radius = more graph communities affected = higher merge risk.\n"
        )
        lines = [header]
        for p in sorted(actionable, key=lambda x: (_STATUS_ORDER.index(x.status) if x.status in _STATUS_ORDER else 99)):
            impact = f"  blast_radius={p.blast_radius}" if p.blast_radius else ""
            wt = f"  worktree={p.worktree_path}" if p.worktree_path else ""
            lines.append(
                f"PR #{p.number} [{p.status}] CI={p.ci_status} review={p.review_decision or 'none'} "
                f"age={p.days_old}d author={p.author}{impact}{wt}\n  title: {p.title}"
            )
        return "\n\n".join(lines)

    _handlers = {
        "query_graph": _tool_query_graph,
        "affected": _tool_affected,
        "get_node": _tool_get_node,
        "get_section": _tool_get_section,
        "get_neighbors": _tool_get_neighbors,
        "get_community": _tool_get_community,
        "god_nodes": _tool_god_nodes,
        "graph_stats": _tool_graph_stats,
        "shortest_path": _tool_shortest_path,
        "import_cycles": _tool_import_cycles,
        "list_prs": _tool_list_prs,
        "get_pr_impact": _tool_get_pr_impact,
        "triage_prs": _tool_triage_prs,
    }

    def _load_community_labels() -> dict[int, str]:
        labels_path = Path(active_graph_path).parent / ".graphify_labels.json"
        if labels_path.exists():
            try:
                return {int(k): v for k, v in json.loads(labels_path.read_text(encoding="utf-8")).items()}
            except Exception:
                pass
        return {cid: f"Community {cid}" for cid in communities}

    async def list_resources() -> list[types.Resource]:
        # Plain-string URIs on purpose: mcp 1.x types the field as AnyUrl and
        # coerces strings, mcp 2.x types it as str and REJECTS AnyUrl objects.
        return [
            types.Resource(uri="graphify://report", name="Graph Report", description="Full GRAPH_REPORT.md", mimeType="text/markdown"),
            types.Resource(uri="graphify://stats", name="Graph Stats", description="Node/edge/community counts and confidence breakdown", mimeType="text/plain"),
            types.Resource(uri="graphify://god-nodes", name="God Nodes", description="Top 10 most-connected nodes", mimeType="text/plain"),
            types.Resource(uri="graphify://surprises", name="Surprising Connections", description="Cross-community surprising connections", mimeType="text/plain"),
            types.Resource(uri="graphify://audit", name="Confidence Audit", description="EXTRACTED/INFERRED/AMBIGUOUS edge breakdown", mimeType="text/plain"),
            types.Resource(uri="graphify://questions", name="Suggested Questions", description="Suggested questions for this codebase", mimeType="text/plain"),
        ]

    async def read_resource(uri: AnyUrl) -> str:
        uri_str = str(uri)
        # graphify://report reads a markdown file from disk — works without a graph.
        # Use _default_graph_path (not active_graph_path, which may have been mutated
        # by a prior project-specific tool call).
        if uri_str == "graphify://report":
            report_path = Path(_default_graph_path).parent / "GRAPH_REPORT.md"
            if report_path.exists():
                return report_path.read_text(encoding="utf-8")
            return "GRAPH_REPORT.md not found. Run graphify extract first."
        # All other resources need a loaded graph.
        try:
            await _warm_graph(None)
            _select_graph(None)  # resources read the server's default graph
        except (OSError, RuntimeError):
            return "No graph loaded. Run graphify extract to generate graphify-out/graph.json first."
        if G is None:
            return "No graph loaded. Run graphify extract to generate graphify-out/graph.json first."
        if uri_str == "graphify://stats":
            return _tool_graph_stats({})
        if uri_str == "graphify://god-nodes":
            return _tool_god_nodes({"top_n": 10})
        if uri_str == "graphify://surprises":
            try:
                from graphify.analyze import surprising_connections
                surprises = surprising_connections(G, communities, top_n=10)
                if not surprises:
                    return "No surprising connections found."
                lines = ["Surprising cross-community connections:"]
                for s in surprises:
                    lines.append(f"  {s.get('source', '')} <-> {s.get('target', '')} [{s.get('relation', '')}]")
                return "\n".join(lines)
            except Exception as exc:
                return f"Could not compute surprising connections: {exc}"
        if uri_str == "graphify://audit":
            confs = [d.get("confidence", "EXTRACTED") for _, _, d in G.edges(data=True)]
            total = len(confs) or 1
            return (
                f"Total edges: {total}\n"
                f"EXTRACTED: {confs.count('EXTRACTED')} ({round(confs.count('EXTRACTED')/total*100)}%)\n"
                f"INFERRED: {confs.count('INFERRED')} ({round(confs.count('INFERRED')/total*100)}%)\n"
                f"AMBIGUOUS: {confs.count('AMBIGUOUS')} ({round(confs.count('AMBIGUOUS')/total*100)}%)\n"
            )
        if uri_str == "graphify://questions":
            try:
                from graphify.analyze import suggest_questions
                community_labels = _load_community_labels()
                questions = suggest_questions(G, communities, community_labels, top_n=10)
                if not questions:
                    return "No suggested questions available."
                lines = ["Suggested questions:"]
                for q in questions:
                    if isinstance(q, dict):
                        lines.append(f"  - {q.get('question', '')}")
                    else:
                        lines.append(f"  - {q}")
                return "\n".join(lines)
            except Exception as exc:
                return f"Could not generate questions: {exc}"
        raise ValueError(f"Unknown resource: {uri_str}")

    async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
        arguments = dict(arguments or {})
        project_path = arguments.pop("project_path", None)
        handler = _handlers.get(name)
        if not handler:
            return [types.TextContent(type="text", text=f"Unknown tool: {name}")]
        try:
            await _warm_graph(project_path)
            _select_graph(project_path)  # bind G/communities to the target graph
            return [types.TextContent(type="text", text=handler(arguments))]
        except ToolError:
            # A handler-signalled error: propagate so the result is marked
            # isError:true (the mcp 1.x decorator wraps a raised exception into
            # an error result; the 2.x path catches it in _on_call_tool).
            raise
        except Exception as exc:
            return [types.TextContent(type="text", text=f"Error executing {name}: {exc}")]

    if hasattr(Server, "list_tools"):
        # mcp 1.x: decorator-based registration. The SDK wraps the raw returns
        # (list[Tool] -> ListToolsResult, str -> resource contents) itself.
        server = Server("graphify")
        server.list_tools()(list_tools)
        server.call_tool()(call_tool)
        server.list_resources()(list_resources)
        server.read_resource()(read_resource)
    else:
        # mcp 2.x: handlers ride the Server constructor as on_* callbacks with
        # the (ctx, params) -> Result contract, so wrap the same impls and
        # build the result models the 1.x decorators used to build for us.
        async def _on_list_tools(ctx, params) -> types.ListToolsResult:
            return types.ListToolsResult(tools=await list_tools())

        async def _on_call_tool(ctx, params) -> types.CallToolResult:
            try:
                content = await call_tool(params.name, dict(params.arguments or {}))
            except ToolError as exc:
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=str(exc))],
                    isError=True,
                )
            return types.CallToolResult(content=content)

        async def _on_list_resources(ctx, params) -> types.ListResourcesResult:
            return types.ListResourcesResult(resources=await list_resources())

        async def _on_read_resource(ctx, params) -> types.ReadResourceResult:
            text = await read_resource(params.uri)
            mime = "text/markdown" if str(params.uri).startswith("graphify://report") else "text/plain"
            return types.ReadResourceResult(
                contents=[types.TextResourceContents(uri=params.uri, mimeType=mime, text=text)]
            )

        try:
            from importlib.metadata import version as _pkg_version
            _version = _pkg_version("graphifyy")
        except Exception:
            _version = "0"
        server = Server(
            "graphify",
            version=_version,
            on_list_tools=_on_list_tools,
            on_call_tool=_on_call_tool,
            on_list_resources=_on_list_resources,
            on_read_resource=_on_read_resource,
        )

    return server


def serve(graph_path: str | None = None) -> None:
    """Start the MCP server over stdio (the default, per-developer transport)."""
    graph_path = graph_path or _default_graph_json()
    try:
        from mcp.server.stdio import stdio_server
    except ImportError as e:
        raise ImportError('mcp not installed. Run: pip install "graphifyy[mcp]"') from e
    import asyncio

    server = _build_server(graph_path)

    async def main() -> None:
        async with stdio_server() as streams:
            await server.run(streams[0], streams[1], server.create_initialization_options())

    _filter_blank_stdin()
    asyncio.run(main())


class _MCPASGIApp:
    """Raw-ASGI wrapper around the Streamable HTTP session manager.

    Passed to a Starlette ``Route`` as a class instance (not a function) so
    Starlette treats it as an ASGI app: it serves the exact mount path for all
    methods (GET/POST/DELETE) with no request/response wrapping and no
    trailing-slash redirect — mirroring how FastMCP mounts the same manager.
    """

    def __init__(self, manager) -> None:
        self._manager = manager

    async def __call__(self, scope, receive, send) -> None:
        await self._manager.handle_request(scope, receive, send)


class _ApiKeyMiddleware:
    """Pure-ASGI API-key gate for the HTTP transport.

    Implemented as raw ASGI (not Starlette's BaseHTTPMiddleware) on purpose:
    BaseHTTPMiddleware buffers responses and breaks the Streamable HTTP SSE
    stream. This short-circuits with 401 before the request ever reaches the
    session manager, leaving the streaming path untouched for authorized calls.
    """

    def __init__(self, app, api_key: str) -> None:
        self.app = app
        self._expected = api_key.encode("utf-8")

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        import hmac
        headers = dict(scope.get("headers") or [])
        provided = headers.get(b"x-api-key")
        if provided is None:
            # RFC 6750: the auth scheme token is case-insensitive.
            scheme, _, token = headers.get(b"authorization", b"").partition(b" ")
            if scheme.lower() == b"bearer" and token:
                provided = token.strip()
        # Constant-time compare; reject when no key was supplied at all.
        if provided is None or not hmac.compare_digest(provided, self._expected):
            body = b'{"error": "unauthorized"}'
            await send({
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            })
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


def _build_http_app(
    graph_path: str,
    *,
    host: str = "127.0.0.1",
    port: int = 8080,
    api_key: str | None = None,
    path: str = "/mcp",
    json_response: bool = False,
    stateless: bool = False,
    session_timeout: float | None = 3600.0,
):
    """Build the Starlette ASGI app for the Streamable HTTP transport.

    Split out from :func:`serve_http` (which blocks on uvicorn) so the wiring
    can be exercised with an in-process ASGI test client.

    ``session_timeout`` reaps stateful sessions idle for that many seconds so a
    long-running shared server does not leak memory when IDE clients disconnect
    without sending a DELETE. ``None`` (or <= 0) disables reaping; it is forced
    to ``None`` in stateless mode, which has no sessions to reap.
    """
    try:
        import contextlib

        from starlette.applications import Starlette
        from starlette.middleware import Middleware
        from starlette.routing import Route

        from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
        from mcp.server.transport_security import TransportSecuritySettings
    except ImportError as e:
        raise ImportError(
            'HTTP transport needs the mcp extra (mcp + starlette + uvicorn). '
            'Run: pip install "graphifyy[mcp]"'
        ) from e

    # A blank key (e.g. --api-key "" or an empty GRAPHIFY_API_KEY) must not be
    # mistaken for "auth on" — normalize it to None so the gate is unambiguous.
    api_key = (api_key or "").strip() or None

    server = _build_server(graph_path)

    # DNS-rebinding protection. When the operator binds a wildcard address they
    # are intentionally exposing the server, so accept any Host header; for a
    # loopback/specific bind, restrict Host to that address (with and without
    # the port) plus the localhost aliases.
    if host in ("0.0.0.0", "::", ""):
        security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    else:
        # An IPv6 literal appears bracketed in the Host header ("[::1]:8080").
        bind = f"[{host.strip('[]')}]" if ":" in host else host
        allowed = {bind, "localhost", "127.0.0.1"}
        allowed |= {f"{h}:{port}" for h in list(allowed)}
        security = TransportSecuritySettings(allowed_hosts=sorted(allowed))

    # The SDK rejects a non-positive timeout and forbids one in stateless mode.
    idle_timeout = None if (stateless or not session_timeout or session_timeout <= 0) else session_timeout

    manager = StreamableHTTPSessionManager(
        app=server,
        json_response=json_response,
        stateless=stateless,
        security_settings=security,
        session_idle_timeout=idle_timeout,
    )

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        # The session manager owns an anyio task group that must wrap the whole
        # server lifetime, so enter it here rather than per-request.
        async with manager.run():
            yield

    middleware = []
    if api_key:
        middleware.append(Middleware(_ApiKeyMiddleware, api_key=api_key))

    return Starlette(
        routes=[Route(path, endpoint=_MCPASGIApp(manager))],
        middleware=middleware,
        lifespan=lifespan,
    )


def serve_http(
    graph_path: str | None = None,
    *,
    host: str = "127.0.0.1",
    port: int = 8080,
    api_key: str | None = None,
    path: str = "/mcp",
    json_response: bool = False,
    stateless: bool = False,
    session_timeout: float | None = 3600.0,
) -> None:
    """Start the MCP server over Streamable HTTP (MCP spec 2025-03-26).

    Serves the same tools/resources as the stdio transport, so a single shared
    process can host the graph for a whole team. Clients point their IDE MCP
    config at ``http://<host>:<port><path>`` (default ``/mcp``).

    ``api_key`` (or the ``GRAPHIFY_API_KEY`` env var) enables a simple header
    check (``Authorization: Bearer <key>`` or ``X-API-Key: <key>``). OAuth is a
    deliberate follow-up. Binding ``0.0.0.0`` exposes the server beyond
    localhost — set an api_key when you do.
    """
    graph_path = graph_path or _default_graph_json()
    try:
        import uvicorn
    except ImportError as e:
        raise ImportError(
            'HTTP transport needs the mcp extra (mcp + starlette + uvicorn). '
            'Run: pip install "graphifyy[mcp]"'
        ) from e

    api_key = (api_key or "").strip() or None

    app = _build_http_app(
        graph_path,
        host=host,
        port=port,
        api_key=api_key,
        path=path,
        json_response=json_response,
        stateless=stateless,
        session_timeout=session_timeout,
    )

    display_host = f"[{host.strip('[]')}]" if ":" in host else host
    auth_note = "api-key required" if api_key else "no auth (set --api-key to require one)"
    print(
        f"graphify MCP server (streamable-http) on http://{display_host}:{port}{path} - {auth_note}",
        file=sys.stderr,
    )
    if host in ("0.0.0.0", "::", "") and not api_key:
        print(
            f"WARNING: binding {host or '0.0.0.0'} with no api-key exposes the graph "
            "unauthenticated on the network. Set --api-key (or GRAPHIFY_API_KEY).",
            file=sys.stderr,
        )
    uvicorn.run(app, host=host, port=port)


def _main(argv: list[str] | None = None) -> None:
    import argparse
    import os

    parser = argparse.ArgumentParser(
        prog="python -m graphify.serve",
        description="Serve a graphify knowledge graph over MCP (stdio or Streamable HTTP).",
    )
    parser.add_argument(
        "graph_path",
        nargs="?",
        default=None,
        help="Path to graph.json (default: graphify-out/graph.json)",
    )
    parser.add_argument(
        "--graph",
        dest="graph_flag",
        default=None,
        metavar="PATH",
        help="Path to graph.json — alias for the positional argument",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default="stdio",
        help="Transport to serve on (default: stdio)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="HTTP bind port (default: 8080)")
    parser.add_argument(
        "--api-key",
        default=os.environ.get("GRAPHIFY_API_KEY"),
        help="Require this key on the HTTP transport (env: GRAPHIFY_API_KEY)",
    )
    parser.add_argument("--path", default="/mcp", help="HTTP mount path (default: /mcp)")
    parser.add_argument(
        "--json-response",
        action="store_true",
        help="Return plain JSON responses instead of SSE streams",
    )
    parser.add_argument(
        "--stateless",
        action="store_true",
        help="Run without per-session state (for load-balanced / CI deployments)",
    )
    parser.add_argument(
        "--session-timeout",
        type=float,
        default=3600.0,
        help="Reap stateful sessions idle this many seconds (default: 3600; 0 disables)",
    )
    args = parser.parse_args(argv)
    graph_path = args.graph_flag or args.graph_path or _default_graph_json()

    if args.transport == "http":
        serve_http(
            graph_path,
            host=args.host,
            port=args.port,
            api_key=args.api_key,
            path=args.path,
            json_response=args.json_response,
            stateless=args.stateless,
            session_timeout=args.session_timeout,
        )
    else:
        serve(graph_path)


if __name__ == "__main__":
    _main()
