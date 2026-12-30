"""Indirect dispatch via assignment + return references — #1566 slice 2.

A function bound to a name (`cb = handler`) or returned from a factory
(`def make(): return handler`) is a real reference. It is emitted under `indirect_call`
via the shared resolve-and-emit guard. The VALUE side only -- the assignment TARGET is a
new local binding, not a reference -- so the shadow guard still holds: a param or local
named on the RHS is the local, not the module fn. The negatives pin that the false edges
#1565 fixed do not come back.
"""
import io

import networkx as nx
import pytest

from graphify.affected import affected_nodes
from graphify.extract import extract, extract_python
from graphify.terse import TerseGraph, _edge_sites, cmd_callers


def _extract(tmp_path, src):
    (tmp_path / "m.py").write_text(src)
    r = extract_python(tmp_path / "m.py")
    nid = {n["label"].rstrip("()"): n["id"] for n in r["nodes"]}
    return r, nid


def _ind(r):
    return {(e["source"], e["target"]) for e in r["edges"] if e["relation"] == "indirect_call"}


ASSIGN_RETURN = '''\
def handler(): ...
def other(): ...

def bind():
    cb = handler        # assignment reference
    return cb

def make():
    return other        # return reference
'''


def test_assignment_and_return_emit_indirect_call(tmp_path):
    r, nid = _extract(tmp_path, ASSIGN_RETURN)
    ind = _ind(r)
    assert (nid["bind"], nid["handler"]) in ind
    assert (nid["make"], nid["other"]) in ind
    calls = {(e["source"], e["target"]) for e in r["edges"] if e["relation"] == "calls"}
    assert (nid["bind"], nid["handler"]) not in calls     # not in the precise relation
    for e in r["edges"]:
        if e["relation"] == "indirect_call":
            assert e["context"] in ("assignment", "return") and e["confidence"] == "INFERRED"


MULTI = '''\
def f(): ...
def g(): ...

def via():
    a, b = f, g        # tuple-unpack assignment (expression_list RHS)
    return a
'''


def test_multiple_assignment_emits_for_each(tmp_path):
    r, nid = _extract(tmp_path, MULTI)
    ind = _ind(r)
    assert (nid["via"], nid["f"]) in ind and (nid["via"], nid["g"]) in ind


MODULE_ALIAS = '''\
def handler(): ...

CALLBACK = handler      # module-level alias / re-export
'''


def test_module_level_assignment_emits_indirect_call(tmp_path):
    r, nid = _extract(tmp_path, MODULE_ALIAS)
    assert (nid["m.py"], nid["handler"]) in _ind(r)


def test_assignment_feeds_affected(tmp_path):
    r, nid = _extract(tmp_path, ASSIGN_RETURN)
    g = nx.DiGraph()
    for n in r["nodes"]:
        g.add_node(n["id"], **n)
    for e in r["edges"]:
        g.add_edge(e["source"], e["target"], **e)
    affected = {h.node_id for h in affected_nodes(g, nid["handler"])}
    assert nid["bind"] in affected


# ── negatives: the inverted-shadow trap (must not reintroduce #1565's false edges) ──

PARAM_SHADOW = '''\
def handler(): ...

def via(handler):
    cb = handler        # `handler` is a PARAMETER, not the module fn
    return handler
'''


def test_param_shadow_emits_nothing(tmp_path):
    r, nid = _extract(tmp_path, PARAM_SHADOW)
    assert all(t != nid["handler"] for _s, t in _ind(r))


LOCAL_SHADOW = '''\
def handler(): ...

def via():
    handler = object()  # local DATA binding shadows the module fn
    cb = handler        # `handler` here is the local, not the module fn
    return handler
'''


def test_local_shadow_emits_nothing(tmp_path):
    r, nid = _extract(tmp_path, LOCAL_SHADOW)
    assert all(t != nid["handler"] for _s, t in _ind(r))


NON_CALLABLE = '''\
def handler(): ...

def via():
    cb = TIMEOUT        # TIMEOUT is not a callable def
    return cb
'''


def test_non_callable_value_emits_nothing(tmp_path):
    r, _nid = _extract(tmp_path, NON_CALLABLE)
    assert _ind(r) == set()


@pytest.mark.parametrize(("statement", "context"), [
    ("return callback", "return"),
    ("saved = callback", "assignment"),
])
@pytest.mark.parametrize("decoy", [False, True])
def test_imported_alias_value_resolves_to_its_callable(tmp_path, statement, context, decoy):
    helper = tmp_path / "handlers.py"
    helper.write_text("def handler(): pass\n", encoding="utf-8")
    caller = tmp_path / "caller.py"
    caller.write_text(
        "from handlers import handler as callback\n"
        f"def real():\n    {statement}\n"
        f"def shadow(callback):\n    {statement}\n",
        encoding="utf-8",
    )
    paths = [caller, helper]
    if decoy:
        unrelated = tmp_path / "unrelated.py"
        unrelated.write_text("def callback(): pass\ndef handler(): pass\n", encoding="utf-8")
        paths.append(unrelated)
    cold = extract(paths, root=tmp_path, cache_root=tmp_path, parallel=False)
    replay = extract(paths, root=tmp_path, cache_root=tmp_path, parallel=False)
    incremental = extract(
        [caller], root=tmp_path, cache_root=tmp_path, parallel=False,
        resolution_context_nodes=[node for node in cold["nodes"] if node["source_file"] != "caller.py"],
        resolution_context_edges=[edge for edge in cold["edges"] if edge["source_file"] != "caller.py"],
    )
    nodes = {node["id"]: node for node in cold["nodes"]}
    for data in (cold, replay, incremental):
        assert [
            (nodes[edge["source"]]["label"], nodes[edge["target"]]["source_file"],
             edge["relation"], edge["context"], edge["confidence"], _edge_sites(edge))
            for edge in data["edges"]
            if edge["relation"] in ("calls", "indirect_call") and edge["source_file"] == "caller.py"
        ] == [("real()", "handlers.py", "indirect_call", context, "INFERRED", [("caller.py", 3)])]
    if not decoy:
        out = io.StringIO()
        assert cmd_callers(TerseGraph({**cold, "links": cold["edges"]}, tmp_path), "handler", 1, out, io.StringIO()) == 0
        assert "caller.py:3  real()" in out.getvalue()


@pytest.mark.parametrize("binding", [
    "from absent import handler as callback\n",
    "from handlers import handler as callback\ncallback = 123\n",
    "from handlers import payload as callback\n",
])
def test_unresolved_rebound_or_data_alias_does_not_bind_unrelated_callback(tmp_path, binding):
    helper = tmp_path / "handlers.py"
    helper.write_text(
        "def handler(): pass\npayload = 123\nclass Owner:\n    def payload(self): pass\n",
        encoding="utf-8",
    )
    unrelated = tmp_path / "unrelated.py"
    unrelated.write_text("def callback(): pass\n", encoding="utf-8")
    caller = tmp_path / "caller.py"
    caller.write_text(binding + "def factory():\n    return callback\n", encoding="utf-8")
    data = extract([caller, helper, unrelated], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert not _ind(data)


def test_module_import_only_applies_after_binding_and_outside_local_import_scope(tmp_path):
    helper = tmp_path / "handlers.py"
    helper.write_text("def handler(): pass\n", encoding="utf-8")
    other = tmp_path / "other.py"
    other.write_text("def handler(): pass\n", encoding="utf-8")
    caller = tmp_path / "caller.py"
    caller.write_text(
        "before = callback\n"
        "from handlers import handler as callback\n"
        "after = callback\n"
        "def shadow():\n"
        "    from other import handler as callback\n"
        "    return callback\n"
        "def factory():\n"
        "    return callback\n",
        encoding="utf-8",
    )
    data = extract([caller, helper, other], root=tmp_path, cache_root=tmp_path, parallel=False)
    nodes = {node["id"]: node for node in data["nodes"]}
    assert {
        (nodes[edge["target"]]["source_file"], site)
        for edge in data["edges"] if edge["relation"] == "indirect_call"
        for _, site in _edge_sites(edge)
    } == {("handlers.py", 3), ("handlers.py", 8)}
