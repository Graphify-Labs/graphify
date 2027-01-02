import os
import shutil
import subprocess
import unicodedata
import pytest
from pathlib import Path
from graphify.detect import classify_file, count_words, detect, detect_incremental, save_manifest, FileType, _looks_like_paper, _is_ignored, _load_graphifyignore, _is_sensitive
from graphify import detect as detect_mod

FIXTURES = Path(__file__).parent / "fixtures"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
    )


def _make_git_dir(repo: Path) -> Path:
    """A minimal .git directory git itself accepts: HEAD, objects/, refs/ (#4444)."""
    dot_git = repo / ".git"
    (dot_git / "objects").mkdir(parents=True)
    (dot_git / "refs").mkdir()
    (dot_git / "HEAD").write_text("ref: refs/heads/main\n")
    return dot_git


def as_posix_list(paths) -> list[str]:
    """Normalize detect() output to forward slashes before matching on it.

    detect() returns native absolute paths, so a literal like
    ``"vendor/sub/important.py"`` never matches on Windows. That breaks positive
    assertions outright, and — worse — makes NEGATIVE ones
    (``not any(... in ...)``) pass unconditionally, so the property the test
    exists to guard is never actually checked.
    """
    return [Path(p).as_posix() for p in paths]

def test_classify_python():
    assert classify_file(Path("foo.py")) == FileType.CODE

def test_classify_typescript():
    assert classify_file(Path("bar.ts")) == FileType.CODE

@pytest.mark.parametrize("suffix", [".vh", ".VH"])
def test_detect_verilog_headers(tmp_path, suffix):
    header = tmp_path / f"defs{suffix}"
    header.write_text("`define WIDTH 8\n", encoding="utf-8")

    assert classify_file(header) == FileType.CODE
    result = detect(tmp_path)
    assert header.resolve() in {Path(path).resolve() for path in result["files"]["code"]}

def test_detect_incremental_requeues_changed_verilog_header(tmp_path):
    header = tmp_path / "defs.vh"
    header.write_text("`define WIDTH 8\n", encoding="utf-8")
    manifest_path = tmp_path / "graphify-out" / "manifest.json"

    full = detect(tmp_path)
    save_manifest(full["files"], manifest_path, root=tmp_path, kind="ast")

    warm = detect_incremental(tmp_path, manifest_path, kind="ast")
    assert warm["new_total"] == 0

    header.write_text("`define WIDTH 16\n", encoding="utf-8")
    changed = detect_incremental(tmp_path, manifest_path, kind="ast")
    assert header.resolve() in {
        Path(path).resolve() for path in changed["new_files"]["code"]
    }

def test_save_manifest_reuses_the_detect_read(tmp_path, monkeypatch):
    """detect()'s word-count read also supplies the manifest MD5, so a cold
    build does not open every source file a second time to hash it."""
    import hashlib
    import json

    mod = tmp_path / "mod.py"
    mod.write_text("x = 1\n", encoding="utf-8")
    # Settle the mtime past the racily-clean window so the recorded MD5 is
    # allowed to be served (see cache._stat_sig_fresh).
    old = mod.stat().st_mtime_ns - 10_000_000_000
    os.utime(mod, ns=(old, old))

    full = detect(tmp_path)

    def _boom(path):
        raise AssertionError("save_manifest re-read a file detect() already hashed")

    monkeypatch.setattr(detect_mod, "_md5_file", _boom)

    manifest_path = tmp_path / "graphify-out" / "manifest.json"
    save_manifest(full["files"], str(manifest_path), root=tmp_path, kind="ast")

    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["mod.py"]["ast_hash"] == hashlib.md5(mod.read_bytes()).hexdigest()


def test_save_manifest_reuses_prior_hash_for_unchanged_rows(tmp_path, monkeypatch):
    """A manifest re-save on an unchanged file must not open it again: the
    previous row's ast_hash is provably current by mtime, the same rule the
    incremental gate trusts."""
    import json

    mod = tmp_path / "mod.py"
    mod.write_text("x = 1\n", encoding="utf-8")
    old = mod.stat().st_mtime_ns - 10_000_000_000
    os.utime(mod, ns=(old, old))

    manifest_path = tmp_path / "graphify-out" / "manifest.json"
    files = {"code": [str(mod)]}
    save_manifest(files, str(manifest_path), root=tmp_path, kind="ast")
    first = json.loads(manifest_path.read_text(encoding="utf-8"))

    def _boom(path):
        raise AssertionError("unchanged manifest row was re-hashed from disk")

    monkeypatch.setattr(detect_mod, "_md5_file", _boom)
    save_manifest(files, str(manifest_path), root=tmp_path, kind="ast")
    assert json.loads(manifest_path.read_text(encoding="utf-8")) == first


def test_save_manifest_rehashes_a_row_whose_mtime_moved(tmp_path, monkeypatch):
    import hashlib
    import json

    mod = tmp_path / "mod.py"
    mod.write_text("x = 1\n", encoding="utf-8")
    old = mod.stat().st_mtime_ns - 10_000_000_000
    os.utime(mod, ns=(old, old))
    manifest_path = tmp_path / "graphify-out" / "manifest.json"
    files = {"code": [str(mod)]}
    save_manifest(files, str(manifest_path), root=tmp_path, kind="ast")

    mod.write_text("x = 2\n", encoding="utf-8")
    older = mod.stat().st_mtime_ns - 20_000_000_000
    os.utime(mod, ns=(older, older))
    expected = hashlib.md5(mod.read_bytes()).hexdigest()

    save_manifest(files, str(manifest_path), root=tmp_path, kind="ast")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["mod.py"]["ast_hash"] == expected


def test_classify_powershell_module():
    # #1315: .psm1 modules were never indexed (CODE_EXTENSIONS gap).
    assert classify_file(Path("Utils.psm1")) == FileType.CODE

def test_classify_powershell_manifest():
    # #1331: .psd1 manifests must be classified as CODE so the manifest extractor runs.
    assert classify_file(Path("MyModule.psd1")) == FileType.CODE

def test_classify_markdown():
    assert classify_file(Path("README.md")) == FileType.DOCUMENT

def test_classify_skill():
    # #1901: .skill agent files (Markdown with YAML frontmatter) were dropped as unclassified.
    assert classify_file(Path("10_Orchestrator.skill")) == FileType.DOCUMENT

def test_classify_pdf():
    assert classify_file(Path("paper.pdf")) == FileType.PAPER

def test_classify_pdf_in_xcassets_skipped():
    # PDFs inside Xcode asset catalogs are vector icons, not papers
    asset_pdf = Path("MyApp/Images.xcassets/icon.imageset/icon.pdf")
    assert classify_file(asset_pdf) is None

def test_classify_pdf_in_xcassets_root_skipped():
    asset_pdf = Path("Pods/HXPHPicker/Assets.xcassets/photo.pdf")
    assert classify_file(asset_pdf) is None

def test_classify_unknown_returns_none():
    assert classify_file(Path("archive.zip")) is None

def test_classify_image():
    assert classify_file(Path("screenshot.png")) == FileType.IMAGE
    assert classify_file(Path("design.jpg")) == FileType.IMAGE
    assert classify_file(Path("diagram.webp")) == FileType.IMAGE

def test_count_words_sample_md():
    words = count_words(FIXTURES / "sample.md")
    assert words > 5

def test_detect_finds_fixtures():
    result = detect(FIXTURES)
    assert result["total_files"] >= 2
    assert "code" in result["files"]
    assert "document" in result["files"]

def test_detect_warns_small_corpus():
    result = detect(FIXTURES)
    assert result["needs_graph"] is False
    assert result["warning"] is not None

def test_detect_skips_noise_dot_dirs():
    """Noise dot dirs (.next, .nuxt, .graphify cache, …) are skipped (#873).
    Non-noise dot dirs (.github, .claude, …) are now allowed through."""
    result = detect(FIXTURES)
    for files in result["files"].values():
        for f in files:
            # graphify's own cache is always skipped
            assert "/.graphify/" not in f
            # well-known framework caches are always skipped
            for noise in ("/.next/", "/.nuxt/", "/.turbo/", "/.angular/"):
                assert noise not in f


def test_detect_skips_obsidian_vault_metadata_dirs(tmp_path):
    """Obsidian metadata and plugin caches are not part of the source corpus (#2493)."""
    for directory in (".obsidian", ".smart-env"):
        metadata_dir = tmp_path / directory
        metadata_dir.mkdir()
        (metadata_dir / "state.json").write_text("{}")
    trash_dir = tmp_path / ".trash"
    trash_dir.mkdir()
    (trash_dir / "state.json").write_text("{}")
    (tmp_path / "project.json").write_text("{}")

    result = detect(tmp_path)

    assert result["files"]["code"] == [
        str(trash_dir / "state.json"),
        str(tmp_path / "project.json"),
    ]


def test_classify_md_paper_by_signals(tmp_path):
    """A .md file with enough paper signals should classify as PAPER."""
    paper = tmp_path / "paper.md"
    paper.write_text(
        "# Abstract\n\nWe propose a new method. See [1] and [23].\n"
        "This work was published in the Journal of AI. ArXiv preprint.\n"
        "See Equation 3 for details. \\cite{vaswani2017}.\n"
    )
    assert classify_file(paper) == FileType.PAPER


def test_classify_md_doc_without_signals(tmp_path):
    """A plain .md file without paper signals should stay DOCUMENT."""
    doc = tmp_path / "notes.md"
    doc.write_text("# My Notes\n\nHere are some notes about the project.\n")
    assert classify_file(doc) == FileType.DOCUMENT


def test_classify_attention_paper():
    """The real attention paper file should be classified as PAPER."""
    paper_path = Path("/home/safi/graphify_eval/papers/attention_is_all_you_need.md")
    if paper_path.exists():
        result = classify_file(paper_path)
        assert result == FileType.PAPER


def test_graphifyignore_excludes_file(tmp_path):
    """Files matching .graphifyignore patterns are excluded from detect()."""
    (tmp_path / ".graphifyignore").write_text("vendor/\n*.generated.py\n")
    vendor = tmp_path / "vendor"
    vendor.mkdir()
    (vendor / "lib.py").write_text("x = 1")
    (tmp_path / "main.py").write_text("print('hi')")
    (tmp_path / "schema.generated.py").write_text("x = 1")

    result = detect(tmp_path)
    file_list = result["files"]["code"]
    assert any("main.py" in f for f in file_list)
    assert not any("vendor" in f for f in file_list)
    assert not any("generated" in f for f in file_list)
    assert result["graphifyignore_patterns"] == 2


def test_graphifyignore_matches_nfd_path_with_nfc_pattern(tmp_path):
    """An accented pattern excludes its directory even when the FS stores NFD.

    macOS returns filenames in NFD ("c" + U+0327) while editors write ignore
    files in NFC (U+00E7). Without normalization the two compare unequal and
    the rule silently does nothing — the files get scanned, and docs/PDFs are
    sent to an LLM despite an explicit exclusion.
    """
    nfc_name = unicodedata.normalize("NFC", "Or\u00e7amento")
    nfd_name = unicodedata.normalize("NFD", nfc_name)
    assert nfc_name != nfd_name  # guard: the two forms really do differ

    (tmp_path / ".graphifyignore").write_text(f"{nfc_name}/\n", encoding="utf-8")
    secret_dir = tmp_path / nfd_name
    secret_dir.mkdir()
    (secret_dir / "contrato.py").write_text("x = 1")
    (tmp_path / "main.py").write_text("print('hi')")

    result = detect(tmp_path)
    file_list = result["files"]["code"]
    assert any("main.py" in f for f in file_list)
    assert not any("contrato.py" in f for f in file_list)


def test_graphifyignore_matches_nfc_path_with_nfd_pattern(tmp_path):
    """The reverse direction also holds: NFD pattern, NFC path on disk."""
    nfc_name = unicodedata.normalize("NFC", "Or\u00e7amento")
    nfd_name = unicodedata.normalize("NFD", nfc_name)

    (tmp_path / ".graphifyignore").write_text(f"{nfd_name}/\n", encoding="utf-8")
    d = tmp_path / nfc_name
    d.mkdir()
    (d / "contrato.py").write_text("x = 1")
    (tmp_path / "main.py").write_text("print('hi')")

    result = detect(tmp_path)
    file_list = result["files"]["code"]
    assert any("main.py" in f for f in file_list)
    assert not any("contrato.py" in f for f in file_list)


def test_graphifyignore_ascii_patterns_unaffected(tmp_path):
    """Normalization is a no-op for ASCII patterns — no regression."""
    (tmp_path / ".graphifyignore").write_text("vendor/\n")
    v = tmp_path / "vendor"
    v.mkdir()
    (v / "lib.py").write_text("x = 1")
    (tmp_path / "main.py").write_text("x = 1")

    result = detect(tmp_path)
    file_list = result["files"]["code"]
    assert any("main.py" in f for f in file_list)
    assert not any("vendor" in f for f in file_list)


def test_graphifyignore_missing_is_fine(tmp_path):
    """No .graphifyignore is not an error."""
    (tmp_path / "main.py").write_text("x = 1")
    result = detect(tmp_path)
    assert result["graphifyignore_patterns"] == 0


def test_graphifyignore_comments_ignored(tmp_path):
    """Comment lines in .graphifyignore are not treated as patterns."""
    (tmp_path / ".graphifyignore").write_text("# this is a comment\n\nmain.py\n")
    (tmp_path / "main.py").write_text("x = 1")
    (tmp_path / "other.py").write_text("x = 2")
    result = detect(tmp_path)
    assert not any("main.py" in f for f in result["files"]["code"])
    assert any("other.py" in f for f in result["files"]["code"])


def test_graphifyignore_utf8_bom_first_pattern_honored(tmp_path):
    """A UTF-8 BOM at the start of .graphifyignore must not corrupt the first
    pattern (#2163): git strips a single leading BOM, so `*.log` on line 1
    must still exclude app.log."""
    (tmp_path / ".graphifyignore").write_bytes(b"\xef\xbb\xbf*.log\nbuild/\n")
    build = tmp_path / "build"
    build.mkdir()
    (build / "lib.py").write_text("x = 1")
    (tmp_path / "app.log").write_text("log line")
    (tmp_path / "main.py").write_text("print('hi')")

    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    assert not any("app.log" in f for f in all_files), "BOM'd first pattern was dropped"
    assert not any("build" in f for f in all_files)
    assert any("main.py" in f for f in all_files)
    assert result["graphifyignore_patterns"] == 2


def test_gitignore_utf8_bom_matches_git(tmp_path):
    """A BOM'd .gitignore first pattern must match, exactly like git (#2163)."""
    (tmp_path / ".gitignore").write_bytes(b"\xef\xbb\xbf*.log\n")
    (tmp_path / "app.log").write_text("log line")
    (tmp_path / "main.py").write_text("print('hi')")

    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    assert not any("app.log" in f for f in all_files)
    assert any("main.py" in f for f in all_files)


def test_graphifyignore_bom_only_file(tmp_path):
    """A .graphifyignore containing only a BOM yields zero patterns, not one
    bogus U+FEFF pattern (#2163)."""
    (tmp_path / ".graphifyignore").write_bytes(b"\xef\xbb\xbf")
    (tmp_path / "main.py").write_text("x = 1")

    result = detect(tmp_path)
    assert result["graphifyignore_patterns"] == 0
    assert any("main.py" in f for f in result["files"]["code"])


def test_graphifyignore_bom_then_comment(tmp_path):
    """A BOM followed by a comment must still parse as a comment, not become
    a `\\ufeff# comment` pattern (#2163)."""
    (tmp_path / ".graphifyignore").write_bytes(b"\xef\xbb\xbf# comment\nmain.py\n")
    (tmp_path / "main.py").write_text("x = 1")
    (tmp_path / "other.py").write_text("x = 2")

    result = detect(tmp_path)
    assert not any("main.py" in f for f in result["files"]["code"])
    assert any("other.py" in f for f in result["files"]["code"])
    assert result["graphifyignore_patterns"] == 1, "BOM'd comment became a pattern"


def test_nested_gitignore_utf8_bom(tmp_path):
    """A BOM'd .gitignore below the scan root (loaded live during the walk,
    #1206 path) must also have its first pattern honored (#2163)."""
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / ".gitignore").write_bytes(b"\xef\xbb\xbf*.log\n")
    (sub / "app.log").write_text("log line")
    (sub / "keep.py").write_text("x = 1")

    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    assert not any("app.log" in f for f in all_files)
    assert any("keep.py" in f for f in all_files)


def test_git_info_exclude_utf8_bom(tmp_path):
    """A BOM at the start of $GIT_DIR/info/exclude must not corrupt the first
    pattern either (#2163) — second read site in _load_graphifyignore."""
    (tmp_path / ".git" / "info").mkdir(parents=True)
    (tmp_path / ".git" / "info" / "exclude").write_bytes(b"\xef\xbb\xbfsecrets/\n")
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "x.py").write_text("token = 'x'")
    (tmp_path / "real.py").write_text("def real(): pass")

    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    assert not any("secrets" in f for f in all_files), "BOM'd info/exclude pattern was dropped"
    assert any("real.py" in f for f in all_files)


def test_detect_follows_symlinked_directory(requires_symlinks, tmp_path):
    real_dir = tmp_path / "real_lib"
    real_dir.mkdir()
    (real_dir / "util.py").write_text("x = 1")
    (tmp_path / "linked_lib").symlink_to(real_dir)

    result_no = detect(tmp_path, follow_symlinks=False)
    result_yes = detect(tmp_path, follow_symlinks=True)

    assert any("real_lib" in f for f in result_no["files"]["code"])
    assert not any("linked_lib" in f for f in result_no["files"]["code"])
    assert any("linked_lib" in f for f in result_yes["files"]["code"])


def test_detect_follows_symlinked_file(requires_symlinks, tmp_path):
    (tmp_path / "real.py").write_text("x = 1")
    (tmp_path / "link.py").symlink_to(tmp_path / "real.py")

    result = detect(tmp_path, follow_symlinks=True)
    code = result["files"]["code"]
    assert any("real.py" in f for f in code)
    assert any("link.py" in f for f in code)


def test_graphifyignore_hermetic_without_vcs(tmp_path):
    """Without a VCS root, parent .graphifyignore does NOT apply (hermetic)."""
    (tmp_path / ".graphifyignore").write_text("vendor/\n")
    sub = tmp_path / "packages" / "mylib"
    sub.mkdir(parents=True)
    (sub / "main.py").write_text("x = 1")
    vendor = sub / "vendor"
    vendor.mkdir()
    (vendor / "dep.py").write_text("y = 2")

    result = detect(sub)
    code_files = result["files"]["code"]
    assert any("main.py" in f for f in code_files)
    # parent .graphifyignore must NOT leak into a non-VCS scan
    assert any("vendor" in f for f in code_files)
    assert result["graphifyignore_patterns"] == 0


def test_graphifyignore_discovered_from_parent_in_vcs(tmp_path):
    """Inside a VCS repo, parent .graphifyignore applies to subdirectory scans."""
    _make_git_dir(tmp_path)
    (tmp_path / ".graphifyignore").write_text("vendor/\n")
    sub = tmp_path / "packages" / "mylib"
    sub.mkdir(parents=True)
    (sub / "main.py").write_text("x = 1")
    vendor = sub / "vendor"
    vendor.mkdir()
    (vendor / "dep.py").write_text("y = 2")

    result = detect(sub)
    code_files = result["files"]["code"]
    assert any("main.py" in f for f in code_files)
    assert not any("vendor" in f for f in code_files)
    assert result["graphifyignore_patterns"] >= 1


def test_graphifyignore_stops_at_git_boundary(tmp_path):
    """Upward search stops at the git repo root (.git directory)."""
    (tmp_path / ".graphifyignore").write_text("main.py\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    _make_git_dir(repo)
    sub = repo / "sub"
    sub.mkdir()
    (sub / "main.py").write_text("x = 1")

    result = detect(sub)
    code_files = result["files"]["code"]
    assert any("main.py" in f for f in code_files)
    assert result["graphifyignore_patterns"] == 0


def test_graphifyignore_at_git_root_is_included(tmp_path):
    """A .graphifyignore at the git repo root is included when scanning a subdir."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _make_git_dir(repo)
    (repo / ".graphifyignore").write_text("vendor/\n")
    sub = repo / "packages" / "mylib"
    sub.mkdir(parents=True)
    (sub / "main.py").write_text("x = 1")
    vendor = sub / "vendor"
    vendor.mkdir()
    (vendor / "dep.py").write_text("y = 2")

    result = detect(sub)
    code_files = result["files"]["code"]
    assert any("main.py" in f for f in code_files)
    assert not any("vendor" in f for f in code_files)
    assert result["graphifyignore_patterns"] == 1


def test_gitignore_nested_below_root_excludes_file(tmp_path):
    """A .gitignore in a subdirectory below the scan root is honored too (#1206).

    Previously only the scan root and its ancestors were read, so a
    .gitignore sitting inside e.g. vendor/sub/ was silently skipped.
    """
    (tmp_path / ".gitignore").write_text("*.log\n")
    sub = tmp_path / "vendor" / "sub"
    sub.mkdir(parents=True)
    (sub / ".gitignore").write_text("secret.txt\n")
    (tmp_path / "root.py").write_text("x = 1")
    (tmp_path / "root.log").write_text("noise")
    (sub / "keep.py").write_text("y = 2")
    (sub / "secret.txt").write_text("shh")

    result = detect(tmp_path)
    code_files = result["files"]["code"]
    assert any("root.py" in f for f in code_files)
    assert any("keep.py" in f for f in code_files)
    assert not any("root.log" in f for f in code_files)
    assert not any("secret.txt" in f for f in code_files)
    assert result["graphifyignore_patterns"] == 2


def test_gitignore_keeps_tracked_file_but_drops_untracked_sibling(tmp_path):
    """Gitignore rules do not apply to tracked files, matching Git itself (#2759)."""
    _git(tmp_path, "init", "-q")
    storage = tmp_path / "storage"
    storage.mkdir()
    tracked = storage / "fileWatcher.js"
    tracked.write_text("export function watch(){ return 1; }", encoding="utf-8")
    app = tmp_path / "app.js"
    app.write_text("export function ok(){ return 2; }", encoding="utf-8")
    _git(tmp_path, "add", "storage/fileWatcher.js", "app.js")

    (tmp_path / ".gitignore").write_text("storage/\n", encoding="utf-8")
    untracked = storage / "scratch.js"
    untracked.write_text("export function scratch(){ return 3; }", encoding="utf-8")

    result = detect(tmp_path)
    code = {Path(path).name for path in result["files"]["code"]}

    assert code == {"app.js", "fileWatcher.js"}
    assert str(untracked) in result["ignored"]
    assert str(tracked) not in result["ignored"]


def test_graphifyignore_still_excludes_git_tracked_file(tmp_path):
    """A graph-specific exclusion remains authoritative for tracked paths."""
    _git(tmp_path, "init", "-q")
    storage = tmp_path / "storage"
    storage.mkdir()
    tracked = storage / "fileWatcher.js"
    tracked.write_text("export function watch(){ return 1; }", encoding="utf-8")
    _git(tmp_path, "add", "storage/fileWatcher.js")
    (tmp_path / ".graphifyignore").write_text("storage/\n", encoding="utf-8")

    result = detect(tmp_path)

    assert str(tracked) not in result["files"]["code"]
    assert any(entry.rstrip(os.sep) == str(storage) for entry in result["ignored"])


def test_tracked_gitignore_exemption_works_for_subdirectory_scan(tmp_path):
    """Tracked paths are repo-relative even when the requested scan root is nested."""
    _git(tmp_path, "init", "-q")
    project = tmp_path / "packages" / "app"
    storage = project / "storage"
    storage.mkdir(parents=True)
    tracked = storage / "fileWatcher.js"
    tracked.write_text("export function watch(){ return 1; }", encoding="utf-8")
    _git(tmp_path, "add", "packages/app/storage/fileWatcher.js")
    (tmp_path / ".gitignore").write_text("storage/\n", encoding="utf-8")

    result = detect(project)

    assert str(tracked) in result["files"]["code"]


def test_ignored_predicate_keeps_git_tracked_ignored_file(tmp_path):
    """Watch reconciliation must agree with detect() for tracked paths (#2759)."""
    _git(tmp_path, "init", "-q")
    tracked = tmp_path / "tracked.py"
    tracked.write_text("value = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "tracked.py")
    (tmp_path / ".gitignore").write_text("tracked.py\n", encoding="utf-8")

    ignored = detect_mod.ignored_predicate(tmp_path, gitignore=True)

    assert ignored(tracked) is False


def test_extra_exclude_still_excludes_git_tracked_file(tmp_path):
    """CLI/persisted excludes are graph-level intent, not Git ignore rules."""
    _git(tmp_path, "init", "-q")
    tracked = tmp_path / "tracked.py"
    tracked.write_text("value = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "tracked.py")

    result = detect(tmp_path, extra_excludes=["tracked.py"])

    assert str(tracked) not in result["files"]["code"]
    assert str(tracked) in result["ignored"]


def test_git_tracking_probe_failure_preserves_ignore_behavior(
    tmp_path, monkeypatch
):
    """A missing/broken Git command must not fail open or abort discovery."""
    _git(tmp_path, "init", "-q")
    ignored_file = tmp_path / "ignored.py"
    ignored_file.write_text("value = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "ignored.py")
    (tmp_path / ".gitignore").write_text("ignored.py\n", encoding="utf-8")

    def _git_unavailable(*args, **kwargs):
        raise OSError("git unavailable")

    monkeypatch.setattr(detect_mod.subprocess, "run", _git_unavailable)

    result = detect(tmp_path)

    assert str(ignored_file) not in result["files"]["code"]
    assert str(ignored_file) in result["ignored"]


def test_git_lsfiles_skipped_when_no_gitignore_contributes(tmp_path, monkeypatch):
    """Optimization (#2759): a git repo with no .gitignore in play must not pay
    the `git ls-files` subprocess — nothing can be gitignore-dropped, so the
    tracked-exemption is moot. A .gitignore that DOES contribute still probes."""
    _git(tmp_path, "init", "-q")
    (tmp_path / "app.py").write_text("value = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "app.py")

    real_run = detect_mod.subprocess.run
    calls = {"ls_files": 0}

    def _spy(args, *a, **k):
        if isinstance(args, list) and "ls-files" in args:
            calls["ls_files"] += 1
        return real_run(args, *a, **k)

    monkeypatch.setattr(detect_mod.subprocess, "run", _spy)

    # No .gitignore anywhere -> gitignore contributes nothing -> no probe.
    detect(tmp_path)
    assert calls["ls_files"] == 0, "git ls-files ran despite no .gitignore in play"

    # Add a .gitignore -> gitignore now contributes -> probe happens (once).
    (tmp_path / ".gitignore").write_text("build/\n", encoding="utf-8")
    calls["ls_files"] = 0
    detect(tmp_path)
    assert calls["ls_files"] >= 1, "git ls-files skipped even though .gitignore is present"


def test_gitignore_nested_below_root_prunes_whole_directory(tmp_path):
    """A nested .gitignore excluding a directory prevents descending into it."""
    sub = tmp_path / "vendor" / "sub"
    sub.mkdir(parents=True)
    (sub / ".gitignore").write_text("build/\n")
    build = sub / "build"
    build.mkdir()
    (build / "generated.py").write_text("x = 1")
    (sub / "keep.py").write_text("y = 2")

    result = detect(tmp_path)
    code_files = result["files"]["code"]
    assert any("keep.py" in f for f in code_files)
    assert not any("generated.py" in f for f in code_files)


def test_gitignore_nested_negation_overrides_broader_root_rule(tmp_path):
    """A closer (nested) .gitignore's `!` re-include wins over a root exclude,
    matching git's closer-file-wins precedence. Uses .py so classification lands
    in the deterministic `code` bucket."""
    (tmp_path / ".gitignore").write_text("*.py\n")
    sub = tmp_path / "vendor" / "sub"
    sub.mkdir(parents=True)
    (sub / ".gitignore").write_text("!important.py\n")
    (tmp_path / "root.py").write_text("a = 1")
    (sub / "important.py").write_text("b = 1")
    (sub / "other.py").write_text("c = 1")

    result = detect(tmp_path)
    code = as_posix_list(result["files"]["code"])
    # nested `!important.py` re-includes it despite the root `*.py` exclude...
    assert any(f.endswith("vendor/sub/important.py") for f in code)
    # ...while the root-excluded and non-re-included files stay out
    assert not any(f.endswith("root.py") for f in code)
    assert not any(f.endswith("other.py") for f in code)


def test_nested_ignore_overrides_git_info_exclude_and_root(tmp_path):
    """Precedence across all three sources: a nested `.gitignore` `!` re-include
    outranks both a root `.gitignore` and `.git/info/exclude` (lowest, from
    #1810), while an info/exclude-only file with no re-include stays out."""
    (tmp_path / ".git" / "info").mkdir(parents=True)
    (tmp_path / ".git" / "info" / "exclude").write_text("*.py\n")
    (tmp_path / ".gitignore").write_text("keep.py\n")           # root also excludes it
    sub = tmp_path / "a" / "b"
    sub.mkdir(parents=True)
    (sub / ".gitignore").write_text("!keep.py\n")               # nearest wins -> re-included
    (sub / "keep.py").write_text("x = 1")
    (tmp_path / "drop.py").write_text("y = 1")                  # only info/exclude -> excluded

    result = detect(tmp_path)
    code = as_posix_list(result["files"]["code"])
    assert any(f.endswith("a/b/keep.py") for f in code), "nested ! must beat root + info/exclude"
    assert not any(f.endswith("drop.py") for f in code)


def _git_init(path):
    if shutil.which("git") is None:  # pragma: no cover
        pytest.skip("git not available")
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)


def test_configured_core_excludes_file_is_honoured(tmp_path):
    """A file git ignores only through core.excludesFile must stay out of the
    graph too (#4335)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git_init(repo)
    excludes = tmp_path / "my-ignore"
    excludes.write_text("secret.py\n")
    subprocess.run(["git", "-C", str(repo), "config", "core.excludesFile", str(excludes)],
                   check=True, capture_output=True)
    (repo / "a.py").write_text("x = 1")
    (repo / "secret.py").write_text("SECRET = 'abc'")

    code = as_posix_list(detect(repo)["files"]["code"])
    assert not any(f.endswith("secret.py") for f in code)
    assert any(f.endswith("a.py") for f in code)


def test_default_global_git_ignore_is_honoured(tmp_path):
    """With core.excludesFile unset git still reads ~/.config/git/ignore (or
    $XDG_CONFIG_HOME/git/ignore); HOME is sandboxed by conftest (#4335)."""
    (Path.home() / ".config" / "git").mkdir(parents=True)
    (Path.home() / ".config" / "git" / "ignore").write_text("**/config.local.json\nsecret.py\n")
    (tmp_path / ".git").mkdir()
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.local.json").write_text('{"token": "x"}')
    (tmp_path / "secret.py").write_text("SECRET = 'abc'")
    (tmp_path / "a.py").write_text("x = 1")

    files = as_posix_list(f for fs in detect(tmp_path)["files"].values() for f in fs)
    assert not any(f.endswith("secret.py") or f.endswith("config.local.json") for f in files)
    assert any(f.endswith("a.py") for f in files)


def test_xdg_config_home_global_git_ignore_is_honoured(tmp_path, monkeypatch):
    xdg = tmp_path / "xdg"
    (xdg / "git").mkdir(parents=True)
    (xdg / "git" / "ignore").write_text("secret.py\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "secret.py").write_text("SECRET = 'abc'")
    (repo / "a.py").write_text("x = 1")

    code = as_posix_list(detect(repo)["files"]["code"])
    assert not any(f.endswith("secret.py") for f in code)
    assert any(f.endswith("a.py") for f in code)


def test_global_git_ignore_ranks_lowest_and_respects_no_gitignore(tmp_path):
    """A project `.gitignore` `!` re-include beats the global file, and
    --no-gitignore turns the global file off like the other git sources."""
    (Path.home() / ".config" / "git").mkdir(parents=True)
    (Path.home() / ".config" / "git" / "ignore").write_text("*.py\n")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".gitignore").write_text("!keep.py\n")
    (tmp_path / "keep.py").write_text("x = 1")
    (tmp_path / "drop.py").write_text("y = 1")

    code = as_posix_list(detect(tmp_path)["files"]["code"])
    assert any(f.endswith("keep.py") for f in code), "project ! must beat the global file"
    assert not any(f.endswith("drop.py") for f in code)

    code = as_posix_list(detect(tmp_path, gitignore=False)["files"]["code"])
    assert any(f.endswith("drop.py") for f in code)


def test_global_git_ignore_needs_a_git_repo(tmp_path):
    """git only applies its global excludes inside a repo; neither should we."""
    (Path.home() / ".config" / "git").mkdir(parents=True)
    (Path.home() / ".config" / "git" / "ignore").write_text("secret.py\n")
    (tmp_path / "secret.py").write_text("SECRET = 'abc'")

    code = as_posix_list(detect(tmp_path)["files"]["code"])
    assert any(f.endswith("secret.py") for f in code)


def test_detect_handles_circular_symlinks(requires_symlinks, tmp_path):
    sub = tmp_path / "a"
    sub.mkdir()
    (sub / "main.py").write_text("x = 1")
    (sub / "loop").symlink_to(tmp_path)

    result = detect(tmp_path, follow_symlinks=True)
    assert any("main.py" in f for f in result["files"]["code"])


def test_detect_default_does_not_auto_follow_direct_symlink_child(requires_symlinks, tmp_path):
    """Symlink directory following is explicit opt-in."""
    real_dir = tmp_path / "real_lib"
    real_dir.mkdir()
    (real_dir / "util.py").write_text("x = 1")
    (tmp_path / "linked_lib").symlink_to(real_dir)

    result = detect(tmp_path)
    assert any("real_lib" in f for f in result["files"]["code"])
    assert not any("linked_lib" in f for f in result["files"]["code"])


def test_detect_default_does_not_follow_when_no_symlinks(tmp_path):
    """Ordinary scans still walk normal directories by default."""
    (tmp_path / "main.py").write_text("x = 1")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "other.py").write_text("y = 2")

    result = detect(tmp_path)
    assert any("main.py" in f for f in result["files"]["code"])
    assert any("other.py" in f for f in result["files"]["code"])


def test_detect_explicit_false_overrides_auto_detect(requires_symlinks, tmp_path):
    """An explicit follow_symlinks=False skips symlinked directories."""
    real_dir = tmp_path / "real_lib"
    real_dir.mkdir()
    (real_dir / "util.py").write_text("x = 1")
    (tmp_path / "linked_lib").symlink_to(real_dir)

    # Explicit False overrides auto-detect; symlink contents must NOT appear.
    result = detect(tmp_path, follow_symlinks=False)
    assert not any("linked_lib" in f for f in result["files"]["code"])


def test_detect_skips_out_of_root_symlinked_directory_even_when_following(requires_symlinks, tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("token = 'outside'")
    (root / "linked_secret").symlink_to(outside)

    result = detect(root, follow_symlinks=True)

    assert not any("linked_secret" in f for f in result["files"]["code"])
    assert any("symlink target outside scan root" in item for item in result["skipped_sensitive"])


def test_detect_skips_out_of_root_symlinked_file_by_default(requires_symlinks, tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("token = 'outside'")
    (root / "secret_link.py").symlink_to(outside / "secret.py")

    result = detect(root)

    assert not any("secret_link.py" in f for f in result["files"]["code"])
    assert any("symlink target outside scan root" in item for item in result["skipped_sensitive"])


def test_detect_incremental_propagates_follow_symlinks(requires_symlinks, tmp_path, monkeypatch):
    """detect_incremental must forward follow_symlinks so symlinked sub-trees
    appear in incremental scans the same way they appear in full scans."""
    monkeypatch.chdir(tmp_path)

    real_dir = tmp_path / "real_corpus"
    real_dir.mkdir()
    (real_dir / "note.md").write_text("# real note\n\nsome content")
    (tmp_path / "linked_corpus").symlink_to(real_dir)

    # Store manifest inside graphify-out/ so it is pruned by _SKIP_DIRS
    # and doesn't get re-detected as a code file now that .json is indexed.
    manifest_dir = tmp_path / "graphify-out"
    manifest_dir.mkdir()
    manifest_path = str(manifest_dir / "manifest.json")

    # Without following symlinks, the symlinked dir contents are invisible.
    no_link = detect_incremental(tmp_path, manifest_path, follow_symlinks=False)
    assert not any("linked_corpus" in f for f in no_link["files"]["document"])

    # With follow_symlinks=True, the symlinked dir contents appear and are new.
    yes_link = detect_incremental(tmp_path, manifest_path, follow_symlinks=True)
    assert any("linked_corpus" in f for f in yes_link["files"]["document"])
    assert yes_link["new_total"] >= 2  # real + linked

    # After saving manifest, a second incremental scan should see no changes.
    save_manifest(yes_link["files"], manifest_path)
    second = detect_incremental(tmp_path, manifest_path, follow_symlinks=True)
    assert second["new_total"] == 0


def test_detect_incremental_survives_dict_valued_mtime(tmp_path, monkeypatch):
    """A schema-drifted manifest whose entry stores mtime as a nested dict
    (instead of a float) must not crash detect_incremental (#1163). The guard
    coerces the bad mtime to None so the file is re-verified by content hash and
    treated as new, rather than blowing up on the int/float comparison.
    """
    import json

    monkeypatch.chdir(tmp_path)

    src = tmp_path / "mod.py"
    src.write_text("def f():\n    return 1\n", encoding="utf-8")

    manifest_dir = tmp_path / "graphify-out"
    manifest_dir.mkdir()
    manifest_path = str(manifest_dir / "manifest.json")

    # Drifted entry: a non-empty ast_hash (so the dict branch reaches the mtime
    # comparison) with mtime stored as a dict rather than a float. Absolute key
    # so it matches detect's absolute file paths without re-anchoring.
    drifted = {
        str(src.resolve()): {
            "mtime": {"mtime": 123.0},
            "ast_hash": "deadbeef" * 4,
            "semantic_hash": "cafebabe" * 4,
        }
    }
    Path(manifest_path).write_text(json.dumps(drifted), encoding="utf-8")

    # Must not raise (pre-fix: TypeError comparing float and dict).
    result = detect_incremental(tmp_path, manifest_path)

    # The drifted file is re-classified as new rather than silently skipped.
    assert any("mod.py" in f for f in result["new_files"]["code"])
    assert not any("mod.py" in f for f in result["unchanged_files"]["code"])


def test_detect_incremental_legacy_float_reextracts_on_backwards_mtime(tmp_path, monkeypatch):
    """Legacy float manifests must re-extract when mtime moves BACKWARDS (#1859).

    Pre-fix the legacy branch used `current_mtime > stored`, which silently kept
    the cached entry after operations that restore older mtimes: `git checkout`
    of an older commit, `tar -xf` restore, or `rsync --times`. The graph then
    reflected the newer content while disk held the older content. The dict
    branch has always used `!=`; this test pins the legacy branch to the same
    contract.
    """
    import json

    monkeypatch.chdir(tmp_path)

    src = tmp_path / "mod.py"
    src.write_text("def old_content():\n    return 1\n", encoding="utf-8")
    current_mtime = os.stat(src).st_mtime

    manifest_dir = tmp_path / "graphify-out"
    manifest_dir.mkdir()
    manifest_path = str(manifest_dir / "manifest.json")

    # Legacy schema (pre-dict-migration): the value is a bare float mtime.
    # Store a mtime FROM THE FUTURE, simulating a checkout of an older
    # revision that restored the file to an earlier timestamp.
    future_mtime = current_mtime + 3600
    legacy = {str(src.resolve()): future_mtime}
    Path(manifest_path).write_text(json.dumps(legacy), encoding="utf-8")

    result = detect_incremental(tmp_path, manifest_path)

    assert any("mod.py" in f for f in result["new_files"]["code"]), (
        "backwards-moving mtime on a legacy manifest entry must trigger re-extract"
    )
    assert not any("mod.py" in f for f in result["unchanged_files"]["code"])


def test_detect_incremental_legacy_float_skips_when_mtime_matches(tmp_path, monkeypatch):
    """Non-regression for the fix above: legacy float branch still skips when
    the stored mtime equals the current mtime."""
    import json

    monkeypatch.chdir(tmp_path)

    src = tmp_path / "mod.py"
    src.write_text("def stable():\n    return 1\n", encoding="utf-8")

    manifest_dir = tmp_path / "graphify-out"
    manifest_dir.mkdir()
    manifest_path = str(manifest_dir / "manifest.json")

    # Legacy schema with the exact current mtime → no change → skip.
    legacy = {str(src.resolve()): os.stat(src).st_mtime}
    Path(manifest_path).write_text(json.dumps(legacy), encoding="utf-8")

    result = detect_incremental(tmp_path, manifest_path)

    assert not any("mod.py" in f for f in result["new_files"]["code"])
    assert any("mod.py" in f for f in result["unchanged_files"]["code"])


def test_classify_video_extensions():
    """Video and audio file extensions should classify as VIDEO."""
    from graphify.detect import FileType
    assert classify_file(Path("lecture.mp4")) == FileType.VIDEO
    assert classify_file(Path("podcast.mp3")) == FileType.VIDEO
    assert classify_file(Path("talk.mov")) == FileType.VIDEO
    assert classify_file(Path("recording.wav")) == FileType.VIDEO
    assert classify_file(Path("webinar.webm")) == FileType.VIDEO
    assert classify_file(Path("audio.m4a")) == FileType.VIDEO


def test_classify_google_workspace_shortcuts():
    assert classify_file(Path("notes.gdoc")) == FileType.DOCUMENT
    assert classify_file(Path("budget.gsheet")) == FileType.DOCUMENT
    assert classify_file(Path("deck.gslides")) == FileType.DOCUMENT


def test_detect_skips_google_workspace_shortcuts_by_default(tmp_path):
    (tmp_path / "notes.gdoc").write_text('{"doc_id":"doc-1"}', encoding="utf-8")

    result = detect(tmp_path)

    assert not result["files"]["document"]
    assert any("Google Workspace shortcut skipped" in item for item in result["skipped_sensitive"])


def test_detect_converts_google_workspace_shortcuts_when_enabled(tmp_path, monkeypatch):
    shortcut = tmp_path / "notes.gdoc"
    shortcut.write_text('{"doc_id":"doc-1"}', encoding="utf-8")

    def fake_convert(path, out_dir, *, xlsx_to_markdown=None, root=None):
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / "notes_converted.md"
        out.write_text("# Notes\n\nA converted Google Doc.", encoding="utf-8")
        return out

    monkeypatch.setattr("graphify.detect.convert_google_workspace_file", fake_convert)

    result = detect(tmp_path, google_workspace=True)

    assert len(result["files"]["document"]) == 1
    assert result["files"]["document"][0].endswith("notes_converted.md")
    assert result["total_words"] > 0


def test_detect_office_sidecar_survives_a_gitignored_output_dir(tmp_path, monkeypatch):
    """#3504: the documented .gitignore advice puts graphify-out/ (and so
    graphify-out/converted/, where Office sidecars land) inside a gitignored
    tree. The ignore check exists to keep USER files out of the scan, not to
    filter output this same pass just produced from an already-admitted
    source file -- so a sidecar landing under converted/ must survive it,
    or every .docx/.xlsx silently vanishes from the corpus the moment a repo
    follows that advice."""
    (tmp_path / ".gitignore").write_text("graphify-out/\n", encoding="utf-8")
    src = tmp_path / "report.docx"
    src.write_text("placeholder", encoding="utf-8")

    def fake_convert(path, out_dir, root=None):
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / "report_converted.md"
        out.write_text("# Report\n\nConverted content.", encoding="utf-8")
        return out

    monkeypatch.setattr("graphify.detect.convert_office_file", fake_convert)

    result = detect(tmp_path)

    assert len(result["files"]["document"]) == 1, (
        "the Office sidecar was dropped by the gitignore check on the tool's own output dir"
    )
    assert result["files"]["document"][0].endswith("report_converted.md")
    assert result["total_words"] > 0


def test_detect_google_workspace_sidecar_survives_a_gitignored_output_dir(tmp_path, monkeypatch):
    """Same trap as the Office sidecar case (#3504), for the Google Workspace
    conversion branch, which writes into the same converted/ directory."""
    (tmp_path / ".gitignore").write_text("graphify-out/\n", encoding="utf-8")
    shortcut = tmp_path / "notes.gdoc"
    shortcut.write_text('{"doc_id":"doc-1"}', encoding="utf-8")

    def fake_convert(path, out_dir, *, xlsx_to_markdown=None, root=None):
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / "notes_converted.md"
        out.write_text("# Notes\n\nA converted Google Doc.", encoding="utf-8")
        return out

    monkeypatch.setattr("graphify.detect.convert_google_workspace_file", fake_convert)

    result = detect(tmp_path, google_workspace=True)

    assert len(result["files"]["document"]) == 1, (
        "the Google Workspace sidecar was dropped by the gitignore check on the tool's own output dir"
    )
    assert result["files"]["document"][0].endswith("notes_converted.md")


def test_detect_includes_video_key(tmp_path):
    """detect() result always includes a 'video' key even with no video files."""
    (tmp_path / "main.py").write_text("x = 1")
    result = detect(tmp_path)
    assert "video" in result["files"]


def test_detect_finds_video_files(tmp_path):
    """detect() correctly counts video files and does not add them to word count."""
    (tmp_path / "lecture.mp4").write_bytes(b"fake video data")
    (tmp_path / "notes.md").write_text("# Notes\nSome content here.")
    result = detect(tmp_path)
    assert len(result["files"]["video"]) == 1
    assert any("lecture.mp4" in f for f in result["files"]["video"])
    # total_words should not include video files (they have no readable text)
    assert result["total_words"] >= 0  # won't crash


def test_detect_video_not_in_words(tmp_path):
    """Video files do not contribute to total_words."""
    (tmp_path / "clip.mp4").write_bytes(b"\x00" * 100)
    result = detect(tmp_path)
    # Only video file present — total_words should be 0
    assert result["total_words"] == 0


def test_detect_skips_coverage_dir(tmp_path):
    """coverage/ and lcov-report/ are noise dirs — HTML reports inside must be excluded (#870)."""
    cov = tmp_path / "coverage" / "lcov-report"
    cov.mkdir(parents=True)
    (cov / "index.html").write_text("<html>coverage report</html>")
    (cov / "src.ts.html").write_text("<html>file coverage</html>")
    (tmp_path / "main.py").write_text("def hello(): pass")
    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    cov_prefix = str(tmp_path / "coverage")
    assert not any(f.startswith(cov_prefix) for f in all_files)
    assert any("main.py" in f for f in all_files)


def test_detect_skips_coverage_dir_by_lcov_info(tmp_path):
    """A coverage/ dir is still pruned on any single artefact file — an lcov.info
    with no lcov-report/ subtree is enough evidence (#870, #2339)."""
    cov = tmp_path / "coverage"
    cov.mkdir()
    (cov / "lcov.info").write_text("TN:\nSF:src/app.ts\nend_of_record\n")
    (cov / "prettify.js").write_text("var PR_SHOULD_USE_CONTINUATION=true;")
    (tmp_path / "main.py").write_text("def hello(): pass")
    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    assert not any(f.startswith(str(cov)) for f in all_files)
    assert any("main.py" in f for f in all_files)


def test_detect_keeps_coverage_code_namespace(tmp_path):
    """#2339: a coverage/ dir holding real modules and no coverage artefacts is a
    legitimate package name, not a generated report, and must NOT be pruned.

    Pruning it by name dropped an entire production package while leaving its
    dependents in the graph, so queries kept returning plausible neighbours and
    nothing in the report or skipped lists showed the loss."""
    pkg = tmp_path / "auditor_toolkit" / "assurance" / "coverage"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("from .impact import Impact\n")
    (pkg / "impact.py").write_text("class Impact:\n    def score(self): return 1\n")
    (pkg / "inventory.py").write_text("def inventory():\n    return []\n")
    (tmp_path / "app.py").write_text("from auditor_toolkit.assurance import coverage\n")
    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    assert any("impact.py" in f for f in all_files)
    assert any("inventory.py" in f for f in all_files)
    assert any(f.endswith("coverage" + os.sep + "__init__.py") for f in all_files)


def test_collect_files_keeps_coverage_code_namespace(tmp_path):
    """#2339 as reported: collect_files returned [] for a real coverage package,
    both when it is the walk target and when it is reached through the repo root.
    A genuine report dir alongside it must still be skipped."""
    from graphify.extract import collect_files

    pkg = tmp_path / "auditor_toolkit" / "assurance" / "coverage"
    pkg.mkdir(parents=True)
    for name in ("__init__.py", "impact.py", "mapping.py"):
        (pkg / name).write_text("def f(): pass\n")

    report = tmp_path / "webapp" / "coverage"
    report.mkdir(parents=True)
    (report / "index.html").write_text("<html>coverage</html>")
    (report / "base.css").write_text("body{}")
    (report / "prettify.js").write_text("var PR=1;")

    assert sorted(p.name for p in collect_files(pkg)) == [
        "__init__.py", "impact.py", "mapping.py",
    ]
    walked = {str(p.relative_to(tmp_path)) for p in collect_files(tmp_path)}
    assert any(p.endswith("impact.py") for p in walked)
    assert not any("webapp" in p for p in walked), (
        "a generated Istanbul report dir must still be pruned (#870)"
    )


def test_is_noise_dir_coverage_is_evidence_gated(tmp_path):
    """The gate itself: name alone is not enough, and an unverifiable call
    (no parent) keeps a possibly-real code dir — same contract as env/snapshots."""
    src = tmp_path / "coverage"
    src.mkdir()
    (src / "__init__.py").write_text("")
    assert detect_mod._is_noise_dir("coverage", tmp_path) is False

    generated = tmp_path / "report" / "coverage"
    generated.mkdir(parents=True)
    (generated / "coverage-final.json").write_text("{}")
    assert detect_mod._is_noise_dir("coverage", tmp_path / "report") is True

    assert detect_mod._is_noise_dir("coverage") is False
    # lcov-report stays unconditional — no package is ever named that.
    assert detect_mod._is_noise_dir("lcov-report") is True


def test_detect_skips_visual_tests_dir(tmp_path):
    """visual-tests/ bundles and snapshots are noise — must be excluded (#869)."""
    vt = tmp_path / "visual-tests"
    vt.mkdir()
    (vt / "bundle.js").write_text("var u3=function(){};var d2=function(){}")
    (vt / "screens.tsx").write_text("export const Screen = () => <div/>")
    (tmp_path / "app.py").write_text("def main(): pass")
    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    assert not any("visual-tests" in f for f in all_files)
    assert any("app.py" in f for f in all_files)


def test_detect_skips_snapshots_dir(tmp_path):
    """__snapshots__/ and real jest/vitest snapshots/ dirs are artefacts — excluded."""
    (tmp_path / "__snapshots__").mkdir()
    (tmp_path / "__snapshots__" / "app.test.ts.snap").write_text("// Jest Snapshot\nexports[`test 1`] = `<div/>`")
    # a bare snapshots/ dir that actually holds .snap files is still a JS artefact
    snap = tmp_path / "snapshots"
    snap.mkdir()
    (snap / "component.test.tsx.snap").write_text("exports[`renders`] = `<span/>`")
    (tmp_path / "app.ts").write_text("export function greet() { return 'hi'; }")
    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    assert not any("__snapshots__" in f for f in all_files)
    assert not any(f"{os.sep}snapshots{os.sep}" in f for f in all_files)
    assert any("app.ts" in f for f in all_files)


def test_detect_keeps_snapshots_code_namespace(tmp_path):
    """#1666: a bare snapshots/ dir with no .snap files is a legit code namespace
    (e.g. Rails app/services/snapshots/) and must NOT be pruned as a JS artefact."""
    svc = tmp_path / "app" / "services" / "snapshots"
    svc.mkdir(parents=True)
    (svc / "round_reader.rb").write_text("class RoundReader\n  def call; end\nend\n")
    (svc / "backfill_marker.rb").write_text("class BackfillMarker\n  def run; end\nend\n")
    (tmp_path / "app.rb").write_text("class App; end\n")
    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    assert any("round_reader.rb" in f for f in all_files)
    assert any("backfill_marker.rb" in f for f in all_files)


def test_detect_skips_storybook_static_dir(tmp_path):
    """storybook-static/ is a build artefact — must be excluded."""
    sb = tmp_path / "storybook-static"
    sb.mkdir()
    (sb / "index.html").write_text("<html>storybook</html>")
    (sb / "main.js").write_text("(function(){var s=1;})()")
    (tmp_path / "Button.tsx").write_text("export const Button = () => <button/>")
    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    assert not any("storybook-static" in f for f in all_files)
    assert any("Button.tsx" in f for f in all_files)


# --- #873: dot dirs allowed, framework caches blocked ---

def test_detect_allows_github_dir(tmp_path):
    """Files inside .github/ (workflows etc.) are now indexed (#873)."""
    gh = tmp_path / ".github" / "workflows"
    gh.mkdir(parents=True)
    (gh / "ci.yml").write_text("name: CI\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n")
    (tmp_path / "main.py").write_text("def run(): pass")
    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    assert any(".github" in f for f in all_files), "expected .github/workflows/ci.yml to be detected"


def test_detect_skips_next_cache(tmp_path):
    """.next/ (Next.js build cache) must be excluded even after dot-dir fix (#873)."""
    next_dir = tmp_path / ".next" / "cache"
    next_dir.mkdir(parents=True)
    (next_dir / "build.js").write_text("(function(){var s=1;})()")
    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "index.tsx").write_text("export default function Home() { return <div/> }")
    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    assert not any(".next" in f for f in all_files)
    assert any("index.tsx" in f for f in all_files)


def test_detect_skips_nox_virtualenv(tmp_path):
    """.nox/ (nox virtualenvs, tox's successor) must be excluded like .tox (#1804)."""
    nox = tmp_path / ".nox" / "tests" / "lib" / "site-packages" / "pydeck"
    nox.mkdir(parents=True)
    (nox / "widget.py").write_text("class Deck: pass")
    (tmp_path / "app.py").write_text("def go(): pass")
    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    assert not any(".nox" in f for f in all_files)
    assert any("app.py" in f for f in all_files)


def test_detect_honors_git_info_exclude(tmp_path):
    """.git/info/exclude (where `git worktree add` records nested worktree paths,
    and where local-only excludes live) must be honored, not just .gitignore /
    .graphifyignore — otherwise nested worktree copies get fully indexed (#1810)."""
    (tmp_path / ".git" / "info").mkdir(parents=True)
    (tmp_path / ".git" / "info" / "exclude").write_text("worktrees/\n")
    wt = tmp_path / "worktrees" / "foo"
    wt.mkdir(parents=True)
    (wt / "dupe.py").write_text("def dupe(): pass")
    (tmp_path / "real.py").write_text("def real(): pass")
    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    assert not any("dupe.py" in f for f in all_files), "worktree dir was not excluded"
    assert any("real.py" in f for f in all_files), "real source was dropped"


def test_git_info_exclude_ranks_below_gitignore_negation(tmp_path):
    """info/exclude is loaded at lowest priority, so a later .gitignore `!` negation
    of the same (non-directory) pattern still wins under last-match-wins (#1810)."""
    from graphify.detect import _load_graphifyignore, _is_ignored
    (tmp_path / ".git" / "info").mkdir(parents=True)
    (tmp_path / ".git" / "info" / "exclude").write_text("secret*.txt\n")
    (tmp_path / ".gitignore").write_text("!secret-ok.txt\n")
    (tmp_path / "secret-bad.txt").write_text("x")
    (tmp_path / "secret-ok.txt").write_text("x")
    patterns = _load_graphifyignore(tmp_path)
    assert _is_ignored(tmp_path / "secret-bad.txt", tmp_path, patterns)
    assert not _is_ignored(tmp_path / "secret-ok.txt", tmp_path, patterns)


def test_detect_skips_graphify_own_cache(tmp_path):
    """.graphify/ (extraction cache) must never be re-indexed as source (#873)."""
    cache = tmp_path / ".graphify" / "cache"
    cache.mkdir(parents=True)
    (cache / "abc123.json").write_text('{"nodes": [], "edges": []}')
    (tmp_path / "app.py").write_text("def go(): pass")
    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    assert not any(".graphify" in f for f in all_files)
    assert any("app.py" in f for f in all_files)


# --- #882: gitignore parent-exclusion rule for ! re-includes ---

def test_anchored_root_wildcard_negation_reincludes_subtree(tmp_path):
    """`/*` stays at the root, so `!/src/` makes the subtree walkable (#1975)."""
    for rel in ("src/app/main.py", "src/lib/util.py", "docs/guide.md", "README.md"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n")
    (tmp_path / ".graphifyignore").write_text("/*\n!/src/\n")

    result = detect(tmp_path)

    files = {
        Path(path).relative_to(tmp_path).as_posix()
        for paths in result["files"].values()
        for path in paths
    }
    assert files == {"src/app/main.py", "src/lib/util.py"}


def test_anchored_negation_cannot_skip_excluded_parent(tmp_path):
    """Re-including a child cannot rescue it while its parent stays excluded."""
    victim = tmp_path / "src" / "app" / "main.py"
    victim.parent.mkdir(parents=True)
    victim.write_text("x\n")
    (tmp_path / ".graphifyignore").write_text("/*\n!/src/app/\n")

    assert detect(tmp_path)["total_files"] == 0


def test_path_pattern_single_star_does_not_cross_segment(tmp_path):
    """A regular `*` matches one component; recursive matching requires `**`."""
    direct = tmp_path / "src" / "main.py"
    nested = tmp_path / "src" / "app" / "main.py"
    nested.parent.mkdir(parents=True)
    direct.write_text("x\n")
    nested.write_text("x\n")
    for pattern in ("/src/*.py", "src/*.py"):
        (tmp_path / ".graphifyignore").write_text(f"{pattern}\n")
        result = detect(tmp_path)
        files = as_posix_list(
            path for paths in result["files"].values() for path in paths
        )
        # This negative is the actual subject of the test — that `*` did NOT
        # cross a separator. Without the posix normalization it matched nothing
        # on Windows and passed no matter what the matcher did.
        assert not any(path.endswith("src/main.py") for path in files), (
            f"`{pattern}` failed to exclude the direct child: {files}"
        )
        assert any(path.endswith("src/app/main.py") for path in files), (
            f"`{pattern}` crossed a path segment and excluded the nested file: {files}"
        )


def test_directory_only_negation_does_not_reinclude_file(tmp_path):
    """A trailing slash restricts a pattern to directories, as in gitignore."""
    readme = tmp_path / "README.md"
    readme.write_text("# docs\n")
    (tmp_path / ".graphifyignore").write_text("/*\n!/README.md/\n")

    assert detect(tmp_path)["total_files"] == 0


def test_anchored_double_star_crosses_path_segments(tmp_path):
    """`**` retains recursive gitignore matching at zero or more depths."""
    direct = tmp_path / "src" / "generated.py"
    nested = tmp_path / "src" / "app" / "deep" / "generated.py"
    nested.parent.mkdir(parents=True)
    direct.write_text("x\n")
    nested.write_text("x\n")
    (tmp_path / ".graphifyignore").write_text("/src/**/generated.py\n")

    assert detect(tmp_path)["total_files"] == 0

def test_negation_cannot_rescue_file_under_excluded_dir(tmp_path):
    """A ! re-include cannot un-ignore a file whose parent dir is excluded (#882)."""
    from graphify.detect import _is_ignored, _load_graphifyignore
    android = tmp_path / "android" / "app" / "src"
    android.mkdir(parents=True)
    victim = android / "Main.kt"
    victim.write_text("fun main() {}")
    (tmp_path / ".graphifyignore").write_text("android/\n!src/\n")
    patterns = _load_graphifyignore(tmp_path)
    assert _is_ignored(victim, tmp_path, patterns), (
        "android/app/src/Main.kt must remain ignored even with !src/ because "
        "the parent android/ is excluded"
    )


def test_negation_works_when_no_ancestor_excluded(tmp_path):
    """A ! re-include must still un-ignore a file when no ancestor is excluded (#882)."""
    from graphify.detect import _is_ignored, _load_graphifyignore
    src = tmp_path / "src"
    src.mkdir()
    keep = src / "keep.py"
    keep.write_text("x = 1")
    (tmp_path / ".graphifyignore").write_text("*.py\n!src/keep.py\n")
    patterns = _load_graphifyignore(tmp_path)
    assert not _is_ignored(keep, tmp_path, patterns), (
        "src/keep.py should be un-ignored by !src/keep.py since src/ itself is not excluded"
    )


def test_negation_ancestor_itself_reincluded(tmp_path):
    """If the ancestor dir itself is re-included, its children should not be blocked (#882)."""
    from graphify.detect import _is_ignored, _load_graphifyignore
    vendor = tmp_path / "vendor" / "lib"
    vendor.mkdir(parents=True)
    f = vendor / "utils.py"
    f.write_text("x = 1")
    (tmp_path / ".graphifyignore").write_text("vendor/\n!vendor/\n")
    patterns = _load_graphifyignore(tmp_path)
    # vendor/ is excluded then re-included; ancestor eval returns False so file is evaluated on its own
    assert not _is_ignored(f, tmp_path, patterns)


# --- a pattern without a slash names one path component, as in gitignore ---
#
# It is compared with the name of the entry under test, never with a path or a
# path prefix. _is_ignored already tests every ancestor on its own, so a
# directory re-included with `!dir/` brings its files back, `*` cannot reach
# across a "/", and `!name` re-includes the entry called `name`, not what is
# below it.

def _touch(root, *rels):
    for rel in rels:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n")


def _ignored_among(root, ignore_text, rels):
    (root / ".graphifyignore").write_text(ignore_text)
    patterns = _load_graphifyignore(root)
    return {rel for rel in rels if _is_ignored(root / rel, root, patterns)}


@pytest.mark.parametrize(
    ("ignore_text", "ignored", "kept"),
    [
        pytest.param(
            ".*\n!.github/\n",
            [".cache/junk.py", ".hidden.py", ".github/.local.py"],
            [".github/scripts/release.py", ".github/CODEOWNERS", "app.py"],
            id="dot-directory",
        ),
        pytest.param(
            "tags\n!tags/\n",  # github/gitignore, Global/Tags.gitignore
            ["tags"],
            ["src/tags/handler.py", "src/tags/sub/deep.py"],
            id="tags-template",
        ),
        pytest.param(
            "cache*\n!cache_keep/\n",
            ["cache.db", "cache_old/a.txt"],
            ["cache_keep/a.txt"],
            id="wildcard-directory",
        ),
    ],
)
def test_reincluded_directory_brings_its_files_back(tmp_path, ignore_text, ignored, kept):
    """`!dir/` re-includes the directory and what is in it, unless a pattern names the files themselves."""
    _touch(tmp_path, *ignored, *kept)

    assert _ignored_among(tmp_path, ignore_text, ignored + kept) == set(ignored)


@pytest.mark.parametrize(
    ("pattern", "ignored", "kept"),
    [
        pytest.param(
            "test_*.py",
            ["test_one.py", "pkg/test_two.py"],
            ["test_helpers/util.py", "test_helpers/sub/deep.py"],
            id="directory-sharing-a-prefix",
        ),
        pytest.param(
            "doc*.md",
            ["doc.md", "pkg/docs.md"],
            ["docs/api.md", "docs/guide/readme.md"],
            id="wildcard-before-suffix",
        ),
        pytest.param(
            "s*c.py",
            ["sc.py", "pkg/spec.py"],
            ["src/c.py", "src/a/c.py"],
            id="star-does-not-cross-slash",
        ),
        pytest.param(
            "*.py\n!vendor",
            ["c.py", "vendor/a.py", "vendor/sub/b.py"],
            ["vendor/notes.txt"],
            id="negation-names-the-entry-not-its-files",
        ),
        pytest.param(
            "*.py\n!test_*.py",
            ["util.py", "test_helpers/util.py"],
            ["test_one.py", "pkg/test_two.py"],
            id="negation-does-not-cross-slash",
        ),
        pytest.param(
            "build\n!vendor",
            ["build/out.py", "vendor/build/out.py"],
            ["vendor/ok.py", "pkg/ok.py"],
            id="negated-ancestor-name-re-includes-nothing-below",
        ),
        pytest.param(
            "build",
            ["build/out.py", "pkg/build/deep/out.py"],
            ["build.py", "builder/ok.py", "notbuild/ok.py"],
            id="plain-name-still-excludes-its-directory",
        ),
        pytest.param(
            "build/",
            ["build/out.py", "pkg/build/deep/out.py"],
            ["build.py", "builder/ok.py", "notbuild/ok.py"],
            id="directory-only-still-excludes-its-directory",
        ),
    ],
)
def test_unanchored_pattern_matches_a_name_not_a_path(tmp_path, pattern, ignored, kept):
    _touch(tmp_path, *ignored, *kept)

    assert _ignored_among(tmp_path, f"{pattern}\n", ignored + kept) == set(ignored)


def _detected(root):
    return {
        Path(p).relative_to(root).as_posix()
        for paths in detect(root)["files"].values()
        for p in paths
    }


def test_unanchored_pattern_in_nested_gitignore_matches_a_name(tmp_path):
    """A .gitignore below the scan root is loaded by the walk itself; its patterns match names too."""
    _touch(
        tmp_path,
        "app.py",
        "sub/test_one.py",
        "sub/deeper/test_two.py",
        "sub/test_helpers/util.py",
    )
    (tmp_path / "sub" / ".gitignore").write_text("test_*.py\n")

    assert _detected(tmp_path) == {"app.py", "sub/test_helpers/util.py"}


def test_unanchored_pattern_reaches_every_consumer_of_the_engine(tmp_path):
    """detect(), the extractor's collect_files and ignored_predicate (watch, markdown links) agree."""
    from graphify.extract import collect_files

    _touch(tmp_path, "app.py", ".github/scripts/release.py", ".cache/junk.py", "test_helpers/util.py", "test_one.py")
    (tmp_path / ".graphifyignore").write_text(".*\n!.github/\ntest_*.py\n")
    expected = {"app.py", ".github/scripts/release.py", "test_helpers/util.py"}

    assert _detected(tmp_path) == expected
    assert {Path(p).relative_to(tmp_path).as_posix() for p in collect_files(tmp_path)} == expected
    ignored = detect_mod.ignored_predicate(tmp_path)
    present = {".cache/junk.py", "test_one.py"} | expected
    assert {rel for rel in present if not ignored(tmp_path / rel)} == expected


def test_unanchored_pattern_verdicts_do_not_depend_on_cache_order(tmp_path):
    """The walk meets directories first and the watcher meets files first; a shared _cache must agree."""
    expected = {
        ".github": False,
        ".github/scripts": False,
        ".github/scripts/release.py": False,
        ".cache/junk.py": True,
        "test_helpers": False,
        "test_helpers/util.py": False,
        "test_one.py": True,
    }
    _touch(tmp_path, ".github/scripts/release.py", ".cache/junk.py", "test_helpers/util.py", "test_one.py")
    (tmp_path / ".graphifyignore").write_text(".*\n!.github/\ntest_*.py\n")
    patterns = _load_graphifyignore(tmp_path)

    rels = list(expected)
    uncached = {rel: _is_ignored(tmp_path / rel, tmp_path, patterns) for rel in rels}
    assert uncached == expected
    for order in (rels, rels[::-1]):
        cache: dict = {}
        cached = {rel: _is_ignored(tmp_path / rel, tmp_path, patterns, _cache=cache) for rel in order}
        assert cached == expected


def test_negation_does_not_disable_directory_pruning(tmp_path, monkeypatch):
    """A single `!` re-include must not switch off pruning of *unrelated* ignored dirs.

    Regression: a blanket ``has_negation`` flag used to disable directory-level pruning
    for EVERY ignored dir whenever any ``!`` pattern existed, so a single ``!docs/**``
    made os.walk descend bin/, obj/, wwwroot/, generated/, … — a pathological slowdown
    on large repos. Output stayed correct (the per-file ``_is_ignored`` filter still
    excluded those files), so this guards the *walk* itself: the ignored dir must never
    be descended, while the negation must still re-include its target.
    """
    import os
    import graphify.detect as det

    (tmp_path / ".graphifyignore").write_text("myignored/\n*.md\n!docs/**\n")
    deep = tmp_path / "myignored" / "deep" / "deeper"
    deep.mkdir(parents=True)
    (deep / "junk.py").write_text("x = 1")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("# guide")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("y = 2")

    visited: list[str] = []
    real_walk = os.walk

    def tracking_walk(top, *args, **kwargs):
        for dirpath, dirnames, filenames in real_walk(top, *args, **kwargs):
            visited.append(dirpath)
            yield dirpath, dirnames, filenames

    monkeypatch.setattr(det.os, "walk", tracking_walk)
    result = det.detect(tmp_path)

    # The ignored (non-noise) dir must never be descended, despite the !docs/** negation.
    assert not any("myignored" in Path(v).parts for v in visited), (
        "ignored 'myignored/' was walked despite being ignored — the has_negation bypass regressed"
    )
    # Detection itself is unaffected: negation still re-includes docs/*.md, real source is
    # found, and nothing leaks out of the ignored dir.
    all_files = [p for cat in result["files"].values() for p in cat]
    assert any(p.endswith("app.py") for p in all_files)
    assert any(p.endswith("guide.md") for p in all_files)
    assert not any("junk.py" in p for p in all_files)


# Regression tests for #1087 - anchored patterns must not match basename deep in tree

def test_anchored_dir_not_matched_at_depth(tmp_path):
    """/inbox/ must not match src/inbox/ — only inbox/ at the anchor root."""
    from graphify.detect import _is_ignored, _load_graphifyignore
    src_inbox = tmp_path / "src" / "inbox"
    src_inbox.mkdir(parents=True)
    f = src_inbox / "main.rs"
    f.write_text("fn main() {}")
    (tmp_path / ".graphifyignore").write_text("/inbox/\n")
    patterns = _load_graphifyignore(tmp_path)
    assert not _is_ignored(f, tmp_path, patterns), (
        "src/inbox/main.rs must NOT be ignored by /inbox/ — the pattern is anchored to root"
    )
    assert not _is_ignored(src_inbox, tmp_path, patterns), (
        "src/inbox/ must NOT be ignored by /inbox/ — the pattern is anchored to root"
    )


def test_anchored_dir_matches_at_root(tmp_path):
    """/inbox/ must still match inbox/ at the anchor root (positive case)."""
    from graphify.detect import _is_ignored, _load_graphifyignore
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    f = inbox / "data.json"
    f.write_text("{}")
    (tmp_path / ".graphifyignore").write_text("/inbox/\n")
    patterns = _load_graphifyignore(tmp_path)
    assert _is_ignored(f, tmp_path, patterns), (
        "inbox/data.json must be ignored by /inbox/"
    )
    assert _is_ignored(inbox, tmp_path, patterns), (
        "inbox/ must be ignored by /inbox/"
    )


def test_anchored_file_not_matched_at_depth(tmp_path):
    """/build must not match src/build."""
    from graphify.detect import _is_ignored, _load_graphifyignore
    src_build = tmp_path / "src" / "build"
    src_build.mkdir(parents=True)
    (tmp_path / ".graphifyignore").write_text("/build\n")
    patterns = _load_graphifyignore(tmp_path)
    assert not _is_ignored(src_build, tmp_path, patterns), (
        "src/build must NOT be ignored by /build"
    )


def test_unanchored_dir_still_matches_at_depth(tmp_path):
    """inbox/ (no leading /) must still match src/inbox/ anywhere in the tree."""
    from graphify.detect import _is_ignored, _load_graphifyignore
    src_inbox = tmp_path / "src" / "inbox"
    src_inbox.mkdir(parents=True)
    f = src_inbox / "main.rs"
    f.write_text("fn main() {}")
    (tmp_path / ".graphifyignore").write_text("inbox/\n")
    patterns = _load_graphifyignore(tmp_path)
    assert _is_ignored(f, tmp_path, patterns), (
        "src/inbox/main.rs must be ignored by unanchored inbox/"
    )


def test_anchored_multi_segment_pattern(tmp_path):
    """/src/inbox/ must match src/inbox/ but not x/src/inbox/."""
    from graphify.detect import _is_ignored, _load_graphifyignore
    (tmp_path / "src" / "inbox").mkdir(parents=True)
    (tmp_path / "x" / "src" / "inbox").mkdir(parents=True)
    target_ok = tmp_path / "src" / "inbox" / "a.py"
    target_ok.write_text("x=1")
    target_bad = tmp_path / "x" / "src" / "inbox" / "b.py"
    target_bad.write_text("x=1")
    (tmp_path / ".graphifyignore").write_text("/src/inbox/\n")
    patterns = _load_graphifyignore(tmp_path)
    assert _is_ignored(target_ok, tmp_path, patterns), (
        "src/inbox/a.py must be ignored by /src/inbox/"
    )
    assert not _is_ignored(target_bad, tmp_path, patterns), (
        "x/src/inbox/b.py must NOT be ignored by /src/inbox/"
    )


def test_detect_does_not_ignore_scan_root_itself_via_parent_gitignore(tmp_path):
    """If a parent `.gitignore` (at the repo root) ignores the directory being scanned
    (the scan root itself), files inside the scan root must not be ignored (#2468)."""
    (tmp_path / ".git").mkdir()

    corpus_dir = tmp_path / "graphify-corpus"
    corpus_dir.mkdir()

    (corpus_dir / "keep.py").write_text("x = 1\n", encoding="utf-8")
    
    docs_dir = corpus_dir / "docs"
    docs_dir.mkdir()
    (docs_dir / "intro.md").write_text("# Introduction\n", encoding="utf-8")

    (tmp_path / ".gitignore").write_text("graphify-corpus/\n", encoding="utf-8")

    result = detect(corpus_dir)

    all_files = [Path(f) for files in result["files"].values() for f in files]
    file_names = {f.name for f in all_files}

    assert result["total_files"] == 2
    assert "keep.py" in file_names
    assert "intro.md" in file_names


def test_detect_preserves_unrelated_parent_ignores_inside_scan_root(tmp_path):
    """A parent `.gitignore` should still ignore unrelated directories (like `node_modules/`)
    inside the scan root, even while the scan root itself is not ignored (#2468)."""
    (tmp_path / ".git").mkdir()

    corpus_dir = tmp_path / "graphify-corpus"
    corpus_dir.mkdir()

    (corpus_dir / "keep.py").write_text("x = 1\n", encoding="utf-8")
    
    docs_dir = corpus_dir / "docs"
    docs_dir.mkdir()
    (docs_dir / "intro.md").write_text("# Introduction\n", encoding="utf-8")

    node_modules_dir = corpus_dir / "node_modules"
    node_modules_dir.mkdir()
    (node_modules_dir / "lib.js").write_text("console.log(1);\n", encoding="utf-8")

    # Parent .gitignore ignoring the scan root itself AND node_modules/
    (tmp_path / ".gitignore").write_text("graphify-corpus/\nnode_modules/\n", encoding="utf-8")

    result = detect(corpus_dir)

    all_files = [Path(f) for files in result["files"].values() for f in files]
    file_names = {f.name for f in all_files}

    assert result["total_files"] == 2
    assert "keep.py" in file_names
    assert "intro.md" in file_names
    assert "lib.js" not in file_names


# Tests for #1235 - memoise _is_ignored/_eval results via a per-detect() cache

def test_is_ignored_cache_matches_uncached_results(tmp_path):
    """A shared _cache must not change _is_ignored results, including negation.

    Builds a tree with a normal ignore pattern and a negation pattern, then
    asserts that evaluating every path with a cache yields identical results
    to evaluating without one (#1235).
    """
    from graphify.detect import _is_ignored, _load_graphifyignore

    # Normal pattern: ignore everything under build/.
    # Negation pattern: re-include logs/keep.log even though *.log is ignored.
    (tmp_path / "build" / "sub").mkdir(parents=True)
    (tmp_path / "logs").mkdir()
    (tmp_path / "src").mkdir()
    paths = [
        tmp_path / "build",
        tmp_path / "build" / "out.o",
        tmp_path / "build" / "sub",
        tmp_path / "build" / "sub" / "deep.o",
        tmp_path / "logs",
        tmp_path / "logs" / "drop.log",
        tmp_path / "logs" / "keep.log",
        tmp_path / "src" / "main.py",
    ]
    for p in paths:
        if p.suffix:
            p.write_text("x")
    (tmp_path / ".graphifyignore").write_text(
        "build/\n*.log\n!logs/keep.log\n"
    )
    patterns = _load_graphifyignore(tmp_path)

    cache: dict = {}
    for p in paths:
        uncached = _is_ignored(p, tmp_path, patterns)
        cached = _is_ignored(p, tmp_path, patterns, _cache=cache)
        assert cached == uncached, (
            f"cached result for {p} ({cached}) differs from uncached ({uncached})"
        )

    # Sanity: the negation actually fired so the test exercises a non-trivial case.
    assert not _is_ignored(tmp_path / "logs" / "keep.log", tmp_path, patterns)
    assert _is_ignored(tmp_path / "logs" / "drop.log", tmp_path, patterns)


def test_is_ignored_cache_evaluates_each_dir_once():
    """Siblings under the same subtree must share the cached parent result (#1235).

    Counts how many times each unique target path is evaluated through the
    cache: every directory (ancestor) should be evaluated exactly once across
    a multi-file subtree rather than once per descendant file.
    """
    from graphify.detect import _is_ignored

    root = Path("/repo")
    patterns = [(root, "*.tmp")]  # non-empty so _eval runs

    # A subtree where many files share the same ancestor directories.
    files = [
        root / "a" / "b" / "f1.py",
        root / "a" / "b" / "f2.py",
        root / "a" / "b" / "f3.py",
        root / "a" / "c" / "f4.py",
        root / "a" / "c" / "f5.py",
    ]

    eval_counts: dict[Path, int] = {}

    # A dict subclass records every cache write. Since _eval writes to the
    # cache exactly once per computed target (and reads short-circuit before
    # any write), one write == one evaluation of that path.
    class CountingCache(dict):
        def __setitem__(self, key, value):
            eval_counts[key] = eval_counts.get(key, 0) + 1
            super().__setitem__(key, value)

    cache = CountingCache()
    for f in files:
        _is_ignored(f, root, patterns, _cache=cache)

    # Each unique path (files + ancestor dirs) must be computed exactly once.
    for target, count in eval_counts.items():
        assert count == 1, f"{target} evaluated {count} times, expected 1 (cache miss)"

    # Shared ancestors must be present and counted only once each.
    assert eval_counts[root / "a"] == 1
    assert eval_counts[root / "a" / "b"] == 1
    assert eval_counts[root / "a" / "c"] == 1
    # All five distinct files are computed once each.
    for f in files:
        assert eval_counts[f] == 1


# Regression tests for the per-file pathlib ignore-evaluation defect: a scan of
# a 76k-file vault with a 29k-file directory listed in .graphifyignore pinned a
# CPU for 50+ minutes inside _eval's per-pattern Path.relative_to calls. The
# walk must pay ONE evaluation per ignored directory (pruning), and each
# evaluated entry must pay string matching, not per-pattern Path construction.

def test_ignored_dir_pruned_walk_never_lists_contents(tmp_path, monkeypatch):
    """A dir matching an ignore pattern is pruned from os.walk in one evaluation.

    The walk must never descend into it (its files are never listed), while
    non-ignored siblings are still detected. Mirrors the real defect shape:
    a regenerated notes/ dir listed in .graphifyignore.
    """
    import graphify.detect as det

    (tmp_path / ".graphifyignore").write_text("graphify-notes/\n")
    for d in range(5):
        sub = tmp_path / "graphify-notes" / f"note-dir-{d}"
        sub.mkdir(parents=True)
        for f in range(4):
            (sub / f"note-{f}.md").write_text("# note")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("y = 2")
    (tmp_path / "notes.md").write_text("# kept")

    visited: list[str] = []
    real_walk = os.walk

    def tracking_walk(top, *args, **kwargs):
        for dirpath, dirnames, filenames in real_walk(top, *args, **kwargs):
            visited.append(dirpath)
            yield dirpath, dirnames, filenames

    monkeypatch.setattr(det.os, "walk", tracking_walk)
    result = det.detect(tmp_path)

    assert not any("graphify-notes" in Path(v).parts for v in visited), (
        "walk descended into the ignored dir — directory pruning regressed"
    )
    all_files = as_posix_list(p for cat in result["files"].values() for p in cat)
    assert not any("graphify-notes" in p for p in all_files)
    assert any(p.endswith("src/app.py") for p in all_files)
    assert any(p.endswith("notes.md") for p in all_files)
    # The pruned dir is reported once, as a directory entry.
    ignored = as_posix_list(result["ignored"])
    assert sum("graphify-notes" in p for p in ignored) == 1


def test_scan_ignore_cost_is_per_directory_not_per_file(tmp_path, monkeypatch):
    """On a 2,000-file tree under an ignored dir, ignore evaluation is O(dirs).

    Counts _is_scan_ignored and _is_ignored invocations during detect(): the
    ignored subtree must cost exactly one directory-level check — never one
    per contained file (the 29k-file defect shape).
    """
    import graphify.detect as det

    n_ignored_dirs, n_ignored_files_per_dir = 100, 20  # 2,000 ignored files
    (tmp_path / ".graphifyignore").write_text("graphify-notes/\n")
    for d in range(n_ignored_dirs):
        sub = tmp_path / "graphify-notes" / f"note-dir-{d:03d}"
        sub.mkdir(parents=True)
        for f in range(n_ignored_files_per_dir):
            (sub / f"note-{f:02d}.md").write_text("# note")
    kept = 0
    for d in range(5):
        sub = tmp_path / "src" / f"pkg{d}"
        sub.mkdir(parents=True)
        for f in range(10):
            (sub / f"mod{f}.py").write_text("x = 1")
            kept += 1

    scan_calls = {"total": 0, "under_ignored": 0}
    real_scan = det._is_scan_ignored

    def counting_scan(path, *args, **kwargs):
        scan_calls["total"] += 1
        if "graphify-notes" in path.parts:
            scan_calls["under_ignored"] += 1
        return real_scan(path, *args, **kwargs)

    ignored_calls = {"total": 0}
    real_is_ignored = det._is_ignored

    def counting_is_ignored(*args, **kwargs):
        ignored_calls["total"] += 1
        return real_is_ignored(*args, **kwargs)

    monkeypatch.setattr(det, "_is_scan_ignored", counting_scan)
    monkeypatch.setattr(det, "_is_ignored", counting_is_ignored)
    result = det.detect(tmp_path)

    assert result["total_files"] == kept
    # Exactly ONE ignore evaluation for the whole ignored subtree.
    assert scan_calls["under_ignored"] == 1, (
        f"{scan_calls['under_ignored']} evaluations under the ignored dir — "
        "expected 1 (the directory itself); per-file evaluation regressed"
    )
    # Overall evaluation count scales with kept entries + dirs, not with the
    # 2,000 files inside the ignored dir.
    budget = 4 * (kept + n_ignored_dirs)
    assert scan_calls["total"] < budget, (
        f"{scan_calls['total']} _is_scan_ignored calls, expected < {budget}"
    )
    assert ignored_calls["total"] < 2 * budget, (
        f"{ignored_calls['total']} _is_ignored calls, expected < {2 * budget}"
    )


def test_is_ignored_no_per_pattern_path_construction(monkeypatch):
    """_eval must not build pathlib objects per pattern.

    The old shape called target.relative_to(anchor) for EVERY pattern for
    every entry (pathlib construction dominated a 52-minute scan, caught by
    py-spy at detect.py's _eval). With N patterns, one _is_ignored call must
    make O(1) relative_to calls — not O(N).
    """
    import pathlib

    from graphify.detect import _is_ignored

    root = Path("/repo")
    patterns = [(root, f"*.zzz{i}") for i in range(200)]
    patterns.append((root, "never-matches-dir/"))
    target = root / "a" / "b" / "c" / "leaf.py"

    counts = {"relative_to": 0}
    real_relative_to = pathlib.PurePath.relative_to

    def counting_relative_to(self, *args, **kwargs):
        counts["relative_to"] += 1
        return real_relative_to(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.PurePath, "relative_to", counting_relative_to)
    assert not _is_ignored(target, root, patterns)

    # One rel_parts computation for the ancestor walk; _eval itself must add
    # none. Old code: ~200+ (one per pattern, per evaluated ancestor + leaf).
    assert counts["relative_to"] <= 6, (
        f"{counts['relative_to']} relative_to calls for 201 patterns — "
        "per-pattern pathlib construction is back"
    )


def test_string_matcher_preserves_pattern_forms(tmp_path):
    """Each supported pattern form matches/misses exactly as before the
    string-space rewrite of _eval (rel computed once per entry, patterns
    matched with fnmatch/segment logic on strings)."""
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "x.py").write_text("x=1")
    (tmp_path / "notbuild").mkdir()
    (tmp_path / "notbuild" / "build").write_text("plain file named build")
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "drop.log").write_text("x")
    (tmp_path / "logs" / "keep.log").write_text("x")
    (tmp_path / "anchored.md").write_text("x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "anchored.md").write_text("x")
    (tmp_path / "docs" / "deep").mkdir(parents=True)
    (tmp_path / "docs" / "deep" / "guide.md").write_text("x")
    (tmp_path / "x" / "cache" / "y").mkdir(parents=True)
    (tmp_path / "x" / "cache" / "y" / "f.py").write_text("x=1")
    (tmp_path / ".graphifyignore").write_text(
        "build/\n*.log\n!keep.log\n/anchored.md\ndocs/**\ncache\n"
    )
    patterns = _load_graphifyignore(tmp_path)

    # dir-only pattern: matches the dir and everything under it...
    assert _is_ignored(tmp_path / "build", tmp_path, patterns)
    assert _is_ignored(tmp_path / "build" / "x.py", tmp_path, patterns)
    # ...but never a plain FILE of the same name
    assert not _is_ignored(tmp_path / "notbuild" / "build", tmp_path, patterns)
    # glob + basename negation, last match wins
    assert _is_ignored(tmp_path / "logs" / "drop.log", tmp_path, patterns)
    assert not _is_ignored(tmp_path / "logs" / "keep.log", tmp_path, patterns)
    # anchored file pattern: root level only
    assert _is_ignored(tmp_path / "anchored.md", tmp_path, patterns)
    assert not _is_ignored(tmp_path / "sub" / "anchored.md", tmp_path, patterns)
    # ** crosses path segments under its anchor
    assert _is_ignored(tmp_path / "docs" / "deep" / "guide.md", tmp_path, patterns)
    # bare segment pattern matches an intermediate directory anywhere
    assert _is_ignored(tmp_path / "x" / "cache", tmp_path, patterns)
    assert _is_ignored(tmp_path / "x" / "cache" / "y" / "f.py", tmp_path, patterns)
    # unrelated paths untouched
    assert not _is_ignored(tmp_path / "notbuild", tmp_path, patterns)
    assert not _is_ignored(tmp_path / "sub", tmp_path, patterns)


# Regression tests for #920 - sensitive pattern misses underscore-prefixed names
def test_sensitive_flags_api_token_txt():
    assert _is_sensitive(Path("api_token.txt"))

def test_sensitive_flags_oauth_token_json():
    assert _is_sensitive(Path("oauth_token.json"))

def test_sensitive_flags_underscore_secret():
    assert _is_sensitive(Path("app_secret.yaml"))

def test_sensitive_does_not_flag_tokenizer_py():
    assert not _is_sensitive(Path("tokenizer.py"))

def test_sensitive_does_not_flag_tokenize_py():
    assert not _is_sensitive(Path("tokenize.py"))

def test_sensitive_does_not_flag_passwords_py():
    # #1666: a programming-language source file named after a domain noun is a
    # module, not a secret store. Silently dropping it hid real code from the graph.
    # Genuine secret stores are .env/.pem/credentials.json etc. (still flagged below).
    assert not _is_sensitive(Path("passwords.py"))


def test_sensitive_does_not_flag_ruby_code_modules():
    # #1666 exact cases: Rails source modules with keyword-ish names must survive.
    assert not _is_sensitive(Path("app/models/device_token.rb"))
    assert not _is_sensitive(Path("app/controllers/api/v1/passwords_controller.rb"))


def test_sensitive_still_flags_data_secret_stores():
    # #1666 guard: the exemption is ONLY for real source code, not data/config
    # formats — credentials.json / oauth_token.json / secrets.yaml are the secret
    # stores Stage 3 must keep catching (even though .json routes through CODE).
    assert _is_sensitive(Path("credentials.json"))
    assert _is_sensitive(Path("oauth_token.json"))
    assert _is_sensitive(Path("app_secret.yaml"))

def test_sensitive_flags_ssh_dir():
    assert _is_sensitive(Path("/home/user/.ssh/id_rsa"))

def test_sensitive_flags_secrets_dir():
    assert _is_sensitive(Path("config/secrets/db.json"))

def test_sensitive_flags_token_txt():
    assert _is_sensitive(Path("token.txt"))

def test_sensitive_flags_credentials_json():
    assert _is_sensitive(Path("credentials.json"))

def test_sensitive_does_not_flag_root_file_named_credentials():
    # A root-level file called "credentials" (no parent dir named credentials)
    # must NOT be flagged by Stage 1; Stage 2 name-pattern check catches it instead.
    # Specifically: Path("credentials").parts == ('credentials',) which is parts[:-1] == ()
    # so the dir check passes. The name pattern for "credential" then picks it up.
    # What we are asserting here is that the Stage 1 check uses parts[:-1], not parts.
    p = Path("credentials")
    # The name pattern WILL match "credentials" (it's a sensitive name), but the
    # false-flag we fixed was Stage 1 matching on the filename itself as a "dir".
    # Verify the whole function still returns True (via name pattern, not dir check).
    assert _is_sensitive(p)

def test_sensitive_secret_handler_txt():
    # Both patterns now use (?![a-zA-Z]) so underscore after keyword is allowed.
    # "secret_handler.txt": "secret" followed by "_" (not alpha) → flagged.
    assert _is_sensitive(Path("secret_handler.txt"))

def test_sensitive_token_config_yaml():
    # "token_config.yaml": "token" followed by "_" (not alpha) → flagged.
    assert _is_sensitive(Path("token_config.yaml"))


# ── #1943: Stage 1 dir check gets the same source carve-out as Stage 3 ──
# secrets/ and credentials/ are as often real source packages (Go
# internal/secrets, a credentials/ service module) as credential stores.
# Genuine programming-language source beneath them must be graphed; data and
# config formats — the formats credentials actually ship in — stay dropped,
# and dedicated credential-store dirs (.ssh, .gnupg, .aws, .gcloud) keep
# dropping everything with no carve-out.

def test_sensitive_does_not_flag_source_under_secrets_dir():
    # #1943 exact cases: real source under ambiguous dir names survives.
    assert not _is_sensitive(Path("internal/secrets/vault.go"))
    assert not _is_sensitive(Path("app/services/credentials/manager.py"))

def test_sensitive_still_flags_data_under_secrets_dir():
    # #1943 guard: the carve-out is ONLY for real source — data/config files
    # under ambiguous dirs remain flagged, whatever their nesting depth.
    assert _is_sensitive(Path("secrets/db.json"))
    assert _is_sensitive(Path(".secrets/token.yaml"))
    assert _is_sensitive(Path("deploy/credentials/prod.env"))
    assert _is_sensitive(Path("internal/secrets/README.md"))  # docs are not source

def test_sensitive_flags_everything_under_credential_store_dirs():
    # #1943: dedicated stores get no carve-out — even source-classified files
    # inside .ssh/.gnupg/.aws/.gcloud stay dropped.
    assert _is_sensitive(Path("/home/user/.ssh/config"))
    assert _is_sensitive(Path(".aws/credentials"))
    assert _is_sensitive(Path(".gnupg/helper.py"))
    assert _is_sensitive(Path("backup/.gcloud/sync.sh"))

def test_sensitive_dir_carveout_does_not_bypass_name_screens():
    # #1943: rescued source still falls through to Stages 2-3, so a NON-source
    # file whose name/extension is sensitive stays dropped even though the dir
    # carve-out spared genuine source beside it.
    assert _is_sensitive(Path("credentials/id_rsa"))           # extensionless key
    assert _is_sensitive(Path("secrets/deploy.pem"))           # Stage 2 extension
    # #2106: `service_account.py` is real source (e.g. Google's oauth2 lib), not a
    # secret. The old unbounded `service.account` substring wrongly dropped it;
    # it is now indexed. A downloaded `service-account.json` key still drops.
    assert not _is_sensitive(Path("secrets/service_account.py"))


def test_sensitive_dir_carveout_still_drops_tfvars_values_store():
    # #1943 follow-up: genuine source under secrets/ is rescued, but .tfvars is
    # Terraform's canonical values store (real secrets), not source — it stays
    # dropped, while the real code file beside it is kept.
    assert _is_sensitive(Path("secrets/prod.tfvars"))
    assert not _is_sensitive(Path("secrets/loader.py"))
    # .tf / .hcl are genuine infra source and remain graphable under secrets/.
    assert not _is_sensitive(Path("secrets/main.tf"))


# ── Generic keywords must be load-bearing: topic slugs are not secret stores ──
# A keyword buried mid-phrase in a >=3-word descriptive name is a note ABOUT
# the topic, not a credential file. It must not be silently dropped.

def test_sensitive_does_not_flag_token_economics_note():
    assert not _is_sensitive(Path("token-economics-of-recall.md"))

def test_sensitive_does_not_flag_password_policy_discussion():
    assert not _is_sensitive(Path("password-policy-discussion.md"))

def test_sensitive_flags_keyword_at_end_of_long_name():
    # Keyword as the final word names the file's contents — still a secret store.
    assert _is_sensitive(Path("github-personal-access-token.txt"))

def test_sensitive_flags_my_private_key_txt():
    # Multi-word keyword at end of stem (end-of-stem check runs before word
    # counting, so splitting private_key on "_" cannot un-flag it).
    assert _is_sensitive(Path("my_private_key.txt"))

def test_sensitive_flags_dotfile_token():
    # Leading dot stripped before stem extraction; ".token" keeps its keyword.
    assert _is_sensitive(Path(".token"))

def test_sensitive_flags_plural_tokens_txt():
    assert _is_sensitive(Path("tokens.txt"))


# ── Issue #933: failed-chunk files must not be frozen in manifest ─────────────

def test_save_manifest_skips_semantic_hash_for_files_without_cache(tmp_path):
    """Files in failed chunks have no semantic cache entry; save_manifest must
    leave their semantic_hash empty so detect_incremental re-queues them (#933)."""
    import json
    from graphify.cache import save_cached

    doc1 = tmp_path / "docs" / "a.md"
    doc2 = tmp_path / "docs" / "b.md"
    doc1.parent.mkdir()
    doc1.write_text("# A\n\ncontent a")
    doc2.write_text("# B\n\ncontent b")

    # Simulate: doc1's chunk succeeded (has a cache entry), doc2's chunk failed (no entry).
    save_cached(doc1, {"nodes": [{"id": "a", "source_file": str(doc1)}], "edges": [], "hyperedges": []}, root=tmp_path, kind="semantic")
    # doc2: no cache entry written

    files = {"document": [str(doc1), str(doc2)]}
    manifest_path = str(tmp_path / "manifest.json")

    # Simulate what __main__.py now does: only include files with semantic output.
    sem_extracted = {str(doc1)}  # doc2 not present — failed chunk
    sem_types = {"document", "paper", "image"}
    safe_files = {
        ftype: [f for f in flist if ftype not in sem_types or f in sem_extracted]
        for ftype, flist in files.items()
    }
    save_manifest(safe_files, manifest_path)

    manifest = json.loads(Path(manifest_path).read_text())
    assert str(doc1) in manifest, "successful file must be in manifest"
    assert manifest[str(doc1)]["semantic_hash"] != "", "successful file must have semantic_hash"
    assert str(doc2) not in manifest, "failed-chunk file must be absent from manifest"


def test_save_manifest_clear_semantic_erases_stale_hash_for_omitted_file(tmp_path):
    """#1948: a file stamped in an earlier run, then omitted from ``files`` on
    a later run (LLM dropped its chunk / #1890 retry), must not keep surviving
    with its stale semantic_hash from the prior run — the seed loop copies
    the on-disk row verbatim otherwise, and detect_incremental(kind='semantic')
    reports it unchanged, silently defeating the #1890 retry promise."""
    import json

    doc = tmp_path / "docs" / "doc.md"
    doc.parent.mkdir()
    doc.write_text("# Doc\n\ncontent")
    manifest_path = str(tmp_path / "graphify-out" / "manifest.json")

    # Run 1: doc.md is dispatched and stamped.
    corpus = {str(doc)}
    save_manifest({"document": [str(doc)]}, manifest_path, root=tmp_path, scan_corpus=corpus)
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    assert manifest["docs/doc.md"]["semantic_hash"] != ""

    # Run 2 (--force re-run): the model omits doc.md this time, so cli.py's
    # _stamped_manifest_files() drops it from the files dict passed here —
    # but it was still dispatched, so the caller passes it via clear_semantic.
    save_manifest(
        {"document": []}, manifest_path, root=tmp_path,
        scan_corpus=corpus, clear_semantic={str(doc)},
    )
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    assert manifest["docs/doc.md"]["semantic_hash"] == "", (
        "omitted file must have its stale semantic_hash cleared, not inherited"
    )

    inc = detect_incremental(tmp_path, manifest_path, kind="semantic")
    assert [Path(f).name for f in inc["new_files"]["document"]] == ["doc.md"], (
        "cleared file must be re-queued for semantic extraction"
    )


def test_save_manifest_clear_ast_blanks_both_hashes_for_failed_extra(tmp_path):
    """#2543: AST failure (missing optional extra) must blank both hashes so
    the next extract re-queues the file without deleting graphify-out/."""
    import json

    sql = tmp_path / "schema.sql"
    sql.write_text("CREATE TABLE users (id INT);\n")
    py = tmp_path / "main.py"
    py.write_text("def main():\n    return 1\n")
    manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
    corpus = {str(sql), str(py)}

    # Run 1: both files stamped as if a prior full extract succeeded.
    save_manifest(
        {"code": [str(sql), str(py)]},
        manifest_path,
        root=tmp_path,
        scan_corpus=corpus,
    )
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    assert manifest["schema.sql"]["ast_hash"] != ""
    assert manifest["schema.sql"]["semantic_hash"] != ""
    assert manifest["main.py"]["ast_hash"] != ""

    # Run 2: sql fails (missing extra) — omitted from stamped files, listed in clear_ast.
    save_manifest(
        {"code": [str(py)]},
        manifest_path,
        root=tmp_path,
        scan_corpus=corpus,
        clear_ast={str(sql)},
    )
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    assert manifest["schema.sql"]["ast_hash"] == "", "failed AST source must lose ast_hash"
    assert manifest["schema.sql"]["semantic_hash"] == "", "failed AST source must lose semantic_hash"
    assert manifest["main.py"]["ast_hash"] != "", "successful code must keep its stamp"

    inc = detect_incremental(tmp_path, manifest_path, kind="semantic")
    new_names = {Path(f).name for f in inc["new_files"].get("code", [])}
    assert "schema.sql" in new_names, "failed-extra file must be re-queued"
    assert "main.py" not in new_names, "unchanged successful code must stay warm"


def test_save_manifest_without_filter_unchanged_for_code(tmp_path):
    """Code files must be stamped in the manifest regardless of semantic cache."""
    import json

    py = tmp_path / "main.py"
    py.write_text("print('hello')")

    files = {"code": [str(py)]}
    manifest_path = str(tmp_path / "manifest.json")
    save_manifest(files, manifest_path)

    manifest = json.loads(Path(manifest_path).read_text())
    assert str(py) in manifest
    assert manifest[str(py)]["ast_hash"] != ""
# Regression tests for #945 - .gitignore fallback when no .graphifyignore exists

def test_gitignore_fallback_when_no_graphifyignore(tmp_path):
    """When no .graphifyignore exists, .gitignore patterns are honored (#945)."""
    (tmp_path / ".git").mkdir()
    (tmp_path / ".gitignore").write_text("vendor/\n*.generated.py\n")
    vendor = tmp_path / "vendor"
    vendor.mkdir()
    (vendor / "lib.py").write_text("x = 1")
    (tmp_path / "main.py").write_text("print('hi')")
    (tmp_path / "schema.generated.py").write_text("x = 1")

    result = detect(tmp_path)
    code = result["files"]["code"]
    assert any("main.py" in f for f in code)
    assert not any("vendor" in f for f in code)
    assert not any("generated" in f for f in code)


def test_graphifyignore_and_gitignore_are_merged(tmp_path):
    """When both exist, their patterns are MERGED — a file excluded only by
    .gitignore stays excluded even though .graphifyignore says nothing about it
    (#1363). Previously the presence of a .graphifyignore silently disabled the
    dir's .gitignore, leaking gitignore-only secrets into the graph."""
    (tmp_path / ".git").mkdir()
    (tmp_path / ".gitignore").write_text("main.py\n")        # gitignore-only exclusion
    (tmp_path / ".graphifyignore").write_text("other.py\n")  # says nothing about main.py
    (tmp_path / "main.py").write_text("x = 1")
    (tmp_path / "other.py").write_text("x = 2")
    (tmp_path / "keep.py").write_text("x = 3")

    result = detect(tmp_path)
    code = result["files"]["code"]
    assert not any("main.py" in f for f in code)   # gitignore STILL applied (merged)
    assert not any("other.py" in f for f in code)  # graphifyignore applied
    assert any("keep.py" in f for f in code)       # neither excludes it


def test_graphifyignore_negation_overrides_gitignore(tmp_path):
    """.graphifyignore is evaluated after .gitignore, so a `!` negation in it can
    re-include a file the .gitignore excluded (last-match-wins, #1363)."""
    (tmp_path / ".git").mkdir()
    (tmp_path / ".gitignore").write_text("*.py\n")           # exclude all .py
    (tmp_path / ".graphifyignore").write_text("!keep.py\n")  # but rescue keep.py
    (tmp_path / "main.py").write_text("x = 1")
    (tmp_path / "keep.py").write_text("x = 2")

    result = detect(tmp_path)
    code = result["files"]["code"]
    assert any("keep.py" in f for f in code)      # rescued by graphifyignore negation
    assert not any("main.py" in f for f in code)  # still excluded


# Regression tests for #947 - .worktrees/ skipped and --exclude flag

def test_detect_skips_worktrees_dir(tmp_path):
    """Files inside .worktrees/ are never indexed (#947)."""
    wt = tmp_path / ".worktrees" / "feature-branch"
    wt.mkdir(parents=True)
    (wt / "main.py").write_text("x = 1")
    (tmp_path / "app.py").write_text("y = 2")

    result = detect(tmp_path)
    code = result["files"]["code"]
    assert any("app.py" in f for f in code)
    assert not any(".worktrees" in f for f in code)


def test_detect_skips_nested_worktrees_dir(tmp_path):
    """Files inside .claude/worktrees/ (nested placement) are never indexed (#1023)."""
    wt = tmp_path / ".claude" / "worktrees" / "feature-branch"
    wt.mkdir(parents=True)
    (wt / "main.py").write_text("x = 1")
    (tmp_path / "app.py").write_text("y = 2")

    result = detect(tmp_path)
    code = result["files"]["code"]
    assert any("app.py" in f for f in code)
    assert not any("worktrees" in f for f in code)


# Regression tests for #4057 - graphify's own installed skill folder is not project content

def _all_detected(result) -> list[str]:
    return as_posix_list(f for files in result["files"].values() for f in files)


def test_detect_skips_installed_graphify_skill(tmp_path):
    """The skill `graphify install --project --platform claude` writes (SKILL.md
    plus references/) is never indexed; the user's code and their own skills
    in the same .claude/skills/ dir still are (#4057)."""
    from graphify.install import _copy_skill_file

    (tmp_path / "auth.py").write_text("def login():\n    return 1\n")
    skill = _copy_skill_file("claude", project=True, project_dir=tmp_path)
    assert (skill.parent / "references").is_dir()  # the real packaged bundle
    mine = tmp_path / ".claude" / "skills" / "deploy" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("# Deploy\n\nHow we ship this project.\n")

    found = _all_detected(detect(tmp_path))
    assert any(f.endswith("/auth.py") for f in found)
    assert any(f.endswith("/.claude/skills/deploy/SKILL.md") for f in found)
    assert not any("/skills/graphify/" in f for f in found), found

    ignored = detect_mod.ignored_predicate(tmp_path)
    assert ignored(skill)
    assert not ignored(mine)


def test_detect_skips_graphify_skill_for_every_project_platform(tmp_path):
    """Every project-scope skill destination install.py knows about is pruned,
    so a new platform with a new layout fails here instead of silently being
    indexed (#4057)."""
    from graphify.install import _PLATFORM_CONFIG, _platform_skill_destination

    platforms = [*_PLATFORM_CONFIG, "gemini"]
    for name in platforms:
        dst = _platform_skill_destination(name, project=True, project_dir=tmp_path)
        (dst.parent / "references").mkdir(parents=True, exist_ok=True)
        dst.write_text("# graphify\n\nInstalled skill.\n")
        (dst.parent / "references" / "query.md").write_text("# Query\n\nRef.\n")
    (tmp_path / "app.py").write_text("x = 1\n")

    found = _all_detected(detect(tmp_path))
    assert any(f.endswith("/app.py") for f in found)
    leaked = [f for f in found if "/graphify/" in f]
    assert leaked == [], leaked


def test_detect_keeps_skills_graphify_source_layouts(tmp_path):
    """Only graphify's installed skill path shape is pruned, not the bare names
    "skills" or "graphify" (#2479): graphify's own repo layout
    (graphify/skills/<host>/references/), a top-level skills/graphify/ as
    published by a skills repo, and similar names outside a hidden dir stay."""
    keep = [
        "graphify/skill.md",
        "graphify/skills/claude/references/query.md",
        "graphify/skills/codex/references/update.md",
        "graphify/detect.py",
        "skills/graphify/SKILL.md",
        "src/skills/graphify/loader.py",
        "docs/agent/skills/graphify/notes.md",
        ".claude/skills/graphify-extras/SKILL.md",
        ".claude/graphify/notes.md",
    ]
    for rel in keep:
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("def f():\n    return 1\n" if rel.endswith(".py") else "# Title\n\nText.\n")

    found = _all_detected(detect(tmp_path))
    for rel in keep:
        assert any(f.endswith("/" + rel) for f in found), rel


# Files graphify only adds its own section or entry to. They belong to the
# user, so they stay in the corpus (how to treat graphify's section in the
# instruction files is an open question on #4057).
_USER_FILES_GRAPHIFY_EDITS = {
    "AGENTS.md", "CLAUDE.md", ".claude/CLAUDE.md", "GEMINI.md", "CODEBUDDY.md",
    ".github/copilot-instructions.md",
    ".claude/settings.json", ".codebuddy/settings.json", ".codex/hooks.json",
    ".gemini/settings.json", ".kilo/kilo.json", ".opencode/opencode.json",
}


@pytest.mark.serial  # runs `graphify install` and scans HOME; unsafe under xdist workers
def test_detect_skips_every_file_graphify_install_writes(tmp_path, monkeypatch):
    """Run every project install in install.py (plus the CLI installers that
    write into the project directly) and check that nothing graphify wrote
    whole is indexed: skill folders, always-on rules/steering/workflow files
    and hook plugins. A new platform that writes a new file fails here (#4057)."""
    from graphify import install as inst
    from graphify.extract import collect_files

    proj = tmp_path / "proj"  # HOME is sandboxed by conftest
    proj.mkdir()
    monkeypatch.chdir(proj)
    (proj / "app.py").write_text("def main():\n    return 1\n")

    for name in [*inst._PLATFORM_CONFIG, "gemini", "cursor"]:
        inst._project_install(name, proj)
    inst._kilo_install(proj)         # .kilo/plugins/graphify.js
    inst.codebuddy_install(proj)     # CODEBUDDY.md, .codebuddy/settings.json
    inst.vscode_install(proj)        # .github/copilot-instructions.md

    found = {
        Path(f).relative_to(proj).as_posix()
        for files in detect(proj)["files"].values()
        for f in files
    }
    assert "app.py" in found
    assert found - {"app.py"} <= _USER_FILES_GRAPHIFY_EDITS, sorted(found)

    ignored = detect_mod.ignored_predicate(proj)
    for parts in detect_mod._GRAPHIFY_INSTALLED_FILES:
        written = proj.joinpath(*parts)
        assert written.is_file(), f"no installer writes {written} any more"
        assert ignored(written), written
    collected = {p.relative_to(proj).as_posix() for p in collect_files(proj)}
    assert "app.py" in collected
    assert collected - {"app.py"} <= _USER_FILES_GRAPHIFY_EDITS, sorted(collected)


def test_detect_keeps_files_named_like_graphify_installs(tmp_path):
    """The single-file rule matches the holder dir plus the exact path, never a
    bare graphify.md/graphify.js, and leaves the user's other rules alone."""
    keep = [
        "docs/graphify.md",
        "rules/graphify.md",
        "steering/graphify.md",
        "src/plugins/graphify.js",
        "plugins/graphify.js",
        ".github/rules/graphify.md",
        ".opencode/plugins/team.js",
        ".kiro/steering/product.md",
        ".agents/rules/style.md",
        ".windsurf/rules/graphify-notes.md",
    ]
    for rel in keep:
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("export function f() { return 1 }\n" if rel.endswith(".js") else "# Title\n\nText.\n")

    found = _all_detected(detect(tmp_path))
    ignored = detect_mod.ignored_predicate(tmp_path)
    for rel in keep:
        assert any(f.endswith("/" + rel) for f in found), rel
        assert not ignored(tmp_path / rel), rel

    from graphify.extract import collect_files
    collected = {p.relative_to(tmp_path).as_posix() for p in collect_files(tmp_path)}
    assert {"src/plugins/graphify.js", "plugins/graphify.js", ".opencode/plugins/team.js"} <= collected


def test_is_noise_dir_graphify_skill_needs_parent():
    """Without a parent the path shape cannot be verified, so keep the dir."""
    assert detect_mod._is_noise_dir("graphify") is False
    assert detect_mod._is_noise_dir("skills") is False
    assert detect_mod._is_noise_dir("graphify", Path("..") / "skills") is False


def test_detect_extra_excludes_pattern(tmp_path):
    """extra_excludes patterns exclude matching files from detect() (#947)."""
    (tmp_path / "main.py").write_text("x = 1")
    (tmp_path / "secret.py").write_text("API_KEY = 'abc'")
    subdir = tmp_path / "legacy"
    subdir.mkdir()
    (subdir / "old.py").write_text("y = 2")

    result = detect(tmp_path, extra_excludes=["secret.py", "legacy/"])
    code = result["files"]["code"]
    assert any("main.py" in f for f in code)
    assert not any("secret.py" in f for f in code)
    assert not any("legacy" in f for f in code)


# ---------------------------------------------------------------------------
# Shebang interpreter parsing
# ---------------------------------------------------------------------------

def test_shebang_interpreter_plain(tmp_path):
    """Plain shebang returns the interpreter basename."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "plain"
    script.write_bytes(b"#!/usr/bin/python3\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"


def test_shebang_interpreter_env_single_arg(tmp_path):
    """`#!/usr/bin/env python3` returns the interpreter, not 'env'."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_single"
    script.write_bytes(b"#!/usr/bin/env python3\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"


def test_shebang_interpreter_env_dash_s(tmp_path):
    """`#!/usr/bin/env -S python3 -u` (-S split-args form) recovers the interpreter."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_dashs"
    script.write_bytes(b"#!/usr/bin/env -S python3 -u\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"


def test_shebang_interpreter_env_with_flags(tmp_path):
    """`#!/usr/bin/env -i bash` skips env flags and resolves to the interpreter."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_flags"
    script.write_bytes(b"#!/usr/bin/env -i bash\necho hi\n")
    assert _shebang_interpreter(script) == "bash"


def test_shebang_interpreter_env_with_assignment(tmp_path):
    """`#!/usr/bin/env DEBUG=1 python3` skips var=value assignments."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_assign"
    script.write_bytes(b"#!/usr/bin/env DEBUG=1 python3\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"


def test_shebang_interpreter_drops_version_suffix(tmp_path):
    """A shebang naming a specific version (`python3.12`, `python2.7`,
    `lua5.4`) resolves to the interpreter it is a version of, so the file is
    classified as code instead of silently dropped from the scan."""
    from graphify.detect import FileType, _shebang_interpreter, classify_file
    cases = {
        b"#!/usr/bin/env python3.12\n": "python3",
        b"#!/usr/local/bin/python3.11\n": "python3",
        b"#!/usr/bin/python2.7\n": "python2",
        b"#!/usr/bin/lua5.4\n": "lua",
        b"#!/usr/bin/env php8.2\n": "php",
    }
    for i, (shebang, expected) in enumerate(cases.items()):
        script = tmp_path / f"versioned{i}"
        script.write_bytes(shebang + b"x = 1\n")
        assert _shebang_interpreter(script) == expected, shebang
        assert classify_file(script) == FileType.CODE, shebang


def test_shebang_interpreter_keeps_unknown_versioned_name(tmp_path):
    """Stripping a version never invents a match: an unknown interpreter
    keeps its name and the file stays unclassified."""
    from graphify.detect import _shebang_interpreter, classify_file
    script = tmp_path / "custom"
    script.write_bytes(b"#!/usr/bin/env mytool2.1\nrun\n")
    assert _shebang_interpreter(script) == "mytool2.1"
    assert classify_file(script) is None


def test_shebang_interpreter_no_shebang(tmp_path):
    """File without shebang returns None."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "no_shebang"
    script.write_bytes(b"print('x')\n")
    assert _shebang_interpreter(script) is None


def test_shebang_interpreter_quoted_path(tmp_path):
    """Quoted interpreter path with spaces parses correctly via shlex."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "quoted"
    # Note: actual `#!` on disk wouldn't permit a quoted path on most kernels,
    # but shlex must not crash and should produce a reasonable answer
    script.write_bytes(b'#!"/usr/local/bin/python3"\nprint("x")\n')
    assert _shebang_interpreter(script) == "python3"


def test_shebang_file_type_classifies_via_interpreter(tmp_path):
    """Classify file type via interpreter, including env -S form."""
    script = tmp_path / "tool"
    script.write_bytes(b"#!/usr/bin/env -S python3 -u\nprint('x')\n")
    # No extension, must be classified via shebang
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_unreadable_returns_none(tmp_path):
    """Unreadable / nonexistent files return None, never raise."""
    from graphify.detect import _shebang_interpreter
    missing = tmp_path / "does_not_exist"
    assert _shebang_interpreter(missing) is None


def test_shebang_interpreter_env_unset_with_operand(tmp_path):
    """`env -u VAR python3` skips both -u and its required operand."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_unset"
    script.write_bytes(b"#!/usr/bin/env -u PYTHONPATH python3\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_chdir_with_operand(tmp_path):
    """`env -C /tmp python3` skips both -C and its workdir operand."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_chdir"
    script.write_bytes(b"#!/usr/bin/env -C /tmp python3\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_path_with_operand(tmp_path):
    """`env -P /bin python3` skips both -P and its utilpath operand."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_path"
    script.write_bytes(b"#!/usr/bin/env -P /bin python3\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_dash_s_after_flag(tmp_path):
    """`env -i -S "python3 -u"` handles -S after another env flag."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_flag_dash_s"
    script.write_bytes(b'#!/usr/bin/env -i -S "python3 -u"\nprint("x")\n')
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_clumped_u_operand(tmp_path):
    """Clumped `-uPYTHONPATH` form (no space between flag and operand) is one arg."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_clumped"
    script.write_bytes(b"#!/usr/bin/env -uPYTHONPATH python3\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_missing_operand_returns_none(tmp_path):
    """`env -u` with no operand → not a valid command, return None."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_missing_op"
    script.write_bytes(b"#!/usr/bin/env -u\n")
    assert _shebang_interpreter(script) is None


def test_shebang_interpreter_env_gnu_split_string_equals(tmp_path):
    """GNU `--split-string='python3 -u'` (with `=` operand) → python3."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_split_eq"
    script.write_bytes(b"#!/usr/bin/env --split-string='python3 -u'\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_gnu_split_string_separate(tmp_path):
    """GNU `--split-string "python3 -u"` (separate operand) → python3."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_split_sep"
    script.write_bytes(b'#!/usr/bin/env --split-string "python3 -u"\nprint("x")\n')
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_gnu_argv0_operand(tmp_path):
    """GNU `-a alias python3` skips both -a and its argv0 operand."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_argv0"
    script.write_bytes(b"#!/usr/bin/env -a alias python3\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_compact_dash_s(tmp_path):
    """Compact `-Spython3 -u` form (no space between -S and packed string)."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_compact_dash_s"
    script.write_bytes(b"#!/usr/bin/env -Spython3 -u\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_compact_v_then_s(tmp_path):
    """Compact `-vSpython3` (-v plus compact -S)."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_compact_vs"
    script.write_bytes(b"#!/usr/bin/env -vSpython3 -u\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_long_unset_separate_operand(tmp_path):
    """GNU `--unset PYTHONPATH python3` (separate operand)."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_long_unset"
    script.write_bytes(b"#!/usr/bin/env --unset PYTHONPATH python3\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_long_unset_equals(tmp_path):
    """GNU `--unset=PYTHONPATH python3` (`=` operand form)."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_long_unset_eq"
    script.write_bytes(b"#!/usr/bin/env --unset=PYTHONPATH python3\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_long_chdir_separate_operand(tmp_path):
    """GNU `--chdir /tmp python3` (separate operand)."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_long_chdir"
    script.write_bytes(b"#!/usr/bin/env --chdir /tmp python3\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_long_chdir_equals(tmp_path):
    """GNU `--chdir=/tmp python3` (`=` operand form)."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_long_chdir_eq"
    script.write_bytes(b"#!/usr/bin/env --chdir=/tmp python3\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_signal_flags(tmp_path):
    """GNU signal-handling flags skip transparently."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_signal"
    script.write_bytes(b"#!/usr/bin/env --default-signal=TERM --ignore-signal=PIPE python3\n")
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_unknown_option_returns_none(tmp_path):
    """Unknown hyphen-prefixed env option → return None rather than guessing."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_unknown"
    script.write_bytes(b"#!/usr/bin/env --no-such-flag python3\n")
    # Must refuse to guess: if we can't classify the option, we can't trust
    # that the next token is the interpreter. Safer to return None.
    assert _shebang_interpreter(script) is None


def test_shebang_interpreter_env_dash_s_assignment_before_interpreter(tmp_path):
    """`-S` payload may carry NAME=value assignments before the interpreter."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_s_assignment"
    script.write_bytes(
        b"#!/usr/bin/env -S PYTHONPATH=/opt/custom:${PYTHONPATH} python3\n"
        b"print('x')\n"
    )
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_dash_s_flag_before_interpreter(tmp_path):
    """`-S` payload may carry env flags (e.g. -i) before the interpreter."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_s_flag"
    script.write_bytes(b"#!/usr/bin/env -S -i OLDUSER=${USER} python3\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_long_split_assignment_before_interpreter(tmp_path):
    """`--split-string=` payload may carry assignments before the interpreter."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_long_split_assignment"
    script.write_bytes(
        b"#!/usr/bin/env --split-string='PYTHONPATH=/opt/custom:${PYTHONPATH} python3 -u'\n"
        b"print('x')\n"
    )
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_long_split_flag_before_interpreter(tmp_path):
    """`--split-string=` payload may carry env flags before the interpreter."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_long_split_flag"
    script.write_bytes(b"#!/usr/bin/env --split-string='-i python3 -u'\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


def test_shebang_interpreter_env_nested_split_string_rejected(tmp_path):
    """A `-S` payload that itself starts with `-S` is rejected (allow_split=False
    on the recursive call bounds the recursion depth at one). Without this guard,
    a malicious or strange shebang could spin the parser indefinitely."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_nested_split"
    # Outer -S splits into ["-S", "python3", "-u"]; inner -S is treated as an
    # unknown option in the recursed pass, so we get None (refuse to guess).
    script.write_bytes(b"#!/usr/bin/env -S -S python3 -u\nprint('x')\n")
    assert _shebang_interpreter(script) is None


def test_shebang_interpreter_env_vs_assignment_before_interpreter(tmp_path):
    """`-vS` packed payload also re-parses for leading assignments."""
    from graphify.detect import _shebang_interpreter
    script = tmp_path / "env_vs_assignment"
    script.write_bytes(b"#!/usr/bin/env -vS DEBUG=1 python3 -u\nprint('x')\n")
    assert _shebang_interpreter(script) == "python3"
    assert classify_file(script) == FileType.CODE


# --- #777: portable manifest paths ------------------------------------------
# When ``root`` is supplied, the on-disk manifest stores forward-slash
# relative keys so a committed ``graphify-out/`` round-trips across machines
# and CI runners. In-memory the keys are still absolute, so internal callers
# (notably :func:`detect_incremental`) remain unchanged.

def test_save_manifest_relativizes_keys_when_root_given(tmp_path):
    """``save_manifest(root=...)`` writes forward-slash relative keys."""
    import json
    from graphify.detect import save_manifest, load_manifest

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "foo.py").write_text("def x(): pass\n")
    (tmp_path / "doc.md").write_text("hello\n")

    manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
    files = {
        "code": [str(tmp_path / "src" / "foo.py")],
        "document": [str(tmp_path / "doc.md")],
    }
    save_manifest(files, manifest_path, root=tmp_path)

    raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    assert set(raw) == {"src/foo.py", "doc.md"}, (
        f"on-disk keys must be relative posix paths, got {set(raw)}"
    )

    # Same file, loaded with root: callers see absolute keys back.
    loaded = load_manifest(manifest_path, root=tmp_path)
    abs_foo = str((tmp_path / "src" / "foo.py").resolve())
    abs_doc = str((tmp_path / "doc.md").resolve())
    assert set(loaded) == {abs_foo, abs_doc}


def test_save_manifest_without_root_keeps_absolute_keys(tmp_path):
    """Back-compat: callers that don't pass ``root`` still get the legacy
    absolute-keyed manifest format. Required so skill-generated scripts that
    call ``save_manifest(detect['files'])`` keep working unchanged."""
    import json
    from graphify.detect import save_manifest

    f = tmp_path / "foo.py"
    f.write_text("pass\n")
    manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
    save_manifest({"code": [str(f)]}, manifest_path)

    raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    assert list(raw)[0] == str(f.resolve()), (
        f"without root, keys must remain absolute; got {list(raw)}"
    )


def test_load_manifest_absolutizes_relative_keys(tmp_path):
    """``load_manifest(root=...)`` re-anchors stored relative keys so the
    in-memory shape matches what :func:`detect` returns."""
    import json
    from graphify.detect import load_manifest

    manifest_path = tmp_path / "graphify-out" / "manifest.json"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text(json.dumps({
        "src/foo.py": {"mtime": 0.0, "ast_hash": "h1", "semantic_hash": ""},
        "doc.md": {"mtime": 0.0, "ast_hash": "h2", "semantic_hash": ""},
    }))

    loaded = load_manifest(str(manifest_path), root=tmp_path)
    assert str((tmp_path / "src" / "foo.py").resolve()) in loaded
    assert str((tmp_path / "doc.md").resolve()) in loaded


def test_load_manifest_passes_through_legacy_absolute_keys(tmp_path):
    """Legacy absolute-keyed manifests still load correctly when ``root``
    is supplied — the absolutize step is a no-op for already-absolute keys."""
    import json
    from graphify.detect import load_manifest

    manifest_path = tmp_path / "graphify-out" / "manifest.json"
    manifest_path.parent.mkdir(parents=True)
    abs_key = str((tmp_path / "foo.py").resolve())
    manifest_path.write_text(json.dumps({abs_key: {"mtime": 0.0, "ast_hash": "h", "semantic_hash": ""}}))

    loaded = load_manifest(str(manifest_path), root=tmp_path)
    assert abs_key in loaded


def test_load_manifest_prefers_the_more_recently_seen_duplicate(tmp_path):
    """#1964: a manifest written across a mix of call sites — some passing
    root (relative keys), some not (an outdated installed skill runbook,
    for one) — can end up with both an absolute and a relative key for the
    same file, each carrying different data. load_manifest must keep
    whichever was more recently seen, not whichever raw key happens to
    iterate last in the on-disk JSON."""
    import json
    from graphify.detect import load_manifest

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "foo.py").write_text("def x(): pass\n")
    abs_key = str((tmp_path / "src" / "foo.py").resolve())

    manifest_path = tmp_path / "graphify-out" / "manifest.json"
    manifest_path.parent.mkdir(parents=True)

    # Stale entry (absolute key) written first, fresh entry (relative key)
    # written second -- the fresh one iterates last and should win either way.
    manifest_path.write_text(json.dumps({
        abs_key: {"mtime": 1.0, "seen": 1.0, "ast_hash": "stale", "semantic_hash": ""},
        "src/foo.py": {"mtime": 2.0, "seen": 2.0, "ast_hash": "fresh", "semantic_hash": "fresh_sem"},
    }))
    loaded = load_manifest(str(manifest_path), root=tmp_path)
    assert loaded[abs_key]["ast_hash"] == "fresh"

    # Same two entries, opposite on-disk order: the stale one now iterates
    # last, so a plain "keep whichever is seen last" collapse would wrongly
    # keep it. The seen timestamp must still pick the fresh one.
    manifest_path.write_text(json.dumps({
        "src/foo.py": {"mtime": 2.0, "seen": 2.0, "ast_hash": "fresh", "semantic_hash": "fresh_sem"},
        abs_key: {"mtime": 1.0, "seen": 1.0, "ast_hash": "stale", "semantic_hash": ""},
    }))
    loaded = load_manifest(str(manifest_path), root=tmp_path)
    assert loaded[abs_key]["ast_hash"] == "fresh", (
        "the entry with the later seen timestamp must win regardless of "
        "on-disk key order"
    )
    assert loaded[abs_key]["semantic_hash"] == "fresh_sem"


def test_load_manifest_collapses_a_relative_key_with_a_dot_dot_segment(tmp_path):
    """Review finding on #1964: _to_absolute_from_storage joined a relative
    key onto the resolved root with a plain Path '/' , which never collapses
    a '..' segment the way .resolve() does. A relative key like
    'sub/../foo.py' (the kind of format mismatch this function exists to
    tolerate, per its own docstring on mixed call sites/versions) then
    canonicalized to a different string than the plain absolute key for the
    same file, so the two entries never collapsed at all."""
    import json
    from graphify.detect import load_manifest

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "foo.py").write_text("def x(): pass\n")
    abs_key = str((tmp_path / "src" / "foo.py").resolve())

    manifest_path = tmp_path / "graphify-out" / "manifest.json"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text(json.dumps({
        abs_key: {"mtime": 1.0, "seen": 1.0, "ast_hash": "stale", "semantic_hash": ""},
        "src/../src/foo.py": {"mtime": 2.0, "seen": 2.0, "ast_hash": "fresh", "semantic_hash": "fresh_sem"},
    }))
    loaded = load_manifest(str(manifest_path), root=tmp_path)
    assert len(loaded) == 1, (
        f"the dotted-segment key must canonicalize onto the same absolute "
        f"path and collapse with the plain one, got {list(loaded)!r}"
    )
    assert loaded[abs_key]["ast_hash"] == "fresh"


def test_to_absolute_from_storage_recognizes_a_foreign_platform_absolute_key(tmp_path):
    """Review finding on #1964: Path.is_absolute() only recognizes the
    CURRENT platform's own syntax, so a manifest genuinely moved between
    platforms (this module's own stated scope) could carry a key like
    'C:/Users/x/foo.py' or '\\\\server\\share\\foo.py' loaded on POSIX, or
    '/abs/path' loaded on Windows. Pre-fix, such a key was wrongly judged
    relative and joined onto root, producing a nonsense path like
    '<root>/C:/Users/x/foo.py' instead of being left alone."""
    from graphify.detect import _looks_absolute, _to_absolute_from_storage

    for foreign_key in (
        "C:/Users/x/foo.py",
        "C:\\Users\\x\\foo.py",
        "\\\\server\\share\\foo.py",
        "/abs/path/foo.py",
    ):
        assert _looks_absolute(foreign_key), foreign_key

    result = _to_absolute_from_storage("C:/Users/x/foo.py", tmp_path)
    assert str(tmp_path) not in result, (
        f"a foreign-platform absolute key must not be joined onto root, got {result!r}"
    )
    assert _looks_absolute("src/foo.py") is False


def test_to_absolute_from_storage_keeps_a_foreign_key_in_its_own_syntax(tmp_path):
    """Review finding on #1964: a foreign-platform absolute key went through
    os.path.normpath, which applies the CURRENT platform's rules -- on
    Windows '/home/u/foo.py' became '\\\\home\\\\u\\\\foo.py', which POSIX
    cannot read back. Dot segments must still collapse, but under the
    key's own syntax, so every platform canonicalizes it identically."""
    from graphify.detect import _to_absolute_from_storage

    assert _to_absolute_from_storage("/home/u/foo.py", tmp_path) == "/home/u/foo.py"
    assert _to_absolute_from_storage("/home/u/sub/../foo.py", tmp_path) == "/home/u/foo.py"
    assert (
        _to_absolute_from_storage("C:\\Users\\x\\sub\\..\\foo.py", tmp_path)
        == "C:\\Users\\x\\foo.py"
    )


def test_save_manifest_relativize_step_collapses_seeded_duplicates(tmp_path, monkeypatch):
    """#1964: the same collapse must happen on the WRITE side too. If the
    seeded rows hold two keys for a file untouched by this save (#917) that
    relativize to the same stored key, the relativize step must not silently
    keep the stale one just because it happens to iterate last.

    load_manifest already collapses duplicates it can canonicalize, so a
    real on-disk manifest never reaches save_manifest's own collapse with
    both rows (the save side only sees keys that differ in ways relpath
    normalizes but load does not, e.g. case on Windows). Stub load_manifest
    to hand over the un-collapsed rows directly, so this test fails if the
    save-side collapse regresses to last-wins even while load's is intact."""
    import json
    import os
    import graphify.detect as detect

    (tmp_path / "src").mkdir()
    tracked = tmp_path / "src" / "foo.py"
    tracked.write_text("def x(): pass\n")
    other = tmp_path / "bar.py"
    other.write_text("def y(): pass\n")
    abs_key = str(tracked.resolve())
    # Same file, different string: relpath collapses the '..', load's
    # canonical form would too, but the stub bypasses that.
    dotted_key = os.path.join(str(tmp_path.resolve()), "src", "..", "src", "foo.py")

    manifest_path = tmp_path / "graphify-out" / "manifest.json"
    manifest_path.parent.mkdir(parents=True)
    # Fresh entry iterates first, stale entry last -- save_manifest's own
    # collapse must still prefer the fresher one.
    seeded = {
        dotted_key: {"mtime": 2.0, "seen": 2.0, "ast_hash": "fresh", "semantic_hash": "fresh_sem"},
        abs_key: {"mtime": 1.0, "seen": 1.0, "ast_hash": "stale", "semantic_hash": ""},
    }
    monkeypatch.setattr(detect, "load_manifest", lambda *a, **kw: dict(seeded))

    # Save touching only a DIFFERENT file, so foo.py's row is only seeded
    # through, never freshly stamped -- isolates the relativize collapse.
    detect.save_manifest({"code": [str(other)]}, str(manifest_path), root=tmp_path)

    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert raw["src/foo.py"]["ast_hash"] == "fresh", (
        "the seed step must keep the more recently seen duplicate when "
        "collapsing keys, not whichever iterates last"
    )


def test_save_manifest_out_of_root_keeps_absolute(tmp_path):
    """Files outside ``root`` (e.g. symlinked external corpora) are stored
    absolute so they round-trip on the saving machine even when they can't
    be portably encoded."""
    import json
    from graphify.detect import save_manifest

    outside = tmp_path.parent / f"{tmp_path.name}-sibling.py"
    outside.write_text("pass\n")
    try:
        manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
        save_manifest({"code": [str(outside)]}, manifest_path, root=tmp_path)
        raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        key = list(raw)[0]
        assert Path(key).is_absolute(), (
            f"out-of-root entries must keep absolute keys, got {key!r}"
        )
    finally:
        outside.unlink(missing_ok=True)


def test_detect_incremental_portable_across_paths(tmp_path):
    """End-to-end: a manifest written at one root must be readable from a
    different absolute prefix (the cross-machine case #777 is about).
    Simulates two checkouts of the same corpus by hard-linking files into a
    second tmp dir and comparing detection results."""
    import json
    from graphify.detect import save_manifest, detect_incremental

    # First "machine": create corpus, save manifest with root.
    repo_a = tmp_path / "repo_a"
    repo_a.mkdir()
    (repo_a / "src").mkdir()
    (repo_a / "src" / "foo.py").write_text("pass\n")
    (repo_a / "doc.md").write_text("hello\n")

    manifest_a = str(repo_a / "graphify-out" / "manifest.json")
    files = {
        "code": [str(repo_a / "src" / "foo.py")],
        "document": [str(repo_a / "doc.md")],
    }
    save_manifest(files, manifest_a, root=repo_a)

    # Second "machine": copy the corpus + manifest to a different absolute path.
    repo_b = tmp_path / "repo_b"
    (repo_b / "src").mkdir(parents=True)
    (repo_b / "src" / "foo.py").write_text("pass\n")
    (repo_b / "doc.md").write_text("hello\n")
    (repo_b / "graphify-out").mkdir()
    manifest_b = repo_b / "graphify-out" / "manifest.json"
    manifest_b.write_text(Path(manifest_a).read_text())

    # Stat the copied files match the originals' content hash so
    # detect_incremental should see zero new files.
    inc = detect_incremental(repo_b, str(manifest_b))
    assert inc["new_total"] == 0, (
        f"manifest must port across absolute paths; got new_total={inc['new_total']}"
    )


def _rewrite_manifest_keys_nfd(manifest_path):
    """Rewrite a saved manifest so every key is in NFD form, simulating a
    manifest written by a macOS run where os.walk/getcwd yielded decomposed
    paths (#2221). Returns the rewritten key list for sanity checks."""
    import json
    p = Path(manifest_path)
    raw = json.loads(p.read_text(encoding="utf-8"))
    nfd = {unicodedata.normalize("NFD", k): v for k, v in raw.items()}
    p.write_text(json.dumps(nfd), encoding="utf-8")
    return list(nfd)


def test_manifest_nfc_keys_survive_macos_path_forms(tmp_path):
    """#2221 (portable/relative-key manifest): a manifest whose keys were
    written in NFD (macOS os.walk form) must still match an NFC scan, so
    --update reports nothing new/changed/deleted instead of re-extracting
    the whole corpus.

    NOTE: the fixture filename must contain a character that actually
    decomposes under NFD ("é" in "café" does, as do "ä" and "й"). Plain
    Cyrillic like "заметка" has no decomposition, so NFC == NFD and the
    test would pass vacuously even without the fix. Keep the byte-wise
    inequality assertion below when changing the fixture name.
    """
    corpus = tmp_path / "corpus"
    (corpus / "docs").mkdir(parents=True)
    nfc_name = unicodedata.normalize("NFC", "café.md")
    assert nfc_name != unicodedata.normalize("NFD", nfc_name)  # must decompose
    (corpus / "docs" / nfc_name).write_text("hello unicode\n")

    # Manifest lives OUTSIDE the corpus so it never enters the scan.
    manifest_path = str(tmp_path / "out" / "manifest.json")
    full = detect(corpus)
    assert full["total_files"] == 1  # sanity: the café file was scanned
    save_manifest(full["files"], manifest_path, root=corpus)

    # Simulate the macOS-written manifest: keys stored in NFD form.
    nfd_keys = _rewrite_manifest_keys_nfd(manifest_path)
    # Sanity: the on-disk keys are genuinely decomposed, not silently NFC.
    assert any(unicodedata.normalize("NFC", k) != k for k in nfd_keys)

    inc = detect_incremental(corpus, manifest_path)
    assert inc["new_total"] == 0, (
        f"NFD manifest keys must match NFC scan paths (#2221); "
        f"new_files={inc['new_files']}"
    )
    assert all(v == [] for v in inc["new_files"].values())
    assert inc["deleted_files"] == [], (
        f"NFD keys misreported as deletions: {inc['deleted_files']}"
    )
    assert inc["excluded_files"] == []


def test_manifest_nfc_keys_legacy_absolute(tmp_path):
    """#2221 exact repro: legacy manifest saved WITHOUT root (absolute keys),
    then rewritten to NFD. Before the load_manifest/detect_incremental NFC
    normalization, every file looked simultaneously new AND deleted on
    --update.

    NOTE: as above, the filename must contain an NFD-decomposable character
    ("é"); a non-decomposing name would make this test vacuous.
    """
    corpus = tmp_path / "corpus"
    (corpus / "docs").mkdir(parents=True)
    nfc_name = unicodedata.normalize("NFC", "café.md")
    assert nfc_name != unicodedata.normalize("NFD", nfc_name)  # must decompose
    (corpus / "docs" / nfc_name).write_text("hello unicode\n")

    manifest_path = str(tmp_path / "out" / "manifest.json")
    full = detect(corpus)
    assert full["total_files"] == 1
    # No root= -> legacy absolute-keyed manifest format.
    save_manifest(full["files"], manifest_path)

    _rewrite_manifest_keys_nfd(manifest_path)

    inc = detect_incremental(corpus, manifest_path)
    assert inc["new_total"] == 0, (
        f"legacy absolute NFD keys must match NFC scan (#2221); "
        f"new_files={inc['new_files']}"
    )
    assert inc["deleted_files"] == []
    assert inc["excluded_files"] == []


def test_save_manifest_in_root_symlink_roundtrips(tmp_path):
    """In-root symlinks must store under the symlink's own name, not the
    resolved target. Resolving the key when relativizing pointed the stored
    entry at ``sub/target.py`` instead of ``alias.py``, so the original
    ``alias.py`` key missed on reload and re-extracted on every incremental
    run."""
    import json
    from graphify.detect import save_manifest, load_manifest

    (tmp_path / "sub").mkdir()
    target = tmp_path / "sub" / "target.py"
    target.write_text("pass\n")
    alias = tmp_path / "alias.py"
    try:
        alias.symlink_to(target)
    except (OSError, NotImplementedError):
        import pytest
        pytest.skip("filesystem does not support symlinks")

    manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
    save_manifest({"code": [str(alias)]}, manifest_path, root=tmp_path)

    raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    assert "alias.py" in raw, (
        f"in-root symlink must be stored under its own name, got {list(raw)}"
    )
    assert "sub/target.py" not in raw, (
        f"symlink must not be stored under resolved target path; got {list(raw)}"
    )

    loaded = load_manifest(manifest_path, root=tmp_path)
    assert str(tmp_path.resolve() / "alias.py") in loaded


def test_convert_office_file_hash_stable_across_nfc_nfd(tmp_path, monkeypatch):
    """The sidecar name must be identical whether the source path arrives in
    NFC or NFD form. On macOS os.walk/rglob yield NFD paths while directly
    constructed Paths are NFC; without NFC-normalizing before hashing the same
    .docx would get a different sidecar name (and manifest key) on every run,
    forcing a full re-extraction under --update (#1226).
    """
    monkeypatch.setattr(detect_mod, "docx_to_markdown", lambda p: "hello world")

    out_dir = tmp_path / "converted"
    # "한글" / "ä" style filename with a precomposed (NFC) and decomposed (NFD)
    # representation that are distinct byte strings but the same logical name.
    base = tmp_path / "report"
    nfc_name = unicodedata.normalize("NFC", "café.docx")
    nfd_name = unicodedata.normalize("NFD", "café.docx")
    assert nfc_name != nfd_name  # sanity: the two forms differ byte-wise

    nfc_path = base / nfc_name
    nfd_path = base / nfd_name

    out_nfc = detect_mod.convert_office_file(nfc_path, out_dir)
    out_nfd = detect_mod.convert_office_file(nfd_path, out_dir)

    assert out_nfc is not None and out_nfd is not None
    # The hash suffix (and therefore the whole sidecar filename) must match.
    assert out_nfc.name.split("_")[-1] == out_nfd.name.split("_")[-1]


def test_convert_office_file_does_not_rewrite_existing_sidecar(tmp_path, monkeypatch):
    """A second conversion of an unchanged source must not rewrite the sidecar,
    so its mtime stays put and detect_incremental keeps treating it as
    unchanged (#1226)."""
    monkeypatch.setattr(detect_mod, "docx_to_markdown", lambda p: "hello world")

    out_dir = tmp_path / "converted"
    src = tmp_path / "doc.docx"

    first = detect_mod.convert_office_file(src, out_dir)
    assert first is not None
    mtime_before = first.stat().st_mtime_ns

    second = detect_mod.convert_office_file(src, out_dir)
    assert second == first
    assert second.stat().st_mtime_ns == mtime_before


def _minimal_ipynb(cells, metadata=None):
    import json
    nb = {"cells": cells, "nbformat": 4, "nbformat_minor": 5}
    if metadata is not None:
        nb["metadata"] = metadata
    return json.dumps(nb)


def test_classify_ipynb():
    assert classify_file(Path("analysis.ipynb")) == FileType.DOCUMENT


def test_ipynb_has_independent_size_limit(tmp_path, monkeypatch):
    from graphify import detect as detector
    source = tmp_path / "large.ipynb"
    source.write_text('{"cells":[{"cell_type":"markdown","source":"Title"}]}')
    stat = Path.stat
    size = 51 * 1024 * 1024

    def sized(path, *args, **kwargs):
        result = stat(path, *args, **kwargs)
        if path != source:
            return result
        import os
        fields = list(result)
        fields[6] = size
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "stat", sized)
    assert "Title" in detector.ipynb_to_markdown(source)
    size = detector._NOTEBOOK_MAX_RAW_BYTES + 1
    assert detector.ipynb_to_markdown(source) is None


def test_ipynb_to_markdown_mixed_cells(tmp_path):
    nb_path = tmp_path / "nb.ipynb"
    nb_path.write_text(
        _minimal_ipynb(
            [
                {"cell_type": "markdown", "source": "# Title\n\nIntro text."},
                {"cell_type": "raw", "source": "literal cell"},
                {
                    "cell_type": "code",
                    "source": "import pandas as pd\nprint('hi')",
                    "outputs": [{"output_type": "stream", "text": "hi\n"}],
                },
                {"cell_type": "markdown", "source": "## Section"},
            ],
            metadata={"language_info": {"name": "python"}},
        ),
        encoding="utf-8",
    )
    md = detect_mod.ipynb_to_markdown(nb_path)
    assert "# Title" in md
    assert "```python\nimport pandas as pd" in md
    assert "hi\n" not in md  # outputs stripped
    assert "## Section" in md
    assert md.index("# Title") < md.index("```text\nliteral cell") < md.index("```python") < md.index("## Section")


def test_ipynb_to_markdown_uses_non_python_kernel_language(tmp_path):
    """Notebooks are not Python-only: the fence must name the kernel language."""
    nb_path = tmp_path / "survey.ipynb"
    nb_path.write_text(
        _minimal_ipynb(
            [{"cell_type": "code", "source": "summary(df)"}],
            metadata={"kernelspec": {"language": "R"}},
        ),
        encoding="utf-8",
    )
    assert "```R\nsummary(df)" in detect_mod.ipynb_to_markdown(nb_path)


def test_ipynb_to_markdown_falls_back_to_generic_fence(tmp_path):
    """A notebook with no language metadata still fences its code cells."""
    nb_path = tmp_path / "bare.ipynb"
    nb_path.write_text(
        _minimal_ipynb([{"cell_type": "code", "source": "x = 1"}]),
        encoding="utf-8",
    )
    assert "```code\nx = 1" in detect_mod.ipynb_to_markdown(nb_path)


def test_ipynb_to_markdown_null_language_metadata_falls_back_to_generic_fence(tmp_path):
    """JSON null language_info/kernelspec must not abort conversion.

    Jupyter / VS Code / Databricks often write ``"language_info": null`` (and
    sometimes ``kernelspec`` or ``name``/``language`` too). ``dict.get`` does
    not treat null as missing, so the old ``.get("name")`` raised and the
    converter skipped the notebook as a failure.
    """
    nb_path = tmp_path / "null_meta.ipynb"
    nb_path.write_text(
        _minimal_ipynb(
            [{"cell_type": "code", "source": "x = 1"}],
            metadata={"language_info": None, "kernelspec": None},
        ),
        encoding="utf-8",
    )
    md = detect_mod.ipynb_to_markdown(nb_path)
    assert md
    assert "```code\nx = 1" in md

    sidecar = detect_mod.convert_notebook_file(nb_path, tmp_path / "converted")
    assert sidecar is not None
    assert "```code\nx = 1" in sidecar.read_text(encoding="utf-8")

    null_name = tmp_path / "null_name.ipynb"
    null_name.write_text(
        _minimal_ipynb(
            [{"cell_type": "code", "source": "y = 2"}],
            metadata={
                "language_info": {"name": None},
                "kernelspec": {"language": None},
            },
        ),
        encoding="utf-8",
    )
    assert "```code\ny = 2" in detect_mod.ipynb_to_markdown(null_name)


def test_ipynb_to_markdown_empty_or_whitespace_language_fences_as_code(tmp_path):
    """Empty-string / whitespace-only language_info.name must not become the fence tag."""
    empty_name = tmp_path / "empty_lang.ipynb"
    empty_name.write_text(
        _minimal_ipynb(
            [{"cell_type": "code", "source": "x = 1"}],
            metadata={"language_info": {"name": ""}},
        ),
        encoding="utf-8",
    )
    assert "```code\nx = 1" in detect_mod.ipynb_to_markdown(empty_name)

    whitespace_name = tmp_path / "ws_lang.ipynb"
    whitespace_name.write_text(
        _minimal_ipynb(
            [{"cell_type": "code", "source": "y = 2"}],
            metadata={"language_info": {"name": "   \t"}},
        ),
        encoding="utf-8",
    )
    assert "```code\ny = 2" in detect_mod.ipynb_to_markdown(whitespace_name)


def test_ipynb_to_markdown_sanitizes_injected_fence_language(tmp_path):
    """Kernel language is interpolated into ```{lang}; reject fence-breaking values."""
    injected = "python\n```\n# injected"
    nb_path = tmp_path / "inject.ipynb"
    nb_path.write_text(
        _minimal_ipynb(
            [{"cell_type": "code", "source": "x = 1"}],
            metadata={"language_info": {"name": injected}},
        ),
        encoding="utf-8",
    )
    md = detect_mod.ipynb_to_markdown(nb_path)
    assert injected not in md
    assert "# injected" not in md
    assert "```code\nx = 1" in md


def test_ipynb_to_markdown_accepts_string_source(tmp_path):
    """nbformat allows `source` as a plain string as well as a list of lines."""
    import json

    nb_path = tmp_path / "str.ipynb"
    nb_path.write_text(
        json.dumps({
            "cells": [{"cell_type": "code", "source": "x = 1"}],
            "metadata": {"language_info": {"name": "python"}},
            "nbformat": 4,
            "nbformat_minor": 5,
        }),
        encoding="utf-8",
    )
    assert "```python\nx = 1" in detect_mod.ipynb_to_markdown(nb_path)


def test_ipynb_to_markdown_empty_notebook(tmp_path):
    nb_path = tmp_path / "empty.ipynb"
    nb_path.write_text(_minimal_ipynb([]), encoding="utf-8")
    assert detect_mod.ipynb_to_markdown(nb_path) == ""


def test_ipynb_to_markdown_malformed_json(tmp_path):
    nb_path = tmp_path / "bad.ipynb"
    nb_path.write_text("{not valid json", encoding="utf-8")
    assert detect_mod.ipynb_to_markdown(nb_path) is None
    assert detect_mod.ipynb_to_markdown(tmp_path / "missing.ipynb") is None


def test_ipynb_to_markdown_rejects_non_list_cells(tmp_path):
    nb_path = tmp_path / "cells.ipynb"
    nb_path.write_text('{"cells": "not-a-list", "nbformat": 4}', encoding="utf-8")
    assert detect_mod.ipynb_to_markdown(nb_path) is None


def test_ipynb_to_markdown_lengthens_fence_when_cell_contains_backticks(tmp_path):
    """A ``` line inside a code cell must not close the sidecar fence early."""
    nb_path = tmp_path / "fence.ipynb"
    nb_path.write_text(
        _minimal_ipynb(
            [
                {"cell_type": "code", "source": "x = 1"},
                {"cell_type": "code", "source": 'print("""\n```\n""")'},
            ],
            metadata={"language_info": {"name": "python"}},
        ),
        encoding="utf-8",
    )
    md = detect_mod.ipynb_to_markdown(nb_path)
    assert "```python\nx = 1\n```" in md
    assert "````python\nprint(\"\"\"\n```\n\"\"\")\n````" in md


def test_crlf_notebook_sidecar_does_not_churn(tmp_path):
    source = tmp_path / "report.ipynb"
    source.write_text(_minimal_ipynb([{"cell_type": "markdown", "source": "one\r\ntwo"}]))
    sidecar, = detect(tmp_path)["files"]["document"]
    assert b"one\r\ntwo" in Path(sidecar).read_bytes()
    os.utime(sidecar, (946684800, 946684800))
    before = Path(sidecar).stat().st_mtime_ns
    assert detect(tmp_path)["files"]["document"] == [sidecar]
    assert Path(sidecar).stat().st_mtime_ns == before


def test_legacy_notebook_null_input(tmp_path):
    import json
    source = tmp_path / "legacy.ipynb"
    cells = [{"cell_type": "code", "input": None}, {"cell_type": "markdown", "source": "keep"}]
    notebook = {"nbformat": 3, "worksheets": [{"cells": cells}]}
    source.write_text(json.dumps(notebook))
    assert detect_mod.ipynb_to_markdown(source) == "keep"
    cells.pop()
    source.write_text(json.dumps(notebook))
    assert detect_mod.ipynb_to_markdown(source) == ""
    del cells[0]["input"]
    source.write_text(json.dumps(notebook))
    assert detect_mod.ipynb_to_markdown(source) is None


@pytest.mark.parametrize("kind", ["markdown", "raw", "heading"])
def test_missing_non_code_source_is_local(tmp_path, kind):
    source = tmp_path / "partly-exported.ipynb"
    gap = {"cell_type": kind}
    source.write_text(_minimal_ipynb([
        {"cell_type": "markdown", "source": "first"},
        gap,
        {"cell_type": "markdown", "source": "last"},
    ]))
    assert detect_mod.ipynb_to_markdown(source) == "first\n\nlast"
    result = detect(tmp_path)
    assert not result["files"]["document"]
    assert str(source) + " [notebook conversion failed]" in result["skipped_sensitive"]
    assert not list((tmp_path / "graphify-out").rglob("*.md"))
    source.write_text(_minimal_ipynb([{"cell_type": "markdown", "source": "before"}]))
    document, = detect(tmp_path)["files"]["document"]
    before = Path(document).read_bytes()
    for broken in ([gap], [gap, {"cell_type": "markdown", "source": "  "}]):
        source.write_text(_minimal_ipynb(broken))
        result = detect(tmp_path)
        assert str(source) + " [notebook conversion failed]" in result["skipped_sensitive"]
        assert not result.get("empty_notebooks")
        assert not result.get("retired_notebooks")
        assert Path(document).read_bytes() == before


@pytest.mark.parametrize("kind", ["markdown", "raw", "heading"])
def test_incomplete_notebook_cannot_replace_previous_document(tmp_path, kind):
    source = tmp_path / "report.ipynb"
    middle = {"cell_type": kind, "source": "middle"}
    cells = [{"cell_type": "markdown", "source": "first"}, middle,
             {"cell_type": "markdown", "source": "last"}]
    source.write_text(_minimal_ipynb(cells))
    initial = detect(tmp_path)
    document, = initial["files"]["document"]
    sidecar = Path(document)
    before = sidecar.read_bytes()
    assert b"middle" in before
    manifest = tmp_path / "graphify-out" / "manifest.json"
    detect_mod.save_manifest(initial["files"], str(manifest), root=tmp_path,
                             notebook_sources=initial["notebook_sources"])

    del middle["source"]
    source.write_text(_minimal_ipynb(cells))
    assert detect_mod.ipynb_to_markdown(source) == "first\n\nlast"
    result = detect_incremental(tmp_path, manifest_path=str(manifest))
    assert sidecar.read_bytes() == before
    assert result["excluded_files"] == [document]
    assert result["deleted_files"] == []

    middle["source"] = "restored middle"
    source.write_text(_minimal_ipynb(cells))
    assert detect(tmp_path)["files"]["document"] == [document]
    assert b"restored middle" in sidecar.read_bytes()


@pytest.mark.parametrize("broken", [
    {"cell_type": "code"}, {"cell_type": "markdown", "source": [1]}, {"cell_type": "raw", "source": 42},
])
def test_malformed_cell_data_remains_a_conversion_error(tmp_path, broken):
    source = tmp_path / "bad.ipynb"
    source.write_text(_minimal_ipynb([broken, {"cell_type": "markdown", "source": "other"}]))
    assert detect_mod.ipynb_to_markdown(source) is None


@pytest.mark.parametrize("failure", ["mkdir", "temporary", "fdopen", "write", "replace"])
def test_notebook_output_failure_is_local(tmp_path, monkeypatch, failure):
    import os
    import tempfile
    from contextlib import contextmanager
    from unittest.mock import Mock

    source = tmp_path / "report.ipynb"
    other = tmp_path / "other.md"
    other.write_text("# Keep")
    source.write_text(_minimal_ipynb([{"cell_type": "markdown", "source": "before"}]))
    prior = detect_mod.convert_notebook_file(source, tmp_path / "graphify-out" / "converted")
    before = prior.read_bytes()
    source.write_text(_minimal_ipynb([{"cell_type": "markdown", "source": "after"}]))

    def fail(*args, **kwargs):
        raise OSError("synthetic output failure")

    mkdir, fdopen, replace, mkstemp = Path.mkdir, os.fdopen, os.replace, tempfile.mkstemp
    if failure == "mkdir":
        monkeypatch.setattr(Path, "mkdir", lambda p, *a, **kw:
                            fail() if p == prior.parent else mkdir(p, *a, **kw))
    elif failure == "temporary":
        monkeypatch.setattr(tempfile, "mkstemp", lambda *a, **kw:
                            fail() if kw.get("prefix") == ".notebook-" else mkstemp(*a, **kw))
    elif failure in ("fdopen", "write"):
        writer = Mock()
        writer.write.side_effect = fail

        @contextmanager
        def broken_output(stream):
            with stream:
                yield writer

        def open_output(fd, mode="r", **kwargs):
            if mode == "w" and failure == "fdopen":
                fail()
            result = fdopen(fd, mode, **kwargs)
            return broken_output(result) if mode == "w" else result

        monkeypatch.setattr(os, "fdopen", open_output)
    else:
        monkeypatch.setattr(os, "replace", lambda src, dst:
                            fail() if Path(dst).name == prior.name else replace(src, dst))
    result = detect(tmp_path)
    if failure == "write":
        writer.write.assert_called_once()
        assert "after" in writer.write.call_args.args[0]
    assert str(other) in result["files"]["document"]
    assert str(source) + " [notebook conversion failed]" in result["skipped_sensitive"]
    assert not result.get("retired_notebooks")
    assert prior.read_bytes() == before
    assert not list(prior.parent.glob(".notebook-*.tmp"))


def test_mixed_and_legacy_notebook_cells(tmp_path):
    import json
    source = tmp_path / "report.ipynb"
    extension = {"cell_type": "extension", "source": "not readable"}
    source.write_text(_minimal_ipynb([extension, {"cell_type": "markdown", "source": "keep"}]))
    assert detect_mod.ipynb_to_markdown(source) == "keep"
    source.write_text(_minimal_ipynb([extension]))
    assert detect_mod.ipynb_to_markdown(source) is None
    source.write_text(json.dumps({"nbformat": 3, "worksheets": [
        {"cells": [{"cell_type": "heading", "level": 2, "source": "Heading"}]},
        {"cells": [{"cell_type": "code", "input": ["a = 1"], "outputs": ["secret"]}]},
    ]}))
    assert detect_mod.ipynb_to_markdown(source) == "## Heading\n\n```code\na = 1\n```"


def test_raw_notebook_keeps_its_document_and_fences_literal_text(tmp_path):
    source = tmp_path / "report.ipynb"
    source.write_text(_minimal_ipynb([{"cell_type": "markdown", "source": "old"}]))
    before = detect(tmp_path)["files"]["document"]
    source.write_text(_minimal_ipynb([
        {"cell_type": "raw", "source": ["# literal\n", "```\nend"]},
    ]))
    result = detect(tmp_path)
    assert result["files"]["document"] == before
    assert not result.get("retired_notebooks")
    assert not result.get("empty_notebooks")
    assert "````text\n# literal\n```\nend\n````" in Path(before[0]).read_text()


def test_detect_does_not_index_empty_notebook_as_sidecar(tmp_path):
    """Empty notebooks are valid. A broken cell must not retire a document."""
    empty = tmp_path / "empty.ipynb"
    empty.write_text(_minimal_ipynb([]), encoding="utf-8")
    blank = tmp_path / "blank.ipynb"
    blank.write_text(
        _minimal_ipynb(
            [
                {"cell_type": "markdown", "source": "  \n"},
                {"cell_type": "code", "source": "   "},
            ]
        ),
        encoding="utf-8",
    )

    broken = tmp_path / "broken.ipynb"
    broken.write_text(_minimal_ipynb([{"cell_type": "raw", "source": [None]}]))
    result = detect(tmp_path)
    assert result["files"]["document"] == []
    assert result["empty_notebooks"] == sorted([str(empty), str(blank)])
    assert result["skipped_sensitive"] == [str(broken) + " [notebook conversion failed]"]
    converted = tmp_path / "graphify-out" / "converted"
    assert not converted.exists() or not list(converted.glob("*.md"))


def test_detect_notebook_sidecar_survives_a_gitignored_output_dir(tmp_path):
    """#3504: notebook sidecars land in converted/ like Office; gitignoring
    graphify-out/ must not drop them on the same pass."""
    (tmp_path / ".gitignore").write_text("graphify-out/\n", encoding="utf-8")
    src = tmp_path / "analysis.ipynb"
    src.write_text(
        _minimal_ipynb([{"cell_type": "markdown", "source": "# Analysis"}]),
        encoding="utf-8",
    )

    result = detect(tmp_path)

    assert len(result["files"]["document"]) == 1, (
        "the notebook sidecar was dropped by the gitignore check on the tool's own output dir"
    )
    assert Path(result["files"]["document"][0]).match("analysis_*.md")
    assert result["total_words"] > 0


def test_detect_converts_notebook_to_sidecar(tmp_path):
    nb_path = tmp_path / "analysis.ipynb"
    nb_path.write_text(
        _minimal_ipynb([
            {"cell_type": "markdown", "source": "# Analysis"},
            {"cell_type": "code", "source": "x = 1"},
        ]),
        encoding="utf-8",
    )
    result = detect(tmp_path)
    assert len(result["files"]["document"]) == 1
    sidecar = Path(result["files"]["document"][0])
    assert sidecar.suffix == ".md"
    assert sidecar.exists()
    text = sidecar.read_text(encoding="utf-8")
    assert "converted from analysis.ipynb" in text
    assert "# Analysis" in text
    assert "x = 1" in text
    assert result["total_words"] > 0


def test_convert_notebook_file_rewrite_semantics(tmp_path):
    """Single entry-point for convert_notebook_file unit coverage.

    Keeps afferent coupling on the converter low (one test caller + detect)
    while still checking empty notebooks, output-only re-runs, and source edits.
    """
    out_dir = tmp_path / "converted"

    empty = tmp_path / "empty.ipynb"
    empty.write_text(_minimal_ipynb([]), encoding="utf-8")
    assert detect_mod.convert_notebook_file(empty, out_dir) is None
    assert not list(out_dir.glob("*.md"))

    nb_path = tmp_path / "analysis.ipynb"
    nb_path.write_text(
        _minimal_ipynb([{"cell_type": "code", "source": "print(1)", "outputs": []}]),
        encoding="utf-8",
    )
    sidecar = detect_mod.convert_notebook_file(nb_path, out_dir)
    assert sidecar is not None
    # Backdate the baseline so coarse filesystem clocks cannot mask a rewrite.
    os.utime(sidecar, (946684800, 946684800))
    mtime_before = sidecar.stat().st_mtime_ns

    nb_path.write_text(
        _minimal_ipynb([
            {
                "cell_type": "code",
                "source": "print(1)",
                "outputs": [{"output_type": "stream", "text": "1\n"}],
                "execution_count": 1,
            },
        ]),
        encoding="utf-8",
    )
    again = detect_mod.convert_notebook_file(nb_path, out_dir)
    assert again == sidecar
    assert again.stat().st_mtime_ns == mtime_before

    nb_path.write_text(
        _minimal_ipynb([{"cell_type": "code", "source": "x = 2", "outputs": []}]),
        encoding="utf-8",
    )
    updated = detect_mod.convert_notebook_file(nb_path, out_dir)
    assert updated == sidecar
    assert "x = 2" in updated.read_text(encoding="utf-8")
    assert updated.stat().st_mtime_ns > mtime_before


def test_detect_refreshes_notebook_sidecar_on_source_change(tmp_path):
    """Cell source edits must update the sidecar so a later extract sees new content."""
    nb_path = tmp_path / "analysis.ipynb"
    nb_path.write_text(
        _minimal_ipynb([{"cell_type": "markdown", "source": "v1"}]),
        encoding="utf-8",
    )
    detect(tmp_path)
    converted_dir = tmp_path / "graphify-out" / "converted"
    sidecar = next(converted_dir.glob("analysis_*.md"))

    nb_path.write_text(
        _minimal_ipynb([{"cell_type": "markdown", "source": "v2 updated"}]),
        encoding="utf-8",
    )
    detect(tmp_path)
    assert "v2 updated" in sidecar.read_text(encoding="utf-8")


def test_empty_notebook_retires_document_without_unlinking_it(tmp_path):
    import json
    source = tmp_path / "report.ipynb"
    source.write_text(_minimal_ipynb([{"cell_type": "markdown", "source": "before"}]))
    sidecar, = detect(tmp_path)["files"]["document"]
    manifest = tmp_path / "graphify-out" / "manifest.json"
    manifest.write_text(json.dumps({sidecar: {"mtime": Path(sidecar).stat().st_mtime}}))
    source.write_text("{")
    assert detect_incremental(tmp_path, manifest_path=str(manifest))["excluded_files"] == [sidecar]
    source.write_text(_minimal_ipynb([]))
    result = detect_incremental(tmp_path, manifest_path=str(manifest))
    assert result["deleted_files"] == [sidecar]
    assert result["excluded_files"] == []
    assert "before" in Path(sidecar).read_text()


def test_notebook_bom_and_null_source(tmp_path):
    source = tmp_path / "report.ipynb"
    empty = {"cell_type": "code", "source": None}
    source.write_text(_minimal_ipynb([empty, {"cell_type": "markdown", "source": "kept"}]),
                      encoding="utf-8-sig")
    assert detect_mod.ipynb_to_markdown(source).strip() == "kept"
    source.write_text(_minimal_ipynb([empty]))
    assert detect_mod.ipynb_to_markdown(source) == ""
    source.write_text(_minimal_ipynb([{"cell_type": "code"}]))
    assert detect_mod.ipynb_to_markdown(source) is None


def test_moved_notebook_retirement(tmp_path):
    root = tmp_path / "before"
    root.mkdir()
    source = root / "report.ipynb"
    source.write_text(_minimal_ipynb([{"cell_type": "markdown", "source": "before"}]))
    initial = detect(root)
    sidecar, = initial["files"]["document"]
    manifest = Path("graphify-out/manifest.json")
    detect_mod.save_manifest(initial["files"], str(root / manifest), root=root,
                             notebook_sources=initial["notebook_sources"])
    moved = root.rename(tmp_path / "after")
    (moved / source.name).unlink()
    result = detect_incremental(moved, manifest_path=str(moved / manifest))
    assert result["deleted_files"] == [str(moved / Path(sidecar).relative_to(root))]


@pytest.mark.parametrize("corpus", [None, set()])
def test_external_notebook_retirement_preserves_other_manifest_rows(tmp_path, corpus):
    root, cache = tmp_path / "project", tmp_path / "external"
    root.mkdir()
    source = root / "report.ipynb"
    source.write_text(_minimal_ipynb([{"cell_type": "markdown", "source": "before"}]))
    sidecar, = detect(root, cache_root=cache)["files"]["document"]
    other = cache / "another-project.md"
    other.write_text("keep")
    manifest = str(cache / "graphify-out" / "manifest.json")
    detect_mod.save_manifest({"document": [sidecar, str(other)]}, manifest, root=root)
    source.write_text(_minimal_ipynb([]))
    result = detect_incremental(root, manifest_path=manifest, cache_root=cache)
    assert result["deleted_files"] == [sidecar]
    assert not result["excluded_files"]
    detect_mod.save_manifest(result["files"], manifest, root=root, scan_corpus=corpus,
                             retired_notebooks=result["retired_notebooks"])
    assert set(detect_mod.load_manifest(manifest, root=root)) == {str(other)}
    assert not detect_incremental(root, manifest_path=manifest, cache_root=cache)["deleted_files"]


def test_notebook_alias_has_one_document_and_word_count(tmp_path):
    source = tmp_path / "report.ipynb"
    source.write_text(_minimal_ipynb([{"cell_type": "markdown", "source": "one two three"}]))
    baseline = detect(tmp_path, follow_symlinks=True)
    alias = tmp_path / "nested" / source.name
    alias.parent.mkdir()
    try:
        alias.symlink_to(source)
    except OSError:
        pytest.skip("symlink creation unavailable")
    actual = detect(tmp_path, follow_symlinks=True)
    assert actual["files"]["document"] == baseline["files"]["document"]
    assert actual["total_words"] == baseline["total_words"]


def test_notebook_peer_cache_lasts_one_scan(tmp_path, monkeypatch):
    for i in range(12):
        (tmp_path / f"n{i}.ipynb").write_text(
            _minimal_ipynb([{"cell_type": "markdown", "source": "content"}]))
    scans = []
    original = os.scandir

    def count(directory):
        if not isinstance(directory, int) and Path(directory).resolve() == tmp_path.resolve():
            scans.append(directory)
        return original(directory)

    monkeypatch.setattr(os, "scandir", count)
    for _ in range(2):
        scans.clear()
        assert len(detect(tmp_path)["files"]["document"]) == 12
        # os.walk and the peer lookup each need one listing, independent of N.
        assert 1 <= len(scans) <= 2


def test_detect_incremental_ignores_notebook_output_only_changes(tmp_path):
    import json

    nb_path = tmp_path / "analysis.ipynb"
    nb_path.write_text(
        _minimal_ipynb([{"cell_type": "code", "source": "print(1)", "outputs": []}]),
        encoding="utf-8",
    )
    first = detect(tmp_path)
    sidecar = Path(first["files"]["document"][0])
    mtime_before = sidecar.stat().st_mtime_ns
    manifest_path = tmp_path / "graphify-out" / "manifest.json"
    Path(manifest_path).write_text(
        json.dumps({
            str(sidecar): {
                "mtime": sidecar.stat().st_mtime,
                "ast_hash": "a" * 32,
                "semantic_hash": "b" * 32,
            }
        }),
        encoding="utf-8",
    )

    nb_path.write_text(
        _minimal_ipynb([
            {
                "cell_type": "code",
                "source": "print(1)",
                "outputs": [{"output_type": "stream", "text": "1\n"}],
                "execution_count": 1,
            },
        ]),
        encoding="utf-8",
    )
    inc = detect_incremental(tmp_path, manifest_path=str(manifest_path))
    assert sidecar.stat().st_mtime_ns == mtime_before
    assert not inc["new_files"]["document"]
    assert str(sidecar) in inc["unchanged_files"]["document"]


def test_external_notebook_conversion_never_lists_ancestors(tmp_path, monkeypatch):
    import os

    root = tmp_path / "project"
    out = root / "graphify-out" / "converted"
    out.mkdir(parents=True)
    source = tmp_path / "shared" / "report.ipynb"
    source.parent.mkdir()
    source.write_text(_minimal_ipynb([{"cell_type": "markdown", "source": "outside"}]))

    def denied(path):
        raise PermissionError("no directory listing")

    cache = {}
    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", denied)
        result = detect_mod.convert_notebook_file(source, out, root=root, peer_cache=cache)
    assert result is not None
    assert result.read_text(encoding="utf-8").strip().endswith("\n\noutside")
    assert not cache
    peers = [tmp_path / name / source.name for name in ("caf\u00e9", "cafe\u0301")]
    assert len({detect_mod._notebook_sidecar_path(p, out, root=root) for p in peers}) == 2


def test_notebook_sidecar_path_stable_across_checkouts_and_stems(tmp_path):
    """#2059: notebook sidecar names come from scan-root-relative paths."""
    def _name(root, rel):
        src = root / rel
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("placeholder", encoding="utf-8")
        return detect_mod._notebook_sidecar_path(
            src, root / "graphify-out" / "converted", root=root
        ).name

    assert _name(tmp_path / "checkout-a", "notebooks/analysis.ipynb") == _name(
        tmp_path / "somewhere-else" / "checkout-b", "notebooks/analysis.ipynb"
    )

    root = tmp_path / "repo"
    name_a = _name(root, "a/analysis.ipynb")
    name_b = _name(root, "b/analysis.ipynb")
    assert name_a != name_b

    # Outside the scan root: absolute fallback is deterministic.
    out_dir = root / "graphify-out" / "converted"
    outside = tmp_path / "elsewhere" / "analysis.ipynb"
    outside.parent.mkdir(parents=True)
    outside.write_text("x", encoding="utf-8")
    import hashlib
    absolute = str(outside.resolve())
    suffix = hashlib.sha256(absolute.encode()).hexdigest()[:8]
    assert detect_mod._notebook_sidecar_path(
        outside, out_dir, root=root
    ) == out_dir / f"analysis_{suffix}.md"

    # No explicit root -> out_dir.parent.parent fallback matches explicit root.
    checkout = tmp_path / "checkout-a"
    src = checkout / "notebooks" / "analysis.ipynb"
    converted = checkout / "graphify-out" / "converted"
    explicit = detect_mod._notebook_sidecar_path(src, converted, root=checkout)
    fallback = detect_mod._notebook_sidecar_path(src, converted)
    assert explicit.name == fallback.name


def test_convert_office_file_sidecar_name_stable_across_checkouts(tmp_path, monkeypatch):
    """#2059: the sidecar name must depend on the scan-root-RELATIVE path, not the
    absolute checkout location, so the same tracked file in two clones/worktrees
    produces the same sidecar name (no unbounded duplicates when graphify-out/ is
    committed). Also verifies the no-root fallback matches the explicit form."""
    monkeypatch.setattr(detect_mod, "xlsx_to_markdown", lambda p: "sheet body")

    def _sidecar(root):
        src = root / "docs" / "report.xlsx"
        out_dir = root / "graphify-out" / "converted"
        return detect_mod.convert_office_file(src, out_dir, root=root)

    checkout_a = tmp_path / "checkout-a"
    checkout_b = tmp_path / "somewhere-else" / "checkout-b"
    (checkout_a / "docs").mkdir(parents=True)
    (checkout_b / "docs").mkdir(parents=True)
    out_a = _sidecar(checkout_a)
    out_b = _sidecar(checkout_b)
    assert out_a is not None and out_b is not None
    assert out_a.name == out_b.name, "sidecar name must be stable across checkouts (#2059)"
    assert out_a.parent != out_b.parent  # sanity: genuinely different locations

    # No explicit root -> the out_dir.parent.parent fallback yields the same name.
    fallback = detect_mod.convert_office_file(
        checkout_a / "docs" / "report.xlsx", checkout_a / "graphify-out" / "converted"
    )
    assert fallback is not None and fallback.name == out_a.name


def test_convert_office_file_hash_disambiguates_same_stem(tmp_path, monkeypatch):
    """Two same-stem Office files in different subdirs must still get distinct
    sidecar names — the relative-path hash preserves the disambiguation purpose."""
    monkeypatch.setattr(detect_mod, "xlsx_to_markdown", lambda p: "body")
    root = tmp_path / "repo"
    (root / "a").mkdir(parents=True)
    (root / "b").mkdir(parents=True)
    out_dir = root / "graphify-out" / "converted"
    out_a = detect_mod.convert_office_file(root / "a" / "report.xlsx", out_dir, root=root)
    out_b = detect_mod.convert_office_file(root / "b" / "report.xlsx", out_dir, root=root)
    assert out_a is not None and out_b is not None
    assert out_a.name != out_b.name, "same-stem files in different dirs must differ (#2059)"


def test_convert_office_file_outside_root_falls_back(tmp_path, monkeypatch):
    """A source outside the scan root (--include, custom layouts) falls back to the
    absolute-path hash without raising, and stays deterministic."""
    monkeypatch.setattr(detect_mod, "docx_to_markdown", lambda p: "body")
    root = tmp_path / "repo"
    (root / "graphify-out" / "converted").mkdir(parents=True)
    outside = tmp_path / "elsewhere" / "doc.docx"
    out_dir = root / "graphify-out" / "converted"
    out1 = detect_mod.convert_office_file(outside, out_dir, root=root)
    out2 = detect_mod.convert_office_file(outside, out_dir, root=root)
    assert out1 is not None and out1.name == out2.name


def test_detect_office_conversion_respects_cache_root(tmp_path, monkeypatch):
    """#2787: detect() with cache_root must write converted sidecars under
    cache_root/GRAPHIFY_OUT/converted, leaving the scanned corpus untouched, while
    keeping the sidecar filename hash anchored to the scan root."""
    monkeypatch.setattr(detect_mod, "docx_to_markdown", lambda p: "# Spec\nConverted specification text.")

    corpus = tmp_path / "corpus"
    corpus.mkdir(parents=True)
    cache_out = tmp_path / "cache_out"
    cache_out.mkdir(parents=True)

    doc_path = corpus / "spec.docx"
    doc_path.write_bytes(b"placeholder")

    result = detect(corpus, cache_root=cache_out)

    # 1. Scanned corpus tree must not be mutated
    assert not (corpus / detect_mod.GRAPHIFY_OUT).exists(), (
        "detect() must not write graphify-out into the scanned corpus tree when cache_root is provided (#2787)"
    )

    # 2. Converted sidecar must exist under cache_root
    converted_dir = cache_out / detect_mod.GRAPHIFY_OUT / "converted"
    assert converted_dir.is_dir(), "converted directory must be created under cache_root"

    # 3. Detection result must point to the redirected sidecar
    doc_files = result["files"]["document"]
    assert len(doc_files) == 1
    sidecar_path = Path(doc_files[0])
    assert sidecar_path.is_file()
    assert sidecar_path.parent.resolve() == converted_dir.resolve()

    # 4. Content must match expected conversion
    content = sidecar_path.read_text(encoding="utf-8")
    assert "<!-- converted from spec.docx -->" in content
    assert "# Spec" in content

    # 5. Sidecar filename must remain anchored to the corpus scan root
    import hashlib
    expected_hash = hashlib.sha256(unicodedata.normalize("NFC", "spec.docx").encode()).hexdigest()[:8]
    assert sidecar_path.name == f"spec_{expected_hash}.md"


def test_detect_incremental_respects_cache_root(tmp_path, monkeypatch):
    """#3847: detect_incremental had no cache_root parameter at all, unlike
    detect(), so an incremental extract run with a --out destination outside
    the scan root fell back to anchoring the word-count stat index at the
    scan root itself — leaking graphify-out/cache/stat-index.json into the
    corpus even though a fresh (non-incremental) run to the same destination
    stays clean."""
    from graphify import cache as cache_mod

    monkeypatch.setattr(cache_mod, "_stat_index", {})
    monkeypatch.setattr(cache_mod, "_stat_index_root", None)

    corpus = tmp_path / "corpus"
    corpus.mkdir()
    cache_out = tmp_path / "cache_out"
    cache_out.mkdir()

    doc = corpus / "notes.md"
    doc.write_text("Some notes content here.")

    manifest_path = str(cache_out / "manifest.json")
    save_manifest({}, manifest_path, root=corpus)

    detect_incremental(corpus, manifest_path=manifest_path, cache_root=cache_out)
    cache_mod._flush_stat_index()

    assert not (corpus / detect_mod.GRAPHIFY_OUT).exists(), (
        "detect_incremental() must not write graphify-out into the scanned "
        "corpus tree when cache_root is provided (#3847)"
    )
    assert (cache_out / detect_mod.GRAPHIFY_OUT / "cache" / "stat-index.json").is_file(), (
        "the word-count stat index must land under cache_root instead"
    )


def test_detect_keeps_env_source_dirs(tmp_path):
    """#2058: a real source directory named env/ or *_env/ with no virtualenv
    markers must be indexed, not silently pruned as a false-positive venv."""
    src_env = tmp_path / "src_env"
    (src_env / "env").mkdir(parents=True)
    (src_env / "env" / "ctrl_mem_env.py").write_text("def build_env():\n    return 1\n")
    (src_env / "other_dir").mkdir()
    (src_env / "other_dir" / "also_real.py").write_text("def x():\n    return 2\n")

    all_files = [f for files in detect(tmp_path)["files"].values() for f in files]
    assert any("ctrl_mem_env.py" in f for f in all_files), "env/ source dir wrongly pruned (#2058)"
    assert any("also_real.py" in f for f in all_files), "*_env/ subtree wrongly pruned (#2058)"

    # Nested env/ under a scan root that IS the *_env dir (issue's exact-match case).
    nested = [f for files in detect(src_env)["files"].values() for f in files]
    assert any("ctrl_mem_env.py" in f for f in nested), "nested env/ pruned when scanned directly (#2058)"


def test_detect_still_prunes_real_env_venv(tmp_path):
    """#2058: an env/ dir that IS a real virtualenv (has markers) is still pruned,
    and the pruned dir is recorded in the traceable pruned_noise_dirs bucket."""
    venv = tmp_path / "env"
    (venv / "lib").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\n")
    (venv / "lib" / "sixish.py").write_text("x = 1\n")
    (tmp_path / "main.py").write_text("def main():\n    return 1\n")

    result = detect(tmp_path)
    all_files = [f for files in result["files"].values() for f in files]
    assert not any("sixish.py" in f for f in all_files), "real venv env/ must still be pruned"
    assert any("main.py" in f for f in all_files)
    assert any(f"{os.sep}env{os.sep}" in d for d in result["pruned_noise_dirs"]), (
        "pruned venv must be traceable in pruned_noise_dirs (#2058)"
    )


def test_detect_prunes_venv_names_without_markers(tmp_path):
    """#2058 must not loosen the unambiguous names: venv/.venv/*_venv are still
    pruned by name alone (no markers needed)."""
    for name in ("venv", ".venv", "my_venv"):
        d = tmp_path / name
        d.mkdir()
        (d / "mod.py").write_text("y = 1\n")
    (tmp_path / "app.py").write_text("def a():\n    return 1\n")
    all_files = [f for files in detect(tmp_path)["files"].values() for f in files]
    assert any("app.py" in f for f in all_files)
    for name in ("venv", ".venv", "my_venv"):
        assert not any(f"{os.sep}{name}{os.sep}" in f for f in all_files), f"{name} must stay pruned"


@pytest.mark.parametrize(
    ("configured_out", "absolute", "symlink_target"),
    [
        pytest.param("graphify-out/nlp", False, None, id="default-parent"),
        pytest.param("artifacts/nlp", False, None, id="custom-parent"),
        pytest.param("artifacts/nlp", True, None, id="absolute"),
        pytest.param(
            "aliases/output-link",
            False,
            "artifacts/nlp",
            id="in-root-symlink",
        ),
    ],
)
def test_nested_graphify_out_prunes_only_configured_path(
    tmp_path, configured_out, absolute, symlink_target
):
    """#2273: a nested output basename must not prune same-named source dirs."""
    import json
    import subprocess
    import sys

    if absolute:
        configured_out = str(tmp_path / configured_out)

    source = tmp_path / "src" / "revil" / "nexus" / "nlp" / "core.py"
    source.parent.mkdir(parents=True)
    source.write_text("def tokenize(text):\n    return text.split()\n")

    output_dir = (
        tmp_path / symlink_target
        if symlink_target is not None
        else tmp_path / configured_out
    )
    if symlink_target is not None:
        output_dir.mkdir(parents=True)
        configured_out_link = tmp_path / configured_out
        configured_out_link.parent.mkdir(parents=True)
        try:
            configured_out_link.symlink_to(output_dir, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("filesystem does not support symlinks")

    generated = output_dir / "generated.py"
    generated.parent.mkdir(parents=True, exist_ok=True)
    generated.write_text("SHOULD_NOT_BE_INDEXED = True\n")

    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import json, sys\n"
                "from pathlib import Path\n"
                "from graphify.detect import detect\n"
                "result = detect(Path(sys.argv[1]))\n"
                "print(json.dumps(result['files']['code']))\n"
            ),
            str(tmp_path),
        ],
        cwd=Path(__file__).parents[1],
        env={**os.environ, "GRAPHIFY_OUT": configured_out},
        check=True,
        capture_output=True,
        text=True,
    )
    detected = {Path(p).resolve() for p in json.loads(probe.stdout)}

    assert source.resolve() in detected
    assert generated.resolve() not in detected


def test_detect_records_unclassified_extensionless_files(tmp_path):
    # #1692: extensionless, non-shebang project files (Dockerfile, Makefile, ...)
    # were considered but left no trace. detect() now lists them under
    # "unclassified" so they can be surfaced instead of silently vanishing.
    (tmp_path / "app.py").write_text("def f():\n    return 1\n")
    (tmp_path / "Dockerfile").write_text("FROM python:3.12\nRUN pip install x\n")
    (tmp_path / "Makefile").write_text("build:\n\techo hi\n")
    (tmp_path / "LICENSE").write_text("MIT License\n")
    res = detect(tmp_path)
    unclassified = sorted(Path(p).name for p in res.get("unclassified", []))
    assert unclassified == ["Dockerfile", "LICENSE", "Makefile"]
    # real code is still classified, not swept into unclassified
    assert any("app.py" in f for f in res["files"].get("code", []))


def test_detect_unclassified_empty_when_all_supported(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    (tmp_path / "README.md").write_text("# hi\n")
    res = detect(tmp_path)
    assert res.get("unclassified", []) == []


def test_unclassified_warning_fires_when_most_of_the_corpus_has_no_extractor(tmp_path):
    # #2942: a repo whose business logic lives in a language graphify cannot
    # parse (here: generic .xml) produces a graph that looks complete but
    # represents only part of the codebase. Past the absolute-count floor
    # and the fraction threshold, detect() must say so plainly, not just
    # report a bare count that reads as routine lockfile/binary noise.
    for i in range(30):
        (tmp_path / f"doc{i}.xml").write_text("<root/>\n")
    for i in range(10):
        (tmp_path / f"code{i}.py").write_text("x = 1\n")
    res = detect(tmp_path)
    assert len(res["unclassified"]) == 30
    warning = res.get("unclassified_warning")
    assert warning is not None
    assert "30 of 40" in warning
    assert "75%" in warning


def test_unclassified_warning_silent_under_the_absolute_floor(tmp_path):
    # Two stray unsupported files out of many is routine, not a structural
    # gap -- the loud warning must not fire just because SOME fraction of a
    # tiny handful of unclassified files happens to be large.
    (tmp_path / "odd1.xml").write_text("<root/>\n")
    (tmp_path / "odd2.xml").write_text("<root/>\n")
    for i in range(20):
        (tmp_path / f"code{i}.py").write_text("x = 1\n")
    res = detect(tmp_path)
    assert len(res["unclassified"]) == 2
    assert res.get("unclassified_warning") is None


def test_unclassified_warning_silent_under_the_fraction_threshold(tmp_path):
    # Past the absolute floor but still a small share of a large, mostly
    # supported corpus -- still routine, must stay silent.
    for i in range(25):
        (tmp_path / f"odd{i}.xml").write_text("<root/>\n")
    for i in range(400):
        (tmp_path / f"code{i}.py").write_text("x = 1\n")
    res = detect(tmp_path)
    assert len(res["unclassified"]) == 25
    assert res.get("unclassified_warning") is None


def test_graphifyinclude_is_inert_and_not_unclassified(tmp_path, capsys):
    """#2112: .graphifyinclude support was removed (dead since #873).

    A leftover .graphifyinclude must not error, must not surface in the
    unclassified list, and must not change which real files are indexed.
    detect() prints a one-time stderr note so the removal is not silent.
    """
    (tmp_path / "main.py").write_text("x = 1\n")

    baseline = detect(tmp_path)
    capsys.readouterr()  # discard any baseline output

    (tmp_path / ".graphifyinclude").write_text(".github/\ndocs/**\n")
    result = detect(tmp_path)

    # not surfaced as an unclassified scan input
    assert not any(".graphifyinclude" in p for p in result["unclassified"])
    # real files are indexed exactly as before; the file changes nothing
    assert result["files"] == baseline["files"]
    assert any("main.py" in f for f in result["files"]["code"])
    # one-time stderr note, matching the [graphify] warning convention
    err = capsys.readouterr().err
    assert err.count("[graphify] WARNING: .graphifyinclude is no longer supported") == 1


def test_detect_reports_walk_errors_key():
    """detect() always surfaces a walk_errors list so callers can tell whether
    enumeration was complete."""
    import tempfile
    d = Path(tempfile.mkdtemp())
    (d / "a.py").write_text("def f(): pass\n")
    res = detect(d)
    assert "walk_errors" in res
    assert res["walk_errors"] == []


@pytest.mark.skipif(
    not hasattr(os, "geteuid"),
    reason="POSIX-only: needs geteuid() and chmod 000 to actually block scandir",
)
def test_detect_surfaces_unreadable_dir_instead_of_silent_skip(tmp_path, capsys):
    """os.walk silently skips a subtree whose scandir raises (permissions, or a
    dir deleted mid-walk); that under-enumeration used to be invisible and could
    yield a silently partial graph. detect() now records it in walk_errors and
    warns, while still enumerating the rest of the tree.

    Guarded on the capability, not the platform: `os.geteuid` is Unix-only, so on
    Windows the root check below raises AttributeError before the test can decide
    anything. Shimming geteuid would not help — Windows ignores POSIX mode bits,
    so `chmod 000` leaves the directory readable and the test fails on its real
    assertion instead. Both reasons say the same thing: this test cannot run here
    (#2643).
    """
    if os.geteuid() == 0:
        pytest.skip("running as root: chmod 000 does not block scandir")
    (tmp_path / "a.py").write_text("def f(): pass\n")
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "b.py").write_text("def g(): pass\n")
    os.chmod(locked, 0o000)
    try:
        res = detect(tmp_path)
    finally:
        os.chmod(locked, 0o755)  # restore for cleanup
    code = res["files"]["code"]
    assert any(f.endswith("a.py") for f in code)  # rest of tree still enumerated
    assert len(res["walk_errors"]) >= 1
    assert "could not scan" in capsys.readouterr().err


def test_nested_gitignore_star_does_not_ignore_outside_its_dir(tmp_path):
    """A nested .gitignore containing a bare `*` (auto-written by e.g. the
    hypothesis library into .hypothesis/) must ignore ONLY that directory's
    contents — matching it against root-relative paths ignored the entire
    corpus (detect() returned 0 files on a real repo). Regression for #1873."""
    (tmp_path / "README.md").write_text("# hello")
    (tmp_path / "main.py").write_text("x = 1")
    hyp = tmp_path / ".hypothesis"
    hyp.mkdir()
    (hyp / ".gitignore").write_text("*\n")
    (hyp / "cached.py").write_text("y = 2")

    result = detect(tmp_path)

    assert result["total_files"] == 2  # README.md + main.py survive; .hypothesis/* ignored


def test_nested_gitignore_patterns_still_apply_inside_their_dir(tmp_path):
    """Counterpart guard: the anchor-scoped fix must not stop nested ignore
    files from working WITHIN their own subtree."""
    (tmp_path / "main.py").write_text("x = 1")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / ".gitignore").write_text("*.log\n")
    (sub / "keep.py").write_text("y = 2")
    (sub / "noise.log").write_text("z")

    result = detect(tmp_path)

    assert result["total_files"] == 2  # main.py + sub/keep.py; sub/noise.log ignored


def test_nested_gitignore_does_not_govern_sibling_project(tmp_path):
    """A nested .gitignore ('data/') in one project must not drop a sibling
    project's data/ files, and the drop must be recorded in the `ignored`
    diagnostic field rather than silently vanishing (#1922)."""
    (tmp_path / "run.py").write_text("x = 1")
    pa = tmp_path / "project_a" / "data"
    pa.mkdir(parents=True)
    (pa / "loader.py").write_text("def load(): pass")
    pb = tmp_path / "project_b"
    (pb / "data").mkdir(parents=True)
    (pb / ".gitignore").write_text("data/\n")
    (pb / "data" / "dump.csv").write_text("a,b\n1,2\n")

    result = detect(tmp_path)

    all_paths = [f for v in result["files"].values() for f in v]
    assert any(
        f.endswith(os.path.join("project_a", "data", "loader.py")) for f in all_paths
    ), "sibling project_a/data/loader.py must survive project_b's nested ignore"
    assert not any(f.endswith("dump.csv") for f in all_paths)
    # The legitimately-ignored subtree is recorded, not silently dropped.
    assert any(
        e.rstrip(os.sep).endswith(os.path.join("project_b", "data"))
        for e in result["ignored"]
    ), f"ignored subtree should be recorded in detect()['ignored']: {result['ignored']}"


# ---------------------------------------------------------------------------
# #1908: manifest must not retain scan-excluded files as permanent
# "deleted" entries. Full-scan saves prune excluded-but-alive rows; subset
# saves keep preserving untouched rows (#917); out-of-root rows never prune.
# ---------------------------------------------------------------------------

def test_save_manifest_full_scan_prunes_excluded_but_alive_row(tmp_path):
    """A row for a file that still exists on disk but left the scan corpus
    (newly excluded) is dropped when the caller passes the full corpus."""
    import json
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text("x = 1\n")
    b.write_text("y = 2\n")
    manifest_path = str(tmp_path / "graphify-out" / "manifest.json")

    save_manifest({"code": [str(a), str(b)]}, manifest_path, root=tmp_path)
    raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    assert set(raw) == {"a.py", "b.py"}

    # Second full scan no longer covers b.py (excluded), yet b.py is alive.
    save_manifest(
        {"code": [str(a)]}, manifest_path, root=tmp_path,
        scan_corpus={str(a)},
    )
    raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    assert set(raw) == {"a.py"}, (
        f"excluded-but-alive row must be pruned on a full-scan save, got {set(raw)}"
    )


def test_save_manifest_full_scan_still_prunes_missing_file(tmp_path):
    """Genuine deletions keep being pruned when scan_corpus is passed."""
    import json
    a = tmp_path / "a.py"
    gone = tmp_path / "gone.py"
    a.write_text("x = 1\n")
    gone.write_text("y = 2\n")
    manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
    save_manifest({"code": [str(a), str(gone)]}, manifest_path, root=tmp_path)

    gone.unlink()
    save_manifest(
        {"code": [str(a)]}, manifest_path, root=tmp_path,
        scan_corpus={str(a)},
    )
    raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    assert set(raw) == {"a.py"}


def test_save_manifest_subset_save_preserves_untouched_rows(tmp_path):
    """Without scan_corpus (changed_paths hooks, skill runbooks, #917) a
    subset save must keep seeding rows for files it wasn't given."""
    import json
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text("x = 1\n")
    b.write_text("y = 2\n")
    manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
    save_manifest({"code": [str(a), str(b)]}, manifest_path, root=tmp_path)

    # Incremental hook re-stamps only a.py; b.py's row must survive.
    save_manifest({"code": [str(a)]}, manifest_path, root=tmp_path)
    raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    assert set(raw) == {"a.py", "b.py"}, (
        f"subset saves must preserve untouched rows (#917), got {set(raw)}"
    )


def test_save_manifest_full_scan_keeps_out_of_root_rows(tmp_path):
    """Out-of-root entries (--include sources, symlinked corpora) are never
    walked by detect, so their absence from the corpus is not exclusion
    evidence — a full-scan save must keep them."""
    import json
    a = tmp_path / "a.py"
    a.write_text("x = 1\n")
    outside = tmp_path.parent / f"{tmp_path.name}-extern.py"
    outside.write_text("z = 3\n")
    try:
        manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
        save_manifest(
            {"code": [str(a), str(outside)]}, manifest_path, root=tmp_path
        )
        save_manifest(
            {"code": [str(a)]}, manifest_path, root=tmp_path,
            scan_corpus={str(a)},
        )
        raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        assert "a.py" in raw
        assert str(outside.resolve()) in raw, (
            f"out-of-root rows must never be pruned to the scan, got {set(raw)}"
        )
    finally:
        outside.unlink(missing_ok=True)


def _write_checkout_files(checkout: Path) -> list[Path]:
    """Three files under one checkout: a.py, b.py, and src/c.py (#3581)."""
    files = [checkout / "a.py", checkout / "b.py", checkout / "src" / "c.py"]
    (checkout / "src").mkdir(parents=True)
    files[0].write_text("a = 1\n", encoding="utf-8")
    files[1].write_text("b = 2\n", encoding="utf-8")
    files[2].write_text("c = 3\n", encoding="utf-8")
    return files


def _save_checkout_manifest(checkout: Path, files: list[Path], *, root, scan_corpus):
    manifest_path = str(checkout / "graphify-out" / "manifest.json")
    save_manifest(
        {"code": [str(p) for p in files]},
        manifest_path,
        kind="both",
        root=root,
        scan_corpus=scan_corpus,
    )
    return manifest_path


def test_save_manifest_reclone_drops_other_checkout_when_scan_corpus_is_set(tmp_path):
    """A copied graphify-out must not keep the old checkout's absolute keys
    when the new save passes the full scan corpus (#3581)."""
    import json
    import shutil
    checkout_a = tmp_path / "checkout-a"
    checkout_b = tmp_path / "checkout-b"
    files_a = _write_checkout_files(checkout_a)
    _save_checkout_manifest(checkout_a, files_a, root=None, scan_corpus=None)
    shutil.copytree(checkout_a, checkout_b)
    files_b = [
        checkout_b / "a.py", checkout_b / "b.py", checkout_b / "src" / "c.py",
    ]
    manifest_b = _save_checkout_manifest(
        checkout_b, files_b, root=checkout_b,
        scan_corpus={str(p) for p in files_b},
    )
    raw = json.loads(Path(manifest_b).read_text(encoding="utf-8"))
    assert set(raw) == {"a.py", "b.py", "src/c.py"}
    assert not any(k.startswith(str(checkout_a)) for k in raw)


def test_save_manifest_subset_save_keeps_other_checkout_absolute_keys(tmp_path):
    """Omitting scan_corpus is a subset save (#917). It must keep absolute
    keys that point at the other checkout."""
    import json
    import shutil
    checkout_a = tmp_path / "checkout-a"
    checkout_b = tmp_path / "checkout-b"
    files_a = _write_checkout_files(checkout_a)
    _save_checkout_manifest(checkout_a, files_a, root=None, scan_corpus=None)
    shutil.copytree(checkout_a, checkout_b)
    files_b = [
        checkout_b / "a.py", checkout_b / "b.py", checkout_b / "src" / "c.py",
    ]
    manifest_b = _save_checkout_manifest(
        checkout_b, files_b, root=checkout_b, scan_corpus=None,
    )
    raw = json.loads(Path(manifest_b).read_text(encoding="utf-8"))
    assert {"a.py", "b.py", "src/c.py"} <= set(raw)
    old = [k for k in raw if k.startswith(str(checkout_a))]
    assert len(old) == 3, f"a subset save must keep the other checkout, got {set(raw)}"


def test_save_manifest_subset_save_keeps_includes_that_share_basenames(tmp_path):
    """A subset save must keep two include rows whose file names match the
    files it restamps."""
    import json
    import shutil
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text("x = 1\n", encoding="utf-8")
    b.write_text("y = 2\n", encoding="utf-8")
    outside_dir = tmp_path.parent / f"{tmp_path.name}-includes"
    outside_dir.mkdir()
    outside_a = outside_dir / "a.py"
    outside_b = outside_dir / "b.py"
    outside_a.write_text("z = 3\n", encoding="utf-8")
    outside_b.write_text("w = 4\n", encoding="utf-8")
    try:
        manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
        save_manifest(
            {"code": [str(a), str(b), str(outside_a), str(outside_b)]},
            manifest_path, root=tmp_path,
        )
        save_manifest(
            {"code": [str(a), str(b)]}, manifest_path, root=tmp_path,
        )
        raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        assert {"a.py", "b.py"} <= set(raw)
        assert str(outside_a.resolve()) in raw, set(raw)
        assert str(outside_b.resolve()) in raw, set(raw)
    finally:
        shutil.rmtree(outside_dir, ignore_errors=True)


def test_save_manifest_move_has_no_absolute_key_when_scan_corpus_is_set(tmp_path):
    """Deleting the old checkout before the save already yields relative keys
    when scan_corpus is set (#3581)."""
    import json
    import shutil
    checkout_a = tmp_path / "checkout-a"
    checkout_b = tmp_path / "checkout-b"
    files_a = _write_checkout_files(checkout_a)
    _save_checkout_manifest(checkout_a, files_a, root=None, scan_corpus=None)
    shutil.copytree(checkout_a, checkout_b)
    shutil.rmtree(checkout_a)
    files_b = [
        checkout_b / "a.py", checkout_b / "b.py", checkout_b / "src" / "c.py",
    ]
    manifest_b = _save_checkout_manifest(
        checkout_b, files_b, root=checkout_b,
        scan_corpus={str(p) for p in files_b},
    )
    raw = json.loads(Path(manifest_b).read_text(encoding="utf-8"))
    assert set(raw) == {"a.py", "b.py", "src/c.py"}
    assert not any(k.startswith(str(checkout_a)) for k in raw)


def test_save_manifest_move_has_no_absolute_key_when_scan_corpus_is_unset(tmp_path):
    """Deleting the old checkout before the save already yields relative keys
    when scan_corpus is omitted (#3581)."""
    import json
    import shutil
    checkout_a = tmp_path / "checkout-a"
    checkout_b = tmp_path / "checkout-b"
    files_a = _write_checkout_files(checkout_a)
    _save_checkout_manifest(checkout_a, files_a, root=None, scan_corpus=None)
    shutil.copytree(checkout_a, checkout_b)
    shutil.rmtree(checkout_a)
    files_b = [
        checkout_b / "a.py", checkout_b / "b.py", checkout_b / "src" / "c.py",
    ]
    manifest_b = _save_checkout_manifest(
        checkout_b, files_b, root=checkout_b, scan_corpus=None,
    )
    raw = json.loads(Path(manifest_b).read_text(encoding="utf-8"))
    assert set(raw) == {"a.py", "b.py", "src/c.py"}
    assert not any(k.startswith(str(checkout_a)) for k in raw)


def test_save_manifest_drops_other_checkout_keys_mixed_with_relative_keys(tmp_path):
    """A manifest that already holds the new relative keys plus the old
    absolute keys drops the old checkout on the next save (#3581)."""
    import json
    import shutil
    checkout_a = tmp_path / "checkout-a"
    checkout_b = tmp_path / "checkout-b"
    files_a = _write_checkout_files(checkout_a)
    manifest_a = _save_checkout_manifest(checkout_a, files_a, root=None, scan_corpus=None)
    shutil.copytree(checkout_a, checkout_b)
    files_b = [
        checkout_b / "a.py", checkout_b / "b.py", checkout_b / "src" / "c.py",
    ]
    manifest_b = _save_checkout_manifest(
        checkout_b, files_b, root=checkout_b,
        scan_corpus={str(p) for p in files_b},
    )
    mixed = json.loads(Path(manifest_b).read_text(encoding="utf-8"))
    stale = json.loads(Path(manifest_a).read_text(encoding="utf-8"))
    mixed.update(stale)
    Path(manifest_b).write_text(json.dumps(mixed), encoding="utf-8")
    manifest_b = _save_checkout_manifest(
        checkout_b, files_b, root=checkout_b,
        scan_corpus={str(p) for p in files_b},
    )
    raw = json.loads(Path(manifest_b).read_text(encoding="utf-8"))
    assert set(raw) == {"a.py", "b.py", "src/c.py"}
    assert not any(k.startswith(str(checkout_a)) for k in raw)


def test_save_manifest_keeps_one_include_that_shares_a_basename(tmp_path):
    """One include row stays even when its file name matches a project file."""
    import json
    import shutil
    a = tmp_path / "a.py"
    a.write_text("x = 1\n", encoding="utf-8")
    outside_dir = tmp_path.parent / f"{tmp_path.name}-include-a"
    outside_dir.mkdir()
    outside = outside_dir / "a.py"
    outside.write_text("z = 3\n", encoding="utf-8")
    try:
        manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
        save_manifest(
            {"code": [str(a), str(outside)]}, manifest_path, root=tmp_path,
        )
        save_manifest(
            {"code": [str(a)]}, manifest_path, root=tmp_path,
            scan_corpus={str(a)},
        )
        raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        assert "a.py" in raw
        assert str(outside.resolve()) in raw, (
            f"a single include row must stay, got {set(raw)}"
        )
    finally:
        shutil.rmtree(outside_dir, ignore_errors=True)


def test_save_manifest_keeps_includes_whose_paths_are_not_this_tree(tmp_path):
    """Two include rows stay when their suffixes are not relative keys this save writes."""
    import json
    import shutil
    a = tmp_path / "a.py"
    a.write_text("x = 1\n", encoding="utf-8")
    outside_dir = tmp_path.parent / f"{tmp_path.name}-includes"
    outside_dir.mkdir()
    notes = outside_dir / "notes.md"
    extra = outside_dir / "extra.md"
    notes.write_text("notes\n", encoding="utf-8")
    extra.write_text("extra\n", encoding="utf-8")
    try:
        manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
        save_manifest(
            {"code": [str(a), str(notes), str(extra)]},
            manifest_path, root=tmp_path,
        )
        save_manifest(
            {"code": [str(a)]}, manifest_path, root=tmp_path,
            scan_corpus={str(a)},
        )
        raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        assert "a.py" in raw
        assert str(notes.resolve()) in raw
        assert str(extra.resolve()) in raw
    finally:
        shutil.rmtree(outside_dir, ignore_errors=True)


def test_detect_incremental_reports_excluded_not_deleted(tmp_path):
    """A previously-indexed file that becomes excluded (still on disk) must
    land in excluded_files, not deleted_files (#1908)."""
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text("x = 1\n")
    b.write_text("y = 2\n")
    manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
    full = detect(tmp_path)
    save_manifest(full["files"], manifest_path, root=tmp_path)

    inc = detect_incremental(
        tmp_path, manifest_path, extra_excludes=["b.py"]
    )
    assert inc["deleted_files"] == [], (
        f"excluded-but-alive file misreported as deleted: {inc['deleted_files']}"
    )
    assert [Path(f).name for f in inc["excluded_files"]] == ["b.py"]


def test_detect_incremental_still_reports_real_deletions(tmp_path):
    """Counterpart: a manifest row whose file is gone from disk stays in
    deleted_files."""
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text("x = 1\n")
    b.write_text("y = 2\n")
    manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
    full = detect(tmp_path)
    save_manifest(full["files"], manifest_path, root=tmp_path)

    b.unlink()
    inc = detect_incremental(tmp_path, manifest_path)
    assert [Path(f).name for f in inc["deleted_files"]] == ["b.py"]
    assert inc["excluded_files"] == []


def test_detect_incremental_exclusion_stable_across_runs(tmp_path):
    """After a full-scan save prunes the excluded row, later incremental runs
    report the file neither as deleted nor as excluded — the exclusion has
    fully settled instead of resurfacing forever."""
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text("x = 1\n")
    b.write_text("y = 2\n")
    manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
    full = detect(tmp_path)
    save_manifest(full["files"], manifest_path, root=tmp_path)

    # Run 1: b.py newly excluded — reported as excluded, then the full-scan
    # save (what extract does at the end of the run) prunes its row.
    inc1 = detect_incremental(tmp_path, manifest_path, extra_excludes=["b.py"])
    assert [Path(f).name for f in inc1["excluded_files"]] == ["b.py"]
    assert inc1["deleted_files"] == []
    corpus = {f for flist in inc1["files"].values() for f in flist}
    save_manifest(inc1["files"], manifest_path, root=tmp_path, scan_corpus=corpus)

    # Run 2 (and beyond): steady state — nothing deleted, nothing excluded.
    inc2 = detect_incremental(tmp_path, manifest_path, extra_excludes=["b.py"])
    assert inc2["deleted_files"] == []
    assert inc2["excluded_files"] == []


# ── #3785: Multi-directory manifest scoping and out-of-root deletion filter ──

def test_detect_incremental_subfolder_ignores_out_of_root_manifest_entries(tmp_path):
    """#3785: detect_incremental() on a subfolder must ignore manifest entries
    belonging to other subdirectories or parent directories, neither reporting
    them as deleted nor as excluded."""
    workspace = tmp_path / "workspace"
    sub_a = workspace / "workflows"
    sub_b = workspace / "experts"
    sub_a.mkdir(parents=True)
    sub_b.mkdir(parents=True)

    wf_file = sub_a / "workflow.py"
    exp_file = sub_b / "expert.py"
    wf_file.write_text("def run(): pass\n", encoding="utf-8")
    exp_file.write_text("def consult(): pass\n", encoding="utf-8")

    manifest_path = str(workspace / "graphify-out" / "manifest.json")

    # Step 1: Workspace root or sibling subfolder is graphed
    full = detect(workspace)
    save_manifest(full["files"], manifest_path=manifest_path, root=workspace)

    # Step 2: Incremental update on subfolder A only
    inc_a = detect_incremental(sub_a, manifest_path=manifest_path)
    assert inc_a["deleted_files"] == [], f"Unexpected false deletions: {inc_a['deleted_files']}"
    assert inc_a["excluded_files"] == [], f"Unexpected false exclusions: {inc_a['excluded_files']}"


def test_detect_incremental_cross_subfolder_shared_manifest(tmp_path):
    """#3785: Sequential runs on distinct subfolders against a shared manifest
    must preserve each other's entries so neither run clobbers the other or
    reports false deletions."""
    workspace = tmp_path / "workspace"
    sub_a = workspace / "workflows"
    sub_b = workspace / "experts"
    sub_a.mkdir(parents=True)
    sub_b.mkdir(parents=True)

    (sub_a / "workflow.py").write_text("def run(): pass\n", encoding="utf-8")
    (sub_b / "expert.py").write_text("def consult(): pass\n", encoding="utf-8")

    manifest_path = str(workspace / "graphify-out" / "manifest.json")

    # Run 1: Graph sub_b
    full_b = detect(sub_b)
    save_manifest(full_b["files"], manifest_path=manifest_path, root=sub_b)

    # Run 2: Incremental update on sub_a
    inc_a = detect_incremental(sub_a, manifest_path=manifest_path)
    assert inc_a["deleted_files"] == []
    assert inc_a["excluded_files"] == []
    save_manifest(inc_a["files"], manifest_path=manifest_path, root=sub_a)

    # Run 3: Incremental update on sub_b must still find its files unchanged
    inc_b2 = detect_incremental(sub_b, manifest_path=manifest_path)
    assert inc_b2["deleted_files"] == []
    assert inc_b2["excluded_files"] == []
    assert inc_b2["new_files"]["code"] == []


# ── #2838: manifest seen timestamps preserved for unchanged entries ──

def test_save_manifest_unchanged_file_preserves_seen(tmp_path):
    """#2838: save_manifest preserves existing seen timestamp for unchanged entries."""
    import json
    a = tmp_path / "a.py"
    a.write_text("x = 1\n", encoding="utf-8")
    manifest_path = str(tmp_path / "graphify-out" / "manifest.json")

    save_manifest({"code": [str(a)]}, manifest_path, root=tmp_path)
    raw1 = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    seen_1 = raw1["a.py"]["seen"]
    assert isinstance(seen_1, (int, float))

    # Second save on unchanged file must keep identical seen value
    save_manifest({"code": [str(a)]}, manifest_path, root=tmp_path)
    raw2 = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    assert raw2["a.py"]["seen"] == seen_1
    assert raw2["a.py"]["ast_hash"] == raw1["a.py"]["ast_hash"]
    assert raw2["a.py"]["mtime"] == raw1["a.py"]["mtime"]


def test_save_manifest_changed_file_updates_seen(tmp_path):
    """#2838: save_manifest assigns a new seen timestamp when file content changes."""
    import json
    import time
    a = tmp_path / "a.py"
    a.write_text("x = 1\n", encoding="utf-8")
    manifest_path = str(tmp_path / "graphify-out" / "manifest.json")

    save_manifest({"code": [str(a)]}, manifest_path, root=tmp_path)
    raw1 = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    seen_1 = raw1["a.py"]["seen"]

    # Modify file content (new hash)
    time.sleep(0.01)
    a.write_text("x = 2\n", encoding="utf-8")
    save_manifest({"code": [str(a)]}, manifest_path, root=tmp_path)
    raw2 = json.loads(Path(manifest_path).read_text(encoding="utf-8"))

    assert raw2["a.py"]["seen"] >= seen_1
    assert raw2["a.py"]["ast_hash"] != raw1["a.py"]["ast_hash"]


def test_save_manifest_noop_skips_disk_write(tmp_path):
    """#2838: save_manifest does not rewrite manifest.json when payload is identical."""
    a = tmp_path / "a.py"
    a.write_text("x = 1\n", encoding="utf-8")
    manifest_path = Path(tmp_path / "graphify-out" / "manifest.json")

    save_manifest({"code": [str(a)]}, str(manifest_path), root=tmp_path)
    mtime_1 = manifest_path.stat().st_mtime_ns
    bytes_1 = manifest_path.read_bytes()

    save_manifest({"code": [str(a)]}, str(manifest_path), root=tmp_path)
    mtime_2 = manifest_path.stat().st_mtime_ns
    bytes_2 = manifest_path.read_bytes()

    assert bytes_1 == bytes_2
    assert mtime_1 == mtime_2


def test_save_manifest_ast_kind_noop_then_change(tmp_path):
    """#2838's literal path: `graphify update` calls save_manifest with kind='ast'.
    A no-op re-run must leave the manifest byte-identical; a real edit must update it."""
    import json
    a = tmp_path / "a.py"
    a.write_text("x = 1\n", encoding="utf-8")
    manifest_path = Path(tmp_path / "graphify-out" / "manifest.json")

    save_manifest({"code": [str(a)]}, str(manifest_path), root=tmp_path, kind="ast")
    bytes_1 = manifest_path.read_bytes()
    seen_1 = json.loads(bytes_1)["a.py"]["seen"]

    save_manifest({"code": [str(a)]}, str(manifest_path), root=tmp_path, kind="ast")  # no-op
    assert manifest_path.read_bytes() == bytes_1, "ast-kind no-op re-run churned the manifest"

    import time as _t; _t.sleep(0.01)
    a.write_text("x = 2\n", encoding="utf-8")
    save_manifest({"code": [str(a)]}, str(manifest_path), root=tmp_path, kind="ast")
    raw2 = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert raw2["a.py"]["ast_hash"] != json.loads(bytes_1)["a.py"]["ast_hash"]
    assert raw2["a.py"]["seen"] >= seen_1


def test_save_manifest_corrupt_existing_manifest_still_writes(tmp_path):
    """The byte-equality skip must never turn an unparseable on-disk manifest into
    a silent no-write — a real update has to persist over corruption."""
    import json
    a = tmp_path / "a.py"
    a.write_text("x = 1\n", encoding="utf-8")
    manifest_path = Path(tmp_path / "graphify-out" / "manifest.json")
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text("{ this is not valid json", encoding="utf-8")

    save_manifest({"code": [str(a)]}, str(manifest_path), root=tmp_path)
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))  # must parse now
    assert "a.py" in raw and isinstance(raw["a.py"]["seen"], (int, float))


# ── #2106: sensitive-filter over-match (prose/source rescued, real secrets kept) ──

@pytest.mark.parametrize("path", [
    "wiki/privacy-tokens.md",          # reporter's own hub node
    "wiki/ai-token-economics.md",
    "wiki/chain-of-hope-tokenomics.md",
    "tokenizer.py",
    "secretary.py",
    "google/oauth2/service_account.py",   # real Google auth source
    "docs/service-account-setup.md",
    "wiki/aws_credentials_rotation_guide.md",
    "token.economics.notes.md",           # multi-dot topic slug
    "password-reset/design.md",
])
def test_sensitive_filter_indexes_topic_prose_and_source(path):
    from graphify.detect import _is_sensitive
    assert not _is_sensitive(Path(path)), f"{path} is a topic doc / real source, must be indexed (#2106)"


@pytest.mark.parametrize("path", [
    ".env", "id_rsa", "credentials.json", "server.pem", "certs/server.key",
    "secrets.md", "passwords.md", "token.md", "token.txt", "api_token.json",
    "service-account.json",                # a downloaded GCP key file
    ".npmrc", ".pypirc", "secring.gpg", ".git-credentials",   # #2106 newly-caught
    "Secrets/creds.json", "SECRETS/db.json", "ID_RSA",        # #2106 case variants
    "secrets/prod.tfvars", "credentials/id_rsa",
])
def test_sensitive_filter_still_excludes_real_secrets(path):
    from graphify.detect import _is_sensitive
    assert _is_sensitive(Path(path)), f"{path} is a real secret, must stay excluded (#2106)"


def test_sensitive_bare_keyword_prose_still_dropped():
    """A prose file whose stem IS exactly a bare keyword still reads as a dump."""
    from graphify.detect import _is_sensitive
    assert _is_sensitive(Path("secrets.md"))
    assert _is_sensitive(Path("token.rst"))
    assert not _is_sensitive(Path("token-lifecycle.md"))  # multi-word slug indexed


@pytest.mark.parametrize("path", [
    "TOKENS.md",
    "tokens.md",
    "tokens.rst",
])
def test_sensitive_bare_plural_tokens_prose_indexed(path):
    """Bare plural "tokens" in a prose file is a design-token reference doc,
    not a credential dump — unlike "token.md" (singular) or "secrets.md"
    (another keyword's bare plural), which still read as dumps (#3527)."""
    from graphify.detect import _is_sensitive
    assert not _is_sensitive(Path(path))


def test_sensitive_bare_plural_tokens_still_flagged_outside_prose():
    """The plural exemption is scoped to prose extensions only — "tokens.txt"
    is still a plausible secret store and stays excluded (#3527)."""
    from graphify.detect import _is_sensitive
    assert _is_sensitive(Path("tokens.txt"))
    assert _is_sensitive(Path("tokens.json"))


@pytest.mark.parametrize("path", [
    "app/lib/theme/shell_tokens.dart",
    "src/design/tokens.ts",
    "src/hard-tokens.ts",
])
def test_sensitive_design_token_source_files_indexed(path):
    """Genuine design-token source files (.dart/.ts) are graphable source and
    exempt from the generic-keyword drop regardless of the bare/plural rules
    above — they were the headline repro in #3527."""
    from graphify.detect import _is_sensitive
    assert not _is_sensitive(Path(path))


# ── #2232 / #2184: committed dotenv templates (.env.example etc.) are graphable ──

@pytest.mark.parametrize("path", [
    ".env.example",
    ".env.sample",
    ".env.template",
    ".env.dist",
    ".ENV.EXAMPLE",              # case-insensitive, real on macOS/Windows
    ".envrc.sample",             # direnv template
    ".env.production.example",   # per-environment template
])
def test_sensitive_filter_indexes_env_templates(path):
    """Placeholder-only committed templates must not be treated as live secrets."""
    assert not _is_sensitive(Path(path)), f"{path} is a committed template, must be indexed (#2184)"


@pytest.mark.parametrize("path", [
    ".env",
    ".env.local",
    ".env.production",
    ".envrc",
    ".env.example.local",   # template suffix not final -> a real local override
    ".env.example.bak",     # backup of a (possibly filled-in) env file
])
def test_sensitive_filter_still_excludes_real_env_files(path):
    """The template carve-out is suffix-anchored; live env files stay excluded."""
    assert _is_sensitive(Path(path)), f"{path} is a live env file, must stay excluded (#2184)"


@pytest.mark.parametrize("path", [
    "secrets/.env.example",
    "deploy/credentials/.env.example",
])
def test_sensitive_env_template_inside_secrets_dir_still_dropped(path):
    """Stage 1 dir guard runs before the Stage 2 template exemption: anything
    under a secrets/credentials dir stays excluded, template suffix or not."""
    assert _is_sensitive(Path(path)), f"{path} is under a secrets dir, must stay excluded (#2184)"


def test_lexical_relative_matches_pathlib_relative_to():
    """The string-space `_lexical_relative` must return exactly what
    `_nfc(str(target.relative_to(anchor)).replace(os.sep, "/"))` would — including
    None where relative_to raises (target not under anchor). Guards the
    reimplemented relative_to against silent drift (#2226)."""
    from pathlib import Path
    from graphify.detect import _lexical_relative, _nfc

    anchors = ["/a/b", "/a", "/a/b/c", "/x", "/"]
    targets = [
        "/a/b/c/d.py", "/a/b", "/a/b/c", "/a/x.py", "/a/b/c/d/e.py",
        "/x/y.py", "/other/z.py", "/a/bb/c.py", "/a/b/c",
    ]
    for r in anchors:
        anchor = Path(r)
        for t in targets:
            target = Path(t)
            try:
                expected = _nfc(str(target.relative_to(anchor)).replace(os.sep, "/"))
            except ValueError:
                expected = None
            assert _lexical_relative(target, target.parts, anchor) == expected, (t, r)


def test_globstar_matcher_leaves_no_reference_cycle():
    """`_match_anchored_ignore_pattern` must not leak a reference cycle per call,
    as the old per-call `@lru_cache` closure did (it referenced itself). With gc
    disabled, a run of the matcher must leave nothing for the collector."""
    import gc
    from graphify.detect import _match_anchored_ignore_pattern

    gc.collect()
    gc.disable()
    try:
        for _ in range(500):
            assert _match_anchored_ignore_pattern("docs/deep/guide.md", "docs/**")
            assert not _match_anchored_ignore_pattern("src/app.py", "docs/**")
            assert _match_anchored_ignore_pattern("a/b/c.py", "a/*/c.py")
        collected = gc.collect()
    finally:
        gc.enable()
    assert collected == 0, f"globstar matcher leaked {collected} cyclic objects per run"


def _home_with_invalid_git(tmp_path, monkeypatch):
    """A HOME holding a .git git would reject, plus a .gitignore, above a project (#4444)."""
    home = tmp_path / "home"
    (home / ".git").mkdir(parents=True)
    (home / ".gitignore").write_text("node_modules\n")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    proj = home / "work" / "proj"
    proj.mkdir(parents=True)
    (proj / ".graphifyignore").write_text("vendor/\n*.generated.py\n")
    (proj / "main.py").write_text("x = 1")
    return home, proj


@pytest.mark.parametrize("contents", [[], ["config"], ["HEAD"], ["HEAD", "objects"]])
def test_invalid_git_dir_is_not_a_vcs_root(tmp_path, monkeypatch, contents):
    """An empty or incomplete .git dir is skipped, so a home .gitignore does not leak in (#4444)."""
    home, proj = _home_with_invalid_git(tmp_path, monkeypatch)
    for name in contents:
        if name == "HEAD":
            (home / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        elif name == "config":
            (home / ".git" / "config").write_text("[core]\n")
        else:
            (home / ".git" / name).mkdir()
    assert detect_mod._find_vcs_root(proj) is None
    assert [p for _, p in _load_graphifyignore(proj)] == ["vendor/", "*.generated.py"]
    assert detect(proj)["graphifyignore_patterns"] == 2


def test_invalid_git_dir_walk_continues_to_valid_parent(tmp_path):
    """Skipping an invalid inner .git keeps walking up to the real repo root (#4444)."""
    _make_git_dir(tmp_path)
    (tmp_path / ".graphifyignore").write_text("vendor/\n")
    sub = tmp_path / "pkg"
    (sub / ".git").mkdir(parents=True)  # stray, invalid
    assert detect_mod._find_vcs_root(sub) == tmp_path.resolve()


def test_valid_git_dir_is_a_vcs_root(tmp_path, monkeypatch):
    home, proj = _home_with_invalid_git(tmp_path, monkeypatch)
    shutil.rmtree(home / ".git")
    _make_git_dir(home)
    assert detect_mod._find_vcs_root(proj) == home.resolve()
    assert "node_modules" in [p for _, p in _load_graphifyignore(proj)]


def test_git_file_with_gitdir_is_a_vcs_root(tmp_path):
    """Linked worktrees and submodules have a .git FILE starting with gitdir:."""
    wt = tmp_path / "wt"
    (wt / "sub").mkdir(parents=True)
    (wt / ".git").write_text("gitdir: /somewhere/.git/worktrees/wt\n")
    assert detect_mod._find_vcs_root(wt / "sub") == wt.resolve()


def test_git_file_without_gitdir_is_skipped(tmp_path, monkeypatch):
    home, proj = _home_with_invalid_git(tmp_path, monkeypatch)
    shutil.rmtree(home / ".git")
    (home / ".git").write_text("not a git file\n")
    assert detect_mod._find_vcs_root(proj) is None
    assert detect(proj)["graphifyignore_patterns"] == 2


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_real_git_repo_and_worktree_are_vcs_roots(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "a.py").write_text("x = 1")
    _git(repo, "add", "a.py")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    _git(repo, "worktree", "add", "-q", str(tmp_path / "wt"))
    (repo / "sub").mkdir()
    assert detect_mod._find_vcs_root(repo / "sub") == repo.resolve()
    assert detect_mod._find_vcs_root(tmp_path / "wt") == (tmp_path / "wt").resolve()


def _git_workspace_with_worktree(tmp_path):
    """ws/ holding a repo and a linked worktree of it as siblings (#4683)."""
    ws = tmp_path / "ws"
    app = ws / "app"
    (app / "src").mkdir(parents=True)
    _git(app, "init", "-q")
    (app / "src" / "a.py").write_text("x = 1\n")
    _git(app, "add", ".")
    _git(app, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    _git(app, "worktree", "add", "-q", str(ws / "app-feature"))
    return ws, app, ws / "app-feature"


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_detect_prunes_sibling_linked_worktree(tmp_path):
    """A linked worktree whose main checkout is also inside the scan root is a
    second copy of the same repo — it is pruned, not indexed (#4683). The
    workspace root has no .git (info/exclude cannot cover this) and the
    worktree dir name is arbitrary (the name-based rules cannot either)."""
    ws, _app, _wt = _git_workspace_with_worktree(tmp_path)
    result = detect(ws)
    all_files = as_posix_list(f for files in result["files"].values() for f in files)
    assert any("app/src/a.py" in f for f in all_files), "main checkout was dropped"
    assert not any("app-feature/" in f for f in all_files), "linked worktree indexed as a second copy"
    assert any("app-feature" in p for p in result["pruned_noise_dirs"])


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_detect_indexes_worktree_as_scan_root(tmp_path):
    """Scanning the linked worktree itself still indexes it (#4683)."""
    _ws, _app, wt = _git_workspace_with_worktree(tmp_path)
    result = detect(wt)
    all_files = as_posix_list(f for files in result["files"].values() for f in files)
    assert any("src/a.py" in f for f in all_files)


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_detect_keeps_worktree_whose_main_is_outside_root(tmp_path):
    """A worktree whose main checkout is outside the scan root is the only
    copy in the corpus — it stays indexed (#4683)."""
    main = tmp_path / "main"
    (main / "src").mkdir(parents=True)
    _git(main, "init", "-q")
    (main / "src" / "a.py").write_text("x = 1\n")
    _git(main, "add", ".")
    _git(main, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    only = tmp_path / "only"
    only.mkdir()
    _git(main, "worktree", "add", "-q", str(only / "wt"))
    result = detect(only)
    all_files = as_posix_list(f for files in result["files"].values() for f in files)
    assert any("src/a.py" in f for f in all_files)


def test_detect_keeps_submodule_gitdir_without_commondir(tmp_path):
    """A submodule's .git file points at <super>/.git/modules/<name>, which
    carries no commondir — it is not a linked worktree and stays indexed
    (#4683)."""
    ws = tmp_path / "ws"
    sub = ws / "vendor" / "sub"
    sub.mkdir(parents=True)
    gitdir = ws / "super" / ".git" / "modules" / "sub"
    gitdir.mkdir(parents=True)
    (sub / ".git").write_text(f"gitdir: {gitdir}\n")
    (sub / "mod.py").write_text("x = 1\n")
    result = detect(ws)
    all_files = as_posix_list(f for files in result["files"].values() for f in files)
    assert any("sub/mod.py" in f for f in all_files)


def test_git_dir_symlink_is_followed(tmp_path):
    real = tmp_path / "real-git"
    _make_git_dir(tmp_path / "x")
    (tmp_path / "x" / ".git").rename(real)
    repo = tmp_path / "repo"
    repo.mkdir()
    try:
        (repo / ".git").symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    assert detect_mod._find_vcs_root(repo) == repo.resolve()


def test_unreadable_git_file_is_skipped(tmp_path, monkeypatch):
    (tmp_path / ".git").write_text("gitdir: x\n")
    real_open = Path.open

    def deny(self, *a, **k):
        if self.name == ".git":
            raise PermissionError("denied")
        return real_open(self, *a, **k)
    monkeypatch.setattr(Path, "open", deny)
    assert detect_mod._is_valid_git_marker(tmp_path / ".git") is False


@pytest.mark.parametrize("target_inside", [True, False])
def test_notebook_refuses_preexisting_sidecar_symlink(tmp_path, target_inside):
    source = tmp_path / "note.ipynb"
    source.write_text(_minimal_ipynb([{"cell_type": "code", "source": "print(1)"}]), encoding="utf-8")
    output = tmp_path / "graphify-out" / "converted"
    output.mkdir(parents=True)
    target = (output if target_inside else tmp_path) / "sentinel.md"
    target.write_text("do not overwrite", encoding="utf-8")
    link = detect_mod._notebook_sidecar_path(source, output, root=tmp_path)
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlink creation unavailable")
    assert detect_mod.convert_notebook_file(source, output, root=tmp_path) is None
    assert target.read_text(encoding="utf-8") == "do not overwrite"


def test_notebook_link_swapped_before_replace_cannot_overwrite_target(tmp_path, monkeypatch):
    source = tmp_path / "note.ipynb"
    source.write_text(_minimal_ipynb([{"cell_type": "code", "source": "print(1)"}]), encoding="utf-8")
    output = tmp_path / "converted"
    target = tmp_path / "sentinel.md"
    target.write_text("do not overwrite", encoding="utf-8")
    real_replace = os.replace
    def swap_link(src, dst):
        try:
            Path(dst).symlink_to(target)
        except OSError:
            pytest.skip("symlink creation unavailable")
        real_replace(src, dst)
    monkeypatch.setattr(os, "replace", swap_link)
    result = detect_mod.convert_notebook_file(source, output, root=tmp_path)
    assert result is not None, "sidecar replacement did not complete"
    assert target.read_text(encoding="utf-8") == "do not overwrite"
    assert not result.is_symlink()
    assert "print(1)" in result.read_text(encoding="utf-8")
    assert not list(output.glob(".notebook-*.tmp"))


def test_notebook_unicode_name_and_payload_stable_across_checkouts(tmp_path):
    outputs = []
    for checkout, form in [("a", "NFC"), ("b", "NFD")]:
        root = tmp_path / checkout
        root.mkdir()
        source = root / (unicodedata.normalize(form, "caf\u00e9") + ".ipynb")
        source.write_text(_minimal_ipynb([{"cell_type": "code", "source": "print(1)"}]), encoding="utf-8")
        sidecar = detect_mod.convert_notebook_file(source, root / "converted", root=root)
        outputs.append((sidecar.name, sidecar.read_bytes()))
    assert outputs[0] == outputs[1]


@pytest.mark.parametrize("names", [("caf\u00e9", "cafe\u0301"), ("K", "\u212a")])
@pytest.mark.parametrize("in_directory", [False, True])
def test_detect_notebook_canonical_peers_keep_both_contents(tmp_path, names, in_directory):
    """Distinct canonical-equivalent paths must not share a converted file."""
    snapshots = []
    for checkout, order in [("a", (0, 1)), ("b", (1, 0))]:
        root = tmp_path / checkout
        root.mkdir()
        sources = [
            root / name / "analysis.ipynb" if in_directory else root / (name + ".ipynb")
            for name in names
        ]
        for index in order:
            source = sources[index]
            source.parent.mkdir(parents=True, exist_ok=True)
            if source.exists():
                pytest.skip("filesystem aliases canonical-equivalent names")
            source.write_text(_minimal_ipynb([
                {"cell_type": "code", "source": f"print('source {index}')"},
            ]), encoding="utf-8")

        result = detect(root)
        paths = [Path(p) for p in result["files"]["document"]]
        assert len(paths) == len(set(paths)) == 2
        payloads = {p.name: p.read_bytes() for p in paths}
        for index in range(2):
            assert sum(f"print('source {index}')".encode() in data for data in payloads.values()) == 1
        mtimes = {p: p.stat().st_mtime_ns for p in paths}
        assert detect(root)["files"]["document"] == result["files"]["document"]
        assert {p: p.stat().st_mtime_ns for p in paths} == mtimes
        snapshots.append(payloads)

        # Old disambiguated sidecars must not be admitted after a peer disappears.
        sources[1].unlink()
        if in_directory:
            sources[1].parent.rmdir()
        remaining = detect(root)["files"]["document"]
        assert len(remaining) == 1
        assert "print('source 0')" in Path(remaining[0]).read_text(encoding="utf-8")
    assert snapshots[0] == snapshots[1]


def test_notebook_sidecar_refuses_write_when_peers_cannot_be_checked(tmp_path, monkeypatch):
    source = tmp_path / "note.ipynb"
    source.write_text(_minimal_ipynb([
        {"cell_type": "code", "source": "print('original')"},
    ]), encoding="utf-8")
    output = tmp_path / "converted"
    sidecar = detect_mod.convert_notebook_file(source, output, root=tmp_path)
    original = sidecar.read_bytes()
    source.write_text(_minimal_ipynb([
        {"cell_type": "code", "source": "print('updated')"},
    ]), encoding="utf-8")

    def denied(_path):
        raise PermissionError("cannot enumerate source siblings")

    monkeypatch.setattr(detect_mod.os, "scandir", denied)
    assert detect_mod.convert_notebook_file(source, output, root=tmp_path) is None
    assert sidecar.read_bytes() == original


def test_notebook_sidecar_hardlink_does_not_mutate_other_file(tmp_path):
    source = tmp_path / "note.ipynb"
    source.write_text(_minimal_ipynb([{"cell_type": "code", "source": "print(1)"}]), encoding="utf-8")
    output = tmp_path / "converted"
    output.mkdir()
    target = tmp_path / "sentinel.md"
    target.write_text("do not overwrite", encoding="utf-8")
    sidecar = detect_mod._notebook_sidecar_path(source, output, root=tmp_path)
    os.link(target, sidecar)
    assert detect_mod.convert_notebook_file(source, output, root=tmp_path) == sidecar
    assert target.read_text(encoding="utf-8") == "do not overwrite"
    assert "print(1)" in sidecar.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "posix", reason="undecodable byte filenames require POSIX")
@pytest.mark.parametrize("in_directory", [False, True])
def test_detect_notebook_undecodable_path_is_reported_without_aborting(tmp_path, in_directory):
    """A raw byte filename must not abort conversion of healthy notebooks."""
    bad_name = os.fsdecode(b"bad_\xff")
    source = tmp_path / bad_name / "note.ipynb" if in_directory else tmp_path / (bad_name + ".ipynb")
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(_minimal_ipynb([
        {"cell_type": "code", "source": "print('unrepresentable source')"},
    ]), encoding="utf-8")
    healthy = tmp_path / "healthy.ipynb"
    healthy.write_text(_minimal_ipynb([
        {"cell_type": "code", "source": "print('healthy')"},
    ]), encoding="utf-8")
    output = tmp_path / "graphify-out" / "converted"
    sidecar = detect_mod.convert_notebook_file(healthy, output, root=tmp_path)
    original = (sidecar.read_bytes(), sidecar.stat().st_mtime_ns)

    assert detect_mod.convert_notebook_file(source, output, root=tmp_path) is None
    for _ in range(2):
        result = detect(tmp_path)
        assert result["files"]["document"] == [str(sidecar)]
        assert str(source) + " [notebook conversion failed]" in result["skipped_sensitive"]
        assert (sidecar.read_bytes(), sidecar.stat().st_mtime_ns) == original
        assert list(output.iterdir()) == [sidecar]


def test_docx_to_markdown_none_style_name(tmp_path, monkeypatch):
    """A paragraph whose style.name is None must not lose its text (#6001)."""
    docx = pytest.importorskip("docx")
    from docx.text.paragraph import Paragraph

    d = docx.Document()
    d.add_paragraph("visible text")
    path = tmp_path / "test.docx"
    d.save(str(path))

    _real_style = Paragraph.style.fget

    class _NullNameStyle:
        name = None

    def _patched(self):
        return _NullNameStyle()

    monkeypatch.setattr(Paragraph, "style", property(_patched))
    result = detect_mod.docx_to_markdown(path)
    assert "visible text" in result
