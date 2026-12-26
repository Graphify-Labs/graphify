"""Regressions for path navigation and preservation of nested members."""
import json
import shutil
import subprocess
from io import StringIO

import pytest

import networkx as nx

from graphify.browse import browse_members
from graphify.exporters.html import to_html
from graphify.terse import dispatch_terse


def test_browse_deep_windows_paths_and_pagination(tmp_path):
    nodes = [
        {"id": str(i), "label": f"name{i}", "community": i % 2,
         "source_file": r"src\a\nested\f.cpp", "source_location": f"L{i}"}
        for i in range(202)
    ]
    nodes.append({"id": "other", "source_file": "src/abc/g.cpp", "community": 0})
    graph = tmp_path / "graph.json"
    graph.write_text(json.dumps({"nodes": nodes, "links": []}), encoding="utf8")
    out = StringIO()
    args = ["src/a/nested/f.cpp", "--graph", str(graph), "--community", "0", "--offset", "100"]
    assert dispatch_terse("browse", args, out=out) == 0
    assert "101 entries" in out.getvalue()
    assert "Next offset" not in out.getvalue()
    assert len([row for row in out.getvalue().splitlines() if row.startswith("node")]) == 1
    assert browse_members([(n["id"], n) for n in nodes], "src/a")[1:] == ["dir   src/a/nested/ (202 nodes)"]


def test_single_community_keeps_source_index_above_limit(tmp_path):
    g = nx.Graph()
    g.add_node("first", label="</script><script>unsafe()", source_file="src/f.cpp")
    g.add_node("second", label="parse", source_file="src/g.cpp")
    out = tmp_path / "graph.html"
    assert to_html(g, {0: list(g)}, str(out), node_limit=1)
    html = out.read_text(encoding="utf8")
    assert "indexedMembers" in html and "src/f.cpp" in html and "src/g.cpp" in html
    assert "</script><script>unsafe()" not in html


@pytest.mark.parametrize("options", [
    {},
    {"node_limit": 1},
    {"node_limit": 1, "force_canvas": True},
], ids=["vis", "aggregated-vis", "aggregated-canvas"])
def test_explorer_opens_single_backslash_windows_paths(tmp_path, options):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for the HTML explorer")
    g = nx.Graph()
    g.add_node("fn", source_file=r"src\nested\f.cpp", label="parse")
    g.add_node("other", source_file="src/other.cpp", label="other")
    out = tmp_path / "graph.html"
    assert to_html(g, {0: list(g)}, str(out), **options)
    html = out.read_text(encoding="utf8")
    explorer = html[html.index("function normalizeSourcePath("):html.index("function enableLegendGrouping(")]
    if options.get("force_canvas"):
        meta = json.loads(html.split('id="graphify-meta" type="application/json">', 1)[1].split('</script>', 1)[0])
        members = meta["legend"][0]["indexedMembers"]
    else:
        nodes, _ = json.JSONDecoder().raw_decode(html.split("const RAW_NODES = ", 1)[1])
        members = nodes[0].get("indexedMembers") or [
            [n["source_file"], n["label"], n["id"]] for n in nodes
        ]
    script = "const members = " + json.dumps(members) + ";\n" + r'''
const assert = require('node:assert/strict');
assert.equal(normalizeSourcePath(String.raw`C:\src\lib/f.cpp`), 'C:/src/lib/f.cpp');
assert.equal(normalizeSourcePath('src/nested/f.cpp'), 'src/nested/f.cpp');
function element() {
  return {
    children: [], style: {}, focus() {},
    appendChild(el) { this.children.push(el); },
    append(el) { this.children.push(el); },
    replaceChildren() { this.children = []; },
    addEventListener(type, fn) { this['on' + type] = fn; },
  };
}
const wrap = element(), row = element();
const document = {createElement: element, getElementById: () => wrap};
attachExplorer(row, 'Demo', () => members, null);
row.children[0].onclick({stopPropagation() {}});
const pane = wrap.children[0];
for (const part of ['src/', 'nested/', 'f.cpp']) {
  const child = pane.children.find(el => el.textContent.includes(part));
  assert.equal(pane.children.filter(el => el.textContent.includes(part)).length, 1);
  assert.ok(child, part);
  child.onclick();
}
assert.equal(pane.children.at(-1).textContent, 'parse');
'''
    result = subprocess.run(
        [node, "-e", explorer + script], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_aggregated_canvas_preserves_member_sizes_and_detail_controls(tmp_path):
    graph = nx.Graph()
    for i in range(12):
        graph.add_node(str(i), source_file=f"src/part{i}/file.cpp", label=f"fn{i}")
    out = tmp_path / "graph.html"
    groups = {45: [str(i) for i in range(11)], 98: ["11"]}
    assert to_html(graph, groups, str(out), node_limit=3, force_canvas=True)
    html = out.read_text(encoding="utf-8")
    assert '<select id="map-detail"' in html
    assert 'value="clusters"' in html
    meta = json.loads(html.split('id="graphify-meta" type="application/json">', 1)[1].split('</script>', 1)[0])
    assert meta["node_count"] == 2
    counts = {entry["communityId"]: len(entry["indexedMembers"]) for entry in meta["legend"]}
    assert counts == {"45": 11, "98": 1}
