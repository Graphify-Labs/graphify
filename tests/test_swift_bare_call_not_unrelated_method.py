"""Regression coverage: Swift bare calls must not bind to an unrelated same-file class method."""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def _owner_calls(result: dict) -> set[tuple[str, str]]:
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    owners = {e["target"]: labels[e["source"]] for e in result["edges"] if e["relation"] == "method"}
    return {
        (labels[e["source"]], f"{owners[e['target']]}{labels[e['target']]}" if e["target"] in owners else labels[e["target"]])
        for e in result["edges"]
        if e.get("relation") == "calls"
    }


def test_swift_bare_call_does_not_bind_to_unrelated_class_method(tmp_path: Path) -> None:
    app_swift = tmp_path / "app.swift"
    app_swift.write_text(
        "class Other {\n"
        "    func run() {}\n"
        "}\n"
        "class Base {\n"
        "    func inherited() {}\n"
        "}\n"
        "class Sub: Base {\n"
        "    func own() {}\n"
        "    func callMembers() {\n"
        "        own()\n"
        "        inherited()\n"
        "        run()\n"
        "    }\n"
        "}\n"
        "func freeCaller() {\n"
        "    run()\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([app_swift], root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = _owner_calls(result)
    assert (".callMembers()", "Sub.own()") in calls
    assert (".callMembers()", "Base.inherited()") in calls
    assert ("freeCaller()", "Other.run()") not in calls
    assert (".callMembers()", "Other.run()") not in calls


def test_swift_bare_call_prefers_free_function_over_later_method(tmp_path: Path) -> None:
    app_swift = tmp_path / "app.swift"
    app_swift.write_text(
        "func run() {}\n"
        "class Other {\n"
        "    func run() {}\n"
        "    func callSelf() {\n"
        "        self.run()\n"
        "    }\n"
        "}\n"
        "func freeCaller() {\n"
        "    run()\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([app_swift], root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = _owner_calls(result)
    assert ("freeCaller()", "run()") in calls
    assert ("freeCaller()", "Other.run()") not in calls
    assert (".callSelf()", "Other.run()") in calls
