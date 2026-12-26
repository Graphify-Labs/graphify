"""A symlink in the served graph path is followed on every request (#6283).

``_build_server`` resolved the path once at startup, so a server started on
``current/graph.json`` kept serving the old graph after ``current`` was
repointed at another build.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

anyio = pytest.importorskip("anyio")
pytest.importorskip("mcp")
from mcp import types  # noqa: E402

from graphify import serve as serve_mod  # noqa: E402

pytestmark = pytest.mark.usefixtures("requires_symlinks")


def _build(folder, name, nodes):
    folder.mkdir(parents=True)
    (folder / "graph.json").write_text(json.dumps({
        "directed": True,
        "nodes": [{"id": f"{name}{i}", "label": f"{name}{i}", "community": 0} for i in range(nodes)],
        "edges": [],
    }), encoding="utf-8")
    (folder / "GRAPH_REPORT.md").write_text(f"report {name}", encoding="utf-8")
    return folder


def _retarget(link, target):
    link.unlink()
    link.symlink_to(target, target_is_directory=target.is_dir())


def _send(server, method, params) -> str:
    """Dispatch one request to the server's own handler, on mcp 1.x or 2.x."""
    async def main():
        if hasattr(server, "request_handlers"):  # mcp 1.x
            if method == "tools/call":
                req = types.CallToolRequest(method=method, params=params)
            else:
                req = types.ReadResourceRequest(method=method, params=params)
            result = (await server.request_handlers[type(req)](req)).root
        else:
            result = await server.get_request_handler(method).handler(None, params)
        return result.content[0].text if method == "tools/call" else result.contents[0].text

    return anyio.run(main)


def _stats(server, **arguments):
    return _send(server, "tools/call", types.CallToolRequestParams(name="graph_stats", arguments=arguments))


def _report(server):
    return _send(server, "resources/read", types.ReadResourceRequestParams(uri="graphify://report"))


@pytest.fixture
def loads(monkeypatch):
    """The cache the server uses, and the paths it has parsed so far."""
    seen = {"paths": [], "cache": None}
    original = serve_mod._GraphContextCache._load_entry

    def record(self, resolved_path, key):
        seen["cache"] = self
        seen["paths"].append(resolved_path)
        return original(self, resolved_path, key)

    monkeypatch.setattr(serve_mod._GraphContextCache, "_load_entry", record)
    return seen


def test_retargeted_directory_link_serves_the_new_graph_and_report(tmp_path):
    old, new = _build(tmp_path / "old", "old", 1), _build(tmp_path / "new", "new", 3)
    link = tmp_path / "current"
    link.symlink_to(old, target_is_directory=True)
    server = serve_mod._build_server(str(link / "graph.json"))
    assert "Nodes: 1" in _stats(server)
    assert _report(server) == "report old"

    _retarget(link, new)

    assert "Nodes: 3" in _stats(server)
    assert _report(server) == "report new"


def test_report_is_read_beside_the_target_of_a_linked_graph_file(tmp_path):
    old, new = _build(tmp_path / "old", "old", 1), _build(tmp_path / "new", "new", 3)
    link = tmp_path / "graph.json"
    link.symlink_to(old / "graph.json")
    server = serve_mod._build_server(str(link))
    assert _report(server) == "report old"

    _retarget(link, new / "graph.json")

    assert "Nodes: 3" in _stats(server)
    assert _report(server) == "report new"


def test_retargeting_does_not_keep_the_previous_default_in_memory(tmp_path, loads):
    builds = [_build(tmp_path / f"b{i}", f"b{i}", i + 1) for i in range(3)]
    link = tmp_path / "current"
    link.symlink_to(builds[0], target_is_directory=True)
    server = serve_mod._build_server(str(link / "graph.json"))
    for build in builds[1:]:
        _retarget(link, build)
        _stats(server)

    cache = loads["cache"]
    assert list(cache._pinned) == [str((builds[2] / "graph.json").resolve())]
    assert not cache._entries


def test_slow_build_of_the_previous_default_keeps_the_current_one(tmp_path, loads, monkeypatch):
    first, old, new = (_build(tmp_path / name, name, i + 1) for i, name in enumerate(("first", "old", "new")))
    link = tmp_path / "current"
    link.symlink_to(first, target_is_directory=True)
    server = serve_mod._build_server(str(link / "graph.json"))
    started, release = threading.Event(), threading.Event()
    load_entry = serve_mod._GraphContextCache._load_entry

    def slow_for_old(self, resolved_path, key):
        if resolved_path == str((old / "graph.json").resolve()):
            started.set()
            assert release.wait(10)
        return load_entry(self, resolved_path, key)

    load = serve_mod._GraphContextCache.load
    pinned_after = []

    def record_pinned(self, resolved_path, *, pinned=False):
        result = load(self, resolved_path, pinned=pinned)
        pinned_after.append((resolved_path, list(self._pinned)))
        return result

    monkeypatch.setattr(serve_mod._GraphContextCache, "_load_entry", slow_for_old)
    monkeypatch.setattr(serve_mod._GraphContextCache, "load", record_pinned)
    _retarget(link, old)
    slow = threading.Thread(target=_stats, args=(server,))
    slow.start()
    try:
        assert started.wait(10)
        _retarget(link, new)
        assert "Nodes: 3" in _stats(server)
    finally:
        release.set()
        slow.join(10)
    assert not slow.is_alive()

    current = str((new / "graph.json").resolve())
    # The late build must not stay pinned beside the current default.
    assert (str((old / "graph.json").resolve()), [current]) in pinned_after
    assert "Nodes: 3" in _stats(server)
    assert loads["paths"].count(current) == 1, "the current default was evicted and parsed again"
    assert list(loads["cache"]._pinned) == [current]


@pytest.mark.parametrize("lookup", [1, 2])
def test_link_retargeted_during_a_request_keeps_only_the_current_default(tmp_path, loads, monkeypatch, lookup):
    """A request may look the link up just before it moves and use the answer just after."""
    old, new = _build(tmp_path / "old", "old", 1), _build(tmp_path / "new", "new", 3)
    link = tmp_path / "current"
    link.symlink_to(old, target_is_directory=True)
    server = serve_mod._build_server(str(link / "graph.json"))
    paused, release = threading.Event(), threading.Event()
    resolve = Path.resolve
    lookups = []

    def pause_after_lookup(self, *args, **kwargs):
        resolved = resolve(self, *args, **kwargs)
        # Lookups made under the cache lock cannot interleave with a request.
        if (threading.current_thread() is not threading.main_thread()
                and self == link / "graph.json" and not loads["cache"]._lock.locked()):
            lookups.append(resolved)
            if len(lookups) == lookup:
                paused.set()
                assert release.wait(10)
        return resolved

    monkeypatch.setattr(Path, "resolve", pause_after_lookup)
    early = threading.Thread(target=_stats, args=(server,))
    early.start()
    try:
        assert paused.wait(10)
        monkeypatch.setattr(Path, "resolve", resolve)
        _retarget(link, new)
        assert "Nodes: 3" in _stats(server)
    finally:
        release.set()
        early.join(10)
    assert not early.is_alive()

    current = str((new / "graph.json").resolve())
    assert "Nodes: 3" in _stats(server)
    assert loads["paths"].count(current) == 1, "the current default was evicted and parsed again"
    assert list(loads["cache"]._pinned) == [current]
    assert not loads["cache"]._entries, "an earlier default was kept as a project graph"


def test_link_that_cannot_be_resolved_during_a_build_does_not_block_later_ones(tmp_path, loads, monkeypatch):
    old = _build(tmp_path / "old", "old", 1)
    link = tmp_path / "current"
    link.symlink_to(old, target_is_directory=True)
    server = serve_mod._build_server(str(link / "graph.json"))
    load_entry = serve_mod._GraphContextCache._load_entry
    resolve = Path.resolve

    def broken(self, *args, **kwargs):
        # What Python 3.12 and older raise for a link loop.
        if self == link / "graph.json":
            raise RuntimeError("Symlink loop")
        return resolve(self, *args, **kwargs)

    def break_link_while_building(self, resolved_path, key):
        entry = load_entry(self, resolved_path, key)
        monkeypatch.setattr(Path, "resolve", broken)
        return entry

    (old / "graph.json").write_text((old / "graph.json").read_text(encoding="utf-8") + " ", encoding="utf-8")
    monkeypatch.setattr(serve_mod._GraphContextCache, "_load_entry", break_link_while_building)
    _stats(server)

    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(serve_mod._GraphContextCache, "_load_entry", load_entry)
    assert not loads["cache"]._loading
    new_graph = (_build(tmp_path / "new", "new", 3) / "graph.json").read_text(encoding="utf-8")
    (old / "graph.json").write_text(new_graph, encoding="utf-8")
    assert "Nodes: 3" in _stats(server)


def test_linked_default_keeps_its_own_slot_when_projects_fill_the_cache(tmp_path, loads, monkeypatch):
    monkeypatch.setenv("GRAPHIFY_MAX_CONTEXTS", "1")
    link = tmp_path / "current"
    link.symlink_to(_build(tmp_path / "old", "old", 1), target_is_directory=True)
    project = tmp_path / "project"
    _build(project / "graphify-out", "project", 2)
    server = serve_mod._build_server(str(link / "graph.json"))

    assert "Nodes: 2" in _stats(server, project_path=str(project))
    assert "Nodes: 1" in _stats(server)

    assert len(loads["paths"]) == 2, "the default graph was evicted and parsed again"


def test_relative_default_path_survives_a_working_directory_change(tmp_path, monkeypatch):
    _build(tmp_path / "graphify-out", "a", 2)
    monkeypatch.chdir(tmp_path)
    server = serve_mod._build_server("graphify-out/graph.json")
    monkeypatch.chdir(tmp_path.parent)
    assert "Nodes: 2" in _stats(server)
