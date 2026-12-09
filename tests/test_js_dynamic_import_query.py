"""A dynamic `import('./x.js?v=1')` must resolve to `x.js` like the static form — #5906.

The static form was fixed in #4860, but the regex rescue for in-function dynamic
imports resolved the raw specifier, query string included. It missed on disk and
minted a phantom stub whose id collided with the real file node, so the real node
was replaced (or dropped on the next incremental update) depending on extraction
order.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize("suffix", ["?v=1", "#frag", "?v=1#frag"])
@pytest.mark.parametrize("importer_first", [True, False])
def test_dynamic_import_with_query_resolves_to_real_file(tmp_path: Path, suffix: str,
                                                         importer_first: bool):
    util = _write(tmp_path / "js/util.js", "export function helper(x) { return x + 1; }\n")
    app = _write(
        tmp_path / "js/app.js",
        "import { helper } from './util.js?v=1';\n"
        "export function main() { return helper(1); }\n",
    )
    both = _write(
        tmp_path / "js/both.js",
        "export async function both() {\n"
        f"  const a = await import('./app.js{suffix}');\n"
        "  return a;\n"
        "}\n",
    )
    files = [both, app, util] if importer_first else [util, app, both]
    result = extract(files, cache_root=tmp_path, root=tmp_path)

    app_nodes = [n for n in result["nodes"]
                 if str(n.get("source_file", "")).replace("\\", "/").endswith(("js/app.js", suffix))
                 and n.get("label") in ("app.js", f"./app.js{suffix}")]
    assert len(app_nodes) == 1, app_nodes
    app_node = app_nodes[0]
    assert app_node["label"] == "app.js"
    assert "?" not in str(app_node["source_file"]) and "#" not in str(app_node["source_file"])

    both_file = next(n["id"] for n in result["nodes"]
                     if n.get("label") == "both.js")
    dyn = [e for e in result["edges"]
           if e["source"] == both_file and e["relation"] == "dynamic_import"]
    assert [e["target"] for e in dyn] == [app_node["id"]]
