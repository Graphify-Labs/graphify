"""PowerBuilder PowerScript (.srw/.sru/...) and DataWindow (.srd) extraction."""
from __future__ import annotations

import collections
import os
from pathlib import Path

import pytest

# The two grammars ship as separate packages and are not on the index yet, so
# the suite skips here instead of failing collection; see the PR description.
# exc_type=ImportError: a grammar that is present but broken must skip too, not
# error out during collection.
pytest.importorskip("tree_sitter_powerscript", exc_type=ImportError)
pytest.importorskip("tree_sitter_datawindow", exc_type=ImportError)

FIXTURES = Path(__file__).parent / "fixtures" / "powerscript"
POWERBUILDER_CORPUS = os.environ.get("POWERBUILDER_CORPUS")
needs_corpus = pytest.mark.skipif(
    not POWERBUILDER_CORPUS or not Path(POWERBUILDER_CORPUS).is_dir(),
    reason="set POWERBUILDER_CORPUS to a PowerBuilder application checkout",
)


def _parse(module, path: Path):
    from tree_sitter import Language, Parser

    return Parser(Language(module.language())).parse(path.read_bytes())


def _errors(root):
    found, stack = [], [root]
    while stack:
        node = stack.pop()
        if node.type == "ERROR" or node.is_missing:
            found.append(node)
            continue
        stack.extend(node.children)
    return found


# --------------------------------------------------------------------------- #
# grammars
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name", ["w_child.srw", "w_test.srw", "u_nv_tokens.sru", "m_test.srm"])
def test_powerscript_grammar_parses_clean(name):
    import tree_sitter_powerscript

    assert _errors(_parse(tree_sitter_powerscript, FIXTURES / name).root_node) == []


def test_datawindow_grammar_parses_clean():
    import tree_sitter_datawindow

    assert _errors(_parse(tree_sitter_datawindow, FIXTURES / "dw_source_name.srd").root_node) == []


def test_powerscript_grammar_structural_fields():
    import tree_sitter_powerscript

    source = (FIXTURES / "w_test.srw").read_bytes()
    from tree_sitter import Language, Parser

    root = Parser(Language(tree_sitter_powerscript.language())).parse(source).root_node
    seen = {}
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "type_definition":
            name = node.child_by_field_name("name")
            ancestor = node.child_by_field_name("ancestor")
            seen[source[name.start_byte:name.end_byte].decode()] = (
                source[ancestor.start_byte:ancestor.end_byte].decode() if ancestor else ""
            )
        stack.extend(node.named_children)

    assert seen["w_test"] == "w_child"
    assert seen["dw_data"] == "u_dw_data"  # the `within` control keeps its ancestor


def test_grammar_handles_powerscript_tokens(tmp_path):
    """Enumerated values, `#` identifiers, `{}` literals, backtick qualifiers."""
    import tree_sitter_powerscript

    source = (
        b"$PBExportHeader$x.srw\n"
        b"global type w_x from w_base`w_x within w_parent\n"
        b"end type\n"
        b"public function long of_f ();\n"
        b"  this.rb_stock_#.fontfamily = Swiss!\n"
        b"  this.Control[]={this.uo_1,&\n"
        b"  this.st_5}\n"
        b"  return 1\n"
        b"end function\n"
    )
    path = tmp_path / "x.srw"
    path.write_bytes(source)
    assert _errors(_parse(tree_sitter_powerscript, path).root_node) == []


# --------------------------------------------------------------------------- #
# PowerScript extractor
# --------------------------------------------------------------------------- #
def _extract(name):
    from graphify.extractors.powerscript import extract_powerscript

    return extract_powerscript(FIXTURES / name)


def _kinds(result):
    return collections.Counter((n.get("metadata") or {}).get("kind") for n in result["nodes"])


def test_extractor_contract_is_internally_consistent():
    for name in ("w_child.srw", "w_test.srw", "u_nv_tokens.sru", "m_test.srm"):
        result = _extract(name)
        ids = [n["id"] for n in result["nodes"]]
        assert len(ids) == len(set(ids)), f"duplicate node ids in {name}"
        for node in result["nodes"]:
            assert node["id"] and node["label"]
            assert node["file_type"] == "code"
        known = set(ids)
        for edge in result["edges"]:
            assert edge["source"] in known, f"dangling edge source in {name}"
            assert edge["target"] in known, f"dangling edge target in {name}"
            assert edge["relation"] in {"contains", "method", "inherits", "calls", "references"}


def test_types_and_inheritance():
    result = _extract("w_test.srw")
    assert _kinds(result)["type"] == 2  # w_test + the dw_data control
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    pairs = {(labels[e["source"]], labels[e["target"]])
             for e in result["edges"] if e["relation"] == "inherits"}
    assert ("w_test", "w_child") in pairs
    assert ("dw_data", "u_dw_data") in pairs
    contains = [e for e in result["edges"]
                if e["relation"] == "contains" and labels[e["target"]] == "dw_data"]
    assert len(contains) == 1  # the control hangs off the window, not the file


def test_callables_are_scoped_to_their_object():
    result = _extract("w_test.srw")
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    kinds = {(n.get("metadata") or {}).get("kind") for n in result["nodes"]}
    assert {"on_event", "function"} <= kinds
    owner_labels = {labels[e["target"]]: labels[e["source"]]
                    for e in result["edges"] if e["relation"] == "method"}
    assert owner_labels["create()"] == "w_test"
    assert owner_labels["of_own()"] == "w_test"


def test_dataobject_reference_is_a_sourceless_stub():
    result = _extract("w_test.srw")
    stubs = [n["label"] for n in result["nodes"] if not n.get("source_file")]
    assert set(stubs) == {"d_test", "w_child", "u_dw_data"}
    assert len([e for e in result["edges"] if e["relation"] == "references"]) == 1


def test_enum_and_control_identifiers_are_not_symbol_soup():
    labels = {n["label"] for n in _extract("u_nv_tokens.sru")["nodes"]}
    assert {"of_style()", "of_toggle()"} <= labels


# --------------------------------------------------------------------------- #
# DataWindow extractor
# --------------------------------------------------------------------------- #
def test_datawindow_model_and_tables():
    from graphify.extractors.datawindow import extract_datawindow

    result = extract_datawindow(FIXTURES / "dw_source_name.srd")
    by_kind = collections.Counter((n.get("metadata") or {}).get("kind") for n in result["nodes"])
    assert by_kind["datawindow"] == 1
    assert by_kind["column"] == 2

    dw = next(n for n in result["nodes"]
              if (n.get("metadata") or {}).get("kind") == "datawindow")
    # Named from the export header (the DataObject name), not the file name.
    assert dw["label"] == "d_test"
    assert dw["metadata"]["export_name"] == "dw_source_name"

    labels = {n["id"]: n["label"] for n in result["nodes"]}
    refs = {(labels[e["source"]], labels[e["target"]]) for e in result["edges"]
            if e["relation"] == "references"}
    assert ("d_test", "person") in refs
    assert ("id", "person") in refs and ("full_name", "person") in refs

    columns = {n["label"]: n["metadata"] for n in result["nodes"]
               if (n.get("metadata") or {}).get("kind") == "column"}
    assert columns["id"]["key"] is True
    assert columns["id"]["dbname"] == "person.id"


# --------------------------------------------------------------------------- #
# registration and cross-file resolution
# --------------------------------------------------------------------------- #
def test_suffixes_are_registered():
    import graphify.detect
    import graphify.extract

    for suffix in (".srw", ".sru", ".srf", ".srm", ".sra", ".srs", ".srd"):
        assert suffix in graphify.extract._DISPATCH
        assert suffix in graphify.detect.CODE_EXTENSIONS
    assert graphify.extract._DISPATCH[".srd"] is graphify.extract.extract_datawindow


def test_cross_file_calls_resolve_on_unique_names():
    from graphify.extractors.powerscript import extract_powerscript
    from graphify.powerscript_resolution import resolve_powerscript_calls

    per_file = [extract_powerscript(FIXTURES / "w_child.srw"),
                extract_powerscript(FIXTURES / "w_test.srw")]
    nodes, edges = [], []
    for result in per_file:
        nodes.extend(result["nodes"])
        edges.extend(result["edges"])

    resolve_powerscript_calls(per_file, nodes, edges)
    labels = {n["id"]: n["label"] for n in nodes}
    calls = {(labels[e["source"]], labels[e["target"]], e.get("context"))
             for e in edges if e["relation"] == "calls"}

    assert ("of_own()", "of_base()", "cross_file_call") in calls
    assert ("create()", "create()", "cross_file_call") in calls


def test_resolver_does_not_guess_between_ambiguous_names():
    from graphify.powerscript_resolution import resolve_powerscript_calls

    def callable_node(nid, label):
        return {"id": nid, "label": label, "_callable": True,
                "metadata": {"language": "powerscript", "kind": "function"},
                "source_file": "x.srw"}

    nodes = [callable_node("a_of_x", "of_x()"), callable_node("b_of_x", "of_x()"),
             callable_node("caller", "of_call()")]
    edges = [{"source": "a", "target": "a_of_x", "relation": "method"},
             {"source": "b", "target": "b_of_x", "relation": "method"}]
    per_file = [{"raw_calls": [{
        "caller_nid": "caller", "callee": "of_x", "language": "powerscript",
        "source_file": "x.srw", "source_location": "L1", "is_member_call": False,
    }]}]
    resolve_powerscript_calls(per_file, nodes, edges)
    assert not [e for e in edges if e["relation"] == "calls"]


# --------------------------------------------------------------------------- #
# corpus gate (opt-in)
# --------------------------------------------------------------------------- #
@needs_corpus
def test_corpus_parses_without_errors():
    """PowerScript must be clean corpus-wide.

    The DataWindow export format is held to 99.5%: a handful of real exports
    carry defects that are not grammar gaps -- a NUL byte mid-file, unquoted
    multi-word property values (`font.face=MS Sans Serif`) -- and they sit in
    presentation statements, not in the table model the extractor reads.
    """
    from tree_sitter import Language, Parser

    import tree_sitter_datawindow
    import tree_sitter_powerscript

    langs = {
        ".srw": "ps", ".sru": "ps", ".srf": "ps", ".srm": "ps", ".sra": "ps", ".srs": "ps",
        ".srd": "dw",
    }
    parsers = {
        "ps": Parser(Language(tree_sitter_powerscript.language())),
        "dw": Parser(Language(tree_sitter_datawindow.language())),
    }
    clean = {"ps": 0, "dw": 0}
    total = {"ps": 0, "dw": 0}
    dirty = []
    for path in Path(POWERBUILDER_CORPUS).rglob("*"):
        kind = langs.get(path.suffix.lower())
        if kind is None or not path.is_file():
            continue
        total[kind] += 1
        if _errors(parsers[kind].parse(path.read_bytes()).root_node):
            dirty.append(str(path))
        else:
            clean[kind] += 1

    assert total["ps"], "no PowerScript files found under POWERBUILDER_CORPUS"
    assert clean["ps"] == total["ps"], f"{total['ps'] - clean['ps']} PowerScript file(s) failed: {dirty[:3]}"
    ratio = clean["dw"] / total["dw"] if total["dw"] else 1.0
    assert ratio >= 0.995, f"DataWindow clean ratio {ratio:.3f}: {dirty[:5]}"
