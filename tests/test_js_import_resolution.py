from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from graphify.build import build_from_json
from graphify.export import to_json
from graphify.extract import _file_node_id, _file_stem, _make_id, extract


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _extract_for(paths: list[Path], root: Path):
    return extract(paths, cache_root=root)


def _unresolved_reexport_id(path: Path) -> str:
    identity = path.as_posix()
    salt = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:12]  # nosec
    return _make_id("unresolved_reexport", _file_stem(path), salt)


def _has_edge(result: dict, source: str, target: str, relation: str = "imports_from") -> bool:
    expected = (_file_node_id(Path(source)), _file_node_id(Path(target)), relation)
    actual = {
        (edge["source"], edge["target"], edge["relation"])
        for edge in result["edges"]
    }
    return expected in actual


def _has_symbol_edge(
    result: dict,
    source: str,
    target_file: str,
    symbol: str,
    relation: str = "imports",
) -> bool:
    expected = (_file_node_id(Path(source)), _make_id(_file_stem(Path(target_file)), symbol), relation)
    actual = {
        (edge["source"], edge["target"], edge["relation"])
        for edge in result["edges"]
    }
    return expected in actual


def _has_symbol_to_symbol_edge(
    result: dict,
    source_file: str,
    source_symbol: str,
    target_file: str,
    target_symbol: str,
    relation: str,
) -> bool:
    expected = (
        _make_id(_file_stem(Path(source_file)), source_symbol),
        _make_id(_file_stem(Path(target_file)), target_symbol),
        relation,
    )
    actual = {
        (edge["source"], edge["target"], edge["relation"])
        for edge in result["edges"]
    }
    return expected in actual


def _has_no_symbol_to_symbol_edge(
    result: dict,
    source_file: str,
    source_symbol: str,
    target_file: str,
    target_symbol: str,
    relation: str,
) -> bool:
    return not _has_symbol_to_symbol_edge(
        result,
        source_file,
        source_symbol,
        target_file,
        target_symbol,
        relation,
    )


def test_ts_bare_relative_import_resolves_existing_ts_file(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "export const foo = 1\n")
    importer = _write(
        tmp_path / "src/lib/page.ts",
        "import { foo } from './foo'\nconsole.log(foo)\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "src/lib/page.ts", "src/lib/foo.ts")


def test_ts_directory_import_resolves_index_ts(tmp_path: Path):
    target = _write(tmp_path / "src/lib/server/queue/index.ts", "export const queue = 1\n")
    importer = _write(
        tmp_path / "src/lib/page.ts",
        "import { queue } from './server/queue'\nconsole.log(queue)\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "src/lib/page.ts", "src/lib/server/queue/index.ts")


@pytest.mark.parametrize(
    ("specifier", "target_path"),
    [
        ("./missing", None),
    ],
)
@pytest.mark.parametrize(
    "statement",
    [
        "export * from {specifier!r}\n",
        "export * as values from {specifier!r}\n",
        "export {{ Value }} from {specifier!r}\n",
    ],
)
def test_unresolved_ts_reexport_ids_are_portable_across_checkout_paths(
    tmp_path: Path,
    specifier: str,
    target_path: str | None,
    statement: str,
):
    def build(checkout: Path) -> dict:
        root = tmp_path / checkout
        if target_path is not None:
            _write(root / target_path, "export interface Value { id: string }\n")
        barrel = _write(root / "index.ts", statement.format(specifier=specifier))

        result = _extract_for([barrel], root)
        projection = {
            "nodes": result["nodes"],
            "edges": result["edges"],
        }
        serialized = json.dumps(projection, sort_keys=True)
        assert str(root) not in serialized
        assert _make_id(str(root)) not in serialized

        expected_target = _unresolved_reexport_id(Path(specifier.removeprefix("./")))
        reexport_targets = {
            edge["target"]
            for edge in result["edges"]
            if edge["relation"] == "re_exports"
        }
        assert expected_target in reexport_targets
        return projection

    first = build(Path("checkout-a"))
    second = build(Path("nested/checkout-b"))

    assert first == second


@pytest.mark.parametrize(
    ("specifier", "target_path"),
    [
        ("./directory", "directory/index.d.ts"),
        ("./type", "type.d.ts"),
    ],
)
@pytest.mark.parametrize("extract_target", [False, True])
@pytest.mark.parametrize(
    "statement",
    [
        "export * from {specifier!r}\n",
        "export * as values from {specifier!r}\n",
        "export {{ Value }} from {specifier!r}\n",
    ],
)
def test_declaration_reexport_ids_are_portable_across_checkout_paths(
    tmp_path: Path,
    specifier: str,
    target_path: str,
    statement: str,
    extract_target: bool,
):
    def build(checkout: Path) -> dict:
        root = tmp_path / checkout
        target = _write(root / target_path, "export interface Value { id: string }\n")
        barrel = _write(root / "index.ts", statement.format(specifier=specifier))

        paths = [barrel, target] if extract_target else [barrel]
        result = _extract_for(paths, root)
        projection = {
            "nodes": result["nodes"],
            "edges": result["edges"],
        }
        serialized = json.dumps(projection, sort_keys=True)
        assert str(root) not in serialized
        assert _make_id(str(root)) not in serialized

        expected_target = _file_node_id(Path(target_path))
        reexport_targets = {
            edge["target"]
            for edge in result["edges"]
            if edge["relation"] == "re_exports"
        }
        assert expected_target in reexport_targets
        return projection

    first = build(Path("checkout-a"))
    second = build(Path("nested/checkout-b"))

    assert first == second


def test_unresolved_ts_reexport_does_not_bind_a_colliding_context_node(tmp_path: Path):
    root = tmp_path / "repo"
    barrel = _write(root / "index.ts", "export * from './a-b/x'\n")
    context_node = {
        "id": _file_node_id(Path("a/b/x.ts")),
        "label": "x.ts",
        "file_type": "code",
        "source_file": "a/b/x.ts",
        "source_location": "L1",
        "_origin": "ast",
    }

    result = extract(
        [barrel],
        cache_root=root,
        root=root,
        parallel=False,
        resolution_context_nodes=[context_node],
    )

    target = next(
        edge["target"]
        for edge in result["edges"]
        if edge["relation"] == "re_exports"
    )
    assert target == _unresolved_reexport_id(Path("a-b/x"))
    assert target != context_node["id"]


def test_unresolved_ts_reexport_external_stub_is_portable(tmp_path: Path):
    root = tmp_path / "checkout"
    barrel = _write(root / "index.ts", "export * from './missing'\n")
    result = _extract_for([barrel], root)
    graph = build_from_json(result, root=root)
    output = tmp_path / "graph.json"

    assert to_json(graph, {}, str(output), force=True)

    payload = json.loads(output.read_text(encoding="utf-8"))
    expected_id = _unresolved_reexport_id(Path("missing"))
    stub = next(node for node in payload["nodes"] if node["id"] == expected_id)
    assert stub["external"] is True
    assert stub["label"] == expected_id
    assert stub["norm_label"] == expected_id
    assert any(edge["target"] == expected_id for edge in payload["links"])
    serialized = json.dumps(payload, sort_keys=True)
    assert str(root) not in serialized
    assert _make_id(str(root)) not in serialized


def test_ts_named_reexport_alias_from_index_resolves_imported_symbol_to_origin(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "export class InternalFoo { id = '' }\n")
    barrel = _write(
        tmp_path / "src/lib/index.ts",
        "export { InternalFoo as Foo } from './foo'\n",
    )
    consumer = _write(
        tmp_path / "src/routes/page.ts",
        "import type { Foo } from '../lib/index'\nexport type X = Foo\n",
    )

    result = _extract_for([target, barrel, consumer], tmp_path)

    assert _has_edge(result, "src/lib/index.ts", "src/lib/foo.ts", "re_exports")
    assert _has_symbol_edge(
        result,
        "src/routes/page.ts",
        "src/lib/foo.ts",
        "InternalFoo",
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_re_export_survives_for_both_files_whose_ids_collide(tmp_path: Path, reverse: bool):
    """`a-b/x.ts` and `a/b/x.ts` both normalize to `a_b_x`. Each re-exports the
    same module, so each must keep its own re_exports edge whatever the order the
    files are processed in; the second one used to be deduped as a copy of the
    first before the colliding ids were split."""
    util = _write(tmp_path / "lib/util.ts", "export function helper() { return 1; }\n")
    dashed = _write(tmp_path / "a-b/x.ts", "export * from '../lib/util'\n")
    nested = _write(tmp_path / "a/b/x.ts", "export * from '../../lib/util'\n")
    paths = [util, dashed, nested]

    result = _extract_for(list(reversed(paths)) if reverse else paths, tmp_path)

    by_id = {node["id"]: node for node in result["nodes"]}
    re_exporters = sorted(
        Path(by_id[edge["source"]]["source_file"]).as_posix()
        for edge in result["edges"]
        if edge["relation"] == "re_exports" and edge["target"] == _file_node_id(Path("lib/util.ts"))
    )
    assert re_exporters == ["a-b/x.ts", "a/b/x.ts"]


def test_ts_export_star_from_index_resolves_imported_symbol_to_origin(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "export class Foo { id = '' }\n")
    barrel = _write(tmp_path / "src/lib/index.ts", "export * from './foo'\n")
    consumer = _write(
        tmp_path / "src/routes/page.ts",
        "import type { Foo } from '../lib/index'\nexport type X = Foo\n",
    )

    result = _extract_for([target, barrel, consumer], tmp_path)

    assert _has_edge(result, "src/lib/index.ts", "src/lib/foo.ts", "re_exports")
    assert _has_symbol_edge(result, "src/routes/page.ts", "src/lib/foo.ts", "Foo")


def test_ts_export_star_skips_same_named_interface_method_and_binds_the_function(tmp_path: Path):
    # #3436: `export *` can only forward top-level bindings. When the first
    # star target declares an interface with a METHOD of the same bare name as a
    # function exported by a later star target, the imported name must bind to
    # the function, and the call must land on it -- not on the method node.
    types = _write(
        tmp_path / "packages/domain/src/types.ts",
        "export interface Rule {\n  code: string\n  evaluate(ctx: number): string | null\n}\n",
    )
    engine = _write(
        tmp_path / "packages/domain/src/engine.ts",
        "import type { Rule } from './types.js'\n\n"
        "export function evaluate(rules: readonly Rule[], ctx: number): string[] {\n"
        "  return rules.map((rule) => rule.evaluate(ctx)).filter((f) => f !== null)\n"
        "}\n",
    )
    barrel = _write(
        tmp_path / "packages/domain/src/index.ts",
        "export * from './types.js'\nexport * from './engine.js'\n",
    )
    consumer = _write(
        tmp_path / "packages/api/src/cache.ts",
        "import { evaluate } from '../../domain/src/index.js'\n"
        "import type { Rule } from '../../domain/src/index.js'\n\n"
        "export function warm(rules: readonly Rule[]): string[] {\n"
        "  return evaluate(rules, 1)\n"
        "}\n",
    )

    result = _extract_for([types, engine, barrel, consumer], tmp_path)

    assert _has_symbol_edge(
        result, "packages/api/src/cache.ts", "packages/domain/src/engine.ts", "evaluate"
    )
    assert _has_symbol_to_symbol_edge(
        result,
        "packages/api/src/cache.ts",
        "warm",
        "packages/domain/src/engine.ts",
        "evaluate",
        "calls",
    )
    assert _has_no_symbol_to_symbol_edge(
        result,
        "packages/api/src/cache.ts",
        "warm",
        "packages/domain/src/types.ts",
        "rule_evaluate",
        "calls",
    )


@pytest.mark.parametrize("suffix", ["ts", "js"])
def test_js_namespace_reexport_import_targets_real_binding(
    tmp_path: Path,
    monkeypatch,
    suffix: str,
):
    monkeypatch.chdir(tmp_path)
    target = _write(Path(f"src/lib/foo.{suffix}"), "export class Foo { id = '' }\n")
    barrel = _write(Path(f"src/lib/index.{suffix}"), "export * as ns from './foo'\n")
    consumer = _write(
        Path(f"src/routes/page.{suffix}"),
        "import { ns } from '../lib/index'\nexport const use = () => ns.Foo\n",
    )

    result = _extract_for([target, barrel, consumer], Path("."))

    namespace_id = _make_id(_file_stem(Path(f"src/lib/index.{suffix}")), "ns")
    node_ids = {node["id"] for node in result["nodes"]}
    assert namespace_id in node_ids
    assert _has_symbol_edge(
        result,
        f"src/routes/page.{suffix}",
        f"src/lib/index.{suffix}",
        "ns",
    )
    assert _has_edge(
        result,
        f"src/lib/index.{suffix}",
        f"src/lib/foo.{suffix}",
        "re_exports",
    )
    assert (
        _file_node_id(Path(f"src/lib/index.{suffix}")),
        namespace_id,
        "contains",
    ) in {
        (edge["source"], edge["target"], edge["relation"])
        for edge in result["edges"]
    }
    assert not [
        edge
        for edge in result["edges"]
        if edge["source"] not in node_ids or edge["target"] not in node_ids
    ]


def test_ts_reexport_cycle_resolves_symbol_from_non_cycle_branch(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "export class Foo { id = '' }\n")
    first = _write(
        tmp_path / "src/lib/first.ts",
        "export * from './second'\nexport * from './foo'\n",
    )
    second = _write(tmp_path / "src/lib/second.ts", "export * from './first'\n")
    consumer = _write(
        tmp_path / "src/routes/page.ts",
        "import type { Foo } from '../lib/first'\nexport type X = Foo\n",
    )

    result = _extract_for([target, first, second, consumer], tmp_path)

    assert _has_symbol_edge(result, "src/routes/page.ts", "src/lib/foo.ts", "Foo")


def test_ts_reexport_chain_beyond_sixteen_hops_resolves_origin(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "export class Foo { id = '' }\n")
    barrels: list[Path] = []
    previous = "foo"
    for index in range(20):
        barrel = _write(
            tmp_path / f"src/lib/barrel_{index}.ts",
            f"export * from './{previous}'\n",
        )
        barrels.append(barrel)
        previous = f"barrel_{index}"
    consumer = _write(
        tmp_path / "src/routes/page.ts",
        "import type { Foo } from '../lib/barrel_19'\nexport type X = Foo\n",
    )

    result = extract([target, *barrels, consumer], cache_root=tmp_path, parallel=False)

    assert _has_symbol_edge(result, "src/routes/page.ts", "src/lib/foo.ts", "Foo")


def test_ts_import_alias_then_reexport_alias_resolves_imported_symbol_to_origin(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "export class Foo { id = '' }\n")
    barrel = _write(
        tmp_path / "src/lib/index.ts",
        "import type { Foo as LocalFoo } from './foo'\nexport type { LocalFoo as PublicFoo }\n",
    )
    consumer = _write(
        tmp_path / "src/routes/page.ts",
        "import type { PublicFoo } from '../lib/index'\nexport type X = PublicFoo\n",
    )

    result = _extract_for([target, barrel, consumer], tmp_path)

    assert _has_edge(result, "src/lib/index.ts", "src/lib/foo.ts", "re_exports")
    assert _has_symbol_edge(result, "src/routes/page.ts", "src/lib/foo.ts", "Foo")


def test_ts_import_from_index_then_exported_type_alias_resolves_to_origin_symbol(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "export class Foo { id = '' }\n")
    barrel = _write(tmp_path / "src/lib/index.ts", "export { Foo } from './foo'\n")
    consumer = _write(
        tmp_path / "src/routes/page.ts",
        "import type { Foo } from '../lib/index'\nexport type X = Foo\n",
    )

    result = _extract_for([target, barrel, consumer], tmp_path)

    assert _has_edge(result, "src/lib/index.ts", "src/lib/foo.ts", "re_exports")
    assert _has_symbol_edge(result, "src/routes/page.ts", "src/lib/foo.ts", "Foo")


def test_ts_reexported_interface_resolves_imported_symbol_to_origin(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "export interface Foo { id: string }\n")
    barrel = _write(tmp_path / "src/lib/index.ts", "export type { Foo } from './foo'\n")
    consumer = _write(
        tmp_path / "src/routes/page.ts",
        "import type { Foo } from '../lib/index'\nexport type X = Foo\n",
    )

    result = _extract_for([target, barrel, consumer], tmp_path)

    assert _has_edge(result, "src/lib/index.ts", "src/lib/foo.ts", "re_exports")
    assert _has_symbol_edge(result, "src/routes/page.ts", "src/lib/foo.ts", "Foo")


def test_ts_reexported_type_alias_resolves_imported_symbol_to_origin(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "export type Foo = { id: string }\n")
    barrel = _write(tmp_path / "src/lib/index.ts", "export type { Foo } from './foo'\n")
    consumer = _write(
        tmp_path / "src/routes/page.ts",
        "import type { Foo } from '../lib/index'\nexport type X = Foo\n",
    )

    result = _extract_for([target, barrel, consumer], tmp_path)

    assert _has_edge(result, "src/lib/index.ts", "src/lib/foo.ts", "re_exports")
    assert _has_symbol_edge(result, "src/routes/page.ts", "src/lib/foo.ts", "Foo")


def test_ts_reexported_abstract_class_resolves_imported_symbol_to_origin(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "export abstract class Foo { abstract run(): void }\n")
    barrel = _write(tmp_path / "src/lib/index.ts", "export { Foo } from './foo'\n")
    consumer = _write(
        tmp_path / "src/routes/page.ts",
        "import { Foo } from '../lib/index'\nclass Impl extends Foo { run() {} }\n",
    )

    result = _extract_for([target, barrel, consumer], tmp_path)

    assert _has_edge(result, "src/lib/index.ts", "src/lib/foo.ts", "re_exports")
    assert _has_symbol_edge(result, "src/routes/page.ts", "src/lib/foo.ts", "Foo")


def test_ts_const_alias_reexport_resolves_imported_symbol_to_origin(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "export class Foo { id = '' }\n")
    barrel = _write(
        tmp_path / "src/lib/index.ts",
        "import { Foo } from './foo'\nexport const PublicFoo = Foo\n",
    )
    consumer = _write(
        tmp_path / "src/routes/page.ts",
        "import { PublicFoo } from '../lib/index'\nnew PublicFoo()\n",
    )

    result = _extract_for([target, barrel, consumer], tmp_path)

    assert _has_edge(result, "src/lib/index.ts", "src/lib/foo.ts", "re_exports")
    assert _has_symbol_edge(result, "src/routes/page.ts", "src/lib/foo.ts", "Foo")


def test_ts_local_const_alias_then_named_reexport_resolves_imported_symbol_to_origin(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "export function makeFoo() { return {} }\n")
    barrel = _write(
        tmp_path / "src/lib/index.ts",
        "import { makeFoo } from './foo'\nconst PublicFactory = makeFoo\nexport { PublicFactory }\n",
    )
    consumer = _write(
        tmp_path / "src/routes/page.ts",
        "import { PublicFactory } from '../lib/index'\nPublicFactory()\n",
    )

    result = _extract_for([target, barrel, consumer], tmp_path)

    assert _has_edge(result, "src/lib/index.ts", "src/lib/foo.ts", "re_exports")
    assert _has_symbol_edge(result, "src/routes/page.ts", "src/lib/foo.ts", "makeFoo")


def test_ts_arrow_function_call_through_barrel_targets_origin_symbol(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "export function Foo() { return 1 }\n")
    unrelated = _write(tmp_path / "src/other/foo.ts", "export function Foo() { return 2 }\n")
    barrel = _write(tmp_path / "src/lib/index.ts", "export { Foo } from './foo'\n")
    consumer = _write(
        tmp_path / "src/routes/page.ts",
        "import { Foo } from '../lib/index'\nconst X = () => Foo()\n",
    )

    result = _extract_for([target, unrelated, barrel, consumer], tmp_path)

    assert _has_symbol_to_symbol_edge(
        result,
        "src/routes/page.ts",
        "X",
        "src/lib/foo.ts",
        "Foo",
        "calls",
    )


def test_ts_import_alias_does_not_affect_same_named_local_symbol_when_unused(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "export function Foo() { return 1 }\n")
    barrel = _write(tmp_path / "src/lib/index.ts", "export { Foo } from './foo'\n")
    consumer = _write(
        tmp_path / "src/routes/page.ts",
        "import { Foo as Bar } from '../lib/index'\nconst Foo = () => {}\n",
    )

    result = _extract_for([target, barrel, consumer], tmp_path)

    assert _has_no_symbol_to_symbol_edge(
        result,
        "src/routes/page.ts",
        "Foo",
        "src/lib/foo.ts",
        "Foo",
        "calls",
    )


def test_ts_import_alias_call_from_same_named_local_symbol_targets_origin(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "export function Foo() { return 1 }\n")
    barrel = _write(tmp_path / "src/lib/index.ts", "export { Foo } from './foo'\n")
    consumer = _write(
        tmp_path / "src/routes/page.ts",
        "import { Foo as Bar } from '../lib/index'\nconst Foo = () => Bar()\n",
    )

    result = _extract_for([target, barrel, consumer], tmp_path)

    assert _has_symbol_to_symbol_edge(
        result,
        "src/routes/page.ts",
        "Foo",
        "src/lib/foo.ts",
        "Foo",
        "calls",
    )


def test_svelte_rune_import_resolves_svelte_ts_file(tmp_path: Path):
    target = _write(tmp_path / "src/lib/hooks/is-mobile.svelte.ts", "export const isMobile = true\n")
    importer = _write(
        tmp_path / "src/routes/page.ts",
        "import { isMobile } from '../lib/hooks/is-mobile.svelte'\nconsole.log(isMobile)\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "src/routes/page.ts", "src/lib/hooks/is-mobile.svelte.ts")


def test_ts_dynamic_import_does_not_create_phantom_cycle(tmp_path: Path):
    # A deferred `import('./x')` is not a static import: it must be emitted as a
    # `dynamic_import` edge (like the Svelte/Astro/Vue emitters), not
    # `imports_from`. Otherwise two files that reference each other via one static
    # import + one dynamic import are reported as a phantom circular dependency.
    # Regression test for #1241.
    import networkx as nx

    from graphify.analyze import find_import_cycles

    actions = _write(
        tmp_path / "actions.ts",
        'export function doThing() {}\n'
        'export async function lazy() {\n'
        '  const m = await import("./modal");\n'
        '  return m.openModal();\n'
        '}\n',
    )
    modal = _write(
        tmp_path / "modal.ts",
        'import { doThing } from "./actions";\n'
        'export function openModal() { doThing(); }\n',
    )

    result = _extract_for([actions, modal], tmp_path)

    # The deferred import() edge stays in the graph as an `imports_from` edge
    # marked `deferred` (the dependency remains visible); the real static import
    # (modal.ts -> actions.ts) is unaffected.
    deferred = [edge for edge in result["edges"] if edge.get("deferred")]
    assert deferred and all(edge["relation"] == "imports_from" for edge in deferred)
    assert _has_edge(result, "modal.ts", "actions.ts", "imports_from")

    # End to end: the deferred import must not manufacture a file cycle.
    graph = nx.DiGraph()
    for node in result["nodes"]:
        graph.add_node(node["id"], **{k: v for k, v in node.items() if k != "id"})
    for edge in result["edges"]:
        graph.add_edge(
            edge["source"],
            edge["target"],
            **{k: v for k, v in edge.items() if k not in ("source", "target")},
        )
    assert find_import_cycles(graph) == []


def test_tsconfig_alias_import_resolves_existing_ts_file(tmp_path: Path):
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"$lib/*": ["src/lib/*"]}}}),
    )
    target = _write(tmp_path / "src/lib/types/type-helpers.ts", "export type Helper = string\n")
    importer = _write(
        tmp_path / "src/routes/page.ts",
        "import type { Helper } from '$lib/types/type-helpers'\nconst value: Helper = 'x'\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "src/routes/page.ts", "src/lib/types/type-helpers.ts")


def test_tsconfig_alias_with_subdirectory_baseurl_resolves_existing_ts_file(tmp_path: Path):
    # `paths` are resolved relative to `baseUrl`, which is commonly a
    # subdirectory in monorepo / NestJS layouts (baseUrl "./src").
    # Regression: baseUrl was ignored, so "@services/*": ["services/*"] with
    # baseUrl "./src" resolved to <root>/services instead of <root>/src/services,
    # and every aliased import edge was silently dropped.
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": "./src", "paths": {"@services/*": ["services/*"]}}}),
    )
    target = _write(tmp_path / "src/services/foo/index.ts", "export class Foo { id = '' }\n")
    importer = _write(
        tmp_path / "src/routes/page.ts",
        "import { Foo } from '@services/foo'\nnew Foo()\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "src/routes/page.ts", "src/services/foo/index.ts")


def test_tsconfig_array_extends_alias_resolves_existing_ts_file(tmp_path: Path):
    # TypeScript 5.0 allows `extends` as an array; later entries override
    # earlier ones. The `paths` alias is inherited from the second parent.
    # Regression: an array `extends` previously raised
    # `AttributeError: 'list' object has no attribute 'startswith'`, which
    # _safe_extract turned into a skip of every file using the alias.
    _write(tmp_path / "tsconfig.base.json", json.dumps({"compilerOptions": {"strict": True}}))
    _write(
        tmp_path / "tsconfig.paths.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"$lib/*": ["src/lib/*"]}}}),
    )
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({"extends": ["./tsconfig.base.json", "./tsconfig.paths.json"]}),
    )
    target = _write(tmp_path / "src/lib/types/type-helpers.ts", "export type Helper = string\n")
    importer = _write(
        tmp_path / "src/routes/page.ts",
        "import type { Helper } from '$lib/types/type-helpers'\nconst value: Helper = 'x'\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "src/routes/page.ts", "src/lib/types/type-helpers.ts")


def test_default_import_resolves_to_default_exported_class(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "export default class Foo { id = '' }\n")
    importer = _write(
        tmp_path / "src/routes/page.ts",
        "import Foo from '../lib/foo'\nnew Foo()\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_symbol_edge(result, "src/routes/page.ts", "src/lib/foo.ts", "Foo")


def test_default_import_with_renamed_binding_resolves_to_origin(tmp_path: Path):
    # The local binding may differ from the exported symbol name; the edge must
    # still target the origin symbol, not the local binding.
    target = _write(tmp_path / "src/lib/foo.ts", "export default class Foo { id = '' }\n")
    importer = _write(
        tmp_path / "src/routes/page.ts",
        "import Renamed from '../lib/foo'\nnew Renamed()\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_symbol_edge(result, "src/routes/page.ts", "src/lib/foo.ts", "Foo")


def test_export_default_identifier_resolves_default_import(tmp_path: Path):
    target = _write(tmp_path / "src/lib/foo.ts", "class Foo { id = '' }\nexport default Foo\n")
    importer = _write(
        tmp_path / "src/routes/page.ts",
        "import Foo from '../lib/foo'\nnew Foo()\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_symbol_edge(result, "src/routes/page.ts", "src/lib/foo.ts", "Foo")


def test_default_import_call_resolves_to_default_exported_function(tmp_path: Path):
    # Binding a default import also lets calls through it resolve to the origin.
    # The local binding (`mk`) deliberately differs from the exported name so the
    # edge can only come from the default-import alias, not global-label matching.
    target = _write(tmp_path / "src/lib/foo.ts", "export default function makeFoo() { return 1 }\n")
    importer = _write(
        tmp_path / "src/routes/page.ts",
        "import mk from '../lib/foo'\nconst X = () => mk()\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_symbol_to_symbol_edge(
        result, "src/routes/page.ts", "X", "src/lib/foo.ts", "makeFoo", "calls"
    )


@pytest.mark.parametrize("suffix", [".ts", ".js"])
@pytest.mark.parametrize("binding", ["native", "renamed"])
def test_default_object_member_call_resolves(tmp_path: Path, suffix: str, binding: str):
    target = _write(tmp_path / f"native{suffix}", "export default { toast() {} };\n")
    importer = _write(
        tmp_path / f"app{suffix}",
        f"import {binding} from './native';\n"
        f"export function run() {{ {binding}.toast(); }}\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_symbol_to_symbol_edge(
        result, f"app{suffix}", "run", f"native{suffix}", "toast", "calls"
    )
    methods = [node for node in result["nodes"] if node.get("label") == "toast()"]
    assert len(methods) == 1
    assert methods[0]["source_file"] == f"native{suffix}"
    assert not any(node.get("label") == "default" for node in result["nodes"])


def test_default_object_member_calls_stay_in_imported_module(tmp_path: Path):
    left = _write(tmp_path / "left/native.ts", "export default { toast() {} };\n")
    right = _write(tmp_path / "right/native.ts", "export default { toast() {} };\n")
    importer = _write(
        tmp_path / "app.ts",
        "import left from './left/native';\n"
        "import right from './right/native';\n"
        "function useLeft() { left.toast(); }\n"
        "function useRight() { right.toast(); }\n",
    )

    for paths in ([left, right, importer], [importer, right, left]):
        result = _extract_for(paths, tmp_path)
        for caller, target in (("useLeft", "left/native.ts"), ("useRight", "right/native.ts")):
            assert _has_symbol_to_symbol_edge(result, "app.ts", caller, target, "toast", "calls")
            other = "right/native.ts" if target == "left/native.ts" else "left/native.ts"
            assert _has_no_symbol_to_symbol_edge(result, "app.ts", caller, other, "toast", "calls")


@pytest.mark.parametrize(
    "exported",
    [
        "export default { toast() {} };",
        "const key = 'toast'; export default { [key]() {} };",
        "export default { ['toast']() {} };",
        "const extra = {}; export default { toast() {}, ...extra };",
        "const extra = {}; export default { ...extra, toast() {} };",
        "export default { toast() {}, toast: 1 };",
        "export default { get toast() { return () => {}; } };",
        "export default { nested: { toast() {} } };",
    ],
)
def test_default_object_unknown_or_uncertain_member_has_no_call(tmp_path: Path, exported: str):
    target = _write(tmp_path / "native.ts", exported + "\n")
    importer = _write(
        tmp_path / "app.ts",
        "import native from './native';\n"
        "function run() { native.missing(); native.toast(); }\n",
    )
    unrelated = _write(tmp_path / "other.ts", "export function missing() {}\n")

    result = _extract_for([target, importer, unrelated], tmp_path)
    calls = [edge for edge in result["edges"] if edge["relation"] == "calls"]

    if exported == "export default { toast() {} };":
        assert _has_symbol_to_symbol_edge(result, "app.ts", "run", "native.ts", "toast", "calls")
        assert len(calls) == 1
    else:
        assert calls == []


@pytest.mark.parametrize(
    "statement",
    [
        "import * as native from './native'; function run() { native.toast(); }",
        "import { native } from './native'; function run() { native.toast(); }",
        "import native from './native'; const alias = native; function run() { alias.toast(); }",
        "import native from './native'; function run(native: any) { native.toast(); }",
        "import native from './native'; function run() { const native = {}; native.toast(); }",
        "import native from './native'; function run() { native['toast'](); }",
    ],
)
def test_default_object_member_requires_direct_default_binding(tmp_path: Path, statement: str):
    target = _write(tmp_path / "native.ts", "export default { toast() {} };\n")
    importer = _write(tmp_path / "app.ts", statement + "\n")

    result = _extract_for([target, importer], tmp_path)

    assert not [edge for edge in result["edges"] if edge["relation"] == "calls"]


@pytest.mark.parametrize(
    "body",
    [
        "function run(native: any) { function inner() { native.toast(); } inner(); }",
        "function run() { const native = {}; function inner() { native.toast(); } inner(); }",
        "function run() { function native() {} native.toast(); }",
        "function run() { class native {} native.toast(); }",
        "function run() { const inner = function native() { native.toast(); }; inner(); }",
        "function run() { new native.toast(); }",
    ],
)
@pytest.mark.parametrize("incremental", [False, True])
def test_default_object_member_requires_unshadowed_method_call(
    tmp_path: Path, body: str, incremental: bool,
):
    target = _write(tmp_path / "native.ts", "export default { toast() {} };\n")
    importer = _write(tmp_path / "app.ts", "import native from './native';\n" + body + "\n")

    if incremental:
        baseline = extract([target], root=tmp_path, cache_root=tmp_path, parallel=False)
        result = extract(
            [importer], root=tmp_path, cache_root=tmp_path, parallel=False,
            resolution_context_nodes=baseline["nodes"],
        )
    else:
        result = _extract_for([target, importer], tmp_path)

    target_id = _make_id(_file_stem(Path("native.ts")), "toast")
    assert not [
        edge for edge in result["edges"]
        if edge["relation"] == "calls" and edge["target"] == target_id
    ]


@pytest.mark.parametrize(
    "body",
    [
        "function run() { function inner() { native.toast(); } inner(); }",
        "function run() { { const native = {}; } function inner() { native.toast(); } inner(); }",
        "function run() { { class native {} } native.toast(); }",
    ],
)
def test_default_object_member_keeps_calls_outside_shadow_scope(tmp_path: Path, body: str):
    target = _write(tmp_path / "native.ts", "export default { toast() {} };\n")
    importer = _write(tmp_path / "app.ts", "import native from './native';\n" + body + "\n")

    result = _extract_for([target, importer], tmp_path)

    target_id = _make_id(_file_stem(Path("native.ts")), "toast")
    assert len([
        edge for edge in result["edges"]
        if edge["relation"] == "calls" and edge["target"] == target_id
    ]) == 1


@pytest.mark.parametrize("method", ["toast", "'toast'", '"toast"'])
def test_default_object_member_call_from_class(tmp_path: Path, method: str):
    target = _write(tmp_path / "native.ts", f"export default {{ {method}() {{}} }};\n")
    importer = _write(
        tmp_path / "app.ts",
        "import renamed from './native';\n"
        "class App { run() { renamed.toast(); } }\n",
    )

    result = _extract_for([target, importer], tmp_path)

    calls = [edge for edge in result["edges"] if edge["relation"] == "calls"]
    assert len(calls) == 1
    nodes = {node["id"]: node for node in result["nodes"]}
    assert nodes[calls[0]["source"]]["label"] == ".run()"
    assert nodes[calls[0]["target"]]["source_file"] == "native.ts"
    assert nodes[calls[0]["target"]]["label"] == f"{method}()"
    assert calls[0]["confidence"] == "EXTRACTED"


def test_default_object_changed_caller_resolves_with_context(tmp_path: Path):
    target = _write(tmp_path / "native.ts", "export default { toast() {} };\n")
    baseline = extract([target], root=tmp_path, cache_root=tmp_path, parallel=False)
    importer = _write(
        tmp_path / "app.ts",
        "import native from './native';\nfunction run() { native.toast(); }\n",
    )

    result = extract(
        [importer], root=tmp_path, cache_root=tmp_path, parallel=False,
        resolution_context_nodes=baseline["nodes"],
    )

    assert _has_symbol_to_symbol_edge(result, "app.ts", "run", "native.ts", "toast", "calls")


def test_pnpm_workspace_package_import_resolves_package_entry(tmp_path: Path):
    _write(
        tmp_path / "pnpm-workspace.yaml",
        "packages:\n  - 'apps/*'\n  - 'packages/*'\n",
    )
    _write(
        tmp_path / "packages/types/package.json",
        json.dumps({"name": "@workspace/types", "exports": "./src/index.ts"}),
    )
    target = _write(
        tmp_path / "packages/types/src/index.ts",
        "export interface SomeDto { id: string }\n",
    )
    importer = _write(
        tmp_path / "apps/web/src/page.ts",
        "import type { SomeDto } from '@workspace/types'\nconst dto: SomeDto = { id: '1' }\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "apps/web/src/page.ts", "packages/types/src/index.ts")


def test_npm_workspace_package_import_resolves_package_entry(tmp_path: Path):
    _write(
        tmp_path / "package.json",
        json.dumps({"workspaces": ["apps/*", "packages/*"]}),
    )
    _write(
        tmp_path / "packages/types/package.json",
        json.dumps({"name": "@workspace/types", "exports": "./src/index.ts"}),
    )
    target = _write(
        tmp_path / "packages/types/src/index.ts",
        "export interface SomeDto { id: string }\n",
    )
    importer = _write(
        tmp_path / "apps/web/src/page.ts",
        "import type { SomeDto } from '@workspace/types'\nconst dto: SomeDto = { id: '1' }\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "apps/web/src/page.ts", "packages/types/src/index.ts")


def test_yarn_workspace_package_import_resolves_package_entry(tmp_path: Path):
    _write(
        tmp_path / "package.json",
        json.dumps({"workspaces": {"packages": ["apps/*", "packages/*"]}}),
    )
    _write(
        tmp_path / "packages/types/package.json",
        json.dumps({"name": "@workspace/types", "exports": "./src/index.ts"}),
    )
    target = _write(
        tmp_path / "packages/types/src/index.ts",
        "export interface SomeDto { id: string }\n",
    )
    importer = _write(
        tmp_path / "apps/web/src/page.ts",
        "import type { SomeDto } from '@workspace/types'\nconst dto: SomeDto = { id: '1' }\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "apps/web/src/page.ts", "packages/types/src/index.ts")


def test_pnpm_workspace_takes_precedence_over_package_json_workspaces(tmp_path: Path):
    _write(
        tmp_path / "pnpm-workspace.yaml",
        "packages:\n  - 'apps/*'\n  - 'packages/*'\n",
    )
    _write(
        tmp_path / "package.json",
        json.dumps({"workspaces": ["other/*"]}),
    )
    _write(
        tmp_path / "packages/types/package.json",
        json.dumps({"name": "@workspace/types", "exports": "./src/index.ts"}),
    )
    target = _write(
        tmp_path / "packages/types/src/index.ts",
        "export interface SomeDto { id: string }\n",
    )
    importer = _write(
        tmp_path / "apps/web/src/page.ts",
        "import type { SomeDto } from '@workspace/types'\nconst dto: SomeDto = { id: '1' }\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "apps/web/src/page.ts", "packages/types/src/index.ts")


def _write_catch_all_alias_workspace(tmp_path: Path, alias_target: str) -> tuple[Path, Path]:
    _write(
        tmp_path / "package.json",
        json.dumps({"private": True, "workspaces": ["apps/*", "packages/*"]}),
    )
    _write(
        tmp_path / "packages/shared/package.json",
        json.dumps({"name": "@acme/shared", "exports": {"./util": "./src/util.ts"}}),
    )
    target = _write(
        tmp_path / "packages/shared/src/util.ts",
        "export function formatPrice(n: number) { return `$${n}`; }\n",
    )
    _write(
        tmp_path / "apps/web/tsconfig.json",
        json.dumps({"compilerOptions": {"paths": {"@/*": ["./*"], "*": [alias_target]}}}),
    )
    importer = _write(
        tmp_path / "apps/web/page.ts",
        "import { formatPrice } from '@acme/shared/util';\n"
        "export const label = () => formatPrice(1);\n",
    )
    return target, importer


def test_tsconfig_alias_with_missing_target_falls_through_to_workspace_package(tmp_path: Path):
    """A catch-all `"*": ["./*"]` alias whose target is missing must not hide a
    workspace package: tsc falls back to normal module resolution (#5714)."""
    target, importer = _write_catch_all_alias_workspace(tmp_path, "./*")

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "apps/web/page.ts", "packages/shared/src/util.ts")
    calls = {
        (edge["source"], edge["target"])
        for edge in result["edges"]
        if edge["relation"] == "calls"
    }
    assert any(
        src.startswith(_file_node_id(Path("apps/web/page.ts")))
        and dst.endswith("formatprice")
        and dst.startswith(_file_node_id(Path("packages/shared/src/util.ts")))
        for src, dst in calls
    ), calls


def test_tsconfig_alias_with_existing_target_still_beats_workspace_package(tmp_path: Path):
    target, importer = _write_catch_all_alias_workspace(tmp_path, "./vendor/*")
    local = _write(
        tmp_path / "apps/web/vendor/@acme/shared/util.ts",
        "export function formatPrice(n: number) { return String(n); }\n",
    )

    result = _extract_for([target, local, importer], tmp_path)

    assert _has_edge(result, "apps/web/page.ts", "apps/web/vendor/@acme/shared/util.ts")
    assert not _has_edge(result, "apps/web/page.ts", "packages/shared/src/util.ts")


def test_tsconfig_alias_with_missing_target_and_no_workspace_match_keeps_phantom(tmp_path: Path):
    from graphify.extractors.resolution import _resolve_js_module_path

    _write(
        tmp_path / "apps/web/tsconfig.json",
        json.dumps({"compilerOptions": {"paths": {"~/*": ["./missing/*"]}}}),
    )
    importer = _write(tmp_path / "apps/web/page.ts", "import { x } from '~/thing';\n")

    resolved = _resolve_js_module_path("~/thing", importer.parent)

    assert resolved is not None
    assert resolved.as_posix().endswith("apps/web/missing/thing")


def test_workspace_subpath_export_string_resolves(tmp_path: Path):
    _write(
        tmp_path / "pnpm-workspace.yaml",
        "packages:\n  - 'apps/*'\n  - 'packages/*'\n",
    )
    _write(
        tmp_path / "packages/pkg-a/package.json",
        json.dumps({
            "name": "@example/pkg-a",
            "exports": {
                ".": "./src/index.ts",
                "./browser": "./src/browser.ts",
            },
        }),
    )
    target = _write(
        tmp_path / "packages/pkg-a/src/browser.ts",
        'export const value = "ok"\n',
    )
    importer = _write(
        tmp_path / "apps/web/src/consumer.ts",
        "import { value } from '@example/pkg-a/browser'\nexport const v = value\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/src/browser.ts")


def test_workspace_subpath_export_condition_object_resolves(tmp_path: Path):
    _write(
        tmp_path / "pnpm-workspace.yaml",
        "packages:\n  - 'apps/*'\n  - 'packages/*'\n",
    )
    _write(
        tmp_path / "packages/pkg-a/package.json",
        json.dumps({
            "name": "@example/pkg-a",
            "exports": {
                "./browser": {
                    "source": "./src/browser.ts",
                    "import": "./dist/esm/browser.js",
                    "require": "./dist/cjs/browser.js",
                    "types": "./dist/types/browser.d.ts",
                },
            },
        }),
    )
    target = _write(
        tmp_path / "packages/pkg-a/src/browser.ts",
        'export const value = "ok"\n',
    )
    importer = _write(
        tmp_path / "apps/web/src/consumer.ts",
        "import { value } from '@example/pkg-a/browser'\nexport const v = value\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/src/browser.ts")


def test_workspace_subpath_export_wildcard_resolves(tmp_path: Path):
    _write(
        tmp_path / "pnpm-workspace.yaml",
        "packages:\n  - 'apps/*'\n  - 'packages/*'\n",
    )
    _write(
        tmp_path / "packages/pkg-a/package.json",
        json.dumps({
            "name": "@example/pkg-a",
            "exports": {
                "./*": {"source": "./src/*.ts"},
            },
        }),
    )
    target = _write(
        tmp_path / "packages/pkg-a/src/utils.ts",
        "export function add(a: number, b: number) { return a + b }\n",
    )
    importer = _write(
        tmp_path / "apps/web/src/consumer.ts",
        "import { add } from '@example/pkg-a/utils'\nexport const sum = add(1, 2)\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/src/utils.ts")


def test_workspace_subpath_export_falls_back_to_filesystem(tmp_path: Path):
    _write(
        tmp_path / "pnpm-workspace.yaml",
        "packages:\n  - 'apps/*'\n  - 'packages/*'\n",
    )
    _write(
        tmp_path / "packages/pkg-a/package.json",
        json.dumps({"name": "@example/pkg-a"}),
    )
    target = _write(
        tmp_path / "packages/pkg-a/browser.ts",
        'export const value = "ok"\n',
    )
    importer = _write(
        tmp_path / "apps/web/src/consumer.ts",
        "import { value } from '@example/pkg-a/browser'\nexport const v = value\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/browser.ts")


def test_workspace_subpath_export_rejects_path_escape(tmp_path: Path):
    # An exports target that escapes the package dir must NOT resolve to the
    # outside path (path-containment security guard). Resolution falls through
    # to the bare-path fallback, which has no real file here, so no edge lands
    # on the escaped target.
    _write(
        tmp_path / "pnpm-workspace.yaml",
        "packages:\n  - 'apps/*'\n  - 'packages/*'\n",
    )
    _write(
        tmp_path / "packages/pkg-a/package.json",
        json.dumps({
            "name": "@example/pkg-a",
            "exports": {
                "./evil": "../../../../secret.ts",
            },
        }),
    )
    # A real file outside the package that the malicious export points at.
    outside = _write(
        tmp_path / "secret.ts",
        'export const leak = "secret"\n',
    )
    importer = _write(
        tmp_path / "apps/web/src/consumer.ts",
        "import { leak } from '@example/pkg-a/evil'\nexport const v = leak\n",
    )

    result = _extract_for([outside, importer], tmp_path)

    # The import must NOT resolve to the escaped outside file.
    assert not _has_edge(result, "apps/web/src/consumer.ts", "secret.ts")


def test_workspace_subpath_export_default_consulted_last(tmp_path: Path):
    # When both `default` and an earlier condition match, the earlier
    # condition (import) must win -- `default` is Node's catch-all.
    _write(
        tmp_path / "pnpm-workspace.yaml",
        "packages:\n  - 'apps/*'\n  - 'packages/*'\n",
    )
    _write(
        tmp_path / "packages/pkg-a/package.json",
        json.dumps({
            "name": "@example/pkg-a",
            "exports": {
                "./browser": {
                    "default": "./src/default-entry.ts",
                    "import": "./src/import-entry.ts",
                },
            },
        }),
    )
    import_entry = _write(
        tmp_path / "packages/pkg-a/src/import-entry.ts",
        'export const value = "import"\n',
    )
    default_entry = _write(
        tmp_path / "packages/pkg-a/src/default-entry.ts",
        'export const value = "default"\n',
    )
    importer = _write(
        tmp_path / "apps/web/src/consumer.ts",
        "import { value } from '@example/pkg-a/browser'\nexport const v = value\n",
    )

    result = _extract_for([import_entry, default_entry, importer], tmp_path)

    # `import` wins over `default`.
    assert _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/src/import-entry.ts")
    assert not _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/src/default-entry.ts")


def test_js_import_resolution_ignores_stale_importer_cache_when_target_appears(tmp_path: Path):
    importer = _write(
        tmp_path / "src/lib/page.ts",
        "import { foo } from './foo'\nconsole.log(foo)\n",
    )

    first = _extract_for([importer], tmp_path)
    assert not _has_edge(first, "src/lib/page.ts", "src/lib/foo.ts")

    target = _write(tmp_path / "src/lib/foo.ts", "export const foo = 1\n")
    second = _extract_for([target, importer], tmp_path)

    assert _has_edge(second, "src/lib/page.ts", "src/lib/foo.ts")


def test_workspace_package_cache_refreshes_between_extract_calls(tmp_path: Path):
    _write(
        tmp_path / "pnpm-workspace.yaml",
        "packages:\n  - 'apps/*'\n  - 'packages/*'\n",
    )
    importer = _write(
        tmp_path / "apps/web/src/page.ts",
        "import type { SomeDto } from '@workspace/types'\nconst dto: SomeDto = { id: '1' }\n",
    )

    first = _extract_for([importer], tmp_path)
    assert not _has_edge(first, "apps/web/src/page.ts", "packages/types/src/index.ts")

    _write(
        tmp_path / "packages/types/package.json",
        json.dumps({"name": "@workspace/types", "exports": "./src/index.ts"}),
    )
    target = _write(
        tmp_path / "packages/types/src/index.ts",
        "export interface SomeDto { id: string }\n",
    )

    second = _extract_for([target, importer], tmp_path)

    assert _has_edge(second, "apps/web/src/page.ts", "packages/types/src/index.ts")


def test_pnpm_workspace_dot_package_does_not_crash(tmp_path: Path):
    """packages: - '.' in pnpm-workspace.yaml must not raise IndexError on any Python version."""
    _write(
        tmp_path / "pnpm-workspace.yaml",
        "packages:\n  - '.'\n  - 'examples/*'\n",
    )
    _write(
        tmp_path / "package.json",
        json.dumps({"name": "my-app"}),
    )
    src = _write(
        tmp_path / "index.ts",
        "import { foo } from 'my-app';\n",
    )

    result = _extract_for([src], tmp_path)

    nodes = result.get("nodes", [])
    assert isinstance(nodes, list)
    for node in nodes:
        error = node.get("error", "") if isinstance(node, dict) else ""
        assert "IndexError" not in error


def test_ts_type_relationships_and_contexts(tmp_path: Path):
    base = _write(
        tmp_path / "src/lib/base.ts",
        "export interface IProcessor<T> { run(input: T): Result<T> }\n"
        "export abstract class BaseProcessor {}\n"
        "export type Result<T> = { value: T }\n"
        "export class Payload {}\n",
    )
    impl = _write(
        tmp_path / "src/lib/impl.ts",
        "import type { IProcessor, BaseProcessor, Result, Payload } from './base'\n"
        "export abstract class DataProcessor extends BaseProcessor implements IProcessor<Payload> {\n"
        "  current!: Result<Payload>\n"
        "  run(input: Payload): Result<Payload> { return this.current }\n"
        "}\n",
    )

    result = _extract_for([base, impl], tmp_path)
    labels = {node["id"]: node["label"] for node in result["nodes"]}

    def _norm(label: str) -> str:
        return label.strip("()").lstrip(".")

    reference_contexts = {
        (
            _norm(labels.get(edge["source"], edge["source"])),
            _norm(labels.get(edge["target"], edge["target"])),
            edge.get("context"),
        )
        for edge in result["edges"]
        if edge.get("relation") == "references"
    }

    assert _has_symbol_to_symbol_edge(result, "src/lib/impl.ts", "DataProcessor", "src/lib/base.ts", "BaseProcessor", "inherits")
    assert _has_symbol_to_symbol_edge(result, "src/lib/impl.ts", "DataProcessor", "src/lib/base.ts", "IProcessor", "implements")
    assert ("run", "Payload", "parameter_type") in reference_contexts
    assert ("run", "Result", "return_type") in reference_contexts
    assert ("run", "Payload", "generic_arg") in reference_contexts


# ── #1531: tsconfig path-alias fallback targets ──────────────────────────────


def test_tsconfig_alias_resolves_second_target_when_first_missing(tmp_path: Path):
    # tsc tries each `paths` target in declared order until one resolves on disk.
    # The file lives only at the SECOND target, so keeping only the first entry
    # (#1531) dropped the edge.
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"$lib/*": ["generated/*", "src/lib/*"]}}}),
    )
    target = _write(tmp_path / "src/lib/utils.ts", "export const helper = 1\n")
    importer = _write(
        tmp_path / "src/routes/page.ts",
        "import { helper } from '$lib/utils'\nconsole.log(helper)\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "src/routes/page.ts", "src/lib/utils.ts")


def test_tsconfig_alias_first_target_wins_when_both_exist(tmp_path: Path):
    # When the file exists at BOTH targets, tsc resolves to the FIRST. The edge
    # must target the generated/ copy, not src/lib.
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"$lib/*": ["generated/*", "src/lib/*"]}}}),
    )
    first = _write(tmp_path / "generated/utils.ts", "export const helper = 1\n")
    second = _write(tmp_path / "src/lib/utils.ts", "export const helper = 2\n")
    importer = _write(
        tmp_path / "src/routes/page.ts",
        "import { helper } from '$lib/utils'\nconsole.log(helper)\n",
    )

    result = _extract_for([first, second, importer], tmp_path)

    assert _has_edge(result, "src/routes/page.ts", "generated/utils.ts")
    assert not _has_edge(result, "src/routes/page.ts", "src/lib/utils.ts")


def test_tsconfig_alias_none_exist_creates_no_false_edge(tmp_path: Path):
    # The file exists at neither target; no concrete imports_from edge to either
    # candidate may be fabricated (it stays an external/phantom target).
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"$lib/*": ["generated/*", "src/lib/*"]}}}),
    )
    other = _write(tmp_path / "src/routes/other.ts", "export const x = 1\n")
    importer = _write(
        tmp_path / "src/routes/page.ts",
        "import { helper } from '$lib/utils'\nconsole.log(helper)\n",
    )

    result = _extract_for([other, importer], tmp_path)

    assert not _has_edge(result, "src/routes/page.ts", "generated/utils.ts")
    assert not _has_edge(result, "src/routes/page.ts", "src/lib/utils.ts")


def test_unresolved_relative_import_uses_stable_ref_target(tmp_path: Path):
    """A missing local module must not leak the checkout path into graph IDs (#2457)."""
    importer = _write(
        tmp_path / "src/consumer.ts",
        "import { getFoo } from './generated/api'\n"
        "export function run(): number { return getFoo() }\n",
    )

    result = _extract_for([importer], tmp_path)
    source = _file_node_id(Path("src/consumer.ts"))
    imports_from = [
        edge["target"]
        for edge in result["edges"]
        if edge["source"] == source and edge["relation"] == "imports_from"
    ]

    assert imports_from == [_make_id("ref", "./generated/api")]
    assert not any(
        edge["source"] == source and edge["relation"] == "imports"
        for edge in result["edges"]
    )



def test_unresolved_relative_require_uses_stable_ref_target(tmp_path: Path):
    """CommonJS require() of a missing local module took a separate path from
    static imports and still minted its target, and every destructured symbol
    under it, from the attempted absolute path: the checkout location and the
    OS username ended up in node ids (#2457 residual)."""
    importer = _write(
        tmp_path / "src/consumer.js",
        "const { loadFoundation } = require('./generated/api');\n"
        "function run() { return loadFoundation(); }\n"
        "module.exports = { run };\n",
    )

    result = _extract_for([importer], tmp_path)
    source = _file_node_id(Path("src/consumer.js"))
    imports_from = [
        edge["target"]
        for edge in result["edges"]
        if edge["source"] == source and edge["relation"] == "imports_from"
    ]

    assert imports_from == [_make_id("ref", "./generated/api")]
    checkout = _make_id(str(tmp_path))
    leaked = [
        endpoint
        for edge in result["edges"]
        for endpoint in (edge["source"], edge["target"])
        if checkout in endpoint
    ] + [node["id"] for node in result["nodes"] if checkout in node["id"]]
    assert leaked == []

# ── #927: wildcard tsconfig path patterns ────────────────────────────────────


def test_tsconfig_wildcard_alias_substitutes_captured_path(tmp_path, monkeypatch):
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({
            "compilerOptions": {
                "baseUrl": ".",
                "paths": {"@*": ["features/*/src/"]},
            }
        }),
    )
    _write(
        tmp_path / "features/communicate/documentv2/src/index.ts",
        "export const FileChipComponent = {}\n",
    )
    _write(
        tmp_path / "src/routes/page.ts",
        "import { FileChipComponent } from '@communicate/documentv2'\n",
    )

    monkeypatch.chdir(tmp_path)
    result = extract(
        [
            Path("features/communicate/documentv2/src/index.ts"),
            Path("src/routes/page.ts"),
        ],
        cache_root=Path("."),
    )

    assert _has_edge(
        result,
        "src/routes/page.ts",
        "features/communicate/documentv2/src/index.ts",
    )


def test_tsconfig_wildcard_alias_substitutes_before_suffix(tmp_path: Path):
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({
            "compilerOptions": {
                "baseUrl": ".",
                "paths": {"@*/interfaces": ["features/*/src/interfaces.ts"]},
            }
        }),
    )
    target = _write(
        tmp_path / "features/communicate/src/interfaces.ts",
        "export interface Message { id: string }\n",
    )
    importer = _write(
        tmp_path / "src/routes/page.ts",
        "import type { Message } from '@communicate/interfaces'\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(
        result,
        "src/routes/page.ts",
        "features/communicate/src/interfaces.ts",
    )


def test_tsconfig_wildcard_alias_substitutes_before_normalizing_target(tmp_path: Path):
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({
            "compilerOptions": {
                "baseUrl": ".",
                "paths": {"@/*": ["generated/*/../shared"]},
            }
        }),
    )
    target = _write(
        tmp_path / "generated/feature/shared/index.ts",
        "export const shared = 1\n",
    )
    importer = _write(
        tmp_path / "src/routes/page.ts",
        "import { shared } from '@/feature/nested'\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(
        result,
        "src/routes/page.ts",
        "generated/feature/shared/index.ts",
    )


def test_tsconfig_wildcard_alias_allows_empty_capture(tmp_path: Path):
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({
            "compilerOptions": {
                "baseUrl": ".",
                "paths": {"app*": ["src/config/index.ts"]},
            }
        }),
    )
    target = _write(tmp_path / "src/config/index.ts", "export const config = {}\n")
    importer = _write(
        tmp_path / "src/routes/page.ts",
        "import { config } from 'app'\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "src/routes/page.ts", "src/config/index.ts")


def test_tsconfig_wildcard_alias_prefers_longest_matching_prefix(tmp_path: Path):
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({
            "compilerOptions": {
                "baseUrl": ".",
                "paths": {
                    "@/*": ["fallback/*"],
                    "@/common/integration/*": ["preferred/*"],
                },
            }
        }),
    )
    fallback = _write(
        tmp_path / "fallback/common/integration/foo.ts",
        "export const Foo = 1\n",
    )
    preferred = _write(tmp_path / "preferred/foo.ts", "export const Foo = 2\n")
    importer = _write(
        tmp_path / "src/routes/page.ts",
        "import { Foo } from '@/common/integration/foo'\n",
    )

    result = _extract_for([fallback, preferred, importer], tmp_path)

    assert _has_edge(result, "src/routes/page.ts", "preferred/foo.ts")
    assert not _has_edge(result, "src/routes/page.ts", "fallback/common/integration/foo.ts")


def test_tsconfig_exact_alias_still_resolves(tmp_path: Path):
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({
            "compilerOptions": {
                "baseUrl": ".",
                "paths": {"app-config": ["src/config/index.ts"]},
            }
        }),
    )
    target = _write(tmp_path / "src/config/index.ts", "export const config = {}\n")
    importer = _write(
        tmp_path / "src/routes/page.ts",
        "import { config } from 'app-config'\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "src/routes/page.ts", "src/config/index.ts")


# ── #1529: alias/workspace import targets orphaned by the full-path migration ──


def test_alias_import_edge_resolves_with_relative_input_paths(tmp_path, monkeypatch):
    # CRUCIAL: pass RELATIVE input paths (chdir into the project). Alias imports
    # resolve specifiers through .resolve(), so the import-target id is keyed off
    # the ABSOLUTE path; with relative inputs the id_remap (keyed on the input
    # form) never rewrote it -> orphan -> dropped edge (#1529). Absolute/tmp_path
    # inputs hide the bug because the two forms coincide.
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}),
    )
    _write(tmp_path / "src/lib/utils.ts", "export function formatDate(d) { return d }\n")
    _write(
        tmp_path / "src/components/Button.tsx",
        "import { formatDate } from '@/lib/utils'\nexport function Button() { return formatDate(1) }\n",
    )

    monkeypatch.chdir(tmp_path)
    rel_paths = [Path("src/lib/utils.ts"), Path("src/components/Button.tsx")]
    result = extract(rel_paths, cache_root=Path("."))

    node_ids = {n["id"] for n in result["nodes"]}
    target_id = _file_node_id(Path("src/lib/utils.ts"))

    # The file-level imports_from edge must target the REAL utils file node (a node
    # that exists in the graph), not an orphan keyed by an absolute prefix.
    assert _has_edge(result, "src/components/Button.tsx", "src/lib/utils.ts")
    assert target_id in node_ids
    import_targets = [
        e["target"]
        for e in result["edges"]
        if e["relation"] == "imports_from" and e["source"] == _file_node_id(Path("src/components/Button.tsx"))
    ]
    assert import_targets == [target_id]
    # No surviving edge target may carry an absolute-path prefix from tmp_path.
    abs_prefix = _file_node_id(Path("src/lib/utils.ts").resolve())
    assert all(not t.startswith(abs_prefix + "_") and t != abs_prefix for t in import_targets)

    # The named-symbol edge to formatDate must resolve to the real symbol node too.
    assert _has_symbol_edge(result, "src/components/Button.tsx", "src/lib/utils.ts", "formatDate")
    symbol_target = _make_id(_file_stem(Path("src/lib/utils.ts")), "formatDate")
    named_imports = [
        edge
        for edge in result["edges"]
        if edge["source"] == _file_node_id(Path("src/components/Button.tsx"))
        and edge["relation"] == "imports"
        and edge["source_location"] == "L1"
    ]
    assert [edge["target"] for edge in named_imports] == [symbol_target]
    assert all(
        edge["source"] in node_ids and edge["target"] in node_ids
        for edge in result["edges"]
        if edge["relation"] in ("imports", "imports_from")
    )


def test_alias_import_symbol_resolves_from_parent_working_directory(tmp_path, monkeypatch):
    project = tmp_path / "project"
    _write(
        project / "tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}),
    )
    _write(project / "src/lib/utils.ts", "export function formatDate(d) { return d }\n")
    _write(
        project / "src/components/Button.tsx",
        "import { formatDate } from '@/lib/utils'\n",
    )

    monkeypatch.chdir(tmp_path)
    result = extract(
        [Path("project/src/lib/utils.ts"), Path("project/src/components/Button.tsx")],
        cache_root=Path("project"),
    )

    node_ids = {node["id"] for node in result["nodes"]}
    source_id = _file_node_id(Path("src/components/Button.tsx"))
    symbol_target = _make_id(_file_stem(Path("src/lib/utils.ts")), "formatDate")
    named_imports = [
        edge
        for edge in result["edges"]
        if edge["source"] == source_id and edge["relation"] == "imports"
    ]

    assert [edge["target"] for edge in named_imports] == [symbol_target]
    assert all(edge["source"] in node_ids and edge["target"] in node_ids for edge in named_imports)


@pytest.mark.parametrize(
    "statement",
    [
        "export { formatDate } from '@/lib/utils'\n",
        "export { formatDate as displayDate } from '@/lib/utils'\n",
    ],
)
def test_alias_reexport_symbol_resolves_with_relative_input_paths(
    tmp_path, monkeypatch, statement
):
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}),
    )
    _write(tmp_path / "src/lib/utils.ts", "export function formatDate() { return 'ok' }\n")
    _write(tmp_path / "src/lib/index.ts", statement)

    monkeypatch.chdir(tmp_path)
    target = Path("src/lib/utils.ts")
    barrel = Path("src/lib/index.ts")
    result = extract([target, barrel], cache_root=Path("."))

    node_ids = {node["id"] for node in result["nodes"]}
    file_target = _file_node_id(target)
    symbol_target = _make_id(_file_stem(target), "formatDate")
    reexports = [
        edge
        for edge in result["edges"]
        if edge["source"] == _file_node_id(barrel)
        and edge["relation"] == "re_exports"
    ]

    assert sorted(edge["target"] for edge in reexports) == sorted(
        [file_target, symbol_target]
    )
    assert all(edge["target"] in node_ids for edge in reexports)
    absolute_prefix = _file_node_id(target.resolve())
    assert all(not edge["target"].startswith(absolute_prefix + "_") for edge in reexports)


def test_alias_reexport_symbol_resolves_from_parent_working_directory(tmp_path, monkeypatch):
    project = tmp_path / "project"
    _write(
        project / "tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}),
    )
    _write(project / "src/lib/utils.ts", "export function formatDate() { return 'ok' }\n")
    _write(project / "src/lib/index.ts", "export { formatDate } from '@/lib/utils'\n")

    monkeypatch.chdir(tmp_path)
    target = Path("project/src/lib/utils.ts")
    barrel = Path("project/src/lib/index.ts")
    result = extract([target, barrel], cache_root=Path("project"))

    node_ids = {node["id"] for node in result["nodes"]}
    source = _file_node_id(Path("src/lib/index.ts"))
    symbol_target = _make_id(_file_stem(Path("src/lib/utils.ts")), "formatDate")
    symbol_reexports = [
        edge
        for edge in result["edges"]
        if edge["source"] == source
        and edge["relation"] == "re_exports"
        and edge["target"] != _file_node_id(Path("src/lib/utils.ts"))
    ]

    assert [edge["target"] for edge in symbol_reexports] == [symbol_target]
    assert all(edge["target"] in node_ids for edge in symbol_reexports)


def test_alias_reexport_does_not_rewrite_an_owned_symbol_id(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = Path("src/lib/utils.ts")
    absolute_prefix = _file_node_id(target.resolve())
    mirror = Path(f"{absolute_prefix}.ts")
    barrel = Path("src/lib/index.ts")

    _write(
        Path("tsconfig.json"),
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}),
    )
    _write(target, "export function formatDate() { return 'target' }\n")
    _write(mirror, "export function formatDate() { return 'mirror' }\n")
    _write(barrel, "export { formatDate } from '@/lib/utils'\n")

    result = extract([target, mirror, barrel], cache_root=Path("."))

    node_ids = {node["id"] for node in result["nodes"]}
    owned_target = _make_id(_file_stem(mirror), "formatDate")
    symbol_reexports = [
        edge
        for edge in result["edges"]
        if edge["source"] == _file_node_id(barrel)
        and edge["relation"] == "re_exports"
        and edge["target"] != _file_node_id(target)
    ]

    assert [edge["target"] for edge in symbol_reexports] == [owned_target]
    assert owned_target in node_ids


def test_alias_import_does_not_remap_an_owned_symbol_id(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = Path("src/lib/utils.ts")
    absolute_prefix = _file_node_id(target.resolve())
    mirror = Path(f"{absolute_prefix}.ts")
    button = Path("src/components/Button.tsx")
    mirror_user = Path("src/components/Mirror.tsx")

    _write(
        Path("tsconfig.json"),
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}),
    )
    _write(target, "export function formatDate(d) { return d }\n")
    _write(mirror, "export function formatDate(d) { return 999 }\n")
    _write(
        button,
        "import { formatDate } from '@/lib/utils'\nexport const a = formatDate(1)\n",
    )
    _write(
        mirror_user,
        f"import {{ formatDate }} from '../../{mirror.stem}'\nexport const b = formatDate(2)\n",
    )

    result = extract(
        [target, mirror, button, mirror_user],
        cache_root=Path("."),
    )

    node_ids = {node["id"] for node in result["nodes"]}
    symbols = {
        node["source_file"]: node["id"]
        for node in result["nodes"]
        if node.get("label") == "formatDate()"
    }
    target_symbol = _make_id(_file_stem(target), "formatDate")
    mirror_symbol = _make_id(_file_stem(mirror), "formatDate")
    # as_posix, not str: source_file is canonical POSIX in extract() output
    # (#2625), while str(Path(...)) is the native spelling and so only matched
    # on POSIX hosts.
    assert symbols[target.as_posix()] == target_symbol
    assert symbols[mirror.as_posix()] == mirror_symbol

    imports = [
        edge
        for edge in result["edges"]
        if edge["relation"] == "imports" and edge["source_location"] == "L1"
    ]
    by_source: dict[str, list[str]] = {}
    for edge in imports:
        by_source.setdefault(edge["source_file"], []).append(edge["target"])
    assert by_source[button.as_posix()] == [target_symbol]
    assert by_source[mirror_user.as_posix()] == [mirror_symbol]
    assert all(edge["source"] in node_ids and edge["target"] in node_ids for edge in imports)


def test_alias_import_preserves_owned_same_line_symbol_edge(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = Path("src/lib/utils.ts")
    absolute_prefix = _file_node_id(target.resolve())
    mirror = Path(f"{absolute_prefix}.ts")
    importer = Path("src/components/Both.tsx")

    _write(
        Path("tsconfig.json"),
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}),
    )
    _write(target, "export function formatDate(d) { return d }\n")
    _write(mirror, "export function formatDate(d) { return 999 }\n")
    _write(
        importer,
        f"import {{ formatDate as a }} from '@/lib/utils'; "
        f"import {{ formatDate as b }} from '../../{mirror.stem}';\n"
        "export const value = a(1) + b(2)\n",
    )

    result = extract([target, mirror, importer], cache_root=Path("."))

    node_ids = {node["id"] for node in result["nodes"]}
    target_symbol = _make_id(_file_stem(target), "formatDate")
    mirror_symbol = _make_id(_file_stem(mirror), "formatDate")
    imports = [
        edge
        for edge in result["edges"]
        if edge["source"] == _file_node_id(importer)
        and edge["relation"] == "imports"
        and edge["source_location"] == "L1"
    ]

    assert sorted(edge["target"] for edge in imports) == sorted([target_symbol, mirror_symbol])
    assert all(edge["source"] in node_ids and edge["target"] in node_ids for edge in imports)


# --- #1983 (follow-up): alias re-exports THROUGH a barrel ---------------------
# The candidates rewrite learns old->canonical symbol forms only from symbols a
# file DEFINES. A barrel defines nothing, so a re-export/import that resolves to
# the barrel synthesizes an absolute-prefixed target no rewrite ever learns:
# the checkout path leaks into the id and the edge dangles.

def _barrel_fixture(tmp_path):
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}),
    )
    _write(tmp_path / "src/lib/utils.ts", "export function formatDate() { return 'ok' }\n")
    _write(tmp_path / "src/lib/index.ts", "export { formatDate } from '@/lib/utils'\n")


def test_alias_reexport_through_barrel_resolves_to_defining_symbol(tmp_path, monkeypatch):
    _barrel_fixture(tmp_path)
    _write(tmp_path / "src/barrel2.ts", "export { formatDate } from '@/lib'\n")

    monkeypatch.chdir(tmp_path)
    files = sorted(Path("src").rglob("*.ts"))
    result = extract(files, cache_root=Path("."))

    node_ids = {node["id"] for node in result["nodes"]}
    defining_symbol = _make_id(_file_stem(Path("src/lib/utils.ts")), "formatDate")
    barrel_reexports = [
        edge
        for edge in result["edges"]
        if edge["source"] == _file_node_id(Path("src/barrel2.ts"))
        and edge["relation"] == "re_exports"
        and edge["target"] != _file_node_id(Path("src/lib/index.ts"))
    ]

    assert [edge["target"] for edge in barrel_reexports] == [defining_symbol]
    assert all(edge["target"] in node_ids for edge in barrel_reexports)


def test_alias_reexport_two_hop_barrel_chain_resolves(tmp_path, monkeypatch):
    _barrel_fixture(tmp_path)
    _write(tmp_path / "src/barrel2.ts", "export { formatDate } from '@/lib'\n")
    _write(tmp_path / "src/barrel3.ts", "export { formatDate } from '@/barrel2'\n")

    monkeypatch.chdir(tmp_path)
    files = sorted(Path("src").rglob("*.ts"))
    result = extract(files, cache_root=Path("."))

    node_ids = {node["id"] for node in result["nodes"]}
    defining_symbol = _make_id(_file_stem(Path("src/lib/utils.ts")), "formatDate")
    barrel3_reexports = [
        edge
        for edge in result["edges"]
        if edge["source"] == _file_node_id(Path("src/barrel3.ts"))
        and edge["relation"] == "re_exports"
        and edge["target"] != _file_node_id(Path("src/barrel2.ts"))
    ]

    assert [edge["target"] for edge in barrel3_reexports] == [defining_symbol]
    assert all(edge["target"] in node_ids for edge in barrel3_reexports)


def test_no_symbol_edge_target_contains_checkout_prefix(tmp_path, monkeypatch):
    """No re_exports/imports target may embed the absolute checkout path —
    the core complaint of #1983, which barrels still triggered after the
    single-hop fix."""
    _barrel_fixture(tmp_path)
    _write(tmp_path / "src/barrel2.ts", "export { formatDate } from '@/lib'\n")
    _write(
        tmp_path / "src/consumer.ts",
        "import { formatDate } from '@/lib'\nexport function useIt() { return formatDate() }\n",
    )

    monkeypatch.chdir(tmp_path)
    files = sorted(Path("src").rglob("*.ts"))
    result = extract(files, cache_root=Path("."))

    abs_prefix = _make_id(str(Path("src").resolve().parent))
    offenders = [
        (edge["relation"], edge["target"])
        for edge in result["edges"]
        if edge.get("relation") in ("re_exports", "imports")
        and str(edge.get("target", "")).startswith(abs_prefix)
    ]
    assert offenders == [], f"checkout path leaked into edge targets: {offenders}"


def test_ambiguous_barrel_reexport_chain_does_not_guess(tmp_path, monkeypatch):
    """When a barrel re-exports the SAME local name from two different modules,
    the barrel-chain resolver must NOT collapse an importer's edge onto one of
    them by last-write-wins (#2034 follow-up). With the ambiguity guard the chain
    leaves the import unresolved at the barrel symbol (dangling, dropped at build)
    rather than fabricating a specific target; without it the chain repoints to
    whichever module was learned last."""
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}),
    )
    _write(tmp_path / "src/lib/a.ts", "export function dup() { return 'a' }\n")
    _write(tmp_path / "src/lib/b.ts", "export function dup() { return 'b' }\n")
    _write(tmp_path / "src/lib/index.ts",
           "export { dup } from '@/lib/a'\nexport { dup } from '@/lib/b'\n")
    _write(tmp_path / "src/consumer.ts",
           "import { dup } from '@/lib'\nexport function useIt() { return dup() }\n")

    monkeypatch.chdir(tmp_path)
    result = extract(sorted(Path("src").rglob("*.ts")), cache_root=Path("."))

    barrel_sym = _make_id(_file_stem(Path("src/lib/index.ts")), "dup")
    consumer = _file_node_id(Path("src/consumer.ts"))
    consumer_imports = [
        e for e in result["edges"]
        if e.get("source") == consumer and e.get("relation") == "imports"
    ]
    # The chain-produced import edge stays at the barrel symbol (unresolved) —
    # proof the chain refused to guess. Without the fix it would be repointed to
    # src_lib_a_dup / src_lib_b_dup (last-write-wins), so this edge would vanish.
    assert any(e.get("target") == barrel_sym for e in consumer_imports), (
        f"ambiguous barrel import was chain-resolved instead of left unresolved: "
        f"{[e.get('target') for e in consumer_imports]}"
    )
    # Both legitimate barrel re-exports still resolve to their own module.
    barrel = _file_node_id(Path("src/lib/index.ts"))
    reexport_targets = {
        e.get("target") for e in result["edges"]
        if e.get("source") == barrel and e.get("relation") == "re_exports"
    }
    assert _make_id(_file_stem(Path("src/lib/a.ts")), "dup") in reexport_targets
    assert _make_id(_file_stem(Path("src/lib/b.ts")), "dup") in reexport_targets


# --- #4486: a named import through a barrel ----------------------------------
# The structural extractor names the imported symbol on the barrel itself. The
# barrel defines nothing, so that edge dangled next to the one resolved to the
# defining symbol, and build minted it as a phantom external node.


def _deal_barrel_fixture(tmp_path: Path, barrel: str) -> None:
    _write(
        tmp_path / "src/lib/deal.ts",
        "export interface DealDto { id: string }\n"
        "export function makeDeal(id: string): DealDto { return { id } }\n",
    )
    _write(tmp_path / "src/lib/index.ts", barrel)


def _import_targets(result: dict, path: Path) -> list[str]:
    source = _file_node_id(path)
    return sorted(
        edge["target"] for edge in result["edges"]
        if edge["source"] == source and edge["relation"] == "imports"
    )


@pytest.mark.parametrize(
    "barrel",
    ["export * from './deal'\n", "export { makeDeal, type DealDto } from './deal'\n"],
    ids=["star", "named"],
)
def test_named_import_through_barrel_is_one_edge_to_the_definition(tmp_path, monkeypatch, barrel):
    _deal_barrel_fixture(tmp_path, barrel)
    _write(
        tmp_path / "src/route.ts",
        "import { makeDeal, type DealDto } from './lib/index'\n"
        "export function route(): DealDto { return makeDeal('1') }\n",
    )

    monkeypatch.chdir(tmp_path)
    result = extract(sorted(Path("src").rglob("*.ts")), cache_root=Path("."))

    deal = _file_stem(Path("src/lib/deal.ts"))
    assert _import_targets(result, Path("src/route.ts")) == sorted(
        [_make_id(deal, "DealDto"), _make_id(deal, "makeDeal")]
    )


def test_named_import_through_barrel_into_a_package_keeps_its_edge(tmp_path, monkeypatch):
    _deal_barrel_fixture(tmp_path, "export * from './deal'\nexport { eq } from 'drizzle-orm'\n")
    _write(
        tmp_path / "src/route.ts",
        "import { makeDeal, eq } from './lib/index'\n"
        "export function route() { eq(); return makeDeal('1') }\n",
    )

    monkeypatch.chdir(tmp_path)
    result = extract(sorted(Path("src").rglob("*.ts")), cache_root=Path("."))

    targets = _import_targets(result, Path("src/route.ts"))
    index = _file_stem(Path("src/lib/index.ts"))
    # `eq` resolves to nothing in the corpus, so its edge is the only trace of it.
    assert _make_id(index, "eq") in targets
    assert _make_id(index, "makeDeal") not in targets
    assert _make_id(_file_stem(Path("src/lib/deal.ts")), "makeDeal") in targets


# ── #3487: the exports-map condition must follow the importer ────────────────


def _write_workspace_package(root: Path, name: str, exports: dict | str) -> None:
    _write(
        root / "pnpm-workspace.yaml",
        "packages:\n  - 'apps/*'\n  - 'packages/*'\n",
    )
    _write(
        root / "packages/pkg-a/package.json",
        json.dumps({"name": name, "exports": exports}),
    )


def test_export_types_condition_never_beats_a_real_runtime_target(tmp_path: Path):
    """#3487 detail 1. `types` points into unbuilt `dist/`, so resolving to it
    produces an edge to a node that does not exist — and because that target is
    what got returned, the `default` source beside it was never tried."""
    _write_workspace_package(tmp_path, "@example/pkg-a", {
        "./browser": {
            "types": "./dist/browser.d.ts",
            "default": "./src/browser.ts",
        },
    })
    target = _write(
        tmp_path / "packages/pkg-a/src/browser.ts",
        'export const value = "ok"\n',
    )
    importer = _write(
        tmp_path / "apps/web/src/consumer.ts",
        "import { value } from '@example/pkg-a/browser'\nexport const v = value\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/src/browser.ts")


def test_export_types_loses_even_when_the_declaration_exists(tmp_path: Path):
    """The lock on the ordering itself: `types` is a declaration, so it must not
    win merely because `dist/` happens to be present in the corpus."""
    _write_workspace_package(tmp_path, "@example/pkg-a", {
        "./browser": {
            "types": "./dist/browser.d.ts",
            "default": "./src/browser.ts",
        },
    })
    declaration = _write(
        tmp_path / "packages/pkg-a/dist/browser.d.ts",
        "export declare const value: string\n",
    )
    target = _write(
        tmp_path / "packages/pkg-a/src/browser.ts",
        'export const value = "ok"\n',
    )
    importer = _write(
        tmp_path / "apps/web/src/consumer.ts",
        "import { value } from '@example/pkg-a/browser'\nexport const v = value\n",
    )

    result = _extract_for([declaration, target, importer], tmp_path)

    assert _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/src/browser.ts")
    assert not _has_edge(
        result, "apps/web/src/consumer.ts", "packages/pkg-a/dist/browser.d.ts"
    )


def test_export_react_native_condition_selected_for_native_importer(tmp_path: Path):
    """#3487 detail 2. `react-native` is a custom condition, so it applies to the
    importer that opts into it rather than to the package as a whole."""
    _write_workspace_package(tmp_path, "@example/pkg-a", {
        "./Icon": {
            "types": "./dist/Icon.d.ts",
            "react-native": "./src/Icon.native.tsx",
            "default": "./src/Icon.web.tsx",
        },
    })
    native_target = _write(
        tmp_path / "packages/pkg-a/src/Icon.native.tsx",
        "export function Icon() { return null }\n",
    )
    web_target = _write(
        tmp_path / "packages/pkg-a/src/Icon.web.tsx",
        "export function Icon() { return null }\n",
    )
    importer = _write(
        tmp_path / "apps/mobile/src/App.tsx",
        "import { Icon } from '@example/pkg-a/Icon'\nexport const a = Icon\n",
    )

    result = _extract_for([native_target, web_target, importer], tmp_path)

    assert _has_edge(
        result, "apps/mobile/src/App.tsx", "packages/pkg-a/src/Icon.native.tsx"
    )
    assert not _has_edge(
        result, "apps/mobile/src/App.tsx", "packages/pkg-a/src/Icon.web.tsx"
    )


def test_export_react_native_condition_ignored_for_web_importer(tmp_path: Path):
    """The other half of detail 2: a web importer resolves through `default`, or
    the native file is attributed to code that never imports it."""
    _write_workspace_package(tmp_path, "@example/pkg-a", {
        "./Icon": {
            "react-native": "./src/Icon.native.tsx",
            "default": "./src/Icon.web.tsx",
        },
    })
    native_target = _write(
        tmp_path / "packages/pkg-a/src/Icon.native.tsx",
        "export function Icon() { return null }\n",
    )
    web_target = _write(
        tmp_path / "packages/pkg-a/src/Icon.web.tsx",
        "export function Icon() { return null }\n",
    )
    importer = _write(
        tmp_path / "apps/web/src/Page.tsx",
        "import { Icon } from '@example/pkg-a/Icon'\nexport const a = Icon\n",
    )

    result = _extract_for([native_target, web_target, importer], tmp_path)

    assert _has_edge(
        result, "apps/web/src/Page.tsx", "packages/pkg-a/src/Icon.web.tsx"
    )
    assert not _has_edge(
        result, "apps/web/src/Page.tsx", "packages/pkg-a/src/Icon.native.tsx"
    )


def test_export_wildcard_target_absent_falls_through_to_platform_sibling(tmp_path: Path):
    """#3487 detail 3. `./src/controls/*.tsx` names `BottomNav.tsx`, which does
    not exist — a bundler reaches `BottomNav.web.tsx` through its platform list,
    and the import must not be dropped for naming a file that was never there."""
    _write_workspace_package(tmp_path, "@example/pkg-a", {
        "./controls/*": {"default": "./src/controls/*.tsx"},
    })
    target = _write(
        tmp_path / "packages/pkg-a/src/controls/BottomNav.web.tsx",
        "export function BottomNav() { return null }\n",
    )
    other = _write(
        tmp_path / "packages/pkg-a/src/controls/BottomNav.native.tsx",
        "export function BottomNav() { return null }\n",
    )
    importer = _write(
        tmp_path / "apps/web/src/consumer.tsx",
        "import { BottomNav } from '@example/pkg-a/controls/BottomNav'\n"
        "export const b = BottomNav\n",
    )

    result = _extract_for([target, other, importer], tmp_path)

    assert _has_edge(
        result,
        "apps/web/src/consumer.tsx",
        "packages/pkg-a/src/controls/BottomNav.web.tsx",
    )


def test_export_rejected_target_still_falls_back_to_the_bare_path(tmp_path: Path):
    """A rejected (escaping) target must not consume the import: resolution
    still reaches the bare-path fallback, which is a real file here."""
    _write_workspace_package(tmp_path, "@example/pkg-a", {
        "./widget": "../../../../secret.ts",
    })
    outside = _write(tmp_path / "secret.ts", "export const leak = 1\n")
    target = _write(
        tmp_path / "packages/pkg-a/widget.ts",
        'export const value = "ok"\n',
    )
    importer = _write(
        tmp_path / "apps/web/src/consumer.ts",
        "import { value } from '@example/pkg-a/widget'\nexport const v = value\n",
    )

    result = _extract_for([outside, target, importer], tmp_path)

    assert _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/widget.ts")
    assert not _has_edge(result, "apps/web/src/consumer.ts", "secret.ts")


def test_export_bare_root_types_condition_falls_through_to_default(tmp_path: Path):
    """The bare-root form carries the same defect: `import { x } from
    '@scope/pkg'` resolved to the `types` target and stopped there."""
    _write(tmp_path / "pnpm-workspace.yaml", "packages:\n  - 'apps/*'\n  - 'packages/*'\n")
    _write(
        tmp_path / "packages/pkg-a/package.json",
        json.dumps({
            "name": "@example/pkg-a",
            "exports": {
                ".": {
                    "types": "./dist/index.d.ts",
                    "default": "./src/index.ts",
                },
            },
        }),
    )
    target = _write(
        tmp_path / "packages/pkg-a/src/index.ts",
        'export const value = "ok"\n',
    )
    importer = _write(
        tmp_path / "apps/web/src/consumer.ts",
        "import { value } from '@example/pkg-a'\nexport const v = value\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/src/index.ts")


def test_ts_paths_alias_behind_solution_file_references_resolves(tmp_path: Path):
    """Vite / `tsc -b` layout: the root tsconfig.json is a solution file
    (`files: []` + `references`) with no `paths` of its own; the alias lives in
    the referenced project config. The loader followed `extends` but not
    `references`, so it found the solution file, saw no paths, and every alias
    import silently got no edge (#3745). Following references resolves it."""
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({"files": [], "references": [{"path": "./tsconfig.app.json"}]}),
    )
    _write(
        tmp_path / "tsconfig.app.json",
        json.dumps({"compilerOptions": {"paths": {"@app/*": ["./src/*"]}}, "include": ["src"]}),
    )
    target = _write(tmp_path / "src/b.ts", "export const b = 1\n")
    importer = _write(
        tmp_path / "src/a.ts",
        "import { b } from '@app/b'\nexport const a = b + 1\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "src/a.ts", "src/b.ts")


def test_ts_paths_alias_behind_directory_reference_resolves(tmp_path: Path):
    """A `references` entry may name a directory rather than a config file
    (`{path: "./packages/app"}`), which `tsc -b` resolves to that directory's
    tsconfig.json. The alias declared there must still be reached (#3745)."""
    _write(
        tmp_path / "tsconfig.json",
        json.dumps({"files": [], "references": [{"path": "./packages/app"}]}),
    )
    _write(
        tmp_path / "packages/app/tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@lib/*": ["../../src/*"]}}}),
    )
    target = _write(tmp_path / "src/b.ts", "export const b = 1\n")
    importer = _write(
        tmp_path / "src/a.ts",
        "import { b } from '@lib/b'\nexport const a = b + 1\n",
    )

    result = _extract_for([target, importer], tmp_path)

    assert _has_edge(result, "src/a.ts", "src/b.ts")


def test_workspace_main_dist_target_falls_through_to_src_index_when_built(tmp_path: Path):
    """#3834: A workspace package declaring "main": "./dist/index.js" without exports
    resolves to built dist/index.js if it exists on disk. Because dist/ is outside the
    corpus (build output / ignored), the target node is absent and the edge dropped.
    Resolution must fall through to the source entry point (src/index.ts)."""
    _write(tmp_path / "pnpm-workspace.yaml", "packages:\n  - 'apps/*'\n  - 'packages/*'\n")
    _write(
        tmp_path / "packages/pkg-a/package.json",
        json.dumps({
            "name": "@example/pkg-a",
            "main": "./dist/index.js",
            "types": "./dist/index.d.ts",
        }),
    )
    # Simulate a built package: both dist/ and src/ exist on disk
    _write(
        tmp_path / "packages/pkg-a/dist/index.js",
        'export const value = "from-dist";\n',
    )
    _write(
        tmp_path / "packages/pkg-a/dist/index.d.ts",
        'export declare const value: string;\n',
    )
    source_target = _write(
        tmp_path / "packages/pkg-a/src/index.ts",
        'export const value = "ok";\n',
    )
    importer = _write(
        tmp_path / "apps/web/src/consumer.ts",
        "import { value } from '@example/pkg-a'\nexport const v = value\n",
    )

    result = _extract_for([source_target, importer], tmp_path)

    assert _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/src/index.ts")
    assert not _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/dist/index.js")


def test_workspace_main_dist_target_used_when_no_source_entry_exists(tmp_path: Path):
    """When no source entry point exists, the build artifact candidate remains the fallback."""
    _write(tmp_path / "pnpm-workspace.yaml", "packages:\n  - 'apps/*'\n  - 'packages/*'\n")
    _write(
        tmp_path / "packages/pkg-a/package.json",
        json.dumps({
            "name": "@example/pkg-a",
            "main": "./dist/index.js",
        }),
    )
    dist_target = _write(
        tmp_path / "packages/pkg-a/dist/index.js",
        'export const value = "from-dist";\n',
    )
    importer = _write(
        tmp_path / "apps/web/src/consumer.ts",
        "import { value } from '@example/pkg-a'\nexport const v = value\n",
    )

    result = _extract_for([dist_target, importer], tmp_path)

    assert _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/dist/index.js")


# --- #4485: the same fallback when `exports` names only dist/ -----------------


def _dist_only_exports_package(root: Path, *, built: bool) -> Path:
    _write(root / "pnpm-workspace.yaml", "packages:\n  - 'apps/*'\n  - 'packages/*'\n")
    _write(
        root / "packages/pkg-a/package.json",
        json.dumps({
            "name": "@example/pkg-a",
            "type": "module",
            "main": "dist/index.js",
            "exports": {
                ".": {"import": "./dist/index.js", "types": "./dist/index.d.ts"},
                "./sub": {"import": "./dist/sub.js"},
            },
        }),
    )
    if built:
        _write(root / "packages/pkg-a/dist/index.js", "export const value = 'dist';\n")
        _write(root / "packages/pkg-a/dist/sub.js", "export const sub = 'dist';\n")
    _write(root / "packages/pkg-a/src/sub.ts", "export const sub = 'ok';\n")
    return _write(root / "packages/pkg-a/src/index.ts", "export const value = 'ok';\n")


@pytest.mark.parametrize("built", [True, False], ids=["built", "clean-clone"])
def test_workspace_exports_into_dist_fall_through_to_src(tmp_path: Path, built: bool):
    source_target = _dist_only_exports_package(tmp_path, built=built)
    importer = _write(
        tmp_path / "apps/web/src/consumer.ts",
        "import { value } from '@example/pkg-a'\n"
        "import { sub } from '@example/pkg-a/sub'\n"
        "export const v = value + sub\n",
    )

    result = _extract_for(
        [source_target, tmp_path / "packages/pkg-a/src/sub.ts", importer], tmp_path
    )

    assert _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/src/index.ts")
    assert _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/src/sub.ts")
    assert not _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/dist/index.js")


def test_workspace_exports_into_dist_used_when_no_source_exists(tmp_path: Path):
    _write(tmp_path / "pnpm-workspace.yaml", "packages:\n  - 'apps/*'\n  - 'packages/*'\n")
    _write(
        tmp_path / "packages/pkg-a/package.json",
        json.dumps({"name": "@example/pkg-a", "exports": {".": {"import": "./dist/index.js"}}}),
    )
    dist_target = _write(tmp_path / "packages/pkg-a/dist/index.js", "export const value = 1;\n")
    importer = _write(
        tmp_path / "apps/web/src/consumer.ts",
        "import { value } from '@example/pkg-a'\nexport const v = value\n",
    )

    result = _extract_for([dist_target, importer], tmp_path)

    assert _has_edge(result, "apps/web/src/consumer.ts", "packages/pkg-a/dist/index.js")


# --- #5956: exports into a dot-prefixed build dir, and dist/src/ subpaths ----

_JS_V = "export const v = 1;\n"

# (id, manifest, built files, source files, import spec, expected target)
_DOT_BUILD_CASES = [
    ("issue_dot_build_root",
     {"main": ".build/src/index.js", "types": ".build/src/index.d.ts",
      "exports": {".": {"types": "./.build/src/index.d.ts",
                        "import": "./.build/src/index.js"}}},
     {".build/src/index.js": _JS_V,
      ".build/src/index.d.ts": "export declare const v: number;\n"},
     {"src/index.ts": _JS_V}, "@scope/lib-a", "src/index.ts"),
    ("dot_dist_root",
     {"exports": {".": {"import": "./.dist/index.js"}}},
     {".dist/index.js": _JS_V}, {"src/index.ts": _JS_V}, "@scope/lib-a", "src/index.ts"),
    ("dot_out_root",
     {"exports": {".": {"import": "./.out/index.js"}}},
     {".out/index.js": _JS_V}, {"src/index.ts": _JS_V}, "@scope/lib-a", "src/index.ts"),
    ("dot_build_main_only",
     {"main": ".build/src/index.js"},
     {".build/src/index.js": _JS_V}, {"src/index.ts": _JS_V}, "@scope/lib-a", "src/index.ts"),
    ("dot_build_subpath_flat",
     {"exports": {"./sub": {"import": "./.build/sub.js"}}},
     {".build/sub.js": _JS_V}, {"src/sub.ts": _JS_V}, "@scope/lib-a/sub", "src/sub.ts"),
    ("dot_build_subpath_nested_src",
     {"exports": {"./sub": {"import": "./.build/src/sub.js"}}},
     {".build/src/sub.js": _JS_V}, {"src/sub.ts": _JS_V}, "@scope/lib-a/sub", "src/sub.ts"),
    ("dist_subpath_nested_src",
     {"exports": {"./sub": {"import": "./dist/src/sub.js"}}},
     {"dist/src/sub.js": _JS_V}, {"src/sub.ts": _JS_V}, "@scope/lib-a/sub", "src/sub.ts"),
    # Guards that already pass and must keep passing.
    ("guard_dot_build_only_no_source",
     {"exports": {".": {"import": "./.build/index.js"}}},
     {}, {".build/index.js": _JS_V}, "@scope/lib-a", ".build/index.js"),
    ("guard_tracked_dot_dir_is_source",
     {"exports": {".": {"import": "./.generated/index.ts"}}},
     {}, {".generated/index.ts": _JS_V, "src/index.ts": _JS_V},
     "@scope/lib-a", ".generated/index.ts"),
    ("guard_plain_dist_root",
     {"exports": {".": {"import": "./dist/index.js"}}},
     {"dist/index.js": _JS_V}, {"src/index.ts": _JS_V}, "@scope/lib-a", "src/index.ts"),
]


@pytest.mark.parametrize(
    "manifest,built,src,spec,expected",
    [case[1:] for case in _DOT_BUILD_CASES],
    ids=[case[0] for case in _DOT_BUILD_CASES],
)
def test_workspace_exports_into_build_output_resolve_to_source(
    tmp_path: Path, manifest: dict, built: dict, src: dict, spec: str, expected: str
):
    _write(tmp_path / "pnpm-workspace.yaml", "packages:\n  - 'apps/*'\n  - 'packages/*'\n")
    _write(tmp_path / ".gitignore", ".build\n.dist\n.out\ndist\n")
    pkg = tmp_path / "packages/lib-a"
    _write(pkg / "package.json", json.dumps({"name": "@scope/lib-a", **manifest}))
    for rel, text in built.items():
        _write(pkg / rel, text)
    sources = [_write(pkg / rel, text) for rel, text in src.items()]
    importer = _write(
        tmp_path / "apps/app/src/consumer.ts",
        f"import {{ v }} from '{spec}'\nexport const w = v\n",
    )

    result = _extract_for(sources + [importer], tmp_path)

    assert _has_edge(result, "apps/app/src/consumer.ts", f"packages/lib-a/{expected}")
