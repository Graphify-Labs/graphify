"""Private, source-pinned runtime shared by native plugin entry points.

This module intentionally uses only the standard library: the bootstrap runs it
before Graphify's dependencies exist. Never resolve a legacy ``graphify`` from
PATH here. The environment is published only after uv completes successfully.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

LOG = logging.getLogger("graphify.plugin")
SCHEMA = 1
OWNER = "graphify-managed-plugin-runtime-v1"


def configure_logging() -> None:
    level = os.environ.get("GRAPHIFY_PLUGIN_LOG_LEVEL", "INFO").upper()
    if level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        level = "INFO"
    logging.basicConfig(
        level=level, stream=sys.stderr,
        format="%(asctime)s %(levelname)s [graphify-plugin] %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )


def default_home() -> Path:
    override = os.environ.get("GRAPHIFY_PLUGIN_HOME")
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "graphify-plugin"


def write_json(path: Path, data: dict) -> None:
    """Commit state atomically without leaving a partially written JSON file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


@contextlib.contextmanager
def exclusive_lock(path: Path, timeout: float = 600):
    """Serialize installers across MCP, hooks, terminals and client sessions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if stream.tell() == 0:
            stream.write(b"\0")
            stream.flush()
        start = time.monotonic()
        while True:
            try:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (OSError, BlockingIOError):
                if time.monotonic() - start >= timeout:
                    raise TimeoutError("Another Graphify runtime operation is still running") from None
                time.sleep(0.1)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


@dataclass(frozen=True)
class Runtime:
    identity: str
    root: Path
    source: Path
    version: str
    extras: tuple[str, ...]

    @property
    def python(self) -> Path:
        return self.root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


class RuntimeManager:
    def __init__(self, root: Path, home: Path, uv: Path, *, runner=None):
        self.root = Path(root).resolve()
        self.home = Path(home).expanduser().resolve()
        if self.home.is_relative_to(self.root) or self.home == Path.home().resolve() or self.home.parent == self.home:
            raise ValueError("Runtime home must be a dedicated directory outside the plugin checkout/cache")
        self.uv = Path(uv).resolve()
        self.runner = runner or subprocess.run
        self.config = json.loads((self.root / "plugin" / "runtime.json").read_text(encoding="utf-8"))
        if self.config.get("schema") != SCHEMA:
            raise ValueError("Unsupported plugin runtime schema")
        project = tomllib.loads((self.root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.version = project["version"]
        if self.config["version"] != self.version or not re.fullmatch(r"[A-Za-z0-9.+-]+", self.version):
            raise ValueError("Plugin runtime version does not match bundled Graphify")
        self.optional = project.get("optional-dependencies", {})
        self.state_path = self.home / "state.json"

    def state(self) -> dict:
        if not self.state_path.exists():
            return {"schema": SCHEMA, "profiles": [], "previous": []}
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        if state.get("schema") != SCHEMA:
            raise ValueError("Unsupported saved runtime schema; refusing to overwrite state")
        return state

    def extras_for(self, profiles: list[str]) -> tuple[str, ...]:
        extras = set(self.config["profiles"].get("core", []))
        for profile in profiles:
            if profile == "all":
                extras.update(set(self.optional) - {"all"})
            elif profile in self.config["profiles"]:
                extras.update(self.config["profiles"][profile])
            elif profile in self.optional:
                extras.add(profile)
            else:
                raise ValueError(f"Unknown Graphify feature profile: {profile}")
        unknown = extras - set(self.optional)
        if unknown:
            raise ValueError("Runtime profile references unavailable extras: " + ", ".join(sorted(unknown)))
        return tuple(sorted(extras))

    def source_files(self) -> list[Path]:
        files = []
        for name in ("graphify", "plugin", "bin"):
            directory = self.root / name
            if directory.exists():
                files.extend(
                    path for path in directory.rglob("*")
                    if path.is_file() and "__pycache__" not in path.parts
                    and path.suffix not in {".pyc", ".pyo"}
                )
        for name in ("pyproject.toml", "uv.lock", "README.md", "LICENSE", "LICENSE-MIT", "NOTICE"):
            path = self.root / name
            if path.is_file():
                files.append(path)
        for path in files:
            if path.is_symlink() or not path.resolve().is_relative_to(self.root):
                raise ValueError("Bundled runtime source must not contain external symlinks")
        return sorted(files)

    def source_id(self) -> str:
        digest = hashlib.sha256()
        for path in self.source_files():
            digest.update(path.relative_to(self.root).as_posix().encode())
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
        return digest.hexdigest()[:24]

    def _claim_home(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        marker = self.home / ".graphify-plugin-owner"
        if not marker.exists() and any(self.home.iterdir()):
            raise ValueError("Runtime home is not empty and has no Graphify ownership marker")
        if marker.exists() and marker.read_text(encoding="utf-8") != OWNER:
            raise ValueError("Runtime home has an incompatible ownership marker")
        for name in ("bootstrap", "python", "uv-cache", "runtimes", "sources", "bin", "watch"):
            if (self.home / name).is_symlink():
                raise ValueError("Owned runtime directories must not be symbolic links")
        if not marker.exists():
            marker.write_text(OWNER, encoding="utf-8")

    def _snapshot(self, identity: str) -> Path:
        destination = self.home / "sources" / identity
        if destination.is_dir():
            return destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=".pending-", dir=destination.parent))
        try:
            for source in self.source_files():
                target = temporary / source.relative_to(self.root)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
            temporary.rename(destination)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
        return destination

    def _load_runtime(self, identity: str) -> Runtime:
        if not re.fullmatch(r"[A-Za-z0-9.+-]+", identity):
            raise ValueError("Invalid saved runtime identity")
        root = self.home / "runtimes" / identity
        data = json.loads((root / ".graphify-runtime.json").read_text(encoding="utf-8"))
        if data.get("owner") != OWNER or data.get("schema") != SCHEMA:
            raise ValueError("Incompatible runtime; refusing rollback")
        source = self.home / "sources" / data["source"]
        if not source.resolve().is_relative_to(self.home / "sources"):
            raise ValueError("Invalid runtime source path")
        runtime = Runtime(identity, root, source, data["version"], tuple(data["extras"]))
        if not runtime.python.is_file() or not source.is_dir():
            raise ValueError("Saved runtime is incomplete; prepare it again")
        return runtime

    def _install_dispatchers(self) -> None:
        """Keep terminal/Git entry paths stable when a client prunes its cache."""
        directory = self.home / "bin"
        directory.mkdir(exist_ok=True)
        dispatcher = self.home / "dispatch.py"
        program = '''"""Stable plugin dispatcher; generated by graphify.plugin_runtime."""
import json, logging, os, pathlib, re, subprocess, sys
logging.basicConfig(level=os.environ.get("GRAPHIFY_PLUGIN_LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s [graphify-plugin] %(message)s")
home = pathlib.Path(__file__).resolve().parent
try:
    state = json.loads((home / "state.json").read_text(encoding="utf-8"))
    if state.get("disabled"):
        raise ValueError("Plugin disabled; enable it from the installed plugin launcher")
    identity = state["active"]
    if not re.fullmatch(r"[A-Za-z0-9.+-]+", identity):
        raise ValueError("Invalid active runtime identity")
    runtime = home / "runtimes" / identity
    metadata = json.loads((runtime / ".graphify-runtime.json").read_text(encoding="utf-8"))
    source = home / "sources" / state.get("latest_source", metadata["source"])
    if not source.resolve().is_relative_to(home / "sources"):
        raise ValueError("Invalid runtime source")
    python = runtime / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    uv = home / "bootstrap" / ("uv.exe" if os.name == "nt" else "uv")
    command = [str(python), "-I", str(source / "graphify/plugin_runtime.py"),
        "--root", str(source), "--home", str(home), "--uv", str(uv), *sys.argv[1:]]
    raise SystemExit(subprocess.call(command))
except (OSError, ValueError, KeyError):
    logging.error("Managed runtime is unavailable; repair it from the installed plugin")
    raise SystemExit(1)
'''
        dispatcher.write_text(program, encoding="utf-8")
        if os.name == "nt":
            source = self.root / "bin" / "graphify-plugin.exe"
            if source.is_file():
                for name in ("graphify-plugin.exe", "graphify-python.exe", "graphify.exe"):
                    target = directory / name
                    if not target.exists() or target.read_bytes() != source.read_bytes():
                        temporary = target.with_suffix(".pending")
                        shutil.copy2(source, temporary)
                        os.replace(temporary, target)
        else:
            for name, prefix in (("graphify-plugin", ""), ("graphify-python", "python "), ("graphify", "cli ")):
                target = directory / name
                target.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + " -I "
                                  + shlex.quote(str(dispatcher)) + " " + prefix + '"$@"\n', encoding="utf-8")
                target.chmod(0o755)

    def prepare(self, profiles: list[str] | None = None, *, update: bool = False) -> Runtime:
        self._claim_home()
        with exclusive_lock(self.home / "runtime.lock"):
            state = self.state()
            if state.get("disabled"):
                raise ValueError("Graphify plugin is disabled; use 'manage enable' first")
            if state.get("pinned") and not update:
                runtime = self._load_runtime(state["active"])
                if profiles and not set(self.extras_for(profiles)).issubset(runtime.extras):
                    raise ValueError("Rollback is pinned; run 'manage update' before changing feature profiles")
                return runtime
            selected = sorted(set(state["profiles"] + (profiles or self.config["default_profiles"])))
            extras = self.extras_for(selected)
            source_id = self.source_id()
            recipe = json.dumps([source_id, extras, self.config["python"], self.config["uv_version"]])
            identity = f"{self.version}-{hashlib.sha256(recipe.encode()).hexdigest()[:24]}"
            destination = self.home / "runtimes" / identity
            marker = destination / ".graphify-runtime.json"
            if not marker.exists():
                source = self._snapshot(source_id)
                if destination.exists():
                    # Only generated child paths beneath our claimed home are removed.
                    LOG.warning("Retrying an interrupted runtime installation")
                    shutil.rmtree(destination)
                destination.parent.mkdir(parents=True, exist_ok=True)
                env = self._base_env()
                env.update({
                    "UV_PROJECT_ENVIRONMENT": str(destination),
                    "UV_PYTHON_INSTALL_DIR": str(self.home / "python"),
                    "UV_CACHE_DIR": str(self.home / "uv-cache"),
                    "UV_PYTHON_PREFERENCE": "only-managed",
                    "UV_PYTHON_DOWNLOADS": "automatic",
                })
                command = [str(self.uv), "sync", "--frozen", "--no-dev", "--no-editable",
                           "--project", str(source), "--python", self.config["python"]]
                for extra in extras:
                    command.extend(["--extra", extra])
                LOG.info("Preparing Graphify %s with profiles: %s", self.version, ", ".join(selected))
                self.runner(command, env=env, check=True, stdout=sys.stderr, stderr=sys.stderr)
                runtime = Runtime(identity, destination, source, self.version, extras)
                if not runtime.python.is_file():
                    raise RuntimeError("uv completed without creating the managed interpreter")
                write_json(marker, {"owner": OWNER, "schema": SCHEMA, "version": self.version,
                                    "source": source_id, "extras": list(extras)})
            runtime = self._load_runtime(identity)
            previous = list(state.get("previous", []))
            if state.get("active") and state["active"] != identity:
                previous = [state["active"]] + [item for item in previous if item != state["active"]]
            state.update(active=identity, profiles=selected, previous=previous, pinned=False,
                         latest_source=source_id)
            write_json(self.state_path, state)
            self._install_dispatchers()
            LOG.debug("Managed runtime is ready: %s", identity)
            return runtime

    @staticmethod
    def _base_env() -> dict[str, str]:
        env = os.environ.copy()
        for key in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT"):
            env.pop(key, None)
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONSAFEPATH"] = "1"
        return env

    def child_env(self, runtime: Runtime, project: Path) -> dict[str, str]:
        env = self._base_env()
        env.update({
            "GRAPHIFY_PLUGIN_HOME": str(self.home), "GRAPHIFY_PLUGIN_ROOT": str(runtime.source),
            "GRAPHIFY_PLUGIN_PROJECT": str(project.resolve()),
            "CLAUDE_PROJECT_DIR": str(project.resolve()),
            "GRAPHIFY_PLUGIN_RUNTIME": runtime.identity,
            "GRAPHIFY_NO_AUTO_REFRESH": "1",
            "GRAPHIFY_PLUGIN_PYTHON": str(self.home / "bin" / ("graphify-python.exe" if os.name == "nt" else "graphify-python")),
            "PATH": str(runtime.python.parent) + os.pathsep + env.get("PATH", ""),
        })
        return env

    @staticmethod
    def command(mode: str, args: list[str], runtime: Runtime) -> list[str]:
        if mode == "cli":
            return [str(runtime.python), "-m", "graphify", *args]
        if mode == "python":
            return [str(runtime.python), *args]
        if mode == "mcp":
            return [str(runtime.python), "-m", "graphify.plugin_runtime", "_mcp", *args]
        raise ValueError("Unknown managed runtime entry point")

    def rollback(self) -> Runtime:
        with exclusive_lock(self.home / "runtime.lock"):
            state = self.state()
            previous = state.get("previous", [])
            if not previous:
                raise ValueError("No previous complete runtime is available")
            runtime = self._load_runtime(previous[0])
            state.update(active=runtime.identity, previous=[state["active"]] + previous[1:], pinned=True)
            write_json(self.state_path, state)
            LOG.warning("Rolled back runtime only; graph/project data were not modified")
            return runtime


def required_profiles(mode: str, args: list[str]) -> list[str]:
    """Select optional software before entering the canonical implementation."""
    if mode == "python":
        # Inline skill snippets can use any public API; do not guess their imports.
        return ["all"]
    if mode == "mcp":
        return ["core"]
    profiles = {"core"}
    mapping = {"watch": "watch", "transcribe": "video", "neo4j": "neo4j",
               "falkordb": "falkordb", "postgres": "postgres", "svg": "svg"}
    for arg in args:
        if arg in mapping:
            profiles.add(mapping[arg])
        if arg in {"--anthropic", "--gemini", "--openai", "--kimi", "--ollama", "--bedrock"}:
            profiles.add(arg[2:])
    # Building/extracting arbitrary input needs parsers and media readers too.
    if not args or args[0] in {"build", "update", "extract", "add", "cluster", "cluster-only", "watch"}:
        profiles.add("all")
    if args and (args[0] in {".", ".."} or Path(args[0]).is_dir()):
        profiles.add("all")
    return sorted(profiles)


def main(argv: list[str] | None = None) -> int:
    configure_logging()
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "_mcp":
        from graphify.serve import _main
        sys.argv = ["graphify-mcp", *args[1:]]
        _main()
        return 0
    parser = argparse.ArgumentParser(description="Graphify plugin-owned runtime")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--home", type=Path, default=default_home())
    parser.add_argument("--uv", type=Path)
    parser.add_argument("--project", type=Path)
    parser.add_argument("mode", choices=("cli", "python", "mcp", "manage"))
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    options = parser.parse_args(args)
    uv = options.uv or options.home / "bootstrap" / ("uv.exe" if os.name == "nt" else "uv")
    try:
        manager = RuntimeManager(options.root, options.home, uv)
        project = options.project or Path(os.environ.get("GRAPHIFY_PLUGIN_PROJECT") or
                                         os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
        if options.mode == "manage":
            return manage(manager, options.arguments, project)
        runtime = manager.prepare(required_profiles(options.mode, options.arguments))
        command = manager.command(options.mode, options.arguments, runtime)
        return subprocess.call(command, env=manager.child_env(runtime, project), cwd=project)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        # Arguments and subprocess environments can contain credentials; do not log them.
        LOG.error("%s", str(exc) if not isinstance(exc, subprocess.CalledProcessError)
                  else "Managed runtime installation failed; previous runtime remains intact")
        return 1


def manage(manager: RuntimeManager, args: list[str], project: Path) -> int:
    parser = argparse.ArgumentParser(description="Manage plugin-owned software and integrations")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("status")
    sub.add_parser("profiles")
    prepare = sub.add_parser("prepare")
    prepare.add_argument("profiles", nargs="*")
    sub.add_parser("update")
    sub.add_parser("rollback")
    for action in ("enable", "disable", "uninstall"):
        sub.add_parser(action)
    integration = sub.add_parser("integrations")
    integration.add_argument("arguments", nargs=argparse.REMAINDER)
    migration = sub.add_parser("migration")
    migration.add_argument("arguments", nargs=argparse.REMAINDER)
    project_setup = sub.add_parser("project")
    project_setup.add_argument("path", nargs="?", default=".")
    project_setup.add_argument("--show", action="store_true")
    options = parser.parse_args(args)
    if options.action == "status":
        print(json.dumps({"home": str(manager.home), **manager.state()}, indent=2))
    elif options.action == "profiles":
        print(json.dumps({"profiles": manager.config["profiles"],
                          "individual_extras": sorted(set(manager.optional) - {"all"}),
                          "all": list(manager.extras_for(["all"]))}, indent=2))
    elif options.action in {"prepare", "update"}:
        manager.prepare(getattr(options, "profiles", None), update=options.action == "update")
    elif options.action == "rollback":
        manager.rollback()
    elif options.action == "enable":
        manager._claim_home()
        with exclusive_lock(manager.home / "runtime.lock"):
            state = manager.state()
            state["disabled"] = False
            write_json(manager.state_path, state)
        LOG.info("Graphify plugin runtime enabled")
    else:
        if options.action in {"disable", "uninstall"}:
            state = manager.state()
            if not state.get("active"):
                manager._claim_home()
                state["disabled"] = True
                write_json(manager.state_path, state)
                LOG.info("Plugin disabled; no runtime had been prepared")
                return 0
            runtime = manager._load_runtime(state["active"])
        else:
            runtime = manager.prepare(["all"] if options.action == "integrations" and any(item in args for item in ("watch", "git")) else ["core"])
        command = [str(runtime.python), "-m", "graphify.plugin_integrations", options.action,
                   *getattr(options, "arguments", [])]
        if options.action == "project":
            command.append(options.path)
            if options.show:
                command.append("--show")
        return subprocess.call(command, env=manager.child_env(runtime, project), cwd=project)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
