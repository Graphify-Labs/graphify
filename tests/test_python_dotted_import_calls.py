"""Regression coverage for Python calls through dotted module imports (`import pkg.mod; pkg.mod.fn()`)."""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def test_python_dotted_module_import_calls_resolve_and_respect_shadowing(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    sub = pkg / "sub"
    sub.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (sub / "__init__.py").write_text("", encoding="utf-8")
    mod = pkg / "mod.py"
    mod.write_text("def fn():\n    return 1\n", encoding="utf-8")
    deep = sub / "deep.py"
    deep.write_text("def helper():\n    return 2\n", encoding="utf-8")
    main = tmp_path / "main.py"
    main.write_text(
        "import pkg.mod\n"
        "import pkg.sub.deep\n"
        "def run():\n"
        "    return pkg.mod.fn() + pkg.sub.deep.helper()\n"
        "def shadowed(pkg):\n"
        "    return pkg.mod.fn()\n"
        "def unimported():\n"
        "    return other.mod.fn()\n"
        "def missing():\n"
        "    return pkg.mod.nope()\n",
        encoding="utf-8",
    )

    files = [pkg / "__init__.py", sub / "__init__.py", mod, deep, main]
    result = extract(files, root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {
        (labels.get(e["source"]), labels.get(e["target"]))
        for e in result["edges"]
        if e.get("relation") == "calls"
    }
    assert ("run()", "fn()") in calls
    assert ("run()", "helper()") in calls
    assert ("shadowed()", "fn()") not in calls
    assert ("unimported()", "fn()") not in calls
    assert ("missing()", "fn()") not in calls
