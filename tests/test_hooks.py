"""Tests for hooks.py - git hook install/uninstall."""
import os
import shutil
import subprocess
import sys
import textwrap
from types import SimpleNamespace
from pathlib import Path
import pytest
from graphify.hooks import (
    install, uninstall, status, _hooks_dir, _HOOK_MARKER, _CHECKOUT_MARKER, _MERGE_HOOK_MARKER,
    _REWRITE_HOOK_MARKER, _WORKTREE_GUARD, _TOPLEVEL_ANCHOR,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _with_repo_pythonpath(env: dict[str, str]) -> dict[str, str]:
    current = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(REPO_ROOT) if not current else str(REPO_ROOT) + os.pathsep + current
    return env


def _make_git_repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    return tmp_path


def test_install_creates_hook(tmp_path):
    repo = _make_git_repo(tmp_path)
    result = install(repo)
    hook = repo / ".git" / "hooks" / "post-commit"
    assert hook.exists()
    assert _HOOK_MARKER in hook.read_text()
    assert "installed" in result


def test_install_is_executable(tmp_path):
    repo = _make_git_repo(tmp_path)
    install(repo)
    hook = repo / ".git" / "hooks" / "post-commit"
    if os.name == "nt":
        assert hook.read_text(encoding="utf-8").startswith("#!/bin/sh\n")
    else:
        assert hook.stat().st_mode & 0o111  # executable bit set


def test_install_idempotent(tmp_path):
    repo = _make_git_repo(tmp_path)
    install(repo)
    result = install(repo)
    assert "already installed" in result
    # marker appears only once
    hook = repo / ".git" / "hooks" / "post-commit"
    assert hook.read_text().count(_HOOK_MARKER) == 1


def test_install_appends_to_existing_hook(tmp_path):
    repo = _make_git_repo(tmp_path)
    hook = repo / ".git" / "hooks" / "post-commit"
    hook.write_text("#!/bin/bash\necho existing\n")
    hook.chmod(0o755)
    install(repo)
    content = hook.read_text()
    assert "existing" in content
    assert _HOOK_MARKER in content


def test_uninstall_removes_hook(tmp_path):
    repo = _make_git_repo(tmp_path)
    install(repo)
    result = uninstall(repo)
    hook = repo / ".git" / "hooks" / "post-commit"
    assert not hook.exists()
    assert "removed" in result.lower()


def test_uninstall_no_hook(tmp_path):
    repo = _make_git_repo(tmp_path)
    result = uninstall(repo)
    assert "nothing to remove" in result


def test_status_installed(tmp_path):
    repo = _make_git_repo(tmp_path)
    install(repo)
    result = status(repo)
    assert "installed" in result


def test_status_not_installed(tmp_path):
    repo = _make_git_repo(tmp_path)
    result = status(repo)
    assert "not installed" in result


def test_no_git_repo_raises(tmp_path):
    with pytest.raises(RuntimeError, match="No git repository"):
        install(tmp_path / "not_a_repo")


def test_install_creates_post_checkout_hook(tmp_path):
    repo = _make_git_repo(tmp_path)
    install(repo)
    hook = repo / ".git" / "hooks" / "post-checkout"
    assert hook.exists()
    assert _CHECKOUT_MARKER in hook.read_text()


def test_install_post_checkout_is_executable(tmp_path):
    repo = _make_git_repo(tmp_path)
    install(repo)
    hook = repo / ".git" / "hooks" / "post-checkout"
    if os.name == "nt":
        assert hook.read_text(encoding="utf-8").startswith("#!/bin/sh\n")
    else:
        assert hook.stat().st_mode & 0o111


def test_uninstall_removes_post_checkout_hook(tmp_path):
    repo = _make_git_repo(tmp_path)
    install(repo)
    uninstall(repo)
    hook = repo / ".git" / "hooks" / "post-checkout"
    assert not hook.exists()


def test_install_creates_post_merge_hook(tmp_path):
    # #2418: a merge hook is needed to heal a symbol the union merge driver
    # resurrects on one side of a merge, since nothing else ever
    # re-extracts that file's nodes unless it is touched again.
    repo = _make_git_repo(tmp_path)
    install(repo)
    hook = repo / ".git" / "hooks" / "post-merge"
    assert hook.exists()
    assert _MERGE_HOOK_MARKER in hook.read_text()


def test_install_post_merge_is_executable(tmp_path):
    repo = _make_git_repo(tmp_path)
    install(repo)
    hook = repo / ".git" / "hooks" / "post-merge"
    if os.name == "nt":
        assert hook.read_text(encoding="utf-8").startswith("#!/bin/sh\n")
    else:
        assert hook.stat().st_mode & 0o111


def test_uninstall_removes_post_merge_hook(tmp_path):
    repo = _make_git_repo(tmp_path)
    install(repo)
    uninstall(repo)
    hook = repo / ".git" / "hooks" / "post-merge"
    assert not hook.exists()


def test_status_shows_both_hooks(tmp_path):
    repo = _make_git_repo(tmp_path)
    install(repo)
    result = status(repo)
    assert "post-commit" in result
    assert "post-checkout" in result
    assert result.count("installed") >= 2


def test_status_shows_post_merge_hook(tmp_path):
    repo = _make_git_repo(tmp_path)
    install(repo)
    result = status(repo)
    assert "post-merge: installed" in result

    uninstall(repo)
    result = status(repo)
    assert "post-merge: not installed" in result


def test_install_creates_post_rewrite_hook(tmp_path):
    # #4490: git runs post-rewrite once when a rebase (or pull --rebase) finishes;
    # post-commit skips every replayed commit, so nothing else rebuilds after one.
    repo = _make_git_repo(tmp_path)
    install(repo)
    hook = repo / ".git" / "hooks" / "post-rewrite"
    assert hook.exists()
    assert _REWRITE_HOOK_MARKER in hook.read_text()


def test_install_post_rewrite_is_executable(tmp_path):
    repo = _make_git_repo(tmp_path)
    install(repo)
    hook = repo / ".git" / "hooks" / "post-rewrite"
    if os.name == "nt":
        assert hook.read_text(encoding="utf-8").startswith("#!/bin/sh\n")
    else:
        assert hook.stat().st_mode & 0o111


def test_uninstall_removes_post_rewrite_hook(tmp_path):
    repo = _make_git_repo(tmp_path)
    install(repo)
    uninstall(repo)
    assert not (repo / ".git" / "hooks" / "post-rewrite").exists()


def test_status_shows_post_rewrite_hook(tmp_path):
    repo = _make_git_repo(tmp_path)
    install(repo)
    assert "post-rewrite: installed" in status(repo)

    uninstall(repo)
    assert "post-rewrite: not installed" in status(repo)


def test_install_appends_to_a_user_post_rewrite_hook_and_uninstall_keeps_it(tmp_path):
    repo = _make_git_repo(tmp_path)
    hook = repo / ".git" / "hooks" / "post-rewrite"
    hook.write_text("#!/bin/sh\necho 'user rewrite hook'\n", encoding="utf-8")
    hook.chmod(0o755)

    assert "appended to existing post-rewrite hook" in install(repo)
    content = hook.read_text(encoding="utf-8")
    assert "echo 'user rewrite hook'" in content
    assert _REWRITE_HOOK_MARKER in content

    uninstall(repo)
    content = hook.read_text(encoding="utf-8")
    assert "echo 'user rewrite hook'" in content
    assert _REWRITE_HOOK_MARKER not in content



def test_hooks_dir_resolves_relative_git_hooks_path(tmp_path, monkeypatch):
    repo = _make_git_repo(tmp_path)

    def fake_run(*args, **kwargs):
        return SimpleNamespace(returncode=0, stdout=".git/hooks\n")

    monkeypatch.setattr("subprocess.run", fake_run)

    assert _hooks_dir(repo) == (repo / ".git" / "hooks").resolve()


def test_hooks_dir_rejects_multiline_git_output(tmp_path, monkeypatch):
    repo = _make_git_repo(tmp_path)

    def fake_run(*args, **kwargs):
        return SimpleNamespace(returncode=0, stdout="--path-format=absolute\n.git/hooks\n")

    monkeypatch.setattr("subprocess.run", fake_run)

    assert _hooks_dir(repo) == repo / ".git" / "hooks"
    assert not (repo / "--path-format=absolute\n.git").exists()


def test_hooks_dir_accepts_absolute_git_hooks_path(tmp_path, monkeypatch):
    repo = _make_git_repo(tmp_path)
    hooks = tmp_path / "actual-hooks"

    def fake_run(*args, **kwargs):
        return SimpleNamespace(returncode=0, stdout=f"{hooks}\n")

    monkeypatch.setattr("subprocess.run", fake_run)

    assert _hooks_dir(repo) == hooks.resolve()

def test_hook_skips_head_on_exe():
    """Hook script must skip shebang extraction for .exe binaries (Windows)."""
    from graphify.hooks import _PYTHON_DETECT
    assert "*.exe) _SHEBANG=" in _PYTHON_DETECT or '*.exe)' in _PYTHON_DETECT


def test_install_embeds_pinned_interpreter(tmp_path):
    """Hook scripts must embed sys.executable so the hook works without the
    graphify launcher on PATH (uv tool / pipx isolation, #1127).

    When graphify is installed via `uv tool install graphifyy` or `pipx install
    graphifyy`, the interpreter lives in an isolated venv and the launcher is in
    ~/.local/bin.  GUI git clients and CI runners often run with a minimal PATH
    that omits that directory, so `command -v graphify` fails, the python3/python
    fallbacks cannot import graphify (wrong venv), and the hook silently exits 0.
    Pinning sys.executable at install time makes the hook work regardless of PATH.
    """
    import re, sys
    repo = _make_git_repo(tmp_path)
    install(repo)
    commit_hook = (repo / ".git" / "hooks" / "post-commit").read_text()
    checkout_hook = (repo / ".git" / "hooks" / "post-checkout").read_text()
    # Compute the sanitized value the same way install() does.
    expected = sys.executable if not re.search(r"[^a-zA-Z0-9/_.@:\\-]", sys.executable) else ""
    if expected:
        assert expected in commit_hook, "sanitized sys.executable missing from post-commit"
        assert expected in checkout_hook, "sanitized sys.executable missing from post-checkout"
    # The placeholder must be fully substituted -- no __PINNED_PYTHON__ left.
    assert "__PINNED_PYTHON__" not in commit_hook, "placeholder not substituted in post-commit"
    assert "__PINNED_PYTHON__" not in checkout_hook, "placeholder not substituted in post-checkout"


def test_install_fallback_is_loud_not_silent(tmp_path):
    """The detection fallback must emit a message to stderr rather than bare exit 0.

    A silent no-op (the pre-fix behaviour) leaves the user with no indication
    that the hook ran but found nothing, making the bug extremely hard to diagnose.
    """
    from graphify.hooks import _PYTHON_DETECT
    assert "could not locate" in _PYTHON_DETECT, (
        "fallback branch must print a diagnostic message; bare 'exit 0' is silent and unhelpful"
    )


def test_hook_check_no_additionalContext(tmp_path):
    """graphify hook-check must not emit additionalContext — Codex Desktop rejects it."""
    import sys
    out = tmp_path / "graphify-out"
    out.mkdir()
    (out / "graph.json").write_text("{}", encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-m", "graphify", "hook-check"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""


# ── #1161: background rebuild must not rely on nohup (missing on Git for Windows) ──

import ast  # noqa: E402
import re  # noqa: E402

from graphify.hooks import (  # noqa: E402
    _HOOK_SCRIPT,
    _CHECKOUT_SCRIPT,
    _MERGE_SCRIPT,
    _REWRITE_SCRIPT,
    _REBUILD_BODY_COMMIT,
    _REBUILD_BODY_CHECKOUT,
    _detached_launch,
)

_HOOK_SCRIPTS = [
    ("post-commit", _HOOK_SCRIPT),
    ("post-checkout", _CHECKOUT_SCRIPT),
    ("post-merge", _MERGE_SCRIPT),
    ("post-rewrite", _REWRITE_SCRIPT),
]
SHEBANG_ARGUMENT_STRIP = '_SHEBANG="${_SHEBANG%% *}"'
INTERPRETER_GUARD_ARGUMENT_STRIP = 'PYTHON="${PYTHON%% *}"'
SHEBANG_PREFIX_STRIP = "sed 's/^#![[:space:]]*//'"
DESTRUCTIVE_SHEBANG_PREFIX_STRIP = "tr -d '#!'"
GRAPHIFY_PYTHON_MARKER = Path("graphify-out/.graphify_python")
ENV_SPLIT_SHEBANG_PREFIX = "#!/usr/bin/env -S "
CORRUPTED_INTERPRETER_MARKER = "corrupted"
FALLBACK_INTERPRETER_MARKER = "fallback"
PATH_CONTROLLED_INTERPRETER_MARKER = "path-controlled"
SHEBANG_PROBE_SOURCES = (
    "hook",
    "shell/posix.md",
    "shell/interpreter-guard-posix.md",
    "core/aider.md",
    "core/devin.md",
)
WINDOWS_SHAPED_SHEBANG_PATHS = ("C:/bin/python", r"C:\bin\python", r"\\server\python")


@pytest.mark.parametrize("name,script", _HOOK_SCRIPTS)
def test_hooks_do_not_use_nohup(name, script):
    """Git for Windows' bundled shell ships no `nohup`/`setsid`, so the old
    `nohup ... &` launch died with 'nohup: command not found' and the rebuild
    silently never ran (#1161). The generated hooks must not reference either."""
    assert "nohup" not in script, f"{name} still references nohup (#1161)"
    assert "setsid" not in script, f"{name} still references setsid (#1161)"
    assert "disown" not in script, f"{name} still uses disown (#1161)"


@pytest.mark.parametrize("name,script", _HOOK_SCRIPTS)
def test_hooks_use_cross_platform_detach(name, script):
    """The replacement detaches via Python: start_new_session on POSIX and
    CREATE_NO_WINDOW|CREATE_NEW_PROCESS_GROUP on Windows (#1161 / #2253)."""
    assert "subprocess.Popen" in script
    assert "start_new_session=True" in script, f"{name} missing POSIX detach"
    assert "0x08000000" in script, f"{name} missing Windows CREATE_NO_WINDOW flag"
    assert "0x00000200" in script, f"{name} missing CREATE_NEW_PROCESS_GROUP flag"


@pytest.mark.parametrize("name,script", _HOOK_SCRIPTS)
def test_hooks_limit_windows_workers_by_default(name, script):
    """Git for Windows/MSYS hooks can expose fragile pipe handles to spawned
    ProcessPoolExecutor children. Hook-triggered rebuilds should default to one
    worker there, while still allowing explicit user overrides."""
    assert '[ -n "${WINDIR:-}" ] || [ -n "${MSYSTEM:-}" ]' in script
    assert 'export GRAPHIFY_MAX_WORKERS="${GRAPHIFY_MAX_WORKERS:-1}"' in script


def _launcher_payload(script: str) -> str:
    """Extract the `python -c "<payload>"` the hook hands to GRAPHIFY_PYTHON.

    The launcher is the only `-c` invocation whose body begins with
    `import os, subprocess, sys` (the interpreter-detection probes in
    _PYTHON_DETECT use `-c "$_GFY_PROBE"`)."""
    m = re.search(r'-c "(import os, subprocess, sys.*?)"\n', script, re.DOTALL)
    assert m, "launcher payload not found"
    return m.group(1)


@pytest.mark.parametrize("name,script", _HOOK_SCRIPTS)
def test_launcher_payload_is_shell_quote_safe(name, script):
    """The launcher is carried inside a shell double-quoted `-c "..."` argument,
    so it must contain no characters the shell would interpret there: an
    unescaped double-quote, $, backtick or backslash would corrupt the hook."""
    payload = _launcher_payload(script)
    for bad in ('"', "$", "`", "\\"):
        assert bad not in payload, f"{name} launcher payload contains unsafe {bad!r}"


@pytest.mark.parametrize("name,script", _HOOK_SCRIPTS)
def test_launcher_and_rebuild_body_are_valid_python(name, script):
    """Both the launcher and the rebuild body it re-executes must parse, so a
    quoting slip can't ship a hook that crashes the moment git fires it."""
    payload = _launcher_payload(script)
    ast.parse(payload)  # launcher itself
    inner = re.search(r"_src = '''(.*?)'''", payload, re.DOTALL)
    assert inner, f"{name}: embedded rebuild body not found"
    ast.parse(inner.group(1))  # the detached child's source


def test_rebuild_bodies_are_shell_quote_safe():
    """The shared rebuild bodies are embedded verbatim into the launcher, so they
    too must avoid characters unsafe inside a shell double-quoted argument."""
    for body in (_REBUILD_BODY_COMMIT, _REBUILD_BODY_CHECKOUT):
        for bad in ('"', "$", "`", "\\"):
            assert bad not in body
        assert "'''" not in body  # would terminate the launcher's _src literal


@pytest.mark.parametrize(
    "name,body",
    [("post-commit", _REBUILD_BODY_COMMIT), ("post-checkout", _REBUILD_BODY_CHECKOUT)],
)
def test_rebuild_bodies_read_graphify_root(name, body):
    """The rebuild must honour the persisted scan root rather than hardcoding the
    repo top (#1173). Both bodies read <output-dir>/.graphify_root and pass the
    recovered root to _rebuild_code instead of the bare Path('.')."""
    assert ".graphify_root" in body, f"{name} ignores .graphify_root (#1173)"
    # The output dir is resolved from GRAPHIFY_OUT at hook-run time, not hardcoded
    # to graphify-out/, so a renamed output dir is still found (#1423).
    assert "GRAPHIFY_OUT" in body, f"{name} ignores the GRAPHIFY_OUT override (#1423)"
    # The recovered root is what gets rebuilt, not a hardcoded cwd.
    assert "_rebuild_code(_root" in body, f"{name} does not pass the recovered root"
    # Quote-safe inside the shell-double-quoted launcher: single quotes only.
    # `utf-8-sig` rather than `utf-8` so a Windows PowerShell 5.1 BOM cannot ride
    # into the path (#3028); the codec is a no-op on a BOM-less marker.
    assert "read_text(encoding='utf-8-sig')" in body, f"{name} root read is not single-quoted"


def test_rebuild_bodies_with_graphify_root_are_valid_python():
    """The .graphify_root snippet must parse so a quoting slip can't ship a hook
    that crashes the moment git fires it (#1173)."""
    for body in (_REBUILD_BODY_COMMIT, _REBUILD_BODY_CHECKOUT):
        ast.parse(body)


def _extract_root_resolution(body: str) -> str:
    """Pull the `.graphify_root` -> `_root` snippet out of a rebuild body, so a
    test can execute the shipped logic itself rather than a hand copy that could
    quietly drift from it."""
    match = re.search(r"(    _root = Path\('\.'\).*?)\n    _rebuild_code\(", body, re.DOTALL)
    assert match, "root resolution snippet not found"
    return textwrap.dedent(match.group(1))


@pytest.mark.parametrize(
    "name,body",
    [("post-commit", _REBUILD_BODY_COMMIT), ("post-checkout", _REBUILD_BODY_CHECKOUT)],
)
def test_rebuild_bodies_reject_an_out_of_repo_graphify_root(name, body, tmp_path, monkeypatch):
    """#3265: `.graphify_root` sits inside graphify-out/, a directory the
    documented team workflow says to commit, so its contents are checkout
    controlled. Without a bound, a value planted there by a malicious fork or PR
    (an absolute path outside the repository) would steer the rebuild -- and so
    what gets read, and what gets written into the same committed graphify-out/
    -- to wherever the checkout names, not the repository the hook was installed
    into. The recovered root must stay inside the working tree the hook actually
    runs from."""
    repo = tmp_path / "repo"
    outside = tmp_path / "outside"
    (repo / "graphify-out").mkdir(parents=True)
    outside.mkdir()
    (repo / "graphify-out" / ".graphify_root").write_text(str(outside), encoding="utf-8")
    monkeypatch.chdir(repo)
    ns = {"Path": Path, "os": os}
    exec(compile(_extract_root_resolution(body), "<rebuild_body>", "exec"), ns)
    assert ns["_root"].resolve() == repo.resolve(), f"{name} honoured an out-of-repo root"


@pytest.mark.parametrize(
    "name,body",
    [("post-commit", _REBUILD_BODY_COMMIT), ("post-checkout", _REBUILD_BODY_CHECKOUT)],
)
def test_rebuild_bodies_honour_an_in_repo_graphify_root(name, body, tmp_path, monkeypatch):
    """The legitimate case the #3265 guard must not break: a subdirectory-scoped
    root (#1173) is still recovered."""
    repo = tmp_path / "repo"
    (repo / "graphify-out").mkdir(parents=True)
    (repo / "backend").mkdir()
    (repo / "graphify-out" / ".graphify_root").write_text("backend", encoding="utf-8")
    monkeypatch.chdir(repo)
    ns = {"Path": Path, "os": os}
    exec(compile(_extract_root_resolution(body), "<rebuild_body>", "exec"), ns)
    assert ns["_root"].resolve() == (repo / "backend").resolve(), f"{name} lost the scoped root"


@pytest.mark.parametrize(
    "name,body",
    [("post-commit", _REBUILD_BODY_COMMIT), ("post-checkout", _REBUILD_BODY_CHECKOUT)],
)
def test_rebuild_bodies_treat_blank_graphify_out_as_default(name, body, tmp_path):
    """A set-but-empty GRAPHIFY_OUT must resolve to graphify-out/ like every other
    reader (paths._out_from_env), not to the repo root, or the hook misses
    .graphify_root. Runs in a fresh process because the hook reads the value
    when graphify.paths is first imported."""
    repo = tmp_path / "repo"
    (repo / "graphify-out").mkdir(parents=True)
    (repo / "backend").mkdir()
    (repo / "graphify-out" / ".graphify_root").write_text("backend", encoding="utf-8")
    script = (
        "import os\nfrom pathlib import Path\n"
        + _extract_root_resolution(body)
        + "\nprint(_root.resolve())\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=repo,
        env={**os.environ, "GRAPHIFY_OUT": ""},
        capture_output=True,
        text=True,
        check=True,
    )
    assert Path(result.stdout.strip()) == (repo / "backend").resolve(), f"{name} ignored graphify-out/"


@pytest.mark.skipif(sys.platform == "win32", reason="symlink setup differs on Windows")
@pytest.mark.parametrize(
    "name,body",
    [("post-commit", _REBUILD_BODY_COMMIT), ("post-checkout", _REBUILD_BODY_CHECKOUT)],
)
def test_rebuild_bodies_survive_a_graphify_root_symlink_loop(name, body, tmp_path, monkeypatch):
    """A committed `.graphify_root` naming a path that resolves through a
    symlink loop (two symlinks pointing at each other) must fall back to the
    repo top rather than let `Path.resolve()`'s RuntimeError escape the #3265
    guard uncaught -- the guard's own `except OSError` doesn't catch it, since
    a symlink loop is a RuntimeError on this platform, not an OSError."""
    repo = tmp_path / "repo"
    (repo / "graphify-out").mkdir(parents=True)
    (repo / "loop_a").symlink_to(repo / "loop_b")
    (repo / "loop_b").symlink_to(repo / "loop_a")
    (repo / "graphify-out" / ".graphify_root").write_text("loop_a", encoding="utf-8")
    monkeypatch.chdir(repo)
    ns = {"Path": Path, "os": os}
    exec(compile(_extract_root_resolution(body), "<rebuild_body>", "exec"), ns)
    assert ns["_root"].resolve() == repo.resolve(), f"{name} did not fall back on a symlink loop"


@pytest.mark.parametrize(
    "name,body",
    [("post-commit", _REBUILD_BODY_COMMIT), ("post-checkout", _REBUILD_BODY_CHECKOUT)],
)
def test_rebuild_bodies_arm_a_timeout_without_sigalrm(name, body):
    """Windows has no signal.SIGALRM, so the #791 rebuild timeout never armed
    there at all (#2148). The fallback has to sit in the else-branch of the
    SIGALRM check rather than merely appear somewhere in the body, so that a
    watchdog firing unconditionally or on every platform still fails here."""
    fallbacks = [
        node.orelse
        for node in ast.walk(ast.parse(body))
        if isinstance(node, ast.If) and "'SIGALRM'" in ast.dump(node.test) and node.orelse
    ]
    assert fallbacks, f"{name} has no else-branch for the missing-SIGALRM case (#2148)"
    dumped = "".join(ast.dump(stmt) for stmt in fallbacks[0])
    assert "attr='Timer'" in dumped, f"{name} fallback does not arm a threading.Timer (#2148)"
    assert "attr='_exit'" in dumped, f"{name} fallback does not kill the stuck rebuild (#2148)"
    # The fallback logs the timeout itself, because os._exit skips the except
    # handler that reports it on the SIGALRM path. Its prefix has to match the
    # rest of the body, or the same event reads differently per platform.
    prefixes = set(re.findall(r"print\(f'\[([a-z ]+)\]", body))
    assert len(prefixes) == 1, f"{name} mixes log prefixes {sorted(prefixes)} (#2148)"


@pytest.mark.parametrize(
    "name,body",
    [("post-commit", _REBUILD_BODY_COMMIT), ("post-checkout", _REBUILD_BODY_CHECKOUT)],
)
def test_rebuild_bodies_kill_children_before_os_exit(name, body):
    """os._exit() terminates only the rebuild process itself, not any
    ProcessPoolExecutor worker it spawned for a large corpus -- os._exit skips
    every cleanup path, including the pool's own context-manager shutdown, so a
    worker mid-task at the moment the watchdog fires is orphaned (reparented to
    PID 1 on POSIX) and keeps running, unsupervised, for as long as whatever it
    was doing takes. A worker stuck in catastrophic regex backtracking (the
    exact shape #3341 fixed) has been observed surviving 2.5 days that way. The
    watchdog owns no reference to the pool object (it fires on a separate timer
    thread, unrelated to whichever stack frame currently holds the pool), but
    multiprocessing.active_children() enumerates every live worker process
    regardless of which thread asks, so the fallback kills them by SIGKILL
    (not terminate/SIGTERM, which a process stuck in a C-level call like
    regex backtracking never gets a chance to act on) before exiting itself."""
    fallbacks = [
        node.orelse
        for node in ast.walk(ast.parse(body))
        if isinstance(node, ast.If) and "'SIGALRM'" in ast.dump(node.test) and node.orelse
    ]
    assert fallbacks, f"{name} has no else-branch for the missing-SIGALRM case"
    dumped = "".join(ast.dump(stmt) for stmt in fallbacks[0])
    assert "attr='active_children'" in dumped, (
        f"{name} fallback does not enumerate live workers before exiting (#3341 follow-up)"
    )
    assert "attr='kill'" in dumped, (
        f"{name} fallback does not SIGKILL orphaned workers before exiting (#3341 follow-up)"
    )
    # The kill loop must run BEFORE os._exit, not after (dead code) or replacing
    # it (the rebuild process itself still has to exit on timeout). _bail's body
    # is a straight-line statement list (no branching), so statement POSITION is
    # execution order -- unlike ast.walk's traversal, which is breadth-first and
    # would visit os._exit's Call node (a direct child of a top-level Expr)
    # before a Call nested one level deeper inside the for loop's body, even
    # though the for loop is written, and runs, first.
    bail_def = next(
        n for n in ast.walk(ast.parse(body))
        if isinstance(n, ast.FunctionDef) and n.name == "_bail"
    )
    def _stmt_index_calling(attr: str) -> int:
        for i, stmt in enumerate(bail_def.body):
            if any(
                isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == attr
                for n in ast.walk(stmt)
            ):
                return i
        raise AssertionError(f"{name}: no statement in _bail calls .{attr}(...)")
    assert _stmt_index_calling("active_children") < _stmt_index_calling("_exit"), (
        f"{name} kills workers after os._exit instead of before"
    )


@pytest.mark.parametrize(
    "name,body",
    [("post-commit", _REBUILD_BODY_COMMIT), ("post-checkout", _REBUILD_BODY_CHECKOUT)],
)
def test_sigalrm_handler_kills_children_before_raising(name, body):
    """The no-SIGALRM fallback killing children before os._exit is not enough:
    on POSIX, where SIGALRM IS available, a TimeoutError raised while the main
    thread is waiting inside the ProcessPoolExecutor with-block propagates
    straight through that block's own __exit__, which calls
    shutdown(wait=True) and blocks until every worker exits -- forever, for a
    worker stuck in a C-level call the alarm firing does nothing to stop
    (reproduced: a worker in an unconditional loop left the process still
    running 15s after a 2s alarm). The except TimeoutError handler is never
    reached, so the timeout provides no bound at all in that case. Killing
    workers INSIDE the signal handler, before it raises, means shutdown has
    nothing left to wait for by the time the exception reaches it."""
    handler_def = next(
        n for n in ast.walk(ast.parse(body))
        if isinstance(n, ast.FunctionDef) and n.name == "_sigalrm_bail"
    )
    dumped = "".join(ast.dump(stmt) for stmt in handler_def.body)
    assert "attr='active_children'" in dumped, (
        f"{name} SIGALRM handler does not enumerate live workers (#3397 follow-up)"
    )
    assert "attr='kill'" in dumped, (
        f"{name} SIGALRM handler does not SIGKILL workers (#3397 follow-up)"
    )

    def _stmt_index_calling(attr: str) -> int:
        for i, stmt in enumerate(handler_def.body):
            if any(
                isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == attr
                for n in ast.walk(stmt)
            ):
                return i
        raise AssertionError(f"{name}: no statement in _sigalrm_bail calls .{attr}(...)")
    kill_idx = _stmt_index_calling("kill")
    raise_idx = next(
        i for i, stmt in enumerate(handler_def.body) if isinstance(stmt, ast.Raise)
    )
    assert kill_idx < raise_idx, (
        f"{name} raises TimeoutError before killing workers, defeating the fix"
    )
    # signal.signal must be wired to this handler, not still the old inline
    # lambda that only threw the exception.
    assert re.search(r"signal\.signal\(signal\.SIGALRM,\s*_sigalrm_bail\)", body), (
        f"{name} does not register _sigalrm_bail as the SIGALRM handler"
    )


def test_detached_launch_targets_graphify_python():
    """The launcher must run via the resolved $GRAPHIFY_PYTHON, not a bare
    `python`, so it uses the same interpreter the detection block selected."""
    snippet = _detached_launch(_REBUILD_BODY_COMMIT)
    assert snippet.startswith('"$GRAPHIFY_PYTHON" -c "')
    assert "nohup" not in snippet


def test_installed_hooks_contain_no_nohup(tmp_path):
    """End-to-end: the files written to .git/hooks must be nohup-free (#1161)."""
    repo = _make_git_repo(tmp_path)
    install(repo)
    for name in ("post-commit", "post-checkout"):
        text = (repo / ".git" / "hooks" / name).read_text(encoding="utf-8")
        assert "nohup" not in text, f"installed {name} still references nohup"
        assert "start_new_session=True" in text


# ── #1385: reject Windows-style hooks paths instead of creating a junk dir ───

def _set_hookspath(repo: Path, value: str) -> None:
    subprocess.run(["git", "-C", str(repo), "config", "--local", "core.hooksPath", value],
                   check=True, capture_output=True)


@pytest.mark.parametrize("winpath", [
    r"C:\Users\u\repo\.git\hooks",
    r"c:/Users/u/.git/hooks",
    r"D:\hooks",
    r"some\back\slashed\path",
])
def test_windows_hookspath_rejected_no_junk_dir_on_posix(tmp_path, monkeypatch, winpath):
    """A Windows-style core.hooksPath must raise (loud failure), not silently
    create a backslash-named junk directory and report success on POSIX/WSL (#1385)."""
    monkeypatch.setattr("graphify.hooks.os.name", "posix")
    repo = _make_git_repo(tmp_path)
    _set_hookspath(repo, winpath)
    with pytest.raises(RuntimeError, match="Windows path"):
        install(repo)
    # no junk directory got created anywhere under the repo
    junk = [p for p in repo.rglob("*") if "\\" in p.name or p.name.startswith(("C:", "c:", "D:"))]
    assert junk == [], f"junk dir created: {junk}"


def test_posix_custom_hookspath_still_works(tmp_path):
    """A legitimate POSIX core.hooksPath (Husky-style) must still install."""
    repo = _make_git_repo(tmp_path)
    _set_hookspath(repo, ".husky")
    msg = install(repo)
    assert "post-commit" in msg
    assert (repo / ".husky" / "post-commit").exists()


def test_hookspath_outside_repo_falls_back_to_default(tmp_path, capsys):
    """#3869: an absolute core.hooksPath outside the repo must not be created.

    The setting lives in local git config (a zip of .git can carry it; a clone
    does not). hook install used to mkdir that path and write post-commit there.
    """
    repo = _make_git_repo(tmp_path / "repo")
    outside = tmp_path / "outside"
    _set_hookspath(repo, str(outside))
    msg = install(repo)
    err = capsys.readouterr().err
    assert "refusing hooks path" in err
    assert not outside.exists()
    assert (repo / ".git" / "hooks" / "post-commit").exists()
    assert (repo / ".git" / "hooks" / "post-checkout").exists()
    assert ".git" in msg and "hooks" in msg


def test_hookspath_relative_escape_falls_back_to_default(tmp_path, capsys):
    """#3869: a relative core.hooksPath that resolves outside the repo is refused."""
    repo = _make_git_repo(tmp_path / "repo")
    _set_hookspath(repo, "../escaped")
    _hooks_dir(repo)
    err = capsys.readouterr().err
    assert "refusing hooks path" in err
    assert not (tmp_path / "escaped").exists()
    assert _hooks_dir(repo) == (repo / ".git" / "hooks").resolve()


def test_linked_worktree_keeps_its_default_hooks_dir(tmp_path):
    """A linked worktree's hooks live under the common git dir, outside the
    worktree root. That default must still be used when core.hooksPath is unset."""
    main = tmp_path / "main"
    main.mkdir()
    subprocess.run(["git", "init", str(main)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(main), "config", "user.email", "t@example.com"],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(main), "config", "user.name", "t"],
                   check=True, capture_output=True)
    (main / "f").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(main), "add", "f"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(main), "commit", "-m", "x"],
                   check=True, capture_output=True)
    wt = tmp_path / "wt"
    subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", str(wt), "-b", "wt"],
                   check=True, capture_output=True)
    expected = subprocess.run(
        ["git", "-C", str(wt), "rev-parse", "--git-path", "hooks"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    got = _hooks_dir(wt)
    assert got == (wt / expected).resolve()
    assert _is_within_repo_git(got, main)
    assert not (wt / ".git" / "hooks").exists()


def _is_within_repo_git(hooks: Path, main: Path) -> bool:
    try:
        hooks.resolve().relative_to((main / ".git").resolve())
    except ValueError:
        return False
    return True


def test_linked_worktree_hooks_dir_under_non_ascii_path(tmp_path, monkeypatch):
    """git prints paths as UTF-8. Decoding them with the Windows locale codec
    pointed hook install at a mangled copy of the path."""
    main = tmp_path / "café" / "main"
    main.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(main)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(main), "-c", "user.email=t@example.com", "-c", "user.name=t",
         "commit", "-q", "--allow-empty", "-m", "x"],
        check=True, capture_output=True,
    )
    wt = tmp_path / "café" / "wt"
    subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", str(wt), "-b", "wt"],
                   check=True, capture_output=True)

    real_run = subprocess.run

    def cp1252_locale_run(*args, **kwargs):
        if kwargs.get("text") and kwargs.get("encoding") is None:
            kwargs["encoding"] = "cp1252"
        return real_run(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", cp1252_locale_run)
    assert _hooks_dir(wt) == (main / ".git" / "hooks").resolve()
    assert not (tmp_path / "café".encode("utf-8").decode("cp1252")).exists()


def test_default_hooks_dir_unaffected(tmp_path):
    """No core.hooksPath -> normal .git/hooks install, no rejection."""
    repo = _make_git_repo(tmp_path)
    install(repo)
    assert (repo / ".git" / "hooks" / "post-commit").exists()


# ── foreground hook cost: probes must be cheap and quiet ─────────────────────

def test_probes_use_find_spec_not_full_import():
    """`python -c "import graphify"` executes the FULL package import — 10s+ on a
    cold cache or AV-scanned site-packages — and could run up to four times
    synchronously before the detached launch even started, so every commit
    stalled for tens of seconds. Probes must locate the package with
    importlib.util.find_spec (no execution); the detached rebuild still reports
    a broken install loudly in its log."""
    from graphify.hooks import _PYTHON_DETECT
    assert '-c "import graphify"' not in _PYTHON_DETECT, (
        "interpreter probe still imports the full package in the hook foreground"
    )
    assert "find_spec" in _PYTHON_DETECT


def test_shebang_read_is_null_byte_safe():
    """On Windows, `command -v graphify` can return the launcher path WITHOUT its
    .exe suffix, so the `*.exe)` guard misses and the shebang probe reads a
    BINARY: the shell then warns 'ignored null byte in input' on every commit and
    the extracted garbage always falls through to the slow fallbacks. The read
    must strip NULs before the command substitution sees them."""
    from graphify.hooks import _PYTHON_DETECT
    assert "tr -d '\\000'" in _PYTHON_DETECT, "shebang read is not NUL-safe"


def test_probe_prefers_sibling_python_exe_on_windows_layouts():
    """pip on Windows puts Scripts/graphify(.exe) beside ..\\python.exe (or
    .\\python.exe in a venv). Resolving that directly beats shebang-parsing a
    binary launcher — and works whether or not command -v kept the suffix."""
    from graphify.hooks import _PYTHON_DETECT
    assert "/../python.exe" in _PYTHON_DETECT
    assert "/python.exe" in _PYTHON_DETECT


# ── #2852: interpreter resolution under uv tool installs ───────────────────

def _detect_run(tmp_path, home, stub_bin, env_extra=None):
    """Run the emitted _PYTHON_DETECT under a real sh in a controlled
    environment — dead pin, no .graphify_python, an unparseable launcher first
    on PATH, and a python3 that cannot import graphify (#2852's uv-tool
    Windows machine reproduced on POSIX) — and report what GRAPHIFY_PYTHON
    resolved to. Behavior of the emitted script, not the source string
    (per the #2126/#2641 convention)."""
    from graphify.hooks import _PYTHON_DETECT
    script = tmp_path / "detect_run.sh"
    script.write_text(
        _PYTHON_DETECT + '\necho "RESOLVED=$GRAPHIFY_PYTHON"\n',
        encoding="utf-8", newline="\n",
    )
    env = dict(os.environ)
    env["HOME"] = str(home)
    env.pop("UV_TOOL_DIR", None)
    # The emitted detector prefers an active virtualenv. A contributor running
    # `uv run pytest` has VIRTUAL_ENV pointing at the project .venv, which masks
    # the uv-tool layout this machine fixture constructs (repo rule: tests must
    # not depend on the contributor's ambient environment).
    for key in ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH", "CONDA_PREFIX"):
        env.pop(key, None)
    if env_extra:
        env.update(env_extra)
    # Keep the ambient PATH out too: `uv run pytest` puts the project .venv
    # ahead of the system directories, so the detector would adopt it before
    # reaching the uv-tool env this fixture is about.
    env["PATH"] = str(stub_bin) + os.pathsep + os.defpath
    return subprocess.run(
        ["sh", script.name], capture_output=True, text=True,
        cwd=str(tmp_path), env=env,
    )


def _broken_uv_machine(tmp_path):
    """#2852's machine: the only graphify-importable python lives in the uv
    tool venv; the launcher on PATH is a binary trampoline reached WITHOUT its
    .exe suffix (Git-Bash command -v); ambient python3 cannot import graphify.
    Returns (home, stub_bin)."""
    home = tmp_path / "home"
    stub_bin = tmp_path / "stubbin"
    stub_bin.mkdir(parents=True)
    launcher = stub_bin / "graphify"
    launcher.write_bytes(b"MZ\x90\x00\x03" + bytes(range(60)))
    launcher.chmod(0o755)
    # Ambient pythons answer the probe with "no module named graphify" —
    # under uv tool install no system python can see the isolated venv (#2852).
    for name in ("python3", "python"):
        py = stub_bin / name
        py.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
        py.chmod(0o755)
    return home, stub_bin


def _tool_venv(home, tool, rel, ok):
    """Create a fake uv tool env python under <home>/.local/share/uv/tools;
    ok=False simulates a venv without graphify (the probe must reject it)."""
    py = home / ".local" / "share" / "uv" / "tools" / tool / rel
    py.parent.mkdir(parents=True, exist_ok=True)
    py.write_text(
        "#!/bin/sh\nexit 0\n" if ok else "#!/bin/sh\nexit 1\n",
        encoding="utf-8", newline="\n",
    )
    py.chmod(0o755)
    return py


@pytest.mark.skipif(shutil.which("sh") is None, reason="sh required to run emitted probe chain")
def test_uv_tool_env_rescues_hook_when_pin_and_launcher_fail(tmp_path):
    """#2852: `uv tool install` puts graphify in an isolated venv no ambient
    python can import, and on Windows the launcher is a binary trampoline with
    no shebang to parse. With the pin dead (git-template hooks, a pin rejected
    by the allowlist, or a venv moved by an upgrade), every earlier probe
    missed and the hook no-op'd with only a warning. The uv tool-env scan must
    adopt the venv whose python passes the probe — and keep walking past
    sibling tool envs that do not (glob order puts aaa-tool first)."""
    home, stub_bin = _broken_uv_machine(tmp_path)
    other = _tool_venv(home, "aaa-plain-tool", "bin/python", ok=False)
    mine = _tool_venv(home, "graphifyy", "bin/python", ok=True)
    res = _detect_run(tmp_path, home, stub_bin)
    assert res.returncode == 0, res.stderr
    # sh may print an MSYS-style path on Windows, so compare the home-relative tail
    resolved = [ln for ln in res.stdout.splitlines() if ln.startswith("RESOLVED=")]
    assert [ln.endswith(mine.relative_to(home).as_posix()) for ln in resolved] == [True], res.stdout + res.stderr
    assert other.relative_to(home).as_posix() not in res.stdout
    assert "could not locate" not in res.stderr


@pytest.mark.skipif(shutil.which("sh") is None or os.name == "nt",
                    reason="sh required; a sh-script named python.exe only execs on POSIX")
def test_uv_tool_env_honors_uv_tool_dir_and_windows_layout(tmp_path):
    """UV_TOOL_DIR overrides the default location, and the Windows layout
    (`<tool>\\Scripts\\python.exe`) is scanned too — the reporter's exact
    machine (#2852)."""
    home, stub_bin = _broken_uv_machine(tmp_path)
    tools = tmp_path / "custom-tools"
    py = tools / "graphifyy" / "Scripts" / "python.exe"
    py.parent.mkdir(parents=True)
    py.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
    py.chmod(0o755)
    res = _detect_run(tmp_path, home, stub_bin, env_extra={"UV_TOOL_DIR": str(tools)})
    assert res.returncode == 0, res.stderr
    assert f"RESOLVED={py}" in res.stdout, res.stdout + res.stderr


@pytest.mark.skipif(shutil.which("sh") is None, reason="sh required to run emitted probe chain")
def test_uv_tool_env_without_graphify_still_fails_loudly(tmp_path):
    """The scan must not adopt a tool env whose python lacks graphify; the
    chain still ends in the loud 'could not locate' warning on stderr — never
    a bare silent exit (#2852's diagnosis ask)."""
    home, stub_bin = _broken_uv_machine(tmp_path)
    _tool_venv(home, "aaa-tool", "bin/python", ok=False)
    res = _detect_run(tmp_path, home, stub_bin)
    assert "could not locate" in res.stderr
    # the sentinel must NOT print: the chain exited at the warning
    assert res.stdout == ""


@pytest.mark.skipif(shutil.which("sh") is None, reason="sh required to run emitted probe chain")
def test_shebang_parse_requires_leading_hash_bang(tmp_path):
    """The launcher read must gate on a leading '#!': a non-script launcher
    whose first line merely NAMES a working python must not be adopted as the
    interpreter. Pre-gate code parsed any first line, so trampoline bytes
    (and here, a decoy path) reached the shebang parse (#2852)."""
    home, stub_bin = _broken_uv_machine(tmp_path)
    mine = _tool_venv(home, "graphifyy", "bin/python", ok=True)
    decoy = stub_bin / "fakepy"
    decoy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
    decoy.chmod(0o755)
    launcher = stub_bin / "graphify"
    launcher.write_text(
        f"{decoy}\nnot a script — the first line just names a python\n",
        encoding="utf-8", newline="\n",
    )
    launcher.chmod(0o755)
    res = _detect_run(tmp_path, home, stub_bin)
    assert res.returncode == 0, res.stderr
    resolved = [ln for ln in res.stdout.splitlines() if ln.startswith("RESOLVED=")]
    assert [ln.endswith(mine.relative_to(home).as_posix()) for ln in resolved] == [True], res.stdout + res.stderr
    assert "fakepy" not in res.stdout


def test_uv_tool_probe_present_in_emitted_detect():
    """Static companion to the runtime tests above (same convention as the
    NUL-safe read): the emitted chain must scan uv tool envs and honor
    UV_TOOL_DIR."""
    from graphify.hooks import _PYTHON_DETECT
    assert "UV_TOOL_DIR" in _PYTHON_DETECT
    assert '"$HOME/.local/share/uv/tools"' in _PYTHON_DETECT
    assert '"$HOME/AppData/Roaming/uv/tools"' in _PYTHON_DETECT


def _extract_case_pattern(marker: str) -> str:
    """Pull the `*[!...]*` glob portion of a real case arm out of _PYTHON_DETECT
    by a unique anchor, so tests run against the emitted text, not a copy."""
    from graphify.hooks import _PYTHON_DETECT
    for line in _PYTHON_DETECT.splitlines():
        if marker in line:
            return line.strip().split(")")[0]
    raise AssertionError(f"case arm containing {marker!r} not found in _PYTHON_DETECT")


def _sh_single_quote(value: str) -> str:
    """Render ``value`` as a shell single-quoted literal (no expansion at all)."""
    return "'" + value.replace("'", "'\\''") + "'"


def _shell_verdict(pattern: str, candidate: str, tmp_path) -> str:
    """Run one `case` arm against ``candidate`` in a real bash, and report which
    branch matched.

    BOTH the pattern and the candidate are baked into a script FILE; neither
    transits argv. On Windows there is no execve, so ``subprocess`` joins argv
    into one command string and bash.exe's MSYS runtime re-parses it — which
    strips backslashes, expands `$IFS`, and *executes* `` `id` `` / `$(id)`
    before the case statement ever runs. Every value here is either a shell
    metacharacter payload or a backslash path, i.e. exactly what that layer
    destroys, so the old `bash -c ... , "_", candidate` form compared bash's
    verdict on a string that was no longer the one under test (#2641).

    Baking them in also matches production: the hook is a script file, and the
    value being tested is already sitting in a shell variable by the time the
    allowlist runs.
    """
    script = tmp_path / "case_test.sh"
    script.write_text(
        f"CANDIDATE={_sh_single_quote(candidate)}\n"
        f'case "$CANDIDATE" in\n'
        f"  {pattern}) echo REJECTED ;;\n"
        f"  *) echo ACCEPTED ;;\n"
        f"esac\n",
        encoding="utf-8",
        newline="\n",
    )
    # Invoke by bare filename from cwd: a Windows absolute path in argv would
    # hit the same backslash mangling the script contents just avoided.
    result = subprocess.run(
        ["bash", script.name],
        capture_output=True, text=True, cwd=str(tmp_path),
    )
    # Fail loudly on a malformed case snippet instead of returning "" and
    # producing a confusing ACCEPTED/REJECTED mismatch downstream.
    assert result.returncode == 0, (
        f"bash exited {result.returncode} for pattern {pattern!r}: {result.stderr.strip()}"
    )
    verdict = result.stdout.strip()
    assert verdict in ("ACCEPTED", "REJECTED"), (
        f"harness produced no verdict for {candidate!r}: {result.stdout!r}"
    )
    return verdict


def _assert_harness_can_reject(pattern: str, tmp_path) -> None:
    """Control for the ACCEPT assertions below.

    An ACCEPTED verdict only means something if this pattern is capable of
    saying REJECTED. When the candidate never reaches bash intact, every input
    falls through to `*)` and the accept tests pass while testing nothing —
    which is how #2126's regression guard sat green on Windows while providing
    zero coverage.
    """
    assert _shell_verdict(pattern, "foo;rm -rf /", tmp_path) == "REJECTED", (
        f"pattern {pattern!r} rejects nothing, so an ACCEPTED verdict proves "
        f"nothing — the harness is vacuous (#2641)"
    )


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required to exercise emitted glob")
@pytest.mark.parametrize("winpath", [
    r"C:\Users\u\.venv\Scripts\python.exe",
    r"C:\Python311\python.exe",
])
def test_file_path_allowlist_accepts_windows_backslash_path(winpath, tmp_path):
    """#2126: the .graphify_python FILE allowlist must accept real Windows paths
    at actual shell runtime. Old pattern rejected them due to bash bracket-escape."""
    pattern = _extract_case_pattern('_FROM_FILE=""')
    _assert_harness_can_reject(pattern, tmp_path)
    assert _shell_verdict(pattern, winpath, tmp_path) == "ACCEPTED", (
        f"Windows path {winpath!r} rejected by file-path allowlist at shell runtime"
    )


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required to exercise emitted glob")
@pytest.mark.parametrize("shebang_path", [
    r"C:\Users\u\.venv\Scripts\python.exe",
])
def test_shebang_allowlist_accepts_windows_backslash_path(shebang_path, tmp_path):
    """#2126: the shebang-parsed launcher allowlist had no `:` or `\\` at all, so
    any Windows-style shebang path was unconditionally emptied. Must ACCEPT now."""
    pattern = _extract_case_pattern('GRAPHIFY_PYTHON="" ;;')
    _assert_harness_can_reject(pattern, tmp_path)
    assert _shell_verdict(pattern, shebang_path, tmp_path) == "ACCEPTED", (
        f"Windows shebang path {shebang_path!r} rejected by launcher allowlist"
    )


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required to exercise emitted glob")
@pytest.mark.parametrize("dangerous", ["foo;rm -rf /", "foo`id`", "foo$(id)", "foo$IFS"])
def test_python_detect_allowlists_still_reject_shell_metacharacters(dangerous, tmp_path):
    """Guard against a naive fix (backslash right before `]`) that forms a
    `:`-to-`\\` range admitting `;`, backtick, `$`. Both allowlists must reject."""
    for marker in ('_FROM_FILE=""', 'GRAPHIFY_PYTHON="" ;;'):
        pattern = _extract_case_pattern(marker)
        assert _shell_verdict(pattern, dangerous, tmp_path) == "REJECTED", (
            f"{marker} allowlist wrongly accepted dangerous input {dangerous!r}"
        )


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required to exercise emitted glob")
@pytest.mark.parametrize("payload", [
    r"C:\Users\u\.venv\Scripts\python.exe",   # backslashes get stripped by argv
    "foo$IFS",                                 # expands to "foo" — an ALLOWED value
    "foo`id`",                                 # command substitution actually RUNS
])
def test_shell_verdict_delivers_the_payload_bash_unmodified(payload, tmp_path):
    """The harness must hand bash the exact bytes under test (#2641).

    This is the root cause rather than the symptom: when the payload is mangled
    in transit, the allowlist tests grade bash's answer to a different question.
    `foo$IFS` is the sharpest case — through argv it arrives as `foo`, which the
    allowlist legitimately ACCEPTS, so an injection test reports a false alarm
    while a backslash path never gets tested at all.
    """
    script = tmp_path / "echo_payload.sh"
    script.write_text(
        f"CANDIDATE={_sh_single_quote(payload)}\nprintf %s \"$CANDIDATE\"\n",
        encoding="utf-8", newline="\n",
    )
    result = subprocess.run(
        ["bash", script.name], capture_output=True, text=True, cwd=str(tmp_path),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == payload, (
        f"bash saw {result.stdout!r}, not {payload!r} — the payload was rewritten "
        f"in transit, so any verdict about it is meaningless"
    )


@pytest.mark.parametrize("name,script", _HOOK_SCRIPTS)
def test_hooks_reuse_git_dir_from_env(name, script):
    """git exports GIT_DIR to hooks, so the rev-parse fallback should only run
    when the script is invoked by hand — each extra git exec costs 1s+ on
    AV-scanned Windows machines and lands in the commit's foreground."""
    # A script that never reads $GIT_DIR (post-rewrite) has no rev-parse fallback to guard.
    assert "GIT_DIR=${GIT_DIR:-" in script or "$GIT_DIR" not in script, (
        f"{name} always re-runs git rev-parse"
    )


@pytest.mark.parametrize("name,script", _HOOK_SCRIPTS)
def test_hooks_honor_skip_env(name, script):
    """GRAPHIFY_SKIP_HOOK=1 must suppress BOTH hooks. post-checkout previously
    lacked the check, so the var stopped commit rebuilds but not branch-switch
    ones (#1809)."""
    assert '[ "${GRAPHIFY_SKIP_HOOK:-0}" = "1" ] && exit 0' in script, (
        f"{name} does not honor GRAPHIFY_SKIP_HOOK"
    )


def test_checkout_hook_skips_same_head_noop_at_runtime():
    """`git checkout -b` with no start point reports a branch switch (flag=1) but
    passes identical PREV/NEW heads, so the rebuild must short-circuit (#2421).
    Prove BEHAVIOR by running the real emitted script under sh up to the guard
    with a sentinel, not by matching the source string (per the #2126/#2641
    convention that static assertions provided zero coverage)."""
    from graphify.hooks import _CHECKOUT_SCRIPT
    guard = '[ "$PREV_HEAD" = "$NEW_HEAD" ] && exit 0'
    assert guard in _CHECKOUT_SCRIPT, "guard missing from the checkout script"
    # Real script through the same-head guard, then a sentinel — stops before the
    # graphify-out check / detached launch so nothing is actually rebuilt.
    # The block runs inside a subshell (#2986); close it after the sentinel.
    prefix = _CHECKOUT_SCRIPT.split(guard)[0] + guard + "\necho RAN\n)\n"

    def run(prev, new, flag):
        # sh -c CMD name arg1 arg2 arg3  ->  $0=name $1=prev $2=new $3=flag
        return subprocess.run(["sh", "-c", prefix, "hook", prev, new, flag],
                              capture_output=True, text=True)

    # branch switch (flag=1), SAME head -> short-circuit, sentinel not reached
    assert "RAN" not in run("abc123", "abc123", "1").stdout
    # branch switch (flag=1), DIFFERENT head -> falls through to the sentinel
    assert "RAN" in run("abc123", "def456", "1").stdout
    # file checkout (flag != 1) -> skips at the earlier BRANCH_SWITCH guard
    assert "RAN" not in run("abc123", "def456", "0").stdout


@pytest.mark.parametrize("name,script", _HOOK_SCRIPTS)
def test_hooks_skip_linked_worktrees(name, script):
    """Both hooks must short-circuit in a linked worktree (git-dir != common-dir),
    and must compare ABSOLUTE paths so the primary checkout (where --git-common-dir
    is the relative ".git") is not false-positived and wrongly skipped (#1809, #1806)."""
    assert script.count("_GFY_GITDIR=") == 1, f"{name} guard not present exactly once"
    assert "git rev-parse --git-common-dir" in script
    # absolute-normalized compare, not a raw string compare of git output
    assert 'cd "$(git rev-parse --git-dir 2>/dev/null)" 2>/dev/null && pwd' in script
    assert '[ "$_GFY_GITDIR" != "$_GFY_COMMONDIR" ]' in script


def _worktree_guard_snippet() -> str:
    from graphify.hooks import _WORKTREE_GUARD
    return _WORKTREE_GUARD + "echo RAN\n"


def test_worktree_guard_runs_on_primary_skips_linked(tmp_path):
    """End-to-end against a real `git worktree`: the guard falls through on the
    primary checkout and exits early inside a linked worktree (#1809, #1806)."""
    if shutil.which("git") is None:  # pragma: no cover
        pytest.skip("git not available")
    primary = tmp_path / "primary"
    primary.mkdir()

    def _git(*args, cwd):
        subprocess.run(["git", *args], cwd=cwd, check=True,
                       capture_output=True, text=True)

    _git("init", "-q", ".", cwd=primary)
    _git("config", "user.email", "t@t.co", cwd=primary)
    _git("config", "user.name", "t", cwd=primary)
    (primary / "a.txt").write_text("x")
    _git("add", "-A", cwd=primary)
    _git("commit", "-qm", "init", cwd=primary)
    linked = tmp_path / "linked"
    _git("worktree", "add", "-q", str(linked), "-b", "feature", cwd=primary)

    snippet = _worktree_guard_snippet()
    r_primary = subprocess.run(["sh", "-c", snippet], cwd=primary,
                               capture_output=True, text=True)
    r_linked = subprocess.run(["sh", "-c", snippet], cwd=linked,
                              capture_output=True, text=True)
    assert "RAN" in r_primary.stdout, "guard wrongly skipped the primary checkout"
    assert "RAN" not in r_linked.stdout, "guard failed to skip the linked worktree"


@pytest.mark.parametrize("name,script", _HOOK_SCRIPTS)
def test_hooks_anchor_to_the_top_level_after_the_worktree_guard(name, script):
    """Every hook cds to the checkout's top level before anything reads
    graphify-out/ or launches the rebuild (#3258), and does so after the
    worktree guard, whose _GFY_GITDIR/_GFY_COMMONDIR it reuses."""
    from graphify.hooks import _TOPLEVEL_ANCHOR, _WORKTREE_GUARD
    assert script.count(_TOPLEVEL_ANCHOR) == 1, f"{name} anchor not present exactly once"
    assert script.index(_WORKTREE_GUARD) < script.index(_TOPLEVEL_ANCHOR)
    # The cheap "is there a graph here?" early exits may stay ahead of it: at
    # worst they skip a rebuild. Choosing the interpreter and launching the
    # rebuild (which reads .graphify_root) must not.
    code = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
    anchor_at = code.index(_TOPLEVEL_ANCHOR.splitlines()[0])
    for later in ("GRAPHIFY_PYTHON", "_rebuild_code"):
        assert anchor_at < code.index(later), f"{name} uses {later} before anchoring"


def test_toplevel_anchor_runs_from_the_top_when_git_starts_the_hook_in_a_subdir(tmp_path):
    """End-to-end against a real repo (#3258): with GIT_DIR exported and no
    GIT_WORK_TREE, git runs hooks in the caller's cwd and `--show-toplevel`
    echoes that subdirectory. The anchored snippet must still run at the
    repository top, keep later git calls working, and leave a linked worktree
    to the guard."""
    if shutil.which("git") is None:  # pragma: no cover
        pytest.skip("git not available")
    primary = tmp_path / "primary"
    primary.mkdir()

    def _git(*args, cwd):
        subprocess.run(["git", *args], cwd=cwd, check=True,
                       capture_output=True, text=True)

    _git("init", "-q", ".", cwd=primary)
    _git("config", "user.email", "t@t.co", cwd=primary)
    _git("config", "user.name", "t", cwd=primary)
    (primary / "a.txt").write_text("x")
    _git("add", "-A", cwd=primary)
    _git("commit", "-qm", "init", cwd=primary)
    sub = primary / ".claude" / "worktrees"
    sub.mkdir(parents=True)
    linked = sub / "wt1"
    _git("worktree", "add", "-q", str(linked), "-b", "feature", cwd=primary)

    from graphify.hooks import _TOPLEVEL_ANCHOR, _WORKTREE_GUARD
    snippet = (_WORKTREE_GUARD + _TOPLEVEL_ANCHOR
               + 'git rev-parse --verify -q HEAD >/dev/null && echo GIT_OK\n'
               + ': > anchored.txt\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    cases = [
        ("top", primary, {}),
        ("subdir", sub, {}),
        ("subdir+GIT_DIR", sub, {"GIT_DIR": "../../.git"}),
    ]
    for label, cwd, extra in cases:
        r = subprocess.run(["sh", "-c", snippet], cwd=cwd, env={**env, **extra},
                           capture_output=True, text=True)
        assert (primary / "anchored.txt").exists(), f"{label}: did not run at the top ({r.stderr})"
        assert not (sub / "anchored.txt").exists(), f"{label}: ran in the subdirectory"
        assert "GIT_OK" in r.stdout, f"{label}: git broke after the cd ({r.stderr})"
        (primary / "anchored.txt").unlink()

    r = subprocess.run(["sh", "-c", snippet], cwd=linked, env=env,
                       capture_output=True, text=True)
    assert not (linked / "anchored.txt").exists() and not (primary / "anchored.txt").exists(), \
        "the linked worktree must still be skipped by the guard"


# ── #1907: duplicate keys in .git/config must not trigger spurious warnings ──

def _append_duplicate_config_entries(repo: Path) -> None:
    """Append git-legal duplicate keys/sections (as VS Code writes them)."""
    cfg = repo / ".git" / "config"
    cfg.write_text(
        cfg.read_text(encoding="utf-8")
        + '[remote "origin"]\n'
        + "\tfetch = +refs/heads/*:refs/remotes/origin/*\n"
        + "\tfetch = +refs/heads/*:refs/remotes/origin/*\n"
        + "[core]\n"
        + "\tignorecase = true\n",
        encoding="utf-8",
    )


def test_hooks_dir_no_warning_on_duplicate_config_keys(tmp_path, capsys):
    """git legally allows duplicate keys and repeated sections in .git/config;
    a strict configparser raised DuplicateOptionError/DuplicateSectionError and
    printed a spurious 'could not read core.hooksPath' warning on every hook
    command (#1907). _hooks_dir must resolve cleanly with no stderr noise."""
    repo = _make_git_repo(tmp_path)
    _append_duplicate_config_entries(repo)
    d = _hooks_dir(repo)
    err = capsys.readouterr().err
    assert "could not read core.hooksPath" not in err
    assert d == (repo / ".git" / "hooks").resolve()


def test_hooks_dir_duplicate_config_keys_honor_custom_hookspath(tmp_path, capsys):
    """With duplicate keys present, a custom core.hooksPath must still be
    honored (no fall-through to .git/hooks) and no warning printed (#1907)."""
    repo = _make_git_repo(tmp_path)
    _set_hookspath(repo, ".husky")
    _append_duplicate_config_entries(repo)
    d = _hooks_dir(repo)
    err = capsys.readouterr().err
    assert "could not read core.hooksPath" not in err
    assert d == (repo / ".husky").resolve()


# ── #1902: hook install must register the graph.json union merge driver ─────

def test_install_registers_merge_driver(tmp_path):
    """install() must set merge.graphify.* via git config and add the
    .gitattributes line that README/CHANGELOG 0.7.0 document (#1902)."""
    repo = _make_git_repo(tmp_path)
    result = install(repo)
    res = subprocess.run(
        ["git", "-C", str(repo), "config", "--get", "merge.graphify.driver"],
        capture_output=True, text=True,
    )
    assert res.returncode == 0
    driver = res.stdout.strip()
    assert driver
    assert "merge-driver %O %A %B" in driver
    attrs = (repo / ".gitattributes").read_text(encoding="utf-8")
    assert any(
        "graph.json" in line and "merge=graphify" in line
        for line in attrs.splitlines()
    )
    assert "merge driver" in result


def test_install_merge_driver_idempotent(tmp_path):
    """Running install twice must not duplicate the .gitattributes line."""
    repo = _make_git_repo(tmp_path)
    install(repo)
    install(repo)
    lines = (repo / ".gitattributes").read_text(encoding="utf-8").splitlines()
    matches = [l for l in lines if "merge=graphify" in l]
    assert len(matches) == 1


def test_install_preserves_existing_gitattributes(tmp_path):
    """A pre-existing .gitattributes entry must survive install (no clobber)."""
    repo = _make_git_repo(tmp_path)
    (repo / ".gitattributes").write_text("*.png binary\n", encoding="utf-8")
    install(repo)
    content = (repo / ".gitattributes").read_text(encoding="utf-8")
    assert "*.png binary" in content
    assert "merge=graphify" in content


def test_uninstall_removes_merge_driver_keeps_other_attrs(tmp_path):
    """uninstall() must unset merge.graphify.* and remove only the graphify
    .gitattributes line, keeping the file when other entries exist."""
    repo = _make_git_repo(tmp_path)
    (repo / ".gitattributes").write_text("*.png binary\n", encoding="utf-8")
    install(repo)
    uninstall(repo)
    res = subprocess.run(
        ["git", "-C", str(repo), "config", "--get", "merge.graphify.driver"],
        capture_output=True, text=True,
    )
    assert res.returncode != 0
    content = (repo / ".gitattributes").read_text(encoding="utf-8")
    assert "*.png binary" in content
    assert "merge=graphify" not in content


@pytest.mark.parametrize("exe", [
    r"C:\Users\First Last\AppData\Roaming\uv\tools\graphifyy\Scripts\python.exe",
    r"C:\Program Files\Python312\python.exe",
    "/home/first last/.local/share/uv/tools/graphifyy/bin/python",
])
def test_pinned_python_accepts_paths_containing_spaces(exe, monkeypatch):
    """#2166: a space must not empty the pin.

    The install-time allowlist had no space, so `sys.executable` under any Windows
    profile whose name contains one (`C:\\Users\\First Last\\...`, or the very common
    `C:\\Program Files\\...`) was rejected wholesale and the hook shipped `_PINNED=''`.
    Every interpreter probe then failed and each commit no-op'd with the "could not
    locate a Python" warning, so the graph never rebuilt.
    """
    import sys as _sys

    from graphify.hooks import _pinned_python

    monkeypatch.setattr(_sys, "executable", exe)
    assert _pinned_python() == exe, "a path containing a space must still be pinned"


@pytest.mark.parametrize("exe", [
    r"C:\Users\evil\python.exe; rm -rf /",
    "/tmp/py`id`",
    "/tmp/py$(id)",
    "/tmp/py$IFS",
    r"C:\Users\ev'il\python.exe",
    '/tmp/py"quote',
])
def test_pinned_python_still_rejects_shell_metacharacters(exe, monkeypatch):
    """Widening the allowlist for spaces (#2166) must not admit anything that can
    start a substitution, end the single-quoted assignment, or chain a command."""
    import sys as _sys

    from graphify.hooks import _pinned_python

    monkeypatch.setattr(_sys, "executable", exe)
    assert _pinned_python() == "", f"dangerous interpreter path accepted: {exe!r}"


def test_merge_driver_quotes_interpreter_with_spaces(tmp_path, monkeypatch):
    """#2166: git runs the merge driver through a shell, so a pinned path with a
    space has to be quoted or the driver splits into two words and never runs."""
    import subprocess
    import sys as _sys

    from graphify.hooks import install

    exe = r"C:\Users\First Last\AppData\Roaming\uv\tools\graphifyy\Scripts\python.exe"
    repo = _make_git_repo(tmp_path)
    monkeypatch.setattr(_sys, "executable", exe)
    install(repo)

    driver = subprocess.run(
        ["git", "-C", str(repo), "config", "--get", "merge.graphify.driver"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert driver.startswith(f'"{exe}"'), f"interpreter not quoted in merge driver: {driver!r}"
    assert driver.endswith("-m graphify merge-driver %O %A %B")


def test_install_pins_interpreter_path_with_spaces(tmp_path, monkeypatch):
    """#2166 end to end: the emitted hooks must carry the real interpreter, not ''."""
    import sys as _sys

    from graphify.hooks import install

    exe = r"C:\Users\First Last\AppData\Roaming\uv\tools\graphifyy\Scripts\python.exe"
    repo = _make_git_repo(tmp_path)
    monkeypatch.setattr(_sys, "executable", exe)
    install(repo)

    for name in ("post-commit", "post-checkout"):
        script = (repo / ".git" / "hooks" / name).read_text()
        assert f"_PINNED='{exe}'" in script, f"{name} did not pin the spaced interpreter"
        assert "_PINNED=''" not in script, f"{name} pinned an empty interpreter (#2166)"


def test_graphifyrc_parsing(tmp_path):
    """Test 1: .graphifyrc parsing for valid and invalid values."""
    from graphify.hooks import _load_graphifyrc

    rc = tmp_path / ".graphifyrc"
    rc.write_text("# comment\nviz_node_limit=0\n", encoding="utf-8")
    cfg = _load_graphifyrc(tmp_path)
    assert cfg.get("viz_node_limit") == 0

    rc.write_text("viz_node_limit=invalid\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid viz_node_limit"):
        _load_graphifyrc(tmp_path)

    rc.write_text("viz_hulls=false\n", encoding="utf-8")
    assert _load_graphifyrc(tmp_path).get("viz_hulls") is False
    rc.write_text("viz_hulls=true\n", encoding="utf-8")
    assert _load_graphifyrc(tmp_path).get("viz_hulls") is True
    rc.write_text("viz_hulls=maybe\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid viz_hulls"):
        _load_graphifyrc(tmp_path)


def test_no_config_preserves_existing_hook(tmp_path):
    """Test 2: Without .graphifyrc, generated hooks omit GRAPHIFY_VIZ_NODE_LIMIT export."""
    repo = _make_git_repo(tmp_path)
    install(repo)
    commit_hook = (repo / ".git" / "hooks" / "post-commit").read_text()
    checkout_hook = (repo / ".git" / "hooks" / "post-checkout").read_text()
    assert "GRAPHIFY_VIZ_NODE_LIMIT" not in commit_hook
    assert "GRAPHIFY_VIZ_NODE_LIMIT" not in checkout_hook


def test_config_baked_into_generated_hook(tmp_path):
    """Test 3: viz_node_limit from .graphifyrc is baked into both hooks."""
    repo = _make_git_repo(tmp_path)
    (repo / ".graphifyrc").write_text("viz_node_limit=0\n", encoding="utf-8")
    install(repo)

    commit_hook = (repo / ".git" / "hooks" / "post-commit").read_text()
    checkout_hook = (repo / ".git" / "hooks" / "post-checkout").read_text()

    assert 'export GRAPHIFY_VIZ_NODE_LIMIT="${GRAPHIFY_VIZ_NODE_LIMIT:-0}"' in commit_hook
    assert 'export GRAPHIFY_VIZ_NODE_LIMIT="${GRAPHIFY_VIZ_NODE_LIMIT:-0}"' in checkout_hook


def test_baked_viz_limit_yields_to_an_explicit_per_run_override(tmp_path):
    """Persisting the project default must not clobber an explicit per-run
    GRAPHIFY_VIZ_NODE_LIMIT: the baked line uses the `${VAR:-<n>}` default form,
    so an already-set env value wins (mirrors GRAPHIFY_MAX_WORKERS)."""
    repo = _make_git_repo(tmp_path)
    (repo / ".graphifyrc").write_text("viz_node_limit=100\n", encoding="utf-8")
    install(repo)
    commit_hook = (repo / ".git" / "hooks" / "post-commit").read_text()

    # default form, not an unconditional assignment that would override the env
    assert 'export GRAPHIFY_VIZ_NODE_LIMIT="${GRAPHIFY_VIZ_NODE_LIMIT:-100}"' in commit_hook
    assert 'export GRAPHIFY_VIZ_NODE_LIMIT="100"' not in commit_hook
    # prove the shell semantics: an explicit env value survives the export line
    line = 'export GRAPHIFY_VIZ_NODE_LIMIT="${GRAPHIFY_VIZ_NODE_LIMIT:-100}"'
    out = subprocess.run(
        ["sh", "-c", f'GRAPHIFY_VIZ_NODE_LIMIT=7; {line}; echo "$GRAPHIFY_VIZ_NODE_LIMIT"'],
        capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == "7"


def test_status_survives_a_malformed_graphifyrc(tmp_path):
    """A typo in the committed .graphifyrc must not turn the read-only `status`
    diagnostic into a traceback; it reports the problem and continues."""
    repo = _make_git_repo(tmp_path)
    install(repo)
    (repo / ".graphifyrc").write_text("viz_node_limit=not-an-int\n", encoding="utf-8")

    result = status(repo)  # must not raise
    assert "installed" in result


def test_changing_config_updates_existing_hook(tmp_path):
    """Test 4: Re-running install updates existing Graphify hook block with new config."""
    repo = _make_git_repo(tmp_path)
    rc = repo / ".graphifyrc"
    rc.write_text("viz_node_limit=5000\n", encoding="utf-8")
    install(repo)

    rc.write_text("viz_node_limit=0\n", encoding="utf-8")
    result = install(repo)

    assert "updated existing" in result
    commit_hook = (repo / ".git" / "hooks" / "post-commit").read_text()
    assert 'export GRAPHIFY_VIZ_NODE_LIMIT="${GRAPHIFY_VIZ_NODE_LIMIT:-0}"' in commit_hook
    assert 'export GRAPHIFY_VIZ_NODE_LIMIT="${GRAPHIFY_VIZ_NODE_LIMIT:-5000}"' not in commit_hook
    assert commit_hook.count("# graphify-hook-start") == 1


def test_user_hook_content_survives_update(tmp_path):
    """Test 5: User hook content outside graphify markers survives hook update."""
    repo = _make_git_repo(tmp_path)
    hooks_dir = repo / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    post_commit = hooks_dir / "post-commit"
    post_commit.write_text(
        "#!/bin/sh\necho 'user content before'\n"
        "# graphify-hook-start\nold block\n# graphify-hook-end\n"
        "echo 'user content after'\n",
        encoding="utf-8",
    )

    (repo / ".graphifyrc").write_text("viz_node_limit=0\n", encoding="utf-8")
    install(repo)

    content = post_commit.read_text()
    assert "echo 'user content before'" in content
    assert "echo 'user content after'" in content
    assert 'export GRAPHIFY_VIZ_NODE_LIMIT="${GRAPHIFY_VIZ_NODE_LIMIT:-0}"' in content
    assert "old block" not in content


def test_status_reports_configuration(tmp_path):
    """Test 6: graphify hook status exposes configured viz node limit and detects out-of-date hooks."""
    repo = _make_git_repo(tmp_path)
    rc = repo / ".graphifyrc"
    rc.write_text("viz_node_limit=0\n", encoding="utf-8")
    install(repo)

    res = status(repo)
    assert "viz node limit: 0" in res
    assert "(out of date" not in res

    rc.write_text("viz_node_limit=100\n", encoding="utf-8")
    res_outdated = status(repo)
    assert "out of date" in res_outdated
    assert "viz node limit: 100" in res_outdated


def test_both_hooks_configured(tmp_path):
    """Test 7: Verify both post-commit and post-checkout hooks receive the setting."""
    repo = _make_git_repo(tmp_path)
    (repo / ".graphifyrc").write_text("viz_node_limit=42\n", encoding="utf-8")
    install(repo)

    for name in ("post-commit", "post-checkout"):
        hook_text = (repo / ".git" / "hooks" / name).read_text()
        assert 'export GRAPHIFY_VIZ_NODE_LIMIT="${GRAPHIFY_VIZ_NODE_LIMIT:-42}"' in hook_text


@pytest.mark.parametrize(
    "name,body",
    [("post-commit", _REBUILD_BODY_COMMIT), ("post-checkout", _REBUILD_BODY_CHECKOUT)],
)
def test_rebuild_bodies_tolerate_a_bom_in_graphify_root(name, body):
    """The rebuild must survive a marker written by Windows PowerShell 5.1 (#3028).

    `Out-File -Encoding utf8` on 5.1 always writes a UTF-8 BOM, so the path the
    hook reads back begins with U+FEFF. `strip()` does not remove it, and it rode
    straight into a Windows path API: every post-commit rebuild died with
    `WinError 123` while `hook install` / `hook status` still reported success.
    `utf-8-sig` drops an optional BOM and is a no-op on a clean file.
    """
    assert "encoding='utf-8-sig'" in body, (
        f"{name} rebuild body must read .graphify_root BOM-tolerantly"
    )
    assert "encoding='utf-8')" not in body, (
        f"{name} rebuild body still has a BOM-intolerant read"
    )


@pytest.mark.parametrize("exe", [
    "/home/dev/snap/code/259/.local/share/uv/tools/graphifyy/bin/python",
    "/home/dev/snap/code/current/.local/share/uv/tools/graphifyy/bin/python",
    "/root/snap/pycharm-community/42/.local/share/uv/tools/graphifyy/bin/python",
])
def test_pinned_python_refuses_a_rotating_snap_revision(exe, monkeypatch):
    """A pin is only worth writing if it still resolves tomorrow.

    graphify installed from inside a snap-confined editor lives under
    ``~/snap/<app>/<revision>/``. Snap swaps that revision on update and prunes the
    old tree, so the pin dies silently — observed across 15 repositories at once
    when an editor snap moved past revision 259. Every commit then printed "could
    not locate a Python with graphify installed" and the graphs quietly stopped
    tracking the code.

    Empty is the documented safe degradation: the hook falls through to its other
    probes, and the uv-tools probe searches snap homes by glob.
    """
    import sys as _sys

    from graphify.hooks import _pinned_python

    monkeypatch.setattr(_sys, "executable", exe)
    assert _pinned_python() == "", "a path under a rotating snap revision must not be pinned"


def test_pinned_python_still_pins_a_stable_path(monkeypatch):
    """The rotating-prefix rule must not swallow ordinary installs.

    Control for the test above: 'snap' appearing anywhere else in a path — a user
    named snap, a project directory called snap — is not a snap revision tree.
    """
    import sys as _sys

    from graphify.hooks import _pinned_python

    for exe in (
        "/home/dev/.local/share/uv/tools/graphifyy/bin/python",
        "/usr/bin/python3",
        "/home/snap/projects/venv/bin/python",
    ):
        monkeypatch.setattr(_sys, "executable", exe)
        assert _pinned_python() == exe, f"{exe} is stable and must still be pinned"


def test_hook_probes_snap_confined_uv_tool_dirs():
    """The uv-tools probe must look inside snap-confined HOMEs.

    An install made from a snap-confined editor lands in that snap's private HOME.
    Once the hook runs from an ordinary shell, $HOME is the real one, so the plain
    roots never see it — which is what left the pin as the only thing that could
    ever find such an install.
    """
    from graphify.hooks import _HOOK_SCRIPT

    assert '"$HOME"/snap/*/[0-9]*/.local/share/uv/tools' in _HOOK_SCRIPT
    assert '"$HOME"/snap/*/current/.local/share/uv/tools' in _HOOK_SCRIPT


# ── GRAPHIFY_OUT: the shell gates in front of the rebuild must honour it ─────
#
# #1423 moved the Python rebuild bodies onto GRAPHIFY_OUT, but the sh that runs
# BEFORE them still hardcoded graphify-out/: post-checkout exited unless a
# literal graphify-out/ directory existed, and post-commit's "only graph
# artifacts changed" filter only recognised graphify-out/ paths. With the
# documented override (#686) the branch-switch rebuild therefore never launched
# and a commit touching only the renamed output dir triggered a full rebuild.
# Behaviour of the emitted script under a real sh, per the #2126/#2641
# convention, with the launcher stubbed so the test observes whether the hook
# REACHES the launch rather than running a rebuild.

_LAUNCH_LINE = "launching background rebuild"


def _stub_python(tmp_path: Path) -> Path:
    """A 'python' that passes the find_spec probe and swallows the launcher."""
    py = tmp_path / "stubpy"
    py.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
    py.chmod(0o755)
    return py


def _emitted_hook_run(repo: Path, script: str, args: list[str], env_extra: dict[str, str]):
    stub = _stub_python(repo.parent)
    rendered = script.replace("__PINNED_PYTHON__", str(stub)).replace("__VIZ_LIMIT_EXPORT__", "")
    hook = repo.parent / "emitted-hook.sh"
    hook.write_text(rendered, encoding="utf-8", newline="\n")
    env = dict(os.environ)
    env["HOME"] = str(repo.parent / "home")
    for key in ("GIT_DIR", "GRAPHIFY_OUT", "GRAPHIFY_SKIP_HOOK"):
        env.pop(key, None)
    env.update(env_extra)
    return subprocess.run(
        ["sh", str(hook), *args], capture_output=True, text=True, cwd=str(repo), env=env,
    )


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
         "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args],
        check=True, capture_output=True,
    )


def _repo_with_graph_only_commit(tmp_path: Path, out_dir: str) -> Path:
    """Two commits: a source file, then ONLY <out_dir>/graph.json — the
    tracked-output case the post-commit filter exists for."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-q", "-m", "src")
    (repo / out_dir).mkdir()
    (repo / out_dir / "graph.json").write_text("{}", encoding="utf-8")
    _git(repo, "add", f"{out_dir}/graph.json")
    _git(repo, "commit", "-q", "-m", "graph")
    return repo


_SH_ONLY = pytest.mark.skipif(
    shutil.which("sh") is None or os.name == "nt", reason="sh required to run the emitted hook"
)


@_SH_ONLY
def test_checkout_hook_rebuilds_when_graphify_out_is_renamed(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "custom-out").mkdir()  # the configured output dir; no graphify-out/
    result = _emitted_hook_run(repo, _CHECKOUT_SCRIPT, ["aaa", "bbb", "1"], {"GRAPHIFY_OUT": "custom-out"})
    assert result.returncode == 0, result.stderr
    assert _LAUNCH_LINE in result.stdout, (
        "post-checkout exited before the launch: it gates on a literal graphify-out/ "
        f"instead of $GRAPHIFY_OUT\nstdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


@_SH_ONLY
def test_checkout_hook_still_skips_when_no_graph_was_built(tmp_path):
    """Control: with neither the default nor the configured dir present there is
    no graph to refresh, so the branch-switch hook stays a no-op."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    result = _emitted_hook_run(repo, _CHECKOUT_SCRIPT, ["aaa", "bbb", "1"], {"GRAPHIFY_OUT": "custom-out"})
    assert result.returncode == 0, result.stderr
    assert _LAUNCH_LINE not in result.stdout


@_SH_ONLY
def test_rewrite_hook_rebuilds_when_graphify_out_is_renamed(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "custom-out").mkdir()  # the configured output dir; no graphify-out/
    result = _emitted_hook_run(repo, _REWRITE_SCRIPT, ["rebase"], {"GRAPHIFY_OUT": "custom-out"})
    assert result.returncode == 0, result.stderr
    assert _LAUNCH_LINE in result.stdout, f"stdout={result.stdout!r}\nstderr={result.stderr!r}"


@_SH_ONLY
def test_rewrite_hook_ignores_amend(tmp_path):
    """amend already rebuilt through post-commit; a second rebuild would double it."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "graphify-out").mkdir()
    result = _emitted_hook_run(repo, _REWRITE_SCRIPT, ["amend"], {})
    assert result.returncode == 0, result.stderr
    assert _LAUNCH_LINE not in result.stdout


@_SH_ONLY
def test_rewrite_hook_runs_while_rebase_merge_is_still_on_disk(tmp_path):
    """git runs post-rewrite before it removes rebase-merge/, so that dir is not a skip signal."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "graphify-out").mkdir()
    (repo / ".git" / "rebase-merge").mkdir()
    result = _emitted_hook_run(repo, _REWRITE_SCRIPT, ["rebase"], {})
    assert _LAUNCH_LINE in result.stdout, f"stdout={result.stdout!r}\nstderr={result.stderr!r}"


def _repo_with_code_commits(tmp_path: Path, names: tuple[str, ...]) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "graphify-out").mkdir()
    for name in names:
        (repo / name).write_text(f"def {name[0]}(): pass\n", encoding="utf-8")
        _git(repo, "add", name)
        _git(repo, "commit", "-q", "-m", name)
    return repo


def _head(repo: Path, rev: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", rev], capture_output=True, text=True, check=True,
    ).stdout.strip()


def _write_sequencer(repo: Path, todo: str, head: str | None = None) -> None:
    seq = repo / ".git" / "sequencer"
    seq.mkdir()
    (seq / "todo").write_text(todo, encoding="utf-8")
    if head is not None:
        (seq / "head").write_text(head + "\n", encoding="utf-8")


def _changed_dump(tmp_path: Path, monkeypatch) -> Path:
    """Make the emitted-hook stub record what the hook hands the rebuild launcher in
    GRAPHIFY_CHANGED (it passes the find_spec probe like the stock stub; the probe runs
    before GRAPHIFY_CHANGED is set, hence the guard)."""
    dump = tmp_path / "changed.txt"

    def dumping_stub(where: Path) -> Path:
        py = where / "stubpy"
        py.write_text(
            f'#!/bin/sh\n[ -n "$GRAPHIFY_CHANGED" ] && printf %s "$GRAPHIFY_CHANGED" > "{dump}"\nexit 0\n',
            encoding="utf-8", newline="\n",
        )
        py.chmod(0o755)
        return py

    monkeypatch.setattr(sys.modules[__name__], "_stub_python", dumping_stub)
    return dump


@_SH_ONLY
def test_commit_hook_does_not_skip_on_cherry_pick_head(tmp_path):
    """git leaves CHERRY_PICK_HEAD on disk while post-commit runs, so it is not a skip signal (#4490)."""
    repo = _repo_with_code_commits(tmp_path, ("a.py", "b.py"))
    (repo / ".git" / "CHERRY_PICK_HEAD").write_text("0" * 40 + "\n", encoding="utf-8")
    result = _emitted_hook_run(repo, _HOOK_SCRIPT, [], {})
    assert _LAUNCH_LINE in result.stdout, f"stdout={result.stdout!r}\nstderr={result.stderr!r}"


@_SH_ONLY
def test_commit_hook_skips_a_pick_while_more_picks_are_pending(tmp_path):
    repo = _repo_with_code_commits(tmp_path, ("a.py", "b.py"))
    # The first todo line names the commit just made (HEAD's subject, "b.py"), so it is live.
    _write_sequencer(repo, "pick aaaaaaa b.py\npick bbbbbbb c.py\n")
    result = _emitted_hook_run(repo, _HOOK_SCRIPT, [], {})
    assert _LAUNCH_LINE not in result.stdout


@_SH_ONLY
def test_commit_hook_skips_a_revert_step_while_more_steps_are_pending(tmp_path):
    repo = _repo_with_code_commits(tmp_path, ("a.py",))
    (repo / "x.py").write_text("def x(): pass\n", encoding="utf-8")
    _git(repo, "add", "x.py")
    _git(repo, "commit", "-q", "-m", 'Revert "x"')
    _write_sequencer(repo, "revert aaaaaaa x\nrevert bbbbbbb y\n")
    result = _emitted_hook_run(repo, _HOOK_SCRIPT, [], {})
    assert _LAUNCH_LINE not in result.stdout


@_SH_ONLY
@pytest.mark.parametrize("todo", [
    "pick aaaaaaa some other commit\npick bbbbbbb c.py\n",   # first step is not the commit just made
    "revert aaaaaaa b.py\nrevert bbbbbbb c.py\n",             # a revert step, but HEAD is not a Revert "..." commit
    "squash aaaaaaa b.py\npick bbbbbbb c.py\n",               # a verb the hook does not recognise
    "",                                                        # empty todo
])
def test_commit_hook_ignores_a_stale_sequencer(tmp_path, todo):
    """An abandoned pick (git reset --hard instead of --abort) leaves sequencer/ behind;
    trusting its pending steps would silence every later commit."""
    repo = _repo_with_code_commits(tmp_path, ("a.py", "b.py"))
    _write_sequencer(repo, todo)
    result = _emitted_hook_run(repo, _HOOK_SCRIPT, [], {})
    assert _LAUNCH_LINE in result.stdout, f"stdout={result.stdout!r}\nstderr={result.stderr!r}"


@_SH_ONLY
def test_commit_hook_rebuilds_on_the_last_pick_from_where_the_sequence_began(tmp_path, monkeypatch):
    """On the last pick the changed set is everything since sequencer/head, not just HEAD~1..HEAD."""
    dump = _changed_dump(tmp_path, monkeypatch)
    repo = _repo_with_code_commits(tmp_path, ("a.py", "b.py", "c.py"))
    _write_sequencer(repo, "pick ccccccc c.py\n", head=_head(repo, "HEAD~2"))
    result = _emitted_hook_run(repo, _HOOK_SCRIPT, [], {})
    assert _LAUNCH_LINE in result.stdout, f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    assert set(dump.read_text(encoding="utf-8").split()) == {"b.py", "c.py"}


@_SH_ONLY
def test_commit_hook_ignores_the_base_of_a_stale_sequencer(tmp_path, monkeypatch):
    """A stale single-line todo must not widen the changed set to everything since its head."""
    dump = _changed_dump(tmp_path, monkeypatch)
    repo = _repo_with_code_commits(tmp_path, ("a.py", "b.py", "c.py"))
    _write_sequencer(repo, "pick ccccccc not-the-last-commit\n", head=_head(repo, "HEAD~2"))
    result = _emitted_hook_run(repo, _HOOK_SCRIPT, [], {})
    assert _LAUNCH_LINE in result.stdout, f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    assert set(dump.read_text(encoding="utf-8").split()) == {"c.py"}


@_SH_ONLY
def test_commit_hook_skips_graph_only_commit_when_graphify_out_is_renamed(tmp_path):
    repo = _repo_with_graph_only_commit(tmp_path, "custom-out")
    result = _emitted_hook_run(repo, _HOOK_SCRIPT, [], {"GRAPHIFY_OUT": "custom-out"})
    assert result.returncode == 0, result.stderr
    assert _LAUNCH_LINE not in result.stdout, (
        "post-commit launched a rebuild for a commit that only touched the configured "
        f"output dir\nstdout={result.stdout!r}"
    )


@_SH_ONLY
def test_post_merge_hook_runs_after_a_real_merge(tmp_path):
    # git writes MERGE_HEAD before running post-merge and deletes it only
    # after, so a MERGE_HEAD guard here exited on every non-fast-forward
    # merge and the rebuild never launched (#4463).
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {
        **os.environ,
        "HOME": str(tmp_path),  # keeps the rebuild log out of the real ~/.cache
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.co",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t.co",
    }
    quiet = {**env, "GRAPHIFY_SKIP_HOOK": "1"}  # no rebuilds during setup

    def git(*args, env=env):
        return subprocess.run(["git", *args], cwd=repo, env=env,
                              capture_output=True, text=True, check=True)

    git("init", "-q", "-b", "main")
    (repo / "graphify-out").mkdir()
    (repo / "graphify-out" / "graph.json").write_text("{}", encoding="utf-8")
    (repo / "a.py").write_text("def a(): pass\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "init", env=quiet)
    install(repo)
    git("checkout", "-qb", "feat", env=quiet)
    (repo / "b.py").write_text("def b(): pass\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "b", env=quiet)
    git("checkout", "-q", "main", env=quiet)

    out = git("merge", "--no-ff", "-m", "merge feat", "feat")

    assert _LAUNCH_LINE in out.stdout + out.stderr, (
        "post-merge exited before the launch\n"
        f"stdout={out.stdout!r}\nstderr={out.stderr!r}"
    )


@_SH_ONLY
def test_commit_hook_skips_graph_only_commit_under_default_dir(tmp_path):
    """Control: the default-name case the filter always handled keeps working."""
    repo = _repo_with_graph_only_commit(tmp_path, "graphify-out")
    result = _emitted_hook_run(repo, _HOOK_SCRIPT, [], {})
    assert result.returncode == 0, result.stderr
    assert _LAUNCH_LINE not in result.stdout


@_SH_ONLY
def test_commit_hook_still_rebuilds_for_a_source_change(tmp_path):
    """Control: a commit that touches source alongside the renamed output dir
    must still launch — the filter drops output-dir paths, not the rebuild."""
    repo = _repo_with_graph_only_commit(tmp_path, "custom-out")
    (repo / "b.py").write_text("y = 2\n", encoding="utf-8")
    (repo / "custom-out" / "graph.json").write_text("{\"n\": 1}", encoding="utf-8")
    _git(repo, "add", "b.py", "custom-out/graph.json")
    _git(repo, "commit", "-q", "-m", "src+graph")
    result = _emitted_hook_run(repo, _HOOK_SCRIPT, [], {"GRAPHIFY_OUT": "custom-out"})
    assert result.returncode == 0, result.stderr
    assert _LAUNCH_LINE in result.stdout, result.stdout


# Launcher flags a hook installed before the #2253 fix still carries on disk.
_PRE_2253_FLAGS = "0x00000008 | 0x00000200"  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


def _status_line(result: str, name: str) -> str:
    return next(line for line in result.splitlines() if line.startswith(f"{name}:"))


def test_status_flags_a_hook_block_from_an_older_graphify(tmp_path):
    """Upgrading the package never rewrites hooks already on disk, so a block
    written by an older release keeps its old launcher (#3771). `status` must
    say so and name the command that refreshes it, not report "installed"."""
    repo = _make_git_repo(tmp_path)
    install(repo)
    hook = repo / ".git" / "hooks" / "post-commit"
    text = hook.read_text(encoding="utf-8")
    assert "0x08000000 | 0x00000200" in text
    hook.write_text(text.replace("0x08000000 | 0x00000200", _PRE_2253_FLAGS), encoding="utf-8")

    res = status(repo)
    assert "out of date" in _status_line(res, "post-commit")
    assert "graphify hook install" in _status_line(res, "post-commit")
    assert "out of date" not in _status_line(res, "post-checkout")

    assert "updated existing post-commit hook" in install(repo)
    assert "out of date" not in status(repo)


def test_status_ignores_the_pinned_interpreter(tmp_path):
    """`_PINNED` is whichever interpreter ran `hook install`. A hook pinned to a
    different one is not stale, so it must not be reported as out of date."""
    repo = _make_git_repo(tmp_path)
    install(repo)
    hook = repo / ".git" / "hooks" / "post-commit"
    text = hook.read_text(encoding="utf-8")
    repinned = re.sub(r"(?m)^_PINNED='[^']*'$", "_PINNED='/opt/other/bin/python3'", text)
    assert repinned != text
    hook.write_text(repinned, encoding="utf-8")

    assert "out of date" not in status(repo)


def test_status_compares_only_the_graphify_block(tmp_path):
    """User commands around the graphify block are not graphify's to judge."""
    repo = _make_git_repo(tmp_path)
    hooks_dir = repo / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    (hooks_dir / "post-commit").write_text("#!/bin/sh\necho 'user before'\n", encoding="utf-8")
    install(repo)
    hook = hooks_dir / "post-commit"
    hook.write_text(hook.read_text(encoding="utf-8") + "echo 'user after'\n", encoding="utf-8")

    assert "out of date" not in status(repo)


# ── git quotes non-ASCII paths in `git diff --name-only` ────────────────────

@pytest.mark.parametrize("raw,expected", [
    ("pkg/plain.py", "pkg/plain.py"),
    ("ünïcödé/naïve.py", "ünïcödé/naïve.py"),
    ('"\\303\\274n\\303\\257c\\303\\266d\\303\\251/na\\303\\257ve.py"', "ünïcödé/naïve.py"),
    ('"\\344\\270\\255\\346\\226\\207/a.py"', "中文/a.py"),
    ('"say \\"hi\\".py"', 'say "hi".py'),
    ('"tab\\there.py"', "tab\there.py"),
    ('"back\\\\slash.py"', "back\\slash.py"),
])
def test_unquote_git_path(raw, expected):
    """git C-quotes some paths in --name-only output; the hook must decode them
    back to the real file name or the change never reaches the rebuild."""
    from graphify.hooks import _unquote_git_path
    assert _unquote_git_path(raw) == expected


def test_post_commit_changed_list_matches_real_non_ascii_files(tmp_path):
    """End-to-end against real git: every path the post-commit hook collects
    for a commit touching non-ASCII and quote-bearing names must exist on disk
    after decoding, so the incremental rebuild actually re-extracts them."""
    if shutil.which("git") is None:  # pragma: no cover
        pytest.skip("git not available")
    if shutil.which("sh") is None:  # pragma: no cover
        pytest.skip("sh not available")
    from graphify.hooks import _HOOK_SCRIPT, _unquote_git_path

    names = ["plain.py", "ünïcödé/naïve.py", "中文/用户.py"]
    if os.name != "nt":
        names.append('say "hi".py')

    def _git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    _git("init", "-q", ".")
    _git("config", "user.email", "t@t.co")
    _git("config", "user.name", "t")
    _git("config", "core.quotePath", "true")  # git's default; pin it against user config
    (tmp_path / "seed.txt").write_text("x")
    _git("add", "-A")
    _git("commit", "-qm", "init")
    for name in names:
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("def f():\n    return 1\n", encoding="utf-8")
    _git("add", "-A")
    _git("commit", "-qm", "edit")

    changed_line = next(l for l in _HOOK_SCRIPT.splitlines() if l.startswith("CHANGED=$("))
    r = subprocess.run(["sh", "-c", changed_line + '\nprintf "%s\\n" "$CHANGED"'],
                       cwd=tmp_path, capture_output=True, text=True, encoding="utf-8")
    raw = [l.strip() for l in r.stdout.splitlines() if l.strip()]
    # Non-ASCII names come through verbatim (core.quotePath=false)...
    for name in names:
        if '"' not in name:
            assert name in raw
    # ...and names git still quotes decode back to the real file.
    got = [_unquote_git_path(l) for l in raw]
    assert sorted(got) == sorted(names)
    assert all((tmp_path / g).is_file() for g in got)


def _watch_fn(name):
    import graphify.watch as watch_mod

    tree = ast.parse(Path(watch_mod.__file__).read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)


def test_watch_rebuild_timeout_arms_a_timer_without_sigalrm():
    """`graphify watch` had no rebuild timeout at all, and the SIGALRM one the
    hooks use is a no-op on Windows (#2173). Same shape as the hook test: the
    Timer fallback sits in the else-branch of the SIGALRM check and kills
    workers before os._exit, and the watch loop actually runs rebuilds in it."""
    fn = _watch_fn("_rebuild_timeout")
    fallbacks = [
        node.orelse
        for node in ast.walk(fn)
        if isinstance(node, ast.If) and "'SIGALRM'" in ast.dump(node.test) and node.orelse
    ]
    assert fallbacks, "_rebuild_timeout has no else-branch for the missing-SIGALRM case (#2173)"
    dumped = "".join(ast.dump(stmt) for stmt in fallbacks[0])
    assert "attr='Timer'" in dumped and "attr='_exit'" in dumped
    bail = next(n for n in ast.walk(fn) if isinstance(n, ast.FunctionDef) and n.name == "_bail")
    # statement position is execution order; ast.walk is breadth-first
    order = [ast.dump(stmt) for stmt in bail.body]
    kill_at = next(i for i, d in enumerate(order) if "attr='kill'" in d)
    exit_at = next(i for i, d in enumerate(order) if "attr='_exit'" in d)
    assert kill_at < exit_at, "_bail exits before killing workers"
    loop = ast.dump(_watch_fn("watch"))
    assert "_rebuild_timeout" in loop, "watch() does not wrap its rebuild in _rebuild_timeout (#2173)"


def test_watch_rebuild_timeout_runs_off_the_main_thread():
    """SIGALRM can only be armed from the main thread: signal.signal() raises
    ValueError anywhere else. watch()'s dispatch loop runs in a worker thread
    both under test and when embedded, so _rebuild_timeout must not reach for
    SIGALRM there — otherwise the ValueError escapes the loop's
    `except TimeoutError` guard and tears watch() down before the rebuild runs
    (#4724 regressed gh-928). The context manager must yield (run its body)
    cleanly off the main thread."""
    import threading
    import graphify.watch as watch_mod

    ran: list[bool] = []
    errors: list[BaseException] = []

    def _body():
        try:
            with watch_mod._rebuild_timeout():
                ran.append(True)
        except BaseException as exc:  # noqa: BLE001 - record any escape
            errors.append(exc)

    t = threading.Thread(target=_body)
    t.start()
    t.join(timeout=10)
    assert not t.is_alive(), "_rebuild_timeout blocked the worker thread"
    assert errors == [], f"_rebuild_timeout raised off the main thread: {errors!r}"
    assert ran == [True], "_rebuild_timeout never ran its body off the main thread"


@pytest.mark.skipif(shutil.which("bash") is None, reason="requires a POSIX shell")
def test_worktree_guard_survives_exported_cdpath(tmp_path):
    """An exported CDPATH must not corrupt the absolute git-dir capture (#4977).

    ``cd`` prints the resolved directory to stdout when it resolves through
    CDPATH, so the unguarded capture became two lines and the toplevel anchor
    below it exited silently — every generated hook skipped its rebuild.
    """
    repo = _make_git_repo(tmp_path)
    script = textwrap.dedent(f"""\
        CDPATH=".:$HOME"
        {_WORKTREE_GUARD}
        {_TOPLEVEL_ANCHOR}
        printf 'TOP=%s\\n' "$_GFY_TOP"
    """)
    result = subprocess.run(["bash", "-c", script], cwd=repo, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "TOP=" in result.stdout, f"anchor exited before printing: {result.stdout!r} {result.stderr!r}"
    top = result.stdout.strip().split("TOP=", 1)[1]
    assert os.path.basename(top.rstrip("/\\")) == repo.name


@pytest.mark.skipif(os.name == "nt", reason="POSIX shebang probe")
@pytest.mark.parametrize("source", SHEBANG_PROBE_SOURCES)
@pytest.mark.parametrize("prefix", ["#!", ENV_SPLIT_SHEBANG_PREFIX])
def test_shebang_probes_never_execute_relative_interpreter(source, prefix, tmp_path):
    """An env-derived path containing a slash can still name repository code."""
    from graphify.hooks import _PYTHON_DETECT

    bindir = tmp_path / "bin"
    bindir.mkdir()
    marker = tmp_path / PATH_CONTROLLED_INTERPRETER_MARKER
    relative_python = bindir / "python"
    relative_python.write_text(
        f'#!/bin/sh\ntouch "{marker}"\n', encoding="utf-8"
    )
    relative_python.chmod(0o755)
    launcher = bindir / "graphify"
    launcher.write_text(f"{prefix}./bin/python -E\n", encoding="utf-8")
    launcher.chmod(0o755)
    # Deliberately control the explicit fallback as well, so the assertion
    # distinguishes shebang execution from normal fallback probing.
    fallback = bindir / "python3"
    fallback.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fallback.chmod(0o755)
    if source == "hook":
        script = _PYTHON_DETECT
    else:
        fragment = (REPO_ROOT / "tools/skillgen/fragments" / source).read_text()
        if source.startswith("core/"):
            fragment = fragment[fragment.index("# Detect the correct Python"):]
            script = fragment.split("```", 1)[0]
        else:
            script = fragment.split("```bash", 1)[1].split("```", 1)[0]
    env = dict(os.environ, PATH=f"{bindir}{os.pathsep}/usr/bin:/bin")
    result = subprocess.run(
        ["sh", "-c", script], cwd=tmp_path, env=env,
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert not marker.exists(), f"{source} executed a repository-relative interpreter"


@pytest.mark.skipif(
    os.name == "nt" or sys.platform.startswith(("cygwin", "msys")),
    reason="Windows path spelling is relative only on a POSIX host",
)
@pytest.mark.parametrize("candidate", WINDOWS_SHAPED_SHEBANG_PATHS)
@pytest.mark.parametrize("prefix", ["#!", ENV_SPLIT_SHEBANG_PREFIX])
def test_hook_probe_rejects_windows_shaped_relative_path_on_posix(candidate, prefix, tmp_path):
    """A Windows-looking path must not bypass the host's absolute-path check."""
    from graphify.hooks import _PYTHON_DETECT

    bindir = tmp_path / "bin"
    bindir.mkdir()
    marker = tmp_path / PATH_CONTROLLED_INTERPRETER_MARKER
    # A slash makes this a path relative to cwd; backslashes are ordinary
    # POSIX filename characters, so those spellings are searched on PATH.
    controlled = (tmp_path if "/" in candidate else bindir) / candidate
    controlled.parent.mkdir(parents=True, exist_ok=True)
    controlled.write_text(f'#!/bin/sh\ntouch "{marker}"\n', encoding="utf-8")
    controlled.chmod(0o755)
    launcher = bindir / "graphify"
    launcher.write_text(f"{prefix}{candidate} -E\n", encoding="utf-8")
    launcher.chmod(0o755)
    fallback = bindir / "python3"
    fallback.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fallback.chmod(0o755)
    result = subprocess.run(
        ["sh", "-c", _PYTHON_DETECT], cwd=tmp_path,
        env=dict(os.environ, PATH=f"{bindir}{os.pathsep}/usr/bin:/bin"),
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert not marker.exists(), f"POSIX hook executed {candidate!r}"


@pytest.mark.skipif(os.name == "nt", reason="POSIX shebang probe")
def test_hook_probe_resolves_pipx_shebang_with_argument(tmp_path):
    """#2629: pipx writes `#!/.../python -E` — a shebang *with an argument*.

    The interpreter probe must strip that argument before using the shebang as a
    path; otherwise the space trips the character allowlist, the valid pipx
    interpreter is discarded, and the hook silently falls back to a `python3`
    that has no graphify (printing 'could not locate a Python with graphify').
    """
    import sys
    from graphify.hooks import _PYTHON_DETECT

    bindir = tmp_path / "bin"
    bindir.mkdir()
    launcher = bindir / "graphify"
    # pipx-style launcher: shebang carries the `-E` argument.
    launcher.write_text(f"#!{sys.executable} -E\nimport graphify\n", encoding="utf-8")
    launcher.chmod(0o755)

    script = _PYTHON_DETECT + '\nprintf "%s" "$GRAPHIFY_PYTHON"\n'
    env = _with_repo_pythonpath(dict(os.environ, PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}"))
    resolved = subprocess.run(
        ["bash", "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    ).stdout.strip()

    assert resolved == sys.executable, (
        f"probe did not resolve the pipx interpreter from a shebang with an "
        f"argument; got {resolved!r}, expected {sys.executable!r}"
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX shebang probe")
def test_hook_probe_resolves_env_split_shebang_with_argument(tmp_path):
    """The hook probe must treat `/usr/bin/env -S ...` as an env option wrapper,
    not as the interpreter path."""
    import sys
    from graphify.hooks import _PYTHON_DETECT

    bindir = tmp_path / "bin"
    bindir.mkdir()
    launcher = bindir / "graphify"
    launcher.write_text(
        f"{ENV_SPLIT_SHEBANG_PREFIX}{sys.executable} -E\n",
        encoding="utf-8",
        newline="\n",
    )
    launcher.chmod(0o755)

    script = _PYTHON_DETECT + '\nprintf "%s" "$GRAPHIFY_PYTHON"\n'
    env = _with_repo_pythonpath(dict(os.environ, PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}"))
    resolved = subprocess.run(
        ["bash", "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    ).stdout.strip()

    assert resolved == sys.executable


@pytest.mark.skipif(os.name == "nt", reason="POSIX shebang probe")
def test_hook_probe_rejects_path_controlled_env_split_interpreter(tmp_path):
    """The hook probe must not retain an env-derived interpreter name from PATH."""
    from graphify.hooks import _PYTHON_DETECT

    bindir = tmp_path / "bin"
    bindir.mkdir()
    launcher = bindir / "graphify"
    launcher.write_text(
        f"{ENV_SPLIT_SHEBANG_PREFIX}python -E\n",
        encoding="utf-8",
        newline="\n",
    )
    launcher.chmod(0o755)
    path_controlled_python = bindir / "python"
    path_controlled_python.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
    path_controlled_python.chmod(0o755)
    fallback_python = bindir / "python3"
    fallback_python.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
    fallback_python.chmod(0o755)

    script = _PYTHON_DETECT + '\nprintf "%s" "$GRAPHIFY_PYTHON"\n'
    env = _with_repo_pythonpath(dict(os.environ, PATH=f"{bindir}{os.pathsep}/usr/bin{os.pathsep}/bin"))
    resolved = subprocess.run(
        ["bash", "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    ).stdout.strip()

    assert resolved == "python3"


def test_generated_skill_probes_strip_shebang_argument():
    """#2629: both POSIX probe sites in the rendered skill (step-1 install and the
    subcommand interpreter guard) must strip a shebang argument, so pipx
    `#!/.../python -E` launchers resolve instead of silently reverting to python3."""
    skill_paths = sorted((Path(__file__).resolve().parent.parent / "graphify").glob("skill*.md"))
    assert skill_paths
    for skill_path in skill_paths:
        if skill_path.name == "skill-windows.md":
            continue
        skill = skill_path.read_text()
        assert DESTRUCTIVE_SHEBANG_PREFIX_STRIP not in skill, (
            f"{skill_path.name} removes every #/! character instead of only the shebang prefix"
        )
        assert SHEBANG_PREFIX_STRIP in skill, (
            f"{skill_path.name} does not remove the shebang prefix structurally"
        )
        assert SHEBANG_ARGUMENT_STRIP in skill, (
            f"{skill_path.name} step-1 probe does not strip shebang argument"
        )
        if skill_path.name != "skill-aider.md":
            assert INTERPRETER_GUARD_ARGUMENT_STRIP in skill, (
                f"{skill_path.name} interpreter guard does not strip shebang argument"
            )


def test_monolith_sources_strip_shebang_argument():
    """#2629: the aider/devin monolith sources also carry the POSIX probe and must
    not preserve the pipx shebang-argument bug."""
    fragment_root = Path(__file__).resolve().parent.parent / "tools" / "skillgen" / "fragments"
    monolith_paths = [
        fragment_root / "core" / "aider.md",
        fragment_root / "core" / "devin.md",
    ]
    for monolith_path in monolith_paths:
        monolith = monolith_path.read_text()
        assert DESTRUCTIVE_SHEBANG_PREFIX_STRIP not in monolith, (
            f"{monolith_path.name} removes every #/! character instead of only the shebang prefix"
        )
        assert SHEBANG_PREFIX_STRIP in monolith, (
            f"{monolith_path.name} does not remove the shebang prefix structurally"
        )
        assert SHEBANG_ARGUMENT_STRIP in monolith, (
            f"{monolith_path.name} probe does not strip shebang argument"
        )
    assert INTERPRETER_GUARD_ARGUMENT_STRIP in (fragment_root / "core" / "devin.md").read_text()


@pytest.mark.skipif(shutil.which("sh") is None, reason="sh required to run emitted guard")
def test_interpreter_guard_rejects_truncated_shebang_path(tmp_path):
    """#2629: stripping a shebang argument must not adopt a truncated path when the
    interpreter path itself contains a space. The guard must verify the candidate
    and fall back to python3 instead of writing a broken .graphify_python marker."""
    fragment = (
        Path(__file__).resolve().parent.parent
        / "tools"
        / "skillgen"
        / "fragments"
        / "shell"
        / "interpreter-guard-posix.md"
    ).read_text()
    guard = fragment.split("```bash", 1)[1].split("```", 1)[0]
    bindir = tmp_path / "bin"
    bindir.mkdir()
    launcher = bindir / "graphify"
    launcher.write_text(f"#!{tmp_path / 'John Doe' / 'python'} -E\n", encoding="utf-8")
    launcher.chmod(0o755)
    fallback = bindir / "python3"
    fallback.write_text(
        "#!/bin/sh\nmkdir -p graphify-out\nprintf '%s' \"$0\" > graphify-out/.graphify_python\n",
        encoding="utf-8",
        newline="\n",
    )
    fallback.chmod(0o755)
    env = _with_repo_pythonpath(dict(os.environ))
    env["PATH"] = str(bindir) + os.pathsep + env["PATH"]
    result = subprocess.run(["sh", "-c", guard], cwd=tmp_path, env=env, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / GRAPHIFY_PYTHON_MARKER).read_text() == str(fallback)


@pytest.mark.skipif(shutil.which("sh") is None, reason="sh required to run emitted guard")
def test_interpreter_guard_resolves_env_split_shebang_argument(tmp_path):
    """The subcommand guard must parse `/usr/bin/env -S python -E` by selecting
    the interpreter after `-S`, not the `-S` option itself."""
    import sys

    fragment = (
        Path(__file__).resolve().parent.parent
        / "tools"
        / "skillgen"
        / "fragments"
        / "shell"
        / "interpreter-guard-posix.md"
    ).read_text()
    guard = fragment.split("```bash", 1)[1].split("```", 1)[0]
    bindir = tmp_path / "bin"
    bindir.mkdir()
    launcher = bindir / "graphify"
    launcher.write_text(
        f"{ENV_SPLIT_SHEBANG_PREFIX}{sys.executable} -E\n",
        encoding="utf-8",
        newline="\n",
    )
    launcher.chmod(0o755)
    fallback = bindir / "python3"
    fallback.write_text(
        f"#!/bin/sh\nmkdir -p graphify-out\nprintf '{FALLBACK_INTERPRETER_MARKER}' > graphify-out/.graphify_python\n",
        encoding="utf-8",
        newline="\n",
    )
    fallback.chmod(0o755)
    env = _with_repo_pythonpath(dict(os.environ))
    env["PATH"] = str(bindir) + os.pathsep + env["PATH"]
    result = subprocess.run(["sh", "-c", guard], cwd=tmp_path, env=env, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / GRAPHIFY_PYTHON_MARKER).read_text() == sys.executable


@pytest.mark.skipif(shutil.which("sh") is None, reason="sh required to run emitted guard")
def test_interpreter_guard_rejects_path_controlled_env_split_interpreter(tmp_path):
    """The subcommand guard must not verify an env-derived interpreter name via PATH."""
    fragment = (
        Path(__file__).resolve().parent.parent
        / "tools"
        / "skillgen"
        / "fragments"
        / "shell"
        / "interpreter-guard-posix.md"
    ).read_text()
    guard = fragment.split("```bash", 1)[1].split("```", 1)[0]
    bindir = tmp_path / "bin"
    bindir.mkdir()
    launcher = bindir / "graphify"
    launcher.write_text(
        f"{ENV_SPLIT_SHEBANG_PREFIX}python -E\n",
        encoding="utf-8",
        newline="\n",
    )
    launcher.chmod(0o755)
    path_controlled_python = bindir / "python"
    path_controlled_python.write_text(
        f"#!/bin/sh\nmkdir -p graphify-out\nprintf '{PATH_CONTROLLED_INTERPRETER_MARKER}' > graphify-out/.graphify_python\n",
        encoding="utf-8",
        newline="\n",
    )
    path_controlled_python.chmod(0o755)
    fallback = bindir / "python3"
    fallback.write_text(
        f"#!/bin/sh\nmkdir -p graphify-out\nprintf '{FALLBACK_INTERPRETER_MARKER}' > graphify-out/.graphify_python\n",
        encoding="utf-8",
        newline="\n",
    )
    fallback.chmod(0o755)
    env = _with_repo_pythonpath(dict(os.environ))
    env["PATH"] = str(bindir) + os.pathsep + env["PATH"]
    result = subprocess.run(["sh", "-c", guard], cwd=tmp_path, env=env, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / GRAPHIFY_PYTHON_MARKER).read_text() == FALLBACK_INTERPRETER_MARKER


@pytest.mark.skipif(shutil.which("sh") is None, reason="sh required to run emitted guard")
def test_interpreter_guard_does_not_corrupt_shebang_path_before_allowlist(tmp_path):
    """The subcommand guard must remove only the leading `#!` marker.

    `tr -d '#!'` deletes every `#` and `!` in the line, so a rejected interpreter
    path can be rewritten into a different allowed path and executed.
    """
    fragment = (
        Path(__file__).resolve().parent.parent
        / "tools"
        / "skillgen"
        / "fragments"
        / "shell"
        / "interpreter-guard-posix.md"
    ).read_text()
    guard = fragment.split("```bash", 1)[1].split("```", 1)[0]
    bindir = tmp_path / "bin"
    bindir.mkdir()
    launcher = bindir / "graphify"
    rejected_interpreter = tmp_path / "py!bad" / "python"
    corrupted_interpreter = tmp_path / "pybad" / "python"
    corrupted_interpreter.parent.mkdir()
    corrupted_interpreter.write_text(
        f"#!/bin/sh\nmkdir -p graphify-out\nprintf '{CORRUPTED_INTERPRETER_MARKER}' > graphify-out/.graphify_python\n",
        encoding="utf-8",
        newline="\n",
    )
    corrupted_interpreter.chmod(0o755)
    launcher.write_text(f"#!{rejected_interpreter} -E\n", encoding="utf-8", newline="\n")
    launcher.chmod(0o755)
    fallback = bindir / "python3"
    fallback.write_text(
        f"#!/bin/sh\nmkdir -p graphify-out\nprintf '{FALLBACK_INTERPRETER_MARKER}' > graphify-out/.graphify_python\n",
        encoding="utf-8",
        newline="\n",
    )
    fallback.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = str(bindir) + os.pathsep + env["PATH"]
    result = subprocess.run(["sh", "-c", guard], cwd=tmp_path, env=env, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / GRAPHIFY_PYTHON_MARKER).read_text() == FALLBACK_INTERPRETER_MARKER
