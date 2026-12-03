"""Golden questions: check that a built graph still answers known questions.

Each case names a label and what an agent must see when it looks that label up
the way the MCP tools do (`serve._find_node(...)[0]`, i.e. the node a
`get_node` / `neighbors` call actually lands on). That is the point: a graph can
contain the right edge on a twin node and still answer the question wrongly.

Golden file (JSON, no extra dependencies)::

    {"cases": [
      {"id": "ampliaciones-writer",
       "label": "ods.Ampliaciones_Consolidado",
       "expect": {"edge": {"relation": "writes_to", "direction": "in",
                           "other": "ods.sp_SI_ODS_Consolidados_Full()"}}},
      {"id": "voc-sp-exists", "label": "ods.sp_SI_ODS_VOC_HLO_Full()",
       "expect": {"exists": true, "has_source": true}},
      {"id": "pipeline-activities", "label": "DataPipeline: X",
       "expect": {"edge": {"relation": "executes", "direction": "out"}},
       "known_gap": true, "note": "pipelines carry no activity edges yet"}
    ]}

Expectations (all given must hold):

* ``exists``: the label resolves through an exact tier (not a prefix/substring
  guess).
* ``has_source``: the resolved node has a ``source_file``.
* ``min_degree``: the resolved node has at least this degree.
* ``edge``: an edge with ``relation`` in ``direction`` (``in`` = the node is
  the target, ``out`` = the source, ``any``); ``other`` (optional) is the label
  or alias of the node at the other end. May be a list: every item must hold.

``known_gap`` cases are reported apart and never count against
``--fail-under``; one that starts passing is flagged so it can be promoted.

Usage::

    python -m graphify.golden graph.json golden.json [--json report.json] [--fail-under 90]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import networkx as nx

from graphify import serve


def _norm(text: str) -> str:
    return serve._strip_diacritics(str(text)).casefold().strip()


def _names(G: nx.Graph, nid) -> set[str]:
    d = G.nodes[nid]
    out = {_norm(d.get("label") or nid)}
    out.update(_norm(a) for a in d.get("aliases") or () if isinstance(a, str))
    return out


def _resolve(G: nx.Graph, label: str):
    """(node id or None, exact?) — the node an MCP lookup lands on."""
    try:
        source_exact, exact, prefix, substring = serve._find_node_tiers(G, label)
    except Exception:
        return None, False
    ordered = source_exact + exact + prefix + substring
    if not ordered:
        return None, False
    return ordered[0], bool(source_exact or exact)


def _edges(G: nx.Graph, nid, direction: str):
    """Yield (relation, other_id, direction) honouring stored direction."""
    if G.is_directed():
        if direction in ("out", "any"):
            for _, v, d in G.out_edges(nid, data=True):
                yield d.get("relation"), v, "out"
        if direction in ("in", "any"):
            for u, _, d in G.in_edges(nid, data=True):
                yield d.get("relation"), u, "in"
        return
    for _, v, d in G.edges(nid, data=True):
        src = d.get("_src", nid)
        dirn = "out" if src == nid else "in"
        if direction in (dirn, "any"):
            yield d.get("relation"), v, dirn


def _check_edge(G: nx.Graph, nid, spec: dict) -> str | None:
    relation = spec.get("relation")
    direction = spec.get("direction", "any")
    other = spec.get("other")
    want_other = _norm(other) if other else None
    for rel, oid, _ in _edges(G, nid, direction):
        if relation and rel != relation:
            continue
        if want_other is None or want_other in _names(G, oid):
            return None
    what = f"{direction} {relation or '*'}" + (f" <-> {other}" if other else "")
    return f"missing edge: {what}"


def check_case(G: nx.Graph, case: dict) -> dict:
    label = case.get("label") or ""
    expect = case.get("expect") or {}
    nid, exact = _resolve(G, label)
    failures: list[str] = []
    if nid is None:
        failures.append("label does not resolve")
    else:
        if expect.get("exists") and not exact:
            failures.append("label only resolves by prefix/substring")
        if expect.get("has_source") and not G.nodes[nid].get("source_file"):
            failures.append("resolved node has no source_file")
        if "min_degree" in expect and G.degree(nid) < int(expect["min_degree"]):
            failures.append(f"degree {G.degree(nid)} < {expect['min_degree']}")
        specs = expect.get("edge")
        for spec in ([specs] if isinstance(specs, dict) else specs or []):
            msg = _check_edge(G, nid, spec)
            if msg:
                failures.append(msg)
    return {
        "id": case.get("id") or label,
        "label": label,
        "resolved": G.nodes[nid].get("label") if nid is not None else None,
        "passed": not failures,
        "known_gap": bool(case.get("known_gap")),
        "failures": failures,
    }


def run(graph_path: str | Path, golden_path: str | Path) -> dict:
    G = serve._load_graph(str(graph_path))
    golden = json.loads(Path(golden_path).read_text(encoding="utf-8"))
    results = [check_case(G, c) for c in golden.get("cases", [])]
    core = [r for r in results if not r["known_gap"]]
    gaps = [r for r in results if r["known_gap"]]
    passed = sum(r["passed"] for r in core)
    return {
        "graph": str(graph_path),
        "cases": len(results),
        "core": len(core),
        "core_passed": passed,
        "pass_rate": round(100.0 * passed / len(core), 1) if core else 100.0,
        "known_gaps": len(gaps),
        "known_gaps_now_passing": [r["id"] for r in gaps if r["passed"]],
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m graphify.golden", description=__doc__.split("\n\n")[0])
    ap.add_argument("graph")
    ap.add_argument("golden")
    ap.add_argument("--json", dest="json_out", help="write the full report here")
    ap.add_argument("--fail-under", type=float, default=None,
                    help="exit 1 when the core pass rate (percent) is below this")
    args = ap.parse_args(argv)
    report = run(args.graph, args.golden)
    for r in report["results"]:
        tag = "PASS" if r["passed"] else "FAIL"
        if r["known_gap"]:
            tag = "GAP-NOW-PASSES" if r["passed"] else "gap"
        line = f"[{tag:>14}] {r['id']}"
        if r["failures"]:
            line += "  — " + "; ".join(r["failures"])
        print(line)
    print(f"\ncore: {report['core_passed']}/{report['core']} ({report['pass_rate']}%)  "
          f"known gaps: {report['known_gaps']}  gaps now passing: {len(report['known_gaps_now_passing'])}")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.fail_under is not None and report["pass_rate"] < args.fail_under:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
