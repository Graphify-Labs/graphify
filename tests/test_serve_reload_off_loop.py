"""MCP requests are not blocked by a graph.json reload (#5371).

#5181 made ``_GraphContextCache.load`` hand a stale entry to a second caller
while a rebuild is in flight, but ``call_tool`` / ``read_resource`` ran the
load synchronously on the event loop, so no second caller could ever get in.
These tests drive the server's own request handlers concurrently.
"""
from __future__ import annotations

import json
import os
import time

import pytest

anyio = pytest.importorskip("anyio")
pytest.importorskip("mcp")
from mcp import types  # noqa: E402

from graphify import serve as serve_mod  # noqa: E402

# Every test here asserts wall-clock latency; flaky under xdist CPU contention.
pytestmark = pytest.mark.serial

DELAY = 0.8
GRAPH = {"directed": True, "nodes": [{"id": "a", "label": "A", "community": 0}], "edges": []}


def _server(tmp_path, monkeypatch, slow_only=None):
    path = tmp_path / "graph.json"
    path.write_text(json.dumps(GRAPH))
    server = serve_mod._build_server(str(path))  # warm load, fast
    original = serve_mod._GraphContextCache._load_entry

    def slow(self, resolved_path, key):
        if slow_only is None or slow_only in resolved_path:
            time.sleep(DELAY)  # stands in for parsing a large graph.json
        return original(self, resolved_path, key)

    monkeypatch.setattr(serve_mod._GraphContextCache, "_load_entry", slow)
    later = time.time() + 10
    os.utime(path, (later, later))  # what any rebuild does
    return server


def _call_params(arguments=None):
    return ("tools/call", types.CallToolRequestParams(name="graph_stats", arguments=arguments or {}))


def _read_params(uri):
    return ("resources/read", types.ReadResourceRequestParams(uri=uri))


async def _send(server, method, params) -> str:
    """Dispatch one request to the server's own handler, on mcp 1.x or 2.x."""
    if hasattr(server, "request_handlers"):  # mcp 1.x
        if method == "tools/call":
            req = types.CallToolRequest(method=method, params=params)
            return (await server.request_handlers[types.CallToolRequest](req)).root.content[0].text
        req = types.ReadResourceRequest(method=method, params=params)
        return (await server.request_handlers[types.ReadResourceRequest](req)).root.contents[0].text
    # mcp 2.x: graphify's on_* callbacks ignore the request context
    result = await server.get_request_handler(method).handler(None, params)
    return result.content[0].text if method == "tools/call" else result.contents[0].text


async def _timed(server, req, out, k, arrival):
    # Each request has a planned arrival time and is timed from it. Timing
    # from when the coroutine starts would hide the stall: a load blocking
    # the event loop also delays the start of every other coroutine.
    await anyio.sleep_until(arrival)
    await _send(server, *req)
    out[k] = anyio.current_time() - arrival


def _concurrent(server, reqs):
    async def main():
        out = {}
        base = anyio.current_time()
        async with anyio.create_task_group() as tg:
            for k, req in enumerate(reqs):
                tg.start_soon(_timed, server, req, out, k, base + 0.05 * k)
        return [out[k] for k in range(len(reqs))]

    return anyio.run(main)


def test_default_symlink_retarget_keeps_only_current_graph_pinned(tmp_path, monkeypatch):
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    first.write_text(json.dumps(GRAPH))
    second.write_text(json.dumps({**GRAPH, "nodes": GRAPH["nodes"] * 2 + [{"id": "b"}]}))
    link = tmp_path / "graph.json"
    try:
        link.symlink_to(first)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")

    caches = []
    original_cache = serve_mod._GraphContextCache

    def make_cache(size):
        cache = original_cache(size)
        caches.append(cache)
        return cache

    monkeypatch.setattr(serve_mod, "_GraphContextCache", make_cache)
    server = serve_mod._build_server(str(link))
    assert "Nodes: 1" in anyio.run(_send, server, *_read_params("graphify://stats"))
    link.unlink()
    link.symlink_to(second)
    assert "Nodes: 2" in anyio.run(_send, server, *_read_params("graphify://stats"))
    assert list(caches[0]._pinned) == [str(second.resolve())]
    assert not caches[0]._entries


def test_concurrent_tool_calls_served_from_current_graph_during_reload(tmp_path, monkeypatch):
    times = _concurrent(_server(tmp_path, monkeypatch), [_call_params() for _ in range(3)])
    assert times[0] >= DELAY  # the call that triggered the reload pays for it
    assert max(times[1:]) < DELAY / 2, times  # the others get the current graph


def test_resource_read_not_blocked_by_a_tool_call_reload(tmp_path, monkeypatch):
    times = _concurrent(_server(tmp_path, monkeypatch), [_call_params(), _read_params("graphify://stats")])
    assert times[1] < DELAY / 2, times


def test_project_call_during_default_reload_answers_its_own_graph(tmp_path, monkeypatch):
    """A project_path call that arrives while the default graph reloads in a
    worker thread is answered quickly from the project's graph, and the call
    that triggered the reload is still answered from the default graph."""
    proj = tmp_path / "proj"
    (proj / "graphify-out").mkdir(parents=True)
    nodes = [{"id": f"p{i}", "label": f"P{i}", "community": 0} for i in range(3)]
    (proj / "graphify-out" / "graph.json").write_text(json.dumps({**GRAPH, "nodes": nodes}))
    server = _server(tmp_path, monkeypatch, slow_only=str(tmp_path / "graph.json"))
    out, took = {}, {}

    async def call(k, arguments, arrival):
        await anyio.sleep_until(arrival)
        out[k] = await _send(server, *_call_params(arguments))
        took[k] = anyio.current_time() - arrival

    async def main():
        base = anyio.current_time()
        async with anyio.create_task_group() as tg:
            tg.start_soon(call, 0, {}, base)
            tg.start_soon(call, 1, {"project_path": str(proj)}, base + 0.05)

    anyio.run(main)
    assert "Nodes: 1" in out[0], out
    assert "Nodes: 3" in out[1], out
    assert took[1] < DELAY / 2, took


def _server_no_graph(tmp_path, monkeypatch):
    """Build an MCP server with no default graph.json (G is None)."""
    # Don't create graph.json - the server should start with G=None
    server = serve_mod._build_server(str(tmp_path / "graph.json"))
    return server


def test_read_resource_no_graph_surprises(tmp_path, monkeypatch):
    """graphify://surprises returns a clear message when no graph is loaded,
    instead of raising AttributeError."""
    server = _server_no_graph(tmp_path, monkeypatch)
    result = anyio.run(_send, server, *_read_params("graphify://surprises"))
    assert "No graph loaded" in result


def test_read_resource_no_graph_audit(tmp_path, monkeypatch):
    """graphify://audit returns a clear message when no graph is loaded,
    instead of raising AttributeError."""
    server = _server_no_graph(tmp_path, monkeypatch)
    result = anyio.run(_send, server, *_read_params("graphify://audit"))
    assert "No graph loaded" in result


def test_read_resource_no_graph_stats(tmp_path, monkeypatch):
    """graphify://stats returns a clear message when no graph is loaded."""
    server = _server_no_graph(tmp_path, monkeypatch)
    result = anyio.run(_send, server, *_read_params("graphify://stats"))
    assert "No graph loaded" in result


def test_read_resource_no_graph_god_nodes(tmp_path, monkeypatch):
    """graphify://god-nodes returns a clear message when no graph is loaded."""
    server = _server_no_graph(tmp_path, monkeypatch)
    result = anyio.run(_send, server, *_read_params("graphify://god-nodes"))
    assert "No graph loaded" in result


def test_read_resource_no_graph_questions(tmp_path, monkeypatch):
    """graphify://questions returns a clear message when no graph is loaded."""
    server = _server_no_graph(tmp_path, monkeypatch)
    result = anyio.run(_send, server, *_read_params("graphify://questions"))
    assert "No graph loaded" in result


def test_read_resource_with_graph_works(tmp_path, monkeypatch):
    """When a valid graph IS loaded, all resources return their normal results."""
    server = _server(tmp_path, monkeypatch)

    surprises = anyio.run(_send, server, *_read_params("graphify://surprises"))
    assert "No graph loaded" not in surprises
    assert "Surprising cross-community connections" in surprises or "No surprising connections" in surprises

    audit = anyio.run(_send, server, *_read_params("graphify://audit"))
    assert "No graph loaded" not in audit
    assert "Total edges" in audit

    stats = anyio.run(_send, server, *_read_params("graphify://stats"))
    assert "No graph loaded" not in stats
    assert "Nodes:" in stats

    god_nodes = anyio.run(_send, server, *_read_params("graphify://god-nodes"))
    assert "No graph loaded" not in god_nodes
    assert "God nodes" in god_nodes


def test_read_resource_warms_default_graph_on_lazy_creation(tmp_path, monkeypatch):
    """Creating graph.json AFTER server startup allows read_resource to warm
    and return graph data without needing a tool call first."""
    import json
    import anyio
    from graphify import serve as serve_mod
    from mcp import types

    # Start server WITHOUT a graph.json
    server = serve_mod._build_server(str(tmp_path / "graph.json"))

    # Verify no graph initially
    result = anyio.run(_send, server, *_read_params("graphify://stats"))
    assert "No graph loaded" in result

    # Now create the graph.json
    graph_path = tmp_path / "graph.json"
    graph_data = {"directed": True, "nodes": [{"id": "a", "label": "A", "community": 0}], "edges": []}
    graph_path.write_text(json.dumps(graph_data))

    # Read resource again - should now warm and return graph data
    result = anyio.run(_send, server, *_read_params("graphify://stats"))
    assert "No graph loaded" not in result
    assert "Nodes: 1" in result


def test_read_resource_handles_corrupt_default_graph(tmp_path, monkeypatch):
    """A corrupt default graph.json returns the no-graph message instead of
    raising RuntimeError."""
    import json
    import anyio
    from graphify import serve as serve_mod

    # Create a corrupt graph.json
    graph_path = tmp_path / "graph.json"
    graph_path.write_text("{not valid json")

    # Start server with corrupt graph
    server = serve_mod._build_server(str(graph_path))

    # Reading any graph resource should return the no-graph message
    # without raising RuntimeError
    for uri in ["graphify://stats", "graphify://surprises", "graphify://audit",
                "graphify://god-nodes", "graphify://questions"]:
        result = anyio.run(_send, server, *_read_params(uri))
        assert "No graph loaded" in result, f"URI {uri} raised instead of returning no-graph message"


def test_read_resource_report_uses_default_graph_path(tmp_path, monkeypatch):
    """graphify://report returns the default project's report even after
    active_graph_path pointed to another project via a tool call."""
    import json
    import anyio
    from graphify import serve as serve_mod
    from mcp import types

    # Create default project with graph and report in graphify-out/
    default_out = tmp_path / "graphify-out"
    default_graph_path = default_out / "graph.json"
    default_out.mkdir(parents=True, exist_ok=True)
    graph_data = {"directed": True, "nodes": [{"id": "a", "label": "A", "community": 0}], "edges": []}
    default_graph_path.write_text(json.dumps(graph_data))

    default_report_path = default_out / "GRAPH_REPORT.md"
    default_report_path.write_text("# Default Project Report\n\nContent from default.")

    # Create a second project with different report
    proj = tmp_path / "proj"
    (proj / "graphify-out").mkdir(parents=True, exist_ok=True)
    proj_graph_data = {"directed": True, "nodes": [{"id": "b", "label": "B", "community": 1}], "edges": []}
    (proj / "graphify-out" / "graph.json").write_text(json.dumps({"directed": True, "nodes": [{"id": "b", "label": "B", "community": 1}], "edges": []}))
    (proj / "graphify-out" / "GRAPH_REPORT.md").write_text("# Project Report\n\nContent from project.")

    # Start server with default graph
    server = serve_mod._build_server(str(default_graph_path))

    # Read report from default project - should work
    result = anyio.run(_send, server, *_read_params("graphify://report"))
    assert "Default Project Report" in result

    # Now make a tool call with project_path=proj, which mutates active_graph_path
    # to point to the project's graph
    tool_result = anyio.run(_send, server, *_call_params({"project_path": str(proj)}))
    assert "Nodes: 1" in tool_result  # project has 1 node

    # Now read report again - should STILL return default project's report
    # (not the project's report), because report is anchored to _default_graph_path
    result = anyio.run(_send, server, *_read_params("graphify://report"))
    assert "Default Project Report" in result
    assert "Content from default" in result
    # The project's report should NOT be returned
    assert "Content from project" not in result
