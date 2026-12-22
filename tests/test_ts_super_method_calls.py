"""TypeScript and JavaScript `super.method()` call resolution."""
from __future__ import annotations

from graphify.extract import extract


def _calls(tmp_path, files: dict[str, str]) -> tuple[dict[str, dict], list[dict]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        paths.append(p)
    res = extract(paths, root=tmp_path, cache_root=tmp_path)
    nodes = {n["id"]: n for n in res["nodes"]}
    edges = [e for e in res["edges"] if e.get("relation") == "calls"]
    return nodes, edges


def test_ts_cross_file_super_method_resolves_to_base(tmp_path):
    nodes, edges = _calls(tmp_path, {
        "base.ts": "export class Base {\n  ping() { return 1; }\n}\n",
        "child.ts": (
            'import { Base } from "./base";\n'
            "export class Child extends Base {\n"
            "  run() { return super.ping(); }\n"
            "}\n"
        ),
    })
    hits = [
        e for e in edges
        if nodes[e["source"]]["label"] == ".run()"
        and nodes[e["target"]]["label"] == ".ping()"
    ]
    assert len(hits) == 1
    assert hits[0]["confidence"] == "EXTRACTED"
    assert hits[0]["target"] == "base_base_ping"


def test_ts_same_file_overriding_super_method_skips_self(tmp_path):
    nodes, edges = _calls(tmp_path, {
        "a.ts": (
            "export class Base {\n  ping() { return 1; }\n}\n"
            "export class Child extends Base {\n"
            "  ping() { return super.ping(); }\n"
            "}\n"
        ),
    })
    hits = [e for e in edges if nodes[e["target"]]["label"] == ".ping()"]
    assert len(hits) == 1
    assert hits[0]["source"] == "a_child_ping"
    assert hits[0]["target"] == "a_base_ping"
    assert hits[0]["confidence"] == "EXTRACTED"


def test_js_cross_file_super_method_resolves_to_base(tmp_path):
    nodes, edges = _calls(tmp_path, {
        "base.js": "export class Base {\n  ping() { return 1; }\n}\n",
        "child.js": (
            'import { Base } from "./base.js";\n'
            "export class Child extends Base {\n"
            "  run() { return super.ping(); }\n"
            "}\n"
        ),
    })
    hits = [
        e for e in edges
        if nodes[e["source"]]["label"] == ".run()"
        and nodes[e["target"]]["label"] == ".ping()"
    ]
    assert len(hits) == 1
    assert hits[0]["target"] == "base_base_ping"
    assert hits[0]["confidence"] == "EXTRACTED"


def test_ts_multi_level_super_method_walks_inheritance_chain(tmp_path):
    _, edges = _calls(tmp_path, {
        "grand.ts": "export class Grand {\n  deep() { return 1; }\n}\n",
        "mid.ts": 'import { Grand } from "./grand";\nexport class Mid extends Grand {}\n',
        "child.ts": (
            'import { Mid } from "./mid";\n'
            "export class Child extends Mid {\n"
            "  run() { return super.deep(); }\n"
            "}\n"
        ),
    })
    assert [(e["source"], e["target"], e["confidence"]) for e in edges] == [
        ("child_child_run", "grand_grand_deep", "EXTRACTED"),
    ]


def test_ts_super_method_on_external_base_does_not_fabricate_edge(tmp_path):
    _, edges = _calls(tmp_path, {
        "other.ts": "export class Unrelated {\n  ping() { return 1; }\n}\n",
        "child.ts": (
            "export class Child extends ExternalBase {\n"
            "  run() { return super.ping(); }\n"
            "}\n"
        ),
    })
    assert edges == []
