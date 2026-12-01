from graphify.build import build_from_json
from graphify.extract import extract


def test_inline_and_reference_markdown_links_use_scan_root(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    source = docs / "index.md"
    source.write_text(
        "[guide](/docs/Guide%20Page.md#setup)\n\n"
        "[home][root]\n\n[root]: /README.md\n\n"
        f"[absolute](<{(docs / 'local.md').as_posix()}>)\n\n"
        "[relative](sibling.md)\n",
        encoding="utf-8",
    )
    paths = [source]
    for name in ("docs/Guide Page.md", "README.md", "docs/local.md", "docs/sibling.md"):
        path = tmp_path / name
        path.write_text(f"# {path.stem}\n", encoding="utf-8")
        paths.append(path)
    graph = build_from_json(extract(paths, root=tmp_path, cache_root=tmp_path,
                                    parallel=False), root=tmp_path, directed=True)
    assert {
        graph.nodes[target]["source_file"]
        for _, target, edge in graph.edges("docs_index", data=True)
        if edge["relation"] == "references"
    } == {"docs/Guide Page.md", "README.md", "docs/local.md", "docs/sibling.md"}
