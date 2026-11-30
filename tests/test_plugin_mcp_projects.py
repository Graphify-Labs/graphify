"""Plugin-launched MCP sessions select projects without changing process CWD."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

import pytest

pytest.importorskip("mcp")
pytest.importorskip("starlette")

from graphify import paths, serve as serve_mod  # noqa: E402
from tests.test_serve_http import _client, _init_session  # noqa: E402


def _graph(root: Path, count: int, output: str = "graphify-out") -> Path:
    target = root / output / "graph.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({
        "directed": True,
        "nodes": [{"id": f"n{i}", "label": f"Node {i}", "community": 0} for i in range(count)],
        "edges": [],
    }), encoding="utf-8")
    (target.parent / "GRAPH_REPORT.md").write_text(f"# Report for {root.name}\n", encoding="utf-8")
    return target


def _request(client, headers, method, params=None, rid=2):
    result = client.post("/mcp", headers=headers, json={
        "jsonrpc": "2.0", "id": rid, "method": method, "params": params or {},
    })
    assert result.status_code == 200
    return result.json()


@pytest.mark.parametrize("selection", ["environment", "argument"])
@pytest.mark.parametrize("output", ["graphify-out", "custom/graph data"])
def test_plugin_project_does_not_depend_on_plugin_cache_cwd(tmp_path, monkeypatch, selection, output):
    project = tmp_path / "project with spaces"
    expected = _graph(project, 2, output)
    plugin_cache = tmp_path / "plugin cache"
    plugin_cache.mkdir()
    monkeypatch.chdir(plugin_cache)
    monkeypatch.setattr(paths, "GRAPHIFY_OUT", output)
    monkeypatch.setenv("GRAPHIFY_PLUGIN_PROJECT", str(tmp_path / "wrong project"))
    calls = []
    monkeypatch.setattr(serve_mod, "serve", calls.append)
    if selection == "environment":
        monkeypatch.setenv("GRAPHIFY_PLUGIN_PROJECT", str(project))
        args = []
    else:
        args = ["--project", str(project)]
    serve_mod._main(args)
    assert Path(calls[0]) == expected
    assert Path.cwd() == plugin_cache


def test_explicit_graph_wins_over_project_and_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHIFY_PLUGIN_PROJECT", str(tmp_path / "environment"))
    calls = []
    monkeypatch.setattr(serve_mod, "serve", calls.append)
    serve_mod._main(["--project", str(tmp_path / "argument"), "--graph", "chosen.json"])
    assert calls == ["chosen.json"]


def test_plugin_project_honors_absolute_shared_output(tmp_path, monkeypatch):
    shared = tmp_path / "shared graph"
    monkeypatch.setattr(paths, "GRAPHIFY_OUT", str(shared))
    monkeypatch.setenv("GRAPHIFY_PLUGIN_PROJECT", str(tmp_path / "project"))
    calls = []
    monkeypatch.setattr(serve_mod, "serve", calls.append)
    serve_mod._main([])
    assert Path(calls[0]) == shared / "graph.json"


def test_project_resources_are_discoverable_and_do_not_leak_selection(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "GRAPHIFY_OUT", "custom-output")
    default = _graph(tmp_path / "default", 2, "custom-output")
    project = tmp_path / "project + # unicode Ω"
    _graph(project, 3, "custom-output")
    app = serve_mod._build_http_app(str(default), json_response=True)
    with _client(app) as client:
        headers = _init_session(client)
        templates = _request(client, headers, "resources/templates/list")["result"]["resourceTemplates"]
        assert len(templates) == 6
        assert "graphify://stats{?project_path}" in {t["uriTemplate"] for t in templates}
        query = "?project_path=" + quote(str(project), safe="")
        for rid, uri, expected in [
            (3, "graphify://stats", "Nodes: 2"),
            (4, "graphify://stats" + query, "Nodes: 3"),
            (5, "graphify://report" + query, "Report for project + # unicode Ω"),
            (6, "graphify://stats", "Nodes: 2"),
        ]:
            result = _request(client, headers, "resources/read", {"uri": uri}, rid)
            assert expected in result["result"]["contents"][0]["text"]


@pytest.mark.parametrize("uri", [
    "graphify://stats?project_path=",
    "graphify://stats?project_path=a&project_path=b",
    "graphify://stats?unexpected=path",
    "graphify://stats/extra",
    "graphify://stats#fragment",
    "graphify://unknown",
])
def test_invalid_resource_selection_is_an_error_and_server_recovers(tmp_path, uri):
    app = serve_mod._build_http_app(str(_graph(tmp_path, 2)), json_response=True)
    with _client(app) as client:
        headers = _init_session(client)
        assert "error" in _request(client, headers, "resources/read", {"uri": uri})
        good = _request(client, headers, "resources/read", {"uri": "graphify://stats"}, 3)
        assert "Nodes: 2" in good["result"]["contents"][0]["text"]
