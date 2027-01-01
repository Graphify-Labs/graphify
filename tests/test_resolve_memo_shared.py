"""The shared Path.resolve() memo (graphify.paths.resolve_cached).

detect(), the cache layer and extract() all go through one memo. It must give
exactly what Path.resolve() gives, follow a chdir for relative paths, and be
emptied at the start of every detect() and extract() run so a long-lived
watch/MCP process sees a moved file or a repointed symlink.
"""
from __future__ import annotations

import os
from pathlib import Path

from graphify import paths
from graphify.detect import detect
from graphify.extract import extract
from graphify.extractors import resolution


def test_resolve_cached_matches_path_resolve(tmp_path, monkeypatch):
    (tmp_path / "pkg").mkdir()
    f = tmp_path / "pkg" / "a.py"
    f.write_text("x = 1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    for p in [f, str(f), Path("pkg/a.py"), "pkg/../pkg/a.py", "missing/b.py", tmp_path]:
        assert paths.resolve_cached(p) == Path(p).resolve(), p


def test_relative_path_follows_chdir(tmp_path, monkeypatch):
    for d in ("one", "two"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "m.py").write_text("", encoding="utf-8")
    monkeypatch.chdir(tmp_path / "one")
    first = paths.resolve_cached("m.py")
    monkeypatch.chdir(tmp_path / "two")
    second = paths.resolve_cached("m.py")
    assert first == (tmp_path / "one" / "m.py").resolve()
    assert second == (tmp_path / "two" / "m.py").resolve()


def test_resolution_reexports_the_same_memo():
    assert resolution._resolve_cached is paths.resolve_cached
    assert resolution._cached_realpath is paths._cached_realpath


def _seed_memo() -> None:
    paths._cached_realpath.cache_clear()
    paths.resolve_cached(os.path.abspath(__file__))
    assert paths._cached_realpath.cache_info().currsize == 1


def test_detect_clears_the_memo(tmp_path):
    (tmp_path / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    _seed_memo()
    detect(tmp_path)
    # Whatever detect() resolved itself is fine; the seeded entry must be gone.
    assert (os.path.abspath(__file__), "") not in _memo_keys()


def test_extract_clears_the_memo(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("def f():\n    return 1\n", encoding="utf-8")
    _seed_memo()
    extract([f], cache_root=tmp_path)
    assert (os.path.abspath(__file__), "") not in _memo_keys()


def _memo_keys() -> set[tuple[str, str]]:
    # lru_cache does not expose its keys; probe by re-calling and checking hits.
    before = paths._cached_realpath.cache_info().hits
    paths._cached_realpath(os.path.abspath(__file__), "")
    hit = paths._cached_realpath.cache_info().hits > before
    return {(os.path.abspath(__file__), "")} if hit else set()


def test_apply_symbol_resolution_facts_memoizes_resolve_per_call(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    src = Path("a.py")
    src.write_text("def foo():\n    return 1\n", encoding="utf-8")
    dst = Path("b.py")
    dst.write_text("from a import foo\nfoo()\n", encoding="utf-8")

    calls = 0
    real_resolve = resolution._resolve_cached

    def counting_resolve(p):
        nonlocal calls
        calls += 1
        return real_resolve(p)

    monkeypatch.setattr(resolution, "_resolve_cached", counting_resolve)
    facts = resolution._SymbolResolutionFacts()
    for _ in range(10):
        facts.uses.append(
            resolution._SymbolUseFact(
                file_path=dst,
                source_id="b_caller",
                local_name="foo",
                relation="calls",
                context="call",
                line=2,
            )
        )
    nodes = [
        {"id": "a_foo", "label": "foo()", "source_file": str(src)},
        {"id": "b_caller", "label": "b.py", "source_file": str(dst)},
    ]
    resolution._apply_symbol_resolution_facts([src, dst], nodes, [], tmp_path, facts)
    # 10 repeated uses of dst must resolve each unique path at most once inside
    # a single _apply_symbol_resolution_facts call (without the memo, this hits
    # _resolve_cached >= 14 times for the 10 uses plus initial file/parent checks).
    assert calls <= 5, f"expected per-call memoization, got {calls} resolve calls"
