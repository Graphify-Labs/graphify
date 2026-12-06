"""A CommonJS `require('./m')` outside a `const`/`let`/`var` declaration is
still an import of `./m` (#5731).

Only `const x = require('./m')` (and `require('./m').y`) got an
`imports_from` edge. The same call as an array element (a rule or plugin
registry), a call argument, an object value, an assignment's right side, a
bare statement, or a function's return value gave no edge at all, so those
dependencies were missing from `path` and `affected`.
"""
from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _module(tmp_path: Path, name: str) -> Path:
    return _write(tmp_path / name, f"module.exports = {{ name: '{name}' }};\n")


def _imports_from(result) -> list[tuple[str, str]]:
    """(source node id, target file name) for every resolved imports_from edge."""
    file_of = {n["id"]: n.get("source_file") or "" for n in result["nodes"]}
    out = []
    for e in result["edges"]:
        if e["relation"] != "imports_from":
            continue
        target_file = e.get("target_file") or file_of.get(e["target"], "")
        out.append((e["source"], Path(target_file).name))
    return out


def _file_nid(result, name: str) -> str:
    return next(
        n["id"] for n in result["nodes"]
        if Path(n.get("source_file") or "").name == name and n.get("label") == name
    )


def test_require_in_an_array_literal_is_an_import_5731(tmp_path: Path):
    files = [_module(tmp_path, "a.cjs"), _module(tmp_path, "b.cjs")]
    files.append(_write(
        tmp_path / "main.cjs",
        "const one = require('./a.cjs');\n"
        "const rules = [\n"
        "  require('./b.cjs'),\n"
        "];\n"
        "module.exports = { one, rules };\n",
    ))

    result = extract(files, cache_root=tmp_path)

    main = _file_nid(result, "main.cjs")
    assert (main, "b.cjs") in _imports_from(result)


def test_require_anywhere_in_a_module_level_expression_is_an_import_5731(tmp_path: Path):
    names = ["c.cjs", "d.cjs", "e.cjs", "f.cjs", "g.cjs"]
    files = [_module(tmp_path, n) for n in names]
    files.append(_write(
        tmp_path / "main.cjs",
        "require('./c.cjs');\n"
        "use(require('./d.cjs'));\n"
        "module.exports.e = require('./e.cjs');\n"
        "const o = { f: require('./f.cjs') };\n"
        "let g; g = require('./g.cjs').value;\n"
        "function use() {}\n"
        "module.exports.o = o;\n",
    ))

    result = extract(files, cache_root=tmp_path)

    main = _file_nid(result, "main.cjs")
    imports = _imports_from(result)
    for name in names:
        assert (main, name) in imports, name


def test_require_returned_from_a_function_belongs_to_the_function_5731(tmp_path: Path):
    files = [_module(tmp_path, "h.cjs")]
    files.append(_write(
        tmp_path / "main.cjs",
        "function lazy() { return require('./h.cjs'); }\n"
        "module.exports = { lazy };\n",
    ))

    result = extract(files, cache_root=tmp_path)

    lazy = next(n["id"] for n in result["nodes"] if n.get("label") == "lazy()")
    assert (lazy, "h.cjs") in _imports_from(result)


def test_declared_require_still_gives_exactly_one_edge_5731(tmp_path: Path):
    # Guard: the declared forms keep their single edge from the existing pass;
    # the new pass must not add a second one for the same call.
    files = [_module(tmp_path, "a.cjs"), _module(tmp_path, "b.cjs")]
    files.append(_write(
        tmp_path / "main.cjs",
        "const a = require('./a.cjs');\n"
        "const v = require('./b.cjs').value;\n"
        "function f() { const a2 = require('./a.cjs'); return a2; }\n"
        "module.exports = { a, v, f };\n",
    ))

    result = extract(files, cache_root=tmp_path)

    main = _file_nid(result, "main.cjs")
    f = next(n["id"] for n in result["nodes"] if n.get("label") == "f()")
    imports = _imports_from(result)
    assert imports.count((main, "a.cjs")) == 1
    assert imports.count((main, "b.cjs")) == 1
    assert imports.count((f, "a.cjs")) == 1


def test_require_without_a_literal_or_on_a_member_gives_no_edge_5731(tmp_path: Path):
    # Guard: a computed specifier, `require.resolve(...)` and `obj.require(...)`
    # name no module that can be known, so they stay without an edge.
    files = [_module(tmp_path, "a.cjs")]
    files.append(_write(
        tmp_path / "main.cjs",
        "const name = './a.cjs';\n"
        "const mods = [require(name)];\n"
        "const where = [require.resolve('./a.cjs')];\n"
        "const loader = { require() {} };\n"
        "const viaObj = [loader.require('./a.cjs')];\n"
        "module.exports = { mods, where, viaObj };\n",
    ))

    result = extract(files, cache_root=tmp_path)

    main = _file_nid(result, "main.cjs")
    assert (main, "a.cjs") not in _imports_from(result)
