"""A script run inside a command substitution still gets its ``calls`` edge (#5705).

``out=$("$here/b.sh" x)``, ``out=$(./b.sh x)`` and ``echo "$(./b.sh x)"`` all run
the sibling script, but the extractor suppressed every command inside an expansion,
so most script-to-script edges in a scripts folder were missing from the graph.
"""
from __future__ import annotations

import json

HERE = 'here=$(cd "$(dirname "$0")" && pwd)\n'

FILES = {
    "src/b.sh": "#!/bin/bash\necho hi\n",
    "src/plain.sh": '#!/bin/bash\n' + HERE + '"$here/b.sh" x\n',
    "src/subst.sh": '#!/bin/bash\n' + HERE + 'out=$("$here/b.sh" x)\necho "$out"\n',
    "src/or.sh": '#!/bin/bash\n' + HERE + 'out=$("$here/b.sh" x) || true\n',
    "src/litsub.sh": "#!/bin/bash\nout=$(./b.sh x)\n",
    "src/echosub.sh": '#!/bin/bash\n' + HERE + 'echo "$("$here/b.sh" x)"\n',
    "src/srcsub.sh": '#!/bin/bash\n' + HERE + 'source "$("$here/b.sh" x)"\n',
    "src/prefix.sh": "#!/bin/bash\nFOO=$(./b.sh x) true\n",
    "src/braced.sh": '#!/bin/bash\necho "${X:-$(./b.sh x)}"\n',
    # `$(build)` used as a statement's command name is still not a call (#2141).
    "src/namecall.sh": "#!/bin/bash\nbuild() { echo b; }\n$(build)\n",
}


def _callers(tmp_path):
    from graphify.paths import GRAPHIFY_OUT_NAME
    from graphify.watch import _rebuild_code

    for name, content in FILES.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    assert _rebuild_code(tmp_path, no_cluster=True, acquire_lock=False) is True

    graph = json.loads((tmp_path / GRAPHIFY_OUT_NAME / "graph.json").read_text(encoding="utf-8"))
    links = graph.get("links", graph.get("edges", []))
    return {
        edge["source"]
        for edge in links
        if edge.get("relation") == "calls" and edge.get("target") == "src_b_sh__entry"
    }


def test_script_invocation_inside_command_substitution_gets_a_calls_edge(tmp_path):
    callers = _callers(tmp_path)
    for name in ("src_plain_sh__entry", "src_subst_sh__entry", "src_or_sh__entry",
                 "src_litsub_sh__entry", "src_echosub_sh__entry", "src_srcsub_sh__entry",
                 "src_prefix_sh__entry", "src_braced_sh__entry"):
        assert name in callers, f"{name} lost its calls edge to src/b.sh"


def test_substitution_as_command_name_is_not_a_call(tmp_path):
    assert "src_namecall_sh__entry" not in _callers(tmp_path)
