"""A Kotlin `typealias` is a named type and must be extracted as a sourced node.

`typealias ClickHandler = (Int) -> Unit` parses as `type_alias`, which was in
neither `class_types` nor `function_types`, so the declaration was dropped. But
a property or parameter typed as the alias (`var onClick: ClickHandler?`,
`fun handler(h: ClickHandler)`) still ran the name `ClickHandler` through
`ensure_named_node`, which minted a *sourceless* stub and pointed the
`references` edge at it — even though the alias is declared in the same file.
That is a provenance violation (a real source-backed declaration losing to a
sourceless god node). Scala and TypeScript already model type aliases as nodes;
`type_alias` has an `identifier` name and no body, so adding it to the Kotlin
`class_types` emits a clean empty type node those references bind to.
"""
from pathlib import Path

from graphify.extract import extract


def _extract(tmp_path, body: str):
    (tmp_path / "m.kt").write_text(body)
    return extract([tmp_path / "m.kt"], cache_root=tmp_path, parallel=False)


def _node(r, label):
    return next((n for n in r["nodes"] if n.get("label") == label), None)


def test_typealias_is_a_sourced_node_not_a_sourceless_stub(tmp_path):
    r = _extract(
        tmp_path,
        "typealias ClickHandler = (Int) -> Unit\n"
        "class Button {\n"
        "    var onClick: ClickHandler? = null\n"
        "    fun handler(h: ClickHandler) { onClick = h }\n"
        "}\n",
    )
    alias = _node(r, "ClickHandler")
    assert alias is not None, "typealias declaration was dropped"
    assert alias.get("source_file"), (
        f"typealias ClickHandler is a sourceless god node: {alias}"
    )
    assert not any(
        (not n.get("source_file")) and n.get("label") == "ClickHandler"
        for n in r["nodes"]
    )
    refs_to_alias = {
        e["source"]
        for e in r["edges"]
        if e["relation"] == "references" and e["target"] == alias["id"]
    }
    assert refs_to_alias, "references to the typealias did not bind to it"


def test_typealias_emits_reference_edge_to_target_type(tmp_path):
    r = _extract(
        tmp_path,
        "class Repository\n"
        "typealias Repo = Repository\n"
        "class Service(val repo: Repository)\n",
    )
    repo = _node(r, "Repository")
    alias = _node(r, "Repo")
    service = _node(r, "Service")
    assert repo is not None and alias is not None and service is not None
    assert repo.get("source_file") and alias.get("source_file")

    alias_refs = [
        e for e in r["edges"]
        if e["relation"] == "references"
        and e["source"] == alias["id"]
        and e["target"] == repo["id"]
    ]
    assert alias_refs, f"expected references edge Repo -> Repository, got {r['edges']}"
    assert alias_refs[0]["confidence"] == "EXTRACTED"
    assert alias_refs[0]["source_location"] == "L2"

    service_refs = [
        e for e in r["edges"]
        if e["relation"] == "references"
        and e["source"] == service["id"]
        and e["target"] == repo["id"]
    ]
    assert service_refs, "existing Service -> Repository edge must remain intact"


def test_typealias_nullable_and_generic_targets_emit_reference_edges(tmp_path):
    r = _extract(
        tmp_path,
        "class Repository\n"
        "typealias OptRepo = Repository?\n"
        "typealias RepoList = List<Repository>\n",
    )
    repo = _node(r, "Repository")
    opt_repo = _node(r, "OptRepo")
    repo_list = _node(r, "RepoList")
    assert repo is not None and opt_repo is not None and repo_list is not None

    opt_refs = [
        e for e in r["edges"]
        if e["relation"] == "references"
        and e["source"] == opt_repo["id"]
        and e["target"] == repo["id"]
    ]
    assert opt_refs and opt_refs[0]["confidence"] == "EXTRACTED"
    assert opt_refs[0]["source_location"] == "L2"

    list_refs = [
        e for e in r["edges"]
        if e["relation"] == "references"
        and e["source"] == repo_list["id"]
        and e["target"] == repo["id"]
    ]
    assert list_refs and list_refs[0]["confidence"] == "EXTRACTED"
    assert list_refs[0]["source_location"] == "L3"
    assert list_refs[0].get("context") == "generic_arg"


def test_typealias_skips_qualified_type_params_and_self_reference(tmp_path):
    r = _extract(
        tmp_path,
        "class Repository\n"
        "class Box<T>\n"
        "typealias RemoteRepo = other.Repository\n"
        "typealias BoxAlias<T> = Box<T>\n"
        "typealias Self = Self\n",
    )
    remote = _node(r, "RemoteRepo")
    box_alias = _node(r, "BoxAlias")
    box = _node(r, "Box")
    self_alias = _node(r, "Self")
    assert remote is not None and box_alias is not None and box is not None and self_alias is not None

    assert not [
        e for e in r["edges"]
        if e["relation"] == "references" and e["source"] == remote["id"]
    ], "qualified typealias target must not bind to a local type or package segment"

    box_refs = [
        e for e in r["edges"]
        if e["relation"] == "references" and e["source"] == box_alias["id"]
    ]
    assert [e["target"] for e in box_refs] == [box["id"]]
    assert _node(r, "T") is None, "type parameter in scope must not mint a stub node"

    assert not [
        e for e in r["edges"]
        if e["relation"] == "references"
        and e["source"] == self_alias["id"]
        and e["target"] == self_alias["id"]
    ], "self-referencing typealias must not emit a self-edge"
