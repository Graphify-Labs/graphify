from graphify.cache import check_semantic_cache, save_semantic_cache


def test_unattributed_edge_round_trips_with_a_single_owner(tmp_path):
    first = tmp_path / "a.md"
    second = tmp_path / "b.md"
    first.write_text("# A\n", encoding="utf-8")
    second.write_text("# B\n", encoding="utf-8")
    nodes = [
        {"id": nid, "label": nid, "source_file": sf}
        for nid, sf in [("one", str(first)), ("two", "a.md"), ("other", "b.md"),
                        ("shared", "a.md"), ("shared", "b.md")]
    ]
    edges = [
        {"source": "one", "target": target, "relation": "references",
         "confidence": "EXTRACTED"}
        for target in ("two", "other", "shared", "missing")
    ]
    assert save_semantic_cache(nodes, edges, root=tmp_path,
                               allowed_source_files=[first, second]) == 2
    _, replayed, _, misses = check_semantic_cache([str(first), str(second)], root=tmp_path)
    assert not misses
    assert [(e["source"], e["target"], e["source_file"]) for e in replayed] == [
        ("one", "two", str(first)),
    ]
    assert all("source_file" not in e for e in edges)
