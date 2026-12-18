"""#2210: incremental extract's graph-layer prune must not evict ALIVE files.

_stale_graph_sources compared stored graph source_file spellings against the
current scan with a raw string membership test: (a) no NFC/NFD normalization,
so a macOS NFD on-disk path never matched an NFC graph entry; (b) no liveness
check, so any membership miss was declared "deleted" and pruned even though
the file exists on disk and is in the scan. These tests exercise the NFC
normalization, the fail-closed liveness guard, and that genuinely-deleted
sources are still pruned.
"""
from __future__ import annotations
import json
import unicodedata

from graphify.cli import _read_graph_for_extraction, _stale_graph_sources
from graphify.detect import detect

NFC_NAME = unicodedata.normalize("NFC", "café.md")          # café.md, composed
NFD_NAME = unicodedata.normalize("NFD", "café.md")          # cafe + combining accent


def _write_graph(tmp_path, source_files: list[str]):
    out = tmp_path / "graphify-out"
    out.mkdir(exist_ok=True)
    graph_path = out / "graph.json"
    nodes = [
        {"id": f"n{i}", "label": f"node {i}", "source_file": sf}
        for i, sf in enumerate(source_files)
    ]
    graph_path.write_text(
        json.dumps({"nodes": nodes, "links": []}), encoding="utf-8"
    )
    return graph_path


def _scan(tmp_path):
    detection = detect(tmp_path)
    seen = {f for flist in detection["files"].values() for f in flist}
    seen.update(detection.get("unclassified", []))
    return detection, seen


def test_nfd_disk_nfc_graph_source_not_pruned(tmp_path):
    """(a) NFD spelling on disk vs NFC spelling in the graph: NOT stale."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / NFD_NAME).write_text("# cafe notes\n\nhello\n", encoding="utf-8")

    graph_path = _write_graph(tmp_path, ["docs/" + NFC_NAME])
    detection, seen = _scan(tmp_path)

    stale = _stale_graph_sources(
        graph_path, _read_graph_for_extraction(graph_path), tmp_path, seen, detection=detection,
    )
    assert stale == []


def test_bare_basename_alive_elsewhere_not_pruned(tmp_path, capsys):
    """(b) fail-closed: a legacy bare-basename source_file whose file is
    alive at docs/café.md cannot be proven deleted — keep it."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / NFD_NAME).write_text("# cafe notes\n\nhello\n", encoding="utf-8")

    graph_path = _write_graph(tmp_path, [NFC_NAME])  # bare legacy spelling
    detection, seen = _scan(tmp_path)

    stale = _stale_graph_sources(
        graph_path, _read_graph_for_extraction(graph_path), tmp_path, seen, detection=detection,
    )
    assert stale == []


def test_genuinely_deleted_source_still_pruned(tmp_path):
    """(c) a source_file with no file on disk anywhere IS pruned."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "keep.md").write_text("# keep\n\nstill here\n", encoding="utf-8")

    graph_path = _write_graph(tmp_path, ["docs/keep.md", "docs/gone.md"])
    detection, seen = _scan(tmp_path)

    stale = _stale_graph_sources(
        graph_path, _read_graph_for_extraction(graph_path), tmp_path, seen, detection=detection,
    )
    assert stale == ["docs/gone.md"]


def test_alive_but_ignored_source_is_pruned(tmp_path):
    """#1909 must keep working: an alive file excluded by ignore rules is
    provably excluded, so its nodes ARE pruned."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "keep.md").write_text("# keep\n\nstill here\n", encoding="utf-8")
    (docs / "secret.md").write_text("# secret\n\nexcluded\n", encoding="utf-8")
    (tmp_path / ".graphifyignore").write_text("docs/secret.md\n", encoding="utf-8")

    graph_path = _write_graph(tmp_path, ["docs/keep.md", "docs/secret.md"])
    detection, seen = _scan(tmp_path)

    stale = _stale_graph_sources(
        graph_path, _read_graph_for_extraction(graph_path), tmp_path, seen, detection=detection,
    )
    assert stale == ["docs/secret.md"]


def test_alive_unproven_exclusion_kept_with_warning(tmp_path, capsys):
    """Fail-closed: an alive in-root file missing from the corpus without
    provable exclusion evidence is kept, and the keep is reported."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "keep.md").write_text("# keep\n\nstill here\n", encoding="utf-8")
    (docs / "other.md").write_text("# other\n\nalive\n", encoding="utf-8")

    graph_path = _write_graph(tmp_path, ["docs/keep.md", "docs/other.md"])
    detection, seen = _scan(tmp_path)
    # Simulate a scan that lost docs/other.md for a reason that is NOT a
    # provable exclusion (e.g. a walk error): drop it from seen and from
    # the detection evidence.
    seen = {s for s in seen if not s.endswith("other.md")}
    detection = dict(detection, ignored=[], pruned_noise_dirs=[], skipped_sensitive=[])

    stale = _stale_graph_sources(
        graph_path, _read_graph_for_extraction(graph_path), tmp_path, seen, detection=detection,
    )
    assert stale == []
    err = capsys.readouterr().err
    assert "fail-closed" in err


def test_virtual_source_naming_a_directory_is_not_a_live_file(tmp_path, capsys):
    """#5809: a virtual source_file (a .sln solution folder, an unresolved
    import placeholder) that names a DIRECTORY under the root is not a live
    source file. The corpus only holds files, so the fail-closed guard must not
    keep it as "alive but excluded" and warn on every run."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")

    graph_path = _write_graph(tmp_path, ["src/a.py", "src"])
    detection, seen = _scan(tmp_path)

    stale = _stale_graph_sources(
        graph_path, _read_graph_for_extraction(graph_path), tmp_path, seen, detection=detection,
    )
    assert stale == ["src"]
    assert "fail-closed" not in capsys.readouterr().err


def test_sln_solution_folder_named_like_a_directory_cli(tmp_path):
    """#5809 end to end: a solution folder named `src` next to a real `src/`
    directory is kept while declared with no fail-closed warning, and pruned on
    the next incremental extract once the folder is renamed."""
    import subprocess
    import sys

    proj = tmp_path / "repro"
    (proj / "src" / "App").mkdir(parents=True)
    sln = proj / "src" / "App.sln"
    sln.write_text(
        "Microsoft Visual Studio Solution File, Format Version 12.00\n"
        'Project("{2150E333-8FDC-42A3-9474-1A3956D46DE8}") = "src", "src", '
        '"{A5DEB6D0-36AB-4FDF-9325-0AAE75708CFD}"\n'
        "EndProject\n"
        'Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "App", "App\\App.csproj", '
        '"{11111111-2222-3333-4444-555555555555}"\n'
        "EndProject\n",
        encoding="utf-8",
    )
    (proj / "src" / "App" / "App.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk"></Project>\n', encoding="utf-8")
    program = proj / "src" / "App" / "Program.cs"
    program.write_text(
        "namespace App;\npublic class Program { public static void Main() { } }\n",
        encoding="utf-8",
    )

    def extract() -> tuple[str, set[str]]:
        r = subprocess.run(
            [sys.executable, "-m", "graphify", "extract", ".", "--code-only", "--no-viz"],
            cwd=proj, capture_output=True, text=True, timeout=300,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        graph = json.loads((proj / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
        return r.stdout + r.stderr, {n.get("source_file") for n in graph["nodes"]}

    _, sources = extract()
    assert "src" in sources  # the solution-folder node

    with program.open("a", encoding="utf-8") as fh:
        fh.write("// touch\n")
    out, sources = extract()
    assert "fail-closed" not in out, out
    assert "src" in sources, "a still-declared solution folder must be kept"

    sln.write_text(sln.read_text(encoding="utf-8").replace('= "src", "src"', '= "Lib", "Lib"'),
                   encoding="utf-8")
    out, sources = extract()
    assert "fail-closed" not in out, out
    assert "Lib" in sources
    assert "src" not in sources, "the renamed-away solution folder must not linger"
