"""Literal Qt declarations, grouped by their source construct in source order.

Lines are one-based. Paths are relative spellings, never lookups; only the
corpus resolver can decide which declarations refer to indexed files.
"""
from __future__ import annotations

import re
import shlex
from pathlib import Path
from xml.parsers import expat

from graphify.extractors.base import _make_id, _read_source_text
from graphify.rcfile import effective_suffix

_URI = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
_VERSION = re.compile(r"\d{1,5}(?:\.\d{1,5})?")  # Match qt_modules._version's bounds.
_LITERAL = re.compile(r"(?!.*@\w+@)[\w./ +,#&@-]+")
_EXPORT = re.compile(r"(?:(singleton)\s+)?([A-Z]\w*)\s+(?:(\d+\.\d+)\s+)?(\S+\.(?:qml|m?js))")
_KINDS = {"QML_FILES": "qml", "RESOURCES": "resource", "SOURCES": "source", "HEADERS": "header"}


def _relative(value: str) -> bool:
    return (
        _LITERAL.fullmatch(value) is not None
        and not value.startswith("/")
        and value.rsplit("/", 1)[-1] not in ("", ".", "..")
    )


def _qmldir(text: str) -> list[dict]:
    group: dict = {"kind": "qmldir", "line": 1, "files": []}
    for line, raw in enumerate(text.splitlines(), 1):
        entry = raw.partition("#")[0].strip()
        parts = entry.split()
        if parts and parts[0] == "module":
            if len(parts) != 2 or not _URI.fullmatch(parts[1]) or "uri" in group:
                return []
            group.update(uri=parts[1], line=line)
        elif match := _EXPORT.fullmatch(entry):
            singleton, name, version, path = match.groups()
            if not _relative(path) or (version and not _VERSION.fullmatch(version)):
                continue
            item: dict = {"kind": "qml", "name": name, "path": path, "line": line}
            if singleton:
                item["singleton"] = True
            if version:
                item["version"] = version
            group["files"].append(item)
    return [group] if "uri" in group or group["files"] else []


_CMAKE_TOKEN = re.compile(
    r'\s+|#?\[(=*)\[|#[^\n]*|[()]|(?:[^\s#"()\\]|"(?:[^"\\]|\\.)*"|\\.)+', re.S
)
_TARGET_COMMANDS = {
    "ecm_add_qml_module": "qml_module", "ecm_target_qml_sources": "qml_sources",
    "add_library": "native_target", "add_executable": "native_target",
}
_MODULE_OPTIONS = {
    "GENERATE_PLUGIN_SOURCE", "NO_PLUGIN", "STATIC", "SHARED", "IMPORTS", "DEPENDENCIES",
}


def _cmake_tokens(text: str):
    """Keep quoted arguments opaque and skip bracket comments without losing lines."""
    pos, line = 0, 1
    while match := _CMAKE_TOKEN.match(text, pos):
        token, end = match[0], match.end()
        if match[1] is not None:
            close = "]" + match[1] + "]"
            stop = text.find(close, end)
            if stop < 0:
                return
            after = stop + len(close)
            if not token.startswith("#"):
                if after < len(text) and not text[after].isspace() and text[after] not in "()#":
                    yield None, line
                else:
                    # Use the quoted-token path so a literal ')' cannot close the command.
                    content, skipped = re.subn(r"^\r?\n", "", text[end:stop])
                    yield f'"{content}"', line + skipped
            end = after
        elif not token.isspace() and not token.startswith("#"):
            yield token, line
        line += text.count("\n", pos, end)
        pos = end


def _cmake_group(kind: str, line: int, args: list[tuple[str, int]]) -> dict | None:
    group: dict = {"kind": kind, "line": line, "files": []}
    module = kind == "qml_module"
    section = ""
    if module:
        fields = {"URI": "uri", "VERSION": "version", "RESOURCE_PREFIX": "prefix"}
        lists = ("QML_FILES", "RESOURCES", "SOURCES")
    elif kind == "resources":
        fields = {"PREFIX": "prefix", "BASE": "base"}
        lists = ("FILES",)
        if not any(word == "FILES" for word, _ in args):
            section = "qrc"
        elif args[0][0] in {"", "FILES", "PREFIX", "BASE", "OPTIONS"}:
            return None
        else:
            args = args[1:]  # Resource name
    else:
        fields = {}
        lists = ("SOURCES",)
        if kind == "native_target":
            section = "SOURCES"
    for word, number in args:
        if word.count("$<") > word.count(">"):
            return None
        if section in fields:
            key = fields[section]
            if key in group or word in fields or word in lists:
                return None
            if key == "uri" and (word in _MODULE_OPTIONS or not _URI.fullmatch(word)):
                return None
            if key == "version" and not _VERSION.fullmatch(word):
                return None
            if _LITERAL.fullmatch(word) and (key != "base" or not word.startswith("/")):
                group[key] = word
            elif kind == "resources":
                return None
            section = ""
        elif kind != "native_target" and re.fullmatch(r"[A-Z][A-Z0-9_]*", word):
            section = word
        elif (section in lists or section == "qrc") and "$<" not in word:
            file_kind = "qml" if kind == "qml_sources" else _KINDS.get(section, "resource")
            for path in word.split(";"):
                if path.count("{") != path.count("}"):
                    return None
                if file_kind == "qml" and not path.lower().endswith((".qml", ".js", ".mjs")):
                    continue
                if kind == "native_target" and not path.lower().endswith((".cpp", ".cc", ".cxx", ".hpp", ".h")):
                    continue
                if _relative(path) and (section != "qrc" or path.lower().endswith(".qrc")):
                    group["files"].append({"kind": file_kind, "path": path, "line": number})
    if section in fields or (module and "uri" not in group):
        return None
    return group if module or group["files"] else None


def _cmake(text: str) -> list[dict]:
    groups = []
    modules: dict[str, dict | None] = {}
    native: dict[str, dict | None] = {}
    ecm = set()
    additions = []
    tokens = _cmake_tokens(text)
    for command, line in tokens:
        if not command or next(tokens, ("", 0))[0] != "(":
            break
        command = command.lower()
        qt = re.fullmatch(r"qt[56]?_add_(qml_module|resources)", command)
        kind = qt[1] if qt else _TARGET_COMMANDS.get(command)
        depth, args = 1, []
        for token, number in tokens:
            if token == "(":
                depth += 1
                kind = None
            elif token == ")":
                depth -= 1
                if depth == 0:
                    break
            elif token is None:
                kind = None
            elif kind:
                if token.startswith('"') and token.endswith('"'):
                    token = token[1:-1]
                args.append((token, number))
        if depth or not kind or not args or not args[0][0].strip():
            continue
        target = args[0][0]
        if command in _TARGET_COMMANDS and not re.fullmatch(r"[A-Za-z0-9_.+-]+", target):
            continue
        group = _cmake_group(kind, line, args[1:])
        if kind == "native_target":
            native[target] = group if target not in native else None
            continue
        if kind == "qml_module":
            modules[target] = group if target not in modules else None
            if command == "ecm_add_qml_module":
                ecm.add(target)
        if group and kind == "qml_sources":
            if target in ecm:
                additions.append((target, group["files"]))
        elif group:
            groups.append(group)

    # A later declaration can make even an earlier source list ambiguous.
    for target, module in modules.items():
        sources = native.get(target)
        if module and sources and sources["line"] < module["line"]:
            module["files"][:0] = sources["files"]
    for target, files in additions:
        if owner := modules[target]:
            owner["files"].extend(files)
    return groups


def _qmake(text: str) -> list[dict]:
    groups = []
    group: dict | None = None
    for line, raw in enumerate(text.splitlines(), 1):
        raw = raw.strip()
        if assignment := re.match(r"((?:[^#=]*:\s*)?[\w.-]+)\s*([+*~-]?=+)", raw):
            if group and group["files"]:
                groups.append(group)
            name, op = assignment.groups()
            kind = _KINDS.get(name) if op in {"=", "+=", "*="} else None
            group = {"kind": "qmake", "line": line, "files": []} if kind else None
            depth, bad_quote = 0, False
            raw = raw[assignment.end():]
        if not group:
            continue
        continued = raw.endswith("\\")
        lexer = shlex.shlex(raw.removesuffix("\\"), posix=True)
        lexer.whitespace_split = True
        lexer.escape = ""
        unquoted_hashes = raw.count("#")
        initial_depth = depth
        try:
            for word in lexer:
                unquoted_hashes -= word.count("#")
                if not depth and _relative(word) and "." in word.rsplit("/", 1)[-1]:
                    group["files"].append({"kind": kind, "path": word, "line": line})
                depth += word.count("(") - word.count(")")
        except ValueError:
            bad_quote = True
            # The unfinished token can contain an opening call before the bad quote.
            if prefix := re.match(r"""(?:[^"']++|"[^"]*"|'[^']*')*""", raw):
                depth = initial_depth + prefix[0].count("(") - prefix[0].count(")")
        if not continued or unquoted_hashes:
            if group["files"] and (not depth or bad_quote):
                groups.append(group)
            group = None
    return groups


def _qrc(text: str) -> list[dict]:
    parser = expat.ParserCreate(namespace_separator=" ")
    groups: list[dict] = []
    files: list[dict] = []
    stack: list[str] = []
    chunks: list[str] = []
    pending: dict | None = None

    def doctype(name, system, public, subset):
        if name != "RCC" or system is not None or public is not None or subset:
            raise ValueError("Only a bare RCC doctype is supported")

    def start(name, attrs):
        nonlocal pending, files
        stack.append(name)
        pending = None
        if stack == ["RCC", "qresource"]:
            files = []
            group: dict = {"kind": "qrc", "line": parser.CurrentLineNumber, "files": files}
            if attrs.get("prefix"):
                if not _LITERAL.fullmatch(attrs["prefix"]):
                    return
                group["prefix"] = attrs["prefix"]
            groups.append(group)
        elif stack == ["RCC", "qresource", "file"]:
            chunks.clear()
            if "alias" not in attrs or _relative(attrs["alias"]):
                pending = {"kind": "resource", "line": parser.CurrentLineNumber}
                if "alias" in attrs:
                    pending["alias"] = attrs["alias"]

    def end(name):
        nonlocal pending
        if pending:
            path = "".join(chunks).strip()
            if _relative(path):
                files.append({**pending, "path": path})
            pending = None
        stack.pop()

    parser.StartDoctypeDeclHandler = doctype
    parser.StartElementHandler = start
    parser.CharacterDataHandler = chunks.append
    parser.EndElementHandler = end
    try:
        parser.Parse(text, True)
    except (expat.ExpatError, ValueError):
        return []
    return [group for group in groups if group["files"]]


def extract_qt_metadata(path: Path) -> dict:
    """Return a file node and local facts, without executing build code or reading targets."""
    suffix = effective_suffix(path).lower()
    if suffix == ".qmldir":
        parse = _qmldir
    elif suffix == ".cmake":
        parse = _cmake
    elif suffix in {".pro", ".pri"}:
        parse = _qmake
    elif suffix == ".qrc":
        parse = _qrc
    else:
        return {"nodes": [], "edges": [], "qt_metadata": []}

    try:
        if path.stat().st_size > 2 * 1024 * 1024:
            return {"nodes": [], "edges": [], "qt_metadata": [], "error": "Qt metadata too large"}
        text = _read_source_text(path).removeprefix("\ufeff")
    except OSError as exc:
        return {"nodes": [], "edges": [], "qt_metadata": [], "error": str(exc)}
    node = {
        "id": _make_id(str(path)), "label": path.name, "file_type": "code",
        "source_file": str(path), "source_location": "L1",
    }
    return {"nodes": [node], "edges": [], "qt_metadata": [] if "\0" in text else parse(text)}
