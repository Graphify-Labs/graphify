"""A Go import resolves only against Go declarations."""

from pathlib import Path

from graphify.extract import extract


def test_imported_type_ignores_same_named_non_go_key(tmp_path: Path) -> None:
    """A ``.mockery.yaml`` key beside a Go type must not make the type ambiguous."""
    (tmp_path / "go.mod").write_text("module example.com/repro\n\ngo 1.22\n")
    pod = tmp_path / "pod"
    pod.mkdir()
    (pod / "manager.go").write_text("package pod\n\ntype Manager interface{ Run() }\n")
    (pod / ".mockery.yaml").write_text(
        "packages:\n  example.com/repro/pod:\n    interfaces:\n      Manager: {}\n"
    )
    (tmp_path / "app.go").write_text(
        'package repro\n\nimport "example.com/repro/pod"\n\n'
        "type App struct{ pods pod.Manager }\n"
    )

    result = extract(
        sorted([*tmp_path.rglob("*.go"), pod / ".mockery.yaml"]),
        cache_root=tmp_path,
        root=tmp_path,
        parallel=False,
    )
    by_id = {node["id"]: node for node in result["nodes"]}
    app_ids = {nid for nid, n in by_id.items() if n.get("label") == "App"}
    targets = {
        e["target"] for e in result["edges"]
        if e["relation"] == "references" and e["source"] in app_ids
    }
    assert any(
        str(by_id.get(t, {}).get("source_file", "")).endswith("pod/manager.go") for t in targets
    ), targets
