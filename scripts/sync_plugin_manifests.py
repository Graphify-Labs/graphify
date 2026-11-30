"""Generate versioned native manifests, profiles and skills from canonical sources."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import logging
import re
import sys
import tomllib
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

LOG = logging.getLogger("graphify.plugin.sync")
SKILL_INVENTORY = Path("plugin/generated-skills.json")


def _skill_digest(content: str) -> str:
    """Match read_text's newline normalization, including Windows checkouts."""
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _unaliased_path(path: Path, repo: Path) -> bool:
    """Reject file links, linked ancestors and Windows junction aliases."""
    try:
        if not path.is_relative_to(repo) or path.is_symlink():
            return False
        for parent in path.parents:
            if parent == repo:
                break
            if parent.is_symlink():
                return False
        return path.resolve() == path
    except (OSError, RuntimeError):
        return False


def _previous_skill_files(repo: Path) -> dict[Path, str]:
    """A directory or generated-looking header does not establish ownership."""
    try:
        inventory = json.loads((repo / SKILL_INVENTORY).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, json.JSONDecodeError):
        LOG.warning("Cannot read generated-skill inventory; obsolete-file cleanup is disabled")
        return {}
    if not isinstance(inventory, dict) or type(inventory.get("schema")) is not int \
            or inventory["schema"] != 1 or not isinstance(inventory.get("files"), dict):
        LOG.warning("Invalid generated-skill inventory; obsolete-file cleanup is disabled")
        return {}
    owned = {}
    for relative, digest in inventory["files"].items():
        if not isinstance(relative, str) or "\\" in relative or ":" in relative or "\0" in relative \
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            LOG.warning("Ignoring an invalid generated-skill ownership entry")
            continue
        path = PurePosixPath(relative)
        if path.parts[:2] != ("skills", "graphify") or path.suffix != ".md" \
                or ".." in path.parts or path.as_posix() != relative:
            LOG.warning("Ignoring an out-of-scope generated-skill ownership entry")
            continue
        owned[repo.joinpath(*path.parts)] = digest
    return owned


def read_package_version(pyproject_path: Path | None = None) -> str:
    text = (pyproject_path or ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if not match:
        raise ValueError("Could not find version in pyproject.toml")
    return match.group(1)


def capability_inventory(repo: Path) -> dict:
    """Make CLI/extra additions visible to the plugin's release drift gate."""
    commands = set()
    for filename in ("cli.py", "install.py", "__main__.py"):
        tree = ast.parse((repo / "graphify" / filename).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "cmd":
                for comparator in node.comparators:
                    values = comparator.elts if isinstance(comparator, (ast.Tuple, ast.List, ast.Set)) else [comparator]
                    for value in values:
                        if isinstance(value, ast.Constant) and isinstance(value.value, str):
                            commands.add(value.value)
            if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "_CLI_INSTALL_COMMANDS" for target in node.targets):
                commands.update(value.value for value in ast.walk(node.value)
                                if isinstance(value, ast.Constant) and isinstance(value.value, str))
    commands.discard(".")
    commands.discard("..")
    modules = []
    executable_modules = []
    for path in sorted((repo / "graphify").rglob("*.py")):
        if "__pycache__" in path.parts or path.name == "__init__.py":
            continue
        module = ".".join(path.relative_to(repo).with_suffix("").parts)
        modules.append(module)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if any(isinstance(node, ast.Compare) and isinstance(node.left, ast.Name)
               and node.left.id == "__name__" and any(isinstance(value, ast.Constant)
               and value.value == "__main__" for value in node.comparators) for node in ast.walk(tree)):
            executable_modules.append(module)
    package = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    return {"schema": 1, "version": package["version"], "cli_commands": sorted(commands),
            "informational_invocations": ["--help", "-h", "-?", "--version", "-v", "version"],
            "path_dispatch": "An existing path, ./path, ../path, /path or ~path delegates to extract",
            "console_scripts": package.get("scripts", {}),
            "python_module_entry_points": executable_modules,
            "python_package_modules": modules,
            "optional_extras": sorted(set(package.get("optional-dependencies", {})) - {"all"}),
            "entry_points": ["cli", "python", "mcp", "manage"],
            "clients": ["claude", "codex"], "shells": ["posix", "powershell"]}


def generated_files(version: str | None = None, root: Path | None = None) -> dict[Path, str]:
    from tools.skillgen.plugin import render_plugin
    repo = root or ROOT
    ver = version or read_package_version(repo / "pyproject.toml")
    output: dict[Path, str] = {}

    def emit(relative: str, data: dict) -> None:
        output[repo / relative] = json.dumps(data, indent=2, ensure_ascii=False) + "\n"

    marketplace = json.loads((repo / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
    marketplace["metadata"]["version"] = ver
    for entry in marketplace.get("plugins", []):
        if entry.get("name") == "graphify":
            entry["version"] = ver
    emit(".claude-plugin/marketplace.json", marketplace)
    metadata = json.loads((repo / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    metadata["version"] = ver
    metadata["skills"] = "./skills/"
    metadata["hooks"] = "./hooks/hooks.json"
    metadata["mcpServers"] = {"graphify": {"type": "stdio",
        "command": "${CLAUDE_PLUGIN_ROOT}/bin/graphify-plugin", "args": ["mcp"]}}
    emit(".claude-plugin/plugin.json", metadata)
    # OpenAI resolves portable relative executables and uses its compatibility
    # overlay for env_vars. Values of credentials never enter generated files.
    portable = {key: metadata[key] for key in ("name", "version", "description", "author", "repository", "license")}
    portable["$schema"] = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
    emit("plugin.json", portable)
    emit("mcp.json", {"$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
         "mcpServers": {"graphify": {"type": "stdio", "command": "./bin/graphify-plugin", "args": ["mcp"]}}})
    codex = dict(metadata)
    codex["hooks"] = "./hooks/codex.json"
    codex["mcpServers"] = {"graphify": {"type": "stdio", "command": "./bin/graphify-plugin",
        "args": ["mcp"], "cwd": "./", "env_vars": [
            "GRAPHIFY_PLUGIN_HOME", "GRAPHIFY_PLUGIN_PROJECT", "GRAPHIFY_OUT", "GRAPHIFY_MAX_WORKERS",
            "GRAPHIFY_PLUGIN_LOG_LEVEL", "NEO4J_PASSWORD", "FALKORDB_PASSWORD",
            "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
            "MOONSHOT_API_KEY", "AWS_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION",
            "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
        ]}}
    emit(".codex-plugin/plugin.json", codex)
    for client in ("claude", "codex"):
        root_var = "${CLAUDE_PLUGIN_ROOT}" if client == "claude" else "${PLUGIN_ROOT}"
        def hook(kind: str) -> dict:
            if client == "claude":
                return {"type": "command", "command": root_var + "/bin/graphify-plugin",
                        "args": ["cli", "hook-guard", kind], "timeout": 120}
            return {"type": "command", "command": '"' + root_var + '/bin/graphify-plugin" cli hook-guard ' + kind,
                    "commandWindows": '& "$env:PLUGIN_ROOT/bin/graphify-plugin.exe" cli hook-guard ' + kind,
                    "timeout": 120}
        pre = [{"matcher": "Bash|Grep" if client == "claude" else "Bash", "hooks": [hook("search")]}]
        if client == "claude":
            pre.append({"matcher": "Read|Glob", "hooks": [hook("read")]})
        emit("hooks/hooks.json" if client == "claude" else "hooks/codex.json",
             {"hooks": {"PreToolUse": pre, "SessionStart": [{"matcher": "compact", "hooks": [hook("compact")]}]}})
    runtime = json.loads((repo / "plugin/runtime.json").read_text(encoding="utf-8"))
    runtime["version"] = ver
    emit("plugin/runtime.json", runtime)
    names = {
        "x86_64-unknown-linux-gnu": "LINUX_X64", "aarch64-unknown-linux-gnu": "LINUX_ARM64",
        "x86_64-apple-darwin": "MACOS_X64", "aarch64-apple-darwin": "MACOS_ARM64",
    }
    env = ["# Generated from plugin/runtime.json; do not edit by hand.",
           f"UV_VERSION='{runtime['uv_version']}'", f"PYTHON_VERSION='{runtime['python']}'"]
    for target, name in names.items():
        digest = runtime["uv_assets"][target]["sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Invalid pinned uv SHA-256")
        env.append(f"UV_{name}_SHA256='{digest}'")
    output[repo / "plugin/runtime.env"] = "\n".join(env) + "\n"
    inventory = capability_inventory(repo)
    inventory["version"] = ver
    emit("plugin/capabilities.json", inventory)
    for artifact in render_plugin():
        output[repo / artifact.path] = artifact.content
    emit(SKILL_INVENTORY.as_posix(), {"schema": 1, "files": {
        path.relative_to(repo).as_posix(): _skill_digest(content)
        for path, content in sorted(output.items())
        if path.is_relative_to(repo / "skills" / "graphify") and path.suffix == ".md"
    }})
    return output


def sync_manifests(version: str | None = None, root: Path | None = None, *, check: bool = False) -> list[Path]:
    repo = (root or ROOT).resolve()
    generated = generated_files(version, repo)
    for path in generated:
        if not _unaliased_path(path, repo):
            raise ValueError(f"Refusing a linked generated output: {path.relative_to(repo)}")
    owned = _previous_skill_files(repo)
    stale = []

    def sync_file(path: Path, content: str) -> None:
        try:
            current = path.read_text(encoding="utf-8")
        except (FileNotFoundError, UnicodeError):
            current = None
        if current != content:
            stale.append(path)
            if not check:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8", newline="\n")

    inventory_path = repo / SKILL_INVENTORY
    for path, content in generated.items():
        if path != inventory_path:
            sync_file(path, content)
    for path, digest in owned.items():
        if path in generated or not _unaliased_path(path, repo) or not path.is_file():
            continue
        try:
            if _skill_digest(path.read_text(encoding="utf-8")) != digest:
                LOG.warning("Preserving modified obsolete generated skill: %s", path.relative_to(repo))
                continue
        except (OSError, UnicodeError):
            LOG.warning("Preserving unreadable obsolete generated skill: %s", path.relative_to(repo))
            continue
        stale.append(path)
        if not check:
            LOG.debug("Removing unchanged obsolete generated skill: %s", path.relative_to(repo))
            path.unlink()
    # A failed cleanup must retain its old ownership record for a later retry.
    sync_file(inventory_path, generated[inventory_path])
    return stale


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [plugin-sync] %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    options = parser.parse_args()
    paths = sync_manifests(check=options.check)
    if options.check and paths:
        LOG.error("%d generated plugin files drifted; run python scripts/sync_plugin_manifests.py", len(paths))
        raise SystemExit(1)
    LOG.info("%s %d generated plugin files", "Checked" if options.check else "Updated", len(paths))
