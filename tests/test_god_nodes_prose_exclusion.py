"""god_nodes ranks code abstractions; prose nodes must not compete.

A Markdown document's title node accumulates a backlink from every
heading and file the document mentions. In a real code graph that put
"Registro de cambios — <project>" at #7 of the architectural-hub
ranking, above most of the domain model. god_nodes now applies the
file_type exclusion (document / paper / image) the rest of analyze.py
already uses for prose and media.
"""
import networkx as nx

from graphify.analyze import god_nodes


def _graph():
    G = nx.Graph()
    G.add_node("doc_title", label="Registro de cambios — Proyecto",
               file_type="document", source_file="docs/REGISTRO.md")
    G.add_node("manga", label="Manga", file_type="code",
               source_file="domain/Manga.kt")
    G.add_node("source", label="Source", file_type="code",
               source_file="domain/Source.kt")
    # The document title is the most connected node in the graph.
    for i in range(6):
        G.add_node(f"mention_{i}", label=f"mention_{i}", file_type="code",
                   source_file=f"src/m{i}.kt")
        G.add_edge("doc_title", f"mention_{i}")
    G.add_edge("manga", "source")
    G.add_edge("manga", "mention_0")
    G.add_edge("source", "mention_1")
    return G


def test_document_node_is_not_a_god_node():
    result = god_nodes(_graph(), top_n=10)
    labels = [r["label"] for r in result]
    assert "Registro de cambios — Proyecto" not in labels
    assert "Manga" in labels and "Source" in labels


def test_code_ranking_is_unchanged():
    result = god_nodes(_graph(), top_n=2)
    assert [r["label"] for r in result] == ["Manga", "Source"]
