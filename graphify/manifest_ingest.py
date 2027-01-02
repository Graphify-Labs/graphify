"""Deterministic package-manifest ingestion (#1377).

Package manifests (``apm.yml``, ``pyproject.toml``, ``Cargo.toml``, ``go.mod``,
``pom.xml``) declare a package and its dependencies. Left to the LLM document path, the same
package gets a different file-anchored node id from its own manifest than from
each dependent's dependency reference, so it splits into duplicate nodes. This
module parses manifests deterministically and emits ONE canonical package node
per package -- keyed by NAME via :func:`graphify.ids.make_id` -- plus
``depends_on`` edges, so a package referenced from N manifests collapses to a
single hub node (the dependency stub and the package's own definition node share
the canonical id and merge at build time).

Mirrors ``mcp_ingest``: recognized by filename, routed to the deterministic AST
path (never the LLM), so a manifest is extracted exactly once.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from graphify.ids import make_id

__all__ = ["is_package_manifest_path", "extract_package_manifest", "PACKAGE_MANIFEST_NAMES"]

# manifest filename (lowercased) -> ecosystem tag
PACKAGE_MANIFEST_NAMES: dict[str, str] = {
    "apm.yml": "apm",
    "apm.yaml": "apm",
    "pyproject.toml": "python",
    "cargo.toml": "cargo",
    "go.mod": "go",
    "pom.xml": "maven",
}

_MAX_MANIFEST_BYTES = 2_000_000  # 2 MB cap — manifests are small; this rejects junk

_TOMLI_REQUIRED = (
    "Package-manifest ingestion on Python < 3.11 needs tomli. "
    "Install with: pip install 'tomli' "
    "(or reinstall graphifyy, which declares tomli for python_version < '3.11')."
)


def _load_toml_module():
    """Return a tomllib-compatible module, or raise ImportError (#3283).

    Returning ``None`` used to look identical to a virtual workspace root with
    nothing to emit, so missing ``tomli`` on Python 3.10 silently dropped every
    ``Cargo.toml`` / ``pyproject.toml``. Raise instead: the caller
    (``extract_package_manifest``) surfaces this as a visible per-manifest error
    rather than dropping the file silently. In practice the runtime ``tomli``
    dependency (python_version < '3.11') keeps this path unreachable for a
    standard install.
    """
    try:
        import tomllib as _toml  # type: ignore[import-not-found]
        return _toml
    except ImportError:
        try:
            import tomli as _toml  # type: ignore[import-not-found,no-redef]
            return _toml
        except ImportError as exc:
            raise ImportError(_TOMLI_REQUIRED) from exc


def is_package_manifest_path(path: Path) -> bool:
    """True if ``path`` is a recognized package manifest (by filename)."""
    return path.name.lower() in PACKAGE_MANIFEST_NAMES


def _pkg_id(name: str) -> str:
    """Canonical package node id, keyed by package NAME so every reference to the
    same package -- its own manifest and any dependent's dependency line -- maps
    to one node."""
    return make_id("pkg", name)


def extract_package_manifest(path: Path) -> dict[str, Any]:
    """Parse a package manifest into a canonical package node + ``depends_on`` edges."""
    try:
        if path.stat().st_size > _MAX_MANIFEST_BYTES:
            return {"nodes": [], "edges": [], "error": "manifest too large to index"}
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"nodes": [], "edges": [], "error": f"manifest read error: {exc}"}

    eco = PACKAGE_MANIFEST_NAMES[path.name.lower()]
    try:
        info = _PARSERS[eco](text)
    except Exception as exc:  # noqa: BLE001 — a malformed manifest must not abort extraction
        return {"nodes": [], "edges": [], "error": f"manifest parse error: {exc}"}
    if isinstance(info, dict) and info.get("skipped"):
        return {"nodes": [], "edges": [], "skipped": info["skipped"]}
    if not info or not info.get("name"):
        return {"nodes": [], "edges": []}

    name = info["name"]
    str_path = str(path)
    pkg_nid = _pkg_id(name)
    node: dict[str, Any] = {
        "id": pkg_nid,
        "label": name,
        "file_type": "code",   # valid schema type; `type` distinguishes packages
        "type": "package",
        "ecosystem": eco,
        "source_file": str_path,
        "source_location": "L1",
    }
    if info.get("version"):
        node["version"] = info["version"]
    nodes: list[dict] = [node]
    edges: list[dict] = []

    seen: set[str] = set()
    for dep in info.get("deps", []):
        if not dep:
            continue
        dep_nid = _pkg_id(dep)
        if dep_nid == pkg_nid or dep_nid in seen:
            continue
        seen.add(dep_nid)
        # The edge targets the dependency's canonical package id. If that package's
        # own manifest is in the corpus, the edge resolves to its (single) node; if
        # the dependency is external, build_from_json prunes the dangling edge. We
        # deliberately do NOT emit a stub node — a stub with an empty source_file
        # would risk clobbering the real node's source_file under id-dedup.
        edges.append({
            "source": pkg_nid,
            "target": dep_nid,
            "relation": "depends_on",
            "context": "dependency",
            "confidence": "EXTRACTED",
            "confidence_score": 1.0,
            "source_file": str_path,
            "source_location": "L1",
            "weight": 1.0,
        })
    return {"nodes": nodes, "edges": edges}


# ── per-ecosystem parsers: text -> {"name", "version"?, "deps": [str]} | None ──

def _coerce_deps(value: Any) -> list[str]:
    """A dependency block may be a list of names or a name->spec map."""
    if isinstance(value, dict):
        return [str(k) for k in value]
    if isinstance(value, list):
        out: list[str] = []
        for item in value:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, dict) and item:
                out.append(str(next(iter(item))))
        return out
    return []


def _parse_apm(text: str) -> dict | None:
    try:
        import yaml
    except ImportError:
        return _parse_apm_fallback(text)
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        return None
    return {
        "name": data.get("name"),
        "version": data.get("version"),
        "deps": _coerce_deps(data.get("dependencies")),
    }


def _parse_apm_fallback(text: str) -> dict | None:
    """Minimal line parser for apm.yml when PyYAML is unavailable: a top-level
    ``name:``/``version:`` plus a simple ``dependencies:`` block (list items or
    a name map)."""
    name = None
    version = None
    deps: list[str] = []
    in_deps = False
    for line in text.splitlines():
        if not in_deps:
            m = re.match(r'^name:\s*["\']?([^"\'\s#]+)', line)
            if m:
                name = m.group(1)
                continue
            # `version` is part of the manifest contract the YAML path already
            # returns; dropping it here made a package node lose its version
            # on every machine without PyYAML installed.
            m = re.match(r'^version:\s*["\']?([^"\'\s#]+)', line)
            if m:
                version = m.group(1)
                continue
        if re.match(r'^dependencies:\s*$', line):
            in_deps = True
            continue
        if in_deps:
            dm = (re.match(r'^\s*-\s*["\']?([^"\'\s#:]+)', line)
                  or re.match(r'^\s{2,}([A-Za-z0-9._/@-]+)\s*:', line))
            if dm:
                deps.append(dm.group(1))
            elif re.match(r'^\S', line):  # next top-level key ends the block
                in_deps = False
    return {"name": name, "version": version, "deps": deps} if name else None


def _pep508_name(spec: str) -> str:
    """`requests>=2.0` -> `requests`; `pkg[extra]==1; python_version<'3.9'` -> `pkg`."""
    return re.split(r'[\s<>=!~;\[\(]', spec.strip(), maxsplit=1)[0]


def _parse_pyproject(text: str) -> dict | None:
    _toml = _load_toml_module()
    data = _toml.loads(text)
    proj = data.get("project", {}) if isinstance(data.get("project"), dict) else {}
    poetry = (data.get("tool", {}) or {}).get("poetry", {}) if isinstance(data.get("tool"), dict) else {}
    name = proj.get("name") or (poetry.get("name") if isinstance(poetry, dict) else None)
    if not name:
        return None
    deps: list[str] = [_pep508_name(s) for s in (proj.get("dependencies") or []) if isinstance(s, str)]
    if isinstance(poetry, dict):
        for dep in (poetry.get("dependencies") or {}):
            if str(dep).lower() != "python":
                deps.append(str(dep))
    return {"name": name, "version": proj.get("version") or (poetry.get("version") if isinstance(poetry, dict) else None), "deps": deps}


def _parse_cargo(text: str) -> dict | None:
    """Cargo.toml: name/version from ``[package]``, runtime deps from
    ``[dependencies]`` plus every ``[target.<cfg>.dependencies]`` table (mirrors
    ``_parse_pyproject``'s runtime-only scope; dev-/build-dependencies excluded)."""
    _toml = _load_toml_module()
    data = _toml.loads(text)
    pkg = data.get("package", {}) if isinstance(data.get("package"), dict) else {}
    name = pkg.get("name")
    # A virtual workspace root (``[workspace]``, no ``[package]``) declares no
    # package of its own — emit nothing rather than a fabricated node. ``name`` is
    # never workspace-inheritable in Cargo, but guard on the type anyway.
    if not isinstance(name, str) or not name:
        if isinstance(data.get("workspace"), dict):
            return {"name": None, "skipped": "virtual workspace root Cargo.toml"}
        return None
    # ``version`` may be workspace-inherited (``version.workspace = true``), which
    # parses to a table; keep only a concrete string version.
    version = pkg.get("version")
    if not isinstance(version, str):
        version = None
    # A dependency value is a bare version string or an inline table; either way
    # _coerce_deps keys it by the dependency NAME (the table/map key).
    deps = _coerce_deps(data.get("dependencies"))
    # Platform-conditional deps live under ``[target.<cfg>.dependencies]``; fold
    # them in so a crate whose deps are entirely cfg-gated still emits its edges.
    targets = data.get("target")
    if isinstance(targets, dict):
        for cfg in targets.values():
            if isinstance(cfg, dict):
                deps += _coerce_deps(cfg.get("dependencies"))
    return {"name": name, "version": version, "deps": deps}


def _parse_gomod(text: str) -> dict | None:
    name = None
    deps: list[str] = []
    in_block = False
    for line in text.splitlines():
        s = line.strip()
        if name is None:
            m = re.match(r'^module\s+(\S+)', s)
            if m:
                name = m.group(1)
                continue
        if re.match(r'^require\s*\(', s):
            in_block = True
            continue
        if in_block:
            if s.startswith(')'):
                in_block = False
                continue
            dm = re.match(r'^(\S+)\s+v\S+', s)
            if dm:
                deps.append(dm.group(1))
        else:
            dm = re.match(r'^require\s+(\S+)\s+v\S+', s)
            if dm:
                deps.append(dm.group(1))
    return {"name": name, "version": None, "deps": deps} if name else None


def _parse_pom(text: str) -> dict | None:
    root = ET.fromstring(text)
    # XML parsing expands both default and prefixed names independently of
    # quote style/attribute spacing. Unqualify only the root's namespace so
    # the Maven lookups below keep their scope and ignore foreign XML tags.
    if root.tag.startswith("{"):
        namespace = root.tag.split("}", 1)[0] + "}"
        for element in root.iter():
            if isinstance(element.tag, str) and element.tag.startswith(namespace):
                element.tag = element.tag[len(namespace):]
    aid = (root.findtext("artifactId") or "").strip()
    gid = root.findtext("groupId") or root.findtext("parent/groupId")
    version = root.findtext("version") or root.findtext("parent/version")
    if not aid:
        return None
    props: dict[str, str] = {}
    for prop in root.findall("properties/*"):
        if isinstance(prop.tag, str) and prop.text:
            props[prop.tag] = prop.text.strip()
    for key, value in (
        ("project.groupId", gid),
        ("project.artifactId", aid),
        ("project.version", version),
        ("project.parent.groupId", root.findtext("parent/groupId")),
        ("project.parent.version", root.findtext("parent/version")),
    ):
        if value and value.strip():
            props.setdefault(key, value.strip())

    _MAX_EXPANDED_LEN = 4096
    resolved_cache: dict[str, str] = {}

    def _resolve(value: str | None) -> str | None:
        if not value:
            return value

        def expand(text: str, active: frozenset[str]) -> tuple[str, bool]:
            hit_cycle = False

            def replace(m: "re.Match[str]") -> str:
                nonlocal hit_cycle
                key = m.group(1)
                if key not in props:
                    return m.group(0)
                if key in active or len(active) >= 100:
                    # A property that refers back to itself (directly or through
                    # others) is left unresolved instead of expanding forever.
                    hit_cycle = True
                    return m.group(0)
                cached = resolved_cache.get(key)
                if cached is not None:
                    return cached
                expanded, sub_cycle = expand(props[key], active | {key})
                if len(expanded) > _MAX_EXPANDED_LEN:
                    expanded = m.group(0)
                if sub_cycle:
                    hit_cycle = True
                else:
                    resolved_cache[key] = expanded
                return expanded

            out = re.sub(r"\$\{([^}]+)\}", replace, text)
            if len(out) > _MAX_EXPANDED_LEN:
                return text, hit_cycle
            return out, hit_cycle

        resolved, _ = expand(value.strip(), frozenset())
        return resolved.strip()

    aid = _resolve(aid)
    if not aid:
        return None
    props["project.artifactId"] = aid
    resolved_cache.clear()
    gid = _resolve(gid)
    version = _resolve(version)
    name = f"{gid}:{aid}" if gid else aid
    deps: list[str] = []
    # Only the project's own <dependencies> (and those of its profiles) are
    # dependencies. <dependencyManagement> only pins versions, and a plugin's
    # <dependencies> belong to the build tool.
    for dep in root.findall("dependencies/dependency") + root.findall("profiles/profile/dependencies/dependency"):
        da = _resolve(dep.findtext("artifactId"))
        dg = _resolve(dep.findtext("groupId"))
        if da:
            deps.append(f"{dg}:{da}" if dg else da)
    return {"name": name, "version": version, "deps": deps}


_PARSERS = {
    "apm": _parse_apm,
    "python": _parse_pyproject,
    "cargo": _parse_cargo,
    "go": _parse_gomod,
    "maven": _parse_pom,
}
