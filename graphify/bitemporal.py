"""Bitemporal history layer for graphify's typed knowledge graph.

graphify's ``graph.json`` is a *current-state* snapshot: each rebuild overwrites
the last, so the graph has no memory of what it said yesterday or what the code
looked like three commits ago. This module adds an optional append-only
bitemporal log beside it (``graphify-out/history.json``) that gives the graph two
orthogonal time axes *without changing the fast-path graph.json format*:

* **valid time** -- when a fact was true in the modeled world (the code): the
  commit/snapshot time of the source the fact was extracted from.
* **transaction time** -- when graphify recorded the fact (ingestion time).

With both axes you can ask "as of valid-time V, as known at transaction-time T,
what did the graph look like?", replay how an entity's edges changed across
commits, and resolve disagreements between two sources by a declared policy
instead of arbitrary last-writer-wins.

Facts are never deleted. A fact that stops being true has its ``valid_to``
closed (a *valid-time tombstone*); a belief that is superseded has its ``tx_to``
closed (a *transaction-time correction*). Every prior version stays queryable.

The store is typed-aware: conflict resolution understands the graph's own
``confidence`` ladder (an AST-``EXTRACTED`` edge outranks an LLM-``INFERRED``
one) and edge ``weight``, so a cheap deterministic fact is not clobbered by a
noisier inferred one unless the policy says so.

The file format (``schema: "bitemporal-1"``)::

    {
      "schema": "bitemporal-1",
      "nodes": {"<node id>": [<version>, ...]},
      "edges": {"<source>\\x1f<target>\\x1f<relation>": [<version>, ...]}
    }

where each ``<version>`` is::

    {"valid_from": ISO, "valid_to": ISO|null,
     "tx_from": ISO, "tx_to": ISO|null,
     "attrs": {...},   # the full node/edge payload as stored in graph.json
     "loc": [...],     # optional: later source_location moves, see below
     "seen": ISO}      # optional: latest valid time the version was observed at

A line move alone (same fact, new ``source_location``) does not open a new
version. It appends ``{"commit", "valid_from", "tx_from", "source_location"}``
to the version's ``loc`` list instead, and every view overlays the entry it can
see, so ``at_commit``/``as_of``/``cite`` report the line as it stood then. A
move seen in an older snapshot than one already ingested carries
``"axis": "commit"``: it applies to ``at_commit`` only. A version without
``loc`` (any file written before it existed) reads as before.

Everything here is stdlib-only and deterministic: all wall-clock reads go through
``now_iso()``, which honours the ``GRAPHIFY_NOW`` environment override so tests
and reproducible builds can pin the transaction clock.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import cast

SCHEMA = "bitemporal-1"

# Edge-key field separator: ASCII Unit Separator, which cannot appear in a node
# id, relation, or file path, so the composite key is unambiguous.
_SEP = "\x1f"

# Attribute keys that are bookkeeping, not facts: excluded when deciding whether
# a node/edge *materially* changed, so a moved line or a re-tagged origin does
# not spuriously open a new version. They are still stored in ``attrs`` so an
# as-of materialization reproduces graph.json faithfully.
_VOLATILE = frozenset({"_origin", "_src", "_tgt"})
# ``source_location`` (``L123``) shifts whenever surrounding code moves even
# though the fact ("A calls B", "struct Foo exists") is unchanged; excluding it
# from the material comparison keeps the history free of line-churn noise.
_NON_MATERIAL_NODE = _VOLATILE | {"id", "source_location"}
_NON_MATERIAL_EDGE = _VOLATILE | {"source", "target", "source_location"}

# Typed confidence ladder: a deterministic AST fact outranks an inferred one.
_CONFIDENCE_RANK = {"EXTRACTED": 2, "INFERRED": 1}


class ConflictPolicy:
    """How to resolve two disagreeing current facts about the same id/key."""

    TX_LATEST = "tx-latest"        # the incoming (newer transaction) always wins
    CONFIDENCE = "confidence"      # higher confidence/weight wins; tie -> incoming
    VALID_LATEST = "valid-latest"  # later valid_from wins; tie -> incoming

    ALL = (TX_LATEST, CONFIDENCE, VALID_LATEST)


def now_iso() -> str:
    """Current transaction time as a UTC ISO-8601 string.

    Honours ``GRAPHIFY_NOW`` (any value ``datetime.fromisoformat`` accepts) so
    builds and tests can pin the clock for reproducibility.
    """
    override = os.environ.get("GRAPHIFY_NOW")
    if override:
        try:
            dt = datetime.fromisoformat(override)
        except ValueError:
            dt = None
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).isoformat()
    return datetime.now(timezone.utc).isoformat()


def git_commit_time(path: str | Path) -> str | None:
    """Committer date of HEAD for the repo containing ``path``, as UTC ISO.

    This is the natural *valid time* for a code snapshot: the fact was true as of
    the commit it was extracted from. Returns ``None`` when ``path`` is not in a
    git work tree or git is unavailable.
    """
    p = Path(path)
    cwd = str(p if p.is_dir() else p.parent)
    try:
        out = subprocess.run(
            ["git", "-C", cwd, "show", "-s", "--format=%cI", "HEAD"],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    stamp = out.stdout.strip()
    if not stamp:
        return None
    try:
        dt = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return dt.astimezone(timezone.utc).isoformat()


def git_head_sha(path: str | Path) -> str | None:
    """Full HEAD commit SHA for the repo containing ``path``, or ``None``.

    This is the natural stamp for the commit-ordinal axis: the snapshot was
    extracted from this exact commit.
    """
    p = Path(path)
    cwd = str(p if p.is_dir() else p.parent)
    try:
        out = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = out.stdout.strip()
    return sha if (out.returncode == 0 and sha) else None


# ---------------------------------------------------------------------------
# graph.json <-> fact helpers
# ---------------------------------------------------------------------------

def _edges_of(graph: dict) -> list[dict]:
    """Edges from a graph dict, tolerating the ``links``/``edges`` key split."""
    if "links" in graph:
        return graph.get("links") or []
    return graph.get("edges") or []


def edge_key(edge: dict) -> str:
    """Stable composite key ``source\\x1ftarget\\x1frelation`` for an edge."""
    src = edge.get("_src", edge.get("source", ""))
    tgt = edge.get("_tgt", edge.get("target", ""))
    rel = edge.get("relation", "")
    return f"{src}{_SEP}{tgt}{_SEP}{rel}"


def _material(attrs: dict, drop: frozenset) -> dict:
    """The semantic payload used to decide whether a fact changed."""
    return {k: v for k, v in attrs.items() if k not in drop}


def _timestamp_key(value: "str | None") -> str:
    """Return a UTC-normalized key for a parseable ISO timestamp."""
    if value is None:
        return ""
    return _timestamp_storage(value) or ""


# A history holds many facts but few distinct times, and every comparison parses both.
@lru_cache(maxsize=4096)
def _timestamp_storage(value: "str | None") -> "str | None":
    """Normalize parseable ISO timestamps to UTC for stable lexical storage."""
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        utc = parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return value
    # datetime stores only microseconds. Keep any additional fractional digits
    # from the input so two valid sub-microsecond instants remain distinguishable.
    fraction = re.search(r"[Tt ]\d\d:\d\d:\d\d[.,](\d+)", value)
    if fraction:
        extra = fraction.group(1)[6:].rstrip("0")
        if extra:
            whole = utc.isoformat(timespec="microseconds").removesuffix("+00:00")
            return f"{whole}{extra}+00:00"
    return utc.isoformat()


def _is_open(version: dict) -> bool:
    """A version whose belief is still current (transaction time not closed)."""
    return version.get("tx_to") is None


def _current(versions: list[dict]) -> dict | None:
    """The single open-belief version in a version list, if any (latest tx_from).

    "Open belief" means transaction time is not closed; a valid-time tombstone
    (``valid_to`` set, ``tx_to`` ``None``) still counts as our current belief
    about that past window, so this can return a fact that is no longer live.
    """
    live = [v for v in versions if _is_open(v)]
    if not live:
        return None
    return max(live, key=lambda v: _timestamp_key(v.get("tx_from")))


def _live(versions: list[dict]) -> dict | None:
    """The version that is currently valid AND currently believed, if any.

    Both intervals open. By construction at most one exists: a succession closes
    the prior valid interval before opening the next, a correction closes the
    prior belief, and a reappearance opens a fresh interval only when none is
    live. A tombstoned fact (valid closed) is therefore absent here, so an
    incoming re-assertion of it is correctly seen as a reappearance, not a
    no-op.
    """
    for v in versions:
        if v.get("tx_to") is None and v.get("valid_to") is None:
            return v
    return None


# ---------------------------------------------------------------------------
# conflict resolution
# ---------------------------------------------------------------------------

def _rank(attrs: dict) -> tuple[int, float]:
    conf = _CONFIDENCE_RANK.get(cast(str, attrs.get("confidence")), 0)
    try:
        weight = float(attrs.get("weight", 0.0))
    except (TypeError, ValueError):
        weight = 0.0
    return (conf, weight)


def incoming_wins(current_attrs: dict, incoming_attrs: dict, policy: str) -> bool:
    """Decide whether the incoming fact supersedes the current belief.

    Returns ``True`` to close the current version and record the incoming one,
    ``False`` to leave the current belief standing. ``TX_LATEST`` always lets the
    newer ingestion win; ``CONFIDENCE`` keeps the current fact only when it
    strictly outranks the incoming one on the typed confidence/weight ladder;
    ``VALID_LATEST`` keeps the current fact only when its valid_from is strictly
    later (the incoming snapshot is older).
    """
    if policy == ConflictPolicy.CONFIDENCE:
        return _rank(incoming_attrs) >= _rank(current_attrs)
    if policy == ConflictPolicy.VALID_LATEST:
        return _timestamp_key(incoming_attrs.get("_valid_from")) >= (
            _timestamp_key(current_attrs.get("_valid_from")))
    # TX_LATEST and any unknown policy: newest write wins.
    return True


# ---------------------------------------------------------------------------
# history store
# ---------------------------------------------------------------------------

@dataclass
class IngestReport:
    added: int = 0          # brand-new facts
    reappeared: int = 0     # facts that came back after a tombstone
    revised: int = 0        # facts whose value changed over valid time (new commit)
    superseded: int = 0     # same-snapshot beliefs corrected over transaction time
    unchanged: int = 0      # idempotent re-assertions
    relocated: int = 0      # of those, ones whose source_location moved
    tombstoned: int = 0     # facts that disappeared from the snapshot
    kept_existing: int = 0  # conflicts the policy resolved in favour of history

    def as_dict(self) -> dict:
        return {
            "added": self.added, "reappeared": self.reappeared,
            "revised": self.revised, "superseded": self.superseded,
            "unchanged": self.unchanged, "relocated": self.relocated,
            "tombstoned": self.tombstoned,
            "kept_existing": self.kept_existing,
        }


def empty_history() -> dict:
    return {"schema": SCHEMA, "nodes": {}, "edges": {}, "commits": []}


def load_history(path: str | Path) -> dict:
    p = Path(path)
    if not p.exists():
        return empty_history()
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "nodes" not in data or "edges" not in data:
        raise ValueError(f"{path} is not a bitemporal history file")
    data.setdefault("schema", SCHEMA)
    data.setdefault("commits", [])
    return data


def save_history(path: str | Path, history: dict) -> None:
    from graphify.paths import write_json_atomic
    write_json_atomic(Path(path), history, compact=True)


def _ingest_bucket(
    bucket: dict,
    incoming: dict,
    *,
    valid_time: str,
    tx_time: str,
    policy: str,
    scope_full: bool,
    drop: frozenset,
    report: IngestReport,
    kind: str,
    commit_seq: "int | None" = None,
) -> None:
    """Ingest one kind (nodes or edges) into its version bucket in place."""
    for key, attrs in incoming.items():
        versions = bucket.setdefault(key, [])
        cur = _live(versions)
        new_material = _material(attrs, drop)
        if cur is None:
            # No currently-live version: either a brand-new fact or one that was
            # tombstoned and has now reappeared. Either way open a fresh valid
            # interval; never resurrect the closed one (that would wrongly claim
            # the fact was valid through the gap when it was absent).
            reappearance = len(versions) > 0
            versions.append(_new_version(attrs, valid_time, tx_time, commit_seq))
            if reappearance:
                report.reappeared += 1
            else:
                report.added += 1
            continue
        cur_material = _material(cur["attrs"], drop)
        if cur_material == new_material:
            report.unchanged += 1
            if _note_location(cur, attrs, valid_time=valid_time, tx_time=tx_time,
                              commit_seq=commit_seq):
                report.relocated += 1
            continue
        # Conflict: current belief and incoming fact disagree.
        cur_decide = dict(cur["attrs"], _valid_from=cur.get("valid_from"))
        inc_decide = dict(attrs, _valid_from=valid_time)
        if not incoming_wins(cur_decide, inc_decide, policy):
            report.kept_existing += 1
            continue
        if _timestamp_key(valid_time) > _timestamp_key(cur.get("valid_from")):
            # Valid-time succession: the code changed between snapshots, so the
            # old value was genuinely true until this one. Close its valid
            # interval (not its belief -- we still correctly believe it for that
            # window) and open a new valid interval for the new value. This keeps
            # the valid axis gap-free so an as-of query at any past commit returns
            # the value that was true then.
            cur["valid_to"] = _timestamp_storage(valid_time) or valid_time
            _close_commit(cur, commit_seq)
            versions.append(_new_version(attrs, valid_time, tx_time, commit_seq))
            report.revised += 1
        else:
            # Same (or earlier) valid time: a re-extraction of the same snapshot
            # produced a different answer. That is a transaction-time correction
            # of belief -- close the old belief's tx interval and record the new.
            cur["tx_to"] = tx_time
            _close_commit(cur, commit_seq)
            versions.append(_new_version(attrs, valid_time, tx_time, commit_seq))
            report.superseded += 1

    if scope_full:
        # Facts present before but absent from this full snapshot stopped being
        # true: close the valid interval of the currently-live version (a
        # valid-time tombstone), belief unchanged. An already-tombstoned fact has
        # no live version and is left alone.
        for key, versions in bucket.items():
            if key in incoming:
                continue
            cur = _live(versions)
            if cur is not None:
                cur["valid_to"] = valid_time
                _close_commit(cur, commit_seq)
                report.tombstoned += 1


def _new_version(attrs: dict, valid_time: str, tx_time: str,
                 commit_seq: "int | None" = None) -> dict:
    v = {
        "valid_from": _timestamp_storage(valid_time) or valid_time,
        "valid_to": None,
        "tx_from": _timestamp_storage(tx_time) or tx_time,
        "tx_to": None,
        "attrs": attrs,
    }
    if commit_seq is not None:
        # Commit-ordinal interval: a date-independent third axis. A fact is live
        # from the commit it entered until the commit that changed or removed it,
        # which lets `at_commit` reconstruct a snapshot even when commit dates
        # collide or arrive out of order.
        v["commit_from"] = commit_seq
        v["commit_to"] = None
    return v


_LOC_KEY = "source_location"


def _loc_entry(version: dict, *, sha_seq: "int | None" = None,
               valid_at: "str | None" = None,
               tx_at: "str | None" = None) -> "dict | None":
    """The ``loc`` entry visible in a view, or ``None`` when the version's own
    ``attrs`` location applies.

    Commit view: the latest entry recorded at or before ``sha_seq``. Valid/tx
    view: among entries known by ``tx_at`` whose ``valid_from`` is at or before
    ``valid_at`` (``None`` = unbounded), the one with the latest ``valid_from``,
    ties to the later write. An entry dated before the version's own
    ``valid_from`` (an out-of-order older snapshot) never beats the base attrs
    on the valid axis.
    """
    log = version.get("loc")
    if not log:
        return None
    if sha_seq is not None:
        hits = [(e["commit"], i) for i, e in enumerate(log)
                if e.get("commit") is not None and e["commit"] <= sha_seq]
        return log[max(hits)[1]] if hits else None
    base_vf = _timestamp_key(version.get("valid_from"))
    valid_key = None if valid_at is None else _timestamp_key(valid_at)
    tx_key = None if tx_at is None else _timestamp_key(tx_at)
    hits = []
    for i, e in enumerate(log):
        if e.get("axis") == "commit":
            continue
        vf, tf = _timestamp_key(e.get("valid_from")), _timestamp_key(e.get("tx_from"))
        if vf < base_vf:
            continue
        if valid_key is not None and vf > valid_key:
            continue
        if tx_key is not None and tf > tx_key:
            continue
        hits.append((vf, tf, i))
    return log[max(hits)[2]] if hits else None


def _view_attrs(version: dict, *, sha_seq: "int | None" = None,
                valid_at: "str | None" = None,
                tx_at: "str | None" = None) -> dict:
    """A copy of ``version["attrs"]`` with the view's ``source_location``."""
    attrs = dict(version["attrs"])
    e = _loc_entry(version, sha_seq=sha_seq, valid_at=valid_at, tx_at=tx_at)
    if e is not None:
        if _LOC_KEY in e:
            attrs[_LOC_KEY] = e[_LOC_KEY]
        else:
            attrs.pop(_LOC_KEY, None)
    return attrs


def _loc_of(attrs: dict) -> tuple:
    return (_LOC_KEY in attrs, attrs.get(_LOC_KEY))


def _note_location(version: dict, attrs: dict, *, valid_time: str,
                   tx_time: str, commit_seq: "int | None") -> bool:
    """Record a location-only move of a materially unchanged fact.

    Appends a ``loc`` entry when the incoming ``source_location`` differs from
    what this run's own views (its commit, and its valid/tx instant) would
    otherwise show. Returns ``True`` when an entry was added.

    A snapshot older than the latest one this version was observed in (its
    ``seen`` valid time, or its newest valid-axis point) cannot know where its
    line stopped being true -- later builds at the old line left no entry -- so
    its move is kept on the commit axis only (``axis: "commit"``) and never
    overrides the valid-time view. ``seen`` itself is advanced here on every
    in-order observation.
    """
    new = _loc_of(attrs)
    known = [_timestamp_key(version.get("valid_from")), _timestamp_key(version.get("seen"))]
    known += [_timestamp_key(e.get("valid_from")) for e in version.get("loc") or ()
              if e.get("axis") != "commit"]
    latest = max(known)
    backfill = _timestamp_key(valid_time) < latest
    if _timestamp_key(valid_time) > latest:
        version["seen"] = valid_time
    stale = False
    if not backfill:
        stale = _loc_of(_view_attrs(version, valid_at=valid_time, tx_at=tx_time)) != new
    if not stale and commit_seq is not None:
        stale = _loc_of(_view_attrs(version, sha_seq=commit_seq)) != new
    if not stale:
        return False
    entry = {"commit": commit_seq, "valid_from": valid_time, "tx_from": tx_time}
    if backfill:
        entry["axis"] = "commit"
    if new[0]:
        entry[_LOC_KEY] = new[1]
    version.setdefault("loc", []).append(entry)
    return True


def _close_commit(version: dict, commit_seq: "int | None") -> None:
    """Close a version's commit interval, when commit tracking is active."""
    if (commit_seq is not None and "commit_from" in version
            and version.get("commit_to") is None):
        version["commit_to"] = commit_seq


def ingest(
    history: dict,
    graph: dict,
    *,
    valid_time: str | None = None,
    tx_time: str | None = None,
    policy: str = ConflictPolicy.TX_LATEST,
    scope_full: bool = True,
    commit: str | None = None,
) -> IngestReport:
    """Fold a freshly-built graph into the bitemporal history, in place.

    ``valid_time`` defaults to the current transaction time; pass a commit time
    (see :func:`git_commit_time`) for a meaningful valid axis. ``scope_full``
    (the default) treats ``graph`` as a complete snapshot of its scope, so facts
    that vanished are tombstoned; set it ``False`` for a partial/incremental
    update that must not tombstone unseen facts. ``commit`` (a git SHA) stamps
    this snapshot on the commit-ordinal axis so :func:`at_commit` can reconstruct
    it exactly, independent of commit dates.
    """
    tx_time = _timestamp_storage(tx_time or now_iso()) or ""
    valid_time = _timestamp_storage(valid_time or tx_time) or tx_time
    report = IngestReport()

    commit_seq: int | None = None
    if commit:
        commits = history.setdefault("commits", [])
        commit_seq = len(commits)
        commits.append({
            "seq": commit_seq, "sha": commit, "short": commit[:12],
            "valid_time": valid_time, "tx_time": tx_time,
        })

    nodes_in = {n["id"]: n for n in graph.get("nodes", []) if n.get("id")}
    edges_in = {edge_key(e): e for e in _edges_of(graph)}

    _ingest_bucket(
        history["nodes"], nodes_in, valid_time=valid_time, tx_time=tx_time,
        policy=policy, scope_full=scope_full, drop=_NON_MATERIAL_NODE,
        report=report, kind="node", commit_seq=commit_seq,
    )
    _ingest_bucket(
        history["edges"], edges_in, valid_time=valid_time, tx_time=tx_time,
        policy=policy, scope_full=scope_full, drop=_NON_MATERIAL_EDGE,
        report=report, kind="edge", commit_seq=commit_seq,
    )
    return report


def _contains(start: str | None, end: str | None, instant: str) -> bool:
    """Is ``instant`` inside the half-open interval ``[start, end)``?"""
    return (_timestamp_key(start) <= _timestamp_key(instant)
            and (end is None or _timestamp_key(instant) < _timestamp_key(end)))


def _visible(version: dict, valid_at: str, tx_at: str) -> bool:
    return (_contains(version.get("valid_from"), version.get("valid_to"), valid_at)
            and _contains(version.get("tx_from"), version.get("tx_to"), tx_at))


def as_of(history: dict, *, valid_at: str | None = None,
          tx_at: str | None = None) -> dict:
    """Materialize the graph as visible at (valid_at, tx_at) into graph.json form.

    Both instants default to now, yielding the current view. The result is a
    plain graph dict (``nodes`` + ``links``) that the rest of graphify can load.
    """
    at = _timestamp_storage(now_iso()) or ""
    valid_at = (_timestamp_storage(valid_at) or at) if valid_at is not None else at
    tx_at = (_timestamp_storage(tx_at) or at) if tx_at is not None else at

    nodes: list[dict] = []
    for versions in history.get("nodes", {}).values():
        hits = [v for v in versions if _visible(v, valid_at, tx_at)]
        if not hits:
            continue
        chosen = max(hits, key=lambda v: _timestamp_key(v.get("tx_from")))
        nodes.append(_view_attrs(chosen, valid_at=valid_at, tx_at=tx_at))

    links: list[dict] = []
    for versions in history.get("edges", {}).values():
        hits = [v for v in versions if _visible(v, valid_at, tx_at)]
        if not hits:
            continue
        chosen = max(hits, key=lambda v: _timestamp_key(v.get("tx_from")))
        links.append(_view_attrs(chosen, valid_at=valid_at, tx_at=tx_at))

    return {"nodes": nodes, "links": links, "directed": True, "multigraph": False}


def _resolve_commit_seq(history: dict, sha: str) -> int:
    """Map a full or short SHA to the ordinal of the newest run that recorded it.

    Raises ``KeyError`` when no ingested commit matches and ``ValueError`` when a
    short SHA is ambiguous across distinct commits.
    """
    commits = history.get("commits", [])
    matches = [c for c in commits if c.get("sha") == sha
               or (len(sha) >= 4 and str(c.get("sha", "")).startswith(sha))]
    if not matches:
        raise KeyError(f"no ingested commit matches {sha!r}")
    shas = {c["sha"] for c in matches}
    if len(shas) > 1:
        raise ValueError(
            f"ambiguous commit {sha!r}: matches {', '.join(sorted(s[:12] for s in shas))}")
    return max(c["seq"] for c in matches)  # newest run that recorded this commit


def _commit_visible(version: dict, seq: int) -> bool:
    cf = version.get("commit_from")
    if cf is None:
        return False
    ct = version.get("commit_to")
    return cf <= seq and (ct is None or seq < ct)


def at_commit(history: dict, sha: str) -> dict:
    """Materialize the graph exactly as it stood at git commit ``sha``.

    Uses the date-independent commit-ordinal axis: a fact is included when the
    commit's ordinal falls inside its ``[commit_from, commit_to)`` interval. This
    reconstructs a snapshot correctly even when commit dates collide or arrive
    out of order, which point-in-time (``as_of``) cannot guarantee. Only facts
    ingested with a ``commit`` stamp participate.
    """
    seq = _resolve_commit_seq(history, sha)

    def materialize(bucket: dict) -> list[dict]:
        out = []
        for versions in bucket.values():
            hits = [v for v in versions if _commit_visible(v, seq)]
            if hits:
                chosen = max(hits, key=lambda v: v.get("commit_from", -1))
                out.append(_view_attrs(chosen, sha_seq=seq))
        return out

    return {
        "nodes": materialize(history.get("nodes", {})),
        "links": materialize(history.get("edges", {})),
        "directed": True, "multigraph": False,
    }


def _parse_loc(loc: "str | None") -> "tuple[int, int] | None":
    """Parse a ``source_location`` (``L123`` or ``L123-L130``) to a 1-based line
    span ``(start, end)``; ``None`` when it carries no usable line number."""
    if not loc:
        return None
    nums = re.findall(r"\d+", str(loc))
    if not nums:
        return None
    start = int(nums[0])
    end = int(nums[1]) if len(nums) > 1 else start
    if end < start:
        start, end = end, start
    return (start, end)


def _blob_lines_at(repo_root: "str | Path", rel_path: str, sha: str) -> "list[str] | None":
    """Lines of ``rel_path`` as they stood at commit ``sha`` (``git show``), or
    ``None`` when the path did not exist there or git is unavailable."""
    try:
        # ``./`` makes git resolve the path relative to ``-C`` (the scan root the
        # caller passes as repo_root, matching source_file's base) instead of the
        # git repository root, which may sit above the scanned subtree.
        out = subprocess.run(
            ["git", "-C", str(repo_root), "show", f"{sha}:./{rel_path}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.splitlines()


def _worktree_lines(repo_root: "str | Path", rel_path: str) -> "list[str] | None":
    """Lines of ``rel_path`` from the working tree, or ``None`` if unreadable."""
    p = Path(repo_root) / rel_path
    try:
        return p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None


def _view(sha_seq: "int | None", valid_at: "str | None",
          tx_at: "str | None") -> dict:
    """Normalize a view request to ``_view_attrs`` keywords: a commit view, a
    valid/tx view with a missing instant filled with now, or the current view."""
    if sha_seq is not None:
        return {"sha_seq": sha_seq}
    if valid_at is not None or tx_at is not None:
        at = now_iso()
        return {"valid_at": _timestamp_key(valid_at or at),
                "tx_at": _timestamp_key(tx_at or at)}
    return {}


def _cite_version(versions: list[dict], *, sha_seq: "int | None",
                  valid_at: "str | None", tx_at: "str | None") -> "dict | None":
    """Pick the version of an entity to cite for the requested view.

    With ``sha_seq`` the commit-visible version wins; with a valid/tx instant the
    bitemporally visible one wins; otherwise the currently-live version. Returns
    the chosen version dict, or ``None`` when the entity is absent in that view.
    """
    if sha_seq is not None:
        hits = [v for v in versions if _commit_visible(v, sha_seq)]
        if hits:
            return max(hits, key=lambda v: v.get("commit_from", -1))
        return None
    if valid_at is not None or tx_at is not None:
        at = now_iso()
        query_valid = valid_at if valid_at is not None else at
        query_tx = tx_at if tx_at is not None else at
        query_valid_key = _timestamp_key(query_valid or at)
        query_tx_key = _timestamp_key(query_tx or at)
        hits = [v for v in versions if _visible(v, query_valid_key, query_tx_key)]
        if hits:
            return max(hits, key=lambda v: _timestamp_key(v.get("tx_from")))
        return None
    return _live(versions)


def _iter_cite_targets(history: dict, selector: str):
    """Yield ``(kind, entity_label, versions)`` for entities matching ``selector``
    (node id or any historical label, exact; edge key substring)."""
    for nid, versions in history.get("nodes", {}).items():
        labels = {v.get("attrs", {}).get("label") for v in versions}
        if selector == nid or selector in labels:
            latest_label = versions[-1]["attrs"].get("label") if versions else None
            yield ("node", latest_label or nid, versions)
    for key, versions in history.get("edges", {}).items():
        if selector in key:
            yield ("edge", key.replace(_SEP, " -> "), versions)


def cite(
    history: dict,
    selector: str,
    *,
    repo_root: "str | Path",
    sha: "str | None" = None,
    valid_at: "str | None" = None,
    tx_at: "str | None" = None,
    context: int = 0,
    max_entities: int = 50,
) -> list[dict]:
    """Return the source lines that back each fact matching ``selector``.

    "The lines that prove it": for every node/edge the selector names, resolve its
    ``source_file`` + ``source_location`` to actual text. With ``sha`` the text is
    read from that commit's git blob (the proof as it stood then) and the version
    cited is the one live at that commit; otherwise the working tree backs the
    currently-live version. ``context`` adds N lines on each side of the anchor.

    No source text is stored in the history: citations are resolved on demand and
    are therefore always consistent with the repo, and commit-accurate for a
    historical query. Each result carries ``text`` ``None`` when the file or line
    could not be resolved (file moved/deleted, path outside the repo), so a caller
    can report a graceful miss instead of failing.
    """
    sha_seq: int | None = None
    if sha is not None:
        sha_seq = _resolve_commit_seq(history, sha)
        full_sha = next((c["sha"] for c in history.get("commits", [])
                         if c["seq"] == sha_seq), sha)
    view = _view(sha_seq, valid_at, tx_at)
    results: list[dict] = []
    for kind, label, versions in _iter_cite_targets(history, selector):
        if len(results) >= max_entities:
            break
        ver = _cite_version(versions, sha_seq=sha_seq, valid_at=valid_at, tx_at=tx_at)
        if ver is None:
            results.append({"kind": kind, "entity": label, "file": None,
                            "line": None, "text": None, "source": None,
                            "reason": "not present in this view"})
            continue
        attrs = _view_attrs(ver, **view)
        rel = attrs.get("source_file")
        span = _parse_loc(attrs.get("source_location"))
        row = {"kind": kind, "entity": label, "file": rel,
               "line": span[0] if span else None, "text": None,
               "source": full_sha[:12] if sha is not None else "worktree"}
        if not rel or span is None:
            row["reason"] = "no source location recorded"
            results.append(row)
            continue
        lines = (_blob_lines_at(repo_root, rel, full_sha) if sha is not None
                 else _worktree_lines(repo_root, rel))
        if lines is None:
            row["reason"] = ("file absent at that commit" if sha is not None
                             else "file not found in work tree")
            results.append(row)
            continue
        start, end = span
        lo = max(1, start - context)
        hi = min(len(lines), end + context)
        if lo > len(lines):
            row["reason"] = "line past end of file at that commit"
            results.append(row)
            continue
        row["text"] = [{"n": n, "line": lines[n - 1]} for n in range(lo, hi + 1)]
        results.append(row)
    return results


def timeline(history: dict, selector: str) -> list[dict]:
    """Version history of the nodes/edges matching ``selector``.

    ``selector`` matches a node id exactly, a node ``label``, or any substring of
    an edge key (``source``/``target``/``relation``). Returns versions sorted by
    (entity, tx_from) with a compact, human-facing shape.
    """
    rows: list[dict] = []
    for nid, versions in history.get("nodes", {}).items():
        labels = {v.get("attrs", {}).get("label") for v in versions}
        if selector == nid or selector in labels:
            for v in versions:
                rows.append(_timeline_row("node", nid, v))
    for key, versions in history.get("edges", {}).items():
        if selector in key:
            for v in versions:
                rows.append(_timeline_row("edge", key.replace(_SEP, " -> "), v))
    rows.sort(key=lambda r: (r["entity"], _timestamp_key(r["tx_from"])))
    return rows


def _timeline_row(kind: str, entity: str, version: dict) -> dict:
    return {
        "kind": kind, "entity": entity,
        "valid_from": version.get("valid_from"), "valid_to": version.get("valid_to"),
        "tx_from": version.get("tx_from"), "tx_to": version.get("tx_to"),
        "confidence": version["attrs"].get("confidence"),
        "relation": version["attrs"].get("relation"),
        "open": _is_open(version),
    }


# ---------------------------------------------------------------------------
# external sqlite store
# ---------------------------------------------------------------------------
#
# ``history.json`` is loaded whole: fine for a repo, but a high-churn monorepo's
# history outgrows a single in-memory blob. ``export_sqlite`` writes the same
# versions into an indexed sqlite database so ``at_commit``/``as_of`` run as
# streamed, indexed row queries -- only the materialized view is held in memory,
# not the entire version log. The database is a derived cache: the JSON sidecar
# stays the source of truth, and the two reconstruct byte-identical graphs.

_SQLITE_SCHEMA = """
CREATE TABLE commits (
    seq INTEGER PRIMARY KEY, sha TEXT, short TEXT,
    valid_time TEXT, tx_time TEXT
);
CREATE TABLE versions (
    kind TEXT, entity TEXT,
    src TEXT, tgt TEXT,
    valid_from TEXT, valid_to TEXT,
    tx_from TEXT, tx_to TEXT,
    commit_from INTEGER, commit_to INTEGER,
    attrs TEXT,
    loc TEXT  -- the version's ``loc`` list as JSON, NULL when it has none
);
CREATE INDEX ix_commit ON versions (kind, commit_from, commit_to);
CREATE INDEX ix_valid ON versions (kind, valid_from, valid_to, tx_from, tx_to);
-- neighbourhood lookups: find the edges incident to a node without scanning the
-- whole version log (the subset-query case where sqlite beats loading the blob).
CREATE INDEX ix_src ON versions (src);
CREATE INDEX ix_tgt ON versions (tgt);
"""


def export_sqlite(history: dict, db_path: "str | Path") -> dict:
    """Write ``history`` into a fresh indexed sqlite store at ``db_path``.

    Overwrites any existing file. Returns a small summary (row/commit counts).
    """
    import sqlite3

    p = Path(db_path)
    if p.exists():
        p.unlink()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p))
    try:
        con.executescript(_SQLITE_SCHEMA)
        con.executemany(
            "INSERT INTO commits VALUES (?,?,?,?,?)",
            [(c.get("seq"), c.get("sha"), c.get("short"),
              _timestamp_storage(c.get("valid_time")),
              _timestamp_storage(c.get("tx_time")))
             for c in history.get("commits", [])],
        )
        rows = 0
        insert = "INSERT INTO versions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
        for kind, bucket in (("node", history.get("nodes", {})),
                             ("edge", history.get("edges", {}))):
            batch = []
            for entity, versions in bucket.items():
                if kind == "edge":
                    parts = entity.split(_SEP)
                    src = parts[0] if len(parts) > 0 else None
                    tgt = parts[1] if len(parts) > 1 else None
                else:
                    src = tgt = None
                for v in versions:
                    # Normalize the version-row boundaries to UTC on the way in, the
                    # same as the commits table above, so a legacy history whose rows
                    # still carry non-UTC offsets is compared correctly by the raw
                    # string range queries in _vis_sql / as_of_sqlite (the query side
                    # is already normalized). Without this the JSON and SQLite paths
                    # disagree for offset instants, which is the whole point of #6404.
                    batch.append((
                        kind, entity, src, tgt,
                        _timestamp_storage(v.get("valid_from")), _timestamp_storage(v.get("valid_to")),
                        _timestamp_storage(v.get("tx_from")), _timestamp_storage(v.get("tx_to")),
                        v.get("commit_from"), v.get("commit_to"),
                        json.dumps(v["attrs"], separators=(",", ":")),
                        (json.dumps(v["loc"], separators=(",", ":"))
                         if v.get("loc") else None),
                    ))
                    if len(batch) >= 2000:
                        con.executemany(insert, batch)
                        rows += len(batch)
                        batch = []
            if batch:
                con.executemany(insert, batch)
                rows += len(batch)
        con.commit()
    finally:
        con.close()
    return {"versions": rows, "commits": len(history.get("commits", []))}


def _resolve_commit_seq_sqlite(con, sha: str) -> int:
    rows = con.execute(
        "SELECT seq, sha FROM commits WHERE sha = ? OR (length(?) >= 4 AND sha LIKE ?)",
        (sha, sha, sha + "%"),
    ).fetchall()
    if not rows:
        raise KeyError(f"no ingested commit matches {sha!r}")
    shas = {r[1] for r in rows}
    if len(shas) > 1:
        raise ValueError(
            f"ambiguous commit {sha!r}: matches {', '.join(sorted(s[:12] for s in shas))}")
    return max(r[0] for r in rows)


# Columns every materializing query selects after ``entity``; ``{loc}`` is
# ``loc``, or ``NULL`` for a store exported before that column existed.
_ROW_COLS = "attrs, valid_from, {loc}"


def _row_cols(con) -> str:
    cols = {r[1] for r in con.execute("PRAGMA table_info(versions)")}
    return _ROW_COLS.format(loc="loc" if "loc" in cols else "NULL")


def _row_attrs(row: tuple, view: dict) -> dict:
    """Decode one chosen ``(attrs, valid_from, loc)`` row into the view's attrs,
    through the same overlay as the JSON path."""
    attrs_json, valid_from, loc_json = row
    version = {"attrs": json.loads(attrs_json), "valid_from": valid_from,
               "loc": json.loads(loc_json) if loc_json else None}
    return _view_attrs(version, **view)


def _chosen_rows(rows) -> dict:
    """Collapse ordered ``(entity, attrs, valid_from, loc, rank)`` rows to one row
    per entity -- the highest-rank row wins (rows arrive ascending by rank)."""
    chosen: dict[str, tuple] = {}
    for entity, attrs_json, valid_from, loc_json, _rank in rows:
        chosen[entity] = (attrs_json, valid_from, loc_json)  # higher rank overwrites
    return chosen


def _materialize_sqlite(rows, view: dict) -> list[dict]:
    return [_row_attrs(r, view) for r in _chosen_rows(rows).values()]


def at_commit_sqlite(db_path: "str | Path", sha: str) -> dict:
    """``at_commit`` against the sqlite store: an indexed, streamed query that
    never loads the whole version log. Equivalent to :func:`at_commit`."""
    import sqlite3

    con = sqlite3.connect(str(db_path))
    try:
        seq = _resolve_commit_seq_sqlite(con, sha)
        cols = _row_cols(con)

        def materialize(kind: str) -> list[dict]:
            cur = con.execute(
                f"SELECT entity, {cols}, commit_from FROM versions "
                "WHERE kind = ? AND commit_from IS NOT NULL AND commit_from <= ? "
                "AND (commit_to IS NULL OR ? < commit_to) "
                "ORDER BY entity, commit_from",
                (kind, seq, seq),
            )
            return _materialize_sqlite(cur, {"sha_seq": seq})

        return {"nodes": materialize("node"), "links": materialize("edge"),
                "directed": True, "multigraph": False}
    finally:
        con.close()


def _vis_sql(view: dict) -> "tuple[str, list, str]":
    """Build the SQL visibility predicate, bind params, and the rank column that
    picks among several visible versions, for a :func:`_view` view."""
    if "sha_seq" in view:
        seq = view["sha_seq"]
        return ("commit_from IS NOT NULL AND commit_from <= ? "
                "AND (commit_to IS NULL OR ? < commit_to)",
                [seq, seq], "commit_from")
    if "valid_at" in view:
        v, t = view["valid_at"], view["tx_at"]
        return ("(valid_from IS NULL OR valid_from <= ?) "
                "AND (valid_to IS NULL OR ? < valid_to) "
                "AND (tx_from IS NULL OR tx_from <= ?) "
                "AND (tx_to IS NULL OR ? < tx_to)",
                [v, v, t, t], "tx_from")
    # current/live view: both intervals open.
    return ("valid_to IS NULL AND tx_to IS NULL", [], "tx_from")


def neighbors(history: dict, node_id: str, *, sha: "str | None" = None,
              valid_at: "str | None" = None, tx_at: "str | None" = None) -> dict:
    """The subgraph incident to ``node_id`` in a chosen view (a subset query).

    Returns ``{"node", "edges", "neighbors"}``: the node's own attrs, the edges
    touching it, and the adjacent nodes, each as visible at the requested commit
    (``sha``), valid/transaction instant, or -- by default -- now. The JSON path
    still scans the edge log; :func:`neighbors_sqlite` answers the same from an
    index without loading the whole history.
    """
    sha_seq = _resolve_commit_seq(history, sha) if sha is not None else None
    view = _view(sha_seq, valid_at, tx_at)

    def pick(versions: list[dict]) -> "dict | None":
        return _cite_version(versions, sha_seq=sha_seq, valid_at=view.get("valid_at"),
                             tx_at=view.get("tx_at"))

    edges: list[dict] = []
    nbr_ids: set[str] = set()
    for key, versions in history.get("edges", {}).items():
        parts = key.split(_SEP)
        if len(parts) < 2 or (parts[0] != node_id and parts[1] != node_id):
            continue
        v = pick(versions)
        if v is None:
            continue
        edges.append(_view_attrs(v, **view))
        nbr_ids.add(parts[1] if parts[0] == node_id else parts[0])

    node_versions = history.get("nodes", {}).get(node_id)
    node_v = pick(node_versions) if node_versions else None
    nbrs: list[dict] = []
    for nid in sorted(nbr_ids):
        nv = history.get("nodes", {}).get(nid)
        chosen = pick(nv) if nv else None
        if chosen is not None:
            nbrs.append(_view_attrs(chosen, **view))
    return {"node": _view_attrs(node_v, **view) if node_v else None,
            "edges": edges, "neighbors": nbrs}


def neighbors_sqlite(db_path: "str | Path", node_id: str, *,
                     sha: "str | None" = None, valid_at: "str | None" = None,
                     tx_at: "str | None" = None) -> dict:
    """``neighbors`` from the sqlite store: an indexed subset query that reads
    only the edges incident to ``node_id`` and their endpoints, never the whole
    version log. Equivalent result to :func:`neighbors`."""
    import sqlite3

    con = sqlite3.connect(str(db_path))
    try:
        sha_seq = _resolve_commit_seq_sqlite(con, sha) if sha is not None else None
        view = _view(sha_seq, valid_at, tx_at)
        vis, vp, rank = _vis_sql(view)
        cols = _row_cols(con)

        edge_rows = con.execute(
            f"SELECT entity, {cols}, {rank} FROM versions "
            f"WHERE kind = 'edge' AND (src = ? OR tgt = ?) AND {vis} "
            f"ORDER BY entity, {rank}",
            [node_id, node_id, *vp],
        )
        chosen_edges = _chosen_rows(edge_rows)
        edges = [_row_attrs(r, view) for r in chosen_edges.values()]
        nbr_ids = set()
        for key in chosen_edges:
            parts = key.split(_SEP)
            if len(parts) >= 2:
                nbr_ids.add(parts[1] if parts[0] == node_id else parts[0])

        ids = [node_id, *sorted(nbr_ids)]
        placeholders = ",".join("?" * len(ids))
        node_rows = con.execute(
            f"SELECT entity, {cols}, {rank} FROM versions "
            f"WHERE kind = 'node' AND entity IN ({placeholders}) AND {vis} "
            f"ORDER BY entity, {rank}",
            [*ids, *vp],
        )
        chosen_nodes = _chosen_rows(node_rows)
        node_row = chosen_nodes.get(node_id)
        nbrs = [_row_attrs(chosen_nodes[i], view) for i in sorted(nbr_ids)
                if i in chosen_nodes]
        return {"node": _row_attrs(node_row, view) if node_row else None,
                "edges": edges, "neighbors": nbrs}
    finally:
        con.close()


def as_of_sqlite(db_path: "str | Path", *, valid_at: "str | None" = None,
                 tx_at: "str | None" = None) -> dict:
    """``as_of`` against the sqlite store (indexed, streamed). Equivalent to
    :func:`as_of`."""
    import sqlite3

    at = _timestamp_storage(now_iso()) or ""
    valid_at = (_timestamp_storage(valid_at) or at) if valid_at is not None else at
    tx_at = (_timestamp_storage(tx_at) or at) if tx_at is not None else at
    view = {"valid_at": valid_at, "tx_at": tx_at}
    con = sqlite3.connect(str(db_path))
    try:
        cols = _row_cols(con)

        def materialize(kind: str) -> list[dict]:
            cur = con.execute(
                f"SELECT entity, {cols}, tx_from FROM versions "
                "WHERE kind = ? "
                "AND (valid_from IS NULL OR valid_from <= ?) "
                "AND (valid_to IS NULL OR ? < valid_to) "
                "AND (tx_from IS NULL OR tx_from <= ?) "
                "AND (tx_to IS NULL OR ? < tx_to) "
                "ORDER BY entity, tx_from",
                (kind, valid_at, valid_at, tx_at, tx_at),
            )
            return _materialize_sqlite(cur, view)

        return {"nodes": materialize("node"), "links": materialize("edge"),
                "directed": True, "multigraph": False}
    finally:
        con.close()


def stats(history: dict) -> dict:
    """Summary counts over the history store."""
    def count(bucket: dict) -> tuple[int, int, int]:
        entities = len(bucket)
        versions = sum(len(v) for v in bucket.values())
        live = sum(1 for v in bucket.values()
                   if any(ver.get("tx_to") is None and ver.get("valid_to") is None
                          for ver in v))
        return entities, versions, live
    n_ent, n_ver, n_live = count(history.get("nodes", {}))
    e_ent, e_ver, e_live = count(history.get("edges", {}))
    return {
        "schema": history.get("schema", SCHEMA),
        "node_entities": n_ent, "node_versions": n_ver, "node_live": n_live,
        "node_tombstoned": n_ent - n_live,
        "edge_entities": e_ent, "edge_versions": e_ver, "edge_live": e_live,
        "edge_tombstoned": e_ent - e_live,
        "commits": len(history.get("commits", [])),
    }
