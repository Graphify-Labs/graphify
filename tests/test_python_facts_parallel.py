"""Python fact fan-out must match the serial pass byte-for-byte semantics."""
from __future__ import annotations

import copy
import os
from pathlib import Path

import pytest

from graphify.extractors import resolution


def _facts(facts: resolution._SymbolResolutionFacts) -> dict[str, list]:
    return {
        name: list(getattr(facts, name))
        for name in (
            "declarations", "imports", "aliases", "exports",
            "star_exports", "namespace_exports", "uses", "module_imports",
        )
    }


def test_parallel_python_facts_match_serial_and_raw_bindings(
    tmp_path: Path, monkeypatch
) -> None:
    pkg = tmp_path / "pkg.py"
    pkg.write_text(
        "def ping():\n"
        "    return 1\n"
        "def local():\n"
        "    return 2\n",
        encoding="utf-8",
    )
    app = tmp_path / "app.py"
    app_source = (
        "from pkg import ping as target\n"
        "\n"
        "def run():\n"
        "    return target()\n"
        "\n"
        "def shadow():\n"
        "    from pkg import local as target\n"
        "    return target()\n"
    )
    app.write_text(app_source, encoding="utf-8")
    paths = [app, pkg]

    first_site = app_source.index("target()")
    second_site = app_source.rindex("target()")
    base_raw_calls = [
        {"source_file": str(app), "callee": "target", "_python_call_site": (first_site, 0)},
        {"source_file": str(app), "callee": "target", "_python_call_site": (second_site, 0)},
    ]

    monkeypatch.setenv("GRAPHIFY_PY_FACT_WORKERS", "1")
    serial = resolution._SymbolResolutionFacts()
    serial_calls = copy.deepcopy(base_raw_calls)
    resolution._collect_python_symbol_resolution_facts(
        paths, tmp_path, serial, raw_calls=serial_calls
    )

    monkeypatch.setenv("GRAPHIFY_PY_FACT_WORKERS", "2")
    parallel = resolution._SymbolResolutionFacts()
    parallel_calls = copy.deepcopy(base_raw_calls)
    resolution._collect_python_symbol_resolution_facts(
        paths, tmp_path, parallel, raw_calls=parallel_calls
    )

    assert serial.imports and serial.uses
    assert _facts(parallel) == _facts(serial)

    serial_bindings = [call.get("_python_import_binding") for call in serial_calls]
    parallel_bindings = [call.get("_python_import_binding") for call in parallel_calls]
    assert parallel_bindings == serial_bindings
    assert serial_bindings[0] == ("ping", "pkg", str(pkg))
    assert serial_bindings[1] == ("local", "pkg", str(pkg))


# Spawns a real process pool; under xdist the spawn guard routes it to the
# serial fallback, so it runs in CI's serial pass.
@pytest.mark.serial
def test_parallel_python_path_is_used_when_requested(
    tmp_path: Path, monkeypatch
) -> None:
    pkg = tmp_path / "pkg.py"
    pkg.write_text("def ping():\n    return 1\n", encoding="utf-8")
    app = tmp_path / "app.py"
    app.write_text("from pkg import ping\n\ndef run():\n    return ping()\n", encoding="utf-8")
    paths = [app, pkg]

    calls: list[Path] = []
    real = resolution._collect_python_facts_for_path

    monkeypatch.setattr(
        resolution,
        "_collect_python_facts_for_path",
        lambda path, root, ambiguous, *args: (calls.append(path), real(path, root, ambiguous, *args))[1],
    )
    monkeypatch.setenv("GRAPHIFY_PY_FACT_WORKERS", "2")
    facts = resolution._SymbolResolutionFacts()
    resolution._collect_python_symbol_resolution_facts(paths, tmp_path, facts)

    assert calls == []
    assert facts.imports and facts.uses


def test_python_fact_worker_count_defaults_stay_serial_on_small_corpora() -> None:
    assert resolution._python_fact_workers(1) == 1
    assert resolution._python_fact_workers(resolution._PY_FACTS_PARALLEL_MIN_FILES - 1) == 1
    big = resolution._python_fact_workers(50_000)
    assert big == max(1, min(os.cpu_count() or 4, 50_000 // 120))


def test_parallel_python_facts_honour_language_overrides(
    tmp_path: Path, monkeypatch
) -> None:
    from graphify.rcfile import get_language_overrides, set_language_overrides

    pkg = tmp_path / "pkg.pyt"
    pkg.write_text("def ping():\n    return 1\n", encoding="utf-8")
    app = tmp_path / "app.pyt"
    app.write_text("from pkg import ping\n\ndef run():\n    return ping()\n", encoding="utf-8")
    paths = [app, pkg]

    previous = get_language_overrides()
    set_language_overrides({".pyt": ".py"})
    try:
        monkeypatch.setenv("GRAPHIFY_PY_FACT_WORKERS", "1")
        serial = resolution._SymbolResolutionFacts()
        resolution._collect_python_symbol_resolution_facts(paths, tmp_path, serial)
        assert serial.imports and serial.uses, "override must make .pyt Python"

        monkeypatch.setenv("GRAPHIFY_PY_FACT_WORKERS", "2")
        parallel = resolution._SymbolResolutionFacts()
        resolution._collect_python_symbol_resolution_facts(paths, tmp_path, parallel)
    finally:
        set_language_overrides(previous)

    assert _facts(parallel) == _facts(serial)


@pytest.mark.serial
def test_parallel_preserves_multiple_proven_targets_and_fallback(tmp_path, monkeypatch):
    from graphify.extract import extract

    app, helper = tmp_path / 'app.py', tmp_path / 'helper.py'
    app.write_text('def shadow(): pass\ndef first(): shadow()\nfirst()\n'
                   'from helper import actual as shadow\nfirst()\n')
    helper.write_text('def actual(): pass\n')
    paths = [app, helper]

    def relationships(workers):
        monkeypatch.setenv('GRAPHIFY_PY_FACT_WORKERS', str(workers))
        graph = extract(paths, root=tmp_path, cache_root=tmp_path, parallel=False)
        nodes = {node['id']: node for node in graph['nodes']}
        import json
        targets = {(nodes[e['source']]['label'], nodes[e['target']]['label'], e['relation'])
                   for e in graph['edges'] if e['relation'] == 'calls'}
        return targets, json.dumps(graph, sort_keys=True, separators=(',', ':'))

    serial, serial_json = relationships(1)
    real_parallel = resolution._python_facts_parallel
    parallel_results = []

    def observed_parallel(*args):
        result = real_parallel(*args)
        parallel_results.append(result is not None)
        return result

    monkeypatch.setattr(resolution, '_python_facts_parallel', observed_parallel)
    parallel, parallel_json = relationships(2)
    assert parallel_json == serial_json
    assert parallel_results == [True]
    assert ('first()', 'shadow()', 'calls') in serial
    assert ('first()', 'actual()', 'calls') in serial
    assert parallel == serial
    monkeypatch.setattr(resolution, '_python_facts_parallel', lambda *args: None)
    fallback, fallback_json = relationships(2)
    assert fallback == serial
    assert fallback_json == serial_json


def test_binding_facts_share_one_python_ast_parse(tmp_path, monkeypatch):
    import ast

    source = tmp_path / 'caller.py'
    source.write_text('from helper import actual as callback\ndef caller(): return callback()\n')
    real_parse = ast.parse
    parsed = []

    def record_parse(*args, **kwargs):
        parsed.append(1)
        return real_parse(*args, **kwargs)

    monkeypatch.setattr(ast, 'parse', record_parse)
    resolution._collect_python_facts_for_path(source, tmp_path, set())
    assert len(parsed) == 1


def test_unsupported_syntax_does_not_repeat_python_ast_parse(tmp_path, monkeypatch):
    import ast

    source = tmp_path / 'caller.py'
    source.write_text('type Alias = int\nfrom helper import actual as callback\n')
    real_parse = ast.parse
    parsed = []

    def python_311_parse(*args, **kwargs):
        parsed.append(1)
        kwargs['feature_version'] = (3, 11)
        return real_parse(*args, **kwargs)

    monkeypatch.setattr(ast, 'parse', python_311_parse)
    resolution._collect_python_facts_for_path(source, tmp_path, set())
    assert len(parsed) == 1
