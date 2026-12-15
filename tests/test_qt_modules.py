"""Qt declarations must resolve against the indexed corpus, not the filesystem."""
from pathlib import Path

import pytest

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
