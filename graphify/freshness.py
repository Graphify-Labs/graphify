"""Git-backed code drift detection for built graphs."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from graphify.paths import GRAPHIFY_OUT, write_json_atomic

FRESHNESS_FILENAME = ".graphify_freshness.json"
_DEFAULT_GIT_TIMEOUT_SECONDS = 15


def _freshness_sidecar_path(graph_path: Path) -> Path:
    """Return the sidecar path for ``graph_path`` (scoped per graph filename)."""
    gp = graph_path.resolve()
    if gp.name == "graph.json":
        return gp.parent / FRESHNESS_FILENAME
    return gp.parent / f".graphify_freshness.{gp.stem}.json"


def _git_timeout_seconds() -> float:
    raw = os.environ.get("GRAPHIFY_GIT_TIMEOUT", "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return float(_DEFAULT_GIT_TIMEOUT_SECONDS)


def _run_git(args: list[str], cwd: Path) -> tuple[int | None, bytes, bytes]:
    """Run a git command safely without shell interpolation, returning ``(rc, stdout, stderr)``.

    ``rc`` is ``None`` when git cannot be executed or times out.
    """
    try:
        env = dict(os.environ)
        env["LC_ALL"] = "C"
        env["LANG"] = "C"
        res = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            timeout=_git_timeout_seconds(),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None, b"", b""
    return res.returncode, res.stdout, res.stderr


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
    configured_out = Path(GRAPHIFY_OUT)
    if (
        out_dir.name == "graphify-out"
        or (not configured_out.is_absolute() and out_dir.name == configured_out.name)
    ) and out_dir.parent.exists():
        return out_dir.parent.resolve()
    return out_dir if out_dir.exists() else None


def _exclude_pathspecs(
    git_root: Path,
    graph_out_dir: Path | None,
    graph_filename: str | None = None,
) -> list[str]:
    """Build git pathspecs excluding graphify-out (and root-level graph/freshness files)."""
    excludes = {":(exclude)graphify-out"}
    if graph_out_dir is not None:
        try:
            rel = graph_out_dir.resolve().relative_to(git_root.resolve()).as_posix()
            if rel == ".":
                excludes.add(f":(top,exclude){FRESHNESS_FILENAME}")
                excludes.add(":(top,exclude).graphify_freshness.*.json")
                if graph_filename:
                    excludes.add(f":(top,exclude){graph_filename}")
            elif rel:
                excludes.add(f":(exclude){rel}")
        except ValueError:
            pass
    return sorted(excludes)


def _hash_untracked_files(git_root: Path, raw_paths: list[bytes]) -> str:
    """Stream-hash untracked file names and contents (constant 64 KiB memory)."""
    digest = hashlib.sha256()
    for raw_path in sorted(raw_paths):
        digest.update(raw_path)
        digest.update(b"\0")
        file_path = git_root / os.fsdecode(raw_path)
        try:
            st = os.stat(file_path)
            digest.update(f"{st.st_size}:".encode("ascii"))
            if os.path.isfile(file_path):
                with open(file_path, "rb") as fh:
                    while chunk := fh.read(65536):
                        digest.update(chunk)
        except OSError:
            digest.update(b"<missing>")
        digest.update(b"\0")
    return digest.hexdigest()


def _compute_git_freshness_state(
    repo_root: Path,
    *,
    graph_out_dir: Path | None = None,
    graph_filename: str | None = None,
    include_ignored: bool = False,
) -> tuple[str, dict[str, str] | None, str | None]:
    """Compute git freshness state: ``(status, key, error_reason)``.

    ``status`` is one of ``"ok"``, ``"not_git"``, or ``"unavailable"``.
    """
    rc, top_bytes, top_err = _run_git(["rev-parse", "--show-toplevel"], cwd=repo_root)
    if rc is None:
        return "unavailable", None, "git command failed or timed out"
    if rc != 0:
        err_text = top_err.decode("utf-8", errors="replace").strip()
        if "not a git repository" in err_text.lower():
            return "not_git", None, None
        return "unavailable", None, err_text or f"git rev-parse exited {rc}"
    git_root = Path(os.fsdecode(top_bytes).strip()).resolve()
    if not git_root.exists():
        return "not_git", None, None

    head_rc, head_bytes, _ = _run_git(["rev-parse", "--verify", "HEAD"], cwd=git_root)
    if head_rc is None:
        return "unavailable", None, "git rev-parse HEAD timed out or failed"
    head = head_bytes.decode("utf-8", errors="replace").strip() if head_rc == 0 else ""

    excludes = _exclude_pathspecs(git_root, graph_out_dir, graph_filename=graph_filename)
    if head:
        diff_rc, diff_bytes, _ = _run_git(["diff", "HEAD", "--", ".", *excludes], cwd=git_root)
        if diff_rc != 0:
            return "unavailable", None, "git diff HEAD timed out or failed"
        diff_hash = hashlib.sha256(diff_bytes).hexdigest()
    else:
        # Unborn HEAD (fresh `git init` with no commits yet): hash both staged and unstaged diffs.
        cached_rc, cached_bytes, _ = _run_git(["diff", "--cached", "--", ".", *excludes], cwd=git_root)
        work_rc, work_bytes, _ = _run_git(["diff", "--", ".", *excludes], cwd=git_root)
        if cached_rc != 0 or work_rc != 0:
            return "unavailable", None, "git diff timed out or failed"
        diff_hash = hashlib.sha256(cached_bytes + b"\0" + work_bytes).hexdigest()

    ls_args = ["ls-files", "--others"]
    if not include_ignored:
        ls_args.append("--exclude-standard")
    ls_args.extend(["-z", "--", ".", *excludes])
    ut_rc, untracked_bytes, _ = _run_git(ls_args, cwd=git_root)
    if ut_rc != 0:
        return "unavailable", None, "git ls-files timed out or failed"
    untracked_raw = [p for p in untracked_bytes.split(b"\0") if p]
    untracked_hash = _hash_untracked_files(git_root, untracked_raw)

    return (
        "ok",
        {
            "git_root": str(git_root),
            "head": head,
            "diff_hash": diff_hash,
            "untracked_hash": untracked_hash,
            "include_ignored": "1" if include_ignored else "0",
        },
        None,
    )


def compute_git_freshness_key(
    repo_root: Path,
    *,
    graph_out_dir: Path | None = None,
    graph_filename: str | None = None,
    include_ignored: bool = False,
) -> dict[str, str] | None:
    """Compute the current git freshness key for ``repo_root``, or None if not git/unavailable."""
    status, key, _ = _compute_git_freshness_state(
        repo_root,
        graph_out_dir=graph_out_dir,
        graph_filename=graph_filename,
        include_ignored=include_ignored,
    )
    return key if status == "ok" else None


def _write_unavailable_sidecar(gp: Path, root: Path | None, reason: str) -> None:
    payload: dict[str, str] = {"status": "unavailable", "reason": reason}
    if root is not None:
        payload["repo_root"] = str(root)
    write_json_atomic(_freshness_sidecar_path(gp), payload, ensure_ascii=False)


def write_freshness_key(
    graph_path: Path,
    repo_root: Path | None = None,
    *,
    freshness_key: dict[str, str] | None = None,
    require_pre_key: bool = False,
    include_ignored: bool = False,
) -> None:
    """Persist the git freshness key alongside ``graph_path`` when inside a git repo."""
    gp = graph_path.resolve()
    root = _resolve_repo_root(gp, repo_root=repo_root)
    if root is None:
        return

    if require_pre_key and freshness_key is None:
        status, _, _ = _compute_git_freshness_state(
            root,
            graph_out_dir=gp.parent,
            graph_filename=gp.name,
            include_ignored=include_ignored,
        )
        if status != "not_git":
            _write_unavailable_sidecar(gp, root, "pre-build git freshness check unavailable")
        else:
            _freshness_sidecar_path(gp).unlink(missing_ok=True)
        return

    if freshness_key is not None:
        status, current, _ = _compute_git_freshness_state(
            root,
            graph_out_dir=gp.parent,
            graph_filename=gp.name,
            include_ignored=include_ignored,
        )
        # If files changed mid-build (pre-build != post-build), mark sidecar unavailable.
        if status == "not_git":
            _freshness_sidecar_path(gp).unlink(missing_ok=True)
            return
        if status != "ok" or current is None or current != freshness_key:
            _write_unavailable_sidecar(gp, root, "code changed or git unavailable during build")
            return
        key = dict(current)
    else:
        status, computed, _ = _compute_git_freshness_state(
            root,
            graph_out_dir=gp.parent,
            graph_filename=gp.name,
            include_ignored=include_ignored,
        )
        if status == "not_git":
            _freshness_sidecar_path(gp).unlink(missing_ok=True)
            return
        if status != "ok" or computed is None:
            _write_unavailable_sidecar(gp, root, "git freshness check unavailable during build")
            return
        key = computed
    key["repo_root"] = str(root)
    write_json_atomic(_freshness_sidecar_path(gp), key, ensure_ascii=False)


def persist_freshness_key(
    graph_path: Path,
    repo_root: Path | None = None,
    *,
    freshness_key: dict[str, str] | None = None,
    require_pre_key: bool = False,
    include_ignored: bool = False,
) -> None:
    """Write the freshness key or mark/remove the sidecar on failure."""
    gp = graph_path.resolve()
    try:
        write_freshness_key(
            gp,
            repo_root=repo_root,
            freshness_key=freshness_key,
            require_pre_key=require_pre_key,
            include_ignored=include_ignored,
        )
    except Exception as exc:
        try:
            _freshness_sidecar_path(gp).unlink(missing_ok=True)
        except OSError:
            pass
        print(
            f"warning: failed to write freshness key for {graph_path}: {exc}",
            file=sys.stderr,
        )


def _check_code_drift_detailed(graph_path: Path) -> tuple[str, str | None, Path | None]:
    """Return ``(status, reason, resolved_root)`` for ``graph_path``.

    ``status`` is one of ``"clean"``, ``"drifted"``, or ``"unavailable"``.
    """
    gp = graph_path.resolve()
    key_path = _freshness_sidecar_path(gp)
    if not key_path.is_file():
        root = _resolve_repo_root(gp)
        if root is not None and root.exists():
            rc, _, top_err = _run_git(["rev-parse", "--show-toplevel"], cwd=root)
            if rc == 0:
                return "unavailable", "no freshness sidecar found", root
            if rc is None or "not a git repository" not in top_err.decode("utf-8", errors="replace").lower():
                return "unavailable", "no freshness sidecar found", root
        return "clean", None, root
    try:
        stored = json.loads(key_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return "unavailable", "corrupt or unreadable freshness sidecar", _resolve_repo_root(gp)
    if not isinstance(stored, dict):
        return "unavailable", "invalid freshness sidecar", _resolve_repo_root(gp)
    if stored.get("status") == "unavailable":
        raw_root = stored.get("repo_root")
        root = Path(raw_root) if isinstance(raw_root, str) and raw_root else _resolve_repo_root(gp)
        return "unavailable", str(stored.get("reason") or "freshness unavailable"), root

    raw_root = stored.get("repo_root") or stored.get("git_root")
    root = Path(raw_root) if isinstance(raw_root, str) and raw_root else None
    if root is None or not root.exists():
        root = _resolve_repo_root(gp)
    if root is None or not root.exists():
        return "unavailable", "repository root not found", None

    include_ignored = stored.get("include_ignored") == "1"
    status, current, err_reason = _compute_git_freshness_state(
        root,
        graph_out_dir=gp.parent,
        graph_filename=gp.name,
        include_ignored=include_ignored,
    )
    if status == "not_git":
        return "unavailable", "git repository metadata removed", root
    if status == "unavailable" or current is None:
        return "unavailable", err_reason or "git freshness check unavailable", root

    reasons: list[str] = []
    if current["head"] != stored.get("head", ""):
        reasons.append("HEAD changed")
    if current["diff_hash"] != stored.get("diff_hash", ""):
        reasons.append("uncommitted edits")
    if current["untracked_hash"] != stored.get("untracked_hash", ""):
        reasons.append("untracked files changed")
    if not reasons:
        return "clean", None, root
    return "drifted", ", ".join(reasons), root


def check_code_drift(graph_path: Path) -> tuple[bool, str | None]:
    """Return ``(drifted, reason)`` comparing stored freshness key against current git state."""
    status, reason, _ = _check_code_drift_detailed(graph_path)
    return (status == "drifted"), (reason if status == "drifted" else None)


def _expected_rebuild_graph_path(rebuild_root: Path) -> Path:
    configured = Path(GRAPHIFY_OUT)
    out_dir = configured if configured.is_absolute() else (rebuild_root / configured)
    return (out_dir / "graph.json").resolve()


def handle_read_freshness(graph_path: Path, *, refresh: bool = False) -> None:
    """Warn on stderr or run an incremental code-only rebuild when code has drifted."""
    status, reason, root = _check_code_drift_detailed(graph_path)
    if status == "clean":
        return
    if status == "unavailable":
        print(
            f"warning: unable to verify code drift ({reason}); "
            "run `graphify update .` or pass --refresh if code changed",
            file=sys.stderr,
        )
        return
    if refresh:
        rebuild_root = root if root is not None else _resolve_repo_root(graph_path)
        if rebuild_root is not None:
            expected_gp = _expected_rebuild_graph_path(rebuild_root)
            if expected_gp != graph_path.resolve():
                print(
                    f"warning: --refresh only updates {expected_gp}, not {graph_path.resolve()}; "
                    "existing graph may be stale",
                    file=sys.stderr,
                )
                return
            from graphify.watch import _rebuild_code

            ok = _rebuild_code(
                rebuild_root,
                incremental=True,
                force=False,
                no_cluster=False,
                block_on_lock=True,
            )
            if not ok:
                print(
                    "warning: --refresh failed; using existing graph (may be stale)",
                    file=sys.stderr,
                )
            return
    print(
        f"warning: code has drifted since last graph build ({reason}); "
        "run `graphify update .` or pass --refresh",
        file=sys.stderr,
    )
