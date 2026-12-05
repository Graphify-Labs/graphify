"""`graphify callers --depth N` nests each caller's callers under that caller.

The walk recursed into every caller of the target while printing the FIRST call
row, so with two callers `a` and `b` both subtrees printed under `a` and `b`'s
own line came out empty: `from_b` read as a caller of `a`.
"""
from __future__ import annotations

import io
import json
from pathlib import Path

from graphify import terse
from graphify.terse import dispatch_terse

SRC = """\
def target():
    return 1


def a():
    return target()


def b():
    return target()


def from_a():
    return a()


def from_b():
    return b()
"""


def _graph(tmp_path: Path) -> str:
    src = tmp_path / "src"
    src.mkdir()
    (src / "m.py").write_text(SRC, encoding="utf-8")

    def node(nid, label, loc):
        return {"id": nid, "label": label, "source_file": "m.py",
                "source_location": loc, "file_type": "code"}

    def call(caller, callee, loc):
        return {"source": caller, "target": callee, "relation": "calls",
                "source_file": "m.py", "source_location": loc}

    graph = {
        "directed": True, "multigraph": False,
        "nodes": [node("m_target", "target()", "L1"), node("m_a", "a()", "L5"),
                  node("m_b", "b()", "L9"), node("m_from_a", "from_a()", "L13"),
                  node("m_from_b", "from_b()", "L17")],
        "links": [call("m_a", "m_target", "L6"), call("m_b", "m_target", "L10"),
                  call("m_from_a", "m_a", "L14"), call("m_from_b", "m_b", "L18")],
    }
    out = tmp_path / "graphify-out"
    out.mkdir()
    (out / ".graphify_root").write_text(str(src), encoding="utf-8")
    gp = out / "graph.json"
    gp.write_text(json.dumps(graph), encoding="utf-8")
    return str(gp)


def test_each_callers_subtree_prints_under_its_own_line(tmp_path, monkeypatch):
    monkeypatch.setattr(terse, "_run_rg", lambda *a, **k: [])
    out, err = io.StringIO(), io.StringIO()

    code = dispatch_terse("callers", ["target", "--depth", "2", "--graph", _graph(tmp_path)],
                          out=out, err=err)

    assert code == terse.EXIT_OK
    assert out.getvalue().splitlines() == [
        "m.py:6  a()",
        "  m.py:14  from_a()",
        "m.py:10  b()",
        "  m.py:18  from_b()",
        "rg agrees",
    ]
