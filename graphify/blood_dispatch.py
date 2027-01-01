"""Blood call dispatch: place the qualified calls the tree-sitter extractor saw
but could not bind by name alone.

The AST extractor (:mod:`graphify.extractors.blood_ts`) keeps the full dotted
path of a member/path call (``blood_path``) instead of only its last segment.
This pass turns that path into a ``calls`` edge:

- **function on a type** -- ``Cart.new(2)``: the receiver ``Cart`` names a type
  whose methods are in the graph, so the call binds to that type's ``.new()``
  method.
- **free function by its namespace path** -- ``std.num.by_key(x)``: the leading
  segments name a namespace, so the call binds to the ``by_key`` declared in it
  (matched through the ``contains`` edge the namespace node owns).

Both bind only when the target is unambiguous -- one candidate across the
corpus, or, failing that, one in the caller's own file -- because a wrong edge is
worse than a missing one. A receiver that is not a pure identifier path
(``names().contains(x)``, a method on a local value) carries no ``blood_path``
and is left for a future methods-on-values pass, and ``cart.total()`` /
``self.foo()`` do not match any namespace so they are left alone here too.

Registered in :mod:`graphify.extract` and run by the shared language-resolver
driver, with the signature ``(per_file, all_nodes, all_edges) -> None``.
"""
from __future__ import annotations

from collections import defaultdict

from .rcfile import effective_suffix


def _is_blood_file(source_file: object) -> bool:
    return bool(source_file) and effective_suffix(str(source_file)) == ".blood"


def resolve_blood_dispatch_calls(
    per_file: list[dict], all_nodes: list[dict], all_edges: list[dict]
) -> None:
    """Bind ``Cart.new()`` / ``std.num.by_key()`` style calls; see module docs."""
    label_of: dict[str, str] = {}
    is_blood: set[str] = set()
    file_of: dict[str, str] = {}
    free_fns: dict[str, set[str]] = defaultdict(set)   # bare name -> fn node ids
    bare_named: dict[str, set[str]] = defaultdict(set)  # label -> ids (types, ...)
    for n in all_nodes:
        nid = n.get("id")
        if not nid:
            continue
        label = n.get("label", "")
        label_of[nid] = label
        if not _is_blood_file(n.get("source_file")):
            continue
        is_blood.add(nid)
        file_of[nid] = str(n["source_file"])
        if label.endswith("()") and not label.startswith("."):
            free_fns[label[:-2]].add(nid)
        elif label and "(" not in label and not label.startswith("."):
            bare_named[label].add(nid)
    if not is_blood:
        return

    # owner id -> method name -> method node ids (from `method` edges); and each
    # declared node -> the container that holds it (from `contains` edges), used
    # to match a namespace path to the function declared under it.
    methods_of: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    container_of: dict[str, str] = {}
    for e in all_edges:
        rel = e.get("relation")
        src, tgt = e.get("source"), e.get("target")
        if rel == "method" and src in is_blood:
            lbl = label_of.get(tgt, "")
            if lbl.startswith(".") and lbl.endswith("()"):
                methods_of[src][lbl[1:-2]].add(tgt)
        elif rel == "contains" and tgt in is_blood:
            container_of[tgt] = src

    # Keep different source lines for the build's also_seen evidence, while
    # leaving a site already resolved by another pass alone.
    existing = {
        (e["source"], e["target"], e.get("source_file"), e.get("source_location"))
        for e in all_edges
        if e.get("relation") in ("calls", "indirect_call")
        and e.get("source") and e.get("target")
    }

    def choose(cands: set[str], caller: str) -> str | None:
        """One target, globally unique or, failing that, unique in the caller's
        own file. No self-edge, and nothing when the choice is ambiguous."""
        cands = {c for c in cands if c != caller}
        if len(cands) == 1:
            return next(iter(cands))
        if len(cands) > 1:
            same = {c for c in cands if file_of.get(c) == file_of.get(caller)}
            if len(same) == 1:
                return next(iter(same))
        return None

    added: list[dict] = []
    for result in per_file:
        for rc in result.get("raw_calls", []):
            if not rc.get("is_member_call"):
                continue
            segs = rc.get("blood_path")
            callee = rc.get("callee")
            caller = rc.get("caller_nid")
            if not segs or len(segs) < 2 or not callee or caller not in is_blood:
                continue
            receiver_last = segs[-2]
            target = None
            # function on a type: Cart.new -> the `.new()` of the type `Cart`.
            # When qualified (`std.a.Cart.new`), constrain `Cart` to the type
            # declared in namespace `std.a` instead of mixing all same-named types.
            if receiver_last[:1].isupper():
                cands: set[str] = set()
                if len(segs) >= 3:
                    type_ns = ".".join(segs[:-2])
                    type_nodes = [
                        tnid for tnid in bare_named.get(receiver_last, ())
                        if label_of.get(container_of.get(tnid, ""), "") == type_ns
                    ]
                else:
                    type_nodes = list(bare_named.get(receiver_last, ()))
                for tnid in type_nodes:
                    cands |= methods_of.get(tnid, {}).get(callee, set())
                target = choose(cands, caller)
            # free function by namespace path: std.num.by_key -> `by_key` declared
            # in the namespace `std.num` (the node that `contains` it).
            if target is None:
                namespace = ".".join(segs[:-1])
                cands = {
                    f for f in free_fns.get(callee, ())
                    if label_of.get(container_of.get(f, ""), "") == namespace
                }
                target = choose(cands, caller)
            if target is None:
                continue
            site = (caller, target, rc.get("source_file"), rc.get("source_location"))
            if site in existing:
                continue
            existing.add(site)
            added.append({
                "source": caller, "target": target, "relation": "calls",
                "confidence": "INFERRED", "context": "call",
                "source_file": rc.get("source_file"),
                "source_location": rc.get("source_location"),
                "weight": 1.0,
            })
    all_edges.extend(added)
