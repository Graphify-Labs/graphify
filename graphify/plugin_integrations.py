"""Explicit ownership and lifecycle for integrations outside a plugin cache."""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from graphify.plugin_runtime import configure_logging, exclusive_lock, write_json

LOG = logging.getLogger("graphify.plugin.integrations")
BEGIN = "<!-- graphify-plugin:begin -->"
END = "<!-- graphify-plugin:end -->"


def update_instruction_block(path: Path, body: str | None) -> None:
    """Replace our bounded block; preserve all surrounding user instructions."""
    original = path.read_text(encoding="utf-8") if path.exists() else ""
    start, end = original.find(BEGIN), original.find(END)
    if (start == -1) != (end == -1) or (start >= 0 and end < start):
        raise ValueError("Unbalanced Graphify instruction marker; review the file before changing it")
    block = f"{BEGIN}\n{body.rstrip()}\n{END}" if body is not None else ""
    if start >= 0:
        updated = original[:start] + block + original[end + len(END):]
    elif block:
        updated = original + ("\n\n" if original and not original.endswith("\n\n") else "") + block + "\n"
    else:
        return
    if updated != original:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".graphify-plugin.pending")
        temporary.write_text(updated, encoding="utf-8", newline="\n")
        os.replace(temporary, path)


def _json_config_paths(project: Path) -> list[Path]:
    return [project / ".mcp.json", project / ".claude" / "settings.json",
            project / ".claude" / "settings.local.json", Path.home() / ".claude.json",
            Path.home() / ".claude" / "settings.json"]


def _is_graphify_server(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    command = str(value.get("command", ""))
    args = value.get("args", [])
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        return False
    invocation = _graphify_invocation([command, *args])
    return invocation is not None and invocation[0] == "mcp"


def _graphify_invocation(tokens: list[str]) -> tuple[str, list[str]] | None:
    """Recognize executable positions only; prose and arbitrary args are not ownership."""
    if not tokens:
        return None
    name = tokens[0].strip('"\'').replace("\\", "/").rsplit("/", 1)[-1].lower()
    name = name.removesuffix(".exe")
    rest = tokens[1:]
    if name in {"graphify", "graphify-mcp"}:
        return ("mcp" if name == "graphify-mcp" else "cli", rest)
    if re.fullmatch(r"python(?:3(?:\.\d+)?)?", name) and rest[:1] == ["-m"]:
        if rest[1:2] == ["graphify.serve"]:
            return "mcp", rest[2:]
        if rest[1:2] == ["graphify"]:
            return "cli", rest[2:]
    if name == "uvx" and len(rest) >= 3 and rest[0] == "--from" and re.fullmatch(
        r"graphifyy(?:\[[a-z0-9, -]+\])?(?:==[A-Za-z0-9.+-]+)?", rest[1],
    ):
        return _graphify_invocation(rest[2:])
    return None


def _is_legacy_hook(command: str) -> bool:
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        return False
    # Compound commands and inline code require review rather than guessed ownership.
    if any(re.search(r"[;&|`$\n]", token) for token in tokens):
        return False
    invocation = _graphify_invocation(tokens)
    return (invocation is not None and invocation[0] == "cli"
            and invocation[1][:1] in (["hook-guard"], ["hook-check"]))


def migration_inventory(project: Path) -> dict:
    """Return locations/identities only: configuration values may contain secrets."""
    result: dict = {"legacy_executables": [], "skills": [], "mcp": [], "hooks": [], "instructions": []}
    for name in ("graphify", "graphify-mcp", "uv", "python"):
        path = shutil.which(name)
        if path and not os.environ.get("GRAPHIFY_PLUGIN_HOME", "\0") in path:
            result["legacy_executables"].append({"name": name, "path": path})
    for base in (Path.home(), project):
        for client in (".claude", ".codex", ".agents"):
            skill = base / client / "skills" / "graphify"
            if skill.is_dir():
                result["skills"].append({"path": str(skill), "stamped": (skill / ".graphify_version").exists()})
    for path in _json_config_paths(project):
        if not path.is_file():
            continue
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result["hooks"].append({"path": str(path), "review": "unreadable JSON"})
            continue
        if not isinstance(config, dict):
            result["hooks"].append({"path": str(path), "review": "JSON root must be an object"})
            continue
        servers = config.get("mcpServers", {})
        if not isinstance(servers, dict):
            result["mcp"].append({"path": str(path), "review": "mcpServers must be an object"})
            servers = {}
        for name, value in servers.items():
            if not isinstance(value, dict):
                result["mcp"].append({"path": str(path), "server": name,
                                      "review": "MCP server entry must be an object"})
                continue
            if _is_graphify_server(value):
                result["mcp"].append({"path": str(path), "server": name})
        hooks = config.get("hooks", {})
        if not isinstance(hooks, dict):
            result["hooks"].append({"path": str(path), "review": "hooks must be an object"})
            continue
        for event, entries in hooks.items():
            event_location = {"path": str(path), "event": event}
            if not isinstance(entries, list):
                result["hooks"].append({**event_location, "review": "Hook event entries must be an array"})
                continue
            for index, entry in enumerate(entries):
                entry_location = {**event_location, "entry": index}
                if not isinstance(entry, dict):
                    result["hooks"].append({**entry_location, "review": "Hook entry must be an object"})
                    continue
                commands = entry.get("hooks", [])
                if not isinstance(commands, list):
                    result["hooks"].append({**entry_location, "review": "Hook commands must be an array"})
                    continue
                has_graphify = False
                for hook_index, hook in enumerate(commands):
                    hook_location = {**entry_location, "hook": hook_index}
                    if not isinstance(hook, dict):
                        result["hooks"].append({**hook_location, "review": "Hook command must be an object"})
                        continue
                    command = hook.get("command", "")
                    if not isinstance(command, str):
                        result["hooks"].append({**hook_location, "review": "Hook command value must be a string"})
                        continue
                    has_graphify |= "graphify" in command
                if has_graphify:
                    result["hooks"].append(entry_location)
    for base in (Path.home() / ".codex", project / ".codex"):
        config = base / "config.toml"
        if config.exists() and "graphify" in config.read_text(encoding="utf-8"):
            result["mcp"].append({"path": str(config), "review": "TOML configuration; review exact tables"})
    for name in ("AGENTS.md", "CLAUDE.md"):
        path = project / name
        if path.exists() and "graphify" in path.read_text(encoding="utf-8"):
            result["instructions"].append({"path": str(path), "owned": BEGIN in path.read_text(encoding="utf-8")})
    return result


def _backup(path: Path) -> Path:
    backup = path.with_name(path.name + ".graphify-backup-" + uuid.uuid4().hex[:12])
    shutil.copy2(path, backup)
    try:
        backup.chmod(0o600)
    except OSError:
        pass
    return backup


def remove_legacy_mcp(path: Path, server: str) -> Path:
    data = json.loads(path.read_text(encoding="utf-8"))
    value = data.get("mcpServers", {}).get(server)
    if not _is_graphify_server(value):
        raise ValueError("Selected server is not a recognized legacy Graphify entry")
    backup = _backup(path)
    del data["mcpServers"][server]
    write_json(path, data)
    LOG.info("Removed the selected legacy MCP registration; a restricted backup was saved")
    return backup


def remove_legacy_hooks(path: Path) -> None:
    """Remove recognized legacy launcher commands, never entire mixed entries."""
    data = json.loads(path.read_text(encoding="utf-8"))
    changed = False
    for event, entries in data.get("hooks", {}).items():
        updated = []
        for entry in entries:
            hooks = entry.get("hooks", [])
            kept = [hook for hook in hooks if not _is_legacy_hook(str(hook.get("command", "")))]
            changed |= len(kept) != len(hooks)
            if kept or not hooks:
                updated.append({**entry, "hooks": kept})
        data["hooks"][event] = updated
    if not changed:
        raise ValueError("No recognized legacy Graphify hook commands; review this file manually")
    _backup(path)
    write_json(path, data)
    LOG.info("Removed recognized Graphify hook commands; unrelated hooks were preserved")


def stop_watch(home: Path, project: Path, registry: dict) -> None:
    saved = registry.get(str(project), {}).get("watch")
    if not saved:
        return
    path = Path(saved).resolve()
    if not path.is_relative_to((home / "watch").resolve()):
        raise ValueError("Watch lease is outside the owned runtime directory")
    if path.exists():
        lease = json.loads(path.read_text(encoding="utf-8"))
        if lease.get("project") != str(project):
            raise ValueError("Watch lease belongs to another project")
        lease["run"] = False
        write_json(path, lease)
        LOG.info("Requested shutdown of the plugin-owned watch worker")


def watch_worker(lease_path: Path, token: str) -> int:
    lease = json.loads(lease_path.read_text(encoding="utf-8"))
    if lease.get("token") != token or not lease.get("run"):
        return 0
    project = Path(lease["project"])
    process = subprocess.Popen([sys.executable, "-m", "graphify", "watch", str(project)], cwd=project)
    LOG.info("Started the plugin-owned watch worker")
    try:
        while process.poll() is None:
            current = json.loads(lease_path.read_text(encoding="utf-8"))
            if current.get("token") != token or not current.get("run"):
                break
            time.sleep(0.25)
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        current = json.loads(lease_path.read_text(encoding="utf-8")) if lease_path.exists() else {}
        if current.get("token") == token:
            current.update(run=False, stopped=True, exit_code=process.returncode)
            write_json(lease_path, current)
        LOG.info("Stopped the plugin-owned watch worker")
    return 0


def _start_watch(home: Path, project: Path, registry: dict) -> None:
    previous = registry.get(str(project), {}).get("watch")
    if previous and Path(previous).exists():
        lease = json.loads(Path(previous).read_text(encoding="utf-8"))
        if lease.get("run") and not lease.get("stopped"):
            raise ValueError("A watch lease already exists; stop it before starting another worker")
    token = uuid.uuid4().hex
    path = home / "watch" / (uuid.uuid4().hex + ".json")
    write_json(path, {"token": token, "project": str(project), "run": True})
    logfile = path.with_suffix(".log")
    with logfile.open("ab") as output:
        command = [sys.executable, "-m", "graphify.plugin_integrations", "_watch", str(path), token]
        if os.name == "nt":
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output,
                stderr=output, cwd=project,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS)
        else:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output,
                                       stderr=output, cwd=project, start_new_session=True)
    # PID is informative only. Stop uses the owned lease, never os.kill(stored_pid).
    lease = json.loads(path.read_text(encoding="utf-8"))
    lease["pid"] = process.pid
    write_json(path, lease)
    registry.setdefault(str(project), {})["watch"] = str(path)
    LOG.info("Watch supervisor launched; logs are in the owned runtime watch directory")


def _instructions(home: Path, client: str) -> str:
    launcher = home / "bin" / ("graphify-plugin.exe" if os.name == "nt" else "graphify-plugin")
    quoted = ("'" + str(launcher).replace("'", "''") + "'" if os.name == "nt"
              else shlex.quote(str(launcher)))
    command = ("& " if os.name == "nt" else "") + quoted + " cli"
    return (
        "## Graphify (managed plugin)\n\n"
        "Use the installed Graphify skill for its complete workflow. "
        "When a project graph exists, query it before raw code exploration. "
        f"Run `{command} query \"<question>\"`, `path`, `explain` or `section`. "
        f"After code changes run `{command} update .`. "
        "Graph output and .graphifyrc belong to this project, outside the plugin cache. "
        f"These instructions are for {client}; delegate using that client's available tools."
    )


def main(argv: list[str] | None = None) -> int:
    configure_logging()
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "_watch":
        return watch_worker(Path(args[1]), args[2])
    home = Path(os.environ["GRAPHIFY_PLUGIN_HOME"]).resolve()
    project = Path(os.environ["GRAPHIFY_PLUGIN_PROJECT"]).resolve()
    if args and args[0] == "project":
        setup = argparse.ArgumentParser(description="Select the managed workflow's scan root")
        setup.add_argument("path", nargs="?", type=Path, default=Path("."))
        setup.add_argument("--show", action="store_true")
        options = setup.parse_args(args[1:])
        from graphify.paths import out_path
        output = out_path().resolve()
        if not options.show:
            output.mkdir(parents=True, exist_ok=True)
            (output / ".graphify_root").write_text(str(options.path.resolve()), encoding="utf-8")
            (output / ".graphify_python").write_text(os.environ["GRAPHIFY_PLUGIN_PYTHON"], encoding="utf-8")
            LOG.info("Recorded the managed scan root and interpreter in the project's output directory")
        print(json.dumps({"project": str(project), "scan_root": str(options.path.resolve()), "output": str(output)}, indent=2))
        return 0
    parser = argparse.ArgumentParser(description="Explicit Graphify integration ownership")
    parser.add_argument("group", choices=("integrations", "migration", "disable", "uninstall"))
    parser.add_argument("action", nargs="?", default="status")
    parser.add_argument("target", nargs="?")
    parser.add_argument("--client", choices=("claude", "codex"), default="claude")
    parser.add_argument("--path", type=Path)
    parser.add_argument("--server")
    options = parser.parse_args(args)
    try:
        if options.group == "migration":
            if options.action == "status":
                print(json.dumps(migration_inventory(project), indent=2))
            elif options.action == "remove-mcp" and options.path and options.server:
                remove_legacy_mcp(options.path.resolve(), options.server)
            elif options.action == "remove-hooks" and options.path:
                remove_legacy_hooks(options.path.resolve())
            elif options.action == "archive-skill" and options.path:
                skill = options.path.resolve()
                if skill.name != "graphify" or not (skill / "SKILL.md").is_file() or not (skill / ".graphify_version").is_file():
                    raise ValueError("Only a stamped legacy Graphify skill can be archived automatically")
                skill.rename(skill.with_name("graphify.disabled-" + uuid.uuid4().hex[:12]))
                LOG.info("Archived the selected legacy skill; it can be restored from its renamed directory")
            else:
                parser.error("Use status, remove-mcp --path FILE --server NAME, remove-hooks --path FILE, or archive-skill --path DIR")
            return 0
        registry_path = home / "integrations.json"
        with exclusive_lock(home / "integrations.lock"):
            registry = json.loads(registry_path.read_text(encoding="utf-8")) if registry_path.exists() else {}
            if options.group in {"disable", "uninstall"}:
                for saved, entry in registry.items():
                    path = Path(saved)
                    stop_watch(home, path, registry)
                    if entry.get("git") and path.is_dir():
                        from graphify import hooks
                        hooks.uninstall(path)
                    for instruction in entry.get("instructions", []):
                        update_instruction_block(Path(instruction), None)
                with exclusive_lock(home / "runtime.lock"):
                    state_path = home / "state.json"
                    state = json.loads(state_path.read_text(encoding="utf-8"))
                    state["disabled"] = True
                    write_json(state_path, state)
                registry.clear()
                LOG.info("Disabled owned integrations; project graphs, configuration and runtime rollback data were preserved")
            elif options.action == "status":
                print(json.dumps(registry, indent=2))
            elif options.action in {"enable", "disable"} and options.target == "git":
                from graphify import hooks
                entry = registry.setdefault(str(project), {})
                if options.action == "enable":
                    # Explicit enable also migrates the canonical Graphify-owned
                    # hook blocks. The canonical installer preserves other hooks.
                    LOG.info("%s", hooks.install(project))
                    entry["git"] = True
                elif entry.get("git"):
                    LOG.info("%s", hooks.uninstall(project))
                    entry.pop("git", None)
            elif options.action in {"enable", "disable"} and options.target == "instructions":
                path = project / ("CLAUDE.md" if options.client == "claude" else "AGENTS.md")
                entry = registry.setdefault(str(project), {})
                instructions = entry.setdefault("instructions", [])
                if options.action == "enable":
                    update_instruction_block(path, _instructions(home, options.client))
                    if str(path) not in instructions:
                        instructions.append(str(path))
                elif str(path) in instructions:
                    update_instruction_block(path, None)
                    instructions.remove(str(path))
                LOG.info("Updated the plugin-owned project instruction block")
            elif options.action in {"start", "stop"} and options.target == "watch":
                if options.action == "start":
                    _start_watch(home, project, registry)
                else:
                    stop_watch(home, project, registry)
            else:
                parser.error("Use status, enable/disable git, enable/disable instructions, or start/stop watch")
            write_json(registry_path, registry)
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        LOG.error("Integration operation failed: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
