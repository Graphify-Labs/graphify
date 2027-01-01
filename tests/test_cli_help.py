"""`graphify --help` must list user-facing commands that dispatch_command implements.

#3140: the top-level listing in graphify/__main__.py is hand-maintained and
drifted from dispatch_command() — prs, provider, and 7 of 8 export formats
never appeared. Precedent: #2071 / PR #2075 (one usage line + stdout assert).
"""
from __future__ import annotations

import subprocess
import sys

PYTHON = sys.executable


def test_help_lists_prs_provider_and_export_formats():
    """#3140: `graphify --help` must advertise prs, provider, and all export formats."""
    r = subprocess.run(
        [PYTHON, "-m", "graphify", "--help"],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, f"--help should exit 0: {r.stderr}"
    out = r.stdout
    assert "  prs" in out, "`graphify --help` must list prs (#3140)"
    assert "provider" in out, "`graphify --help` must list provider (#3140)"
    for fmt in (
        "html",
        "callflow-html",
        "obsidian",
        "wiki",
        "svg",
        "graphml",
        "neo4j",
        "falkordb",
    ):
        assert f"export {fmt}" in out, (
            f"`graphify --help` must list export {fmt} (#3140)"
        )
    # Silent hook internals — deliberately excluded from user-facing help.
    assert "hook-check" not in out
    assert "hook-guard" not in out


def test_help_lists_every_install_platform():
    """#4655: the `install [--platform P]` line must advertise every accepted
    `--platform` value. It is derived from the same source as `graphify install`
    usage (`[*_PLATFORM_CONFIG, "gemini", "cursor"]`), so this guards against the
    list silently drifting again (amp, copilot, kilo, kimi, antigravity-windows
    had all gone missing)."""
    import re

    from graphify.install import _PLATFORM_CONFIG

    r = subprocess.run(
        [PYTHON, "-m", "graphify", "--help"],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, f"--help should exit 0: {r.stderr}"
    m = re.search(r"install \[--platform P\][^(]*\(([^)]*)\)", r.stdout)
    assert m, "could not find the install --platform list in `graphify --help`"
    listed = set(m.group(1).split("|"))
    for platform_name in [*_PLATFORM_CONFIG, "gemini", "cursor"]:
        assert platform_name in listed, (
            f"`graphify --help` must list the --platform value {platform_name!r} (#4655)"
        )


def test_help_lists_agents_install_aliases():
    r = subprocess.run(
        [PYTHON, "-m", "graphify", "--help"],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, f"--help should exit 0: {r.stderr}"
    assert "  agents install" in r.stdout
    assert "  skills install" in r.stdout


def test_section_help_documents_the_supported_path_separator():
    top_level = subprocess.run(
        [PYTHON, "-m", "graphify", "--help"],
        capture_output=True,
        text=True,
    )
    section = subprocess.run(
        [PYTHON, "-m", "graphify", "section", "--help"],
        capture_output=True,
        text=True,
    )
    assert top_level.returncode == 0
    assert section.returncode == 0
    assert '"docs/api.md::X"' in top_level.stdout
    assert '"path/file.md::<heading>"' in section.stdout


def test_help_places_clones_own_options_after_clone_not_merge_graphs():
    """#2636: `clone`'s own `--branch`/`--out` lines were appended after the
    `merge-graphs` block instead of directly after `clone`, so the listing
    read as though `merge-graphs` took `--branch` and a second, differently
    described `--out`. Both option lines must sit between `clone` and
    `merge-driver`, and `merge-graphs` must keep only its own `--out`."""
    r = subprocess.run(
        [PYTHON, "-m", "graphify", "--help"],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, f"--help should exit 0: {r.stderr}"
    out = r.stdout
    clone_at = out.index("  clone <github-url>")
    branch_at = out.index("--branch <branch>")
    clone_out_at = out.index("clone to a custom directory")
    merge_driver_at = out.index("  merge-driver <base>")
    merge_graphs_at = out.index("  merge-graphs <g1> <g2>")
    assert clone_at < branch_at < clone_out_at < merge_driver_at < merge_graphs_at
    merge_graphs_block = out[merge_graphs_at:out.index("  add <url>")]
    assert "--branch" not in merge_graphs_block
    assert merge_graphs_block.count("--out") == 1


def test_help_aligns_the_uninstall_and_diagnose_description_columns():
    """#2636: four lines in the help text were one space short of the
    two-space-wider description column every other entry uses, which breaks
    alignment when the listing is viewed in a fixed-width font."""
    r = subprocess.run(
        [PYTHON, "-m", "graphify", "--help"],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, f"--help should exit 0: {r.stderr}"
    for line in (
        "  droid uninstall         remove graphify section from AGENTS.md",
        "  trae uninstall          remove graphify section from AGENTS.md",
        "  trae-cn uninstall       remove graphify section from AGENTS.md",
        "  diagnose multigraph     report same-endpoint edge collapse risk in graph.json",
    ):
        assert line in r.stdout, f"misaligned help line: {line!r}"


def test_help_lists_project_query_defaults_and_depth_range():
    result = subprocess.run([PYTHON, "-m", "graphify", "--help"], capture_output=True, text=True)
    assert result.returncode == 0
    assert "--budget N, --budget=N" in result.stdout
    assert "--depth N, --depth=N" in result.stdout
    assert "1-6 (default 2)" in result.stdout
    assert "tokens (default 2000)" in result.stdout
    assert "query_budget" in result.stdout and "query_depth" in result.stdout
    assert "selected graph project's .graphifyrc" in result.stdout
    assert "Explicit options override project values" in result.stdout


def test_check_update_path_and_flag_validation(tmp_path):
    r_flag = subprocess.run(
        [PYTHON, "-m", "graphify", "check-update", "--bogus"],
        capture_output=True,
        text=True,
    )
    assert r_flag.returncode == 1
    assert "unknown check-update option" in r_flag.stderr

    r_missing = subprocess.run(
        [PYTHON, "-m", "graphify", "check-update", str(tmp_path / "missing")],
        capture_output=True,
        text=True,
    )
    assert r_missing.returncode == 1
    assert "path not found" in r_missing.stderr

    r_ok = subprocess.run(
        [PYTHON, "-m", "graphify", "check-update", str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert r_ok.returncode == 0

    dash_dir = tmp_path / "-project"
    dash_dir.mkdir()
    r_dash = subprocess.run(
        [PYTHON, "-m", "graphify", "check-update", "-project"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert r_dash.returncode == 0
