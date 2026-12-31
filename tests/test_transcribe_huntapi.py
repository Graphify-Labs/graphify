"""Tests for the opt-in HuntAPI download backend in graphify.transcribe (#3049).

No test touches the network: the SSRF-guarded opener is replaced by a fake
that answers the HuntAPI endpoints, and validate_url is stubbed for the
public hostnames used here.
"""
from __future__ import annotations

import io
import json
import urllib.error
from email.message import Message
from pathlib import Path

import pytest

import graphify.security as security
import graphify.transcribe as transcribe

VIDEO_URL = "https://www.youtube.com/watch?v=Z5YP8kznWZs"
FILE_URL = "https://s3.huntapi.com/audios/abc.m4a"


class _Resp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class FakeHuntAPI:
    """Stands in for graphify.security._build_opener()."""

    def __init__(self, statuses, final=None, file_bytes=b"fake audio bytes", submit_error=None):
        self.statuses = list(statuses)
        self.final = final or {
            "status": "CompletedJob",
            "success": True,
            "result": {"response": FILE_URL},
        }
        self.file_bytes = file_bytes
        self.submit_error = submit_error
        self.requests = []

    def __call__(self):
        return self

    def open(self, req, timeout=None):
        self.requests.append(req)
        url = req.full_url
        if url == "https://api.huntapi.com/v1/audio/download":
            if self.submit_error is not None:
                code, body = self.submit_error
                raise urllib.error.HTTPError(url, code, f"HTTP {code}", Message(), io.BytesIO(body))
            return _Resp(json.dumps({"job_id": "job-1"}).encode())
        if url == "https://api.huntapi.com/v1/jobs/job-1":
            if self.statuses:
                return _Resp(json.dumps({"id": "job-1", "status": self.statuses.pop(0)}).encode())
            return _Resp(json.dumps({"id": "job-1", **self.final}).encode())
        if url == FILE_URL:
            return _Resp(self.file_bytes)
        raise AssertionError(f"unexpected request to {url}")


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.delenv("HUNTAPI_API_KEY", raising=False)
    monkeypatch.delenv("GRAPHIFY_HUNTAPI_TIMEOUT", raising=False)
    monkeypatch.setattr(security, "validate_url", lambda url: url)
    monkeypatch.setattr(transcribe.time, "sleep", lambda s: None)


def _no_yt_dlp():
    raise AssertionError("yt-dlp must not run when HUNTAPI_API_KEY is set")


def test_huntapi_downloads_when_key_is_set(tmp_path, monkeypatch):
    monkeypatch.setenv("HUNTAPI_API_KEY", "test-key-not-real")
    fake = FakeHuntAPI(["Queued", "Running"])
    monkeypatch.setattr(security, "_build_opener", fake)
    monkeypatch.setattr(transcribe, "_get_yt_dlp", _no_yt_dlp)

    out = transcribe.download_audio(VIDEO_URL, tmp_path)

    assert out.parent == tmp_path
    assert out.name.startswith("yt_") and out.suffix == ".m4a"
    assert out.read_bytes() == b"fake audio bytes"
    assert not list(tmp_path.glob("*.part"))
    submit = fake.requests[0]
    assert submit.get_method() == "POST"
    assert json.loads(submit.data) == {"query": VIDEO_URL}
    assert submit.get_header("X-api-key") == "test-key-not-real"
    # The key goes to the API host only, never to the file host.
    assert fake.requests[-1].full_url == FILE_URL
    assert fake.requests[-1].get_header("X-api-key") is None


def test_second_call_uses_cached_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HUNTAPI_API_KEY", "test-key-not-real")
    fake = FakeHuntAPI([])
    monkeypatch.setattr(security, "_build_opener", fake)

    first = transcribe.download_audio(VIDEO_URL, tmp_path)
    calls = len(fake.requests)
    second = transcribe.download_audio(VIDEO_URL, tmp_path)

    assert second == first
    assert len(fake.requests) == calls


def test_without_key_yt_dlp_is_used(tmp_path, monkeypatch):
    def boom():
        raise AssertionError("HuntAPI must not be called without HUNTAPI_API_KEY")

    monkeypatch.setattr(security, "_build_opener", boom)

    class FakeYDL:
        def __init__(self, opts):
            self.template = opts["outtmpl"]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download):
            Path(self.template.replace("%(ext)s", "m4a")).write_bytes(b"yt")
            return {"ext": "m4a"}

    class FakeYtDlp:
        YoutubeDL = FakeYDL

    monkeypatch.setattr(transcribe, "_get_yt_dlp", lambda: FakeYtDlp)

    out = transcribe.download_audio(VIDEO_URL, tmp_path)
    assert out.read_bytes() == b"yt"


def test_failed_job_raises_with_reason(tmp_path, monkeypatch):
    monkeypatch.setenv("HUNTAPI_API_KEY", "test-key-not-real")
    fake = FakeHuntAPI([], final={"status": "Error", "success": False, "error": "private video"})
    monkeypatch.setattr(security, "_build_opener", fake)

    with pytest.raises(RuntimeError, match="private video"):
        transcribe.download_audio(VIDEO_URL, tmp_path)
    assert not list(tmp_path.iterdir())


def test_completed_job_without_file_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("HUNTAPI_API_KEY", "test-key-not-real")
    fake = FakeHuntAPI([], final={"status": "CompletedJob", "success": True, "result": {}})
    monkeypatch.setattr(security, "_build_opener", fake)

    with pytest.raises(RuntimeError, match="could not download"):
        transcribe.download_audio(VIDEO_URL, tmp_path)


def test_unauthorized_key_is_reported_without_leaking(tmp_path, monkeypatch):
    monkeypatch.setenv("HUNTAPI_API_KEY", "test-key-not-real")
    fake = FakeHuntAPI([], submit_error=(401, b'{"error": "Invalid API key"}'))
    monkeypatch.setattr(security, "_build_opener", fake)

    with pytest.raises(RuntimeError) as exc_info:
        transcribe.download_audio(VIDEO_URL, tmp_path)
    message = str(exc_info.value)
    assert "HTTP 401" in message and "Invalid API key" in message and "HUNTAPI_API_KEY" in message
    assert "test-key-not-real" not in message


def test_job_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("HUNTAPI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("GRAPHIFY_HUNTAPI_TIMEOUT", "10")
    fake = FakeHuntAPI(["Running"] * 100)
    monkeypatch.setattr(security, "_build_opener", fake)
    clock = iter(range(0, 1000, 4))
    monkeypatch.setattr(transcribe.time, "monotonic", lambda: next(clock))

    with pytest.raises(RuntimeError, match="GRAPHIFY_HUNTAPI_TIMEOUT"):
        transcribe.download_audio(VIDEO_URL, tmp_path)


@pytest.mark.parametrize("value", ["soon", "0", "-5", "nan", "inf", "-inf"])
def test_invalid_timeout_env(monkeypatch, value):
    monkeypatch.setenv("GRAPHIFY_HUNTAPI_TIMEOUT", value)
    with pytest.raises(ValueError, match="GRAPHIFY_HUNTAPI_TIMEOUT"):
        transcribe._huntapi_timeout()


def test_oversized_file_is_not_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("HUNTAPI_API_KEY", "test-key-not-real")
    monkeypatch.setattr(transcribe, "_HUNTAPI_MAX_BYTES", 8)
    fake = FakeHuntAPI([], file_bytes=b"x" * 64)
    monkeypatch.setattr(security, "_build_opener", fake)

    with pytest.raises(OSError, match="limit"):
        transcribe.download_audio(VIDEO_URL, tmp_path)
    assert not list(tmp_path.iterdir())


def test_unknown_file_extension_defaults_to_mp3(tmp_path, monkeypatch):
    monkeypatch.setattr(security, "_build_opener", lambda: _OneFile())
    out = transcribe._huntapi_save("https://s3.huntapi.com/audios/abc", tmp_path, "yt_x")
    assert out.name == "yt_x.mp3"


def test_file_url_on_private_host_is_blocked(tmp_path, monkeypatch):
    monkeypatch.undo()  # real validate_url; literal IPs need no DNS
    with pytest.raises(ValueError, match="Blocked"):
        transcribe._huntapi_save("http://127.0.0.1/a.mp3", tmp_path, "yt_x")


class _OneFile:
    def open(self, req, timeout=None):
        return _Resp(b"audio")
