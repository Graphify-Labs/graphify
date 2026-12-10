"""Tests for the Twig template extractor (graphify/extractors/twig.py)."""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract_twig


def _write(root: Path, rel: str, body: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")
    return p


def _rel_targets(r, relation: str) -> set[str]:
    """Readable name of every target reached by *relation*.

    A reference that resolved to another file has no node here (that file owns
    its own), so its name comes from the edge's ``target_file`` stamp; an
    unresolved one is named by its stub node.
    """
    lab = {n["id"]: n["label"] for n in r["nodes"]}
    out = set()
    for e in r["edges"]:
        if e["relation"] != relation:
            continue
        if "target_file" in e:
            out.add(Path(e["target_file"]).name)
        else:
            out.add(lab.get(e["target"], e["target"]))
    return out


def _target_files(r, relation: str) -> set[str]:
    return {e["target_file"] for e in r["edges"]
            if e["relation"] == relation and "target_file" in e}


def _theme(tmp_path: Path) -> Path:
    """A minimal Drupal theme: info.yml root plus two SDC components."""
    root = tmp_path / "mytheme"
    _write(root, "mytheme.info.yml", "name: My Theme\ntype: theme\n")
    _write(root, "components/atoms/icon/icon.twig", "<i></i>\n")
    _write(root, "components/molecules/card/card.twig", "<article></article>\n")
    return root


# --- Drupal SDC dialect -----------------------------------------------------

def test_sdc_include_resolves_to_the_component_template(tmp_path):
    root = _theme(tmp_path)
    page = _write(root, "templates/page.html.twig",
                  "{% include 'mytheme:card' with { title: 'x' } only %}\n")

    r = extract_twig(page)

    assert _rel_targets(r, "includes") == {"card.twig"}
    # Resolved to the real file, not a stub keyed on the raw 'mytheme:card'.
    assert _target_files(r, "includes") == {
        str((root / "components/molecules/card/card.twig").resolve())
    }


@pytest.mark.parametrize("order", [list, lambda paths: list(reversed(list(paths)))],
                         ids=["walk-order", "reversed"])
def test_duplicate_sdc_name_resolves_independent_of_filesystem_order(tmp_path, monkeypatch, order):
    """Two components named `card` must resolve to the same one however the
    filesystem orders the directory walk."""
    root = _theme(tmp_path)
    _write(root, "components/atoms/card/card.twig", "<div></div>\n")
    page = _write(root, "templates/page.html.twig", "{% include 'mytheme:card' %}\n")

    real_rglob = Path.rglob
    monkeypatch.setattr(Path, "rglob",
                        lambda self, pattern: order(real_rglob(self, pattern)))

    r = extract_twig(page)

    assert _target_files(r, "includes") == {
        str((root / "components/atoms/card/card.twig").resolve())
    }


def test_sdc_embed_and_extends_get_their_own_relations(tmp_path):
    root = _theme(tmp_path)
    page = _write(root, "templates/page.html.twig",
                  "{% extends 'mytheme:card' %}\n"
                  "{% embed 'mytheme:icon' %}{% endembed %}\n")

    r = extract_twig(page)

    assert _rel_targets(r, "extends") == {"card.twig"}
    assert _rel_targets(r, "embeds") == {"icon.twig"}


def test_unknown_component_still_emits_an_edge_to_a_stub(tmp_path):
    root = _theme(tmp_path)
    page = _write(root, "templates/page.html.twig",
                  "{% include 'mytheme:nope' %}\n")

    r = extract_twig(page)

    # The include is a fact of the source even when the target is not in the
    # corpus, so the edge stays and the raw reference becomes the label.
    assert _rel_targets(r, "includes") == {"mytheme:nope"}


def test_include_of_a_foreign_provider_is_not_resolved_locally(tmp_path):
    root = _theme(tmp_path)
    # `othertheme` has no othertheme.info.yml anywhere up the tree, so the
    # component index of *this* theme must not be consulted for it.
    page = _write(root, "templates/page.html.twig",
                  "{% include 'othertheme:card' %}\n")

    r = extract_twig(page)

    assert _rel_targets(r, "includes") == {"othertheme:card"}


# --- plain-path / Symfony dialect -------------------------------------------

def test_path_reference_resolves_against_the_templates_root(tmp_path):
    root = tmp_path / "app"
    _write(root, "templates/layout.html.twig", "<html></html>\n")
    page = _write(root, "templates/pages/home.html.twig",
                  "{% extends 'layout.html.twig' %}\n")

    r = extract_twig(page)

    assert _rel_targets(r, "extends") == {"layout.html.twig"}
    assert _target_files(r, "extends") == {
        str((root / "templates/layout.html.twig").resolve())
    }


def test_unknown_namespace_stays_a_stub_even_with_a_same_named_local_file(tmp_path):
    root = tmp_path / "app"
    _write(root, "templates/parts/nav.html.twig", "<nav></nav>\n")
    page = _write(root, "templates/home.html.twig",
                  "{% include '@Shared/parts/nav.html.twig' %}\n")

    r = extract_twig(page)

    # `@Shared` maps to a directory configured outside the template, so a local
    # file of the same name is no evidence that it is the one Twig loads.
    assert _target_files(r, "includes") == set()
    assert _rel_targets(r, "includes") == {"@Shared/parts/nav.html.twig"}


def test_namespace_of_the_templates_own_drupal_extension_resolves(tmp_path):
    root = tmp_path / "mytheme"
    _write(root, "mytheme.info.yml", "name: My Theme\ntype: theme\n")
    _write(root, "templates/parts/nav.html.twig", "<nav></nav>\n")
    page = _write(root, "templates/layout/page.html.twig",
                  "{% include '@mytheme/parts/nav.html.twig' %}\n")

    r = extract_twig(page)

    # Drupal maps `@<extension>` to `<extension>/templates`.
    assert _target_files(r, "includes") == {
        str((root / "templates/parts/nav.html.twig").resolve())
    }


def test_parent_segment_inside_the_loader_root_resolves(tmp_path):
    root = tmp_path / "app"
    _write(root, "templates/layout.html.twig", "<html></html>\n")
    _write(root, "templates/partials/nav.html.twig", "<nav></nav>\n")
    page = _write(root, "templates/home.html.twig",
                  "{% extends 'partials/../layout.html.twig' %}\n"
                  "{% include '/partials/nav.html.twig' %}\n")

    r = extract_twig(page)

    # Twig's loader accepts both: `..` that stays under the root, and a leading `/`.
    assert _target_files(r, "extends") == {
        str((root / "templates/layout.html.twig").resolve())
    }
    assert _rel_targets(r, "includes") == {"nav.html.twig"}


def test_parent_segment_above_the_loader_root_stays_a_stub(tmp_path):
    root = tmp_path / "app"
    _write(root, "layout.html.twig", "<html></html>\n")
    page = _write(root, "templates/home.html.twig",
                  "{% extends '../layout.html.twig' %}\n")

    r = extract_twig(page)

    # Twig refuses this name at render time ("outside configured directories").
    assert _target_files(r, "extends") == set()
    assert _rel_targets(r, "extends") == {"../layout.html.twig"}


def test_method_named_like_a_function_is_not_a_reference(tmp_path):
    root = _theme(tmp_path)
    page = _write(root, "templates/page.html.twig",
                  "{{ image.source('large') }}\n{{ form.include('mytheme:card') }}\n")

    r = extract_twig(page)

    # `obj.source(...)` is an attribute call; Twig functions never follow a `.`.
    assert not [e for e in r["edges"] if e["relation"] == "includes"]


def test_include_function_form_is_extracted(tmp_path):
    root = _theme(tmp_path)
    page = _write(root, "templates/page.html.twig",
                  "{{ include('mytheme:icon') }}\n")

    r = extract_twig(page)

    assert _rel_targets(r, "includes") == {"icon.twig"}


# --- comments ---------------------------------------------------------------

def test_usage_examples_in_docblocks_are_not_dependencies(tmp_path):
    """A component's own docblock routinely shows how to include it.

    Reading that as a real tag gave the component an include edge to itself,
    which is both wrong and a self-loop in the built graph.
    """
    root = _theme(tmp_path)
    card = root / "components/molecules/card/card.twig"
    card.write_text(
        "{#\n"
        " * Card component.\n"
        " *\n"
        " * Usage:\n"
        " *   {% include 'mytheme:card' with { title: 'Hello' } %}\n"
        " #}\n"
        "<article>{% include 'mytheme:icon' %}</article>\n",
        encoding="utf-8",
    )

    r = extract_twig(card)

    assert _rel_targets(r, "includes") == {"icon.twig"}
    file_nid = r["nodes"][0]["id"]
    assert not [e for e in r["edges"] if e["target"] == file_nid], "self-loop"


def test_comment_stripping_preserves_line_numbers(tmp_path):
    root = _theme(tmp_path)
    page = _write(root, "templates/page.html.twig",
                  "{# a\nmultiline\ncomment #}\n"
                  "{% include 'mytheme:icon' %}\n")

    r = extract_twig(page)

    location = next(e["source_location"] for e in r["edges"]
                    if e["relation"] == "includes")
    assert location == "L4"


# --- misc -------------------------------------------------------------------

def test_repeated_include_of_one_component_is_a_single_edge(tmp_path):
    root = _theme(tmp_path)
    page = _write(root, "templates/page.html.twig",
                  "{% include 'mytheme:card' %}\n"
                  "{% include 'mytheme:card' %}\n")

    r = extract_twig(page)

    assert len([e for e in r["edges"] if e["relation"] == "includes"]) == 1


def test_blocks_and_attached_libraries(tmp_path):
    root = _theme(tmp_path)
    page = _write(root, "templates/page.html.twig",
                  "{{ attach_library('mytheme/global') }}\n"
                  "{% block content %}{% endblock %}\n")

    r = extract_twig(page)

    assert _rel_targets(r, "defines_block") == {"content"}
    assert _rel_targets(r, "attaches_library") == {"mytheme/global"}


def test_every_edge_is_extracted_with_full_confidence(tmp_path):
    root = _theme(tmp_path)
    page = _write(root, "templates/page.html.twig",
                  "{% include 'mytheme:card' %}\n")

    r = extract_twig(page)

    assert r["edges"], "expected at least one edge"
    for e in r["edges"]:
        assert e["confidence"] == "EXTRACTED"
        assert e["confidence_score"] == 1.0


def test_resolved_reference_stamps_target_file(tmp_path):
    """The stamp is what lets the target canonicalize to the real file node.

    Without it the target keeps an absolute-path-derived id that matches no node
    in the merged graph, and every template->template edge silently drops
    (#2211, the same failure fixed for Python imports and markdown refs).
    """
    root = _theme(tmp_path)
    page = _write(root, "templates/page.html.twig",
                  "{% include 'mytheme:card' %}\n")

    r = extract_twig(page)

    edge = next(e for e in r["edges"] if e["relation"] == "includes")
    assert edge["target_file"] == str(
        (root / "components/molecules/card/card.twig").resolve())


def test_unresolved_reference_is_left_dangling(tmp_path):
    root = _theme(tmp_path)
    page = _write(root, "templates/page.html.twig",
                  "{% include 'mytheme:nope' %}\n")

    r = extract_twig(page)

    edge = next(e for e in r["edges"] if e["relation"] == "includes")
    # No file to canonicalize onto, so no stamp — mirrors markdown's
    # existence-gated behavior for links to nonexistent docs.
    assert "target_file" not in edge


def test_unreadable_file_reports_an_error(tmp_path):
    assert "error" in extract_twig(tmp_path / "missing.twig")


def test_tilde_whitespace_modifier_is_extracted(tmp_path):
    root = _theme(tmp_path)
    page = _write(root, "templates/page.html.twig",
                  "{%~ include 'mytheme:card' ~%}\n{%~ block body %}{% endblock %}\n")

    r = extract_twig(page)

    assert _rel_targets(r, "includes") == {"card.twig"}
    assert _rel_targets(r, "defines_block") == {"body"}


def test_namespaced_override_of_a_base_template_is_not_a_self_loop(tmp_path):
    root = tmp_path / "subtheme"
    _write(root, "subtheme.info.yml", "name: Sub\n")
    override = _write(root, "templates/block/block.html.twig",
                      "{% extends '@classy/block/block.html.twig' %}\n")

    r = extract_twig(override)

    # The parent lives in the base theme, outside the scan; never the override itself.
    assert _target_files(r, "extends") == set()
    assert _rel_targets(r, "extends") == {"@classy/block/block.html.twig"}


def test_base_theme_namespace_skips_the_subthemes_own_override(tmp_path):
    root = tmp_path / "subtheme"
    _write(root, "subtheme.info.yml", "name: Sub\n")
    _write(root, "templates/block/block.html.twig", "<div></div>\n")
    variant = _write(root, "templates/block/block--system.html.twig",
                     "{% extends '@classy/block/block.html.twig' %}\n")

    r = extract_twig(variant)

    # The parent is classy's block.html.twig, not the subtheme's override of it.
    assert _target_files(r, "extends") == set()
    assert _rel_targets(r, "extends") == {"@classy/block/block.html.twig"}


@pytest.mark.parametrize("tag", ["verbatim", "raw"])
def test_verbatim_and_raw_blocks_are_literal_text(tmp_path, tag):
    root = _theme(tmp_path)
    body = ("{% TAG %}\n{% include 'mytheme:card' %}\n{{ attach_library('mytheme/card') }}\n{% endTAG %}\n"
            "{%- TAG -%}{{ include('mytheme:card') }}{%- endTAG -%}\n"
            "{% include 'mytheme:icon' %}\n").replace("TAG", tag)
    page = _write(root, "templates/docs.html.twig", body)

    r = extract_twig(page)

    # Twig prints a verbatim block as text, so an example inside it is no dependency.
    assert _rel_targets(r, "includes") == {"icon.twig"}
    assert _rel_targets(r, "attaches_library") == set()
    include = next(e for e in r["edges"] if e["relation"] == "includes")
    assert include["source_location"] == "L6"


def test_references_inside_twig_strings_are_text(tmp_path):
    root = _theme(tmp_path)
    page = _write(root, "templates/help.html.twig",
                  "{{ \"{% include 'mytheme:card' %}\" }}\n"
                  "{% set tip = 'Try {{ include(\"mytheme:card\") }} and {{ attach_library(\"mytheme/card\") }}' %}\n"
                  "<p>Don't skip it.</p>\n"
                  "{% include 'mytheme:icon' %}\n")

    r = extract_twig(page)

    # A string inside a Twig tag is printed text; a quote in the HTML is not a string.
    assert _rel_targets(r, "includes") == {"icon.twig"}
    assert _rel_targets(r, "attaches_library") == set()
    include = next(e for e in r["edges"] if e["relation"] == "includes")
    assert include["source_location"] == "L4"


def test_two_colliding_targets_in_one_template_keep_both_edges(tmp_path):
    root = tmp_path / "site"
    _write(root, "templates/a/b.twig", "<b></b>\n")
    _write(root, "templates/a_b.twig", "<ab></ab>\n")
    page = _write(root, "templates/page.html.twig",
                  "{% include 'a/b.twig' %}\n{% include 'a_b.twig' %}\n")

    r = extract_twig(page)

    # `a/b.twig` and `a_b.twig` share one id; each edge keeps its own stamp.
    assert _target_files(r, "includes") == {
        str((root / "templates/a/b.twig").resolve()),
        str((root / "templates/a_b.twig").resolve()),
    }


def test_twig_and_sass_files_stay_out_of_the_javascript_symbol_pass(tmp_path):
    from graphify.extractors.models import _SymbolResolutionFacts
    from graphify.extractors.resolution import _collect_js_symbol_resolution_facts

    _write(tmp_path, "util.js", "export function helper() { return 1; }\n")
    # A JavaScript template parses as valid JS, so it would yield real import facts.
    twig = _write(tmp_path, "app.js.twig",
                  "import { helper } from './util.js';\nhelper();\n{% if debug %}console.log(1);{% endif %}\n")
    scss = _write(tmp_path, "main.scss", "@use 'tokens';\n")
    facts = _SymbolResolutionFacts()

    _collect_js_symbol_resolution_facts([twig, scss], facts)

    assert facts.imports == []
    assert facts.uses == []


def test_templates_root_wins_over_a_same_named_sibling(tmp_path):
    root = tmp_path / "app"
    _write(root, "templates/layout.html.twig", "<root></root>\n")
    _write(root, "templates/pages/layout.html.twig", "<sibling></sibling>\n")
    page = _write(root, "templates/pages/home.html.twig",
                  "{% extends 'layout.html.twig' %}\n")

    r = extract_twig(page)

    # Twig resolves names against its loader roots, not the current template's folder.
    assert _target_files(r, "extends") == {
        str((root / "templates/layout.html.twig").resolve())
    }
