"""A JS/TS class declared inside a function body is a node owned by that function (#3349).

Classes in a function body (a declaration, or a named class expression in a
`return`, as in the mixin-factory idiom) got no node, so their methods, calls
and base classes were lost. The symbol-resolution pass still keyed their
`extends` by `stem_name`, which put the edge on a same-named module-level
class instead.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _edges(result, relation: str) -> set[tuple[str, str]]:
    return {(e["source"], e["target"]) for e in result["edges"] if e["relation"] == relation}


def _nids(result, label: str, file_name: str) -> list[str]:
    return [
        n["id"] for n in result["nodes"]
        if n.get("label") == label and Path(n.get("source_file") or "").name == file_name
    ]


def _nid(result, label: str, file_name: str) -> str:
    (nid,) = _nids(result, label, file_name)
    return nid


def test_mixin_factory_class_is_a_node_with_its_methods_3349(tmp_path: Path):
    # The issue's reproduction: a factory returns a class extending its parameter.
    shared = _write(
        tmp_path / "shared/Widget.js",
        "export function createSharedWidget(Base) {\n"
        "    return class SharedWidget extends Base {\n"
        "        describe() { return `widget ${this.id}`; }\n"
        "    };\n"
        "}\n",
    )
    # A corpus class named like the parameter must not become its base.
    base = _write(tmp_path / "other/Base.js", "export class Base {}\n")

    result = extract([shared, base], cache_root=tmp_path)

    factory = _nid(result, "createSharedWidget()", "Widget.js")
    widget = _nid(result, "SharedWidget", "Widget.js")
    assert (factory, widget) in _edges(result, "contains")
    assert (widget, _nid(result, ".describe()", "Widget.js")) in _edges(result, "method")
    assert not any(src == widget for src, _ in _edges(result, "inherits"))


def test_class_declared_in_a_function_body_is_owned_and_called_3349(tmp_path: Path):
    lib = _write(tmp_path / "lib.js", "export function helper() { return 1; }\n")
    main = _write(
        tmp_path / "main.js",
        "import { helper } from './lib.js';\n"
        "export function outer() {\n"
        "    class Inner {\n"
        "        run() { return helper(); }\n"
        "    }\n"
        "    return new Inner();\n"
        "}\n",
    )

    result = extract([lib, main], cache_root=tmp_path)

    outer = _nid(result, "outer()", "main.js")
    inner = _nid(result, "Inner", "main.js")
    run = _nid(result, ".run()", "main.js")
    assert (outer, inner) in _edges(result, "contains")
    assert (inner, run) in _edges(result, "method")
    assert (outer, inner) in _edges(result, "calls")
    assert (run, _nid(result, "helper()", "lib.js")) in _edges(result, "calls")


def test_same_named_classes_keep_their_own_scope_and_base_3349(tmp_path: Path):
    # A module-level `Impl` and two function-local ones are three classes: the
    # local `extends Root` belongs to build's Impl, and `new Impl()` in build
    # means build's own class.
    root = _write(
        tmp_path / "root.ts",
        "export class Root { base(): number { return 0; } }\n"
        "export interface Shape { area(): number; }\n",
    )
    use = _write(
        tmp_path / "use.ts",
        "import { Root, Shape } from './root';\n"
        "export class Impl { top(): number { return 0; } }\n"
        "export function build() {\n"
        "    class Impl extends Root implements Shape {\n"
        "        area(): number { return 1; }\n"
        "    }\n"
        "    return new Impl();\n"
        "}\n"
        "export function other() {\n"
        "    class Impl { x(): number { return 2; } }\n"
        "    return Impl;\n"
        "}\n",
    )

    result = extract([root, use], cache_root=tmp_path)

    impls = _nids(result, "Impl", "use.ts")
    assert len(impls) == 3
    build = _nid(result, "build()", "use.ts")
    other = _nid(result, "other()", "use.ts")
    contains = _edges(result, "contains")
    (build_impl,) = [i for i in impls if (build, i) in contains]
    (other_impl,) = [i for i in impls if (other, i) in contains]
    (module_impl,) = [i for i in impls if i not in (build_impl, other_impl)]

    assert _edges(result, "inherits") >= {(build_impl, _nid(result, "Root", "root.ts"))}
    assert (build_impl, _nid(result, "Shape", "root.ts")) in _edges(result, "implements")
    assert not any(src in (module_impl, other_impl) for src, _ in _edges(result, "inherits"))
    assert (other_impl, _nid(result, ".x()", "use.ts")) in _edges(result, "method")
    assert (module_impl, _nid(result, ".top()", "use.ts")) in _edges(result, "method")
    assert (build, build_impl) in _edges(result, "calls")
    assert (build, other_impl) not in _edges(result, "calls")


def test_anonymous_class_expression_in_a_function_adds_no_node_3349(tmp_path: Path):
    # Guard: an unnamed class has nothing to name a node after; the function
    # itself is still extracted.
    main = _write(
        tmp_path / "main.js",
        "export function make(Base) {\n"
        "    return class extends Base { m() { return 1; } };\n"
        "}\n",
    )

    result = extract([main], cache_root=tmp_path)

    make = _nid(result, "make()", "main.js")
    assert not any(src == make for src, _ in _edges(result, "contains"))


def test_value_parameter_does_not_hide_an_implemented_interface_3349(tmp_path: Path):
    # `implements` names a type; a same-named value parameter lives in the value
    # namespace and cannot shadow it, while `extends Base` reads the parameter.
    root = _write(
        tmp_path / "root.ts",
        "export class Base { b(): number { return 0; } }\n"
        "export interface Shape { area(): number; }\n",
    )
    use = _write(
        tmp_path / "use.ts",
        "import { Base, Shape } from './root';\n"
        "export function make(Shape: unknown, Base: any) {\n"
        "    class Impl extends Base implements Shape {\n"
        "        area(): number { return 1; }\n"
        "    }\n"
        "    return Impl;\n"
        "}\n",
    )

    result = extract([root, use], cache_root=tmp_path)

    impl = _nid(result, "Impl", "use.ts")
    assert (impl, _nid(result, "Shape", "root.ts")) in _edges(result, "implements")
    assert not any(src == impl for src, _ in _edges(result, "inherits"))


def test_block_scoped_base_binding_is_not_a_class_3349(tmp_path: Path):
    # A `let`/`const` in the function body or an enclosing block binds the base
    # to a value, so neither class inherits the module-level `Base`.
    use = _write(
        tmp_path / "use.ts",
        "export class Base { b(): number { return 0; } }\n"
        "export function make(flag: boolean) {\n"
        "    const Base = flag ? Object : Array;\n"
        "    class Direct extends Base {}\n"
        "    return Direct;\n"
        "}\n"
        "export function nested(flag: boolean) {\n"
        "    if (flag) {\n"
        "        let Base = Object;\n"
        "        class Inner extends Base {}\n"
        "        return Inner;\n"
        "    }\n"
        "    return null;\n"
        "}\n",
    )

    result = extract([use], cache_root=tmp_path)

    base = _nid(result, "Base", "use.ts")
    for name in ("Direct", "Inner"):
        assert (_nid(result, name, "use.ts"), base) not in _edges(result, "inherits")


@pytest.mark.parametrize("body", [
    "    if (flag) { class Inner {} }\n    return new Inner();\n",
    "    switch (flag) { case 1: class Inner {} }\n    return new Inner();\n",
    "    const Kind = class Inner {};\n    return new Inner();\n",
    "    if (flag) { class Inner {} }\n"
    "    function later() { return new Inner(); }\n    return later;\n",
])
@pytest.mark.parametrize("module_class", ["", "export class Inner {}\n"])
def test_call_outside_the_declaring_block_is_not_the_local_class_3349(
    tmp_path: Path, body: str, module_class: str,
):
    # Out of the block the name means the module's class, or nothing at all.
    main = _write(
        tmp_path / "main.js",
        module_class + "export function make(flag) {\n" + body + "}\n",
    )

    result = extract([main], cache_root=tmp_path)

    make = _nid(result, "make()", "main.js")
    inners = _nids(result, "Inner", "main.js")
    (local,) = [i for i in inners if (make, i) in _edges(result, "contains")]
    targets = {dst for _, dst in _edges(result, "calls")}
    assert local not in targets
    assert targets >= set(inners) - {local}


def test_local_class_does_not_take_another_functions_imported_class_3349(tmp_path: Path):
    lib = _write(tmp_path / "lib.js", "export class Inner {}\n")
    main = _write(
        tmp_path / "main.js",
        "import { Inner } from './lib.js';\n"
        "export function own() { class Inner {}\n    return 1; }\n"
        "export function use() { return new Inner(); }\n",
    )

    result = extract([lib, main], cache_root=tmp_path)

    use = _nid(result, "use()", "main.js")
    targets = {dst for src, dst in _edges(result, "calls") if src == use}
    assert targets == {_nid(result, "Inner", "lib.js")}


def test_call_inside_the_declaring_block_is_the_local_class_3349(tmp_path: Path):
    # Guard: the block itself, a sibling class's method and a nested function
    # in the block all still see the class.
    main = _write(
        tmp_path / "main.js",
        "export class Inner {}\n"
        "export function make(flag) {\n"
        "    if (flag) {\n"
        "        class Inner {}\n"
        "        class Sibling { build() { return new Inner(); } }\n"
        "        function nested() { return new Inner(); }\n"
        "        return new Inner();\n"
        "    }\n"
        "}\n",
    )

    result = extract([main], cache_root=tmp_path)

    make = _nid(result, "make()", "main.js")
    (local,) = [i for i in _nids(result, "Inner", "main.js")
                if (make, i) in _edges(result, "contains")]
    callers = {make, _nid(result, ".build()", "main.js"), _nid(result, "nested()", "main.js")}
    assert {src for src, dst in _edges(result, "calls") if dst == local} == callers


@pytest.mark.parametrize("ext", ["js", "ts"])
def test_same_named_classes_in_separate_blocks_are_separate_nodes_3349(tmp_path: Path, ext: str):
    name = f"main.{ext}"
    main = _write(
        tmp_path / name,
        "export class A {}\n"
        "export class B {}\n"
        "export function make(flag) {\n"
        "    if (flag) {\n"
        "        class Inner extends A { one() { return 1; } }\n"
        "        class First extends Inner { go() { return new Inner(); } }\n"
        "        return First;\n"
        "    } else {\n"
        "        class Inner extends B { two() { return 2; } }\n"
        "        class Second extends Inner { run() { return new Inner(); } }\n"
        "        return Second;\n"
        "    }\n"
        "}\n",
    )

    result = extract([main], cache_root=tmp_path)

    inherits = _edges(result, "inherits")
    inners = _nids(result, "Inner", name)
    assert len(inners) == 2
    (inner_a,) = [i for i in inners if (i, _nid(result, "A", name)) in inherits]
    (inner_b,) = [i for i in inners if (i, _nid(result, "B", name)) in inherits]
    assert inner_a != inner_b
    make = _nid(result, "make()", name)
    for inner, member, sub, caller in (
        (inner_a, ".one()", "First", ".go()"),
        (inner_b, ".two()", "Second", ".run()"),
    ):
        assert (make, inner) in _edges(result, "contains")
        assert {dst for src, dst in _edges(result, "method") if src == inner} == {
            _nid(result, member, name)}
        assert {dst for src, dst in inherits if src == _nid(result, sub, name)} == {inner}
        assert {dst for src, dst in _edges(result, "calls")
                if src == _nid(result, caller, name)} == {inner}
