"""GDScript (.gd) and Godot text resources (.tscn/.tres/project.godot)."""
from __future__ import annotations

import importlib.util as _ilu
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from graphify import terse
from graphify.detect import CODE_EXTENSIONS
from graphify.extract import _DISPATCH, extract, extract_gdscript, extract_godot_resource

# The GDScript grammar comes from tree-sitter-language-pack, an optional extra.
# Scenes and project.godot need no grammar and are always tested.
_needs_gdscript = pytest.mark.skipif(
    _ilu.find_spec("tree_sitter_language_pack") is None,
    reason="tree-sitter-language-pack not installed (optional [gdscript] extra)",
)

FIXTURE = Path(__file__).parent / "fixtures" / "godot"


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "game"
    shutil.copytree(FIXTURE, root)
    return root


def _godot_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.suffix in (".gd", ".tscn", ".tres", ".godot"))


def _extract(root: Path, paths: list[Path] | None = None, **kwargs) -> dict:
    return extract(paths or _godot_files(root), cache_root=root, root=root, parallel=False, **kwargs)


def _name(node: dict) -> str:
    return f"{Path(str(node['source_file'])).name}:{node['label']}"


def _pairs(result: dict, relation: str) -> set[tuple[str, str]]:
    names = {n["id"]: _name(n) for n in result["nodes"]}
    return {
        (names.get(e["source"], e["source"]), names.get(e["target"], e["target"]))
        for e in result["edges"]
        if e["relation"] == relation
    }


def test_godot_extensions_are_dispatched():
    for ext in (".gd", ".tscn", ".tres", ".godot"):
        assert ext in CODE_EXTENSIONS
    assert _DISPATCH[".gd"] is extract_gdscript
    for ext in (".tscn", ".tres", ".godot"):
        assert _DISPATCH[ext] is extract_godot_resource


def test_godot_edges_are_guarded_as_one_language_family():
    from graphify.build import build_from_json

    for ext in (".gd", ".tscn", ".tres", ".godot"):
        source = f"game/main{ext}"
        target = "lib/helper.py"
        result = build_from_json({
            "nodes": [
                {"id": "source", "label": source, "file_type": "code",
                 "source_file": source, "source_location": "L1", "_origin": "ast"},
                {"id": "target", "label": target, "file_type": "code",
                 "source_file": target, "source_location": "L1", "_origin": "ast"},
            ],
            "edges": [{
                "source": "source", "target": "target", "relation": "imports",
                "confidence": "EXTRACTED", "source_file": source, "weight": 1.0,
            }],
        }, directed=False)
        assert not result.has_edge("source", "target")


@_needs_gdscript
def test_gdscript_declarations_hang_off_the_class_name(tmp_path):
    root = _project(tmp_path)
    r = extract_gdscript(root / "actors" / "player.gd")
    assert "error" not in r
    labels = {n["label"]: n for n in r["nodes"]}
    for want in ("player.gd", "Player", ".clamp_speed()", "._ready()", "signal jumped",
                 "signal landed", "State", "MAX_JUMPS", "Movement", "Stats", ".speed_for()"):
        assert want in labels, want
    assert labels["Player"]["metadata"] == {"language": "gdscript", "kind": "class", "name": "Player"}
    contains = _pairs(r, "contains")
    methods = _pairs(r, "method")
    assert ("player.gd:player.gd", "player.gd:Player") in contains
    assert ("player.gd:Player", "player.gd:._ready()") in methods
    assert ("player.gd:Player", "player.gd:signal jumped") in contains
    assert ("player.gd:Stats", "player.gd:.speed_for()") in methods
    # a script without class_name: the file node owns its members
    enemy = extract_gdscript(root / "actors" / "enemy.gd")
    assert ("enemy.gd:enemy.gd", "enemy.gd:.patrol()") in _pairs(enemy, "method")


@_needs_gdscript
def test_gdscript_same_file_calls_signals_and_loads(tmp_path):
    root = _project(tmp_path)
    r = extract_gdscript(root / "actors" / "player.gd")
    calls = _pairs(r, "calls")
    assert ("player.gd:._ready()", "player.gd:.clamp_speed()") in calls   # bare and self.
    assert ("player.gd:.speed_for()", "player.gd:.base_speed()") in calls  # inner class
    uses = _pairs(r, "uses")
    assert ("player.gd:._ready()", "player.gd:signal jumped") in uses      # connect + emit
    assert ("player.gd:._ready()", "player.gd:signal landed") in uses      # emit_signal("landed")
    refs = _pairs(r, "references")
    assert ("player.gd:._ready()", "player.gd:._on_jumped()") in refs     # connect callback
    assert ("player.gd:._ready()", "player.gd:._on_landed()") in refs     # self._on_landed
    assert ("player.gd:._ready()", "player.gd:Stats") in refs             # Stats.new()
    loads = [e for e in r["edges"] if e["relation"] == "imports_from"]
    assert {Path(e["target_file"]).name for e in loads} == {"movement.gd", "bullet.tscn"}
    # what needs another file is left to the resolver, never to the shared
    # name-matching pass
    assert r["raw_calls"] and all(rc["is_member_call"] for rc in r["raw_calls"])


@_needs_gdscript
def test_gdscript_cross_file_references_resolve(tmp_path):
    root = _project(tmp_path)
    r = _extract(root)
    calls = _pairs(r, "calls")
    assert ("player.gd:._ready()", "game_state.gd:.add_score()") in calls        # autoload
    assert ("player.gd:._ready()", "movement.gd:.walk_vector()") in calls        # preload alias
    assert ("player.gd:._ready()", "actor.gd:.take_damage()") in calls           # inherited
    assert ("grunt.gd:._ready()", "actor.gd:.take_damage()") in calls            # grandparent
    assert ("grunt.gd:._ready()", "enemy.gd:.patrol()") in calls                 # super.patrol()
    assert ("grunt.gd:.patrol()", "enemy.gd:.patrol()") in calls                 # super()
    assert not any(src.startswith("grunt.gd") and dst == "grunt.gd:.patrol()"
                   for src, dst in calls)
    inherits = _pairs(r, "inherits")
    assert ("player.gd:Player", "actor.gd:Actor") in inherits                   # class_name
    assert ("enemy.gd:enemy.gd", "actor.gd:Actor") in inherits
    assert ("grunt.gd:grunt.gd", "enemy.gd:enemy.gd") in inherits               # res:// path
    uses = _pairs(r, "uses")
    assert ("player.gd:._ready()", "game_state.gd:signal paused") in uses      # autoload signal
    assert ("grunt.gd:._ready()", "actor.gd:signal died") in uses              # inherited signal
    refs = _pairs(r, "references")
    assert ("player.gd:Player", "weapon.gd:Weapon") in refs                     # var weapon: Weapon
    assert ("player.gd:._ready()", "weapon.gd:Weapon") in refs                  # Weapon.new()
    # engine calls, unknown receivers and unknown members bind to nothing
    targets = {dst for _src, dst in calls}
    assert not any(t.endswith((":.fire()", ":.unknown_method()", ":.add_child()", ":.print()"))
                   for t in targets)


@_needs_gdscript
def test_gdscript_bare_call_never_binds_an_unrelated_script(tmp_path):
    (tmp_path / "project.godot").write_text("config_version=5\n", encoding="utf-8")
    (tmp_path / "a.gd").write_text("extends Node\n\n\nfunc refresh() -> void:\n\tpass\n",
                                   encoding="utf-8")
    caller = tmp_path / "b.gd"
    caller.write_text("extends Node\n\n\nfunc _ready() -> void:\n\trefresh()\n", encoding="utf-8")
    r = _extract(tmp_path, [tmp_path / "a.gd", caller])
    # b.gd does not inherit a.gd, so GDScript cannot reach a.gd's refresh()
    assert not _pairs(r, "calls")


@_needs_gdscript
def test_gdscript_ambiguous_class_name_stays_unresolved(tmp_path):
    (tmp_path / "project.godot").write_text("config_version=5\n", encoding="utf-8")
    for folder in ("one", "two"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "unit.gd").write_text(
            "class_name Unit\nextends Node\n\n\nfunc move() -> void:\n\tpass\n", encoding="utf-8")
    caller = tmp_path / "army.gd"
    caller.write_text("extends Unit\n\n\nfunc _ready() -> void:\n\tmove()\n\tUnit.new()\n",
                      encoding="utf-8")
    r = _extract(tmp_path)
    assert not _pairs(r, "inherits")
    assert not _pairs(r, "calls")
    assert not _pairs(r, "references")


def test_godot_scene_links_scripts_scenes_and_signal_handlers(tmp_path):
    root = _project(tmp_path)
    r = extract_godot_resource(root / "scenes" / "main.tscn")
    assert "error" not in r
    loads = {(e["context"], Path(e["target_file"]).name) for e in r["edges"]
             if e["relation"] == "imports_from"}
    assert loads == {("Script", "player.gd"), ("PackedScene", "bullet.tscn")}   # no texture
    handlers = [rc for rc in r["raw_calls"] if rc["gd_kind"] == "scene_handler"]
    # the "." connection has no script on the root node, so it is dropped
    assert len(handlers) == 1
    assert handlers[0]["context"] == "signal pressed"
    assert Path(handlers[0]["resource"]).name == "player.gd"
    assert handlers[0]["name"] == "_on_jumped"


def test_godot_project_declares_autoloads_and_main_scene(tmp_path):
    root = _project(tmp_path)
    r = extract_godot_resource(root / "project.godot")
    autoloads = {n["label"]: n for n in r["nodes"] if n["metadata"]["kind"] == "autoload"}
    assert set(autoloads) == {"GameState", "Hud", "Probe"}
    linked = {e["source"]: Path(e["target_file"]).name for e in r["edges"]
              if e["relation"] == "imports_from"}
    # uid:// names no file this pass can see: the autoload stays, unlinked
    assert linked == {autoloads["GameState"]["id"]: "game_state.gd",
                      autoloads["Hud"]["id"]: "hud.tscn"}
    main = [e for e in r["edges"] if e.get("context") == "main_scene"]
    assert [Path(e["target_file"]).name for e in main] == ["main.tscn"]


def test_godot_scenes_and_resources_are_not_reported_as_symbolless(tmp_path, capsys):
    root = _project(tmp_path)
    # bullet.tscn and hud.tscn are a bare file node, main.tscn only adds edges
    _extract(root, [p for p in _godot_files(root) if p.suffix != ".gd"])
    assert "yielded no symbols" not in capsys.readouterr().err


@_needs_gdscript
def test_godot_scene_handler_lands_on_the_script_method(tmp_path):
    root = _project(tmp_path)
    r = _extract(root)
    assert ("main.tscn:main.tscn", "player.gd:._on_jumped()") in _pairs(r, "references")
    assert ("project.godot:GameState", "game_state.gd:game_state.gd") in _pairs(r, "imports_from")


def _as_watch_context(result: dict, changed: Path) -> tuple[list[dict], list[dict]]:
    """What `graphify watch` hands an incremental rebuild for the unchanged files:
    the same node fields, metadata keys and edge relations watch.py forwards."""
    changed_name = changed.name
    nodes = [
        {
            **{k: n.get(k) for k in ("id", "label", "source_file", "file_type", "type")},
            **({"_callable": True} if n.get("_callable") else {}),
            "metadata": {k: v for k, v in (n.get("metadata") or {}).items()
                         if k in ("language", "kind", "module", "name", "arity")},
        }
        for n in result["nodes"]
        if n.get("source_file") and Path(str(n["source_file"])).name != changed_name
    ]
    edges = [
        {k: e.get(k) for k in ("source", "target", "relation", "source_file")}
        for e in result["edges"]
        if e["relation"] in ("contains", "method", "inherits", "imports", "imports_from")
        and Path(str(e["source_file"])).name != changed_name
    ]
    return nodes, edges


@_needs_gdscript
def test_gdscript_incremental_rebuild_matches_full_build(tmp_path):
    root = _project(tmp_path)
    full = _extract(root)
    player = root / "actors" / "player.gd"
    player.write_text(player.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    context_nodes, context_edges = _as_watch_context(full, player)
    changed = _extract(root, [player], resolution_context_nodes=context_nodes,
                       resolution_context_edges=context_edges)

    def from_player(result: dict) -> set[tuple[str, str, str]]:
        return {(e["source"], e["target"], e["relation"]) for e in result["edges"]
                if Path(str(e["source_file"])).name == "player.gd"}

    assert from_player(changed) == from_player(full)
    assert ("player.gd:._ready()", "game_state.gd:.add_score()") in {
        (s, t) for s, t in _pairs(full, "calls")}


def test_gdscript_missing_grammar_reports_install_hint(tmp_path, monkeypatch, capsys):
    script = tmp_path / "lone.gd"
    script.write_text("extends Node\n", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "tree_sitter_language_pack", None)
    r = extract([script], cache_root=tmp_path)
    assert r["nodes"] == []
    assert 'pip install "graphifyy[gdscript]"' in capsys.readouterr().err


def _write_files(root, **files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@_needs_gdscript
def test_path_extends_with_scene_twin(tmp_path):
    _write_files(tmp_path, **{
        "project.godot": "", "player.gd": "func run():\n\tpass\n", "player.tscn": "[gd_scene]\n",
        "child.gd": 'extends "res://player.gd"\nfunc go():\n\trun()\n',
    })
    result = _extract(tmp_path)
    assert _pairs(result, "inherits") == {("child.gd:child.gd", "player.gd:player.gd")}
    assert _pairs(result, "calls") == {("child.gd:.go()", "player.gd:.run()")}


@_needs_gdscript
def test_inline_class_name_extends(tmp_path):
    _write_files(tmp_path, **{"a.gd": "class_name A\n", "b.gd": "class_name B extends A\n"})
    assert _pairs(_extract(tmp_path), "inherits") == {("b.gd:B", "a.gd:A")}


@_needs_gdscript
def test_constructor_body(tmp_path):
    _write_files(tmp_path, **{"a.gd": "func _init():\n\tstart()\nfunc start():\n\tpass\n"})
    assert _pairs(_extract(tmp_path), "calls") == {("a.gd:._init()", "a.gd:.start()")}


def _update(cwd, arg, root, *options):
    run = subprocess.run([sys.executable, "-m", "graphify", "update", str(arg), "--no-cluster", *options],
                         cwd=cwd, check=True, capture_output=True, text=True)
    graph = json.loads((root / "graphify-out/graph.json").read_text(encoding="utf-8"))
    return {**graph, "edges": graph["links"]}, run.stdout


@_needs_gdscript
@pytest.mark.parametrize("invocation", ["absolute", "dot", "relative", "nested"])
def test_update_scene_only_preserves_handler(tmp_path, invocation):
    root = tmp_path / "repo" if invocation == "nested" else tmp_path / "game"
    project = root / "client" if invocation == "nested" else root
    shutil.copytree(FIXTURE, project)
    scene = project / "scenes/main.tscn"
    cwd, arg = {
        "absolute": (tmp_path, root), "dot": (root, "."),
        "relative": (tmp_path, "game"), "nested": (tmp_path, "repo"),
    }[invocation]

    handler = ("main.tscn:main.tscn", "player.gd:._on_jumped()")
    first, _ = _update(cwd, arg, root)
    assert handler in _pairs(first, "references")
    with scene.open("a", encoding="utf-8") as stream:
        stream.write("\n; scene-only edit\n")
    incremental, log = _update(cwd, arg, root)
    assert "re-extracting 1 of" in log
    fresh, _ = _update(cwd, arg, root, "--force")
    assert handler in _pairs(fresh, "references")
    assert _pairs(incremental, "references") == _pairs(fresh, "references")


@_needs_gdscript
@pytest.mark.parametrize(("name", "relation"), [
    ("path.gd", "inherits"), ("named.gd", "calls"), ("project.godot", "imports_from"),
])
def test_update_relative_nested_project_resolves_unchanged_dependencies(tmp_path, name, relation):
    root = tmp_path / "repo"
    project = root / "client"
    _write_files(project, **{
        "project.godot": '[autoload]\nState="*uid://abc"\n',
        "base.gd": "class_name Base\nfunc callback():\n\tpass\n",
        "path.gd": 'extends "res://base.gd"\n',
        "named.gd": "extends Base\nfunc go():\n\tState.work()\n",
        "state.gd": "func work():\n\tpass\n",
        "state.gd.uid": "uid://abc\n",
    })
    initial, _ = _update(tmp_path, "repo", root)
    assert _pairs(initial, "inherits") == {("path.gd:path.gd", "base.gd:base.gd"),
                                            ("named.gd:named.gd", "base.gd:Base")}
    assert _pairs(initial, "calls") == {("named.gd:.go()", "state.gd:.work()")}
    assert _pairs(initial, "imports_from") == {("project.godot:State", "state.gd:state.gd")}
    with (project / name).open("a", encoding="utf-8") as stream:
        stream.write("\n; edit\n" if name == "project.godot" else "\n# edit\n")
    changed, log = _update(tmp_path, "repo", root)
    assert "re-extracting 1 of" in log
    assert _pairs(changed, relation) == _pairs(initial, relation)
    assert _pairs(changed, "inherits") == _pairs(initial, "inherits")


@_needs_gdscript
def test_symlinked_root_mixes_warm_cache_and_fresh_sources(tmp_path, capsys):
    project = tmp_path / "real"
    alias = tmp_path / "alias"
    _write_files(project, **{
        "project.godot": "",
        "base.gd": "func work():\n\tpass\n",
        "child.gd": 'extends "res://twin.gd"\nfunc start():\n\twork()\n',
    })
    (project / "twin.gd").symlink_to("base.gd")
    alias.symlink_to(project, target_is_directory=True)
    cold = _extract(project)
    assert _pairs(cold, "inherits") == {("child.gd:child.gd", "twin.gd:twin.gd")}
    with (alias / "child.gd").open("a", encoding="utf-8") as stream:
        stream.write("\n# edit\n")
    warm = _extract(alias)
    assert "3/4 files served from cache" in capsys.readouterr().out
    assert _pairs(warm, "inherits") == _pairs(cold, "inherits")
    assert _pairs(warm, "calls") == _pairs(cold, "calls")


def _handler_scene(script, method):
    return (f'[gd_scene]\n[ext_resource type="Script" path="res://{script}" id="1"]\n'
            '[node name="Root" type="Node"]\nscript = ExtResource("1")\n'
            f'[connection signal="pressed" from="Button" to="." method="{method}"]\n')


@_needs_gdscript
def test_scene_handler_uses_exact_method_spelling(tmp_path):
    _write_files(tmp_path, **{
        "project.godot": "", "a.tscn": _handler_scene("a.gd", "_foo"),
        "a.gd": "func foo():\n\tpass\nfunc _foo():\n\tpass\n",
    })
    result = _extract(tmp_path)
    assert _pairs(result, "method") == {("a.gd:a.gd", "a.gd:.foo()"), ("a.gd:a.gd", "a.gd:._foo()")}
    assert _pairs(result, "references") == {("a.tscn:a.tscn", "a.gd:._foo()")}


@_needs_gdscript
def test_scene_handler_can_be_inherited(tmp_path):
    _write_files(tmp_path, **{
        "project.godot": "", "scene.tscn": _handler_scene("child.gd", "callback"),
        "base.gd": "func callback():\n\tpass\n", "child.gd": 'extends "res://base.gd"\n',
    })
    assert _pairs(_extract(tmp_path), "references") == {("scene.tscn:scene.tscn", "base.gd:.callback()")}


@_needs_gdscript
def test_inner_extends_prefers_lexical_class(tmp_path):
    _write_files(tmp_path, **{
        "global.gd": "class_name A\n",
        "local.gd": "class B extends A:\n\tpass\nclass A:\n\tpass\n",
    })
    assert _pairs(_extract(tmp_path), "inherits") == {("local.gd:B", "local.gd:A")}


@_needs_gdscript
def test_inner_preload_aliases_are_not_shared(tmp_path):
    _write_files(tmp_path, **{
        "left.gd": "static func work():\n\tpass\n", "right.gd": "static func work():\n\tpass\n",
        "a.gd": ('class Left:\n\tconst T = preload("left.gd")\n\tfunc left():\n\t\tT.work()\n'
                 'class Right:\n\tconst T = preload("right.gd")\n\tfunc right():\n\t\tT.work()\n'
                 'func outside():\n\tT.work()\n'),
    })
    assert _pairs(_extract(tmp_path), "calls") == {
        ("a.gd:.left()", "left.gd:.work()"), ("a.gd:.right()", "right.gd:.work()"),
    }


@_needs_gdscript
def test_names_are_project_local_with_relative_context(tmp_path):
    _write_files(tmp_path, **{
        "one/project.godot": '[autoload]\nState="*res://state1.gd"\n',
        "one/state1.gd": "func work():\n\tpass\n",
        "one/a1.gd": "class_name A\n", "one/caller.gd": "extends A\nfunc go():\n\tState.work()\n",
        "two/project.godot": '[autoload]\nState="*res://state2.gd"\nOther="*res://state2.gd"\n',
        "two/state2.gd": "func work():\n\tpass\n",
        "two/a2.gd": "class_name A\n", "two/b.gd": "class_name B\n",
        "one/foreign.gd": "extends B\nfunc go():\n\tOther.work()\n",
    })
    full = _extract(tmp_path)
    assert _pairs(full, "inherits") == {("caller.gd:caller.gd", "a1.gd:A")}
    assert _pairs(full, "calls") == {("caller.gd:.go()", "state1.gd:.work()")}
    caller = tmp_path / "one/caller.gd"
    nodes, edges = _as_watch_context(full, caller)
    changed = _extract(tmp_path, [caller], resolution_context_nodes=nodes, resolution_context_edges=edges)
    combined = {**changed, "nodes": changed["nodes"] + nodes}
    assert _pairs(combined, "inherits") == _pairs(full, "inherits")
    assert _pairs(combined, "calls") == _pairs(full, "calls")


@_needs_gdscript
@pytest.mark.parametrize("connection", ["$Button.pressed.connect(_on_hit)", "x.connect(_on_hit.bind(1))"])
def test_connect_callback_forms(tmp_path, connection):
    _write_files(tmp_path, **{"a.gd": f"func go():\n\t{connection}\nfunc _on_hit(x = 0):\n\tpass\n"})
    assert _pairs(_extract(tmp_path), "references") == {("a.gd:.go()", "a.gd:._on_hit()")}


@_needs_gdscript
@pytest.mark.parametrize("modifier", ["export", "onready"])
def test_legacy_variable_declarations(tmp_path, modifier):
    _write_files(tmp_path, **{
        "item.gd": "class_name Item\n",
        "a.gd": f"{modifier} var item: Item = prepare()\nfunc prepare():\n\tpass\n",
    })
    result = _extract(tmp_path)
    assert _pairs(result, "references") == {("a.gd:a.gd", "item.gd:Item")}
    assert _pairs(result, "calls") == {("a.gd:a.gd", "a.gd:.prepare()")}


@_needs_gdscript
def test_autoload_signal_like_method_names(tmp_path):
    _write_files(tmp_path, **{
        "project.godot": '[autoload]\nState="*res://state.gd"\n',
        "state.gd": "func connect():\n\tpass\nfunc disconnect():\n\tpass\nfunc emit():\n\tpass\n",
        "a.gd": "func go():\n\tState.connect()\n\tState.disconnect()\n\tState.emit()\n",
    })
    assert _pairs(_extract(tmp_path), "calls") == {
        ("a.gd:.go()", f"state.gd:.{name}()") for name in ("connect", "disconnect", "emit")
    }


@_needs_gdscript
def test_two_aliases_for_one_preload_target(tmp_path):
    _write_files(tmp_path, **{
        "target.gd": "static func first():\n\tpass\nstatic func second():\n\tpass\n",
        "a.gd": ('const A = preload("target.gd")\nconst B = preload("target.gd")\n'
                 'func go():\n\tA.first()\n\tB.second()\n'),
    })
    assert _pairs(_extract(tmp_path), "calls") == {
        ("a.gd:.go()", f"target.gd:.{name}()") for name in ("first", "second")
    }


@_needs_gdscript
def test_uid_autoloads_are_project_local_and_not_cached(tmp_path):
    _write_files(tmp_path, **{
        "one/project.godot": '[autoload]\nState="*uid://abc"\nScene="*uid://def"\n',
        "one/state.gd": "func work():\n\tpass\n", "one/state.gd.uid": "uid://abc\n",
        "one/hud.tscn": '[gd_scene format=3 uid="uid://def"]\n',
        "one/a.gd": "func go():\n\tState.work()\n",
        "two/project.godot": "", "two/foreign.gd": "func work():\n\tpass\n",
        "two/foreign.gd.uid": "uid://abc\n",
    })
    first = _extract(tmp_path)
    assert _pairs(first, "imports_from") == {
        ("project.godot:State", "state.gd:state.gd"), ("project.godot:Scene", "hud.tscn:hud.tscn"),
    }
    assert _pairs(first, "calls") == {("a.gd:.go()", "state.gd:.work()")}
    _write_files(tmp_path, **{"one/state.gd.uid": "uid://ghi\n"})
    assert _pairs(_extract(tmp_path), "imports_from") == {("project.godot:Scene", "hud.tscn:hud.tscn")}


@_needs_gdscript
def test_gdscript_resolver_does_not_mutate_alias_edges(tmp_path):
    from copy import deepcopy

    from graphify.extractors.gdscript import resolve_gdscript_references

    _write_files(tmp_path, **{
        "target.gd": "static func work():\n\tpass\n",
        "a.gd": 'const T = preload("target.gd")\nfunc go():\n\tT.work()\n',
    })
    fragments = [extract_gdscript(path) for path in _godot_files(tmp_path)]
    nodes = [n for fragment in fragments for n in fragment["nodes"]]
    edges = [e for fragment in fragments for e in fragment["edges"]]
    before = deepcopy(edges)
    resolve_gdscript_references(fragments, nodes, edges)
    assert edges[:len(before)] == before
    result = _extract(tmp_path)
    assert _pairs(result, "calls") == {("a.gd:.go()", "target.gd:.work()")}
    assert not any("_gd_alias" in e for e in result["edges"])


@_needs_gdscript
@pytest.mark.parametrize(("extends", "parent"), [
    ("Base", "a.gd:Base"), ("Global", "base.gd:Global"), ('"res://path.gd"', "path.gd:path.gd"),
])
def test_inner_class_calls_inherited_methods(tmp_path, extends, parent):
    methods = "func hit():\n\tpass\nfunc jab():\n\tpass\nfunc kick():\n\tpass\n"
    local = "class Base:\n" + "".join(f"\t{line}\n" for line in methods.splitlines())
    _write_files(tmp_path, **{
        "project.godot": "", "base.gd": "class_name Global\n" + methods, "path.gd": methods,
        "a.gd": (local if extends == "Base" else "") + (
            f"class Child extends {extends}:\n"
            "\tvar value = hit()\n"
            "\tfunc run():\n\t\thit()\n"
            "\tfunc me():\n\t\tself.jab()\n"
            "\tfunc later():\n\t\tvar f = func(): kick()\n"
            "\tfunc up():\n\t\tsuper.jab()\n"
            "\tfunc kick():\n\t\tsuper()\n"
        ),
    })
    result = _extract(tmp_path)
    assert ("a.gd:Child", parent) in _pairs(result, "inherits")
    target = parent.split(":")[0]
    # `later` calls Child's own kick(), which shadows the parent's
    assert _pairs(result, "calls") == {
        ("a.gd:Child", f"{target}:.hit()"), ("a.gd:.run()", f"{target}:.hit()"),
        ("a.gd:.me()", f"{target}:.jab()"), ("a.gd:.later()", "a.gd:.kick()"),
        ("a.gd:.up()", f"{target}:.jab()"), ("a.gd:.kick()", f"{target}:.kick()"),
    }


@_needs_gdscript
def test_inner_class_uses_inherited_signals_and_global_names(tmp_path):
    _write_files(tmp_path, **{
        "project.godot": '[autoload]\nState="*res://state.gd"\n',
        "state.gd": "signal paused\nfunc work():\n\tpass\n",
        "base.gd": "class_name Base\nsignal died\nsignal hurt\nsignal left\nsignal won\n",
        "a.gd": ("class Child extends Base:\n"
                 "\tvar other: Base\n"
                 "\tfunc bare():\n\t\tdied.emit()\n"
                 "\tfunc me():\n\t\tself.hurt.emit()\n"
                 "\tfunc legacy():\n\t\temit_signal(\"left\")\n"
                 "\tfunc hook():\n\t\twon.connect(bare)\n"
                 "\tfunc auto():\n\t\tState.work()\n\t\tState.paused.connect(bare)\n"),
    })
    result = _extract(tmp_path)
    assert _pairs(result, "uses") == {
        ("a.gd:.bare()", "base.gd:signal died"), ("a.gd:.me()", "base.gd:signal hurt"),
        ("a.gd:.legacy()", "base.gd:signal left"), ("a.gd:.hook()", "base.gd:signal won"),
        ("a.gd:.auto()", "state.gd:signal paused"),
    }
    assert _pairs(result, "calls") == {("a.gd:.auto()", "state.gd:.work()")}
    assert ("a.gd:Child", "base.gd:Base") in _pairs(result, "references")


@_needs_gdscript
@pytest.mark.parametrize("extends", ["", " extends Other"])
def test_inner_class_never_reaches_the_outer_script(tmp_path, extends):
    _write_files(tmp_path, **{
        "project.godot": "",
        "base.gd": "class_name Base\nsignal died\nfunc inherited():\n\tpass\n",
        "other.gd": "class_name Other\n",
        "a.gd": ("extends Base\nsignal own\nfunc hit():\n\tpass\n"
                 f"class Child{extends}:\n"
                 "\tvar value = hit()\n"
                 "\tfunc run():\n\t\thit()\n\t\tself.hit()\n\t\tsuper.hit()\n\t\tinherited()\n"
                 "\t\tsuper.inherited()\n\t\town.emit()\n\t\tdied.emit()\n\t\temit_signal(\"died\")\n"),
    })
    result = _extract(tmp_path)
    assert not _pairs(result, "calls")
    assert not _pairs(result, "uses")


@_needs_gdscript
@pytest.mark.parametrize(("header", "parent"), [
    ("extends Global\n", "base.gd"), ('extends "res://path.gd"\n', "path.gd"),
    ("class Child extends Global:\n", "base.gd"),
])
def test_connect_callback_can_be_inherited(tmp_path, header, parent):
    methods = "".join(f"func on_{n}(x = 0):\n\tpass\n" for n in "abcde")
    body = ("func go(s):\n\ts.connect(on_a)\n\ts.connect(on_b.bind(1))\n\ts.connect(self.on_c)\n"
            "\ts.connect(self.on_d.bind(1))\n\t$Button.pressed.connect(on_e)\n")
    if header.startswith("class"):
        body = "".join(f"\t{line}\n" for line in body.splitlines())
    _write_files(tmp_path, **{
        "project.godot": "", "base.gd": "class_name Global\n" + methods, "path.gd": methods,
        "a.gd": header + body,
    })
    result = _extract(tmp_path)
    assert {e["context"] for e in result["edges"] if e["relation"] == "references"} == {"connect"}
    assert _pairs(result, "references") == {
        ("a.gd:.go()", f"{parent}:.on_{n}()") for n in "abcde"
    }


@_needs_gdscript
@pytest.mark.parametrize("body", [
    "func go(s, hit):\n\ts.connect(hit)\n",
    "func go(s, hit: Callable = Callable()):\n\ts.connect(hit.bind(1))\n",
    "func _init(hit):\n\tx.pressed.connect(hit)\n",
    "func go(s):\n\tvar hit = make()\n\ts.connect(hit)\n",
    "func go(s):\n\tconst hit = null\n\ts.connect(hit)\n",
    "func go(s, all):\n\tfor hit in all:\n\t\ts.connect(hit)\n",
    "func go(s, v):\n\tmatch v:\n\t\t[var hit]:\n\t\t\ts.connect(hit)\n",
    "func go(s):\n\tvar f = func(hit): s.connect(hit)\n",
    "var f = func(s, hit): s.connect(hit)\n",
    "var hit: Callable\nfunc go(s):\n\ts.connect(hit)\n\ts.connect(self.hit)\n",
])
def test_connect_bound_name_is_not_an_inherited_method(tmp_path, body):
    _write_files(tmp_path, **{
        "base.gd": "class_name Base\nfunc hit():\n\tpass\n", "a.gd": "extends Base\n" + body,
    })
    assert not _pairs(_extract(tmp_path), "references")


@_needs_gdscript
def test_connect_parameter_shadows_own_method_but_not_self(tmp_path):
    _write_files(tmp_path, **{
        "a.gd": ("func hit():\n\tpass\nfunc go(s, hit):\n\ts.connect(hit)\n"
                 "func again(s, hit):\n\ts.connect(self.hit)\n"),
    })
    assert _pairs(_extract(tmp_path), "references") == {("a.gd:.again()", "a.gd:.hit()")}


@_needs_gdscript
def test_inner_class_connect_never_reaches_the_outer_script(tmp_path):
    _write_files(tmp_path, **{
        "base.gd": "class_name Base\nfunc inherited():\n\tpass\n",
        "a.gd": ("extends Base\nfunc hit():\n\tpass\n"
                 "class Child:\n\tfunc go(s):\n\t\ts.connect(hit)\n\t\ts.connect(self.hit)\n"
                 "\t\ts.connect(inherited.bind(1))\n"),
    })
    assert not _pairs(_extract(tmp_path), "references")


@_needs_gdscript
def test_script_without_class_name_is_not_its_inner_class(tmp_path):
    _write_files(tmp_path, **{
        "project.godot": "",
        "outer.gd": "func hit():\n\tpass\nclass Inner:\n\tfunc other():\n\t\tpass\n",
        "child.gd": 'extends "res://outer.gd"\nfunc go():\n\thit()\n\tother()\n',
    })
    assert _pairs(_extract(tmp_path), "calls") == {("child.gd:.go()", "outer.gd:.hit()")}


@_needs_gdscript
@pytest.mark.parametrize("go", [
    "func go(s, # c\n\t\thit):\n\ts.connect(hit)\n\ts.connect(other)\n",
    "func go(s, \\\n\t\thit):\n\ts.connect(hit)\n\ts.connect(other)\n",
    "func go(s):\n\tvar f = func(a, # c\n\t\thit): s.connect(hit)\n\ts.connect(other)\n",
    "func go(s):\n\tvar f = func(a, \\\n\t\thit): s.connect(hit)\n\ts.connect(other)\n",
    "func go(s, ...\\\n\t\thit):\n\ts.connect(hit)\n\ts.connect(other)\n",
    "func go(s, v):\n\tmatch v:\n\t\tvar \\\nhit:\n\t\t\ts.connect(hit)\n\ts.connect(other)\n",
])
def test_comments_and_continuations_around_bound_names(tmp_path, go):
    _write_files(tmp_path, **{
        "base.gd": "class_name Base\nfunc hit():\n\tpass\nfunc other():\n\tpass\n",
        "a.gd": "extends Base\n" + go + "func after():\n\tpass\n",
    })
    result = _extract(tmp_path)
    assert {("a.gd:a.gd", "a.gd:.go()"), ("a.gd:a.gd", "a.gd:.after()")} <= _pairs(result, "method")
    assert _pairs(result, "references") == {("a.gd:.go()", "base.gd:.other()")}


@_needs_gdscript
@pytest.mark.parametrize("header", ["extends Base\n", "class C extends Base:\n"])
@pytest.mark.parametrize("own", ["", "signal died\n"])
@pytest.mark.parametrize("shadow", [
    "func shadowed(died):\n\tdied.emit()\n",
    "func shadowed(died):\n\tdied.connect(shadowed)\n",
    "func shadowed():\n\tvar died = make()\n\tdied.emit()\n",
    "func shadowed():\n\tvar died = make()\n\tdied.connect(shadowed)\n",
])
def test_bound_name_is_not_a_signal(tmp_path, header, own, shadow):
    body = own + shadow + ("func bare():\n\tdied.emit()\n"
                           "func via_self(died):\n\tself.died.emit()\n"
                           "var value = died.emit()\n")
    if header.startswith("class"):
        body = "".join(f"\t{line}\n" for line in body.splitlines())
    _write_files(tmp_path, **{"base.gd": "class_name Base\nsignal died\n", "a.gd": header + body})
    target = "a.gd:signal died" if own else "base.gd:signal died"
    holder = "a.gd:C" if header.startswith("class") else "a.gd:a.gd"
    assert _pairs(_extract(tmp_path), "uses") == {
        ("a.gd:.bare()", target), ("a.gd:.via_self()", target), (holder, target),
    }


def _scoping_project(tmp_path, body):
    """``a.gd`` with an own method/signal and an inherited one of each."""
    _write_files(tmp_path, **{
        "base.gd": "class_name Base\nsignal died\nfunc jab():\n\tpass\n",
        "a.gd": "extends Base\nsignal hurt\nfunc hit():\n\tpass\n" + body,
    })
    return _extract(tmp_path)


@_needs_gdscript
@pytest.mark.parametrize("binder", [
    "\tvar f = func(hit, jab): print(hit, jab)\n",
    "\ts.connect(func(hit, jab): print(hit, jab))\n",
    "\tvar f = func():\n\t\tvar hit = 1\n\t\tvar jab = 2\n",
])
def test_lambda_names_do_not_shadow_the_enclosing_method(tmp_path, binder):
    body = "func go(s, t):\n\ts.connect(hit)\n" + binder + "\tt.connect(jab)\n\tt.connect(hit.bind(1))\n"
    assert _pairs(_scoping_project(tmp_path, body), "references") == {
        ("a.gd:.go()", "a.gd:.hit()"), ("a.gd:.go()", "base.gd:.jab()"),
    }


@_needs_gdscript
@pytest.mark.parametrize("binder", [
    "\tvar f = func(died, hurt): print(died, hurt)\n",
    "\tvar f = func():\n\t\tvar died = 1\n\t\tvar hurt = 2\n",
])
def test_lambda_names_do_not_shadow_signals_outside_it(tmp_path, binder):
    body = "func go():\n" + binder + "\tdied.emit()\n\thurt.emit()\n"
    assert _pairs(_scoping_project(tmp_path, body), "uses") == {
        ("a.gd:.go()", "a.gd:signal hurt"), ("a.gd:.go()", "base.gd:signal died"),
    }


@_needs_gdscript
@pytest.mark.parametrize("body", [
    "func go(s):\n\tvar f = func(hit, jab, died, hurt):\n"
    "\t\ts.connect(hit)\n\t\ts.connect(jab)\n\t\tdied.emit()\n\t\thurt.emit()\n",
    "func go(s):\n\tvar f = func(hit, jab, died, hurt):\n\t\tvar g = func():\n"
    "\t\t\ts.connect(hit)\n\t\t\ts.connect(jab)\n\t\t\tdied.emit()\n\t\t\thurt.emit()\n",
    "func go(s, hit, jab, died, hurt):\n\tvar f = func():\n"
    "\t\ts.connect(hit)\n\t\ts.connect(jab)\n\t\tdied.emit()\n\t\thurt.emit()\n",
])
def test_bound_names_shadow_inside_lambdas(tmp_path, body):
    result = _scoping_project(tmp_path, body)
    assert not _pairs(result, "references")
    assert not _pairs(result, "uses")


@_needs_gdscript
def test_initialiser_lambda_parameters_stay_in_their_lambda(tmp_path):
    body = "var f = func(s, hit): s.connect(hit)\nvar g = func(s): s.connect(hit)\n"
    assert _pairs(_scoping_project(tmp_path, body), "references") == {("a.gd:a.gd", "a.gd:.hit()")}


@_needs_gdscript
@pytest.mark.parametrize("body", [
    "func go(s, x):\n\tif x:\n\t\tvar hit = 1\n\ts.connect(hit)\n",
    "func go(s):\n\ts.connect(hit)\n\tvar hit = 1\n",
    "func go(s, all):\n\tfor hit in all:\n\t\tpass\n\ts.connect(hit)\n",
    "func go(s, v):\n\tmatch v:\n\t\t[var hit]:\n\t\t\tpass\n\t\t_:\n\t\t\ts.connect(hit)\n",
])
def test_locals_end_with_their_block(tmp_path, body):
    assert _pairs(_scoping_project(tmp_path, body), "references") == {("a.gd:.go()", "a.gd:.hit()")}


@_needs_gdscript
@pytest.mark.parametrize("body", [
    "func go(s, x):\n\tvar hit = 1\n\tif x:\n\t\ts.connect(hit)\n",
    "func go(s, all):\n\tfor hit in all:\n\t\tif s:\n\t\t\ts.connect(hit)\n",
    "func go(s, v):\n\tmatch v:\n\t\t{\"k\": var hit} when hit:\n\t\t\ts.connect(hit)\n",
    "func go(s, ...hit: Array):\n\ts.connect(hit)\n",
])
def test_locals_reach_nested_blocks(tmp_path, body):
    assert not _pairs(_scoping_project(tmp_path, body), "references")


@_needs_gdscript
def test_parameter_default_is_not_a_bound_name(tmp_path):
    body = "func go(s, a = hit, b: Callable = jab):\n\ts.connect(hit)\n\ts.connect(jab)\n"
    assert _pairs(_scoping_project(tmp_path, body), "references") == {
        ("a.gd:.go()", "a.gd:.hit()"), ("a.gd:.go()", "base.gd:.jab()"),
    }


@_needs_gdscript
@pytest.mark.parametrize("body", [
    "func go(s):\n\tif s:\n\t\tvar jab = make()\n# note\n\t\ts.connect(jab)\n",
    "func go(s):\n\tif s:\n\t\tvar died = make()\n# note\n\t\tdied.emit()\n",
    "func go(s):\r\n\tif s:\r\n\t\tvar jab = make()\r\n# note\r\n\t\ts.connect(jab)\r\n",
    "func go(s):\n\tfor x in s:\n\t\tvar jab = make()\n\t# note\n\t\ts.connect(jab)\n",
    "func go(s):\n\tvar f = func():\n\t\tvar died = make()\n# note\n\t\tdied.emit()\n",
    "func go(s):\n\tif s:\n\t\tvar jab = make()\n#region x\n\t\ts.connect(jab)\n#endregion\n",
])
def test_outdented_comment_does_not_end_a_block(tmp_path, body):
    result = _scoping_project(tmp_path, body)
    assert not _pairs(result, "references")
    assert not _pairs(result, "uses")


@_needs_gdscript
@pytest.mark.parametrize("comment", ["#region x", "#endregion"])
def test_statements_after_an_outdented_region_stay_in_the_method(tmp_path, comment):
    result = _scoping_project(tmp_path, f"func go(s):\n\tpass\n{comment}\n\ts.connect(jab)\n")
    assert _pairs(result, "references") == {("a.gd:.go()", "base.gd:.jab()")}
    assert [e["source_location"] for e in result["edges"] if e["relation"] == "references"] == ["L8"]


@_needs_gdscript
@pytest.mark.parametrize("prefix", [
    'var t = """\n# x """\n', "var t = '''\n# x '''\n", 'var t = "\n# x"\n', "var t = '\n\t# x'\n",
    'var t = "a \\" b\n# x"\n', '# don\'t\nvar t = 1  # "\n', "var t = 1 + \\\n# c\n\t2\n",
])
def test_comment_blanking_leaves_strings_and_code_alone(tmp_path, prefix):
    result = _scoping_project(tmp_path, prefix + "func go(s):\n\ts.connect(jab)\n\t\t# end")
    assert ("a.gd:a.gd", "a.gd:.go()") in _pairs(result, "method")
    assert _pairs(result, "references") == {("a.gd:.go()", "base.gd:.jab()")}


@_needs_gdscript
def test_for_variable_is_not_bound_in_its_iterable(tmp_path):
    body = "func go(s):\n\tfor jab in s.connect(jab):\n\t\ts.connect(jab)\n"
    assert _pairs(_scoping_project(tmp_path, body), "references") == {("a.gd:.go()", "base.gd:.jab()")}


def test_comment_blanking_takes_unclosed_quotes_to_the_end():
    from graphify.extractors.gdscript import _blank_comment_lines

    source = b'\\"' * 50_000
    assert _blank_comment_lines(source) == source


@_needs_gdscript
def test_quote_in_a_trailing_comment_does_not_open_a_string(tmp_path):
    body = ("func go(s):\n\tif s:\n\t\tvar jab = 1  # \"\n# note\n"
            "\t\tvar b = \"x\"\n\t\ts.connect(jab)\n")
    assert not _pairs(_scoping_project(tmp_path, body), "references")


def _cased_project(root, case):
    gd, tscn, tres = (case(s) for s in (".gd", ".tscn", ".tres"))
    _write_files(root, **{
        "project.godot": '[autoload]\nState="*uid://abc"\nHud="*uid://def"\n',
        f"base{gd}": "func work():\n\tpass\nfunc _on_pressed():\n\tpass\n",
        f"child{gd}": (f'extends "res://base{gd}"\nconst Util = preload("res://util{gd}")\n'
                       "func go():\n\twork()\n\tUtil.assist()\n\tState.save()\n"),
        f"util{gd}": "func assist():\n\tpass\n",
        f"state{gd}": "func save():\n\tpass\n",
        f"state{gd}.uid": "uid://abc\n",
        f"hud{tscn}": '[gd_scene format=3 uid="uid://def"]\n',
        f"stats{tres}": "[gd_resource]\n",
        f"main{tscn}": (
            "[gd_scene]\n"
            f'[ext_resource type="Script" path="res://child{gd}" id="1"]\n'
            f'[ext_resource type="Resource" path="res://stats{tres}" id="2"]\n'
            '[node name="Main" type="Node"]\nscript = ExtResource("1")\n'
            '[connection signal="pressed" from="." to="." method="_on_pressed"]\n'
        ),
    })
    return sorted(p for p in root.iterdir() if p.suffix.lower() in (".gd", ".tscn", ".tres", ".godot"))


@_needs_gdscript
@pytest.mark.parametrize("project_file", [True, False])
def test_uppercase_extensions_link_like_lowercase_ones(tmp_path, project_file):
    def edges(folder, case):
        root = tmp_path / folder
        paths = _cased_project(root, case)
        if not project_file:  # no lowercase suffix left to wake the resolver
            paths = [p for p in paths if p.name != "project.godot"]
        # one cache root for both projects: switching it mid-process warns
        result = extract(paths, cache_root=tmp_path, root=root, parallel=False)
        return {relation: {(a.lower(), b.lower()) for a, b in _pairs(result, relation)}
                for relation in ("inherits", "calls", "references", "imports_from")}

    lower = edges("lower", str.lower)
    assert ("child.gd:.go()", "base.gd:.work()") in lower["calls"]
    assert ("main.tscn:main.tscn", "base.gd:._on_pressed()") in lower["references"]
    assert edges("upper", str.upper) == lower


@_needs_gdscript
def test_update_uppercase_scene_only_preserves_handler(tmp_path):
    root = tmp_path / "game"
    _cased_project(root, str.upper)
    handler = ("main.TSCN:main.TSCN", "base.GD:._on_pressed()")
    first, _ = _update(tmp_path, root, root)
    assert handler in _pairs(first, "references")
    with (root / "main.TSCN").open("a", encoding="utf-8") as stream:
        stream.write("\n; edit\n")
    changed, log = _update(tmp_path, root, root)
    assert "re-extracting 1 of" in log
    assert handler in _pairs(changed, "references")


def test_gdscript_resolver_wakes_for_either_case():
    from graphify.resolver_registry import registered_resolvers

    suffixes = next(r.suffixes for r in registered_resolvers() if r.name == "gdscript_references")
    assert {".gd", ".GD", ".tscn", ".TSCN", ".tres", ".TRES", ".godot", ".GODOT"} == suffixes


@pytest.mark.parametrize(("target", "caller"), [("base.gd", "other.GD"), ("base.GD", "other.gd")])
def test_callers_cross_check_reads_both_extension_cases(tmp_path, target, caller):
    if shutil.which("rg") is None:
        pytest.skip("ripgrep not installed")
    _write_files(tmp_path, **{target: "func work():\n\tpass\n", caller: "func go():\n\twork()\n",
                              "notes.md": "work()\n"})
    node = {"id": "work", "label": ".work()", "source_file": target, "source_location": "L1"}
    graph = terse.TerseGraph({"nodes": [node], "links": []}, tmp_path)
    out = io.StringIO()
    assert terse.cmd_callers(graph, "work", 1, out, io.StringIO()) == terse.EXIT_OK
    assert f"{caller}:2" in out.getvalue()
    assert "notes.md" not in out.getvalue()
