"""Qt declarations must resolve against the indexed corpus, not the filesystem."""
from pathlib import Path

import pytest

from graphify.build import mint_external_stubs_in_data
from graphify.detect import detect
from graphify.extract import collect_files, extract
from graphify.validate import assert_valid

pytest.importorskip("tree_sitter_qmljs")


def _write(root, files):
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")


def _extract(root, reverse=False):
    paths = collect_files(root)
    result = extract(paths[::-1] if reverse else paths, root=root, cache_root=root.parent / "cache")
    mint_external_stubs_in_data(result)
    assert_valid(result)
    return result


def _links(result, relation):
    nodes = {n["id"]: n for n in result["nodes"]}
    return {(nodes[e["source"]]["label"], nodes[e["target"]]["source_file"],
             nodes[e["target"]]["label"]) for e in result["edges"]
            if e["relation"] == relation and e["target"] in nodes and e["source"] in nodes}


def test_qt_build_inputs_follow_detection_and_ignore_rules(tmp_path):
    root = tmp_path / "project"
    files = {
        "CMakeLists.txt": "qt_add_qml_module(app URI Acme QML_FILES View.qml)",
        "more.cmake": "qt_add_resources(app icons FILES ui.qrc)",
        "ui.qrc": '<RCC><qresource><file>View.qml</file></qresource></RCC>',
        "ui.pro": "RESOURCES += ui.qrc",
        "ui.pri": "SOURCES += main.cpp",
        "qmldir": "module Acme\nMain 1.0 View.qml\n",
        "View.qml": "Item {}",
        "main.cpp": "int main() {}",
    }
    _write(root, {**files, "ignored/qmldir": "Other Hidden.qml",
                  ".graphifyignore": "ignored/\n", "Notes.txt": "ordinary document"})
    assert {p.name for p in collect_files(root)} == set(files)
    assert {Path(p).name for p in detect(root)["files"]["code"]} == set(files)
    result = _extract(root)
    assert {("CMakeLists.txt", "View.qml", "View.qml"), ("ui.pro", "ui.qrc", "ui.qrc"),
            ("ui.qrc", "View.qml", "View.qml"), ("ui.pri", "main.cpp", "main.cpp"),
            ("qmldir", "View.qml", "View.qml")} <= _links(result, "references")


def test_qmldir_resolves_by_namespace_and_version_not_basename(tmp_path):
    root = tmp_path / "project"
    _write(root, {
        "one/qmldir": "module First\nTile 1.0 Old.qml\nTile 1.10 Current.qml\nTile 2.0 Next.qml",
        "two/qmldir": "module Second\nTile 1.0 Other.qml",
        "one/Old.qml": "Item {}", "one/Current.qml": "Item {}", "one/Next.qml": "Item {}",
        "two/Other.qml": "Item {}", "unrelated/Tile.qml": "Item {}",
        "View.qml": "import First 1.9 as A\nimport Second 1.0 as B\n"
                    "Item { A.Tile { id: first } B.Tile { id: second } }",
        "Page.qml": "import First 1.11\nTile {}",
        "Bad.qml": "import First 3.0\nItem { Tile { id: incompatible } }",
        "Local.qml": 'import "two" as UI\nItem { UI.Tile { id: local } }',
        "Ambiguous.qml": "import First 1.0\nimport Second 1.0\nItem { Tile { id: ambiguous } }",
    })
    for reverse in (False, True):
        result = _extract(root, reverse)
        links = _links(result, "instantiates")
        assert {("first", "one/Old.qml", "Old"), ("second", "two/Other.qml", "Other"),
                ("local", "two/Other.qml", "Other")} <= links
        assert ("Page", "one/Current.qml", "Current") in _links(result, "inherits")
        assert not any(path for obj, path, _ in links if obj in {"incompatible", "ambiguous"})
        assert ("View.qml", "one/qmldir", "qmldir") in _links(result, "imports_from")


def test_project_types_can_shadow_builtins_without_linking_real_qt_types(tmp_path):
    root = tmp_path / "project"
    _write(root, {
        "Button.qml": "import QtQuick.Controls as Controls\nControls.Button {}",
        "Settings.qml": "QtObject {}",
        "other/Label.qml": "Text {}",
        "Main.qml": """import QtQuick
import QtQuick.Controls as Controls
Settings {
    property Button selected
    Button { id: projectButton }
    Controls.Button { id: qtButton }
    Label { id: unrelated }
}""",
    })
    for reverse in (False, True):
        result = _extract(root, reverse)
        assert _links(result, "instantiates") == {("projectButton", "Button.qml", "Button")}
        assert _links(result, "inherits") == {("Main", "Settings.qml", "Settings")}
        assert _links(result, "references") == {("selected", "Button.qml", "Button")}
        assert not any(n.get("_qml_stub") == "type" for n in result["nodes"])


def test_builtin_collision_uses_only_unambiguous_visible_exports(tmp_path):
    root = tmp_path / "project"
    _write(root, {
        "one/qmldir": "module First\nIcon 1.0 FirstIcon.qml",
        "one/FirstIcon.qml": "Item {}",
        "two/qmldir": "module Second\nIcon 1.0 SecondIcon.qml",
        "two/SecondIcon.qml": "Item {}",
        "View.qml": "import First 1.0\nItem { Icon { id: visible } }",
        "Other.qml": "import First 1.0\nimport Second 1.0\nItem { Icon { id: ambiguous } }",
        "Screen.qml": "Item { component Label: Text {} Label { id: local } }",
    })
    result = _extract(root)
    assert _links(result, "instantiates") == {
        ("visible", "one/FirstIcon.qml", "FirstIcon"), ("local", "Screen.qml", "Label"),
    }


def test_cached_builtin_use_tracks_component_addition_and_removal(tmp_path):
    root = tmp_path / "project"
    _write(root, {"View.qml": "Item { Button { id: action } }"})
    assert not _links(_extract(root), "instantiates")
    _write(root, {"Button.qml": "Item {}"})
    assert _links(_extract(root), "instantiates") == {("action", "Button.qml", "Button")}
    (root / "Button.qml").unlink()
    assert not _links(_extract(root), "instantiates")


def test_cmake_module_and_qmldir_singleton(tmp_path):
    root = tmp_path / "project"
    _write(root, {
        "CMakeLists.txt": "qt6_add_qml_module(app URI Acme.Views VERSION 1.0 QML_FILES ui/Panel.qml)",
        "ui/Panel.qml": "Item {}",
        "theme/qmldir": "module Theme\nsingleton Palette 1.0 Colors.qml",
        "theme/Colors.qml": 'pragma Singleton\nQtObject { property string accent: "blue" }',
        "View.qml": "import Acme.Views 1.0 as UI\nimport Theme 1.0\n"
                    "Item { UI.Panel { id: panel } property string hue: Palette.accent }",
    })
    result = _extract(root)
    assert ("panel", "ui/Panel.qml", "Panel") in _links(result, "instantiates")
    assert ("hue", "theme/Colors.qml", "accent") in _links(result, "references")


@pytest.mark.parametrize("module", [
    "ecm_add_qml_module(client URI Demo)\necm_target_qml_sources(client SOURCES ui/Page.qml)",
    "qt_add_qml_module(client URI Demo QML_FILES ui/Page.qml)",
])
def test_native_singletons_require_their_module_and_a_visible_member(tmp_path, module):
    root = tmp_path / "project"
    _write(root, {
        "CMakeLists.txt": "add_library(client STATIC src/Input.h ${generated})\n"
                          "add_library(other STATIC src/Other.h)\n" + module,
        "src/Input.h": """class Input : public QObject {
            Q_OBJECT
            QML_ELEMENT
            QML_SINGLETON
            Q_PROPERTY(bool active READ active)
        public:
            Q_INVOKABLE void clear();
            void internal();
        };""",
        "src/Other.h": """class Other : public QObject {
            Q_OBJECT
            QML_SINGLETON
            QML_ELEMENT
            Q_INVOKABLE void clear();
        };""",
        "ui/Page.qml": """Item {
            property bool enabled: Input.active
            function reset() { Input.clear(); Input.internal(); Other.clear() }
        }""",
        "outside/Other.qml": "Item { Component.onCompleted: Input.clear() }",
        "outside/Named.qml": "import Demo as Client\n"
                             "Item { Component.onCompleted: { Client.Input.clear(); Input.clear() } }",
    })
    for reverse in (False, True):
        result = _extract(root, reverse)
        assert _links(result, "calls") == {
            ("reset()", "src/Input.h", ".clear()"), ("Named", "src/Input.h", ".clear()"),
        }
        assert {link for link in _links(result, "references") if link[0] == "enabled"} == {
            ("enabled", "src/Input.h", "active"),
        }


def test_registered_cpp_singletons_do_not_grant_static_access_to_regular_types(tmp_path):
    root = tmp_path / "project"
    _write(root, {
        "native.cpp": """class Store : public QObject {
            Q_OBJECT
        public slots:
            void update();
        };
        void install(Store *store) {
            qmlRegisterSingletonInstance<Store>("Example", 1, 1, "Prefs", store);
            qmlRegisterType<Store>("Example", 1, 1, "Ordinary");
        }""",
        "Page.qml": "import Example 1.1\nItem { onClicked: Prefs.update() }",
        "Other.qml": "import Example 1.1\nItem { onClicked: Ordinary.update() }",
        "Old.qml": "import Example 1.0\nItem { onClicked: Prefs.update() }",
    })
    assert _links(_extract(root), "calls") == {("Page", "native.cpp", ".update()")}


def test_missing_or_excluded_export_never_binds_a_namesake(tmp_path):
    root = tmp_path / "project"
    _write(root, {
        "widgets/qmldir": "module Widgets\nButton 1.0 Secret.qml\nTile 1.0 Missing.qml",
        "widgets/Secret.qml": "Item {}", ".graphifyignore": "widgets/Secret.qml\n",
        "other/Tile.qml": "Item {}", "other/Secret.qml": "Item {}",
        "View.qml": "import Widgets 1.0 as W\nItem { W.Tile { id: tile } W.Button { id: btn } }",
    })
    result = _extract(root)
    assert not any(path for _, path, _ in _links(result, "instantiates"))
    assert not any(path for src, path, _ in _links(result, "references") if src == "qmldir")


def test_each_qml_user_of_a_registered_alias_resolves_without_unregistered_types(tmp_path):
    root = tmp_path / "project"
    _write(root, {
        "model.hpp": "class Backend : public QObject { Q_OBJECT\n QML_NAMED_ELEMENT(Model)\n};\n"
                     "class Plain {};\nnamespace App { class Service { Q_GADGET\n QML_ELEMENT\n }; }",
        "One.qml": "Item { Model { id: first } Plain { id: unregistered } }",
        "Two.qml": "Item { Model { id: second } Service { id: service } }",
    })
    links = _links(_extract(root), "instantiates")
    assert {("first", "model.hpp", "Backend"), ("second", "model.hpp", "Backend"),
            ("service", "model.hpp", "Service")} <= links
    assert not any(path for obj, path, _ in links if obj == "unregistered")


@pytest.mark.parametrize("language", ["cpp", "py"])
def test_native_registrations_obey_import_uri_alias_and_version(tmp_path, language):
    root = tmp_path / "project"
    cpp = """
        class Backend {};
        void setup() { qmlRegisterType<Backend>("App.Model", 1, 2, "Panel"); }
    """
    py = """from PySide6.QtQml import qmlRegisterType
from PySide6.QtCore import QObject
class Backend(QObject): pass
qmlRegisterType(Backend, "App.Model", 1, 2, "Panel")
"""
    provider = "provider." + language
    _write(root, {
        provider: cpp if language == "cpp" else py,
        "View.qml": "import App.Model 1.2\nItem { Panel { id: visible } }",
        "Named.qml": "import App.Model 1.3 as Data\nItem { Data.Panel { id: named } Panel { id: bare } }",
        "Older.qml": "import App.Model 1.1\nItem { Panel { id: older } }",
        "Other.qml": "import Unrelated 1.2\nItem { Panel { id: unrelated } }",
        "None.qml": "Item { Panel { id: missing } }",
    })
    for reverse in (False, True):
        links = _links(_extract(root, reverse), "instantiates")
        assert {(name, path, label) for name, path, label in links if path} == {
            ("visible", provider, "Backend"), ("named", provider, "Backend"),
        }
        assert {name for name, path, _ in links if not path} == {"bare", "older", "unrelated", "missing"}


def test_native_aliases_are_ambiguous_only_in_the_importing_scope(tmp_path):
    root = tmp_path / "project"
    _write(root, {
        "model.cpp": """class A {}; class B {};
            void init() {
                qmlRegisterType<A>("First", 1, 0, "Panel");
                qmlRegisterType<B>("Second", 1, 0, "Panel");
            }""",
        "View.qml": "import First as X\nimport Second as Y\nItem { X.Panel { id: a } Y.Panel { id: b } }",
        "Ambiguous.qml": "import First\nimport Second\nItem { Panel { id: both } }",
    })
    links = _links(_extract(root), "instantiates")
    assert links == {("a", "model.cpp", "A"), ("b", "model.cpp", "B"), ("both", "", "Panel")}


def test_declarative_native_types_and_singletons_are_not_globally_visible(tmp_path):
    root = tmp_path / "project"
    _write(root, {
        "native/CMakeLists.txt": "qt_add_qml_module(app URI App.UI SOURCES backend.hpp)",
        "native/backend.hpp": "class Backend { Q_OBJECT\n QML_NAMED_ELEMENT(Panel)\n };",
        "models.py": """from PySide6.QtCore import QObject, Slot
from PySide6.QtQml import QmlElement, QmlSingleton
QML_IMPORT_NAME = "App.UI"
QML_IMPORT_MAJOR_VERSION = 1
@QmlElement
@QmlSingleton
class Store(QObject):
    @Slot()
    def reset(self): pass
""",
        "View.qml": "import App.UI 1.0\nItem { Panel { id: right; onClicked: Store.reset() } }",
        "Wrong.qml": "import Other\nItem { Panel { id: wrong; onClicked: Store.reset() } }",
    })
    result = _extract(root)
    assert _links(result, "instantiates") == {
        ("right", "native/backend.hpp", "Backend"), ("wrong", "", "Panel"),
    }
    assert _links(result, "calls") == {("right", "models.py", ".reset()")}
