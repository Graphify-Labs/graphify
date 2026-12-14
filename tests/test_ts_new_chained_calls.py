"""TypeScript and JavaScript chained `new ClassName().method()` call resolution."""
from __future__ import annotations

from graphify.extract import extract


def _calls(tmp_path, files: dict[str, str]) -> list[tuple[str, str, str]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        paths.append(p)
    res = extract(paths, root=tmp_path, cache_root=tmp_path)
    return sorted(
        (e["source"], e["target"], e["confidence"])
        for e in res["edges"]
        if e.get("relation") == "calls"
    )


def test_ts_cross_file_new_chained_method_resolves(tmp_path):
    calls = _calls(tmp_path, {
        "base.ts": "export class Base {\n  ping() { return 1; }\n}\n",
        "main.ts": (
            'import { Base } from "./base";\n'
            "export function run() { return new Base().ping(); }\n"
        ),
    })
    assert ("main_run", "base_base_ping", "INFERRED") in calls


def test_js_cross_file_new_chained_method_resolves(tmp_path):
    calls = _calls(tmp_path, {
        "base.js": "export class Base {\n  ping() { return 1; }\n}\n",
        "main.js": (
            'import { Base } from "./base.js";\n'
            "export function run() { return new Base().ping(); }\n"
        ),
    })
    assert ("main_run", "base_base_ping", "INFERRED") in calls


def test_ts_new_namespace_qualified_chained_method_resolves(tmp_path):
    calls = _calls(tmp_path, {
        "base.ts": "export class Base {\n  ping() { return 1; }\n}\n",
        "main.ts": (
            'import * as ns from "./base";\n'
            "export function run() { return new ns.Base().ping(); }\n"
        ),
    })
    assert ("main_run", "base_base_ping", "INFERRED") in calls


def test_ts_shadowed_ctor_name_does_not_bind_chained_method(tmp_path):
    calls = _calls(tmp_path, {
        "base.ts": "export class Base {\n  ping() { return 1; }\n}\n",
        "main.ts": (
            'import { Base } from "./base";\n'
            "export function run(Base: any) { return new Base().ping(); }\n"
        ),
    })
    assert ("main_run", "base_base_ping", "INFERRED") not in calls


def test_ts_external_new_chained_method_does_not_fabricate_edge(tmp_path):
    calls = _calls(tmp_path, {
        "other.ts": "export class Unrelated {\n  ping() { return 1; }\n}\n",
        "main.ts": "export function run() { return new ExternalBase().ping(); }\n",
    })
    assert calls == []
