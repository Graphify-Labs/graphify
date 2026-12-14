"""A name referenced from code never binds to a YAML key of the same name.

The YAML extractor emits a node per mapping key (`services`, `api`,
`command`, ...). The corpus-wide stub rewire treated those keys as type-like
definitions, so a Python `@app.command()` (Typer) decorator, whose
sourceless `command` stub should stay unresolved or bind to a real
`command` definition, was bound to the `command:` key of a
docker-compose.yaml in an unrelated folder as an EXTRACTED `references`
edge from every decorated function.
"""
from __future__ import annotations

from pathlib import Path

from graphify.extract import extract

_APP = """import typer

app = typer.Typer()


@app.command()
def add(text: str) -> None:
    print(text)
"""

_COMPOSE = """services:
  api:
    image: example/api
    command: uvicorn main:app
"""


def _run(tmp_path: Path, files: dict[str, str]) -> dict:
    paths = []
    for name, body in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
        paths.append(p)
    return extract(paths, root=tmp_path, cache_root=tmp_path / "graphify-out", parallel=False)


def _node(result: dict, label: str, source_file: str) -> str:
    return next(n["id"] for n in result["nodes"]
                if n["label"] == label and n.get("source_file") == source_file)


def _targets(result: dict, source_id: str, relation: str = "references") -> set[str]:
    return {e["target"] for e in result["edges"]
            if e["source"] == source_id and e["relation"] == relation}


def test_python_decorator_does_not_bind_to_a_yaml_key(tmp_path):
    r = _run(tmp_path, {"cli/app.py": _APP, "server/docker-compose.yaml": _COMPOSE})
    key = _node(r, "command", "server/docker-compose.yaml")
    add = _node(r, "add()", "cli/app.py")
    assert key not in _targets(r, add), "the decorator bound to a docker-compose key"
    assert not any(e["target"] == key and e["relation"] != "contains" for e in r["edges"]), r["edges"]


def test_typescript_type_reference_does_not_bind_to_a_yaml_key(tmp_path):
    r = _run(tmp_path, {
        "src/use.ts": "export function run(cfg: image): void {}\n",
        "deploy/app.yaml": _COMPOSE,
    })
    key = _node(r, "image", "deploy/app.yaml")
    assert not any(e["target"] == key and e["relation"] != "contains" for e in r["edges"]), r["edges"]


def test_a_real_definition_still_wins_once_the_yaml_key_is_ruled_out(tmp_path):
    """With the YAML key no longer a candidate, the code definition is unique."""
    r = _run(tmp_path, {
        "cli/app.py": _APP,
        "cli/commands.py": "def command(fn):\n    return fn\n",
        "server/docker-compose.yaml": _COMPOSE,
    })
    add = _node(r, "add()", "cli/app.py")
    assert _node(r, "command()", "cli/commands.py") in _targets(r, add)
    assert _node(r, "command", "server/docker-compose.yaml") not in _targets(r, add)


def test_python_class_reference_still_binds_across_files(tmp_path):
    """Guard: ordinary code-to-code binding is unchanged."""
    r = _run(tmp_path, {
        "models.py": "class Image:\n    pass\n",
        "use.py": "from models import Image\n\n\ndef load(x: Image) -> None:\n    pass\n",
        "deploy/app.yaml": "Image: base\n",
    })
    load = _node(r, "load()", "use.py")
    assert _node(r, "Image", "models.py") in _targets(r, load)
