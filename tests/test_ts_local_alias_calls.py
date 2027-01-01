"""Purely local function aliases: `const persist = save` where save is a
module-level local function declaration. Built on #5614's scope-resolution
foundation — never a bare-name rewrite."""

from pathlib import Path

import pytest

from graphify.extract import extract


def _edges(tmp_path: Path, source: str):
    caller = tmp_path / "factory.ts"
    caller.write_text(source, encoding="utf-8")
    result = extract([caller], root=tmp_path, cache_root=tmp_path / "cache", parallel=False)
    nodes = {node["id"]: node for node in result["nodes"]}
    return {(nodes[edge["source"]]["label"], nodes[edge["target"]]["label"])
            for edge in result["edges"] if edge["relation"] == "calls"}


@pytest.mark.parametrize("suffix", [".ts", ".tsx"])
def test_local_function_alias_resolves(tmp_path: Path, suffix: str):
    caller = tmp_path / f"factory{suffix}"
    caller.write_text(
        "function save() {}\n"
        "export function factory() {\n"
        "  const persist = save;\n"
        "  return persist();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([caller], root=tmp_path, cache_root=tmp_path / "cache", parallel=False)
    nodes = {node["id"]: node for node in result["nodes"]}
    assert {(nodes[e["source"]]["label"], nodes[e["target"]]["label"])
            for e in result["edges"] if e["relation"] == "calls"} == {("factory()", "save()")}


def test_local_function_alias_inside_nested_callable(tmp_path: Path):
    source = (
        "function save() {}\n"
        "export function factory() {\n"
        "  const scope = () => { const persist = save; return persist(); };\n"
        "  return { scope };\n"
        "}\n"
    )
    assert _edges(tmp_path, source) == {("scope()", "save()")}


def test_local_function_alias_hoisted_target(tmp_path: Path):
    source = (
        "export function factory() {\n"
        "  const persist = save;\n"
        "  return persist();\n"
        "}\n"
        "function save() {}\n"
    )
    assert _edges(tmp_path, source) == {("factory()", "save()")}


@pytest.mark.parametrize("body", [
    # alias rebound
    "const persist = save; persist = callback; return persist();",
    "const persist = save; ({persist} = input); return persist();",
    # use before the alias declaration
    "return persist(); const persist = save;",
    # let, not const
    "let persist = save; return persist();",
    # initializer is not a single identifier
    "const persist = save.bind(null); return persist();",
    "const persist = choose ? save : callback; return persist();",
    "const {persist} = {persist: save}; return persist();",
    # shadowing / redeclaration of the alias name
    "const persist = save; const persist = callback; return persist();",
    "const persist = save; return ((persist) => persist())(callback);",
    # target shadowed in the same block as the alias
    "{ const save = callback; const persist = save; return persist(); }",
    # target shadowed by an enclosing function parameter
    "function outer(save) { const persist = save; return persist(); }",
    # a sibling block's `save` is out of scope at the initializer, so the
    # module-level hoisted function IS the runtime target (resolved above).
    # target shadowed in an enclosing function (same name, nested declaration)
    "function outer() { function save() {} const persist = save; return persist(); }",
    # target is not a function declaration
    "const save = callback; const persist = save; return persist();",
    "enum save { member } const persist = save; return persist();",
    "const save = { flush() {} }; const persist = save; return persist();",
    # overloads: two module-level declarations of the same name
    "const persist = save; return persist();\n}\nfunction save() {}\nfunction save(value: number) {}",
    # module-level reassignment of the target
    "const persist = save; return persist();\n}\nsave = callback;",
])
def test_local_alias_does_not_guess(tmp_path: Path, body: str):
    source = (
        "function save() {}\n"
        "export function factory(callback: () => void, choose: boolean, input: any) {\n"
        f"  const scope = () => {{ {body} }};\n"
        "  return { scope };\n"
        "}\n"
    )
    assert _edges(tmp_path, source) == set()


def test_local_alias_does_not_shadow_the_import_path(tmp_path: Path):
    # #5614's imported-alias channel must keep working unchanged next to the
    # local channel, and a name that is both must stay unresolved.
    target = tmp_path / "target.ts"
    target.write_text("export function save() {}\n", encoding="utf-8")
    caller = tmp_path / "factory.ts"
    caller.write_text(
        "import { save } from './target';\n"
        "export function factory() {\n"
        "  const persist = save;\n"
        "  return persist();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([caller, target], root=tmp_path, cache_root=tmp_path / "cache", parallel=False)
    nodes = {node["id"]: node for node in result["nodes"]}
    assert {(nodes[edge["source"]]["label"], nodes[edge["target"]]["label"],
             nodes[edge["target"]]["source_file"])
            for edge in result["edges"] if edge["relation"] == "calls"} == {
        ("factory()", "save()", "target.ts"),
    }


@pytest.mark.parametrize(("body", "real_line"), [
    ("export function run(save: () => void) { save(); }\n", 3),
    ("export const run = persist => persist();\n", 3),
    ("export function run({ persist }: { persist: () => void }) { persist(); }\n", 3),
    ("export function run() {\n  [1].map((persist: any) => persist());\n}\n", 5),
])
def test_parameter_is_neither_a_named_import_nor_an_export_name(
    tmp_path: Path, body: str, real_line: int,
):
    target = tmp_path / "target.ts"
    target.write_text("export function save() {}\n", encoding="utf-8")
    caller = tmp_path / "caller.ts"
    caller.write_text(
        "import { save as persist } from './target';\n"
        + body
        + "export function real() { persist(); }\n",
        encoding="utf-8",
    )
    result = extract([caller, target], root=tmp_path, cache_root=tmp_path, parallel=False)
    nodes = {node["id"]: node for node in result["nodes"]}
    assert {
        (nodes[edge["source"]]["label"], edge["source_location"])
        for edge in result["edges"]
        if edge["relation"] == "calls" and nodes[edge["target"]].get("source_file") == "target.ts"
    } == {("real()", f"L{real_line}")}
