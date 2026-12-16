"""Qt facts must survive assembly, not just the raw extraction."""
import json

import pytest

from graphify.build import build_from_json, edge_datas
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
