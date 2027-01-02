"""Regression coverage: bare calls in Java/C#/Scala/C++ must not bind to an unrelated class's method."""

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


def test_java_bare_call_does_not_bind_to_unrelated_class_method(tmp_path: Path) -> None:
    src = tmp_path / "App.java"
    src.write_text(
        "class Service {\n"
        "    void fetch() {}\n"
        "}\n"
        "class Caller {\n"
        "    void go() {\n"
        "        fetch();\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([src], root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = _owner_calls(result)
    assert (".go()", "Service.fetch()") not in calls


def test_java_bare_call_keeps_own_inherited_and_enclosing_methods(tmp_path: Path) -> None:
    src = tmp_path / "App.java"
    src.write_text(
        "class Base {\n"
        "    void inherited() {}\n"
        "}\n"
        "class Outer extends Base {\n"
        "    void outerMethod() {}\n"
        "    void own() {}\n"
        "    class Inner {\n"
        "        void run() {\n"
        "            outerMethod();\n"
        "            inherited();\n"
        "        }\n"
        "    }\n"
        "    void callOwn() {\n"
        "        own();\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([src], root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = _owner_calls(result)
    assert (".callOwn()", "Outer.own()") in calls
    assert (".run()", "Outer.outerMethod()") in calls
    assert (".run()", "Base.inherited()") in calls


def test_csharp_and_cpp_bare_calls_do_not_bind_to_unrelated_class_method(tmp_path: Path) -> None:
    cs = tmp_path / "App.cs"
    cs.write_text(
        "class Service {\n"
        "    public void Fetch() {}\n"
        "}\n"
        "class Caller {\n"
        "    public void Go() {\n"
        "        Fetch();\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    cpp = tmp_path / "app.cpp"
    cpp.write_text(
        "class Service {\n"
        "public:\n"
        "    void fetch() {}\n"
        "};\n"
        "void helper() {}\n"
        "void caller() {\n"
        "    fetch();\n"
        "    helper();\n"
        "}\n",
        encoding="utf-8",
    )
    cs_res = extract([cs], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert (".Go()", "Service.Fetch()") not in _owner_calls(cs_res)

    cpp_res = extract([cpp], root=tmp_path, cache_root=tmp_path, parallel=False)
    cpp_calls = _owner_calls(cpp_res)
    assert ("caller()", "Service.fetch()") not in cpp_calls
    assert ("caller()", "helper()") in cpp_calls


def test_scala_bare_call_does_not_bind_to_unrelated_class_method(tmp_path: Path) -> None:
    src = tmp_path / "App.scala"
    src.write_text(
        "class Service {\n"
        "  def fetch(): Unit = {}\n"
        "}\n"
        "class Caller {\n"
        "  def own(): Unit = {}\n"
        "  def go(): Unit = {\n"
        "    fetch()\n"
        "    own()\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([src], root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = _owner_calls(result)
    assert (".go()", "Service.fetch()") not in calls
    assert (".go()", "Caller.own()") in calls


def test_cpp_header_bare_call_does_not_bind_to_unrelated_class_method(tmp_path: Path) -> None:
    # Inline C++ methods commonly live in headers. The engine parses .h/.cu/.cuh
    # as tree_sitter_cpp, so the same-file method filter must cover them too, or
    # the stripped EXTRACTED edge reappears as an INFERRED one (#6358 tweak).
    src = tmp_path / "app.h"
    src.write_text(
        "class Service {\n"
        "public:\n"
        "    void fetch() {}\n"
        "};\n"
        "void helper() {}\n"
        "void caller() {\n"
        "    fetch();\n"
        "    helper();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([src], root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = _owner_calls(result)
    assert ("caller()", "Service.fetch()") not in calls
    assert ("caller()", "helper()") in calls
