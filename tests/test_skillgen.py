"""Tests for the tools/skillgen generator and the claude lean-core split.

skillgen renders graphify's committed skill artifacts from human-edited
fragments. These tests lock in the anti-drift guards (``--check``,
``--audit-coverage``), the render idempotency, and the lean-core invariant: the
core runs a default extraction with zero reference reads, on-demand content
lives only in the references, and no reference duplicates core content.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

# tests/ -> repo root is one parent up; put it on the path so tools.skillgen
# imports regardless of pytest's import mode.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.skillgen import gen  # noqa: E402


def test_audit_coverage_passes():
    """Every v8 heading lands in the lean core or exactly one reference."""
    platforms = gen.load_platforms()
    problems = gen.audit_coverage(platforms["claude"])
    assert problems == [], "\n".join(problems)


def test_update_reference_does_not_dump_incremental_corpus():
    """--update must not print every corpus path into the agent context (#3944)."""
    text = (gen.FRAGMENTS_DIR / "references" / "shared" / "update.md").read_text(encoding="utf-8")
    assert "print(json.dumps(result, indent=2, ensure_ascii=False))" not in text
    assert "new_by_type" in text
    assert "graphify-out/.graphify_incremental.json" in text


def test_check_passes():
    """The committed artifacts and the expected/ snapshot match a fresh render.

    This is the CI / pre-commit drift guard. A failure here means someone
    hand-edited a generated file or forgot to re-run the generator.
    """
    platforms = gen.load_platforms()
    artifacts = gen.render_all(platforms, only="claude")
    problems = gen.check(artifacts)
    assert problems == [], "\n".join(problems)


def test_render_is_idempotent():
    """Rendering twice yields byte-identical output (no timestamps/versions)."""
    platforms = gen.load_platforms()
    first = gen.render_all(platforms, only="claude")
    second = gen.render_all(platforms, only="claude")
    assert [(a.path, a.content) for a in first] == [(a.path, a.content) for a in second]


def test_render_output_is_lf_only():
    """Generated artifacts use LF newlines and end in exactly one newline."""
    platforms = gen.load_platforms()
    for art in gen.render_all(platforms, only="claude"):
        assert "\r" not in art.content, art.path
        assert art.content.endswith("\n"), art.path
        assert not art.content.endswith("\n\n"), art.path


def test_no_version_or_timestamp_in_output():
    """No generated artifact carries the package version string."""
    from graphify.__main__ import __version__

    platforms = gen.load_platforms()
    for art in gen.render_all(platforms, only="claude"):
        assert __version__ not in art.content, f"{art.path} leaked a version string"


def _claude_artifacts():
    platforms = gen.load_platforms()
    arts = gen.render_all(platforms, only="claude")
    core = next(a for a in arts if a.path == "graphify/skill.md")
    refs = {a.path.rsplit("/", 1)[-1]: a.content for a in arts if a.path != "graphify/skill.md"}
    return core.content, refs


def test_lean_core_has_no_reference_only_content():
    """The core must not inline the execution detail of an on-demand reference.

    The ``## Usage`` flag table in the core deliberately lists every command,
    including the on-demand ones (it is the --help payload), so the markers
    below are execution-detail lines that never appear in that table.
    """
    core, _ = _claude_artifacts()
    # The full embedded subagent prompt lives only in extraction-spec.md.
    assert '"file_type":"code|document|paper|image|rationale|concept"' not in core
    # The incremental-update merge machinery lives only in update.md.
    assert "from graphify.build import build_merge" not in core
    assert "graphify cluster-only ." not in core
    # The vocab-expansion query flow lives only in query.md.
    assert "Constrained query expansion" not in core
    assert "save-result --question" not in core
    # The export commands live only in exports.md.
    assert "graphify export wiki" not in core
    assert "graphify export neo4j" not in core
    # The add / watch / hook flows live only in their references.
    assert "from graphify.ingest import ingest" not in core
    assert "graphify hook install" not in core
    assert "python3 -m graphify.watch" not in core


def test_lean_core_runs_default_pipeline_with_zero_references():
    """The default code-corpus run must be fully described inside the core."""
    core, _ = _claude_artifacts()
    # The whole default pipeline (detect -> AST -> build -> label -> HTML ->
    # report) must be present in the core so a plain run reads no reference.
    for needed in (
        "### Step 1 - Ensure graphify is installed",
        "### Step 2 - Detect files",
        "### Step 3 - Extract entities and relationships",
        "#### Part A - Structural extraction for code files",
        "#### Part C - Merge AST + semantic into final extraction",
        "### Step 4 - Build graph, cluster, analyze, generate outputs",
        "### Step 5 - Label communities",
        "### Step 6 - Generate Obsidian vault (opt-in) + HTML",
        "### Step 9 - Save manifest, update cost tracker, clean up, and report",
        "## Honesty Rules",
        "graphify export html",
    ):
        assert needed in core, f"lean core is missing default-pipeline content: {needed!r}"


def test_extraction_states_no_api_key_required_for_every_host():
    """Regression for #1461: every skill body that describes Step 3 extraction must
    state up front that no API key is required, tell the agent never to prompt for or
    block on one, and give a terminal-only (non-subagent) fallback.

    Hermes (and the other AGENTS.md hosts) run the CLI directly and can't dispatch
    subagents; the old text framed the no-key path only as 'dispatch subagents as
    written', so those agents looped for minutes insisting on a missing API key.
    """
    platforms = gen.load_platforms()
    arts = gen.render_all(platforms)
    bodies = [a for a in arts
              if "### Step 3 - Extract entities and relationships" in a.content]
    assert bodies, "no rendered skill body contains the Step 3 extraction section"
    for a in bodies:
        assert "graphify needs no API key" in a.content, a.path
        assert "Never ask the user for one, and never block on one." in a.content, a.path
        # the no-key fallback must not be framed *only* around subagent dispatch
        assert "cannot dispatch subagents" in a.content, a.path
        # where a host prints the GEMINI key tip, the clarity must precede it (be
        # hoisted) rather than sit buried after the key check (aider/devin print no
        # tip — they are the model themselves — so the check only applies if present)
        tip = "Tip: set `GEMINI_API_KEY`"
        if tip in a.content:
            assert a.content.index("graphify needs no API key") < a.content.index(tip), \
                f"{a.path}: no-key clarity is not hoisted above the GEMINI tip"


def test_references_contain_no_core_pipeline_content():
    """No reference fragment may duplicate the core build pipeline."""
    _, refs = _claude_artifacts()
    # Distinctive lines from the core build/label steps must not appear in any
    # reference, or the same content would be double-homed.
    core_only_markers = (
        "from graphify.cluster import cluster, score_all",
        "### Step 4 - Build graph, cluster, analyze, generate outputs",
        "### Step 5 - Label communities",
        "## Honesty Rules",
    )
    for name, body in refs.items():
        for marker in core_only_markers:
            assert marker not in body, f"reference {name} leaked core content: {marker!r}"


def test_reference_pointers_in_core_resolve_to_real_fragments():
    """Every references/<name>.md the core points at is actually rendered."""
    import re

    core, refs = _claude_artifacts()
    pointed = set(re.findall(r"references/([\w-]+)\.md", core))
    rendered = {name[: -len(".md")] for name in refs}
    missing = pointed - rendered
    assert not missing, f"core points at references that were not rendered: {missing}"


def test_query_heading_is_homed_in_core_stub_only():
    """The query section heading is the lean-core stub; query.md re-homes the rest."""
    core, refs = _claude_artifacts()
    core_headings = set(gen.headings(core))
    query_headings = set(gen.headings(refs["query.md"]))
    assert "## For /graphify query" in core_headings
    assert "## For /graphify query" not in query_headings
    # The deeper query content moved into the reference.
    assert "## For /graphify path" in query_headings
    assert "## For /graphify explain" in query_headings
    assert "## For /graphify path" not in core_headings


def test_eight_references_render_for_claude():
    """claude renders exactly the eight on-demand fragments from the design."""
    _, refs = _claude_artifacts()
    assert sorted(refs) == [
        "add-watch.md",
        "exports.md",
        "extraction-spec.md",
        "github-and-merge.md",
        "hooks.md",
        "query.md",
        "transcribe.md",
        "update.md",
    ]


def test_headings_helper_ignores_code_fence_comments():
    """The fence-aware heading scanner must skip '#' lines inside code fences."""
    md = (
        "# Real Heading\n"
        "\n"
        "```bash\n"
        "# not a heading, a shell comment\n"
        "echo hi\n"
        "```\n"
        "\n"
        "## Another Real One\n"
    )
    assert gen.headings(md) == ["# Real Heading", "## Another Real One"]


def test_enum_is_full_six_value_superset_in_extraction_spec():
    """Decision A: the file_type enum is the full six-value superset."""
    _, refs = _claude_artifacts()
    spec = refs["extraction-spec.md"]
    assert "`code`, `document`, `paper`, `image`, `rationale`, `concept`" in spec
    assert '"file_type":"code|document|paper|image|rationale|concept"' in spec


# --- codex + windows (the divergent split hosts) -------------------------------


def _platform_artifacts(key):
    platforms = gen.load_platforms()
    arts = gen.render_all(platforms, only=key)
    skill_dst = platforms[key].skill_dst
    core = next(a for a in arts if a.path == skill_dst)
    refs = {a.path.rsplit("/", 1)[-1]: a.content for a in arts if a.path != skill_dst}
    return core.content, refs


def test_check_passes_for_codex_and_windows():
    """The committed codex/windows artifacts match a fresh render and expected/."""
    platforms = gen.load_platforms()
    for key in ("codex", "windows"):
        artifacts = gen.render_all(platforms, only=key)
        problems = gen.check(artifacts)
        assert problems == [], f"[{key}]\n" + "\n".join(problems)


def test_audit_coverage_passes_for_codex_and_windows():
    """Every v8 heading single-homes for the cli-inline split hosts too."""
    platforms = gen.load_platforms()
    for key in ("codex", "windows"):
        problems = gen.audit_coverage(platforms[key])
        assert problems == [], f"[{key}]\n" + "\n".join(problems)


UNIFIED_DESCRIPTION = (
    "Use for any question about a codebase, its architecture, file relationships, "
    "or project content — especially when graphify-out/ exists, where the existing "
    "graph should answer the question before any raw file search. Turns any input (code, docs, "
    "papers, images, videos) into a persistent knowledge graph with god nodes, "
    "community detection, and query/path/explain tools."
)


def test_descriptions_are_unified():
    """Every platform now carries one unified frontmatter description, byte for byte.

    The two drifted v8 descriptions (claude's short one and the richer 14-host
    line) were collapsed into a single discovery-tuned line that leads with the
    use-condition. Every split host and both monoliths must carry it verbatim,
    and none of the old wording may survive.
    """
    expected_line = f'description: "{UNIFIED_DESCRIPTION}"'
    platforms = gen.load_platforms()
    for key, p in platforms.items():
        body = gen.render(p)[0].content
        assert expected_line in body, f"[{key}] missing the unified description line"
        # None of the drifted v8 wording may survive on any platform.
        assert "Provides persistent graph with god nodes" not in body, f"[{key}] kept old wording"
        assert "treat the question as a /graphify query." not in body, f"[{key}] kept old wording"
        assert "clustered communities" not in body, f"[{key}] kept old wording"


def test_windows_launcher_recovers_registered_python(tmp_path):
    import os
    import shutil
    import subprocess

    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell:
        pytest.skip("PowerShell unavailable")
    core, _ = _platform_artifacts("windows")
    probe = core.split("function Find-GraphifyPython", 1)[1].split("\n}", 1)[0]
    script = "function Find-GraphifyPython" + probe + "\n}\nFind-GraphifyPython"
    if os.name == "nt":
        (tmp_path / "py.cmd").write_text('@echo off\necho  -V:3.13 * "%TEST_PYTHON%"\n')
    else:
        launcher = tmp_path / "py"
        launcher.write_text('#!/bin/sh\nprintf \' -V:3.13 * "%s"\\n\' "$TEST_PYTHON"\n')
        launcher.chmod(0o755)
    env = dict(os.environ, PATH=str(tmp_path), LOCALAPPDATA=str(tmp_path),
               TEST_PYTHON=sys.executable, PYTHONPATH=str(REPO_ROOT))
    result = subprocess.run([shell, "-NoProfile", "-Command", script], cwd=tmp_path,
                            env=env, capture_output=True, text=True, check=True)
    assert Path(result.stdout.strip()) == Path(sys.executable)


def test_windows_frontmatter_name_and_shell_and_extra():
    """windows: name must be `graphify` (folder-name rule, #1635), powershell
    install, troubleshooting tail."""
    core, _ = _platform_artifacts("windows")
    # Claude Code requires the frontmatter name to equal the install folder
    # (graphify); a `graphify-windows` name broke skill discovery (#1635).
    assert core.startswith("---\nname: graphify\n")
    assert "```powershell" in core
    assert "function Find-GraphifyPython" in core
    assert "## Troubleshooting" in core
    assert "### PowerShell 5.1: Vertical scrolling stops working" in core
    # The troubleshooting section sits before Honesty Rules, single separator.
    assert "\n4. **Skip Leiden**" in core
    assert core.index("## Troubleshooting") < core.index("## Honesty Rules")


def test_codex_dispatch_is_agenttask_and_persists_chunk_results():
    """codex uses native agent dispatch and writes results for shared B3."""
    core, _ = _platform_artifacts("codex")
    assert "spawn_agent" in core
    assert "wait_agent" in core
    assert "close_agent" in core
    assert "multi_agent = true" in core
    # The B2 dispatch slot itself (Codex heading -> Step B3) must not carry the
    # claude Agent-tool example. The shared Step B3 prose mentions the agent type
    # in a re-run hint, so scope the check to the dispatch block only.
    b2 = core[core.index("**Step B2"):core.index("**Step B3")]
    assert "graphify-out/.graphify_chunk_NN.json" in b2
    assert "Concrete example for 3 chunks" not in b2
    assert "Agent tool call 1" not in b2


def test_codex_and_windows_unify_enum_to_six_values():
    """codex (was 4-value) and windows (was 5-value) now carry the superset."""
    for key in ("codex", "windows"):
        _, refs = _platform_artifacts(key)
        spec = refs["extraction-spec.md"]
        assert "`code`, `document`, `paper`, `image`, `rationale`, `concept`" in spec
        assert '"file_type":"code|document|paper|image|rationale|concept"' in spec
        # No legacy 4-value enum survives anywhere in the rendered bundle.
        for body in refs.values():
            assert '"file_type":"code|document|paper|image"' not in body


def test_codex_uses_compact_extraction_windows_uses_verbose():
    """The extraction variant differs: codex compact, windows verbose."""
    _, codex_refs = _platform_artifacts("codex")
    _, windows_refs = _platform_artifacts("windows")
    assert "(compact)" in codex_refs["extraction-spec.md"]
    assert "(compact)" not in windows_refs["extraction-spec.md"]


def test_every_platform_query_has_expansion_and_fallback():
    """#1325: the unified query reference ships BOTH the vocab-expansion step and
    the inline NetworkX fallback to every platform (previously split so no host
    got both — Claude had expansion but no fallback; the rest the reverse)."""
    for key in ("claude", "codex", "windows", "opencode"):
        core, refs = _platform_artifacts(key)
        # Core stub mentions both the vocab-expansion step and the inline fallback.
        assert "expand the question against the graph's own vocabulary" in core
        assert "NetworkX traversal" in core
        # The query reference carries expansion, fallback, and path/explain.
        q = refs["query.md"]
        assert "Constrained query expansion" in q
        assert "If the CLI is unavailable" in q
        assert "## For /graphify path" in q
        assert "## For /graphify explain" in q


# --- cross-shell parity for powershell hosts (#2528) ---------------------------

# Bash-only tokens that must never reach a strict-PowerShell host's skill body.
_BASH_ONLY_TOKENS = ("$(cat ", "rm -f ", "2>/dev/null", "```bash")

# The default-pipeline step headings that must exist on BOTH shells (parity).
_STEP_HEADINGS = (
    "### Step 1 - Ensure graphify is installed",
    "### Step 2 - Detect files",
    "### Step 3 - Extract entities and relationships",
    "#### Part A - Structural extraction for code files",
    "#### Part B - Semantic extraction (parallel subagents)",
    "#### Part C - Merge AST + semantic into final extraction",
    "### Step 4 - Build graph, cluster, analyze, generate outputs",
    "### Step 4.5 - Graph health check (read-only integrity gate)",
    "### Step 5 - Label communities",
    "### Step 6 - Generate Obsidian vault (opt-in) + HTML",
    "### Step 9 - Save manifest, update cost tracker, clean up, and report",
    "## Interpreter guard for subcommands",
    "## Honesty Rules",
)


def _powershell_platform_keys():
    """Every platform that renders for a strict-PowerShell host (windows today,
    plus any future powershell-shell platform automatically)."""
    platforms = gen.load_platforms()
    keys = [k for k, p in platforms.items() if p.shell == "powershell"]
    assert "windows" in keys, "the windows platform must declare shell = powershell"
    return keys


def test_powershell_hosts_carry_no_bash_only_shell():
    """#2528: the Windows variant had a PowerShell Step 1 but bash for Steps 2+
    (``$(cat ...) -c``, ``rm -f``, ``find ... -delete``, ``2>/dev/null``), so a
    strict-PowerShell host failed at Step 2. Every powershell-shell render must
    now be free of bash-only tokens and carry the here-string stdin invocation."""
    import re

    platforms = gen.load_platforms()
    for key in _powershell_platform_keys():
        core = gen.render(platforms[key])[0].content
        for token in _BASH_ONLY_TOKENS:
            assert token not in core, f"[{key}] bash-only token survived: {token!r}"
        assert re.search(r"\bfind\b[^\n]*-delete", core) is None, f"[{key}] find -delete survived"
        # The PowerShell invocation pattern replaces $(cat ...) -c "..." everywhere.
        assert "```powershell" in core
        assert "'@ | & (Get-Content graphify-out\\.graphify_python) -" in core, (
            f"[{key}] missing the here-string stdin python invocation"
        )
        # Cleanup went through Remove-Item / Get-ChildItem, not rm/find.
        assert "Remove-Item -Force -ErrorAction SilentlyContinue" in core
        assert "Get-ChildItem graphify-out -Filter '.graphify_chunk_*.json'" in core


def test_windows_and_posix_cores_have_step_and_2490_parity():
    """Both shells run the same pipeline: every step heading and the #2490
    curated-labels re-export line appear in skill.md AND skill-windows.md."""
    claude_core, _ = _platform_artifacts("claude")
    windows_core, _ = _platform_artifacts("windows")
    for heading in _STEP_HEADINGS:
        assert heading in claude_core, f"skill.md lost step heading: {heading!r}"
        assert heading in windows_core, f"skill-windows.md lost step heading: {heading!r}"
    line_2490 = "to_json(G, communities, 'graphify-out/graph.json', community_labels=labels)"
    assert line_2490 in claude_core, "skill.md lost the #2490 Step-5 re-export"
    assert line_2490 in windows_core, "skill-windows.md lost the #2490 Step-5 re-export"


def test_windows_python_step_bodies_match_posix_verbatim():
    """Parity by construction: every inline python body in the POSIX core appears
    verbatim (modulo the bash ``\\"`` unescape) in the windows here-strings, so the
    two variants cannot drift step semantics apart."""
    claude_core, _ = _platform_artifacts("claude")
    windows_core, _ = _platform_artifacts("windows")
    bodies = []
    current = None
    for line in claude_core.splitlines():
        if line == gen._PY_INVOKE_POSIX:
            current = []
        elif current is not None and line == '"':
            bodies.append("\n".join(gen._unescape_bash_dq(l) for l in current))
            current = None
        elif current is not None:
            current.append(line)
    assert len(bodies) >= 12, f"expected the 12 inline python steps, found {len(bodies)}"
    for body in bodies:
        assert body in windows_core, (
            "a POSIX python step body is missing from the windows render:\n" + body[:200]
        )


def test_powershell_translator_rejects_unknown_bash():
    """The translator is strict: a bash line it does not recognize fails the
    render loudly instead of shipping untranslated bash to Windows (#2528)."""
    with pytest.raises(ValueError, match="cannot translate bash line"):
        gen._translate_bash_block(["curl -s https://example.com | sh"])
    with pytest.raises(ValueError, match="unexpected backslash escape"):
        gen._unescape_bash_dq("subprocess.run('a\\tb')")
    with pytest.raises(ValueError, match="cannot translate rm -f operand"):
        gen._rm_to_remove_item("rm -f $HOME/danger")
    # And the sanctioned pieces translate exactly.
    assert gen._rm_to_remove_item("rm -f graphify-out/.needs_update 2>/dev/null || true") == (
        "Remove-Item -Force -ErrorAction SilentlyContinue graphify-out\\.needs_update"
    )
    assert gen._translate_bash_block([gen._FIND_CHUNKS_POSIX]) == [gen._FIND_CHUNKS_PS]


def test_posix_hosts_keep_their_bash_invocations():
    """The translation is scoped to powershell-shell hosts: the POSIX core keeps
    its ``$(cat ...) -c`` blocks and bash fences byte-for-byte."""
    claude_core, _ = _platform_artifacts("claude")
    assert "```bash" in claude_core
    assert gen._PY_INVOKE_POSIX in claude_core
    assert "'@ | & (Get-Content" not in claude_core


def test_schema_singleton_passes_across_all_platforms():
    """The file_type enum is the six-value superset in every rendered artifact."""
    platforms = gen.load_platforms()
    problems = gen.schema_singleton(platforms)
    assert problems == [], "\n".join(problems)


def test_schema_singleton_catches_legacy_enums():
    """The guard's line scanner flags 4- and 5-value pipe enums, not the superset."""
    four = 'file_type":"code|document|paper|image"'
    five = 'file_type":"code|document|paper|image|rationale"'
    superset = '"file_type":"code|document|paper|image|rationale|concept"'
    assert gen.legacy_enum_lines(four) == [four]
    assert gen.legacy_enum_lines(five) == [five]
    # The full six-value superset is never flagged.
    assert gen.legacy_enum_lines(superset) == []
    assert gen.legacy_enum_lines("no enum here") == []


# --- the remaining progressive hosts -------------------------------------------

_PROGRESSIVE_HOSTS = (
    "opencode",
    "kilo",
    "copilot",
    "claw",
    "droid",
    "amp",
    "trae",
    "kiro",
    "pi",
    "vscode",
)


def test_all_progressive_hosts_check_and_audit_clean():
    """check + audit-coverage pass for every rendered progressive host."""
    platforms = gen.load_platforms()
    for key in _PROGRESSIVE_HOSTS:
        arts = gen.render_all(platforms, only=key)
        assert gen.check(arts) == [], f"[{key}] check\n" + "\n".join(gen.check(arts))
        probs = gen.audit_coverage(platforms[key])
        assert probs == [], f"[{key}] audit\n" + "\n".join(probs)


def test_no_host_has_trigger_in_frontmatter():
    """No split host emits a trigger: field — not part of Agent Skills spec (#1180)."""
    for key in ("claude", "codex", "opencode", "kilo", "copilot", "claw", "droid",
                "amp", "trae", "vscode", "kiro", "pi"):
        core, _ = _platform_artifacts(key)
        head = core.split("---", 2)[1]
        assert "trigger:" not in head, f"[{key}] unexpectedly has a trigger: line"


def test_kilo_renders_its_rules_tail_section():
    """kilo gets the Kilo-specific rules tail before Honesty Rules."""
    core, _ = _platform_artifacts("kilo")
    assert "## Kilo-specific rules" in core
    assert core.index("## Kilo-specific rules") < core.index("## Honesty Rules")


def test_dispatch_variants_are_host_specific():
    """Each dispatch variant lands in the right host's B2 slot."""
    expect = {
        "opencode": "@mention",
        "droid": "Task(description=",
        "amp": "Task(description=",
        "trae": "Task(description=",
        "vscode": "paste each response back",
        "pi": "`delegate` agent",
    }
    for key, marker in expect.items():
        core, _ = _platform_artifacts(key)
        b2 = core[core.index("**Step B2"):core.index("**Step B3")]
        assert marker.lower() in b2.lower(), f"[{key}] dispatch slot missing {marker!r}"


def test_pi_never_names_the_claude_general_purpose_agent():
    """pi-subagents rejects `general-purpose` as an unknown agent (#4494), so
    neither Pi's dispatch nor its Step B3 re-run hints may name it; claude keeps
    its own wording."""
    pi, _ = _platform_artifacts("pi")
    assert "general-purpose" not in pi
    assert "Re-run with the `delegate` agent." in pi
    assert "ensure the `delegate` agent is used." in pi
    claude, _ = _platform_artifacts("claude")
    assert "Re-run with general-purpose agent." in claude
    assert 'ensure `subagent_type="general-purpose"` is used.' in claude


def test_compact_extraction_hosts_use_the_compact_spec():
    """kiro, pi, claw use the compact extraction body; the rest use verbose."""
    for key in ("kiro", "pi", "claw"):
        _, refs = _platform_artifacts(key)
        assert "(compact)" in refs["extraction-spec.md"], f"[{key}] not compact"
    for key in ("opencode", "kilo", "copilot", "droid", "amp", "trae", "vscode"):
        _, refs = _platform_artifacts(key)
        assert "(compact)" not in refs["extraction-spec.md"], f"[{key}] should be verbose"


def test_every_split_host_renders_eight_references():
    """All twelve split hosts render exactly the eight on-demand references."""
    platforms = gen.load_platforms()
    expected = [
        "add-watch.md",
        "exports.md",
        "extraction-spec.md",
        "github-and-merge.md",
        "hooks.md",
        "query.md",
        "transcribe.md",
        "update.md",
    ]
    for key, p in platforms.items():
        if p.bucket != "split":
            continue
        _, refs = _platform_artifacts(key)
        assert sorted(refs) == expected, f"[{key}] reference set drift: {sorted(refs)}"


# --- the aider + devin monoliths -----------------------------------------------


def test_monoliths_render_inline_single_file_no_references():
    """aider and devin render one inline body, no split and no references dir."""
    platforms = gen.load_platforms()
    for key in ("aider", "devin"):
        assert platforms[key].bucket == "monolith"
        arts = gen.render(platforms[key])
        assert len(arts) == 1, f"[{key}] monolith should render exactly one file"
        assert arts[0].path == f"graphify/skill-{key}.md"
        assert "references/" not in arts[0].content or "see `references/" not in arts[0].content.lower()


def test_monolith_roundtrip_passes_for_aider_and_devin():
    """Each monolith is diff-clean vs v8 except the file_type enum unification."""
    platforms = gen.load_platforms()
    for key in ("aider", "devin"):
        problems = gen.monolith_roundtrip(platforms[key])
        assert problems == [], f"[{key}]\n" + "\n".join(problems)


def test_monoliths_change_only_sanctioned_lines():
    """Every line that differs from pristine v8 is a sanctioned change-class.

    The round-trip (multiset diff vs the pinned v8 blob) must come back clean:
    each added/removed line matches one of the documented sanctioned predicates
    in gen — the enum unification, the unified description, the chunk-cleanup
    rewrite (#1172), the four #1392 runbook fixes, and semantic-cache source
    scoping (#1757). Anything else is drift.
    """
    platforms = gen.load_platforms()
    for key in ("aider", "devin"):
        assert gen.monolith_roundtrip(platforms[key]) == []
        # The six-value superset replaced the five-value enum in both files.
        rendered = gen.render(platforms[key])[0].content
        assert gen.ENUM_VALUES in rendered
        assert UNIFIED_DESCRIPTION in rendered


def test_monoliths_carry_the_1392_runbook_fixes():
    """The four #1392 data-loss/correctness fixes are present in both monoliths.

    The round-trip allows these change-classes; this test asserts they are
    actually applied, so a regression that drops a fix fails here even though the
    round-trip (which only forbids *unsanctioned* drift) would still pass.
    """
    platforms = gen.load_platforms()
    for key in ("aider", "devin"):
        body = gen.render(platforms[key])[0].content

        # #6/#7 directed propagation: no bare build_from_json call survives, and
        # the IS_DIRECTED substitution instruction is present.
        assert "directed=IS_DIRECTED" in body
        assert "build_from_json(extraction)" not in body
        assert "Substitute it everywhere it appears" in body

        # #10 content-only semantic scope: code is no longer flattened in.
        assert "for cat in ('document', 'paper', 'image')" in body
        assert "detect['files'].values()" not in body

        # #12 stale-cache unlink on a miss.
        assert ".graphify_cached.json').unlink(missing_ok=True)" in body

        # #18/#20 zero-node guard before any write, report/analysis gated on
        # to_json's return.
        lines = body.splitlines()
        build_i = next(i for i, l in enumerate(lines) if "G = build_from_json(extraction, directed=IS_DIRECTED)" in l)
        guard_i = next(i for i, l in enumerate(lines[build_i:], build_i) if "number_of_nodes() == 0" in l)
        report_i = next(i for i, l in enumerate(lines[build_i:], build_i) if "GRAPH_REPORT.md').write_text(report)" in l)
        wrote_i = next(i for i, l in enumerate(lines[build_i:], build_i) if l.strip().startswith("wrote = to_json("))
        # guard fires right after the build, before the graph/report are written.
        assert build_i < guard_i < wrote_i < report_i, f"[{key}] Step 4 ordering not fixed"
        assert "if not wrote:" in body


def test_monoliths_scope_semantic_cache_writes_to_uncached_files():
    """#1757: generated monoliths pass the dispatched-file allowlist when
    replacing semantic cache entries."""
    platforms = gen.load_platforms()
    for key in ("aider", "devin"):
        body = gen.render(platforms[key])[0].content
        assert ".graphify_uncached.txt').read_text(" in body
        assert "allowed_source_files=uncached" in body


def test_generated_runbooks_pass_root_to_save_manifest():
    """#1417: every save_manifest call in a shipped runbook threads root=.

    Without root=, save_manifest stores absolute path keys, so a clone or move
    breaks --update (every cached file misses and the whole corpus re-extracts).
    The full-build (skill.md / monoliths) and the --update reference all relativize
    the manifest to the scan root via root='INPUT_PATH'. This guards the actual
    shipped artifacts; --check keeps them in sync with the fragments.
    """
    targets = [
        REPO_ROOT / "graphify" / "skill.md",
        REPO_ROOT / "graphify" / "skill-aider.md",
        REPO_ROOT / "graphify" / "skill-devin.md",
    ]
    targets += sorted((REPO_ROOT / "graphify" / "skills").glob("*/references/update.md"))
    checked = 0
    for path in targets:
        for ln in path.read_text(encoding="utf-8").splitlines():
            if "save_manifest(" in ln and "import" not in ln:
                checked += 1
                assert "root=" in ln, (
                    f"{path.relative_to(REPO_ROOT)}: save_manifest without root= (#1417): {ln.strip()!r}"
                )
    assert checked >= 4, f"expected save_manifest calls across the runbooks, found {checked}"


def test_devin_keeps_its_multi_field_frontmatter():
    """devin renders inline, so its 4+-field frontmatter is preserved verbatim."""
    platforms = gen.load_platforms()
    body = gen.render(platforms["devin"])[0].content
    head = body.split("---", 2)[1]
    assert "argument-hint:" in head
    assert "model:" in head
    assert "allowed-tools:" in head


# --- the always-on instruction blocks (D2-a) -----------------------------------


def test_always_on_renders_six_blocks():
    """render_always_on yields exactly the six always-on instruction files."""
    arts = gen.render_always_on()
    paths = sorted(a.path for a in arts)
    assert paths == [
        "graphify/always_on/agents-md.md",
        "graphify/always_on/antigravity-rules.md",
        "graphify/always_on/claude-md.md",
        "graphify/always_on/gemini-md.md",
        "graphify/always_on/kiro-steering.md",
        "graphify/always_on/vscode-instructions.md",
    ]


def test_always_on_included_in_full_render_not_per_platform():
    """A full render carries the always-on files; a --platform render does not."""
    platforms = gen.load_platforms()
    full = {a.path for a in gen.render_all(platforms)}
    claude_only = {a.path for a in gen.render_all(platforms, only="claude")}
    assert "graphify/always_on/claude-md.md" in full
    assert "graphify/always_on/claude-md.md" not in claude_only


def test_always_on_roundtrip_is_byte_faithful():
    """Each always_on/*.md reproduces its former __main__.py constant byte for byte.

    This is the load-bearing fidelity check behind the D2-a extraction: the
    install-string / issue-#580 tests still import the constants from
    graphify.__main__, so the packaged markdown must round-trip exactly or those
    contracts silently change.
    """
    # The guard passes with zero problems: every always-on block reproduces its
    # frozen baseline, with the agents-md block allowed exactly the #1530
    # sanctioned substitution recorded in gen.ALWAYS_ON_SANCTIONED_EDITS.
    problems = gen.always_on_roundtrip()
    assert problems == []

    rendered_agents = next(
        a.content
        for a in gen.render_always_on()
        if a.path == "graphify/always_on/agents-md.md"
    )
    old_instruction = (
        "When the user types `/graphify`, invoke the `skill` tool with "
        '`skill: "graphify"` before doing anything else.'
    )
    new_instruction = (
        "When the user types `/graphify`, use the installed graphify skill or instructions "
        "before doing anything else."
    )
    # The registry holds the #1530 substitution plus the query-first, graph-diff
    # and section-text rules.
    assert gen.ALWAYS_ON_SANCTIONED_EDITS["_AGENTS_MD_SECTION"] == (
        (old_instruction, new_instruction),
        gen._QUERY_FIRST_EDIT,
        gen._GRAPH_DIFF_EDIT,
        gen._SECTION_EDIT,
    )
    baseline_agents = gen._always_on_constants(gen.ALWAYS_ON_BASELINE_REF)["_AGENTS_MD_SECTION"]
    # The ONLY divergences from the frozen baseline are the sanctioned edits —
    # any other byte drift would have surfaced as a problem above.
    assert old_instruction in baseline_agents
    baseline_agents = baseline_agents.replace(*gen._QUERY_FIRST_EDIT)
    old_rule, new_rule = gen._GRAPH_DIFF_EDIT
    replayed = baseline_agents.replace(old_instruction, new_instruction).replace(old_rule, new_rule)
    assert replayed.replace(*gen._SECTION_EDIT) == rendered_agents
    assert "`skill` tool" not in rendered_agents
    assert 'skill: "graphify"' not in rendered_agents


def test_extracted_constants_equal_the_packaged_always_on_files():
    """The live module constants now equal the packaged files they read at load."""
    from graphify import __main__ as mainmod

    pairs = {
        "_CLAUDE_MD_SECTION": "claude-md",
        "_AGENTS_MD_SECTION": "agents-md",
        "_GEMINI_MD_SECTION": "gemini-md",
        "_VSCODE_INSTRUCTIONS_SECTION": "vscode-instructions",
        "_ANTIGRAVITY_RULES": "antigravity-rules",
        "_KIRO_STEERING": "kiro-steering",
    }
    pkg = Path(mainmod.__file__).parent
    for const_name, basename in pairs.items():
        on_disk = (pkg / "always_on" / f"{basename}.md").read_text(encoding="utf-8")
        assert getattr(mainmod, const_name) == on_disk, const_name


def test_always_on_files_are_guarded_by_check(tmp_path):
    """A hand-edit of an always_on/*.md is caught by --check (the drift guard)."""
    platforms = gen.load_platforms()
    arts = gen.render_all(platforms)
    # The committed + expected/ snapshots match a fresh render.
    assert gen.check(arts) == [], "\n".join(gen.check(arts))
    # A mutated artifact is flagged.
    mutated = [
        gen.RenderedArtifact(a.path, a.content + "drift\n")
        if a.path == "graphify/always_on/claude-md.md"
        else a
        for a in arts
    ]
    problems = gen.check(mutated)
    assert any("always_on/claude-md.md" in p for p in problems)


# --- the per-host coverage audit (the systemic guard) --------------------------


def test_audit_coverage_passes_for_every_split_host():
    """Every split host's render single-homes its own v8 body's headings."""
    platforms = gen.load_platforms()
    for key, p in platforms.items():
        if p.bucket != "split":
            continue
        problems = gen.audit_coverage(p)
        assert problems == [], f"[{key}]\n" + "\n".join(problems)


def test_audit_reads_each_host_against_its_own_v8_body():
    """The audit baseline is the host's OWN v8 skill body, not claude's monolith.

    This is the structural fix: a per-host body, so a drop on one host surfaces.
    """
    assert gen._v8_baseline_ref("claude") == "47042beb05d1f6dd2186c0c499ae2840ce604ead:graphify/skill.md"
    assert gen._v8_baseline_ref("trae") == "47042beb05d1f6dd2186c0c499ae2840ce604ead:graphify/skill-trae.md"
    assert gen._v8_baseline_ref("vscode") == "47042beb05d1f6dd2186c0c499ae2840ce604ead:graphify/skill-vscode.md"


def test_audit_catches_an_induced_per_host_drop():
    """Re-inducing the trae regression (claude-flavored hooks) fails the audit.

    Pointing trae back at the shared CLAUDE.md hooks body drops the
    '## For native AGENTS.md integration (Trae)' heading from its render. The
    per-host audit must catch that against trae's own v8 body. The old audit
    (every host vs claude's monolith) could not see it, because claude's monolith
    never had that heading.
    """
    import dataclasses

    platforms = gen.load_platforms()
    regressed = dataclasses.replace(platforms["trae"], hooks_variant="claude-md")
    problems = gen.audit_coverage(regressed)
    assert any("native AGENTS.md integration (Trae)" in p for p in problems), problems


def test_audit_catches_a_dropped_non_allowlisted_heading():
    """A core fragment that drops a real v8 heading fails the audit.

    Guards that the audit is not a rubber stamp: a host whose v8 has a heading
    that is neither allowlisted nor present anywhere in the render must fail.
    """
    platforms = gen.load_platforms()
    trae = platforms["trae"]
    real_arts = gen.render(trae)
    # Drop the Honesty Rules heading from the rendered core to simulate a real
    # content loss, then re-run the single-home check by hand against trae's v8.
    v8_headings = gen.headings(gen._git_show(gen._v8_baseline_ref("trae")))
    assert "## Honesty Rules" in v8_headings
    by_path = {a.path: a.content for a in real_arts}
    core_no_honesty = by_path[trae.skill_dst].replace("## Honesty Rules", "## Closing notes")
    core_headings = set(gen.headings(core_no_honesty))
    allowlist = gen._audit_allowlist("trae")
    homes = [h for h in v8_headings if h == "## Honesty Rules" and h in core_headings]
    assert "## Honesty Rules" not in allowlist
    assert homes == [], "a dropped, non-allowlisted heading should have no home"


def test_git_show_validators_skip_cleanly_without_origin_v8(monkeypatch, tmp_path, capsys):
    """On a shallow checkout (no origin/v8) the validators skip with exit 0.

    CI sets fetch-depth: 0 so they run for real; this guards the fallback so a
    shallow clone gets a clear message instead of a crash.
    """
    import subprocess as sp

    repo = tmp_path / "shallow"
    repo.mkdir()
    sp.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.setattr(gen, "REPO_ROOT", repo)
    assert gen._v8_available() is False
    for flag in ("--audit-coverage", "--monolith-roundtrip", "--always-on-roundtrip"):
        assert gen.main([flag]) == 0
    out = capsys.readouterr()
    assert "SKIPPED" in out.err
    assert "fetch-depth: 0" in out.err


def test_audit_allowlist_documents_only_consolidations():
    """The allowlist holds only the wave-2/3 consolidations, nothing genuine.

    A genuine drop (trae's native AGENTS.md integration) must never be in the
    allowlist, or the guard would rubber-stamp the regression it exists to catch.
    """
    all_allowlisted = set(gen.SHARED_INTRO_ALLOWLIST)
    for hs in gen._CONSOLIDATION_ALLOWLIST.values():
        all_allowlisted |= set(hs)
    assert "## For native AGENTS.md integration (Trae)" not in all_allowlisted
    # Only the two minimal-body hosts carry per-host consolidations.
    assert set(gen._CONSOLIDATION_ALLOWLIST) == {"kilo", "vscode"}


# --- the trae / trae-cn native AGENTS.md integration fix -----------------------


def test_trae_renders_native_agents_md_integration_not_claude():
    """trae wires `graphify trae install` -> AGENTS.md, never `graphify claude install`."""
    core, refs = _platform_artifacts("trae")
    hooks = refs["hooks.md"]
    # The hooks reference carries the v8 native AGENTS.md integration section.
    assert "## For native AGENTS.md integration (Trae)" in hooks
    assert "graphify trae install" in hooks
    assert "graphify trae-cn install" in hooks
    assert "writes a `## graphify` section to the local `AGENTS.md`" in hooks
    # The claude-flavored install command must NOT appear for trae.
    assert "graphify claude install" not in hooks
    assert "native CLAUDE.md integration" not in hooks
    # The lean-core pointer names AGENTS.md, not CLAUDE.md.
    assert "## For the commit hook and native AGENTS.md integration" in core
    assert "wire graphify into a project's AGENTS.md" in core
    assert "native CLAUDE.md integration" not in core


def test_trae_dispatch_carries_the_no_pretooluse_caveat():
    """trae's B2 dispatch block restores the v8 no-PreToolUse-hook caveat."""
    core, _ = _platform_artifacts("trae")
    b2 = core[core.index("**Step B2"):core.index("Pass the extraction prompt")]
    assert "Trae does NOT support PreToolUse hooks" in b2
    assert "AGENTS.md rules are the always-on mechanism instead" in b2


def test_trae_hooks_reference_includes_the_pretooluse_note():
    """The trae hooks reference keeps the v8 PreToolUse note in full."""
    _, refs = _platform_artifacts("trae")
    hooks = refs["hooks.md"]
    assert "Unlike Claude Code, Trae does NOT support PreToolUse hooks" in hooks
    assert "Run `/graphify --update` manually after code changes" in hooks


def test_claude_flavored_hosts_keep_their_hooks_text_unchanged():
    """Hosts whose v8 shipped the claude-flavored hooks keep it (faithful to them).

    droid's v8 dispatch never had the Trae caveat and its hooks section names
    CLAUDE.md; restoring trae must not bleed into droid or any other host.
    """
    for key in ("claude", "droid", "codex", "windows", "kilo", "vscode"):
        core, refs = _platform_artifacts(key)
        hooks = refs["hooks.md"]
        assert "graphify claude install" in hooks, f"[{key}] lost the claude install command"
        assert "native CLAUDE.md integration" in hooks, f"[{key}] lost the CLAUDE.md heading"
        assert "Trae does NOT support PreToolUse hooks" not in core, f"[{key}] leaked the trae caveat"
        assert "Trae does NOT support PreToolUse hooks" not in hooks, f"[{key}] leaked the trae caveat"
        assert "## For the commit hook and native CLAUDE.md integration" in core, f"[{key}] pointer drifted"


# --- the amp native AGENTS.md integration (the 13th split host) ----------------


def test_amp_renders_native_agents_md_integration_v8_faithfully():
    """amp wires `graphify amp install` -> AGENTS.md exactly as its v8 body had it.

    amp shares the agents-md hooks variant with trae but renders its OWN wording:
    a bare "## For native AGENTS.md integration" heading (no "(Trae)" suffix),
    single-line install/uninstall commands (no trae-cn alt), and crucially NO
    PreToolUse caveat (amp's v8 never carried one).
    """
    core, refs = _platform_artifacts("amp")
    hooks = refs["hooks.md"]
    # amp's bare v8 heading and Amp-worded prose.
    assert "## For native AGENTS.md integration" in hooks
    assert "## For native AGENTS.md integration (Trae)" not in hooks
    assert "make graphify always-on in Amp sessions" in hooks
    assert "instructs Amp to check the graph" in hooks
    # amp's single-line install/uninstall, no trae-cn alt comments.
    assert "graphify amp install" in hooks
    assert "graphify amp uninstall  # remove the section" in hooks
    assert "graphify trae install" not in hooks
    assert "graphify trae-cn" not in hooks
    assert "or: graphify" not in hooks
    # No claude flavoring on amp.
    assert "graphify claude install" not in hooks
    assert "native CLAUDE.md integration" not in hooks
    # The lean-core pointer names AGENTS.md, not CLAUDE.md.
    assert "## For the commit hook and native AGENTS.md integration" in core
    assert "wire graphify into a project's AGENTS.md" in core
    assert "native CLAUDE.md integration" not in core


def test_amp_has_no_pretooluse_caveat_anywhere():
    """amp's v8 had no no-PreToolUse-hooks note, so neither its core nor hooks may.

    This is the explicit guard against injecting trae-specific wording into amp.
    The caveat belongs to trae alone; amp uses the plain task-tool-disk dispatch
    and a caveat-free AGENTS.md integration section.
    """
    core, refs = _platform_artifacts("amp")
    hooks = refs["hooks.md"]
    assert "PreToolUse" not in core, "amp leaked a PreToolUse caveat into its core"
    assert "PreToolUse" not in hooks, "amp leaked a PreToolUse caveat into its hooks reference"
    assert "Trae does NOT support" not in core
    assert "Trae does NOT support" not in hooks
    # amp's dispatch is the plain task-tool-disk block (no trae caveat line).
    b2 = core[core.index("**Step B2"):core.index("Pass the extraction prompt")]
    assert "Trae" not in b2


def test_amp_audit_coverage_passes_against_its_own_v8():
    """The per-host audit (the guard amp is the exact case for) passes for amp.

    amp was omitted from wave 3's render list, so its v8 body was never audited
    against a lean split. The audit reads origin/v8:graphify/skill-amp.md and
    confirms every heading single-homes in amp's core + references.
    """
    platforms = gen.load_platforms()
    assert gen._v8_baseline_ref("amp") == "47042beb05d1f6dd2186c0c499ae2840ce604ead:graphify/skill-amp.md"
    problems = gen.audit_coverage(platforms["amp"])
    assert problems == [], "\n".join(problems)


# --- the generic agents platform (#1432) ---------------------------------------


def test_agents_renders_its_own_agents_md_hooks_wording():
    """`agents` re-homes amp's agents-md body but with its OWN install wording.

    It shares amp's bare, caveat-free `## For native AGENTS.md integration`
    section (no `(Trae)` suffix, no PreToolUse note) but points at
    `graphify agents install` and is worded for an unspecified host.
    """
    core, refs = _platform_artifacts("agents")
    hooks = refs["hooks.md"]
    assert "## For native AGENTS.md integration" in hooks
    assert "## For native AGENTS.md integration (Trae)" not in hooks
    assert "make graphify always-on in your agent sessions" in hooks
    assert "graphify agents install" in hooks
    assert "graphify agents uninstall  # remove the section" in hooks
    # No amp/trae/claude wording leaks into the agents render.
    assert "graphify amp install" not in hooks
    assert "graphify trae" not in hooks
    assert "graphify claude install" not in hooks
    assert "PreToolUse" not in hooks and "PreToolUse" not in core
    # The lean-core pointer names AGENTS.md, not CLAUDE.md.
    assert "## For the commit hook and native AGENTS.md integration" in core
    assert "native CLAUDE.md integration" not in core


def test_agents_body_matches_amp_modulo_hooks_wording():
    """The agents skill body is amp's body verbatim (it re-homes amp's bundle).

    The two platforms differ only in the hooks reference's install/uninstall
    command wording — everything else (core, query, extraction spec, the other
    six references) is byte-identical, which is why agents audits cleanly against
    amp's v8 baseline.
    """
    platforms = gen.load_platforms()
    amp = {a.path.rsplit("/", 1)[-1]: a.content for a in gen.render(platforms["amp"])}
    agents = {a.path.rsplit("/", 1)[-1]: a.content for a in gen.render(platforms["agents"])}
    # The lean-core skill body is identical (frontmatter + steps, no hooks ref).
    assert amp["skill-amp.md"] == agents["skill-agents.md"]
    # Every reference except hooks.md is byte-identical.
    for name in amp:
        if name in ("skill-amp.md", "hooks.md"):
            continue
        assert amp[name] == agents[name], f"{name} drifted between amp and agents"
    assert amp["hooks.md"] != agents["hooks.md"]


def test_agents_audit_baseline_is_amps_v8_body():
    """`agents` is a post-v8 platform, so its audit baseline is amp's v8 body."""
    platforms = gen.load_platforms()
    assert gen._v8_baseline_ref("agents") == "47042beb05d1f6dd2186c0c499ae2840ce604ead:graphify/skill-amp.md"
    problems = gen.audit_coverage(platforms["agents"])
    assert problems == [], "\n".join(problems)


def test_semantic_cache_calls_pass_prompt_file_for_every_split_host():
    """#1939: a skill's cache read and write must both name the extraction prompt
    they use, or the run replays entries produced by an older prompt (the read) /
    strands its results where the next read won't look (the write).

    Locked per host because the two calls live ~80 lines apart in the rendered
    body: adding the argument to one and not the other silently disables the
    cache rather than failing loudly. The monolith hosts (aider, devin) inline
    their prompt instead of shipping references/extraction-spec.md and are
    deliberately excluded — they have no spec path to point at.
    """
    platforms = gen.load_platforms()
    arts = gen.render_all(platforms)
    bodies = [a for a in arts
              if "check_semantic_cache(" in a.content
              and "references/extraction-spec.md" in a.content]
    assert bodies, "no rendered split-host skill body calls check_semantic_cache"
    for a in bodies:
        for call in ("check_semantic_cache(", "save_semantic_cache("):
            line = next(ln for ln in a.content.splitlines() if call in ln and "import" not in ln)
            assert "prompt_file='SPEC_PATH'" in line, (
                f"{a.path}: {call} must pass prompt_file so entries are attributed "
                f"to the extraction prompt (#1939) — got: {line.strip()}"
            )
        # The placeholder is inert unless the body tells the agent what to substitute.
        assert "SPEC_PATH below is the **absolute** path" in a.content, a.path


def test_windows_skill_writes_marker_files_without_a_bom():
    """The Windows bootstrap must not write the sidecar markers with a BOM (#3028).

    `Out-File -Encoding utf8` always emits EF BB BF on Windows PowerShell 5.1 --
    `utf8NoBOM` only exists from PowerShell 6 -- and `-NoNewline` does nothing about
    it. The BOM then rode into `.graphify_python` / `.graphify_root`, so every
    post-commit rebuild died with WinError 123 while `hook install` and `hook status`
    both still reported success. The readers now decode with `utf-8-sig`; this keeps
    the writer from producing the BOM in the first place.
    """
    core, _ = _platform_artifacts("windows")
    for marker in (".graphify_python", ".graphify_root"):
        assert f"Out-File -FilePath graphify-out\\{marker} -Encoding utf8" not in core, (
            f"the windows render still writes {marker} with a BOM-emitting Out-File"
        )
        assert f"WriteAllText((Join-Path $PWD 'graphify-out\\{marker}')" in core, (
            f"{marker} must be written through WriteAllText with a BOM-less encoding"
        )
    assert "New-Object System.Text.UTF8Encoding $false" in core, \
        "the BOM-less encoding object must be constructed in the windows render"


# --- #2225: a partly-read file must never be a permanent, silent loss ----------
#
# The skill path hands files to subagents, and the Read tool caps a single call at
# 2000 lines WITHOUT reporting truncation. A subagent that reads only the head of
# a long file still writes a well-formed chunk, so "chunk exists and parses" said
# nothing about coverage. Because build_merge replaces a re-extracted file's
# nodes, the unread tail was not merely missed: it was deleted, the run reported
# success, and the manifest recorded the file as done so no later run retried it.
#
# These tests execute the emitted python rather than matching its source, per the
# #2126/#2641 convention that static assertions gave this class of bug no coverage.


def _python_step_bodies(core: str) -> list[str]:
    """Every inline python body in a rendered core, unescaped from the bash fence."""
    bodies: list[str] = []
    current: list[str] | None = None
    for line in core.split("\n"):
        if line == gen._PY_INVOKE_POSIX:
            current = []
        elif current is not None and line == '"':
            bodies.append("\n".join(gen._unescape_bash_dq(x) for x in current))
            current = None
        elif current is not None:
            current.append(line)
    return bodies


def _step_body(core: str, marker: str) -> str:
    """The one inline python body containing `marker`."""
    hits = [b for b in _python_step_bodies(core) if marker in b]
    assert len(hits) == 1, f"expected exactly one step body containing {marker!r}, got {len(hits)}"
    return hits[0]


def _substituted(body: str, root: Path) -> str:
    """Apply the substitution the skill still asks the agent to make (SPEC_PATH),
    and simulate Step 1 writing the trusted scan root to .graphify_root, which the
    blocks read for INPUT_PATH since #4762 (callers chdir to ``root`` so the
    relative ``graphify-out/.graphify_root`` resolves there)."""
    spec = root / "extraction-spec.md"
    spec.write_text("extraction prompt fixture\n", encoding="utf-8")
    out = root / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)
    (out / ".graphify_root").write_text(str(root), encoding="utf-8")
    return body.replace("'SPEC_PATH'", repr(str(spec)))


def _write_chunk(out_dir: Path, payload: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / ".graphify_chunk_01.json").write_text(
        __import__("json").dumps(payload), encoding="utf-8"
    )


def test_extraction_specs_demand_complete_reads_and_report_coverage():
    """Every host's subagent prompt states the Read cap and asks for coverage.

    Every spec variant must carry it: the compact prompt ships to codex, its
    disk-writing twin to claw/kiro/pi, the verbose one everywhere else, so
    fixing only one leaves hosts silently half-reading files.
    """
    platforms = gen.load_platforms()
    seen_variants = set()
    for key, platform in sorted(platforms.items()):
        if platform.bucket != "split":
            continue
        spec = _platform_artifacts(key)[1]["extraction-spec.md"]
        seen_variants.add(platform.extraction)
        assert "COMPLETELY" in spec, f"[{key}] the prompt never asks for a complete read"
        assert "2000 lines" in spec, f"[{key}] the prompt never states the Read tool's cap"
        assert "coverage" in spec, f"[{key}] the prompt never asks for a coverage report"
        # The contract must be in the schema the subagent emits, not only the prose.
        assert '"coverage":{' in spec, f"[{key}] the emitted schema carries no coverage field"
    assert seen_variants == {"verbose", "compact", "compact-disk"}, (
        "this test must cover every spec variant, not just one"
    )


def test_extraction_spec_writes_chunk_path_when_dispatch_passes_one():
    """A host whose dispatch substitutes CHUNK_PATH must get a spec that writes it.

    claw/kiro/pi dispatch says "have it write the result to CHUNK_PATH", but
    they used to ship the compact spec, which never named CHUNK_PATH — so a
    subagent following the prompt verbatim returned JSON inline and Step B3
    found no chunk file. Codex is the inverse: its workers return JSON and the
    orchestrator writes the file, so its spec must not ask for a write.
    """
    platforms = gen.load_platforms()
    for key, platform in sorted(platforms.items()):
        if platform.bucket != "split":
            continue
        core = _platform_artifacts(key)[0]
        spec = _platform_artifacts(key)[1]["extraction-spec.md"]
        if "CHUNK_PATH must be an **absolute** path" in core:
            assert "and CHUNK_PATH)" in spec, f"[{key}] spec omits CHUNK_PATH from its substitutions"
            assert spec.rstrip().endswith("CHUNK_PATH\n```"), (
                f"[{key}] spec never tells the subagent to write its JSON to CHUNK_PATH"
            )
        if "return the JSON inline" in core:
            assert "CHUNK_PATH" not in spec, f"[{key}] spec asks for a CHUNK_PATH the dispatch never passes"


def test_core_bounds_semantic_chunks_by_lines_as_well_as_file_count():
    """Step B1 caps a chunk by total lines, and long files get a chunk to themselves.

    File-count-only chunking is half the bug: a 25-file chunk also dilutes
    attention, which is how a 590-line plan came back with zero nodes.
    """
    core, _ = _platform_artifacts("claude")
    b1 = core.split("**Step B1 - Split into chunks**")[1].split("**Step B2")[0]
    assert "20-25 files" in b1, "the file-count bound was dropped from Step B1"
    assert "6000 total lines" in b1, "Step B1 lost the total-lines bound"
    assert "2000 lines gets a chunk to itself" in b1, (
        "a file past the Read cap must be dispatched alone"
    )


def test_coverage_check_flags_a_partly_read_file_and_clears_a_complete_one(
    tmp_path, capsys, monkeypatch
):
    """Run the Step B3.5 coverage script: a short read is named, a full read is not."""
    monkeypatch.chdir(tmp_path)  # the emitted bodies address graphify-out/ relatively
    core, _ = _platform_artifacts("claude")
    body = _substituted(_step_body(core, "covered[src] = max("), tmp_path)
    out = tmp_path / "graphify-out"

    doc = tmp_path / "big.md"
    doc.write_text("\n".join(f"line {i}" for i in range(1, 51)), encoding="utf-8")
    whole = tmp_path / "small.md"
    whole.write_text("\n".join(f"line {i}" for i in range(1, 11)), encoding="utf-8")

    # big.md was only read to line 10 of 50; small.md was read to its end.
    _write_chunk(out, {"coverage": {str(doc): 10, str(whole): 10}, "nodes": []})
    exec(compile(body, "step-b35", "exec"), {"__name__": "__main__"})
    printed = capsys.readouterr().out
    assert "WARNING" in printed and "partly read" in printed, printed
    assert "read 10 of 50 lines" in printed, printed
    flagged = (out / ".graphify_partial.txt").read_text(encoding="utf-8").splitlines()
    assert flagged == [str(doc)], f"only the partly-read file may be flagged, got {flagged}"

    # Now report the full length for big.md: nothing is flagged and the warning clears.
    _write_chunk(out, {"coverage": {str(doc): 50, str(whole): 10}, "nodes": []})
    exec(compile(body, "step-b35", "exec"), {"__name__": "__main__"})
    printed = capsys.readouterr().out
    assert "Coverage OK" in printed, printed
    assert (out / ".graphify_partial.txt").read_text(encoding="utf-8") == ""


def test_a_partly_read_file_is_cached_as_a_miss_so_the_next_update_retries_it(
    tmp_path, capsys, monkeypatch
):
    """The whole point: a flagged file must come BACK as uncached on the next run.

    Asserting the partial list is not enough - the loss was permanent because the
    file was served from cache forever. Drive the real cache: save with the flagged
    file named partial, then read it back the way Step B0 does and require it to be
    re-dispatched, while the fully-read file still hits.
    """
    import json as _json

    from graphify.cache import check_semantic_cache

    monkeypatch.chdir(tmp_path)  # the emitted bodies address graphify-out/ relatively
    core, _ = _platform_artifacts("claude")
    body = _substituted(_step_body(core, "partial_source_files=partial"), tmp_path)
    out = tmp_path / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)

    short, whole = tmp_path / "short.md", tmp_path / "whole.md"
    short.write_text("a\n" * 50, encoding="utf-8")
    whole.write_text("b\n" * 10, encoding="utf-8")
    (out / ".graphify_uncached.txt").write_text(f"{short}\n{whole}\n", encoding="utf-8")
    (out / ".graphify_partial.txt").write_text(f"{short}\n", encoding="utf-8")
    (out / ".graphify_semantic_new.json").write_text(
        _json.dumps({
            "nodes": [
                {"id": "short_head", "label": "Head", "file_type": "document",
                 "source_file": str(short)},
                {"id": "whole_all", "label": "Whole", "file_type": "document",
                 "source_file": str(whole)},
            ],
            "edges": [], "hyperedges": [],
        }),
        encoding="utf-8",
    )

    exec(compile(body, "step-b3-cache", "exec"), {"__name__": "__main__"})
    assert "1 left partial for retry" in capsys.readouterr().out, (
        "the cache write must report that a file was left partial"
    )

    spec = tmp_path / "extraction-spec.md"
    _, _, _, uncached = check_semantic_cache(
        [str(short), str(whole)], root=tmp_path, prompt_file=spec
    )
    assert [Path(u).name for u in uncached] == ["short.md"], (
        f"the partly-read file must be re-dispatched, uncached={uncached}"
    )


def test_step4_skill_honors_force_flag_on_shrink(tmp_path, capsys, monkeypatch):
    """#4777: Step 4 must pass force=IS_FORCE to to_json so --force allows shrinking."""
    import json as _json
    import networkx as _nx
    from graphify.export import to_json

    monkeypatch.chdir(tmp_path)
    core, _ = _platform_artifacts("claude")
    assert "force=IS_FORCE" in core
    assert "IS_FORCE" in core

    body = _substituted(_step_body(core, "wrote = to_json(G, communities, 'graphify-out/graph.json', force=IS_FORCE)"), tmp_path)
    out = tmp_path / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)

    # Seed an existing graph with 50 nodes
    big = _nx.Graph()
    for i in range(50):
        big.add_node(f"n{i}", label=f"n{i}", source_file=f"f{i}.py", file_type="code")
    to_json(big, {0: list(big.nodes)}, str(out / "graph.json"))

    # Prepare extraction and detect fixtures with only 10 nodes (intentional shrink)
    small_nodes = [{"id": f"n{i}", "label": f"n{i}", "source_file": f"f{i}.py", "file_type": "code"} for i in range(10)]
    (out / ".graphify_extract.json").write_text(_json.dumps({"nodes": small_nodes, "edges": [], "hyperedges": []}), encoding="utf-8")
    (out / ".graphify_detect.json").write_text(_json.dumps({"files": {"code": [f"f{i}.py" for i in range(10)]}, "total_files": 10, "total_words": 100}), encoding="utf-8")

    # 1. When IS_FORCE is False, Step 4 must refuse to shrink and raise SystemExit(1)
    body_no_force = (
        body.replace("IS_DIRECTED", "False").replace("IS_FORCE", "False").replace("IS_NO_CLUSTER", "False")
    )
    with pytest.raises(SystemExit) as exc_info:
        exec(compile(body_no_force, "step-4-no-force", "exec"), {"__name__": "__main__"})
    assert exc_info.value.code == 1
    assert "refused to shrink" in capsys.readouterr().out

    # 2. When IS_FORCE is True, Step 4 must overwrite and succeed
    body_force = (
        body.replace("IS_DIRECTED", "False").replace("IS_FORCE", "True").replace("IS_NO_CLUSTER", "False")
    )
    exec(compile(body_force, "step-4-force", "exec"), {"__name__": "__main__"})
    out_text = capsys.readouterr().out
    assert "Graph: 10 nodes" in out_text
    assert (out / "GRAPH_REPORT.md").exists()
    persisted = _json.loads((out / "graph.json").read_text(encoding="utf-8"))
    assert len(persisted["nodes"]) == 10

    # 3. Subsequent Step 5 re-export succeeds because graph.json was updated
    step5_body = _substituted(_step_body(core, "labels = LABELS_DICT"), tmp_path)
    step5_exec = step5_body.replace("IS_DIRECTED", "False").replace("LABELS_DICT", "{0: 'Test Community'}")
    exec(compile(step5_exec, "step-5-exec", "exec"), {"__name__": "__main__"})
    assert "Report updated with community labels" in capsys.readouterr().out
    persisted5 = _json.loads((out / "graph.json").read_text(encoding="utf-8"))
    assert len(persisted5["nodes"]) == 10
    assert persisted5["nodes"][0]["community_name"] == "Test Community"


# --- #2225 follow-up: a file the subagent never reported is unread, not complete ---
#
# Step B3.5 compares REPORTED counts with real length, so a file with no coverage
# entry passed it: a subagent that never opened a file could still emit nodes for
# it, guessed from its name, and those nodes were cached and stamped as complete.
# Step B3.5 now also treats a missing (or 0) entry as unread: it drops what the
# chunks attribute to that file by source_file and flags it partial so it is retried
# (graphify.cache.drop_unreported_chunk_sources).

def _unreported_fixture(tmp_path: Path) -> dict:
    """A chunk where read.md was read, never.md/zero.md were not, plus edge cases."""
    import json as _json

    out = tmp_path / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)
    files = {
        "read": tmp_path / "read.md",
        "never": tmp_path / "never.md",
        "zero": tmp_path / "zero.md",
        "empty": tmp_path / "empty.md",
        "pic": tmp_path / "pic.png",
    }
    files["read"].write_text("r\n" * 10, encoding="utf-8")
    files["never"].write_text("n\n" * 20, encoding="utf-8")
    files["zero"].write_text("z\n" * 5, encoding="utf-8")
    files["empty"].write_text("", encoding="utf-8")
    files["pic"].write_bytes(b"\x89PNG")
    deleted = tmp_path / "deleted.md"  # dispatched, then deleted before Step B3 ran
    dispatched = [files[k] for k in ("read", "never", "zero", "empty", "pic")] + [deleted]
    (out / ".graphify_uncached.txt").write_text(
        "\n".join(str(p) for p in dispatched), encoding="utf-8"
    )

    def node(node_id, src):
        return {"id": node_id, "label": node_id, "file_type": "document", "source_file": str(src)}

    def edge(s, t, src):
        return {"source": s, "target": t, "relation": "references", "confidence": "INFERRED",
                "confidence_score": 0.75, "source_file": str(src)}

    def hyper(hid, ids, src):
        return {"id": hid, "label": hid, "nodes": ids, "relation": "form",
                "confidence": "INFERRED", "confidence_score": 0.75, "source_file": str(src)}

    r, n, z, p = files["read"], files["never"], files["zero"], files["pic"]
    _write_chunk(out, {
        "nodes": [
            node("read_a", r),
            node("shared", r),          # the same deterministic id minted by a read file...
            node("shared", n),          # ...and by an unread one: the read copy must survive
            node("never_guess", n),
            node("zero_guess", z),
            node("pic_p", p),
        ],
        "edges": [
            edge("read_a", "never_guess", r),   # points at a dropped node -> dropped
            edge("read_a", "shared", r),        # the shared id survives -> kept
            edge("read_a", "pic_p", n),         # guessed by the unread file -> dropped
            edge("read_a", "src_main_run", r),  # an AST node outside the chunks -> kept
        ],
        "hyperedges": [
            hyper("h_zero", ["read_a", "zero_guess", "pic_p"], r),  # touches a dropped node
            hyper("h_kept", ["read_a", "shared", "pic_p"], r),
            hyper("h_never", ["read_a", "shared", "pic_p"], n),     # attributed to an unread file
        ],
        "coverage": {str(r): 10, str(z): 0},
        "input_tokens": 0, "output_tokens": 0,
    })
    # Part A's AST output: never.md also guessed the code id src_lib_util, so read.md's
    # edge to that real AST node must survive even though never.md's copy is dropped.
    (out / ".graphify_ast.json").write_text(_json.dumps({"nodes": [
        {"id": "src_main_run", "label": "run", "file_type": "code", "source_file": "src/main.py"},
        {"id": "src_lib_util", "label": "util", "file_type": "code", "source_file": "src/lib.py"},
    ], "edges": []}), encoding="utf-8")
    d = _json.loads((out / ".graphify_chunk_01.json").read_text(encoding="utf-8"))
    d["nodes"].append(node("src_lib_util", n))
    d["edges"].append(edge("read_a", "src_lib_util", r))
    (out / ".graphify_chunk_01.json").write_text(_json.dumps(d), encoding="utf-8")
    files["chunk"] = out / ".graphify_chunk_01.json"
    files["out"] = out
    return files


def test_drop_unreported_chunk_sources_drops_by_source_file_and_returns_unread(tmp_path):
    """The library helper: unread files found, their items dropped, read files untouched."""
    import json as _json

    from graphify.cache import drop_unreported_chunk_sources

    f = _unreported_fixture(tmp_path)
    unread, dropped = drop_unreported_chunk_sources(f["out"], tmp_path)
    assert unread == [str(f["never"]), str(f["zero"])], (
        f"only unread files may be returned (not the image, the empty or the deleted file), got {unread}"
    )
    assert dropped == 8, dropped  # 4 nodes, 2 edges, 2 hyperedges

    d = _json.loads(f["chunk"].read_text(encoding="utf-8"))
    kept_nodes = sorted((n["id"], Path(n["source_file"]).name) for n in d["nodes"])
    assert kept_nodes == [("pic_p", "pic.png"), ("read_a", "read.md"), ("shared", "read.md")], kept_nodes
    assert sorted((e["source"], e["target"]) for e in d["edges"]) == [
        ("read_a", "shared"), ("read_a", "src_lib_util"), ("read_a", "src_main_run"),
    ], d["edges"]
    assert [h["id"] for h in d["hyperedges"]] == ["h_kept"], d["hyperedges"]

    # Idempotent: a second call finds the same files and drops nothing more.
    assert drop_unreported_chunk_sources(f["out"], tmp_path) == (unread, 0)


def test_drop_unreported_chunk_sources_without_a_dispatch_list_is_a_no_op(tmp_path):
    """No .graphify_uncached.txt (nothing dispatched): nothing is unread, nothing is touched."""
    from graphify.cache import drop_unreported_chunk_sources

    f = _unreported_fixture(tmp_path)
    (f["out"] / ".graphify_uncached.txt").unlink()
    before = f["chunk"].read_bytes()
    assert drop_unreported_chunk_sources(f["out"], tmp_path) == ([], 0)
    assert f["chunk"].read_bytes() == before


def test_drop_unreported_chunk_sources_ignores_chunks_without_a_coverage_contract(tmp_path):
    """No chunk reports coverage at all (an older producer): nothing is judged or dropped."""
    import json as _json

    from graphify.cache import drop_unreported_chunk_sources

    f = _unreported_fixture(tmp_path)
    d = _json.loads(f["chunk"].read_text(encoding="utf-8"))
    del d["coverage"]
    f["chunk"].write_text(_json.dumps(d), encoding="utf-8")
    before = f["chunk"].read_bytes()
    assert drop_unreported_chunk_sources(f["out"], tmp_path) == ([], 0)
    assert f["chunk"].read_bytes() == before


def test_drop_unreported_chunk_sources_leaves_a_chunk_without_coverage_unjudged(tmp_path):
    """Mixed run: a second chunk that wrote no coverage map keeps its files' items."""
    import json as _json

    from graphify.cache import drop_unreported_chunk_sources

    f = _unreported_fixture(tmp_path)
    other = tmp_path / "other.md"
    other.write_text("o\n" * 8, encoding="utf-8")
    with (f["out"] / ".graphify_uncached.txt").open("a", encoding="utf-8") as fh:
        fh.write(f"\n{other}")
    second = f["out"] / ".graphify_chunk_02.json"
    second.write_text(_json.dumps({
        "nodes": [{"id": "other_x", "label": "x", "file_type": "document", "source_file": str(other)}],
        "edges": [], "hyperedges": [],
    }), encoding="utf-8")

    unread, _ = drop_unreported_chunk_sources(f["out"], tmp_path)
    assert str(other) not in unread, unread
    assert unread == [str(f["never"]), str(f["zero"])], unread
    assert [n["id"] for n in _json.loads(second.read_text(encoding="utf-8"))["nodes"]] == ["other_x"]


def test_coverage_step_flags_unreported_files_alongside_partly_read_ones(tmp_path, capsys, monkeypatch):
    """Run the rendered Step B3.5: one write holds both kinds of flag, each once."""
    import json as _json

    monkeypatch.chdir(tmp_path)  # the emitted bodies address graphify-out/ relatively
    core, _ = _platform_artifacts("claude")
    body = _substituted(_step_body(core, "covered[src] = max("), tmp_path)
    f = _unreported_fixture(tmp_path)
    d = _json.loads(f["chunk"].read_text(encoding="utf-8"))
    d["coverage"][str(f["read"])] = 4  # read.md was only partly read (4 of 10 lines)
    f["chunk"].write_text(_json.dumps(d), encoding="utf-8")

    exec(compile(body, "step-b35", "exec"), {"__name__": "__main__"})
    printed = capsys.readouterr().out
    assert "2 file(s) reported no coverage" in printed, printed
    assert "read 4 of 10 lines" in printed, printed
    flagged = (f["out"] / ".graphify_partial.txt").read_text(encoding="utf-8").splitlines()
    # zero.md is both short (0 of 5) and unread: it must appear once.
    assert sorted(flagged) == sorted(str(f[k]) for k in ("read", "never", "zero")), flagged
    assert len(flagged) == len(set(flagged)), f"a file was flagged twice: {flagged}"


def test_an_unreported_file_is_retried_instead_of_cached_as_complete(tmp_path, capsys, monkeypatch):
    """End to end through the real merge and cache steps: the unread files come back as misses.

    Before this, the never-opened file's guessed nodes were merged, cached as a complete
    entry and served from the cache on every later --update.
    """
    from graphify.cache import check_semantic_cache

    monkeypatch.chdir(tmp_path)
    core, _ = _platform_artifacts("claude")
    markers = ("covered[src] = max(", "Merged {len(chunks)} chunks", "partial_source_files=partial")
    f = _unreported_fixture(tmp_path)
    for marker in markers:
        body = _substituted(_step_body(core, marker), tmp_path)
        exec(compile(body, marker, "exec"), {"__name__": "__main__"})
    assert "2 left partial for retry" in capsys.readouterr().out

    spec = tmp_path / "extraction-spec.md"
    _, _, _, uncached = check_semantic_cache(
        [str(f["read"]), str(f["never"]), str(f["zero"])], root=tmp_path, prompt_file=spec
    )
    assert sorted(Path(u).name for u in uncached) == ["never.md", "zero.md"], (
        f"never-read files must be re-dispatched and the read one must hit, uncached={uncached}"
    )


def test_extraction_specs_require_a_coverage_entry_for_every_file():
    """Both spec variants ask for an entry per file, 0 for unopened, and pages for a PDF."""
    platforms = gen.load_platforms()
    seen_variants = set()
    for key, platform in sorted(platforms.items()):
        if platform.bucket != "split":
            continue
        spec = _platform_artifacts(key)[1]["extraction-spec.md"]
        seen_variants.add(platform.extraction)
        assert "EVERY" in spec and "never opened" in spec, f"[{key}] no entry rule for unopened files"
        assert "never derive" in spec.lower(), f"[{key}] no rule against nodes from file names"
        assert "PDF" in spec, f"[{key}] no coverage unit for files read as pages"
    assert seen_variants == {"verbose", "compact", "compact-disk"}, (
        "this test must cover every spec variant, not just one"
    )


def test_step4_skill_honors_no_cluster_flag(tmp_path, capsys, monkeypatch):
    """#1619 C1: --no-cluster must actually skip clustering in Step 4.

    Step 2 already suggests --no-cluster for a flat corpus, but until now Step 4
    called cluster(G) unconditionally regardless of the flag, so it was a ghost
    flag the skill referenced but could not act on. Step 4 now branches on
    IS_NO_CLUSTER to build a single "Full Corpus" placeholder community instead,
    and Step 5 (labeling) is skipped when there is nothing but that placeholder
    to label.
    """
    import json as _json

    monkeypatch.chdir(tmp_path)
    core, _ = _platform_artifacts("claude")
    assert "--no-cluster" in core
    assert "if IS_NO_CLUSTER:" in core
    assert "communities = {0: list(G.nodes())}" in core
    assert "Skip this step entirely if `--no-cluster` was given in Step 4" in core

    body = _substituted(
        _step_body(core, "wrote = to_json(G, communities, 'graphify-out/graph.json', force=IS_FORCE)"),
        tmp_path,
    )
    out = tmp_path / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)
    nodes = [{"id": f"n{i}", "label": f"n{i}", "source_file": f"f{i}.py", "file_type": "code"} for i in range(6)]
    (out / ".graphify_extract.json").write_text(_json.dumps({"nodes": nodes, "edges": [], "hyperedges": []}), encoding="utf-8")
    (out / ".graphify_detect.json").write_text(
        _json.dumps({"files": {"code": [f"f{i}.py" for i in range(6)]}, "total_files": 6, "total_words": 60}),
        encoding="utf-8",
    )

    # IS_NO_CLUSTER=True must skip cluster() and build exactly one placeholder
    # community covering every node (verified via the analysis sidecar Step 4
    # writes; Step 4 doesn't stamp community_name onto graph.json -- only the
    # curated Step 5 re-export does, and --no-cluster skips Step 5 entirely).
    body_no_cluster = (
        body.replace("IS_DIRECTED", "False").replace("IS_FORCE", "False").replace("IS_NO_CLUSTER", "True")
    )
    exec(compile(body_no_cluster, "step-4-no-cluster", "exec"), {"__name__": "__main__"})
    out_text = capsys.readouterr().out
    assert "1 communities" in out_text, f"--no-cluster must yield exactly one community, got: {out_text!r}"
    analysis = _json.loads((out / ".graphify_analysis.json").read_text(encoding="utf-8"))
    assert set(analysis["communities"].keys()) == {"0"}
    assert sorted(analysis["communities"]["0"]) == sorted(n["id"] for n in nodes), (
        "--no-cluster's single community must cover every node"
    )

    # IS_NO_CLUSTER=False must still run the real clustering path.
    body_clustered = (
        body.replace("IS_DIRECTED", "False").replace("IS_FORCE", "True").replace("IS_NO_CLUSTER", "False")
    )
    exec(compile(body_clustered, "step-4-clustered", "exec"), {"__name__": "__main__"})
    out_text = capsys.readouterr().out
    assert "Graph: 6 nodes" in out_text


def test_step1_install_has_a_failure_gate():
    """#1619 B4: a failed install must stop with an actionable error, not fall
    through and write a broken interpreter path.

    Previously, if both the uv/pip install attempts failed, Step 1 still wrote
    whatever PYTHON (or $GRAPHIFY_PYTHON) pointed at into .graphify_python and
    moved on silently -- every later step then failed far from the real cause.
    Step 1 now re-checks the import right after the install attempt and exits
    with a message naming both install commands.
    """
    platforms = gen.load_platforms()
    claude_core, _ = _platform_artifacts("claude")
    windows_core, _ = _platform_artifacts("windows")
    aider_body = gen.render(platforms["aider"])[0].content
    devin_body = gen.render(platforms["devin"])[0].content

    for key, body in (
        ("claude", claude_core),
        ("aider", aider_body),
        ("devin", devin_body),
    ):
        lines = body.splitlines()
        install_block = [
            i for i, l in enumerate(lines)
            if "pip install graphifyy -q --break-system-packages" in l
        ]
        assert install_block, f"[{key}] could not locate the pip install fallback line"
        gate_lines = [i for i, l in enumerate(lines) if "could not install or locate a Python interpreter" in l]
        write_lines = [
            i for i, l in enumerate(lines)
            if "open('graphify-out/.graphify_python', 'w'" in l
        ]
        assert gate_lines, f"[{key}] missing the actionable install-failure error"
        assert write_lines, f"[{key}] could not locate the .graphify_python write"
        assert install_block[0] < gate_lines[0] < write_lines[0], (
            f"[{key}] failure gate must run after the install attempt and before "
            "the interpreter path is persisted"
        )
        assert "exit 1" in body
        assert "stop and tell the user what happened - do not proceed to Step 2" in body

    # PowerShell (windows) uses the $GRAPHIFY_PYTHON null-check form instead.
    assert "if (-not $GRAPHIFY_PYTHON) {" in windows_core
    assert "could not install or locate a Python interpreter with graphify" in windows_core
    w_lines = windows_core.splitlines()
    w_gate = next(i for i, l in enumerate(w_lines) if "could not install or locate a Python interpreter" in l)
    w_save = next(i for i, l in enumerate(w_lines) if "Save interpreter path" in l)
    assert w_gate < w_save, "[windows] failure gate must run before the interpreter path is saved"


def test_update_backup_precedes_merge_and_diff():
    """#1619 C4: the pre-merge backup must be instructed before the merge block
    and the diff block that reads it, not after both.

    The backup line ("Before the merge step...") used to appear after the
    merge block AND the diff block that consumes .graphify_old.json, so an
    agent executing top to bottom never created the backup before the merge
    ran -- the diff's `if old_data:` then silently no-opped on every update.
    """
    platforms = gen.load_platforms()
    _, claude_refs = _platform_artifacts("claude")
    aider_body = gen.render(platforms["aider"])[0].content
    devin_body = gen.render(platforms["devin"])[0].content

    # Each body's actual merge-execution line differs: the shared reference
    # uses build_merge(); the monoliths inline a simpler NetworkX G.update().
    bodies = {
        "claude/update.md": (claude_refs["update.md"], "from graphify.build import build_merge"),
        "aider": (aider_body, "G_existing.update(G_new)"),
        "devin": (devin_body, "G_existing.update(G_new)"),
    }
    for key, (body, merge_anchor) in bodies.items():
        lines = body.splitlines()
        backup_i = next(
            i for i, l in enumerate(lines) if l.strip().startswith("Before the merge step below")
        )
        merge_i = next(i for i, l in enumerate(lines) if merge_anchor in l)
        diff_i = next(
            i for i, l in enumerate(lines) if "graphify_old.json').read_text(" in l or ".graphify_old.json').read_text(" in l
        )
        assert backup_i < merge_i < diff_i, (
            f"[{key}] backup instruction (line {backup_i}) must precede both the "
            f"merge block (line {merge_i}) and the diff block (line {diff_i})"
        )
        # The trailing cleanup line no longer doubles as the backup instruction.
        assert "Clean up the backup after:" in body
        assert "Before the merge step, save the old graph:" not in body


def test_no_unquoted_interpreter_cat_substitution_anywhere():
    """#1619 B5: every $(cat .../.graphify_python) invocation must be quoted.

    Unquoted, an interpreter path containing a space (e.g. a venv under a
    directory with a space in its name) word-splits into multiple arguments
    and fails to exec. Every call site, and the prose line describing the
    substitution, must use the quoted "$(cat ...)" form.
    """
    import re

    platforms = gen.load_platforms()
    unquoted_pattern = re.compile(r'(?<!")\$\(cat graphify-out/\.graphify_python\)')
    for art in gen.render_all(platforms):
        assert not unquoted_pattern.search(art.content), (
            f"{art.path}: found an unquoted $(cat graphify-out/.graphify_python) substitution"
        )


def _first_interpreter_fence(content):
    lines = content.splitlines()
    fence_start = None
    for i, line in enumerate(lines):
        if line.strip().startswith("```"):
            if fence_start is None:
                fence_start = i
                continue
            block = lines[fence_start + 1 : i]
            fence_start = None
            if any("cat graphify-out/.graphify_python" in bline for bline in block):
                return "\n".join(block)
    return None


def test_interpreter_substitution_runs_through_a_space_in_the_path(tmp_path):
    """#1619 B5 runtime check: the quoted substitution must actually exec when
    the saved interpreter path contains a space, not just satisfy the static
    quoting regex above (a reviewer reproduced the unquoted failure on a real
    venv path with a space in it).
    """
    import stat
    import subprocess

    stub_dir = tmp_path / "my env" / "bin"
    stub_dir.mkdir(parents=True)
    stub = stub_dir / "python"
    stub.write_text("#!/bin/sh\necho STUB_RAN\n", encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    platforms = gen.load_platforms()
    checked = 0
    for i, art in enumerate(gen.render_all(platforms)):
        block = _first_interpreter_fence(art.content)
        if block is None:
            continue
        workdir = tmp_path / f"work{i}"
        (workdir / "graphify-out").mkdir(parents=True)
        (workdir / "graphify-out" / ".graphify_python").write_text(str(stub), encoding="utf-8")
        result = subprocess.run(
            ["bash", "-c", block],
            cwd=workdir,
            capture_output=True,
            text=True,
        )
        produced = result.stdout
        for written in workdir.rglob("*"):
            if written.is_file() and written != stub:
                produced += written.read_text(encoding="utf-8", errors="replace")
        assert "STUB_RAN" in produced, (
            f"{art.path}: interpreter substitution did not survive a space in the path "
            f"(stdout={result.stdout!r} stderr={result.stderr!r})"
        )
        checked += 1
    assert checked > 0, "no rendered artifact contained an interpreter substitution block"
