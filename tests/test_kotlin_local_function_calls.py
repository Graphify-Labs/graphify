"""Calls made by a Kotlin local function belong to its enclosing function.

A local function (`suspend fun runPass(...)` inside another function's
body) gets no node of its own. walk_calls stopped at its boundary, so
every call it made vanished — in Mihonfix that lost the only call from
the migration search to the pool-ranking step, a gap visible only
because `graphify callers` cross-checks the graph against ripgrep.
The engine now walks a local declaration's children with the enclosing
caller (the same treatment untracked JS closures and C block-scope
definitions already got), while tracked members keep their boundary.
"""
from graphify.extract import extract

SOURCE = b"""package test

fun helper(x: Int): Int = x

class Pool {
    fun outer(): Int {
        fun localPass(): Int = helper(1)
        return localPass()
    }

    fun member(): Int = helper(2)
}
"""
# line 7 is `fun localPass(): Int = helper(1)`; line 11 is member's call.


def _extract(tmp_path):
    p = tmp_path / "Pool.kt"
    p.write_bytes(SOURCE)
    return extract([str(p)], root=tmp_path)


def test_local_function_call_is_attributed_to_the_enclosing_function(tmp_path):
    result = _extract(tmp_path)
    labels = [n["label"] for n in result["nodes"]]
    assert not any("localPass" in label for label in labels), labels
    outer = next(n for n in result["nodes"] if n["label"] == ".outer()")
    helper = next(n for n in result["nodes"] if n["label"] == "helper()")
    hits = [
        e for e in result["edges"]
        if e["source"] == outer["id"] and e["target"] == helper["id"]
        and e["relation"] == "calls"
    ]
    assert hits, result["edges"]
    assert any(e["source_location"] == "L7" for e in hits), hits


def test_member_function_keeps_its_own_calls(tmp_path):
    result = _extract(tmp_path)
    member = next(n for n in result["nodes"] if n["label"] == ".member()")
    helper = next(n for n in result["nodes"] if n["label"] == "helper()")
    hits = [
        e for e in result["edges"]
        if e["source"] == member["id"] and e["target"] == helper["id"]
        and e["relation"] == "calls"
    ]
    assert any(e["source_location"] == "L11" for e in hits), hits
