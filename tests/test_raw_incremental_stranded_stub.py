"""The raw ``extract --no-cluster`` incremental path must not keep a stranded stub (#5726).

Re-extracting the file that referred to an unresolved stub replaces its edges with
ones that name the resolved definition. The stub then has no edges, and the
clustered path collects it in ``build_merge``'s orphan sweep; the raw path ran no
such sweep, so it stayed in graph.json forever.
"""
from __future__ import annotations

import json
import subprocess
import sys


def _run(cwd):
    return subprocess.run(
        [sys.executable, "-m", "graphify", "extract", ".", "--code-only", "--no-cluster"],
        cwd=cwd, capture_output=True, text=True, timeout=300,
    )


def test_stranded_stub_is_dropped_on_the_raw_incremental_path(tmp_path):
    (tmp_path / "b.py").write_text(
        "from a import A\n\nclass B(A):\n    def m(self):\n        return self.n()\n",
        encoding="utf-8",
    )
    assert _run(tmp_path).returncode == 0

    (tmp_path / "a.py").write_text("class A:\n    def n(self):\n        return 1\n", encoding="utf-8")
    import shutil

    shutil.rmtree(tmp_path / "graphify-out" / "cache", ignore_errors=True)
    second = _run(tmp_path)
    assert second.returncode == 0

    graph = json.loads((tmp_path / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    ids = {node["id"] for node in graph["nodes"]}
    # `a` was the sourceless stub minted before a.py existed; the resolved
    # definition is `a_a`, so nothing may keep the stub alive.
    assert "a" not in ids
    assert "a_a" in ids
