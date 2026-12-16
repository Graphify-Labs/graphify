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


@pytest.mark.parametrize(("other", "role", "summary"), [
    ("Q_SIGNAL void change(int);", "signal", "qt_method"),
    ("Q_INVOKABLE void change(int, int) {}", "invokable", "qt_method"),
    ("Q_SLOT void change(int, int);", "slot", "slot"),
    ("void change(int);", None, "slot"),
])
@pytest.mark.parametrize("reverse", [False, True])
def test_qt_overload_group_keeps_calls_and_declaration_roles(tmp_path, other, role, summary, reverse):
    pytest.importorskip("tree_sitter_qmljs")
    header = tmp_path / "Store.hpp"
    slot = "Q_SLOT void change(bool);"
    first, second = (other, slot) if reverse else (slot, other)
    header.write_text(f"""class Store : public QObject {{
    Q_OBJECT
    QML_ELEMENT
    QML_SINGLETON
public:
    {first}
    {second}
    Q_SIGNAL void ready(bool);
    void wire() {{
        connect(this, SIGNAL(ready(bool)), this, SLOT(change(bool)));
        connect(this, &Store::ready, this, &Store::change);
    }}
}};
""")
    view = tmp_path / "Page.qml"
    view.write_text("Item { function run() { Store.change(true) } property var callback: Store.change }")
    for files in ([header, view], [view, header]):
        result = extract(files, root=tmp_path, cache_root=tmp_path / "cache")
        ids = {n["label"]: n["id"] for n in result["nodes"]}
        change = ids[".change()"]
        incoming = [e for e in result["edges"] if e["target"] == change]
        assert {(e["source"], e["relation"]) for e in incoming if e.get("context") == "qml_context"} == {
            (ids["run()"], "calls"), (ids["callback"], "references"),
        }
        assert [e["source_location"] for e in incoming if e["relation"] == "connects"] == ["L10"]
        assert {e.get("context") for e in incoming if e["relation"] == "method"} == {summary}
        graph = build_from_json(result, root=tmp_path, directed=True)
        output = tmp_path / "graph.json"
        to_json(graph, {}, str(output))
        saved = json.loads(output.read_text(encoding="utf-8"))
        member, = (n for n in saved["nodes"] if n["id"] == change)
        assert member["type"] == summary
        assert [r.get("qt_kind") for r in member["_cpp_member_records"]] == (
            [role, "slot"] if reverse else ["slot", role]
        )
        assert {(e["source"], e["relation"], e.get("context")) for e in saved["links"]
                if e["target"] == change} == {
            (ids["Store"], "method", summary), (ids[".ready()"], "connects", "qt_connect"),
            (ids["run()"], "calls", "qml_context"), (ids["callback"], "references", "qml_context"),
        }


@pytest.mark.parametrize("getter", ["int _count() const;", ""])
def test_property_accessor_does_not_claim_a_differently_spelled_slot(tmp_path, getter):
    pytest.importorskip("tree_sitter_qmljs")
    header = tmp_path / "Store.hpp"
    header.write_text(f"""class Store : public QObject {{
    Q_OBJECT
    QML_ELEMENT
    QML_SINGLETON
    Q_PROPERTY(int total READ _count NOTIFY changed)
public:
    {getter}
    Q_SLOT void count();
    Q_SIGNAL void changed();
}};
""")
    view = tmp_path / "Page.qml"
    view.write_text("Item { function run() { Store.count() } function other() { Store._count() } }")
    result = extract([header, view], root=tmp_path, cache_root=tmp_path / "cache")
    graph = build_from_json(result, root=tmp_path, directed=True)
    assert [(graph.nodes[src]["label"], graph.nodes[dst]["label"], graph.nodes[dst]["_cpp_qualified"])
            for src, dst, e in graph.edges(data=True) if e.get("context") == "qml_context"] == [
        ("run()", ".count()", "Store::count"),
    ]
    assert [graph.nodes[dst]["_cpp_qualified"] for _, dst, e in graph.edges(data=True)
            if e.get("context") == "property_read"] == (["Store::_count"] if getter else [])
    assert [graph.nodes[dst]["_cpp_qualified"] for _, dst, e in graph.edges(data=True)
            if e.get("context") == "property_notify"] == ["Store::changed"]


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
