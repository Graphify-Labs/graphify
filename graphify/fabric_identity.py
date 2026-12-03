"""Fabric object identity: one node per warehouse object and per Fabric item.

Why this pass exists
--------------------
Several extractors mint a node for the *same* physical object under different
ids, and nothing downstream reconciles them:

* The SQL extractor mints a table's DDL node as ``make_id(<file stem>, name)``,
  but every reference to that table from a stored procedure, view or dataflow
  becomes a sourceless stub ``make_id(name)``. The DDL node therefore never
  carries the ``writes_to`` / ``reads_from`` edges; the stub does.
* A Fabric item's ``.platform`` node (``Report: X``) and the stub other
  extractors mint when they reference the item by name end up as two nodes.
* A 3-part reference that the SQL extractor's ``default_catalog`` does not cover
  (``SI_SQLandia.stg.x`` minted by another extractor) splits from ``stg.x``.

Label-based lookups (``get_node`` / ``neighbors`` / ``shortest_path``) take the
first matching node, so roughly half of the lineage questions about a table
resolved to the DDL twin and answered "no writers" — wrong, not just empty.

``build``'s generic dedup deliberately does not merge code nodes by label
(same-named symbols in different files are different things, #1205). Warehouse
objects are different: ``ods.Ampliaciones_Consolidado`` names ONE table no
matter which file mentions it. This pass applies that rule only to labels that
parse as ``[catalog.]schema.object`` with a configured schema, or as a known
``<ItemType>: <name>`` Fabric item, and only for repos that opt in.

It runs on the fully built graph (after ``build`` / ``build_merge``, before
clustering), so it sees the whole graph on incremental runs too, and it is
idempotent: running it on an already-canonical graph changes nothing.

Opt-in, per repo, via ``.graphifyconfig.json``::

    {
      "default_catalog": "SI_SQLandia",
      "fabric_identity": {
        "warehouse_schemas": ["stg", "ods", "dm", "ai", "dbo", "ops", "exe"],
        "catalog_aliases": ["Final_Final_V4"]
      }
    }

``default_catalog`` plus ``catalog_aliases`` are the catalogs whose 3-part names
are folded onto ``schema.object``. A 3-part name with any other catalog (a
different warehouse) is left alone: same schema and name in another warehouse
is a different object.
"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from pathlib import PurePosixPath

import networkx as nx

# Fabric item node prefixes minted by fabric_config / pbir / tmdl / powerquery.
ITEM_TYPES: tuple[str, ...] = (
    "Report", "SemanticModel", "Dataflow", "DataPipeline", "Notebook",
    "Warehouse", "Lakehouse",
)
_ITEM_RE = re.compile(r"^(%s):\s*(.+?)\s*$" % "|".join(ITEM_TYPES))
_COLUMN_RE = re.compile(r"^(?P<name>[^\[]+)\[(?P<col>[^\]]+)\]$")
# Relations that lose to a specific relation when two edges land on one node
# pair (mirrors build._GENERIC_RELATIONS).
_GENERIC_RELATIONS = frozenset({"references", "uses", "mentions"})
_DEFINITION_DIRS = frozenset({"tables", "views", "procedures", "functions"})
_NEVER_INHERIT = frozenset({
    "id", "label", "norm_label", "_origin", "community", "type",
    "source_file", "source_location", "file_type", "aliases",
})


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().strip()


def _strip_brackets(part: str) -> str:
    part = part.strip()
    if len(part) >= 2 and part[0] == "[" and part[-1] == "]":
        return part[1:-1].strip()
    return part


def _split_ident(label: str) -> list[str] | None:
    """Split on dots that are not inside ``[...]``; None if brackets don't balance."""
    parts: list[str] = []
    buf: list[str] = []
    i = 0
    while i < len(label):
        ch = label[i]
        if ch == "[":
            j = label.find("]", i)
            if j < 0:
                return None
            buf.append(label[i:j + 1])
            i = j + 1
            continue
        if ch == ".":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


class IdentityConfig:
    def __init__(self, warehouse_schemas, catalogs):
        self.schemas = {_fold(s) for s in warehouse_schemas if isinstance(s, str) and s}
        self.catalogs = {_fold(c) for c in catalogs if isinstance(c, str) and c}

    @classmethod
    def from_repo_config(cls, data: dict) -> "IdentityConfig | None":
        """Build from a parsed ``.graphifyconfig.json``; None when not opted in."""
        block = data.get("fabric_identity") if isinstance(data, dict) else None
        if not isinstance(block, dict):
            return None
        schemas = block.get("warehouse_schemas") or []
        if not isinstance(schemas, list) or not schemas:
            return None
        catalogs = list(block.get("catalog_aliases") or [])
        if isinstance(data.get("default_catalog"), str):
            catalogs.append(data["default_catalog"])
        return cls(schemas, catalogs)


def object_key(label: str, node: dict, cfg: IdentityConfig) -> tuple | None:
    """Canonical identity of a node, or None if it is not a Fabric object.

    Returns ``("item", type, name)`` for ``Report: X`` style labels and
    ``("obj", schema, name, is_proc, column)`` for warehouse objects.
    """
    if not isinstance(label, str) or not label or node.get("_callable"):
        return None
    m = _ITEM_RE.match(label)
    if m:
        return ("item", m.group(1), _fold(m.group(2)))
    if "/" in label or "\\" in label:
        return None
    source_file = node.get("source_file") or ""
    if source_file and PurePosixPath(source_file.replace("\\", "/")).name == label:
        return None  # a file node (``X.sql``), not the object it defines
    is_proc = label.endswith("()")
    text = label[:-2] if is_proc else label
    parts = _split_ident(text)
    if parts is None or len(parts) not in (2, 3) or any(not p.strip() for p in parts):
        return None
    if len(parts) == 3:
        if _fold(_strip_brackets(parts[0])) not in cfg.catalogs:
            return None
        parts = parts[1:]
    schema = _fold(_strip_brackets(parts[0]))
    if schema not in cfg.schemas:
        return None
    last = parts[1].strip()
    column = None
    if not last.startswith("["):
        cm = _COLUMN_RE.match(last)
        if cm:
            last, column = cm.group("name"), _fold(cm.group("col"))
    name = _fold(_strip_brackets(last))
    if not name:
        return None
    return ("obj", schema, name, is_proc, column)


def _is_definer(node: dict, key: tuple) -> bool:
    """True when the node's own file is where the object/item is defined."""
    source_file = (node.get("source_file") or "").replace("\\", "/")
    if not source_file:
        return False
    path = PurePosixPath(source_file)
    if key[0] == "item":
        # <name>.<Type>/.platform, or any file inside the <name>.<Type> folder.
        folder = f"{key[2]}.{_fold(key[1])}"
        return path.name == ".platform" and _fold(path.parent.name) == folder
    _, _schema, name, _is_proc, column = key
    if column is not None:
        return False  # columns follow their table; never anchor on their own
    return _fold(path.stem) == name and bool(_DEFINITION_DIRS & {_fold(p) for p in path.parts})


def _degree(G: nx.Graph, nid) -> int:
    return G.degree(nid)


def _pick_survivor(G: nx.Graph, ids: list, key: tuple) -> tuple[object | None, str]:
    """(survivor, reason) — survivor None means the group is ambiguous."""
    nodes = {nid: G.nodes[nid] for nid in ids}
    definers = [nid for nid in ids if _is_definer(nodes[nid], key)]
    if len(definers) == 1:
        return definers[0], "definer"
    if len(definers) > 1:
        return None, "several definitions"
    anchored = [nid for nid in ids if nodes[nid].get("source_file")]
    anchor_files = {nodes[nid].get("source_file") for nid in anchored}
    if len(anchor_files) > 1:
        return None, "several sourced nodes, none defines it"
    if anchored:
        return sorted(anchored, key=lambda n: (-_degree(G, n), str(n)))[0], "only sourced node"

    def _stub_rank(nid):
        label = nodes[nid].get("label") or ""
        parts = _split_ident(label[:-2] if label.endswith("()") else label) or []
        return (len(parts) == 3, -_degree(G, nid), str(nid))

    return sorted(ids, key=_stub_rank)[0], "stubs only"


def _move_edge(G: nx.Graph, survivor, other, data: dict, loser, stats: dict) -> None:
    if other == survivor or other == loser:
        return  # would be a self-loop after the merge
    data = dict(data)
    if data.get("_src") == loser:
        data["_src"] = survivor
    if data.get("_tgt") == loser:
        data["_tgt"] = survivor
    if G.has_edge(survivor, other):
        existing = G.edges[survivor, other]
        stats["edge_collisions"] += 1
        if not (existing.get("relation") in _GENERIC_RELATIONS
                and data.get("relation") not in _GENERIC_RELATIONS):
            return
    G.add_edge(survivor, other, **data)
    stats["edges_rewired"] += 1


def _merge_into(G: nx.Graph, survivor, loser, stats: dict) -> None:
    if G.is_directed():
        for _, v, data in list(G.out_edges(loser, data=True)):
            _move_edge_directed(G, survivor, v, data, loser, stats, outgoing=True)
        for u, _, data in list(G.in_edges(loser, data=True)):
            _move_edge_directed(G, survivor, u, data, loser, stats, outgoing=False)
    else:
        for _, v, data in list(G.edges(loser, data=True)):
            _move_edge(G, survivor, v, data, loser, stats)
    s_attrs = G.nodes[survivor]
    l_attrs = G.nodes[loser]
    loser_label = l_attrs.get("label")
    if loser_label and loser_label != s_attrs.get("label"):
        aliases = set(s_attrs.get("aliases") or [])
        aliases.add(loser_label)
        s_attrs["aliases"] = sorted(aliases)[:20]
    for k, v in l_attrs.items():
        # Fill gaps only; never import identity/provenance from the folded node
        # (a stub's `type: namespace` would brand the DDL table a stub).
        if k in _NEVER_INHERIT:
            continue
        if k not in s_attrs or s_attrs[k] in (None, ""):
            s_attrs[k] = v
    G.remove_node(loser)
    stats["nodes_removed"] += 1


def _move_edge_directed(G, survivor, other, data, loser, stats, *, outgoing: bool) -> None:
    if other == survivor or other == loser:
        return
    u, v = (survivor, other) if outgoing else (other, survivor)
    if G.has_edge(u, v):
        existing = G.edges[u, v]
        stats["edge_collisions"] += 1
        if not (existing.get("relation") in _GENERIC_RELATIONS
                and data.get("relation") not in _GENERIC_RELATIONS):
            return
    G.add_edge(u, v, **dict(data))
    stats["edges_rewired"] += 1


def canonicalize_graph(G: nx.Graph, cfg: IdentityConfig, *, max_examples: int = 10) -> dict:
    """Merge every group of nodes that name the same Fabric object, in place.

    Returns stats: groups seen with >1 node, groups merged, nodes removed,
    edges rewired, edge collisions, and up to ``max_examples`` ambiguous keys.
    """
    groups: dict[tuple, list] = defaultdict(list)
    for nid, attrs in G.nodes(data=True):
        key = object_key(attrs.get("label"), attrs, cfg)
        if key is not None:
            groups[key].append(nid)

    stats = {"groups_split": 0, "groups_merged": 0, "nodes_removed": 0,
             "edges_rewired": 0, "edge_collisions": 0, "ambiguous": 0,
             "ambiguous_examples": []}
    # Fixed processing order so the result does not depend on node insertion order.
    for key in sorted(groups, key=lambda k: tuple(str(x) for x in k)):
        ids = sorted(groups[key], key=str)
        if len(ids) < 2:
            continue
        stats["groups_split"] += 1
        survivor, reason = _pick_survivor(G, ids, key)
        if survivor is None:
            stats["ambiguous"] += 1
            if len(stats["ambiguous_examples"]) < max_examples:
                stats["ambiguous_examples"].append(
                    {"key": "/".join(str(x) for x in key if x not in (None, False)),
                     "reason": reason, "nodes": len(ids)})
            continue
        for loser in ids:
            if loser != survivor:
                _merge_into(G, survivor, loser, stats)
        stats["groups_merged"] += 1
    return stats
