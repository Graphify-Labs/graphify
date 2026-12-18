# write graph to HTML, JSON, SVG, GraphML, Obsidian vault, and Neo4j Cypher
from __future__ import annotations
import hashlib
import html as _html
import json
import math
import os
import re
import shutil
import sys
import unicodedata
from collections import Counter
from datetime import date
from pathlib import Path
import networkx as nx
from networkx.readwrite import json_graph
from graphify.security import sanitize_label
from graphify.analyze import _node_community_map
from graphify.build import edge_datas, has_parallel_links
from graphify.paths import (
    os_replace_with_fallback,
    stem_filename_budget,
    write_json_atomic,
    write_text_atomic,
    write_text_atomic_if_changed,
)

from graphify.exporters.graphdb import push_to_falkordb, push_to_neo4j  # noqa: E402,F401


# Artifacts worth preserving across rebuilds (non-regenerable without LLM or curation).
_BACKUP_ARTIFACTS = [
    "graph.json",
    "GRAPH_REPORT.md",
    ".graphify_labels.json",
    ".graphify_analysis.json",
    "manifest.json",
    ".graphify_semantic_marker",
    "cost.json",
]

# A dated backup folder: graphify-out/YYYY-MM-DD/, written by backup_if_protected.
_BACKUP_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _backup_keep_limit() -> "int | None":
    """GRAPHIFY_BACKUP_KEEP as a positive int, or None to keep every backup.

    Unset or blank keeps every dated backup (the behaviour before this setting
    existed). A value that is not an integer >= 1 warns and keeps every backup:
    a typo must never delete snapshots.
    """
    raw = os.environ.get("GRAPHIFY_BACKUP_KEEP", "").strip()
    if not raw:
        return None
    try:
        keep = int(raw)
    except ValueError:
        keep = 0
    if keep < 1:
        print(
            f"[graphify] warning: GRAPHIFY_BACKUP_KEEP={raw!r} is not an integer >= 1 - "
            f"keeping every dated backup",
            file=sys.stderr,
        )
        return None
    return keep


def _prune_dated_backups(out: Path, current: Path, keep: int) -> None:
    """Delete the oldest dated backup folders so at most `keep` remain.

    Only direct children named exactly YYYY-MM-DD (a real calendar date) are
    candidates; every other file and folder in graphify-out is left alone.
    `current` (the backup just taken or confirmed) is never deleted and counts
    toward `keep`, even when a folder dated after it exists. The other folders
    are ordered by name, which for ISO dates is chronological. Failures warn
    and never raise.
    """
    dated: list[Path] = []
    for child in out.iterdir():
        if not child.is_dir() or child.is_symlink() or not _BACKUP_DIR_RE.match(child.name):
            continue
        try:
            date.fromisoformat(child.name)
        except ValueError:
            continue
        dated.append(child)
    dated.sort(key=lambda d: d.name)
    # `current` always stays and takes one of the `keep` slots; the rest go to
    # the newest other folders. Slicing `dated` directly would let a folder
    # dated after today survive beside `current` and exceed the limit.
    others = [d for d in dated if d.name != current.name]
    slots = keep - 1 if len(others) < len(dated) else keep
    excess = others[: max(0, len(others) - slots)]
    removed: list[str] = []
    for old in excess:
        try:
            shutil.rmtree(old)
            removed.append(old.name)
        except OSError as exc:
            print(f"[graphify] warning: could not remove old backup {old.name}/ ({exc})", file=sys.stderr)
    if removed:
        print(
            f"[graphify] GRAPHIFY_BACKUP_KEEP={keep}: removed {len(removed)} older backup(s): "
            f"{', '.join(removed)}"
        )


def backup_if_protected(out_dir: Path) -> "Path | None":
    """Snapshot graph artifacts to a dated subfolder before an overwrite.

    Triggers when graph.json exists AND either:
    - .graphify_semantic_marker is present (graph cost real LLM tokens), or
    - .graphify_labels.json contains at least one non-default community label
      (graph has been curated by a human or skill).

    Returns the backup folder path, or None if no backup was taken.
    Never raises — backup failure prints a warning but never blocks the write.
    Set GRAPHIFY_NO_BACKUP=1 to disable.

    There is one folder per day and, by default, no limit on how many are
    kept. Set GRAPHIFY_BACKUP_KEEP=N to keep only the N most recent dated
    folders: older ones are deleted after a backup succeeds, never after a
    failed or skipped one, and today's folder is always kept.
    """
    if os.environ.get("GRAPHIFY_NO_BACKUP"):
        return None
    out = Path(out_dir)
    if not (out / "graph.json").exists():
        return None

    is_semantic = (out / ".graphify_semantic_marker").exists()
    is_curated = False
    labels_file = out / ".graphify_labels.json"
    if labels_file.exists():
        try:
            labels = json.loads(labels_file.read_text(encoding="utf-8"))
            is_curated = any(v != f"Community {k}" for k, v in labels.items())
        except Exception:
            pass

    if not is_semantic and not is_curated:
        return None

    reason = "+".join(filter(None, ["semantic" if is_semantic else "", "curated" if is_curated else ""]))
    today = date.today().isoformat()
    backup_dir = out / today
    graph_src = out / "graph.json"

    try:
        # Skip re-copying if today's backup already holds every artifact with an
        # identical graph.json. graph.json alone is not proof of completeness: a
        # snapshot missing a sidecar (an earlier copy attempt failed part-way)
        # must fall through and retry the copy instead of reporting itself
        # complete forever (#3769). If content differs, overwrite the backup in
        # place — one folder per day, always the latest pre-overwrite state.
        bak_graph = backup_dir / "graph.json"
        if backup_dir.exists() and bak_graph.exists():
            if (
                all(
                    (backup_dir / name).exists()
                    for name in _BACKUP_ARTIFACTS
                    if (out / name).exists()
                )
                and graph_src.stat().st_size == bak_graph.stat().st_size
            ):
                with graph_src.open("rb") as f_src, bak_graph.open("rb") as f_bak:
                    if (
                        hashlib.file_digest(f_src, "sha256").digest()
                        == hashlib.file_digest(f_bak, "sha256").digest()
                    ):
                        _apply_backup_keep(out, backup_dir)
                        return backup_dir  # identical content, nothing to copy
        backup_dir.mkdir(parents=True, exist_ok=True)
        copied = 0
        failed: list[str] = []
        for name in _BACKUP_ARTIFACTS:
            src = out / name
            if src.exists():
                try:
                    shutil.copy2(src, backup_dir / name)
                    copied += 1
                except Exception:
                    failed.append(name)
        if failed:
            # A partial snapshot reported as a successful backup lets a stale
            # graph.json survive the next overwrite unnoticed (#3769). Best-effort
            # is unchanged: warn, report no backup, do not block the write.
            print(
                f"[graphify] warning: backup incomplete - could not copy "
                f"{', '.join(failed)} -> {backup_dir.name}/ - continuing with overwrite",
                file=sys.stderr,
            )
            return None
        if copied:
            print(f"[graphify] backed up {reason} graph ({copied} files) -> {backup_dir.name}/")
        _apply_backup_keep(out, backup_dir)
        return backup_dir
    except Exception as exc:
        print(f"[graphify] warning: backup failed ({exc}) - continuing with overwrite", file=sys.stderr)
        return None


def _apply_backup_keep(out: Path, current: Path) -> None:
    """Prune per GRAPHIFY_BACKUP_KEEP after a successful backup. Never raises."""
    keep = _backup_keep_limit()
    if keep is None:
        return
    try:
        _prune_dated_backups(out, current, keep)
    except Exception as exc:
        print(f"[graphify] warning: pruning old backups failed ({exc})", file=sys.stderr)

def _obsidian_tag(name: str) -> str:
    r"""Sanitize a community name for use as an Obsidian tag.

    Obsidian tags accept letters from any language plus digits, hyphens,
    underscores and slashes; spaces and most punctuation are not allowed, and a
    tag cannot be digits-only. ``\w`` is Unicode-aware in Python 3, so Hangul,
    CJK, Cyrillic and accented Latin survive instead of being stripped (#2862):
    an ASCII-only filter collapsed every non-Latin community label to
    underscores, so every note in that community carried the same tag.
    """
    text = "" if name is None else str(name)
    tag = re.sub(r"[^\w\-/]", "", text.replace(" ", "_"))
    if not tag.strip("_-/"):
        return "unnamed"          # label was punctuation only
    if tag.isdigit():
        return f"c{tag}"          # Obsidian ignores digits-only tags
    return tag


def _strip_diacritics(text: str | None) -> str:
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    if text.isascii():
        return text
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def _yaml_str(s: str) -> str:
    """Escape a value for safe embedding in a YAML double-quoted scalar (F-009).

    See `graphify.ingest._yaml_str` for the full rationale; duplicated here to
    avoid pulling the URL-fetching `ingest` module into export's dependency
    graph. Handles backslash, double-quote, all line breaks (\\n, \\r,
    U+2028, U+2029), tab, NUL, and other C0/DEL control characters that
    would otherwise let a hostile `source_file` / `community` / etc. break
    out of the YAML scalar and inject sibling keys.
    """
    if s is None:
        return ""
    out: list[str] = []
    for ch in str(s):
        cp = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\0":
            out.append("\\0")
        elif cp == 0x2028:
            out.append("\\L")
        elif cp == 0x2029:
            out.append("\\P")
        elif cp < 0x20 or cp == 0x7F:
            out.append(f"\\x{cp:02x}")
        else:
            out.append(ch)
    return "".join(out)


from graphify.exporters.base import COMMUNITY_COLORS  # noqa: E402,F401

from graphify.exporters.html import to_html  # noqa: E402,F401


# Increment when the persisted graph structure changes incompatibly for consumers.
GRAPH_SCHEMA_VERSION = 1


def _graphify_version() -> str | None:
    """Return the installed graphify version for graph provenance."""
    try:
        from importlib.metadata import version

        return version("graphifyy")
    except Exception:
        return None


# Fallback scores for an edge that carries a confidence tier but no
# confidence_score. The INFERRED default was 0.5, which references/extraction-spec.md
# rules out in as many words — "never omit it, never use 0.5 as a default" — and
# which is not in the discrete INFERRED set {0.55, 0.65, 0.75, 0.85, 0.95} either.
# It is now the bottom of that set: a missing score is an absence of evidence
# about strength, so the honest fallback is the weakest value the rubric allows,
# not a midpoint that reads as a coin flip (#2813). Every AST emission site now
# supplies its own score, so this is a backstop rather than a routine path.
_CONFIDENCE_SCORE_DEFAULTS = {"EXTRACTED": 1.0, "INFERRED": 0.55, "AMBIGUOUS": 0.2}


def attach_hyperedges(G: nx.Graph, hyperedges: list) -> None:
    """Store hyperedges in the graph's metadata dict."""
    existing = G.graph.get("hyperedges", [])
    # Skip id-less persisted entries when seeding the dedup set (#2775): the
    # semantic extractor emits hyperedges with no `id` and build.py persists them
    # verbatim, so a prior graph.json can contain id-less hyperedges. A hard
    # `h["id"]` here raised `KeyError: 'id'` on every incremental re-extract,
    # symmetric with the `.get("id")` guard the loop below already applies to the
    # incoming set.
    seen_ids = {h["id"] for h in existing if h.get("id")}
    for h in hyperedges:
        if h.get("id") and h["id"] not in seen_ids:
            existing.append(h)
            seen_ids.add(h["id"])
    G.graph["hyperedges"] = existing


def _git_head(cwd: "str | Path | None" = None) -> str | None:
    """Return git HEAD for the repo containing ``cwd``, or None outside a repo.

    ``cwd`` selects the repository to ask, exactly as in watch._git_head
    (#2316). Without it the command inherits the caller's working directory,
    which stamps the *invoking* repo's commit when the graph being written
    describes a different repo — provenance must come from the repo the graph
    describes, so callers pass the graph's own location.
    """
    import subprocess as _sp
    try:
        r = _sp.run(
            ["git", "rev-parse", "HEAD"], stdin=_sp.DEVNULL,
            capture_output=True, text=True, timeout=3,
            cwd=str(cwd) if cwd is not None else None,
        )
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


# Sentinel: an existing graph.json is present and non-empty but cannot be parsed
# into a node count (corrupt, mid-write, or structurally wrong). The caller must
# fail CLOSED on this — the same way to_json's #479 guard refuses to overwrite
# such a file — because we cannot prove the new graph isn't a silent shrink.
MALFORMED_GRAPH = object()


def _load_existing_graph_nodes(path: "str | Path"):
    """The raw ``nodes`` list of an existing graph.json, or a sentinel.

    Returns:
      - a ``list`` of node dicts when the file parses;
      - ``None`` when there is verifiably nothing to protect — absent, empty, or
        over the size cap (matching how :func:`to_json` lets the new graph
        replace an empty/oversized file);
      - :data:`MALFORMED_GRAPH` when the file is present and non-empty but
        unparseable — the caller must treat this as fail-closed (refuse to
        overwrite), mirroring to_json's #479 handling of a corrupt/mid-write file.

    Shared loading logic for :func:`existing_graph_node_count` and
    :func:`existing_graph_node_counts_by_source`, which differ only in how
    they summarize this same list.
    """
    p = Path(path)
    if not p.exists():
        return None
    from graphify.security import check_graph_file_size_cap
    try:
        check_graph_file_size_cap(p)
    except Exception:
        # Oversized: reading it to compare would be the DoS the cap guards against.
        return None
    try:
        raw = p.read_text(encoding="utf-8")
    except Exception:
        # Present but unreadable: fail closed if it has bytes, else nothing to lose.
        try:
            return MALFORMED_GRAPH if p.stat().st_size > 0 else None
        except Exception:
            return None
    if not raw.strip():
        return None
    try:
        data = json.loads(raw)
    except Exception:
        return MALFORMED_GRAPH
    nodes = data.get("nodes") if isinstance(data, dict) else None
    return nodes if isinstance(nodes, list) else MALFORMED_GRAPH


def existing_graph_node_count(path: "str | Path"):
    """Node count of an existing graph.json.

    Returns an ``int``, ``None``, or :data:`MALFORMED_GRAPH` — see
    :func:`_load_existing_graph_nodes` for what each means.

    The raw ``--no-cluster`` write path uses this to apply the same #479 shrink
    guard that :func:`to_json` applies inline for the clustered path.
    """
    nodes = _load_existing_graph_nodes(path)
    if not isinstance(nodes, list):
        return nodes
    return len(nodes)


def existing_graph_node_counts_by_source(path: "str | Path"):
    """Per-``source_file`` node counts of an existing graph.json.

    Returns a ``dict`` mapping ``source_file`` to its node count, or ``None``/
    :data:`MALFORMED_GRAPH` under the same conditions as
    :func:`existing_graph_node_count` — see :func:`_load_existing_graph_nodes`.

    Used to tell whether a failed AST source ever had anything the #479
    shrink guard would need to protect (#5245): a source with zero saved
    nodes here has nothing to lose, so its permanent failure alone should not
    arm the guard against an otherwise complete, unrelated run.
    """
    nodes = _load_existing_graph_nodes(path)
    if not isinstance(nodes, list):
        return nodes
    counts: dict[str, int] = {}
    for n in nodes:
        if isinstance(n, dict):
            sf = n.get("source_file") or ""
            counts[sf] = counts.get(sf, 0) + 1
    return counts


def _sanitize_non_finite_json(value: object) -> object:
    """Replace non-finite floats (NaN/Inf/-Inf) with None so JSON output is RFC 8259 valid."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, list):
        out = None
        for idx, item in enumerate(value):
            cleaned = _sanitize_non_finite_json(item)
            if cleaned is not item:
                if out is None:
                    out = list(value[:idx])
                out.append(cleaned)
            elif out is not None:
                out.append(item)
        return out if out is not None else value
    if isinstance(value, dict):
        out = None
        for k, v in value.items():
            cleaned = _sanitize_non_finite_json(v)
            if cleaned is not v:
                if out is None:
                    out = dict(value)
                out[k] = cleaned
        return out if out is not None else value
    return value


_JSON_SORT_ENCODER = json.JSONEncoder(
    ensure_ascii=False,
    sort_keys=True,
    separators=(",", ":"),
)


def to_json(G: nx.Graph, communities: dict[int, list[str]], output_path: str, *, force: bool = False, built_at_commit: str | None = None, community_labels: dict[int, str] | None = None, original_links: "list[dict] | None" = None) -> bool:
    # Drop #3774 accounting before any write. Extract pops these first; every
    # other caller of to_json (the documented build_merge persist path) does not.
    from graphify.build import take_dedup_remap, take_shrink_accounting
    # The guard below reads it; it is removed here so node_link_data cannot
    # write it into graph.json (#4940).
    dedup_remap = take_dedup_remap(G)
    take_shrink_accounting(G)
    # Sources build_merge replaced or pruned this run: their old semantic ids
    # are not lost. Popped so it is never written into graph.json.
    replaced_sources = set(G.graph.pop("_replaced_sources", None) or ())
    # Safety check: refuse to silently shrink an existing graph (#479)
    existing_path = Path(output_path)
    _prev_hyperedges = None
    _prev_hyperedges_loaded = False
    if not force and existing_path.exists():
        from graphify.security import check_graph_file_size_cap
        try:
            check_graph_file_size_cap(existing_path)
        except Exception:
            # Existing graph.json trips the size cap; reading it to compare would
            # be the very DoS the cap guards against. Can't verify — let the new
            # graph replace the oversized file.
            oversized = True
            _prev_hyperedges_loaded = True
        else:
            oversized = False
        if not oversized:
            try:
                raw = existing_path.read_text(encoding="utf-8")
            except Exception:
                raw = ""
            if not raw.strip():
                # Empty/whitespace existing file (e.g. a freshly touched path):
                # no nodes to lose, so any new graph is a growth — proceed.
                existing_n = 0
                existing_nodes = []
                _prev_hyperedges_loaded = True
            else:
                try:
                    existing_data = json.loads(raw)
                    del raw
                    if not isinstance(existing_data, dict):
                        raise TypeError(
                            f"expected JSON object, got {type(existing_data).__name__}"
                        )
                    _prev_hyperedges = existing_data.get("hyperedges")
                    existing_nodes = existing_data.get("nodes", [])
                    _prev_hyperedges_loaded = True
                    # Only the node list and hyperedges flag are needed; let the links go now.
                    del existing_data
                    if not isinstance(existing_nodes, list):
                        existing_nodes = []
                    existing_n = len(existing_nodes)
                except Exception as exc:
                    # Non-empty but unparseable existing graph (corrupt or a
                    # mid-write): we cannot verify the new graph is not a silent
                    # shrink. Fail SAFE — refuse rather than overwrite. A
                    # fail-OPEN here (the prior behavior) is the silent data-loss
                    # path #479 exists to prevent: a transiently unreadable
                    # graph.json would let a partial rebuild clobber a good one.
                    import sys as _sys
                    print(
                        f"[graphify] WARNING: existing {existing_path} could not be "
                        f"read to verify the new graph is not smaller ({exc}). "
                        f"Refusing to overwrite; pass force=True to override.",
                        file=_sys.stderr,
                    )
                    return False
            new_n = G.number_of_nodes()
            from graphify.build import _dedup_shrink_allowance, _lost_saved_semantic_nodes
            new_node_list = [
                {"id": node_id, **{key: value for key, value in attrs.items() if key != "id"}}
                for node_id, attrs in G.nodes(data=True)
            ]
            folded: dict[str, str] = {}
            missing = _lost_saved_semantic_nodes(
                existing_nodes, new_node_list, replaced_sources, folded, dedup_remap=dedup_remap,
            )
            if missing:
                import sys as _sys
                ids = ", ".join(str(node.get("id")) for node in missing)
                print(
                    "[graphify] WARNING: Refusing to overwrite — saved semantic "
                    f"node(s) are missing from the new graph: {ids}.",
                    file=_sys.stderr,
                )
                return False
            # A saved semantic node merged into an AST twin that was already
            # saved is one node, not two; a reload-and-recluster folds it (#4389).
            # A twin new to this run does not offset some other node's loss.
            existing_ids = {n.get("id") for n in existing_nodes if isinstance(n, dict)}
            merged = sum(twin in existing_ids for twin in folded.values())
            # Ids entity dedup folded into a survivor are not lost either (#4940).
            if dedup_remap:
                merged += _dedup_shrink_allowance(
                    existing_ids, set(G.nodes), dedup_remap,
                )
            if new_n < existing_n - merged:
                import sys as _sys
                print(
                    f"[graphify] WARNING: new graph has {new_n} nodes but existing "
                    f"graph.json has {existing_n} (net -{existing_n - new_n}). "
                    f"Refusing to overwrite. Possible causes: missing chunk files from "
                    f"a previous session, or fuzzy dedup collapsed same-named symbols "
                    f"across files during an --update on an already-current graph. "
                    f"Run a full rebuild (/graphify .) to be safe, or pass force=True "
                    f"only if you have verified the reduction is legitimate.",
                    file=_sys.stderr,
                )
                return False
            # The guard passed; free its copies of both graphs before export.
            del existing_nodes, new_node_list, existing_ids

    node_community = _node_community_map(communities)
    _labels: dict[int, str] = {int(k): v for k, v in (community_labels or {}).items()}
    try:
        data = json_graph.node_link_data(G, edges="links")
    except TypeError:
        data = json_graph.node_link_data(G)

    _json_sort_key = _JSON_SORT_ENCODER.encode

    for node in data["nodes"]:
        cid = node_community.get(node["id"])
        node["community"] = cid
        if cid is not None and _labels:
            node["community_name"] = _labels.get(cid, f"Community {cid}")
        node["norm_label"] = _strip_diacritics(node.get("label", "")).lower()
    if original_links is not None:
        # A simple Graph keeps one edge per node pair, so re-deriving the link
        # list from G after a reload-and-recluster (cluster-only/label) would
        # silently drop a second edge on a pair that stayed connected by
        # another (e.g. an `imports` and a `calls` edge between the same two
        # nodes, #3999). Community is purely a node attribute, so clustering
        # never needs to add or remove an edge; write back every original
        # link verbatim instead, dropping only one whose endpoint no longer
        # exists in G. This also sidesteps any endpoint-order canonicalization
        # undirected storage would otherwise apply when deriving from G.
        #
        # The endpoint-existence filter below assumes original_links carry the
        # SAME ids as G's post-load nodes. That holds because build_from_json
        # rewrites a legacy node id to its canonical stem (_semantic_id_remap /
        # _doc_twin_remap) IN PLACE on the shared link dicts the caller then
        # passes here, so a remapped endpoint already matches node_ids rather
        # than being silently dropped (regression-tested in test_cli_export.py:
        # test_cluster_only_preserves_parallel_edges_across_an_id_remap).
        node_ids = {n["id"] for n in data["nodes"]}
        data["links"] = [
            dict(link) for link in original_links
            if isinstance(link, dict)
            and link.get("source") in node_ids and link.get("target") in node_ids
        ]
        # The flag above was derived from the in-memory simple graph, but the
        # restored links may hold parallel edges (#3999); keep the serialized
        # metadata consistent with the links or readers collapse them (#4500).
        if has_parallel_links(data["links"], directed=bool(data.get("directed", True))):
            data["multigraph"] = True
    for link in data["links"]:
        if "confidence_score" not in link:
            conf = link.get("confidence", "EXTRACTED")
            link["confidence_score"] = _CONFIDENCE_SCORE_DEFAULTS.get(conf, 1.0)
        # Restore original edge direction. Undirected NetworkX storage may
        # canonicalize endpoint order, flipping `calls` and other directional
        # edges in graph.json. The build path stashes the true endpoints in
        # _src/_tgt for exactly this purpose (#563).
        true_src = link.pop("_src", None)
        true_tgt = link.pop("_tgt", None)
        if true_src is not None and true_tgt is not None:
            link["source"] = true_src
            link["target"] = true_tgt
    # Canonicalize the key order WITHIN each node/link dict. node_link_data always
    # appends the node key (`id`) at the end, so a node whose `id` was an inline
    # attribute on a cold build (position varies) lands last after a read-rebuild
    # (build_from_json consumes `id` as the pure node key). The values are
    # identical either way, but the field order churns, so a byte-diff of two
    # equivalent graph.json files is noisy and any position-sensitive consumer
    # sees a spurious change on every round-trip. Emit a stable order — the
    # identity keys first, then the remaining keys sorted — so the serialized
    # form is invariant regardless of how the attribute was stored in memory.
    def _canonical(item: dict, lead: tuple[str, ...]) -> dict:
        leading = [k for k in lead if k in item]
        rest = sorted(k for k in item if k not in leading)
        return {k: item[k] for k in (*leading, *rest)}

    def _canonicalize_in_place(items: list, lead: tuple[str, ...]) -> None:
        # Replace each dict in place so the old one is freed at once, instead
        # of holding two full copies of the node/link lists.
        for i, item in enumerate(items):
            items[i] = _canonical(item, lead)

    _canonicalize_in_place(data["nodes"], ("id", "label"))
    _canonicalize_in_place(data["links"], ("source", "target", "relation"))
    data["nodes"] = _sanitize_non_finite_json(data["nodes"])
    data["links"] = _sanitize_non_finite_json(data["links"])
    data["nodes"] = _sorted_by_json_key(data["nodes"], _json_sort_key)
    data["links"] = _sorted_by_json_key(data["links"], _json_sort_key)
    if "hyperedges" not in getattr(G, "graph", {}):
        # Hardening (#2485): a graph with NO hyperedges key at all was built by
        # a path that never engaged hyperedge metadata — distinct from an
        # intentional empty set ([], which build_from_json now stores
        # explicitly after a full-wipeout revalidation). If the file on disk
        # already holds a non-empty set, emptying it without a trace is silent
        # data loss; warn loudly so the wipeout is attributable. We still write
        # the graph's truth rather than preserving the stale set — resurrecting
        # hyperedges whose members may no longer exist would reintroduce the
        # dangling-member shape #1916 removed.
        if not _prev_hyperedges_loaded:
            _prev_hyperedges = None
            try:
                if existing_path.exists():
                    from graphify.security import check_graph_file_size_cap
                    check_graph_file_size_cap(existing_path)
                    _prev = json.loads(existing_path.read_text(encoding="utf-8"))
                    if isinstance(_prev, dict):
                        _prev_hyperedges = _prev.get("hyperedges")
                    # Only the hyperedges are read; do not hold the whole parse.
                    del _prev
            except Exception:
                _prev_hyperedges = None
        if _prev_hyperedges:
            print(
                f"[graphify] WARNING: graph carries no hyperedge metadata but "
                f"{existing_path} already holds {len(_prev_hyperedges)} "
                f"hyperedge(s); writing an empty set. Rebuild from the original "
                f"extraction if this is unexpected.",
                file=sys.stderr,
            )
    raw_hyperedges = _sanitize_non_finite_json(getattr(G, "graph", {}).get("hyperedges", []))
    hyperedges = sorted(raw_hyperedges, key=_json_sort_key) if isinstance(raw_hyperedges, list) else []
    if isinstance(data.get("graph"), dict) and "hyperedges" in data["graph"]:
        data["graph"]["hyperedges"] = hyperedges
    data["hyperedges"] = hyperedges
    graph_metadata = data.setdefault("graph", {})
    if isinstance(graph_metadata, dict):
        graph_metadata = _sanitize_non_finite_json(graph_metadata)
        data["graph"] = graph_metadata
    graph_metadata["schema_version"] = GRAPH_SCHEMA_VERSION
    graphify_version = _graphify_version()
    if graphify_version is not None:
        graph_metadata["graphify_version"] = graphify_version
    # Fallback provenance comes from the repo the graph is being written INTO
    # (output_path lives in <target>/graphify-out/), never the shell's cwd —
    # the same cwd-anchoring mistake #2316 fixed for `update`.
    commit = built_at_commit if built_at_commit is not None else _git_head(Path(output_path).resolve().parent)
    if commit:
        data["built_at_commit"] = commit
    # Atomic write, but with the two big item lists serialised one item at a time
    # by the C one-shot encoder: json.dump() streams through the pure-Python
    # _make_iterencode (it is not a one-shot encode), which is ~2x slower per byte
    # and is the single largest cost of this phase on a 367 MB graph. The bytes are
    # identical — same encoder settings, same insertion order, same item objects.
    _write_graph_json_atomic(output_path, data)
    return True


def _sorted_by_json_key(items: list[dict], key) -> list[dict]:
    """``items.sort(key=key)`` without keeping a second full copy.

    The key list is what the sort needs anyway; reordering by index keeps the
    peak at one key list plus one index list instead of a tuple per item.
    """
    keys = [key(item) for item in items]
    order = sorted(range(len(keys)), key=keys.__getitem__)
    return [items[i] for i in order]


# Items per write() call when streaming a graph's node/link arrays. Small enough
# that the transient JSON text stays a few MB on a 367 MB graph.
_JSON_WRITE_CHUNK = 2048


def _write_graph_json_atomic(output_path: str, data: dict) -> None:
    """Byte-identical replacement for ``write_json_atomic(..., compact=True)``.

    ``json.dump(obj, f, separators=(",", ":"))`` cannot use the C encoder (the
    one-shot path is only taken by ``dumps``/``encode``), so a large graph pays
    the pure-Python iterator for every node and edge. Here the two item lists are
    written with ``json.dumps`` per item, which is the same encoders
    (``encode_basestring_ascii`` for ``ensure_ascii=True``), the same separators
    and the same insertion order, so the file's bytes are unchanged.
    """
    from graphify.paths import _atomic_replace

    def _dump_item(item: dict) -> str:
        return json.dumps(item, ensure_ascii=True, separators=(",", ":"))

    def _write_items(f, items: list[dict]) -> None:
        f.write("[")
        first = True
        chunk: list[str] = []
        for item in items:
            chunk.append(_dump_item(item))
            if len(chunk) >= _JSON_WRITE_CHUNK:
                text = ",".join(chunk)
                f.write(text if first else "," + text)
                first = False
                chunk.clear()
        if chunk:
            text = ",".join(chunk)
            f.write(text if first else "," + text)
        f.write("]")

    def _write(f) -> None:
        f.write("{")
        first = True
        for key, value in data.items():
            if not first:
                f.write(",")
            first = False
            f.write(json.dumps(key, ensure_ascii=True))
            f.write(":")
            if key == "nodes" and isinstance(value, list):
                _write_items(f, value)
            elif key == "links" and isinstance(value, list):
                _write_items(f, value)
            else:
                f.write(json.dumps(value, ensure_ascii=True, separators=(",", ":")))
        f.write("}")

    _atomic_replace(output_path, _write)


def prune_dangling_edges(graph_data: dict) -> tuple[dict, int]:
    """Remove edges whose source or target node is not in the node set.

    Returns the cleaned graph_data dict and the number of pruned edges.
    """
    node_ids = {n["id"] for n in graph_data["nodes"]}
    links_key = "links" if "links" in graph_data else "edges"
    before = len(graph_data[links_key])
    graph_data[links_key] = [
        e for e in graph_data[links_key]
        if e["source"] in node_ids and e["target"] in node_ids
    ]
    return graph_data, before - len(graph_data[links_key])


_CYPHER_CTRL_RE = re.compile(r"[\x00-\x08\x0a-\x1f]")


def _cypher_escape(s: object) -> str:
    """Escape a string for safe embedding in a Cypher single-quoted literal.

    Handles all characters that could prematurely terminate the literal or
    inject control sequences:
      - `\\` and `'` (literal terminators)
      - newlines/CRs (would break the per-line statement framing)
      - NUL/control bytes (defensive — Neo4j errors on raw NULs)

    Also strips any leading/trailing whitespace that would let an attacker
    break the `;`-terminated statement boundary used by `cypher-shell`.
    Closing `}` and `)` are NOT special inside a single-quoted Cypher string,
    so escaping the quote and backslash correctly is sufficient (a `}` inside
    a properly-closed `'...'` literal is just a character) — but we previously
    missed `\\n` / `\\r` which DO let a payload break out of the statement
    line and inject a fresh MATCH/DELETE on the following line. See F-008.
    """
    if s is None:
        return ""
    if not isinstance(s, str):
        s = str(s)
    # Coerce first (#5588), then the ASCII fast-path (#5559).
    if not s or (s.isascii() and s.isprintable() and "\\" not in s and "'" not in s):
        return s
    # Drop NUL and C0 control chars except tab, then escape backslashes/quotes.
    s = _CYPHER_CTRL_RE.sub("", s)
    return s.replace("\\", "\\\\").replace("'", "\\'")


# Restrict identifier-position values (labels and relationship types are NOT
# quoted in Cypher and so cannot be safely escaped — they must be allowlisted).
_CYPHER_IDENT_RE = re.compile(r"[^A-Za-z0-9_]")


def _cypher_label(raw: str, fallback: str) -> str:
    """Sanitise a value used in identifier position (node label / rel type).

    Cypher does not provide a way to escape `:Foo` label syntax, so we must
    strip everything except `[A-Za-z0-9_]` and require the result to start
    with a letter; otherwise we fall back to a safe constant.
    """
    cleaned = _CYPHER_IDENT_RE.sub("", raw or "")
    if not cleaned or not cleaned[0].isalpha():
        return fallback
    return cleaned


def _cypher_provenance(variable: str, data: dict, fields: tuple[str, ...]) -> list[str]:
    return [
        f"{variable}.{field} = '{_cypher_escape(value)}'"
        for field in fields
        if isinstance(value := data.get(field), str)
    ]


def to_cypher(G: nx.Graph, output_path: str) -> None:
    lines = ["// Neo4j Cypher import - generated by /graphify", ""]
    for node_id, data in G.nodes(data=True):
        raw_label = data.get("label")
        label = _cypher_escape(node_id if raw_label is None or raw_label == "" else raw_label)
        node_id_esc = _cypher_escape(node_id)
        ftype = _cypher_label(
            str(data.get("file_type") or "unknown").capitalize(),
            "Entity",
        )
        properties = [f"n.label = '{label}'"]
        properties.extend(_cypher_provenance("n", data, ("source_file", "source_location")))
        lines.append(f"MERGE (n:{ftype} {{id: '{node_id_esc}'}}) SET {', '.join(properties)};")
    lines.append("")
    parallel_counts: Counter[tuple[str, str, str]] = Counter()
    for u, v, data in G.edges(data=True):
        raw_src = data.get("_src")
        raw_tgt = data.get("_tgt")
        if raw_src is not None and raw_src != "":
            u = raw_src
        if raw_tgt is not None and raw_tgt != "":
            v = raw_tgt
        rel = _cypher_label(
            str(data.get("relation") or "RELATES_TO").upper(),
            "RELATES_TO",
        )
        conf = _cypher_escape(data.get("confidence") or "EXTRACTED")
        u_esc = _cypher_escape(u)
        v_esc = _cypher_escape(v)
        identity = f"confidence: '{conf}'"
        if G.is_multigraph():
            # An ordinal distinguishes even identical parallel records. The
            # same ordered graph exports the same merge patterns on replay.
            pair = (u_esc, v_esc, rel)
            identity += f", graphify_parallel_index: {parallel_counts[pair]}"
            parallel_counts[pair] += 1
        provenance = _cypher_provenance("r", data, ("source_file", "source_location", "context"))
        alias = "r" if provenance else ""
        suffix = f" SET {', '.join(provenance)}" if provenance else ""
        lines.append(
            f"MATCH (a {{id: '{u_esc}'}}), (b {{id: '{v_esc}'}}) "
            f"MERGE (a)-[{alias}:{rel} {{{identity}}}]->(b){suffix};"
        )
    write_text_atomic(output_path, "\n".join(lines) + "\n")


# Keep backward-compatible alias - skill.md calls generate_html
generate_html = to_html


# Characters XML 1.0 cannot carry: the C0 controls except tab, LF and CR.
_XML_ILLEGAL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _strip_xml_illegal(s: str) -> str:
    """Drop characters XML 1.0 cannot represent, leaving tab/LF/CR intact.

    ``nx.write_graphml`` raises ``ValueError("All strings must be XML
    compatible: Unicode or ASCII, no NULL bytes or control characters")`` on any
    of them and aborts the whole export over a single label. Labels arrive
    unfiltered from the corpus, so this is ordinary content rather than hostile
    input: an ANSI escape in a markdown heading pasted from a terminal capture,
    or the form feed some Python/Emacs sources use as a section separator
    (#2897).
    """
    if not s or (s.isascii() and s.isprintable()):
        return s
    return _XML_ILLEGAL_RE.sub("", s)


# C0 controls and DEL, folded to a space when building a filename stem. Windows
# rejects them in a path outright with OSError EINVAL, so one of them in a label
# aborted a whole Obsidian vault export; POSIX would accept the name but leave a
# note nothing can comfortably open (#2897).
_CONTROL_TO_SPACE_RE = re.compile("[\x00-\x1f\x7f]")


def _cap_filename(s: str, limit: int = 200) -> str:
    """Cap a filename stem to ``limit`` UTF-8 bytes so it stays under the 255-byte
    filesystem limit even after the ``.md`` extension and dedup suffix are added
    (#1094). The cap is on BYTES, not chars, because a label of multibyte
    characters (CJK, accented) can exceed 255 bytes well under 255 chars. When
    truncation happens, an 8-char hash of the full label is appended so two
    distinct labels sharing a long prefix produce distinct, deterministic
    filenames instead of colliding."""
    b = s.encode("utf-8")
    if len(b) <= limit:
        return s
    digest = hashlib.sha1(s.encode("utf-8")).hexdigest()[:8]  # nosec - not security
    if limit <= 9:
        # No room for "_" + digest (a filesystem with a tiny NAME_MAX): keep what
        # fits, or the start of the digest when not even one character does.
        return b[:limit].decode("utf-8", "ignore") or digest[:limit]
    keep = limit - 9  # "_" + 8 hex chars
    truncated = b[:keep].decode("utf-8", "ignore")  # "ignore" drops a split trailing char
    return f"{truncated}_{digest}"


# A frontmatter tag entry in graphify's own namespace, e.g. "  - graphify/document".
_GRAPHIFY_TAG_RE = re.compile(r"^\s*-\s+graphify/\S")

# Frontmatter sits at the very top of a note; reading this much is enough to see
# the whole block without pulling a large note into memory.
_NOTE_FRONTMATTER_PROBE_BYTES = 4096

# Community notes carry no frontmatter; graphify identifies its own by the
# Dataview query it writes into every one of them.
_COMMUNITY_QUERY_MARKER = "FROM #community/"


def _is_graphify_note(path: Path) -> bool:
    """Whether a vault note carries graphify's own frontmatter signature.

    Every note graphify writes opens with a YAML frontmatter block tagging it in
    the ``graphify/`` namespace::

        ---
        source_file: "d0.md"
        tags:
          - graphify/document
          - graphify/EXTRACTED
        ---

    Only that block is inspected, and only a tag entry inside it counts — a
    user's note that merely mentions graphify in its prose is not adopted.

    Community overview notes are recognised separately: they carry no
    frontmatter at all, so they are identified by graphify's own filename prefix
    together with the Dataview query it writes into the body. Requiring both
    keeps a user's own ``_COMMUNITY_*.md`` from being adopted on the name alone.
    """
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            head = fh.read(_NOTE_FRONTMATTER_PROBE_BYTES)
    except OSError:
        return False
    if path.name.startswith(_COMMUNITY_PREFIX) and _COMMUNITY_QUERY_MARKER in head:
        return True
    if not head.startswith("---"):
        return False
    for line in head.splitlines()[1:]:
        if line.strip() == "---":
            return False  # frontmatter closed without a graphify tag
        if _GRAPHIFY_TAG_RE.match(line):
            return True
    return False


def _adopt_pre_manifest_notes(out: Path) -> set[str]:
    """Names of notes in *out* that graphify itself wrote before manifests existed.

    Deliberately limited to top-level ``*.md``: those are the only files graphify
    can identify as its own from their content. ``.obsidian/graph.json`` is NOT
    adopted — graphify writes one, but so does Obsidian, and with no manifest
    there is no way to tell whose it is. Leaving it unowned keeps the
    conservative behaviour for the one file where guessing wrong would cost the
    user their own vault configuration.
    """
    try:
        candidates = sorted(out.glob("*.md"))
    except OSError:
        return set()
    return {p.name for p in candidates if _is_graphify_note(p)}


_OBSIDIAN_UNSAFE_RE = re.compile(r'[\\/*?:"<>|#^[\]]')
_OBSIDIAN_MD_EXT_RE = re.compile(r"\.(md|mdx|qmd|markdown)$", flags=re.IGNORECASE)
_OBSIDIAN_WORD_RE = re.compile(r"\w", flags=re.UNICODE)


def _obsidian_safe_stem(label: str, limit: int = 200) -> str:
    """Filename stem for an Obsidian note / canvas card from a node label.

    Strips filesystem-unsafe characters, a trailing ``.md``-family extension
    (so ``CLAUDE.md`` does not become ``CLAUDE.md.md``), and a leading ``.`` —
    Obsidian hides every note whose name starts with a dot, so ``.env.md``
    would be written but invisible in the UI (#2205). The ``dot-`` prefix keeps
    the name recognizable; H1 / frontmatter still carry the true label.
    """
    cleaned = _OBSIDIAN_UNSAFE_RE.sub(
        "",
        # CR/LF were already folded to spaces here; every other C0 control now
        # goes the same way. They are not merely awkward in a filename — Windows
        # rejects them outright, so a single one aborted the whole vault export
        # rather than spoiling one note (#2897).
        _CONTROL_TO_SPACE_RE.sub(" ", str(label or "")),
    ).strip()
    cleaned = _OBSIDIAN_MD_EXT_RE.sub("", cleaned)
    # Obsidian treats a leading-dot filename as a hidden file (#2205). Only
    # prefix when something nameable remains after the dots: an all-dots label
    # like "..." would otherwise become the meaningless stem "dot-" instead of
    # falling through to the "unnamed" guard below (#1409).
    if cleaned.startswith(".") and _OBSIDIAN_WORD_RE.search(cleaned.lstrip(".")):
        cleaned = "dot-" + cleaned.lstrip(".")
    # A stem of only punctuation (e.g. "@", "*", "#") survives the unsafe-char
    # strip above but is empty once a downstream tool re-slugs on word chars
    # (e.g. qmd's handelize() reduces "@" -> "" and raises, aborting the whole
    # `qmd update`). Require at least one word char; else fall back so we never
    # emit a "@.md"-style filename. (#1409)
    if not _OBSIDIAN_WORD_RE.search(cleaned):
        return "unnamed"
    return _cap_filename(cleaned, limit)


# Room _dedup_node_filenames / the community loop need for a collision suffix
# ("_1" … "_9999") appended AFTER the stem was capped. The suffix is technically
# unbounded, but 5 chars ("_" + 4 digits) covers ~10k identical stems, far past
# anything real; sizing it to 3 digits let a 1000th collision overrun MAX_PATH.
_DEDUP_SUFFIX_RESERVE = 5

# Prefix the community overview notes carry ("_COMMUNITY_Backend.md").
_COMMUNITY_PREFIX = "_COMMUNITY_"


def _dedup_node_filenames(G: nx.Graph, safe_name) -> dict[str, str]:
    """Map each node_id to a unique note filename, appending a numeric suffix on
    collision. The collision set is keyed on the lowercased name so two labels
    differing only by case (e.g. "References" vs "references") still get distinct
    filenames - on case-insensitive filesystems (macOS/APFS, Windows/NTFS) they
    would otherwise resolve to one path and silently overwrite each other on disk.
    The suffixed candidate is itself re-checked, so a generated "base_1" never
    silently overwrites a node whose literal label is already "base_1"."""
    node_filenames: dict[str, str] = {}
    used: set[str] = set()
    for node_id, data in G.nodes(data=True):
        base = safe_name(data.get("label") or node_id)
        candidate = base
        n = 1
        while candidate.lower() in used:
            candidate = f"{base}_{n}"
            n += 1
        used.add(candidate.lower())
        node_filenames[node_id] = candidate
    return node_filenames


def to_obsidian(
    G: nx.Graph,
    communities: dict[int, list[str]],
    output_dir: str,
    community_labels: dict[int, str] | None = None,
    cohesion: dict[int, float] | None = None,
) -> int:
    """Export graph as an Obsidian vault - one .md file per node with [[wikilinks]],
    plus one _COMMUNITY_name.md overview note per community (sorted to top by underscore prefix).

    Open the output directory as a vault in Obsidian to get an interactive
    graph view with community colors and full-text search over node metadata.

    Returns the number of node notes + community notes written.
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    # #1506: when the export target is an existing Obsidian vault (a user pointed
    # --obsidian-dir at one), we must not clobber the user's own notes or their
    # .obsidian/ config. Track the files graphify owns in a manifest; a pre-existing
    # file NOT in the manifest is the user's and is never overwritten.
    _manifest_path = out / ".graphify_obsidian_manifest.json"
    try:
        _owned: set[str] = set(json.loads(_manifest_path.read_text(encoding="utf-8")).get("files", []))
        _manifest_existed = True
    except (OSError, ValueError):
        _owned = set()
        _manifest_existed = False
    if not _manifest_existed:
        # A vault written before the manifest existed has no record of what
        # graphify owns, so every note it wrote last time reads as the user's and
        # is skipped. The re-export then writes fresh notes BESIDE the stale ones
        # and the vault carries two generations, with a warning claiming graphify
        # "did not create" files it did (#2863). Adopt the notes that carry
        # graphify's own frontmatter, once, so the manifest starts out honest.
        _owned |= _adopt_pre_manifest_notes(out)
    _written: list[str] = []
    _skipped: list[str] = []

    def _owned_write(rel_name: str, content: str) -> bool:
        """Write a graphify-owned file, refusing to overwrite a pre-existing file
        graphify didn't create. Returns True if the note is owned/current (whether
        or not it was physically written).

        The disk write is skipped when the content is byte-identical to what is
        already there (#3060) — an export re-runs on every graph.json change, and
        rewriting an unchanged note churns disk and fires inotify / re-index /
        sync for nothing. The note is still recorded in ``_written`` so it stays
        owned and is neither pruned as stale nor dropped from the manifest."""
        target = out / rel_name
        if target.exists() and rel_name not in _owned:
            _skipped.append(rel_name)
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic_if_changed(target, content)
        _written.append(rel_name)
        return True

    node_community = _node_community_map(communities)

    # Cap stems against THIS vault's path, not just NAME_MAX: on Windows the
    # 200-byte default plus an ordinary vault directory overruns MAX_PATH and
    # every note write raises FileNotFoundError (#2655). On POSIX it only
    # tightens where the vault's filesystem has a NAME_MAX below 255 (#2109).
    _stem_limit = stem_filename_budget(out, reserve=_DEDUP_SUFFIX_RESERVE)

    # Map node_id → safe filename so wikilinks stay consistent.
    # Deduplicate: if two nodes produce the same filename, append a numeric suffix.
    node_filename = _dedup_node_filenames(
        G, lambda label: _obsidian_safe_stem(label, _stem_limit)
    )

    # Helper: compute dominant confidence for a node across all its edges
    def _dominant_confidence(node_id: str) -> str:
        confs = Counter(
            edata.get("confidence") or "EXTRACTED"
            for _, _, edata in G.edges(node_id, data=True)
        )
        if isinstance(G, nx.DiGraph):
            # Outgoing edges already include this node's self-loops.
            confs.update(
                edata.get("confidence") or "EXTRACTED"
                for source, _, edata in G.in_edges(node_id, data=True)
                if source != node_id
            )
        if not confs:
            return "EXTRACTED"
        return confs.most_common(1)[0][0]

    # Map file_type → graphify tag
    _FTYPE_TAG = {
        "code": "graphify/code",
        "document": "graphify/document",
        "paper": "graphify/paper",
        "image": "graphify/image",
    }

    # Write one .md file per node
    node_notes_written = 0
    for node_id, data in G.nodes(data=True):
        label = data.get("label") or node_id
        cid = node_community.get(node_id)
        community_name = (
            community_labels.get(cid, f"Community {cid}")
            if community_labels and cid is not None
            else f"Community {cid}"
        )

        # Build tags for this node
        ftype = data.get("file_type", "")
        ftype_tag = _FTYPE_TAG.get(ftype, f"graphify/{_obsidian_tag(ftype)}" if ftype else "graphify/document")
        dom_conf = _dominant_confidence(node_id)
        conf_tag = f"graphify/{_obsidian_tag(dom_conf)}"
        comm_tag = f"community/{_obsidian_tag(community_name)}"
        node_tags = [ftype_tag, conf_tag, comm_tag]

        lines: list[str] = []

        # YAML frontmatter - readable in Obsidian's properties panel.
        # All scalars pass through _yaml_str so a hostile source_file or
        # community label cannot break out and inject sibling keys (F-009).
        lines += [
            "---",
            f'source_file: "{_yaml_str(data.get("source_file", ""))}"',
            f'type: "{_yaml_str(ftype)}"',
            f'community: "{_yaml_str(community_name)}"',
        ]
        if data.get("source_location"):
            lines.append(f'location: "{_yaml_str(str(data["source_location"]))}"')
        # Add tags list to frontmatter
        lines.append("tags:")
        for tag in node_tags:
            lines.append(f"  - {tag}")
        lines += ["---", "", f"# {label}", ""]

        # Outgoing edges as wikilinks
        neighbors = list(G.neighbors(node_id))
        if neighbors:
            lines.append("## Connections")
            for neighbor in sorted(neighbors, key=lambda n: str(G.nodes[n].get("label") or n)):
                neighbor_label = node_filename[neighbor]
                # One bullet per parallel edge, not per neighbour: graph.json is
                # reloaded as a MultiGraph when it carries parallel edges
                # (#4500), and `edge_data()` returns only the FIRST of them — so
                # a pair joined by both `imports` and `calls` lost one relation
                # from the note. Sorted so the note is byte-stable regardless of
                # the order the parallel edges were inserted in.
                for edata in sorted(
                    edge_datas(G, node_id, neighbor),
                    key=lambda d: (str(d.get("relation", "")), str(d.get("confidence", "EXTRACTED"))),
                ):
                    relation = edata.get("relation", "")
                    confidence = edata.get("confidence", "EXTRACTED")
                    lines.append(f"- [[{neighbor_label}]] - `{relation}` [{confidence}]")
            lines.append("")

        # Inline tags at bottom of note body (for Obsidian tag panel)
        inline_tags = " ".join(f"#{t}" for t in node_tags)
        lines.append(inline_tags)

        fname = node_filename[node_id] + ".md"
        if _owned_write(fname, "\n".join(lines)):
            node_notes_written += 1

    # Write one _COMMUNITY_name.md overview note per community
    # Build inter-community edge counts for "Connections to other communities"
    inter_community_edges: dict[int, dict[int, int]] = {}
    for cid in communities:
        inter_community_edges[cid] = {}
    for u, v in G.edges():
        cu = node_community.get(u)
        cv = node_community.get(v)
        if cu is not None and cv is not None and cu != cv:
            inter_community_edges.setdefault(cu, {})
            inter_community_edges.setdefault(cv, {})
            inter_community_edges[cu][cv] = inter_community_edges[cu].get(cv, 0) + 1
            inter_community_edges[cv][cu] = inter_community_edges[cv].get(cu, 0) + 1

    # Precompute per-node community reach (number of distinct communities a node connects to)
    def _community_reach(node_id: str) -> int:
        neighbor_cids = {
            node_community[nb]
            for nb in nx.all_neighbors(G, node_id)
            if nb in node_community and node_community[nb] != node_community.get(node_id)
        }
        return len(neighbor_cids)

    def _community_name(cid) -> str:
        return (
            community_labels.get(cid, f"Community {cid}")
            if community_labels and cid is not None
            else f"Community {cid}"
        )

    # One case-folded-deduped filename per community, computed once so the note we
    # write and every [[_COMMUNITY_...]] cross-reference resolve to the same file.
    # Two community labels differing only by case (e.g. LLM labels "API" vs "Api")
    # would otherwise overwrite each other on case-insensitive filesystems - and
    # this path had no dedup at all, so even same-case duplicate labels collided.
    community_filename: dict = {}
    used_community: set[str] = set()
    # The community stem carries the "_COMMUNITY_" prefix on top of the dedup
    # suffix, so it gets that much less of the MAX_PATH window (#2655).
    _community_stem_limit = stem_filename_budget(
        out, reserve=_DEDUP_SUFFIX_RESERVE + len(_COMMUNITY_PREFIX)
    )
    for cid in communities:
        base = f"{_COMMUNITY_PREFIX}{_obsidian_safe_stem(_community_name(cid), _community_stem_limit)}"
        candidate = base
        n = 1
        while candidate.lower() in used_community:
            candidate = f"{base}_{n}"
            n += 1
        used_community.add(candidate.lower())
        community_filename[cid] = candidate

    community_notes_written = 0
    for cid, all_members in communities.items():
        community_name = _community_name(cid)
        # A community's member list can contain ids with no backing node in G
        # (e.g. pruned nodes, stale community assignments from a prior run, or
        # synthesized/merge-artifact ids). Dereferencing those via G.nodes[n] or
        # node_filename[n] raises KeyError and aborts the whole vault export, so
        # skip dangling members rather than crashing (issue #1236).
        members = [m for m in all_members if m in G and m in node_filename]
        n_members = len(members)
        coh_value = cohesion.get(cid) if cohesion else None

        lines: list[str] = []

        # YAML frontmatter
        lines.append("---")
        lines.append("type: community")
        if coh_value is not None:
            lines.append(f"cohesion: {coh_value:.2f}")
        lines.append(f"members: {n_members}")
        lines.append("---")
        lines.append("")
        lines.append(f"# {community_name}")
        lines.append("")

        # Cohesion + member count summary
        if coh_value is not None:
            cohesion_desc = (
                "tightly connected" if coh_value >= 0.7
                else "moderately connected" if coh_value >= 0.4
                else "loosely connected"
            )
            lines.append(f"**Cohesion:** {coh_value:.2f} - {cohesion_desc}")
        lines.append(f"**Members:** {n_members} nodes")
        lines.append("")

        # Members section
        lines.append("## Members")
        for node_id in sorted(members, key=lambda n: str(G.nodes[n].get("label") or n)):
            data = G.nodes[node_id]
            node_label = node_filename[node_id]
            ftype = data.get("file_type", "")
            source = data.get("source_file", "")
            entry = f"- [[{node_label}]]"
            if ftype:
                entry += f" - {ftype}"
            if source:
                entry += f" - {source}"
            lines.append(entry)
        lines.append("")

        # Dataview live query (improvement 2)
        comm_tag_name = _obsidian_tag(community_name)
        lines.append("## Live Query (requires Dataview plugin)")
        lines.append("")
        lines.append("```dataview")
        lines.append(f"TABLE source_file, type FROM #community/{comm_tag_name}")
        lines.append("SORT file.name ASC")
        lines.append("```")
        lines.append("")

        # Connections to other communities
        cross = inter_community_edges.get(cid, {})
        if cross:
            lines.append("## Connections to other communities")
            for other_cid, edge_count in sorted(cross.items(), key=lambda x: -x[1]):
                other_fname = community_filename.get(other_cid) or (
                    f"{_COMMUNITY_PREFIX}"
                    f"{_obsidian_safe_stem(_community_name(other_cid), _community_stem_limit)}"
                )
                lines.append(f"- {edge_count} edge{'s' if edge_count != 1 else ''} to [[{other_fname}]]")
            lines.append("")

        # Top bridge nodes - highest degree nodes that connect to other communities
        bridge_nodes = [
            (node_id, G.degree(node_id), _community_reach(node_id))
            for node_id in members
            if _community_reach(node_id) > 0
        ]
        bridge_nodes.sort(key=lambda x: (-x[2], -x[1]))
        top_bridges = bridge_nodes[:5]
        if top_bridges:
            lines.append("## Top bridge nodes")
            for node_id, degree, reach in top_bridges:
                node_label = node_filename[node_id]
                lines.append(
                    f"- [[{node_label}]] - degree {degree}, connects to {reach} "
                    f"{'community' if reach == 1 else 'communities'}"
                )

        fname = community_filename[cid] + ".md"
        if _owned_write(fname, "\n".join(lines)):
            community_notes_written += 1

    # Improvement 4: write .obsidian/graph.json to color nodes by community in graph
    # view — but never clobber an existing .obsidian/graph.json graphify doesn't own
    # (the user's graph-view settings live there). _owned_write handles that and
    # creates the .obsidian/ dir only when it actually writes.
    graph_config = {
        "colorGroups": [
            {
                # Same sanitizer as the note tags (#2862): built from the raw
                # label, the canvas colour group queried a tag that no note
                # carries whenever the label held non-ASCII or punctuation.
                "query": f"tag:#community/{_obsidian_tag(label)}",
                "color": {"a": 1, "rgb": int(COMMUNITY_COLORS[cid % len(COMMUNITY_COLORS)].lstrip('#'), 16)}
            }
            for cid, label in sorted((community_labels or {}).items())
        ]
    }
    _owned_write(".obsidian/graph.json", json.dumps(graph_config, indent=2))

    # #1896: prune notes for nodes that dropped out of the graph. Only files the
    # manifest says graphify owns are candidates, and anything written or skipped
    # this run is excluded — so a user's own note is never touched (foreign files
    # land in _skipped, never _owned). Guard each path to stay inside the vault in
    # case a corrupt/hostile manifest contains `../` entries.
    stale = _owned - set(_written) - set(_skipped)
    pruned = 0
    for rel_name in sorted(stale):
        target = (out / rel_name).resolve()
        if out.resolve() not in target.parents:
            continue
        try:
            target.unlink(missing_ok=True)
            pruned += 1
        except OSError:
            pass
    if pruned:
        print(
            f"[graphify] pruned {pruned} note(s) for nodes no longer in the graph",
            file=sys.stderr,
        )

    # Persist the manifest of files graphify owns, so a re-run can safely update its
    # own notes while still refusing to touch the user's. Warn (once, aggregated)
    # about anything skipped to avoid clobbering a pre-existing file.
    try:
        _manifest_path.write_text(json.dumps({"files": sorted(set(_written))}, indent=2), encoding="utf-8")
    except OSError:
        pass
    if _skipped:
        shown = ", ".join(_skipped[:5]) + (f" (+{len(_skipped) - 5} more)" if len(_skipped) > 5 else "")
        print(
            f"[graphify] WARNING: skipped {len(_skipped)} pre-existing file(s) graphify "
            f"did not create, to avoid overwriting your notes: {shown}. "
            f"Export into an empty directory (or the default graphify-out/obsidian) "
            f"to get the full vault.",
            file=sys.stderr,
        )

    return node_notes_written + community_notes_written


def _valid_canvas_weight(raw: object) -> float:
    """Coerce an edge weight to a finite float, defaulting to 1.0 on invalid input."""
    if raw is None or isinstance(raw, bool):
        return 1.0
    try:
        w = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return 1.0
    return w if math.isfinite(w) else 1.0


def to_canvas(
    G: nx.Graph,
    communities: dict[int, list[str]],
    output_path: str,
    community_labels: dict[int, str] | None = None,
    node_filenames: dict[str, str] | None = None,
) -> None:
    """Export graph as an Obsidian Canvas file - communities as groups, nodes as cards.

    Generates a structured layout: communities arranged in a grid, nodes within
    each community arranged in rows. Edges shown between connected nodes.
    Opens in Obsidian as an infinite canvas with community groupings visible.
    """
    # Obsidian canvas color codes (cycle through for communities)
    CANVAS_COLORS = ["1", "2", "3", "4", "5", "6"]  # red, orange, yellow, green, cyan, purple

    # Build node_filenames if not provided (same dedup logic as to_obsidian).
    # The CLI calls to_canvas without passing the map, so it must derive the
    # SAME stem budget to keep card links pointing at the notes to_obsidian
    # wrote — hence budgeting against the canvas's own directory, which is the
    # vault directory (#2655).
    _stem_limit = stem_filename_budget(
        Path(output_path).parent, reserve=_DEDUP_SUFFIX_RESERVE
    )
    if node_filenames is None:
        node_filenames = _dedup_node_filenames(
            G, lambda label: _obsidian_safe_stem(label, _stem_limit)
        )

    # Fallback: with no community data (e.g. --no-cluster builds or a missing
    # analysis sidecar) the grid below produces nothing and the canvas is written
    # as an empty 32-byte shell on an otherwise populated graph. Emit every node
    # into one synthetic community so the canvas always reflects the graph (#1324).
    if not communities and G.number_of_nodes() > 0:
        communities = {0: [str(n) for n in G.nodes()]}

    num_communities = len(communities)
    cols = math.ceil(math.sqrt(num_communities)) if num_communities > 0 else 1
    rows = math.ceil(num_communities / cols) if num_communities > 0 else 1

    canvas_nodes: list[dict] = []
    canvas_edges: list[dict] = []

    # Lay out communities in a grid
    gap = 80
    group_x_offsets: list[int] = []
    group_y_offsets: list[int] = []

    # Precompute group sizes so we can calculate offsets.
    # inner_cols is the per-community grid width; the box dimensions AND the node
    # placement loop below both derive from it, so the cards always fill the box
    # instead of wrapping into a narrow strip inside an oversized box.
    sorted_cids = sorted(communities.keys())
    group_sizes: dict[int, tuple[int, int]] = {}
    group_cols: dict[int, int] = {}
    for cid in sorted_cids:
        # Skip dangling community members with no backing node / filename, so box
        # sizing matches the cards actually laid out and `G.nodes[m]` never
        # KeyErrors below — mirrors the to_obsidian guard (#1236).
        members = [m for m in communities[cid] if m in G and m in node_filenames]
        n = len(members)
        inner_cols = max(1, math.ceil(math.sqrt(n)))
        w = max(600, 220 * inner_cols)
        h = max(400, 100 * math.ceil(n / inner_cols) + 120)
        group_sizes[cid] = (w, h)
        group_cols[cid] = inner_cols

    # Compute cumulative row heights and col widths for grid placement
    # Each grid cell uses the max width/height in its col/row
    col_widths: list[int] = []
    row_heights: list[int] = []
    for col_idx in range(cols):
        max_w = 0
        for row_idx in range(rows):
            linear = row_idx * cols + col_idx
            if linear < len(sorted_cids):
                cid = sorted_cids[linear]
                w, _ = group_sizes[cid]
                max_w = max(max_w, w)
        col_widths.append(max_w)

    for row_idx in range(rows):
        max_h = 0
        for col_idx in range(cols):
            linear = row_idx * cols + col_idx
            if linear < len(sorted_cids):
                cid = sorted_cids[linear]
                _, h = group_sizes[cid]
                max_h = max(max_h, h)
        row_heights.append(max_h)

    # Map from cid → (group_x, group_y, group_w, group_h)
    group_layout: dict[int, tuple[int, int, int, int]] = {}
    for idx, cid in enumerate(sorted_cids):
        col_idx = idx % cols
        row_idx = idx // cols
        gx = sum(col_widths[:col_idx]) + col_idx * gap
        gy = sum(row_heights[:row_idx]) + row_idx * gap
        gw, gh = group_sizes[cid]
        group_layout[cid] = (gx, gy, gw, gh)

    # Build set of all node_ids in canvas for edge filtering
    all_canvas_nodes: set[str] = set()
    for members in communities.values():
        all_canvas_nodes.update(members)

    # Generate group and node canvas entries
    for idx, cid in enumerate(sorted_cids):
        members = communities[cid]
        community_name = (
            community_labels.get(cid, f"Community {cid}")
            if community_labels and cid is not None
            else f"Community {cid}"
        )
        gx, gy, gw, gh = group_layout[cid]
        canvas_color = CANVAS_COLORS[idx % len(CANVAS_COLORS)]

        # Group node
        canvas_nodes.append({
            "id": f"g{cid}",
            "type": "group",
            "label": community_name,
            "x": gx,
            "y": gy,
            "width": gw,
            "height": gh,
            "color": canvas_color,
        })

        # Node cards inside the group - laid out in the same ceil(sqrt(n))-column
        # grid the box was sized for (group_cols[cid]), so cards fill the box.
        inner_cols = group_cols[cid]
        # Same dangling-member guard as the sizing loop and to_obsidian (#1236):
        # a community id absent from G / node_filenames would KeyError the sort.
        members = [m for m in members if m in G and m in node_filenames]
        sorted_members = sorted(members, key=lambda n: str(G.nodes[n].get("label") or n))
        for m_idx, node_id in enumerate(sorted_members):
            col = m_idx % inner_cols
            row = m_idx // inner_cols
            nx_x = gx + 20 + col * (180 + 20)
            nx_y = gy + 80 + row * (60 + 20)
            fname = node_filenames.get(
                node_id,
                _obsidian_safe_stem(G.nodes[node_id].get("label") or node_id, _stem_limit),
            )
            canvas_nodes.append({
                "id": f"n_{node_id}",
                "type": "file",
                "file": f"{fname}.md",
                "x": nx_x,
                "y": nx_y,
                "width": 180,
                "height": 60,
            })

    # Generate edges - only between nodes both in canvas, cap at 200 highest-weight
    all_edges_weighted: list[tuple[float, str, str, str]] = []
    for u, v, edata in G.edges(data=True):
        raw_src = edata.get("_src")
        raw_tgt = edata.get("_tgt")
        if raw_src is not None and raw_src != "":
            u = raw_src
        if raw_tgt is not None and raw_tgt != "":
            v = raw_tgt
        if u in all_canvas_nodes and v in all_canvas_nodes:
            weight = _valid_canvas_weight(edata.get("weight", 1.0))
            relation = edata.get("relation") or ""
            conf = edata.get("confidence") or "EXTRACTED"
            label = f"{relation} [{conf}]" if relation else f"[{conf}]"
            all_edges_weighted.append((weight, u, v, label))

    all_edges_weighted.sort(key=lambda x: -x[0])
    for weight, u, v, label in all_edges_weighted[:200]:
        canvas_edges.append({
            "id": f"e_{u}_{v}",
            "fromNode": f"n_{u}",
            "toNode": f"n_{v}",
            "label": label,
        })

    canvas_data = {"nodes": canvas_nodes, "edges": canvas_edges}
    write_json_atomic(output_path, canvas_data, indent=2)


def to_graphml(
    G: nx.Graph,
    communities: dict[int, list[str]],
    output_path: str,
) -> None:
    """Export graph as GraphML - opens in Gephi, yEd, and any GraphML-compatible tool.

    Community IDs are written as a node attribute so Gephi can colour by community.
    Edge confidence (EXTRACTED/INFERRED/AMBIGUOUS) is preserved as an edge attribute.
    """
    H = G.copy()
    node_community = _node_community_map(communities)

    # nx.write_graphml only accepts scalar attribute values: None raises, and a
    # dict/list value (e.g. a per-node `metadata` dict, or the graph-level
    # `hyperedges` list set by attach_hyperedges()) raises
    # "GraphML does not support type <class 'dict'/'list'> as data values" (#1831).
    # Coerce None -> "" and non-scalars -> a JSON string, across all three scopes.
    def _graphml_safe(val):
        if val is None:
            return ""
        if isinstance(val, bool) or isinstance(val, (int, float)):
            return val  # GraphML-native scalars pass through unchanged
        if isinstance(val, str):
            # Scalar, but still has to be XML-representable — see
            # _strip_xml_illegal. This is the line that turns "one label carried
            # an ANSI escape" from a lost export into a lost escape character.
            return _strip_xml_illegal(val)
        try:
            return _strip_xml_illegal(json.dumps(val, default=str, sort_keys=True))
        except (TypeError, ValueError):
            return _strip_xml_illegal(str(val))

    # Drop internal markers (e.g. the AST-provenance "_origin" tag, #1116, and
    # the "_src"/"_tgt" direction markers) and sanitize attributes in a single
    # pass per scope; only record node IDs that actually carry XML-illegal chars.
    _id_remap: dict[str, str] = {}
    for node_id, attrs in H.nodes(data=True):
        if isinstance(node_id, str):
            cleaned_id = _strip_xml_illegal(node_id)
            if cleaned_id != node_id:
                _id_remap[node_id] = cleaned_id
        attrs["community"] = node_community.get(node_id, -1)
        for key in list(attrs):
            if key.startswith("_"):
                del attrs[key]
            else:
                attrs[key] = _graphml_safe(attrs[key])

    # edges(data=True) rather than H.edges[u, v]: graph.json is loaded as a
    # MultiGraph when it carries parallel edges (#4500), and a MultiGraph edge
    # view needs a key, so the (u, v) form crashed the whole export.
    for *_, attrs in H.edges(data=True):
        for key in list(attrs):
            if key.startswith("_"):
                del attrs[key]
            else:
                attrs[key] = _graphml_safe(attrs[key])

    if _id_remap:
        H = nx.relabel_nodes(H, _id_remap, copy=True)

    for key, val in list(H.graph.items()):
        H.graph[key] = _graphml_safe(val)

    # Write atomically: a mid-serialization error otherwise leaves a 0-byte
    # .graphml on disk that downstream tooling mistakes for a completed export
    # (#1831). Write to a sibling temp file, then replace on success.
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    try:
        nx.write_graphml(H, str(tmp))
        os_replace_with_fallback(str(tmp), str(out))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _layout_graph_for_svg(G: nx.Graph) -> nx.Graph:
    """Return *G* untouched when edge weights are valid finite numbers, else a weighted copy."""
    needs_copy = False
    for _, _, data in G.edges(data=True):
        if "weight" not in data:
            continue
        raw = data["weight"]
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            needs_copy = True
            break
        try:
            if not math.isfinite(float(raw)):
                needs_copy = True
                break
        except (TypeError, ValueError, OverflowError):
            needs_copy = True
            break
    if not needs_copy:
        return G
    safe = nx.MultiGraph() if G.is_multigraph() else (nx.DiGraph() if G.is_directed() else nx.Graph())
    safe.add_nodes_from(G.nodes())
    for u, v, data in G.edges(data=True):
        safe.add_edge(u, v, weight=_valid_canvas_weight(data.get("weight", 1.0)))
    return safe


def to_svg(
    G: nx.Graph,
    communities: dict[int, list[str]],
    output_path: str,
    community_labels: dict[int, str] | None = None,
    figsize: tuple[int, int] = (20, 14),
) -> None:
    """Export graph as an SVG file using matplotlib + spring layout.

    Lightweight and embeddable - works in Obsidian notes, Notion, GitHub READMEs,
    and any markdown renderer. No JavaScript required.

    Node size scales with degree. Community colors match the HTML output.
    """
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import matplotlib.patches as mpatches
    except ImportError as e:
        raise ImportError("matplotlib not installed. Run: pip install matplotlib") from e

    node_community = _node_community_map(communities)

    fig, ax = plt.subplots(figsize=figsize, facecolor="#1a1a2e")
    ax.set_facecolor("#1a1a2e")
    ax.axis("off")

    layout_g = _layout_graph_for_svg(G)
    pos = nx.spring_layout(layout_g, seed=42, k=2.0 / (G.number_of_nodes() ** 0.5 + 1))

    degree = dict(G.degree())
    max_deg = max(degree.values(), default=1) or 1

    node_colors = [COMMUNITY_COLORS[node_community.get(n, 0) % len(COMMUNITY_COLORS)] for n in G.nodes()]
    node_sizes = [300 + 1200 * (degree.get(n, 1) / max_deg) for n in G.nodes()]

    # Draw edges - dashed for non-EXTRACTED
    for u, v, data in G.edges(data=True):
        conf = data.get("confidence", "EXTRACTED")
        style = "solid" if conf == "EXTRACTED" else "dashed"
        alpha = 0.6 if conf == "EXTRACTED" else 0.3
        x0, y0 = pos[u]
        x1, y1 = pos[v]
        ax.plot([x0, x1], [y0, y1], color="#aaaaaa", linewidth=0.8,
                linestyle=style, alpha=alpha, zorder=1)

    nx.draw_networkx_nodes(G, pos, ax=ax, node_color=node_colors,
                           node_size=node_sizes, alpha=0.9)
    nx.draw_networkx_labels(G, pos, ax=ax,
                            labels={n: _strip_xml_illegal(str(G.nodes[n].get("label") or n))
                                    for n in G.nodes()},
                            font_size=7, font_color="white")

    # Legend
    if community_labels:
        patches = []
        for cid, label in sorted(community_labels.items(), key=lambda kv: str(kv[0])):
            color_idx = cid if isinstance(cid, int) else 0
            label_text = label if isinstance(label, str) and label else str(label if label is not None else cid)
            members = communities.get(cid, [])
            count = len(members) if isinstance(members, (list, tuple, set)) else 0
            patches.append(
                mpatches.Patch(
                    color=COMMUNITY_COLORS[color_idx % len(COMMUNITY_COLORS)],
                    label=_strip_xml_illegal(f"{label_text} ({count})"),
                )
            )
        ax.legend(handles=patches, loc="upper left", framealpha=0.7,
                  facecolor="#2a2a4e", labelcolor="white", fontsize=8)

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    plt.tight_layout()
    plt.savefig(str(out), format="svg", bbox_inches="tight",
                facecolor=fig.get_facecolor())
    plt.close(fig)
