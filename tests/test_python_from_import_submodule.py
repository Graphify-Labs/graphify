"""Regression coverage for `from pkg import mod` / `from . import mod` submodule resolution."""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def test_from_import_submodule_resolves_imports_and_calls(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    init = pkg / "__init__.py"
    init.write_text("", encoding="utf-8")
    mod = pkg / "mod.py"
    mod.write_text("def fn():\n    return 1\n", encoding="utf-8")
    sib = pkg / "sib.py"
    sib.write_text("def go():\n    return 2\n", encoding="utf-8")
    caller = pkg / "caller.py"
    caller.write_text(
        "from . import sib\n"
        "def rel():\n"
        "    return sib.go()\n",
        encoding="utf-8",
    )
    main = tmp_path / "main.py"
    main.write_text(
        "from pkg import mod\n"
        "def run():\n"
        "    return mod.fn()\n"
        "def aliased_check():\n"
        "    return missing_mod.fn()\n",
        encoding="utf-8",
    )
    alias_user = tmp_path / "alias_user.py"
    alias_user.write_text(
        "from pkg import mod as m\n"
        "def run_alias():\n"
        "    return m.fn()\n",
        encoding="utf-8",
    )

    files = [init, mod, sib, caller, main, alias_user]
    result = extract(files, root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {
        (labels.get(e["source"]), labels.get(e["target"]))
        for e in result["edges"]
        if e.get("relation") == "calls"
    }
    assert ("run()", "fn()") in calls
    assert ("run_alias()", "fn()") in calls
    assert ("rel()", "go()") in calls
    assert ("aliased_check()", "fn()") not in calls
