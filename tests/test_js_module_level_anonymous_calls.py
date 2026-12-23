"""Calls made directly inside a module-level anonymous closure, with no
enclosing NAMED function anywhere, must not be dropped (#3124, residual of
#1740).

#1740 fixed calls inside an anonymous callback by attributing them to the
enclosing NAMED function. That still leaves the case where the nearest
enclosing scope is itself anonymous -- `it("...", async () => { ... })` is
exactly this shape, and it hits test files hardest since that is the
idiomatic way to write one. #1740's own report text named the intended
fallback ("not attributed to the enclosing function, not to the module
node") but the module-node half was never implemented; this closes it by
attributing such calls to the file node, mirroring the #3408 fix that
already does this for `this.X = fn` member assignments found in the same
kind of statement.

A callee that is also imported directly by the same file needs one more step:
the file node then has both an `imports` and a `calls` edge to it. Extraction
keeps both, and the built graph, which holds one edge per pair, keeps the call.
"""
from __future__ import annotations

import pytest

from graphify.build import build_from_json
from graphify.extract import extract


def _extract(tmp_path, files: dict[str, str]):
    for name, body in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    r = extract([tmp_path / n for n in files],
                cache_root=tmp_path / "graphify-out", parallel=False)
    lbl = {n["id"]: n["label"] for n in r["nodes"]}
    calls = {(lbl.get(e["source"]), lbl.get(e["target"])) for e in r["edges"]
             if e["relation"] == "calls"}
    return calls, lbl, r


def test_same_file_call_inside_anonymous_top_level_closure_is_captured(tmp_path):
    calls, _, _ = _extract(tmp_path, {
        "spec.ts": (
            "function helper(x: number) { return x; }\n"
            "declare function it(n: string, f: () => unknown): void;\n"
            "it(\"does the thing\", async () => {\n"
            "  helper(1);\n"
            "});\n"
        ),
    })
    assert ("spec.ts", "helper()") in calls, \
        f"call inside a module-level anonymous closure dropped; calls={sorted(calls)}"


def test_nested_anonymous_closures_both_attribute_to_the_file_node(tmp_path):
    # The exact repro shape from #3124: an anonymous callback (`it(...)`)
    # containing ANOTHER anonymous callback (`register(...)`) whose body
    # makes the real call. Neither has a named enclosing function anywhere.
    calls, _, _ = _extract(tmp_path, {
        "spec.ts": (
            "function helper(x: number) { return x; }\n"
            "declare function it(n: string, f: () => unknown): void;\n"
            "declare function register(p: string, h: (c: number) => unknown): void;\n"
            "it(\"does the thing\", async () => {\n"
            "  register(\"/a\", async (c) => { return helper(c); });\n"
            "});\n"
        ),
    })
    assert ("spec.ts", "helper()") in calls, \
        f"call inside doubly-nested anonymous closures dropped; calls={sorted(calls)}"


def test_named_enclosing_function_case_is_unaffected(tmp_path):
    # #1740's own fix must keep working unchanged: a call inside an anonymous
    # callback that DOES have a named enclosing function attributes to that
    # function, not to the file node.
    calls, _, _ = _extract(tmp_path, {
        "spec.ts": (
            "function helper(x: number) { return x; }\n"
            "declare function register(p: string, h: (c: number) => unknown): void;\n"
            "export function makeApp() {\n"
            "  register(\"/a\", async (c) => { return helper(c); });\n"
            "}\n"
        ),
    })
    assert ("makeApp()", "helper()") in calls
    assert ("spec.ts", "helper()") not in calls


_IMPORTED_HELPER = {
    "helper.ts": "export function helper(x: number) { return x; }\n",
    "spec.ts": (
        "import { helper } from './helper';\n"
        "declare function it(n: string, f: () => unknown): void;\n"
        "it(\"does the thing\", async () => {\n"
        "  helper(1);\n"
        "});\n"
    ),
}


def test_directly_imported_callee_keeps_both_edges(tmp_path):
    calls, lbl, r = _extract(tmp_path, _IMPORTED_HELPER)
    assert ("spec.ts", "helper()") in calls
    imports = {(lbl.get(e["source"]), lbl.get(e["target"])) for e in r["edges"]
               if e["relation"] == "imports"}
    assert ("spec.ts", "helper()") in imports


@pytest.mark.parametrize("directed", [True, False])
@pytest.mark.parametrize("reverse", [True, False])
def test_built_graph_keeps_the_call_over_the_import(tmp_path, directed, reverse):
    _, lbl, r = _extract(tmp_path, _IMPORTED_HELPER)
    if reverse:
        r["edges"].reverse()
    graph = build_from_json(r, directed=directed)
    ids = {label: nid for nid, label in lbl.items()}
    edge = graph.edges[ids["spec.ts"], ids["helper()"]]
    assert edge["relation"] == "calls"
    assert edge["source_location"] == "L4"


def test_import_without_a_call_stays_an_import(tmp_path):
    calls, lbl, r = _extract(tmp_path, {
        "helper.ts": _IMPORTED_HELPER["helper.ts"],
        "spec.ts": "import { helper } from './helper';\nexport const kept = [helper];\n",
    })
    assert ("spec.ts", "helper()") not in calls


def test_same_named_function_that_is_not_imported_is_not_called(tmp_path):
    calls, _, _ = _extract(tmp_path, {
        "helper.ts": _IMPORTED_HELPER["helper.ts"],
        "spec.ts": _IMPORTED_HELPER["spec.ts"].replace("import { helper } from './helper';\n", "declare const helper: (x: number) => number;\n"),
    })
    assert ("spec.ts", "helper()") not in calls
