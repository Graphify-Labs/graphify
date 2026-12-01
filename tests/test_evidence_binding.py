"""Tests for semantic evidence-binding in graphify.llm.

A code node the model returns whose symbol name has no evidence in the dispatched
source is flagged ``verification = "unverified"`` (never dropped). This closes
the intra-file hallucination gap that ``_out_of_scope`` (#1895) — which only
rejects nodes attributed to a file that was NOT dispatched — cannot see.
"""

from pathlib import Path
from unittest.mock import patch

from graphify import llm


_SOURCE = (
    "def real_function():\n"
    "    return PaymentProcessor().charge_card()\n"
    "\n"
    "class PaymentProcessor:\n"
    "    def charge_card(self):\n"
    "        pass\n"
)


def _run(files, nodes, tmp_path):
    """Drive extract_files_direct with a faked backend returning ``nodes``."""
    result = {
        "nodes": nodes,
        "edges": [],
        "hyperedges": [],
        "input_tokens": 1,
        "output_tokens": 1,
        "finish_reason": "stop",
    }
    with patch("graphify.llm._call_openai_compat", return_value=result):
        return llm.extract_files_direct(files, backend="kimi", api_key="k", root=tmp_path)


def _by_label(out):
    return {n["label"]: n for n in out["nodes"]}


def test_fabricated_code_symbol_is_downgraded(tmp_path):
    src = tmp_path / "mod.py"
    src.write_text(_SOURCE, encoding="utf-8")
    nodes = [
        {"id": "a", "label": "real_function()", "file_type": "code", "source_file": "mod.py"},
        {"id": "b", "label": "totally_fabricated_symbol()", "file_type": "code", "source_file": "mod.py"},
        {"id": "c", "label": "Payments Overview", "file_type": "concept", "source_file": "mod.py"},
    ]
    out = _by_label(_run([src], nodes, tmp_path))
    # The fabricated symbol has no evidence in the source -> flagged.
    assert out["totally_fabricated_symbol()"]["verification"] == "unverified"
    # A symbol that IS in the source is verified -> untouched (no confidence key).
    assert "verification" not in out["real_function()"]
    # A concept node is prose, never checked.
    assert "verification" not in out["Payments Overview"]


def test_qualified_and_prettified_labels_do_not_false_positive(tmp_path):
    src = tmp_path / "mod.py"
    src.write_text(_SOURCE, encoding="utf-8")
    nodes = [
        {"id": "a", "label": "PaymentProcessor.charge_card()", "file_type": "code", "source_file": "mod.py"},
        {"id": "b", "label": "charge_card(amount, token)", "file_type": "code", "source_file": "mod.py"},
    ]
    out = _by_label(_run([src], nodes, tmp_path))
    # Any label identifier present in the source verifies the whole label.
    assert "verification" not in out["PaymentProcessor.charge_card()"]
    assert "verification" not in out["charge_card(amount, token)"]


def test_document_and_sourceless_nodes_are_never_flagged(tmp_path):
    src = tmp_path / "mod.py"
    src.write_text(_SOURCE, encoding="utf-8")
    nodes = [
        {"id": "a", "label": "Nonexistent Heading", "file_type": "document", "source_file": "mod.py"},
        {"id": "b", "label": "orphan_symbol()", "file_type": "code"},  # no source_file
    ]
    out = _by_label(_run([src], nodes, tmp_path))
    assert "verification" not in out["Nonexistent Heading"]
    assert "verification" not in out["orphan_symbol()"]


def test_node_attributed_to_undispatched_file_is_left_to_out_of_scope(tmp_path):
    src = tmp_path / "mod.py"
    src.write_text(_SOURCE, encoding="utf-8")
    # other.py exists on disk but is NOT dispatched in this call.
    (tmp_path / "other.py").write_text("def elsewhere():\n    pass\n", encoding="utf-8")
    nodes = [
        {"id": "a", "label": "ghost_func()", "file_type": "code", "source_file": "other.py"},
    ]
    out = _by_label(_run([src], nodes, tmp_path))
    # Not in the dispatched set -> #1895's domain, not evidence-binding's.
    assert "verification" not in out["ghost_func()"]


def test_uncheckable_short_label_is_not_flagged(tmp_path):
    src = tmp_path / "mod.py"
    src.write_text(_SOURCE, encoding="utf-8")
    nodes = [
        {"id": "a", "label": "id()", "file_type": "code", "source_file": "mod.py"},
    ]
    out = _by_label(_run([src], nodes, tmp_path))
    # "id" is < 3 chars, so there is no checkable identifier -> leave as-is.
    assert "verification" not in out["id()"]


def test_existing_lower_confidence_is_not_overwritten(tmp_path):
    src = tmp_path / "mod.py"
    src.write_text(_SOURCE, encoding="utf-8")
    nodes = [
        {"id": "a", "label": "made_up()", "file_type": "code", "source_file": "mod.py", "confidence": "INFERRED"},
    ]
    out = _by_label(_run([src], nodes, tmp_path))
    # The model already hedged it (INFERRED); evidence-binding leaves it entirely
    # alone — no verification flag added, and its confidence is never clobbered.
    assert out["made_up()"]["confidence"] == "INFERRED"
    assert "verification" not in out["made_up()"]


def test_case_variant_extracted_confidence_is_still_evidence_checked(tmp_path):
    src = tmp_path / "mod.py"
    src.write_text(_SOURCE, encoding="utf-8")
    # build._fold_confidence (#4529) treats a mis-cased enum value as THE enum
    # value and corrects its spelling, so `"extracted"` and `"Extracted"` reach
    # graph.json as EXTRACTED — exactly as solid a claim as the uppercase form.
    # Evidence-binding must therefore check them too; a case-sensitive
    # comparison let a fabricated symbol keep an unqualified EXTRACTED node.
    nodes = [
        {"id": "a", "label": "made_up_lower()", "file_type": "code",
         "source_file": "mod.py", "confidence": "extracted"},
        {"id": "b", "label": "made_up_title()", "file_type": "code",
         "source_file": "mod.py", "confidence": "Extracted"},
    ]
    out = _by_label(_run([src], nodes, tmp_path))
    assert out["made_up_lower()"]["verification"] == "unverified"
    assert out["made_up_title()"]["verification"] == "unverified"


def test_hedged_confidence_is_left_alone_in_any_case(tmp_path):
    # Control: a model that hedged the node needs no second flag, and that must
    # hold for the mis-cased spellings of the hedging values too — widening the
    # EXTRACTED match must not start flagging INFERRED/AMBIGUOUS nodes.
    src = tmp_path / "mod.py"
    src.write_text(_SOURCE, encoding="utf-8")
    nodes = [
        {"id": "a", "label": "hedged_lower()", "file_type": "code",
         "source_file": "mod.py", "confidence": "inferred"},
        {"id": "b", "label": "hedged_ambiguous()", "file_type": "code",
         "source_file": "mod.py", "confidence": "ambiguous"},
    ]
    out = _by_label(_run([src], nodes, tmp_path))
    assert "verification" not in out["hedged_lower()"]
    assert "verification" not in out["hedged_ambiguous()"]


def test_label_identifiers_helper():
    assert llm._label_identifiers("foo()") == ["foo"]
    assert llm._label_identifiers("Cls.method(x)") == ["Cls", "method"]
    assert llm._label_identifiers("id()") == []  # all tokens < 3 chars
    assert llm._label_identifiers("") == []


def test_bind_node_evidence_returns_downgrade_count(tmp_path):
    src = tmp_path / "mod.py"
    src.write_text(_SOURCE, encoding="utf-8")
    result = {
        "nodes": [
            {"id": "a", "label": "real_function()", "file_type": "code", "source_file": "mod.py"},
            {"id": "b", "label": "fake_one()", "file_type": "code", "source_file": "mod.py"},
            {"id": "c", "label": "fake_two()", "file_type": "code", "source_file": "mod.py"},
        ],
    }
    downgraded = llm._bind_node_evidence(result, [src], tmp_path)
    assert downgraded == 2


def test_evidence_binding_handles_file_slice(tmp_path):
    # A slice reports its PARENT file as source_file; verification runs against
    # the slice bytes the model actually saw.
    from graphify.file_slice import FileSlice

    src = tmp_path / "big.md"
    src.write_text("intro\n" + _SOURCE + "\ntail\n", encoding="utf-8")
    text = src.read_text()
    fs = FileSlice(path=src, start=0, end=len(text), index=0, total=1)
    result = {
        "nodes": [
            {"id": "a", "label": "real_function()", "file_type": "code", "source_file": "big.md"},
            {"id": "b", "label": "ghost_symbol()", "file_type": "code", "source_file": "big.md"},
        ],
    }
    n = llm._bind_node_evidence(result, [fs], tmp_path)
    by = {x["label"]: x for x in result["nodes"]}
    assert n == 1
    assert "verification" not in by["real_function()"]
    assert by["ghost_symbol()"]["verification"] == "unverified"


def test_evidence_binding_handles_absolute_source_file(tmp_path):
    src = tmp_path / "mod.py"
    src.write_text(_SOURCE, encoding="utf-8")
    # Model returns an absolute source_file rather than a root-relative one.
    result = {"nodes": [
        {"id": "a", "label": "ghost_symbol()", "file_type": "code", "source_file": str(src)},
    ]}
    n = llm._bind_node_evidence(result, [src], tmp_path)
    assert n == 1
    assert result["nodes"][0]["verification"] == "unverified"


def test_downgrade_emits_stderr_summary(tmp_path, capsys):
    src = tmp_path / "mod.py"
    src.write_text(_SOURCE, encoding="utf-8")
    nodes = [{"id": "b", "label": "totally_made_up_symbol()", "file_type": "code", "source_file": "mod.py"}]
    _run([src], nodes, tmp_path)
    err = capsys.readouterr().err
    assert "unverified" in err


def test_unverified_flag_does_not_fail_validation():
    # The flag lives on its own ``verification`` field, deliberately NOT on the
    # validated ``confidence`` key (whose vocabulary is edge-only), so it must
    # never make an otherwise-valid node fail validation.
    from graphify.validate import validate_extraction

    extraction = {
        "nodes": [{"id": "n1", "label": "foo", "file_type": "code",
                   "source_file": "a.md", "verification": "unverified"}],
        "edges": [],
    }
    errors = validate_extraction(extraction)
    assert not any("verification" in str(e).lower() for e in errors)


def test_diagnostics_reports_unverified_node_count():
    # The consumer: diagnose_extraction surfaces the persisted verification flag
    # so it is not a dead field.
    from graphify.diagnostics import diagnose_extraction, format_diagnostic_report

    extraction = {
        "nodes": [
            {"id": "n1", "label": "ghost", "file_type": "code",
             "source_file": "a.md", "verification": "unverified"},
            {"id": "n2", "label": "real", "file_type": "code", "source_file": "a.md"},
        ],
        "edges": [],
    }
    summary = diagnose_extraction(extraction)
    assert summary["unverified_node_count"] == 1
    assert "unverified_code_nodes: 1" in format_diagnostic_report(summary)


def test_unique_truncated_source_path_is_restored_from_dispatched_files(tmp_path):
    src = tmp_path / "project-a" / "docs" / "README.md"
    src.parent.mkdir(parents=True)
    src.write_text("# Architecture\n", encoding="utf-8")
    result = {
        "nodes": [
            {"id": "architecture", "label": "Architecture", "file_type": "document",
             "source_file": "docs/README.md"},
        ],
        "edges": [
            {"source": "architecture", "target": "architecture", "relation": "references",
             "source_file": "docs/README.md"},
        ],
        "hyperedges": [
            {"id": "flow", "nodes": ["architecture"], "relation": "participates_in",
             "source_file": "docs/README.md"},
        ],
    }

    repaired = llm._canonicalize_result_source_files(result, [src], tmp_path)

    assert repaired == 3
    expected = "project-a/docs/README.md"
    assert result["nodes"][0]["source_file"] == expected
    assert result["edges"][0]["source_file"] == expected
    assert result["hyperedges"][0]["source_file"] == expected


def test_extract_files_direct_repairs_unique_truncated_source_path(tmp_path):
    src = tmp_path / "project-a" / "docs" / "README.md"
    src.parent.mkdir(parents=True)
    src.write_text("# Architecture\n", encoding="utf-8")
    nodes = [
        {"id": "architecture", "label": "Architecture", "file_type": "document",
         "source_file": "docs/README.md"},
    ]

    result = _run([src], nodes, tmp_path)

    assert result["nodes"][0]["source_file"] == "project-a/docs/README.md"


def test_extraction_prompt_requires_literal_source_path_copy():
    prompt = llm._extraction_system()
    assert "Copy the path attribute exactly" in prompt


def test_source_path_repair_rejects_parent_segments(tmp_path):
    src = tmp_path / "project-a" / "README.md"
    src.parent.mkdir(parents=True)
    src.write_text("# Architecture\n", encoding="utf-8")
    result = {
        "nodes": [
            {"id": "architecture", "label": "Architecture", "file_type": "document",
             "source_file": "../../README.md"},
        ],
    }

    repaired = llm._canonicalize_result_source_files(result, [src], tmp_path)

    assert repaired == 0
    assert result["nodes"][0]["source_file"] == "../../README.md"


def test_source_path_repair_keeps_paths_naming_an_existing_corpus_file(tmp_path):
    dispatched = tmp_path / "project-a" / "docs" / "README.md"
    dispatched.parent.mkdir(parents=True)
    dispatched.write_text("# Project A\n", encoding="utf-8")
    other = tmp_path / "docs" / "README.md"
    other.parent.mkdir(parents=True)
    other.write_text("# Root docs\n", encoding="utf-8")
    result = {
        "nodes": [
            {"id": "root_docs", "label": "Root docs", "file_type": "document",
             "source_file": "docs/README.md"},
        ],
        "edges": [
            {"source": "root_docs", "target": "root_docs", "relation": "references",
             "source_file": "docs/README.md"},
        ],
        "hyperedges": [
            {"id": "flow", "nodes": ["root_docs"], "relation": "participates_in",
             "source_file": "docs/README.md"},
        ],
    }

    repaired = llm._canonicalize_result_source_files(result, [dispatched], tmp_path)

    assert repaired == 0
    assert result["nodes"][0]["source_file"] == "docs/README.md"
    assert result["edges"][0]["source_file"] == "docs/README.md"
    assert result["hyperedges"][0]["source_file"] == "docs/README.md"
