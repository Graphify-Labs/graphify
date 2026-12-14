"""A changed-files rebuild must give a re-extracted SDC template the same ids and edges as a full build.

A Single Directory Component keeps `card.twig` beside `card.scss`, so both collapse to one `card`
file id and disambiguation salts them apart. A changed-files rebuild re-extracts only the edited
file, so the collision with its unchanged sibling was invisible: the template kept the bare id, its
includes pointed at bare ids that no node carries, and the unchanged templates that include it
pointed at the salted id the rebuild had just evicted.
"""
from __future__ import annotations

import json
from pathlib import Path

from graphify.watch import _rebuild_code


def _write(root: Path, rel: str, body: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")
    return p


def _theme(tmp_path: Path) -> Path:
    root = tmp_path / "mytheme"
    _write(root, "mytheme.info.yml", "name: My Theme\ntype: theme\n")
    _write(root, "components/atoms/link/link.twig", "<a></a>\n")
    _write(root, "components/atoms/link/link.scss", ".mt-link { color: red; }\n")
    _write(root, "components/molecules/card/card.twig", "{% include 'mytheme:link' %}\n")
    _write(root, "components/molecules/card/card.scss", ".mt-card { color: blue; }\n")
    _write(root, "templates/page.html.twig", "{% include 'mytheme:card' %}\n")
    return root


def _rebuild(root: Path, changed: list[Path] | None = None) -> None:
    assert _rebuild_code(
        root,
        changed_paths=changed,
        no_cluster=True,
        acquire_lock=False,
        force=True,
    ) is True


def _shape(root: Path) -> tuple[set, set, int]:
    """File-node ids, file-to-file template edges, and edges that land on a pathless node."""
    graph = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in graph["nodes"]}
    file_ids = {n["id"] for n in graph["nodes"]
                if n.get("source_file") and Path(n["source_file"]).name == n.get("label")}
    edges, pathless = set(), 0
    for e in graph.get("links", graph.get("edges", [])):
        if e.get("relation") not in ("includes", "embeds"):
            continue
        src, tgt = nodes.get(e["source"], {}), nodes.get(e["target"], {})
        if not tgt.get("source_file"):
            pathless += 1
            continue
        edges.add((src.get("source_file"), e["relation"], tgt.get("source_file")))
    return file_ids, edges, pathless


def test_changed_template_keeps_its_ids_and_include_edges(tmp_path):
    root = _theme(tmp_path)
    _rebuild(root)
    full_ids, full_edges, full_pathless = _shape(root)
    assert ("components/molecules/card/card.twig", "includes", "components/atoms/link/link.twig") in full_edges
    assert ("templates/page.html.twig", "includes", "components/molecules/card/card.twig") in full_edges
    assert full_pathless == 0

    card = root / "components/molecules/card/card.twig"
    card.write_text(card.read_text(encoding="utf-8") + "{# edited #}\n", encoding="utf-8")
    _rebuild(root, [card])

    ids, edges, pathless = _shape(root)
    assert pathless == 0
    assert edges == full_edges
    assert ids == full_ids


def test_component_added_between_rebuilds_resolves_on_the_next_one(tmp_path):
    """`graphify watch` rebuilds in one process, so the first build's SDC index must not outlive it."""
    root = tmp_path / "mytheme"
    _write(root, "mytheme.info.yml", "name: My Theme\ntype: theme\n")
    page = _write(root, "templates/page.html.twig", "{% include 'mytheme:card' %}\n")
    _rebuild(root)
    _, edges, _ = _shape(root)
    page_to_card = ("templates/page.html.twig", "includes", "components/molecules/card/card.twig")
    assert page_to_card not in edges

    card = _write(root, "components/molecules/card/card.twig", "<article></article>\n")
    page.write_text(page.read_text(encoding="utf-8") + "{# edited #}\n", encoding="utf-8")
    _rebuild(root, [card, page])

    _, edges, _ = _shape(root)
    assert page_to_card in edges


def test_changed_stylesheet_does_not_break_its_template(tmp_path):
    root = _theme(tmp_path)
    _rebuild(root)
    full_ids, full_edges, _ = _shape(root)

    scss = root / "components/molecules/card/card.scss"
    scss.write_text(scss.read_text(encoding="utf-8") + "// edited\n", encoding="utf-8")
    _rebuild(root, [scss])

    ids, edges, pathless = _shape(root)
    assert pathless == 0
    assert edges == full_edges
    assert ids == full_ids


def test_stamped_include_lands_on_its_own_colliding_template(tmp_path):
    """`a/b.twig` and `a_b.twig` share one file id; each include must keep the file it resolved to."""
    root = tmp_path / "site"
    _write(root, "templates/a/b.twig", "<b></b>\n")
    _write(root, "templates/a_b.twig", "<ab></ab>\n")
    _write(root, "templates/one.html.twig", "{% include 'a/b.twig' %}\n")
    _write(root, "templates/two.html.twig", "{% include 'a_b.twig' %}\n")
    _rebuild(root)

    _, edges, pathless = _shape(root)
    assert pathless == 0
    assert ("templates/one.html.twig", "includes", "templates/a/b.twig") in edges
    assert ("templates/two.html.twig", "includes", "templates/a_b.twig") in edges


def test_one_template_including_two_colliding_templates_keeps_both(tmp_path):
    root = tmp_path / "site"
    _write(root, "templates/a/b.twig", "<b></b>\n")
    _write(root, "templates/a_b.twig", "<ab></ab>\n")
    _write(root, "templates/page.html.twig", "{% include 'a/b.twig' %}\n{% include 'a_b.twig' %}\n")
    _rebuild(root)

    _, edges, pathless = _shape(root)
    assert pathless == 0
    assert ("templates/page.html.twig", "includes", "templates/a/b.twig") in edges
    assert ("templates/page.html.twig", "includes", "templates/a_b.twig") in edges


def test_unchanged_includer_picks_up_a_component_added_later(tmp_path):
    """Twig resolves against other files, so an unchanged includer must not replay a cached stub."""
    root = tmp_path / "mytheme"
    _write(root, "mytheme.info.yml", "name: My Theme\ntype: theme\n")
    _write(root, "templates/page.html.twig", "{% include 'mytheme:card' %}\n")
    _rebuild(root)

    _write(root, "components/molecules/card/card.twig", "<article></article>\n")
    _rebuild(root)

    _, edges, _ = _shape(root)
    assert ("templates/page.html.twig", "includes", "components/molecules/card/card.twig") in edges


def _template_edges(root: Path) -> set:
    """Every template edge as (source file, relation, target file or target label)."""
    graph = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in graph["nodes"]}
    edges = set()
    for e in graph.get("links", graph.get("edges", [])):
        if e.get("relation") not in ("includes", "embeds", "extends", "imports_macro", "uses_template"):
            continue
        src, tgt = nodes.get(e["source"], {}), nodes.get(e["target"], {})
        edges.add((src.get("source_file"), e["relation"], tgt.get("source_file") or tgt.get("label")))
    return edges


def test_deleting_a_composed_template_keeps_each_child_edge_like_a_full_build(tmp_path):
    """An unchanged child must be re-extracted when the template it extends, embeds or imports is deleted."""
    root = tmp_path / "site"
    base = _write(root, "templates/base.html.twig", "{% block content %}{% endblock %}\n")
    _write(root, "templates/page.html.twig", "{% extends 'base.html.twig' %}\n")
    _write(root, "templates/teaser.html.twig", "{% embed 'base.html.twig' %}{% endembed %}\n")
    _write(root, "templates/form.html.twig", "{% import 'base.html.twig' as forms %}\n")
    _write(root, "templates/card.html.twig", "{% use 'base.html.twig' %}\n")
    _rebuild(root)

    base.unlink()
    _rebuild(root, [base])
    incremental = _template_edges(root)

    _rebuild(root)
    full = _template_edges(root)

    for child, relation in (("page", "extends"), ("teaser", "embeds"),
                            ("form", "imports_macro"), ("card", "uses_template")):
        assert any(s == f"templates/{child}.html.twig" and r == relation for s, r, _ in full), relation
    assert incremental == full
