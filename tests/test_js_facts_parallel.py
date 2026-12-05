"""The JS/TS symbol-fact fan-out must reproduce the serial pass exactly."""
from __future__ import annotations

import copy
import dataclasses
from pathlib import Path

import pytest

from graphify.extract import extract
from graphify.extractors import resolution

_SOURCES = {
    "base.ts": (
        "export interface Shape { area(): number }\n"
        "export class Base { size = 1 }\n"
        "export function save() { return 1; }\n"
    ),
    "barrel.ts": (
        "export { save as store } from './base';\n"
        "export * from './base';\n"
    ),
    "app.ts": (
        "import { Base, Shape } from './barrel';\n"
        "import { store } from './barrel';\n"
        "export class App extends Base implements Shape {\n"
        "  area(): number { return store(); }\n"
        "  copy(other: Base): Base { return other; }\n"
        "}\n"
        "export function run() { return store(); }\n"
    ),
    "factory.ts": (
        "import { store as save } from './barrel';\n"
        "export function factory() {\n"
        "  const scope = () => { const alias = save; return alias(); };\n"
        "  return { scope };\n"
        "}\n"
    ),
    "legacy.js": (
        "const { Base } = require('./base');\n"
        "class Legacy extends Base {}\n"
        "module.exports = Legacy;\n"
    ),
    "broken.ts": "export class {{{ (\n",
}


def _write_corpus(root: Path) -> list[Path]:
    paths = []
    for name, source in _SOURCES.items():
        path = root / name
        path.write_text(source, encoding="utf-8")
        paths.append(path)
    return paths


def _extract_with_workers(root, paths, monkeypatch, workers):
    monkeypatch.setenv("GRAPHIFY_JS_FACT_WORKERS", str(workers))
    seen: dict = {"parses": 0}
    real_parse = resolution._parse_js_tree
    real_apply = resolution._apply_symbol_resolution_facts

    def counting_parse(path):
        seen["parses"] += 1
        return real_parse(path)

    def capturing_apply(paths, nodes, edges, root, facts, *args, **kwargs):
        seen["facts"] = copy.deepcopy(facts)
        return real_apply(paths, nodes, edges, root, facts, *args, **kwargs)

    monkeypatch.setattr(resolution, "_parse_js_tree", counting_parse)
    monkeypatch.setattr(resolution, "_apply_symbol_resolution_facts", capturing_apply)
    result = extract(paths, root=root, cache_root=root / f"cache{workers}", parallel=False)
    monkeypatch.undo()
    return result, seen


# Spawns a real process pool, like the Python fact fan-out test.
@pytest.mark.serial
def test_parallel_js_facts_match_serial_through_extract(tmp_path: Path, monkeypatch) -> None:
    paths = _write_corpus(tmp_path)
    serial, serial_seen = _extract_with_workers(tmp_path, paths, monkeypatch, 1)
    parallel, parallel_seen = _extract_with_workers(tmp_path, paths, monkeypatch, 2)

    # The serial pass parses every JS/TS file here; the fan-out parses none here.
    assert serial_seen["parses"] == len(paths)
    assert parallel_seen["parses"] == 0

    facts = serial_seen["facts"]
    assert dataclasses.asdict(parallel_seen["facts"]) == dataclasses.asdict(facts)
    # Every chunk holds one file, so the merge itself has to keep the serial order:
    # call uses first, then class-member uses, and the corpus-wide runtime switch.
    relations = [use.relation for use in facts.uses]
    assert "calls" in relations and "inherits" in relations
    assert relations.index("inherits") > max(i for i, r in enumerate(relations) if r == "calls")
    assert any(fact.runtime_module_binding for fact in facts.imports
               if fact.file_path.name == "app.ts")
    assert facts.js_module_function_lines and facts.star_exports

    assert parallel["nodes"] == serial["nodes"]
    assert parallel["edges"] == serial["edges"]


def test_fact_worker_count_respects_threshold_and_hook_cap(monkeypatch) -> None:
    monkeypatch.delenv("GRAPHIFY_JS_FACT_WORKERS", raising=False)
    monkeypatch.delenv("GRAPHIFY_MAX_WORKERS", raising=False)
    env = "GRAPHIFY_JS_FACT_WORKERS"
    assert resolution._fact_workers(resolution._PY_FACTS_PARALLEL_MIN_FILES - 1, env) == 1
    assert resolution._fact_workers(50_000, env) >= 1
    # The Windows git hooks pin GRAPHIFY_MAX_WORKERS=1 to keep a rebuild in one process.
    monkeypatch.setenv("GRAPHIFY_MAX_WORKERS", "1")
    assert resolution._fact_workers(50_000, env) == 1
    monkeypatch.setenv(env, "3")
    assert resolution._fact_workers(50_000, env) == 3


def test_apply_resolves_each_source_file_once(tmp_path: Path, monkeypatch) -> None:
    paths = _write_corpus(tmp_path)
    monkeypatch.setenv("GRAPHIFY_JS_FACT_WORKERS", "1")
    resolved: list[str] = []
    real = resolution._js_source_path

    def counting(source_file, root):
        resolved.append(source_file)
        return real(source_file, root)

    monkeypatch.setattr(resolution, "_js_source_path", counting)
    result = extract(paths, root=tmp_path, cache_root=tmp_path / "cache", parallel=False)

    assert any(edge["relation"] == "inherits" for edge in result["edges"])
    # One lookup per distinct source_file string, not one per node, edge and new edge.
    assert len(resolved) == len(set(resolved))
