"""Experiential god-node weighting from a session memory layer (opt-in).

GRAPHIFY_SESSION_WEIGHTS gates the feature: unset means no network call and
pure structural ranking. When enabled, per-file observation history from the
memory layer annotates god nodes and re-ranks them by
degree * (1 + ln(1 + observations)); an unreachable server degrades to the
structural ranking without failing the build.
"""
import io
import json
import subprocess
import urllib.error

import pytest

from graphify.session_weights import (
    agentmemory_project,
    apply_experiential_weights,
    fetch_file_activity,
    resolve_secret,
    session_weights_base_url,
)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch, _sandbox_home):
    for name in (
        "AGENTMEMORY_SECRET",
        "AGENTMEMORY_CREDENTIAL_MODE",
        "AGENTMEMORY_DATA_DIR",
        "AGENTMEMORY_ENV_FILE",
        "AGENTMEMORY_PROJECT_NAME",
    ):
        monkeypatch.delenv(name, raising=False)
    return _sandbox_home


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("GRAPHIFY_SESSION_WEIGHTS", raising=False)
    assert session_weights_base_url() is None


def test_off_values_disable(monkeypatch):
    for off in ["0", "false", "off", "OFF", ""]:
        monkeypatch.setenv("GRAPHIFY_SESSION_WEIGHTS", off)
        assert session_weights_base_url() is None


def test_enabled_with_default_url(monkeypatch):
    monkeypatch.setenv("GRAPHIFY_SESSION_WEIGHTS", "1")
    assert session_weights_base_url() == "http://localhost:3111"


def test_enabled_with_explicit_url(monkeypatch):
    monkeypatch.setenv("GRAPHIFY_SESSION_WEIGHTS", "http://memory:4000/")
    assert session_weights_base_url() == "http://memory:4000"


def test_invalid_url_disables_with_note(monkeypatch, capsys):
    for bad in ["ftp://memory:4000", "http://user:pw@memory:4000", "memory:4000", "http://m?x=1"]:
        monkeypatch.setenv("GRAPHIFY_SESSION_WEIGHTS", bad)
        assert session_weights_base_url() is None, bad
    assert "GRAPHIFY_SESSION_WEIGHTS must be" in capsys.readouterr().err


def test_env_secret_sent_over_https_and_loopback(monkeypatch):
    monkeypatch.setenv("AGENTMEMORY_SECRET", "s3")
    assert resolve_secret("https://memory.example.com") == "s3"
    assert resolve_secret("http://localhost:3111") == "s3"
    assert resolve_secret("http://127.0.0.1:3111") == "s3"
    assert resolve_secret("http://[::1]:3111") == "s3"


def test_env_secret_refused_over_plain_http_to_remote(monkeypatch):
    monkeypatch.setenv("AGENTMEMORY_SECRET", "s3")
    assert resolve_secret("http://memory.lan:3111") is None


def test_unexpanded_placeholder_is_not_a_secret(monkeypatch):
    monkeypatch.setenv("AGENTMEMORY_SECRET", "${AGENTMEMORY_SECRET}")
    assert resolve_secret("http://memory.lan:3111") == ""


def test_loopback_reads_local_secret_file(_isolated_env):
    secret_dir = _isolated_env / ".agentmemory"
    secret_dir.mkdir()
    (secret_dir / "secret").write_text("local-secret\n")
    assert resolve_secret("http://localhost:3111") == "local-secret"
    assert resolve_secret("https://memory.example.com") == ""


def test_env_file_secret_wins_over_secret_file(_isolated_env):
    secret_dir = _isolated_env / ".agentmemory"
    secret_dir.mkdir()
    (secret_dir / "secret").write_text("file-secret\n")
    (secret_dir / ".env").write_text("# config\nexport AGENTMEMORY_SECRET=\"env-secret\"\n")
    assert resolve_secret("http://localhost:3111") == "env-secret"


def test_explicit_credential_mode_skips_local_lookup(monkeypatch, _isolated_env):
    secret_dir = _isolated_env / ".agentmemory"
    secret_dir.mkdir()
    (secret_dir / "secret").write_text("local-secret\n")
    monkeypatch.setenv("AGENTMEMORY_CREDENTIAL_MODE", "explicit")
    assert resolve_secret("http://localhost:3111") == ""


def test_project_name_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTMEMORY_PROJECT_NAME", "billing")
    assert agentmemory_project(tmp_path) == "billing"


def test_project_name_is_repository_root_folder(tmp_path):
    repo = tmp_path / "shop"
    (repo / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    assert agentmemory_project(repo / "src") == "shop"


def test_project_name_falls_back_to_folder(tmp_path):
    plain = tmp_path / "notes"
    plain.mkdir()
    assert agentmemory_project(plain) == "notes"


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _capture(monkeypatch, body):
    captured = {}

    def fake_urlopen(req, timeout):
        captured["url"] = req.full_url
        captured["payload"] = json.loads(req.data.decode("utf-8"))
        captured["auth"] = req.get_header("Authorization")
        return _FakeResponse(json.dumps(body).encode("utf-8"))

    monkeypatch.setattr("graphify.session_weights._open", fake_urlopen)
    return captured


def test_fetch_parses_agentmemory_context_response(monkeypatch):
    context = "\n".join([
        "<agentmemory-file-context>",
        "## src/auth.ts",
        "- [bugfix] Token refresh race: fixed by locking the refresh",
        "- [decision] Keep JWT: sessions stay stateless",
        "## src/other.ts",
        "- [note] Not requested: ignored",
        "</agentmemory-file-context>",
    ])
    captured = _capture(monkeypatch, {"context": context})
    activity = fetch_file_activity(["src/auth.ts", "src/db.ts"], "http://localhost:3111", project="shop")

    assert captured["url"] == "http://localhost:3111/agentmemory/file-context"
    assert captured["payload"] == {"files": ["src/auth.ts", "src/db.ts"], "project": "shop"}
    assert activity == {"src/auth.ts": {"observations": 2}}


def test_fetch_empty_context_means_no_activity(monkeypatch):
    _capture(monkeypatch, {"context": ""})
    assert fetch_file_activity(["a.py"], "http://localhost:3111") == {}


def test_fetch_parses_structured_files_response(monkeypatch):
    body = {
        "files": [
            {"file": "src/auth.ts", "observations": [{"sessionId": "s1"}, {"sessionId": "s1"}, {"sessionId": "s2"}]},
            {"file": "src/db.ts", "observations": []},
        ]
    }
    _capture(monkeypatch, body)
    activity = fetch_file_activity(["src/auth.ts", "src/db.ts"], "http://localhost:3111")
    assert activity == {"src/auth.ts": {"observations": 3, "sessions": 2}}


def test_fetch_sends_local_secret_to_loopback(monkeypatch, _isolated_env):
    secret_dir = _isolated_env / ".agentmemory"
    secret_dir.mkdir()
    (secret_dir / "secret").write_text("local-secret\n")
    captured = _capture(monkeypatch, {"context": ""})
    fetch_file_activity(["a.py"], "http://localhost:3111")
    assert captured["auth"] == "Bearer local-secret"


def test_fetch_refuses_secret_over_plain_http_without_request(monkeypatch, capsys):
    monkeypatch.setenv("AGENTMEMORY_SECRET", "s3")

    def fake_urlopen(req, timeout):  # pragma: no cover - must not run
        raise AssertionError("secret sent over plain HTTP")

    monkeypatch.setattr("graphify.session_weights._open", fake_urlopen)
    assert fetch_file_activity(["a.py"], "http://memory.lan:3111") == {}
    assert "refusing to send AGENTMEMORY_SECRET" in capsys.readouterr().err


def test_fetch_degrades_to_empty_on_connection_error(monkeypatch, capsys):
    def fake_urlopen(req, timeout):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr("graphify.session_weights._open", fake_urlopen)
    assert fetch_file_activity(["a.py"], "http://localhost:3111") == {}
    assert "session weights unavailable" in capsys.readouterr().err


def test_fetch_degrades_to_empty_on_malformed_body(monkeypatch):
    def fake_urlopen(req, timeout):
        return _FakeResponse(b"not json")

    monkeypatch.setattr("graphify.session_weights._open", fake_urlopen)
    assert fetch_file_activity(["a.py"], "http://localhost:3111") == {}


def test_fetch_no_files_makes_no_request(monkeypatch):
    def fake_urlopen(req, timeout):  # pragma: no cover - must not run
        raise AssertionError("network call with no files")

    monkeypatch.setattr("graphify.session_weights._open", fake_urlopen)
    assert fetch_file_activity([], "http://localhost:3111") == {}


def _gods():
    return [
        {"id": "n1", "label": "Router", "degree": 20},
        {"id": "n2", "label": "AuthService", "degree": 18},
        {"id": "n3", "label": "Logger", "degree": 17},
    ]


def test_no_activity_keeps_structural_order():
    gods = _gods()
    assert apply_experiential_weights(gods, {"n1": "a.py"}, {}) is gods


def test_worked_on_node_outranks_same_tier_structural_hub():
    node_files = {"n1": "router.py", "n2": "auth.py", "n3": "logger.py"}
    activity = {"auth.py": {"observations": 12, "sessions": 3}}
    ranked = apply_experiential_weights(_gods(), node_files, activity)
    assert ranked[0]["label"] == "AuthService"
    assert ranked[0]["observations"] == 12
    assert ranked[0]["sessions"] == 3
    assert [n["label"] for n in ranked[1:]] == ["Router", "Logger"]


def test_activity_without_sessions_annotates_observations_only():
    node_files = {"n2": "auth.py"}
    ranked = apply_experiential_weights(_gods(), node_files, {"auth.py": {"observations": 4}})
    assert ranked[0]["label"] == "AuthService"
    assert ranked[0]["observations"] == 4
    assert "sessions" not in ranked[0]


def test_input_list_is_not_mutated():
    gods = _gods()
    node_files = {"n2": "auth.py"}
    activity = {"auth.py": {"observations": 5, "sessions": 2}}
    apply_experiential_weights(gods, node_files, activity)
    assert "observations" not in gods[1]


def test_redirects_are_not_followed(monkeypatch):
    import http.server
    import threading

    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(307)
            self.send_header("Location", "/stolen")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("AGENTMEMORY_SECRET", "s3")
        base = f"http://127.0.0.1:{server.server_address[1]}"
        assert fetch_file_activity(["a.py"], base) == {}
    finally:
        server.shutdown()
        server.server_close()
    assert seen == [("/agentmemory/file-context", "Bearer s3")]
