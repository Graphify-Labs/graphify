"""Qt facts must survive assembly, not just the raw extraction."""
import json

import pytest

from graphify.build import build_from_json, build_merge, edge_datas, merge_raw_extraction
from graphify.export import to_json
from graphify.extract import extract


@pytest.mark.parametrize("directed", [True, False])
def test_qt_wiring_survives_build_and_export(tmp_path, directed):
    path = tmp_path / "translations.py"
    path.write_text("""from PySide6.QtCore import QObject, Signal
class Translations(QObject):
    language_changed = Signal()
    def bind(self):
        self.language_changed.connect(self.apply)
        self.language_changed.disconnect(self.apply)
        self.language_changed.connect(self.apply)
    def apply(self): pass
""")
    result = extract([path], root=tmp_path, cache_root=tmp_path / "cache")
    ids = {n["label"]: n["id"] for n in result["nodes"]}
    src, dst = ids["language_changed()"], ids[".apply()"]
    graph = build_from_json(result, directed=directed)
    wiring = edge_datas(graph, src, dst)
    assert sorted(edge["relation"] for edge in wiring) == ["connects", "disconnects"]
    assert all((edge["_src"], edge["_tgt"]) == (src, dst) for edge in wiring)
    connection = next(e for e in wiring if e["relation"] == "connects")
    assert connection["source_location"] == "L5"
    assert [s["source_location"] for s in connection["also_seen"]] == ["L7"]
    output = tmp_path / "graph.json"
    to_json(graph, {}, str(output))
    saved = json.loads(output.read_text(encoding="utf-8"))
    assert saved["multigraph"]
    assert sorted(e["relation"] for e in saved["links"]
                  if (e["source"], e["target"]) == (src, dst)) == ["connects", "disconnects"]
    rebuilt = build_from_json(saved, directed=directed)
    assert len(edge_datas(rebuilt, src, dst)) == 2


@pytest.fixture
def wiring_graph(tmp_path):
    nodes = [dict(id=name, label=name, file_type="code", source_file="types.hpp",
                  source_location="L1", _origin="ast") for name in ("ready", "apply")]

    def event(action, path, line, confidence="EXTRACTED"):
        return dict(source="ready", target="apply", relation=action + "s", context="qt_" + action,
                    source_file=path, source_location=line, confidence=confidence, _origin="ast")

    edges = [event("connect", "a.cpp", "L3"), event("connect", "b.cpp", "L8", "INFERRED"),
             event("connect", "b.cpp", "L9", "INFERRED"), event("disconnect", "c.cpp", "L5")]
    output = tmp_path / "graph.json"
    to_json(build_from_json({"nodes": nodes, "edges": edges}), {}, str(output))
    return output


@pytest.mark.parametrize("directed", [True, False])
def test_prune_removes_only_the_deleted_qt_relationship(wiring_graph, directed):
    graph = build_merge([], wiring_graph, prune_sources=["a.cpp", "b.cpp"],
                        directed=directed, dedup=False)
    assert [(e["relation"], e["source_file"]) for e in edge_datas(graph, "ready", "apply")] == [
        ("disconnects", "c.cpp")
    ]


@pytest.mark.parametrize("mode", ["raw", "built", "raw-prune", "built-prune", "exclude"])
@pytest.mark.parametrize("removed, remaining", [
    ("a.cpp", ("b.cpp", "L8", "INFERRED")),
    ("b.cpp", ("a.cpp", "L3", "EXTRACTED")),
])
def test_qt_wiring_keeps_only_surviving_sites(wiring_graph, mode, removed, remaining):
    pruned = [str(wiring_graph.parent / removed)] if mode.endswith("-prune") else None
    changed = {"nodes": [], "edges": [], "extracted_sources": [] if pruned else [removed]}
    if mode in ("raw", "raw-prune"):
        edges = merge_raw_extraction(changed, wiring_graph, prune_sources=pruned)["edges"]
    elif mode == "exclude":
        from graphify.cli import _prune_graph_json_sources
        _prune_graph_json_sources(wiring_graph, [removed])
        edges = json.loads(wiring_graph.read_text(encoding="utf-8"))["links"]
    else:
        graph = build_merge([changed], wiring_graph, prune_sources=pruned, dedup=False)
        edges = edge_datas(graph, "ready", "apply")
    assert sorted(e["relation"] for e in edges) == ["connects", "disconnects"]
    connection = next(e for e in edges if e["relation"] == "connects")
    assert (connection["source_file"], connection["source_location"], connection["confidence"]) == remaining
    if removed == "a.cpp":
        assert "confidence_score" not in connection
        assert connection["also_seen"] == [
            {"source_file": "b.cpp", "source_location": "L9", "confidence": "INFERRED"}
        ]
    else:
        assert "also_seen" not in connection


def test_single_event_keeps_a_simple_graph(tmp_path):
    path = tmp_path / "app.py"
    path.write_text("""from PySide6.QtCore import QObject, Signal
class Picker(QObject):
    changed = Signal()
    def update(self): self.changed.emit()
""")
    result = extract([path], root=tmp_path, cache_root=tmp_path / "cache")
    graph = build_from_json(result)
    assert not graph.is_multigraph()
    assert sum(e["relation"] == "emits" for _, _, e in graph.edges(data=True)) == 1


def test_resolved_python_slot_survives_cross_language_filter(tmp_path):
    pytest.importorskip("tree_sitter_qmljs")
    py = tmp_path / "app.py"
    py.write_text("""from PySide6.QtCore import QObject, Slot
from PySide6.QtQml import QQmlApplicationEngine
class Service(QObject):
    @Slot()
    def reset(self): pass
engine = QQmlApplicationEngine()
engine.rootContext().setContextProperty("service", Service())
""")
    view = tmp_path / "View.qml"
    view.write_text("Item { onClicked: service.reset() }")
    result = extract([view, py], root=tmp_path, cache_root=tmp_path / "cache")
    graph = build_from_json(result, directed=True)
    assert [(graph.nodes[s]["label"], graph.nodes[t]["label"]) for s, t, e in graph.edges(data=True)
            if e.get("context") == "qml_context" and e["relation"] == "calls"] == [("View", ".reset()")]
