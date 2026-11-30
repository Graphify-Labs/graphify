"""Render native plugin workflows from the canonical skillgen fragments."""
from __future__ import annotations

import logging
import re

from .gen import (
    FRAGMENTS_DIR, RenderedArtifact, _FIND_CHUNKS_POSIX, _FIND_CHUNKS_PS,
    _MKDIR_POSIX, _MKDIR_PS, _PY_INVOKE_POSIX, _rm_to_remove_item,
    _unescape_bash_dq, load_platforms, render,
)

LOG = logging.getLogger(__name__)


def _fragment(name: str) -> str:
    return (FRAGMENTS_DIR / "plugin" / name).read_text(encoding="utf-8")


def _powershell_block(lines: list[str]) -> list[str]:
    output: list[str] = []
    python = False
    for line in lines:
        stripped = line.strip()
        if python:
            if stripped == '"':
                output.append("'@ | & '<PLUGIN_ROOT>/bin/graphify-plugin.exe' python -")
                python = False
            else:
                if line.lstrip().startswith("'@"):
                    raise ValueError("Python snippet would close its PowerShell here-string")
                output.append(line.replace('\\"', '"'))
        elif stripped == _PY_INVOKE_POSIX:
            output.append("@'")
            python = True
        elif stripped == _MKDIR_POSIX:
            output.append(_MKDIR_PS)
        elif stripped == _FIND_CHUNKS_POSIX:
            output.append(_FIND_CHUNKS_PS)
        elif stripped.startswith("rm -f "):
            output.append(_rm_to_remove_item(stripped))
        elif stripped.startswith("if [ ! -f ") and stripped.endswith(" ]; then"):
            path = stripped[len("if [ ! -f "):-len(" ]; then")]
            output.append(f"if (-not (Test-Path -LiteralPath '{path}')) {{")
        elif stripped == "fi":
            output.append("}")
        elif stripped.startswith("echo "):
            output.append("Write-Output " + stripped[5:])
        elif stripped.startswith("PROJECT_ROOT=$(pwd)"):
            output.append("$PROJECT_ROOT = (Get-Location).Path")
        elif re.match(r"export GRAPHIFY_[A-Z_]+=", stripped):
            assignment = stripped.removeprefix("export ").split("#", 1)[0].strip()
            name, value = assignment.split("=", 1)
            value = value.strip('"\'').replace("'", "''")
            output.append(f"$env:{name} = '{value}'")
        elif stripped.startswith("LOCAL_PATH=$(graphify ") and stripped.endswith(")"):
            output.append("$LOCAL_PATH = & '<PLUGIN_ROOT>/bin/graphify-plugin.exe' cli "
                          + stripped[len("LOCAL_PATH=$(graphify "):-1])
        elif stripped.startswith("$(cat graphify-out/.graphify_python) "):
            rest = stripped[len("$(cat graphify-out/.graphify_python) "):]
            rest = rest.replace('"$(cat graphify-out/.graphify_root)"', '(Get-Content graphify-out/.graphify_root -Raw).Trim()')
            output.append("& '<PLUGIN_ROOT>/bin/graphify-plugin.exe' python " + rest)
        elif stripped.startswith(("graphify ", "graphify-plugin ")):
            if stripped.startswith("graphify-plugin "):
                rest = stripped[len("graphify-plugin "):]
            else:
                rest = "cli " + stripped[len("graphify "):]
            output.append("& '<PLUGIN_ROOT>/bin/graphify-plugin.exe' " + rest.removesuffix("\\")
                          + ("`" if stripped.endswith("\\") else ""))
        elif stripped and output and output[-1].endswith("`"):
            output.append(line.removesuffix("\\").replace("~/", "$HOME/") + ("`" if line.endswith("\\") else ""))
        elif not stripped or stripped.startswith("#"):
            output.append(line)
        else:
            raise ValueError(f"Native plugin PowerShell translation is missing for: {line!r}")
    if python:
        raise ValueError("Unclosed Python snippet in plugin workflow")
    return output


def _shells(text: str, powershell: bool) -> str:
    def replace(match: re.Match) -> str:
        body = match[1]
        if powershell:
            return "```powershell\n" + "\n".join(_powershell_block(body.splitlines())) + "\n```"
        body = body.replace("$(cat graphify-out/.graphify_python)", '"<PLUGIN_ROOT>/bin/graphify-plugin" python')
        body = re.sub(r"(?m)^(\s*)graphify-plugin ", r'\1"<PLUGIN_ROOT>/bin/graphify-plugin" ', body)
        body = re.sub(r"(?m)^(\s*)graphify ", r'\1"<PLUGIN_ROOT>/bin/graphify-plugin" cli ', body)
        body = body.replace("$(graphify ", '$("<PLUGIN_ROOT>/bin/graphify-plugin" cli ')
        return "```bash\n" + body.rstrip() + "\n```"
    text = re.sub(r"```bash\n(.*?)\n```", replace, text, flags=re.DOTALL)
    # Inline command examples use the same runtime even outside a code fence.
    prefix = "& '<PLUGIN_ROOT>/bin/graphify-plugin.exe'" if powershell else '"<PLUGIN_ROOT>/bin/graphify-plugin"'
    text = re.sub(r"`graphify ([^`]+)`", lambda m: "`" + prefix + " cli " + m[1] + "`", text)
    text = re.sub(r"`pip install [^`]+`", "the managed `video` software profile", text)
    return text


def _managed_hooks(text: str, client: str) -> str:
    """Retain canonical hook behavior while recording managed integration ownership."""
    commands = {
        "graphify hook install": "graphify-plugin manage integrations enable git",
        "graphify hook uninstall": "graphify-plugin manage integrations disable git",
        "graphify claude install": f"graphify-plugin manage integrations enable instructions --client {client}",
        "graphify claude uninstall": f"graphify-plugin manage integrations disable instructions --client {client}",
    }
    for original, managed in commands.items():
        text = text.replace(original, managed)
    text = text.replace("This writes a `## graphify` section",
                        "This writes a bounded `## Graphify (managed plugin)` section")
    if client == "codex":
        text = text.replace("CLAUDE.md", "AGENTS.md").replace("Claude Code", "Codex")
        text = text.replace("instructs Claude to", "instructs Codex to")
    return text.rstrip() + (
        "\n\nFor watch workers, ownership status, migration, updates, rollback and removal, "
        "see `../lifecycle.md`.\n"
    )


def render_plugin() -> list[RenderedArtifact]:
    platforms = load_platforms()
    output = []
    frontmatter = render(platforms["claude"])[0].content.split("---", 2)[1]
    entry = _fragment("entry.md").replace("@@FRONTMATTER@@", "---" + frontmatter + "---")
    entry = entry.replace("**@@CLIENT@@**", "active client's")
    entry = entry.replace("`references/posix/workflow.md`", "`references/<client>/posix/workflow.md`")
    entry = entry.replace("`references/powershell/workflow.md`", "`references/<client>/powershell/workflow.md`")
    entry = entry.replace("`references/lifecycle.md`", "`references/<client>/lifecycle.md`")
    entry += "\nUse `claude` for `<client>` in Claude Code, and `codex` in Codex.\n"
    entry += "For Codex MCP calls, pass the current workspace as `project_path`; the portable MCP host starts in the plugin directory.\n"
    output.append(RenderedArtifact("skills/graphify/SKILL.md", entry))
    for client in ("claude", "codex"):
        artifacts = render(platforms[client])
        base = f"skills/graphify/references/{client}"
        output.append(RenderedArtifact(base + "/lifecycle.md", _fragment("lifecycle.md").replace("@@CLIENT@@", client)))
        for shell in ("posix", "powershell"):
            for index, artifact in enumerate(artifacts):
                name = "workflow.md" if index == 0 else artifact.path.rsplit("/", 1)[-1]
                text = artifact.content
                if index == 0:
                    text = re.sub(r"### Step 1 - Ensure graphify is installed.*?(?=### Step 2 - Detect files)",
                                  "### Step 1 - Prepare the managed project\n\n" + _fragment("setup.md") + "\n", text, flags=re.DOTALL)
                    text, guard_count = re.subn(
                        r"## Interpreter guard for subcommands\n.*?(?=\n## )",
                        "## Managed runtime for subcommands\n\n"
                        "Run the managed launcher directly; it provisions its own interpreter.\n",
                        text, count=1, flags=re.DOTALL,
                    )
                    if guard_count != 1:
                        raise ValueError("Canonical interpreter guard section is missing")
                if name == "hooks.md":
                    text = _managed_hooks(text, client)
                if name == "exports.md":
                    text = re.sub(r"### Step 7d - MCP server.*?(?=### Step 8)",
                                  "### Step 7d - MCP server\n\nThe native plugin already registers its MCP server. "
                                  "Use its tools/resources with the selected project; do not create a duplicate manual entry. "
                                  "For an explicit standalone server run the bundled launcher with `mcp --project <path>`.\n\n", text, flags=re.DOTALL)
                if shell == "powershell":
                    # Prose references must not direct Windows agents back to Bash.
                    text = text.replace("In every bash block", "In every PowerShell block")
                text = _shells(text, shell == "powershell")
                text = text.replace("references/", "")
                text = "<!-- Generated from canonical tools/skillgen fragments. -->\n\n" + text
                output.append(RenderedArtifact(f"{base}/{shell}/{name}", text))
    LOG.debug("Rendered %d native plugin skill artifacts", len(output))
    return output
