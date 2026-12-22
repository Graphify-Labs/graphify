"""C/C++: call edges follow fall-through / goto / case reachability.

Unreachable CubeMX tails after a USER CODE `return;` must not become calls
edges. Labels reachable via goto (and switch cases) must still be extracted.
Static infinite loops without an exit share the terminal rule with return.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

import graphify.extractors.engine as engine_module
from graphify.extract import extract
from graphify.extractors.engine import (
    _get_parser,
    get_c_cpp_unreachable_warnings,
    set_c_cpp_unreachable_warnings,
)


def _real(tmp_path: Path) -> Path:
    return Path(os.path.realpath(tmp_path))


def _call_targets(result: dict, caller_label: str) -> set[str]:
    by_id = {n["id"]: n for n in result["nodes"]}
    callers = [n for n in result["nodes"] if n.get("label") == caller_label]
    assert len(callers) == 1, callers
    caller_id = callers[0]["id"]
    out: set[str] = set()
    for e in result["edges"]:
        if e.get("relation") != "calls":
            continue
        if e.get("source") != caller_id and e.get("_src") != caller_id:
            continue
        tgt = e.get("target") or e.get("_tgt")
        lab = by_id.get(tgt, {}).get("label", tgt)
        out.add(lab)
    return out


@pytest.fixture(autouse=True)
def _restore_unreachable_warning_flag():
    """Restore the module flag after each test; do not force it on.

    Forcing True here would hide regressions of the documented default
    (``_C_CPP_WARN_UNREACHABLE = True``).
    """
    prev = get_c_cpp_unreachable_warnings()
    yield
    set_c_cpp_unreachable_warnings(prev)


@pytest.mark.parametrize("suffix,lang", [(".c", "C"), (".cpp", "C++")])
def test_unconditional_return_skips_later_calls(tmp_path: Path, suffix: str, lang: str) -> None:
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    eth = root / f"eth{suffix}"
    main.write_text(
        "void Error_Handler(void) { for (;;) {} }\n"
        "void keep_alive(void) {}\n"
        "void eth_phy_config(void) {}\n",
        encoding="utf-8",
    )
    eth.write_text(
        "void Error_Handler(void);\n"
        "void keep_alive(void);\n"
        "void eth_phy_config(void);\n"
        "void low_level_init(void) {\n"
        "  eth_phy_config();\n"
        "  return;\n"
        "  keep_alive();\n"
        "  Error_Handler();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, eth], root=root, cache_root=root)
    assert not result.get("error"), result.get("error")
    targets = _call_targets(result, "low_level_init()")
    assert "eth_phy_config()" in targets, (lang, targets)
    assert "Error_Handler()" not in targets, (lang, targets)
    assert "keep_alive()" not in targets, (lang, targets)


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_return_inside_if_does_not_skip_following_sibling(tmp_path: Path, suffix: str) -> None:
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text(
        "void Error_Handler(void) {}\n"
        "void after_if(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void Error_Handler(void);\n"
        "void after_if(void);\n"
        "int flag;\n"
        "void f(void) {\n"
        "  if (flag) {\n"
        "    Error_Handler();\n"
        "    return;\n"
        "  }\n"
        "  after_if();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "Error_Handler()" in targets
    assert "after_if()" in targets


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_return_inside_preproc_if_skips_later_siblings(tmp_path: Path, suffix: str) -> None:
    """CubeMX: USER CODE return and dead Error_Handler share a #if body."""
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    eth = root / f"eth{suffix}"
    main.write_text(
        "void Error_Handler(void) {}\n"
        "void eth_phy_config(void) {}\n",
        encoding="utf-8",
    )
    eth.write_text(
        "void Error_Handler(void);\n"
        "void eth_phy_config(void);\n"
        "#define FEATURE 1\n"
        "void low_level_init(void) {\n"
        "#if FEATURE\n"
        "  eth_phy_config();\n"
        "  return;\n"
        "  Error_Handler();\n"
        "#endif\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, eth], root=root, cache_root=root)
    targets = _call_targets(result, "low_level_init()")
    assert "eth_phy_config()" in targets
    assert "Error_Handler()" not in targets


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_call_inside_return_expression_is_kept(tmp_path: Path, suffix: str) -> None:
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text(
        "int compute(void) { return 1; }\n"
        "void dead(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "int compute(void);\n"
        "void dead(void);\n"
        "int f(void) {\n"
        "  return compute();\n"
        "  dead();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "compute()" in targets
    assert "dead()" not in targets


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_goto_cleanup_after_return_keeps_label_calls(tmp_path: Path, suffix: str) -> None:
    """Copilot #5338: return stops fall-through; goto cleanup still reaches release/finish."""
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text(
        "void release(void) {}\n"
        "void finish(void) {}\n"
        "void early(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void release(void);\n"
        "void finish(void);\n"
        "void early(void);\n"
        "void f(int fail) {\n"
        "  if (fail) goto cleanup;\n"
        "  early();\n"
        "  return;\n"
        "cleanup:\n"
        "  release();\n"
        "  finish();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "early()" in targets
    assert "release()" in targets
    assert "finish()" in targets


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_goto_after_return_inside_if_does_not_revive_label(tmp_path: Path, suffix: str) -> None:
    """#5338 P2: unreachable goto nested after return must not activate cleanup."""
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text(
        "void release(void) {}\n"
        "void alive(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void release(void);\n"
        "void alive(void);\n"
        "void f(int fail) {\n"
        "  if (fail) {\n"
        "    return;\n"
        "    goto cleanup;\n"
        "  }\n"
        "  alive();\n"
        "  return;\n"
        "cleanup:\n"
        "  release();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "alive()" in targets
    assert "release()" not in targets


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_sibling_goto_after_return_does_not_revive_label(tmp_path: Path, suffix: str) -> None:
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text("void release(void) {}\n", encoding="utf-8")
    body.write_text(
        "void release(void);\n"
        "void f(void) {\n"
        "  return;\n"
        "  goto cleanup;\n"
        "cleanup:\n"
        "  release();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    assert "release()" not in _call_targets(result, "f()")


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_label_without_goto_after_return_stays_dead(tmp_path: Path, suffix: str) -> None:
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text(
        "void alive(void) {}\n"
        "void dead(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void alive(void);\n"
        "void dead(void);\n"
        "void f(void) {\n"
        "  alive();\n"
        "  return;\n"
        "orphan:\n"
        "  dead();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "alive()" in targets
    assert "dead()" not in targets


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_switch_case_after_return_in_prior_case_is_kept(tmp_path: Path, suffix: str) -> None:
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text(
        "void a(void) {}\n"
        "void b(void) {}\n"
        "void after(void) {}\n"
        "void dead(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void a(void);\n"
        "void b(void);\n"
        "void after(void);\n"
        "void dead(void);\n"
        "void f(int x) {\n"
        "  switch (x) {\n"
        "  case 1:\n"
        "    a();\n"
        "    return;\n"
        "    dead();\n"
        "  case 2:\n"
        "    b();\n"
        "    break;\n"
        "  }\n"
        "  after();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "a()" in targets
    assert "b()" in targets
    assert "after()" in targets
    assert "dead()" not in targets


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_static_infinite_while_skips_following_calls(tmp_path: Path, suffix: str) -> None:
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text(
        "void tick(void) {}\n"
        "void dead(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void tick(void);\n"
        "void dead(void);\n"
        "void f(void) {\n"
        "  while (1) {\n"
        "    tick();\n"
        "  }\n"
        "  dead();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "tick()" in targets
    assert "dead()" not in targets


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("cond", ["2", "0x2", "0xff", "2u", "2ul", "-1"])
def test_nonzero_constant_while_skips_following_calls(
    tmp_path: Path, suffix: str, cond: str
) -> None:
    """Nonzero integer conditions are static-infinite like while(1) (#5338 P2)."""
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text(
        "void tick(void) {}\n"
        "void dead(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void tick(void);\n"
        "void dead(void);\n"
        "void f(void) {\n"
        f"  while ({cond}) {{\n"
        "    tick();\n"
        "  }\n"
        "  dead();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "tick()" in targets, (cond, targets)
    assert "dead()" not in targets, (cond, targets)


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("cond", ["0", "0x0", "0u", "-0"])
def test_zero_constant_while_keeps_following_calls(
    tmp_path: Path, suffix: str, cond: str
) -> None:
    """while(0) can finish; fall-through after the loop stays reachable."""
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text(
        "void tick(void) {}\n"
        "void after(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void tick(void);\n"
        "void after(void);\n"
        "void f(void) {\n"
        f"  while ({cond}) {{\n"
        "    tick();\n"
        "  }\n"
        "  after();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "after()" in targets, (cond, targets)


def test_c_while_true_variable_keeps_following_calls(tmp_path: Path) -> None:
    """C ``true`` may be an ordinary variable; do not treat as infinite (#5338 P2)."""
    root = _real(tmp_path)
    main = root / "main.c"
    body = root / "body.c"
    main.write_text(
        "void tick(void) {}\n"
        "void after(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void tick(void);\n"
        "void after(void);\n"
        "void f(void) {\n"
        "  int true = 0;\n"
        "  while (true) {\n"
        "    tick();\n"
        "  }\n"
        "  after();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "tick()" in targets
    assert "after()" in targets


def test_c_while_true_spelling_keeps_following_calls(tmp_path: Path) -> None:
    """C ``while (true)`` is not trusted without preprocess (e.g. stdbool.h)."""
    root = _real(tmp_path)
    main = root / "main.c"
    body = root / "body.c"
    main.write_text(
        "void tick(void) {}\n"
        "void after(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void tick(void);\n"
        "void after(void);\n"
        "void f(void) {\n"
        "  while (true) {\n"
        "    tick();\n"
        "  }\n"
        "  after();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "tick()" in targets
    assert "after()" in targets


def test_cpp_while_true_skips_following_calls(tmp_path: Path) -> None:
    """C++ ``true`` is a keyword — static infinite loop still cuts fall-through."""
    root = _real(tmp_path)
    main = root / "main.cpp"
    body = root / "body.cpp"
    main.write_text(
        "void tick(void) {}\n"
        "void dead(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void tick(void);\n"
        "void dead(void);\n"
        "void f(void) {\n"
        "  while (true) {\n"
        "    tick();\n"
        "  }\n"
        "  dead();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "tick()" in targets
    assert "dead()" not in targets


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_static_infinite_for_skips_following_calls(tmp_path: Path, suffix: str) -> None:
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text(
        "void tick(void) {}\n"
        "void dead(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void tick(void);\n"
        "void dead(void);\n"
        "void f(void) {\n"
        "  for (;;) {\n"
        "    tick();\n"
        "  }\n"
        "  dead();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "tick()" in targets
    assert "dead()" not in targets


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_infinite_while_with_break_keeps_following_calls(tmp_path: Path, suffix: str) -> None:
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text(
        "void tick(void) {}\n"
        "void after(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void tick(void);\n"
        "void after(void);\n"
        "int flag;\n"
        "void f(void) {\n"
        "  while (1) {\n"
        "    tick();\n"
        "    if (flag) break;\n"
        "  }\n"
        "  after();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "tick()" in targets
    assert "after()" in targets


# Loop-body layouts → whether after-loop calls stay extracted.
# keep_after=True means a reachable break (or equivalent) reopens fall-through.
_INFINITE_BREAK_LAYOUTS: dict[str, tuple[str, bool]] = {
    "break_after_return": (
        "while (1) {\n    tick();\n    return;\n    break;\n  }",
        False,
    ),
    "break_after_return_for": (
        "for (;;) {\n    tick();\n    return;\n    break;\n  }",
        False,
    ),
    "plain_break_after_tick": (
        "while (1) {\n    tick();\n    break;\n  }",
        True,
    ),
    "conditional_break": (
        "while (1) {\n    tick();\n    if (flag) break;\n  }",
        True,
    ),
    "break_in_else_after_return_then": (
        "while (1) {\n    if (flag) {\n      return;\n    } else {\n      break;\n    }\n  }",
        True,
    ),
    "break_only_after_return_in_then": (
        "while (1) {\n    if (flag) {\n      return;\n      break;\n    }\n    tick();\n  }",
        False,
    ),
    "nested_while_break_does_not_leave_outer": (
        "while (1) {\n    tick();\n    while (1) {\n      break;\n    }\n  }",
        False,
    ),
    "return_only": (
        "while (1) {\n    tick();\n    return;\n  }",
        False,
    ),
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("layout", list(_INFINITE_BREAK_LAYOUTS))
def test_infinite_loop_break_reachability_layouts(
    tmp_path: Path, suffix: str, layout: str
) -> None:
    """Permanence uses body reachability: only reachable breaks reopen after-loop calls."""
    loop_src, keep_after = _INFINITE_BREAK_LAYOUTS[layout]
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text(
        "void tick(void) {}\n"
        "void after(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void tick(void);\n"
        "void after(void);\n"
        "int flag;\n"
        "void f(void) {\n"
        f"  {loop_src}\n"
        "  after();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    if "tick()" in loop_src:
        assert "tick()" in targets, (layout, targets)
    if keep_after:
        assert "after()" in targets, (layout, targets)
    else:
        assert "after()" not in targets, (layout, targets)


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_infinite_while_with_return_skips_following_calls(tmp_path: Path, suffix: str) -> None:
    """return leaves the function; after() is not fall-through-reachable."""
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text(
        "void tick(void) {}\n"
        "void after(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void tick(void);\n"
        "void after(void);\n"
        "int flag;\n"
        "void f(void) {\n"
        "  while (1) {\n"
        "    tick();\n"
        "    if (flag) return;\n"
        "  }\n"
        "  after();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "tick()" in targets
    assert "after()" not in targets


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_infinite_while_goto_cleanup_skips_after_keeps_release(tmp_path: Path, suffix: str) -> None:
    """goto opens the label set; after() between loop and label stays dead."""
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text(
        "void tick(void) {}\n"
        "void after(void) {}\n"
        "void release(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void tick(void);\n"
        "void after(void);\n"
        "void release(void);\n"
        "int fail;\n"
        "void f(void) {\n"
        "  while (1) {\n"
        "    tick();\n"
        "    if (fail) goto cleanup;\n"
        "  }\n"
        "  after();\n"
        "cleanup:\n"
        "  release();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "tick()" in targets
    assert "release()" in targets
    assert "after()" not in targets


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_nested_goto_label_inside_if_after_return(tmp_path: Path, suffix: str) -> None:
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text(
        "void release(void) {}\n"
        "void finish(void) {}\n"
        "void before_label(void) {}\n",
        encoding="utf-8",
    )
    body.write_text(
        "void release(void);\n"
        "void finish(void);\n"
        "void before_label(void);\n"
        "void f(int fail) {\n"
        "  if (fail) goto cleanup;\n"
        "  return;\n"
        "  if (0) {\n"
        "    before_label();\n"
        "  cleanup:\n"
        "    release();\n"
        "    finish();\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([main, body], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert "release()" in targets
    assert "finish()" in targets
    assert "before_label()" not in targets


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_unreachable_warning_default_on_and_toggle(tmp_path: Path, suffix: str, capsys: pytest.CaptureFixture[str]) -> None:
    root = _real(tmp_path)
    main = root / f"main{suffix}"
    body = root / f"body{suffix}"
    main.write_text("void dead(void) {}\n", encoding="utf-8")
    body.write_text(
        "void dead(void);\n"
        "void f(void) {\n"
        "  return;\n"
        "  dead();\n"
        "}\n",
        encoding="utf-8",
    )

    # Documented default is ON — do not call set(...True) before this extract.
    assert get_c_cpp_unreachable_warnings() is True
    extract([main, body], root=root, cache_root=root)
    err_on = capsys.readouterr().err
    assert "fall-through-unreachable" in err_on
    # Disclaimer phrase only (not a loose 'asm' substring).
    assert "assembler jumps" in err_on

    set_c_cpp_unreachable_warnings(False)
    assert get_c_cpp_unreachable_warnings() is False
    # Fresh cache_root leaf so extract runs again
    root2 = root / "off"
    root2.mkdir()
    main2 = root2 / f"main{suffix}"
    body2 = root2 / f"body{suffix}"
    main2.write_text(main.read_text(encoding="utf-8"), encoding="utf-8")
    body2.write_text(body.read_text(encoding="utf-8"), encoding="utf-8")
    extract([main2, body2], root=root2, cache_root=root2)
    err_off = capsys.readouterr().err
    assert "fall-through-unreachable" not in err_off


_ALT_BRANCHES = {
    "else": (
        "#if FEATURE\n  a();\n  return;\n  dead();\n"
        "#else\n  b();\n#endif\n",
        {"a()", "b()"},
    ),
    "elif-chain": (
        "#if FEATURE\n  a();\n  return;\n  dead();\n"
        "#elif OTHER\n  c();\n  return;\n  dead2();\n"
        "#else\n  b();\n#endif\n",
        {"a()", "b()", "c()"},
    ),
    "ifdef-else": (
        "#ifdef FEATURE\n  a();\n  return;\n  dead();\n"
        "#else\n  b();\n#endif\n",
        {"a()", "b()"},
    ),
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_ALT_BRANCHES))
def test_return_in_preproc_branch_keeps_alternate_branches(
    tmp_path: Path, suffix: str, case: str
) -> None:
    """#5357: #elif / #else are other build configs, not code after the return."""
    body, live = _ALT_BRANCHES[case]
    root = _real(tmp_path)
    src = root / f"f{suffix}"
    src.write_text(
        "".join(f"void {n}(void) {{}}\n" for n in ("a", "b", "c", "dead", "dead2", "after"))
        + "void f(void) {\n" + body + "  after();\n}\n",
        encoding="utf-8",
    )
    result = extract([src], root=root, cache_root=root)
    targets = _call_targets(result, "f()")
    assert live | {"after()"} <= targets
    assert not {"dead()", "dead2()"} & targets


# ---------------------------------------------------------------------------
# Function-level label activation: a reachable goto opens its label wherever it
# sits, and reachability flows on from there (break out, loop back edge, code
# after the loop). Unreachable gotos never open anything.
# ---------------------------------------------------------------------------

_CALLEES = (
    "a", "b", "head", "body", "more", "after", "release", "dead", "one", "two",
    "check", "inside", "q", "r", "tick",
)


def _targets_for(tmp_path: Path, suffix: str, fn_src: str, head: str = "") -> set[str]:
    root = _real(tmp_path)
    src = root / f"f{suffix}"
    src.write_text(
        head + "".join(f"void {n}(void) {{}}\n" for n in _CALLEES) + fn_src,
        encoding="utf-8",
    )
    result = extract([src], root=root, cache_root=root)
    return _call_targets(result, "f()")


_LABEL_FLOW_CASES: dict[str, tuple[str, set[str], set[str]]] = {
    # #5338 P2: the goto lands on a label nested in an if inside while (1); the
    # break there leaves the loop, so after() is reachable.
    "goto_reached_nested_break_leaves_loop": (
        "  while (1) {\n"
        "    tick();\n"
        "    if (x) goto L;\n"
        "    return;\n"
        "    if (y) { L: more(); break; }\n"
        "  }\n"
        "  after();\n",
        {"tick()", "more()", "after()"},
        set(),
    ),
    # Jumping into a loop the fall-through never reaches: the back edge makes
    # the body before the label reachable, and a non-constant loop exits.
    "goto_into_dead_loop_back_edge_and_exit": (
        "  if (x) goto inside;\n"
        "  return;\n"
        "  while (y) {\n"
        "    head();\n"
        "  inside:\n"
        "    body();\n"
        "  }\n"
        "  after();\n",
        {"head()", "body()", "after()"},
        set(),
    ),
    "goto_into_dead_infinite_loop_with_break": (
        "  if (x) goto inside;\n"
        "  return;\n"
        "  while (1) {\n"
        "    head();\n"
        "  inside:\n"
        "    body();\n"
        "    if (y) break;\n"
        "  }\n"
        "  after();\n",
        {"head()", "body()", "after()"},
        set(),
    ),
    "goto_into_dead_infinite_loop_without_break": (
        "  if (x) goto inside;\n"
        "  return;\n"
        "  while (1) {\n"
        "    head();\n"
        "  inside:\n"
        "    body();\n"
        "  }\n"
        "  after();\n",
        {"head()", "body()"},
        {"after()"},
    ),
    # The goto that opens `first` is only found after `first` is passed, so a
    # second pass is needed.
    "backward_goto_needs_second_pass": (
        "  if (x) goto second;\n"
        "  return;\n"
        "first:\n"
        "  one();\n"
        "  return;\n"
        "second:\n"
        "  two();\n"
        "  goto first;\n",
        {"one()", "two()"},
        set(),
    ),
    # Only the label is entered: the dead if's own condition is not evaluated.
    "dead_if_condition_skipped_label_inside_kept": (
        "  if (x) goto L;\n"
        "  return;\n"
        "  if (y) { check(); L: inside(); }\n",
        {"inside()"},
        {"check()"},
    ),
    "goto_in_dead_code_opens_nothing": (
        "  a();\n"
        "  return;\n"
        "  goto L;\n"
        "  dead();\n"
        "L:\n"
        "  release();\n",
        {"a()"},
        {"dead()", "release()"},
    ),
    "do_while_one_without_break_cuts_after": (
        "  do {\n"
        "    tick();\n"
        "  } while (1);\n"
        "  after();\n",
        {"tick()"},
        {"after()"},
    ),
    "do_while_one_with_break_keeps_after": (
        "  do {\n"
        "    tick();\n"
        "    if (x) break;\n"
        "  } while (1);\n"
        "  after();\n",
        {"tick()", "after()"},
        set(),
    ),
    "do_while_zero_keeps_after": (
        "  do {\n"
        "    tick();\n"
        "  } while (0);\n"
        "  after();\n",
        {"tick()", "after()"},
        set(),
    ),
    # A case wrapped in #if is still a switch entry, even after a returning case.
    "case_inside_preproc_if_in_switch": (
        "  switch (x) {\n"
        "  case 0:\n"
        "    return;\n"
        "    dead();\n"
        "#if FEATURE\n"
        "  case 1:\n"
        "    q();\n"
        "    break;\n"
        "#endif\n"
        "  default:\n"
        "    r();\n"
        "  }\n"
        "  after();\n",
        {"q()", "r()", "after()"},
        {"dead()"},
    ),
    "continue_in_infinite_loop_does_not_exit": (
        "  for (;;) {\n"
        "    tick();\n"
        "    if (x) continue;\n"
        "    body();\n"
        "  }\n"
        "  after();\n",
        {"tick()", "body()"},
        {"after()"},
    ),
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_LABEL_FLOW_CASES))
def test_label_activation_flows_through_loops(
    tmp_path: Path, suffix: str, case: str
) -> None:
    body, live, dead = _LABEL_FLOW_CASES[case]
    targets = _targets_for(
        tmp_path, suffix, "int x, y;\nvoid f(void) {\n" + body + "}\n"
    )
    assert live <= targets, (case, targets)
    assert not dead & targets, (case, targets)


_COMPUTED_GOTO_CASES: dict[str, tuple[str, set[str], set[str]]] = {
    # #5338 review: `goto *p;` may land on the address-taken label after return.
    "pointer": (
        "  void *p = &&cleanup;\n"
        "  a();\n"
        "  if (x) goto *p;\n"
        "  return;\n"
        "cleanup:\n"
        "  release();\n",
        {"a()", "release()"},
        set(),
    ),
    # `goto *table[i];` parses as an ERROR node; it still opens the labels.
    "table": (
        "  static void *table[] = { &&one_l, &&two_l };\n"
        "  if (x) goto *table[y];\n"
        "  return;\n"
        "one_l:\n"
        "  one();\n"
        "  return;\n"
        "two_l:\n"
        "  two();\n",
        {"one()", "two()"},
        set(),
    ),
    # Only labels whose address is taken can be computed-goto targets.
    "label_without_address_stays_dead": (
        "  void *p = &&cleanup;\n"
        "  if (x) goto *p;\n"
        "  return;\n"
        "other:\n"
        "  dead();\n"
        "cleanup:\n"
        "  release();\n",
        {"release()"},
        {"dead()"},
    ),
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_COMPUTED_GOTO_CASES))
def test_computed_goto_opens_address_taken_labels(
    tmp_path: Path, suffix: str, case: str
) -> None:
    body, live, dead = _COMPUTED_GOTO_CASES[case]
    targets = _targets_for(
        tmp_path, suffix, "int x, y;\nvoid f(void) {\n" + body + "}\n"
    )
    assert live <= targets, (case, targets)
    assert not dead & targets, (case, targets)


def test_cpp_lambda_return_only_ends_the_lambda(tmp_path: Path) -> None:
    """A return inside a lambda body cuts the lambda's tail, not the caller's."""
    targets = _targets_for(
        tmp_path,
        ".cpp",
        "void f(void) {\n"
        "  auto l = []() {\n"
        "    a();\n"
        "    return;\n"
        "    dead();\n"
        "  };\n"
        "  after();\n"
        "}\n",
    )
    assert {"a()", "after()"} <= targets
    assert "dead()" not in targets


# Preprocessor branches that split one statement leave its real body stranded
# after a parse error; tree-sitter then sees a bare block that always returns.
# Patterns taken from STM32 HAL sources (HAL_PWREx_ConfigSupply, HAL_SAI_Init).
_SPLIT_BY_PREPROC_CASES: dict[str, str] = {
    "if_condition_per_branch": (
        "#if defined(FEATURE)\n"
        "  if (x == 0U)\n"
        "#else\n"
        "  if (y != 1)\n"
        "#endif /* FEATURE */\n"
        "  {\n"
        "    if (x) { return; } else { return; }\n"
        "  }\n"
        "  after();\n"
    ),
    "else_if_chain_with_wrapped_link": (
        "  if (x)\n"
        "  {\n"
        "    a();\n"
        "  }\n"
        "#if defined(FEATURE)\n"
        "  else if (y)\n"
        "  {\n"
        "    b();\n"
        "  }\n"
        "#endif /* FEATURE */\n"
        "  else\n"
        "  {\n"
        "    return;\n"
        "  }\n"
        "  after();\n"
    ),
}


@pytest.mark.parametrize(
    "case,suffix",
    [
        ("if_condition_per_branch", ".c"),
        ("if_condition_per_branch", ".cpp"),
        # tree-sitter-cpp loses `after();` out of the function body here, so
        # only the C parse (the HAL case) can keep it.
        ("else_if_chain_with_wrapped_link", ".c"),
    ],
)
def test_block_after_parse_error_does_not_cut_fall_through(
    tmp_path: Path, suffix: str, case: str
) -> None:
    targets = _targets_for(
        tmp_path,
        suffix,
        "int x, y;\nvoid f(void) {\n" + _SPLIT_BY_PREPROC_CASES[case] + "}\n",
    )
    assert "after()" in targets, (case, targets)


_REGION_LABEL_CASES: dict[str, tuple[str, set[str], set[str]]] = {
    # #5338 review: only the lambda takes &&L, so the outer computed goto must
    # not open the outer, unreachable L.
    "lambda_address_does_not_open_outer_label": (
        "  void *p = &&M;\n"
        "  auto g = [] { void *q = &&L; goto *q; L: inside(); };\n"
        "  goto *p;\n"
        "  return;\n"
        "  L: dead();\n"
        "  M: a();\n",
        {"a()", "inside()"},
        {"dead()"},
    ),
    # A lambda's &&M must not narrow the outer computed goto either: with no
    # outer address taken, it may land on every outer label.
    "lambda_address_does_not_hide_outer_labels": (
        "  auto g = [] { void *q = &&M; goto *q; M: inside(); };\n"
        "  void *p = (void *)x;\n"
        "  goto *p;\n"
        "  return;\n"
        "  L: release();\n",
        {"inside()", "release()"},
        set(),
    ),
    # A lambda's goto jumps inside the lambda only.
    "lambda_goto_does_not_open_outer_label": (
        "  auto g = [] { goto L; L: inside(); };\n"
        "  return;\n"
        "  L: dead();\n",
        {"inside()"},
        {"dead()"},
    ),
    # GNU statement expressions share the function's labels: a goto inside
    # one may leave for an outer label.
    "statement_expression_goto_leaves_for_outer_label": (
        "  int v = ({ if (x) goto fail; 1; });\n"
        "  a();\n"
        "  return;\n"
        "  fail: release();\n",
        {"a()", "release()"},
        set(),
    ),
    "statement_expression_computed_goto": (
        "  void *p = &&fail;\n"
        "  int v = ({ goto *p; 0; });\n"
        "  return;\n"
        "  fail: release();\n",
        {"release()"},
        set(),
    ),
    "unreachable_statement_expression_opens_nothing": (
        "  return;\n"
        "  { int v = ({ if (x) goto fail; 1; }); }\n"
        "  fail: dead();\n",
        set(),
        {"dead()"},
    ),
}


@pytest.mark.parametrize(
    "case,suffix",
    [
        *((c, ".cpp") for c in _REGION_LABEL_CASES if c.startswith("lambda")),
        *(
            (c, s)
            for c in _REGION_LABEL_CASES
            if not c.startswith("lambda")
            for s in (".c", ".cpp")
        ),
    ],
)
def test_label_scope_of_nested_regions(tmp_path: Path, suffix: str, case: str) -> None:
    body, live, dead = _REGION_LABEL_CASES[case]
    targets = _targets_for(
        tmp_path, suffix, "int x, y;\nvoid f(void) {\n" + body + "}\n"
    )
    assert live <= targets, (case, targets)
    assert not dead & targets, (case, targets)


# GNU statement expressions are part of the enclosing function: what they do to
# the control flow acts on the code around them (#5338 review).
_STATEMENT_EXPRESSION_FLOW_CASES: dict[str, tuple[str, set[str], set[str]]] = {
    "goto_after_return_opens_nothing": (
        "  int v; v = ({ a(); return; goto fail; 1; });\n"
        "  return;\n"
        "  fail: dead();\n",
        {"a()"},
        {"dead()"},
    ),
    "computed_goto_after_return_opens_nothing": (
        "  void *p = &&fail;\n"
        "  ({ a(); return; goto *p; 1; });\n"
        "  return;\n"
        "  fail: dead();\n",
        {"a()"},
        {"dead()"},
    ),
    "return_ends_the_function": (
        "  a();\n  ({ return; 1; });\n  dead();\n",
        {"a()"},
        {"dead()"},
    ),
    "infinite_loop_cuts_after": (
        "  ({ while (1) { a(); } 1; });\n  dead();\n",
        {"a()"},
        {"dead()"},
    ),
    "break_leaves_enclosing_loop": (
        "  while (1) { a(); ({ if (x) break; 1; }); body(); }\n  after();\n",
        {"a()", "body()", "after()"},
        set(),
    ),
    "nested_break_leaves_enclosing_loop": (
        "  while (1) { ({ ({ if (x) break; 1; }); 1; }); }\n  after();\n",
        {"after()"},
        set(),
    ),
    "break_of_inner_loop_stays_inside": (
        "  while (1) { ({ while (x) { break; } 1; }); a(); }\n  dead();\n",
        {"a()"},
        {"dead()"},
    ),
    "break_of_inner_switch_stays_inside": (
        "  while (1) { ({ switch (x) { case 1: case 2: { a(); } break; default: ; } 1; }); }\n"
        "  dead();\n",
        {"a()"},
        {"dead()"},
    ),
    "continue_reaches_do_condition": (
        "  do { ({ if (x) continue; 1; }); return; } while (check(), y);\n  after();\n",
        {"check()", "after()"},
        set(),
    ),
    "continue_reaches_for_update": (
        "  for (; x; tick()) { ({ if (y) continue; 1; }); return; }\n  after();\n",
        {"tick()", "after()"},
        set(),
    ),
    "break_in_case_leaves_switch": (
        "  switch (x) { case 1: ({ if (y) break; 1; }); return; default: return; }\n"
        "  after();\n",
        {"after()"},
        set(),
    ),
    "break_in_inner_condition_leaves_outer_loop": (
        "  while (1) { while (({ if (x) break; y; })) { a(); } }\n  after();\n",
        {"a()", "after()"},
        set(),
    ),
    "return_in_condition_cuts_both_arms": (
        "  if (({ a(); return; 1; })) { dead(); } else { inside(); }\n  q();\n",
        {"a()"},
        {"dead()", "inside()", "q()"},
    ),
    "right_of_and_may_not_run": (
        "  x && ({ return; 1; });\n  after();\n",
        {"after()"},
        set(),
    ),
    "one_arm_of_conditional_may_return": (
        "  x ? ({ return; 1; }) : 0;\n  after();\n",
        {"after()"},
        set(),
    ),
    "both_arms_of_conditional_return": (
        "  x ? ({ return; 1; }) : ({ return; 1; });\n  dead();\n",
        set(),
        {"dead()"},
    ),
    "sizeof_operand_is_not_evaluated": (
        "  (void)sizeof(({ return; 1; }));\n  after();\n",
        {"after()"},
        set(),
    ),
    # A macro of another file is an ordinary call: its arguments are evaluated
    # (out of scope: such a macro may skip them).
    "argument_of_another_files_macro_is_evaluated": (
        "  MAYBE(({ return; 1; }));\n  after();\n",
        set(),
        {"after()"},
    ),
    "goto_inside_to_its_own_label": (
        "  ({ goto L; dead(); L: a(); 1; });\n  after();\n",
        {"a()", "after()"},
        {"dead()"},
    ),
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_STATEMENT_EXPRESSION_FLOW_CASES))
def test_statement_expression_flow_is_the_functions_flow(
    tmp_path: Path, suffix: str, case: str
) -> None:
    body, live, dead = _STATEMENT_EXPRESSION_FLOW_CASES[case]
    targets = _targets_for(
        tmp_path, suffix, "int x, y;\nvoid f(void) {\n" + body + "}\n"
    )
    assert live <= targets, (case, targets)
    assert not dead & targets, (case, targets)


# Macros are not expanded; tree-sitter misreads the ones that carry control flow.
_MACRO_FLOW_CASES: dict[str, tuple[str, set[str], set[str]]] = {
    # LwIP: LWIP_ERROR("msg", cond, set_errno(e); done_socket(s); return -1;);
    "return_in_macro_argument": (
        "  CHK(x != 0, a(); b(); return;);\n"
        "  CHK(y, a(); return;);\n"
        "  after();\n",
        {"a()", "after()"},
        set(),
    ),
    "return_in_multi_line_macro_argument": (
        "  CHK(x != 0,\n      a(); b(); return;);\n  after();\n",
        {"a()", "after()"},
        set(),
    ),
    # LwIP: LWIP_ERROR("msg", cond, res = ERR_ARG; goto done);
    "goto_in_macro_argument": (
        "  CHK(x, a(); goto done);\n"
        "  body();\n"
        "  return;\n"
        "  done: release();\n",
        {"a()", "body()", "release()"},
        set(),
    ),
    "only_goto_in_macro_argument": (
        "  CHK(x, goto done);\n"
        "  body();\n"
        "  return;\n"
        "  done: release();\n",
        {"body()", "release()"},
        set(),
    ),
    "break_in_macro_argument": (
        "  while (1) { a(); CHK(x, break); }\n  after();\n",
        {"a()", "after()"},
        set(),
    ),
    "break_after_call_in_macro_argument": (
        "  while (1) { a(); CHK(x, b(); break;); body(); }\n  after();\n",
        {"a()", "body()", "after()"},
        set(),
    ),
    "macro_if_before_return": (
        "  WHEN(x) return;\n  after();\n",
        {"after()"},
        set(),
    ),
    "macro_if_before_indented_goto": (
        "  WHEN(x)\n    goto done;\n  body();\n  return;\n  done: release();\n",
        {"body()", "release()"},
        set(),
    ),
    "macro_if_before_break": (
        "  while (1) { a(); WHEN(x) break; body(); }\n  after();\n",
        {"a()", "body()", "after()"},
        set(),
    ),
    "macro_loop_block": (
        "  FOREACH(x) { a(); return; }\n  after();\n",
        {"after()"},
        set(),
    ),
    "if_before_macro_if": (
        "  if (x) WHEN(y) return; else return;\n  after();\n",
        {"after()"},
        set(),
    ),
    # Out of scope: `NAME;` of another file is no jump, even when it is the only
    # way out of an infinite loop.
    "bare_name_of_another_file_is_no_break": (
        "  while (1) { a(); if (x) LEAVE; }\n  after();\n",
        {"a()"},
        {"after()"},
    ),
    # Out of scope: reachable code the parser cannot read, so nothing is cut.
    "return_after_macro_argument_does_not_cut": (
        "  CHK(x, a(); return;);\n"
        "  body();\n"
        "  return;\n"
        "  after();\n",
        {"a()", "body()", "after()"},
        set(),
    ),
    "goto_argument_then_return_does_not_cut": (
        "  CHK(x, a(); goto done);\n"
        "  return;\n"
        "  after();\n"
        "  done: release();\n",
        {"a()", "after()", "release()"},
        set(),
    ),
    "loop_with_macro_argument_does_not_cut": (
        "  while (1) { a(); check(x, b(); return;); }\n  after();\n",
        {"a()", "after()"},
        set(),
    ),
    # Guards: the early return of a USER CODE block still cuts, also with such
    # code behind it.
    "return_before_macro_argument_still_cuts": (
        "  /* USER CODE BEGIN 1 */\n"
        "  body();\n"
        "  return;\n"
        "  /* USER CODE END 1 */\n"
        "  CHK(x, a(); goto done);\n"
        "  WHEN(x) return;\n"
        "  dead();\n"
        "  done: release();\n",
        {"body()"},
        {"a()", "dead()", "release()"},
    ),
    "nested_return_before_macro_argument_still_cuts": (
        "  if (x) {\n    body();\n    return;\n    CHK(y, a(); return;);\n    dead();\n  }\n  after();\n",
        {"body()", "after()"},
        {"a()", "dead()"},
    ),
    "return_after_macro_call_still_cuts": (
        "  CLK_ENABLE();\n  return;\n  dead();\n",
        set(),
        {"dead()"},
    ),
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_MACRO_FLOW_CASES))
def test_macro_control_flow_does_not_cut(
    tmp_path: Path, suffix: str, case: str
) -> None:
    body, live, dead = _MACRO_FLOW_CASES[case]
    targets = _targets_for(
        tmp_path, suffix, "int x, y;\nvoid f(void) {\n" + body + "}\n"
    )
    assert live <= targets, (case, targets)
    assert not dead & targets, (case, targets)


@pytest.mark.parametrize("macro", ["FOREVER", "ATOMIC"])
@pytest.mark.parametrize("stop", ["break;", "return;"])
def test_c_block_after_bare_macro_does_not_cut(
    tmp_path: Path, macro: str, stop: str
) -> None:
    # C only: tree-sitter-cpp reads `NAME { ... }` as a compound literal and
    # loses the rest of the function body.
    targets = _targets_for(
        tmp_path, ".c", f"void f(void) {{\n  {macro} {{ a(); {stop} }}\n  after();\n}}\n"
    )
    assert {"a()", "after()"} <= targets


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_labels_cut_off_by_macro_return_keep_call_edges_in_lwip_style(
    tmp_path: Path, suffix: str
) -> None:
    """Shape of lwip_bind() / tcp_listen_with_backlog_and_err()."""
    targets = _targets_for(
        tmp_path,
        suffix,
        "int f(int s, int *err) {\n"
        "  int res;\n"
        "  if (!s) {\n    return -1;\n  }\n"
        "  LWIP_ERROR(\"f: invalid address\", (s > 1 &&\n"
        "             s < 9),\n"
        "             a(); b(); return -1;);\n"
        "  LWIP_ERROR(\"f: bad state\", s == 2, res = 3; goto done);\n"
        "  body();\n"
        "  if (s == 3) {\n    LWIP_ERROR(\"f\", s, a(); return -1;);\n    inside();\n  }\n"
        "  more();\n"
        "  return 0;\n"
        "  after();\n"
        "done:\n"
        "  release();\n"
        "  return res;\n"
        "}\n".replace("int f(int s, int *err)", "int f(int s, int *err)"),
    )
    assert {"a()", "b()", "body()", "inside()", "more()", "release()"} <= targets


_LOST_PREPROC_CASES: dict[str, tuple[str, set[str], set[str]]] = {
    # A label right before `#if`: tree-sitter drops the conditional structure.
    "label_before_if_else": (
        "  R1:\n#if X\n  a();\n#else\n  return;\n#endif\n  after();\n",
        {"after()"},
        set(),
    ),
    "label_before_ifdef_elif_else": (
        "  R1:\n#ifdef X\n  a();\n#elif Y\n  b();\n  return;\n#else\n  body();\n  return;\n"
        "#endif\n  after();\n",
        {"b()", "body()", "after()"},
        set(),
    ),
    "dead_label_before_if_stays_dead": (
        "  return;\n  R1:\n#if X\n  a();\n#else\n  dead();\n#endif\n  after();\n",
        set(),
        {"dead()", "after()"},
    ),
    # LwIP eap.c: a condition with `#if` inside it.
    "condition_starts_with_if": (
        "  while (1) {\n"
        "    if (\n#if X\n        !x &&\n#endif\n        y) {\n      a();\n      break;\n    }\n"
        "    body();\n    return;\n  }\n  after();\n",
        {"a()", "body()", "after()"},
        set(),
    ),
    "condition_ends_with_if": (
        "  if (x\n#if X\n      && y\n#endif\n      ) {\n    a();\n    return;\n  }\n  after();\n",
        {"after()"},
        set(),
    ),
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_LOST_PREPROC_CASES))
def test_conditionals_the_parser_loses_do_not_cut(
    tmp_path: Path, suffix: str, case: str
) -> None:
    body, live, dead = _LOST_PREPROC_CASES[case]
    targets = _targets_for(
        tmp_path, suffix, "int x, y;\nvoid f(void) {\n" + body + "}\n"
    )
    assert live <= targets, (case, targets)
    assert not dead & targets, (case, targets)


_OTHER_JUMP_CASES: dict[str, tuple[str, set[str], set[str]]] = {
    "asm_goto_opens_its_labels": (
        '  asm goto("" : : : : L, M);\n'
        "  return;\n"
        "  L: a(); return;\n"
        "  M: b(); return;\n"
        "  N: dead();\n",
        {"a()", "b()"},
        {"dead()"},
    ),
    "dead_asm_goto_opens_nothing": (
        '  return;\n  asm goto("" : : : : L);\n  L: dead();\n',
        set(),
        {"dead()"},
    ),
    "computed_goto_expression_ends_fall_through": (
        "  void *t[1] = { &&L };\n  goto *t[x];\n  dead();\n  L: a();\n",
        {"a()"},
        {"dead()"},
    ),
    "computed_goto_parenthesized_ends_fall_through": (
        "  void *p = &&L;\n  goto *(p);\n  dead();\n  L: a();\n",
        {"a()"},
        {"dead()"},
    ),
    "computed_goto_in_one_arm_only": (
        "  void *t[1] = { &&L };\n  if (x) goto *t[x];\n  body();\n  return;\n  L: a();\n",
        {"a()", "body()"},
        set(),
    ),
    # The form asked about in review: a braced case followed by `break`.
    "braced_case_then_break": (
        "  while (1) {\n"
        "    switch (x) {\n"
        "      case 1:\n"
        "      case 2: {\n        a();\n      } break;\n"
        "      default:\n        b();\n        return;\n"
        "    }\n"
        "    body();\n"
        "  }\n"
        "  dead();\n",
        {"a()", "b()", "body()"},
        {"dead()"},
    ),
    "braced_case_continue_then_break": (
        "  for (;; tick()) {\n"
        "    switch (x) { case 1: { a(); continue; dead(); } break; default: return; }\n"
        "    body();\n"
        "  }\n"
        "  after();\n",
        {"a()", "tick()"},
        {"dead()", "after()", "body()"},
    ),
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_OTHER_JUMP_CASES))
def test_other_jump_forms(tmp_path: Path, suffix: str, case: str) -> None:
    body, live, dead = _OTHER_JUMP_CASES[case]
    targets = _targets_for(
        tmp_path, suffix, "int x, y;\nvoid f(void) {\n" + body + "}\n"
    )
    assert live <= targets, (case, targets)
    assert not dead & targets, (case, targets)


def test_c_nested_function_shares_the_labels(tmp_path: Path) -> None:
    """A function definition in a body reads like `NAME(x) { ... }`, whose
    calls graphify takes as the enclosing function's (#5999), so a GNU nested
    function shares the labels too: its `goto L` opens the outer `L` (kept,
    not cut), and a goto to an outer label (non-local goto) opens it."""
    targets = _targets_for(
        tmp_path,
        ".c",
        "void f(void) {\n"
        "  __label__ out;\n"
        "  void nf(void) { if (one) goto out; goto L; L: ; }\n"
        "  nf();\n"
        "  return;\n"
        "  L: dead();\n"
        "  return;\n"
        "  out: release();\n"
        "}\n",
    )
    assert {"release()", "dead()"} <= targets


def test_cpp_lambda_inside_statement_expression_is_separate(tmp_path: Path) -> None:
    targets = _targets_for(
        tmp_path,
        ".cpp",
        "void f(void) {\n"
        "  ({ auto l = [] { return 1; }; l(); });\n"
        "  after();\n"
        "  while (1) { ({ auto g = [] { while (1) { break; } }; g(); 1; }); }\n"
        "  dead();\n"
        "}\n",
    )
    assert "after()" in targets
    assert "dead()" not in targets


def test_statement_expression_dead_calls_are_counted_once(tmp_path: Path, capsys) -> None:
    """Dead statements of a statement expression in dead code are one warning."""
    previous = get_c_cpp_unreachable_warnings()
    set_c_cpp_unreachable_warnings(True)
    try:
        _targets_for(
            tmp_path, ".c", "void f(void) {\n  return;\n  ({ a(); b(); 1; });\n}\n"
        )
    finally:
        set_c_cpp_unreachable_warnings(previous)
    err = capsys.readouterr().err
    assert err.count("skipped") == 1
    assert "skipped 2 call expression(s)" in err


# How tree-sitter recovers from a macro used as a keyword depends on the macro's
# name and arguments: `if (x) WHEN(y) return;` keeps the `return` in the arm,
# `if (x) WHENEVER(y) return;` leaves it behind the `if`.
_KEYWORD_MACROS = (
    "WHEN(x)", "WHEN(x, y)", "WHENEVER(x)", "UNLESS(a->b)", "unless(x, y)",
    "list_for_each(p, &h)", '_Pragma("x")',
)
_KEYWORD_MACRO_CONTEXTS = {
    "top": "  % return;\n",
    "if": "  if (x) % return;\n",
    "if_indented": "  if (x)\n    %\n      return;\n",
    "if_block": "  if (x) % { return; }\n",
    "if_else": "  if (x) % return; else return;\n",
    "else": "  if (x) a(); else % return;\n",
    "else_if": "  if (x) a(); else if (y) % return;\n",
    "while": "  while (x) % return;\n",
    "for": "  for (; x;) % return;\n",
    "label": "  if (x) goto L;\n  return;\n  L: % return;\n",
    "infinite_loop_body": "  while (1) % { break; }\n",
    "twice": "  if (x) % % return;\n",
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("context", list(_KEYWORD_MACRO_CONTEXTS))
@pytest.mark.parametrize("macro", _KEYWORD_MACROS)
def test_macro_keyword_does_not_cut_wherever_it_is(
    tmp_path: Path, suffix: str, context: str, macro: str
) -> None:
    body = _KEYWORD_MACRO_CONTEXTS[context].replace("%", macro)
    targets = _targets_for(
        tmp_path, suffix, "int x, y;\nvoid f(void) {\n" + body + "  after();\n}\n"
    )
    assert "after()" in targets


_PRAGMA_CASES: dict[str, str] = {
    "return": "  if (x)\n#pragma foo\n  return;\n",
    "block": "  if (x)\n#pragma foo\n  { return; }\n",
    "loop_block": "  while (1)\n#pragma foo\n  { break; }\n",
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_PRAGMA_CASES))
def test_statement_after_pragma_or_attribute_belongs_to_the_condition(
    tmp_path: Path, suffix: str, case: str
) -> None:
    targets = _targets_for(
        tmp_path, suffix, "int x;\nvoid f(void) {\n" + _PRAGMA_CASES[case] + "  after();\n}\n"
    )
    assert "after()" in targets


# A macro of another file is an ordinary call (headers are not read, macros are
# not expanded): a jump, case or label it holds is not seen, so some of these
# cut code that may run. That is the documented scope. A macro this file
# defines once, outside any #if, is expanded. (defines, body, live, dead)
_HIDDEN_JUMP_CASES: dict[str, tuple[str, str, set[str], set[str]]] = {
    "goto_in_unknown_macro": (
        "", "  CHECK(x);\n  a();\n  return;\n  fail: release();\n",
        {"a()"}, {"release()"},
    ),
    "goto_in_bare_macro": (
        "", "  if (x) FAIL;\n  a();\n  return;\n  fail: release();\n",
        {"a()"}, {"release()"},
    ),
    "goto_in_macro_of_this_file": (
        "#define CHECK(c) do { if (!(c)) goto fail; } while (0)\n",
        "  CHECK(x);\n  return;\n  if (y) goto fail;\n  fail: release();\n",
        {"release()"}, set(),
    ),
    "label_named_in_macro_argument": (
        "", "  CHECK(x, fail);\n  return;\n  goto fail;\n  fail: release();\n",
        set(), {"release()"},
    ),
    "asm_goto_macro": (
        "", '  asm_volatile_goto("" : : : : L);\n  return;\n  L: a();\n', {"a()"}, set(),
    ),
    "asm_block_jump": (
        "", "  __asm {\n    CMP r0, #0\n    BEQ L\n  }\n  return;\n  L: a();\n", {"a()"}, set(),
    ),
    "asm_string_jump": (
        "", '  __asm("B L");\n  return;\n  L: a();\n', {"a()"}, set(),
    ),
    "include_before_label": (
        "", '#include "jump.inc"\n  return;\n  L: a();\n', set(), {"a()"},
    ),
    # Guards: these cannot jump there.
    "label_after_known_functions_stays_dead": (
        "#define LOG(c) (void)(c)\n",
        "  a();\n  LOG(x);\n  return;\n  fail: dead();\n",
        {"a()"}, {"dead()"},
    ),
    "macro_after_return_opens_nothing": (
        "", "  a();\n  return;\n  CHECK(x);\n  fail: dead();\n", {"a()"}, {"dead()"},
    ),
    "label_of_dead_goto_stays_dead": (
        "", "  CHECK(x);\n  return;\n  goto fail;\n  fail: dead();\n", set(), {"dead()"},
    ),
    "break_in_unknown_macro": (
        "", "  while (1) { a(); BREAK_IF(x); }\n  after();\n", {"a()"}, {"after()"},
    ),
    "break_in_macro_of_this_file": (
        "#define leave_if(c) if (c) break\n",
        "  while (1) { a(); leave_if(x); }\n  after();\n",
        {"a()", "after()"}, set(),
    ),
    "break_in_nested_macro_of_this_file": (
        "#define LEAVE break\n#define leave_if(c) \\\n  if (c) LEAVE\n",
        "  while (1) { a(); leave_if(x); }\n  after();\n",
        {"a()", "after()"}, set(),
    ),
    "continue_in_unknown_macro": (
        "", "  for (;; a()) { CONTINUE_IF(x); return; }\n", set(), {"a()"},
    ),
    "break_in_bare_macro_before_parse_damage": (
        "", "  for (;;) { BRK; { if (x) ATOMIC continue; } a(); }\n  after();\n",
        {"a()", "after()"}, set(),
    ),
    "include_in_infinite_loop": (
        "", '  while (1) {\n#include "body.inc"\n    a();\n  }\n  after();\n',
        {"a()"}, {"after()"},
    ),
    "macro_of_this_file_without_break_still_cuts": (
        "#define LOG(c) printf(\"break %d\", (c))\n",
        "  while (1) { a(); LOG(x); }\n  dead();\n", {"a()"}, {"dead()"},
    ),
    "functions_in_infinite_loop_still_cut": (
        "", "  while (1) { a(); HAL_Delay(x); }\n  dead();\n", {"a()"}, {"dead()"},
    ),
    "case_macro": (
        "", "  switch (x) { case 1: return; CASE(2) a(); break; default: b(); }\n  after();\n",
        {"b()", "after()"}, {"a()"},
    ),
    "case_macro_with_colon": (
        # `CASE(2):` is a parse error, and an error in a switch may hold a case.
        "", "  switch (x) { case 1: return; CASE(2): a(); break; default: b(); }\n",
        {"a()", "b()"}, set(),
    ),
    "case_macro_blocks": (
        "", "  switch (x) { CASE(1) { a(); return; } CASE(2) { b(); break; } default: body(); }\n",
        {"a()", "b()", "body()"}, set(),
    ),
    "default_macro_label": (
        "", "  switch (x) { case 1: return; OTHERWISE: a(); }\n", set(), {"a()"},
    ),
    "statement_after_default_macro": (
        "", "  switch (x) { case 1: return; DEFAULT a(); b(); }\n", set(), {"a()", "b()"},
    ),
    "include_of_cases": (
        "", '  switch (x) { case 1: return;\n#include "cases.inc"\n  a(); break; default: b(); }\n',
        {"b()"}, {"a()"},
    ),
    "label_macro_behind_computed_goto": (
        "#define TARGET(n) L_##n:\n",
        "  static void *t[] = { &&L_1, &&L_2 };\n  goto *t[x];\n"
        "  TARGET(1) a(); goto *t[x];\n  TARGET(2) b(); return;\n",
        {"a()", "b()"}, set(),
    ),
    "protothread_label_macro": (
        "#define PT_BEGIN(p) switch (p) { case 0:\n#define PT_LABEL(n) case n:\n#define PT_END(p) }\n",
        "  PT_BEGIN(x);\n  a();\n  return;\n  PT_LABEL(9);\n  b();\n  PT_END(x);\n",
        {"a()"}, {"b()"},
    ),
    "case_macro_in_macro_switch": (
        "", "  if (x) SWITCH(x) {\n  CASE(1)\n    a();\n    return;\n  CASE(2)\n    b();\n  }\n  after();\n",
        {"a()", "b()", "after()"}, set(),
    ),
    "goto_into_macro_loop_block": (
        "",
        "  if (x) goto L;\n  return;\n"
        "  while (y) REPEAT(x) { a(); if (x) { L: b(); continue; } return; }\n  after();\n",
        {"a()", "b()", "after()"}, set(),
    ),
    "goto_into_macro_loop_block_after_if": (
        "",
        "  if (x) goto L;\n  return;\n"
        "  if (y) REPEAT(x) { a(); if (x) { L: b(); return; } }\n  after();\n",
        {"a()", "b()", "after()"}, set(),
    ),
    "dead_switch_macros_stay_dead": (
        "", "  a();\n  return;\n  switch (x) { CASE(2) dead(); break; OTHERWISE: dead(); }\n",
        {"a()"}, {"dead()"},
    ),
    "macro_after_return_is_no_entry": (
        "", "  a();\n  return;\n  LOCK() dead();\n", {"a()"}, {"dead()"},
    ),
    # The motivating case: nothing after the USER CODE return comes back.
    "cubemx_early_return_still_cuts": (
        "",
        "  /* USER CODE BEGIN 1 */\n"
        "  a();\n"
        "  return;\n"
        "  /* USER CODE END 1 */\n"
        "  GPIO_InitTypeDef GPIO_InitStruct = {0};\n"
        "  __HAL_RCC_GPIOA_CLK_ENABLE();\n"
        "  UNUSED(x);\n"
        "  if (HAL_ETH_Init(&heth) != HAL_OK) { dead(); goto fail; }\n"
        "  for (;;) { BREAK_IF(x); dead(); }\n"
        "fail:\n"
        "  dead();\n",
        {"a()"}, {"dead()"},
    ),
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_HIDDEN_JUMP_CASES))
def test_jumps_and_entries_hidden_in_macros(tmp_path: Path, suffix: str, case: str) -> None:
    defines, body, live, dead = _HIDDEN_JUMP_CASES[case]
    targets = _targets_for(
        tmp_path, suffix, defines + "int x, y;\nvoid f(void) {\n" + body + "}\n"
    )
    assert live <= targets, (case, targets)
    assert not dead & targets, (case, targets)


# C2y `break outer;` is a parse error to tree-sitter: such a function is not cut.
_NAMED_LOOP_CASES: dict[str, str] = {
    "break_outer": "  outer: while (1) { while (1) { a(); break outer; } }\n",
    "break_outer_in_if": "  outer: for (;;) { for (;;) { if (x) break outer; a(); } }\n",
    "break_switch_by_name": "  sw: switch (x) { case 1: for (;;) { break sw; } default: return; }\n",
    "break_loop_from_switch": "  lp: while (1) { switch (x) { case 1: break lp; default: a(); } }\n",
    "break_do": "  o: do { while (1) { if (x) break o; } } while (1);\n",
    "continue_outer": "  o: while (x) { for (;;) { continue o; } }\n",
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_NAMED_LOOP_CASES))
def test_c2y_named_break_and_continue_do_not_cut(
    tmp_path: Path, suffix: str, case: str
) -> None:
    body = _NAMED_LOOP_CASES[case]
    targets = _targets_for(
        tmp_path, suffix, "int x;\nvoid f(void) {\n" + body + "  after();\n}\n"
    )
    assert "after()" in targets


_SEH_CASES: dict[str, tuple[str, set[str], set[str]]] = {
    "leave": (
        "  __try { a(); __leave; dead(); } __finally { b(); }\n  after();\n",
        {"a()", "b()", "after()"}, {"dead()"},
    ),
    "leave_infinite_loop": (
        "  __try { while (1) { if (x) __leave; } dead(); } __finally { b(); }\n  after();\n",
        {"b()", "after()"}, {"dead()"},
    ),
    "return_runs_finally": (
        "  __try { a(); return; } __finally { b(); }\n  dead();\n", {"a()", "b()"}, {"dead()"},
    ),
    "except_after_return": (
        "  __try { a(); return; } __except (1) { b(); }\n  after();\n",
        {"a()", "b()", "after()"}, set(),
    ),
    "except_after_infinite_loop": (
        "  __try { while (1) { a(); } } __except (one()) { b(); return; }\n  dead();\n",
        {"a()", "one()", "b()"}, {"dead()"},
    ),
    "leave_of_inner_try": (
        "  __try { __try { __leave; } __finally { a(); } b(); } __finally { body(); }\n  after();\n",
        {"a()", "b()", "body()", "after()"}, set(),
    ),
    "dead_leave": (
        "  __try { return; __leave; } __finally { a(); }\n  dead();\n", {"a()"}, {"dead()"},
    ),
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_SEH_CASES))
def test_msvc_structured_exceptions(tmp_path: Path, suffix: str, case: str) -> None:
    body, live, dead = _SEH_CASES[case]
    targets = _targets_for(tmp_path, suffix, "int x;\nvoid f(void) {\n" + body + "}\n")
    assert live <= targets, (case, targets)
    assert not dead & targets, (case, targets)


_CPP_TERMINAL_CASES: dict[str, tuple[str, set[str], set[str]]] = {
    "co_return": ("  a();\n  co_return;\n  dead();\n", {"a()"}, {"dead()"}),
    "co_return_operand": ("  co_return a();\n  dead();\n", {"a()"}, {"dead()"}),
    "co_return_in_one_arm": (
        "  if (x) co_return;\n  after();\n  if (x) co_return {};\n  after();\n", {"after()"}, set(),
    ),
    "co_return_ends_infinite_loop": (
        "  while (true) { co_await a(); if (x) co_return; }\n  dead();\n", {"a()"}, {"dead()"},
    ),
    "co_yield_goes_on": ("  co_yield a();\n  after();\n  co_return;\n", {"a()", "after()"}, set()),
    "co_return_in_macro_argument": (
        "  CHK(x, a(); co_return;);\n  after();\n", {"a()", "after()"}, set(),
    ),
    "co_return_behind_macro": ("  if (x) WHENEVER(y) co_return;\n  after();\n", {"after()"}, set()),
    "goto_after_co_return": (
        "  co_return;\n  goto L;\n  L: dead();\n", set(), {"dead()"},
    ),
    "throw": ("  a();\n  throw 1;\n  dead();\n", {"a()"}, {"dead()"}),
    "throw_in_one_arm": ("  if (x) throw 1;\n  after();\n", {"after()"}, set()),
    "throw_both_arms": ("  if (x) throw 1; else throw a();\n  dead();\n", {"a()"}, {"dead()"}),
    "throw_lands_in_catch": (
        "  try { a(); throw 1; dead(); } catch (int) { b(); }\n  after();\n",
        {"a()", "b()", "after()"}, {"dead()"},
    ),
    "rethrow": (
        "  try { a(); } catch (...) { b(); throw; dead(); }\n  after();\n",
        {"a()", "b()", "after()"}, {"dead()"},
    ),
    "throw_leaves_no_loop": (
        "  while (true) { if (x) throw 1; }\n  dead();\n", set(), {"dead()"},
    ),
    "throw_caught_around_loop": (
        "  try { while (true) { if (x) throw 1; } } catch (...) { }\n  after();\n", {"after()"}, set(),
    ),
    "throw_operand_may_not_run": (
        "  int v = x ? throw 1 : 0;\n  after();\n  x || (throw 1, true);\n  body();\n",
        {"after()", "body()"}, set(),
    ),
    "throw_in_macro_argument": (
        "  CHK(x, a(); throw 1;);\n  after();\n", {"a()", "after()"}, set(),
    ),
}


@pytest.mark.parametrize("case", list(_CPP_TERMINAL_CASES))
def test_cpp_throw_and_co_return_end_fall_through(tmp_path: Path, case: str) -> None:
    body, live, dead = _CPP_TERMINAL_CASES[case]
    targets = _targets_for(tmp_path, ".cpp", "int x, y;\nvoid f(void) {\n" + body + "}\n")
    assert live <= targets, (case, targets)
    assert not dead & targets, (case, targets)


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize(
    "macros",
    ["GUARD UNLESS(x, y)", "REPEAT(x) UNLESS(x, y)", "GUARD WHEN(x > y)", "GUARD WHEN(x && y)"],
)
def test_macro_blocks_of_another_file_read_as_nested_functions(
    tmp_path: Path, suffix: str, macros: str
) -> None:
    """`GUARD UNLESS(x, y) { ... }` reads like `TYPE name(params) { ... }`: the
    block of a macro of another file is a block of the function, as graphify
    reads its calls (#5999), and its `break` is the block's own, no way out of
    the loop (out of scope). Where the reading is a parse error, nothing is
    cut."""
    src = "int x, y;\nvoid f(void) {\n  while (1) { a(); " + macros + " { break; } }\n  after();\n}\n"
    targets = _targets_for(tmp_path, suffix, src)
    parser, _ = _get_parser("tree_sitter_cpp" if suffix == ".cpp" else "tree_sitter_c", "language")
    parse_error = parser.parse(src.encode("utf-8")).root_node.has_error
    assert ("after()" in targets) == parse_error, (macros, targets)


def test_c_nested_function_is_not_a_macro(tmp_path: Path) -> None:
    """Calling a nested function does not jump to an unnamed label."""
    targets = _targets_for(
        tmp_path,
        ".c",
        "void f(void) {\n  int nf(int v) { return v; }\n  nf(1);\n  return;\n  L: dead();\n}\n",
    )
    assert "dead()" not in targets


# A macro this file defines once, outside any #if, is expanded where a statement
# uses it. Only the code around a macro's block is checked here; the calls in
# the block are in _MACRO_BLOCK_CALL_CASES. (defines, body, live, dead)
_SAME_FILE_MACRO_CASES: dict[str, tuple[str, str, set[str], set[str]]] = {
    "object_like_return": (
        "#define RET return\n", "  a();\n  RET;\n  dead();\n", {"a()"}, {"dead()"},
    ),
    "function_like_goto": (
        "#define CHECK(c, l) if (!(c)) goto l\n",
        "  CHECK(x, fail);\n  a();\n  return;\n  fail: release();\n",
        {"a()", "release()"}, set(),
    ),
    "goto_named_in_argument_only": (
        "#define JUMP(l) goto l\n",
        "  if (x) JUMP(fail);\n  return;\n  fail: release();\n",
        {"release()"}, set(),
    ),
    "break_out_of_infinite_loop": (
        "#define BREAK_IF(c) if (c) break\n",
        "  while (1) { a(); BREAK_IF(x); }\n  after();\n",
        {"a()", "after()"}, set(),
    ),
    "nested_macros": (
        "#define LEAVE return\n#define DONE() LEAVE\n", "  a();\n  DONE();\n  dead();\n",
        {"a()"}, {"dead()"},
    ),
    "token_paste": (
        "#define LBL(n) L_##n:\n", "  goto L_1;\n  dead();\n  LBL(1) a();\n", {"a()"}, {"dead()"},
    ),
    "variadic": (
        "#define RUN(...) if (__VA_ARGS__) return\n", "  a();\n  RUN(x, 1);\n  dead();\n",
        {"a()"}, {"dead()"},
    ),
    "case_label": (
        "#define CASE(n) case n:\n",
        "  switch (x) { case 1: return; CASE(2); a(); break; default: b(); }\n  after();\n",
        {"a()", "b()", "after()"}, set(),
    ),
    "block_macro_loop": (
        "#define FOREACH(i) for ((i) = 0; (i) < 4; (i)++)\n",
        "  int i;\n  FOREACH(i) { if (x) return; a(); }\n  after();\n",
        {"after()"}, set(),
    ),
    "block_macro_forever": (
        "#define LOOP(i) for ((i) = 0;; (i)++)\n",
        "  int i;\n  LOOP(i) { a(); }\n  dead();\n",
        set(), {"dead()"},
    ),
    "label_in_macro_block": (
        "#define ONCE(i) for ((i) = 0; (i) < 1; (i)++)\n",
        "  int i;\n  goto L;\n  ONCE(i) { b(); L: a(); }\n  after();\n",
        {"after()"}, set(),
    ),
    "prefix_without_semicolon": (
        "#define WHEN(c) if (c)\n", "  WHEN(x)\n    return;\n  after();\n", {"after()"}, set(),
    ),
    "prefix_return_without_semicolon": (
        "#define WHEN(c) if (c)\n#define ALWAYS WHEN(1)\n", "  ALWAYS\n    return;\n  dead();\n",
        set(), {"dead()"},
    ),
    "case_macros_read_as_an_error": (
        "#define CASE(n) case n:\n",
        "  switch (x) { CASE(1)  CASE(2) goto fail; }\n  a();\n  return;\n  fail: release();\n",
        {"a()", "release()"}, set(),
    ),
    "block_after_object_like_macro": (
        "#define ATOMIC for (i = 0; i < 1; i++)\n#define UNLESS(c) if (!(c))\n",
        "  int i;\n  while (1) { ATOMIC UNLESS(x) { if (y) goto out; } }\n  dead();\n  out: after();\n",
        {"after()"}, {"dead()"},
    ),
    "label_that_is_default": (
        "#define OTHERWISE default\n",
        "  switch (x) { case 1: return; OTHERWISE: a(); }\n  after();\n",
        {"a()", "after()"}, set(),
    ),
    "nested_prefix_without_semicolon_is_a_parse_error": (
        "#define WHEN(c) if (c)\n", "  if (x) WHEN(y) return;\n  after();\n", {"after()"}, set(),
    ),
    "in_if_is_not_expanded": (
        "#if FAST\n#define RET return\n#endif\n", "  RET;\n  a();\n", {"a()"}, set(),
    ),
    "defined_in_if_branches_is_not_expanded": (
        "#ifdef FAST\n#define RET return\n#else\n#define RET (void)0\n#endif\n",
        "  RET;\n  a();\n", {"a()"}, set(),
    ),
    "undefined_is_not_expanded": (
        "#define RET return\n#undef RET\n", "  RET;\n  a();\n", {"a()"}, set(),
    ),
    "undefined_in_if_is_unknown": (
        "#define RET return\n#ifdef X\n#undef RET\n#endif\n", "  RET;\n  a();\n", {"a()"}, set(),
    ),
    # As the preprocessor reads it: a macro holds from its #define to the next
    # #define or #undef of its name.
    "redefined_after_undef": (
        "#define RET (void)0\n#undef RET\n#define RET return\n", "  RET;\n  dead();\n",
        set(), {"dead()"},
    ),
    "undefined_then_redefined_harmless": (
        "#define RET return\n#undef RET\n#define RET (void)0\n", "  RET;\n  a();\n",
        {"a()"}, set(),
    ),
    "redefined_without_undef": (
        "#define RET (void)0\n#define RET return\n", "  RET;\n  dead();\n", set(), {"dead()"},
    ),
    # GNU named variadic parameters (`args...`) are an error to tree-sitter, so
    # the macro is not read.
    "gnu_named_variadic_is_not_expanded": (
        "#define RETV(args...) return\n", "  RETV(1);\n  a();\n", {"a()"}, set(),
    ),
    # #5338 P2: a #define in a comment is none.
    "define_in_block_comment_is_none": (
        "/*\n#define RET return\n*/\n", "  RET;\n  a();\n", {"a()"}, set(),
    ),
    "define_in_string_continuation_is_none": (
        'const char *s = "x\\\n#define RET return";\n', "  RET;\n  a();\n", {"a()"}, set(),
    ),
    # A whole-file include guard is no condition (`_cpp_is_header_guard`); the
    # guard is put around the whole file by the test.
    "header_guard_is_no_condition": (
        "#define RET return\n", "  RET;\n  dead();\n", set(), {"dead()"},
    ),
    # Code in front of the #ifndef: no whole-file guard, so a condition.
    "ifndef_after_code_is_a_condition": (
        "#ifndef F_H\n#define F_H\n#define RET return\n", "  RET;\n  a();\n", {"a()"}, set(),
    ),
    "incomplete_expansion_is_not_expanded": (
        "#define BEGIN(c) if (c) {\n#define END }\n",
        "  BEGIN(x);\n  a();\n  END;\n  after();\n", {"a()", "after()"}, set(),
    ),
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_SAME_FILE_MACRO_CASES))
def test_same_file_macros_are_expanded(tmp_path: Path, suffix: str, case: str) -> None:
    defines, body, live, dead = _SAME_FILE_MACRO_CASES[case]
    guarded = case in ("header_guard_is_no_condition", "ifndef_after_code_is_a_condition")
    tail = "#endif\n" if guarded else ""
    head = "#ifndef F_H\n#define F_H\n" if case == "header_guard_is_no_condition" else ""
    targets = _targets_for(
        tmp_path, suffix, defines + "int x, y;\nvoid f(void) {\n" + body + "}\n" + tail, head
    )
    assert live <= targets, (case, targets)
    assert not dead & targets, (case, targets)



@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_macro_is_expanded_only_after_its_define(tmp_path: Path, suffix: str) -> None:
    """#5338 P2: a use in front of the #define is no use of the macro, as the
    preprocessor reads the file top to bottom; one after it is."""
    root = _real(tmp_path)
    src = root / f"f{suffix}"
    src.write_text(
        "".join(f"void {n}(void) {{}}\n" for n in _CALLEES)
        + "void STOP(void) {}\n"
        + "void f(void) {\n  STOP();\n  a();\n}\n"
        + "#define STOP() return\n"
        + "void g(void) {\n  STOP();\n  dead();\n}\n"
        + "#undef STOP\n"
        + "void h(void) {\n  STOP();\n  b();\n}\n",
        encoding="utf-8",
    )
    result = extract([src], root=root, cache_root=root)
    assert "a()" in _call_targets(result, "f()")
    assert "dead()" not in _call_targets(result, "g()")
    assert "b()" in _call_targets(result, "h()")


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_macro_in_an_expansion_is_read_where_the_use_is(tmp_path: Path, suffix: str) -> None:
    """A macro named in another macro's body is looked up where that macro is
    used, not where its body is written."""
    targets = _targets_for(
        tmp_path, suffix,
        "#define OUTER() INNER()\n#define INNER() return\n"
        "void f(void) {\n  OUTER();\n  dead();\n}\n",
    )
    assert "dead()" not in targets


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_leading_macro_of_a_misread_statement_loses_no_call(
    tmp_path: Path, suffix: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A statement tree-sitter cut short does not expand as a whole. Its leading
    macro (`DEFAULT` for `default:`) still counts, and the parse error keeps the
    function whole: no call the extraction finds is dropped."""
    src = (
        "#define DEFAULT default:\n#define UNLESS(c) if (!(c))\nint x, y;\nvoid f(void) {\n"
        "  switch (x) { case 1: return; DEFAULT while (1) UNLESS(x) { a(); goto out; } }\n"
        "  return;\n  out: after();\n}\n"
    )
    (tmp_path / "on").mkdir()
    (tmp_path / "off").mkdir()
    with_pass = _targets_for(tmp_path / "on", suffix, src)
    monkeypatch.setattr(engine_module, "_c_cpp_unreachable_keys", lambda *a, **k: set())
    without_pass = _targets_for(tmp_path / "off", suffix, src)
    assert with_pass == without_pass

# A condition written out as zero or nonzero: a literal, this file's macros, and
# the operators that need no type width. (defines, body, live, dead)
_CONSTANT_CONDITION_CASES: dict[str, tuple[str, str, set[str], set[str]]] = {
    "if_zero": ("", "  if (0) { dead(); } else { a(); }\n  after();\n", {"a()", "after()"}, {"dead()"}),
    "if_one_else": ("", "  if (1) { a(); } else { dead(); }\n", {"a()"}, {"dead()"}),
    "if_zero_entered_by_label": (
        "", "  goto L;\n  if (0) { L: a(); }\n  after();\n", {"a()", "after()"}, set(),
    ),
    "while_not_zero": ("", "  while (!0) { a(); }\n  dead();\n", {"a()"}, {"dead()"}),
    "while_zero": ("", "  while (0) { dead(); }\n  a();\n", {"a()"}, {"dead()"}),
    "for_zero": ("", "  for (; 0; tick()) { dead(); }\n  a();\n", {"a()"}, {"dead()", "tick()"}),
    "do_while_zero_runs_once": ("", "  do { a(); } while (0);\n  after();\n", {"a()", "after()"}, set()),
    "do_while_zero_does_not_loop_back": (
        "", "  if (x) goto mid;\n  return;\n  do { dead(); mid: a(); } while (0);\n  after();\n",
        {"a()", "after()"}, {"dead()"},
    ),
    "logical_operators": (
        "", "  if (x && 0) { dead(); }\n  while (x || 1) { a(); }\n  after();\n",
        {"a()"}, {"dead()", "after()"},
    ),
    "conditional_operator": (
        "", "  if (1 ? 0 : x) { dead(); }\n  while (0 ? x : 2) { a(); }\n  after();\n",
        {"a()"}, {"dead()", "after()"},
    ),
    "comma_and_signs": (
        "", "  if (x, -0) { dead(); }\n  while (x, +1) { a(); }\n  after();\n", {"a()"}, {"dead()", "after()"},
    ),
    "characters": (
        "", "  if ('\\0') { dead(); }\n  if ('\\x00' || L'\\0') { two(); }\n  while ('\\xff') { a(); }\n  after();\n",
        {"a()"}, {"dead()", "two()", "after()"},
    ),
    "unsigned_and_long_literals": (
        "", "  if (0UL) { dead(); } else { b(); }\n  while (0xFFFFFFFFu) { a(); }\n  after();\n",
        {"a()", "b()"}, {"dead()", "after()"},
    ),
    "same_file_macro": (
        "#define DEBUG 0\n#define FOREVER (!DEBUG)\n",
        "  if (DEBUG) { dead(); }\n  while (FOREVER) { a(); }\n  after();\n",
        {"a()"}, {"dead()", "after()"},
    ),
    "same_file_function_like_macro": (
        "#define ON(v) (!!(v))\n", "  if (ON(0)) { dead(); }\n  a();\n", {"a()"}, {"dead()"},
    ),
    "macro_of_another_file_is_unknown": ("", "  if (DEBUG) { a(); }\n  b();\n", {"a()", "b()"}, set()),
    "macro_in_if_is_unknown": (
        "#ifdef X\n#define DEBUG 0\n#endif\n", "  if (DEBUG) { a(); }\n", {"a()"}, set(),
    ),
    "variable_call_sizeof_cast_are_unknown": (
        "", "  if (x) { a(); }\n  if (one()) { b(); }\n  if (sizeof(int) == 4) { two(); }\n"
        "  if ((char)256) { q(); }\n",
        {"a()", "b()", "two()", "q()"}, set(),
    ),
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_CONSTANT_CONDITION_CASES))
def test_conditions_with_known_values(tmp_path: Path, suffix: str, case: str) -> None:
    defines, body, live, dead = _CONSTANT_CONDITION_CASES[case]
    targets = _targets_for(tmp_path, suffix, defines + "int x, y;\nvoid f(void) {\n" + body + "}\n")
    assert live <= targets, (case, targets)
    assert not dead & targets, (case, targets)


# The block of a macro that is not expanded reads as a nested function. Its calls
# are the enclosing function's (#5999), so it is part of that function's flow,
# with its labels and gotos; what the macro is stays unknown.
# (defines, body, live, dead)
_MACRO_BLOCK_CALL_CASES: dict[str, tuple[str, str, set[str], set[str]]] = {
    "reached": ("", "  EACH(x) { a(); }\n  after();\n", {"a()", "after()"}, set()),
    "after_return": ("", "  a();\n  return;\n  EACH(x) { dead(); }\n", {"a()"}, {"dead()"}),
    "dead_code_in_the_block": (
        "", "  EACH(x) { a(); return; dead(); }\n  after();\n", {"a()", "after()"}, {"dead()"},
    ),
    "nested_blocks": ("", "  EACH(x) { EACH(y) { a(); } b(); }\n", {"a()", "b()"}, set()),
    "same_file_macro_never_enters": (
        "#define WHEN(c) if (c)\n", "  WHEN(0) { dead(); }\n  after();\n", {"after()"}, {"dead()"},
    ),
    "same_file_switch": (
        "#define SWITCH(e) switch (e)\n",
        "  SWITCH(x) { dead(); case 1: a(); break; two(); case 2: return; default: b(); }\n  after();\n",
        {"a()", "b()", "after()"}, {"dead()", "two()"},
    ),
    "same_file_switch_in_a_loop": (
        "#define SWITCH(e) switch (e)\n",
        "  while (x) { SWITCH(x) { case 1: return; default: b(); continue; } a(); }\n  after();\n",
        {"a()", "b()", "after()"}, set(),
    ),
    # A header's macro: only a switch it hides can hold these cases.
    "cases_without_a_visible_switch": (
        "", "  EACH(x) { case 1: a(); break; two(); case 2: return; default: b(); }\n  after();\n",
        {"a()", "b()", "after()"}, {"two()"},
    ),
    "cases_in_a_dead_block": (
        "", "  return;\n  EACH(x) { case 1: dead(); break; default: two(); }\n", set(), {"dead()", "two()"},
    ),
    # A goto into the block: when the macro loops, the block runs again from
    # its start.
    "goto_into_the_block": (
        "", "  goto L;\n  EACH(x) { a(); L: b(); }\n  after();\n", {"a()", "b()", "after()"}, set(),
    ),
    "goto_into_a_block_after_return": (
        "", "  if (x) goto L;\n  return;\n  EACH(x) { a(); L: b(); }\n  after();\n",
        {"a()", "b()", "after()"}, set(),
    ),
    "goto_into_a_block_that_returns": (
        "", "  goto L;\n  EACH(x) { L: a(); return; }\n  dead();\n", {"a()"}, {"dead()"},
    ),
    "goto_into_a_nested_block": (
        "", "  goto L;\n  EACH(x) { EACH(y) { L: a(); } }\n  after();\n", {"a()", "after()"}, set(),
    ),
    "goto_into_the_block_reaches_its_cases": (
        "", "  goto L;\n  EACH(x) { case 1: a(); break; L: b(); }\n  after();\n",
        {"a()", "b()", "after()"}, set(),
    ),
    "goto_out_of_the_block": (
        "", "  EACH(x) { if (y) goto out; }\n  return;\n  dead();\nout:\n  b();\n", {"b()"}, {"dead()"},
    ),
    "goto_into_a_dead_block_from_a_dead_goto": (
        "", "  return;\n  goto L;\n  EACH(x) { L: dead(); }\n", set(), {"dead()"},
    ),
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_MACRO_BLOCK_CALL_CASES))
def test_calls_in_the_block_of_a_macro(tmp_path: Path, suffix: str, case: str) -> None:
    defines, body, live, dead = _MACRO_BLOCK_CALL_CASES[case]
    targets = _targets_for(tmp_path, suffix, defines + "int x, y;\nvoid f(void) {\n" + body + "}\n")
    assert live <= targets, (case, targets)
    assert not dead & targets, (case, targets)


# The preprocessor reads a comment as a space; tree-sitter ends the value of a
# `#define` there. What follows the comment is still part of the macro.
_DEFINE_COMMENT_CASES: dict[str, tuple[str, str, set[str], set[str]]] = {
    "break_after_comment": (
        "#define LEAVE two(); /* out */ break\n",
        "  while (1) { a(); LEAVE; }\n  b();\n",
        {"a()", "b()"}, set(),
    ),
    "break_on_the_next_line": (
        "#define LEAVE two(); /* out */ \\\n  break\n",
        "  while (1) { a(); LEAVE; }\n  b();\n",
        {"a()", "b()"}, set(),
    ),
    "comment_over_spliced_lines": (
        "#define LEAVE two(); /* way \\\n  out */ break\n",
        "  while (1) { a(); LEAVE; }\n  b();\n",
        {"a()", "b()"}, set(),
    ),
    "goto_after_comment": (
        "#define FAIL two(); /* out */ goto L\n",
        "  if (x) { FAIL; }\n  return;\nL: b();\n",
        {"b()"}, set(),
    ),
    "return_after_comment": (
        "#define STOP two(); /* out */ return\n",
        "  a();\n  STOP;\n  dead();\n",
        {"a()"}, {"dead()"},
    ),
    "value_after_comment": (
        "#define ON 0 /* or */ + 1\n",
        "  if (ON) { a(); } else { b(); }\n",
        {"a()", "b()"}, set(),
    ),
    "parameters_and_comment": (
        "#define CHK(c, l) if (!(c)) { two(); /* bad */ goto l; }\n",
        "  CHK(x, L)\n  return;\nL: b();\n",
        {"b()"}, set(),
    ),
    "blanks_after_the_name_in_front": (
        "#define GUARD  \n#define LEAVE break\n",
        "  while (1) { a(); LEAVE; }\n  b();\n",
        {"a()", "b()"}, set(),
    ),
    "comment_and_blanks_after_the_name_in_front": (
        "#define GUARD /* on */ \n#define STOP return\n",
        "  a();\n  STOP;\n  dead();\n",
        {"a()"}, {"dead()"},
    ),
    "define_in_the_function": (
        "",
        "#define LEAVE two(); /* out */ break\n  while (1) { a(); LEAVE; }\n  b();\n",
        {"a()", "b()"}, set(),
    ),
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", sorted(_DEFINE_COMMENT_CASES))
def test_comment_inside_a_define(tmp_path: Path, suffix: str, case: str) -> None:
    defines, body, live, dead = _DEFINE_COMMENT_CASES[case]
    targets = _targets_for(tmp_path, suffix, defines + "int x, y;\nvoid f(void) {\n" + body + "}\n")
    assert live <= targets, (case, targets)
    assert not dead & targets, (case, targets)


# What arithmetic, a comparison, a shift or `~` gives depends on type widths and
# signedness. graphify reads no compiler options, so these are not evaluated,
# even where every target agrees: both ways stay possible. (#5338 review:
# unsigned wraparound cut the code a 32-bit target runs.)
_NOT_EVALUATED = {
    "unsigned_sum": "0xFFFFFFFFu + 1u",
    "unsigned_difference": "0u - 1u > 5u",
    "hex_sum": "0xFFFFFFFF + 1",
    "negative_meets_unsigned": "-1 < 0u",
    "negative_is_not_less": "0u <= -1",
    "complement": "~0u == 0xFFFFFFFF",
    "complement_alone": "~0xFFFFu",
    "signed_overflow": "32767 + 1 > 0",
    "shift": "1 << 16",
    "char_signedness": "'\\xff' > 0",
    "char_out_of_range": "'\\x100'",
    "conditional_operator_type": "(1 ? -1 : 0u) < 0",
    "plain_comparison": "1 == 1",
    "plain_arithmetic": "2 * 3 - 6",
    "bitwise_and": "2 & 1",
    "remainder": "39 % 4 == 1",
    "division_by_zero": "1 / 0",
    "inside_a_logical_operator": "x || (1 == 1)",
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_NOT_EVALUATED))
def test_arithmetic_in_a_condition_is_not_evaluated(tmp_path: Path, suffix: str, case: str) -> None:
    cond = _NOT_EVALUATED[case]
    targets = _targets_for(
        tmp_path, suffix,
        "int x, y;\nvoid f(void) {\n"
        f"  if ({cond}) {{ a(); }} else {{ b(); }}\n"
        f"  do {{ one(); if (x) continue; two(); }} while ({cond});\n"
        f"  while ({cond}) {{ q(); }}\n"
        "  after();\n}\n",
    )
    assert {"a()", "b()", "one()", "two()", "q()", "after()"} <= targets, (case, targets)


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
def test_arithmetic_in_a_macro_or_an_enum_is_not_evaluated(tmp_path: Path, suffix: str) -> None:
    targets = _targets_for(
        tmp_path, suffix,
        "#define LAST (0xFFFFFFFFu + 1u)\n#define IS(v, n) ((v) == (n))\nenum { NONE = LAST, SOME = 1 + 1 };\n"
        "void f(void) {\n"
        "  if (LAST) { a(); } else { b(); }\n"
        "  if (IS(1, 2)) { one(); } else { two(); }\n"
        "  if (NONE) { q(); } else { r(); }\n"
        "  while (SOME) { tick(); }\n"
        "  after();\n}\n",
    )
    assert {"a()", "b()", "one()", "two()", "q()", "r()", "tick()", "after()"} <= targets


def test_c_true_is_unknown_unless_this_file_defines_it(tmp_path: Path) -> None:
    targets = _targets_for(tmp_path, ".c", "void f(void) {\n  while (TRUE) { a(); }\n  after();\n}\n")
    assert "after()" in targets
    defined = _targets_for(
        tmp_path, ".c", "#define TRUE 1\nvoid f(void) {\n  while (TRUE) { a(); }\n  after();\n}\n"
    )
    assert "after()" not in defined


# switch: a default takes every value no case takes. Which case a value takes is
# a comparison, so every case stays an entry. (body, live, dead)
_SWITCH_CASES: dict[str, tuple[str, set[str], set[str]]] = {
    "every_case_returns": (
        "  switch (x) { case 0: return; default: return; }\n  dead();\n", set(), {"dead()"},
    ),
    "break_leaves": (
        "  switch (x) { case 0: break; default: return; }\n  after();\n", {"after()"}, set(),
    ),
    "no_default": ("  switch (x) { case 0: return; case 1: return; }\n  after();\n", {"after()"}, set()),
    "default_in_if": (
        "  switch (x) {\n  case 0: return;\n#ifdef X\n  default: return;\n#endif\n  }\n  after();\n",
        {"after()"}, set(),
    ),
    "default_falls_off": ("  switch (x) { case 0: return; default: a(); }\n  after();\n", {"a()", "after()"}, set()),
    "constant_takes_any_case": (
        "  switch (2) { case 1: a(); break; case 2: b(); break; default: two(); }\n  after();\n",
        {"a()", "b()", "two()", "after()"}, set(),
    ),
    # `goto *p;` reads as an ERROR too, but a known one: it is no case label.
    "computed_goto_after_return": (
        "  void *p = &&L;\n  switch (x) { case 1: return; goto *p; default: a(); return; }\n  dead();\nL: two();\n",
        {"a()"}, {"dead()", "two()"},
    ),
    "constant_past_16_bits": (
        "  switch (1) { case 0x10001: a(); break; default: b(); }\n", {"a()", "b()"}, set(),
    ),
    "constant_every_case_returns": (
        "  switch (3) { case 1: a(); return; default: b(); return; }\n  dead();\n",
        {"a()", "b()"}, {"dead()"},
    ),
    "constant_no_default": (
        "  switch (3) { case 1: a(); return; }\n  after();\n", {"a()", "after()"}, set(),
    ),
    "default_of_an_inner_switch": (
        "  switch (x) { case 0: switch (y) { default: a(); } return; }\n  after();\n", {"a()", "after()"}, set(),
    ),
    "case_in_if_takes_all": (
        "  switch (2) {\n#ifdef X\n  case 2: a(); break;\n#endif\n  case 1: b(); break;\n  }\n",
        {"a()", "b()"}, set(),
    ),
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_SWITCH_CASES))
def test_switch_default_and_constant_values(tmp_path: Path, suffix: str, case: str) -> None:
    body, live, dead = _SWITCH_CASES[case]
    targets = _targets_for(tmp_path, suffix, "int x, y;\nvoid f(void) {\n" + body + "}\n")
    assert live <= targets, (case, targets)
    assert not dead & targets, (case, targets)


# A statement tree-sitter cannot read takes the case labels around it into an
# ERROR, so the switch seems to have none. It is reachable with its switch, and
# then nothing in the function is cut. (body)
_UNREADABLE_IN_A_SWITCH = {
    "visible_switch": "switch (x)",
    "same_file_macro": "SWITCH(x)",
    "macro_of_a_header": "HSWITCH(x)",
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("head", list(_UNREADABLE_IN_A_SWITCH))
def test_parse_error_in_a_switch_may_hold_its_cases(tmp_path: Path, suffix: str, head: str) -> None:
    defines = "#define SWITCH(e) switch (e)\n#define CASE(n) case n:\n"
    body = (
        f"  {_UNREADABLE_IN_A_SWITCH[head]} {{ CASE(1) _Pragma(\"foo\") goto L; break; CASE(2) if (x)\n"
        "#pragma foo\nbreak;\n_Pragma(\"foo\") goto L; }\n"
        "  a();\n  return;\nL: b();\n"
    )
    targets = _targets_for(tmp_path, suffix, defines + "int x;\nvoid f(void) {\n" + body + "}\n")
    assert {"a()", "b()"} <= targets
    # Behind a return the switch is not entered, so neither is the error in it.
    dead = _targets_for(tmp_path, suffix, defines + "int x;\nvoid f(void) {\n  one();\n  return;\n" + body + "}\n")
    assert dead == {"one()"}


# An enum constant this file defines once, outside any #if, is known to be zero
# or not when its initializer says so, or when it is the first (0). Counting on
# from the one before is arithmetic, so the others are not known.
# (top, function, live, dead)
_ENUM_CASES: dict[str, tuple[str, str, set[str], set[str]]] = {
    "first_and_written_out": (
        "enum { OFF, /* on */ ON, MANY = 5, NONE = OFF, SAME = MANY };\n",
        "void f(void) {\n  if (OFF) { dead(); }\n  if (MANY) { a(); } else { two(); }\n"
        "  if (NONE) { q(); }\n  while (SAME) { b(); }\n  after();\n}\n",
        {"a()", "b()"}, {"dead()", "two()", "q()", "after()"},
    ),
    "counted_on_is_unknown": (
        "enum { LOW = -1, ZERO, ONE };\n",
        "void f(void) {\n  if (ZERO) { a(); } else { b(); }\n  if (ONE) { one(); } else { two(); }\n}\n",
        {"a()", "b()", "one()", "two()"}, set(),
    ),
    "first_after_an_if_is_unknown": (
        "enum {\n#ifdef X\n  A0,\n#endif\n  A1 };\n", "void f(void) {\n  if (A1) { a(); }\n}\n", {"a()"}, set(),
    ),
    "uses_a_macro": (
        "#define BASE 0\nenum { X0 = BASE };\n",
        "void f(void) {\n  if (X0) { dead(); }\n  a();\n}\n", {"a()"}, {"dead()"},
    ),
    "unknown_before_implicit": (
        "enum { P = SIZE, Q };\n", "void f(void) {\n  if (Q) { a(); }\n}\n", {"a()"}, set(),
    ),
    "in_if_is_unknown": (
        "#ifdef X\nenum { OFF };\n#endif\n", "void f(void) {\n  if (OFF) { a(); }\n}\n", {"a()"}, set(),
    ),
    "if_inside_the_list": (
        "enum { A0,\n#ifdef X\n  A1,\n#endif\n  A2 };\n",
        "void f(void) {\n  if (A2) { a(); } else { b(); }\n}\n", {"a()", "b()"}, set(),
    ),
    "defined_twice_is_unknown": (
        "enum e1 { OFF };\nenum e2 { OFF = 1 };\n", "void f(void) {\n  if (OFF) { a(); }\n}\n",
        {"a()"}, set(),
    ),
    "hidden_by_a_parameter": (
        "enum { OFF };\n", "void f(int OFF) {\n  if (OFF) { a(); }\n}\n", {"a()"}, set(),
    ),
    "hidden_by_a_local": (
        "enum { OFF };\n", "void f(void) {\n  int OFF = 1;\n  if (OFF) { a(); }\n}\n", {"a()"}, set(),
    ),
}


@pytest.mark.parametrize("suffix", [".c", ".cpp"])
@pytest.mark.parametrize("case", list(_ENUM_CASES))
def test_enum_constants_of_this_file(tmp_path: Path, suffix: str, case: str) -> None:
    top, function, live, dead = _ENUM_CASES[case]
    targets = _targets_for(tmp_path, suffix, top + function)
    assert live <= targets, (case, targets)
    assert not dead & targets, (case, targets)


# Function-like code outside a function's `{ }`: a constructor's initializer list
# (which v8 walks since #6131), what a lambda captures, a lambda's default arguments.
_CTOR = "struct S { S(); int v; };\n"
_INITIALIZER_CASES = {
    "lambda": (_CTOR + "S::S() : v([]{ return a(); dead(); }()) { b(); }\n", "S::S()"),
    "lambda_in_braces": (_CTOR + "S::S() : v{[]{ return a(); dead(); }()} { b(); }\n", "S::S()"),
    "lambda_in_a_lambda": (
        _CTOR + "S::S() : v([]{ return []{ return a(); dead(); }(); dead(); }()) { b(); }\n", "S::S()",
    ),
    "in_the_class": ("struct S { S() : v([]{ return a(); dead(); }()) { b(); } int v; };\n", ".S()"),
    "template": (
        "template <class T> struct S { S(); int v; };\n"
        "template <class T> S<T>::S() : v([]{ return a(); dead(); }()) { b(); }\n", "S<T>::S()",
    ),
    "both_lists_and_body": (
        _CTOR + "S::S() : v([]{ return a(); dead(); }()) { b(); return; dead(); }\n", "S::S()",
    ),
    "statement_expression": (
        _CTOR + "S::S() : v(({ goto L; dead(); L: a(); 1; })) { b(); }\n", "S::S()",
    ),
    "body_after_a_list_that_returns": (
        _CTOR + "S::S() : v(({ a(); b(); return; 1; })) { dead(); }\n", "S::S()",
    ),
    "function_try_block": (
        _CTOR + "S::S() try : v([]{ return a(); dead(); }()) { return; dead(); } catch (...) { b(); throw; dead(); }\n",
        "S::S()",
    ),
    "handler_after_a_list_that_throws": (
        _CTOR + "S::S() try : v(({ a(); throw 1; dead(); 1; })) { dead(); } catch (...) { b(); }\n", "S::S()",
    ),
    "capture": (
        "int f() {\n  auto g = [x = []{ return a(); dead(); }()]{ return x; dead(); };\n  b();\n  return g();\n}\n", "f()",
    ),
    "capture_statement_expression": (
        "int f() {\n  auto g = [x = ({ goto L; dead(); L: a(); 1; })]{ return x; };\n  b();\n  return g();\n}\n", "f()",
    ),
    "default_argument": (
        "int f() {\n  auto g = [](int x = []{ return a(); dead(); }()){ return x; };\n  b();\n  return g();\n}\n", "f()",
    ),
}


@pytest.mark.parametrize("case", list(_INITIALIZER_CASES))
def test_cpp_code_beside_a_body_follows_the_same_flow(tmp_path: Path, case: str) -> None:
    code, caller = _INITIALIZER_CASES[case]
    root = _real(tmp_path)
    src = root / "s.cpp"
    src.write_text("".join(f"int {n}() {{ return 0; }}\n" for n in ("a", "b", "dead")) + code, encoding="utf-8")
    targets = _call_targets(extract([src], root=root, cache_root=root), caller)
    assert targets - {"S"} == {"a()", "b()"}, (case, targets)


def test_cpp_parse_error_in_an_initializer_list_keeps_the_body(tmp_path: Path) -> None:
    """The list is part of the function, so it falls under the same rule."""
    root = _real(tmp_path)
    src = root / "s.cpp"
    src.write_text(
        "int a() { return 0; }\nint dead() { return 0; }\n" + _CTOR
        + "S::S() : v(a() @ 1) { return; dead(); }\n", encoding="utf-8",
    )
    result = extract([src], root=root, cache_root=root)
    assert {"a()", "dead()"} <= _call_targets(result, "S::S()")


def test_cpp_label_address_in_a_capture_is_a_goto_target(tmp_path: Path) -> None:
    root = _real(tmp_path)
    src = root / "s.cpp"
    src.write_text(
        "int a() { return 0; }\nint b() { return 0; }\nint f(int n) {\n"
        "  void *t = &&A;\n  auto g = [p = &&B]{ return p; };\n  if (n) t = g();\n  goto *t;\n"
        "A: a(); return 0;\nB: b(); return 0;\n}\n", encoding="utf-8",
    )
    result = extract([src], root=root, cache_root=root)
    assert {"a()", "b()"} <= _call_targets(result, "f()")
