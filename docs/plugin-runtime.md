# Managed Claude Code and Codex plugin runtime

The native plugin includes the complete Graphify workflow and provisions its own
Python, package installer and Graphify environment. The CLI, MCP server, generated
skill commands, native hooks and opt-in persistent integrations all enter through
`bin/graphify-plugin`. An existing global `graphify`, `uv`, `uvx` or Python install
is not used as a fallback.

This implements the software/runtime and migration paths requested in
[issue #5606](https://github.com/Graphify-Labs/graphify/issues/5606). Host-client and
platform acceptance remain explicit in the verification section below.

## Install and first use

Install the repository's native plugin using the client's plugin manager. For
Claude Code, the marketplace and plugin are both named `graphify`:

```text
/plugin marketplace add Graphify-Labs/graphify
/plugin install graphify@graphify
```

Codex uses the repository's portable `plugin.json` / `mcp.json` package and its
`.codex-plugin` overlay. Use a Codex release with portable Agent Plugins support.
Older compatibility-only loaders must be upgraded before using this distribution;
they do not provide the same relative-executable path handling. No additional
manual MCP registration is required.

On first use, the launcher downloads a pinned, SHA-256-verified uv release from
Astral's official release, obtains the configured private Python, and installs
Graphify from the **bundled source snapshot** with `uv sync --frozen --no-dev
--no-editable`. It uses the committed `uv.lock`; it does not silently substitute
the latest PyPI Graphify package for the plugin's code.

The first preparation needs network access to obtain the installer, Python and
uncached dependencies. A complete cached environment can be reused offline.
Linux/macOS bootstrap requires the OS shell, archive/hash utilities, and curl or
wget. Native Windows bootstrap uses its bundled executable bridge and Windows
PowerShell. Do not replace the Windows executable with a `.cmd` workaround or
assume that a shell script itself is a Windows executable.

The client still controls plugin trust, MCP approval and tool permissions.
Software installation does not supply database servers, paid accounts, API keys,
cloud permissions, browser sessions or GPU drivers. Existing provider credentials
and project settings remain user-owned.

## One entry point

`<PLUGIN_ROOT>` below means the absolute directory containing the installed
plugin manifests and `bin/`. Resolve it from the installed skill location; do not
use the current project directory as the plugin root.

| Mode | Runs |
|---|---|
| `cli …` | The canonical `python -m graphify …` command in the private environment |
| `python …` | Python snippets and public Graphify APIs in that same environment |
| `mcp …` | The canonical MCP server, with the same bundled code and installed profiles |
| `manage …` | Runtime preparation, profiles, migration and lifecycle operations |

For POSIX shells:

```sh
"<PLUGIN_ROOT>/bin/graphify-plugin" manage prepare core
"<PLUGIN_ROOT>/bin/graphify-plugin" --project "/path/to/project" cli query "Where is authentication handled?"
"<PLUGIN_ROOT>/bin/graphify-plugin" --project "/path/to/project" cli update .
```

For native Windows PowerShell:

```powershell
& '<PLUGIN_ROOT>/bin/graphify-plugin.exe' manage prepare core
& '<PLUGIN_ROOT>/bin/graphify-plugin.exe' --project 'G:\Projects\Example' cli query 'Where is authentication handled?'
& '<PLUGIN_ROOT>/bin/graphify-plugin.exe' --project 'G:\Projects\Example' cli update .
```

The shared `skills/graphify/SKILL.md` selects the appropriate Claude/Codex and
POSIX/PowerShell workflow. Those references are generated from the authoritative
skill fragments, so the managed plugin retains the extraction, query, analysis,
export, transcription, update and watch workflows rather than a shortened copy.

## Runtime storage and optional features

Set `GRAPHIFY_PLUGIN_HOME` to a dedicated directory outside the plugin cache to
choose the runtime location. Defaults are:

| Platform | Default |
|---|---|
| Linux | `$XDG_DATA_HOME/graphify-plugin`, or `~/.local/share/graphify-plugin` |
| macOS | `~/Library/Application Support/graphify-plugin` |
| Windows | `%LOCALAPPDATA%\graphify-plugin` |

The runtime refuses an unrelated nonempty directory and checks ownership markers.
Its bootstrap, source snapshots, version/profile-addressed environments and state
live under that directory. Project graphs, exports, `.graphifyrc`, provider
configuration and instruction files stay in their existing locations. A client
pruning an old plugin cache does not erase the durable source snapshots used by
terminal commands or Git hooks.

```text
graphify-plugin manage profiles
graphify-plugin manage prepare documents media watch
graphify-plugin manage prepare all
graphify-plugin manage status
```

In these abbreviated examples, `graphify-plugin` means the resolved bundled
launcher or its durable counterpart under `<GRAPHIFY_PLUGIN_HOME>/bin/`.
The runtime does not modify global PATH. To use the stable terminal `graphify`
command, invoke that directory's executable or add that directory to the user's
PATH deliberately.

Profiles group the actual package extras: core, documents, media, watch,
databases, providers, languages and analysis. Individual extras are also accepted.
`all` is derived from every declared optional extra, rather than a second
hand-maintained list. Profiles accumulate. Broad build/update/extraction and
Python workflows select the complete profile; specific commands enable the
required optional software before entering the canonical implementation.

## Capability routing and acceptance matrix

[`plugin/capabilities.json`](../plugin/capabilities.json) is the generated command,
extra and client inventory for the current package version. Every canonical CLI
command remains reachable as `cli <command> ...`; every public Python workflow is
reachable as `python ...`. The launcher does not duplicate extraction/query
algorithms. The table groups those entry points and identifies what still needs
real host or service acceptance. A dependency-install pass alone does not count
as a successful external-service workflow.

| Capability | Managed path / software profile | Preserved configuration and data | Verification |
|---|---|---|---|
| Existing-graph queries, paths, explanations, analysis | `cli query/path/explain/...`; core | Selected project, output path and graph provenance | Canonical query/analysis suites; runtime routing tests |
| Build, extract, update, add, cluster | Matching CLI or generated Python workflow; all | Scan root, ignore rules, caches and incremental metadata | Canonical extraction suites; real separate-project update in `plugin_smoke.py --all-features` |
| Reports, HTML, wiki and other exports | Canonical export CLI/API; all for Python, required export extra for CLI | Existing graph and requested export destination | Canonical export suites; generated workflow checks |
| Global graphs, merge and GitHub/PR workflows | Canonical CLI and generated references | Global registry, selected graph paths and user Git authentication | Canonical global/merge suites; authenticated remote use remains host acceptance |
| PDF, Office and Google document conversion | documents, or all | Input files, selected corpus, Google access where required | Canonical PDF/Office suites; authenticated document access remains service acceptance |
| Audio/video transcription and URL media | media/video, or all | Transcription options, model cache and source provenance | Canonical transcription tests and installed profile; real models, remote media and GPU use remain acceptance |
| Optional language grammars | languages, individual extra, or all | Source encoding and language overrides | Canonical language suites; frozen dependency installation |
| Database imports/exports | databases or selected database extra | User endpoint, credentials, schema and graph selection | Existing backend tests; live database round-trip remains service acceptance |
| Model providers | providers or selected provider extra | Existing provider settings and user credentials | Existing provider tests; authenticated inference remains service acceptance |
| MCP tools and all six resources | `mcp`; core | Default/explicit project and relative/absolute custom output | SDK 1.x/2.x tests; real stdio multi-project smoke |
| Claude/Codex native skills and hooks | Generated client/shell variants and native manifests | Client trust, permissions and project selection | Generation/manifest tests and hook regressions; live client activation remains acceptance |
| Git hooks and merge driver | `manage integrations enable git`; all | Existing non-Graphify hooks and repository configuration | Owned integration and canonical hook tests; real client/repository acceptance |
| Watch workers | `manage integrations start watch`; all | Project scope, output settings and owned lease | Canonical watch/ownership tests; long-running platform acceptance |
| Always-on project instructions | `manage integrations enable instructions`; core | Surrounding CLAUDE.md/AGENTS.md text | Unit tests and real enable/disable smoke for both clients |
| Migration, update, rollback and removal | `manage ...` | Project graphs, configuration, backups and prior runtimes | Boundary/regression tests and cached/offline/disable smoke; host-uninstall limitations below |

All rows apply to both target clients through their appropriate generated shell
workflow. Bootstrap assets cover GNU Linux and macOS on x86-64/ARM64, and Windows
uv on x86-64/ARM64. The checked-in Windows bridge is x86-64; ARM64 Windows therefore
requires the OS's x64 application support and is not a native ARM64 verification
claim. Linux x86-64 was exercised locally. The smoke workflow adds Ubuntu,
macOS and Windows runner checks; their results must be reviewed before claiming
those platforms are validated. Alpine/musl and other architectures are not
supported by the current bootstrap.

## Project paths and MCP resources

The launcher selects a project from `--project`, `GRAPHIFY_PLUGIN_PROJECT`,
`CLAUDE_PROJECT_DIR`, then the caller's working directory. Child CLI/Python
commands run in that selected directory without changing the parent process.
`GRAPHIFY_OUT` keeps its normal meaning: relative output names are relative to the
project; absolute output paths select shared output. Canonical `.graphifyrc`
behavior is preserved.

For the MCP server, an explicit graph path (`--graph` or the positional argument)
wins. Otherwise `--project`, then `GRAPHIFY_PLUGIN_PROJECT`, then the process
working directory chooses the graph. Every MCP tool supports `project_path` for
per-request selection, and a server can handle several projects without leaking
one request's graph into another.

**Codex portable MCP starts in the plugin package directory.** Pass the actual
workspace directory as `project_path` on MCP tool calls. The generated Codex skill
states this requirement. A single-project setup can also forward
`GRAPHIFY_PLUGIN_PROJECT`. Do not assume that the portable MCP host inherits the
workspace's CWD or that `${CLAUDE_PLUGIN_ROOT}` is expanded by a legacy Codex MCP
configuration parser. This behavior follows Codex's
[portable plugin normalization](https://github.com/openai/codex/blob/main/codex-rs/codex-mcp/src/agent_plugin_config.rs).

**Shell-read nudges use literal command evidence.** Current Codex hooks label
shell calls `Bash` and forward only the raw command, without the selected shell
([payload implementation](https://github.com/openai/codex/blob/ae78265f08244e7543e783f217a8b07102653208/codex-rs/core/src/tools/handlers/unified_exec/exec_command.rs#L336-L347)).
Bare `type` and `gc` therefore stay silent: Bash's `type` is command lookup, and
the hook cannot safely assume a PowerShell alias. A leading `Get-Content` or a
literal `pwsh`/`powershell -Command` invocation selects PowerShell reading;
the latter also supports `type`/`gc`. Ordinary Bash reads retain their existing
parser, including heredoc/prose filtering. Unsupported or dynamic commands do
not receive a file-read nudge and remain executable. These hooks are advisory;
the command itself and the plugin's CLI/MCP functionality are unaffected.

All six resources have discoverable project templates:

```text
graphify://report{?project_path}
graphify://stats{?project_path}
graphify://god-nodes{?project_path}
graphify://surprises{?project_path}
graphify://audit{?project_path}
graphify://questions{?project_path}
```

URL-encode the project directory when expanding the query. Without a query,
existing resource URIs continue to use the configured default graph. Blank,
duplicate and unknown query parameters are rejected. Resource selection uses the
same graph cache/output resolution as tools.

## Migrate an existing installation

Start with a read-only inventory for the selected project:

```text
graphify-plugin --project <PROJECT> manage migration status
```

The inventory reports executable locations, old copied skills, candidate manual
MCP registrations, hooks and instruction files. It does not print credential
values. Review ambiguous/custom registrations before removing them. In
particular, Codex TOML tables and compound shell commands require review rather
than guessed ownership.

After confirming that the new plugin serves the intended project, remove only
selected duplicates:

```text
graphify-plugin --project <PROJECT> manage migration remove-mcp --path <JSON_FILE> --server <SERVER_NAME>
graphify-plugin --project <PROJECT> manage migration remove-hooks --path <JSON_FILE>
graphify-plugin --project <PROJECT> manage migration archive-skill --path <LEGACY_GRAPHIFY_SKILL_DIRECTORY>
```

JSON changes preserve unrelated entries and save a restricted backup first.
Legacy skill archival requires a stamped Graphify skill and renames it so it can
be restored. Old pip/uv/pipx environments are listed for review, not recursively
deleted by guessing their ownership. Once the managed workflow has passed your
project checks, remove the selected old package through its original package
manager and repeat the checks with the old executables absent from PATH.

Existing graph output and cache/provenance artifacts can be reused. Do not delete
project data, `.graphifyrc`, provider credentials or custom integration settings
as part of software migration.

Migration status reports malformed JSON configuration sections with their
locations and continues inspecting valid sections and other files. It does not
print configuration values or modify the inspected files.

## Persistent integrations

Native client hooks ship with the plugin. Persistent Git hooks, project
instruction blocks and background watchers are explicit opt-ins:

```text
graphify-plugin --project <PROJECT> manage integrations enable git
graphify-plugin --project <PROJECT> manage integrations enable instructions --client claude
graphify-plugin --project <PROJECT> manage integrations enable instructions --client codex
graphify-plugin --project <PROJECT> manage integrations start watch
graphify-plugin manage integrations status
```

The instruction updater replaces only its bounded marker block and preserves
surrounding user text. The Git hook path enters the durable managed interpreter.
Watch workers use owned, project-specific leases; shutdown does not signal a PID
merely because it appeared in a saved file.

Use `disable git`, `disable instructions --client …`, or `stop watch` under
`manage integrations` to remove one selected integration. These operations do not
remove the project graph.

## Updates, rollback and removal

Update the plugin through the client's plugin manager. The next launcher call
prepares a runtime for the new bundled source and enabled profile set. Installation
finishes before the active runtime pointer changes. A failed installation leaves
the previous complete runtime and project data available.

Enable automatic updates in the client's marketplace/plugin settings where
available. A third-party marketplace entry is not proof that automatic updates
are enabled. Reload or restart the client when its update flow requires it.

```text
graphify-plugin manage update
graphify-plugin manage rollback
graphify-plugin manage disable
graphify-plugin manage enable
graphify-plugin manage uninstall
```

`update` uses the latest source already delivered by the plugin manager; it does
not independently fetch an arbitrary newer Graphify version. `rollback` selects
the previous complete runtime and pins it until an explicit update. It leaves
graph data and user configuration untouched. Host-owned plugin metadata/skill
versions are still controlled by the client; a runtime rollback is not a claim
that the host has rolled back its cached plugin package.

Run managed `disable`/`uninstall` **before** removing the plugin in the client so
owned persistent hooks, instruction blocks and watch workers can be cleaned up.
The managed commands retain runtime history and project data; data purging is a
separate deliberate operation. A client removing its plugin files does not
necessarily execute an uninstall callback, so automatic host-uninstall cleanup
must not be assumed. Re-enable the installed plugin's managed runtime with its
bundled launcher before preparing it again.

## Release and verification

`scripts/sync_plugin_manifests.py` synchronizes native/portable metadata, runtime version
and bootstrap pins with the package version. Generated skill artifacts come from
`tools/skillgen/`; do not hand-edit generated files. Run the generators and their
read-only checks before release, and keep the release workflow's checks enabled:

```sh
uv run --frozen python -m tools.skillgen --bless
uv run --frozen python scripts/sync_plugin_manifests.py
uv run --frozen python -m tools.skillgen --check
uv run --frozen python scripts/sync_plugin_manifests.py --check
```

Commit the generated results during release preparation. The publication job
checks them before building or uploading; it must fail on drift rather than
silently rewrite the contents of an already tagged release.

The sync script records generated Markdown paths and content hashes in
`plugin/generated-skills.json`. It removes an obsolete file only when the previous
inventory owns that path and the content still matches, with line endings
normalized for Windows checkouts. Custom Markdown files are preserved and do not
count as drift; modified obsolete files are also preserved. A missing or invalid
inventory disables cleanup for that run. Current generated files are still
regenerated from their canonical sources. Linked generated output paths are
refused before writing, and `--check` never writes or removes files. The updated
inventory is saved only after cleanup succeeds, so failed removals can be retried.

The public plugin tests cover failure-safe runtime activation, profile selection,
source isolation, owned cleanup, migration preservation, multi-project MCP tools
and resources, and SDK 1.x/2.x registration compatibility. The dedicated plugin
workflow adds clean bootstrap/MCP/lifecycle smoke jobs on Linux, macOS and Windows,
plus a complete-feature software/CLI job. These exercise the native extensionless
MCP entry path, including Windows executable dispatch.

The initial implementation was exercised locally on Linux, including a clean
private bootstrap and both MCP SDK major versions. **macOS/Windows execution,
live Claude Code/Codex installation and hook activation, and authenticated
provider/database/browser/GPU workflows require their corresponding CI or host
acceptance runs.** Manifest validation and command-level smoke tests do not prove
that every client release activates a plugin correctly. Keep issue #5606 open
until its full host/service acceptance matrix is verified.
