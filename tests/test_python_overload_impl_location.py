"""An `@overload`-ed Python callable is located at its implementation.

`typing.overload` stubs share the implementation's name, so they mint the same
node id, and the first definition used to win: the node pointed at the first
stub (`def f(x: int) -> int: ...`), a body that never runs. At runtime the
stubs are discarded and the undecorated `def` that follows is the function.
Found in click (`prompt`, `progressbar`, `edit`), requests, flask, jinja,
httpx and itsdangerous: 41 callables pointed at a stub. Overloads with no
implementation (a `Protocol` member, an `if TYPE_CHECKING:` block) keep the first
stub; a property setter is not an overload and stays on the getter.
"""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def _node(tmp_path: Path, source: str, label: str) -> dict:
    (tmp_path / "m.py").write_text(source)
    result = extract([tmp_path / "m.py"], root=tmp_path, cache_root=tmp_path / "graphify-out")
    return next(n for n in result["nodes"] if n.get("label") == label)


def test_overloaded_function_is_located_at_its_implementation(tmp_path):
    node = _node(tmp_path, (
        "from typing import overload\n"     # 1
        "\n"                                # 2
        "@overload\n"                       # 3
        "def f(x: int) -> int: ...\n"       # 4
        "@overload\n"                       # 5
        "def f(x: str) -> str: ...\n"       # 6
        "def f(x):\n"                       # 7
        "    return x\n"
    ), "f()")
    assert node["source_location"] == "L7"


def test_overloaded_method_is_located_at_its_implementation(tmp_path):
    node = _node(tmp_path, (
        "import typing\n"                           # 1
        "\n"                                        # 2
        "class C:\n"                                # 3
        "    @typing.overload\n"                    # 4
        "    def get(self, k: int) -> int: ...\n"   # 5
        "    @typing.overload\n"                    # 6
        "    def get(self, k: str) -> str: ...\n"   # 7
        "    def get(self, k):\n"                   # 8
        "        return k\n"
    ), ".get()")
    assert node["source_location"] == "L8"


def test_aliased_typing_module_overload_is_recognised(tmp_path):
    node = _node(tmp_path, (
        "import typing as t\n"              # 1
        "\n"                                # 2
        "@t.overload\n"                     # 3
        "def f(x: int) -> int: ...\n"       # 4
        "def f(x):\n"                       # 5
        "    return x\n"
    ), "f()")
    assert node["source_location"] == "L5"


def test_overloaded_nested_function_is_located_at_its_implementation(tmp_path):
    # Nested functions are minted by a separate scan, which skipped the
    # stub check: the node stayed on the first stub (#5891 follow-up).
    node = _node(tmp_path, (
        "from typing import overload\n"         # 1
        "\n"                                    # 2
        "def outer():\n"                        # 3
        "    @overload\n"                       # 4
        "    def inner(x: int) -> int: ...\n"   # 5
        "    @overload\n"                       # 6
        "    def inner(x: str) -> str: ...\n"   # 7
        "    def inner(x):\n"                   # 8
        "        return x\n"
        "    return inner\n"
    ), "inner()")
    assert node["source_location"] == "L8"


def test_implementation_body_calls_stay_on_the_node(tmp_path):
    (tmp_path / "m.py").write_text(
        "from typing import overload\n"
        "\n"
        "def helper():\n"
        "    return 1\n"
        "\n"
        "@overload\n"
        "def f(x: int) -> int: ...\n"
        "def f(x):\n"
        "    return helper()\n"
    )
    result = extract([tmp_path / "m.py"], root=tmp_path, cache_root=tmp_path / "graphify-out")
    ids = {n["label"]: n["id"] for n in result["nodes"]}
    assert any(e["relation"] == "calls" and e["source"] == ids["f()"] and e["target"] == ids["helper()"]
               for e in result["edges"])


def test_overloads_without_implementation_keep_the_first_stub(tmp_path):
    node = _node(tmp_path, (
        "from typing import Protocol, overload\n"   # 1
        "\n"                                        # 2
        "class P(Protocol):\n"                      # 3
        "    @overload\n"                           # 4
        "    def get(self, k: int) -> int: ...\n"   # 5
        "    @overload\n"                           # 6
        "    def get(self, k: str) -> str: ...\n"   # 7
    ), ".get()")
    assert node["source_location"] == "L5"


def test_control_property_setter_stays_on_the_getter(tmp_path):
    node = _node(tmp_path, (
        "class C:\n"                        # 1
        "    @property\n"                   # 2
        "    def x(self):\n"                # 3
        "        return 1\n"                # 4
        "    @x.setter\n"                   # 5
        "    def x(self, v):\n"             # 6
        "        pass\n"
    ), ".x()")
    assert node["source_location"] == "L3"
