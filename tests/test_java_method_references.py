"""A Java method reference (`svc::run`) is an `indirect_call` to the method (#5920).

Only `method_invocation` and `new` were read as calls, so a method used only as
`.map(this::build)` or `schedule(svc::tick)` had no caller in the graph. The
receiver is typed as it is for `svc.tick()`; one that cannot be typed, and a name
with several overloads (a reference has no argument list), bind nothing.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract

_SVC = """package demo;
public class Svc extends Base {
    public static final Svc INSTANCE = new Svc();
    public static Svc create() { return INSTANCE; }
    public void tick() { }
    public static void stat() { }
    public void over(String a) { }
    public void over(String a, int n) { }
}
"""
_BASE = """package demo;
public class Base {
    protected Svc inheritedSvc;
    public void up() { }
}
"""


def _links(tmp_path: Path, files: dict[str, str]) -> list[tuple[str, str, str, dict]]:
    """``(caller, relation, Owner.method, edge)`` for every call-like edge."""
    paths = []
    for name, body in files.items():
        path = tmp_path / name
        path.write_text(body, encoding="utf-8")
        paths.append(path)
    result = extract(paths, cache_root=tmp_path / "graphify-out")
    label = {n["id"]: n["label"].strip(".()") for n in result["nodes"]}
    owner = {e["target"]: label[e["source"]] for e in result["edges"] if e["relation"] == "method"}
    return [
        (label[e["source"]], e["relation"], f"{owner.get(e['target'])}.{label[e['target']]}", e)
        for e in result["edges"] if e["relation"] in ("calls", "indirect_call")
    ]


def _refs(tmp_path: Path, members: str) -> set[str]:
    caller = "package demo;\npublic class Caller extends Base {\n" + members + "\n}\n"
    links = _links(tmp_path, {"Svc.java": _SVC, "Base.java": _BASE, "Caller.java": caller})
    return {target for c, relation, target, _ in links if c == "go" and relation == "indirect_call"}


@pytest.mark.parametrize("members, target", [
    ("void run() { } void go() { exec(this::run); }", "Caller.run"),
    ("void go() { exec(super::up); }", "Base.up"),
    ("private Svc svc; void go() { exec(svc::tick); }", "Svc.tick"),
    ("private Svc svc; void go() { exec(this.svc::tick); }", "Svc.tick"),
    ("void go() { exec(inheritedSvc::tick); }", "Svc.tick"),
    ("void go(Svc s) { exec(s::tick); }", "Svc.tick"),
    ("void go() { Svc s = new Svc(); Runnable r = s::tick; }", "Svc.tick"),
    ("Runnable go(Svc s) { return s::tick; }", "Svc.tick"),
    ("void go() { exec(Svc::stat); }", "Svc.stat"),
    ("void go() { exec(Svc::tick); }", "Svc.tick"),
    ("void go() { exec(demo.Svc::stat); }", "Svc.stat"),
    ("static class In { static void deep() { } } void go() { exec(Caller.In::deep); }", "In.deep"),
    ("void go() { exec(Svc::<String>stat); }", "Svc.stat"),
    ("void go() { exec(new Svc()::tick); }", "Svc.tick"),
    ("void go() { exec(Svc.create()::tick); }", "Svc.tick"),
    ("void go() { exec(Svc.INSTANCE::tick); }", "Svc.tick"),
    ("void go(Svc s) { exec(s::up); }", "Base.up"),
    ("void go(Svc s) { run(() -> exec(s::tick)); }", "Svc.tick"),
])
def test_a_method_reference_reaches_the_method(tmp_path: Path, members: str, target: str):
    assert target in _refs(tmp_path, members)


def test_a_generic_type_receiver_names_its_type(tmp_path: Path):
    links = _links(tmp_path, {
        "Box.java": "class Box<T> { void open() { } }\n",
        "Use.java": "class Use { void go() { exec(Box<String>::open); } }\n",
    })
    assert ("go", "indirect_call", "Box.open") in {link[:3] for link in links}


def test_a_qualified_type_names_the_class_of_that_package(tmp_path: Path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    links = _links(tmp_path, {
        "a/Svc.java": "package com.a;\npublic class Svc { public static void stat() { } }\n",
        "b/Svc.java": "package com.b;\npublic class Svc { public static void stat() { } }\n",
        "Use.java": "package use;\nclass Use { void go() { exec(com.b.Svc::stat); } }\n",
    })
    [(_, relation, target, edge)] = links
    assert (relation, target) == ("indirect_call", "Svc.stat")
    assert edge["target"].endswith("b_svc_svc_stat")


def test_a_qualified_generic_type_receiver(tmp_path: Path):
    links = _links(tmp_path, {
        "Box.java": "package demo;\npublic class Box<T> { public void open() { } }\n",
        "Use.java": "package use;\nclass Use { void go() { exec(demo.Box<String>::open); } }\n",
    })
    assert ("go", "indirect_call", "Box.open") in {link[:3] for link in links}


@pytest.mark.parametrize("members", [
    # Overloads: no argument list says which one.
    "void go(Svc s) { exec(s::over); }",
    # A constructor is not a method of that name.
    "void go() { exec(Svc::new); exec(int[]::new); }",
    # The receiver's type is unknown, or declares no such method.
    "void go() { var s = unknown(); exec(s::tick); }",
    "void go(Svc s) { exec(s::missing); }",
    "void go(String s) { exec(s::tick); }",
    # A local named like the field hides it.
    "private Svc svc; void go() { String svc = null; exec(svc::tick); }",
    # A local, parameter or field named like the package hides it.
    "void go() { Other demo = null; exec(demo.Svc::stat); }",
    "void go(Other demo) { exec(demo.Svc::stat); }",
    "private Other demo; void go() { exec(demo.Svc::stat); }",
    # A package that declares no such class.
    "void go() { exec(other.Svc::stat); }",
])
def test_an_undecided_method_reference_binds_nothing(tmp_path: Path, members: str):
    assert _refs(tmp_path, members) == set()


def test_the_edge_is_inferred_and_marked_as_a_method_reference(tmp_path: Path):
    links = _links(tmp_path, {
        "A.java": "class A {\n  void run() { }\n  void go() {\n    exec(this::run);\n  }\n}\n",
    })
    [(_, relation, target, edge)] = links
    assert (relation, target) == ("indirect_call", "A.run")
    assert edge["confidence"] == "INFERRED" and edge["confidence_score"] == 0.85
    assert edge["context"] == "method_reference"
    assert edge["source_location"] == "L4"


def test_a_direct_call_to_the_same_method_wins(tmp_path: Path):
    links = _links(tmp_path, {
        "Svc.java": _SVC, "Base.java": _BASE,
        "Use.java": "package demo;\nclass Use { void go(Svc s) { exec(s::tick); s.tick(); } }\n",
    })
    assert [link[1] for link in links if link[2] == "Svc.tick"] == ["calls"]
