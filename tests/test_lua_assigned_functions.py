"""Lua functions written as an assignment get the node and calls of the statement form.

``M.setup = function() end`` is ``function M.setup() end``, but the parser gives
it another node type, which the extractor did not name, so the function and the
calls to it were missing from the graph.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract, extract_lua


def _extract(tmp_path: Path, src: str, name: str = "m.lua") -> dict:
    path = tmp_path / name
    path.write_text(src, encoding="utf-8")
    result = extract_lua(path)
    ids = {n["id"] for n in result["nodes"]}
    assert len(ids) == len(result["nodes"])
    assert all(e["source"] in ids and e["target"] in ids
               for e in result["edges"] if e["relation"] != "imports")
    return result


def _functions(result: dict) -> set[str]:
    return {n["label"] for n in result["nodes"] if n["label"].endswith("()")}


def _calls(result: dict) -> list[tuple[str, str]]:
    label = {n["id"]: n["label"].removesuffix("()") for n in result["nodes"]}
    return sorted((label[e["source"]], label[e["target"]])
                  for e in result["edges"] if e["relation"] == "calls")


def _imports(result: dict) -> list[tuple[str, str]]:
    return sorted((e["target"], e["source_location"])
                  for e in result["edges"] if e["relation"] == "imports")


@pytest.mark.parametrize("name", ["m.lua", "m.luau"])
@pytest.mark.parametrize("assigned, statement", [
    ("local go = function(", "local function go("),
    ("go = function(", "function go("),
    ("M.go = function(", "function M.go("),
    ("M.sub.go = function(", "function M.sub.go("),
])
def test_assigned_function_matches_the_statement_form(tmp_path, name, assigned, statement):
    call = assigned.removeprefix("local ").split(" =")[0]
    src = (
        "local M = { sub = {} }\nlocal function helper() end\n"
        "@x)\n  helper(x)\n  if x then @@(1) end\nend\n"
        "function M.run() @@(2) end\nreturn M\n"
    ).replace("@@", call)
    got = _extract(tmp_path, src.replace("@", assigned), name)
    want = _extract(tmp_path, src.replace("@", statement), name)
    assert got == want
    assert (call, "helper") in _calls(got) and ("M.run", call) in _calls(got)


@pytest.mark.parametrize("src, expected", [
    ("local a, b = function() end, function() end", {"a()", "b()"}),
    ("local a, b = 1, function() end", {"b()"}),
    ("local go <const> = function() end", {"go()"}),
    ("local go\ngo = function() end", {"go()"}),
    ('M["go"] = function() end', {"M.go()"}),
    ("M['a/b'] = function() end", {'M["a/b"]()'}),
    ("local M = { go = function() end, x = 1 }", {"M.go()"}),
    ('M = { ["go"] = function() end }', {"M.go()"}),
    ("M.opts = { on = { attach = function() end } }", {"M.opts.on.attach()"}),
    ("if x then M.go = function() end end", {"M.go()"}),
    ('describe("x", function() local go = function() end end)', {"go()"}),
    # One field, however often it is assigned.
    ("function M.go() end\nM.go = function() end", {"M.go()"}),
    # No name to give: a computed key, a list entry, a callback, a returned table.
    ("M[k] = function() end", set()),
    ("M[1] = function() end", set()),
    ('M[""] = function() end', set()),
    ("local M = { [k] = function() end, function() end }", set()),
    ("get().go = function() end", set()),
    ("M[k].go = function() end", set()),
    ("local x = wrap(function() end)", set()),
    ("vim.schedule(function() end)", set()),
    ("return { go = function() end }", set()),
    ("local go", set()),
    ("local a, b = 1", set()),
    # Broken source must not raise.
    ("local go = function(", set()),
    ("M. = function() end", set()),
])
def test_which_functions_get_a_name(tmp_path, src, expected):
    assert _functions(_extract(tmp_path, src + "\n")) == expected


def test_self_call_in_a_table_of_functions(tmp_path):
    r = _extract(tmp_path, "local T = {\n  start = function(self) self:stop() end,\n"
                           "  stop = function(self) end,\n}\nT.run = function(self) self:start() end\n")
    assert _calls(r) == [("T.run", "T.start"), ("T.start", "T.stop")]


def test_functions_declared_inside_an_assigned_function_are_kept(tmp_path):
    r = _extract(tmp_path, """\
local M = {}
local helper = function() end
M.new = function(opts)
  local function get() helper() end
  function opts.setup() get() end
  local jump = function() helper() end
  jump()
  run(function() get() end)
end
""")
    assert _functions(r) == {"helper()", "M.new()", "get()", "opts.setup()", "jump()"}
    # Each call belongs to the innermost function that has a node.
    assert _calls(r) == [
        ("M.new", "get"), ("M.new", "jump"),
        ("get", "helper"), ("jump", "helper"), ("opts.setup", "get"),
    ]


def test_functions_in_a_callback_assigned_to_a_local_are_found(tmp_path):
    r = _extract(tmp_path, "local ok = pcall(function()\n  function M.a() end\n  M.b = function() M.a() end\nend)\n")
    assert _functions(r) == {"M.a()", "M.b()"}
    assert _calls(r) == [("M.b", "M.a")]


def test_calls_of_a_function_without_a_node_go_to_the_enclosing_one(tmp_path):
    r = _extract(tmp_path, "local function helper() end\n"
                           "function M.run()\n  local inner = function() helper() end\nend\n")
    assert _functions(r) == {"helper()", "M.run()"}
    assert _calls(r) == [("M.run", "helper")]


@pytest.mark.parametrize("src, expected", [
    ('local x = require("a")', [("a", "1")]),
    ('local f = function()\n  local x = require("a")\n  require("b")\nend', [("a", "2"), ("b", "3")]),
    ('M.f = function()\n  local x = require("a")\nend', [("a", "2")]),
    ('local M = {\n  a = require("a"),\n  f = function() end,\n}', [("a", "2")]),
    ('local a, f = require("a").new(), function() end', [("a", "1")]),
    ('local a, b = require("a"), require("b")', [("a", "1"), ("b", "1")]),
    # Only a call is an import, not text that looks like one.
    ("local cmd = \"lua require('a')\"", []),
    ("local x = 1 -- require('a')", []),
    ("local x = {\n  -- require('a')\n}", []),
])
def test_each_require_call_is_recorded_once(tmp_path, src, expected):
    assert _imports(_extract(tmp_path, src + "\n")) == expected


@pytest.mark.parametrize("first, second", [
    ("M._go = function() a() end", "M.go = function() b() end"),
    ("M.go = function() b() end", "M._go = function() a() end"),
    ("function M._go() a() end", "M.go = function() b() end"),
    ("M = { _go = function() a() end }", "function M:go() b() end"),
])
def test_underscore_twins_keep_their_own_nodes(tmp_path, first, second):
    r = _extract(tmp_path, f"local a = function() end\nlocal b = function() end\n{first}\n{second}\n")
    ids = {n["label"].replace(":", "."): n["id"] for n in r["nodes"]}
    assert ids["M.go()"].endswith("_m_m_go") and ids["M._go()"] != ids["M.go()"]
    assert [(s.replace(":", "."), t) for s, t in _calls(r)] == [("M._go", "a"), ("M.go", "b")]


def test_plain_underscore_pair_follows_the_module_level_rule(tmp_path):
    statement = "local function _go() end\nlocal function go() end\n"
    assigned = "local _go = function() end\nlocal go = function() end\n"
    assert _extract(tmp_path, assigned) == _extract(tmp_path, statement)


def test_call_from_another_file(tmp_path):
    for name, src in {
        "utils.lua": "local utils = {}\nutils.notify = function() end\nreturn utils\n",
        "main.lua": 'local utils = require("utils")\nlocal run = function() utils.notify() end\n',
    }.items():
        (tmp_path / name).write_text(src, encoding="utf-8")
    r = extract([tmp_path / "main.lua", tmp_path / "utils.lua"], cache_root=tmp_path, parallel=False)
    assert _calls(r) == [("run", "utils.notify")]
