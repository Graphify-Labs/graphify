"""Tests for the SCSS/Sass extractor (graphify/extractors/scss.py)."""
from __future__ import annotations

from pathlib import Path

from graphify.extract import extract_scss


def _write(root: Path, rel: str, body: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")
    return p


def _rel_targets(r, relation: str) -> set[str]:
    """Readable name of every target reached by *relation*.

    An import that resolved to another stylesheet has no node here (that file
    owns its own), so its name comes from the edge's ``target_file`` stamp; an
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


# --- module graph -----------------------------------------------------------

def test_use_resolves_through_the_partial_convention(tmp_path):
    _write(tmp_path, "tokens/_breakpoints.scss", "$tablet: 768px;\n")
    sheet = _write(tmp_path, "tokens/all.scss", "@use 'breakpoints';\n")

    r = extract_scss(sheet)

    assert _rel_targets(r, "imports") == {"_breakpoints.scss"}
    assert _target_files(r, "imports") == {
        str((tmp_path / "tokens/_breakpoints.scss").resolve())
    }


def test_use_resolves_through_the_index_convention(tmp_path):
    _write(tmp_path, "tokens/colors/_index.scss", "$red: #f00;\n")
    sheet = _write(tmp_path, "tokens/all.scss", "@use 'colors';\n")

    r = extract_scss(sheet)

    assert _rel_targets(r, "imports") == {"_index.scss"}


def test_use_with_an_alias_and_a_relative_path(tmp_path):
    _write(tmp_path, "tokens/_mixins.scss", "@mixin visually-hidden { }\n")
    sheet = _write(tmp_path, "components/card.scss",
                   "@use '../tokens/mixins' as mx;\n")

    r = extract_scss(sheet)

    assert _rel_targets(r, "imports") == {"_mixins.scss"}


def test_import_accepts_a_comma_separated_list(tmp_path):
    _write(tmp_path, "_a.scss", "")
    _write(tmp_path, "_b.scss", "")
    sheet = _write(tmp_path, "main.scss", "@import 'a', 'b';\n")

    r = extract_scss(sheet)

    assert _rel_targets(r, "imports") == {"_a.scss", "_b.scss"}


def test_builtin_sass_modules_stay_stubs(tmp_path):
    sheet = _write(tmp_path, "main.scss", "@use 'sass:math';\n")

    r = extract_scss(sheet)

    # A real dependency, but not a file in the corpus.
    assert _rel_targets(r, "imports") == {"sass:math"}


# --- mixin graph ------------------------------------------------------------

def test_mixin_definition_and_use_share_one_node(tmp_path):
    definer = _write(tmp_path, "_mixins.scss", "@mixin button-reset { border: 0; }\n")
    user = _write(tmp_path, "card.scss", "@use 'mixins' as mx;\n"
                                         ".c { @include mx.button-reset; }\n")

    defined = extract_scss(definer)
    used = extract_scss(user)

    def_edge = next(e for e in defined["edges"] if e["relation"] == "defines_mixin")
    use_edge = next(e for e in used["edges"] if e["relation"] == "uses_mixin")
    # The namespace is the consumer's local alias; the definition carries the
    # bare name, so both sides must key on the bare name to connect.
    assert def_edge["target"] == use_edge["target"]


def test_unnamespaced_include_also_links(tmp_path):
    sheet = _write(tmp_path, "card.scss", "@mixin focus-ring { }\n"
                                          ".c { @include focus-ring; }\n")

    r = extract_scss(sheet)

    assert _rel_targets(r, "defines_mixin") == {"focus-ring"}
    assert _rel_targets(r, "uses_mixin") == {"focus-ring"}


def test_include_at_rule_is_not_mistaken_for_import(tmp_path):
    sheet = _write(tmp_path, "card.scss", ".c { @include focus-ring; }\n")

    r = extract_scss(sheet)

    assert not [e for e in r["edges"] if e["relation"] == "imports"]


# --- design-token graph -----------------------------------------------------

def test_token_definition_and_use_share_one_node(tmp_path):
    definer = _write(tmp_path, "_tokens.scss", ":root { --spacing-05: 16px; }\n")
    user = _write(tmp_path, "card.scss", ".c { padding: var(--spacing-05, 16px); }\n")

    defined = extract_scss(definer)
    used = extract_scss(user)

    def_edge = next(e for e in defined["edges"] if e["relation"] == "defines_token")
    use_edge = next(e for e in used["edges"] if e["relation"] == "uses_token")
    assert def_edge["target"] == use_edge["target"]
    assert _rel_targets(defined, "defines_token") == {"--spacing-05"}


def test_nested_var_fallback_counts_both_tokens(tmp_path):
    sheet = _write(tmp_path, "card.scss",
                   ".c { color: var(--brand, var(--fallback)); }\n")

    r = extract_scss(sheet)

    assert _rel_targets(r, "uses_token") == {"--brand", "--fallback"}


def test_repeated_token_use_is_a_single_edge(tmp_path):
    sheet = _write(tmp_path, "card.scss",
                   ".a { margin: var(--spacing-05); }\n"
                   ".b { padding: var(--spacing-05); }\n"
                   ".c { gap: var(--spacing-05); }\n")

    r = extract_scss(sheet)

    assert len([e for e in r["edges"] if e["relation"] == "uses_token"]) == 1


# --- comments ---------------------------------------------------------------

def test_commented_out_rules_are_ignored(tmp_path):
    _write(tmp_path, "_real.scss", "")
    _write(tmp_path, "_ghost.scss", "")
    sheet = _write(tmp_path, "main.scss",
                   "// @use 'ghost';\n"
                   "/* @use 'ghost';\n"
                   "   @include ghost-mixin; */\n"
                   "@use 'real';\n")

    r = extract_scss(sheet)

    assert _rel_targets(r, "imports") == {"_real.scss"}
    assert not [e for e in r["edges"] if e["relation"] == "uses_mixin"]


def test_rules_inside_strings_are_not_dependencies(tmp_path):
    _write(tmp_path, "_real.scss", "")
    sheet = _write(tmp_path, "main.scss",
                   ".a::before { content: \"@include ghost\"; }\n"
                   ".b::before { content: '@import \"phantom\"'; }\n"
                   ".c::before { content: \"var(--ghost-token)\"; }\n"
                   ".d::before { content: \"\\\"@include escaped\"; }\n"
                   "@include real-mixin;\n"
                   "@use 'real';\n")

    r = extract_scss(sheet)

    # A `content` string is printed text, so a rule inside it is no dependency.
    assert _rel_targets(r, "uses_mixin") == {"real-mixin"}
    assert _rel_targets(r, "imports") == {"_real.scss"}
    assert _rel_targets(r, "uses_token") == set()


def test_double_slash_inside_a_string_is_not_a_comment(tmp_path):
    _write(tmp_path, "_real.scss", "")
    sheet = _write(tmp_path, "main.scss",
                   ".a::before { content: \"a//b\"; } @include after-string;\n"
                   ".b { background: url('img//x.png'); --after-url: 1px; }\n"
                   ".c { color: red; } // @include commented-out\n"
                   "@use 'real';\n")

    r = extract_scss(sheet)

    # A `//` inside a string is text, so the rules after it on that line still count.
    assert _rel_targets(r, "uses_mixin") == {"after-string"}
    assert _rel_targets(r, "defines_token") == {"--after-url"}
    assert _rel_targets(r, "imports") == {"_real.scss"}


def test_two_colliding_imports_in_one_sheet_keep_both_edges(tmp_path):
    _write(tmp_path, "a/b.scss", "")
    _write(tmp_path, "a_b.scss", "")
    sheet = _write(tmp_path, "main.scss", "@import 'a/b.scss', 'a_b.scss';\n")

    r = extract_scss(sheet)

    assert _target_files(r, "imports") == {
        str((tmp_path / "a/b.scss").resolve()),
        str((tmp_path / "a_b.scss").resolve()),
    }


def test_protocol_slashes_are_not_treated_as_a_comment(tmp_path):
    sheet = _write(tmp_path, "main.scss",
                   ".c { background: url(https://example.com/a.png); "
                   "color: var(--brand); }\n")

    r = extract_scss(sheet)

    # `//` inside the URL must not blank the rest of the line.
    assert _rel_targets(r, "uses_token") == {"--brand"}


def test_protocol_relative_urls_are_not_treated_as_a_comment(tmp_path):
    sheet = _write(tmp_path, "main.scss",
                   "@import \"//fonts.example.com/css\";\n"
                   ".c { background: url(//cdn.example.com/a.png); "
                   "color: var(--brand); }\n")

    r = extract_scss(sheet)

    # A protocol-relative import stays a stub, and the rest of its line survives.
    assert _rel_targets(r, "imports") == {"//fonts.example.com/css"}
    assert _rel_targets(r, "uses_token") == {"--brand"}


def test_comment_stripping_preserves_line_numbers(tmp_path):
    _write(tmp_path, "_real.scss", "")
    sheet = _write(tmp_path, "main.scss",
                   "/* a\n   multiline\n   comment */\n"
                   "@use 'real';\n")

    r = extract_scss(sheet)

    location = next(e["source_location"] for e in r["edges"]
                    if e["relation"] == "imports")
    assert location == "L4"


# --- misc -------------------------------------------------------------------

def test_every_edge_is_extracted_with_full_confidence(tmp_path):
    sheet = _write(tmp_path, "card.scss", ".c { padding: var(--spacing-05); }\n")

    r = extract_scss(sheet)

    assert r["edges"], "expected at least one edge"
    for e in r["edges"]:
        assert e["confidence"] == "EXTRACTED"
        assert e["confidence_score"] == 1.0


def test_resolved_import_stamps_target_file(tmp_path):
    """Without the stamp the import target never canonicalizes onto the real
    stylesheet node and the edge silently drops from the merged graph (#2211)."""
    _write(tmp_path, "tokens/_breakpoints.scss", "$tablet: 768px;\n")
    sheet = _write(tmp_path, "tokens/all.scss", "@use 'breakpoints';\n")

    r = extract_scss(sheet)

    edge = next(e for e in r["edges"] if e["relation"] == "imports")
    assert edge["target_file"] == str(
        (tmp_path / "tokens/_breakpoints.scss").resolve())


def test_unresolved_import_is_left_dangling(tmp_path):
    sheet = _write(tmp_path, "main.scss", "@use 'sass:math';\n")

    r = extract_scss(sheet)

    edge = next(e for e in r["edges"] if e["relation"] == "imports")
    assert "target_file" not in edge


def test_token_and_mixin_edges_are_never_stamped(tmp_path):
    """Token and mixin nodes are file-independent by design — they are shared
    across every consumer, so they must not be pinned to one file."""
    sheet = _write(tmp_path, "card.scss",
                   "@mixin m { }\n.c { @include m; color: var(--brand); }\n")

    r = extract_scss(sheet)

    for e in r["edges"]:
        if e["relation"] in {"uses_token", "defines_token",
                             "uses_mixin", "defines_mixin"}:
            assert "target_file" not in e


def test_unreadable_file_reports_an_error(tmp_path):
    assert "error" in extract_scss(tmp_path / "missing.scss")


def test_indented_sass_import_ends_at_the_line(tmp_path):
    _write(tmp_path, "_base.sass", "body\n  margin: 0\n")
    sheet = _write(tmp_path, "main.sass",
                   "@use 'base'\nbody\n  font-family: \"Inter\"\n  content: \"x\"\n")

    r = extract_scss(sheet)

    assert _rel_targets(r, "imports") == {"_base.sass"}


def test_use_with_configuration_imports_only_the_module(tmp_path):
    _write(tmp_path, "_config.scss", "$font-family: serif !default;\n")
    sheet = _write(tmp_path, "main.scss",
                   "@use 'config' with ($font-family: \"Inter\", $icon-path: '/icons');\n"
                   "@forward 'config' show $font-family;\n")

    r = extract_scss(sheet)

    assert _rel_targets(r, "imports") == {"_config.scss"}


def test_block_opener_inside_a_line_comment_hides_nothing(tmp_path):
    _write(tmp_path, "_tokens.scss", "$a: 1;\n")
    sheet = _write(tmp_path, "main.scss",
                   "// pulls in partials/*.scss\n@use 'tokens';\n.a { color: red; }\n\n/* card */\n")

    r = extract_scss(sheet)

    assert _rel_targets(r, "imports") == {"_tokens.scss"}


def test_token_mixin_and_library_nodes_join_across_files_in_the_built_graph(tmp_path):
    """The extractor output alone cannot show this: the build salts same-id nodes per file."""
    import json

    from graphify.watch import _rebuild_code

    root = tmp_path / "theme"
    _write(root, "_tokens.scss", ":root { --brand: red; }\n@mixin button-reset { border: 0; }\n")
    _write(root, "card.scss", "@use 'tokens';\n.c { color: var(--brand); @include tokens.button-reset; }\n")
    _write(root, "other.scss", ".o { background: var(--brand); }\n")
    _write(root, "a.twig", "{{ attach_library('mytheme/global') }}\n")
    _write(root, "b.twig", "{{ attach_library('mytheme/global') }}\n")
    assert _rebuild_code(root, no_cluster=True, acquire_lock=False, force=True) is True

    graph = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in graph["nodes"]}
    by_label: dict[str, set[str]] = {}
    for e in graph.get("links", graph.get("edges", [])):
        label = nodes.get(e["target"], {}).get("label")
        if label in ("--brand", "button-reset", "mytheme/global"):
            by_label.setdefault(label, set()).add(e["target"])

    # One node per name, shared by the file that defines it and every file that uses it.
    assert {k: len(v) for k, v in by_label.items()} == {"--brand": 1, "button-reset": 1, "mytheme/global": 1}
