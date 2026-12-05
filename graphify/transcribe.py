# Video transcription using faster-whisper
# Converts video/audio files to text transcripts for graph extraction
from __future__ import annotations

import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from graphify.paths import out_path as _out_path


VIDEO_EXTENSIONS = {'.mp4', '.mov', '.webm', '.mkv', '.avi', '.m4v', '.mp3', '.wav', '.m4a', '.ogg'}
URL_PREFIXES = ('http://', 'https://', 'www.')

_DEFAULT_MODEL = "base"
_TRANSCRIPTS_DIR = str(_out_path("transcripts"))
_FALLBACK_PROMPT = "Use proper punctuation and paragraph breaks."


def _model_name() -> str:
    return os.environ.get("GRAPHIFY_WHISPER_MODEL", _DEFAULT_MODEL)


def _get_whisper():
    try:
        from faster_whisper import WhisperModel
        return WhisperModel
    except ImportError as exc:
        raise ImportError(
            "Video transcription requires faster-whisper. "
            "Run: pip install 'graphifyy[video]'"
        ) from exc


def _get_yt_dlp():
    try:
        import yt_dlp
        return yt_dlp
    except ImportError as exc:
        raise ImportError(
            "YouTube/URL download requires yt-dlp. "
            "Run: pip install 'graphifyy[video]'"
        ) from exc


def is_url(path: str) -> bool:
    """Return True if the string looks like a URL rather than a file path."""
    return any(path.startswith(p) for p in URL_PREFIXES)


def download_audio(url: str, output_dir: Path) -> Path:
    """Download audio-only stream from a URL using yt-dlp.

    Returns the path to the downloaded audio file (.m4a or .opus).
    Uses cached file if already downloaded. When HUNTAPI_API_KEY is set, the
    download goes through HuntAPI instead of yt-dlp (see
    _download_audio_huntapi), which works where YouTube blocks yt-dlp.
    """
    from graphify.security import validate_url
    validate_url(url)  # blocks private IPs, bad schemes before yt-dlp runs
    output_dir.mkdir(parents=True, exist_ok=True)

    # yt-dlp uses %(title)s which can be long/weird — use a stable name based on URL hash
    import hashlib
    url_hash = hashlib.sha1(url.encode(), usedforsecurity=False).hexdigest()[:12]
    out_template = str(output_dir / f"yt_{url_hash}.%(ext)s")

    # Check for already-downloaded file
    for ext in ('.m4a', '.opus', '.mp3', '.ogg', '.wav', '.webm'):
        candidate = output_dir / f"yt_{url_hash}{ext}"
        if candidate.exists():
            print(f"  cached audio: {candidate.name}")
            return candidate

    huntapi_key = _huntapi_key()
    if huntapi_key:
        return _download_audio_huntapi(url, output_dir, f"yt_{url_hash}", huntapi_key)

    yt_dlp = _get_yt_dlp()
    ydl_opts = {
        'format': 'bestaudio[ext=m4a]/bestaudio/best',
        'outtmpl': out_template,
        'quiet': True,
        'no_warnings': True,
        'noplaylist': True,
        'postprocessors': [],  # no ffmpeg needed — use native audio
    }

    print(f"  downloading audio: {url[:80]} ...", flush=True)
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        ext = info.get('ext', 'm4a')
        downloaded = output_dir / f"yt_{url_hash}.{ext}"
        if not downloaded.exists():
            # yt-dlp may have picked a different extension
            for p in output_dir.glob(f"yt_{url_hash}.*"):
                downloaded = p
                break
        return downloaded


# ---------------------------------------------------------------------------
# Optional HuntAPI download backend
# ---------------------------------------------------------------------------
# yt-dlp is walled by YouTube's "Sign in to confirm you're not a bot" check on
# datacenter and VPS IPs (#3049). When HUNTAPI_API_KEY is set, download_audio()
# asks HuntAPI (https://huntapi.com) to fetch the audio instead and downloads
# the resulting file. Opt-in only: without the key nothing changes, and no new
# dependency is needed (stdlib urllib through graphify's SSRF-guarded opener).

_HUNTAPI_BASE = "https://api.huntapi.com"
_HUNTAPI_TERMINAL = {"CompletedJob", "Error", "NotFound", "BadRequest"}
_HUNTAPI_AUDIO_EXTS = ('.mp3', '.m4a', '.opus', '.ogg', '.wav', '.webm')
_HUNTAPI_MAX_BYTES = 524_288_000  # 500 MB cap for the downloaded audio file
_HUNTAPI_DEFAULT_TIMEOUT = 900    # seconds to wait for the download job
_HUNTAPI_POLL_START = 3.0
_HUNTAPI_POLL_MAX = 30.0


def _huntapi_key() -> str:
    return os.environ.get("HUNTAPI_API_KEY", "").strip()


def _huntapi_timeout() -> float:
    raw = os.environ.get("GRAPHIFY_HUNTAPI_TIMEOUT", "").strip()
    if not raw:
        return float(_HUNTAPI_DEFAULT_TIMEOUT)
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"GRAPHIFY_HUNTAPI_TIMEOUT must be a number of seconds, got {raw!r}") from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"GRAPHIFY_HUNTAPI_TIMEOUT must be a positive, finite number of seconds, got {raw!r}")
    return value


def _huntapi_error_detail(exc: urllib.error.HTTPError) -> str:
    """Return the API's error message from an HTTP error body, if any."""
    try:
        body = exc.read(65_536)
        message = json.loads(body).get("error")
    except Exception:
        return ""
    return f": {message}" if isinstance(message, str) and message else ""


def _huntapi_request(method: str, path: str, key: str, body: dict | None = None) -> dict:
    """Call the HuntAPI JSON API. The key travels in the x-api-key header only."""
    from graphify.security import _build_opener

    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"x-api-key": key, "Accept": "application/json", "User-Agent": "graphify"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(_HUNTAPI_BASE + path, data=data, method=method, headers=headers)
    try:
        with _build_opener().open(req, timeout=30) as resp:
            raw = resp.read(1_048_576)
    except urllib.error.HTTPError as exc:
        hint = " (check HUNTAPI_API_KEY)" if exc.code == 401 else ""
        hint = " (insufficient HuntAPI credits)" if exc.code == 402 else hint
        raise RuntimeError(
            f"HuntAPI {method} {path} failed: HTTP {exc.code}{_huntapi_error_detail(exc)}{hint}"
        ) from None
    try:
        payload = json.loads(raw or b"{}")
    except ValueError as exc:
        raise RuntimeError(f"HuntAPI {method} {path} returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"HuntAPI {method} {path} returned an unexpected payload")
    return payload


def _huntapi_wait(job_id: str, key: str) -> dict:
    """Poll a HuntAPI job until it reaches a terminal status or the timeout passes."""
    deadline = time.monotonic() + _huntapi_timeout()
    interval = _HUNTAPI_POLL_START
    last_status = None
    while True:
        job = _huntapi_request("GET", f"/v1/jobs/{urllib.parse.quote(job_id, safe='')}", key)
        status = job.get("status")
        if status in _HUNTAPI_TERMINAL:
            return job
        if status != last_status:
            print(f"  HuntAPI job {job_id}: {status or 'Queued'}", flush=True)
            last_status = status
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(
                f"HuntAPI job {job_id} still {status or 'pending'} after "
                f"{_huntapi_timeout():.0f}s (raise GRAPHIFY_HUNTAPI_TIMEOUT to wait longer)"
            )
        time.sleep(min(interval, remaining))
        interval = min(interval * 1.5, _HUNTAPI_POLL_MAX)


def _huntapi_save(file_url: str, output_dir: Path, stem: str) -> Path:
    """Stream the finished audio file to output_dir/<stem><ext>, size-capped."""
    from graphify.security import _build_opener, validate_url

    validate_url(file_url)
    ext = Path(urllib.parse.urlparse(file_url).path).suffix.lower()
    if ext not in _HUNTAPI_AUDIO_EXTS:
        ext = ".mp3"
    dest = output_dir / f"{stem}{ext}"
    part = output_dir / f"{stem}{ext}.part"
    req = urllib.request.Request(file_url, headers={"User-Agent": "graphify"})
    total = 0
    try:
        with _build_opener().open(req, timeout=60) as resp, open(part, "wb") as fh:
            while True:
                chunk = resp.read(65_536)
                if not chunk:
                    break
                total += len(chunk)
                if total > _HUNTAPI_MAX_BYTES:
                    raise OSError(
                        f"HuntAPI audio file exceeds the {_HUNTAPI_MAX_BYTES // 1_048_576} MB limit"
                    )
                fh.write(chunk)
        os.replace(part, dest)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return dest


def _download_audio_huntapi(url: str, output_dir: Path, stem: str, key: str) -> Path:
    """Download the audio of *url* through HuntAPI and return the saved file."""
    print(f"  downloading audio via HuntAPI: {url[:80]} ...", flush=True)
    submitted = _huntapi_request("POST", "/v1/audio/download", key, {"query": url})
    job_id = submitted.get("job_id")
    if not isinstance(job_id, str) or not job_id:
        raise RuntimeError("HuntAPI did not return a job_id for the audio download")
    job = _huntapi_wait(job_id, key)
    raw_result = job.get("result")
    result: dict = raw_result if isinstance(raw_result, dict) else {}
    file_url = result.get("response")
    if job.get("status") != "CompletedJob" or job.get("success") is False or not isinstance(file_url, str) or not file_url:
        reason = job.get("error") or result.get("error") or job.get("status") or "no file returned"
        raise RuntimeError(f"HuntAPI could not download {url!r}: {reason}")
    return _huntapi_save(file_url, output_dir, stem)


def build_whisper_prompt(god_nodes: list[dict]) -> str:
    """Build a domain hint for Whisper from god nodes extracted from the corpus.

    Formats the top god node labels into a topic string for Whisper.
    The coding agent (Claude Code, Codex, etc.) generates the actual one-sentence
    domain hint from these labels and passes it via GRAPHIFY_WHISPER_PROMPT or
    as initial_prompt — no separate API call needed here.
    """
    if not god_nodes:
        return _FALLBACK_PROMPT

    override = os.environ.get("GRAPHIFY_WHISPER_PROMPT")
    if override:
        return override

    labels = [n.get("label", "") for n in god_nodes[:10] if n.get("label")]
    if not labels:
        return _FALLBACK_PROMPT

    topics = ", ".join(labels[:5])
    return f"Technical discussion about {topics}. Use proper punctuation and paragraph breaks."


def transcribe(
    video_path: Path | str,
    output_dir: Path | None = None,
    initial_prompt: str | None = None,
    force: bool = False,
) -> Path:
    """Transcribe a video/audio file or URL to a .txt transcript.

    If video_path is a URL, audio is downloaded first via yt-dlp.
    Returns the path to the saved transcript file.
    Uses cached transcript if it exists unless force=True.

    initial_prompt: domain hint for Whisper (built from corpus god nodes).
    force: re-transcribe even if transcript already exists.
    """
    out_dir = Path(output_dir) if output_dir else Path(_TRANSCRIPTS_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)

    if is_url(str(video_path)):
        audio_path = download_audio(str(video_path), out_dir / "downloads")
    else:
        audio_path = Path(video_path)

    transcript_path = out_dir / (audio_path.stem + ".txt")
    if transcript_path.exists() and not force:
        return transcript_path

    WhisperModel = _get_whisper()
    model_name = _model_name()
    prompt = initial_prompt or _FALLBACK_PROMPT

    print(f"  transcribing {audio_path.name} (model={model_name}) ...", flush=True)
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    segments, info = model.transcribe(
        str(audio_path),
        beam_size=5,
        initial_prompt=prompt,
    )

    lines = [segment.text.strip() for segment in segments if segment.text.strip()]
    transcript = "\n".join(lines)

    transcript_path.write_text(transcript, encoding="utf-8")
    lang = info.language if hasattr(info, "language") else "unknown"
    print(f"  transcript saved -> {transcript_path} (lang={lang}, {len(lines)} segments)")
    return transcript_path


def transcribe_all(
    video_files: list[str],
    output_dir: Path | None = None,
    initial_prompt: str | None = None,
) -> list[str]:
    """Transcribe a list of video/audio files or URLs, return paths to transcript .txt files.

    Already-transcribed files are returned from cache instantly.
    initial_prompt is shared across all files — built once from corpus god nodes.
    """
    if not video_files:
        return []

    transcript_paths = []
    for vf in video_files:
        try:
            t = transcribe(vf, output_dir, initial_prompt=initial_prompt)
            transcript_paths.append(str(t))
        except Exception as exc:
            print(f"  warning: could not transcribe {vf}: {exc}")
    return transcript_paths
