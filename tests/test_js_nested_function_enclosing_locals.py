"""#5929: a named nested JS/TS function sees its enclosing functions' bindings.

#2653 (b401e8c2) gave a nested `function inner()` its own call scope, but its
locals were only its own. A const, param or var of the enclosing function,
passed as a value inside `inner`, read as a free name and was linked as an
`indirect_call` to any same-named function in another file.
"""
from pathlib import Path

import pytest

from graphify.extract import extract

SPEC = {
    ".ts": "export async function requestId(): Promise<string> { return 'x'; }\n",
    ".js": "export async function requestId() { return 'x'; }\n",
}
# Each body defines run(); submit is declared locally so it never resolves cross-file.
TS_HEAD = "declare function submit(c: unknown): void;\n"
JS_HEAD = "function submit(c) {}\n"


def _edges_to_spec(tmp_path: Path, suffix: str, body: str) -> list[dict]:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    head = TS_HEAD if suffix == ".ts" else JS_HEAD
    job = tmp_path / "a" / f"job{suffix}"
    spec = tmp_path / "b" / f"spec{suffix}"
    job.write_text(head + body, encoding="utf-8")
    spec.write_text(SPEC[suffix], encoding="utf-8")
    r = extract([job, spec], cache_root=tmp_path / ".cache", root=tmp_path)
    spec_ids = {n["id"] for n in r["nodes"]
                if n.get("label") == "requestId()" and n.get("source_file", "").endswith(f"spec{suffix}")}
    return [e for e in r["edges"]
            if e["target"] in spec_ids and e["relation"] in ("indirect_call", "calls")]


CAPTURED = {
    "issue_shorthand": "export function run(today) { const requestId = today;\n"
                       "  function inner() { submit({ requestId }); } inner(); }\n",
    "enclosing_param": "export function run(requestId) {\n"
                       "  function inner() { submit(requestId); } inner(); }\n",
    "enclosing_var": "export function run() { var requestId = 'a';\n"
                     "  function inner() { submit(requestId); } inner(); }\n",
    "enclosing_block_const": "export function run() { if (true) { const requestId = 'a';\n"
                             "  function inner() { submit(requestId); } inner(); } }\n",
    "two_levels": "export function run() { const requestId = 'a';\n"
                  "  function mid() { function inner() { submit(requestId); } inner(); } mid(); }\n",
    "local_shadows_import": "import { requestId } from '../b/spec';\n"
                            "export function run() { const requestId = 'a';\n"
                            "  function inner() { submit(requestId); } inner(); }\n",
}


@pytest.mark.parametrize("suffix", [".ts", ".js"])
@pytest.mark.parametrize("case", sorted(CAPTURED))
def test_enclosing_binding_is_not_linked_to_another_files_function(tmp_path, suffix, case):
    assert _edges_to_spec(tmp_path, suffix, CAPTURED[case]) == []


# Guards: these were right on v8 and must stay right.

@pytest.mark.parametrize("suffix", [".ts", ".js"])
def test_flat_function_local_still_has_no_edge(tmp_path, suffix):
    body = "export function flat() { const requestId = 'a'; submit({ requestId }); }\n"
    assert _edges_to_spec(tmp_path, suffix, body) == []


@pytest.mark.parametrize("suffix", [".ts", ".js"])
def test_imported_function_passed_from_nested_function_keeps_its_edge(tmp_path, suffix):
    body = ("import { requestId } from '../b/spec';\n"
            "export function run() { function inner() { submit(requestId); } inner(); }\n")
    assert [e["relation"] for e in _edges_to_spec(tmp_path, suffix, body)] == ["indirect_call"]


@pytest.mark.parametrize("suffix", [".ts", ".js"])
def test_sibling_functions_const_does_not_hide_the_import(tmp_path, suffix):
    body = ("import { requestId } from '../b/spec';\n"
            "export function other() { const requestId = 'x'; return requestId; }\n"
            "export function run() { function inner() { submit(requestId); } inner(); }\n")
    assert [e["relation"] for e in _edges_to_spec(tmp_path, suffix, body)] == ["indirect_call"]
