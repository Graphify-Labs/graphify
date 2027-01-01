"""Editing a PHP file must not detach it from classes in unchanged files.

`_resolve_php_type_references` indexed only the re-extracted files, so after
`graphify update` a `use App\\Base;` of an unchanged file looked external: its
imports/inherits/references edges moved to a stub and the calls through the
class were lost.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from graphify.watch import _rebuild_code

_BASE = "<?php\nnamespace App;\nclass Base { public function ping() { return 1; } }\n"
_OTHER = "<?php\nnamespace Other;\nclass Base { public function ping() { return 2; } }\n"
_CONTRACT = "<?php\nnamespace App\\Contracts;\ninterface Pings { public function ping(); }\n"
_TRAIT = "<?php\nnamespace App\\Concerns;\ntrait Logs { public function log() { return 1; } }\n"

_USERS = {
    "use": "namespace Web;\nuse App\\Base;\nclass Page extends Base { function show() { return $this->ping(); } }\n",
    "alias": "namespace Web;\nuse App\\Base as Root;\nclass Page extends Root { function show() { return $this->ping(); } }\n",
    "group use": "namespace Web;\nuse App\\{Base, Contracts\\Pings};\nclass Page extends Base implements Pings {}\n",
    "same namespace": "namespace App;\nclass Page extends Base { function show() { return $this->ping(); } }\n",
    "qualified": "namespace Web;\nclass Page extends \\App\\Base {}\n",
    "case": "namespace Web;\nuse app\\base;\nclass Page extends base {}\n",
    "trait and type": (
        "namespace Web;\nuse App\\Base;\nuse App\\Concerns\\Logs;\n"
        "class Page { use Logs; function show(Base $b) { return $b->ping(); } }\n"
    ),
    "external": "namespace Web;\nuse Vendor\\Base;\nclass Page extends Base {}\n",
}


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _graph(root: Path) -> tuple[set, set]:
    graph = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    links = graph.get("links", graph.get("edges"))
    return (
        {(n["id"], n["label"], n.get("source_file")) for n in graph["nodes"]},
        {(e["source"], e["relation"], e["target"], e["confidence"]) for e in links},
    )


@pytest.mark.parametrize("user", _USERS.values(), ids=_USERS.keys())
def test_edited_php_file_keeps_its_links_to_unchanged_classes(tmp_path, user):
    files = {
        "app/Base.php": _BASE,
        "app/Contracts/Pings.php": _CONTRACT,
        "app/Concerns/Logs.php": _TRAIT,
        "other/Base.php": _OTHER,
        "web/Page.php": "<?php\n" + user,
    }
    updated, fresh = tmp_path / "updated" / "p", tmp_path / "fresh" / "p"
    _write(updated, files)
    assert _rebuild_code(updated, no_cluster=True)

    files["web/Page.php"] += "// note\n"
    _write(updated, {"web/Page.php": files["web/Page.php"]})
    assert _rebuild_code(updated, no_cluster=True, incremental=True)
    _write(fresh, files)
    assert _rebuild_code(fresh, no_cluster=True)

    assert _graph(updated) == _graph(fresh)


def test_edited_php_file_links_to_the_class_its_namespace_names(tmp_path):
    root = tmp_path / "p"
    page = "<?php\n" + _USERS["use"]
    _write(root, {"app/Base.php": _BASE, "other/Base.php": _OTHER, "web/Page.php": page})
    assert _rebuild_code(root, no_cluster=True)
    _write(root, {"web/Page.php": page.replace("App\\Base", "Other\\Base")})
    assert _rebuild_code(root, no_cluster=True, incremental=True)

    edges = {(s, r, t) for s, r, t, _ in _graph(root)[1]}
    assert ("web_page_page", "inherits", "other_base_base") in edges
    assert ("web_page_page", "inherits", "app_base_base") not in edges


def test_updating_a_relative_subdirectory_keeps_links_to_unchanged_classes(tmp_path, monkeypatch):
    # Run from the parent, stored paths are relative to it, not to the scanned directory.
    page = "<?php\n" + _USERS["use"]
    graphs = []
    for name, first in (("updated", page), ("fresh", page + "// note\n")):
        cwd = tmp_path / name
        _write(cwd / "p", {"app/Base.php": _BASE, "web/Page.php": first})
        monkeypatch.chdir(cwd)
        assert _rebuild_code(Path("p"), no_cluster=True)
        if first == page:
            _write(cwd / "p", {"web/Page.php": page + "// note\n"})
            assert _rebuild_code(Path("p"), no_cluster=True, incremental=True)
        graphs.append(_graph(cwd / "p"))

    assert graphs[0] == graphs[1]
