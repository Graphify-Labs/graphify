"""Resolver-only edits must refresh unchanged JS/TS importers on extract."""

import json

import pytest

import graphify.__main__ as mainmod
from graphify import extract as extract_mod


@pytest.fixture
def typescript_project(tmp_path, monkeypatch):
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setenv("GRAPHIFY_MAX_WORKERS", "1")
    root = tmp_path / "source"
    root.mkdir()
    for name in ("alpha", "beta"):
        (root / f"{name}.ts").write_text(
            f'export function read() {{ return "{name}"; }}\n', encoding="utf-8"
        )
    (root / "caller.ts").write_text(
        'import { read } from "@ports";\nexport const acquire = () => read();\n',
        encoding="utf-8",
    )
    (root / "tsconfig.json").write_text(
        '{"extends":"./tsconfig.base.json"}', encoding="utf-8"
    )
    return root


def _point_to(root, target):
    (root / "tsconfig.base.json").write_text(
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@ports": [f"./{target}.ts"]}}}),
        encoding="utf-8",
    )


def _run(monkeypatch, root, out, *, raw, extra=()):
    args = ["graphify", "extract", str(root), "--code-only", "--out", str(out), *extra]
    if raw:
        args.append("--no-cluster")
    monkeypatch.setattr(mainmod.sys, "argv", args)
    try:
        mainmod.main()
    except SystemExit as exc:
        assert exc.code in (None, 0)
    return json.loads((out / "graphify-out" / "graph.json").read_text(encoding="utf-8"))


def _local_caller_edges(graph, caller="caller.ts"):
    source_files = {node["id"]: node.get("source_file") for node in graph["nodes"]}
    return {
        (edge["relation"], source_files.get(edge["target"]))
        for edge in graph.get("links", graph.get("edges", []))
        if edge.get("source_file") == caller
        and edge["relation"] in {"imports_from", "imports", "calls"}
        and source_files.get(edge["target"]) in {"alpha.ts", "beta.ts", "gamma.ts"}
    }


@pytest.mark.filterwarnings("ignore:stat index switched from cache root:RuntimeWarning")
@pytest.mark.parametrize("raw", [False, True])
def test_extract_replaces_typescript_call_sites_on_incremental_edit(
    tmp_path, monkeypatch, typescript_project, raw,
):
    from graphify.terse import _edge_sites

    root = typescript_project
    _point_to(root, "alpha")
    caller = root / "caller.ts"
    output = tmp_path / "output"
    header = 'import { read as load } from "@ports";\n'

    def sites(graph):
        labels = {node["id"]: node["label"] for node in graph["nodes"]}
        return [
            (labels[edge["source"]], sorted(_edge_sites(edge)))
            for edge in graph.get("links", graph.get("edges", []))
            if edge["relation"] == "calls" and edge.get("source_file") == "caller.ts"
        ]

    caller.write_text(header + "export function acquire() {\n  load();\n  load();\n  load();\n}\n",
                      encoding="utf-8")
    before = _run(monkeypatch, root, output, raw=raw)
    assert sites(before) == [("acquire()", [("caller.ts", line) for line in (3, 4, 5)])]

    caller.write_text(header + (
        "export function acquire() {\n  load();\n\n  load();\n}\n"
        "export function callback(load: () => void) {\n  load();\n}\n"
    ), encoding="utf-8")
    updated = _run(monkeypatch, root, output, raw=raw)
    fresh = _run(monkeypatch, root, tmp_path / "fresh-output", raw=raw)
    assert sites(updated) == sites(fresh) == [("acquire()", [("caller.ts", 3), ("caller.ts", 5)])]


@pytest.mark.filterwarnings("ignore:stat index switched from cache root:RuntimeWarning")
@pytest.mark.parametrize("raw", [False, True])
@pytest.mark.parametrize("change", ["edit", "add", "remove"])
def test_extract_refreshes_unchanged_typescript_importers(
    tmp_path, monkeypatch, typescript_project, raw, change
):
    root = typescript_project
    out = tmp_path / "output"
    if change != "add":
        _point_to(root, "alpha")
    prior = _run(monkeypatch, root, out, raw=raw)
    relations = {"imports_from", "imports", "calls"}
    assert _local_caller_edges(prior) == (
        set() if change == "add" else {(relation, "alpha.ts") for relation in relations}
    )
    semantic_note = {
        "id": "design_rationale",
        "label": "Port design rationale",
        "source_file": "caller.ts",
        "file_type": "code",
        "_origin": "semantic",
    }
    prior["nodes"].append(semantic_note)
    (out / "graphify-out" / "graph.json").write_text(json.dumps(prior), encoding="utf-8")

    if change == "remove":
        (root / "tsconfig.base.json").unlink()
    else:
        _point_to(root, "beta")

    warm = _run(monkeypatch, root, out, raw=raw)
    clean = _run(monkeypatch, root, tmp_path / "fresh-output", raw=raw)
    assert _local_caller_edges(warm) == _local_caller_edges(clean) == (
        set() if change == "remove" else {(relation, "beta.ts") for relation in relations}
    )
    assert any(
        node["id"] == semantic_note["id"] and node.get("_origin") == "semantic"
        for node in warm["nodes"]
    )
    assert not (root / "graphify-out").exists()


def test_extract_rechecks_lockfile_but_keeps_ordinary_edits_incremental(
    tmp_path, monkeypatch, typescript_project
):
    root = typescript_project
    out = tmp_path / "output"
    _point_to(root, "alpha")
    lockfile = root / "pnpm-lock.yaml"
    lockfile.write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
    _run(monkeypatch, root, out, raw=True)
    actual_extract = extract_mod.extract
    batches = []

    def record_extract(paths, **kwargs):
        assert not (set(paths) & {lockfile})
        batches.append({path.name for path in paths})
        return actual_extract(paths, **kwargs)

    monkeypatch.setattr(extract_mod, "extract", record_extract)
    _run(monkeypatch, root, out, raw=True)
    assert not batches

    lockfile.write_text("lockfileVersion: '9.0'\nimporters: {}\n", encoding="utf-8")
    _run(monkeypatch, root, out, raw=True)
    _run(monkeypatch, root, out, raw=True)
    assert batches == [{"alpha.ts", "beta.ts", "caller.ts", "tsconfig.json", "tsconfig.base.json"}]

    lockfile.unlink()
    _run(monkeypatch, root, out, raw=True)
    _run(monkeypatch, root, out, raw=True)
    assert batches[-1] == batches[0]
    assert len(batches) == 2

    source = root / "beta.ts"
    source.write_text('export function read() { return "modified"; }\n', encoding="utf-8")
    _run(monkeypatch, root, out, raw=True)
    assert batches[2:] == [{"beta.ts"}]


@pytest.mark.parametrize("workers", [1, 2])
def test_extract_refreshes_cached_astro_imports(tmp_path, monkeypatch, typescript_project, workers):
    root = typescript_project
    out = tmp_path / "output"
    monkeypatch.setenv("GRAPHIFY_MAX_WORKERS", str(workers))
    if workers > 1:
        for index in range(20):
            (root / f"worker-input-{index}.ts").write_text(
                f"export function workerInput{index}() {{ return {index}; }}\n",
                encoding="utf-8",
            )
    (root / "page.astro").write_text(
        '---\nimport { read } from "@ports";\n---\n<p>{read()}</p>\n',
        encoding="utf-8",
    )
    _point_to(root, "alpha")
    prior = _run(monkeypatch, root, out, raw=True)
    assert ("imports_from", "alpha.ts") in _local_caller_edges(prior, "page.astro")

    _point_to(root, "beta")
    warm = _run(monkeypatch, root, out, raw=True)
    assert ("imports_from", "beta.ts") in _local_caller_edges(warm, "page.astro")
    assert ("imports_from", "alpha.ts") not in _local_caller_edges(warm, "page.astro")


@pytest.mark.parametrize("raw", [False, True])
def test_extract_retries_incomplete_refresh_after_deleting_last_config(
    tmp_path, monkeypatch, typescript_project, raw
):
    root = typescript_project
    out = tmp_path / "output"
    config = root / "tsconfig.json"
    _point_to(root, "alpha")
    (root / "tsconfig.base.json").replace(config)
    prior = _run(monkeypatch, root, out, raw=raw)
    assert ("calls", "alpha.ts") in _local_caller_edges(prior)
    manifest = out / "graphify-out" / "manifest.json"
    snapshot = manifest.read_bytes()

    config.unlink()
    original = extract_mod._DISPATCH[".ts"]

    def flaky_extractor(path):
        if path.name == "alpha.ts":
            return {"nodes": [], "edges": [], "error": "transient failure"}
        return original(path)

    monkeypatch.setitem(extract_mod._DISPATCH, ".ts", flaky_extractor)
    for _ in range(2):
        _run(monkeypatch, root, out, raw=raw, extra=("--allow-partial",))
        assert manifest.read_bytes() == snapshot

    monkeypatch.setitem(extract_mod._DISPATCH, ".ts", original)
    recovered = _run(monkeypatch, root, out, raw=raw)
    assert _local_caller_edges(recovered) == set()
    assert "tsconfig.json" not in json.loads(manifest.read_text(encoding="utf-8"))


_HELM_TEMPLATE = "{{- if .Values.enabled }}\nkind: Deployment\n{{- end }}\n"


def _manifest_rows(out):
    manifest = json.loads((out / "graphify-out" / "manifest.json").read_text(encoding="utf-8"))
    return {key.replace("\\", "/").rsplit("/", 1)[-1]: row for key, row in manifest.items()}


def _stamped(out, name):
    # A failed source is either left out or kept with its hashes cleared.
    return bool(_manifest_rows(out).get(name, {}).get("ast_hash"))


@pytest.mark.parametrize("raw", [False, True])
@pytest.mark.parametrize("parsed_before", [False, True])
def test_extract_saves_refresh_when_a_data_file_never_parses(
    tmp_path, monkeypatch, capsys, typescript_project, raw, parsed_before
):
    # #6256: a YAML file that cannot parse (Go-template syntax, so PyYAML
    # rejects it on every run) must not block the manifest save after a JS/TS
    # resolver change, whether it never parsed or parsed in an earlier run.
    root = typescript_project
    out = tmp_path / "output"
    values = root / "chart" / "values.yaml"
    values.parent.mkdir()
    values.write_text("replicas: 2\n" if parsed_before else _HELM_TEMPLATE, encoding="utf-8")
    _point_to(root, "alpha")
    prior = _run(monkeypatch, root, out, raw=raw)
    assert ("calls", "alpha.ts") in _local_caller_edges(prior)
    assert _stamped(out, "values.yaml") is parsed_before
    old_config = _manifest_rows(out)["tsconfig.base.json"]

    values.write_text(_HELM_TEMPLATE, encoding="utf-8")
    _point_to(root, "beta")
    capsys.readouterr()
    refreshed = _run(monkeypatch, root, out, raw=raw)
    captured = capsys.readouterr()
    assert "resolution inputs changed" in captured.out
    assert "values.yaml" in captured.err
    assert ("calls", "beta.ts") in _local_caller_edges(refreshed)
    assert ("calls", "alpha.ts") not in _local_caller_edges(refreshed)
    # The resolver snapshot moved forward...
    assert _manifest_rows(out)["tsconfig.base.json"] != old_config
    # ...while the failed source stays unstamped, so later runs retry it.
    assert not _stamped(out, "values.yaml")

    again = _run(monkeypatch, root, out, raw=raw)
    captured = capsys.readouterr()
    assert "resolution inputs changed" not in captured.out
    assert "values.yaml" in captured.err
    assert _local_caller_edges(again) == _local_caller_edges(refreshed)


@pytest.mark.parametrize("raw", [False, True])
def test_extract_still_retries_refresh_when_a_parsed_script_fails(
    tmp_path, monkeypatch, capsys, typescript_project, raw
):
    # The #6256 exemption does not cover a JS/TS source that parsed before and
    # fails during the refresh: the previous resolver snapshot is kept, even
    # next to a data file that never parses.
    root = typescript_project
    out = tmp_path / "output"
    (root / "values.yaml").write_text(_HELM_TEMPLATE, encoding="utf-8")
    _point_to(root, "alpha")
    _run(monkeypatch, root, out, raw=raw)
    manifest = out / "graphify-out" / "manifest.json"
    snapshot = manifest.read_bytes()

    _point_to(root, "beta")
    original = extract_mod._DISPATCH[".ts"]

    def flaky_extractor(path):
        if path.name == "beta.ts":
            return {"nodes": [], "edges": [], "error": "transient failure"}
        return original(path)

    monkeypatch.setitem(extract_mod._DISPATCH, ".ts", flaky_extractor)
    _run(monkeypatch, root, out, raw=raw, extra=("--allow-partial",))
    assert manifest.read_bytes() == snapshot

    monkeypatch.setitem(extract_mod._DISPATCH, ".ts", original)
    capsys.readouterr()
    recovered = _run(monkeypatch, root, out, raw=raw)
    assert "resolution inputs changed" in capsys.readouterr().out
    assert ("calls", "beta.ts") in _local_caller_edges(recovered)


@pytest.mark.parametrize("raw", [False, True])
def test_extract_still_retries_refresh_when_a_new_script_fails(
    tmp_path, monkeypatch, capsys, typescript_project, raw
):
    # A JS/TS file that fails on its first run has no saved records, but the
    # refresh resolved its unchanged importers without it. The previous
    # resolver snapshot must stay, so the retry refreshes them too. The
    # snapshot and "resolution inputs changed" checks pin that mechanism;
    # the final edge check only confirms the recovered graph.
    root = typescript_project
    out = tmp_path / "output"
    _point_to(root, "alpha")
    _run(monkeypatch, root, out, raw=raw)
    manifest = out / "graphify-out" / "manifest.json"
    snapshot = manifest.read_bytes()

    (root / "gamma.ts").write_text(
        'export function read() { return "gamma"; }\n', encoding="utf-8"
    )
    _point_to(root, "gamma")
    original = extract_mod._DISPATCH[".ts"]

    def flaky_extractor(path):
        if path.name == "gamma.ts":
            return {"nodes": [], "edges": [], "error": "transient failure"}
        return original(path)

    monkeypatch.setitem(extract_mod._DISPATCH, ".ts", flaky_extractor)
    _run(monkeypatch, root, out, raw=raw, extra=("--allow-partial",))
    assert manifest.read_bytes() == snapshot

    monkeypatch.setitem(extract_mod._DISPATCH, ".ts", original)
    capsys.readouterr()
    recovered = _run(monkeypatch, root, out, raw=raw)
    assert "resolution inputs changed" in capsys.readouterr().out
    assert ("calls", "gamma.ts") in _local_caller_edges(recovered)
