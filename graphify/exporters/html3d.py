"""Interactive 3D graph.html exporter (WebGL, via 3d-force-graph / Three.js).

Opt-in companion to ``to_html``: ``graphify export html3d`` writes
``graph3d.html`` next to ``graph.html`` and never replaces it.

Security notes
--------------
* Every label/path is passed through ``sanitize_label`` and embedded as JSON with
  each ``<`` escaped (same ``<script>`` breakout guard as ``to_html``, #4124).
* 3d-force-graph renders ``nodeLabel`` / ``linkLabel`` as HTML, so the page
  builds those strings with an explicit ``esc()`` and uses ``textContent`` for
  the side panel. Do not feed raw labels into either.
* The CDN script is pinned to an exact version with an SRI hash. If you bump the
  version, recompute the hash (``openssl dgst -sha384 -binary | openssl base64``).
"""
from __future__ import annotations

import html as _html
import json

import networkx as nx

from graphify.analyze import _node_community_map
from graphify.exporters.base import COMMUNITY_COLORS
from graphify.exporters.html import _html_document_title, _viz_node_limit
from graphify.paths import write_text_atomic
from graphify.security import sanitize_label

_3DFG_VERSION = "1.73.4"
_3DFG_URL = f"https://cdn.jsdelivr.net/npm/3d-force-graph@{_3DFG_VERSION}/dist/3d-force-graph.min.js"
_3DFG_SRI = "sha384-GNPicn8pBA2/PGSyPTpxIlPurgLUYcNYJ2zskIq782dE9+gp5E32WSyuxZqA7J+u"


def _js_safe(obj) -> str:
    return json.dumps(obj).replace("<", "\\u003c")


def _build_payload(
    G: nx.Graph,
    communities: dict[int, list[str]],
    community_labels: dict[int, str] | None,
) -> tuple[list[dict], list[dict], list[dict]]:
    node_community = _node_community_map(communities)
    degree = dict(G.degree())
    nodes = []
    for node_id, data in G.nodes(data=True):
        cid = node_community.get(node_id, 0)
        nodes.append({
            "id": str(node_id),
            "label": sanitize_label(data.get("label", node_id)),
            "community": cid,
            "community_name": sanitize_label((community_labels or {}).get(cid, f"Community {cid}")),
            "color": COMMUNITY_COLORS[cid % len(COMMUNITY_COLORS)],
            "source_file": sanitize_label(str(data.get("source_file") or "")),
            "file_type": sanitize_label(str(data.get("file_type") or "")),
            "degree": degree.get(node_id, 0),
        })
    links = []
    for u, v, data in G.edges(data=True):
        # Restore original direction (build.py stashes it; see #563).
        links.append({
            "source": str(data.get("_src", u)),
            "target": str(data.get("_tgt", v)),
            "relation": sanitize_label(str(data.get("relation", ""))),
            "confidence": sanitize_label(str(data.get("confidence", "EXTRACTED"))),
        })
    legend = []
    for cid in sorted(communities):
        label = (community_labels or {}).get(cid, f"Community {cid}")
        legend.append({
            "cid": cid,
            "color": COMMUNITY_COLORS[cid % len(COMMUNITY_COLORS)],
            "label": sanitize_label(label),
            "count": len(communities[cid]),
        })
    return nodes, links, legend


_STYLES = """<style>
  :root { --bg:#000; --panel:#1a1d27; --border:#2e3148; --text:#e0e0e0; --muted:#9aa0b4; }
  * { box-sizing:border-box; margin:0; padding:0; }
  body { background:var(--bg); color:var(--text); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; display:flex; height:100vh; overflow:hidden; }
  #graph { flex:1; min-width:0; }
  #sidebar { width:300px; background:var(--panel); border-left:1px solid var(--border); display:flex; flex-direction:column; overflow-y:auto; }
  #sidebar > div { padding:12px; border-bottom:1px solid var(--border); }
  h3 { font-size:12px; text-transform:uppercase; letter-spacing:.05em; color:var(--muted); margin-bottom:8px; }
  #search { width:100%; padding:7px 10px; background:var(--bg); border:1px solid var(--border); border-radius:6px; color:var(--text); font-size:13px; }
  #results .item { padding:4px 6px; font-size:12px; cursor:pointer; border-radius:4px; }
  #results .item:hover { background:var(--border); }
  #info-content { font-size:13px; line-height:1.5; word-break:break-word; }
  #info-content .empty { color:var(--muted); font-style:italic; }
  .row { display:flex; align-items:center; gap:8px; padding:3px 0; font-size:12px; cursor:pointer; }
  .row.off { opacity:.35; }
  .sw { width:12px; height:12px; border-radius:3px; flex:none; }
  .cnt { margin-left:auto; color:var(--muted); }
  #stats { font-size:11px; color:var(--muted); }
  button { background:var(--bg); color:var(--text); border:1px solid var(--border); border-radius:6px; padding:5px 9px; font-size:12px; cursor:pointer; margin-right:6px; }
  .scene-tooltip { font-size:12px; }
</style>"""

_SCRIPT = """<script>
(function () {
  var NODES = __NODES__, LINKS = __LINKS__, LEGEND = __LEGEND__;
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
    });
  }
  var hidden = {};          // community id -> true when filtered out
  var focusId = null;
  var maxDeg = NODES.reduce(function (m, n) { return Math.max(m, n.degree); }, 1);
  var byId = {};
  NODES.forEach(function (n) { byId[n.id] = n; });

  function nodeVisible(n) { return !hidden[n.community]; }
  function endId(e) { return typeof e === 'object' ? e.id : e; }
  function linkVisible(l) {
    return nodeVisible(byId[endId(l.source)]) && nodeVisible(byId[endId(l.target)]);
  }

  var el = document.getElementById('graph');
  var Graph = ForceGraph3D()(el)
    .backgroundColor('#000000')
    .graphData({ nodes: NODES, links: LINKS })
    .nodeColor(function (n) { return n.color; })
    .nodeVal(function (n) { return 1 + 8 * (n.degree / maxDeg); })
    .nodeOpacity(0.95)
    .nodeVisibility(nodeVisible)
    .nodeLabel(function (n) {
      return '<b>' + esc(n.label) + '</b><br>' + esc(n.community_name);
    })
    .linkVisibility(linkVisible)
    .linkOpacity(0.35)
    .linkWidth(function (l) { return l.confidence === 'EXTRACTED' ? 0.6 : 0.2; })
    .linkColor(function (l) { return l.confidence === 'EXTRACTED' ? '#8a90a8' : '#5a5f78'; })
    .linkDirectionalArrowLength(3)
    .linkDirectionalArrowRelPos(1)
    .linkLabel(function (l) { return esc(l.relation + ' [' + l.confidence + ']'); })
    .onNodeClick(function (n) { focusNode(n); });

  function focusNode(n) {
    focusId = n.id;
    var dist = 80;
    var r = 1 + dist / Math.hypot(n.x || 1, n.y || 1, n.z || 1);
    Graph.cameraPosition({ x: (n.x || 0) * r, y: (n.y || 0) * r, z: (n.z || 0) * r }, n, 800);
    var box = document.getElementById('info-content');
    box.textContent = '';
    function line(k, v) {
      if (!v && v !== 0) return;
      var d = document.createElement('div');
      var b = document.createElement('b');
      b.textContent = k + ': ';
      d.appendChild(b);
      d.appendChild(document.createTextNode(String(v)));
      box.appendChild(d);
    }
    line('Label', n.label); line('Community', n.community_name);
    line('Source', n.source_file); line('Type', n.file_type); line('Degree', n.degree);
  }

  function resize() { Graph.width(el.clientWidth).height(el.clientHeight); }
  window.addEventListener('resize', resize); resize();

  // Search
  var search = document.getElementById('search'), results = document.getElementById('results');
  search.addEventListener('input', function () {
    var q = search.value.trim().toLowerCase();
    results.textContent = '';
    if (!q) return;
    NODES.filter(function (n) { return n.label.toLowerCase().indexOf(q) !== -1; })
      .slice(0, 20).forEach(function (n) {
        var d = document.createElement('div');
        d.className = 'item';
        d.textContent = n.label;
        d.addEventListener('click', function () { focusNode(n); });
        results.appendChild(d);
      });
  });

  // Legend / community filter
  var legend = document.getElementById('legend');
  function refresh() { Graph.nodeVisibility(nodeVisible).linkVisibility(linkVisible); }
  LEGEND.forEach(function (c) {
    var row = document.createElement('div');
    row.className = 'row';
    var sw = document.createElement('span'); sw.className = 'sw'; sw.style.background = c.color;
    var name = document.createElement('span'); name.textContent = c.label;
    var cnt = document.createElement('span'); cnt.className = 'cnt'; cnt.textContent = c.count;
    row.appendChild(sw); row.appendChild(name); row.appendChild(cnt);
    row.addEventListener('click', function () {
      hidden[c.cid] = !hidden[c.cid];
      row.classList.toggle('off', !!hidden[c.cid]);
      refresh();
    });
    legend.appendChild(row);
  });

  // Controls
  var spinning = false, angle = 0, timer = null;
  document.getElementById('spin').addEventListener('click', function () {
    spinning = !spinning;
    if (spinning) {
      var d = Math.hypot.apply(null, ['x','y','z'].map(function (k) { return Graph.cameraPosition()[k]; })) || 300;
      timer = setInterval(function () {
        angle += Math.PI / 600;
        Graph.cameraPosition({ x: d * Math.sin(angle), z: d * Math.cos(angle) });
      }, 16);
    } else { clearInterval(timer); }
  });
  document.getElementById('fit').addEventListener('click', function () { Graph.zoomToFit(600); });
})();
</script>"""


def to_html3d(
    G: nx.Graph,
    communities: dict[int, list[str]],
    output_path: str,
    community_labels: dict[int, str] | None = None,
    node_limit: int | None = None,
) -> bool:
    """Write an interactive 3D (WebGL) visualization of the graph.

    Colors nodes by community, sizes by degree, restores edge direction, and
    offers search, per-community filtering, click-to-focus and auto-rotate.
    Raises ValueError when the graph exceeds the effective node limit (the same
    ``GRAPHIFY_VIZ_NODE_LIMIT`` / default as ``to_html``); unlike ``to_html``
    there is no aggregated fallback.
    """
    limit = node_limit if node_limit is not None else _viz_node_limit()
    if G.number_of_nodes() > limit:
        raise ValueError(
            f"Graph has {G.number_of_nodes()} nodes - too large for 3D viz "
            f"(limit: {limit}). Raise GRAPHIFY_VIZ_NODE_LIMIT or reduce input size."
        )

    nodes, links, legend = _build_payload(G, communities, community_labels)
    title = _html.escape(sanitize_label(_html_document_title(output_path)))
    stats = (
        f"{G.number_of_nodes()} nodes &middot; {G.number_of_edges()} edges "
        f"&middot; {len(communities)} communities"
    )
    script = (
        _SCRIPT.replace("__NODES__", _js_safe(nodes))
        .replace("__LINKS__", _js_safe(links))
        .replace("__LEGEND__", _js_safe(legend))
    )
    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>graphify 3D - {title}</title>
<script src="{_3DFG_URL}"
        integrity="{_3DFG_SRI}"
        crossorigin="anonymous"></script>
{_STYLES}
</head>
<body>
<div id="graph"></div>
<div id="sidebar">
  <div><input id="search" type="text" placeholder="Search nodes..." autocomplete="off"><div id="results"></div></div>
  <div><button id="fit" type="button">Fit</button><button id="spin" type="button">Auto-rotate</button></div>
  <div><h3>Node Info</h3><div id="info-content"><span class="empty">Click a node to inspect it</span></div></div>
  <div><h3>Communities</h3><div id="legend"></div></div>
  <div id="stats">{stats}</div>
</div>
{script}
</body>
</html>"""
    write_text_atomic(output_path, doc)
    return True
