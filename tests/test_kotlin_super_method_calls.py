"""Regression coverage for Kotlin `super.method()` call resolution."""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def test_kotlin_super_method_calls_resolve_across_files_without_self_loop(tmp_path: Path) -> None:
    grand = tmp_path / "GrandBase.kt"
    grand.write_text(
        "open class GrandBase {\n"
        "    open fun grandOnly() {}\n"
        "}\n",
        encoding="utf-8",
    )
    base = tmp_path / "KBase.kt"
    base.write_text(
        "open class KBase : GrandBase() {\n"
        "    open fun init() {}\n"
        "    fun baseOnly() {}\n"
        "}\n",
        encoding="utf-8",
    )
    sub = tmp_path / "KSub.kt"
    sub.write_text(
        "class KSub : KBase() {\n"
        "    override fun init() {\n"
        "        super.init()\n"
        "        super.baseOnly()\n"
        "        super.grandOnly()\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([grand, base, sub], root=tmp_path, cache_root=tmp_path, parallel=False)
    by_id = {n["id"]: n for n in result["nodes"]}
    calls = {
        (by_id[e["source"]]["source_file"], by_id[e["source"]]["label"],
         by_id[e["target"]]["source_file"], by_id[e["target"]]["label"])
        for e in result["edges"]
        if e.get("relation") == "calls"
    }
    assert ("KSub.kt", ".init()", "KBase.kt", ".init()") in calls
    assert ("KSub.kt", ".init()", "KBase.kt", ".baseOnly()") in calls
    assert ("KSub.kt", ".init()", "GrandBase.kt", ".grandOnly()") in calls
    assert ("KSub.kt", ".init()", "KSub.kt", ".init()") not in calls


def test_kotlin_super_method_calls_fail_closed_on_unknown_or_ambiguous_bases(tmp_path: Path) -> None:
    a_kt = tmp_path / "A.kt"
    a_kt.write_text("interface A {\n    fun dup() {}\n}\n", encoding="utf-8")
    b_kt = tmp_path / "B.kt"
    b_kt.write_text("interface B {\n    fun dup() {}\n}\n", encoding="utf-8")
    c_kt = tmp_path / "C.kt"
    c_kt.write_text(
        "class C : A, B {\n"
        "    override fun dup() {\n"
        "        super.dup()\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    orphan = tmp_path / "Orphan.kt"
    orphan.write_text(
        "class Orphan : MissingBase() {\n"
        "    fun run() {\n"
        "        super.nope()\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([a_kt, b_kt, c_kt, orphan], root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = [e for e in result["edges"] if e.get("relation") == "calls"]
    assert calls == []
