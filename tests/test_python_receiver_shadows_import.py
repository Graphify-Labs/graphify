"""A parameter or local named like an imported module is a value (#6163).

`import config` then `def load(config: dict): return config.get("x")` bound the
call to `config.py::get` as EXTRACTED: the module arm of the Python member-call
resolver matched the receiver against the file's imports without asking whether
the calling function rebinds that name. The same held for a capitalized
receiver in the class arm (`def f(User): User.save()`).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract


def _calls(tmp_path: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    paths = []
    for name, text in files.items():
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    result = extract(sorted(paths), root=tmp_path)
    return {(e["source"], e["target"]) for e in result["edges"] if e["relation"] == "calls"}


CONFIG = "def get(key):\n    return key\n"


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("def load(config: dict):\n    return config.get('x')\n", id="annotated-parameter"),
        pytest.param("def load(config):\n    return config.get('x')\n", id="parameter"),
        pytest.param("def load(**config):\n    return config.get('x')\n", id="kwargs-parameter"),
        pytest.param("def load():\n    config = {}\n    return config.get('x')\n", id="local"),
        pytest.param("def load(items):\n    for config in items:\n        return config.get('x')\n",
                     id="loop-target"),
        pytest.param("def load(settings):\n    def inner():\n        return config.get('x')\n"
                     "    config = settings\n    return inner\n", id="closure-over-enclosing-local"),
    ],
)
def test_rebound_receiver_does_not_resolve_into_the_module_6163(tmp_path: Path, body: str) -> None:
    # The twin renames only the binding (`config` -> `other`), leaving the call
    # on the module. Its callers resolve, which proves this very function is
    # extracted and would link if unshadowed; the same callers must not link
    # once the binding shadows the module.
    twin = body.replace("config", "other").replace("other.get", "config.get")
    (tmp_path / "twin").mkdir()
    twin_calls = _calls(tmp_path / "twin", {"config.py": CONFIG, "app.py": "import config\n\n" + twin})
    callers = {src for src, tgt in twin_calls if tgt == "config_get"}
    assert callers, "positive control: the unshadowed twin resolves to the module"
    calls = _calls(tmp_path, {"config.py": CONFIG, "app.py": "import config\n\n" + body})
    assert not {src for src, tgt in calls if tgt == "config_get"} & callers, calls


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("def load(items):\n    names = [config for config in items]\n"
                     "    return config.get('x')\n", id="list-comprehension"),
        pytest.param("def load(items):\n    any(config for config in items)\n"
                     "    return config.get('x')\n", id="generator-expression"),
        pytest.param("def load(items):\n    keys = {config: 1 for config in items}\n"
                     "    return config.get('x')\n", id="dict-comprehension"),
    ],
)
def test_comprehension_target_does_not_hide_a_later_module_call_6163(tmp_path: Path, body: str) -> None:
    # A comprehension binds its target in its own scope: after it, `config` is
    # the module again.
    calls = _calls(tmp_path, {"config.py": CONFIG, "app.py": "import config\n\n" + body})
    assert ("app_load", "config_get") in calls


def test_call_inside_a_comprehension_on_its_target_does_not_resolve_6163(tmp_path: Path) -> None:
    calls = _calls(tmp_path, {
        "config.py": CONFIG,
        "app.py": "import config\n\n\ndef load(items):\n"
                  "    return [config.get('x') for config in items]\n\n\n"
                  "def real():\n    return config.get('x')\n",
    })
    assert ("app_real", "config_get") in calls, "positive control: the module call resolves"
    assert ("app_load", "config_get") not in calls


def test_module_receiver_still_resolves_6163(tmp_path: Path) -> None:
    calls = _calls(tmp_path, {
        "config.py": CONFIG,
        "app.py": "import config\n\n\ndef load(other):\n    return config.get('x')\n",
    })
    assert ("app_load", "config_get") in calls


def test_parameter_named_like_an_imported_class_6163(tmp_path: Path) -> None:
    calls = _calls(tmp_path, {
        "models.py": "class User:\n    def save(self):\n        pass\n",
        "app.py": "from models import User\n\n\n"
                  "def shadowed(User):\n    return User.save()\n\n\n"
                  "def real():\n    return User.save()\n",
    })
    assert ("app_shadowed", "models_user_save") not in calls
    assert ("app_real", "models_user_save") in calls
