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
            if not _relative(path):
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
            if not token.startswith("#"):
                # Use the quoted-token path so a literal ')' cannot close the command.
                content, skipped = re.subn(r"^\r?\n", "", text[end:stop])
                yield f'"{content}"', line + skipped
            end = stop + len(close)
        elif not token.isspace() and not token.startswith("#"):
            yield token, line
        line += text.count("\n", pos, end)
        pos = end


def _cmake_group(kind: str, line: int, args: list[tuple[str, int]]) -> dict | None:
    group: dict = {"kind": kind, "line": line, "files": []}
    module = kind == "qml_module"
    fields = ({"URI": "uri", "VERSION": "version", "RESOURCE_PREFIX": "prefix"}
              if module else {"PREFIX": "prefix", "BASE": "base"})
    lists = ("QML_FILES", "RESOURCES", "SOURCES") if module else ("FILES",)
    positional = not module and not any(word == "FILES" for word, _ in args)
    section = "qrc" if positional else ""
    for word, number in args[1:]:
        if word.count("$<") > word.count(">"):
            return None
        if section in fields:
            key = fields[section]
            if key in group or word in fields or word in lists:
                return None
            if key == "uri" and not _URI.fullmatch(word):
                return None
            if key == "version" and not re.fullmatch(r"\d+(?:\.\d+)?", word):
                return None
            if _LITERAL.fullmatch(word) and (key != "base" or not word.startswith("/")):
                group[key] = word
            section = ""
        elif re.fullmatch(r"[A-Z][A-Z0-9_]*", word):
            section = word
        elif (section in lists or section == "qrc") and "$<" not in word:
            for path in word.split(";"):
                if _relative(path) and (section != "qrc" or path.lower().endswith(".qrc")):
                    group["files"].append({
                        "kind": _KINDS.get(section, "resource"), "path": path, "line": number,
                    })
    if section in fields or (module and "uri" not in group):
        return None
    return group if module or group["files"] else None


def _cmake(text: str) -> list[dict]:
    groups = []
    tokens = _cmake_tokens(text)
    for command, line in tokens:
        if next(tokens, ("", 0))[0] != "(":
            break
        qt = re.fullmatch(r"qt[56]?_add_(qml_module|resources)", command.lower())
        depth, args = 1, []
        for token, number in tokens:
            if token == "(":
                depth += 1
                qt = None
            elif token == ")":
                depth -= 1
                if depth == 0:
                    if qt and (group := _cmake_group(qt[1], line, args)):
                        groups.append(group)
                    break
            elif qt:
                if token.startswith('"') and token.endswith('"'):
                    token = token[1:-1]
                args.append((token, number))
    return groups


def _qmake(text: str) -> list[dict]:
    groups = []
    continued = False
    for line, raw in enumerate(text.splitlines(), 1):
        if not continued:
            assignment = re.match(r"\s*(QML_FILES|RESOURCES|SOURCES|HEADERS)\s*[+*]?=(?!=)", raw)
            start, depth, files = line, 0, []
            if assignment:
                raw = raw[assignment.end():]
        lexer = shlex.shlex(raw, posix=True)
        lexer.whitespace_split = True
        lexer.escape = ""
        try:
            words = list(lexer)
        except ValueError:
            words, depth = [], 0
        continued = bool(words and words[-1].endswith("\\"))
        if not assignment:
            continue
        if continued:
            words[-1] = words[-1][:-1]
        for word in words:
            if not depth and _relative(word) and "." in word.rsplit("/", 1)[-1]:
                files.append({"kind": _KINDS[assignment[1]], "path": word, "line": line})
            depth += word.count("(") - word.count(")")
        if not continued and not depth and files:
            groups.append({"kind": "qmake", "line": start, "files": files})
    return groups


def _qrc(text: str) -> list[dict]:
    parser = expat.ParserCreate()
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
