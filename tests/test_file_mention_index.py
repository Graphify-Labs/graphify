from graphify import build as builder


def test_file_mentions_do_not_rescan_all_file_nodes(monkeypatch):
    size = 100
    calls = 0
    original = builder._is_file_node_label

    def counted(label, source):
        nonlocal calls
        calls += 1
        return original(label, source)

    monkeypatch.setattr(builder, "_is_file_node_label", counted)
    files = [
        {"id": f"file{i}", "label": f"f{i}.py", "source_file": f"src/pkg/f{i}.py",
         "file_type": "code", "_origin": "ast"}
        for i in range(size)
    ]
    mentions = [
        {"id": f"mention{i}", "label": f"pkg/f{i}.py", "source_file": "notes.md",
         "file_type": "document"}
        for i in range(size)
    ]
    graph = builder.build_from_json({"nodes": files + mentions, "edges": []})
    assert set(graph) == {n["id"] for n in files}
    assert calls < 4 * size
    calls = 0
    assert builder._lost_saved_semantic_nodes(mentions, files) == []
    assert calls < 4 * size
