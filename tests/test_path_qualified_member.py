"""Path-qualified ``path::Class.method`` lookups across query/affected/path/get_node (#5902).

A method node stores its bare label (``.create()``) while its owning class is
connected by ``method``/``defines``/``contains``. Bare ``.create()`` ties across
classes, and plain ``Class.method`` ties across files that define the same
class name. Combining both in ``path::Class.method`` (or
``path::Class.method()``, ``path::Outer.Inner.method``) must resolve cleanly
across ``affected``, ``query_graph``/``query --seed``, ``get_node``,
``get_neighbors``, ``explain``, and ``shortest_path``/``path``, while failing
closed when the named file declares no such member.
"""
from __future__ import annotations

import json
from pathlib import Path

import networkx as nx
import pytest
from networkx.readwrite import json_graph

import graphify.__main__ as mainmod
from graphify.affected import format_affected, resolve_seed
from graphify.cli import EXIT_AMBIGUOUS
from graphify.extract import extract
from graphify.serve import (
    _build_http_app,
    _query_graph_text,
    _resolve_path_endpoint,
    _resolve_single_node,
    _shortest_path_text,
)


def _extracted_monorepo_graph(tmp_path: Path) -> tuple[nx.DiGraph, Path]:
    root = tmp_path / "repo"
    (root / "k8s").mkdir(parents=True)
    (root / "web").mkdir(parents=True)
    manager = root / "k8s" / "manager.py"
    manager.write_text(
        "class SessionManager:\n"
        "    async def create(self, name: str) -> str:\n"
        "        return name\n\n"
        "class WorkerManager:\n"
        "    async def create(self, name: str) -> str:\n"
        "        return name\n",
        encoding="utf-8",
    )
    api = root / "k8s" / "api.py"
    api.write_text(
        "from k8s.manager import SessionManager\n\n"
        "async def open_session():\n"
        "    mgr = SessionManager()\n"
        "    return await mgr.create('s1')\n",
        encoding="utf-8",
    )
    client = root / "web" / "client.ts"
    client.write_text(
        "export class SessionClient {\n"
        "  async create(name: string): Promise<string> { return name; }\n"
        "}\n",
        encoding="utf-8",
    )
    raw = extract([manager, api, client], cache_root=tmp_path / "cache", root=root)
    graph = nx.DiGraph()
    for node in raw["nodes"]:
        graph.add_node(node["id"], **{k: v for k, v in node.items() if k != "id"})
    for edge in raw["edges"]:
        graph.add_edge(
            edge["source"],
            edge["target"],
            **{k: v for k, v in edge.items() if k not in ("source", "target")},
        )
    out_dir = root / "graphify-out"
    out_dir.mkdir()
    graph_path = out_dir / "graph.json"
    graph_path.write_text(
        json.dumps(json_graph.node_link_data(graph, edges="links")),
        encoding="utf-8",
    )
    return graph, graph_path


@pytest.mark.parametrize(
    ("query", "expected_id"),
    [
        ("k8s/manager.py::SessionManager.create", "k8s_manager_sessionmanager_create"),
        ("k8s/manager.py::SessionManager.create()", "k8s_manager_sessionmanager_create"),
        ("k8s/manager.py::WorkerManager.create", "k8s_manager_workermanager_create"),
        (r"k8s\manager.py::SessionManager.create", "k8s_manager_sessionmanager_create"),
        ("web/client.ts::SessionClient.create", "web_client_sessionclient_create"),
        ("manager.py::SessionManager.create", "k8s_manager_sessionmanager_create"),
    ],
)
def test_path_qualified_member_resolves_across_tools(tmp_path: Path, query: str, expected_id: str):
    graph, _ = _extracted_monorepo_graph(tmp_path)
    assert resolve_seed(graph, query) == expected_id
    assert _resolve_single_node(graph, query) == (expected_id, None)
    assert _resolve_path_endpoint(graph, query) == (expected_id, [], None)


def test_path_qualified_member_works_in_affected_and_query_seeds(tmp_path: Path):
    graph, graph_path = _extracted_monorepo_graph(tmp_path)
    affected_out = format_affected(graph, "k8s/manager.py::SessionManager.create")
    assert affected_out.startswith("Affected nodes for .create()")
    assert "No unique node match" not in affected_out

    query_out = _query_graph_text(
        graph,
        "how is a session created?",
        seeds=["k8s/manager.py::SessionManager.create"],
        graph_path=str(graph_path),
    )
    assert "Start (given): ['.create()']" in query_out
    assert "No unique node match" not in query_out


def test_path_qualified_member_wrong_file_fails_closed(tmp_path: Path):
    graph, _ = _extracted_monorepo_graph(tmp_path)
    wrong = "web/client.ts::SessionManager.create"
    assert resolve_seed(graph, wrong) is None
    nid, err = _resolve_single_node(graph, wrong)
    assert nid is None and err is not None
    ep, _, ep_err = _resolve_path_endpoint(graph, wrong)
    assert ep is None and ep_err is not None
    assert "web/client.ts defines no 'SessionManager.create'" in ep_err
    assert "defined in k8s/manager.py" in ep_err


def _manual_graph_file(tmp_path: Path, nodes: list[tuple[str, str, str, str]], links: list[tuple[str, str, str]]) -> Path:
    out_dir = tmp_path / "proj" / "graphify-out"
    out_dir.mkdir(parents=True)
    gp = out_dir / "graph.json"
    gp.write_text(
        json.dumps({
            "directed": False,
            "multigraph": False,
            "graph": {},
            "nodes": [
                {"id": nid, "label": lbl, "source_file": sf, "source_location": loc, "community": 0}
                for nid, lbl, sf, loc in nodes
            ],
            "links": [
                {"source": src, "target": tgt, "relation": rel, "confidence": "EXTRACTED"}
                for src, tgt, rel in links
            ],
        }),
        encoding="utf-8",
    )
    return gp


def _load(gp: Path) -> nx.DiGraph:
    return json_graph.node_link_graph(
        {**json.loads(gp.read_text(encoding="utf-8")), "directed": True},
        edges="links",
    )


def test_disambiguates_same_class_and_method_across_files(tmp_path: Path):
    gp = _manual_graph_file(
        tmp_path,
        [
            ("a_pdf", "PdfReport", "a/Pdf.cs", "L1"),
            ("a_pdf_build", ".Build()", "a/Pdf.cs", "L2"),
            ("b_pdf", "PdfReport", "b/Pdf.cs", "L1"),
            ("b_pdf_build", ".Build()", "b/Pdf.cs", "L2"),
            ("caller", "run()", "main.cs", "L5"),
        ],
        [
            ("a_pdf", "a_pdf_build", "method"),
            ("b_pdf", "b_pdf_build", "method"),
            ("caller", "a_pdf_build", "calls"),
        ],
    )
    graph = _load(gp)
    assert resolve_seed(graph, "PdfReport.Build") is None
    assert resolve_seed(graph, "a/Pdf.cs::PdfReport.Build") == "a_pdf_build"
    assert resolve_seed(graph, "b/Pdf.cs::PdfReport.Build") == "b_pdf_build"
    path_out = _shortest_path_text(graph, {"source": "caller", "target": "a/Pdf.cs::PdfReport.Build"})
    assert "Shortest path (1 hops):" in path_out


def test_nested_class_and_literal_dotted_label_precedence(tmp_path: Path):
    gp = _manual_graph_file(
        tmp_path,
        [
            ("outer", "Outer", "A.cs", "L1"),
            ("inner", "Inner", "A.cs", "L2"),
            ("inner_go", ".Go()", "A.cs", "L3"),
            ("literal", "Config.load", "routes.ts", "L9"),
            ("cfg", "Config", "routes.ts", "L1"),
            ("cfg_load", ".load()", "routes.ts", "L2"),
        ],
        [
            ("outer", "inner", "contains"),
            ("inner", "inner_go", "method"),
            ("cfg", "cfg_load", "method"),
        ],
    )
    graph = _load(gp)
    assert resolve_seed(graph, "A.cs::Outer.Inner.Go") == "inner_go"
    # Direct label match in the same file wins over member fallback.
    assert resolve_seed(graph, "routes.ts::Config.load") == "literal"


def test_same_file_overload_stays_ambiguous_under_path_qualified_member(tmp_path: Path, monkeypatch, capsys):
    gp = _manual_graph_file(
        tmp_path,
        [
            ("pdf", "PdfReport", "Pdf.cs", "L1"),
            ("pdf_build", ".Build()", "Pdf.cs", "L2"),
            ("pdf_build_1", ".Build()", "Pdf.cs", "L3"),
        ],
        [
            ("pdf", "pdf_build", "method"),
            ("pdf", "pdf_build_1", "method"),
        ],
    )
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv", ["graphify", "explain", "Pdf.cs::PdfReport.Build", "--graph", str(gp)])
    with pytest.raises(SystemExit) as exc:
        mainmod.main()
    assert exc.value.code == EXIT_AMBIGUOUS
    captured = capsys.readouterr()
    assert "Ambiguous: 'Pdf.cs::PdfReport.Build' matches 2 nodes in Pdf.cs." in captured.out


def test_mcp_tools_accept_path_qualified_member(tmp_path: Path):
    pytest.importorskip("mcp")
    pytest.importorskip("starlette")
    from starlette.testclient import TestClient

    _, graph_path = _extracted_monorepo_graph(tmp_path)
    app = _build_http_app(str(graph_path), json_response=True)
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    with TestClient(app, base_url="http://127.0.0.1") as client:
        init = client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
        })
        assert init.status_code == 200
        sid = init.headers["mcp-session-id"]
        h = {**headers, "mcp-session-id": sid}
        client.post("/mcp", headers=h, json={"jsonrpc": "2.0", "method": "notifications/initialized"})

        def call(name: str, args: dict, rid: int) -> str:
            resp = client.post("/mcp", headers=h, json={
                "jsonrpc": "2.0", "id": rid, "method": "tools/call",
                "params": {"name": name, "arguments": args},
            })
            assert resp.status_code == 200
            return resp.json()["result"]["content"][0]["text"]

        node_txt = call("get_node", {"label": "k8s/manager.py::SessionManager.create"}, 2)
        assert "ID: k8s_manager_sessionmanager_create" in node_txt

        neighbors_txt = call("get_neighbors", {"label": "k8s/manager.py::SessionManager.create"}, 3)
        assert "Neighbors of .create():" in neighbors_txt

        affected_txt = call("affected", {"target": "k8s/manager.py::SessionManager.create"}, 4)
        assert affected_txt.startswith("Affected nodes for .create()")
        assert "No unique node match" not in affected_txt

        query_txt = call("query_graph", {
            "question": "session create",
            "seeds": ["k8s/manager.py::SessionManager.create"],
        }, 5)
        assert "Start (given): ['.create()']" in query_txt

        path_txt = call("shortest_path", {
            "source": "k8s/api.py::open_session",
            "target": "k8s/manager.py::SessionManager.create",
        }, 6)
        assert "Shortest path (1 hops):" in path_txt
