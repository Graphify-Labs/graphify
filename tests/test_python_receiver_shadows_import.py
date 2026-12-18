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
    # `real()` in the same file uses the module itself: its edge proves the
    # module arm ran on this file, so the missing edge from `load` is the guard
    # at work rather than a call that was never extracted.
    control = "\n\ndef real():\n    return config.get('x')\n"
    calls = _calls(tmp_path, {"config.py": CONFIG, "app.py": "import config\n\n" + body + control})
    assert ("app_real", "config_get") in calls, "positive control: the module call resolves"
    assert not any(tgt == "config_get" and src != "app_real" for src, tgt in calls), calls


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
