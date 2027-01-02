"""`Service().fetch()`: a call on a new instance binds to the constructed type's method."""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract

SERVICES = """class UserService {
    init() {}
    func fetch() -> Int { return 1 }
}
class OtherService {
    func fetch() -> Int { return 2 }
}
struct Outer {
    struct Inner {
        func run() {}
    }
    struct Generic<T> {
        func run() {}
    }
}
struct Box<T> {
    func open() {}
}
"""


def _calls(tmp_path: Path, files: dict[str, str]) -> set[tuple[str, str, str]]:
    paths = []
    for name, text in files.items():
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    result = extract(paths, root=tmp_path, cache_root=tmp_path / "cache", parallel=False)
    label = {n["id"]: n["label"] for n in result["nodes"]}
    owner = {e["target"]: label.get(e["source"]) for e in result["edges"] if e["relation"] == "method"}
    return {(label[e["source"]], f"{owner[e['target']]}{label[e['target']]}", e["confidence"])
            for e in result["edges"] if e["relation"] == "calls" and e["target"] in owner}


@pytest.mark.parametrize("call, target", [
    ("UserService().fetch()", "UserService.fetch()"),
    ("OtherService().fetch()", "OtherService.fetch()"),
    ("let n = UserService().fetch() + 1", "UserService.fetch()"),
    ("return !UserService().fetch()", "UserService.fetch()"),
    ("Outer.Inner().run()", "Inner.run()"),
    ("Box<Int>().open()", "Box.open()"),
    ("Box<Array<Int>>().open()", "Box.open()"),
    ("Outer.Generic<Int>().run()", "Generic.run()"),
])
def test_call_on_new_instance_binds_to_its_type(tmp_path: Path, call: str, target: str) -> None:
    calls = _calls(tmp_path, {"Services.swift": SERVICES, "Main.swift": f"func go() {{\n    {call}\n}}\n"})
    assert ("go()", target, "INFERRED") in calls
    assert len(calls) == 1


def test_call_on_new_instance_in_the_same_file(tmp_path: Path) -> None:
    calls = _calls(tmp_path, {"One.swift": SERVICES + "func go() {\n    UserService().fetch()\n}\n"})
    assert calls == {("go()", "UserService.fetch()", "INFERRED")}


@pytest.mark.parametrize("call", [
    "makeService().fetch()",       # a function's result, not a construction
    "UserService().missing()",     # no such method
    "UnknownService().fetch()",    # a type the project does not declare
    "UserService().copy().fetch()",  # the receiver is what copy() returns
    "Box<Int>().missing()",          # generic type, no such method
    "UnknownBox<Int>().open()",      # generic type not declared in the project
    "makeBox<Int>().open()",         # lowercase callee, not a type
])
def test_receiver_that_names_no_method_binds_nothing(tmp_path: Path, call: str) -> None:
    calls = _calls(tmp_path, {"Services.swift": SERVICES, "Main.swift": f"func go() {{\n    {call}\n}}\n"})
    assert calls == set()


def test_same_named_types_bind_nothing(tmp_path: Path) -> None:
    calls = _calls(tmp_path, {
        "A.swift": "class Job {\n    func run() {}\n}\n",
        "B.swift": "class Job {\n    func run() {}\n}\n",
        "Main.swift": "func go() {\n    Job().run()\n}\n",
    })
    assert not any(source == "go()" for source, _, _ in calls)


def test_static_call_stays_extracted(tmp_path: Path) -> None:
    calls = _calls(tmp_path, {
        "Tool.swift": "enum Tool {\n    static func run() {}\n}\n",
        "Main.swift": "func go() {\n    Tool.run()\n}\n",
    })
    assert calls == {("go()", "Tool.run()", "EXTRACTED")}
