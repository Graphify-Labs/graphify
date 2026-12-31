"""Exercise static Qt bindings without importing or installing a Qt runtime."""
import importlib.util
from pathlib import Path

import pytest

from graphify.extract import extract, extract_python
from graphify.extractors.python_qt import python_qt_bindings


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


def test_qt_members_do_not_depend_on_the_final_newline(tmp_path):
    source = tmp_path / "model.py"
    source.write_bytes(b"from PySide6.QtCore import QObject, Signal\n"
                       b"class Model(QObject):\n    ready = Signal()")
    assert [n["label"] for n in extract_python(source)["nodes"] if n.get("type") == "signal"] == [
        "ready()",
    ]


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


@needs_qml
def test_same_stem_python_class_cannot_steal_the_qml_caller_id(tmp_path):
    main = tmp_path / "main.py"
    main.write_text("""from PySide6.QtCore import QObject, Slot
from PySide6.QtQml import QQmlApplicationEngine
class Main(QObject):
    @Slot()
    def refresh(self): pass
engine = QQmlApplicationEngine()
engine.rootContext().setContextProperty("backend", Main())
""")
    view = tmp_path / "Main.qml"
    view.write_text("Item { Component.onCompleted: backend.refresh() }")
    for files in ([main, view], [view, main]):
        result = extract(files, root=tmp_path, cache_root=tmp_path / "cache")
        nodes = {n["id"]: (n["source_file"], n["label"]) for n in result["nodes"]}
        assert [(nodes[e["source"]], nodes[e["target"]]) for e in result["edges"]
                if e["relation"] == "calls" and e.get("context") == "qml_context"] == [
            (("Main.qml", "Main"), ("main.py", ".refresh()")),
        ]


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
    files[3].write_text("import Demo 1.0\nItem { Controller { id: controller } }")
    result = extract(files, cache_root=tmp_path / "cache")
    targets = {e["target"] for e in result["edges"] if e["relation"] == "instantiates"}
    assert [Path(n["source_file"]).name for n in result["nodes"] if n["id"] in targets] == ["backend.py"]


@needs_qml
def test_ambiguous_context_is_not_resolved(tmp_path):
    py = tmp_path / "app.py"
    py.write_text("""from PySide6.QtCore import QObject
from PySide6.QtQml import QQmlEngine
class First(QObject): pass
class Second(QObject): pass
one = QQmlEngine().rootContext()
two = QQmlEngine().rootContext()
one.setContextProperty("backend", First())
two.setContextProperty("backend", Second())
""")
    qml = tmp_path / "Screen.qml"
    qml.write_text("Item { visible: backend.ready }")
    result = extract([py, qml], cache_root=tmp_path / "cache")
    assert not any(e.get("context") == "qml_context" for e in result["edges"])


def _bridge(tmp_path, python, qml, *others):
    py = tmp_path / "app.py"
    py.write_text(python, encoding="utf-8")
    screen = tmp_path / "Screen.qml"
    screen.write_text(f"import Demo 1.0\nItem {{ {qml} }}", encoding="utf-8")
    return extract([py, screen, *others], root=tmp_path, cache_root=tmp_path / "cache")


def _links(result, context):
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    return {(labels[e["source"]], e["relation"], labels[e["target"]])
            for e in result["edges"] if e.get("context") == context}


def test_signal_and_underscored_callback_keep_separate_ids(tmp_path):
    py = tmp_path / "picker.py"
    py.write_text("""from PySide6.QtCore import QObject, Signal
class Picker(QObject):
    changed = Signal()
    def _changed(self): pass
    def update(self):
        self.changed.connect(self._changed)
        self.changed.emit()
""")
    for _ in range(2):
        result = extract([py], root=tmp_path, cache_root=tmp_path / "cache")
        ids = {n["label"]: n["id"] for n in result["nodes"]}
        assert "changed()" in ids and ids["changed()"] != ids["._changed()"]
        assert _links(result, "qt_connect") == {("changed()", "connects", "._changed()")}
        assert _links(result, "qt_emit") == {(".update()", "emits", "changed()")}


@pytest.mark.parametrize("header,tail", [
    ("try:", "except RuntimeError: pass"),
    ("with session():", ""),
    ("for row in values:", ""),
    ("while ready:", ""),
])
def test_qt_registrations_inside_scoped_blocks(tmp_path, header, tail):
    py = tmp_path / "setup.py"
    py.write_text(f"""from PySide6.QtCore import QObject
from PySide6.QtQml import QQmlApplicationEngine
class Service(QObject): pass
engine = QQmlApplicationEngine()
{header}
    from PySide6.QtQml import qmlRegisterType as register
    instance = Service()
    engine.rootContext().setContextProperty("service", instance)
    register(Service, "Example", 1, 0, "Controller")
{tail}
register(Service, "Example", 1, 0, "Outside")
""")
    facts = extract_python(py).get("python_qml_bindings", [])
    assert set(facts) == {
        ("context", "service", "Service", "", ""),
        ("type", "Controller", "Service", "Example", "1.0"),
    }


def test_function_scoped_module_import_is_not_a_same_named_class(tmp_path):
    py = tmp_path / "setup.py"
    py.write_text("""from PySide6.QtCore import QObject
from PySide6.QtQml import QQmlApplicationEngine, qmlRegisterType
class Widget(QObject): pass
def setup():
    import Widget
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("widget", Widget())
    qmlRegisterType(Widget, "Demo", 1, 0, "Panel")
qmlRegisterType(Widget, "Demo", 1, 0, "Real")
""")
    facts = extract_python(py).get("python_qml_bindings", [])
    assert set(facts) == {
        ("context", "widget", "", "", ""),
        ("type", "Panel", "", "Demo", "1.0"),
        ("type", "Real", "Widget", "Demo", "1.0"),
    }


def test_qt_slot_names_keep_their_literal_text(tmp_path):
    py = tmp_path / "view.py"
    py.write_text("""from PySide6.QtCore import QObject, Slot
class View(QObject):
    @Slot(name="on-click")
    def click(self): pass
    @Slot(name=b"on-tap")
    def tap(self): pass
""")
    nodes = {n["label"]: n for n in extract_python(py)["nodes"]}
    assert nodes[".click()"]["metadata"]["qt_names"] == ["on-click"]
    assert nodes[".tap()"]["metadata"]["qt_names"] == ["on-tap"]


def test_qt_names_bound_to_string_constants_resolve(tmp_path):
    py = tmp_path / "view.py"
    py.write_text("""from PySide6.QtCore import QObject, Signal, Slot
NAME = "pressed"
class View(QObject):
    LOCAL = "tapped"
    changed = Signal(name=NAME)
    @Slot(name=LOCAL)
    def tap(self): pass
    @Slot(name=make())
    def other(self): pass
    @Slot(**options)
    def spread(self): pass
class Hidden(QObject):
    NAME = compute()
    @Slot(name=NAME)
    def run(self): pass
""")
    nodes = {n["label"]: n for n in extract_python(py)["nodes"]}
    assert nodes["changed()"]["metadata"]["qt_names"] == ["pressed"]
    assert nodes[".tap()"]["metadata"]["qt_names"] == ["tapped"]
    assert all(nodes[label]["metadata"]["qt_names"] == []
               for label in (".other()", ".spread()", ".run()"))


def test_windows_imported_class_is_matched_by_module_path():
    source = {"id": "app", "source_file": r"C:\work\app.py"}
    cls = {"id": "backend", "label": "Backend", "source_file": r"C:\work\ui\model.py",
           "_callable_class": True}
    bindings = [{"nodes": [source], "python_qml_bindings": [
        ("type", "Model", "ui.model.Backend", "Demo", "1.0"),
    ]}]
    assert list(python_qt_bindings(bindings, [source, cls])) == [
        ("C:/work/app.py", "type", "Model", "Demo", "1.0", {"backend"}),
    ]


@needs_qml
def test_qt_registration_keywords_and_singleton_access(tmp_path):
    result = _bridge(tmp_path, """import PySide6.QtQml as Q
from PySide6.QtQml import qmlRegisterSingletonInstance as publish
from PySide6.QtCore import QObject, Slot
@Q.QmlNamedElement(name="Named")
@Q.QmlSingleton
class Data(QObject):
    @Slot(name="reload")
    def refresh(self): pass
data = Data()
Q.qmlRegisterType(type_obj=Data, uri="Demo", version_major=1, version_minor=0, qml_name="View")
Q.qmlRegisterUncreatableType(Data, "Demo", 1, 0, typeName="Base", reason="abstract")
Q.qmlRegisterSingletonType(Data, "Demo", 1, 0, "Provided", factory)
publish(Data, "Demo", 1, 0, "State", data)
publish(uri="Demo", major=1, minor=0, qmlName="App", instance=data)
""", """
    View { id: view }
    Base { id: base }
    Item { id: named; onClicked: Named.reload() }
    Item { id: provided; onClicked: Provided.reload() }
    Item { id: state; onClicked: State.reload() }
    Item { id: app; onClicked: App.reload() }
""")
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    assert {labels[e["source"]] for e in result["edges"]
            if e["relation"] == "instantiates" and labels[e["target"]] == "Data"} == {"view", "base"}
    assert _links(result, "qml_context") == {
        (src, "calls", ".refresh()") for src in ("named", "provided", "state", "app")
    }


@needs_qml
def test_module_imports_and_registration_overloads_require_static_targets(tmp_path):
    result = _bridge(tmp_path, """import PySide6.QtCore
import PySide6.QtQml
Q = PySide6.QtQml
class Model(PySide6.QtCore.QObject):
    ready = PySide6.QtCore.Signal()
class Other: pass
model = Model()
Q.qmlRegisterSingletonInstance("Demo", 1, 0, "Settings", model)
Q.qmlRegisterSingletonInstance(Model, "Demo", 1, 0, b"Options", instance=model)
Q.qmlRegisterUncreatableMetaObject(Model.staticMetaObject, "Demo", 1, 0, "States", "enum")
Q.qmlRegisterSingletonInstance(Other, "Demo", 1, 0, "Mismatch", model)
Q.qmlRegisterUncreatableType(Model, "Demo", 1, 0, dynamic, "NotTheName")
Q.qmlRegisterType(Model, "Demo", 1, 0, "Duplicate", qmlName="Different")
Q.qmlRegisterType(Model, wrong="Demo", major=1, minor=0, qmlName="Invalid")
Q.qmlRegisterSingletonInstance("Demo", 1, 0, "Collision", model)
Q.qmlRegisterType(Other, "Demo", 1, 0, "Collision")
""", """
    Item { id: btn; onClicked: Settings.ready() }
    Item { id: opt; onClicked: Options.ready() }
    Item { id: ambiguous; onClicked: Collision.ready() }
    States { id: states }
    Mismatch { id: bad }
    NotTheName { id: reason }
    Duplicate { id: duplicate }
    Different { id: different }
    Invalid { id: invalid }
""")
    assert _links(result, "qml_context") == {
        ("btn", "calls", "ready()"), ("opt", "calls", "ready()"),
    }
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    assert [(labels[e["source"]], labels[e["target"]]) for e in result["edges"]
            if e["relation"] == "instantiates" and labels[e["target"]] in {"Model", "Other"}] == [
        ("states", "Model")
    ]


@needs_qml
def test_context_tracks_self_fields_and_named_instances_in_scope(tmp_path):
    model = tmp_path / "model.py"
    model.write_text("""from PyQt5.QtCore import QObject, pyqtSlot
class Service(QObject):
    @pyqtSlot()
    def run(self): pass
""")
    other = tmp_path / "other" / "model.py"
    other.parent.mkdir()
    other.write_text("class Service: pass\n")
    result = _bridge(tmp_path, """from PyQt5.QtCore import QObject, pyqtSlot
from PyQt5.QtQml import QQmlContext
from .model import Service as Backend
class Window(QObject):
    def __init__(self):
        self.model: Backend = Backend()
    @pyqtSlot()
    def show(self): pass
    def expose(self, ctx: QQmlContext):
        ctx.setContextProperty(name="win", value=self)
        ctx.setContextProperty("service", self.model)
        local = self.model
        ctx.setContextProperty("copy", object=local)
        named = self.other = Backend()
        ctx.setContextProperty("another", named)
""", """
    Item { id: window; onClicked: win.show() }
    Item { id: one; onClicked: service.run() }
    Item { id: two; onClicked: copy.run() }
    Item { id: three; onClicked: another.run() }
""", model, other)
    assert _links(result, "qml_context") == {
        ("window", "calls", ".show()"), ("one", "calls", ".run()"),
        ("two", "calls", ".run()"), ("three", "calls", ".run()"),
    }


@needs_qml
def test_scoped_classes_keep_their_own_members_and_qml_names(tmp_path):
    result = _bridge(tmp_path, """from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtQml import QQmlEngine
ctx = QQmlEngine().rootContext()
class Backend(QObject):
    @Slot()
    def run(self): pass
class Left:
    class Backend(QObject):
        changed = Signal(name="updated")
class Right:
    class Backend(QObject):
        @Slot(name="run")
        def refresh(self): pass
ctx.setContextProperty("top", Backend())
ctx.setContextProperty("left", Left.Backend())
ctx.setContextProperty("right", Right.Backend())
""", """
    Item { id: rootButton; onClicked: top.run() }
    Item { id: leftButton; onClicked: left.updated() }
    Item { id: rightButton; onClicked: right.run() }
""")
    assert _links(result, "qml_context") == {
        ("rootButton", "calls", ".run()"), ("leftButton", "calls", "changed()"),
        ("rightButton", "calls", ".refresh()"),
    }


@needs_qml
def test_runtime_qt_names_do_not_link_by_python_name(tmp_path):
    result = _bridge(tmp_path, """from PySide6.QtCore import QObject, Slot
from PySide6.QtQml import QQmlEngine
NAME = "go"
class Backend(QObject):
    @Slot(name=choose_name())
    def run(self): pass
    @Slot(name=NAME)
    def start(self): pass
QQmlEngine().rootContext().setContextProperty("backend", Backend())
""", """
    Item { id: byPython; onClicked: backend.run() }
    Item { id: byConstant; onClicked: backend.go() }
""")
    assert _links(result, "qml_context") == {
        ("byPython", "references", "Backend"), ("byConstant", "calls", ".start()"),
    }


@needs_qml
def test_uncertain_and_shadowed_bindings_do_not_create_links(tmp_path):
    result = _bridge(tmp_path, """from PySide2.QtCore import QObject, Signal, Slot
from PySide2.QtQml import QQmlContext, qmlRegisterType as register
class Service(QObject):
    Signal = fake
    changed = Signal()
    @Slot(name="shared")
    def first(self): pass
    @Slot(name="shared")
    def second(self): pass
def unrelated(register):
    register(Service, "Demo", 1, 0, "Shadow")
def wire(ctx: QQmlContext, Service):
    ctx.setContextProperty("param", Service())
def setup(ctx: QQmlContext):
    item = Service()
    if replace:
        item = other()
    ctx.setContextProperty("maybe", item)
    ctx.setContextProperty("mixed", Service())
    ctx.setContextProperty("mixed", unknown)
    ctx.setContextProperty("ok", Service())
register(Service, "Demo", 1, 0, "Packed", **options)
""", """
    Shadow { id: shadow }
    Packed { id: packed }
    Item { id: hidden; visible: param.enabled }
    Item { id: conditional; visible: maybe.enabled }
    Item { id: dynamic; visible: mixed.enabled }
    Item { id: ambiguous; onClicked: ok.shared() }
    Item { id: valid; visible: ok.enabled }
""")
    assert not any(n.get("type") == "signal" for n in result["nodes"])
    service = next(n["id"] for n in result["nodes"] if n["label"] == "Service")
    assert not any(e["relation"] == "instantiates" and e["target"] == service
                   for e in result["edges"])
    assert _links(result, "qml_context") == {("valid", "references", "Service")}


@needs_qml
def test_duplicate_module_and_reassigned_field_are_not_proof_of_a_type(tmp_path):
    first, second = [tmp_path / sub / "model.py" for sub in ("a", "b")]
    for file in (first, second):
        file.parent.mkdir()
    first.write_text("class Service: pass\n")
    second.write_text("class Other: pass\n")
    result = _bridge(tmp_path, """from PySide6.QtCore import QObject
from PySide6.QtQml import QQmlContext
from model import Service
class Controller(QObject): pass
class Window(QObject):
    def __init__(self):
        self.instance = Controller()
    def expose(self, ctx: QQmlContext):
        ctx.setContextProperty("ambiguous", Service())
        ctx.setContextProperty("replaced", self.instance)
    def replace(self, value):
        self.instance = value
""", "visible: ambiguous.enabled && replaced.enabled", first, second)
    assert not _links(result, "qml_context")


@needs_qml
def test_context_requires_visible_qt_import_and_respects_module_boundaries(tmp_path):
    result = _bridge(tmp_path, """class Service: pass
class NotQt:
    def setContextProperty(self, name, value): pass
class Missing:
    class Backend: pass
def expose():
    from PyQt6.QtQml import QQmlEngine
    from Missing import Backend
    ctx = QQmlEngine().rootContext()
    ctx.setContextProperty("actual", Service())
    ctx.setContextProperty("external", Backend())
    NotQt().setContextProperty("fake", Service())
ctx.setContextProperty("outside", Service())
""", """
    Item { id: valid; visible: actual.one && actual.two }
    Item { id: missing; visible: external.ready }
    Item { id: unrelated; visible: fake.ready }
    Item { id: invisible; visible: outside.ready }
""")
    assert _links(result, "qml_context") == {("valid", "references", "Service")}
    assert sum(e.get("context") == "qml_context" for e in result["edges"]) == 1


@needs_qml
def test_only_proven_qt_contexts_expose_objects_to_qml(tmp_path):
    result = _bridge(tmp_path, """from PySide6 import QtQml as Q
from other import QQmlContext as Lookalike
class Backend: pass
def expose(unknown, typed: Q.QQmlContext, engine: Q.QQmlEngine):
    unknown.setContextProperty("fake", Backend())
    unknown.rootContext().setContextProperty("unproven", Backend())
    Lookalike().setContextProperty("wrongPackage", Backend())
    typed.setContextProperty("direct", Backend())
    ctx = engine.rootContext()
    alias = ctx
    alias.setContextProperty("indirect", Backend())
    Q.QQmlContext(engine).setContextProperty("constructed", Backend())
    engine.setContextProperty("notContext", Backend())
    reassigned = Q.QQmlContext(engine)
    reassigned = unknown
    reassigned.setContextProperty("rebound", Backend())
""", """
    Item { id: a; visible: fake.ready }
    Item { id: b; visible: unproven.ready }
    Item { id: c; visible: wrongPackage.ready }
    Item { id: d; visible: direct.ready }
    Item { id: e; visible: indirect.ready }
    Item { id: f; visible: constructed.ready }
    Item { id: g; visible: notContext.ready }
    Item { id: h; visible: rebound.ready }
""")
    assert _links(result, "qml_context") == {
        (src, "references", "Backend") for src in ("d", "e", "f")
    }


def test_untyped_receiver_does_not_register_a_unique_class(tmp_path):
    py = tmp_path / "app.py"
    py.write_text("""from PyQt6.QtQml import QQmlContext
class Service: pass
def expose(ctx):
    ctx.setContextProperty("anything", Service())
""")
    assert not extract_python(py).get("python_qml_bindings")


@pytest.mark.parametrize("module,host", [
    ("QtQml", "QQmlEngine"), ("QtQml", "QQmlApplicationEngine"),
    ("QtQuick", "QQuickView"), ("QtQuickWidgets", "QQuickWidget"),
])
def test_known_root_context_survives_unrelated_attribute_writes(tmp_path, module, host):
    py = tmp_path / "app.py"
    py.write_text(f"""from PySide6.{module} import {host} as Host
from model import Backend
def setup():
    host = Host()
    settings().flag = True
    host.rootContext().setContextProperty("service", Backend())
""")
    assert extract_python(py).get("python_qml_bindings") == [
        ("context", "service", "model.Backend", "", "")
    ]


def test_qt_property_accessors_only_reference_declared_members(tmp_path):
    path = tmp_path / "backend.py"
    path.write_text("""from PyQt6.QtCore import pyqtProperty as Prop, pyqtSignal as Signal
class Backend:
    changed = Signal()
    def read(self): return 1
    def update(self, value): pass
    def reset(self): pass
    count = Prop(int, read, update, notify=changed)
    size = Prop(int, fget=read, fset=external, freset=reset, notify=other)
    @Prop(int, notify=changed)
    def scale(self): return 2
    @scale.setter
    def scale(self, v): self.changed.emit()
""")
    result = extract_python(path)
    assert _links(result, "property_read") == {
        ("count", "references", ".read()"), ("size", "references", ".read()"),
    }
    assert _links(result, "property_write") == {("count", "references", ".update()")}
    assert _links(result, "property_reset") == {("size", "references", ".reset()")}
    assert _links(result, "property_notify") == {
        (".scale()", "references", "changed()"), ("count", "references", "changed()"),
    }
    assert _links(result, "qt_emit") == {(".scale()", "emits", "changed()")}


def test_python_signal_connections_and_emissions_are_receiver_specific(tmp_path):
    path = tmp_path / "backend.py"
    path.write_text("""from PySide6.QtCore import QObject, Signal, Slot
class Backend(QObject):
    changed = Signal(int)
    def setup(self, unknown):
        self.changed[int].connect(self.refresh)
        self.changed.disconnect(self.refresh)
        self.changed.emit(1)
        unknown.changed.connect(self.refresh)
        self.changed.connect(unknown.refresh)
        unknown.changed.emit(2)
    @Slot(int)
    def refresh(self, value): pass
class Consumer:
    def wire(self):
        source = Backend()
        source.changed.connect(self.receive)
    def receive(self, value): pass
def handler(value): pass
backend = Backend()
backend.changed.connect(handler)
backend.changed.emit(2)
backend.changed.disconnect()
decoy = Backend()
decoy.changed = fake
decoy.changed.connect(handler)
""")
    result = extract_python(path)
    assert _links(result, "qt_connect") == {
        ("changed()", "connects", ".refresh()"), ("changed()", "connects", ".receive()"),
        ("changed()", "connects", "handler()"),
    }
    assert _links(result, "qt_disconnect") == {("changed()", "disconnects", ".refresh()")}
    assert _links(result, "qt_emit") == {
        (".setup()", "emits", "changed()"), ("backend.py", "emits", "changed()"),
    }
    assert sorted((e["source_location"], e["confidence"]) for e in result["edges"]
                  if e["relation"] in {"connects", "disconnects", "emits"}) == [
        ("L16", "INFERRED"), ("L20", "INFERRED"), ("L21", "INFERRED"),
        ("L5", "EXTRACTED"), ("L6", "EXTRACTED"), ("L7", "EXTRACTED"),
    ]


def test_imported_qt_events_keep_python_members_and_wiring_sites(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    sender, receiver, wire = [pkg / name for name in ("source.py", "sink.py", "wire.py")]
    sender.write_text("""from PyQt6.QtCore import QObject, pyqtSignal
class Source(QObject):
    ready = pyqtSignal([int], [str], name="published")
""")
    receiver.write_text("""from PyQt6.QtCore import QObject, pyqtSlot
class Sink(QObject):
    @pyqtSlot(int, name="display")
    def receive(self, value): pass
""")
    wire.write_text("""from .source import Source as Worker
import pkg.sink as ui
def wire():
    worker = Worker()
    alias = worker
    view = ui.Sink()
    alias.ready[int].connect(view.receive)
    worker.ready[int].emit(1)
    worker.ready[int].disconnect(view.receive)
""")
    decoy = tmp_path / "source.py"
    decoy.write_text(sender.read_text() + receiver.read_text())
    files = [wire, receiver, sender, decoy]
    for order in (files, files[::-1]):
        result = extract(order, root=tmp_path, cache_root=tmp_path / "cache")
        nodes = {n["id"]: (n["source_file"], n["label"]) for n in result["nodes"]}
        events = [e for e in result["edges"] if e["relation"] in {"connects", "disconnects", "emits"}]
        signal = ("pkg/source.py", "ready()")
        slot = ("pkg/sink.py", ".receive()")
        assert sorted((e["source_location"], e["relation"], nodes[e["source"]], nodes[e["target"]])
                      for e in events) == [
            ("L7", "connects", signal, slot), ("L8", "emits", ("pkg/wire.py", "wire()"), signal),
            ("L9", "disconnects", signal, slot),
        ]
        assert all(e["source_file"] == "pkg/wire.py" and e["confidence"] == "INFERRED"
                   for e in events)

    sender.write_text("class Source:\n    ready = object()\n")
    fresh = extract(files, root=tmp_path, cache_root=tmp_path / "cache")
    assert not any(e["relation"] in {"connects", "disconnects", "emits"} for e in fresh["edges"])
    assert [n["source_file"] for n in fresh["nodes"] if n.get("_qt_event_sites")] == ["pkg/wire.py"]


def test_imported_qt_events_support_local_callbacks_and_imported_receivers(tmp_path):
    worker = tmp_path / "worker.py"
    worker.write_text("""from PySide6.QtCore import QObject, Signal
class Worker(QObject):
    done = Signal()
    def start(self): pass
""")
    app = tmp_path / "app.py"
    app.write_text("""from PySide6.QtCore import QObject, Signal
from worker import Worker
def finish(): pass
class App(QObject):
    begin = Signal()
    def __init__(self):
        self.worker = Worker()
    def wire(self):
        self.begin.connect(self.worker.start)
        self.worker.done.connect(self.close)
    def close(self): pass
job = Worker()
job.done.connect(finish)
job.done.emit()
""")
    result = extract([app, worker], root=tmp_path, cache_root=tmp_path / "cache")
    assert _links(result, "qt_connect") == {
        ("begin()", "connects", ".start()"), ("done()", "connects", ".close()"),
        ("done()", "connects", "finish()"),
    }
    assert _links(result, "qt_emit") == {("app.py", "emits", "done()")}


def test_plain_imported_handler_must_still_be_callable(tmp_path):
    worker = tmp_path / "worker.py"
    worker.write_text("""from PySide6.QtCore import QObject, Signal
class Worker(QObject):
    done = Signal()
""")
    handler = tmp_path / "handler.py"
    handler.write_text("""class View:
    def __init__(self):
        self.hidden = None
    def hidden(self): pass
    def replaced(self): pass
    replaced = False
    def display(self): pass
""")
    app = tmp_path / "app.py"
    app.write_text("""from worker import Worker
from handler import View
job = Worker()
view = View()
job.done.connect(view.hidden)
job.done.connect(view.replaced)
job.done.connect(view.display)
""")
    result = extract([app, worker, handler], root=tmp_path, cache_root=tmp_path / "cache")
    assert _links(result, "qt_connect") == {("done()", "connects", ".display()")}


def test_imported_qt_events_reject_ambiguous_and_rebound_names(tmp_path):
    sources = [tmp_path / package / "model.py" for package in ("a", "b")]
    for path in sources:
        path.parent.mkdir()
        path.write_text("""from PySide6.QtCore import QObject, Signal, Property
class Model(QObject):
    changed = Signal()
    hidden = Signal()
    title = Property(str)
    def apply(self): pass
    def overridden(self): pass
    def replaced(self): pass
    replaced = None
    def __init__(self):
        self.hidden = None
        self.overridden = None
""")
    app = tmp_path / "app.py"
    app.write_text("""from a.model import Model as Known
from model import Model as Ambiguous
from missing import Model as External
def wire(unknown, other):
    sender = Known()
    receiver = Known()
    sender.changed.connect(receiver.apply)
    sender.changed.connect(receiver.title)
    sender.changed.connect(Ambiguous().apply)
    sender.changed.connect(unknown.apply)
    sender.changed.connect(receiver.overridden)
    sender.changed.connect(receiver.replaced)
    sender.hidden.emit()
    Ambiguous().changed.emit()
    External().changed.emit()
    replaced = Known()
    replaced = other
    replaced.changed.emit()
    sender.changed.disconnect(replaced.apply)
    shadow = Known()
    shadow.changed = other
    shadow.changed.emit()
    receiver2 = Known()
    receiver2.apply = other
    sender.changed.disconnect(receiver2.apply)
def hidden(Known):
    Known().changed.emit()
""")
    result = extract([app, *sources], root=tmp_path, cache_root=tmp_path / "cache")
    assert [(e["relation"], e["source_location"]) for e in result["edges"]
            if e["relation"] in {"connects", "disconnects", "emits"}] == [("connects", "L7")]
