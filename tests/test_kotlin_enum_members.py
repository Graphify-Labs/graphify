"""Regression coverage for Kotlin method calls on enum constants."""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def test_kotlin_enum_constant_calls_resolve_across_files(tmp_path: Path) -> None:
    status = tmp_path / "Status.kt"
    status.write_text(
        "enum class Status {\n"
        "    OK, ERR;\n"
        "    fun log() {}\n"
        "}\n",
        encoding="utf-8",
    )
    caller = tmp_path / "Main.kt"
    caller.write_text(
        "fun valid() { Status.OK.log() }\n"
        "fun missing() { Status.NOPE.log() }\n",
        encoding="utf-8",
    )

    result = extract([status, caller], root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {
        (labels.get(e["source"]), labels.get(e["target"]))
        for e in result["edges"]
        if e.get("relation") == "calls"
    }
    assert ("valid()", ".log()") in calls
    assert ("missing()", ".log()") not in calls


def test_kotlin_package_qualified_enum_calls_and_ambiguity_guard(tmp_path: Path) -> None:
    pkg_a = tmp_path / "a"
    pkg_b = tmp_path / "b"
    pkg_a.mkdir()
    pkg_b.mkdir()
    status_a = pkg_a / "Status.kt"
    status_a.write_text(
        "package a\n"
        "enum class Status {\n"
        "    OK;\n"
        "    fun logA() {}\n"
        "    fun shared() {}\n"
        "}\n",
        encoding="utf-8",
    )
    status_b = pkg_b / "Status.kt"
    status_b.write_text(
        "package b\n"
        "enum class Status {\n"
        "    OK;\n"
        "    fun shared() {}\n"
        "}\n",
        encoding="utf-8",
    )
    caller = tmp_path / "Main.kt"
    caller.write_text(
        "fun qualified() { a.Status.OK.logA() }\n"
        "fun badConst() { a.Status.NOPE.logA() }\n"
        "fun ambiguous() { Status.OK.shared() }\n",
        encoding="utf-8",
    )

    result = extract([status_a, status_b, caller], root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {
        (labels.get(e["source"]), labels.get(e["target"]))
        for e in result["edges"]
        if e.get("relation") == "calls"
    }
    assert ("qualified()", ".logA()") in calls
    assert ("badConst()", ".logA()") not in calls
    assert ("ambiguous()", ".shared()") not in calls
