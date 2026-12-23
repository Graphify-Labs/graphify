"""Keep TypeScript factory calls on the definitions whose bodies make them."""

from pathlib import Path

import pytest

from graphify.extract import extract


@pytest.mark.parametrize("suffix", [".ts", ".tsx"])
def test_returned_factory_methods_own_their_calls(tmp_path: Path, suffix: str):
    factory = tmp_path / f"factory{suffix}"
    factory.write_text(
        "import { load as importedLoad } from './store';\n"
        "function persist() {}\n"
        "function initialize() {}\n"
        "export function make() {\n"
        "  initialize();\n"
        "  const helper = () => persist();\n"
        "  const saveImpl = function () { helper(); };\n"
        "  return {\n"
        "    save: () => saveImpl(),\n"
        "    read() { return importedLoad(); },\n"
        "    reset: function () { helper(); },\n"
        "  };\n"
        "}\n",
        encoding="utf-8",
    )
    store = tmp_path / "store.ts"
    store.write_text("export function load() { return 1; }\n", encoding="utf-8")

    result = extract([factory, store], root=tmp_path, cache_root=tmp_path / "cache")
    nodes = {node["id"]: node for node in result["nodes"]}
    owned_members = set()
    for edge in result["edges"]:
        if edge["relation"] not in {"contains", "method"}:
            continue
        if nodes[edge["source"]]["label"] != "make()":
            continue
        member = nodes[edge["target"]]
        assert member["source_file"] == factory.name
        assert edge["source_location"] == member["source_location"]
        owned_members.add((edge["relation"], member["label"], member["source_location"]))
    assert owned_members == {
        ("contains", "helper()", "L6"),
        ("contains", "saveImpl()", "L7"),
        ("method", ".save()", "L9"),
        ("method", ".read()", "L10"),
        ("method", ".reset()", "L11"),
    }
    assert {
        (nodes[edge["source"]]["label"], nodes[edge["target"]]["label"])
        for edge in result["edges"]
        if edge["relation"] == "calls"
    } == {
        ("make()", "initialize()"),
        ("helper()", "persist()"),
        ("saveImpl()", "helper()"),
        (".save()", "saveImpl()"),
        (".read()", "load()"),
        (".reset()", "helper()"),
    }


def test_factory_method_ids_and_local_bindings_follow_their_owners(tmp_path: Path):
    path = tmp_path / "factory.ts"
    path.write_text(
        "function one() { return 1; }\n"
        "function two() { return 2; }\n"
        "const first = () => {\n"
        "  const helper = () => one();\n"
        "  return { save: () => helper(), masked(helper: () => number) { return helper(); } };\n"
        "};\n"
        "const second = () => {\n"
        "  const helper = () => two();\n"
        "  return { save: () => helper(), masked: (callback: () => number) => {\n"
        "    const helper = callback;\n"
        "    return helper();\n"
        "  } };\n"
        "};\n"
        "const concise = () => ({ save: () => one(), read() { return two(); } });\n"
        "declare const helper: () => number;\n"
        "function unrelated() { return helper(); }\n",
        encoding="utf-8",
    )

    result = extract([path], root=tmp_path, cache_root=tmp_path / "cache")
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    owners = {
        edge["target"]: labels[edge["source"]]
        for edge in result["edges"]
        if edge["relation"] in {"contains", "method"}
        and labels[edge["source"]] in {"first()", "second()", "concise()"}
    }
    assert sorted((owner, labels[node]) for node, owner in owners.items()) == [
        ("concise()", ".read()"),
        ("concise()", ".save()"),
        ("first()", ".masked()"),
        ("first()", ".save()"),
        ("first()", "helper()"),
        ("second()", ".masked()"),
        ("second()", ".save()"),
        ("second()", "helper()"),
    ]
    assert {
        (
            (owners.get(edge["source"]), labels[edge["source"]]),
            (owners.get(edge["target"]), labels[edge["target"]]),
        )
        for edge in result["edges"]
        if edge["relation"] == "calls"
    } == {
        (("first()", ".save()"), ("first()", "helper()")),
        (("first()", "helper()"), (None, "one()")),
        (("second()", ".save()"), ("second()", "helper()")),
        (("second()", "helper()"), (None, "two()")),
        (("concise()", ".save()"), (None, "one()")),
        (("concise()", ".read()"), (None, "two()")),
    }


def test_returned_arrows_keep_the_factory_receiver(tmp_path: Path):
    path = tmp_path / "factory.ts"
    path.write_text(
        "function make(this: { save(): number }) {\n"
        "  return {\n"
        "    save() { return 1; },\n"
        "    method() { return this.save(); },\n"
        "    arrow: () => this.save(),\n"
        "  };\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([path], root=tmp_path, cache_root=tmp_path / "cache")
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    assert {
        (labels[edge["source"]], labels[edge["target"]])
        for edge in result["edges"]
        if edge["relation"] == "calls"
    } == {(".method()", ".save()")}


@pytest.mark.parametrize("incremental", [False, True])
def test_scoped_const_call_uses_imported_function(tmp_path: Path, incremental: bool):
    sources = {
        "target.ts": "export function save() {}\n",
        "barrel.ts": "export { save as store } from './target';\n",
        "factory.ts": (
            "import { store as save } from './barrel';\n"
            "export function factory() {\n"
            "  const scope = () => { const alias = save; return alias(); };\n"
            "  const control = () => save();\n"
            "  return { scope, control, write() {\n"
            "    if (true) {\n"
            "      const writeSnapshot = save;\n"
            "      return Promise.resolve().then(() => writeSnapshot());\n"
            "    }\n"
            "  } };\n"
            "}\n"
            "export function sibling() { return alias(); }\n"
            "export function legacy() { const ordinaryAlias = save; return ordinaryAlias(); }\n"
        ),
    }
    paths = []
    for name, source in sources.items():
        path = tmp_path / name
        path.write_text(source, encoding="utf-8")
        paths.append(path)
    options = {"root": tmp_path, "cache_root": tmp_path / "cache", "parallel": False}
    if incremental:
        baseline = extract(paths[:-1], **options)
        result = extract(paths[-1:], resolution_context_nodes=baseline["nodes"],
                         resolution_context_edges=baseline["edges"], **options)
        result["nodes"].extend(baseline["nodes"])
    else:
        result = extract(paths, **options)
    nodes = {node["id"]: node for node in result["nodes"]}
    assert {
        (nodes[edge["source"]]["label"], nodes[edge["target"]]["source_file"],
         nodes[edge["target"]]["label"], edge["source_file"], edge["source_location"],
         edge["confidence"])
        for edge in result["edges"] if edge["relation"] == "calls"
    } == {
        ("scope()", "target.ts", "save()", "factory.ts", "L3", "EXTRACTED"),
        ("control()", "target.ts", "save()", "factory.ts", "L4", "EXTRACTED"),
        (".write()", "target.ts", "save()", "factory.ts", "L8", "EXTRACTED"),
        ("legacy()", "target.ts", "save()", "factory.ts", "L13", "EXTRACTED"),
    }


@pytest.mark.parametrize("body", [
    "return alias(); const alias = save;",
    "let alias = save; return alias();",
    "const alias = save; alias = callback; return alias();",
    "const alias = save; ({alias} = input); return alias();",
    "const alias = save; for (alias of input) {} return alias();",
    "const alias = save; const alias = callback; return alias();",
    "const save = callback; const alias = save; return alias();",
    "enum save { member } const alias = save; return alias();",
    "const alias = choose ? save : callback; return alias();",
    "const alias = save.bind(null); return alias();",
    "{ const alias = save; } { const alias = callback; return alias(); }",
    "const alias = save; return ((alias) => alias())(callback);",
])
def test_scoped_const_does_not_guess_at_local_bindings(tmp_path: Path, body: str):
    caller = tmp_path / "factory.ts"
    caller.write_text(
        "import { save } from './target';\n"
        "function alias() {}\n"
        "export function factory(callback: () => void, choose: boolean, input: any) {\n"
        f"  const scope = () => {{ {body} }};\n"
        "  const control = () => alias();\n"
        "  return {scope, control};\n"
        "}\n",
        encoding="utf-8",
    )
    target = tmp_path / "target.ts"
    target.write_text("export function save() {}\n", encoding="utf-8")
    result = extract([caller, target], root=tmp_path, cache_root=tmp_path / "cache", parallel=False)
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    assert {(labels[edge["source"]], labels[edge["target"]])
            for edge in result["edges"] if edge["relation"] == "calls"} == {("control()", "alias()")}


@pytest.mark.parametrize(("import_stmt", "barrel", "target"), [
    ("import type { save }", "export * from './target';", "export function save() {}"),
    ("import { type save }", "export * from './target';", "export function save() {}"),
    ("import { save }", "export { type save } from './target';", "export function save() {}"),
    ("import { save }", "export type * from './target';", "export function save() {}"),
    ("import { save }", "export * from './target';", "export const save = { active: true };"),
    ("import { save }", "export * from './target';", "function save() {}"),
    ("import { save }", "export * from './target'; export * from './other';", "export function save() {}"),
])
def test_scoped_const_requires_one_exported_callable(tmp_path: Path, import_stmt: str, barrel: str, target: str):
    sources = {
        "target.ts": target,
        "other.ts": "export function save() {}\n",
        "barrel.ts": barrel,
        "factory.ts": (
            f"{import_stmt} from './barrel';\n"
            "export function factory() {\n"
            "  const scope = () => { const alias = save; return alias(); };\n"
            "  return { scope };\n"
            "}\n"
        ),
    }
    paths = []
    for name, source in sources.items():
        path = tmp_path / name
        path.write_text(source, encoding="utf-8")
        paths.append(path)
    result = extract(paths, root=tmp_path, cache_root=tmp_path / "cache", parallel=False)
    assert not [edge for edge in result["edges"] if edge["relation"] == "calls"]


@pytest.mark.parametrize("incremental", [False, True])
@pytest.mark.parametrize(("target", "expected_location"), [
    ("import { save as remote } from './other';\n"
     "export function save() {}\n"
     "function unrelated() { const save = remote; }\n", "L2"),
    ("export function save() {}\nexport type save = string;\n", "L1"),
    ("import type { save } from './other';\nexport { save };\n", None),
])
def test_scoped_const_uses_runtime_module_bindings(tmp_path: Path, incremental: bool,
                                                   target: str, expected_location: str | None):
    sources = {
        "other.ts": "export function save() {}\n",
        "target.ts": target,
        "factory.ts": (
            "import { save } from './target';\n"
            "export function factory() {\n"
            "  const prepare = () => { const persist = save; return persist(); };\n"
            "  return { prepare };\n"
            "}\n"
        ),
    }
    paths = []
    for name, source in sources.items():
        path = tmp_path / name
        path.write_text(source, encoding="utf-8")
        paths.append(path)
    options = {"root": tmp_path, "cache_root": tmp_path / "cache", "parallel": False}
    if incremental:
        baseline = extract(paths[:-1], **options)
        result = extract(paths[-1:], resolution_context_nodes=baseline["nodes"],
                         resolution_context_edges=baseline["edges"], **options)
        result["nodes"].extend(baseline["nodes"])
    else:
        result = extract(paths, **options)
    nodes = {node["id"]: node for node in result["nodes"]}
    calls = {
        (nodes[edge["target"]]["source_file"], nodes[edge["target"]]["source_location"],
         edge["source_location"])
        for edge in result["edges"]
        if edge["relation"] == "calls" and nodes[edge["source"]]["label"] == "prepare()"
    }
    assert calls == ({("target.ts", expected_location, "L3")} if expected_location else set())
