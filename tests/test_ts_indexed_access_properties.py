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


def test_indexed_access_escaped_string_literal_keys_and_fail_closed(tmp_path):
    """Decoded single-backslash TS escapes resolve callable keys; bad escapes fail closed."""
    ports = tmp_path / "ports.ts"
    ports.write_text(
        r"""interface Base {
  run(): void;
}
export interface Api {
  run: Base['\u0072un'];
  hexRun: Base["\x72un"];
  braceRun: Base['\u{72}un'];
  midRun: Base['r\u0075n'];
}
export interface BadEscapes {
  badSurrogate: Base['\uD800'];
  badOctal: Base['\1'];
  badHex: Base['\xZZ'];
}
""",
        encoding="utf-8",
    )
    caller = tmp_path / "caller.ts"
    caller.write_text(
        "import type { Api } from './ports';\n"
        "export const invokeAll = (api: Api) => {\n"
        "  api.run();\n"
        "  api.hexRun();\n"
        "  api.braceRun();\n"
        "  api.midRun();\n"
        "};\n",
        encoding="utf-8",
    )
    result = extract([ports, caller], cache_root=tmp_path / "cache", root=tmp_path, parallel=False)
    nodes = {node["id"]: node for node in result["nodes"]}
    api_methods = {
        (nodes[e["source"]]["label"], nodes[e["target"]]["label"])
        for e in result["edges"]
        if e["relation"] == "method"
    }
    assert {
        ("Api", ".run()"),
        ("Api", ".hexRun()"),
        ("Api", ".braceRun()"),
        ("Api", ".midRun()"),
    } <= api_methods
    assert {m for m in api_methods if m[0] == "BadEscapes"} == set()

    calls = _calls(result)
    for target_method in (".run()", ".hexRun()", ".braceRun()", ".midRun()"):
        assert ("invokeAll()", target_method, "ports.ts", "INFERRED") in calls


def test_indexed_access_inherited_interface_members_and_shadowing(tmp_path):
    """Inherited methods via `extends` resolve, while property overrides and cycles fail closed."""
    ports = tmp_path / "ports.ts"
    ports.write_text(
        "interface Base { run(): void; }\n"
        "interface Child extends Base { label: string; }\n"
        "interface ShadowChild extends Base { run: string; }\n"
        "interface CycA extends CycB {}\n"
        "interface CycB extends CycA {}\n"
        "export interface Runner { execute: Child['run']; }\n"
        "export interface BadRunner { execute: ShadowChild['run']; }\n"
        "export interface CycHolder { run: CycA['run']; }\n",
        encoding="utf-8",
    )
    caller = tmp_path / "caller.ts"
    caller.write_text(
        "import type { Runner } from './ports';\n"
        "export const call = (r: Runner) => r.execute();\n",
        encoding="utf-8",
    )
    result = extract([ports, caller], cache_root=tmp_path / "cache", root=tmp_path, parallel=False)
    nodes = {node["id"]: node for node in result["nodes"]}
    methods = {
        (nodes[e["source"]]["label"], nodes[e["target"]]["label"])
        for e in result["edges"]
        if e["relation"] == "method"
    }
    assert ("Runner", ".execute()") in methods
    assert {m for m in methods if m[0] in {"BadRunner", "CycHolder"}} == set()
    assert ("call()", ".execute()", "ports.ts", "INFERRED") in _calls(result)


def test_indexed_access_surrogate_pair_keys_and_lone_surrogates_fail_closed(tmp_path):
    """Valid UTF-16 surrogate pairs decode to astral keys; lone/broken surrogates fail closed."""
    ports = tmp_path / "ports.ts"
    ports.write_text(
        r"""interface Base {
  "🚀"(): void;
  "\uD83D\uDE80_go": () => void;
  "\uD83D"(): void;
}
export interface Api {
  rocket: Base['\uD83D\uDE80'];
  rocketGo: Base['\uD83D\uDE80_go'];
  rocketFromRaw: Base['🚀_go'];
  rocketBraced: Base['\u{1F680}'];
  rocketBracedPair: Base['\u{D83D}\u{DE80}'];
  rocketContinued: Base['\uD83D\
\uDE80'];
}
export type AliasApi = {
  rocket: Base['\uD83D\uDE80'];
};
export interface BadSurrogates {
  loneHigh: Base['\uD83D'];
  loneLow: Base['\uDE80'];
  reversedPair: Base['\uDE80\uD83D'];
  doubleHigh: Base['\uD83D\uD83D\uDE80'];
  brokenByChar: Base['\uD83Dx\uDE80'];
  brokenByEscape: Base['\uD83D\u0041'];
  loneBraced: Base['\u{D800}'];
  loneHighLineCont: Base['\uD83D\
'];
  escapedBackslash: Base['\\uD83D\\uDE80'];
}
""",
        encoding="utf-8",
    )
    caller = tmp_path / "caller.ts"
    caller.write_text(
        "import type { Api, AliasApi } from './ports';\n"
        "export const launch = (api: Api, alias: AliasApi) => {\n"
        "  api.rocket();\n"
        "  api.rocketGo();\n"
        "  api.rocketFromRaw();\n"
        "  api.rocketBraced();\n"
        "  api.rocketBracedPair();\n"
        "  api.rocketContinued();\n"
        "  alias.rocket();\n"
        "};\n",
        encoding="utf-8",
    )
    result = extract([ports, caller], cache_root=tmp_path / "cache", root=tmp_path, parallel=False)
    nodes = {node["id"]: node for node in result["nodes"]}
    methods = {
        (nodes[e["source"]]["label"], nodes[e["target"]]["label"])
        for e in result["edges"]
        if e["relation"] == "method"
    }
    assert {
        ("Api", ".rocket()"),
        ("Api", ".rocketGo()"),
        ("Api", ".rocketFromRaw()"),
        ("Api", ".rocketBraced()"),
        ("Api", ".rocketBracedPair()"),
        ("Api", ".rocketContinued()"),
        ("AliasApi", ".rocket()"),
    } <= methods
    assert {m for m in methods if m[0] == "BadSurrogates"} == set()

    calls = _calls(result)
    for target_method in (
        ".rocket()",
        ".rocketGo()",
        ".rocketFromRaw()",
        ".rocketBraced()",
        ".rocketBracedPair()",
        ".rocketContinued()",
    ):
        assert ("launch()", target_method, "ports.ts", "INFERRED") in calls


def test_indexed_access_applied_generic_inherited_interfaces_and_fail_closed(tmp_path):
    """Applied generic bases & aliases resolve callable lookups; invalid/unapplied cases fail closed."""
    ports = tmp_path / "ports.ts"
    ports.write_text(
        "interface Base<T> {\n"
        "  run(): T;\n"
        "  handler: T;\n"
        "}\n"
        "interface Pair<A, B> {\n"
        "  first(): A;\n"
        "  second: B;\n"
        "}\n"
        "interface Child extends Base<number> {}\n"
        "interface CallableChild extends Base<() => void> {}\n"
        "interface NonCallableChild extends Base<number> {}\n"
        "interface Mid<U> extends Base<U> {}\n"
        "interface Leaf extends Mid<() => void> {}\n"
        "interface WithDefault<T, U = () => void> {\n"
        "  fallback: U;\n"
        "  primary: T;\n"
        "}\n"
        "interface DefChild extends WithDefault<number> {}\n"
        "interface Store { run(): void; }\n"
        "interface Outer<X> { inner: X; }\n"
        "interface NonGen { run(): void; }\n"
        "interface CycG<T> extends CycG<T> {}\n"
        "type Box<T> = { fn: T };\n"
        "export interface Runner {\n"
        "  execute: Child['run'];\n"
        "  handle: CallableChild['handler'];\n"
        "  leafHandle: Leaf['handler'];\n"
        "  defaultFallback: DefChild['fallback'];\n"
        "  directRun: Base<number>['run'];\n"
        "  directHandler: Base<() => void>['handler'];\n"
        "  aliasFn: Box<() => void>['fn'];\n"
        "  chained: Outer<Store>['inner']['run'];\n"
        "}\n"
        "export interface FailClosed {\n"
        "  nonCallable: NonCallableChild['handler'];\n"
        "  unapplied: Base['run'];\n"
        "  tooManyArgs: Base<number, string>['run'];\n"
        "  missingReqArg: Pair<number>['first'];\n"
        "  nonGenWithArgs: NonGen<number>['run'];\n"
        "  cyclicGeneric: CycG<number>['run'];\n"
        "}\n",
        encoding="utf-8",
    )
    caller = tmp_path / "caller.ts"
    caller.write_text(
        "import type { Runner } from './ports';\n"
        "export const callAll = (r: Runner) => {\n"
        "  r.execute();\n"
        "  r.handle();\n"
        "  r.leafHandle();\n"
        "  r.defaultFallback();\n"
        "  r.directRun();\n"
        "  r.directHandler();\n"
        "  r.aliasFn();\n"
        "  r.chained();\n"
        "};\n",
        encoding="utf-8",
    )
    result = extract([ports, caller], cache_root=tmp_path / "cache", root=tmp_path, parallel=False)
    nodes = {node["id"]: node for node in result["nodes"]}
    methods = {
        (nodes[e["source"]]["label"], nodes[e["target"]]["label"])
        for e in result["edges"]
        if e["relation"] == "method"
    }
    expected_runner = {
        ("Runner", ".execute()"),
        ("Runner", ".handle()"),
        ("Runner", ".leafHandle()"),
        ("Runner", ".defaultFallback()"),
        ("Runner", ".directRun()"),
        ("Runner", ".directHandler()"),
        ("Runner", ".aliasFn()"),
        ("Runner", ".chained()"),
    }
    assert expected_runner <= methods
    assert {m for m in methods if m[0] == "FailClosed"} == set()

    calls = _calls(result)
    for target_method in (
        ".execute()",
        ".handle()",
        ".leafHandle()",
        ".defaultFallback()",
        ".directRun()",
        ".directHandler()",
        ".aliasFn()",
        ".chained()",
    ):
        assert ("callAll()", target_method, "ports.ts", "INFERRED") in calls


