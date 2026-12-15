"""Exercise static Qt bindings without importing or installing a Qt runtime."""
import importlib.util
from pathlib import Path

import pytest

from graphify.extract import extract, extract_python


needs_qml = pytest.mark.skipif(
    importlib.util.find_spec("tree_sitter_qmljs") is None, reason="requires the qml extra"
)


@pytest.mark.parametrize("package", ["PySide2", "PySide6", "PyQt5", "PyQt6"])
def test_qt_members_reuse_python_methods(tmp_path, package):
    prefix = "pyqt" if package.startswith("PyQt") else ""
    path = tmp_path / "backend.py"
    path.write_text(f"""from {package} import QtCore as Core
class Backend(Core.QObject):
    changed = Core.{prefix}Signal()
    @Core.{prefix}Slot()
    def refresh(self): pass
    @Core.{prefix}Property(str, notify=changed)
    def title(self): return ""
    count = Core.{prefix}Property(int, notify=changed)
""")
    result = extract_python(path)
    members = [n for n in result["nodes"] if n.get("type") in {"signal", "slot", "property"}]
    assert sorted((n["label"], n["type"]) for n in members) == [
        (".refresh()", "slot"), (".title()", "property"),
        ("changed()", "signal"), ("count", "property"),
    ]
    assert sum(e.get("context") == "property_notify" for e in result["edges"]) == 2


@needs_qml
def test_qt_decorators_and_registration(tmp_path):
    py = tmp_path / "controller.py"
    py.write_text("""from PySide6.QtQml import QmlElement, QmlNamedElement as Named, qmlRegisterType
from PySide6.QtCore import QObject
@QmlElement
class Backend(QObject): pass
@Named("Counter")
class CounterModel(QObject): pass
qmlRegisterType(Backend, "Demo", 1, 0, "Controller")
""")
    qml = tmp_path / "Screen.qml"
    qml.write_text("import Demo 1.0\nItem { Backend { id: a } Counter { id: b } Controller { id: c } }")
    result = extract([py, qml], cache_root=tmp_path / "cache")
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    classes = {n["id"] for n in result["nodes"] if n.get("source_file", "").endswith(".py")}
    assert {(labels[e["source"]], labels[e["target"]]) for e in result["edges"]
            if e["relation"] == "instantiates" and e["target"] in classes} == {
        ("a", "Backend"), ("b", "CounterModel"), ("c", "Backend")
    }


@needs_qml
def test_qt_context_links_imported_instance_and_respects_qml_ids(tmp_path):
    backend = tmp_path / "backend.py"
    backend.write_text("""from PyQt6.QtCore import QObject, pyqtSlot
class Backend(QObject):
    @pyqtSlot()
    def reset(self): pass
""")
    main = tmp_path / "main.py"
    main.write_text("""from PyQt6.QtQml import QQmlApplicationEngine
from backend import Backend as Model
def main():
    engine = QQmlApplicationEngine()
    model = Model()
    engine.rootContext().setContextProperty("controller", model)
    engine.rootContext().setContextProperty("local", Model())
""")
    qml = tmp_path / "Screen.qml"
    qml.write_text("""Item {
    Item { id: local }
    Item { id: button; onClicked: controller.reset() }
    Item { id: label; visible: controller.ready }
    Item { id: shadow; onClicked: local.reset() }
}""")
    result = extract([backend, main, qml], cache_root=tmp_path / "cache")
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    edges = {(labels.get(e["source"]), e["relation"], labels.get(e["target"])) for e in result["edges"]}
    assert ("button", "calls", ".reset()") in edges
    assert ("label", "references", "Backend") in edges
    assert ("shadow", "references", "local") in edges
    assert ("shadow", "calls", ".reset()") not in edges


def test_non_qt_signal_and_property_are_ignored(tmp_path):
    path = tmp_path / "other.py"
    path.write_text("from unrelated import Signal, Property\nclass Other:\n    event = Signal()\n    data = Property(int)\n")
    assert not any(n.get("type") in {"signal", "property"} for n in extract_python(path)["nodes"])


@needs_qml
def test_registered_type_uses_imported_class_not_a_namesake(tmp_path):
    files = [tmp_path / name for name in ("backend.py", "unrelated.py", "main.py", "Screen.qml")]
    for path in files[:2]:
        path.write_text("from PySide2.QtCore import QObject\nclass Backend(QObject): pass\n")
    files[2].write_text("""from PySide2.QtQml import qmlRegisterType
from backend import Backend
type_id = qmlRegisterType(Backend, "Demo", 1, 0, "Controller")
""")
    files[3].write_text("Item { Controller { id: controller } }")
    result = extract(files, cache_root=tmp_path / "cache")
    targets = {e["target"] for e in result["edges"] if e["relation"] == "instantiates"}
    assert [Path(n["source_file"]).name for n in result["nodes"] if n["id"] in targets] == ["backend.py"]


@needs_qml
def test_ambiguous_context_is_not_resolved(tmp_path):
    py = tmp_path / "app.py"
    py.write_text("""from PySide6.QtCore import QObject
class First(QObject): pass
class Second(QObject): pass
one.setContextProperty("backend", First())
two.setContextProperty("backend", Second())
""")
    qml = tmp_path / "Screen.qml"
    qml.write_text("Item { visible: backend.ready }")
    result = extract([py, qml], cache_root=tmp_path / "cache")
    assert not any(e.get("context") == "qml_context" for e in result["edges"])
