"""Regressions for path navigation and preservation of nested members."""
import json
from io import StringIO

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
