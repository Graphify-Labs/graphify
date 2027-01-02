"""Python fact fan-out must match the serial pass byte-for-byte semantics."""
from __future__ import annotations

import copy
import os
import re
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
        "target()\n"
        "@target()\n"
        "def run(default=target()):\n"
        "    return target()\n"
        "class App:\n"
        "    value = target()\n"
        "    def method(self, default=target()):\n"
        "        return target()\n"
        "def shadow():\n"
        "    from pkg import local as target\n"
        "    return target()\n"
        "from pkg import ping as target\n"
        "target()\n"
    )
    app.write_text(app_source, encoding="utf-8")
    paths = [app, pkg]

    source = app.read_bytes()
    newline = b"\n"
    base_raw_calls = [
        {
            "source_file": str(app), "callee": "target", "_python_call_site": match.span(),
            "source_location": f"L{source.count(newline, 0, match.start()) + 1}",
        }
        for match in re.finditer(rb"target\(\)", source)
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

    assert parallel_calls == serial_calls
    binding = ("ping", "pkg", str(pkg))
    assert [call.get("_python_import_binding") for call in serial_calls] == [
        binding, binding, binding, binding, binding, binding, binding, None, binding,
    ]
    # A function or method body can use a name imported later. Eager module
    # and class statements, decorators and defaults still need prior imports.
    assert [call["source_location"] for call in serial_calls if call.get("_python_stable_from_import")] == [
        "L4", "L8", "L13",
    ]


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
        lambda path, root, ambiguous: (calls.append(path), real(path, root, ambiguous))[1],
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
