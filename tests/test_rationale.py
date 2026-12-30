"""Tests for rationale/docstring extraction in extract.py."""
import textwrap
from pathlib import Path
import pytest
from graphify.extract import extract_python
from graphify.build import build_from_json


def _write_py(tmp_path: Path, code: str) -> Path:
    p = tmp_path / "sample.py"
    p.write_text(textwrap.dedent(code))
    return p


def test_module_docstring_extracted(tmp_path):
    path = _write_py(tmp_path, '''
        """This module handles authentication because legacy sessions were insecure."""
        def login(): pass
    ''')
    result = extract_python(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert len(rationale) >= 1
    assert any("authentication" in n["label"] for n in rationale)


def test_function_docstring_extracted(tmp_path):
    path = _write_py(tmp_path, '''
        def process():
            """We use chunked processing here because the full dataset exceeds RAM."""
            pass
    ''')
    result = extract_python(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert any("chunked" in n["label"] for n in rationale)


def test_class_docstring_extracted(tmp_path):
    path = _write_py(tmp_path, '''
        class Cache:
            """Chosen over Redis because we need zero external dependencies in the test env."""
            pass
    ''')
    result = extract_python(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert any("Redis" in n["label"] for n in rationale)


def test_module_docstring_extracted_behind_shebang(tmp_path):
    """#3312: a leading `#!` shebang comment must not hide the module docstring
    that follows it — essentially every executable Python script starts with
    one, so this silently dropped module rationale for that whole class of
    file."""
    p = tmp_path / "sample.py"
    p.write_text(
        "#!/usr/bin/env python3\n"
        '"""This module handles authentication because legacy sessions were insecure."""\n'
        "def login(): pass\n"
    )
    result = extract_python(p)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert any("authentication" in n["label"] for n in rationale)
    module_ds = next(n for n in rationale if "authentication" in n["label"])
    assert module_ds["source_location"] == "L2"


def test_module_docstring_extracted_behind_plain_comment(tmp_path):
    """#3312: same bug, non-shebang trigger — any ordinary leading comment
    (license header, coding declaration, ...) hid the module docstring."""
    p = tmp_path / "sample.py"
    p.write_text(
        "# an ordinary leading comment, not a shebang\n"
        '"""This module handles authentication because legacy sessions were insecure."""\n'
        "def login(): pass\n"
    )
    result = extract_python(p)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert any("authentication" in n["label"] for n in rationale)


def test_module_docstring_extracted_behind_multiple_leading_comments(tmp_path):
    """#3312: a multi-line header (shebang + coding declaration + license) —
    every leading comment must be skipped, not just the first one."""
    p = tmp_path / "sample.py"
    p.write_text(
        "#!/usr/bin/env python3\n"
        "# -*- coding: utf-8 -*-\n"
        "# Copyright 2026 Someone. All rights reserved.\n"
        '"""This module handles authentication because legacy sessions were insecure."""\n'
        "def login(): pass\n"
    )
    result = extract_python(p)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert any("authentication" in n["label"] for n in rationale)


def test_function_docstring_extracted_behind_leading_comment(tmp_path):
    """#3312: the same _get_docstring helper serves function/class bodies too —
    a comment as the first line of a function body must not hide its
    docstring either."""
    path = _write_py(tmp_path, '''
        def process():
            # a leading comment inside the function body
            """We use chunked processing here because the full dataset exceeds RAM."""
            pass
    ''')
    result = extract_python(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert any("chunked" in n["label"] for n in rationale)


def test_no_docstring_after_comment_extracts_nothing(tmp_path):
    """#3312 follow-up: a leading comment with NO docstring after it must not
    fabricate a rationale node from something else in the body."""
    p = tmp_path / "sample.py"
    p.write_text(
        "#!/usr/bin/env python3\n"
        "# just a comment, no docstring at all\n"
        "import os\n"
        "x = 1\n"
    )
    result = extract_python(p)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert rationale == []


def test_non_first_statement_string_not_treated_as_docstring(tmp_path):
    """#3312 follow-up: a bare string literal that is NOT the first statement
    (because an assignment precedes it) is not a docstring and must still be
    correctly rejected after the leading-comment skip is added."""
    p = tmp_path / "sample.py"
    p.write_text(
        "#!/usr/bin/env python3\n"
        "x = 1\n"
        '"""This string is not a docstring since it is not the first statement, long enough."""\n'
    )
    result = extract_python(p)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert rationale == []


def test_rationale_comment_extracted(tmp_path):
    path = _write_py(tmp_path, '''
        def build():
            # NOTE: must run before compile() or linker will fail
            pass
    ''')
    result = extract_python(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert any("NOTE" in n["label"] for n in rationale)


def test_rationale_for_edges_present(tmp_path):
    path = _write_py(tmp_path, '''
        """Module docstring explaining the why."""
        def foo():
            """Function docstring with rationale."""
            pass
    ''')
    result = extract_python(path)
    rationale_edges = [e for e in result["edges"] if e.get("relation") == "rationale_for"]
    assert len(rationale_edges) >= 1


def test_short_docstring_ignored(tmp_path):
    """Trivial docstrings under 20 chars should not become rationale nodes."""
    path = _write_py(tmp_path, '''
        def foo():
            """Constructor."""
            pass
    ''')
    result = extract_python(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert len(rationale) == 0


def test_rationale_confidence_is_extracted(tmp_path):
    path = _write_py(tmp_path, '''
        """This module exists because we needed a standalone parser."""
        def parse(): pass
    ''')
    result = extract_python(path)
    rationale_edges = [e for e in result["edges"] if e.get("relation") == "rationale_for"]
    assert all(e.get("confidence") == "EXTRACTED" for e in rationale_edges)


def test_alembic_module_docstring_suppressed(tmp_path):
    path = _write_py(tmp_path, '''
        """initial schema

        Revision ID: 0001abcd
        Revises:
        Create Date: 2023-01-01 00:00:00
        """
        revision = "0001abcd"
        down_revision = None
        branch_labels = None

        def upgrade():
            pass

        def downgrade():
            pass
    ''')
    result = extract_python(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert not any("Revision ID" in n["label"] for n in rationale)


def test_alembic_function_docstrings_still_extracted(tmp_path):
    """Function docstrings inside upgrade/downgrade should still be captured."""
    path = _write_py(tmp_path, '''
        """Revision ID: 0002 Revises: 0001"""
        revision = "0002"
        down_revision = "0001"

        def upgrade():
            """Add users table because auth was added in this release."""
            pass

        def downgrade():
            pass
    ''')
    result = extract_python(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    # module docstring suppressed
    assert not any("Revision ID" in n["label"] for n in rationale)
    # function docstring still captured
    assert any("auth" in n["label"] for n in rationale)


def test_non_migration_revision_var_not_suppressed(tmp_path):
    """A file with a `revision` variable but no Alembic markers keeps its docstring."""
    path = _write_py(tmp_path, '''
        """This module tracks document revisions because we need audit history."""
        revision = 42

        def get_revision(): pass
    ''')
    result = extract_python(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert any("audit history" in n["label"] for n in rationale)


def test_django_migration_module_docstring_suppressed(tmp_path):
    path = _write_py(tmp_path, '''
        """Add post_priority_config table."""
        from django.db import migrations

        class Migration(migrations.Migration):
            dependencies = [("myapp", "0001_initial")]
            operations = []
    ''')
    result = extract_python(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert not any("post_priority" in n["label"] for n in rationale)


def test_generated_file_module_docstring_suppressed(tmp_path):
    path = _write_py(tmp_path, '''
        """Generated by the protocol buffer compiler. DO NOT EDIT!"""
        from google.protobuf import descriptor as _descriptor

        class UserMessage:
            pass
    ''')
    result = extract_python(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert not any("protocol buffer" in n["label"].lower() for n in rationale)


def test_decorated_method_node_id_is_class_qualified(tmp_path):
    """Regression for #1050: @property / @staticmethod / @classmethod methods
    were emitted with a class-unqualified node id (e.g. ``file_baz``) while the
    rationale walker emitted the class-qualified id (``file_bar_baz``) as the
    docstring's edge target. The mismatch caused ``build_from_json`` to drop
    the rationale_for edge as dangling, orphaning the docstring node.
    """
    path = _write_py(tmp_path, '''
        class Bar:
            @property
            def baz(self) -> int:
                """Return the baz value because callers expect a cached integer."""
                return 1

            @staticmethod
            def helper() -> int:
                """A static helper documented for downstream callers."""
                return 2

            @classmethod
            def factory(cls) -> "Bar":
                """Construct a Bar via the canonical classmethod entry point."""
                return cls()

            def normal(self) -> int:
                """A normal instance method documented for comparison."""
                return 3
    ''')
    result = extract_python(path)
    nodes_by_id = {n["id"]: n for n in result["nodes"]}

    # The plain method's id is the baseline: stem + class + name.
    normal_ids = [nid for nid, n in nodes_by_id.items()
                  if n.get("label") == ".normal()"]
    assert len(normal_ids) == 1, "expected exactly one ``.normal()`` method node"
    normal_id = normal_ids[0]
    assert normal_id.endswith("_bar_normal"), normal_id

    # Each decorated method must share the same class-qualified id shape so the
    # rationale_for edge target matches the method node id.
    for decorated_name in ("baz", "helper", "factory"):
        matches = [nid for nid, n in nodes_by_id.items()
                   if n.get("label") == f".{decorated_name}()"]
        assert len(matches) == 1, (
            f"expected exactly one ``.{decorated_name}()`` method node, got {matches}"
        )
        method_id = matches[0]
        assert method_id.endswith(f"_bar_{decorated_name}"), method_id
        # Unqualified id (the buggy form) must NOT also be present.
        unqualified_buggy_id = method_id.replace(f"_bar_{decorated_name}",
                                                  f"_{decorated_name}")
        assert unqualified_buggy_id not in nodes_by_id, (
            f"buggy unqualified id {unqualified_buggy_id} should not exist alongside "
            f"the class-qualified id"
        )

    # Every rationale_for edge's target must resolve to an actual node in the
    # extraction (no dangling edges into phantom unqualified ids).
    node_ids = set(nodes_by_id.keys())
    rationale_edges = [e for e in result["edges"] if e.get("relation") == "rationale_for"]
    for edge in rationale_edges:
        assert edge["target"] in node_ids, (
            f"rationale_for edge targets missing node id {edge['target']!r}"
        )

    # After build_from_json, each decorated-method docstring node must be
    # connected (degree > 0), not an orphan dropped from the graph.
    g = build_from_json(result)
    for decorated_name in ("baz", "helper", "factory", "normal"):
        method_id = next(
            nid for nid, n in nodes_by_id.items()
            if n.get("label") == f".{decorated_name}()"
        )
        # Find rationale node attached to this method.
        attached_rationale = [
            e["source"] for e in rationale_edges if e["target"] == method_id
        ]
        assert attached_rationale, (
            f"no rationale_for edge found for ``.{decorated_name}()`` method"
        )
        for r_id in attached_rationale:
            assert r_id in g.nodes, f"rationale node {r_id} missing from graph"
            assert g.degree(r_id) > 0, (
                f"rationale node {r_id} for ``.{decorated_name}()`` is orphaned "
                f"(degree 0) after build_from_json"
            )


# ── Regression for #2206: labels must normalize whitespace before truncating ──


def test_long_docstring_label_truncates_on_word_boundary(tmp_path):
    """A docstring longer than the 80-char cap must be shortened at a word
    boundary, not mid-word. Before the fix, ``text[:80]`` sliced "feeds" down
    to "feed"."""
    docstring = ("This routine reconciles pending settlement batches nightly "
                 "because upstream feeds arrive unordered and out of sequence.")
    path = _write_py(tmp_path, f'''
        def reconcile_batches():
            """{docstring}"""
            pass
    ''')
    result = extract_python(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert len(rationale) == 1
    label = rationale[0]["label"]
    assert len(label) <= 80
    core = label[:-1].rstrip() if label.endswith("…") else label
    assert docstring.startswith(core)
    if core != docstring:
        # Whatever follows the retained prefix in the source must be a space
        # (or end of string) -- i.e. the cut landed on a word boundary.
        assert docstring[len(core):len(core) + 1] in (" ", ""), label


def test_docstring_newline_and_indentation_collapsed_to_single_space(tmp_path):
    """A multi-line docstring's line break + indentation must not survive as a
    run of literal spaces inside the label (the raw slice used to keep them
    because it ran before the newline-to-space normalization)."""
    path = _write_py(tmp_path, '''
        def sync_inventory():
            """Aggregates daily settlement counts for reconciliation runs.
               Retries three times before raising to the monitoring pipeline.
            """
            pass
    ''')
    result = extract_python(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    label = rationale[0]["label"]
    assert "\n" not in label
    assert "  " not in label, f"whitespace run survived in label: {label!r}"
    assert "runs. Retries" in label


def test_truncated_docstring_never_ends_with_bare_period(tmp_path):
    """When the old 80-char cut happened to land on a ".", the Obsidian
    exporter appended ".md" and produced a double-dot filename. A truncated
    label must end on the placeholder, never on a lone trailing period."""
    docstring = ("Loads the merchant configs bundle from disk once at process "
                 "start-up and caches. It refreshes every six hours in the background.")
    path = _write_py(tmp_path, f'''
        def load_merchant_config():
            """{docstring}"""
            pass
    ''')
    result = extract_python(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    label = rationale[0]["label"]
    assert len(label) < len(docstring), "expected this docstring to be truncated"
    assert not label.endswith("."), label
    assert label.endswith("…"), label


def test_docstring_opening_with_unbroken_long_token_keeps_content(tmp_path):
    """Adversarial case: ``textwrap.shorten`` alone collapses to just the
    placeholder when the first whitespace-delimited "word" already exceeds
    the width (e.g. a docstring opening with a long, unbroken URL) -- that
    would regress to a content-free label, worse than the original bug. The
    label must still carry real content."""
    url = "https://example.com/api/v3/settlements/" + "a" * 60 + "/confirm"
    docstring = f"{url} documents the retry contract for this handler."
    path = _write_py(tmp_path, f'''
        def call_endpoint():
            """{docstring}"""
            pass
    ''')
    result = extract_python(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    label = rationale[0]["label"]
    assert label not in ("", "…"), label
    assert label.startswith("https://example.com/"), label


def test_short_docstring_label_unchanged(tmp_path):
    """Non-regression: a docstring well under 80 chars must pass through
    byte-for-byte, with no placeholder and no reformatting."""
    docstring = "Splits the bearer token because some clients send a stray prefix."
    path = _write_py(tmp_path, f'''
        def parse_token():
            """{docstring}"""
            pass
    ''')
    result = extract_python(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    label = rationale[0]["label"]
    assert label == docstring


# ── JS/TS rationale + doc-reference extraction ────────────────────────────────


def _write_ts(tmp_path: Path, code: str) -> Path:
    p = tmp_path / "sample.ts"
    p.write_text(textwrap.dedent(code))
    return p


def test_js_rationale_comment_extracted(tmp_path):
    from graphify.extract import extract_js
    path = _write_ts(tmp_path, '''
        // NOTE: must run before compile() or the linker will fail
        export function build(): void {}
    ''')
    result = extract_js(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert any("NOTE" in n["label"] for n in rationale)


def test_js_block_comment_rationale_extracted(tmp_path):
    from graphify.extract import extract_js
    path = _write_ts(tmp_path, '''
        /**
         * WHY: retries are capped because the upstream rate-limits at 10 rps.
         */
        export function fetchData(): void {}
    ''')
    result = extract_js(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert any("rate-limits" in n["label"] for n in rationale)


def test_js_adr_reference_extracted(tmp_path):
    from graphify.extract import extract_js
    path = _write_ts(tmp_path, '''
        // Gateway pattern per ADR-0002; provider selection per ADR-0015.
        export function route(): void {}
    ''')
    result = extract_js(path)
    refs = [n for n in result["nodes"] if n.get("file_type") == "doc_ref"]
    labels = {n["label"] for n in refs}
    assert "ADR-0002" in labels and "ADR-0015" in labels
    cites = [e for e in result["edges"] if e.get("relation") == "cites"]
    assert len(cites) == 2


def test_js_adr_reference_normalized_and_deduped(tmp_path):
    from graphify.extract import extract_js
    path = _write_ts(tmp_path, '''
        // See ADR-11 for the trust boundary.
        // ADR 0011 also governs the injection containment below.
        export function guard(): void {}
    ''')
    result = extract_js(path)
    refs = [n for n in result["nodes"] if n.get("file_type") == "doc_ref"]
    assert [n["label"] for n in refs] == ["ADR-0011"]


def test_js_adr_in_string_literal_not_extracted(tmp_path):
    from graphify.extract import extract_js
    path = _write_ts(tmp_path, '''
        export const banner = "compliant with ADR-0099";
    ''')
    result = extract_js(path)
    refs = [n for n in result["nodes"] if n.get("file_type") == "doc_ref"]
    assert refs == []


# ── Regression for #2206, JS/TS site (shares the fix with the Python site) ────


def test_js_rationale_label_truncates_on_word_boundary(tmp_path):
    """Same invariant as the Python site: a long ``// WHY:`` comment must be
    shortened at a word boundary, not mid-word."""
    from graphify.extract import extract_js
    comment_text = ("retries are capped because the upstream billing service "
                     "enforces a strict per-tenant rate limit that keeps dropping requests")
    path = _write_ts(tmp_path, f'''
        // WHY: {comment_text}
        export function fetchData(): void {{}}
    ''')
    result = extract_js(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert len(rationale) == 1
    label = rationale[0]["label"]
    full = f"WHY: {comment_text}"
    assert len(label) <= 80
    core = label[:-1].rstrip() if label.endswith("…") else label
    assert full.startswith(core)
    if core != full:
        assert full[len(core):len(core) + 1] in (" ", ""), label


def test_js_rationale_label_never_ends_with_bare_period_when_truncated(tmp_path):
    """Same invariant as the Python site: a truncated label must never end on
    a lone "." (double-dot Obsidian filename)."""
    from graphify.extract import extract_js
    comment_text = ("retries are capped at five attempts before the circuit breaker "
                     "opens for the endpoint. A metrics counter records every trip.")
    path = _write_ts(tmp_path, f'''
        // WHY: {comment_text}
        export function fetchData(): void {{}}
    ''')
    result = extract_js(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    label = rationale[0]["label"]
    full = f"WHY: {comment_text}"
    assert len(label) < len(full), "expected this comment to be truncated"
    assert not label.endswith("."), label


def test_js_rationale_comment_opening_with_unbroken_long_token_keeps_content(tmp_path):
    """Same adversarial case as the Python site: a ``// WHY:`` comment whose
    content is an unbroken long URL must not collapse to a content-free
    placeholder label. Unlike the Python site, the ``WHY:`` prefix always
    fits on its own, so the invariant is "some real content survives",
    not "the URL itself survives" (it genuinely cannot fit in 80 chars)."""
    from graphify.extract import extract_js
    url = "https://example.com/api/v3/settlements/" + "a" * 60 + "/confirm"
    path = _write_ts(tmp_path, f'''
        // WHY: {url} documents the retry contract for this handler.
        export function fetchData(): void {{}}
    ''')
    result = extract_js(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    label = rationale[0]["label"]
    assert label not in ("", "…"), label
    assert label.startswith("WHY:"), label


def test_js_short_rationale_comment_unchanged(tmp_path):
    """Non-regression: a short ``// NOTE:`` comment must pass through
    byte-for-byte, matching the pre-existing test above but pinned exactly."""
    from graphify.extract import extract_js
    path = _write_ts(tmp_path, '''
        // NOTE: must run before compile() or the linker will fail
        export function build(): void {}
    ''')
    result = extract_js(path)
    rationale = [n for n in result["nodes"] if n.get("file_type") == "rationale"]
    assert [n["label"] for n in rationale] == [
        "NOTE: must run before compile() or the linker will fail"
    ]


# ── Secret redaction in rationale labels ──────────────────────────────────────

_GH_TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
_AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"


def _labels(result):
    return [n["label"] for n in result["nodes"] if n.get("file_type") == "rationale"]


def test_comment_secret_redacted_from_rationale_label(tmp_path):
    path = _write_py(tmp_path, f'''
        def deploy():
            # WHY: the prod token is {_GH_TOKEN} so CI can push
            pass
    ''')
    labels = _labels(extract_python(path))
    assert any("WHY" in label for label in labels)
    assert not any(_GH_TOKEN in label or "ghp_a1B2" in label for label in labels)
    assert any("[redacted]" in label for label in labels)


def test_docstring_secret_redacted_from_rationale_label(tmp_path):
    path = _write_py(tmp_path, f'''
        def connect():
            """Uses {_AWS_KEY} because the legacy bucket needs static credentials."""
            pass
    ''')
    labels = _labels(extract_python(path))
    assert labels and not any(_AWS_KEY in label for label in labels)


def test_secret_not_left_as_prefix_when_label_truncates(tmp_path):
    long_prefix = "word " * 14  # pushes the token across the 80-char cut
    path = _write_py(tmp_path, f'''
        def f():
            # NOTE: {long_prefix}{_GH_TOKEN}
            pass
    ''')
    assert not any("ghp_" in label for label in _labels(extract_python(path)))


def test_secret_absent_from_persisted_graph_json(tmp_path):
    import json
    path = _write_py(tmp_path, f'''
        def deploy():
            # WHY: prod token {_GH_TOKEN}
            pass
    ''')
    G = build_from_json(extract_python(path))
    from networkx.readwrite import json_graph
    assert "ghp_a1B2" not in json.dumps(json_graph.node_link_data(G, edges="links"))


def test_ordinary_rationale_untouched(tmp_path):
    path = _write_py(tmp_path, '''
        def process():
            # WHY: chunked processing because the dataset exceeds RAM
            pass
    ''')
    labels = _labels(extract_python(path))
    assert any("chunked processing because the dataset exceeds RAM" in label for label in labels)
    assert not any("[redacted]" in label for label in labels)


@pytest.mark.skipif(
    __import__("importlib.util").util.find_spec("tree_sitter_commonlisp") is None,
    reason="tree-sitter-commonlisp not installed (optional [commonlisp] extra)",
)
def test_commonlisp_docstring_secret_redacted(tmp_path):
    # Common Lisp builds rationale labels itself rather than via
    # _shorten_rationale_label; the token must still not reach the label.
    from graphify.extract import extract
    path = tmp_path / "deploy.lisp"
    path.write_text(f'(defun deploy () "token {_GH_TOKEN} for CI" (push))\n')
    result = extract([path])
    labels = _labels(result)
    assert labels and not any("ghp_a1B2" in label for label in labels)


def test_redact_rationale_labels_covers_any_extractor():
    from graphify.extract import _redact_rationale_labels
    result = {"nodes": [
        {"id": "r", "label": f"WHY: {_GH_TOKEN}", "file_type": "rationale"},
        {"id": "c", "label": "deploy", "file_type": "code"},
    ]}
    out = _redact_rationale_labels(result)
    assert out["nodes"][0]["label"] == "WHY: [redacted]"
    assert out["nodes"][1]["label"] == "deploy"


def test_redact_rationale_labels_redacts_non_rationale_nodes_and_attributes():
    from graphify.extract import _redact_rationale_labels
    result = {
        "nodes": [
            {
                "id": "c1",
                "label": f"Deploy with {_GH_TOKEN}",
                "file_type": "code",
                "attributes": {
                    "endpoint": "https://admin:SuperSecret123@internal.example.com/api",
                    "nested": [{"url": f"Bearer {_AWS_KEY}1234567890"}],
                },
                "metadata": {"note": f"key={_AWS_KEY}"},
            },
            {
                "id": "d1",
                "label": "plain heading",
                "file_type": "document",
                "attributes": {"count": 3, "flag": True},
            },
        ],
        "edges": [
            {
                "source": "c1",
                "target": "d1",
                "context": f"token {_GH_TOKEN}",
                "metadata": {"url": "postgres://svc:hunter2@db.internal/app"},
            }
        ],
    }
    out = _redact_rationale_labels(result)
    n0 = out["nodes"][0]
    assert n0["label"] == "Deploy with [redacted]"
    assert n0["attributes"]["endpoint"] == "https://[redacted]@internal.example.com/api"
    assert _AWS_KEY not in n0["attributes"]["nested"][0]["url"]
    assert n0["metadata"]["note"] == "key=[redacted]"
    assert out["nodes"][1]["label"] == "plain heading"
    assert out["nodes"][1]["attributes"] == {"count": 3, "flag": True}
    assert out["edges"][0]["context"] == "token [redacted]"
    assert out["edges"][0]["metadata"]["url"] == "postgres://[redacted]@db.internal/app"


def test_redact_rationale_labels_does_not_leak_secrets_past_max_depth():
    import json
    from graphify.extract import _redact_rationale_labels

    deep: dict = {"token": _GH_TOKEN}
    for _ in range(15):
        deep = {"nested": deep}
    deep_list: object = [_GH_TOKEN]
    for _ in range(15):
        deep_list = [deep_list]

    result = {
        "nodes": [
            {"id": "c1", "label": "ok", "file_type": "code", "metadata": deep, "attributes": {"items": deep_list}}
        ]
    }
    out = _redact_rationale_labels(result)
    assert _GH_TOKEN not in json.dumps(out)


def test_redact_rationale_labels_preserves_values_on_redacted_key_collision():
    from graphify.extract import _redact_rationale_labels

    second_tok = "ghp_" + "z9Y8x7W6v5U4t3S2r1Q0p9O8n7M6l5K4j3I2"
    result = {
        "nodes": [
            {
                "id": "c1",
                "label": "ok",
                "file_type": "code",
                "metadata": {
                    _GH_TOKEN: "first_val",
                    "[redacted]": "literal_val",
                    second_tok: "third_val",
                },
            }
        ]
    }
    out = _redact_rationale_labels(result)
    md = out["nodes"][0]["metadata"]
    assert len(md) == 3
    assert set(md.values()) == {"first_val", "literal_val", "third_val"}
    assert _GH_TOKEN not in md and second_tok not in md
