"""effective_suffix and _memo_cwd memoization return the unmemoized result.

Both functions are hot in a build (830k and 418k calls on graphify's own source)
and both memoize a pure function of their string argument. These tests pin the
memoized output against the pre-memo implementation (the oracle) and check that
the mutable half — language overrides for effective_suffix, the cwd for a
relative path — is still read on every call.
"""

import os
from pathlib import Path

from graphify import rcfile
from graphify.extractors.resolution import _memo_cwd, _is_absolute_path_str

CASES = [
    "a.py", "a.PY", "a.tar.gz", ".bashrc", "a.", "a", "", ".", "..",
    "dir/.hidden", "dir/name.", "C:/x/y.py", "C:\\x\\y.py", "//server/share/a.ts",
    "a/b/c.d.ts", "trailing/", " spaced .py ", "unicode_é.py", "x.inc",
]


def _reference_suffix(path):
    suffix = Path(path).suffix
    active = rcfile._active()
    if not active:
        return suffix
    return active.get(suffix.lower(), suffix)


def test_effective_suffix_matches_reference():
    for case in CASES:
        assert rcfile.effective_suffix(case) == _reference_suffix(case), case
    # Path and str inputs agree (os.fspath normalizes both).
    for case in CASES:
        assert rcfile.effective_suffix(Path(case)) == rcfile.effective_suffix(case)


def test_effective_suffix_still_reads_overrides_per_call():
    rcfile.set_language_overrides({".inc": ".php"})
    try:
        assert rcfile.effective_suffix("x.inc") == ".php"
        assert rcfile.effective_suffix("x.py") == ".py"
    finally:
        rcfile.set_language_overrides(None)
    # The suffix cache must not freeze the override lookup.
    assert rcfile.effective_suffix("x.inc") == ".inc"


def test_is_absolute_memo_matches_pathlib():
    for case in CASES:
        assert _is_absolute_path_str(case) == Path(case).is_absolute(), case


def test_memo_cwd_is_empty_absolute_and_cwd_relative():
    # An absolute path memoizes to "" (no cwd needed). Use a path that is
    # absolute on the running platform: a drive-rooted path is absolute only
    # under the nt flavor, a slash-rooted one only under posix.
    abs_path = "C:/x/y.py" if os.name == "nt" else "/x/y.py"
    assert _memo_cwd(abs_path) == ""
    before = _memo_cwd("relative/y.py")
    assert before == os.getcwd()
    # A chdir must be observed: only the is_absolute answer is cached.
    old = os.getcwd()
    try:
        os.chdir(Path(old).parent)
        new = os.getcwd()
        if new != before:
            assert _memo_cwd("relative/y.py") == new
    finally:
        os.chdir(old)
