"""Resolve MoonBit symbols only inside packages present in this scan."""
from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from pathlib import Path, PurePosixPath, PureWindowsPath

from graphify.extractors.base import _file_stem, _make_id, _read_source_bytes


# Import scopes, as in moon.pkg.json keys and `import { ... } for "test"`.
_SCOPES = {"import": "import", "test-import": "test", "wbtest-import": "wbtest"}


def _add_import(imports: dict, scope: str, name: str, alias: str | None) -> None:
    alias = (alias or name.split("/")[-1]).lstrip("@")
    names = imports.setdefault(scope, {}).setdefault(alias, [])
    if name not in names:
        names.append(name)


def _metadata(path: Path, text: str) -> tuple[str, str, dict]:
    """Read both generations of MoonBit manifests.

    Imports are kept per scope (``import``, ``test``, ``wbtest``) as
    alias -> [package path]. A repeated alias keeps every path, so the resolver
    can see the conflict instead of the last entry silently winning.
    """
    imports: dict[str, dict[str, list[str]]] = {}
    if path.name.endswith(".json"):
        doc = json.loads(text)
        if not isinstance(doc, dict):
            raise ValueError("expected a MoonBit manifest object")
        for key, scope in _SCOPES.items():
            entries = doc.get(key, [])
            if isinstance(entries, dict):
                entries = [{"path": k, "alias": v} for k, v in entries.items()]
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if isinstance(entry, str):
                    entry = {"path": entry}
                if not isinstance(entry, dict):
                    continue
                name = entry.get("path")
                alias = entry.get("alias")
                if isinstance(name, str) and name and (alias is None or isinstance(alias, str)):
                    _add_import(imports, scope, name, alias)
        return str(doc.get("name", "")), str(doc.get("source", "")), imports

    text = re.sub(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/',
                  lambda m: m[0] if m[0].startswith('"') else " ", text, flags=re.S)
    fields = dict(re.findall(r'(?m)^\s*(name|source)\s*=\s*"([^"]+)"', text))
    for scope, body in _dsl_import_blocks(text):
        for name, alias in re.findall(r'"([^"]+)"(?:\s+@(\w+(?:/\w+)*))?', body):
            _add_import(imports, scope, name.split("@")[0], alias or None)
    return fields.get("name", ""), fields.get("source", ""), imports


# An alias may carry slashes: `"moonbitlang/core/immut/sorted_map" @immut/sorted_map`.
_ENTRY = r'S+(?:\s+@\w+(?:/\w+)*)?'
_BLOCK_BODY = re.compile(rf'\s*(?:{_ENTRY}\s*(?:,\s*{_ENTRY}\s*)*,?\s*)?')


_WORD = re.compile(r'\s*([A-Za-z_][\w-]*)')
_STRING = re.compile(r'\s*("(?:\\.|[^"\\])*")')


def _dsl_import_blocks(text: str) -> list[tuple[str, str]]:
    """Validated ``import { ... } [for "test"|"wbtest"]`` blocks of a moon.pkg.

    ``text`` has comments blanked. A truncated block, an unbalanced bracket,
    an unterminated string or a malformed ``for`` qualifier raises ValueError,
    so the file is a failed extraction and its last good result is kept
    instead of an empty or mis-scoped import table.
    """
    # Same-length placeholders keep offsets aligned with ``text``.
    bare = re.sub(r'"(?:\\.|[^"\\])*"', lambda m: "S" * len(m[0]), text)
    if '"' in bare or "/*" in bare:
        raise ValueError("moon.pkg: unterminated string or comment")
    depth = []
    for char in bare:
        if char in "([{":
            depth.append(")]}"["([{".index(char)])
        elif char in ")]}":
            if not depth or depth.pop() != char:
                raise ValueError("moon.pkg: unbalanced brackets")
    if depth:
        raise ValueError("moon.pkg: unbalanced brackets")
    blocks = []
    for keyword in re.finditer(r'\bimport\b', bare):
        block = re.compile(r'\s*\{([^{}]*)\}').match(bare, keyword.end())
        if block is None or not _BLOCK_BODY.fullmatch(block[1]):
            raise ValueError(f"moon.pkg: malformed import block at offset {keyword.start()}")
        scope = "import"
        # Read the next word from the unmasked text, so `for"test"` (no space)
        # is still the keyword; a truncated `f`/`fo` is incomplete syntax.
        word = _WORD.match(text, block.end())
        if word is not None and word[1] == "for":
            target = _STRING.match(text, word.end())
            literal = target[1] if target else ""
            if literal not in ('"test"', '"wbtest"'):
                raise ValueError("moon.pkg: import qualifier must be for \"test\" or \"wbtest\"")
            scope = literal.strip('"')
        elif word is not None and "for".startswith(word[1]):
            raise ValueError("moon.pkg: incomplete import qualifier")
        blocks.append((scope, text[block.start(1):block.end(1)]))
    return blocks


def extract_manifest(path: Path) -> dict:
    try:
        name, source, imports = _metadata(path, _read_source_bytes(path).decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError) as exc:
        # A manifest that does not parse is a failed extraction (its last good
        # result is kept); report it with the syntax-error warning.
        return {"nodes": [], "edges": [], "error": f"MoonBit manifest rejected: {exc}",
                "parse_errors": {"first_error_line": None}}
    kind = "module" if path.name.startswith("moon.mod") else "package"
    label = name or path.parent.name or "."
    base = dict(source_file=str(path), source_location="L1", file_type="code")
    file_id = _make_id(str(path))
    nid = _make_id(_file_stem(path), kind)
    nodes = [
        dict(base, id=file_id, label=path.name, moonbit_kind="file", moonbit_name=path.name),
        dict(base, id=nid, label=label, moonbit_name=name, moonbit_kind=kind,
             moonbit_source=source, moonbit_imports=imports),
    ]
    return {"nodes": nodes, "edges": [
        dict(source=file_id, target=nid, relation="contains", confidence="EXTRACTED",
             source_file=str(path), source_location="L1", weight=1.0)
    ]}


_DIR = "_moonbit_dir"
CONTEXT_DIR = "_moonbit_ctx_dir"


def _stamp_fresh(per_file: list[dict]) -> list[dict]:
    """Give this run's MoonBit nodes an absolute directory key.

    Fresh results carry absolute paths, while an unchanged file's context node
    on an incremental run keeps its stored relative path; the CLI and watch
    context builders anchor those as ``_moonbit_ctx_dir``. Both keys are
    in-memory only and removed by ``resolve_moonbit`` and ``drop_moonbit_keys``.
    """
    stamped = []
    for result in per_file:
        for node in (result or {}).get("nodes", []):
            source_file = node.get("source_file")
            if node.get("moonbit_kind") and source_file:
                node[_DIR] = _absolute_dir(str(source_file))
                stamped.append(node)
    return stamped


def _absolute_dir(source_file: str) -> str:
    """The posix form of a file's absolute directory, the same form the CLI and
    watch context builders give stored paths. A Windows path stays a Windows
    path whatever the host (``C:\\src\\app\\a.mbt`` -> ``C:/src/app``)."""
    if re.match(r'^(?:[A-Za-z]:[\\/]|\\\\)', source_file):
        return PureWindowsPath(source_file).parent.as_posix()
    return Path(os.path.abspath(source_file)).parent.as_posix()


def drop_moonbit_keys(nodes: list[dict]) -> None:
    """Remove the resolver's in-memory keys, whether or not it ran."""
    for node in nodes:
        node.pop(_DIR, None)
        node.pop(CONTEXT_DIR, None)


def _folder(node: dict) -> PurePosixPath:
    key = node.get(_DIR) or node.get(CONTEXT_DIR)
    if key:
        return PurePosixPath(key)
    # A stored relative path; accept Windows separators as written there.
    return PurePosixPath(str(node["source_file"]).replace("\\", "/")).parent


def _scopes_for(source_file: str) -> tuple[str, ...]:
    """Black-box tests also see test imports, white-box tests wbtest imports."""
    name = str(source_file).replace("\\", "/").rsplit("/", 1)[-1].lower()
    if name.endswith("_wbtest.mbt"):
        return ("import", "wbtest")
    if name.endswith("_test.mbt"):
        return ("import", "test")
    return ("import",)


def _compile_unit(source_file: str) -> str:
    """Which compilation a file belongs to: the package, its black-box tests
    (``_test.mbt``, a separate package) or its white-box tests (``_wbtest.mbt``)."""
    scopes = _scopes_for(source_file)
    return "prod" if scopes == ("import",) else scopes[1]


# Declarations a bare name in each compilation unit can see in its own directory.
_VISIBLE = {"prod": ("prod",), "wbtest": ("prod", "wbtest"), "test": ("test",)}


def resolve_moonbit(per_file: list[dict], all_nodes: list[dict], all_edges: list[dict]) -> None:
    """Bind after caching and ID remapping. Never guess across packages.

    On an incremental run ``all_nodes`` also holds unchanged files as context
    nodes. Edges are emitted only when one endpoint was re-extracted; the
    others are already in the saved graph.
    """
    stamped = _stamp_fresh(per_file)
    nodes = [n for n in all_nodes if n.get("moonbit_kind") and n.get("source_file")]
    try:
        _resolve(nodes, all_edges)
    finally:
        drop_moonbit_keys(nodes)
        drop_moonbit_keys(stamped)


def _resolve(nodes: list[dict], all_edges: list[dict]) -> None:
    module_nodes = defaultdict(list)
    package_nodes = defaultdict(list)
    symbols = defaultdict(list)
    by_name = defaultdict(list)
    fresh = {id(n) for n in nodes if _DIR in n}
    incremental = len(fresh) < len(nodes)

    for node in nodes:
        kind = node["moonbit_kind"]
        folder = _folder(node)
        if kind == "module":
            module_nodes[folder].append(node)
        elif kind == "package":
            package_nodes[folder].append(node)
        elif kind != "file":
            unit = _compile_unit(str(node["source_file"]))
            symbols[folder, node.get("moonbit_name", ""), unit].append(node)

    def ordered(found: list[dict]) -> list[dict]:
        return sorted(found, key=lambda n: (str(n["source_file"]), n["id"]))

    # moon.mod and moon.mod.json (or moon.pkg and moon.pkg.json) may coexist.
    # Their facts are merged, so a disagreement is a conflict in every input
    # order: two module names leave the packages unnamed, and an alias bound to
    # two paths binds nothing.
    modules = {}
    for folder, found in module_nodes.items():
        facts = {(n.get("moonbit_name") or "", n.get("moonbit_source") or "") for n in found}
        modules[folder] = (ordered(found), facts.pop() if len(facts) == 1 else None)
    packages = {folder: ordered(found)[0] for folder, found in package_nodes.items()}
    imports_of: dict = {}
    for folder, found in package_nodes.items():
        merged: dict[str, dict[str, set[str]]] = {}
        for pkg in found:
            for scope, table in (pkg.get("moonbit_imports") or {}).items():
                for alias, names in (table or {}).items():
                    merged.setdefault(scope, {}).setdefault(alias, set()).update(names)
        imports_of[folder] = merged
    seen = set()

    def connect(src, dst, relation, line=1):
        key = (src["id"], dst["id"], relation, line)
        if key in seen or src is dst:
            return
        if incremental and id(src) not in fresh and id(dst) not in fresh:
            return
        seen.add(key)
        all_edges.append(dict(source=src["id"], target=dst["id"], relation=relation,
                              source_file=src["source_file"], source_location=f"L{line}",
                              confidence="EXTRACTED", weight=1.0))

    for folder in sorted(package_nodes):
        for parent in (folder, *folder.parents):
            if parent in modules:
                mods, facts = modules[parent]
                if facts is None:
                    break
                mod_name, mod_source = facts
                root = parent / mod_source
                if not folder.is_relative_to(root) or not mod_name:
                    break
                fullname = "/".join([mod_name, *folder.relative_to(root).parts])
                by_name[fullname].append(folder)
                for pkg in package_nodes[folder]:
                    pkg["label"] = fullname
                    for mod in mods:
                        connect(mod, pkg, "contains")
                break

    def by_path(name):
        matches = by_name.get(name, [])
        return matches[0] if len(matches) == 1 else None

    def imported(folder, alias, scopes):
        """The package an explicit manifest alias names; None if unbound or conflicting."""
        table = imports_of.get(folder, {})
        names = {name for scope in scopes for name in table.get(scope, {}).get(alias, ())}
        return by_path(names.pop()) if len(names) == 1 else None

    for folder in sorted(package_nodes):
        for pkg in package_nodes[folder]:
            table = pkg.get("moonbit_imports") or {}
            for name in sorted({n for scope in table.values() for names in scope.values() for n in names}):
                target = by_path(name)
                if target is not None:
                    connect(pkg, packages[target], "imports")

    for node in nodes:
        source_file = str(node["source_file"])
        folder = _folder(node)
        suffix = source_file.rsplit(".", 1)[-1].lower() if "." in source_file else ""
        if node["moonbit_kind"] == "file" and suffix in ("mbt", "mbti") and folder in packages:
            connect(packages[folder], node, "contains")
        scopes = _scopes_for(source_file)
        for relation, name, line in node.get("moonbit_refs", []):
            target = folder
            visible = _VISIBLE[_compile_unit(source_file)]
            if relation == "imports":
                # `@alias` use or a literal `import "a/b"` path.
                target = imported(folder, name[1:], scopes) if name.startswith("@") else by_path(name)
                if target is not None:
                    connect(node, packages[target], "imports", line)
                continue
            if name.startswith("@"):
                alias, _, name = name[1:].partition(".")
                target = imported(folder, alias, scopes)
                if target is None:
                    continue
                visible = ("prod",)  # another package's tests are never visible
            candidates = [n for unit in visible for n in symbols.get((target, name, unit), [])]
            allowed = {"calls": {"fn", "method"}, "implements": {"trait"}}.get(
                relation, {"struct", "trait", "type", "enum"})
            matches = [n for n in candidates if n["moonbit_kind"] in allowed]
            # Generated interfaces mirror implementations. Prefer bodies.
            bodies = [n for n in matches if not str(n["source_file"]).lower().endswith(".mbti")]
            matches = bodies or matches
            if len(matches) == 1:
                connect(node, matches[0], relation, line)
