"""Record TypeScript callable properties typed via same-file indexed access (#5599)."""

from pathlib import Path

from graphify.extract import extract, extract_js


def _calls(result: dict) -> set[tuple[str, str, str, str]]:
    nodes = {node["id"]: node for node in result["nodes"]}
    return {
        (
            nodes[edge["source"]]["label"],
            nodes[edge["target"]]["label"],
            Path(nodes[edge["target"]]["source_file"]).name,
            edge["confidence"],
        )
        for edge in result["edges"]
        if edge["relation"] == "calls"
    }


def _methods(path: Path, source: str) -> set[tuple[str, str, str]]:
    path.write_text(source, encoding="utf-8")
    result = extract_js(path)
    nodes = {node["id"]: node for node in result["nodes"]}
    return {
        (
            nodes[edge["source"]]["label"],
            nodes[edge["target"]]["label"],
            nodes[edge["target"]]["source_location"],
        )
        for edge in result["edges"]
        if edge["relation"] == "method"
    }


def test_indexed_access_property_on_interface_links_typed_call(tmp_path):
    """Exact #5599 repro: interface property typed via Store['run'] links api.dispatch()."""
    ports = tmp_path / "ports.ts"
    ports.write_text(
        "interface Store { run(): number }\n"
        "export interface Api { dispatch: Store['run'] }\n",
        encoding="utf-8",
    )
    caller = tmp_path / "caller.ts"
    caller.write_text(
        "import type { Api } from './ports';\n"
        "export const call = (api: Api) => api.dispatch();\n",
        encoding="utf-8",
    )
    result = extract([ports, caller], cache_root=tmp_path / "cache", root=tmp_path, parallel=False)
    assert ("call()", ".dispatch()", "ports.ts", "INFERRED") in _calls(result)
    assert not any(c[1] == ".run()" for c in _calls(result))


def test_indexed_access_callable_properties_across_interfaces_and_aliases(tmp_path):
    methods = _methods(
        tmp_path / "ports.ts",
        "interface Leaf { exec(): void }\n"
        "interface Store {\n"
        "  run(): number;\n"
        '  doubleQuoted: () => number;\n'
        "  nested: { sub(): void };\n"
        "  leaf: Leaf;\n"
        "  count: number;\n"
        "}\n"
        "export interface InterfaceApi {\n"
        "  dispatch: Store['run'];\n"
        '  quoted: Store["doubleQuoted"];\n'
        "  chained: Store['nested']['sub'];\n"
        "  viaMember: (Store['leaf']['exec']);\n"
        "  value: Store['count'];\n"
        "}\n"
        "export type AliasApi = Readonly<{\n"
        "  dispatch: Store['run'];\n"
        "  chained: Store['leaf']['exec'];\n"
        "  value: Store['count'];\n"
        "}>;\n",
    )
    assert methods == {
        ("Store", ".run()", "L3"),
        ("Leaf", ".exec()", "L1"),
        ("InterfaceApi", ".dispatch()", "L10"),
        ("InterfaceApi", ".quoted()", "L11"),
        ("InterfaceApi", ".chained()", "L12"),
        ("InterfaceApi", ".viaMember()", "L13"),
        ("AliasApi", ".dispatch()", "L17"),
        ("AliasApi", ".chained()", "L18"),
    }


def test_indexed_access_fail_closed_cases_and_member_salting(tmp_path):
    methods = _methods(
        tmp_path / "ports.ts",
        "import type { External } from './external';\n"
        "interface CycleA { f: CycleB['g'] }\n"
        "interface CycleB { g: CycleA['f'] }\n"
        "interface GenericStore<T> { run(): T }\n"
        "interface Store { run(): number; count: number }\n"
        "export interface Shadowed<Store> {\n"
        "  shadowed: Store['run'];\n"
        "}\n"
        "export interface Bad {\n"
        "  external: External['run'];\n"
        "  missing: Store['nope'];\n"
        "  unionKey: Store['run' | 'count'];\n"
        "  genericUnapplied: GenericStore['run'];\n"
        "  cycle: CycleA['f'];\n"
        "  nested: { inner: Store['run'] };\n"
        "}\n"
        "export interface Colliding {\n"
        "  dispatch(): void;\n"
        "  _dispatch: Store['run'];\n"
        "}\n",
    )
    assert ("Store", ".run()", "L5") in methods
    assert ("Colliding", ".dispatch()", "L18") in methods
    assert ("Colliding", "._dispatch()", "L19") in methods
    bad_methods = {m for m in methods if m[0] in {"Shadowed", "Bad", "CycleA", "CycleB"}}
    assert bad_methods == set()
