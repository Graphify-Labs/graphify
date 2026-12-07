"""`import pkg` + `pkg.func()` resolves to a function defined in `pkg/__init__.py`.

The module arm of `_resolve_python_member_calls` (#1883) matches a call's
receiver against the stem of each module imported into the caller's file. A
package is imported as its `__init__.py`, whose stem is `__init__`, not the
package's name, so `pkg.setup()` never matched `pkg` and got no edge, while
`import pkg as p` + `p.setup()` resolved through the alias. The folded key of
`__init__` is `init`, so a receiver spelled `init` matched every imported
package instead. A package's module name is its directory's name.
"""
from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def _calls(tmp_path: Path, files: dict[str, str], caller: str) -> list[tuple[str, str]]:
    for rel, body in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    result = extract(sorted(tmp_path / rel for rel in files), root=tmp_path,
                     cache_root=tmp_path / "graphify-out", parallel=False)
    node = {n["id"]: n for n in result["nodes"]}
    return sorted(
        (node[e["target"]]["label"], node[e["target"]]["source_file"].replace("\\", "/").rsplit("/", 2)[-2])
        for e in result["edges"]
        if e["relation"] == "calls" and node.get(e["source"], {}).get("label") == caller
        and e["target"] in node
    )


_PKG = {"pkg/__init__.py": "def setup():\n    return 1\n"}


def test_a_function_in_a_package_init_resolves_through_the_package_name(tmp_path: Path):
    files = {**_PKG, "main.py": "import pkg\n\n\ndef go():\n    return pkg.setup()\n"}
    assert _calls(tmp_path, files, "go()") == [("setup()", "pkg")]


def test_the_aliased_import_still_resolves(tmp_path: Path):
    files = {**_PKG, "main.py": "import pkg as p\n\n\ndef go():\n    return p.setup()\n"}
    assert _calls(tmp_path, files, "go()") == [("setup()", "pkg")]


def test_two_imported_packages_each_resolve_to_their_own_init(tmp_path: Path):
    files = {
        "a/__init__.py": "def setup():\n    return 1\n",
        "b/__init__.py": "def setup():\n    return 2\n",
        "main.py": "import a\nimport b\n\n\ndef go():\n    a.setup()\n    return b.setup()\n",
    }
    assert _calls(tmp_path, files, "go()") == [("setup()", "a"), ("setup()", "b")]


def test_a_from_import_of_a_same_named_package_does_not_make_the_call_ambiguous(tmp_path: Path):
    """`from tests.mail import x` binds `x`, not `mail`: only `core.mail` is `mail`.

    The shape of Django's tests/mail/tests.py, whose `mail.get_connection()`
    calls must keep resolving to django/core/mail/__init__.py.
    """
    files = {
        "core/__init__.py": "",
        "core/mail/__init__.py": "def get_connection():\n    return 1\n",
        "tests/__init__.py": "",
        "tests/mail/__init__.py": "def helper():\n    return 2\n",
        "tests/mail/tests.py": (
            "from core import mail\nfrom tests.mail import helper\n\n\n"
            "def go():\n    helper()\n    return mail.get_connection()\n"
        ),
    }
    assert ("get_connection()", "mail") in _calls(tmp_path, files, "go()")


def test_a_dotted_import_does_not_bind_the_subpackage_name(tmp_path: Path):
    """`import pkg.sub` binds `pkg`, not `sub`: `sub.configure()` is not that package."""
    files = {
        **_PKG,
        "pkg/sub/__init__.py": "def configure():\n    return 2\n",
        "main.py": "import pkg.sub\n\n\ndef go(sub):\n    return sub.configure()\n",
    }
    assert _calls(tmp_path, files, "go()") == []


def test_a_receiver_named_init_does_not_bind_to_an_imported_package(tmp_path: Path):
    """`init` is a local, not a module: no package is bound to that name."""
    files = {**_PKG, "main.py": "import pkg\n\n\ndef go(init):\n    return init.setup()\n"}
    assert _calls(tmp_path, files, "go()") == []
