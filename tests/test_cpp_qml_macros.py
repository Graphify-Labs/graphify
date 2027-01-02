"""Qt's QML_* registration macros must not cost a C++ class its definition."""
from __future__ import annotations

from pathlib import Path

from graphify.extract import extract_cpp

_HEADER = """\
class Backend final : public QObject
{
    Q_OBJECT
    QML_ELEMENT
    QML_UNCREATABLE("Backend is provided by the application (see main).")
    Q_PROPERTY(QString name READ name NOTIFY pathChanged FINAL)
    Q_PROPERTY(QString path READ path NOTIFY pathChanged FINAL)

public:
    QString name() const { return name_; }
    Q_INVOKABLE void save();

signals:
    void pathChanged();
};
"""


def _nodes_by_label(tmp_path: Path, source: str) -> dict[str, dict]:
    header = tmp_path / "Backend.h"
    header.write_text(source, encoding="utf-8")
    return {node["label"]: node for node in extract_cpp(header)["nodes"]}


def test_class_with_qml_macros_keeps_its_definition(tmp_path: Path) -> None:
    nodes = _nodes_by_label(tmp_path, _HEADER)

    assert "Backend" in nodes
    assert nodes["Backend"]["source_location"] == "L1"
    assert nodes[".name()"]["source_location"] == "L10"


def test_crlf_and_trailing_comment(tmp_path: Path) -> None:
    source = _HEADER.replace("QML_ELEMENT", "QML_ELEMENT // exposed to QML")

    assert "Backend" in _nodes_by_label(tmp_path, source.replace("\n", "\r\n"))


def test_blanking_preserves_offsets() -> None:
    from graphify.extract import _normalize_cpp_qml_macros

    source = b'  QML_ELEMENT\r\n  QML_UNCREATABLE("a (b)");\r\n'

    result = _normalize_cpp_qml_macros(source)

    assert len(result) == len(source)
    assert result.split() == []
    assert result.count(b"\r\n") == 2


def test_comments_literals_and_other_uses_are_untouched() -> None:
    from graphify.extract import _normalize_cpp_qml_macros

    source = (
        b"/*\nQML_ELEMENT\n*/\n"
        b'auto s = R"(\nQML_ELEMENT\n)";\n'
        b"#define QML_THING\n"
        b"QML_FOO(a) void keep();\n"
        b"int x = QML_VALUE;\n"
    )

    assert _normalize_cpp_qml_macros(source) == source


def test_calls_to_other_qml_prefixed_names_are_kept(tmp_path: Path) -> None:
    source = tmp_path / "log.cpp"
    source.write_text(
        'void QML_LOG_WARN(const char *m) {}\n'
        "void run()\n{\n"
        '    QML_LOG_WARN("ready");\n'
        "}\n",
        encoding="utf-8",
    )

    result = extract_cpp(source)
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    calls = {
        (labels.get(edge["source"]), labels.get(edge["target"]))
        for edge in result["edges"]
        if edge["relation"] == "calls"
    }

    assert ("run()", "QML_LOG_WARN()") in calls
