"""Cross-file call resolution for PowerScript.

The per-file extractor resolves calls it can see inside the file: own-object
methods, the in-file ancestor chain, embedded controls, and ``super::``.
Everything else arrives here as a ``raw_call``.

PowerBuilder has no module system: a bare ``of_foo()`` calls the object's own
method, and a qualified ``obj.of_foo()`` calls a method on a typed variable.
Only the first form is resolvable by name, and only when exactly one callable
in the corpus carries that name -- the same uniqueness rule graphify's Pascal
and COBOL passes use. Member calls are left alone: resolving them needs
receiver typing (``lnv_attr.dw_x.method()``), which is a later pass, and a
wrong guess is worse than a missing edge.
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

LANGUAGE = "powerscript"


def _base_name(label: str) -> str:
    label = label.strip()
    if label.endswith("()"):
        label = label[:-2]
    if "." in label:
        label = label.rsplit(".", 1)[1]
    return label.lower()


def resolve_powerscript_calls(
    per_file: list[dict], all_nodes: list[dict], all_edges: list[dict]
) -> None:
    """Link unresolved PowerScript calls to the unique callable of that name."""
    callable_ids: set[str] = set()
    by_name: dict[str, list[str]] = defaultdict(list)
    for node in all_nodes:
        metadata = node.get("metadata")
        if not isinstance(metadata, dict) or metadata.get("language") != LANGUAGE:
            continue
        if not node.get("_callable"):
            continue
        nid = node.get("id")
        if not nid:
            continue
        callable_ids.add(nid)
        by_name[_base_name(str(node.get("label", "")))].append(nid)

    if not callable_ids:
        return

    owner_of: dict[str, str] = {}
    ancestors: dict[str, str] = {}
    node_by_id: dict[str, dict] = {}
    type_by_label: dict[str, str] = {}
    label_counts: dict[str, int] = defaultdict(int)
    for node in all_nodes:
        nid = node.get("id")
        if not nid:
            continue
        node_by_id[nid] = node
        metadata = node.get("metadata")
        if isinstance(metadata, dict) and metadata.get("language") == LANGUAGE \
                and metadata.get("kind") == "type" and node.get("source_file"):
            label_counts[str(node.get("label", "")).lower()] += 1
    for node in all_nodes:
        metadata = node.get("metadata")
        if isinstance(metadata, dict) and metadata.get("language") == LANGUAGE \
                and metadata.get("kind") == "type" and node.get("source_file"):
            label = str(node.get("label", "")).lower()
            if label_counts[label] == 1:
                type_by_label[label] = node["id"]
    existing: set[tuple[str, str]] = set()
    for edge in all_edges:
        source, target = edge.get("source"), edge.get("target")
        relation = edge.get("relation")
        if not isinstance(source, str) or not isinstance(target, str):
            continue
        if relation == "calls":
            existing.add((source, target))
        elif relation in ("method", "contains") and target in callable_ids:
            owner_of.setdefault(target, source)
        elif relation == "inherits":
            ancestors.setdefault(source, target)

    def _walk_ancestors(owner: str, name: str) -> str | None:
        seen: set[str] = set()
        current = ancestors.get(owner)
        while current and current not in seen:
            seen.add(current)
            for candidate in by_name.get(name, ()):
                if owner_of.get(candidate) == current:
                    return candidate
            following = ancestors.get(current)
            if following is None:
                # A base declared in another file arrives as a sourceless stub
                # whose `inherits` edge is the only link. Follow it by label to
                # the one real type of that name, exactly as the corpus-level
                # stub rewire does.
                label = str(node_by_id.get(current, {}).get("label", "")).lower()
                following = type_by_label.get(label)
            current = following
        return None

    def _edge(caller: str, target: str, call: dict) -> None:
        if caller == target or (caller, target) in existing:
            return
        existing.add((caller, target))
        all_edges.append({
            "source": caller,
            "target": target,
            "relation": "calls",
            "context": "cross_file_call",
            "confidence": "INFERRED",
            "confidence_score": 0.8,
            "source_file": call.get("source_file", ""),
            "source_location": call.get("source_location"),
            "weight": 1.0,
        })

    for result in per_file:
        for call in result.get("raw_calls", ()) or ():
            if call.get("language") != LANGUAGE:
                continue
            caller = call.get("caller_nid")
            callee = str(call.get("callee", "")).strip()
            if not isinstance(caller, str) or not callee:
                continue
            name = _base_name(callee)
            if not name:
                continue

            if str(call.get("receiver", "")).lower() == "super":
                owner = owner_of.get(caller)
                target = _walk_ancestors(owner, name) if owner else None
                if target:
                    _edge(caller, target, call)
                continue

            if call.get("is_member_call"):
                # Needs receiver typing; the per-file pass already handled the
                # `this`/control cases it could prove.
                continue

            candidates = by_name.get(name, ())
            if len(candidates) == 1:
                _edge(caller, candidates[0], call)
