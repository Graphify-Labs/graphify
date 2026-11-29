---
name: graphify
description: "Use for any question about a codebase, its architecture, file relationships, or project content — especially when graphify-out/ exists, where the question should be treated as a graphify query first. Turns any input (code, docs, papers, images, videos) into a persistent knowledge graph with god nodes, community detection, and query/path/explain tools."
---

# Graphify native plugin

This package includes the complete Graphify workflow and a private managed runtime.
Use the bundled launcher for every CLI call, Python snippet, MCP server and integration.
Resolve the absolute plugin root from this skill's installed location (the ancestor
containing `bin/graphify-plugin` and the native plugin manifests). In examples,
`<PLUGIN_ROOT>` means that resolved path; replace it with a shell-quoted absolute
path. Do not assume the shell working directory is the plugin directory.

## Start here, including existing-graph questions

1. Select the matching workflow: `references/<client>/posix/workflow.md` on Linux/macOS,
   or `references/<client>/powershell/workflow.md` in native Windows PowerShell. This is
   the active client's workflow, using that client's available delegation tools.
2. Before the workflow's fast path or query shortcut, run the bundled launcher
   with `manage prepare core`. It provisions private Python and dependencies if
   necessary. It does not install a global CLI or replace a user Python environment.
3. Follow the selected workflow and its adjacent references. Every displayed
   command uses the managed launcher. Full Python workflows select the `all`
   profile; individual optional profiles can be prepared through `manage prepare`.

POSIX:

```sh
"<PLUGIN_ROOT>/bin/graphify-plugin" manage prepare core
"<PLUGIN_ROOT>/bin/graphify-plugin" cli query "<question>"
```

Native Windows PowerShell:

```powershell
& '<PLUGIN_ROOT>/bin/graphify-plugin.exe' manage prepare core
& '<PLUGIN_ROOT>/bin/graphify-plugin.exe' cli query '<question>'
```

Pass the original project path, output settings and feature flags through. Keep
`GRAPHIFY_OUT`, `.graphifyrc`, API credentials, graph artifacts and user instructions
in their existing locations. Software profiles install the corresponding package
dependencies; external database services, provider accounts, access permissions,
and GPU drivers still come from the user/environment.

For persistent Git hooks, project instructions, watch workers, migration, updates,
rollback, and removal, read `references/<client>/lifecycle.md`. Native client hook trust and
MCP permissions remain controlled by the client. Never install duplicate manual
MCP entries or silently clean up a previous installation.

Use `claude` for `<client>` in Claude Code, and `codex` in Codex.
For Codex MCP calls, pass the current workspace as `project_path`; the portable MCP host starts in the plugin directory.
