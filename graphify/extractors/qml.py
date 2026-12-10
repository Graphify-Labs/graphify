"""Deterministic extraction for QML and Qt Quick UI files.

There is no tree-sitter grammar for QML in the install, so this is a
structural scan: imports, properties, signals, functions, inline components,
and instantiations of project components. Qt Quick built-ins are ignored so
Rectangle and Item do not become hubs. A use is linked to the component's
file only when exactly one file in the corpus owns that name.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from graphify.extractors.base import _make_id, _read_source_text

_QT_TYPES = frozenset({
    "AbstractButton", "Action", "AnchorAnimation", "AnchorChanges",
    "AnimatedImage", "AnimatedSprite", "Animation", "ApplicationWindow",
    "Behavior", "Binding", "BorderImage", "BusyIndicator", "Button",
    "ButtonGroup", "Canvas", "CheckBox", "CheckDelegate", "ColorAnimation",
    "Column", "ColumnLayout", "ComboBox", "Component", "Connections",
    "Control", "DelayButton", "Dial", "Dialog", "DialogButtonBox", "Drawer",
    "DropShadow", "FastBlur", "Flickable", "Flipable", "Flow", "FocusScope",
    "Frame", "Glow", "Gradient", "GradientStop", "Grid", "GridLayout",
    "GridView", "GroupBox", "Image", "InnerShadow", "Instantiator", "Item",
    "ItemDelegate", "Label", "LinearGradient", "ListView", "Loader", "Menu",
    "MenuBar", "MenuItem", "MenuSeparator", "MouseArea", "MultiPointTouchArea",
    "NumberAnimation", "OpacityAnimator", "OpacityMask", "Overlay", "Page",
    "PageIndicator", "Pane", "ParallelAnimation", "ParentChange", "PathView",
    "PauseAnimation", "Popup", "ProgressBar", "PropertyAction",
    "PropertyAnimation", "PropertyChanges", "RadioButton", "RadioDelegate",
    "RangeSlider", "Rectangle", "Repeater", "RotationAnimation", "RoundButton",
    "Row", "RowLayout", "ScrollBar", "ScrollIndicator", "ScrollView",
    "SequentialAnimation", "ShaderEffect", "Shape", "ShapePath", "Shortcut",
    "Slider", "SpinBox", "SplitView", "StackLayout", "StackView", "State",
    "SwipeDelegate", "SwipeView", "Switch", "SwitchDelegate", "TabBar",
    "TabButton", "TableView", "Text", "TextArea", "TextEdit", "TextField",
    "TextInput", "TextMetrics", "Timer", "ToolBar", "ToolButton",
    "ToolSeparator", "ToolTip", "Transition", "Tumbler", "Window",
})

_PROPERTY_RE = re.compile(
    r"(?:default[ \t]+|readonly[ \t]+|required[ \t]+)*"
    r"\bproperty[ \t]+"
    r"(?:alias[ \t]+(?P<alias>[A-Za-z_]\w*)"
    r"|(?P<type>[A-Za-z_][\w.]*(?:[ \t]*<[^>\n]+>)?)[ \t]+(?P<name>[A-Za-z_]\w*))"
)
_SIGNAL_RE = re.compile(r"\bsignal[ \t]+([A-Za-z_]\w*)")
_FUNCTION_RE = re.compile(r"\bfunction[ \t]+([A-Za-z_]\w*)[ \t]*\(")
_TYPE_RE = re.compile(r"(?<![\w.])([A-Z][A-Za-z0-9_]*)[ \t]*\{")
_COMPONENT_RE = re.compile(r"\bcomponent[ \t]+([A-Za-z_]\w*)[ \t]*:")
_IMPORT_RE = re.compile(r"(?m)^[ \t]*import[ \t]+(.+)$")
_QUOTED_RE = re.compile(r"""^\s*(['"])(.+?)\1""")


def _mask_comments(text: str) -> str:
    """Blank comments only, so import paths inside quotes survive."""
    out = list(text)
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            j = text.find("\n", i)
            if j < 0:
                j = n
            for k in range(i, j):
                out[k] = " "
            i = j
            continue
        if c == "/" and nxt == "*":
            j = text.find("*/", i + 2)
            end = n if j < 0 else j + 2
            for k in range(i, end):
                if text[k] != "\n":
                    out[k] = " "
            i = end
            continue
        i += 1
    return "".join(out)


def _mask(text: str) -> str:
    """Blank comments and strings. Newlines stay so line numbers do not move."""
    out = list(_mask_comments(text))
    text = "".join(out)
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in "\"'`":
            quote = c
            out[i] = " "
            i += 1
            while i < n and text[i] != "\n":
                if text[i] == "\\":
                    out[i] = " "
                    i += 1
                    if i < n and text[i] != "\n":
                        out[i] = " "
                        i += 1
                    continue
                if text[i] == quote:
                    out[i] = " "
                    i += 1
                    break
                out[i] = " "
                i += 1
            continue
        i += 1
    return "".join(out)


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def extract_qml(path: Path) -> dict:
    try:
        text = _read_source_text(path)
    except OSError as exc:
        return {"nodes": [], "edges": [], "error": str(exc)}
    if "\x00" in text:
        return {"nodes": [], "edges": [], "error": "binary file"}

    source_file = str(path)
    file_id = _make_id(source_file)
    comments_hidden = _mask_comments(text)
    masked = _mask(text)
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    uses: list[dict[str, Any]] = []
    seen: set[str] = set()
    seen_edges: set[tuple[str, str, str]] = set()

    def add_node(nid: str, label: str, line: int, kind: str) -> None:
        if not nid or nid in seen:
            return
        seen.add(nid)
        nodes.append({
            "id": nid,
            "label": label,
            "file_type": "code",
            "source_file": source_file,
            "source_location": f"L{line}",
            "metadata": {"language": "qml", "kind": kind},
        })

    def add_edge(src: str, tgt: str, relation: str, line: int, **extra: Any) -> None:
        key = (src, tgt, relation)
        if not src or not tgt or src == tgt or key in seen_edges:
            return
        seen_edges.add(key)
        edge: dict[str, Any] = {
            "source": src,
            "target": tgt,
            "relation": relation,
            "confidence": "EXTRACTED",
            "source_file": source_file,
            "source_location": f"L{line}",
            "weight": 1.0,
        }
        edge.update(extra)
        edges.append(edge)

    add_node(file_id, path.name, 1, "file")

    for match in _IMPORT_RE.finditer(comments_hidden):
        line = _line_of(text, match.start())
        rest = match.group(1).strip()
        quoted = _QUOTED_RE.match(rest)
        if quoted:
            spec = quoted.group(2)
            if spec.startswith("qrc:"):
                continue
            target = (path.parent / spec)
            if not target.is_file():
                continue
            add_edge(
                file_id, _make_id(str(target.resolve())), "imports", line,
                target_file=str(target.resolve()),
            )
            continue
        module = rest.split()[0] if rest.split() else ""
        if not module or module == "as":
            continue
        mod_id = _make_id(source_file, "import", module)
        add_node(mod_id, module, line, "qml_module")
        add_edge(file_id, mod_id, "imports", line)

    for match in _COMPONENT_RE.finditer(masked):
        name = match.group(1)
        line = _line_of(text, match.start())
        nid = _make_id(source_file, "component", name)
        add_node(nid, name, line, "qml_component")
        add_edge(file_id, nid, "contains", line)

    for match in _PROPERTY_RE.finditer(masked):
        name = match.group("alias") or match.group("name")
        if not name:
            continue
        line = _line_of(text, match.start())
        nid = _make_id(source_file, "prop", name)
        add_node(nid, name, line, "property")
        add_edge(file_id, nid, "contains", line)

    for match in _SIGNAL_RE.finditer(masked):
        name = match.group(1)
        line = _line_of(text, match.start())
        nid = _make_id(source_file, "signal", name)
        add_node(nid, name, line, "signal")
        add_edge(file_id, nid, "contains", line)

    for match in _FUNCTION_RE.finditer(masked):
        name = match.group(1)
        line = _line_of(text, match.start())
        nid = _make_id(source_file, "fn", name)
        add_node(nid, f"{name}()", line, "function")
        add_edge(file_id, nid, "contains", line)

    used: set[str] = set()
    for match in _TYPE_RE.finditer(masked):
        name = match.group(1)
        if name in _QT_TYPES or name in used:
            continue
        if masked[max(0, match.start() - 6):match.start()].rstrip().endswith("enum"):
            continue
        used.add(name)
        uses.append({
            "source_file": source_file,
            "type": name,
            "line": _line_of(text, match.start()),
        })

    return {"nodes": nodes, "edges": edges, "qml_uses": uses}


def resolve_qml_component_uses(
    per_file: list[dict], all_nodes: list[dict], all_edges: list[dict]
) -> None:
    """Point each instantiation at the one file or inline component of that name.

    Qt builds a component from ``Foo.qml`` and from ``component Foo:``. A use
    is linked only when the corpus has exactly one such owner. Two files with
    the same name stay unlinked rather than picking one.
    """
    owners: dict[str, list[str]] = {}
    file_ids: dict[str, str] = {}
    for node in all_nodes:
        metadata = node.get("metadata")
        if not isinstance(metadata, dict) or metadata.get("language") != "qml":
            continue
        nid = node.get("id")
        source = node.get("source_file")
        if not isinstance(nid, str):
            continue
        kind = metadata.get("kind")
        if kind == "file" and isinstance(source, str):
            file_ids.setdefault(source, nid)
            owners.setdefault(Path(source).stem.casefold(), []).append(nid)
        elif kind == "qml_component":
            label = str(node.get("label") or "")
            if label:
                owners.setdefault(label.casefold(), []).append(nid)

    existing = {
        (edge.get("source"), edge.get("target"), edge.get("relation"))
        for edge in all_edges
    }
    for result in per_file:
        for use in result.get("qml_uses") or []:
            source = use.get("source_file")
            type_name = str(use.get("type") or "")
            if not isinstance(source, str) or not type_name:
                continue
            src = file_ids.get(source)
            found = owners.get(type_name.casefold()) or []
            if src is None or len(found) != 1 or found[0] == src:
                continue
            key = (src, found[0], "uses")
            if key in existing:
                continue
            existing.add(key)
            all_edges.append({
                "source": src,
                "target": found[0],
                "relation": "uses",
                "confidence": "EXTRACTED",
                "source_file": source,
                "source_location": f"L{use.get('line') or 1}",
                "weight": 1.0,
            })
