"""Read-hook source extensions stay aligned with detect.CODE_EXTENSIONS.

Regression for #6034: `_HOOK_SOURCE_EXTS` used to be a hand-maintained tuple
that omitted `.dart` (and many other graphable suffixes), so the Read nudge
never fired on Flutter projects even when those files were in the graph.
`.json` stays on the skip set: config files must stay silent.
"""
from __future__ import annotations


def test_dart_in_hook_source_exts():
    from graphify.cli import _HOOK_SOURCE_EXTS

    assert ".dart" in _HOOK_SOURCE_EXTS


def test_hook_source_exts_cover_code_extensions():
    from graphify.cli import _HOOK_SKIP_EXTS, _HOOK_SOURCE_EXTS
    from graphify.detect import CODE_EXTENSIONS

    covered = set(_HOOK_SOURCE_EXTS) | set(_HOOK_SKIP_EXTS)
    missing = sorted({ext.lower() for ext in CODE_EXTENSIONS} - covered)
    assert missing == [], f"CODE_EXTENSIONS missing from hook gate or skip set: {missing}"
    assert ".json" not in _HOOK_SOURCE_EXTS


def test_hook_source_exts_keep_doc_suffixes():
    from graphify.cli import _HOOK_SOURCE_EXTS

    for ext in (".md", ".mdx", ".rst", ".txt"):
        assert ext in _HOOK_SOURCE_EXTS


def test_hook_source_exts_are_lowercase():
    from graphify.cli import _HOOK_SOURCE_EXTS

    assert all(ext == ext.lower() for ext in _HOOK_SOURCE_EXTS)
