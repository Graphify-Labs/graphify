#!/usr/bin/env python3
"""Exercise a real plugin install without an ambient Python, uv or Graphify.

Run with any CI Python 3.11+; only this harness uses that interpreter. Every
Graphify command starts at the exact extensionless plugin launcher, including
on Windows, where CreateProcess must resolve the bundled executable.

  python tools/plugin_smoke.py
  python tools/plugin_smoke.py --all-features

Network access is needed for the first private bootstrap. The subsequent cached
prepare is offline. No model/provider service is called. All project fixtures
and runtime software live in a new temporary directory outside the checkout.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import queue
import re
import shlex
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import quote

LOG = logging.getLogger("graphify.plugin.smoke")
OWNER = "graphify-managed-plugin-runtime-v1"
BEGIN = "<!-- graphify-plugin:begin -->"
END = "<!-- graphify-plugin:end -->"
PROTOCOL = "2024-11-05"
SECRET_NAME = re.compile(r"(?:TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_KEY|ACCESS_KEY)", re.I)


class SmokeError(RuntimeError):
    """A failed observable behavior, rather than an internal test assertion."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SmokeError(message)


def read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(value, dict), f"Expected a JSON object in {path.name}")
    return value


def redact(text: str) -> str:
    """Keep diagnostics useful without printing inherited authentication data."""
    for key, value in os.environ.items():
        if SECRET_NAME.search(key) and len(value) >= 4:
            text = text.replace(value, "[redacted]")
    text = re.sub(r"(https?://)[^\s/@]+:[^\s/@]+@", r"\1[redacted]@", text)
    text = re.sub(r"(?i)([?&](?:token|key|secret|password|signature)=)[^&\s]+", r"\1[redacted]", text)
    return re.sub(r"(?i)(authorization:\s*(?:bearer|basic)\s+)\S+", r"\1[redacted]", text)


def process_options() -> dict:
    # Only these newly created processes/groups may be stopped by the harness.
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def stop_owned_process(process: subprocess.Popen) -> None:
    """Stop our live child tree, never a PID discovered in a state/lease file."""
    if process.poll() is not None:
        return
    LOG.warning("Stopping a smoke-test child that did not exit within its deadline")
    if os.name == "nt":
        taskkill = Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
        try:
            subprocess.run([str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired as exc:
        raise SmokeError("The smoke-test child did not stop") from exc


def run_command(label: str, command: list[str], *, cwd: Path, env: dict[str, str],
                timeout: int, expect_failure: bool = False) -> str:
    LOG.info("%s", label)
    started = time.monotonic()
    # Files avoid pipe backpressure and let timeout cleanup stop the entire tree.
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                   stdout=stdout, stderr=stderr, **process_options())
        try:
            while True:
                remaining = timeout - (time.monotonic() - started)
                if remaining <= 0:
                    raise SmokeError(f"{label} exceeded its {timeout}s deadline")
                try:
                    code = process.wait(timeout=min(20, remaining))
                    break
                except subprocess.TimeoutExpired:
                    LOG.info("%s is still running (%.0fs)", label, time.monotonic() - started)
        finally:
            stop_owned_process(process)
        stdout.seek(0)
        output = stdout.read().decode("utf-8", errors="replace")
        stderr.seek(0, os.SEEK_END)
        stderr.seek(max(0, stderr.tell() - 6000))
        diagnostic = stderr.read().decode("utf-8", errors="replace")
    if (code == 0) == expect_failure:
        if diagnostic.strip():
            LOG.error("Child diagnostic: %s", redact(diagnostic.strip()))
        raise SmokeError(f"{label} returned {code}; expected {'failure' if expect_failure else 'success'}")
    LOG.debug("%s completed in %.1fs with exit %d", label, time.monotonic() - started, code)
    return output


def make_hostile_environment(root: Path, workspace: Path, home: Path) -> tuple[dict[str, str], Path]:
    """PATH traps fail loudly if a bootstrap accidentally launches global tools."""
    bait = workspace / "ambient bait"
    bait.mkdir()
    marker = workspace / "ambient-program-was-used.txt"
    programs = ("python", "python3", "uv", "uvx", "graphify", "graphify-mcp")
    if os.name == "nt":
        # The existing bridge is an executable trap without needing a C compiler.
        # Each renamed bridge finds this parent bootstrap and immediately fails.
        bridge = root / "bin" / "graphify-plugin.exe"
        require(bridge.is_file(), "Windows launcher binary is missing")
        trap_dir = workspace / "plugin"
        trap_dir.mkdir()
        escaped = str(marker).replace("'", "''")
        (trap_dir / "bootstrap.ps1").write_text(
            "function Write-TrapLog {\n"
            " param([ValidateSet('INFO','WARNING','ERROR','DEBUG')][string]$Level, [string]$Message)\n"
            " [Console]::Error.WriteLine(('{0} {1} [smoke-bait] {2}' -f [DateTimeOffset]::Now.ToString('o'), $Level, $Message))\n"
            "}\n"
            f"[IO.File]::WriteAllText('{escaped}', 'An ambient executable was used')\n"
            "Write-TrapLog ERROR 'An ambient executable was used'\nexit 97\n",
            encoding="utf-8",
        )
        for name in programs:
            shutil.copy2(bridge, bait / f"{name}.exe")
    else:
        script = (
            "#!/bin/sh\n"
            "log() { printf '%s %s [smoke-bait] %s\\n' \"$(date -u +%Y-%m-%dT%H:%M:%SZ)\" \"$1\" \"$2\" >&2; }\n"
            f"printf '%s\\n' \"$0\" >> {shlex.quote(str(marker))}\n"
            "log ERROR 'An ambient executable was used'\nexit 97\n"
        )
        for name in programs:
            path = bait / name
            path.write_text(script, encoding="utf-8")
            path.chmod(0o755)
    foreign = workspace / "foreign Python"
    foreign.mkdir()
    # This is inert fixture code; executing it would prove interpreter leakage.
    (foreign / "sitecustomize.py").write_text(
        "import logging\nfrom pathlib import Path\n"
        "logging.basicConfig(level=logging.DEBUG, format='%(asctime)s %(levelname)s %(message)s')\n"
        f"Path({str(marker)!r}).write_text('Foreign sitecustomize was imported')\n"
        "logging.error('Foreign Python customization was imported')\nraise SystemExit(97)\n",
        encoding="utf-8",
    )
    env = {key: value for key, value in os.environ.items()
           if not SECRET_NAME.search(key) and not key.startswith("GRAPHIFY_")}
    env.update({
        "PATH": str(bait) + os.pathsep + env.get("PATH", ""),
        "GRAPHIFY_PLUGIN_HOME": str(home),
        "GRAPHIFY_PLUGIN_LOG_LEVEL": "DEBUG" if LOG.isEnabledFor(logging.DEBUG) else "INFO",
        "GRAPHIFY_NO_TIPS": "1",
        "PYTHONHOME": str(workspace / "invalid Python home"),
        "PYTHONPATH": str(foreign),
        "VIRTUAL_ENV": str(workspace / "foreign virtualenv"),
        "UV_PROJECT_ENVIRONMENT": str(workspace / "foreign virtualenv"),
        "PYTHONIOENCODING": "utf-8",
    })
    env.pop("UV_OFFLINE", None)
    return env, marker


def make_project(path: Path, count: int) -> dict[Path, str]:
    path.mkdir()
    graph = path / "graphify-out" / "graph.json"
    graph.parent.mkdir()
    graph.write_text(json.dumps({
        "directed": True, "multigraph": False,
        "nodes": [{"id": f"app.py::node_{i}", "label": f"Node {i}", "community": 0,
                   "source_file": "app.py"} for i in range(count)], "edges": [],
    }), encoding="utf-8")
    report = graph.parent / "GRAPH_REPORT.md"
    report.write_text(f"# Smoke report: {path.name}\n", encoding="utf-8")
    notes = path / "user-notes.md"
    notes.write_text("User-owned project material must survive plugin lifecycle operations.\n", encoding="utf-8")
    config = path / ".mcp.json"
    config.write_text(json.dumps({"mcpServers": {"unrelated": {"command": "not-started", "args": []}}}), encoding="utf-8")
    source = path / "app.py"
    source.write_text(
        '"""Synthetic source for the local AST-only smoke build."""\n'
        "import logging\n"
        "logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')\n"
        "def greeting(name: str) -> str:\n    return f'Hello, {name}'\n\n"
        "def main() -> str:\n    logging.info('Preparing a greeting')\n    return greeting('smoke')\n",
        encoding="utf-8",
    )
    return {item: hashlib.sha256(item.read_bytes()).hexdigest() for item in (graph, report, notes, config, source)}


def preserved(files: dict[Path, str]) -> None:
    for path, expected in files.items():
        require(path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == expected,
                f"A lifecycle operation modified user project data: {path.name}")


class StdioClient:
    """Minimal newline-delimited JSON-RPC client; no third-party MCP dependency."""

    def __init__(self, command: list[str], cwd: Path, env: dict[str, str], timeout: int):
        self.timeout = timeout
        self.sequence = 0
        self.lines: queue.Queue[str | None] = queue.Queue()
        self.errors: deque[str] = deque(maxlen=40)
        self.process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                        encoding="utf-8", errors="replace", bufsize=1, **process_options())
        self.readers = [threading.Thread(target=self._stdout, daemon=True),
                        threading.Thread(target=self._stderr, daemon=True)]
        for reader in self.readers:
            reader.start()

    def _stdout(self) -> None:
        assert self.process.stdout is not None
        try:
            for line in self.process.stdout:
                self.lines.put(line)
        finally:
            self.lines.put(None)

    def _stderr(self) -> None:
        assert self.process.stderr is not None
        for line in self.process.stderr:
            self.errors.append(line)

    def send(self, value: dict) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(value, ensure_ascii=True) + "\n")
        self.process.stdin.flush()

    def request(self, method: str, params: dict | None = None) -> dict:
        self.sequence += 1
        identifier = self.sequence
        LOG.debug("MCP request %d: %s", identifier, method)
        self.send({"jsonrpc": "2.0", "id": identifier, "method": method, "params": params or {}})
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                line = self.lines.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty as exc:
                raise SmokeError(f"MCP {method} exceeded its {self.timeout}s deadline") from exc
            if line is None:
                raise SmokeError(f"MCP closed its stdout during {method}")
            try:
                response = json.loads(line)
            except ValueError as exc:
                raise SmokeError("MCP stdout contained non-JSON output") from exc
            require(isinstance(response, dict) and response.get("jsonrpc") == "2.0", "Invalid MCP JSON-RPC envelope")
            if "method" in response:
                if "id" in response:
                    self.send({"jsonrpc": "2.0", "id": response["id"],
                               "error": {"code": -32601, "message": "Client method not supported"}})
                continue
            require(response.get("id") == identifier, "Unexpected MCP response identity")
            require("error" not in response, f"MCP {method} returned an error")
            result = response.get("result")
            if not isinstance(result, dict) or result.get("isError"):
                raise SmokeError(f"MCP {method} failed")
            return result

    def close(self) -> None:
        if self.process.stdin:
            try:
                self.process.stdin.close()
            except OSError:
                pass
        try:
            self.process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            stop_owned_process(self.process)
        for reader in self.readers:
            reader.join(timeout=2)
        for stream in (self.process.stdout, self.process.stderr):
            if stream:
                stream.close()


def result_text(result: dict) -> str:
    return "\n".join(item.get("text", "") for item in result.get("content", result.get("contents", []))
                     if isinstance(item, dict))


def expect_nodes(result: dict, count: int) -> None:
    found = re.search(r"^Nodes:\s*(\d+)\s*$", result_text(result), re.MULTILINE)
    require(found is not None and int(found.group(1)) == count, "MCP selected the wrong project's graph")


def check_mcp(launcher: Path, a: Path, b: Path, env: dict[str, str], timeout: int) -> None:
    LOG.info("Checking stdio MCP initialization and project selection")
    client = StdioClient([str(launcher), "--project", str(a), "mcp"], b, env, timeout)
    try:
        initialized = client.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                                     "clientInfo": {"name": "graphify-plugin-smoke", "version": "1"}})
        require(bool(initialized.get("protocolVersion")) and bool(initialized.get("serverInfo")), "MCP initialization was incomplete")
        client.send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        tools = client.request("tools/list").get("tools", [])
        stats = next((tool for tool in tools if tool.get("name") == "graph_stats"), None)
        require(stats is not None and "project_path" in stats.get("inputSchema", {}).get("properties", {}),
                "graph_stats does not advertise project selection")
        for arguments, count in [({}, 2), ({"project_path": str(b)}, 3), ({"project_path": str(a)}, 2), ({}, 2)]:
            expect_nodes(client.request("tools/call", {"name": "graph_stats", "arguments": arguments}), count)
        templates = client.request("resources/templates/list").get("resourceTemplates", [])
        require("graphify://stats{?project_path}" in {item.get("uriTemplate") for item in templates},
                "Project resource selection is not discoverable")
        query = "?project_path=" + quote(str(b), safe="")
        expect_nodes(client.request("resources/read", {"uri": "graphify://stats" + query}), 3)
        report = client.request("resources/read", {"uri": "graphify://report" + query})
        require(f"Smoke report: {b.name}" in result_text(report), "The resource selected the wrong report")
        expect_nodes(client.request("resources/read", {"uri": "graphify://stats"}), 2)
    except Exception:
        diagnostic = redact("".join(client.errors)[-6000:])
        if diagnostic.strip():
            LOG.error("MCP child diagnostic: %s", diagnostic.strip())
        raise
    finally:
        client.close()
    LOG.info("MCP tools and resources selected A, B, then A without leaking selection")


def smoke(args: argparse.Namespace, workspace: Path) -> None:
    root = args.root.resolve()
    launcher = root / "bin" / "graphify-plugin"
    require(launcher.is_file(), "The extensionless plugin launcher is missing")
    require(not workspace.resolve().is_relative_to(root), "Smoke workspace must be outside the plugin checkout")
    config = read_json(root / "plugin" / "runtime.json")
    home = workspace / "private runtime á"
    a, b = workspace / "project A á", workspace / "project B + # Ω"
    assets = {**make_project(a, 2), **make_project(b, 3)}
    env, bait_marker = make_hostile_environment(root, workspace, home)

    def invoke(label: str, arguments: list[str], *, environment: dict | None = None,
               timeout: int | None = None, fail: bool = False) -> str:
        return run_command(label, [str(launcher), "--project", str(a), *arguments], cwd=b,
                           env=environment or env, timeout=timeout or args.command_timeout, expect_failure=fail)

    invoke("Preparing the real private core runtime", ["manage", "prepare", "core"], timeout=args.install_timeout)
    state = read_json(home / "state.json")
    identity = state["active"]
    runtime = home / "runtimes" / identity
    metadata = read_json(runtime / ".graphify-runtime.json")
    require(metadata.get("owner") == OWNER and metadata.get("version") == config["version"], "Runtime owner/version does not match the plugin")
    source = home / "sources" / metadata["source"]
    require(source.is_dir() and source.resolve().is_relative_to(home / "sources") and source.resolve() != root,
            "The runtime did not keep a private source snapshot")
    python = runtime / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    require(python.is_file() and python.resolve().is_relative_to(home), "The interpreter is not privately managed")
    probe = (
        "import graphify, importlib.metadata, json, sys; "
        "print(json.dumps({'executable':sys.executable,'prefix':sys.prefix,"
        "'module':graphify.__file__,'version':importlib.metadata.version('graphifyy')}))"
    )
    details = json.loads(run_command("Checking the installed interpreter and package identity",
                                    [str(python), "-I", "-c", probe], cwd=b, env=env, timeout=args.command_timeout))
    require(Path(details["prefix"]).resolve() == runtime.resolve(), "Python selected an ambient environment")
    require(Path(details["module"]).resolve().is_relative_to(runtime), "Graphify was imported from outside the managed environment")
    require(details["version"] == config["version"], "Installed Graphify version differs from the plugin")
    version = invoke("Checking managed CLI version", ["cli", "--version"])
    require(config["version"] in version, "CLI version differs from the bundled source")
    help_text = invoke("Checking managed CLI help", ["cli", "--help"])
    require("graphify" in help_text.lower() and "update" in help_text.lower(), "CLI help is incomplete")
    check_mcp(launcher, a, b, env, args.mcp_timeout)

    offline = dict(env, UV_OFFLINE="1")
    invoke("Reusing the installed core runtime offline", ["manage", "prepare", "core"], environment=offline)
    require(read_json(home / "state.json")["active"] == identity, "Offline preparation did not reuse the cached runtime")

    for client, filename in (("claude", "CLAUDE.md"), ("codex", "AGENTS.md")):
        path = a / filename
        original, added = "# User instructions\n\nKeep this original instruction.\n", "\nKeep this later user instruction.\n"
        path.write_text(original, encoding="utf-8")
        command = ["manage", "integrations", "enable", "instructions", "--client", client]
        invoke(f"Enabling the owned {client} instruction block", command)
        first = path.read_bytes()
        invoke(f"Checking idempotent {client} instruction enable", command)
        require(path.read_bytes() == first, "Repeated enable duplicated or changed instructions")
        text = path.read_text(encoding="utf-8")
        require(text.count(BEGIN) == 1 and text.count(END) == 1 and original in text, "Instruction ownership markers are invalid")
        path.write_text(text + added, encoding="utf-8")
        invoke(f"Removing only the owned {client} instruction block",
               ["manage", "integrations", "disable", "instructions", "--client", client])
        retained = path.read_text(encoding="utf-8")
        require(original in retained and added in retained and BEGIN not in retained and END not in retained,
                "Instruction cleanup lost user content or retained its owned block")
        assets[path] = hashlib.sha256(path.read_bytes()).hexdigest()
    preserved(assets)
    invoke("Disabling the managed runtime", ["manage", "disable"])
    require(read_json(home / "state.json").get("disabled") is True, "Disable did not persist")
    invoke("Checking that disabled execution is refused", ["cli", "--version"], fail=True)
    preserved(assets)
    invoke("Enabling the managed runtime", ["manage", "enable"])
    require(not read_json(home / "state.json").get("disabled"), "Enable did not persist")
    invoke("Checking execution after re-enabling", ["cli", "--version"])

    if args.all_features:
        invoke("Installing all managed feature extras", ["manage", "prepare", "all"], timeout=args.install_timeout)
        custom = "custom output/graph data"
        build_env = dict(env, GRAPHIFY_OUT=custom)
        invoke("Building the selected project's AST graph from another working directory",
               ["cli", "update", ".", "--no-cluster"], environment=build_env, timeout=args.command_timeout)
        output = a / custom / "graph.json"
        require(output.is_file() and not (b / custom / "graph.json").exists(), "CLI update wrote to the wrong project")
        graph = read_json(output)
        require(bool(graph.get("nodes")), "The AST build produced no graph nodes")
        require(any("greeting" in str(node.get("label", "")) or "greeting" in str(node.get("id", ""))
                    for node in graph["nodes"]), "The graph does not contain the synthetic Python function")
        LOG.info("All-feature AST build used the selected project and custom output directory")
    preserved(assets)
    require(not bait_marker.exists(), "An ambient Python, uv or Graphify executable/customization was used")
    LOG.info("PASS: real plugin bootstrap, runtime isolation, MCP, offline reuse and lifecycle%s",
             ", including all-feature AST build" if args.all_features else "")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--all-features", action="store_true", help="Install every extra and exercise a real local AST build")
    parser.add_argument("--install-timeout", type=int, default=1200, help="Seconds allowed for each network installation")
    parser.add_argument("--command-timeout", type=int, default=180, help="Seconds allowed for each cached CLI/lifecycle command")
    parser.add_argument("--mcp-timeout", type=int, default=120, help="Seconds allowed for each stdio request")
    parser.add_argument("--keep-workspace", action="store_true", help="Retain this newly created fixture directory for inspection")
    parser.add_argument("--verbose", action="store_true", help="Include timestamped DEBUG diagnostics")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s [plugin-smoke] %(message)s",
                        datefmt="%Y-%m-%dT%H:%M:%S%z")
    if min(args.install_timeout, args.command_timeout, args.mcp_timeout) <= 0:
        parser.error("Timeouts must be positive")
    workspace = Path(tempfile.mkdtemp(prefix="graphify-plugin-smoke-")).resolve()
    LOG.info("Using a new disposable workspace outside the checkout: %s", workspace)
    try:
        smoke(args, workspace)
        return 0
    except (SmokeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        LOG.error("Smoke check failed: %s", redact(str(exc)))
        return 1
    finally:
        if args.keep_workspace:
            LOG.info("Retained the smoke workspace: %s", workspace)
        else:
            # This path came only from mkdtemp above, never from user project state.
            def remove_readonly(function, path, _exc):
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
                function(path)
            try:
                shutil.rmtree(workspace, onerror=remove_readonly)
            except OSError as exc:
                LOG.warning("Could not remove the disposable workspace: %s", redact(str(exc)))


if __name__ == "__main__":
    raise SystemExit(main())
