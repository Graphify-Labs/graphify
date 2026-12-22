from __future__ import annotations

import subprocess
from pathlib import Path
from unittest import mock

import pytest

from graphify.cli import _clone_repo


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://github.com/../escape",
        "https://github.com/owner/..",
        "https://github.com/owner/.",
        "file:///tmp/github.com/owner/repo",
        "https://evil.example/github.com/owner/repo",
        "ssh://untrusted.example/github.com/owner/repo",
        "ext::sh -c touch% /tmp/pwned github.com/owner/repo",
    ],
)
def test_clone_repo_rejects_traversal_and_non_github_urls(
    bad_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with mock.patch.object(subprocess, "run") as run_mock:
        with pytest.raises(SystemExit) as exc:
            _clone_repo(bad_url)
        assert exc.value.code == 1
        run_mock.assert_not_called()


@pytest.mark.parametrize(
    ("url", "expected_git_url", "expected_rel"),
    [
        ("https://github.com/Graphify-Labs/graphify", "https://github.com/Graphify-Labs/graphify.git", ("Graphify-Labs", "graphify")),
        ("https://www.github.com/Graphify-Labs/graphify", "https://www.github.com/Graphify-Labs/graphify.git", ("Graphify-Labs", "graphify")),
        ("http://github.com/Graphify-Labs/graphify", "http://github.com/Graphify-Labs/graphify.git", ("Graphify-Labs", "graphify")),
        ("https://github.com/vercel/next.js.git", "https://github.com/vercel/next.js.git", ("vercel", "next.js")),
        ("git@github.com:Graphify-Labs/graphify.git", "git@github.com:Graphify-Labs/graphify.git", ("Graphify-Labs", "graphify")),
        ("ssh://git@github.com/a/b", "ssh://git@github.com/a/b.git", ("a", "b")),
        ("ssh://github.com/a/b", "ssh://github.com/a/b.git", ("a", "b")),
        ("github.com:a/b", "github.com:a/b.git", ("a", "b")),
        ("https://TOKEN@github.com/a/b", "https://TOKEN@github.com/a/b.git", ("a", "b")),
    ],
)
def test_clone_repo_accepts_valid_github_urls(
    url: str,
    expected_git_url: str,
    expected_rel: tuple[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
    with mock.patch.object(subprocess, "run", return_value=ok) as run_mock:
        dest = _clone_repo(url)
    expected_dest = (tmp_path / ".graphify" / "repos" / expected_rel[0] / expected_rel[1]).resolve()
    assert dest == expected_dest
    run_mock.assert_called_once_with(
        ["git", "clone", "--depth", "1", "--", expected_git_url, str(expected_dest)],
        capture_output=True,
        text=True,
    )


def test_clone_repo_keeps_symlinked_cache_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    owner_dir = tmp_path / ".graphify" / "repos" / "a"
    owner_dir.parent.mkdir(parents=True)
    owner_dir.symlink_to(elsewhere, target_is_directory=True)
    ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
    with mock.patch.object(subprocess, "run", return_value=ok):
        dest = _clone_repo("https://github.com/a/b")
    assert dest == owner_dir / "b"
