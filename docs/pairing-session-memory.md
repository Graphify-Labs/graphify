# Pairing graphify with session memory

graphify answers one half of what an agent needs to know about a project: what the code is. Structure, relationships, communities, god nodes. It is deterministic AST analysis, so it deliberately stores nothing about what happened while you worked.

The other half is temporal: why a change was made, what was decided or tried in past sessions, which bug was fixed where and how. That belongs to a session memory layer. [agentmemory](https://github.com/rohitg00/agentmemory) is one such layer: it captures observations from agent sessions through lifecycle hooks and MCP, and recalls them across sessions.

Run both and your agent can answer both kinds of question:

| Question | Answered by |
|---|---|
| "How does auth connect to the middleware?" | graphify (`query_graph`, `shortest_path`) |
| "What does this module depend on?" | graphify (`get_neighbors`) |
| "Why was this retry added?" | session memory (`memory_smart_search`, `memory_recall`) |
| "What did we decide about the cache last week?" | session memory (`memory_smart_search`, `memory_recall`) |
| "What changed in this area recently, and why?" | both: structure from graphify, history from memory |

## Setting up both

The quickest path is agentmemory's installer, which registers its MCP server and, where the agent supports them, the lifecycle hooks that capture sessions:

```bash
npx -y @agentmemory/agentmemory            # start the memory server (http://localhost:3111)
npx -y @agentmemory/agentmemory connect    # pick your agent
graphify install                           # graphify's skill and always-on rules
```

To register the two MCP servers by hand, add them side by side. Example for an `mcpServers`-style client config:

```json
{
  "mcpServers": {
    "graphify": {
      "command": "python",
      "args": ["-m", "graphify.serve", "graphify-out/graph.json"]
    },
    "agentmemory": {
      "command": "npx",
      "args": ["-y", "@agentmemory/mcp"],
      "env": {
        "AGENTMEMORY_URL": "${AGENTMEMORY_URL:-http://localhost:3111}",
        "AGENTMEMORY_SECRET": "${AGENTMEMORY_SECRET:-}"
      }
    }
  }
}
```

The `env` block matters for desktop clients that do not inherit your shell environment. Against a local server the secret can stay empty: the MCP server reads it from `~/.agentmemory`. A remote server needs an `https://` URL and its secret.

## What graphify does when it gets a temporal question

`query_graph` and `graphify query` detect clearly temporal questions ("why was this added", "what changed last week", "who introduced this") and append a one-line note saying the graph stores no session history and that a session memory layer answers those, so the agent hands off instead of retrying the graph. The detection is a deterministic regex; structural questions never trigger it, and the note does not change `graphify query`'s exit codes.

The always-on instruction files that `graphify install` writes carry the same split, so agents route structure questions to the graph and history questions to memory tools without being asked.

## Experiential god-node weighting (optional)

Structural degree says what the code is wired to, not what the developer actually works on. A file with 50 imports is a structural hub; a file debugged across three sessions is an experiential one. With agentmemory running, graphify can blend the two:

```bash
GRAPHIFY_SESSION_WEIGHTS=1 graphify update .
```

The report's god-node ranking then weighs each node by `degree * (1 + ln(1 + observations))`, using the notable observations agentmemory holds for each node's file (`POST /agentmemory/file-context`), and annotates those nodes in `GRAPH_REPORT.md`.

- **When it refreshes.** The weighting runs whenever graphify rewrites the report: `graphify update .` after a code change, `graphify extract`, and `graphify cluster-only .`, which re-ranks from the existing graph. Run `GRAPHIFY_SESSION_WEIGHTS=1 graphify cluster-only .` to pick up new session history when the code has not changed.
- **Off by default.** Without the variable graphify makes no network calls. If the server is unreachable or refuses the request, the report falls back to structural ranking with one note on stderr.
- **Address.** `1` uses `http://localhost:3111`; any other value is the server's base URL.
- **Credentials.** graphify follows agentmemory's client rules. `AGENTMEMORY_SECRET` is sent only over `https://` or to a loopback address, and is refused for plain HTTP to any other host. When it is unset and the server is local, graphify reads the local secret from `~/.agentmemory/.env` or `~/.agentmemory/secret`, as agentmemory's own hooks do. `AGENTMEMORY_CREDENTIAL_MODE=explicit` turns that lookup off.
- **Project scope.** History is read only from sessions of the same project, named the way agentmemory's hooks name it: `AGENTMEMORY_PROJECT_NAME` when set, otherwise the repository's root folder name. Same-named files in other projects do not count.

## Importing the graph into agentmemory

The reverse direction also works: agentmemory imports `graphify-out/graph.json` into its own knowledge graph, carrying the EXTRACTED/INFERRED confidence tags over as edge weights, so memory recall sees codebase structure the developer never touched in a session. Re-importing after `graphify update .` merges instead of duplicating.

agentmemory only reads files under `~/.agentmemory`, its data directory, or a directory listed in `AGENTMEMORY_IMPORT_ROOT`, so start the server with the project's parent directory allowed, then import:

```bash
AGENTMEMORY_IMPORT_ROOT="$HOME/code" npx -y @agentmemory/agentmemory

curl -X POST http://localhost:3111/agentmemory/graph/import-graphify \
  -H "Authorization: Bearer ${AGENTMEMORY_SECRET:-$(cat "$HOME/.agentmemory/secret")}" \
  -H 'content-type: application/json' \
  -d '{"cwd": "'"$PWD"'"}'
```

The import keeps the first 5000 nodes and examines the first 20000 edges by default; `AGENTMEMORY_GRAPH_IMPORT_MAX_NODES` and `AGENTMEMORY_GRAPH_IMPORT_MAX_EDGES` raise those limits. agentmemory's [pairing recipe](https://github.com/rohitg00/agentmemory/blob/main/docs/recipes/pairings.md) documents the response fields.

## Division of labor

- graphify: deterministic, rebuildable from source at any time, no record of sessions. Safe to delete and regenerate.
- Session memory: append-only observations of real work. Not derivable from source, so it is the part worth backing up.

Keep using `graphify update .` after edits as usual. The pairing changes nothing about how the graph is built.
