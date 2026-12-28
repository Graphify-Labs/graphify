"""#6298: a JS/TS bare call must never bind to a class method.

In JavaScript and TypeScript, an unqualified call such as ``fetch(url)`` can
only reach a lexical variable, a module-level function, or a global — never a
method on a class (which requires ``this.fetch()`` or ``obj.fetch()``). Both
the cross-file call resolver and the in-file label fallback previously matched
bare calls against class methods, tagging unrelated global ``fetch()`` calls as
``EXTRACTED`` edges to ``HttpBase.fetch`` whenever the file imported ``HttpBase``
or declared the class locally.
"""
from __future__ import annotations

from pathlib import Path

from graphify import cache as cache_mod
from graphify.extract import extract


def _calls(tmp_path: Path, files: dict[str, str]) -> list[tuple[str, str, str]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        paths.append(p)
    res = extract(paths, root=tmp_path, cache_root=tmp_path / "graphify-out", parallel=False)
    nodes = {n["id"]: n for n in res["nodes"]}
    return sorted(
        (
            f'{nodes[e["source"]]["label"]}@{nodes[e["source"]].get("source_file")}',
            f'{nodes[e["target"]]["label"]}@{nodes[e["target"]].get("source_file")}',
            e.get("confidence", ""),
        )
        for e in res["edges"]
        if e.get("relation") == "calls"
    )


def test_ts_bare_fetch_does_not_link_to_inherited_or_imported_class_method(tmp_path):
    """Exact #6298 repro: only `this.fetch()` links to `HttpBase.fetch`."""
    calls = _calls(tmp_path, {
        "src/base.ts": (
            "export abstract class HttpBase {\n"
            "  async fetch(url: string): Promise<string> {\n"
            "    return url;\n"
            "  }\n"
            "}\n"
        ),
        "src/child.ts": (
            'import { HttpBase } from "./base";\n'
            "export class Child extends HttpBase {\n"
            '  async viaThis() { return this.fetch("/a"); }\n'
            '  async viaGlobal() { return fetch("https://example.com"); }\n'
            "}\n"
        ),
        "src/helper.ts": (
            'import { HttpBase } from "./base";\n'
            'export async function helper() { return fetch("https://example.com"); }\n'
            "export class Other extends HttpBase {}\n"
        ),
        "src/plain.ts": (
            'import { HttpBase } from "./base";\n'
            'export async function plain(_x: HttpBase) { return fetch("https://example.com"); }\n'
        ),
    })
    assert calls == [
        (".viaThis()@src/child.ts", ".fetch()@src/base.ts", "EXTRACTED"),
    ]


def test_js_bare_call_does_not_link_to_imported_class_method(tmp_path):
    calls = _calls(tmp_path, {
        "src/base.js": (
            "export class HttpBase {\n"
            "  async fetch(url) { return url; }\n"
            "}\n"
        ),
        "src/child.js": (
            'import { HttpBase } from "./base.js";\n'
            "export class Child extends HttpBase {\n"
            '  async viaThis() { return this.fetch("/a"); }\n'
            '  async viaGlobal() { return fetch("https://example.com"); }\n'
            "}\n"
        ),
    })
    assert calls == [
        (".viaThis()@src/child.js", ".fetch()@src/base.js", "EXTRACTED"),
    ]


def test_ts_same_file_bare_call_does_not_link_to_class_method(tmp_path):
    calls = _calls(tmp_path, {
        "src/same.ts": (
            "export abstract class HttpBase {\n"
            "  async fetch(url: string): Promise<string> { return url; }\n"
            "}\n"
            "export class Child extends HttpBase {\n"
            '  async viaThis() { return this.fetch("/a"); }\n'
            '  async viaGlobal() { return fetch("https://example.com"); }\n'
            "}\n"
            'export async function helper() { return fetch("https://example.com"); }\n'
        ),
    })
    assert calls == [
        (".viaThis()@src/same.ts", ".fetch()@src/same.ts", "EXTRACTED"),
    ]


def test_ts_same_file_bare_call_resolves_to_free_function_not_class_method(tmp_path):
    calls = _calls(tmp_path, {
        "src/same.ts": (
            "function helper(x: string): string { return x; }\n"
            "export class Service {\n"
            "  helper(x: string): string { return helper(x); }\n"
            "}\n"
        ),
    })
    assert calls == [
        (".helper()@src/same.ts", "helper()@src/same.ts", "EXTRACTED"),
    ]


def test_ts_bare_call_still_resolves_to_imported_standalone_function_alongside_class_method(tmp_path):
    calls = _calls(tmp_path, {
        "src/base.ts": (
            "export abstract class HttpBase {\n"
            "  async fetch(url: string): Promise<string> { return url; }\n"
            "}\n"
            "export async function fetch(url: string): Promise<string> { return url; }\n"
        ),
        "src/child.ts": (
            'import { HttpBase, fetch } from "./base";\n'
            "export class Child extends HttpBase {\n"
            '  async viaThis() { return this.fetch("/a"); }\n'
            '  async viaImport() { return fetch("https://example.com"); }\n'
            "}\n"
        ),
    })
    assert calls == [
        (".viaImport()@src/child.ts", "fetch()@src/base.ts", "EXTRACTED"),
        (".viaThis()@src/child.ts", ".fetch()@src/base.ts", "EXTRACTED"),
    ]


def test_ts_bare_callback_ref_does_not_link_to_class_method(tmp_path):
    paths = []
    for rel, content in {
        "src/base.ts": "export class HttpBase {\n  fetch(url: string) { return url; }\n}\n",
        "src/child.ts": (
            'import { HttpBase } from "./base";\n'
            "export class Child extends HttpBase {\n"
            "  register(run: (fn: unknown) => void) { run(fetch); }\n"
            "}\n"
        ),
    }.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        paths.append(p)
    res = extract(paths, root=tmp_path, cache_root=tmp_path / "graphify-out", parallel=False)
    indirect = [e for e in res["edges"] if e.get("relation") == "indirect_call"]
    assert indirect == []


def test_cache_schema_invalidates_stale_same_file_bare_method_edge(tmp_path, monkeypatch):
    # Pure .ts/.js bypass the AST cache, so this must use a CACHED suffix to
    # exercise the schema bump. `.astro` extracts its frontmatter through the
    # same TS engine path AND is cached, so a stale schema would serve the old
    # (bare-call-binds-to-method) edge until the schema bump invalidates it.
    assert cache_mod._AST_CACHE_SCHEMA >= 72
    src = tmp_path / "same.astro"
    src.write_text(
        "---\n"
        "export class HttpBase {\n"
        "  fetch(url: string) { return url; }\n"
        "}\n"
        "export function helper() { return fetch('/x'); }\n"
        "---\n"
        "<div></div>\n",
        encoding="utf-8",
    )
    cache_root = tmp_path / "graphify-out"
    current = cache_mod._AST_CACHE_SCHEMA
    monkeypatch.setattr(cache_mod, "_AST_CACHE_SCHEMA", 71)
    extract([src], root=tmp_path, cache_root=cache_root, parallel=False)
    monkeypatch.setattr(cache_mod, "_AST_CACHE_SCHEMA", current)
    res = extract([src], root=tmp_path, cache_root=cache_root, parallel=False)
    calls = [e for e in res["edges"] if e.get("relation") == "calls"]
    assert calls == []
