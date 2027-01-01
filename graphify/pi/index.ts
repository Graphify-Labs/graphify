import { execFile } from "node:child_process";
import { accessSync, constants, existsSync, realpathSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { delimiter, isAbsolute, join, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

// One extension for both Pi and Oh My Pi (OMP). It imports only Node built-ins:
// the wheel ships no node_modules, and the two hosts provide different packages
// (@earendil-works/pi-coding-agent vs @oh-my-pi/pi-coding-agent), so path and
// URL handling are implemented locally below.

const INPUT_LIMIT = 256 * 1024;
const OUTPUT_LIMIT = 64 * 1024;
const TIMEOUT_MS = 2000;
const TOOL_TIMEOUT_MS = 30_000;
const TOOL_OUTPUT_LIMIT = 1024 * 1024;
// Host tool name -> the Claude Code tool name hook-guard expects. OMP has `glob`
// (its `path` is the pattern); Pi has `find` (`pattern` relative to `path`). OMP's
// own `find` is a semantic search without `pattern`, so it is left alone.
const TOOL_NAMES = { bash: "Bash", grep: "Grep", read: "Read", glob: "Glob", find: "Glob" } as const;
const FILE_URL_RE = /^file:\/\//i;
// A URL or host-internal resource (https://, skill://, local:/, artifact://):
// a scheme of 2+ characters followed by a slash. Two characters keep a Windows
// drive (C:/) out; the slash keeps a read selector (source.py:12) out.
const SCHEME_RE = /^[A-Za-z][A-Za-z0-9+.-]+:\//;
// OMP read selectors after a path: `:50`, `:50-80`, `:5-16,960-973`, `:raw`, `:-60`.
const SELECTOR_RE = /^(.+?)((?::[^:\\/]+)+)$/;

type HostEvent = { toolName: string; input: Record<string, unknown> };
type HostContext = {
  cwd: string;
  signal?: AbortSignal;
  isProjectTrusted?: () => boolean;
  sessionManager: { getSessionId(): string };
};
type ToolResult = {
  content: Array<{ type: "text"; text: string }>;
  details?: Record<string, unknown>;
  isError?: boolean;
};
type ToolDefinition = {
  name: string;
  label: string;
  description: string;
  parameters: Record<string, unknown>;
  execute(
    toolCallId: string,
    params: Record<string, unknown>,
    signal: AbortSignal | undefined,
    onUpdate: unknown,
    ctx: HostContext,
  ): Promise<ToolResult>;
};
type HostAPI = {
  on(event: string, handler: (event: never, ctx: HostContext) => unknown): void;
  sendMessage?(message: { customType: string; content: string; display: boolean }, options: { deliverAs: "steer" }): void;
  registerTool?(tool: ToolDefinition): void;
  // Present only on OMP, which hands extensions its own module.
  pi?: unknown;
};

// RFC 8089 / Node's url.fileURLToPath: a file:// URL is local only when its
// authority is empty or `localhost`. Any other authority names a remote host,
// so `file://evil.com/<in-project path>` cannot alias a real local file.
function isRemote(path: string): boolean {
  if (FILE_URL_RE.test(path)) {
    try {
      const { hostname } = new URL(path);
      return !(hostname === "" || hostname.toLowerCase() === "localhost");
    } catch {
      return true;
    }
  }
  return SCHEME_RE.test(path) || /^www\./i.test(path) || path.includes("://");
}

// A local target as an absolute path, normalized the way Pi's tools do (leading
// `@` dropped, `~` expanded). A literal file wins over a selector reading, so a
// file really named `source.py:12` is not truncated.
function localPath(value: string, cwd: string, selectors: boolean): string {
  if (value.startsWith("@")) value = value.slice(1);
  if (value === "~" || value.startsWith("~/")) value = join(homedir(), value.slice(2));
  if (FILE_URL_RE.test(value)) return fileURLToPath(value.replace(/^file:\/\/localhost/i, "file://"));
  const literal = resolve(cwd, value);
  if (!selectors || existsSync(literal)) return literal;
  const match = SELECTOR_RE.exec(value);
  return match ? resolve(cwd, match[1]) : literal;
}

function which(name: string, path: string): string | undefined {
  const exts = process.platform === "win32" ? (process.env.PATHEXT ?? ".EXE;.CMD;.BAT").split(";") : [""];
  for (const dir of path.split(delimiter)) {
    for (const ext of exts) {
      const candidate = join(dir, name + ext);
      try {
        if (!statSync(candidate).isFile()) continue;
        accessSync(candidate, constants.X_OK);
        return candidate;
      } catch {
        // not here, or not executable
      }
    }
  }
}

// The first absolute PATH entry whose `graphify` lives outside the project. The
// PATH entry itself is returned, not its realpath: a shim may dispatch on argv[0].
function installedCommand(cwd: string): string | undefined {
  const project = realpathSync(cwd);
  for (const dir of (process.env.PATH ?? "").split(delimiter).filter(isAbsolute)) {
    const found = which("graphify", dir);
    if (!found) continue;
    const within = relative(project, realpathSync(found));
    if (within.startsWith(`..${sep}`) || isAbsolute(within)) return found;
  }
}

function runGuard(command: string, kind: string, payload: string, cwd: string, signal: AbortSignal, timeout: number, maxBuffer: number): Promise<string | undefined> {
  if (Buffer.byteLength(payload) > INPUT_LIMIT || signal.aborted) return Promise.resolve(undefined);
  const { promise, resolve: done } = Promise.withResolvers<string | undefined>();
  const child = execFile(command, ["hook-guard", kind], {
    cwd, encoding: "utf8", timeout, killSignal: "SIGKILL", maxBuffer, signal,
    env: { ...process.env, CLAUDE_PROJECT_DIR: cwd },
  }, (error, stdout) => done(error ? undefined : stdout.trim() || undefined));
  child.stdin?.on("error", () => {});
  child.stdin?.end(payload);
  return promise;
}

function toolError(text: string, details?: Record<string, unknown>): ToolResult {
  return { content: [{ type: "text", text }], isError: true, ...(details ? { details } : {}) };
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function isIntInRange(value: unknown, min: number, max = Number.MAX_SAFE_INTEGER): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= min && value <= max;
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every(isNonEmptyString);
}

function appendGraphArg(args: string[], graph: unknown): string | undefined {
  if (graph === undefined) return undefined;
  if (!isNonEmptyString(graph)) return "Invalid parameter: 'graph' must be a non-empty string.";
  args.push("--graph", graph);
  return undefined;
}

function runGraphifyTool(args: string[], ctx: HostContext, signal: AbortSignal | undefined): Promise<ToolResult> {
  if (!(ctx.isProjectTrusted?.() ?? true)) {
    return Promise.resolve(toolError("Graphify tools are disabled for untrusted projects.", { reason: "untrusted" }));
  }
  if (signal?.aborted) {
    return Promise.resolve(toolError("Graphify tool execution was cancelled.", { reason: "aborted" }));
  }
  let command: string | undefined;
  try {
    command = installedCommand(ctx.cwd);
  } catch {
    return Promise.resolve(toolError("Failed to inspect project path when locating 'graphify'.", { reason: "not_found" }));
  }
  if (!command) {
    return Promise.resolve(toolError(
      "Graphify CLI ('graphify') was not found on PATH outside the project. Install graphifyy (e.g. `uv tool install graphifyy`) and ensure it is on an absolute PATH entry.",
      { reason: "not_found" },
    ));
  }
  const { promise, resolve: done } = Promise.withResolvers<ToolResult>();
  execFile(command, args, {
    cwd: ctx.cwd,
    encoding: "utf8",
    timeout: TOOL_TIMEOUT_MS,
    killSignal: "SIGKILL",
    maxBuffer: TOOL_OUTPUT_LIMIT,
    signal,
    env: process.env,
  }, (error, stdout, stderr) => {
    const combined = [stdout, stderr].map(part => part.trim()).filter(Boolean).join("\n");
    if (!error) {
      done({ content: [{ type: "text", text: combined || "(no output)" }], details: { exitCode: 0 } });
      return;
    }
    const err = error as NodeJS.ErrnoException & { killed?: boolean; signal?: NodeJS.Signals | null };
    if (err.code === "ERR_CHILD_PROCESS_STDIO_MAXBUFFER") {
      done(toolError(
        `Graphify output exceeded the ${TOOL_OUTPUT_LIMIT / (1024 * 1024)} MiB limit. Retry with narrower parameters (for example, a smaller budget, depth, or top value).`,
        { code: err.code },
      ));
      return;
    }
    if (err.code === "ENOENT") {
      done(toolError(
        "Graphify CLI executable could not be started (ENOENT). Verify that `graphify` is installed and accessible on PATH.",
        { code: "ENOENT" },
      ));
      return;
    }
    if (signal?.aborted || err.name === "AbortError") {
      done(toolError("Graphify tool execution was cancelled.", { reason: "aborted" }));
      return;
    }
    if (err.killed && err.signal === "SIGKILL") {
      done(toolError(
        `Graphify command timed out after ${TOOL_TIMEOUT_MS / 1000}s.`,
        { reason: "timeout" },
      ));
      return;
    }
    if (err.code === 3) {
      const body = combined || "Multiple nodes matched. Retry with a more specific label or exact node ID.";
      done(toolError(`Ambiguous node match (exit code 3):\n${body}`, { exitCode: 3 }));
      return;
    }
    if (err.code === 4) {
      const body = combined || "No matching node found in graph.json.";
      done(toolError(`No matching node (exit code 4):\n${body}`, { exitCode: 4 }));
      return;
    }
    const exitCode = typeof err.code === "number" ? err.code : undefined;
    const detail = combined || err.message || "Command failed.";
    const prefix = exitCode !== undefined ? `Graphify exited with code ${exitCode}:\n` : "Graphify failed:\n";
    done(toolError(`${prefix}${detail}`, exitCode !== undefined ? { exitCode } : { code: err.code }));
  });
  return promise;
}

function registerGraphifyTools(api: HostAPI): void {
  const register = api.registerTool;
  if (typeof register !== "function") return;

  register({
    name: "graphify_query",
    label: "Graphify Query",
    description: "Traverse the local Graphify knowledge graph (BFS by default, or DFS) to answer a natural-language question or explore from seed nodes. Read-only.",
    parameters: {
      type: "object",
      additionalProperties: false,
      required: ["question"],
      properties: {
        question: { type: "string", description: "Natural-language question or topic to search in the graph." },
        seed: { type: "array", items: { type: "string" }, description: "Optional node IDs, labels, or file paths to start traversal from." },
        dfs: { type: "boolean", description: "Use depth-first traversal instead of breadth-first." },
        budget: { type: "integer", minimum: 1, description: "Maximum output token budget." },
        depth: { type: "integer", minimum: 1, maximum: 6, description: "Traversal depth (1-6)." },
        graph: { type: "string", description: "Path to graph.json (defaults to graphify-out/graph.json)." },
      },
    },
    execute: (_toolCallId, params, signal, _onUpdate, ctx) => {
      if (!isNonEmptyString(params?.question)) {
        return Promise.resolve(toolError("Invalid parameter: 'question' must be a non-empty string.", { reason: "invalid_params" }));
      }
      const args = ["query", params.question];
      if (params.seed !== undefined) {
        if (!isStringArray(params.seed)) {
          return Promise.resolve(toolError("Invalid parameter: 'seed' must be an array of non-empty strings.", { reason: "invalid_params" }));
        }
        for (const seed of params.seed) args.push("--seed", seed);
      }
      if (params.dfs !== undefined) {
        if (typeof params.dfs !== "boolean") {
          return Promise.resolve(toolError("Invalid parameter: 'dfs' must be a boolean.", { reason: "invalid_params" }));
        }
        if (params.dfs) args.push("--dfs");
      }
      if (params.budget !== undefined) {
        if (!isIntInRange(params.budget, 1)) {
          return Promise.resolve(toolError("Invalid parameter: 'budget' must be a positive integer.", { reason: "invalid_params" }));
        }
        args.push("--budget", String(params.budget));
      }
      if (params.depth !== undefined) {
        if (!isIntInRange(params.depth, 1, 6)) {
          return Promise.resolve(toolError("Invalid parameter: 'depth' must be an integer between 1 and 6.", { reason: "invalid_params" }));
        }
        args.push("--depth", String(params.depth));
      }
      const graphErr = appendGraphArg(args, params.graph);
      if (graphErr) return Promise.resolve(toolError(graphErr, { reason: "invalid_params" }));
      return runGraphifyTool(args, ctx, signal);
    },
  });

  register({
    name: "graphify_explain",
    label: "Graphify Explain",
    description: "Inspect a single node's definition, community, and incoming/outgoing edges in the local Graphify knowledge graph. Read-only.",
    parameters: {
      type: "object",
      additionalProperties: false,
      required: ["node"],
      properties: {
        node: { type: "string", description: "Node label or exact node ID to explain." },
        all: { type: "boolean", description: "Show all connections instead of truncating." },
        graph: { type: "string", description: "Path to graph.json (defaults to graphify-out/graph.json)." },
      },
    },
    execute: (_toolCallId, params, signal, _onUpdate, ctx) => {
      if (!isNonEmptyString(params?.node)) {
        return Promise.resolve(toolError("Invalid parameter: 'node' must be a non-empty string.", { reason: "invalid_params" }));
      }
      const args = ["explain", params.node];
      if (params.all !== undefined) {
        if (typeof params.all !== "boolean") {
          return Promise.resolve(toolError("Invalid parameter: 'all' must be a boolean.", { reason: "invalid_params" }));
        }
        if (params.all) args.push("--all");
      }
      const graphErr = appendGraphArg(args, params.graph);
      if (graphErr) return Promise.resolve(toolError(graphErr, { reason: "invalid_params" }));
      return runGraphifyTool(args, ctx, signal);
    },
  });

  register({
    name: "graphify_path",
    label: "Graphify Path",
    description: "Trace the shortest path between two nodes in the local Graphify knowledge graph. Read-only.",
    parameters: {
      type: "object",
      additionalProperties: false,
      required: ["source", "target"],
      properties: {
        source: { type: "string", description: "Source node label or exact node ID." },
        target: { type: "string", description: "Target node label or exact node ID." },
        undirected: { type: "boolean", description: "Ignore edge direction when searching for the shortest path." },
        graph: { type: "string", description: "Path to graph.json (defaults to graphify-out/graph.json)." },
      },
    },
    execute: (_toolCallId, params, signal, _onUpdate, ctx) => {
      if (!isNonEmptyString(params?.source)) {
        return Promise.resolve(toolError("Invalid parameter: 'source' must be a non-empty string.", { reason: "invalid_params" }));
      }
      if (!isNonEmptyString(params?.target)) {
        return Promise.resolve(toolError("Invalid parameter: 'target' must be a non-empty string.", { reason: "invalid_params" }));
      }
      const args = ["path", params.source, params.target];
      if (params.undirected !== undefined) {
        if (typeof params.undirected !== "boolean") {
          return Promise.resolve(toolError("Invalid parameter: 'undirected' must be a boolean.", { reason: "invalid_params" }));
        }
        if (params.undirected) args.push("--undirected");
      }
      const graphErr = appendGraphArg(args, params.graph);
      if (graphErr) return Promise.resolve(toolError(graphErr, { reason: "invalid_params" }));
      return runGraphifyTool(args, ctx, signal);
    },
  });

  register({
    name: "graphify_affected",
    label: "Graphify Affected",
    description: "Run reverse traversal to find downstream nodes impacted if the given node changes. Read-only.",
    parameters: {
      type: "object",
      additionalProperties: false,
      required: ["node"],
      properties: {
        node: { type: "string", description: "Node label, ID, or file path to trace blast radius from." },
        depth: { type: "integer", minimum: 1, description: "Reverse traversal depth (defaults to 2)." },
        relation: { type: "array", items: { type: "string" }, description: "Optional edge relations to traverse in reverse." },
        graph: { type: "string", description: "Path to graph.json (defaults to graphify-out/graph.json)." },
      },
    },
    execute: (_toolCallId, params, signal, _onUpdate, ctx) => {
      if (!isNonEmptyString(params?.node)) {
        return Promise.resolve(toolError("Invalid parameter: 'node' must be a non-empty string.", { reason: "invalid_params" }));
      }
      const args = ["affected", params.node];
      if (params.depth !== undefined) {
        if (!isIntInRange(params.depth, 1)) {
          return Promise.resolve(toolError("Invalid parameter: 'depth' must be a positive integer.", { reason: "invalid_params" }));
        }
        args.push("--depth", String(params.depth));
      }
      if (params.relation !== undefined) {
        if (!isStringArray(params.relation)) {
          return Promise.resolve(toolError("Invalid parameter: 'relation' must be an array of non-empty strings.", { reason: "invalid_params" }));
        }
        for (const relation of params.relation) args.push("--relation", relation);
      }
      const graphErr = appendGraphArg(args, params.graph);
      if (graphErr) return Promise.resolve(toolError(graphErr, { reason: "invalid_params" }));
      return runGraphifyTool(args, ctx, signal);
    },
  });

  register({
    name: "graphify_god_nodes",
    label: "Graphify God Nodes",
    description: "List the highest-degree architectural hubs in the local Graphify knowledge graph. Read-only.",
    parameters: {
      type: "object",
      additionalProperties: false,
      properties: {
        top: { type: "integer", minimum: 0, description: "Number of hub nodes to return (defaults to 10)." },
        json: { type: "boolean", description: "Emit JSON instead of formatted text." },
        graph: { type: "string", description: "Path to graph.json (defaults to graphify-out/graph.json)." },
      },
    },
    execute: (_toolCallId, params, signal, _onUpdate, ctx) => {
      const args = ["god-nodes"];
      if (params?.top !== undefined) {
        if (!isIntInRange(params.top, 0)) {
          return Promise.resolve(toolError("Invalid parameter: 'top' must be a non-negative integer.", { reason: "invalid_params" }));
        }
        args.push("--top", String(params.top));
      }
      if (params?.json !== undefined) {
        if (typeof params.json !== "boolean") {
          return Promise.resolve(toolError("Invalid parameter: 'json' must be a boolean.", { reason: "invalid_params" }));
        }
        if (params.json) args.push("--json");
      }
      const graphErr = appendGraphArg(args, params?.graph);
      if (graphErr) return Promise.resolve(toolError(graphErr, { reason: "invalid_params" }));
      return runGraphifyTool(args, ctx, signal);
    },
  });
}

export default function graphify(api: HostAPI): void {
  registerGraphifyTools(api);
  // OMP delivers `additionalContext` from tool_call as a separate passive
  // developer message after the batch: deduplicated, dropped for denied or
  // failed calls, and shown on the tool card. Pi has no such channel, so it
  // gets the same text as a steering message, delivered after the tool batch
  // and before the next model call. Either way raw tool output stays untouched,
  // so a file or command cannot forge this instruction channel. Both hosts send
  // it as unlabelled user text, so it is wrapped the way Claude Code labels
  // PreToolUse context; bare text reads as noise and agents ignore it.
  const passive = typeof api.pi === "object" && api.pi !== null;
  let controller = new AbortController();
  const reset = () => {
    controller.abort();
    controller = new AbortController();
  };
  // session_switch and session_branch exist only on OMP; Pi reloads extensions
  // and emits session_shutdown + session_start instead.
  for (const event of ["session_start", "session_switch", "session_branch", "session_tree", "session_shutdown", "before_agent_start"]) {
    api.on(event, reset);
  }

  api.on("tool_call", async (event: HostEvent, ctx: HostContext) => {
    const trusted = () => ctx.isProjectTrusted?.() ?? true;
    const signal = ctx.signal ? AbortSignal.any([controller.signal, ctx.signal]) : controller.signal;
    const deadline = performance.now() + TIMEOUT_MS;
    const contexts: string[] = [];
    try {
      if (!trusted()) { reset(); return; }
      if (!Object.hasOwn(TOOL_NAMES, event.toolName)) return;
      if (event.toolName === "find" && typeof event.input.pattern !== "string") return;
      const command = installedCommand(ctx.cwd);
      if (!command) return;
      const toolName = TOOL_NAMES[event.toolName as keyof typeof TOOL_NAMES];
      const kind = toolName === "Bash" || toolName === "Grep" ? "search" : "read";
      // The search CLI reads only `command`/`pattern`, so its input goes through unchanged.
      let inputs = [event.input];
      if (kind === "read") {
        const rawPath = typeof event.input.path === "string" ? event.input.path.trim() : ".";
        // OMP's glob accepts `;`-separated targets; Pi paths never contain one.
        const paths = event.toolName === "glob" ?
          rawPath.split(";").map(entry => entry.trim()).filter(Boolean) : [rawPath];
        inputs = [];
        for (const path of paths) {
          if (isRemote(path)) continue;
          const input: Record<string, unknown> = { ...event.input };
          const resolved = localPath(path, ctx.cwd, toolName === "Read");
          delete input.path;
          if (toolName === "Read") input.file_path = resolved;
          // OMP's glob target is a pattern; the CLI containment-checks only `path`.
          else if (event.toolName === "glob") { input.pattern = resolved; input.path = resolved; }
          else input.path = resolved;
          inputs.push(input);
        }
      }
      for (const input of inputs) {
        const timeout = Math.floor(deadline - performance.now());
        if (signal.aborted || !trusted() || timeout <= 0) return;
        const output = await runGuard(command, kind, JSON.stringify({
          session_id: ctx.sessionManager.getSessionId(), cwd: ctx.cwd, tool_name: toolName, tool_input: input,
        }), ctx.cwd, signal, timeout, OUTPUT_LIMIT);
        if (signal.aborted || !trusted()) return;
        if (!output) continue;
        let hook;
        try { hook = JSON.parse(output)?.hookSpecificOutput; } catch { continue; }
        if (hook?.hookEventName !== "PreToolUse") continue;
        if (hook.permissionDecision === "deny" && typeof hook.permissionDecisionReason === "string" && hook.permissionDecisionReason.trim()) {
          return { block: true, reason: hook.permissionDecisionReason };
        }
        if (typeof hook.additionalContext === "string" && hook.additionalContext.trim()) {
          contexts.push(hook.additionalContext);
        }
      }
    } catch {
      // Optional guidance must not break native tools on missing executables,
      // invalid paths, malformed hook output, timeout, or cancellation.
    }
    if (contexts.length === 0) return;
    const reminder = `<system-reminder source="graphify">\n${contexts.join("\n\n")}\n</system-reminder>`;
    if (passive) return { additionalContext: reminder };
    api.sendMessage?.({ customType: "graphify", content: reminder, display: true }, { deliverAs: "steer" });
  });
}
