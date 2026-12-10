"""Extraction coverage for QML."""
from __future__ import annotations

from graphify.extract import extract


def _labels(result: dict, kind: str | None = None) -> set[str]:
    labels = set()
    for node in result["nodes"]:
        if kind is not None and (node.get("metadata") or {}).get("kind") != kind:
            continue
        labels.add(node["label"])
    return labels


def _relation(result: dict, relation: str) -> set[tuple[str, str]]:
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    return {
        (labels.get(edge["source"], edge["source"]), labels.get(edge["target"], edge["target"]))
        for edge in result["edges"]
        if edge["relation"] == relation
    }


def test_qml_declarations_imports_and_skipped_builtins(tmp_path):
    helper = tmp_path / "backupstatus.js"
    helper.write_text("function recordedBackupDays() { return 1 }\n", encoding="utf-8")
    source = tmp_path / "StatusChips.qml"
    source.write_text(
        'import QtQuick\n'
        'import Emtron.UIComponents\n'
        'import "backupstatus.js" as BackupStatus\n'
        '// Rectangle { not a real item }\n'
        'Rectangle {\n'
        '    property var alerts: []\n'
        '    signal activateSession()\n'
        '    readonly property int daysSinceBackup: 1\n'
        '    function refresh() { return daysSinceBackup }\n'
        '    component StatusChip: Item { property string text }\n'
        '    /* Item { inside a comment } */\n'
        '    Text { text: "Item {" }\n'
        '    RowLayout { EmButton { } }\n'
        '    ConfigModel { }\n'
        '}\n',
        encoding="utf-8",
    )

    result = extract([source, helper], cache_root=tmp_path)

    assert "StatusChips.qml" in _labels(result, "file")
    assert {"alerts", "daysSinceBackup", "text"} <= _labels(result, "property")
    assert "activateSession" in _labels(result, "signal")
    assert "refresh()" in _labels(result, "function")
    assert "StatusChip" in _labels(result, "qml_component")
    assert {"QtQuick", "Emtron.UIComponents"} <= _labels(result, "qml_module")
    assert ("StatusChips.qml", "backupstatus.js") in _relation(result, "imports")
    uses = _relation(result, "uses")
    assert ("StatusChips.qml", "Rectangle") not in uses
    assert ("StatusChips.qml", "Item") not in uses
    assert ("StatusChips.qml", "Text") not in uses
    assert ("StatusChips.qml", "RowLayout") not in uses
    assert ("StatusChips.qml", "EmButton") not in uses
    assert ("StatusChips.qml", "ConfigModel") not in uses


def test_qml_use_links_the_one_file_that_defines_the_component(tmp_path):
    chip = tmp_path / "StatusChip.qml"
    chip.write_text("import QtQuick\nItem { property string text }\n", encoding="utf-8")
    screen = tmp_path / "StatusBar.qml"
    screen.write_text(
        "import QtQuick\nRectangle { StatusChip { text: \"ok\" } }\n",
        encoding="utf-8",
    )

    result = extract([chip, screen], cache_root=tmp_path)

    assert ("StatusBar.qml", "StatusChip.qml") in _relation(result, "uses")


def test_qml_use_stays_unlinked_when_two_files_share_the_name(tmp_path):
    first = tmp_path / "a"
    second = tmp_path / "b"
    first.mkdir()
    second.mkdir()
    (first / "StatusChip.qml").write_text("import QtQuick\nItem {}\n", encoding="utf-8")
    (second / "StatusChip.qml").write_text("import QtQuick\nItem {}\n", encoding="utf-8")
    screen = tmp_path / "StatusBar.qml"
    screen.write_text("import QtQuick\nRectangle { StatusChip {} }\n", encoding="utf-8")

    result = extract(
        [first / "StatusChip.qml", second / "StatusChip.qml", screen],
        cache_root=tmp_path,
    )

    assert ("StatusBar.qml", "StatusChip.qml") not in _relation(result, "uses")


def test_qml_extension_is_dispatched():
    from graphify.detect import CODE_EXTENSIONS
    from graphify.extract import _DISPATCH

    assert ".qml" in CODE_EXTENSIONS
    assert _DISPATCH[".qml"].__name__ == "extract_qml"
