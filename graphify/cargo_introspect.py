"""Cargo manifest introspection for workspace-internal crate dependencies."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any


_CONFIDENCE_EXTRACTED = "EXTRACTED"
_MAX_DISCOVERY_DEPTH = 2


def _load_toml(path: Path) -> dict[str, Any]:
    try:
        import tomllib  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        try:
            import tomli as tomllib  # type: ignore[import-not-found,no-redef]
        except ModuleNotFoundError:
            raise ImportError(
                "--cargo on Python 3.10 needs tomli. Install with: pip install tomli"
            ) from None

    with path.open("rb") as manifest:
        return tomllib.load(manifest)


def package_name(manifest: Path) -> str | None:
    """A Cargo.toml's `[package] name` as Rust spells it in a path (`-` -> `_`).

    Returns None when the manifest has no package name, cannot be read, or
    cannot be parsed. Callers that scope a Rust import to a crate treat "no
    name" as "no crate", never as an error, so this stays silent.
    """
    try:
        package = _load_toml(manifest).get("package")
    except (OSError, ValueError):
        return None
    except ImportError:  # Python 3.10 without tomli: recover the one key we need
        try:
            text = manifest.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        match = re.search(r'^\[package\][^\[]*?^name\s*=\s*"([^"]+)"', text, re.M | re.S)
        name = match.group(1) if match else None
    else:
        name = package.get("name") if isinstance(package, dict) else None
    return name.replace("-", "_") if isinstance(name, str) and name else None


def _discover_root_manifest(root: Path) -> Path | None:
    """Find a Cargo.toml under *root* when none sits directly at the root.

    A bounded-depth search rather than an unbounded walk: a Tauri app's
    crate lives in src-tauri/, a polyglot repo's in rust/ or crates/, but
    going arbitrarily deep risks matching a vendored or example manifest
    nested well inside an unrelated dependency (#3678). Reuses the same
    noise-directory pruning the AST scanner already applies (venvs, caches,
    node_modules, build output) so those never get searched into. A
    genuinely ambiguous layout with more than one candidate at the same
    depth is resolved by sorted path order rather than guessed at; the
    caller is free to point --cargo at a subdirectory directly for a repo
    where that is not the right answer.
    """
    from graphify.detect import _is_noise_dir

    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        depth = len(current.relative_to(root).parts)
        if depth > 0 and "Cargo.toml" in filenames:
            found.append(current / "Cargo.toml")
        if depth >= _MAX_DISCOVERY_DEPTH:
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in dirnames if not _is_noise_dir(d, current)]
    if not found:
        return None
    return sorted(found)[0]


def _member_manifest_paths(root: Path, root_data: dict[str, Any]) -> list[Path]:
    root_resolved = root.resolve()
    paths: list[Path] = []
    if isinstance(root_data.get("package"), dict):
        paths.append(root_resolved / "Cargo.toml")

    workspace = root_data.get("workspace")
    members = workspace.get("members", []) if isinstance(workspace, dict) else []
    if not isinstance(members, list):
        return paths

    for pattern in members:
        if not isinstance(pattern, str) or not pattern.strip():
            continue
        if Path(pattern).is_absolute():
            continue
        try:
            matches = sorted(root_resolved.glob(pattern))
        except (ValueError, NotImplementedError, OSError):
            continue
        for member in matches:
            manifest = (member / "Cargo.toml").resolve()
            if not manifest.is_relative_to(root_resolved):
                continue
            if manifest.is_file() and manifest not in paths:
                paths.append(manifest)
    return paths


def introspect_cargo(root: str | Path) -> dict[str, Any]:
    """Return crate nodes and internal dependency edges from Cargo manifests."""
    root_path = Path(root).resolve()
    root_manifest = root_path / "Cargo.toml"
    if not root_manifest.is_file():
        discovered = _discover_root_manifest(root_path)
        if discovered is not None:
            root_manifest = discovered
    root_data = _load_toml(root_manifest)
    workspace = root_data.get("workspace")
    workspace_dependencies = workspace.get("dependencies", {}) if isinstance(workspace, dict) else {}
    if not isinstance(workspace_dependencies, dict):
        workspace_dependencies = {}

    # Workspace members are resolved relative to the manifest's OWN
    # directory, not necessarily root_path (#3678: the manifest can live in
    # a discovered subdirectory, e.g. src-tauri/).
    manifests = _member_manifest_paths(root_manifest.parent, root_data)
    crates: dict[str, tuple[str, Path, dict[str, Any]]] = {}

    for manifest in manifests:
        data = root_data if manifest == root_manifest else _load_toml(manifest)
        package = data.get("package")
        if not isinstance(package, dict):
            continue
        name = package.get("name")
        if isinstance(name, str) and name:
            crates[name] = (f"crate:{name}", manifest, data)

    nodes = [
        {
            "id": crate_id,
            "label": name,
            "source_file": manifest.relative_to(root_path).as_posix(),
            "source_location": "L1",
        }
        for name, (crate_id, manifest, _data) in sorted(crates.items())
    ]

    edges: list[dict[str, Any]] = []
    for source_name, (source_id, manifest, data) in sorted(crates.items()):
        dependencies = data.get("dependencies", {})
        if not isinstance(dependencies, dict):
            continue
        source_file = manifest.relative_to(root_path).as_posix()
        for dep_key, spec in sorted(dependencies.items()):
            inherited = isinstance(spec, dict) and "workspace" in spec
            if inherited:
                if spec["workspace"] is not True:
                    continue
                spec = workspace_dependencies.get(dep_key)
                if not isinstance(spec, dict) or not isinstance(spec.get("path"), str):
                    continue
            # Cargo lets a dep table entry rename the crate via `package = "..."`:
            #   db = { path = "../storage", package = "internal-storage" }
            # The key `db` is the name used in `use db::…;`; the actual crate
            # published under `[package].name = "internal-storage"` is what
            # `crates` is keyed by. Without honoring `package`, every renamed
            # workspace-internal dep silently drops its edge (#1858).
            real_name = dep_key
            if isinstance(spec, dict):
                pkg_override = spec.get("package")
                if isinstance(pkg_override, str) and pkg_override:
                    real_name = pkg_override
            target = crates.get(real_name)
            if target is None:
                continue
            if inherited:
                # Shared paths are relative to the workspace manifest's directory,
                # not the scan root or member. A matching name alone cannot prove a
                # registry/git dep is local.
                inherited_manifest = (root_manifest.parent / spec["path"] / "Cargo.toml").resolve()
                if inherited_manifest != target[1].resolve():
                    continue
            edges.append(
                {
                    "source": source_id,
                    "target": target[0],
                    "relation": "crate_depends_on",
                    "context": "cargo_dependency",
                    "weight": 1.0,
                    "confidence": _CONFIDENCE_EXTRACTED,
                    "source_file": source_file,
                    "source_location": "L1",
                }
            )

    return {"nodes": nodes, "edges": edges}
