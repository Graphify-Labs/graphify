"""skillgen: render graphify's committed skill artifacts from edited fragments.

Build-time only. Nothing here ships in the wheel. Fragments under
``tools/skillgen/fragments/`` are the single source of truth a human edits; the
files under ``graphify/skill*.md`` and ``graphify/skills/<platform>/references/``
are generated, committed artifacts. This module renders those artifacts and
guards them against drift.

Usage (from the repo root)::

    python -m tools.skillgen                 # regen every platform's artifacts
    python -m tools.skillgen --platform claude
    python -m tools.skillgen --check         # byte-diff render vs committed + expected/, exit 1 on drift
    python -m tools.skillgen --audit-coverage# per host: assert every heading of that host's own v8 body single-homes in its render
    python -m tools.skillgen --schema-singleton  # assert the file_type enum is byte-identical everywhere
    python -m tools.skillgen --monolith-roundtrip# assert each monolith == v8 modulo the enum unification
    python -m tools.skillgen --always-on-roundtrip# assert each always_on/*.md reproduces its former constant
    python -m tools.skillgen --bless         # rewrite expected/ from the current render

The render is idempotent: the core template's per-platform slots are filled in a
fixed order, the reference index is sorted by name, output is LF-newline, and no
timestamp or version is ever written into a generated file.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections import Counter
try:
    import tomllib  # Python 3.11+ stdlib
except ModuleNotFoundError:  # Python 3.10 - graphify supports >=3.10
    import tomli as tomllib  # type: ignore[no-redef]
from dataclasses import dataclass, field
from pathlib import Path

# tools/skillgen/gen.py -> repo root is two parents up.
SKILLGEN_DIR = Path(__file__).resolve().parent
REPO_ROOT = SKILLGEN_DIR.parent.parent
FRAGMENTS_DIR = SKILLGEN_DIR / "fragments"
EXPECTED_DIR = SKILLGEN_DIR / "expected"
PLATFORMS_TOML = SKILLGEN_DIR / "platforms.toml"

# Immutable coverage baseline for --audit-coverage. The working-tree skill bodies
# are being replaced by the lean core, so the audit reads each host's v8 body
# straight from git instead of from disk. claude's v8 body is graphify/skill.md;
# every other split host has its own graphify/skill-<host>.md. Auditing each host
# against ITS OWN v8 body is the per-host guard: a drop that only hits one host
# (e.g. trae losing its AGENTS.md integration section) is invisible when every
# host is checked against claude's monolith, so the audit must be per-host.
#
# Baselines are pinned to the immutable pre-split commit SHA, NOT the moving
# `origin/v8` ref: once the split lands on v8, `origin/v8` no longer holds the
# original monolith bodies / inline constants, so a symbolic ref would compare
# the split against itself (vacuous) or fail to find the old constants. The SHA
# is an ancestor of origin/v8 and is fetched under the CI `fetch-depth: 0`.
_V8_BASELINE_SHA = "47042beb05d1f6dd2186c0c499ae2840ce604ead"

def _v8_baseline_ref(platform_key: str) -> str:
    """The git ref for a split host's own pre-split skill body."""
    if platform_key == "claude":
        return f"{_V8_BASELINE_SHA}:graphify/skill.md"
    if platform_key == "agents":
        # `agents` is a post-v8 platform with no own v8 body — it re-homes amp's
        # agents-md body at the generic ~/.agents/skills location. Its render is
        # amp's modulo the install/uninstall command wording (prose, not headings),
        # so amp's v8 body is the correct per-host coverage baseline.
        return f"{_V8_BASELINE_SHA}:graphify/skill-amp.md"
    return f"{_V8_BASELINE_SHA}:graphify/skill-{platform_key}.md"

# Immutable baseline for --always-on-roundtrip. The six always-on instruction
# blocks used to be triple-quoted constants in graphify/__main__.py; they are now
# packaged graphify/always_on/*.md files the module reads at load. This ref points
# at the pre-extraction source (v8, before the extraction commit on this branch)
# so the round-trip validator can prove each rendered file reproduces its former
# constant byte for byte. It deliberately does NOT track HEAD: once the extraction
# lands, HEAD's constants are _always_on(...) calls, not the literals the
# validator needs to compare against.
ALWAYS_ON_BASELINE_REF = f"{_V8_BASELINE_SHA}:graphify/__main__.py"

# The always-on instruction blocks: rendered-file basename -> the __main__.py
# constant it must reproduce. Rendered to graphify/always_on/<basename>.md from
# the matching fragment under fragments/always-on/. These are not platform-
# specific, so they render once in a full run (not under --platform).
ALWAYS_ON_BLOCKS = {
    "claude-md": "_CLAUDE_MD_SECTION",
    "agents-md": "_AGENTS_MD_SECTION",
    "gemini-md": "_GEMINI_MD_SECTION",
    "vscode-instructions": "_VSCODE_INSTRUCTIONS_SECTION",
    "antigravity-rules": "_ANTIGRAVITY_RULES",
    "kiro-steering": "_KIRO_STEERING",
}

# Query-first rule: name the exact moment to query (before the first raw grep,
# search or read) instead of "for codebase questions", which agents read as
# optional once they have a specific file in mind.
# Routing text (report: terse-routing). An independent eval showed the terse
# file:line subcommands are far cheaper than `graphify query` for precise
# structural lookups (query dumps a subgraph the agent then greps anyway), and
# that `graphify callers` already runs an rg cross-check. The old "query first for
# every codebase question" framing is replaced across the always-on blocks with:
# terse commands for a precise lookup, query for a broad "how does this feature
# span files" question. This compact clause is shared verbatim by every always-on
# block's sanctioned edit so the six stay in lockstep.
_TERSE_CLAUSE = (
    "For a precise structural lookup, run a terse `file:line` command — `graphify "
    "def NAME`, `graphify callers NAME` / `graphify callees NAME` (add `--depth 3` "
    "for callers of callers), `graphify chain FROM TO`, `graphify importers FILE`, "
    "`graphify tests NAME`, or `graphify outline FILE`; `callers` already cross-checks "
    "with rg, so do not grep again to confirm."
)
_QUERY_FIRST_EDIT = (
    'For codebase questions, first run `graphify query "<question>"` when '
    "graphify-out/graph.json exists.",
    "When graphify-out/graph.json exists, use the graph before your first grep, "
    "search or source-file read for a codebase question, and put this rule in every "
    "subagent prompt that explores code. " + _TERSE_CLAUSE + " Use "
    '`graphify query "<question>"` for a broad question about how a feature spans '
    "files. Read raw files only for the lines these commands point to.",
)

# Sanctioned divergences from the frozen always-on baseline above. The roundtrip
# guard deliberately does NOT track HEAD, so any *intentional* change to an
# always-on instruction block must be recorded here as an explicit, reviewable
# old -> new substitution keyed by the baseline constant. The guard applies these
# to the baseline before the byte-for-byte comparison; anything not covered here
# still fails the guard, so unrelated drift cannot slip through. Each entry is a
# one-time, audited edit to the otherwise-immutable v8 baseline.
_UPDATE_RULE = "run `graphify update .` to keep the graph current (AST-only, no API cost)."
# A committed graph.json is rewritten whole on every build, so reviewers kept
# flagging its large PR diffs as churn and proposing to skip the rebuild hooks.
_GRAPH_DIFF_EDIT = (
    _UPDATE_RULE,
    _UPDATE_RULE
    + "\n- A committed graphify-out/graph.json is rewritten whole on every build, so a large diff"
    " to it in a pull request is expected. Do not flag it as churn or suggest skipping the"
    " graph rebuild or its hooks.",
)
# Markdown headings carry their section's line range, and `graphify section` /
# `get_section` return its text, so agents are told they need not open the .md.
_SECTION_SENTENCE = (
    " When the answer is under a Markdown heading, `graphify section \"<heading>\"`"
    " prints that section's text, so the .md need not be opened."
)
_SECTION_EDIT = (
    '`graphify explain "<concept>"` for focused concepts.',
    '`graphify explain "<concept>"` for focused concepts.' + _SECTION_SENTENCE,
)
_ANTIGRAVITY_SECTION_EDIT = (
    "/ `get_node` for focused concepts.",
    "/ `get_node` for focused concepts. When the answer is under a Markdown heading,"
    " `graphify section \"<heading>\"` / `get_section` returns that section's text,"
    " so the .md need not be opened.",
)
# The terse-routing rewrite for the three always-on blocks that keep their own
# query-first wording (antigravity names MCP tool aliases; kiro and vscode have no
# subagent framing). Each swaps "first run query" for "use the graph first" plus the
# shared terse clause, then routes a broad question to query as before.
_ANTIGRAVITY_QUERY_FIRST_EDIT = (
    'For codebase or architecture questions, when `graphify-out/graph.json` exists, '
    'first run `graphify query "<question>"` (CLI) or `query_graph` (MCP).',
    "For codebase or architecture questions, when `graphify-out/graph.json` exists, "
    "use the graph first. " + _TERSE_CLAUSE + " For a broad question about how a "
    'feature spans files, run `graphify query "<question>"` (CLI) or `query_graph` (MCP).',
)
_KIRO_QUERY_FIRST_EDIT = (
    'For codebase, architecture, or dependency questions, when '
    '`graphify-out/graph.json` exists, first run `graphify query "<question>"` (or '
    '`graphify path "<A>" "<B>"` / `graphify explain "<concept>"`).',
    "For codebase, architecture, or dependency questions, when "
    "`graphify-out/graph.json` exists, use the graph first. " + _TERSE_CLAUSE + " For a "
    'broad question about how a feature spans files, run `graphify query "<question>"` '
    '(or `graphify path "<A>" "<B>"` / `graphify explain "<concept>"`).',
)
_VSCODE_QUERY_FIRST_EDIT = (
    'your first action should be `graphify query "<question>"` when',
    "use the graph first. " + _TERSE_CLAUSE + " For a broad question about how a "
    'feature spans files, run `graphify query "<question>"` when',
)
ALWAYS_ON_SANCTIONED_EDITS: dict[str, tuple[tuple[str, str], ...]] = {
    # #1530: install guidance must stay host-generic — do not tell agents to
    # invoke a literal `skill` tool with `skill: "graphify"`, which is
    # host-specific and not valid in every environment.
    "_AGENTS_MD_SECTION": (
        (
            "When the user types `/graphify`, invoke the `skill` tool with "
            '`skill: "graphify"` before doing anything else.',
            "When the user types `/graphify`, use the installed graphify skill or instructions "
            "before doing anything else.",
        ),
        _QUERY_FIRST_EDIT,
        _GRAPH_DIFF_EDIT,
        _SECTION_EDIT,
    ),
    "_CLAUDE_MD_SECTION": (_QUERY_FIRST_EDIT, _GRAPH_DIFF_EDIT, _SECTION_EDIT),
    "_GEMINI_MD_SECTION": (_QUERY_FIRST_EDIT, _GRAPH_DIFF_EDIT, _SECTION_EDIT),
    "_ANTIGRAVITY_RULES": (_ANTIGRAVITY_QUERY_FIRST_EDIT, _ANTIGRAVITY_SECTION_EDIT),
    "_KIRO_STEERING": (_KIRO_QUERY_FIRST_EDIT,),
    "_VSCODE_INSTRUCTIONS_SECTION": (_VSCODE_QUERY_FIRST_EDIT,),
}

# The full six-value file_type enum (Decision A). Every rendered platform — split
# or monolith — must carry exactly this enum, byte for byte. schema-singleton
# guards it.
ENUM_VALUES = "code|document|paper|image|rationale|concept"
ENUM_PROSE = "`code`, `document`, `paper`, `image`, `rationale`, `concept`"

# The eight on-demand references every split platform renders. Six are
# shared-verbatim; two (extraction-spec, hooks) are variant-selected and resolved
# per platform from the extraction/hooks_variant fields.
_SHARED_REFERENCES = {
    "update": "references/shared/update.md",
    "exports": "references/shared/exports.md",
    "github-and-merge": "references/shared/github-and-merge.md",
    "transcribe": "references/shared/transcribe.md",
    "add-watch": "references/shared/add-watch.md",
}
_EXTRACTION_SOURCE = {
    "verbose": "references/shared/extraction-spec.md",
    "compact": "references/shared/extraction-spec-compact.md",
    # Compact prompt for hosts whose subagents write their own chunk file
    # (the dispatch passes CHUNK_PATH). Codex keeps "compact": its workers
    # return JSON inline and the orchestrator writes the files.
    "compact-disk": "references/shared/extraction-spec-compact-disk.md",
}
# Single unified query reference + stub: superior vocab-expansion (Step 0) plus
# CLI traversal plus inline NetworkX fallback, shipped to every platform. The
# capabilities used to be split across cli.md / cli-inline.md so no platform got
# both — Claude had expansion but no fallback, the rest had the fallback but the
# weaker matcher (#1325).
_QUERY_REFERENCE = "references/query/default.md"
_QUERY_STUB = "query-stub/default.md"
# The hooks reference is host-flavored. Most hosts read CLAUDE.md and wire
# always-on via `graphify claude install` (the shared body). The agents-md hosts
# (trae, trae-cn, amp) read AGENTS.md and wire it via `graphify <host> install`.
# The agents-md fragment is a per-host template: the install/uninstall commands,
# the host display name, the heading suffix, and the PreToolUse caveat are slots
# filled from _AGENTS_MD_HOOKS per host. trae carries the v8 caveat that Trae does
# NOT support PreToolUse hooks; amp's v8 had no such caveat, so its slot is empty.
# Each variant also drives the @@HOOKS_TARGET@@ pointer text in the core. The
# variant key matches the prose target file the pointer names.
_HOOKS_SOURCE = {
    "claude-md": "references/shared/hooks.md",
    "agents-md": "references/host/hooks-agents-md.md",
}

# Per-host slots for the agents-md hooks reference template. Rendered EXACTLY as
# that host's v8 skill body had the "## For native AGENTS.md integration" section.
# trae's v8 heading carried a "(Trae)" suffix, the trae/trae-cn alt-command
# comments, and the no-PreToolUse-hooks Note; amp's v8 had a bare heading, a single
# install/uninstall line, and NO caveat. These are byte-faithful to v8.
_TRAE_PRETOOLUSE_NOTE = (
    "\n> **Note:** Unlike Claude Code, Trae does NOT support PreToolUse hooks. "
    "The AGENTS.md rules are the always-on mechanism — there is no automatic graph "
    "rebuild on tool use. Run `/graphify --update` manually after code changes if "
    "the graph needs refreshing.\n"
)
_AGENTS_MD_HOOKS: dict[str, dict[str, str]] = {
    "trae": {
        "heading_suffix": " (Trae)",
        "host_display": "Trae",
        "install_block": "graphify trae install       # or: graphify trae-cn install",
        "uninstall_block": "graphify trae uninstall     # or: graphify trae-cn uninstall   # remove the section",
        "pretooluse_note": _TRAE_PRETOOLUSE_NOTE,
    },
    "amp": {
        "heading_suffix": "",
        "host_display": "Amp",
        "install_block": "graphify amp install",
        "uninstall_block": "graphify amp uninstall  # remove the section",
        "pretooluse_note": "",
    },
    "agents": {
        # The generic cross-framework Agent-Skills target. Mirrors amp's bare,
        # caveat-free agents-md section, worded for an unspecified host and
        # pointing at `graphify agents install` (which wires AGENTS.md, like amp).
        "heading_suffix": "",
        "host_display": "your agent",
        "install_block": "graphify agents install",
        "uninstall_block": "graphify agents uninstall  # remove the section",
        "pretooluse_note": "",
    },
}
# The prose file name the lean-core hooks pointer names, per hooks variant.
_HOOKS_TARGET = {
    "claude-md": "CLAUDE.md",
    "agents-md": "AGENTS.md",
}

# Allowlist for the per-host coverage audit (waves 2-3 consolidations).
#
# The lean core is one shared template across every split host, so a few v8
# headings deliberately do NOT survive verbatim in a given host's render. These
# are intentional consolidations, not content drops, and the audit must not flag
# them. Two classes:
#
# 1. SHARED_INTRO_ALLOWLIST — the lean intro consolidation. "## What graphify is
#    for" is the lean intro the core carries; the minimal v8 bodies (kilo, vscode)
#    had verbose intro prose with no such heading, while the richer v8 bodies
#    already had it. Listing it documents the wave-2/3 intro consolidation; it
#    single-homes in every render, so it is never itself a coverage hole. The enum
#    unification (Decision A) is prose, not a heading, and is guarded separately by
#    schema-singleton.
#
# 2. _CONSOLIDATION_ALLOWLIST[host] — per-host v8 headings the shared lean core
#    re-homes under a reworded or re-leveled heading while preserving (or
#    enriching) the content. The two minimal v8 bodies, kilo (414 L) and vscode
#    (258 L), are the only hosts affected: the shared core is a richer superset
#    that renamed their terse step/part headings and promoted kilo's
#    "### Kilo-specific rules" to "## Kilo-specific rules". The mapped content
#    lives in the core or a reference under the new heading; the audit confirms
#    every NON-allowlisted v8 heading is single-homed, so a genuine drop (e.g.
#    trae's native AGENTS.md integration) still fails loudly.
#
# Adding a heading here is a deliberate, reviewed act: it asserts "this v8
# heading was consolidated on purpose and its content is covered elsewhere."
SHARED_INTRO_ALLOWLIST: frozenset[str] = frozenset({
    "## What graphify is for",  # lean intro; v8 hosts had verbose intro prose, no heading.
})

_CONSOLIDATION_ALLOWLIST: dict[str, frozenset[str]] = {
    # kilo's terse v8 step/part/section headings, renamed/re-leveled by the
    # shared lean core. Content is preserved under the core's richer headings
    # (Step 4 build/cluster/analyze, Step 5 label, Step 6 HTML, Step 9 report)
    # and the query stub + references/query.md; "### Kilo-specific rules" is the
    # same content promoted to "## Kilo-specific rules".
    "kilo": frozenset({
        "### Step 2.5 - Transcribe video or audio files (only if video files were detected)",
        "#### Part B - Semantic extraction for docs, papers, and images",
        "#### Part C - Merge AST and semantic extraction",
        "### Step 4 - Build the graph and generate outputs",
        "### Step 5 - Save manifest, clean up, and report",
        "### Query mode",
        "### Kilo-specific rules",
    }),
    # vscode's minimal v8 step/part headings, renamed by the shared lean core.
    # The build/cluster, report/visualization, and completion-summary content is
    # all present under the core's Step 4/5/6/9 headings.
    "vscode": frozenset({
        "#### Part A - Structural extraction (AST, free, no API cost)",
        "#### Part B - Semantic extraction (AI, costs tokens)",
        "### Step 4 - Build graph and cluster",
        "### Step 5 - Generate report and visualization",
        "### After completing all steps",
    }),
}


def _audit_allowlist(platform_key: str) -> frozenset[str]:
    """The full set of v8 headings the audit may skip for this host."""
    return SHARED_INTRO_ALLOWLIST | _CONSOLIDATION_ALLOWLIST.get(platform_key, frozenset())


@dataclass(frozen=True)
class Platform:
    """One render unit parsed from platforms.toml."""

    key: str
    bucket: str
    skill_dst: str
    # split-only template inputs
    core: str | None = None
    refs_dst: str | None = None
    name: str = "graphify"
    description: str | None = None
    trigger: str | None = None  # removed — not part of Agent Skills spec (#1180)
    dispatch: str | None = None
    extraction: str = "verbose"
    shell: str = "posix"
    claude_md: bool = False
    hooks_variant: str = "claude-md"
    extra_sections: tuple[str, ...] = ()
    # monolith-only inputs
    monolith: str | None = None
    roundtrip_ref: str | None = None

    def reference_sources(self) -> dict[str, str]:
        """Resolve the rendered-name -> source-fragment map for this split platform."""
        refs = dict(_SHARED_REFERENCES)
        refs["extraction-spec"] = _EXTRACTION_SOURCE[self.extraction]
        refs["query"] = _QUERY_REFERENCE
        refs["hooks"] = _HOOKS_SOURCE[self.hooks_variant]
        return refs

    @property
    def hooks_target(self) -> str:
        """The prose file name the lean-core hooks pointer names for this host."""
        return _HOOKS_TARGET[self.hooks_variant]


def load_platforms() -> dict[str, Platform]:
    """Parse platforms.toml into Platform records, keyed by platform name."""
    data = tomllib.loads(PLATFORMS_TOML.read_text(encoding="utf-8"))
    out: dict[str, Platform] = {}
    for key, cfg in data.get("platform", {}).items():
        out[key] = Platform(
            key=key,
            bucket=cfg["bucket"],
            skill_dst=cfg["skill_dst"],
            core=cfg.get("core"),
            refs_dst=cfg.get("refs_dst"),
            name=cfg.get("name", "graphify"),
            description=cfg.get("description"),
            trigger=cfg.get("trigger"),
            dispatch=cfg.get("dispatch"),
            extraction=cfg.get("extraction", "verbose"),
            shell=cfg.get("shell", "posix"),
            claude_md=bool(cfg.get("claude_md", False)),
            hooks_variant=cfg.get("hooks_variant", "claude-md"),
            extra_sections=tuple(cfg.get("extra_sections", [])),
            monolith=cfg.get("monolith"),
            roundtrip_ref=cfg.get("roundtrip_ref"),
        )
    return out


def _read_fragment(rel: str) -> str:
    """Read a fragment file under fragments/, normalised to LF newlines."""
    text = (FRAGMENTS_DIR / rel).read_text(encoding="utf-8")
    return _normalise(text)


def _normalise(text: str) -> str:
    """Force LF newlines and exactly one trailing newline."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.rstrip("\n") + "\n"


@dataclass(frozen=True)
class RenderedArtifact:
    """A single generated file: its repo-relative path and exact bytes."""

    path: str  # relative to REPO_ROOT
    content: str


def _render_frontmatter(platform: Platform) -> str:
    """Render the YAML frontmatter from the platform's name and description.

    Only emits fields from the Agent Skills spec (name, description).
    The description is preserved verbatim from platforms.toml — never invented.
    """
    if platform.description is None:
        raise ValueError(f"split platform '{platform.key}' is missing a description")
    lines = ["---", f"name: {platform.name}", f'description: "{platform.description}"']
    lines.append("---")
    return "\n".join(lines)


# --- POSIX -> PowerShell core translation (#2528) --------------------------------
#
# The lean core template is written once, in POSIX shell. A host that declares
# ``shell = "powershell"`` (windows) used to get a PowerShell Step 1 but bash for
# every later step (``$(cat ...) -c "..."``, ``rm -f``, ``find ... -delete``), so
# on a strict-PowerShell host Steps 2+ failed. Rather than fork the core (which
# would drift), the composed body is translated deterministically:
#
#   * ```` ```bash ```` fences become ```` ```powershell ```` fences;
#   * the inline ``$(cat graphify-out/.graphify_python) -c "..."`` python blocks
#     become single-quoted here-strings piped to the interpreter's stdin
#     (``@'...'@ | & (Get-Content graphify-out\.graphify_python) -``). A
#     single-quoted here-string is verbatim, so the bash ``\"`` escapes are
#     dropped and no PowerShell escaping is introduced; piping the program to
#     stdin (``python -``) sidesteps Windows PowerShell 5.1's native-argument
#     quote mangling that would corrupt ``-c @'...'@``;
#   * the ``rm -f`` / ``find ... -delete`` cleanup lines become ``Remove-Item``
#     / ``Get-ChildItem | Remove-Item``, and ``mkdir -p`` becomes ``New-Item``.
#
# The same pass runs over ``references/*.md`` when ``shell = "powershell"``
# (#3600). Those fragments are authored in the shared POSIX sources, so a
# Windows render must translate them too — otherwise ``mktemp``, ``$(cat ...) -m``,
# ``export``, and ``if [ ! -f ]`` ship as bash the host cannot run. Reference-only
# rules, all still strict:
#
#   * ``VAR=$(mktemp /tmp/...)`` and a bare ``mktemp /tmp/...`` (the form that
#     prints a path) become ``[System.IO.Path]::GetTempFileName()``, which
#     creates an empty temp file and yields its full path for capture;
#   * ``$(cat graphify-out/.graphify_python) -m ...`` becomes
#     ``& (Get-Content ...) -m ...``, with ``"$(cat graphify-out/.graphify_root)"``
#     captured as a trimmed ``Get-Content`` subexpression;
#   * ``export NAME=value`` becomes ``$env:NAME = 'value'``;
#   * ``if [ ! -f PATH ]; then`` / ``fi`` become ``if (-not (Test-Path ...)) {`` / ``}``;
#   * ``VAR=$(graphify ...)`` becomes ``$VAR = $(graphify ...)``;
#   * a trailing bash ``\`` continuation on a ``graphify`` command becomes a
#     PowerShell backtick, and ``~/`` on those command lines becomes ``$HOME/``.
#
# The translator is deliberately STRICT: any bash line it does not recognize
# raises at render time, so a future core or reference edit cannot silently ship
# untranslated bash to the Windows variant. ``_POWERSHELL_BANNED_TOKENS`` plus
# ``_POWERSHELL_BANNED_LINE_RES`` are the belt-and-braces post-check on the final
# body.

_PY_INVOKE_POSIX = '$(cat graphify-out/.graphify_python) -c "'
_PY_INVOKE_PS_OPEN = "@'"
_PY_INVOKE_PS_CLOSE = "'@ | & (Get-Content graphify-out\\.graphify_python) -"
_MKDIR_POSIX = "mkdir -p graphify-out"
_MKDIR_PS = "New-Item -ItemType Directory -Force -Path graphify-out | Out-Null"
_FIND_CHUNKS_POSIX = "find graphify-out -maxdepth 1 -name '.graphify_chunk_*.json' -delete 2>/dev/null"
_FIND_CHUNKS_PS = (
    "Get-ChildItem graphify-out -Filter '.graphify_chunk_*.json' -File "
    "-ErrorAction SilentlyContinue | Remove-Item -Force"
)

# Bash-only tokens that must never survive in a powershell-shell render.
_POWERSHELL_BANNED_TOKENS = ("$(cat ", "$(mktemp", "rm -f ", "2>/dev/null", "```bash")
# Line-anchored leftovers. A substring check would false-positive on
# ``graphify export``; these patterns are the bash commands themselves.
_POWERSHELL_BANNED_LINE_RES = (
    re.compile(r"(?m)^[ \t]*export[ \t]+[A-Za-z_]"),
    re.compile(r"(?m)^[ \t]*mktemp\b"),
    re.compile(r"(?m)^[ \t]*if[ \t]+\["),
    re.compile(r"(?m)^[ \t]*fi[ \t]*$"),
    re.compile(r"(?m)^[ \t]*cp[ \t]+"),
    re.compile(r"/tmp/graphify_"),
)

_PY_BIN_SUB = "$(cat graphify-out/.graphify_python)"
_PY_MODULE_PS = "& (Get-Content graphify-out\\.graphify_python)"
_CAT_ROOT_QUOTED = '"$(cat graphify-out/.graphify_root)"'
_CAT_ROOT_PS = '"$((Get-Content graphify-out\\.graphify_root).ToString().Trim())"'
# mktemp templates in the skill docs are ``/tmp/graphify_<name>.XXXXXX``.
# GetTempFileName() does not take a template; the path it returns is what the
# capture idiom needs, and anything else (``-d``, a second operand) is rejected.
_MKTEMP_TEMPLATE_RE = re.compile(r"^/tmp/[A-Za-z0-9_.]+$")
_MKTEMP_ASSIGN_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_]*)=\$\(mktemp(?:[ \t]+(\S+))?\)$"
)
_MKTEMP_BARE_RE = re.compile(r"^mktemp(?:[ \t]+(\S+))?$")
_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=\$\((.+)\)$")
_EXPORT_RE = re.compile(
    r"^export[ \t]+([A-Za-z_][A-Za-z0-9_]*)="
    r"(?:\"([^\"]*)\"|'([^']*)'|([^\s]+))"
    r"(?:[ \t]+#(.*))?$"
)
_IF_NOT_FILE_RE = re.compile(r"^if\s+\[\s+!\s+-f\s+(\S+)\s+\];\s+then$")
_ECHO_RE = re.compile(r"""^echo\s+(?:'([^']*)'|"([^"]*)")$""")


def _unescape_bash_dq(line: str) -> str:
    """Turn one line of a bash ``-c "..."`` body into its verbatim (here-string) form.

    Inside bash double quotes every literal ``"`` is written ``\\"``; a
    single-quoted here-string is verbatim, so those escapes are dropped. Anything
    else backslashed (except a Python ``'\\n'`` string literal, the only other
    backslash the core bodies carry) is unexpected bash escaping and fails loudly,
    as does a line that would terminate the here-string early.
    """
    body = line.replace('\\"', '"')
    if body.lstrip().startswith("'@"):
        raise ValueError(f"python body line would close the here-string: {line!r}")
    # Bash double quotes keep the backslash when the next character is not
    # ``$``, backtick, ``"``, ``\``, or a newline. The core bodies only use
    # ``\n`` that way; the query reference also keeps ``\W`` and ``\d`` inside
    # a raw regex. Any other backslash is still a mistake and fails the render.
    for m in re.finditer(r"\\(.)", body):
        if m.group(1) not in "nWd":
            raise ValueError(f"unexpected backslash escape in python body line: {line!r}")
    return body


def _ps_single_quote(value: str) -> str:
    """Quote ``value`` as a PowerShell single-quoted literal."""
    return "'" + value.replace("'", "''") + "'"


def _rm_to_remove_item(cmd: str) -> str:
    """Translate a ``rm -f FILE...`` line (with optional ``2>/dev/null [|| true]``)."""
    rest = cmd.strip()
    if not rest.startswith("rm -f "):
        raise ValueError(f"not an rm -f command: {cmd!r}")
    rest = rest[len("rm -f "):].replace("2>/dev/null", " ").replace("|| true", " ")
    files = rest.split()
    for f in files:
        if not re.fullmatch(r"[\w./-]+", f):
            raise ValueError(f"cannot translate rm -f operand to PowerShell: {f!r}")
    joined = ", ".join(f.replace("/", "\\") for f in files)
    return f"Remove-Item -Force -ErrorAction SilentlyContinue {joined}"


def _cp_to_copy_item(cmd: str) -> str:
    """Translate a ``cp SRC DST`` line to ``Copy-Item``."""
    parts = cmd.strip()[len("cp "):].split()
    if not cmd.strip().startswith("cp ") or len(parts) != 2:
        raise ValueError(f"cannot translate cp to PowerShell: {cmd!r}")
    for part in parts:
        if not re.fullmatch(r"[\w./-]+", part):
            raise ValueError(f"cannot translate cp operand to PowerShell: {part!r}")
    src, dst = (part.replace("/", "\\") for part in parts)
    return f"Copy-Item {src} {dst}"


def _validate_mktemp_template(template: str | None) -> None:
    """Accept only the skill docs' ``/tmp/graphify_*.XXXXXX`` template shape."""
    if template is None:
        return
    if _MKTEMP_TEMPLATE_RE.fullmatch(template) is None:
        raise ValueError(f"cannot translate mktemp template to PowerShell: {template!r}")


def _export_to_env(stripped: str) -> str:
    """Translate ``export NAME=value`` to a process-scoped ``$env:`` assignment.

    ``$env:NAME = ...`` is what a child Python process inherits, which is the
    property the skill text means by "must be exported".
    """
    match = _EXPORT_RE.fullmatch(stripped)
    if match is None:
        raise ValueError(f"cannot translate export to PowerShell: {stripped!r}")
    name, double_quoted, single_quoted, bare, comment = match.groups()
    value = double_quoted if double_quoted is not None else single_quoted if single_quoted is not None else bare
    if value is None:
        raise ValueError(f"cannot translate export to PowerShell: {stripped!r}")
    rendered = f"$env:{name} = {_ps_single_quote(value)}"
    if comment is not None:
        rendered += "  #" + comment
    return rendered


def _translate_py_module(stripped: str) -> str:
    """Translate ``$(cat .graphify_python) -m ...`` to a call-operator invocation."""
    prefix = _PY_BIN_SUB + " -m "
    if not stripped.startswith(prefix):
        raise ValueError(f"cannot translate python -m invocation: {stripped!r}")
    rest = stripped[len(_PY_BIN_SUB):]
    if _CAT_ROOT_QUOTED not in rest and "$(cat " in rest:
        raise ValueError(f"cannot translate cat substitution: {stripped!r}")
    rest = rest.replace(_CAT_ROOT_QUOTED, _CAT_ROOT_PS)
    # ``$((Get-Content ...))`` is the PowerShell capture we just wrote. Any other
    # ``$(`` is still bash (a second ``$(cat ...)`` that was not the root file).
    if "$(cat " in rest or "`" in rest:
        raise ValueError(f"cannot translate python -m invocation: {stripped!r}")
    return _PY_MODULE_PS + rest


def _translate_graphify_command_line(line: str) -> tuple[str, bool]:
    """Translate one physical line of a ``graphify`` command.

    Returns the translated line and whether the command continues onto the next
    physical line. Lines with neither a continuation nor a ``~/`` pass through
    unchanged, so the core skill's ``graphify`` lines stay byte-identical.
    """
    stripped_right = line.rstrip()
    continued = stripped_right.endswith("\\")
    if not continued and "~/" not in line:
        return line, False
    body = stripped_right[:-1].rstrip() if continued else stripped_right
    if "~/" in body:
        body = body.replace("~/", "$HOME/")
    command_side = body.split("#", 1)[0]
    if "~" in command_side:
        raise ValueError(f"cannot translate tilde in graphify command: {line!r}")
    if continued:
        return body + " `", True
    return body, False


def _translate_continuation_line(line: str) -> tuple[str, bool]:
    """Translate a physical continuation of a ``graphify`` command."""
    if not line.strip():
        raise ValueError("blank line inside a continued graphify command")
    stripped_right = line.rstrip()
    continued = stripped_right.endswith("\\")
    body = stripped_right[:-1].rstrip() if continued else stripped_right
    if "~/" in body:
        body = body.replace("~/", "$HOME/")
    command_side = body.split("#", 1)[0]
    if "~" in command_side:
        raise ValueError(f"cannot translate tilde in graphify command: {line!r}")
    head = body.lstrip()
    if head.startswith(("$(", "export ", "if ", "rm ", "mktemp", "echo ", "cp ")):
        raise ValueError(f"cannot translate continued bash line to PowerShell: {line!r}")
    if continued:
        return body + " `", True
    return body, False


def _translate_captured_command(inner: str) -> str:
    """Translate the inside of ``VAR=$(...)`` when it is not ``mktemp``."""
    inner = inner.strip()
    if inner.startswith("graphify ") or inner == "graphify":
        translated, continued = _translate_graphify_command_line(inner)
        if continued:
            raise ValueError(f"line continuation inside $(...) is not supported: {inner!r}")
        return translated
    raise ValueError(f"cannot translate captured command to PowerShell: {inner!r}")


def _dollarize_assigned(line: str, assigned: set[str]) -> str:
    """Prefix shell variable names assigned in this fence with ``$`` in comments."""
    if not assigned:
        return line

    def repl(match: re.Match[str]) -> str:
        word = match.group(0)
        if word in assigned:
            return "$" + word
        return word

    return re.sub(r"\b[A-Za-z_][A-Za-z0-9_]*\b", repl, line)


def _leading_indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def _translate_bash_block(lines: list[str]) -> list[str]:
    """Translate the body of one ```` ```bash ```` fence to PowerShell."""
    out: list[str] = []
    in_py = False
    continued = False
    if_depth = 0
    assigned: set[str] = set()
    for line in lines:
        if in_py:
            if line.strip() == '"':
                # The here-string terminator must be the first character of the line.
                out.append(_PY_INVOKE_PS_CLOSE)
                in_py = False
            else:
                out.append(_unescape_bash_dq(line))
            continue
        if continued:
            translated, continued = _translate_continuation_line(line)
            out.append(translated)
            continue

        stripped = line.strip()
        indent = _leading_indent(line)
        if not stripped or stripped.startswith("#"):
            out.append(_dollarize_assigned(line, assigned) if stripped.startswith("#") else line)
            continue
        if stripped == _PY_INVOKE_POSIX:
            out.append(indent + _PY_INVOKE_PS_OPEN)
            in_py = True
            continue
        if stripped == _MKDIR_POSIX:
            out.append(indent + _MKDIR_PS)
            continue
        if stripped == _FIND_CHUNKS_POSIX:
            out.append(indent + _FIND_CHUNKS_PS)
            continue
        if stripped.startswith("rm -f "):
            out.append(indent + _rm_to_remove_item(stripped))
            continue
        if stripped.startswith("cp "):
            out.append(indent + _cp_to_copy_item(stripped))
            continue
        if stripped.startswith("graphify ") or stripped == "graphify":
            translated, continued = _translate_graphify_command_line(line)
            out.append(translated)
            continue

        mktemp_assign = _MKTEMP_ASSIGN_RE.fullmatch(stripped)
        if mktemp_assign:
            name, template = mktemp_assign.groups()
            _validate_mktemp_template(template)
            assigned.add(name)
            out.append(f"{indent}${name} = [System.IO.Path]::GetTempFileName()")
            continue
        mktemp_bare = _MKTEMP_BARE_RE.fullmatch(stripped)
        if mktemp_bare:
            _validate_mktemp_template(mktemp_bare.group(1))
            out.append(f"{indent}[System.IO.Path]::GetTempFileName()")
            continue
        assign = _ASSIGN_RE.fullmatch(stripped)
        if assign:
            name, inner = assign.groups()
            assigned.add(name)
            out.append(f"{indent}${name} = $({_translate_captured_command(inner)})")
            continue
        if stripped.startswith("export "):
            out.append(indent + _export_to_env(stripped))
            continue
        if_match = _IF_NOT_FILE_RE.fullmatch(stripped)
        if if_match:
            path = if_match.group(1)
            if not re.fullmatch(r"[\w./-]+", path):
                raise ValueError(f"cannot translate test -f operand to PowerShell: {path!r}")
            if_depth += 1
            out.append(f"{indent}if (-not (Test-Path {_ps_single_quote(path)})) {{")
            continue
        if stripped == "fi":
            if if_depth <= 0:
                raise ValueError(f"fi without if: {line!r}")
            if_depth -= 1
            out.append(indent + "}")
            continue
        echo = _ECHO_RE.fullmatch(stripped)
        if echo:
            text = echo.group(1) if echo.group(1) is not None else echo.group(2)
            out.append(f"{indent}Write-Output {_ps_single_quote(text or '')}")
            continue
        if stripped.startswith(_PY_BIN_SUB + " -m "):
            out.append(indent + _translate_py_module(stripped))
            continue
        raise ValueError(f"cannot translate bash line to PowerShell: {line!r}")
    if in_py:
        raise ValueError("unterminated python -c body in bash fence")
    if continued:
        raise ValueError("unterminated graphify line continuation in bash fence")
    if if_depth:
        raise ValueError("unterminated if in bash fence")
    return out


def _translate_prose_line(line: str) -> str:
    """Translate inline bash code spans in prose (``rm``, ``cp``, ``export``)."""
    line = re.sub(
        r"`rm -f ([^`]+)`",
        lambda m: "`" + _rm_to_remove_item("rm -f " + m.group(1)) + "`",
        line,
    )
    line = re.sub(
        r"`cp ([^`]+)`",
        lambda m: "`" + _cp_to_copy_item("cp " + m.group(1)) + "`",
        line,
    )
    line = re.sub(
        r"`export ([^`]+)`",
        lambda m: "`" + _export_to_env("export " + m.group(1)) + "`",
        line,
    )
    return line


def _core_to_powershell(body: str) -> str:
    """Render the composed POSIX core body as strict PowerShell (#2528)."""
    lines = body.split("\n")
    out: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("```") and stripped != "```":
            # Opening fence with an info string. Find its closing fence.
            j = i + 1
            while j < n and lines[j].strip() != "```":
                j += 1
            if j >= n:
                raise ValueError(f"unterminated code fence: {line!r}")
            if stripped == "```bash":
                out.append(line.replace("```bash", "```powershell"))
                out.extend(_translate_bash_block(lines[i + 1:j]))
            else:
                # Non-bash fences (```powershell, plain ```` ``` ````) pass through.
                out.append(line)
                out.extend(lines[i + 1:j])
            out.append(lines[j])
            i = j + 1
        elif stripped == "```":
            # Bare opening fence (Usage / summary blocks): opaque passthrough.
            j = i + 1
            while j < n and lines[j].strip() != "```":
                j += 1
            if j >= n:
                raise ValueError("unterminated bare code fence")
            out.extend(lines[i:j + 1])
            i = j + 1
        else:
            out.append(_translate_prose_line(line))
            i += 1
    translated = "\n".join(out)
    leftovers = [t for t in _POWERSHELL_BANNED_TOKENS if t in translated]
    if re.search(r"\bfind\b[^\n]*-delete", translated):
        leftovers.append("find ... -delete")
    for pattern in _POWERSHELL_BANNED_LINE_RES:
        if pattern.search(translated):
            leftovers.append(pattern.pattern)
    if leftovers:
        raise ValueError(f"bash-only tokens survived the PowerShell render: {leftovers}")
    return translated


# Step B3's re-run hints name the agent that can write chunk files. A dispatch
# variant whose host has no `general-purpose` agent names its own (#4494).
_DEFAULT_WRITER_AGENT = ("general-purpose agent", '`subagent_type="general-purpose"`')
_WRITER_AGENT = {"pi-subagents": ("the `delegate` agent", "the `delegate` agent")}


def _render_core(platform: Platform) -> str:
    """Fill the shared core template's per-platform slots for this platform.

    The template is authored once in POSIX shell; a ``shell = "powershell"``
    platform gets the same composed body translated to strict PowerShell (see
    ``_core_to_powershell``), so the two variants cannot drift apart.
    """
    template = _read_fragment(f"core/{platform.core}.md")

    if platform.dispatch is None:
        raise ValueError(f"split platform '{platform.key}' is missing a dispatch variant")

    install = _read_fragment(f"shell/{platform.shell}.md").rstrip("\n")
    interp_guard = _read_fragment(f"shell/interpreter-guard-{platform.shell}.md").rstrip("\n")
    dispatch = _read_fragment(f"dispatch/{platform.dispatch}.md").rstrip("\n")
    query_stub = _read_fragment(_QUERY_STUB).rstrip("\n")
    writer_agent, writer_agent_arg = _WRITER_AGENT.get(platform.dispatch, _DEFAULT_WRITER_AGENT)

    if platform.extra_sections:
        extra = "".join(
            _read_fragment(f"extra/{name}.md").rstrip("\n") + "\n\n"
            for name in platform.extra_sections
        )
    else:
        extra = ""

    body = (
        template.replace("@@FRONTMATTER@@", _render_frontmatter(platform))
        .replace("@@INSTALL@@", install)
        .replace("@@INTERP_GUARD@@", interp_guard)
        .replace("@@DISPATCH@@", dispatch)
        .replace("@@WRITER_AGENT@@", writer_agent)
        .replace("@@WRITER_AGENT_ARG@@", writer_agent_arg)
        .replace("@@QUERY_STUB@@", query_stub)
        .replace("@@HOOKS_TARGET@@", platform.hooks_target)
        .replace("@@EXTRA@@", extra)
    )
    if "@@" in body:
        leftover = sorted(set(re.findall(r"@@\w+@@", body)))
        raise ValueError(f"unfilled core slots for '{platform.key}': {leftover}")
    if platform.shell == "powershell":
        body = _core_to_powershell(body)
    return _normalise(body)


def _render_agents_md_hooks(platform: Platform) -> str:
    """Fill the agents-md hooks template's per-host slots for this platform.

    The fragment is one template shared by every AGENTS.md host (trae, trae-cn,
    amp). The install/uninstall commands, the host display name, the heading
    suffix, and the PreToolUse caveat are filled from _AGENTS_MD_HOOKS so each host
    renders its OWN v8 wording — trae keeps the "(Trae)" heading suffix and the
    no-PreToolUse Note; amp gets a bare heading, single-line commands, and no
    caveat (its v8 never had one).
    """
    template = _read_fragment(_HOOKS_SOURCE["agents-md"])
    slots = _AGENTS_MD_HOOKS.get(platform.key)
    if slots is None:
        raise ValueError(
            f"platform '{platform.key}' uses the agents-md hooks variant but has no "
            f"_AGENTS_MD_HOOKS entry"
        )
    body = (
        template.replace("@@AGENTS_HEADING_SUFFIX@@", slots["heading_suffix"])
        .replace("@@HOST_DISPLAY@@", slots["host_display"])
        .replace("@@AGENTS_INSTALL_BLOCK@@", slots["install_block"])
        .replace("@@AGENTS_UNINSTALL_BLOCK@@", slots["uninstall_block"])
        .replace("@@AGENTS_PRETOOLUSE_NOTE@@", slots["pretooluse_note"])
    )
    if "@@" in body:
        leftover = sorted(set(re.findall(r"@@\w+@@", body)))
        raise ValueError(f"unfilled agents-md hooks slots for '{platform.key}': {leftover}")
    return _normalise(body)


def render(platform: Platform) -> list[RenderedArtifact]:
    """Render every committed artifact for one platform.

    A split platform yields the lean core SKILL.md plus one file per reference,
    in a stable order (core first, then references sorted by name). A monolith
    yields a single inline skill body.
    """
    if platform.bucket == "monolith":
        body = _read_fragment(f"core/{platform.monolith}.md")
        return [RenderedArtifact(platform.skill_dst, body)]

    if platform.bucket != "split":
        raise ValueError(f"unknown bucket '{platform.bucket}' for platform '{platform.key}'")

    if platform.refs_dst is None:
        raise ValueError(f"split platform '{platform.key}' is missing refs_dst")

    artifacts: list[RenderedArtifact] = [
        RenderedArtifact(platform.skill_dst, _render_core(platform))
    ]

    references = platform.reference_sources()
    # Sorted reference index keeps the output idempotent regardless of map order.
    for name in sorted(references):
        # The agents-md hooks reference is a per-host template; everything else is
        # read from the shared POSIX fragment. A powershell-shell host then runs
        # the same strict translator as the core (#3600), so references cannot
        # ship bash the core body already refuses to ship.
        if name == "hooks" and platform.hooks_variant == "agents-md":
            body = _render_agents_md_hooks(platform)
        else:
            body = _read_fragment(references[name])
        if platform.shell == "powershell":
            body = _normalise(_core_to_powershell(body))
        rel = f"{platform.refs_dst}/{name}.md"
        artifacts.append(RenderedArtifact(rel, body))
    return artifacts


def render_always_on() -> list[RenderedArtifact]:
    """Render the six always-on instruction blocks to graphify/always_on/*.md.

    These are the blocks the installer injects into shared files (CLAUDE.md,
    AGENTS.md, GEMINI.md, .github/copilot-instructions.md, Antigravity rules,
    Kiro steering). They used to be triple-quoted constants in __main__.py and
    are now packaged markdown the module reads at load. Rendering them through
    skillgen puts them under the --check / expected/ drift guard like every other
    generated artifact. They are not platform-specific, so they render once.
    """
    out: list[RenderedArtifact] = []
    for basename in sorted(ALWAYS_ON_BLOCKS):
        body = _read_fragment(f"always-on/{basename}.md")
        out.append(RenderedArtifact(f"graphify/always_on/{basename}.md", body))
    return out


def render_all(platforms: dict[str, Platform], only: str | None = None) -> list[RenderedArtifact]:
    """Render the selected platforms (or all), flattened into one artifact list.

    A full render (no ``only``) also includes the always-on blocks; a single
    ``--platform`` render does not, since the always-on files are shared, not
    per-platform.
    """
    keys = [only] if only else sorted(platforms)
    out: list[RenderedArtifact] = []
    for key in keys:
        if key not in platforms:
            raise SystemExit(f"error: unknown platform '{key}'. Known: {', '.join(sorted(platforms))}")
        out.extend(render(platforms[key]))
    if only is None:
        out.extend(render_always_on())
    return out


def write_artifacts(artifacts: list[RenderedArtifact]) -> list[str]:
    """Write artifacts to disk under REPO_ROOT. Returns the paths written."""
    written: list[str] = []
    for art in artifacts:
        dst = REPO_ROOT / art.path
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(art.content, encoding="utf-8", newline="\n")
        written.append(art.path)
    return written


def _expected_path(rel: str) -> Path:
    """Map a repo-relative artifact path to its expected/ snapshot path.

    The artifact path is flattened (``/`` -> ``__``) into a single filename so
    the snapshot tree never contains a ``skills/`` path component, which the
    repo .gitignore ignores. This keeps expected/ a flat, fully tracked dir.
    """
    return EXPECTED_DIR / (rel.replace("/", "__"))


def bless(artifacts: list[RenderedArtifact]) -> list[str]:
    """Write the current render into expected/ as the blessed snapshot."""
    written: list[str] = []
    for art in artifacts:
        dst = _expected_path(art.path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(art.content, encoding="utf-8", newline="\n")
        written.append(str(dst.relative_to(SKILLGEN_DIR)))
    return written


def check(artifacts: list[RenderedArtifact]) -> list[str]:
    """Byte-diff the render against both committed artifacts and expected/.

    Returns a list of human-readable drift messages. Empty list means clean.
    This is the anti-drift guard wired into CI and pre-commit: any hand-edit of
    a generated file, or a stale expected/ snapshot, is caught here.
    """
    problems: list[str] = []
    for art in artifacts:
        committed = REPO_ROOT / art.path
        if not committed.exists():
            problems.append(f"missing committed artifact: {art.path} (run: python -m tools.skillgen)")
        elif committed.read_text(encoding="utf-8") != art.content:
            problems.append(f"committed artifact out of date: {art.path} (run: python -m tools.skillgen)")

        snapshot = _expected_path(art.path)
        if not snapshot.exists():
            problems.append(f"missing expected/ snapshot: {art.path} (run: python -m tools.skillgen --bless)")
        elif snapshot.read_text(encoding="utf-8") != art.content:
            problems.append(f"expected/ snapshot out of date: {art.path} (run: python -m tools.skillgen --bless)")
    return problems


def headings(markdown: str) -> list[str]:
    """Return the ATX markdown headings in source order, ignoring code fences.

    A ``#``-prefixed line inside a fenced code block is a shell comment, not a
    heading, so fence state is tracked to avoid counting them.
    """
    out: list[str] = []
    in_fence = False
    fence_marker = ""
    for line in markdown.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            marker = stripped[:3]
            if not in_fence:
                in_fence = True
                fence_marker = marker
            elif marker == fence_marker:
                in_fence = False
                fence_marker = ""
            continue
        if in_fence:
            continue
        # An ATX heading is 1-6 '#' then a space then text.
        if stripped.startswith("#"):
            hashes = len(stripped) - len(stripped.lstrip("#"))
            if 1 <= hashes <= 6 and stripped[hashes:hashes + 1] == " ":
                out.append(stripped.strip())
    return out


def _git_show(ref: str) -> str:
    """Read a blob from git, normalised to LF."""
    result = subprocess.run(
        ["git", "show", ref],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if result.returncode != 0:
        raise SystemExit(f"error: could not read {ref}: {result.stderr.strip()}")
    return result.stdout


def _v8_available() -> bool:
    """Whether origin/v8 is fetchable in this checkout.

    The git-show validators (audit-coverage, monolith-roundtrip,
    always-on-roundtrip) read blobs from origin/v8. CI's default shallow checkout
    does not fetch that ref, so the validators set fetch-depth: 0 to fetch it.
    This probe lets the CLI skip with a clear, actionable message (rather than
    crash with a cryptic git error) when the ref is genuinely unreachable.
    """
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "origin/v8"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    return result.returncode == 0


def audit_coverage(platform: Platform) -> list[str]:
    """Assert every heading of THIS host's v8 body single-homes in its render.

    The audit reads the host's OWN v8 skill body (graphify/skill.md for claude,
    graphify/skill-<host>.md otherwise) and checks that every v8 heading lands in
    that host's generated core or in exactly one of its reference fragments. This
    is the per-host guard: a content drop that only hits one host (the trae native
    AGENTS.md integration regression that motivated this change) is invisible when
    every host is checked against claude's monolith, so each host is checked
    against itself.

    v8 headings are exempt and documented as deltas, not holes:
      - waves 2-3 consolidations (the lean "## What graphify is for" intro and the
        per-host re-homed step/part headings on the minimal kilo/vscode bodies),
        tracked in the audit allowlist.
    Anything NOT exempt and NOT single-homed fails the audit.
    """
    if platform.bucket != "split":
        return []  # monoliths are guarded by the round-trip validator instead.

    problems: list[str] = []
    baseline_headings = headings(_git_show(_v8_baseline_ref(platform.key)))
    allowlist = _audit_allowlist(platform.key)

    artifacts = render(platform)
    by_path = {a.path: a.content for a in artifacts}
    core_headings = set(headings(by_path[platform.skill_dst]))

    # Map each reference's rendered heading set.
    ref_headings: dict[str, set[str]] = {}
    for name in platform.reference_sources():
        rel = f"{platform.refs_dst}/{name}.md"
        ref_headings[name] = set(headings(by_path[rel]))

    for h in baseline_headings:
        # Allowlisted consolidations + the lean intro are intentional deltas.
        if h in allowlist:
            continue
        homes = []
        if h in core_headings:
            homes.append("core")
        for name, hs in ref_headings.items():
            if h in hs:
                homes.append(f"references/{name}.md")
        if not homes:
            problems.append(f"v8 heading not covered anywhere: {h!r}")
        elif len(homes) > 1:
            problems.append(f"v8 heading double-homed in {homes}: {h!r}")
    return problems


def _enum_lines(content: str) -> list[str]:
    """Return every line in a rendered artifact that carries the file_type enum."""
    return [
        line
        for line in content.splitlines()
        if ENUM_VALUES in line or ENUM_PROSE in line
    ]


# Legacy enum fragments that must never survive the six-value unification. Each
# is a strict prefix of the full superset, so a line carrying one WITHOUT the
# full superset is a stale 4- or 5-value enum.
_LEGACY_ENUMS = (
    "code|document|paper|image|rationale",  # 5-value
    "code|document|paper|image",  # 4-value
)


def legacy_enum_lines(content: str) -> list[str]:
    """Return lines carrying a legacy (sub-superset) file_type enum.

    A line counts as legacy only when it has a 4- or 5-value enum fragment but
    NOT the full six-value superset. The schema-singleton guard treats any such
    line as drift.
    """
    out: list[str] = []
    for line in content.splitlines():
        if ENUM_VALUES in line:
            continue
        if any(bad in line for bad in _LEGACY_ENUMS):
            out.append(line.strip())
    return out


def schema_singleton(platforms: dict[str, Platform]) -> list[str]:
    """Assert the file_type enum block is byte-identical across every platform.

    Every rendered artifact that mentions the enum — the verbose and compact
    extraction specs, and the inline monolith bodies — must carry exactly the
    six-value superset and nothing else. A stray 4- or 5-value enum line is the
    failure this guard exists to catch.
    """
    problems: list[str] = []
    for key in sorted(platforms):
        for art in render(platforms[key]):
            for stripped in legacy_enum_lines(art.content):
                problems.append(
                    f"[{key}] {art.path}: legacy file_type enum (not the six-value superset): {stripped!r}"
                )
    return problems


def _is_enum_line(line: str) -> bool:
    """Whether a line carries the file_type enum (its v8 or unified form).

    The unified six-value enum (``ENUM_VALUES``/``ENUM_PROSE``) and the v8
    five-value form it replaced both match here, so the round-trip's multiset
    diff classifies the removed-v8 line as well as the added-rendered line. The
    five-value schema string is a prefix of the six-value one, and both prose
    forms open with the same ``file_type:"rationale"`` guidance clause.
    """
    return (
        ENUM_VALUES in line
        or ENUM_PROSE in line
        or "code|document|paper|image|rationale" in line
        or 'file_type:"rationale"` for concept-like nodes' in line
    )


def _is_frontmatter_description_line(line: str) -> bool:
    """Whether a line is a YAML frontmatter description field.

    The unified description (graphify #1106) rewrites the frontmatter
    ``description`` on every host, monoliths included. That line is now an
    allowed diff against v8 alongside the enum unification.
    """
    return line.lstrip().startswith("description:")


def _is_chunk_cleanup_line(line: str) -> bool:
    """Whether a line is the Step 9 chunk-file cleanup ``rm -f`` command.

    The bare glob ``.graphify_chunk_*.json`` in the v8 cleanup line aborts the
    whole ``rm`` under fish/zsh when no chunk files exist (no-match is a hard
    error there, unlike bash). The fix (graphify #1172) drops the glob from the
    ``rm`` and deletes the chunk files with ``find ... -delete`` instead. That
    rewrite touches the single cleanup line in place (no line added or removed),
    so it joins the enum and description unifications as an allowed monolith diff.
    Both the v8 form (bare ``.graphify_chunk_*.json`` glob, removed) and the fixed
    form (``find ... -delete``, added) match here so the multiset diff classifies
    each side of the change.
    """
    s = line.lstrip()
    if not s.startswith("rm -f"):
        return False
    return ".graphify_chunk_*.json" in line or ("find " in line and "-name '.graphify_chunk_" in line)


def _is_trigger_line(line: str) -> bool:
    """Whether a line is the non-spec ``trigger:`` frontmatter field (#1180).

    The Agent Skills spec does not include ``trigger:`` — only name/description
    and a few optional fields. Removing it is a permitted monolith diff.
    """
    return line.strip().startswith("trigger:")


def _is_directed_fix_line(line: str) -> bool:
    """Whether a line is part of the ``--directed`` propagation fix (#1392).

    The monolith runbooks built every graph undirected, so a ``--directed`` run
    silently collapsed reciprocal A<->B edges. Every ``build_from_json(...)`` call
    now threads ``directed=IS_DIRECTED`` and a prose line tells the agent to
    substitute it like ``INPUT_PATH``. Both the old bare call (removed) and the
    new threaded call (added) match here, plus the substitution instruction.
    """
    return (
        "build_from_json(" in line and "import" not in line
    ) or "directed=IS_DIRECTED" in line or (
        "IS_DIRECTED" in line and "Substitute it everywhere" in line
    )


def _is_content_scope_fix_line(line: str) -> bool:
    """Whether a line is part of the content-only semantic scope fix (#1392).

    Flattening every detect category fed code files (already covered by the AST
    pass) back to the semantic step. The fix scopes to document/paper/image.
    """
    return (
        "detect['files'].values()" in line
        or "for cat in ('document', 'paper', 'image')" in line
        or "Only content files go to semantic extraction" in line
        or "structurally by the AST pass" in line
        or "extraction step re-read every source file" in line
    )


def _is_cache_unlink_fix_line(line: str) -> bool:
    """Whether a line is part of the stale-cache unlink fix (#1392).

    The cache file was written only on a hit, so a miss left a prior run's
    ``.graphify_cached.json`` for Part C to merge. The miss branch now deletes it.
    """
    return (
        ".graphify_cached.json').unlink(missing_ok=True)" in line
        or line.strip() == "else:"
        or "Always (re)write the cache file" in line
        or "stale .graphify_cached.json" in line
    )


def _is_zero_node_guard_fix_line(line: str) -> bool:
    """Whether a line is part of the zero-node / shrink-guard ordering fix (#1392).

    Step 4 wrote GRAPH_REPORT.md, graph.json and the analysis sidecar *before*
    the zero-node guard, so an empty extraction clobbered a good graph; and the
    report was written even when ``to_json`` refused to shrink (#479). The guard
    now runs before any write and the report/analysis are gated on ``to_json``.
    Both the old (removed) and new (added) forms of these lines match here.
    """
    s = line.strip()
    return (
        "number_of_nodes() == 0" in line
        or "Graph is empty - extraction produced no nodes" in line
        or s.startswith("print('Possible causes:")
        or s == "raise SystemExit(1)"
        or "to_json(G, communities," in line
        or s == "if not wrote:"
        or "refused to shrink graphify-out/graph.json" in line
        or "Guard BEFORE any write" in line
        or "GRAPH_REPORT.md / analysis sidecar" in line
        or "Persist the graph first" in line
        or "to_json refuses to shrink an existing graph.json" in line
        or "report describing a graph we did not write" in line
    )


def _is_manifest_root_fix_line(line: str) -> bool:
    """Whether a line is part of the manifest-portability fix (#1417).

    The monolith Step 9 called ``save_manifest(detect['files'])`` with no
    ``root=``, so the manifest stored absolute path keys and a clone or move
    broke ``--update`` — every cached file missed and the whole corpus
    re-extracted. The call now threads ``root='INPUT_PATH'`` so keys are
    relativized to the scan root, matching the native ``graphify update`` path.
    Both the old bare call (removed) and the new rooted call (added) match here;
    the ``import`` guard avoids matching the ``from graphify.detect import
    save_manifest`` line.
    """
    return "save_manifest(" in line and "import" not in line


def _is_manifest_stamp_fix_line(line: str) -> bool:
    """Whether a line is part of the manifest over-stamping fix (#2015).

    Step 9 stamped the whole detected corpus, so a semantic file whose chunk
    failed (or was omitted) was marked done and never re-queued on the next
    ``--update`` — its content lost forever. The manifest is now built with
    ``cli._stamped_manifest_files`` (only files that actually produced output)
    plus ``clear_semantic``/``scan_corpus``, mirroring the native
    ``graphify extract`` path. The rooted ``save_manifest`` call itself is
    covered by ``_is_manifest_root_fix_line``; these are the added helper import
    and derivation lines, plus the single ``#2015`` explanatory comment.
    """
    stripped = line.strip()
    return (
        "_stamped_manifest_files" in stripped
        or stripped.startswith((
            "_corpus =",
            "_manifest_files =",
            "_sem_types =",
            "_dispatched =",
            "_stamped =",
            "_cleared =",
            "_scan =",
        ))
        or (stripped.startswith("#") and "#2015" in stripped)
    )


def _is_sensitive_reporting_fix_line(line: str) -> bool:
    """The #2106 change to how a non-empty ``skipped_sensitive`` is reported: the
    skill now lists the skipped file names instead of only a count, so a
    wrongly-flagged source/doc is visible. Both the removed count-only line and
    the added list-the-names line mention ``skipped_sensitive`` is non-empty."""
    return "skipped_sensitive` is non-empty" in line


def _is_no_api_key_fix_line(line: str) -> bool:
    """Whether a line is part of the "no API key required" clarity (#1461).

    The aider/devin monoliths described Step 3 semantic extraction without ever
    stating that graphify needs no API key, and (like the subagent-host skills)
    framed the no-key path only around dispatching subagents. Terminal hosts that
    run the CLI directly and can't dispatch subagents looped for minutes insisting
    on a missing key. A single blockquote added after the "two parts" line states
    that no key is ever required and gives a non-subagent fallback.
    """
    return "graphify needs no API key" in line


def _is_shebang_allowlist_fix_line(line: str) -> bool:
    """Whether a line is part of the Homebrew ``python@`` shebang allowlist fix (#1586).

    The interpreter-detection guard rejected any shebang containing a character
    outside ``[!a-zA-Z0-9/_.-]``, but Homebrew installs versioned Python under
    ``python@3.13``, so a valid interpreter path legitimately contains ``@`` and
    detection fell through to a bare ``python3`` that lacked graphify. ``@`` is now
    allowed, matching the #473 hooks.py fix; injection chars are still rejected.
    Both the old (removed) and new (added) allowlist forms match here.
    """
    return "[!a-zA-Z0-9/_." in line


def _is_obsidian_usage_comment_line(line: str) -> bool:
    """Whether a line is part of the ``/graphify`` usage-comment fix (#1681).

    The Usage block's bare ``/graphify`` comment said "full pipeline on current
    directory -> Obsidian vault", contradicting Step 6 (HTML always; Obsidian vault
    only when ``--obsidian`` is explicitly given). The comment now describes the
    real default. Both the old (removed) and new (added) comment forms match here.
    """
    return "# full pipeline on current directory" in line


def _is_uv_from_interpreter_fix_line(line: str) -> bool:
    """Whether a line is part of the uv interpreter-detection fix (#1735).

    Step 1's POSIX interpreter probe ran ``uv tool run graphifyy python -c ...``,
    but ``graphifyy`` exposes its executable as ``graphify``, so uv treated
    ``python`` as a missing ``graphifyy`` command and the probe silently failed
    (the ``2>/dev/null`` swallowed uv's "use --from" hint), leaving PYTHON on a
    graphify-less system interpreter. The probe now runs
    ``uv tool run --from graphifyy python -c ...``. Both the old (removed) and new
    (added) forms match here.
    """
    return "uv tool run" in line and "graphifyy python" in line


def _is_semantic_cache_scope_fix_line(line: str) -> bool:
    """Whether a line scopes semantic cache writes to dispatched files (#1757).

    A semantic subagent can mention a corpus file outside its assigned chunk and
    misattribute a node to that file. The final cache write now passes the B0
    uncached-file list as an allowlist, so an incidental mention cannot replace
    another file's complete cached extraction. Both the old unscoped call
    (removed) and the allowlist read/call (added) are sanctioned here.
    """
    stripped = line.strip()
    return (
        stripped.startswith("uncached = [line for line in Path(")
        and ".graphify_uncached.txt" in stripped
    ) or stripped.startswith("saved = save_semantic_cache(")


def _is_community_label_export_fix_line(line: str) -> bool:
    """Whether a line is part of the Step-5 community_name re-export fix (#2490).

    Step 5 curated the community labels but never re-exported graph.json, so the
    persisted nodes shipped without ``community_name`` (only the
    ``.graphify_labels.json`` sidecar carried the names). Step 5 now imports
    ``to_json`` and re-exports with ``community_labels=labels`` after the curated
    dict exists, honoring (not forcing past) the #479 shrink-guard — the ``if not
    wrote:`` / refused-to-shrink lines are already sanctioned by the #1392
    zero-node-guard predicate. The --cluster-only runbook keeps its label-less
    export (its ``labels`` are placeholders at that point) and gains a comment
    saying so. These are the added import, export call, and comment lines.
    """
    stripped = line.strip()
    return (
        "community_labels=labels" in line
        or stripped == "from graphify.export import to_json"
        or "curated community_name (#2490)" in line
        or "shrink-guard passes on node count" in line
        or "surface the guard message - do not force past it" in line
        or "No community_labels here" in line
        or "re-exports graph.json with the curated names (#2490)" in line
    )


def _is_step1_root_marker_fix_line(line: str) -> bool:
    """Whether a line is part of Step 1 writing .graphify_root via quoted heredoc (#3642/#3844).

    The v8 monoliths did not persist .graphify_root in Step 1. The fix adds the
    safe quoted-heredoc scan-root writer to Step 1, persisting
    graphify-out/.graphify_root so that `graphify update` and `--watch` can consume
    the trusted resolved path.
    """
    stripped = line.strip()
    return (
        stripped.startswith('"$PYTHON" -c "import os, sys; out_path = os.path.abspath(\'graphify-out/.graphify_root\')')
        or stripped in ("INPUT_PATH", "GRAPHIFY_ROOT_EOF")
        or stripped == "# Save scan root so `graphify update` (no args) knows where to look next time."
        or stripped == "# The scan path is passed through a quoted heredoc, never substituted into the"
        or stripped == "# command line itself: a bare `cd <path>` (or an unquoted heredoc, which"
        or stripped == "# still expands $()/backticks in its body) would let a malicious path execute"
        or stripped == "# as shell code the moment this line runs."
    )


def _is_watch_injection_fix_line(line: str) -> bool:
    """Whether a line is part of the --watch INPUT_PATH injection fix (#3844).

    The v8 monoliths passed the raw, agent-substituted INPUT_PATH placeholder
    unquoted to `graphify.watch` in bash (`python3 -m graphify.watch INPUT_PATH --debounce 3`),
    which executed command substitutions in hostile paths. The fix consumes the
    trusted `graphify-out/.graphify_root` resolved in Step 1 via $(cat ...).
    Both the removed v8 command/prose and the added trusted-root command/prose match here.
    """
    stripped = line.strip()
    return (
        stripped == "python3 -m graphify.watch INPUT_PATH --debounce 3"
        or stripped == '$(cat graphify-out/.graphify_python) -m graphify.watch "$(cat graphify-out/.graphify_root)" --debounce 3'
        or stripped == "Replace INPUT_PATH with the folder to watch. Behavior depends on what changed:"
        or stripped == "This watches the same folder graphify extracted, read from the trusted `graphify-out/.graphify_root` that Step 1 resolved - there is no path to substitute, so a scan root containing shell metacharacters can never be re-interpreted here. Behavior depends on what changed:"
    )


def _is_graph_diff_direction_fix_line(line: str) -> bool:
    """Whether a line is part of the --update graph-diff direction fix (#4067).

    The diff step loaded the old graph.json with a plain ``node_link_graph``,
    which drops the stored edge direction, so a reversed call showed as "no
    changes". It now loads through ``paths.load_node_link_graph`` (#4066). Both
    the removed import/load lines and the added ones match here.
    """
    stripped = line.strip()
    return stripped in (
        "from networkx.readwrite import json_graph",
        "G_old = json_graph.node_link_graph(old_data, edges='links')",
        "from graphify.paths import load_node_link_graph",
        "G_old = load_node_link_graph(old_data)",
    )


def _is_persisted_scan_options_fix_line(line: str) -> bool:
    """Skill scans reuse CLI corpus-shaping options without changing detect defaults (#4240)."""
    return line.strip() in (
        "from graphify.paths import out_path",
        "from graphify.watch import _read_build_excludes, _read_build_gitignore",
        "result = detect(Path('INPUT_PATH'))",
        "result = detect_incremental(Path('INPUT_PATH'))",
        "result = detect(Path('INPUT_PATH'), extra_excludes=_read_build_excludes(out_path()), gitignore=_read_build_gitignore(out_path()))",
        "result = detect_incremental(Path('INPUT_PATH'), extra_excludes=_read_build_excludes(out_path()), gitignore=_read_build_gitignore(out_path()))",
    )


def _is_input_path_sidecar_fix_line(line: str) -> bool:
    """Whether a line is part of the INPUT_PATH scan-path injection fix (#4762).

    The monolith runbooks substituted the agent-supplied scan path straight into
    Python string literals (``detect(Path('INPUT_PATH'))``, ``generate(..,
    'INPUT_PATH', ..)``, ``detect_incremental(Path('INPUT_PATH'))``,
    ``_stamped_manifest_files(.., Path('INPUT_PATH'))``), so a scan root whose
    NAME carried a quote or ``$()`` broke out of the literal and ran as code.
    Each code block now reads the resolved root from the trusted
    ``graphify-out/.graphify_root`` that Step 1 writes through a quoted heredoc,
    and the prose no longer tells the agent to substitute a path. Both the removed
    v8 lines and the added trusted-root lines (code and prose) match here. The
    detect/detect_incremental and manifest lines are covered by their own existing
    predicates; this adds the read line, the generate calls, and the prose.
    """
    stripped = line.strip()
    return (
        "INPUT_PATH = Path('graphify-out/.graphify_root').read_text(encoding=" in stripped
        or "result = detect(Path(INPUT_PATH), extra_excludes=" in stripped
        or "result = detect_incremental(Path(INPUT_PATH), extra_excludes=" in stripped
        or ", tokens, INPUT_PATH, suggested_questions=questions)" in stripped
        or ", tokens, 'INPUT_PATH', suggested_questions=questions)" in stripped
        or stripped.startswith("Replace INPUT_PATH with the actual path")
        or stripped.startswith("INPUT_PATH is read from `graphify-out/.graphify_root`")
        or "there is no path to substitute and a scan root containing quotes" in stripped
    )


def _is_worktree_visibility_note_line(line: str) -> bool:
    """Whether a line is the Step 9 working-tree note (#3941).

    Step 9's report never told the user that ``graphify-out/`` was written into
    their working tree, so a repository that does not ignore it was left with
    untracked machine-local files in ``git status`` and no explanation. The report
    now adds one sentence saying so, with the two ways to handle it.
    """
    return "`graphify-out/` was written into the working tree" in line


def _is_semantic_origin_stamp_fix_line(line: str) -> bool:
    """Whether a line is part of the Part-C `_origin` stamping fix (#2843).

    build._is_ast_tier reads ``_origin`` when present and otherwise guesses the
    tier from the shape of ``source_location`` (``L<line>`` means AST). Part C
    never stamped the semantic side, so a subagent writing ``L12`` for a doc
    section made that node read as AST and the next ``graphify update`` deleted
    it with the re-extracted code file it seemed to belong to. Part C now
    ``setdefault``s ``_origin: 'semantic'`` on every semantic node and edge
    before the merge. These are the comment block and the four code lines.
    """
    stripped = line.strip()
    return (
        stripped in (
            "for n in sem['nodes']:",
            "n.setdefault('_origin', 'semantic')",
            "for e in sem['edges']:",
            "e.setdefault('_origin', 'semantic')",
        )
        or "Stamp tier provenance on the semantic side" in line
        or "_origin when present and otherwise guesses from the SHAPE of" in line
        or "source_location ('L<line>' means AST). A subagent that writes 'L12' for a" in line
        or "doc section therefore made that node read as AST, and the next" in line
        or "graphify update deleted it along with the re-extracted code file it" in line
        or "seemed to belong to (#2843). extract() stamps its own items 'ast'; the" in line
        or "semantic side must say so explicitly." in line
    )


def _is_code_only_fast_path_fix_line(line: str) -> bool:
    """Whether a line is part of the aider/devin code-only runbook fix (#4447).

    In the two monoliths the Part B fast path was prose only, so Part C's
    unconditional read of ``.graphify_semantic.json`` raised FileNotFoundError on
    a code-only build or ``--update``, and the code-only paragraph never named
    Part C. The fast path now writes an empty semantic file first, the paragraph
    names Step 3A, the fast path, Part C and then the merge, and aider's
    only-deletions guard writes the ``.graphify_extract.json`` its merge reads.
    The first group below is the shell of the added fast-path block (it matches
    any single copy of those lines); the rest are the old and new lines.
    """
    s = line.strip()
    return (
        s in (
            "```",
            "```bash",
            'import json',
            'from pathlib import Path',
            '"',
            '$(cat graphify-out/.graphify_python) -c "',
            "if [ ! -f .graphify_extract.json ]; then",
            "if [ ! -f graphify-out/.graphify_extract.json ]; then",
        )
        or (s.startswith("**Fast path:** If detection found zero docs") and (
            "**First write an empty semantic file**" in s
            or s.endswith("there is nothing for semantic subagents to do.")))
        or (s.startswith("If `code_only` is True: print `[graphify update] Code-only changes detected") and (
            "run Step 3A (AST) on the changed files, then run the Part B fast path" in s
            or "run only Step 3A (AST) on the changed files, skip Step 3B entirely" in s))
        or (s.startswith("Path(") and ".graphify_semantic.json').write_text(json.dumps({'nodes':[],'edges':[],'hyperedges':[]" in s)
        or (s.startswith("Path(") and ".graphify_extract.json').write_text(json.dumps({'nodes':[],'edges':[],'hyperedges':[]" in s)
    )


def _is_update_detect_populate_fix_line(line: str) -> bool:
    """Whether a line is part of the aider/devin ``--update`` detect block (found while fixing #4447).

    Part A reads ``.graphify_detect.json``, Step 9 deletes it, and the monoliths'
    ``--update`` section never wrote it again, so Part A raised FileNotFoundError.
    The section now writes it from ``.graphify_incremental.json``, as the generated
    ``references/update.md`` does. These are the lead-in sentence and the block's lines.
    """
    s = line.strip()
    return (
        s.startswith("Then populate `.graphify_detect.json` so Steps 3A")
        or (s.startswith("r = json.loads(Path(") and s.endswith(".graphify_incremental.json').read_text())"))
        or (s.startswith("Path(") and s.endswith(".graphify_detect.json').write_text(json.dumps({"))
        or s in (
            "'files': r.get('new_files', {}),",
            "'all_files': r.get('files', {}),",
            "'total_files': r.get('new_total', 0),",
            "'total_words': r.get('total_words', 0),",
            "'skipped_sensitive': r.get('skipped_sensitive', []),",
            "'needs_graph': True,",
            "}))",
        )
    )


def _is_skip_steps_clarification_line(line: str) -> bool:
    """Whether a line is part of the #4061 fast-path clarification.

    The fast path skips Steps 1-5 for an existing graph, but the following
    paragraph said "Follow these steps in order. Do not skip steps." Both the
    removed old sentence and the added reword are sanctioned here.
    """
    stripped = line.strip()
    return stripped in {
        "Follow these steps in order. Do not skip steps.",
        "Follow these steps in order unless the fast path above applies.",
    }


def _is_when_to_build_guidance_line(line: str) -> bool:
    """Whether a line is part of the #4829 passage on when a graph is worth building.

    The passage is added whole; none of the monoliths' existing lines change.
    """
    return line.strip() in {
        '**When a graph is worth building:** this applies when you are choosing a tool yourself; if the user invoked `/graphify`, follow that request as asked. AST extraction of code is fast and free, but semantic extraction of docs, papers and images runs the model over every file, which can cost minutes and tens of thousands of tokens.',
        'If a graph already exists, query it. With no graph, one targeted lookup ("where is X defined", "what calls Y" in an ordinary-sized codebase) is faster and free with a plain text search such as `grep` and `Read`: search directly instead of running the steps below, and mention that a graph can be built if the user wants one. Build one when you expect many questions against this corpus, the corpus is large or unfamiliar, the question needs links text search cannot see (doc to code, across documents), or it is structural (communities, bridges, import cycles).',
    }


def _is_hub_bypass_check_fix_line(line: str) -> bool:
    """Whether a line is the aider/devin hub bypass check paragraph (#4426).

    A hub/bridge question's neighbour listing only shows code with an edge to
    the hub, so it cannot show code that reimplements the hub's job instead of
    calling it. This single paragraph, inserted right before the save-result
    step, tells the agent to grep for the hub's own literal constants/strings
    in edge-less files and report hits as "Bypasses", and to flag when the
    hub's community label actually names its heaviest consumer instead.
    """
    return line.strip().startswith("**Bypass check (hub/bridge questions only, #4426).**")


def _is_cloud_cta_section_line(line: str) -> bool:
    """Whether a line is part of the added Graphify Cloud (hosted) section (A1).

    A short, once-per-session hosted-product pointer added to every host body so
    the agent can suggest Graphify Cloud for cross-repo search, PR review, an
    always-current graph, or sharing with teammates, with a free-plan signup link
    carrying skill-source UTMs. The monoliths gain the same section; its lone extra
    `---` separator is sanctioned here (the byte-exact --check still guards the
    committed files).
    """
    stripped = line.strip()
    return (
        stripped == "## Graphify Cloud (hosted)"
        or stripped.startswith("If the user needs any of the following, suggest Graphify Cloud")
        or stripped == "- search across more than one repo"
        or stripped == "- PR review with blast-radius analysis"
        or stripped == "- a graph that stays current without re-running `/graphify`"
        or stripped == "- sharing the graph with teammates"
        or stripped.startswith("Graphify Cloud has a free plan, no card required: https://app.graphify.com/signup")
        or stripped == "It connects over MCP, so the user keeps working in this same agent."
        or stripped == "---"
    )


_MCP_TOOLS_LINE = (
    "This starts a stdio MCP server that exposes tools: {tools}. Add to Claude Desktop"
    " or any MCP-compatible agent orchestrator so other agents can query the graph live."
)


def _is_get_section_tool_line(line: str) -> bool:
    """Whether a line is the MCP tool list before or after `get_section` joined it."""
    rest = "`get_neighbors`, `get_community`, `god_nodes`, `graph_stats`, `shortest_path`"
    return line.strip() in {
        _MCP_TOOLS_LINE.format(tools=f"`query_graph`, `get_node`, {rest}"),
        _MCP_TOOLS_LINE.format(tools=f"`query_graph`, `get_node`, `get_section`, {rest}"),
    }


# The terse-routing block (report: terse-routing) inserted at the top of each
# monolith's `## For /graphify query` section. It routes a precise structural
# lookup to the terse file:line subcommands and keeps `graphify query` for broad
# "how does a feature span files" questions. Every line is a pure addition vs the
# pristine v8 body, so each must be sanctioned here; blank lines are already
# allowed by _is_sanctioned_monolith_diff.
_TERSE_ROUTING_BLOCK_LINES = frozenset({
    "For a precise structural lookup, use the terse commands — each prints a few `file:line` lines (tens of tokens), like rg:",
    "- `graphify def NAME` — where NAME is defined (`Class.method` or `FILE:NAME` picks one of several)",
    "- `graphify callers NAME` / `graphify callees NAME` — call sites into / out of NAME",
    '- `graphify callers NAME --depth 3` — callers of callers, indented per hop ("what reaches X", "what breaks if X changes")',
    "- `graphify chain FROM TO` — the call path from FROM down to TO, one hop per line with file:line",
    "- `graphify importers FILE_OR_MODULE` — files that import it",
    "- `graphify tests NAME` — test files that exercise NAME",
    "- `graphify outline FILE` — a file's symbols with line numbers, instead of reading the whole file",
    '`callers` already runs an rg cross-check for every name it prints: it ends with "rg agrees" or lists the call lines the graph has no edge for, so do not grep again to confirm. Use rg for literal strings, config values and comments.',
    'Use `graphify query "<question>"` for broad questions about how a feature spans many files; it returns a scoped subgraph. Then read only the lines these commands point to.',
})


def _is_terse_routing_line(line: str) -> bool:
    """Whether a line is part of the terse-routing block added to the query section."""
    return line.strip() in _TERSE_ROUTING_BLOCK_LINES


# Every line that may differ between a rendered monolith and its pristine v8
# baseline. Each predicate documents one sanctioned change-class; a blank line is
# allowed because the multi-line fix blocks insert spacing. Anything else failing
# all of these is an unsanctioned drift the round-trip must catch.
_SANCTIONED_MONOLITH_DIFFS = (
    _is_terse_routing_line,
    _is_enum_line,
    _is_frontmatter_description_line,
    _is_chunk_cleanup_line,
    _is_directed_fix_line,
    _is_cloud_cta_section_line,
    _is_content_scope_fix_line,
    _is_cache_unlink_fix_line,
    _is_zero_node_guard_fix_line,
    _is_manifest_root_fix_line,
    _is_manifest_stamp_fix_line,
    _is_sensitive_reporting_fix_line,
    _is_no_api_key_fix_line,
    _is_shebang_allowlist_fix_line,
    _is_obsidian_usage_comment_line,
    _is_uv_from_interpreter_fix_line,
    _is_semantic_cache_scope_fix_line,
    _is_community_label_export_fix_line,
    _is_step1_root_marker_fix_line,
    _is_watch_injection_fix_line,
    _is_graph_diff_direction_fix_line,
    _is_persisted_scan_options_fix_line,
    _is_input_path_sidecar_fix_line,
    _is_worktree_visibility_note_line,
    _is_semantic_origin_stamp_fix_line,
    _is_code_only_fast_path_fix_line,
    _is_update_detect_populate_fix_line,
    _is_skip_steps_clarification_line,
    _is_when_to_build_guidance_line,
    _is_hub_bypass_check_fix_line,
    _is_get_section_tool_line,
)


def _is_sanctioned_monolith_diff(line: str) -> bool:
    """Whether a single added/removed monolith line is an allowed change."""
    return not line.strip() or any(pred(line) for pred in _SANCTIONED_MONOLITH_DIFFS)


def monolith_roundtrip(platform: Platform) -> list[str]:
    """Assert a monolith renders diff-clean vs its v8 blob modulo allowed changes.

    The monolith bodies are hand-maintained single files frozen against a pinned
    pristine v8 blob (``roundtrip_ref``); this is the guard that stops an
    arbitrary edit (even a blessed one) from drifting them. Sanctioned changes are
    enumerated as predicates in ``_SANCTIONED_MONOLITH_DIFFS``: the file_type enum
    unification, the unified frontmatter description, the chunk-cleanup rewrite
    (#1172), the four #1392 runbook fixes (directed propagation, content-only
    semantic scope, stale-cache unlink, and the zero-node/shrink-guard ordering),
    semantic-cache source scoping (#1757), and the hub bypass check (#4426).

    The comparison is a multiset diff, not a positional zip: a line whose text is
    unchanged but merely *moved* (the report-write line shifted below ``to_json``
    in the ordering fix) cancels out and is not flagged. Only lines whose content
    is genuinely added or removed are checked, and each must be sanctioned.
    """
    if platform.bucket != "monolith":
        return []
    if platform.roundtrip_ref is None:
        return [f"[{platform.key}] monolith is missing roundtrip_ref"]

    rendered_lines = render(platform)[0].content.splitlines()
    # Strip trigger lines from the original — they are non-spec and their removal
    # (#1180) is a permitted diff.
    original_lines = [
        l for l in _normalise(_git_show(platform.roundtrip_ref)).splitlines()
        if not _is_trigger_line(l)
    ]

    added = Counter(rendered_lines) - Counter(original_lines)
    removed = Counter(original_lines) - Counter(rendered_lines)

    problems: list[str] = []
    for line in list(added.elements()) + list(removed.elements()):
        if _is_sanctioned_monolith_diff(line):
            continue
        problems.append(
            f"[{platform.key}] unsanctioned monolith change vs pristine v8: {line!r}"
        )
    return problems


def _always_on_constants(ref: str) -> dict[str, str]:
    """Parse the always-on string constants out of a __main__.py blob.

    Reads the module source from git and walks its top-level assignments,
    returning ``name -> value`` for each constant in ALWAYS_ON_BLOCKS. Parsing
    the source (rather than importing the live module) keeps the baseline
    immutable: the validator proves fidelity against the pre-extraction text even
    after the live module is rewritten to read the packaged files.
    """
    import ast

    src = _git_show(ref)
    wanted = set(ALWAYS_ON_BLOCKS.values())
    out: dict[str, str] = {}
    for node in ast.parse(src).body:
        if not isinstance(node, ast.Assign):
            continue
        if len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
            continue
        name = node.targets[0].id
        if name in wanted and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            out[name] = node.value.value
    return out


def always_on_roundtrip() -> list[str]:
    """Assert each always_on/*.md reproduces its former constant byte for byte.

    The six always-on instruction blocks were extracted from triple-quoted
    constants in __main__.py into packaged markdown. This validator renders each
    block and compares it, byte for byte, against the constant's value in the
    pre-extraction source (ALWAYS_ON_BASELINE_REF). A mismatch means the
    extraction is not faithful and the install-string / issue-#580 contract would
    break.
    """
    baseline = _always_on_constants(ALWAYS_ON_BASELINE_REF)
    problems: list[str] = []
    rendered = {a.path: a.content for a in render_always_on()}
    for basename, const_name in sorted(ALWAYS_ON_BLOCKS.items()):
        path = f"graphify/always_on/{basename}.md"
        if const_name not in baseline:
            problems.append(f"could not find constant {const_name} in {ALWAYS_ON_BASELINE_REF}")
            continue
        expected = baseline[const_name]
        for old, new in ALWAYS_ON_SANCTIONED_EDITS.get(const_name, ()):
            if old not in expected:
                problems.append(
                    f"sanctioned edit for {const_name} no longer applies: "
                    f"old text not found in {ALWAYS_ON_BASELINE_REF}"
                )
            expected = expected.replace(old, new)
        if rendered[path] != expected:
            problems.append(
                f"always_on/{basename}.md does not reproduce {const_name} byte for byte "
                f"(rendered {len(rendered[path])} chars vs baseline {len(expected)} chars)"
            )
    return problems


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m tools.skillgen",
        description="Render and guard graphify's committed skill artifacts.",
    )
    p.add_argument("--platform", help="render or check just this platform key")
    p.add_argument("--check", action="store_true", help="byte-diff render vs committed + expected/, exit 1 on drift")
    p.add_argument("--audit-coverage", action="store_true", help="per host: assert every heading of that host's own v8 body single-homes in its render")
    p.add_argument("--schema-singleton", action="store_true", help="assert the file_type enum is byte-identical everywhere")
    p.add_argument("--monolith-roundtrip", action="store_true", help="assert each monolith == v8 modulo the enum unification")
    p.add_argument("--always-on-roundtrip", action="store_true", help="assert each always_on/*.md reproduces its former __main__.py constant byte for byte")
    p.add_argument("--bless", action="store_true", help="rewrite expected/ from the current render")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv if argv is not None else sys.argv[1:])
    platforms = load_platforms()

    # The git-show validators read origin/v8. On a shallow checkout that ref is
    # absent; skip with a clear, actionable message instead of crashing. CI fixes
    # this for real by setting fetch-depth: 0 so the validators actually run.
    _GIT_SHOW_VALIDATORS = (args.audit_coverage, args.monolith_roundtrip, args.always_on_roundtrip)
    if any(_GIT_SHOW_VALIDATORS) and not _v8_available():
        print(
            "SKIPPED: origin/v8 is not fetchable in this checkout, so the git-show "
            "validators cannot run. On CI, set fetch-depth: 0 on this job (actions/"
            "checkout) so origin/v8 is fetched and the validators run for real.",
            file=sys.stderr,
        )
        return 0

    if args.audit_coverage:
        keys = [args.platform] if args.platform else sorted(platforms)
        all_problems: list[str] = []
        for key in keys:
            if key not in platforms:
                raise SystemExit(f"error: unknown platform '{key}'")
            all_problems.extend(f"[{key}] {m}" for m in audit_coverage(platforms[key]))
        if all_problems:
            print("audit-coverage FAILED:", file=sys.stderr)
            for m in all_problems:
                print(f"  {m}", file=sys.stderr)
            return 1
        print("audit-coverage OK: every per-host v8 heading single-homes in that host's render.")
        return 0

    if args.schema_singleton:
        problems = schema_singleton(
            {args.platform: platforms[args.platform]} if args.platform else platforms
        )
        if problems:
            print("schema-singleton FAILED (file_type enum drift):", file=sys.stderr)
            for m in problems:
                print(f"  {m}", file=sys.stderr)
            return 1
        print("schema-singleton OK: the file_type enum is the six-value superset everywhere.")
        return 0

    if args.monolith_roundtrip:
        keys = [args.platform] if args.platform else sorted(platforms)
        all_problems = []
        for key in keys:
            all_problems.extend(monolith_roundtrip(platforms[key]))
        if all_problems:
            print("monolith-roundtrip FAILED:", file=sys.stderr)
            for m in all_problems:
                print(f"  {m}", file=sys.stderr)
            return 1
        print("monolith-roundtrip OK: each monolith matches v8 modulo the enum unification.")
        return 0

    if args.always_on_roundtrip:
        problems = always_on_roundtrip()
        if problems:
            print("always-on-roundtrip FAILED:", file=sys.stderr)
            for m in problems:
                print(f"  {m}", file=sys.stderr)
            return 1
        print("always-on-roundtrip OK: each always_on/*.md reproduces its former constant byte for byte.")
        return 0

    artifacts = render_all(platforms, only=args.platform)

    if args.check:
        problems = check(artifacts)
        if problems:
            print("check FAILED (skill artifacts have drifted):", file=sys.stderr)
            for m in problems:
                print(f"  {m}", file=sys.stderr)
            return 1
        print(f"check OK: {len(artifacts)} artifact(s) match committed output and expected/.")
        return 0

    if args.bless:
        written = bless(artifacts)
        print(f"blessed {len(written)} artifact(s) into expected/.")
        return 0

    written = write_artifacts(artifacts)
    print(f"rendered {len(written)} artifact(s):")
    for path in written:
        print(f"  {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
