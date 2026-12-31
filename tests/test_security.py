"""Tests for graphify/security.py - URL validation, safe fetch, path guards, label sanitisation."""
from __future__ import annotations

import json
import socket
import urllib.error
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from graphify.security import (
    check_graph_file_size_cap,
    sanitize_label,
    sanitize_metadata,
    safe_fetch,
    safe_fetch_text,
    validate_graph_path,
    validate_url,
    _MAX_FETCH_BYTES,
    _MAX_GRAPH_FILE_BYTES,
    _MAX_TEXT_BYTES,
    _max_graph_file_bytes,
    _METADATA_MAX_LIST_ITEMS,
    _METADATA_MAX_VALUE_LEN,
    _sanitize_metadata_string,
    _sanitize_metadata_value,
)


# ---------------------------------------------------------------------------
# validate_url
# ---------------------------------------------------------------------------

def test_validate_url_accepts_http():
    assert validate_url("http://example.com/page") == "http://example.com/page"

def test_validate_url_accepts_https():
    assert validate_url("https://arxiv.org/abs/1706.03762") == "https://arxiv.org/abs/1706.03762"

def test_validate_url_rejects_file():
    with pytest.raises(ValueError, match="file"):
        validate_url("file:///etc/passwd")

def test_validate_url_rejects_ftp():
    with pytest.raises(ValueError, match="ftp"):
        validate_url("ftp://files.example.com/data.zip")

def test_validate_url_rejects_data():
    with pytest.raises(ValueError, match="data"):
        validate_url("data:text/html,<script>alert(1)</script>")

def test_validate_url_rejects_empty_scheme():
    with pytest.raises(ValueError):
        validate_url("//no-scheme.example.com")

@pytest.mark.parametrize("url", [
    "http://",
    "https://",
    "http:///etc/passwd",
    "https:///example.com/path",
])
def test_validate_url_rejects_missing_hostname(url):
    with pytest.raises(ValueError, match="without a hostname"):
        validate_url(url)


@pytest.mark.parametrize("url", [
    "http://example.com:abc/path",
    "https://example.com:65536/path",
    "http://example.com:0/path",
])
def test_validate_url_rejects_invalid_port(url):
    with pytest.raises(ValueError, match="port"):
        validate_url(url)


@pytest.mark.parametrize("url", [
    "https://user:secret@example.com/path",
    "https://user@example.com/path",
])
def test_validate_url_rejects_embedded_credentials(url):
    with pytest.raises(ValueError, match="embedded credentials"):
        validate_url(url)


# --- Regression tests for security fixes ------------------------------------

def test_validate_url_redacts_credentials_in_error_message():
    """Credentials in URL must not leak into error message (plaintext leakage)."""
    urls = [
        "https://alice:super_secret_pw@example.com/path",
        "https://alice@example.com/path",
    ]
    for url in urls:
        with pytest.raises(ValueError) as excinfo:
            validate_url(url)
        error_msg = str(excinfo.value)
        assert "alice" not in error_msg, f"username leaked in error: {error_msg}"
        assert "super_secret_pw" not in error_msg, f"password leaked in error: {error_msg}"
        assert "credentials" in error_msg.lower()


def test_validate_url_scheme_error_does_not_leak_credentials():
    """A credential-bearing non-http(s) URL hits the scheme check first; it must
    not echo the raw URL (which would leak the secret)."""
    for url in ("ftp://user:topsecret@host/x", "gopher://alice:pw123@host/x"):
        with pytest.raises(ValueError) as excinfo:
            validate_url(url)
        error_msg = str(excinfo.value)
        assert "topsecret" not in error_msg and "pw123" not in error_msg, (
            f"credential leaked in scheme error: {error_msg}"
        )


def test_validate_url_blocks_trailing_dot_fqdn_bypass():
    """Trailing-dot FQDN (e.g., "metadata.google.internal.") must not bypass _BLOCKED_HOSTS."""
    # These should be blocked immediately without DNS resolution
    # Only hosts in _BLOCKED_HOSTS are blocked: metadata.google.internal, metadata.google.com
    blocked_urls = [
        "http://metadata.google.internal./",
        "http://metadata.google.com./",
    ]
    with patch("socket.getaddrinfo") as mock_getaddrinfo:
        mock_getaddrinfo.side_effect = AssertionError("DNS must not be called for blocked hosts")
        for url in blocked_urls:
            with pytest.raises(ValueError) as excinfo:
                validate_url(url)
            assert "blocked" in str(excinfo.value).lower() or "metadata" in str(excinfo.value).lower()


def test_validate_url_normalizes_trailing_dot_hostname():
    """Hostnames with trailing dots are normalized (e.g., "example.com." -> "example.com")."""
    # This test verifies normalization doesn't break valid URLs
    # Note: actual DNS resolution will fail for non-existent domains,
    # but the normalization should happen before DNS.
    with patch("socket.getaddrinfo") as mock_getaddrinfo:
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))
        ]
        # This should work - trailing dot is stripped before DNS
        result = validate_url("http://example.com./path")
        assert result == "http://example.com./path"
        # Verify the host passed to DNS has NO trailing dot
        mock_getaddrinfo.assert_called_once()
        called_host = mock_getaddrinfo.call_args[0][0]
        assert called_host == "example.com", f"Host passed to DNS has trailing dot: {called_host}"


def test_validate_url_fails_closed_on_unparseable_resolved_ip():
    """_resolve_and_validate must fail closed (raise) on unparseable IP from DNS."""
    from graphify.security import _resolve_and_validate
    with patch("socket.getaddrinfo") as mock_getaddrinfo:
        # Return an unparseable address (e.g., garbage string that ipaddress can't parse)
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("not-an-ip", 80))
        ]
        with pytest.raises(OSError, match="unresolvable IP address"):
            _resolve_and_validate("example.com", 80)


def test_tunnel_host_validated_in_ssrf_guarded_http(monkeypatch):
    """_SSRFGuardedHTTPConnection must validate _tunnel_host before CONNECT tunnel."""
    from graphify.security import _SSRFGuardedHTTPConnection, _resolve_and_validate
    from unittest.mock import MagicMock

    # Mock socket.getaddrinfo to return a blocked IP for the tunnel host
    def mock_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        if host == "metadata.google.internal":
            # Return a blocked IP (127.0.0.1 is loopback, which is blocked)
            return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", port))]
        # For other hosts, return a public IP
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", mock_getaddrinfo)

    # Mock socket.create_connection to avoid actual network calls
    def mock_create_connection(*args, **kwargs):
        mock_sock = MagicMock()
        mock_sock.setsockopt = MagicMock()
        mock_sock.settimeout = MagicMock()
        return mock_sock

    monkeypatch.setattr(socket, "create_connection", mock_create_connection)

    # Mock _resolve_and_validate to track calls
    original_resolve = _resolve_and_validate
    calls = []

    def tracking_resolve(host, port):
        calls.append((host, port))
        return original_resolve(host, port)

    monkeypatch.setattr("graphify.security._resolve_and_validate", tracking_resolve)

    conn = _SSRFGuardedHTTPConnection("example.com", 80)
    conn._tunnel_host = "metadata.google.internal"  # blocked host
    conn._tunnel_port = 80

    # Should raise because tunnel_host is blocked
    with pytest.raises(OSError, match="SSRF blocked"):
        conn.connect()

    # Verify _tunnel_host was validated
    assert any("metadata.google.internal" in str(c[0]) for c in calls), "tunnel_host not validated"


def test_tunnel_host_validated_in_ssrf_guarded_https(monkeypatch):
    """_SSRFGuardedHTTPSConnection must validate _tunnel_host before CONNECT tunnel."""
    from graphify.security import _SSRFGuardedHTTPSConnection, _resolve_and_validate
    def mock_create_connection(*args, **kwargs):
        mock_sock = MagicMock()
        mock_sock.setsockopt = MagicMock()
        mock_sock.settimeout = MagicMock()
        return mock_sock

    monkeypatch.setattr(socket, "create_connection", mock_create_connection)

    # Mock socket.getaddrinfo to return a blocked IP for the tunnel host
    def mock_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        if host == "169.254.169.254":
            # Return a blocked IP (127.0.0.1 is loopback, which is blocked)
            return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", port))]
        # For other hosts, return a public IP
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", mock_getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", mock_create_connection)

    # Mock SSL context to avoid real TLS
    mock_context = MagicMock()
    def mock_wrap_socket(sock, server_hostname=None):
        return sock
    mock_context.wrap_socket = mock_wrap_socket

    original_resolve = _resolve_and_validate
    calls = []

    def tracking_resolve(host, port):
        calls.append((host, port))
        return original_resolve(host, port)

    monkeypatch.setattr("graphify.security._resolve_and_validate", tracking_resolve)

    conn = _SSRFGuardedHTTPSConnection("example.com", 443)
    conn._tunnel_host = "169.254.169.254"  # AWS metadata IP (blocked)
    conn._tunnel_port = 443
    conn._context = mock_context

    with pytest.raises(OSError, match="SSRF blocked"):
        conn.connect()

    # Verify _tunnel_host was validated
    assert any("169.254.169.254" in str(c[0]) for c in calls), "tunnel_host not validated"


# ---------------------------------------------------------------------------
# safe_fetch - scheme and redirect guards (mocked network)
# ---------------------------------------------------------------------------

def _make_mock_response(content: bytes, status: int = 200):
    mock = MagicMock()
    mock.__enter__ = lambda s: s
    mock.__exit__ = MagicMock(return_value=False)
    mock.status = status
    mock.code = status
    chunks = [content[i:i+65536] for i in range(0, len(content), 65536)] + [b""]
    mock.read.side_effect = chunks
    return mock


def test_safe_fetch_rejects_file_url():
    with pytest.raises(ValueError, match="file"):
        safe_fetch("file:///etc/passwd")

def test_safe_fetch_rejects_ftp_url():
    with pytest.raises(ValueError, match="ftp"):
        safe_fetch("ftp://example.com/file.zip")

def test_safe_fetch_returns_bytes(tmp_path):
    mock_resp = _make_mock_response(b"hello world")
    with patch("graphify.security._build_opener") as mock_opener_fn:
        mock_opener = MagicMock()
        mock_opener.open.return_value = mock_resp
        mock_opener_fn.return_value = mock_opener
        result = safe_fetch("https://example.com/")
    assert result == b"hello world"

def test_safe_fetch_raises_on_non_2xx():
    mock_resp = _make_mock_response(b"Not Found", status=404)
    with patch("graphify.security._build_opener") as mock_opener_fn:
        mock_opener = MagicMock()
        mock_opener.open.return_value = mock_resp
        mock_opener_fn.return_value = mock_opener
        with pytest.raises(urllib.error.HTTPError):
            safe_fetch("https://example.com/missing")

def test_safe_fetch_raises_on_size_exceeded():
    # Build a response larger than max_bytes
    big_chunk = b"x" * 65_537
    mock_resp = MagicMock()
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)
    mock_resp.status = 200
    mock_resp.code = 200
    # Return the chunk twice so total > max_bytes=65536
    mock_resp.read.side_effect = [big_chunk, big_chunk, b""]

    with patch("graphify.security._build_opener") as mock_opener_fn:
        mock_opener = MagicMock()
        mock_opener.open.return_value = mock_resp
        mock_opener_fn.return_value = mock_opener
        with pytest.raises(OSError, match="size limit"):
            safe_fetch("https://example.com/huge", max_bytes=65_536)


# ---------------------------------------------------------------------------
# safe_fetch_text
# ---------------------------------------------------------------------------

def test_safe_fetch_text_decodes_utf8():
    content = "héllo wörld".encode("utf-8")
    mock_resp = _make_mock_response(content)
    with patch("graphify.security._build_opener") as mock_opener_fn:
        mock_opener = MagicMock()
        mock_opener.open.return_value = mock_resp
        mock_opener_fn.return_value = mock_opener
        result = safe_fetch_text("https://example.com/")
    assert result == "héllo wörld"

def test_safe_fetch_text_replaces_bad_bytes():
    bad = b"hello \xff world"
    mock_resp = _make_mock_response(bad)
    with patch("graphify.security._build_opener") as mock_opener_fn:
        mock_opener = MagicMock()
        mock_opener.open.return_value = mock_resp
        mock_opener_fn.return_value = mock_opener
        result = safe_fetch_text("https://example.com/")
    assert "hello" in result
    assert "world" in result
    assert "\xff" not in result


# ---------------------------------------------------------------------------
# validate_graph_path
# ---------------------------------------------------------------------------

def test_validate_graph_path_allows_inside_base(tmp_path):
    base = tmp_path / "graphify-out"
    base.mkdir()
    graph = base / "graph.json"
    graph.write_text("{}")
    result = validate_graph_path(str(graph), base=base)
    assert result == graph.resolve()

def test_validate_graph_path_blocks_traversal(tmp_path):
    base = tmp_path / "graphify-out"
    base.mkdir()
    evil = tmp_path / "graphify-out" / ".." / "etc_passwd"
    with pytest.raises(ValueError, match="escapes"):
        validate_graph_path(str(evil), base=base)

def test_validate_graph_path_requires_base_exists(tmp_path):
    base = tmp_path / "graphify-out"  # not created
    with pytest.raises(ValueError, match="does not exist"):
        validate_graph_path(str(base / "graph.json"), base=base)

def test_validate_graph_path_raises_if_file_missing(tmp_path):
    base = tmp_path / "graphify-out"
    base.mkdir()
    with pytest.raises(FileNotFoundError):
        validate_graph_path(str(base / "missing.json"), base=base)

def test_validate_graph_path_default_base_discovers_output_dir(tmp_path):
    """With base omitted, the output dir is discovered by walking the path's
    parents for the configured output-dir name (default 'graphify-out')."""
    base = tmp_path / "graphify-out"
    base.mkdir()
    graph = base / "graph.json"
    graph.write_text("{}")
    assert validate_graph_path(str(graph)) == graph.resolve()

def test_validate_graph_path_default_base_honours_graphify_out_override(tmp_path, monkeypatch):
    """The base=None discovery must honour GRAPHIFY_OUT, not the hardcoded
    'graphify-out' literal — otherwise a renamed output dir validates against the
    wrong base or raises spuriously (#1423)."""
    monkeypatch.setattr("graphify.security.GRAPHIFY_OUT_NAME", "custom-out")
    monkeypatch.setattr("graphify.security.GRAPHIFY_OUT", "custom-out")
    out = tmp_path / "custom-out"
    out.mkdir()
    graph = out / "graph.json"
    graph.write_text("{}")
    # No base passed → must discover custom-out by name rather than graphify-out.
    assert validate_graph_path(str(graph)) == graph.resolve()


# ---------------------------------------------------------------------------
# sanitize_label
# ---------------------------------------------------------------------------

def test_sanitize_label_passthrough_html_chars():
    # sanitize_label does NOT HTML-escape — callers that inject into HTML must
    # wrap with html.escape() themselves (e.g. the title in to_html())
    assert sanitize_label("<script>") == "<script>"
    assert sanitize_label("foo & bar") == "foo & bar"

def test_sanitize_label_strips_control_chars():
    result = sanitize_label("hello\x00\x1fworld")
    assert "\x00" not in result
    assert "\x1f" not in result
    assert "helloworld" in result

def test_sanitize_label_caps_at_256():
    long_label = "a" * 300
    assert len(sanitize_label(long_label)) <= 256

def test_sanitize_label_safe_passthrough():
    assert sanitize_label("MyClass") == "MyClass"
    assert sanitize_label("extract_python") == "extract_python"

def test_sanitize_label_none_returns_empty():
    # #1775: a node with source_file=None / label=None (synthetic/aggregate
    # nodes, or JSON `null`) must not raise — .get() returns None, not the
    # default, when the key is present-but-null.
    assert sanitize_label(None) == ""


# ---------------------------------------------------------------------------
# check_graph_file_size_cap (#F4 — graph-load memory bomb protection)
# ---------------------------------------------------------------------------

def test_graph_size_cap_default_is_512_mib():
    assert _MAX_GRAPH_FILE_BYTES == 512 * 1024 * 1024


# ---------------------------------------------------------------------------
# _max_graph_file_bytes — GRAPHIFY_MAX_GRAPH_BYTES env-var parsing
# ---------------------------------------------------------------------------

def test_max_graph_bytes_default_when_unset(monkeypatch):
    monkeypatch.delenv("GRAPHIFY_MAX_GRAPH_BYTES", raising=False)
    assert _max_graph_file_bytes() == _MAX_GRAPH_FILE_BYTES


def test_max_graph_bytes_default_when_blank(monkeypatch):
    monkeypatch.setenv("GRAPHIFY_MAX_GRAPH_BYTES", "   ")
    assert _max_graph_file_bytes() == _MAX_GRAPH_FILE_BYTES


def test_max_graph_bytes_plain_integer(monkeypatch):
    monkeypatch.setenv("GRAPHIFY_MAX_GRAPH_BYTES", "671088640")
    assert _max_graph_file_bytes() == 671088640


def test_max_graph_bytes_mb_suffix_is_binary(monkeypatch):
    monkeypatch.setenv("GRAPHIFY_MAX_GRAPH_BYTES", "640MB")
    assert _max_graph_file_bytes() == 640 * 1024 * 1024


def test_max_graph_bytes_gb_suffix_is_binary(monkeypatch):
    monkeypatch.setenv("GRAPHIFY_MAX_GRAPH_BYTES", "2GB")
    assert _max_graph_file_bytes() == 2 * 1024 * 1024 * 1024


def test_max_graph_bytes_suffix_is_case_insensitive(monkeypatch):
    monkeypatch.setenv("GRAPHIFY_MAX_GRAPH_BYTES", "3gb")
    assert _max_graph_file_bytes() == 3 * 1024 * 1024 * 1024


def test_max_graph_bytes_tolerates_space_before_suffix(monkeypatch):
    monkeypatch.setenv("GRAPHIFY_MAX_GRAPH_BYTES", "5 GB")
    assert _max_graph_file_bytes() == 5 * 1024 * 1024 * 1024


@pytest.mark.parametrize("bad", ["not-a-number", "1.5GB", "0x10", "640KB"])
def test_max_graph_bytes_unparseable_falls_back(monkeypatch, bad):
    monkeypatch.setenv("GRAPHIFY_MAX_GRAPH_BYTES", bad)
    assert _max_graph_file_bytes() == _MAX_GRAPH_FILE_BYTES


@pytest.mark.parametrize("nonpositive", ["0", "-1", "-4GB"])
def test_max_graph_bytes_nonpositive_falls_back(monkeypatch, nonpositive):
    monkeypatch.setenv("GRAPHIFY_MAX_GRAPH_BYTES", nonpositive)
    assert _max_graph_file_bytes() == _MAX_GRAPH_FILE_BYTES


def test_graph_size_cap_under_limit_returns_none(tmp_path):
    p = tmp_path / "graph.json"
    p.write_text('{"nodes": [], "links": []}', encoding="utf-8")
    assert check_graph_file_size_cap(p) is None


def test_graph_size_cap_over_limit_raises(monkeypatch, tmp_path):
    monkeypatch.setattr("graphify.security._MAX_GRAPH_FILE_BYTES", 16)
    p = tmp_path / "graph.json"
    p.write_text('{"nodes": [], "links": [], "padding": "x" * 50}', encoding="utf-8")
    with pytest.raises(ValueError, match="exceeds"):
        check_graph_file_size_cap(p)


def test_graph_size_cap_error_message_includes_size_and_cap(monkeypatch, tmp_path):
    monkeypatch.setattr("graphify.security._MAX_GRAPH_FILE_BYTES", 8)
    p = tmp_path / "graph.json"
    p.write_text("AAAAAAAAAAAAAAAA", encoding="utf-8")  # 16 bytes
    with pytest.raises(ValueError) as excinfo:
        check_graph_file_size_cap(p)
    msg = str(excinfo.value)
    assert "16" in msg  # observed size
    assert "8" in msg   # cap
    assert "byte" in msg.lower()


def test_graph_size_cap_at_boundary_passes(monkeypatch, tmp_path):
    # Boundary: equal to cap is allowed; strictly greater is rejected.
    p = tmp_path / "graph.json"
    payload = "A" * 32
    p.write_text(payload, encoding="utf-8")
    monkeypatch.setattr("graphify.security._MAX_GRAPH_FILE_BYTES", 32)
    assert check_graph_file_size_cap(p) is None
    monkeypatch.setattr("graphify.security._MAX_GRAPH_FILE_BYTES", 31)
    with pytest.raises(ValueError):
        check_graph_file_size_cap(p)


def test_graph_size_cap_missing_file_silently_returns(tmp_path):
    # When stat() fails (FileNotFoundError → OSError), the helper returns None
    # so the caller's own existence check can surface a clearer error.
    missing = tmp_path / "does_not_exist.json"
    assert check_graph_file_size_cap(missing) is None


def test_graph_size_cap_unreadable_directory_silently_returns(monkeypatch, tmp_path):
    # Force stat() to raise PermissionError → still OSError → silent return.
    p = tmp_path / "graph.json"
    p.write_text("{}", encoding="utf-8")

    def _boom(self):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "stat", _boom)
    assert check_graph_file_size_cap(p) is None


# ---------------------------------------------------------------------------
# sanitize_metadata (recursive, bounded, HTML-safe)
# ---------------------------------------------------------------------------

def test_sanitize_metadata_string_strips_control_chars():
    result = _sanitize_metadata_string("hello\x00\x1fworld")
    assert "\x00" not in result
    assert "\x1f" not in result
    assert "helloworld" in result


def test_sanitize_metadata_string_escapes_html():
    result = _sanitize_metadata_string("<script>alert('x')</script>")
    assert "&lt;" in result
    assert "&gt;" in result
    assert "<script>" not in result


def test_sanitize_metadata_string_escapes_quotes():
    result = _sanitize_metadata_string('a"b\'c')
    # quote=True escapes both " and '
    assert "&quot;" in result
    assert "&#x27;" in result or "&apos;" in result


def test_sanitize_metadata_string_caps_length():
    long = "a" * (_METADATA_MAX_VALUE_LEN + 100)
    result = _sanitize_metadata_string(long)
    assert len(result) <= _METADATA_MAX_VALUE_LEN


def test_sanitize_metadata_string_coerces_non_string():
    # Non-str/dict/list/scalar inputs route through string sanitisation.
    class _Custom:
        def __str__(self) -> str:
            return "custom-repr"
    assert _sanitize_metadata_string(_Custom()) == "custom-repr"


def test_sanitize_metadata_value_preserves_simple_types():
    assert _sanitize_metadata_value(42) == 42
    assert _sanitize_metadata_value(3.14) == 3.14
    assert _sanitize_metadata_value(True) is True
    assert _sanitize_metadata_value(False) is False
    assert _sanitize_metadata_value(None) is None


def test_sanitize_metadata_value_recurses_into_dict():
    out = _sanitize_metadata_value({"k": "<script>x</script>"})
    assert isinstance(out, dict)
    assert "&lt;" in out["k"]


def test_sanitize_metadata_value_recurses_into_list():
    out = _sanitize_metadata_value(["<a>", "<b>", "<c>"])
    assert isinstance(out, list)
    assert all("&lt;" in s for s in out)


def test_sanitize_metadata_value_caps_list_length():
    huge = list(range(_METADATA_MAX_LIST_ITEMS * 3))
    out = _sanitize_metadata_value(huge)
    assert isinstance(out, list)
    assert len(out) == _METADATA_MAX_LIST_ITEMS


def test_sanitize_metadata_value_converts_tuple_to_list():
    out = _sanitize_metadata_value(("a", "b"))
    assert isinstance(out, list)
    assert out == ["a", "b"]


def test_sanitize_metadata_none_returns_empty_dict():
    assert sanitize_metadata(None) == {}


def test_sanitize_metadata_drops_empty_key():
    # Empty key (after control-char strip) is dropped.
    out = sanitize_metadata({"\x00": "v", "k": "v2"})
    assert "\x00" not in out
    assert out.get("k") == "v2"
    assert len(out) == 1


def test_sanitize_metadata_sanitizes_keys():
    out = sanitize_metadata({"<bad>": "v"})
    assert "<bad>" not in out
    assert any("&lt;" in k for k in out.keys())


def test_sanitize_metadata_recursive_nested():
    raw: dict[str, Any] = {
        "outer": {
            "inner": "<script>x</script>",
            "list": ["a", "<b>", 99, None, True],
        },
        "scalar": 42,
    }
    out = sanitize_metadata(raw)
    assert isinstance(out["outer"], dict)
    inner = out["outer"]
    assert isinstance(inner, dict)
    assert "&lt;" in inner["inner"]
    items = inner["list"]
    assert isinstance(items, list)
    assert items[0] == "a"
    assert "&lt;" in items[1]
    assert items[2] == 99
    assert items[3] is None
    assert items[4] is True
    assert out["scalar"] == 42


def test_sanitize_metadata_bool_not_coerced_to_int():
    # bool is an int subclass — order of isinstance checks must preserve bool.
    out = sanitize_metadata({"flag_t": True, "flag_f": False, "num": 1})
    assert out["flag_t"] is True
    assert out["flag_f"] is False
    assert out["num"] == 1


# ── redact_secrets ────────────────────────────────────────────────────────────

def test_redact_secrets_shapes():
    from graphify.security import redact_secrets
    cases = [
        "ghp_" + "a" * 36,
        "AKIA" + "IOSFODNN7EXAMPLE",
        "sk_live_" + "x" * 24,
        "xoxb-1234567890-abcdefghij",
        "-----BEGIN OPENSSH PRIVATE KEY-----",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijk",
    ]
    for secret in cases:
        out = redact_secrets(f"see {secret} here")
        assert secret not in out and "[redacted]" in out, secret


def test_redact_secrets_url_password_keeps_host():
    from graphify.security import redact_secrets
    assert redact_secrets("postgres://svc:hunter2@db.internal/app") == "postgres://[redacted]@db.internal/app"


def test_redact_secrets_leaves_plain_text_and_none():
    from graphify.security import redact_secrets
    assert redact_secrets("use chunked processing; see https://example.com/a/b") == "use chunked processing; see https://example.com/a/b"
    assert redact_secrets(None) == ""
    assert redact_secrets("") == ""


def test_redact_secrets_opaque_bearer_token():
    # An opaque (non-JWT) Bearer token is redacted; the word "Bearer" is kept.
    from graphify.security import redact_secrets
    out = redact_secrets("Authorization: Bearer abcDEF123456ghiJKL789mnop")
    assert "abcDEF123456ghiJKL789mnop" not in out
    assert out == "Authorization: Bearer [redacted]"


def test_redact_secrets_does_not_mangle_hashes_and_ids():
    # Over-redaction guard: a credential-redactor that mangled ordinary
    # high-entropy identifiers would corrupt real rationale labels. A git SHA,
    # a sha256 digest and a UUID must pass through untouched.
    from graphify.security import redact_secrets
    for benign in (
        "see commit 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b for context",
        "digest sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "run id 550e8400-e29b-41d4-a716-446655440000 completed",
        "class AkiaConfigProvider implements Provider",
    ):
        assert redact_secrets(benign) == benign, benign


def test_redact_secrets_url_userinfo_edge_cases():
    # Empty user (redis), `@` and `/` inside the password: all redacted up to
    # the last `@`, host kept.
    from graphify.security import redact_secrets
    assert redact_secrets("redis://:s3cretpass@cache.internal") == "redis://[redacted]@cache.internal"
    assert redact_secrets("https://svc:p@ss@host/x") == "https://[redacted]@host/x"
    assert redact_secrets("https://svc:ab/cd@host") == "https://[redacted]@host"


def test_redact_secrets_url_without_userinfo_untouched():
    from graphify.security import redact_secrets
    for benign in (
        "https://host:8080/path?email=a@b.com",
        "see https://example.com:443/a and mail ops@example.com",
    ):
        assert redact_secrets(benign) == benign, benign


def test_redact_secrets_pem_body_redacted():
    from graphify.security import redact_secrets
    body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC"
    full = f"key:\n-----BEGIN RSA PRIVATE KEY-----\n{body}\n-----END RSA PRIVATE KEY-----\nafter"
    assert redact_secrets(full) == "key:\n[redacted]\nafter"
    # No END line (e.g. a truncated docstring): everything after the header goes.
    assert body not in redact_secrets(f"-----BEGIN PRIVATE KEY-----\n{body}")


def test_redact_secrets_tokens_glued_to_identifiers():
    from graphify.security import redact_secrets
    for secret, text in (
        ("AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE_prod"),
        ("ghp_" + "a" * 36, "token_ghp_" + "a" * 36),
        ("AIza" + "b" * 35, "AIza" + "b" * 35 + "_backup"),
    ):
        out = redact_secrets(text)
        assert secret not in out and "[redacted]" in out, text


def test_redact_secrets_slack_refresh_and_short_jwt():
    from graphify.security import redact_secrets
    for secret in (
        "xoxe-1-" + "c" * 40,
        "eyJhbGciOiJIUzI1NiJ9.e30." + "d" * 43,
    ):
        out = redact_secrets(f"see {secret} here")
        assert secret not in out and "[redacted]" in out, secret


def test_redact_secrets_sk_prefix_prose_untouched():
    from graphify.security import redact_secrets
    benign = "# NOTE: use the sk-learn-compatible-estimator-wrapper here"
    assert redact_secrets(benign) == benign
    assert "[redacted]" in redact_secrets("key sk-proj-" + "a1" * 12)


# ---------------------------------------------------------------------------
# SSRF-guarded connection classes (direct coverage, no real network)
# ---------------------------------------------------------------------------

def _fake_gai(*addrs: str):
    """Build a socket.getaddrinfo replacement returning *addrs* in order."""
    import socket

    def gai(host, port, *args, **kwargs):
        out = []
        for a in addrs:
            fam = socket.AF_INET6 if ":" in a else socket.AF_INET
            sockaddr = (a, port or 0, 0, 0) if ":" in a else (a, port or 0)
            out.append((fam, socket.SOCK_STREAM, 6, "", sockaddr))
        return out

    return gai


@pytest.mark.parametrize(
    "addr",
    ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "100.64.0.1", "::1", "fd00::1"],
)
def test_resolve_and_validate_blocks_internal_addresses(addr):
    from graphify.security import _resolve_and_validate

    with patch("graphify.security.socket.getaddrinfo", _fake_gai(addr)):
        with pytest.raises(OSError, match="SSRF blocked"):
            _resolve_and_validate("example.test", 80)


def test_resolve_and_validate_returns_public_address():
    import socket

    from graphify.security import _resolve_and_validate

    with patch("graphify.security.socket.getaddrinfo", _fake_gai("93.184.216.34")):
        assert _resolve_and_validate("example.test", 80) == (socket.AF_INET, "93.184.216.34")


def test_resolve_and_validate_mixed_answers_are_order_dependent():
    """Documents current behavior: the first record decides.

    A blocked record first raises; a clean record first is returned and later
    blocked records are never inspected. (validate_url, by contrast, rejects
    if *any* record is blocked.)
    """
    from graphify.security import _resolve_and_validate

    with patch("graphify.security.socket.getaddrinfo", _fake_gai("127.0.0.1", "93.184.216.34")):
        with pytest.raises(OSError, match="SSRF blocked"):
            _resolve_and_validate("example.test", 80)
    with patch("graphify.security.socket.getaddrinfo", _fake_gai("93.184.216.34", "127.0.0.1")):
        assert _resolve_and_validate("example.test", 80)[1] == "93.184.216.34"


def test_validate_url_rejects_any_blocked_record():
    with patch("graphify.security.socket.getaddrinfo", _fake_gai("93.184.216.34", "10.0.0.1")):
        with pytest.raises(ValueError, match="private/internal"):
            validate_url("http://dual.example.test/")


@pytest.mark.parametrize("host", ["metadata.google.internal", "METADATA.GOOGLE.COM"])
def test_validate_url_blocks_metadata_hostnames(host):
    with pytest.raises(ValueError, match="metadata"):
        validate_url(f"http://{host}/computeMetadata/v1/")


def test_validate_url_blocks_link_local_metadata_ip():
    with pytest.raises(ValueError, match="private/internal"):
        validate_url("http://169.254.169.254/latest/meta-data/")


def test_http_connection_connects_to_validated_ip_only():
    from graphify.security import _SSRFGuardedHTTPConnection

    conn = _SSRFGuardedHTTPConnection("rebind.example.test", 8080, timeout=5)
    with patch("graphify.security.socket.getaddrinfo", _fake_gai("93.184.216.34")), \
         patch("graphify.security.socket.create_connection") as cc:
        conn.connect()
    assert cc.call_args.args[0] == ("93.184.216.34", 8080)


def test_http_connection_refuses_blocked_ip_without_connecting():
    from graphify.security import _SSRFGuardedHTTPConnection

    conn = _SSRFGuardedHTTPConnection("evil.example.test", 80)
    with patch("graphify.security.socket.getaddrinfo", _fake_gai("169.254.169.254")), \
         patch("graphify.security.socket.create_connection") as cc:
        with pytest.raises(OSError, match="SSRF blocked"):
            conn.connect()
    cc.assert_not_called()


def test_https_connection_keeps_sni_hostname_and_pins_ip():
    from graphify.security import _SSRFGuardedHTTPSConnection

    ctx = MagicMock()
    conn = _SSRFGuardedHTTPSConnection("secure.example.test", 443, context=ctx)
    with patch("graphify.security.socket.getaddrinfo", _fake_gai("93.184.216.34")), \
         patch("graphify.security.socket.create_connection") as cc:
        conn.connect()
    assert cc.call_args.args[0] == ("93.184.216.34", 443)
    assert ctx.wrap_socket.call_args.kwargs["server_hostname"] == "secure.example.test"


def test_https_connection_refuses_blocked_ip_without_connecting():
    from graphify.security import _SSRFGuardedHTTPSConnection

    ctx = MagicMock()
    conn = _SSRFGuardedHTTPSConnection("evil.example.test", 443, context=ctx)
    with patch("graphify.security.socket.getaddrinfo", _fake_gai("10.0.0.1")), \
         patch("graphify.security.socket.create_connection") as cc:
        with pytest.raises(OSError, match="SSRF blocked"):
            conn.connect()
    cc.assert_not_called()
    ctx.wrap_socket.assert_not_called()


@pytest.mark.parametrize(
    "target",
    ["http://127.0.0.1/admin", "http://169.254.169.254/latest/meta-data/",
     "http://metadata.google.internal/", "file:///etc/passwd"],
)
def test_redirect_handler_rejects_internal_targets(target):
    import urllib.request
    from http.client import HTTPMessage

    from graphify.security import _NoFileRedirectHandler

    req = urllib.request.Request("http://93.184.216.34/start")
    with pytest.raises(ValueError):
        _NoFileRedirectHandler().redirect_request(req, MagicMock(), 302, "Found", HTTPMessage(), target)


def test_redirect_handler_allows_public_target():
    import urllib.request
    from http.client import HTTPMessage

    from graphify.security import _NoFileRedirectHandler

    req = urllib.request.Request("http://93.184.216.34/start")
    new = _NoFileRedirectHandler().redirect_request(
        req, MagicMock(), 302, "Found", HTTPMessage(), "http://93.184.216.35/next"
    )
    assert new is not None and new.full_url == "http://93.184.216.35/next"
