"""#1656 — word counts are cached against each file's stat signature so
detect() doesn't re-parse every unchanged PDF/docx on each run just to size
the corpus.
"""
from __future__ import annotations

import os
from pathlib import Path

from graphify import cache


def _settle(path: Path) -> None:
    """Backdate mtime past the racily-clean window so the stat fastpath is
    allowed to serve this file.

    A just-written file is deliberately never trusted: its mtime tick may still
    be open, so a same-length rewrite could hide behind an identical
    (size, mtime_ns). See cache._stat_sig_fresh. Any test asserting a warm stat
    hit therefore has to settle the file first.
    """
    old = path.stat().st_mtime_ns - 10 * 1_000_000_000
    os.utime(path, ns=(old, old))


def test_word_count_cached_until_file_changes(tmp_path, monkeypatch):
    # Isolate the stat index to this tmp root.
    monkeypatch.setattr(cache, "_stat_index", {})
    monkeypatch.setattr(cache, "_stat_index_root", None)

    f = tmp_path / "doc.txt"
    f.write_text("one two three four five")
    _settle(f)

    calls = {"n": 0}
    def compute(p: Path) -> int:
        calls["n"] += 1
        return len(p.read_text().split())

    assert cache.cached_word_count(f, tmp_path, compute) == 5
    assert calls["n"] == 1
    # Second call, file unchanged → served from cache, compute NOT re-run.
    assert cache.cached_word_count(f, tmp_path, compute) == 5
    assert calls["n"] == 1

    # Change the file → recompute.
    f.write_text("only three words now")  # 4 words
    assert cache.cached_word_count(f, tmp_path, compute) == 4
    assert calls["n"] == 2


def test_word_count_augments_existing_hash_entry(tmp_path, monkeypatch):
    # cached_word_count must not clobber a hash already stored for the file.
    monkeypatch.setattr(cache, "_stat_index", {})
    monkeypatch.setattr(cache, "_stat_index_root", None)

    f = tmp_path / "m.py"
    f.write_text("x = 1\n")  # -> ["x", "=", "1"] == 3 tokens
    h = cache.file_hash(f, tmp_path)
    assert h
    wc = cache.cached_word_count(f, tmp_path, lambda p: len(p.read_text().split()))
    assert wc == 3
    # The hash entry survives alongside the word_count.
    assert cache.file_hash(f, tmp_path) == h
    key = str(cache._normalize_path(f).resolve())
    entry = cache._stat_index[key]
    # #1989: digests are now stored per salt under "hashes" (salt = path relative
    # to root == "m.py" here), co-located with the word_count.
    assert entry.get("hashes", {}).get("m.py") == h and entry.get("word_count") == 3


def test_file_hash_is_order_independent_across_roots(tmp_path, monkeypatch):
    """#1989: the stat-index memo must be keyed by the salt (path relative to
    root) that enters the digest, so the same (file, root) returns the same
    digest regardless of what root was hashed first."""
    import hashlib
    from graphify import cache
    monkeypatch.setattr(cache, "_stat_index", {})
    monkeypatch.setattr(cache, "_stat_index_root", None)

    root_a = tmp_path / "a"; root_a.mkdir()
    f = root_a / "doc.txt"; f.write_text("hello world\n")
    root_b = tmp_path / "b"; root_b.mkdir()  # f is NOT under root_b -> abs-path salt

    content = f.read_bytes()
    exp_rel = hashlib.sha256(content + b"\x00" + b"doc.txt").hexdigest()
    # The abs-path salt is case-preserving: it enters the digest as written, not
    # lowercased, so README.md and readme.md no longer collide on a case-sensitive
    # filesystem (#4925, #4937).
    exp_abs = hashlib.sha256(
        content + b"\x00" + str(cache._normalize_path(f).resolve()).replace("\\", "/").encode()
    ).hexdigest()

    # rel-first order
    assert cache.file_hash(f, root_a) == exp_rel
    assert cache.file_hash(f, root_b) == exp_abs      # not served the rel digest
    assert cache.file_hash(f, root_a) == exp_rel      # still stable

    # abs-first order, fresh index
    monkeypatch.setattr(cache, "_stat_index", {})
    monkeypatch.setattr(cache, "_stat_index_root", None)
    assert cache.file_hash(f, root_b) == exp_abs
    assert cache.file_hash(f, root_a) == exp_rel      # not served the abs digest


def test_file_hash_ignores_legacy_unsalted_entry(tmp_path, monkeypatch):
    """A pre-#1989 entry carrying a bare "hash" (no salt) is never trusted."""
    import hashlib
    from graphify import cache
    monkeypatch.setattr(cache, "_stat_index", {})
    monkeypatch.setattr(cache, "_stat_index_root", None)
    f = tmp_path / "m.py"; f.write_text("x = 1\n")
    st = f.stat()
    key = str(cache._normalize_path(f).resolve())
    cache._stat_index[key] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "hash": "deadbeef"}
    exp = hashlib.sha256(f.read_bytes() + b"\x00" + b"m.py").hexdigest()
    assert cache.file_hash(f, tmp_path) == exp        # recomputed, not "deadbeef"
    entry = cache._stat_index[key]
    assert "hash" not in entry and entry["hashes"]["m.py"] == exp


# --- cold-build fusion: one read serves the word count, the cache key and the
# --- manifest MD5 ------------------------------------------------------------

def _fresh_index(monkeypatch):
    import graphify.cache as cache
    monkeypatch.setattr(cache, "_stat_index", {})
    monkeypatch.setattr(cache, "_stat_index_root", None)
    monkeypatch.setattr(cache, "_RUN_MD5", {})
    monkeypatch.setattr(cache, "_RUN_HASH", {})
    monkeypatch.setattr(cache, "_ROOT_KEY_MEMO", {})
    return cache


def test_word_count_and_hash_matches_count_words(tmp_path, monkeypatch):
    """The fused read must reproduce count_words() exactly, including CRLF and
    a missing trailing newline, and store the same digest file_hash() computes."""
    import hashlib
    from graphify.detect import count_words

    cache = _fresh_index(monkeypatch)
    cases = {
        "a.py": b"x = 1\nprint(x)\n",
        "crlf.py": b"x = 1\r\nprint(x)\r\n",
        "noeol.py": b"one two three",
        "empty.py": b"",
    }
    for name, raw in cases.items():
        f = tmp_path / name
        f.write_bytes(raw)
        _settle(f)
        expected_wc = count_words(f)
        assert cache.cached_word_count_and_hash(f, tmp_path) == expected_wc, name
        expected = hashlib.sha256(raw + b"\x00" + name.encode()).hexdigest()
        assert cache.file_hash(f, tmp_path) == expected, name


def test_word_count_and_hash_serves_a_warm_entry_without_reading(tmp_path, monkeypatch):
    cache = _fresh_index(monkeypatch)
    f = tmp_path / "m.py"
    f.write_text("one two three\n")
    _settle(f)

    assert cache.cached_word_count_and_hash(f, tmp_path) == 3

    def _no_read(self):
        raise AssertionError("warm word count re-read the file")

    monkeypatch.setattr(Path, "read_bytes", _no_read)
    assert cache.cached_word_count_and_hash(f, tmp_path) == 3


def test_word_count_and_hash_primes_file_hash_without_a_second_read(tmp_path, monkeypatch):
    """A cold detect read must leave the stat index provably current, so the
    extraction cache key is a stat lookup instead of another full read."""
    cache = _fresh_index(monkeypatch)
    f = tmp_path / "m.py"
    f.write_text("x = 1\n")
    _settle(f)

    cache.cached_word_count_and_hash(f, tmp_path)

    def _no_read(self):
        raise AssertionError("file_hash re-read a file detect() already hashed")

    monkeypatch.setattr(Path, "read_bytes", _no_read)
    assert cache.file_hash(f, tmp_path)


def test_file_hash_serves_the_primed_digest_without_resolving(tmp_path, monkeypatch):
    """The primed digest is a per-build memo entry, so a cold load_cached() no
    longer pays two Path.resolve() calls per file for a key it already has."""
    import hashlib

    cache = _fresh_index(monkeypatch)
    f = tmp_path / "m.py"
    f.write_text("x = 1\n")
    _settle(f)
    cache.cached_word_count_and_hash(f, tmp_path)

    resolved: list[str] = []
    real_resolve = Path.resolve

    def counting_resolve(self, *a, **k):
        resolved.append(str(self))
        return real_resolve(self, *a, **k)

    monkeypatch.setattr(Path, "resolve", counting_resolve)
    expected = hashlib.sha256(f.read_bytes() + b"\x00" + b"m.py").hexdigest()
    assert cache.file_hash(f, tmp_path) == expected
    assert str(f) not in resolved


def test_primed_digest_is_not_served_after_the_file_changes(tmp_path, monkeypatch):
    import hashlib

    cache = _fresh_index(monkeypatch)
    f = tmp_path / "m.py"
    f.write_text("x = 1\n")
    _settle(f)
    cache.cached_word_count_and_hash(f, tmp_path)

    f.write_text("x = 2\n")            # same size, new content
    newer = f.stat().st_mtime_ns - 30_000_000_000
    os.utime(f, ns=(newer, newer))
    # Hash the bytes actually on disk (LF on POSIX, CRLF on Windows after
    # write_text's newline translation) so the digest is correct on any
    # platform: the point is that the FRESH content is served, not the stale
    # primed "x = 1" digest.
    expected = hashlib.sha256(f.read_bytes() + b"\x00" + b"m.py").hexdigest()
    assert cache.file_hash(f, tmp_path) == expected


def test_run_md5_is_not_served_while_the_mtime_tick_is_open(tmp_path, monkeypatch):
    """A file modified inside the granularity window is racily clean: its
    recorded MD5 must not be trusted (save_manifest reads it fresh instead)."""
    cache = _fresh_index(monkeypatch)
    f = tmp_path / "m.py"
    f.write_text("x = 1\n")   # deliberately NOT settled

    cache.cached_word_count_and_hash(f, tmp_path)
    assert cache.run_file_md5(f, f.stat()) is None


def test_run_md5_is_not_served_once_the_file_changes(tmp_path, monkeypatch):
    cache = _fresh_index(monkeypatch)
    f = tmp_path / "m.py"
    f.write_text("x = 1\n")
    _settle(f)
    cache.cached_word_count_and_hash(f, tmp_path)

    f.write_text("x = 2  # changed\n")
    _settle(f)
    assert cache.run_file_md5(f, f.stat()) is None


def test_markdown_ast_hash_keeps_frontmatter_after_word_count_priming(tmp_path):
    """detect()'s word count primes the plain (frontmatter-stripped) Markdown
    digest. An AST caller asks for the digest WITH frontmatter; it must not be
    served the primed one, or a frontmatter-only edit would reuse a stale entry."""
    from graphify import cache

    root = tmp_path
    doc = root / "page.md"
    doc.write_text("---\ntitle: A\n---\n# Body\ntext here\n", encoding="utf-8")
    cache._RUN_HASH.clear()
    cache.cached_word_count_and_hash(doc, root, cache_root=tmp_path / "out")
    plain = cache.file_hash(doc, root, cache_root=tmp_path / "out")
    with_fm = cache.file_hash(doc, root, cache_root=tmp_path / "out", include_frontmatter=True)
    assert plain != with_fm
    cache._RUN_HASH.clear()
    cache._stat_index.clear()
    assert with_fm == cache.file_hash(doc, root, cache_root=tmp_path / "fresh", include_frontmatter=True)
