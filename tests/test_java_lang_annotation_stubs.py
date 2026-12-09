"""`java.lang` annotations leave no sourceless stub; same-named project ones keep their edge (#5920).

`@Override`, `@Deprecated` and the other annotations `java.lang` declares are
seen by every Java file without an import. Each became a `references` edge to a
sourceless stub, so every overriding method in the corpus pointed at one
`Override` node. A project annotation with one of those names (declared in the
file, in its package, or imported) is a real symbol and must keep its edge, so
the stubs are dropped only after resolution has had its chance.
"""
from __future__ import annotations

import os
from pathlib import Path

from graphify.extract import extract

_NOISE = {"Override", "Deprecated", "SuppressWarnings", "FunctionalInterface",
          "SafeVarargs", "java.lang.Override"}


def _extract(tmp_path, files: dict[str, str]):
    for name, body in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    old = os.getcwd()
    try:
        os.chdir(tmp_path)
        return extract([Path(n) for n in files], cache_root=tmp_path / "cache")
    finally:
        os.chdir(old)


def _attribute_targets(r) -> dict[str, set[tuple[str, str]]]:
    """method label -> {(target label, target source_file)} over attribute edges."""
    nodes = {n["id"]: n for n in r["nodes"]}
    out: dict[str, set[tuple[str, str]]] = {}
    for e in r["edges"]:
        if e["relation"] == "references" and e.get("context") == "attribute":
            src = nodes[e["source"]]["label"].strip(".()")
            tgt = nodes.get(e["target"], {})
            out.setdefault(src, set()).add((tgt.get("label", e["target"]), tgt.get("source_file", "")))
    return out


def test_java_lang_annotations_leave_no_stub(tmp_path):
    r = _extract(tmp_path, {"src/demo/Impl.java": (
        "package demo;\n"
        "@interface Audited {}\n"
        "@Deprecated\n"
        "@SuppressWarnings(\"unchecked\")\n"
        "class Impl extends Base {\n"
        "    @Override\n"
        "    public String name() { return \"x\"; }\n"
        "    @java.lang.Override @SafeVarargs @Audited\n"
        "    final void all(String... xs) {}\n"
        "    @org.junit.Test\n"
        "    void check() {}\n"
        "}\n"
        "@FunctionalInterface\n"
        "interface Fn { void run(); }\n"
    )})
    assert not {n.get("label") for n in r["nodes"] if not n.get("source_file")} & _NOISE
    targets = _attribute_targets(r)
    assert not {label for ts in targets.values() for label, _ in ts} & _NOISE
    assert ("Audited", "src/demo/Impl.java") in targets["all"]
    assert any("Test" in label for label, _ in targets["check"])


def test_project_annotations_named_like_java_lang_keep_their_edge(tmp_path):
    """Same-package declaration, explicit import, and a declaration in the file
    itself all shadow `java.lang`, so each must link to its declaration."""
    r = _extract(tmp_path, {
        "src/other/Deprecated.java": "package other;\npublic @interface Deprecated {}\n",
        "src/demo/Override.java": "package demo;\npublic @interface Override {}\n",
        "src/demo/Use.java": (
            "package demo;\n"
            "import other.Deprecated;\n"
            "@interface SuppressWarnings {}\n"
            "class Use {\n"
            "    @Override void a() {}\n"
            "    @Deprecated void b() {}\n"
            "    @SuppressWarnings void c() {}\n"
            "    @FunctionalInterface void d() {}\n"
            "}\n"
        ),
    })
    targets = _attribute_targets(r)
    assert targets["a"] == {("Override", "src/demo/Override.java")}
    assert targets["b"] == {("Deprecated", "src/other/Deprecated.java")}
    assert targets["c"] == {("SuppressWarnings", "src/demo/Use.java")}
    # No project `FunctionalInterface`: that one is java.lang's, so no edge.
    assert "d" not in targets
