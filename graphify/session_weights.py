"""Optional experiential weighting for god nodes from a session memory layer.

Structural degree measures what the code is wired to; it says nothing about
what the developer actually works on. When a session memory layer
(agentmemory) is running, its per-file observation history annotates and
re-ranks god nodes so the report surfaces the abstractions that are both
connected and actively worked on.

Strictly opt-in: graphify makes no network calls unless
GRAPHIFY_SESSION_WEIGHTS is set, to "1" for the default agentmemory address
(http://localhost:3111) or to a full base URL. Credentials follow
agentmemory's own client rules: AGENTMEMORY_SECRET from the environment is
sent only over HTTPS or to a loopback address, and a loopback server's local
secret is read from ~/.agentmemory when the variable is unset. Any failure
falls back to structural ranking with one stderr note and never changes exit
codes or output structure.
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_DEFAULT_BASE_URL = "http://localhost:3111"
_TIMEOUT_SECONDS = 2.0
_MAX_FILES = 200
_CONTEXT_FILE_RE = re.compile(r"^## (.+)$")
_CONTEXT_OBSERVATION_RE = re.compile(r"^- \[[^\]]*\] ")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open(req: urllib.request.Request, timeout: float):
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
        _NoRedirect(),
    ):
        opener.add_handler(handler)
    return opener.open(req, timeout=timeout)


def session_weights_base_url() -> str | None:
    """Return the memory-layer base URL, or None when the feature is off or invalid."""
    raw = os.environ.get("GRAPHIFY_SESSION_WEIGHTS", "").strip()
    if not raw or raw.lower() in {"0", "false", "off"}:
        return None
    if raw.lower() in {"1", "true", "on"}:
        return _DEFAULT_BASE_URL
    parsed = urllib.parse.urlsplit(raw)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        print(
            "graphify: GRAPHIFY_SESSION_WEIGHTS must be 1 or an http(s) base URL without "
            "credentials, query or fragment; using structural ranking",
            file=sys.stderr,
        )
        return None
    return raw.rstrip("/")


def _usable(value: str | None) -> str:
    trimmed = (value or "").strip()
    if not trimmed or (trimmed.startswith("${") and trimmed.endswith("}")):
        return ""
    return trimmed


def _is_loopback(base_url: str) -> bool:
    host = (urllib.parse.urlsplit(base_url).hostname or "").lower()
    return host in {"localhost", "::1"} or re.fullmatch(r"127(?:\.\d{1,3}){3}", host) is not None


def _env_file_secret() -> str:
    path = Path(os.environ.get("AGENTMEMORY_ENV_FILE") or Path.home() / ".agentmemory" / ".env")
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    found = ""
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        if key.removeprefix("export ").strip() != "AGENTMEMORY_SECRET":
            continue
        value = value.strip()
        closing = value.find(value[0], 1) if value[:1] in {'"', "'"} else -1
        if closing != -1:
            value = value[1:closing]
        elif " #" in value:
            value = value[: value.index(" #")].strip()
        found = value
    return _usable(found)


def _stored_secret() -> str:
    candidates = [Path.home() / ".agentmemory" / "secret"]
    data_dir = os.environ.get("AGENTMEMORY_DATA_DIR")
    if data_dir:
        candidates.append(Path(data_dir) / "secret")
    for path in candidates:
        try:
            secret = _usable(path.read_text(encoding="utf-8"))
        except OSError:
            continue
        if secret:
            return secret
    return ""


def resolve_secret(base_url: str) -> str | None:
    """The bearer secret for base_url, "" for none, or None when sending it would be unsafe."""
    explicit = _usable(os.environ.get("AGENTMEMORY_SECRET"))
    if explicit:
        if urllib.parse.urlsplit(base_url).scheme == "https" or _is_loopback(base_url):
            return explicit
        return None
    if os.environ.get("AGENTMEMORY_CREDENTIAL_MODE") == "explicit" or not _is_loopback(base_url):
        return ""
    return _env_file_secret() or _stored_secret()


def agentmemory_project(root: Path) -> str:
    """The project name agentmemory's hooks record for sessions in root."""
    explicit = os.environ.get("AGENTMEMORY_PROJECT_NAME", "").strip()
    if explicit:
        return explicit
    directory = Path(root).resolve()
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--show-toplevel", "--git-dir", "--git-common-dir"],
            cwd=directory,
            capture_output=True,
            text=True,
            timeout=2,
            check=True,
        ).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return directory.name
    if not out or not out[0]:
        return directory.name
    top = Path(out[0])
    if len(out) >= 3:
        git_dir = (directory / out[1]).resolve()
        common = (directory / out[2]).resolve()
        if git_dir != common and common.name == ".git":
            return common.parent.name
    return top.name


def _activity_from_files(entries: list) -> dict[str, dict]:
    activity: dict[str, dict] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        file = entry.get("file")
        observations = entry.get("observations")
        if not isinstance(file, str) or not isinstance(observations, list) or not observations:
            continue
        sessions = {o.get("sessionId") for o in observations if isinstance(o, dict) and o.get("sessionId")}
        stats = {"observations": len(observations)}
        if sessions:
            stats["sessions"] = len(sessions)
        activity[file] = stats
    return activity


def _activity_from_context(context: str, requested: set[str]) -> dict[str, dict]:
    activity: dict[str, dict] = {}
    current: str | None = None
    for line in context.splitlines():
        heading = _CONTEXT_FILE_RE.match(line)
        if heading:
            name = heading.group(1).strip()
            current = name if name in requested else None
            continue
        if current and _CONTEXT_OBSERVATION_RE.match(line):
            activity.setdefault(current, {"observations": 0})["observations"] += 1
    return activity


def fetch_file_activity(
    files: list[str],
    base_url: str,
    project: str | None = None,
    timeout: float = _TIMEOUT_SECONDS,
) -> dict[str, dict]:
    """Query the memory layer for per-file session history.

    Returns {file: {"observations": int, "sessions": int?}} for files with
    recorded activity; "sessions" is present only when the server reports
    session ids. Empty dict on any failure, which the caller treats as
    "feature off".
    """
    if not files:
        return {}
    secret = resolve_secret(base_url)
    if secret is None:
        print(
            "graphify: refusing to send AGENTMEMORY_SECRET over plain HTTP to a non-loopback "
            "address; use an https:// URL. Using structural ranking",
            file=sys.stderr,
        )
        return {}
    requested = files[:_MAX_FILES]
    body: dict = {"files": requested}
    if project:
        body["project"] = project
    req = urllib.request.Request(
        f"{base_url}/agentmemory/file-context",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    if secret:
        req.add_header("Authorization", f"Bearer {secret}")
    try:
        with _open(req, timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        print(f"graphify: session weights unavailable ({exc}); using structural ranking", file=sys.stderr)
        return {}
    if not isinstance(payload, dict):
        return {}
    if isinstance(payload.get("files"), list):
        return _activity_from_files(payload["files"])
    if isinstance(payload.get("context"), str):
        return _activity_from_context(payload["context"], set(requested))
    return {}


def apply_experiential_weights(
    god_node_list: list[dict],
    node_files: dict[str, str],
    activity: dict[str, dict],
) -> list[dict]:
    """Annotate god nodes with session activity and re-rank.

    Ranking key is degree * (1 + ln(1 + observations)) so structural weight
    still dominates, but a node the developer keeps coming back to outranks a
    same-degree node nobody has touched. Deterministic given the inputs;
    nodes without activity keep their structural order (stable sort).
    """
    if not activity:
        return god_node_list

    annotated: list[dict] = []
    for node in god_node_list:
        entry = dict(node)
        file = node_files.get(str(node.get("id", "")))
        stats = activity.get(file) if file else None
        if stats:
            entry["observations"] = stats["observations"]
            if "sessions" in stats:
                entry["sessions"] = stats["sessions"]
        annotated.append(entry)

    def rank(entry: dict) -> float:
        degree = float(entry.get("degree", 0))
        observations = float(entry.get("observations", 0))
        return degree * (1.0 + math.log1p(observations))

    annotated.sort(key=rank, reverse=True)
    return annotated


def weight_god_nodes(G, gods: list[dict], root: Path) -> list[dict]:
    """Apply experiential weighting to a god-node list when GRAPHIFY_SESSION_WEIGHTS is set."""
    base_url = session_weights_base_url()
    if not base_url or not gods:
        return gods
    node_files = {
        str(n["id"]): G.nodes[n["id"]].get("source_file", "")
        for n in gods
        if n.get("id") in G.nodes
    }
    activity = fetch_file_activity(
        sorted({f for f in node_files.values() if f}),
        base_url,
        project=agentmemory_project(root),
    )
    return apply_experiential_weights(gods, node_files, activity)
