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
