"""MIGRATION.md invariant #4: nothing under graphify/extractors/ imports the
graphify.extract facade. Import direction is strictly extract.py -> extractors/.

A function-local import of the facade still couples the package to its parent:
a helper renamed in extract.py breaks the extractor at call time instead of at
import time, and the helper cannot move without first untangling the cycle
(#3666). The check parses source with ``ast`` and never imports a module, so it
has no side effects and also sees imports inside function bodies.
"""
from __future__ import annotations

import ast
from pathlib import Path

import graphify.extract as extract_mod
from graphify.extractors import base as base_mod

EXTRACTORS_DIR = Path(base_mod.__file__).parent

# (module file, imported name) pairs still allowed to reach back into the facade.
# Each entry is a known debt, not a precedent: remove it when the name moves.
# _JS_CONFIG is built from _import_js, part of the config-driven core that
# MIGRATION.md says must leave extract.py as one batch with _extract_generic.
ALLOWED_REVERSE_IMPORTS: frozenset[tuple[str, str]] = frozenset({
    ("liquid.py", "_JS_CONFIG"),
})


def _facade_imports(path: Path) -> list[tuple[int, str]]:
    """(line, imported name) for every import of graphify.extract in ``path``,
    in any spelling: absolute or relative, module or ``from`` form."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "graphify.extract" or alias.name.startswith("graphify.extract."):
                    found.append((node.lineno, "*"))
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            # graphify/extractors/<mod>.py sits one level below graphify/, so
            # level 2 is the graphify package and level 1 is extractors/.
            if node.level == 0:
                parent_is_graphify = module == "graphify"
                is_facade = module == "graphify.extract" or module.startswith("graphify.extract.")
            elif node.level == 2:
                parent_is_graphify = module == ""
                is_facade = module == "extract" or module.startswith("extract.")
            else:
                continue
            if is_facade:
                found.extend((node.lineno, alias.name) for alias in node.names)
            elif parent_is_graphify:
                found.extend((node.lineno, "*") for alias in node.names if alias.name == "extract")
    return found


def _violations() -> dict[tuple[str, str], list[int]]:
    out: dict[tuple[str, str], list[int]] = {}
    for path in sorted(EXTRACTORS_DIR.glob("*.py")):
        for line, name in _facade_imports(path):
            out.setdefault((path.name, name), []).append(line)
    return out


def test_no_extractor_module_imports_the_facade():
    unexpected = {k: v for k, v in _violations().items() if k not in ALLOWED_REVERSE_IMPORTS}
    assert not unexpected, (
        "graphify/extractors/ must not import graphify.extract (MIGRATION.md "
        "invariant #4). Move the helper into the package (usually base.py) and "
        "re-export it from extract.py instead:\n"
        + "\n".join(f"  graphify/extractors/{f}:{lines} imports {n}" for (f, n), lines in sorted(unexpected.items()))
    )


def test_allowlist_has_no_stale_entries():
    """An allowlisted import that is gone must leave the allowlist too, so the
    list only ever shrinks and cannot hide a later regression."""
    stale = ALLOWED_REVERSE_IMPORTS - set(_violations())
    assert not stale, f"remove fixed entries from ALLOWED_REVERSE_IMPORTS: {sorted(stale)}"


def test_detector_sees_every_import_spelling(tmp_path):
    """Guard the guard: each way of spelling a facade import is reported, and
    look-alike names (extractors, extract_utils) are not."""
    src = tmp_path / "probe.py"
    src.write_text(
        "import graphify.extract\n"
        "import graphify.extract as ex\n"
        "from graphify.extract import a\n"
        "from graphify import extract\n"
        "from .. import extract\n"
        "from ..extract import b\n"
        "def f():\n"
        "    from graphify.extract import c\n"
        "import graphify.extractors\n"
        "from graphify.extractors.base import d\n"
        "from graphify import extract_utils\n"
        "from . import extract\n",
        encoding="utf-8",
    )
    assert [line for line, _ in _facade_imports(src)] == [1, 2, 3, 4, 5, 6, 8]


def test_moved_helpers_are_reexported_unchanged_from_the_facade():
    """Invariant #3: the helpers moved to base.py for #3666 stay importable from
    graphify.extract as the very same objects, so existing importers (watch.py,
    build.py, tests) and monkeypatches of the facade keep working."""
    for name in (
        "_file_node_id",
        "_lang_family",
        "_LANG_FAMILY_BY_EXT",
        "_spawn_cannot_reimport_main",
        "_raise_recursion_limit",
        "_RECURSION_LIMIT",
    ):
        assert getattr(extract_mod, name) is getattr(base_mod, name), name
