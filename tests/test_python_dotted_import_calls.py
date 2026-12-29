"""`import pkg.mod` then `pkg.mod.f()` resolves to `pkg/mod.py::f` (#6161).

The module arm matched a call's receiver against each imported module's stem or
alias, but the extractor only recorded a bare-name receiver, so a call through
the module's full dotted path had no receiver at all and got no `calls` edge,
while `import pkg.mod as m; m.f()` and `from pkg import mod; mod.f()` resolved.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract

PACKAGE = {
    "pkg/__init__.py": "",
    "pkg/mod.py": "def f():\n    return 1\n\n\nclass K:\n    pass\n",
    "pkg/other.py": "def f():\n    return 2\n",
    "x/__init__.py": "",
    "x/y.py": "def f():\n    return 3\n",
    "z.py": "def g():\n    return 4\n",
}

# Appended to every fail-closed caller: an imported module's member call that
# must still resolve, so an empty result cannot pass for a correct refusal.
CONTROL = "\n\nimport z\n\n\ndef ctrl():\n    return z.g()\n"


def _calls(tmp_path: Path, caller: str) -> set[tuple[str, str]]:
    files = {**PACKAGE, "c.py": caller}
    paths = []
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    result = extract(sorted(paths), root=tmp_path)
    return {
        (e["source"], e["target"])
        for e in result["edges"]
        if e["relation"] == "calls"
    }


def test_dotted_module_path_call_resolves_6161(tmp_path: Path) -> None:
    calls = _calls(tmp_path, "import pkg.mod\n\ndef h():\n    return pkg.mod.f()\n")
    assert ("c_h", "pkg_mod_f") in calls


def test_dotted_module_path_constructor_resolves_6161(tmp_path: Path) -> None:
    calls = _calls(tmp_path, "import pkg.mod\n\ndef h():\n    return pkg.mod.K()\n")
    assert ("c_h", "pkg_mod_k") in calls


def test_three_level_dotted_path_resolves_6161(tmp_path: Path) -> None:
    (tmp_path / "a/b").mkdir(parents=True)
    (tmp_path / "a/__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "a/b/__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "a/b/c.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (tmp_path / "u.py").write_text("import a.b.c\n\ndef h():\n    return a.b.c.f()\n", encoding="utf-8")
    result = extract(sorted(tmp_path.rglob("*.py")), root=tmp_path)
    assert any(
        e["relation"] == "calls" and e["source"] == "u_h" and e["target"] == "a_b_c_f"
        for e in result["edges"]
    )


def test_two_dotted_imports_of_one_package_both_resolve_6161(tmp_path: Path) -> None:
    # Both imports bind `pkg` to the same package, so neither shadows the other.
    calls = _calls(
        tmp_path,
        "import pkg.mod\nimport pkg.other\n\n"
        "def h():\n    pkg.mod.f()\n    pkg.other.f()\n",
    )
    assert {("c_h", "pkg_mod_f"), ("c_h", "pkg_other_f")} <= calls


@pytest.mark.parametrize(
    "caller",
    [
        pytest.param("import pkg.mod as m\n\ndef h():\n    return pkg.mod.f()\n",
                     id="only-aliased-so-pkg-is-unbound"),
        pytest.param("import pkg.mod\n\ndef h(pkg):\n    return pkg.mod.f()\n",
                     id="parameter-shadows-the-root"),
        pytest.param("import pkg.mod\n\ndef h():\n    pkg = object()\n    return pkg.mod.f()\n",
                     id="local-rebinds-the-root"),
        pytest.param("import pkg.mod\nimport x.y as pkg\n\ndef h():\n    return pkg.mod.f()\n",
                     id="alias-import-rebinds-the-root"),
        pytest.param("import pkg.mod\nfrom q import pkg\n\ndef h():\n    return pkg.mod.f()\n",
                     id="from-import-rebinds-the-root"),
        pytest.param("import pkg.other\n\ndef h():\n    return pkg.mod.f()\n",
                     id="that-submodule-is-not-imported"),
        pytest.param("import pkg.mod\n\ndef h():\n    return pkg.mod.get().f()\n",
                     id="call-result-in-the-chain"),
    ],
)
def test_dotted_call_fails_closed_without_a_clean_binding_6161(tmp_path: Path, caller: str) -> None:
    calls = _calls(tmp_path, caller + CONTROL)
    assert ("c_ctrl", "z_g") in calls, "positive control: module member calls still resolve"
    assert not any(src == "c_h" and tgt.startswith(("pkg_", "x_")) for src, tgt in calls), calls

def test_capitalized_module_alias_call_resolves(tmp_path: Path) -> None:
    # `import m as M` binds a module to a capitalized name; the receiver is a
    # module, not a class (#6400).
    calls = _calls(tmp_path, "import pkg.mod as M\n\ndef h():\n    return M.f()\n")
    assert any(src.endswith("c_h") and tgt == "pkg_mod_f" for src, tgt in calls)


def test_capitalized_plain_module_name_call_resolves(tmp_path: Path) -> None:
    files = {**PACKAGE, "Config.py": "def compute():\n    return 1\n", "c.py": "import Config\n\ndef h():\n    return Config.compute()\n"}
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    result = extract(sorted(tmp_path.rglob("*.py")), root=tmp_path)
    assert any(
        e["relation"] == "calls" and e["source"].endswith("c_h")
        and e["target"].endswith("config_compute")
        for e in result["edges"]
    )
