<!-- Generated from canonical tools/skillgen fragments. -->

# Managed lifecycle

Run these through the resolved bundled `bin/graphify-plugin` (`.exe` on Windows).
Use `& 'absolute path'` in PowerShell and a shell-quoted path on POSIX.

| Purpose | Arguments |
| --- | --- |
| Inspect software state | `manage status` |
| List every optional software profile/extra | `manage profiles` |
| Prepare complete software coverage | `manage prepare all` |
| Prepare selected extras | `manage prepare documents media databases providers watch` |
| Move to the current installed plugin source | `manage update` |
| Pin the previous complete runtime | `manage rollback` |
| Inspect legacy registrations without changing them | `manage migration status` |
| Remove one reviewed legacy MCP entry with a backup | `manage migration remove-mcp --path FILE --server NAME` |
| Remove recognized legacy Graphify hook commands with a backup | `manage migration remove-hooks --path FILE` |
| Archive one reviewed, stamped legacy skill | `manage migration archive-skill --path DIRECTORY` |
| Install canonical Git hooks and merge driver | `manage integrations enable git` |
| Remove owned Git integration | `manage integrations disable git` |
| Add a bounded project instruction block | `manage integrations enable instructions --client claude` |
| Remove that owned instruction block | `manage integrations disable instructions --client claude` |
| Start an owned watch worker | `manage integrations start watch` |
| Stop that owned watch worker | `manage integrations stop watch` |
| Inspect integration ownership | `manage integrations status` |
| Disable runtime and remove owned integrations | `manage disable` |
| Re-enable software after an explicit disable | `manage enable` |
| Prepare safe removal from the client's plugin manager | `manage uninstall` |

Updates keep complete prior runtimes for rollback. Rollback changes software only;
it does not reverse graph edits or external service actions. The stable terminal
launchers under the managed home follow the selected runtime. Do not delete that
home while managed integrations use it. Disable/uninstall preserves project data,
configuration, backups and runtime history. Remove project data only as a separate,
explicitly reviewed operation.

Watch and Git integration require the relevant project permissions and Git when
applicable. Hooks/worker errors do not authorize replacing unrelated configuration.
Automatic plugin updates are a client/marketplace setting, not a promise made by
Graphify. Restart/reload the plugin after a client update as required by that client.
