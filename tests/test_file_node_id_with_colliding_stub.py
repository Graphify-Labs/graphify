"""A file node keeps its canonical id when a symbol stub shares it (#6500).

An annotation naming an imported class whose name normalizes to the module stem
(``MinHash`` in ``minhash.py``) minted a sourceless stub with the bare id
``minhash``. That id is also the module's file node, so the disambiguation pass
treated the pair as two same-named symbols and salted the FILE node by its path,
renaming it ``minhash_py_minhash``. The file node is the anchor for ``contains``
and ``imports_from``, so its identity moved because an unrelated file added a
return annotation. The stub is salted instead, and the unique-stub rewire still
binds it to the class it labels.
"""

from graphify.extract import extract


def _file_node_ids(result, source_file):
    return [
        n["id"] for n in result["nodes"]
        if n.get("source_file") == source_file and n.get("label") == source_file
    ]


def test_file_node_id_survives_colliding_annotation_stub(tmp_path, monkeypatch):
    """`-> MinHash` in another file must not rename `minhash.py`'s file node."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "minhash.py").write_text(
        "class MinHash:\n    pass\n", encoding="utf-8"
    )
    (tmp_path / "u.py").write_text(
        "from minhash import MinHash\n\n\n"
        "def f() -> MinHash:\n"
        "    return MinHash()\n",
        encoding="utf-8",
    )
    r = extract([tmp_path / "u.py", tmp_path / "minhash.py"], root=tmp_path)
    assert _file_node_ids(r, "minhash.py") == ["minhash"]

    # The stub is still bound to the class it labels, not left dangling.
    class_ids = {n["id"] for n in r["nodes"] if n.get("label") == "MinHash"}
    assert class_ids == {"minhash_minhash"}
    targets = {e["target"] for e in r["edges"] if e["source"] == "u_f"}
    assert "minhash_minhash" in targets


def test_file_node_id_unchanged_without_a_colliding_name(tmp_path, monkeypatch):
    """Control: no collision, no salting either before or after the fix."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "mod.py").write_text(
        "class Widget:\n    pass\n", encoding="utf-8"
    )
    (tmp_path / "u.py").write_text(
        "from mod import Widget\n\n\n"
        "def f() -> Widget:\n"
        "    return Widget()\n",
        encoding="utf-8",
    )
    r = extract([tmp_path / "u.py", tmp_path / "mod.py"], root=tmp_path)
    assert _file_node_ids(r, "mod.py") == ["mod"]


def test_file_node_keeps_its_edges_when_a_stub_shares_its_id(tmp_path):
    """A file node keeps its own contains/imports edges, not just its id (#6504).

    Salting the stub used to leave the group out of ``ambiguous_ids``, so the pass
    treated the shared id as an unambiguous alias and moved every edge that named it
    onto the stub — the file node kept its canonical id but lost its edges, and the
    stub's later rewire handed them to the class node.
    """
    import json
    import shutil
    from pathlib import Path

    from graphify.paths import GRAPHIFY_OUT_NAME
    from graphify.watch import _rebuild_code

    package = Path(__file__).resolve().parent.parent / "graphify"
    for name in ("_minhash.py", "dedup.py", "cache.py"):
        shutil.copy(package / name, tmp_path / name)
    assert _rebuild_code(tmp_path, no_cluster=True, acquire_lock=False) is True

    graph = json.loads((tmp_path / GRAPHIFY_OUT_NAME / "graph.json").read_text(encoding="utf-8"))
    links = graph.get("links", graph.get("edges", []))
    file_ids = {
        n["id"] for n in graph["nodes"]
        if n.get("label") == "_minhash.py"
    }
    assert file_ids == {"minhash"}

    contains_from_file = [
        e for e in links
        if e.get("relation") == "contains" and e.get("source") in file_ids
    ]
    assert contains_from_file, "the file node lost its contains edges"

    # And the class node must not contain itself.
    assert not [
        e for e in links
        if e.get("relation") == "contains" and e.get("source") == e.get("target")
    ]


def test_file_node_keeps_its_id_when_the_stub_names_no_definition(tmp_path):
    """A stub whose name is defined nowhere must not take the file node's id.

    Nothing can bind the stub in this batch, so salting the file node only moves
    every edge that names the module onto a path-salted id. Salting the stub keeps
    the module's canonical id and its own references together (#6500 follow-up).
    """
    import json
    from pathlib import Path

    from graphify.paths import GRAPHIFY_OUT_NAME
    from graphify.watch import _rebuild_code

    (tmp_path / "minhash.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "u.py").write_text(
        "from minhash import MinHash\n\ndef f() -> MinHash:\n    return MinHash()\n",
        encoding="utf-8",
    )
    assert _rebuild_code(tmp_path, no_cluster=True, acquire_lock=False) is True

    graph = json.loads((tmp_path / GRAPHIFY_OUT_NAME / "graph.json").read_text(encoding="utf-8"))
    ids = {node["id"] for node in graph["nodes"]}
    assert "minhash" in ids
    assert not [nid for nid in ids if nid.startswith("minhash_py")]
