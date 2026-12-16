"""Qt metadata is source evidence, not a build or a filesystem search."""
import json
from pathlib import Path
from textwrap import dedent

import pytest

from graphify.extractors.base import _make_id
from graphify.extractors.qt_metadata import extract_qt_metadata


def _extract(path: Path, text: str) -> dict:
    path.write_text(dedent(text).lstrip("\n"), encoding="utf-8")
    return extract_qt_metadata(path)


def test_qmldir_keeps_public_names_and_all_versions_in_source_order(tmp_path):
    path = tmp_path / "qmldir"
    result = _extract(path, """
        # Public types
        module Acme.Views
        singleton Theme 1.10 private/Colors.qml # public alias
        Panel 1.0 OldPanel.qml
        Panel 2.0 Panel.qml
        Spacer Space.qml
        internal Hidden Hidden.qml
        plugin example
        Invalid bad View.qml
        Dynamic 2.0 ${VIEW}.qml
    """)
    assert result["nodes"] == [{
        "id": _make_id(str(path)), "label": "qmldir", "file_type": "code",
        "source_file": str(path), "source_location": "L1",
    }]
    assert result["edges"] == []
    assert result["qt_metadata"] == [{
        "kind": "qmldir", "line": 2, "uri": "Acme.Views",
        "files": [
            {"kind": "qml", "path": "private/Colors.qml", "name": "Theme",
             "singleton": True, "version": "1.10", "line": 3},
            {"kind": "qml", "path": "OldPanel.qml", "name": "Panel", "version": "1.0", "line": 4},
            {"kind": "qml", "path": "Panel.qml", "name": "Panel", "version": "2.0", "line": 5},
            {"kind": "qml", "path": "Space.qml", "name": "Spacer", "line": 6},
        ],
    }]
    assert json.loads(json.dumps(result)) == result


@pytest.mark.parametrize("name", ["CMakeLists.txt", "views.cmake"])
def test_cmake_groups_files_by_literal_module_without_evaluating_lists(tmp_path, name):
    result = _extract(tmp_path / name, """
        project(Demo)
        qt_add_qml_module(${PROJECT_NAME}
            URI Acme.Views VERSION "1.10" RESOURCE_PREFIX "/qt/qml"
            QML_FILES Main.qml ${views} # Disabled.qml
                "ui/Other View.qml" $<TARGET_PROPERTY:Extra.qml>
            RESOURCES icons/view.svg
            SOURCES backend/View.cpp backend/View.h
            IMPORTS QtQuick
            OUTPUT_DIRECTORY build/unused.qml
        )
        QT6_ADD_QML_MODULE(other URI Acme.Other QML_FILES Other.qml)
    """)
    assert result["qt_metadata"] == [
        {"kind": "qml_module", "uri": "Acme.Views", "line": 2, "version": "1.10",
         "prefix": "/qt/qml", "files": [
             {"kind": "qml", "path": "Main.qml", "line": 4},
             {"kind": "qml", "path": "ui/Other View.qml", "line": 5},
             {"kind": "resource", "path": "icons/view.svg", "line": 6},
             {"kind": "source", "path": "backend/View.cpp", "line": 7},
             {"kind": "source", "path": "backend/View.h", "line": 7},
         ]},
        {"kind": "qml_module", "uri": "Acme.Other", "line": 11,
         "files": [{"kind": "qml", "path": "Other.qml", "line": 11}]},
    ]


def test_cmake_resource_signatures_distinguish_qrc_inputs_from_target_files(tmp_path):
    result = _extract(tmp_path / "assets.cmake", """
        qt_add_resources(out app.qrc;extra.qrc ${generated} OPTIONS -name ignored.qrc)
        qt6_add_resources(app "images" PREFIX /images BASE art
            FILES art/a.png "art/other image.png" ${CMAKE_SOURCE_DIR}/icon.png
            OPTIONS -compress 1
        )
    """)
    assert result["qt_metadata"] == [
        {"kind": "resources", "line": 1, "files": [
            {"kind": "resource", "path": "app.qrc", "line": 1},
            {"kind": "resource", "path": "extra.qrc", "line": 1},
        ]},
        {"kind": "resources", "line": 2, "prefix": "/images", "base": "art", "files": [
            {"kind": "resource", "path": "art/a.png", "line": 3},
            {"kind": "resource", "path": "art/other image.png", "line": 3},
        ]},
    ]


def test_cmake_bracket_arguments_are_literal_and_keep_following_arguments(tmp_path):
    result = _extract(tmp_path / "CMakeLists.txt", """
        qt_add_qml_module(app URI [=[Acme.Views]=] VERSION [[1.2]]
            QML_FILES [[Main.qml]] #[=[Ignore.qml]=] [==[ui/Other View.qml]==]
            [[)]] Last.qml
        )
        qt_add_resources(app res PREFIX [[/ui]] FILES [[#logo.png]] icons/next.png)
    """)
    assert result["qt_metadata"] == [
        {"kind": "qml_module", "uri": "Acme.Views", "version": "1.2", "line": 1, "files": [
            {"kind": "qml", "path": "Main.qml", "line": 2},
            {"kind": "qml", "path": "ui/Other View.qml", "line": 2},
            {"kind": "qml", "path": "Last.qml", "line": 3},
        ]},
        {"kind": "resources", "prefix": "/ui", "line": 5, "files": [
            {"kind": "resource", "path": "#logo.png", "line": 5},
            {"kind": "resource", "path": "icons/next.png", "line": 5},
        ]},
    ]


def test_cmake_multiline_brackets_do_not_swallow_the_next_command(tmp_path):
    result = _extract(tmp_path / "views.cmake", """
        qt_add_qml_module(app URI Demo QML_FILES [=[
        View.qml]=] Next.qml)
        qt_add_resources(out [[app.qrc]])
    """)
    assert [[item["path"] for item in group["files"]] for group in result["qt_metadata"]] == [
        ["View.qml", "Next.qml"], ["app.qrc"],
    ]
    assert [group["line"] for group in result["qt_metadata"]] == [1, 3]
    assert [item["line"] for item in result["qt_metadata"][0]["files"]] == [2, 2]


def test_unrelated_cmake_is_only_a_file_even_with_qt_examples(tmp_path):
    path = tmp_path / "CMakeLists.txt"
    result = _extract(path, '''
        # qt_add_resources(r fake.qrc)
        #[=[
        qt_add_qml_module(a URI Fake QML_FILES Bad.qml)
        ]=]
        set(example [[
        qt_add_qml_module(b URI Fake QML_FILES Bad.qml)
        ]])
        message("qt_add_resources(r fake.qrc)")
        custom_command(qt_add_resources(r fake.qrc))
        my_qt_add_qml_module(c URI Fake QML_FILES Bad.qml)
        add_executable(d main.cpp Bad.qml)
    ''')
    assert [n["label"] for n in result["nodes"]] == [path.name]
    assert result["qt_metadata"] == []
    assert result["edges"] == []


@pytest.mark.parametrize("name", ["demo.pro", "shared.pri"])
def test_qmake_assignments_keep_physical_lines_and_skip_other_commands(tmp_path, name):
    result = _extract(tmp_path / name, r"""
        RESOURCES += app.qrc \
            "art set.qrc" $$PWD/generated.qrc # other.qrc
        SOURCES = src/main.cpp
        HEADERS += src/Model.h
        QML_FILES += Main.qml $$files(*.qml) \
            "ui/My Page.qml"
        RESOURCES -= unused.qrc
        DISTFILES += Another.qml
        include(other.pri)
    """)
    assert result["qt_metadata"] == [
        {"kind": "qmake", "line": 1, "files": [
            {"kind": "resource", "path": "app.qrc", "line": 1},
            {"kind": "resource", "path": "art set.qrc", "line": 2},
        ]},
        {"kind": "qmake", "line": 3,
         "files": [{"kind": "source", "path": "src/main.cpp", "line": 3}]},
        {"kind": "qmake", "line": 4,
         "files": [{"kind": "header", "path": "src/Model.h", "line": 4}]},
        {"kind": "qmake", "line": 5, "files": [
            {"kind": "qml", "path": "Main.qml", "line": 5},
            {"kind": "qml", "path": "ui/My Page.qml", "line": 6},
        ]},
    ]


def test_qmake_bad_continuation_keeps_complete_lines_and_recovers(tmp_path):
    result = _extract(tmp_path / "demo.pro", r"""
        SOURCES += first.cpp \
            "second file.cpp" \
            "unterminated.cpp
        HEADERS += next.h
        SOURCES += "also broken
    """)
    assert result["qt_metadata"] == [
        {"kind": "qmake", "line": 1, "files": [
            {"kind": "source", "path": "first.cpp", "line": 1},
            {"kind": "source", "path": "second file.cpp", "line": 2},
        ]},
        {"kind": "qmake", "line": 4, "files": [
            {"kind": "header", "path": "next.h", "line": 4},
        ]},
    ]


def test_qmake_bad_quoted_expression_keeps_earlier_literal(tmp_path):
    result = _extract(tmp_path / "shared.pri", r"""
        SOURCES += first.cpp \
            $$files( \
                "unterminated.cpp
    """)
    assert result["qt_metadata"] == [
        {"kind": "qmake", "line": 1, "files": [{"kind": "source", "path": "first.cpp", "line": 1}]}
    ]


def test_qrc_reads_only_direct_file_elements_and_keeps_alias_separate(tmp_path):
    path = tmp_path / "ui.qrc"
    text = """
        <!DOCTYPE RCC>
        <RCC version="1.0">
          <!-- <qresource><file>ignored.qml</file></qresource> -->
          <qresource prefix="/ui">
            <file alias="public/Card.qml">
              ../views/Private.qml
            </file>
            <file>icons/A&amp;B.png</file>
            <file>${dynamic}.qml</file>
            <other><file>hidden.qml</file></other>
          </qresource>
          <qresource><file>main.qml</file></qresource>
        </RCC>
    """
    result = _extract(path, text)
    assert result["qt_metadata"] == [
        {"kind": "qrc", "line": 4, "prefix": "/ui", "files": [
            {"kind": "resource", "path": "../views/Private.qml", "alias": "public/Card.qml",
             "line": 5},
            {"kind": "resource", "path": "icons/A&B.png", "line": 8},
        ]},
        {"kind": "qrc", "line": 12,
         "files": [{"kind": "resource", "path": "main.qml", "line": 12}]},
    ]
    assert _extract(path, text) == result


@pytest.mark.parametrize(("name", "text"), [
    ("example.pro", 'QML_FILES += "$${dir}"Page.qml Real.qml'),
    ("example.cmake", 'qt_add_qml_module(app URI App QML_FILES views/"${name}".qml Real.qml)'),
    ("example.qrc", '<RCC><qresource prefix="$generated"><file>Bad.qml</file></qresource>'
                    '<qresource prefix="/"><file>Real.qml</file></qresource></RCC>'),
])
def test_dynamic_fragments_do_not_turn_into_paths_or_hide_other_literals(tmp_path, name, text):
    groups = _extract(tmp_path / name, text)["qt_metadata"]
    assert [item["path"] for group in groups for item in group["files"]] == ["Real.qml"]


@pytest.mark.parametrize(("name", "text"), [
    ("qmldir", "module A\nmodule B\nDuplicate A.qml"),
    ("broken.cmake", "qt_add_qml_module(app URI Invalid QML_FILES Invalid.qml"),
    ("example.cmake", "qt_add_qml_module(app URI ${module} QML_FILES Dynamic.qml)"),
    ("example.cmake", 'qt_add_resources(app res FILES "unterminated.qml)'),
    ("example.cmake", "qt_add_resources(app res FILES $<IF:$<BOOL:1>, Fake.qml ,Other.qml>)"),
    ("test.pro", "QML_FILES += /absolute.qml C:/drive.qml *.qml $$PWD/Test.qml"),
    ("test.pro", "QML_FILES == wrong.qml"),
    ("test.pri", "RESOURCES += stale.qrc \\"),
    ("test.qrc", "<RCC><qresource><file>Test.qml</file></qresource>"),
    ("test.qrc", '<!DOCTYPE RCC SYSTEM "other.dtd"><RCC><qresource><file>a</file></qresource></RCC>'),
    ("test.qrc", '<!DOCTYPE RCC [<!ENTITY n "Test.qml">]><RCC><qresource>'
                 '<file>&n;</file></qresource></RCC>'),
])
def test_malformed_or_dynamic_metadata_creates_no_facts(tmp_path, name, text):
    result = _extract(tmp_path / name, text)
    assert result["qt_metadata"] == []
    assert result["edges"] == []
