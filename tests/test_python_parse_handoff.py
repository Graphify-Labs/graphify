"""`extract_python` hands its parse to the rationale post-pass (engine.take_python_parse).

The post-pass used to re-read and re-parse the file, so every .py in a corpus
parsed twice. These pin the two things that make the handoff safe: the result is
identical to what the second parse produced, and the slot never survives the
call that filled it.
"""
from pathlib import Path

import pytest

from graphify import extract as E
from graphify.extractors import engine


MODULE = '''"""Module docstring."""
import os


# NOTE: the loader is lazy on purpose.
def load(name):
    """Load a thing.

    WHY: callers pass unresolved names.
    """
    return os.path.join(name, "x")


class Store:
    """A store."""

    def put(self, key):
        # IMPORTANT: keys are case-sensitive
        return key
'''


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "m.py"
    path.write_bytes(text.encode())
    return path


def _rationale_nodes(result: dict) -> list[dict]:
    return [n for n in result["nodes"] if n.get("file_type") == "rationale"]


def _without_handoff(tmp_path: Path, path: Path) -> dict:
    """`extract_python` with the slot emptied behind `_extract_generic`'s back —
    i.e. the re-read-and-re-parse path this change replaced."""
    generic = E._extract_generic

    def _no_stash(*args, **kwargs):
        result = generic(*args, **kwargs)
        engine._PYTHON_PARSE_HANDOFF.clear()
        return result

    E._extract_generic = _no_stash
    try:
        return E.extract_python(path, root=tmp_path)
    finally:
        E._extract_generic = generic


@pytest.mark.parametrize("text", [MODULE, MODULE.rstrip("\n")])
def test_handoff_result_matches_a_separate_reparse(tmp_path, text):
    """Element for element, in order, with and without a trailing newline.

    A file with no trailing newline is the case the handoff declines on purpose:
    `_extract_generic` appends one before parsing, so its tree is not a tree of
    the bytes on disk. Both sides must still agree either way.
    """
    path = _write(tmp_path, text)

    with_handoff = E.extract_python(path, root=tmp_path)
    reparsed = _without_handoff(tmp_path, path)

    # The module docstring and the two prefixed comments, so a silently empty
    # post-pass cannot pass this by comparing nothing.
    assert len(_rationale_nodes(with_handoff)) == 3
    for key in ("nodes", "edges"):
        assert len(with_handoff[key]) == len(reparsed[key])
        for mine, theirs in zip(with_handoff[key], reparsed[key]):
            assert mine == theirs


def test_slot_is_empty_after_every_extraction(tmp_path):
    path = _write(tmp_path, MODULE)
    E.extract_python(path, root=tmp_path)
    assert engine._PYTHON_PARSE_HANDOFF == []


def test_slot_is_empty_even_when_the_rationale_pass_is_skipped(tmp_path):
    """`extract_python` skips the post-pass on an extraction error; the tree it
    stashed must not be left behind for the next file to pick up."""
    path = _write(tmp_path, MODULE)
    generic = E._extract_generic

    def _errored(*args, **kwargs):
        return {**generic(*args, **kwargs), "error": "boom"}

    E._extract_generic = _errored
    try:
        E.extract_python(path, root=tmp_path)
    finally:
        E._extract_generic = generic
    assert engine._PYTHON_PARSE_HANDOFF == []


def test_handoff_is_declined_for_another_file(tmp_path):
    """The slot is keyed by path, so a stale entry is ignored, not used."""
    engine._stash_python_parse(str(tmp_path / "other.py"), b"x = 1\n", object())
    assert engine.take_python_parse(str(tmp_path / "m.py")) is None
    assert engine._PYTHON_PARSE_HANDOFF == []
