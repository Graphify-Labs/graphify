"""Calls on explicitly typed TypeScript object properties."""

import json

import pytest

import graphify.__main__ as mainmod
from graphify.extract import extract
from graphify.watch import _rebuild_code


def _calls(tmp_path, source, *, incremental=False, extra_sources=None, confidence=None):
    sources = {
        "ports.ts": (
            "export type Port = Readonly<{ inspect(): number; redeem(): number }>;\n"
            "export interface OtherPort { inspect(): number }\n"
        ),
        "other.ts": "export interface Port { inspect(): number }\n",
        **(extra_sources or {}),
        "caller.ts": source,
    }
    paths = [tmp_path / name for name in sources]
    for path in paths:
        path.write_text(sources[path.name], encoding="utf-8")
    cache = tmp_path / "cache"
    if incremental:
        baseline = extract(paths[:-1], root=tmp_path, cache_root=cache, parallel=False)
        result = extract(
            paths[-1:], root=tmp_path, cache_root=cache, parallel=False,
            resolution_context_nodes=baseline["nodes"], resolution_context_edges=baseline["edges"],
        )
        nodes = {node["id"]: node for node in baseline["nodes"] + result["nodes"]}
        ownership_edges = baseline["edges"] + result["edges"]
    else:
        result = extract(paths, root=tmp_path, cache_root=cache, parallel=False)
        nodes = {node["id"]: node for node in result["nodes"]}
        ownership_edges = result["edges"]
    owners = {edge["target"]: nodes[edge["source"]]["label"]
              for edge in ownership_edges if edge["relation"] == "method"}
    calls = [edge for edge in result["edges"] if edge["relation"] == "calls"]
    if confidence is not None:
        assert all(edge["confidence"] == confidence for edge in calls)
    return {
        (nodes[edge["source"]]["label"], nodes[edge["target"]]["source_file"],
         owners.get(edge["target"]), nodes[edge["target"]]["label"], edge["source_location"])
        for edge in calls
    }


@pytest.mark.parametrize("annotation", ["{ authority: Port }", "Readonly<{ authority: Port }>", "Ports"])
@pytest.mark.parametrize("incremental", [False, True])
def test_property_alias_resolves_calls_in_callback(tmp_path, annotation, incremental):
    calls = _calls(tmp_path, f"""\
import type {{ Port }} from './ports';
type Ports = Readonly<{{ authority: Port }}>;
export const acquire = (ports: {annotation}) => {{
  const label = 'acquirer', authority = ports.authority;
  const run = trace(function* () {{
    yield* effect(() => authority.inspect());
    yield* effect(() => authority.redeem());
  }});
  return {{ label, run }};
}};
""", incremental=incremental)
    assert calls == {
        ("acquire()", "ports.ts", "Port", ".inspect()", "L6"),
        ("acquire()", "ports.ts", "Port", ".redeem()", "L7"),
    }


def test_property_alias_uses_lexical_bindings_at_declaration_and_call(tmp_path):
    calls = _calls(tmp_path, """\
import type { Port, OtherPort } from './ports';
function first(ports: { authority: Port }) {
  const authority = ports.authority;
  function shadowed(authority) { authority.inspect(); }
  {
    const authority = {};
    authority.inspect();
  }
  function inner(ports: { authority: OtherPort }) {
    const authority = ports.authority;
    authority.inspect();
  }
  authority.inspect();
}
function second(ports) {
  const authority = ports.authority;
  authority.inspect();
}
function shadowedSource(ports: { authority: Port }) {
  {
    const ports = { authority: {} };
    const authority = ports.authority;
    authority.inspect();
  }
}
""")
    assert calls == {
        ("inner()", "ports.ts", "OtherPort", ".inspect()", "L11"),
        ("first()", "ports.ts", "Port", ".inspect()", "L13"),
    }


def test_property_alias_takes_precedence_over_file_wide_receiver_type(tmp_path):
    calls = _calls(tmp_path, """\
import type { OtherPort } from './ports';
type LocalPort = { inspect(): number };
function direct(authority: OtherPort) { return authority.inspect(); }
function acquire(ports: { authority: LocalPort }) {
  const authority = ports.authority;
  return authority.inspect();
}
""")
    assert calls == {
        ("direct()", "ports.ts", "OtherPort", ".inspect()", "L3"),
        ("acquire()", "caller.ts", "LocalPort", ".inspect()", "L6"),
    }


def test_unsupported_shapes_do_not_guess_from_property_or_method_name(tmp_path):
    calls = _calls(tmp_path, """\
import type { OtherPort } from './ports';
function noImport(ports: { authority: Port }) {
  const authority = ports.authority;
  authority.inspect();
}
function typeParameter<OtherPort>(ports: { authority: OtherPort }) {
  const authority = ports.authority;
  authority.inspect();
}
function shadowedReadonly<Readonly>(ports: Readonly<{ authority: OtherPort }>) {
  const authority = ports.authority;
  authority.inspect();
}
function mutable(ports: { authority: OtherPort }) {
  let authority = ports.authority;
  authority.inspect();
}
function missingMember(ports: { authority: OtherPort }) {
  const authority = ports.authority;
  authority._inspect();
}
function beforeDeclaration(ports: { authority: OtherPort }) {
  authority.inspect();
  const authority = ports.authority;
}
""")
    assert calls == set()


@pytest.mark.parametrize("annotation", [
    "{ authority: Port; fallback?: OtherPort }",
    "Readonly<{ authority: Port; fallback?: OtherPort }>",
    "Ports",
    "PortInterface",
])
def test_direct_property_call_resolves_exact_member_in_callback(tmp_path, annotation):
    calls = _calls(tmp_path, f"""\
import type {{ Port, OtherPort }} from './ports';
type Ports = Readonly<{{ authority: Port; fallback?: OtherPort }}>;
interface PortInterface {{ authority: Port; fallback?: OtherPort }}
export const resolve = (ports: {annotation}) => [
  () => ports.authority.inspect(),
  () => ports.fallback!.inspect(),
];
function nested(ports: {{ root: Ports }}) {{ ports.root.authority.inspect(); }}
""", confidence="INFERRED")
    assert calls == {
        ("resolve()", "ports.ts", "Port", ".inspect()", "L5"),
        ("resolve()", "ports.ts", "OtherPort", ".inspect()", "L6"),
        ("nested()", "ports.ts", "Port", ".inspect()", "L8"),
    }


@pytest.mark.parametrize("incremental", [False, True])
def test_direct_property_call_resolves_imported_pick_and_barrel(tmp_path, incremental):
    calls = _calls(tmp_path, """\
import type { Dependencies } from './dependencies.js';
import type { Port } from './other.js';
export function routes(deps: Pick<Dependencies, 'arrival' | 'ready'>, decoy: Port) {
  return () => deps.arrival!.inspect();
}
""", incremental=incremental, confidence="INFERRED", extra_sources={
        "api.ts": "export * from './ports.js';\n",
        "dependencies.ts": (
            "import type { Port } from './api.js';\n"
            "export type Dependencies = Readonly<{ ready: boolean; arrival?: Port }>;\n"
        ),
    })
    assert calls == {("routes()", "ports.ts", "Port", ".inspect()", "L4")}


@pytest.mark.parametrize("incremental", [False, True])
def test_optional_property_calls_resolve_imported_dependencies_in_callbacks(tmp_path, incremental):
    calls = _calls(tmp_path, """\
import type { Dependencies } from './dependencies.js';
export const makeRoutes = (deps: Pick<Dependencies, 'service' | 'config'>) => ({
  service: async () => deps.service?.get(),
  store: async () => deps.config?.store.get(),
});
""", incremental=incremental, confidence="INFERRED", extra_sources={
        "service.ts": "export interface Service { get(): number }\n",
        "store.ts": "export interface Store { get(): number }\n",
        "dependencies.ts": (
            "import type { Service } from './service.js';\n"
            "import type { Store } from './store.js';\n"
            "export type Dependencies = Readonly<{\n"
            "  service?: Service;\n"
            "  config?: Readonly<{ store: Store }>;\n"
            "}>;\n"
        ),
    })
    assert calls == {
        (".service()", "service.ts", "Service", ".get()", "L3"),
        (".store()", "store.ts", "Store", ".get()", "L4"),
    }


def test_optional_property_calls_require_a_guard_for_each_optional_hop(tmp_path):
    calls = _calls(tmp_path, """\
import type { Port, OtherPort } from './ports';
type Ports = Readonly<{
  direct?: Port;
  config?: Readonly<{ nested?: OtherPort }>;
  ambiguous?: Port | OtherPort;
  unknown?: unknown;
}>;
export function unguarded(ports: Ports) {
  ports.direct.inspect?.();
  ports.config?.nested.inspect();
  ports.config.nested?.inspect();
  (ports.config?.nested).inspect();
  ports.ambiguous?.inspect();
  ports.unknown?.inspect();
}
export const guarded = (ports: Ports) => ports.config?.nested?.inspect();
export const asserted = (ports: Ports) => ports.config?.nested!.inspect();
""", confidence="INFERRED")
    assert calls == {
        ("guarded()", "ports.ts", "OtherPort", ".inspect()", "L16"),
        ("asserted()", "ports.ts", "OtherPort", ".inspect()", "L17"),
    }


def test_direct_property_call_does_not_guess_from_unknown_receiver(tmp_path):
    calls = _calls(tmp_path, """\
import type { OtherPort } from './ports';
type Ports = { authority: OtherPort; optional?: OtherPort };
type Identity<T> = T;
function inspect() {}
function untyped(ports) { ports.authority.inspect(); }
function missingType(ports: { authority: Port }) { ports.authority.inspect(); }
function missingMember(ports: Ports) { ports.authority._inspect(); }
function optional(ports: Ports) { ports.optional.inspect(); }
function computed(ports: Ports) { ports['authority'].inspect(); }
function missingHop(ports: { nested: Ports }) { ports.nested.unknown.inspect(); }
function missingKey(ports: Pick<Ports, 'optional'>) { ports.authority.inspect(); }
function shadowedPick<Pick>(ports: Pick<Ports, 'authority'>) { ports.authority.inspect(); }
function generic(ports: Identity<Ports>) { ports.authority.inspect(); }
function shadowedParameter(ports: Ports) {
  return (ports) => ports.authority.inspect();
}
""")
    assert calls == set()


@pytest.mark.parametrize("incremental", [False, True])
def test_destructured_typed_methods_resolve_in_their_lexical_callers(tmp_path, incremental):
    calls = _calls(tmp_path, """\
import type { ReadOwner } from './api.js';
function commitQueries() {}
export function retirement(owner: ReadOwner) {
  const { commitQueries, retire: finish } = owner;
  const schedule = () => commitQueries([]);
  useLayoutEffect(schedule);
  useEffect(() => { void finish(); });
  return schedule;
}
function local(owner: LocalOwner) {
  const { close } = owner;
  close();
}
interface LocalOwner { close(): void }
""", incremental=incremental, confidence="INFERRED", extra_sources={
        "owner.ts": (
            "export type ReadOwner = Readonly<{ "
            "commitQueries(keys: readonly string[]): void; retire: () => Promise<void> }>;"
        ),
        "api.ts": "export { ReadOwner } from './owner.js';",
        "decoy.ts": "export interface ReadOwner { commitQueries(): void; retire(): void }",
        "decoy.js": "export class ReadOwner { commitQueries() {} retire() {} }",
    })
    assert calls == {
        ("schedule()", "owner.ts", "ReadOwner", ".commitQueries()", "L5"),
        ("retirement()", "owner.ts", "ReadOwner", ".retire()", "L7"),
        ("local()", "caller.ts", "LocalOwner", ".close()", "L12"),
    }


@pytest.mark.parametrize("visibility", ["local", "imported", "unchanged-type"])
def test_destructured_methods_resolve_across_merged_interface_blocks(tmp_path, visibility):
    owner = """\
export interface Owner {
  run(): void;
  overloaded(): void;
  repeated(): void;
  computed(): void;
}
export interface Owner {
  stop(): void;
  overloaded(value: boolean): void;
  "repeated"(value: boolean): void;
  ["computed"](value: boolean): void;
  [1](): void;
  optional?(): void;
}
"""
    caller = """\
export function configure(owner: Owner) {
  const { run, stop: finish, overloaded, repeated, computed, optional } = owner;
  run();
  finish();
  overloaded();
  repeated();
  computed();
  optional?.();
}
"""
    sources = {"decoy.ts": "export interface Owner { run(): void; stop(): void }"}
    if visibility == "local":
        source = caller + owner
        provider = "caller.ts"
        line = 3
    else:
        sources.update({"owner.ts": owner, "api.ts": "export { Owner } from './owner';"})
        source = "import type { Owner } from './api';\n" + caller
        provider = "owner.ts"
        line = 4

    calls = _calls(
        tmp_path, source, incremental=visibility == "unchanged-type",
        extra_sources=sources, confidence="INFERRED",
    )
    assert calls == {
        ("configure()", provider, "Owner", ".run()", f"L{line}"),
        ("configure()", provider, "Owner", ".stop()", f"L{line + 1}"),
    }


def test_merged_destructured_methods_do_not_link_to_a_shadowing_interface(tmp_path):
    calls = _calls(tmp_path, """\
interface Owner { run(): void }
{ interface Owner { stop(): void } } interface Owner { stop(): void }
export function configure(owner: Owner) {
  const { run, stop } = owner;
  run();
  stop();
}
""", confidence="INFERRED")
    # The graph ID for stop() already belongs to the block-local declaration.
    assert calls == {("configure()", "caller.ts", "Owner", ".run()", "L5")}


def test_destructured_typed_methods_leave_unsupported_bindings_unlinked(tmp_path):
    calls = _calls(tmp_path, """\
import type { ReadOwner as RenamedOwner } from './owner';
import { retire } from './decoy';
type ReadOwner = { retire(): void; optional?(): void; data: string };
function shadowed(owner: ReadOwner) {
  const { retire } = owner;
  function inside(retire: () => void) { retire(); }
  { const retire = unknown; retire(); }
}
function shadowedReceiver(owner: ReadOwner) {
  { const owner = unknown; const { retire } = owner; retire(); }
}
function beforeDeclaration(owner: ReadOwner) {
  retire();
  const { retire } = owner;
}
function reassigned(owner: ReadOwner) {
  owner = unknown;
  const { retire } = owner;
  retire();
}
function reassignedAlias(owner: ReadOwner) {
  const { retire } = owner;
  retire = unknown;
  retire();
}
function mutable(owner: ReadOwner) { let { retire } = owner; retire(); }
function defaulted(owner: ReadOwner) { const { retire = unknown } = owner; retire(); }
function computed(owner: ReadOwner) { const { ['retire']: retire } = owner; retire(); }
function rest(owner: ReadOwner) { const { ...retire } = owner; retire(); }
function optional(owner: ReadOwner) { const { optional } = owner; optional?.(); }
function data(owner: ReadOwner) { const { data } = owner; data(); }
function aliased(owner: RenamedOwner) { const { retire } = owner; retire(); }
function generic<ReadOwner>(owner: ReadOwner) { const { retire } = owner; retire(); }
function untyped(owner) { const { retire } = owner; retire(); }
function unresolved(owner: MissingOwner) { const { retire } = owner; retire(); }
function differentCapitalization(owner: ReadOwner) { const { Retire } = owner; Retire(); }
function constructor(owner: ReadOwner) { const { retire } = owner; new retire(); }
function loopWrite(owner: ReadOwner) {
  for (owner of values) {}
  const { retire } = owner;
  retire();
}
function switchWrite(owner: ReadOwner) {
  switch (key) { case 1: owner = unknown; }
  const { retire } = owner;
  retire();
}
function imported() { retire(); }
function ambiguous(owner: DuplicateOwner) { const { merge } = owner; merge(); }
interface DuplicateOwner { merge(): void }
interface DuplicateOwner { merge(value: boolean): void }
function optionalProperty(owner: OptionalOwner) { const { retire } = owner; retire?.(); }
type OptionalOwner = { retire?: () => void };
function accessor(owner: AccessorOwner) { const { getReady, setReady } = owner; getReady(); setReady(); }
interface AccessorOwner { get getReady(): boolean; set setReady(value: boolean) }
function annotatedBinding(owner: ReadOwner) {
  const { retire }: { retire: unknown } = owner;
  retire();
}
""", extra_sources={
        "owner.ts": "export interface ReadOwner { retire(): void }",
        "decoy.ts": "export function retire() {}",
    })
    assert calls == {("imported()", "decoy.ts", None, "retire()", "L48")}


@pytest.mark.parametrize("write", [
    "for (var owner of [replacement]) {}",
    "for (var { replacement: owner } of [{ replacement }]) {}",
    "{ owner = replacement; }",
    "{ (owner as Owner) = replacement; }",
    "{ (owner as Owner).run = replacement.run; }",
    "{ (<Owner>owner).run = replacement.run; }",
    "{ owner!.run = replacement.run; }",
    "{ (owner satisfies Owner).run = replacement.run; }",
])
def test_destructured_typed_method_stays_unlinked_after_receiver_write(tmp_path, write):
    calls = _calls(tmp_path, f"""\
interface Owner {{ run(): void }}
function invoke(owner: Owner, replacement: Owner) {{
  {write}
  const {{ run }} = owner;
  run();
}}
""")
    assert calls == set()


def test_shadowed_loop_writes_preserve_destructured_typed_method(tmp_path):
    calls = _calls(tmp_path, """\
interface Owner { run(): void }
function invoke(owner: Owner, replacement: Owner) {
  for (let owner of [replacement]) { owner = replacement; }
  for (const owner of [replacement]) {}
  function nested() { for (var owner of [replacement]) {} }
  const { run } = owner;
  run();
}
""", confidence="INFERRED")
    assert calls == {("invoke()", "caller.ts", "Owner", ".run()", "L7")}


@pytest.mark.parametrize("use_watch", [False, True])
@pytest.mark.parametrize("owner", [
    "export type Owner = { run(): void; stop(): void };\n",
    "export interface Owner { run(): void }\nexport interface Owner { stop(): void }\n",
], ids=["object-alias", "merged-interface"])
def test_changed_destructured_callers_reuse_saved_type_facts(tmp_path, monkeypatch, use_watch, owner):
    monkeypatch.setenv("GRAPHIFY_MAX_WORKERS", "1")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    (tmp_path / "owner.ts").write_text(owner, encoding="utf-8")
    (tmp_path / "api.ts").write_text("export { Owner } from './owner';\n", encoding="utf-8")
    caller = tmp_path / "caller.ts"
    graph_path = tmp_path / "graphify-out" / "graph.json"

    def graph_call(incremental):
        if use_watch:
            assert _rebuild_code(tmp_path, incremental=incremental, no_cluster=True)
        else:
            monkeypatch.setattr(mainmod.sys, "argv", [
                "graphify", "extract", str(tmp_path), "--code-only", "--no-cluster",
            ])
            try:
                mainmod.main()
            except SystemExit as exc:
                assert exc.code in (None, 0)
        graph = json.loads(graph_path.read_text(encoding="utf-8"))
        nodes = {node["id"]: node for node in graph["nodes"]}
        return {
            (nodes[edge["target"]]["label"], edge["confidence"], edge["source_location"])
            for edge in graph.get("links", graph.get("edges", []))
            if edge["relation"] == "calls"
            and nodes[edge["source"]]["label"] == "configure()"
            and nodes[edge["target"]].get("source_file") == "owner.ts"
        }

    def write_caller(member):
        caller.write_text(
            f"import type {{ Owner }} from './api';\n"
            f"export function configure(owner: Owner) {{\n"
            f"  const {{ {member}: invoke }} = owner;\n"
            f"  return () => invoke();\n"
            f"}}\n",
            encoding="utf-8",
        )

    write_caller("run")
    assert graph_call(incremental=False) == {(".run()", "INFERRED", "L4")}
    write_caller("stop")
    assert graph_call(incremental=True) == {(".stop()", "INFERRED", "L4")}
