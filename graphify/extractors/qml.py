"""QML extractor: object trees, id references, embedded JS calls.

QML (Qt Quick) files declare a tree of typed objects, e.g.::

    Item {
        id: root
        property string title: "hello"
        Text { text: root.title }
    }

The QML engine itself enforces that type names (real child objects, e.g.
``Text``) start uppercase and property/grouped-binding names (e.g.
``anchors { ... }``) start lowercase, so that single check reliably tells a
real nested component apart from a grouped-binding block without any
heuristics.

A ``.qml`` file is itself a reusable component named after its filename
(``LiquidGlassTabsView.qml`` defines a component usable elsewhere as
``LiquidGlassTabsView { ... }``), so the root object becomes the file's
"component" node, and instantiations of known-custom (non-builtin) type
names become sourceless stubs resolved in the importing file's Qt scope.
"""
from __future__ import annotations

import re

from pathlib import Path
from graphify.extractors.base import _LANGUAGE_BUILTIN_GLOBALS, _file_stem, _make_id, _read_text
from graphify.extractors.qml_js import is_js_call, is_script_import, js_bindings
from graphify.ids import DeclIdRegistry, decl_salt

# Common Qt Quick / Qt Quick Controls / Qt Quick Layouts built-in type names.
# Bare names can also be project components. Resolve those uses against the
# admitted corpus without creating shared stubs for actual framework types.
_QML_BUILTIN_TYPES: frozenset[str] = frozenset({
    # QtQuick basics
    "Item", "Rectangle", "Text", "TextInput", "TextEdit", "Image",
    "BorderImage", "AnimatedImage", "MouseArea", "TapHandler", "PinchHandler",
    "DragHandler", "HoverHandler", "WheelHandler", "FocusScope", "QtObject",
    "Component", "Loader", "Repeater", "Timer", "Binding", "PropertyChanges",
    "SystemPalette", "Shortcut", "Action",
    # Positioners / layouts
    "Column", "Row", "Grid", "Flow", "ColumnLayout", "RowLayout",
    "GridLayout", "StackLayout", "Layout", "Positioner",
    # Views
    "ListView", "GridView", "PathView", "TableView", "Flickable",
    "ScrollView", "SwipeView", "StackView", "ListModel", "ListElement",
    "XmlListModel", "DelegateModel", "VisualDataModel",
    # States/animations/transforms
    "State", "Transition", "StateGroup", "PropertyAnimation",
    "NumberAnimation", "ColorAnimation", "RotationAnimation", "Vector3dAnimation",
    "SpringAnimation", "SmoothedAnimation", "SequentialAnimation",
    "ParallelAnimation", "PauseAnimation", "ScriptAction", "PropertyAction",
    "Behavior", "AnchorAnimation", "AnchorChanges", "ParentAnimation",
    "ParentChange", "Transform", "Translate", "Scale", "Rotation", "Matrix4x4",
    # Shapes / graphics / effects
    "Canvas", "Shape", "ShapePath", "ShaderEffect", "ShaderEffectSource",
    "Gradient", "GradientStop", "LinearGradient", "RadialGradient",
    "ConicalGradient", "OpacityMask", "MultiEffect", "Particle",
    "ParticleSystem", "Emitter", "ImageParticle",
    # Input / controls (Qt Quick Controls 1/2)
    "Button", "Label", "CheckBox", "RadioButton", "Switch", "Slider",
    "RangeSlider", "Dial", "SpinBox", "ComboBox", "TextArea", "TextField",
    "ProgressBar", "BusyIndicator", "Tumbler", "ScrollBar", "ScrollIndicator",
    "ToolBar", "ToolButton", "ToolSeparator", "TabBar", "TabButton",
    "Menu", "MenuItem", "MenuSeparator", "MenuBar", "MenuBarItem",
    "Popup", "Dialog", "DialogButtonBox", "Drawer", "Page", "PageIndicator",
    "ApplicationWindow", "Window", "Frame", "GroupBox", "Pane", "Control",
    "Container", "SplitView", "Overlay", "Tooltip", "RoundButton",
    "DelayButton", "IconLabel",
    # Connections / signals plumbing
    "Connections",
    # Fonts / palettes / misc value-ish objects that still appear as UI objects
    "FontLoader", "FontMetrics", "TextMetrics", "Screen", "Settings",
    "ApplicationWindowAttached", "Icon",
})

# QML property "type" tokens that are language built-in value types, not
# custom in-repo type references (so `property int foo` shouldn't try to
# resolve `int` as a cross-file symbol).
_QML_VALUE_TYPES: frozenset[str] = frozenset({
    "int", "bool", "real", "double", "string", "url", "color", "var",
    "variant", "alias", "date", "point", "rect", "size", "font",
    "list", "vector2d", "vector3d", "vector4d", "quaternion", "matrix4x4",
})


def _last_segment(name: str) -> str:
    """`A.B.C` (a nested_identifier's text) -> `C`."""
    return name.rsplit(".", 1)[-1] if name else name


def _is_component_type(name: str) -> bool:
    seg = _last_segment(name)
    return bool(seg) and seg[0].isupper()


def _import_label(source_text: str, is_string_import: bool) -> str:
    if is_string_import:
        # Directory-style import: import "../common" -- use the trailing
        # path segment as the module label.
        return source_text.strip('"').rstrip("/").rsplit("/", 1)[-1] or source_text
    return source_text


def extract_qml(path: Path) -> dict:
    """Extract components, object trees, id references, and embedded-JS calls from a .qml file."""
    try:
        import tree_sitter_qmljs as tsqml
        from tree_sitter import Language, Parser
    except ImportError:
        return {"nodes": [], "edges": [], "error": "tree-sitter-qmljs not installed (optional [qml] extra)"}

    try:
        language = Language(tsqml.language())
        parser = Parser(language)
        source = path.read_bytes()
        tree = parser.parse(source)
        root = tree.root_node
    except Exception as e:
        return {"nodes": [], "edges": [], "error": str(e)}

    stem = _file_stem(path)
    str_path = str(path)
    component_label = path.stem

    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    seen_edge_keys: set[tuple] = set()
    id_table: dict[tuple[str, str], str | None] = {}
    methods: dict[tuple[str, str], str | None] = {}
    properties: set[tuple[str, str]] = set()
    signal_params: dict[tuple[str, str], set[str]] = {}
    member_owner: dict[str, str] = {}
    component_root: dict[str, str] = {}
    deferred_exprs: list[tuple[str, object, str, str]] = []
    context_refs = []
    qml_imports: list[dict] = []
    builtin_namespaces: set[str] = set()
    script_aliases: set[str] = set()
    script_refs = []

    def add_node(nid: str, label: str, line: int, *, stub_kind: str | None = None) -> dict | None:
        if nid in nodes:
            return None
        node: dict = {
            "id": nid,
            "label": label,
            "file_type": "code",
            "source_file": "" if stub_kind else str_path,
            "source_location": "" if stub_kind else f"L{line}",
        }
        if stub_kind:
            node["_qml_stub"] = stub_kind
            node["origin_file"] = str_path
        nodes[nid] = node
        return node

    def member_id(owner: str, name: str) -> str:
        nid = _make_id(owner, name)
        if nid in nodes:
            return DeclIdRegistry().resolve(nid, name, "qml_member", nodes)
        return nid

    def declare_method(owner: str, name: str) -> str:
        nid = member_id(owner, name)
        methods[owner, name] = None if (owner, name) in methods else nid
        return nid

    def add_edge(src: str, tgt: str, relation: str, line: int,
                 confidence: str = "EXTRACTED", weight: float = 1.0,
                 context: str | None = None) -> None:
        key = (src, tgt, relation, context)
        if key in seen_edge_keys:
            return
        seen_edge_keys.add(key)
        edge: dict = {
            "source": src,
            "target": tgt,
            "relation": relation,
            "confidence": confidence,
            "source_file": str_path,
            "source_location": f"L{line}",
            "weight": weight,
        }
        if context:
            edge["context"] = context
        edges.append(edge)

    def add_type_use(owner: str, type_name: str, relation: str, line: int) -> None:
        prefix, _, name = type_name.rpartition(".")
        if not name:
            return
        if name in _QML_BUILTIN_TYPES:
            if not prefix:
                uses = nodes[owner].setdefault("_qml_builtin_uses", {})
                uses.setdefault(name, (relation, line))
                return
            if prefix in builtin_namespaces:
                return
        nid = _make_id("qml_type", type_name, decl_salt(type_name))
        add_node(nid, type_name, line, stub_kind="type")
        if nid != owner:
            add_edge(owner, nid, relation, line, context="type" if relation == "references" else None)

    file_nid = _make_id(str(path))
    add_node(file_nid, path.name, 1)

    def find_binding(init_node, name: str):
        """First direct `ui_binding` child of an initializer with the given name."""
        if init_node is None:
            return None
        for m in init_node.named_children:
            if m.type == "ui_binding":
                nm = m.child_by_field_name("name")
                if nm is not None and _read_text(nm, source) == name:
                    return m.child_by_field_name("value")
        return None

    def unwrap_expr(value_node):
        """`ui_binding`/`ui_property` values wrap the real JS expr in expression_statement."""
        if value_node is not None and value_node.type == "expression_statement" and value_node.named_child_count == 1:
            return value_node.named_children[0]
        return value_node

    def walk_object(obj_node, parent_nid: str, *, is_root: bool = False, forced_name: str | None = None) -> None:
        # ui_annotated_object wraps a real definition behind a "definition" field.
        if obj_node.type == "ui_annotated_object":
            inner = obj_node.child_by_field_name("definition")
            if inner is not None:
                walk_object(inner, parent_nid, is_root=is_root, forced_name=forced_name)
            return

        type_name_node = obj_node.child_by_field_name("type_name")
        if type_name_node is None:
            return
        type_name = _read_text(type_name_node, source)
        line = obj_node.start_point[0] + 1
        init = obj_node.child_by_field_name("initializer")

        if not is_root and forced_name is None and not _is_component_type(type_name):
            # Grouped binding, e.g. `anchors { left: parent.left }` -- not a
            # real child object. Attribute its members to the parent instead.
            if init is not None:
                walk_members(init, parent_nid)
            return

        id_value = None
        id_val_node = find_binding(init, "id")
        if id_val_node is not None:
            expr = unwrap_expr(id_val_node)
            if expr is not None and expr.type == "identifier":
                id_value = _read_text(expr, source)

        if forced_name is not None:
            base = stem if parent_nid == file_nid else parent_nid
            nid, label = member_id(base, forced_name), forced_name
        elif id_value:
            scope = component_root[parent_nid]
            nid, label = _make_id(scope, "id", id_value, decl_salt(id_value)), id_value
            if nid in nodes:
                nid = DeclIdRegistry().resolve(nid, id_value, "qml_id", nodes)
        else:
            # Column, not just line, disambiguates two same-typed anonymous
            # siblings that start on the same source line (e.g. a compact
            # `Row { Text{} Text{} }` one-liner, or array-literal children)
            # -- keying by line alone would collapse them into one node (#2).
            col = obj_node.start_point[1]
            nid = _make_id(stem, type_name, f"L{line}C{col}")
            label = _last_segment(type_name)

        obj = add_node(nid, label, line)
        if obj is not None:
            if is_root and parent_nid != file_nid:
                obj["_qml_inline"] = True
            value = unwrap_expr(find_binding(init, "objectName"))
            if value and value.type == "string" and not value.has_error:
                text = _read_text(value, source)[1:-1]
                if text and "\\" not in text:
                    obj["_qml_object_name"] = text
        component_root[nid] = nid if is_root else component_root[parent_nid]
        if id_value:
            key = component_root[nid], id_value
            id_table[key] = None if key in id_table else nid
        add_edge(parent_nid, nid, "contains", line)

        add_type_use(nid, type_name, "inherits" if is_root else "instantiates", line)

        if init is not None:
            walk_members(init, nid)

    def walk_behavior(node, parent_nid: str) -> None:
        # `Behavior on width { NumberAnimation { ... } }` -- always a real
        # anonymous child object (its own type_name, e.g. NumberAnimation),
        # never a grouped binding.
        type_name_node = node.child_by_field_name("type_name")
        line = node.start_point[0] + 1
        col = node.start_point[1]
        type_name = _read_text(type_name_node, source) if type_name_node else "Behavior"
        nid = _make_id(stem, type_name, f"L{line}C{col}")
        add_node(nid, _last_segment(type_name), line)
        component_root[nid] = component_root[parent_nid]
        add_edge(parent_nid, nid, "contains", line)
        add_type_use(nid, type_name, "instantiates", line)
        init = node.child_by_field_name("initializer")
        if init is not None:
            walk_members(init, nid)

    def add_property_type_ref(owner_nid: str, type_node, line: int) -> None:
        if type_node is None:
            return
        if type_node.type == "ui_list_property_type":
            for c in type_node.named_children:
                add_property_type_ref(owner_nid, c, line)
            return
        text = _read_text(type_node, source)
        if not text or text in _QML_VALUE_TYPES:
            return
        add_type_use(owner_nid, text, "references", line)

    def walk_members(init_node, owner_nid: str) -> None:
        for m in init_node.named_children:
            t = m.type
            if t == "ui_annotated_object_member":
                inner = m.child_by_field_name("definition") or m.child_by_field_name("member")
                if inner is not None:
                    walk_members_single(inner, owner_nid)
                continue
            walk_members_single(m, owner_nid)

    def walk_value(val, owner_nid: str, source_nid: str, ctx: str, handler: str = "") -> None:
        if val.type == "ui_object_definition":
            walk_object(val, owner_nid)
        elif val.type == "ui_object_array":
            for el in val.named_children:
                if el.type == "ui_object_definition":
                    walk_object(el, owner_nid)
        else:
            expr = unwrap_expr(val)
            if expr is None:
                return
            if expr.type in ("function_expression", "arrow_function"):
                handler = ""
            deferred_exprs.append((source_nid, expr, ctx, handler))

    def walk_members_single(m, owner_nid: str) -> None:
        t = m.type
        line = m.start_point[0] + 1

        if t == "ui_object_definition":
            walk_object(m, owner_nid)
            return

        if t == "ui_object_definition_binding":
            walk_behavior(m, owner_nid)
            return

        if t == "ui_binding":
            name_node = m.child_by_field_name("name")
            name = _read_text(name_node, source) if name_node else ""
            val = m.child_by_field_name("value")
            if name == "id":
                return  # already consumed when the owner object was created
            if val is None:
                return
            ctx = "event" if re.match(r"^on[A-Z]", _last_segment(name)) else "value"
            walk_value(val, owner_nid, owner_nid, ctx, name)
            return

        if t == "ui_property":
            name_node = m.child_by_field_name("name")
            if name_node is None:
                return
            pname = _read_text(name_node, source)
            properties.add((owner_nid, pname))
            pnid = member_id(owner_nid, pname)
            add_node(pnid, pname, line)
            add_edge(owner_nid, pnid, "defines", line)
            add_property_type_ref(pnid, m.child_by_field_name("type"), line)
            val = m.child_by_field_name("value")
            if val is not None:
                member_owner[pnid] = owner_nid
                walk_value(val, owner_nid, pnid, "value")
            return

        if t == "ui_signal":
            name_node = m.child_by_field_name("name")
            if name_node is None:
                return
            name = _read_text(name_node, source)
            nid = declare_method(owner_nid, name)
            add_node(nid, f"{name}()", line)
            add_edge(owner_nid, nid, "defines", line, context="signal")
            params = m.child_by_field_name("parameters")
            if params is not None:
                handler = "on" + name[:1].upper() + name[1:]
                for p in params.named_children:
                    if p.type == "ui_signal_parameter":
                        add_property_type_ref(nid, p.child_by_field_name("type"), line)
                        if param := p.child_by_field_name("name"):
                            names = signal_params.setdefault((owner_nid, handler), set())
                            names.add(_read_text(param, source))
            return

        if t in ("function_declaration", "generator_function_declaration"):
            name_node = m.child_by_field_name("name")
            if name_node is None:
                return
            name = _read_text(name_node, source)
            nid = declare_method(owner_nid, name)
            add_node(nid, f"{name}()", line)
            add_edge(owner_nid, nid, "defines", line)
            member_owner[nid] = owner_nid
            deferred_exprs.append((nid, m, "value", ""))
            return

        if t == "ui_inline_component":
            # `component Foo: Rectangle { ... }` -- Foo's underlying object is a
            # real object definition (id/type-stub/members all apply exactly as
            # for any other child object), just named by the component
            # declaration rather than by an `id:` binding or its type name.
            name_node = m.child_by_field_name("name")
            comp_node = m.child_by_field_name("component")
            if name_node is not None and comp_node is not None and comp_node.type == "ui_object_definition":
                name = _read_text(name_node, source)
                walk_object(comp_node, owner_nid, is_root=True, forced_name=name)
            return

        if t == "enum_declaration":
            name_node = m.child_by_field_name("name")
            if name_node is not None:
                name = _read_text(name_node, source)
                nid = member_id(owner_nid, name)
                add_node(nid, name, line)
                add_edge(owner_nid, nid, "defines", line, context="enum")
            return

        # ui_required, ui_pragma, variable_declaration, comments, etc. --
        # no graph-worthy content.
        return

    # ---- locate import statements + the root object ----
    root_object = None
    for child in root.named_children:
        if child.type == "ui_import":
            src_node = child.child_by_field_name("source")
            if src_node is None:
                continue
            is_string = src_node.type == "string"
            raw = _read_text(src_node, source)
            if is_string:
                raw = raw[1:-1]
            alias = child.child_by_field_name("alias")
            version = child.child_by_field_name("version")
            line = child.start_point[0] + 1
            entry: dict = {
                "source": raw, "alias": _read_text(alias, source) if alias else "",
                "version": _read_text(version, source) if version else "",
                "line": line, "is_path": is_string,
            }
            qml_imports.append(entry)
            if not is_string and entry["alias"] and raw.split(".")[0] in {"QtQuick", "QtQml"}:
                builtin_namespaces.add(entry["alias"])
            if is_script_import(entry):
                if entry["alias"]:
                    script_aliases.add(entry["alias"])
                label = raw
                tgt_nid = _make_id("qml_import", label, decl_salt(raw))
            else:
                label = _import_label(raw, is_string)
                if not label:
                    continue
                tgt_nid = _make_id("qml_import", label)
            add_node(tgt_nid, label, line, stub_kind="import")
            add_edge(file_nid, tgt_nid, "imports_from", line, context="import")
        elif child.type in ("ui_object_definition", "ui_annotated_object") and root_object is None:
            root_object = child

    if root_object is not None:
        walk_object(root_object, file_nid, is_root=True, forced_name=component_label)

    # ---- pass 2: scan deferred JS expressions for id references + calls ----
    namespaces = {entry["alias"] for entry in qml_imports if entry["alias"] and not is_script_import(entry)}

    def local_method(owner: str, name: str) -> str | None:
        if (owner, name) in properties:
            return None
        return methods.get((owner, name), methods.get((component_root[owner], name)))

    def scan_expr(owner_nid: str, node, ctx: str, bound: frozenset[str]) -> None:
        if node is None:
            return
        t = node.type
        owner = member_owner.get(owner_nid, owner_nid)
        scope = component_root[owner]
        if node in bindings:
            bound = bound.union(bindings[node])

        if t == "call_expression":
            func_node = node.child_by_field_name("function")
            if func_node is not None and func_node.type == "identifier":
                callee = _read_text(func_node, source)
                if callee and callee not in bound:
                    line = node.start_point[0] + 1
                    tgt = local_method(owner, callee)
                    if tgt and tgt != owner_nid:
                        add_edge(owner_nid, tgt, "calls", line, context="call")
            elif func_node is not None:
                scan_expr(owner_nid, func_node, ctx, bound)
            # Still scan call arguments for nested id references/calls.
            args = node.child_by_field_name("arguments")
            if args is not None:
                for c in args.named_children:
                    scan_expr(owner_nid, c, ctx, bound)
            return

        if t == "member_expression":
            obj_node = node.child_by_field_name("object")
            if obj_node is not None and obj_node.type == "identifier":
                recv = _read_text(obj_node, source)
                if recv in bound:
                    return
                line = node.start_point[0] + 1
                prop = node.child_by_field_name("property")
                member = _read_text(prop, source) if prop else ""
                is_call = is_js_call(node)
                tgt = id_table.get((scope, recv))
                if tgt:
                    if tgt != owner_nid:
                        add_edge(owner_nid, tgt, "references", line, context=ctx)
                    method = methods.get((tgt, member))
                    if is_call and method and method != owner_nid:
                        add_edge(owner_nid, method, "calls", line, context="call")
                elif (member and (scope, recv) not in id_table
                      and (owner, recv) not in properties and (scope, recv) not in properties
                      and (owner, recv) not in methods and (scope, recv) not in methods):
                    if recv in script_aliases:
                        context = "call" if is_call else ctx
                        script_refs.append([owner_nid, recv, member, line, context])
                    elif recv in namespaces or recv not in _LANGUAGE_BUILTIN_GLOBALS:
                        outer = node.parent
                        if (recv in namespaces and outer and outer.type == "member_expression"
                                and outer.child_by_field_name("object") == node
                                and (field := outer.child_by_field_name("property"))):
                            recv, member = f"{recv}.{member}", _read_text(field, source)
                            is_call = is_js_call(outer)
                        context_refs.append([owner_nid, recv, member, line, "call" if is_call else ctx])
                return  # leftmost identifier handled; don't also treat it as a bare identifier below
            if obj_node is not None:
                scan_expr(owner_nid, obj_node, ctx, bound)
            return

        if t == "identifier":
            name = _read_text(node, source)
            if name in bound:
                return
            # Prefer an id match; fall back to a function reference so a
            # by-reference assignment with no call parens (e.g.
            # `onClicked: doSomethingWithoutParens`, a valid QML idiom) still
            # links to its target instead of silently producing no edge (#3).
            tgt = id_table.get((scope, name), local_method(owner, name))
            if tgt and tgt != owner_nid:
                line = node.start_point[0] + 1
                add_edge(owner_nid, tgt, "references", line, context=ctx)
            return

        for c in node.named_children:
            scan_expr(owner_nid, c, ctx, bound)

    for owner_nid, expr_node, ctx, handler in deferred_exprs:
        bindings = js_bindings(expr_node, source)
        params = signal_params.get((owner_nid, handler), ())
        scan_expr(owner_nid, expr_node, ctx, frozenset(params))

    clean_edges = []
    for edge in edges:
        src, tgt = edge["source"], edge["target"]
        if src in nodes and (tgt in nodes or edge["relation"] == "imports_from"):
            clean_edges.append(edge)

    result = {"nodes": list(nodes.values()), "edges": clean_edges, "raw_calls": [],
              "qml_imports": qml_imports}
    if context_refs:
        result["qml_context_refs"] = context_refs
    if script_refs:
        result["qml_js_refs"] = script_refs
    return result
