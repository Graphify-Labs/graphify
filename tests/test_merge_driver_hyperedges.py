"""The git merge driver and the rebuild after it must keep hyperedges (#6322)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from graphify.watch import _rebuild_code

NODES = ("a", "b", "c")


def _he(hid: str | int | None, label: str = "flow") -> dict:
    he = {"label": label, "nodes": list(NODES), "source_file": "app.py"}
    return he if hid is None else {"id": hid, **he}


def _write_graph(path: Path, hyperedges: list | None, *, slots: str = "both") -> Path:
    data: dict = {
        "directed": False, "multigraph": False, "graph": {},
        "nodes": [{"id": n, "label": n, "source_file": "app.py"} for n in NODES],
        "links": [{"source": "a", "target": "b", "relation": "calls"}],
    }
    if hyperedges is not None:
        if slots in ("both", "nested"):
            data["graph"]["hyperedges"] = hyperedges
        if slots in ("both", "top"):
            data["hyperedges"] = hyperedges
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _merge(tmp_path: Path, current: Path, other: Path, base: Path | None = None) -> dict:
    base = base or _write_graph(tmp_path / "base.json", [])
    r = subprocess.run(
        [sys.executable, "-m", "graphify", "merge-driver", str(base), str(current), str(other)],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    merged = json.loads(current.read_text(encoding="utf-8"))
    # Both persistence slots must agree, as to_json writes them (#2485).
    assert merged["hyperedges"] == merged["graph"].get("hyperedges", [])
    return merged


@pytest.mark.parametrize("slots", ["both", "nested", "top"])
def test_merge_driver_unions_hyperedges_from_either_slot(tmp_path, slots):
    cur = _write_graph(tmp_path / "cur.json", [_he("base"), _he("ours")], slots=slots)
    oth = _write_graph(tmp_path / "oth.json", [_he("base"), _he("theirs")], slots=slots)
    merged = _merge(tmp_path, cur, oth)
    assert [h["id"] for h in merged["hyperedges"]] == ["base", "ours", "theirs"]


@pytest.mark.parametrize("theirs", [None, []])
def test_merge_driver_keeps_hyperedges_when_other_side_has_none(tmp_path, theirs):
    cur = _write_graph(tmp_path / "cur.json", [_he("ours")])
    oth = _write_graph(tmp_path / "oth.json", theirs)
    assert [h["id"] for h in _merge(tmp_path, cur, oth)["hyperedges"]] == ["ours"]


def test_merge_driver_same_id_takes_other_side_like_nodes_do(tmp_path):
    cur = _write_graph(tmp_path / "cur.json", [_he("x", "old"), _he("ours")])
    oth = _write_graph(tmp_path / "oth.json", [_he("x", "new")])
    merged = _merge(tmp_path, cur, oth)
    assert [(h["id"], h["label"]) for h in merged["hyperedges"]] == [("x", "new"), ("ours", "flow")]


def test_merge_driver_keeps_idless_hyperedges_without_duplicating_shared_ones(tmp_path):
    cur = _write_graph(tmp_path / "cur.json", [_he(None, "shared"), _he(None, "ours")])
    oth = _write_graph(tmp_path / "oth.json", [_he(None, "shared"), _he(None, "theirs")])
    merged = _merge(tmp_path, cur, oth)
    assert [h["label"] for h in merged["hyperedges"]] == ["shared", "ours", "theirs"]


def test_merge_driver_matches_hyperedges_with_id_zero(tmp_path):
    """0 is falsy but still an id, so the other side's entry replaces ours."""
    cur = _write_graph(tmp_path / "cur.json", [_he(0, "old")])
    oth = _write_graph(tmp_path / "oth.json", [_he(0, "new")])
    assert [h["label"] for h in _merge(tmp_path, cur, oth)["hyperedges"]] == ["new"]


def test_merge_driver_treats_empty_id_as_no_id(tmp_path):
    """An empty id identifies nothing: distinct entries must not collapse."""
    cur = _write_graph(tmp_path / "cur.json", [_he("", "ours")])
    oth = _write_graph(tmp_path / "oth.json", [_he("", "theirs")])
    assert [h["label"] for h in _merge(tmp_path, cur, oth)["hyperedges"]] == ["ours", "theirs"]


@pytest.mark.parametrize("ours, theirs, expected", [
    ("edited", "original", "edited"),   # only we changed it
    ("original", "edited", "edited"),   # only they changed it
    ("ours", "theirs", "theirs"),       # both did: other side wins, like nodes
])
def test_merge_driver_keeps_an_edit_made_on_one_side(tmp_path, ours, theirs, expected):
    base = _write_graph(tmp_path / "base.json", [_he("x", "original")])
    cur = _write_graph(tmp_path / "cur.json", [_he("x", ours)])
    oth = _write_graph(tmp_path / "oth.json", [_he("x", theirs)])
    merged = _merge(tmp_path, cur, oth, base)
    assert [(h["id"], h["label"]) for h in merged["hyperedges"]] == [("x", expected)]


def _merge_stderr(tmp_path: Path, ours: list, theirs: list, base: list) -> str:
    paths = [
        str(_write_graph(tmp_path / f"{name}.json", hyperedges))
        for name, hyperedges in (("base", base), ("cur", ours), ("oth", theirs))
    ]
    r = subprocess.run(
        [sys.executable, "-m", "graphify", "merge-driver", *paths],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    return r.stderr


@pytest.mark.parametrize("base", [[_he("x", "original")], []])
def test_merge_driver_warns_when_both_sides_changed_a_hyperedge(tmp_path, base):
    err = _merge_stderr(tmp_path, [_he("x", "ours")], [_he("x", "theirs")], base)
    warnings = [line for line in err.splitlines() if "both sides changed" in line]
    assert len(warnings) == 1
    assert warnings[0].endswith('version of: "x"')


@pytest.mark.parametrize("ours, theirs", [
    ("edited", "original"),   # only we changed it
    ("original", "edited"),   # only they changed it
    ("same", "same"),         # both made the same change
])
def test_merge_driver_does_not_warn_without_a_conflict(tmp_path, ours, theirs):
    err = _merge_stderr(
        tmp_path, [_he("x", ours)], [_he("x", theirs)], [_he("x", "original")]
    )
    assert "both sides changed" not in err


def test_merge_driver_conflict_warning_stays_one_short_line(tmp_path):
    ids = ["a\nb\x1b[31m", *(f"h{i}" for i in range(6))]
    err = _merge_stderr(
        tmp_path, [_he(i, "ours") for i in ids], [_he(i, "theirs") for i in ids], []
    )
    warnings = [line for line in err.splitlines() if "both sides changed" in line]
    assert len(warnings) == 1
    assert "\x1b" not in err
    assert warnings[0].endswith("and 2 more")


_KEEP = _he("keep")


@pytest.mark.parametrize("ours, theirs, expected", [
    ([_KEEP], [_KEEP, _he("x")], ["keep"]),                 # we deleted it
    ([_KEEP, _he("x")], [_KEEP], ["keep"]),                 # they deleted it
    ([_KEEP], [_KEEP], ["keep"]),                           # both did
    ([_KEEP], [_KEEP, _he("x", "edited")], ["keep", "x"]),  # deleted here, edited there
    ([_KEEP, _he("x", "edited")], [_KEEP], ["keep", "x"]),  # edited here, deleted there
])
def test_merge_driver_honours_a_deletion_unless_the_other_side_edited(
    tmp_path, ours, theirs, expected
):
    base = _write_graph(tmp_path / "base.json", [_KEEP, _he("x")])
    cur = _write_graph(tmp_path / "cur.json", ours)
    oth = _write_graph(tmp_path / "oth.json", theirs)
    assert [h["id"] for h in _merge(tmp_path, cur, oth, base)["hyperedges"]] == expected


def test_merge_driver_replaces_an_edited_idless_hyperedge(tmp_path):
    """Without an id an edit is a removal plus an addition; the old copy must go."""
    base = _write_graph(tmp_path / "base.json", [_KEEP, _he(None, "old")])
    cur = _write_graph(tmp_path / "cur.json", [_KEEP, _he(None, "new")])
    oth = _write_graph(tmp_path / "oth.json", [_KEEP, _he(None, "old")])
    merged = _merge(tmp_path, cur, oth, base)
    assert [h["label"] for h in merged["hyperedges"]] == ["flow", "new"]


@pytest.mark.parametrize("wiped", [None, []])
@pytest.mark.parametrize("wiped_side", ["ours", "theirs"])
def test_merge_driver_does_not_spread_a_wiped_hyperedge_list(tmp_path, wiped, wiped_side):
    """An empty side is what the #6322 rebuild left behind, not a set of deletions."""
    base = _write_graph(tmp_path / "base.json", [_he("a"), _he("b")])
    empty = _write_graph(tmp_path / "empty.json", wiped)
    full = _write_graph(tmp_path / "full.json", [_he("a"), _he("b"), _he("c")])
    cur, oth = (empty, full) if wiped_side == "ours" else (full, empty)
    merged = _merge(tmp_path, cur, oth, base)
    assert [h["id"] for h in merged["hyperedges"]] == ["a", "b", "c"]


def _from(source_file: str, label: str) -> dict:
    """A hyperedge with id "x": the semantic pass can pick one id for two files."""
    return {**_he("x", label), "source_file": source_file}


_A, _B, _B2 = _from("a.md", "A"), _from("b.md", "B"), _from("b.md", "B2")
_C, _C2 = _from("a.md", "C"), _from("a.md", "C2")  # same id AND file as _A


@pytest.mark.parametrize("base, ours, theirs, expected", [
    ([_A, _B], [_A, _B], [_A, _B], ["A", "B"]),       # untouched
    ([], [_A], [_B], ["A", "B"]),                     # each branch added its own
    ([_A, _B], [_B], [_A, _B2], ["B2"]),              # one deleted, its twin edited
    ([_A, _C], [_A, _C], [_A, _C], ["A", "C"]),       # not even the file tells them apart
    ([_A, _C], [_A], [_A, _C], ["A"]),                # ... and we deleted one
    ([_A, _C], [_A, _C], [_A, _C2], ["A", "C2"]),     # ... and they edited one
])
def test_merge_driver_keeps_distinct_hyperedges_sharing_an_id(
    tmp_path, base, ours, theirs, expected
):
    base_path = _write_graph(tmp_path / "base.json", base)
    cur = _write_graph(tmp_path / "cur.json", ours)
    oth = _write_graph(tmp_path / "oth.json", theirs)
    merged = _merge(tmp_path, cur, oth, base_path)
    assert [h["label"] for h in merged["hyperedges"]] == expected


def test_merge_driver_rejects_an_oversized_base(tmp_path):
    """Merging without it would bring deletions back, so leave git a conflict."""
    base = _write_graph(tmp_path / "base.json", [_KEEP, _he("x")])
    with base.open("ab") as f:
        f.truncate(50 * 1024 * 1024 + 1)
    cur = _write_graph(tmp_path / "cur.json", [_KEEP])
    oth = _write_graph(tmp_path / "oth.json", [_KEEP, _he("x")])
    before = cur.read_bytes()
    r = subprocess.run(
        [sys.executable, "-m", "graphify", "merge-driver", str(base), str(cur), str(oth)],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert r.returncode == 1
    assert "exceeds" in r.stderr
    assert cur.read_bytes() == before


@pytest.mark.parametrize("content", ["", "{broken", "[]"])
def test_merge_driver_tolerates_an_unusable_base(tmp_path, content):
    """git passes an empty base when both branches added graph.json."""
    base = tmp_path / "base.json"
    base.write_text(content, encoding="utf-8")
    cur = _write_graph(tmp_path / "cur.json", [_he("ours")])
    oth = _write_graph(tmp_path / "oth.json", [_he("theirs")])
    merged = _merge(tmp_path, cur, oth, base)
    assert [h["id"] for h in merged["hyperedges"]] == ["ours", "theirs"]


def _built_repo(tmp_path: Path) -> tuple[Path, Path, dict]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(
        "def login():\n    return check()\n\ndef check():\n    return token()\n\n"
        "def token():\n    return 1\n", encoding="utf-8")
    assert _rebuild_code(repo)
    graph = repo / "graphify-out" / "graph.json"
    data = json.loads(graph.read_text(encoding="utf-8"))
    members = [n["id"] for n in data["nodes"] if n.get("source_file") == "app.py"][:3]
    assert len(members) == 3
    return repo, graph, {"id": "flow", "label": "flow", "nodes": members, "source_file": "app.py"}


@pytest.mark.parametrize("top_level", ["missing", None])
def test_rebuild_keeps_hyperedges_stored_only_in_nested_slot(tmp_path, top_level):
    """Graphs already merged by an older driver carry only graph.hyperedges."""
    repo, graph, he = _built_repo(tmp_path)
    data = json.loads(graph.read_text(encoding="utf-8"))
    data["graph"]["hyperedges"] = [he]
    data.pop("hyperedges", None)
    if top_level != "missing":
        data["hyperedges"] = top_level
    graph.write_text(json.dumps(data), encoding="utf-8")
    (repo / "extra.py").write_text("def extra():\n    return 2\n", encoding="utf-8")

    assert _rebuild_code(repo)

    after = json.loads(graph.read_text(encoding="utf-8"))
    assert [h["id"] for h in after["hyperedges"]] == ["flow"]
    assert [h["id"] for h in after["graph"]["hyperedges"]] == ["flow"]


def test_rebuild_does_not_resurrect_stale_nested_hyperedges(tmp_path):
    """An explicit top-level [] is canonical; a stale nested copy must not win."""
    repo, graph, he = _built_repo(tmp_path)
    data = json.loads(graph.read_text(encoding="utf-8"))
    data["graph"]["hyperedges"] = [he]
    data["hyperedges"] = []
    graph.write_text(json.dumps(data), encoding="utf-8")
    (repo / "extra.py").write_text("def extra():\n    return 2\n", encoding="utf-8")

    assert _rebuild_code(repo)

    assert json.loads(graph.read_text(encoding="utf-8"))["hyperedges"] == []
