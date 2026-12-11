"""Git-backed code drift detection for built graphs."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from graphify.paths import write_json_atomic

FRESHNESS_FILENAME = ".graphify_freshness.json"
_GIT_TIMEOUT_SECONDS = 5


def _run_git(args: list[str], cwd: Path) -> bytes | None:
    """Run a git command safely without shell interpolation, returning stdout bytes or None."""
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    return res.stdout


def _resolve_repo_root(graph_path: Path, repo_root: Path | None = None) -> Path | None:
    """Resolve the analysed repository root for a graph.json path."""
    if repo_root is not None:
        return repo_root.resolve()
    out_dir = graph_path.resolve().parent
    saved_root = out_dir / ".graphify_root"
    if saved_root.is_file():
        try:
            text = saved_root.read_text(encoding="utf-8-sig").strip()
            if text:
                candidate = Path(text)
                if candidate.exists():
                    return candidate.resolve()
        except OSError:
            pass
    # Standard layout is <repo>/graphify-out/graph.json.
    if out_dir.name == "graphify-out" and out_dir.parent.exists():
        return out_dir.parent.resolve()
    return out_dir if out_dir.exists() else None


def _exclude_pathspecs(git_root: Path, graph_out_dir: Path | None) -> list[str]:
    """Build git pathspecs excluding graphify-out (and custom out dir if inside git_root)."""
    excludes = {":(exclude)graphify-out"}
    if graph_out_dir is not None:
        try:
            rel = graph_out_dir.resolve().relative_to(git_root.resolve()).as_posix()
            if rel and rel != ".":
                excludes.add(f":(exclude){rel}")
        except ValueError:
            pass
    return sorted(excludes)


def _hash_untracked_files(git_root: Path, paths: list[str]) -> str:
    """Compute a deterministic SHA-256 digest over untracked file paths and contents."""
    digest = hashlib.sha256()
    for rel_path in sorted(paths):
        digest.update(rel_path.encode("utf-8", errors="replace"))
        digest.update(b"\0")
        file_path = git_root / rel_path
        try:
            if file_path.is_file():
                digest.update(file_path.read_bytes())
        except OSError:
            digest.update(b"<unreadable>")
        digest.update(b"\0")
    return digest.hexdigest()


def compute_git_freshness_key(
    repo_root: Path,
    *,
    graph_out_dir: Path | None = None,
) -> dict[str, str] | None:
    """Compute the current git freshness key for ``repo_root``, or None outside git."""
    top_bytes = _run_git(["rev-parse", "--show-toplevel"], cwd=repo_root)
    if top_bytes is None:
        return None
    git_root = Path(top_bytes.decode("utf-8", errors="replace").strip()).resolve()
    if not git_root.exists():
        return None

    head_bytes = _run_git(["rev-parse", "--verify", "HEAD"], cwd=git_root)
    head = head_bytes.decode("utf-8", errors="replace").strip() if head_bytes is not None else ""

    excludes = _exclude_pathspecs(git_root, graph_out_dir)
    if head:
        diff_bytes = _run_git(["diff", "HEAD", "--", ".", *excludes], cwd=git_root)
        if diff_bytes is None:
            return None
        # Also include staged changes against HEAD (`git diff HEAD` covers both staged & unstaged).
        diff_hash = hashlib.sha256(diff_bytes).hexdigest()
    else:
        # Unborn HEAD (fresh `git init` with no commits yet): hash index diff if any.
        diff_bytes = _run_git(["diff", "--cached", "--", ".", *excludes], cwd=git_root)
        diff_hash = hashlib.sha256(diff_bytes or b"").hexdigest()

    untracked_bytes = _run_git(
        ["ls-files", "--others", "--exclude-standard", "-z", "--", ".", *excludes],
        cwd=git_root,
    )
    if untracked_bytes is None:
        return None
    untracked_paths = [
        p.decode("utf-8", errors="replace")
        for p in untracked_bytes.split(b"\0")
        if p
    ]
    untracked_hash = _hash_untracked_files(git_root, untracked_paths)

    return {
        "git_root": str(git_root),
        "head": head,
        "diff_hash": diff_hash,
        "untracked_hash": untracked_hash,
    }


def write_freshness_key(graph_path: Path, repo_root: Path | None = None) -> None:
    """Persist the git freshness key alongside ``graph_path`` when inside a git repo."""
    gp = graph_path.resolve()
    root = _resolve_repo_root(gp, repo_root=repo_root)
    if root is None:
        return
    key = compute_git_freshness_key(root, graph_out_dir=gp.parent)
    if key is None:
        return
    key["repo_root"] = str(root)
    write_json_atomic(gp.parent / FRESHNESS_FILENAME, key, ensure_ascii=False)


def check_code_drift(graph_path: Path) -> tuple[bool, str | None]:
    """Return ``(drifted, reason)`` comparing stored freshness key against current git state."""
    gp = graph_path.resolve()
    key_path = gp.parent / FRESHNESS_FILENAME
    if not key_path.is_file():
        return False, None
    try:
        stored = json.loads(key_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, None
    if not isinstance(stored, dict):
        return False, None

    raw_root = stored.get("repo_root") or stored.get("git_root")
    root = Path(raw_root) if isinstance(raw_root, str) and raw_root else _resolve_repo_root(gp)
    if root is None or not root.exists():
        return False, None

    current = compute_git_freshness_key(root, graph_out_dir=gp.parent)
    if current is None:
        return False, None

    reasons: list[str] = []
    if current["head"] != stored.get("head", ""):
        reasons.append("HEAD changed")
    if current["diff_hash"] != stored.get("diff_hash", ""):
        reasons.append("uncommitted edits")
    if current["untracked_hash"] != stored.get("untracked_hash", ""):
        reasons.append("untracked files changed")
    if not reasons:
        return False, None
    return True, ", ".join(reasons)


def handle_read_freshness(graph_path: Path, *, refresh: bool = False) -> None:
    """Warn on stderr or run an incremental code-only rebuild when code has drifted."""
    drifted, reason = check_code_drift(graph_path)
    if not drifted:
        return
    if refresh:
        root = _resolve_repo_root(graph_path)
        if root is not None:
            from graphify.watch import _rebuild_code

            _rebuild_code(
                root,
                incremental=True,
                force=False,
                no_cluster=False,
                block_on_lock=True,
            )
            return
    print(
        f"warning: code has drifted since last graph build ({reason}); "
        "run `graphify update .` or pass --refresh",
        file=sys.stderr,
    )
