"""Luau (.luau) files are parsed with tree-sitter-luau when it is installed.

tree-sitter-lua reads Luau's type annotations, casts, generics and `type`
aliases as syntax errors, so a typed file lost whatever fell inside the broken
spans: a generic `function f<T>()` vanished with every call it made.
tree-sitter-luau keeps tree-sitter-lua's node names, so the Lua config and the
engine's Lua rules (require imports, `self:` method resolution) apply to it;
without the optional grammar, .luau files keep the Lua grammar.
"""
from __future__ import annotations

from pathlib import Path

import pytest

import graphify.extract as extract_mod
from graphify.extract import _LUA_CONFIG, _extract_generic, _get_parser, extract, extract_luau

# Exercises the Luau-only syntax tree-sitter-lua cannot parse: a type alias,
# annotated parameters and returns, a `::` cast, a generic function, compound
# assignment and `continue`.
_TYPED = (
    "--!strict\n"
    "local Inventory = {}\n"
    "Inventory.__index = Inventory\n"
    "\n"
    "export type Item = { name: string, count: number }\n"
    "\n"
    "local function describe<T>(value: T): string\n"
    "    return tostring(value)\n"
    "end\n"
    "\n"
    "function Inventory:isFull(): boolean\n"
    "    return false\n"
    "end\n"
    "\n"
    "function Inventory:add(item: Item): boolean\n"
    "    if self:isFull() then\n"
    "        return false\n"
    "    end\n"
    "    local count = (item.count :: number) + 1\n"
    "    count += 1\n"
    "    return describe(count) ~= \"\"\n"
    "end\n"
    "\n"
    "function Inventory:sum(items: { Item }): number\n"
    "    local total = 0\n"
    "    for _, item in items do\n"
    "        if item.count == 0 then\n"
    "            continue\n"
    "        end\n"
    "        total += item.count\n"
    "    end\n"
    "    return total\n"
    "end\n"
    "\n"
    "return Inventory\n"
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _labels(result: dict) -> set[str]:
    return {n["label"] for n in result["nodes"]}


def _call_edges(result: dict) -> set[tuple[str, str]]:
    label = {n["id"]: n["label"] for n in result["nodes"]}
    return {
        (label.get(e["source"], e["source"]), label.get(e["target"], e["target"]))
        for e in result["edges"]
        if e["relation"] in ("calls", "indirect_call")
    }


def test_typed_luau_parses_cleanly_with_the_luau_grammar():
    pytest.importorskip("tree_sitter_luau")
    parser, error = _get_parser("tree_sitter_luau", "language")
    assert parser is not None and error is None
    assert not parser.parse(_TYPED.encode()).root_node.has_error
    # The Lua grammar is what .luau files went through before.
    lua_parser, _ = _get_parser("tree_sitter_lua", "language")
    assert lua_parser is not None
    assert lua_parser.parse(_TYPED.encode()).root_node.has_error


def test_generic_luau_function_and_its_calls_are_extracted(tmp_path):
    pytest.importorskip("tree_sitter_luau")
    src = _write(tmp_path / "Inventory.luau", _TYPED)
    result = extract([src], root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = _labels(result)
    # Lost to the Lua grammar's error recovery: the generic function and the
    # method declared after the cast/compound assignment.
    assert "describe()" in labels
    assert "Inventory:sum()" in labels
    calls = _call_edges(result)
    assert ("Inventory:add()", "describe()") in calls
    # `self:` resolution is a Lua engine rule; it must hold for the Luau grammar.
    assert ("Inventory:add()", "Inventory:isFull()") in calls


def test_luau_require_emits_import_edge(tmp_path):
    pytest.importorskip("tree_sitter_luau")
    _write(tmp_path / "pkg" / "util.luau", "local M = {}\nfunction M.run(): ()\nend\nreturn M\n")
    main = _write(
        tmp_path / "main.luau",
        "local util = require(\"pkg.util\")\n"
        "local function start(n: number): ()\n"
        "    util.run()\n"
        "end\n",
    )
    result = extract_luau(main)
    imports = [e for e in result["edges"] if e["relation"] == "imports"]
    assert len(imports) == 1
    assert imports[0]["target"] == extract_mod._make_id(str(tmp_path / "pkg" / "util.luau"))


def test_luau_falls_back_to_lua_grammar_without_tree_sitter_luau(tmp_path, monkeypatch):
    # Untyped Luau is plain Lua, which the fallback grammar parses.
    src = _write(
        tmp_path / "Inventory.luau",
        "local Inventory = {}\n"
        "function Inventory:isFull()\n"
        "    return false\n"
        "end\n"
        "function Inventory:add(item)\n"
        "    return self:isFull()\n"
        "end\n"
        "return Inventory\n",
    )
    real_get_parser = extract_mod._get_parser

    def no_luau(ts_module, ts_language_fn):
        if ts_module == "tree_sitter_luau":
            return None, "tree_sitter_luau not installed"
        return real_get_parser(ts_module, ts_language_fn)

    monkeypatch.setattr(extract_mod, "_get_parser", no_luau)
    result = extract_luau(src)
    assert "error" not in result
    assert result == _extract_generic(src, _LUA_CONFIG)
    assert "Inventory:isFull()" in _labels(result)
