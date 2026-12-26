"""Cross-file call binding derives each candidate file's facts once.

A common bare name (``F``, ``run``, ``get``) brings the same candidate
definitions back on every call site. The binding pass used to recompute facts
that depend only on a candidate's source file (its language family, its Go
import path, whether it is a test file) once per candidate per call, so the
work grew with calls x candidates. On a large Go monorepo that was the bulk of
a cold build: every Go selector call derived each candidate's import path
again.

These tests bound the work by counting calls, never wall time: the number of
classifications must follow the number of distinct files, not the number of
call sites. Each also pins the binding result so the speedup cannot change
which target a call resolves to.
"""
from __future__ import annotations

from pathlib import Path

import graphify.extract as extract_mod
import graphify.paths as paths_mod
from graphify.extract import extract
from graphify.paths import disambiguate_ambiguous_candidates

_PACKAGES = 6


def _write_go_corpus(root: Path, calls_per_package: int) -> None:
    """One module, ``_PACKAGES`` packages each defining ``F``, one caller.

    Every ``pN.F()`` selector call carries an import path, so the binding pass
    filters all same-named ``F`` candidates by their package's import path.
    """
    (root / "go.mod").write_text("module example.com/m\n\ngo 1.22\n")
    for i in range(_PACKAGES):
        pkg = root / "pkgs" / f"p{i}"
        pkg.mkdir(parents=True)
        (pkg / "f.go").write_text(f"package p{i}\n\nfunc F() int {{ return {i} }}\n")
    imports = "\n".join(f'\t"example.com/m/pkgs/p{i}"' for i in range(_PACKAGES))
    body = "\n".join(
        f"\t_ = p{i}.F()" for _ in range(calls_per_package) for i in range(_PACKAGES)
    )
    app = root / "app"
    app.mkdir()
    (app / "main.go").write_text(
        f"package app\n\nimport (\n{imports}\n)\n\nfunc Run() {{\n{body}\n}}\n"
    )


def _extract_counting(root: Path, monkeypatch) -> tuple[dict, int, int]:
    """Extract ``root``; count Go import path and family lookups of package files."""
    go_calls = 0
    family_calls = 0
    real_go = extract_mod._go_import_path_for_file
    real_family = extract_mod._lang_family

    def counting_go(source_file, *args, **kwargs):
        nonlocal go_calls
        if "pkgs" in Path(str(source_file)).parts:
            go_calls += 1
        return real_go(source_file, *args, **kwargs)

    def counting_family(source_file):
        nonlocal family_calls
        if source_file and "pkgs" in Path(str(source_file)).parts:
            family_calls += 1
        return real_family(source_file)

    monkeypatch.setattr(extract_mod, "_go_import_path_for_file", counting_go)
    monkeypatch.setattr(extract_mod, "_lang_family", counting_family)
    result = extract(
        sorted(root.rglob("*.go")), cache_root=root, root=root, parallel=False
    )
    monkeypatch.undo()
    return result, go_calls, family_calls


def _bound_targets(result: dict) -> set[str]:
    """Source files of the ``F`` definitions that ``Run`` calls."""
    by_id = {n["id"]: n for n in result["nodes"]}
    run_ids = {n["id"] for n in result["nodes"] if n.get("label") == "Run()"}
    assert len(run_ids) == 1, run_ids
    return {
        Path(str(by_id[e["target"]].get("source_file"))).parent.name
        for e in result["edges"]
        if e.get("relation") == "calls" and e.get("source") in run_ids
    }


def test_go_candidate_facts_do_not_grow_with_call_sites(tmp_path: Path, monkeypatch) -> None:
    few, many = tmp_path / "few", tmp_path / "many"
    few.mkdir()
    many.mkdir()
    _write_go_corpus(few, calls_per_package=1)
    _write_go_corpus(many, calls_per_package=5)

    few_result, few_go, few_family = _extract_counting(few, monkeypatch)
    many_result, many_go, many_family = _extract_counting(many, monkeypatch)

    # Each selector call binds to the F of exactly the package it names.
    expected = {f"p{i}" for i in range(_PACKAGES)}
    assert _bound_targets(few_result) == expected
    assert _bound_targets(many_result) == expected
    # Five times the call sites over the same candidate files: no extra work.
    assert many_go == few_go, (few_go, many_go)
    assert many_family == few_family, (few_family, many_family)
    # And the Go import path is derived at most once per package file.
    assert many_go <= _PACKAGES, many_go


def test_disambiguate_classifies_each_path_once(tmp_path: Path, monkeypatch) -> None:
    # A unique prefix keeps any memo warmed by another test from hiding work.
    base = tmp_path.name
    candidates = [f"c{i}" for i in range(40)]
    files = {c: f"{base}/pkg{i}/impl.py" for i, c in enumerate(candidates)}
    files["c39"] = f"{base}/tests/test_impl.py"
    files["c0"] = f"{base}/app/impl.py"
    call_site = f"{base}/app/caller.py"

    classified: list[str] = []
    real = paths_mod._is_test_path

    def counting(path):
        classified.append(path)
        return real(path)

    monkeypatch.setattr(paths_mod, "_is_test_path", counting)
    winners = [
        disambiguate_ambiguous_candidates(candidates, files, call_site)
        for _ in range(25)
    ]

    # The same-directory candidate wins every time; the test mock never does.
    assert winners == ["c0"] * 25
    assert len(classified) <= len(set(files.values())) + 1, len(classified)


class _CountingId(str):
    hashes = 0

    def __hash__(self) -> int:
        type(self).hashes += 1
        return str.__hash__(self)


def test_disambiguate_partition_is_linear_in_candidates() -> None:
    _CountingId.hashes = 0
    n = 200
    candidates: list[str] = [_CountingId(f"c{i}") for i in range(n)]
    files: dict[str, str] = {
        c: (f"src/tests/test_{i}.py" if i % 2 else f"src/pkg{i}/impl.py")
        for i, c in enumerate(candidates)
    }
    files[candidates[0]] = "src/app/impl.py"
    _CountingId.hashes = 0

    winner = disambiguate_ambiguous_candidates(candidates, files, "src/app/caller.py")

    assert winner == "c0"
    # One lookup per candidate plus the survivors' proximity map. Building a
    # set of the test candidates per element would hash n * n / 2 times.
    assert _CountingId.hashes <= 3 * n, _CountingId.hashes
