"""Regression and unit tests for incremental Rust widening on added modules (#5725)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_LLM_ENV_KEYS = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "MOONSHOT_API_KEY",
    "DEEPSEEK_API_KEY",
    "OLLAMA_BASE_URL",
    "AWS_PROFILE",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "AWS_ACCESS_KEY_ID",
)

_COMMANDS = {
    "update": ["update", "."],
    "extract": ["extract", ".", "--code-only", "--no-cluster"],
}


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _run_cli(project: Path, command: str) -> None:
    env = {k: v for k, v in os.environ.items() if k not in _LLM_ENV_KEYS}
    env["GRAPHIFY_BACKEND"] = "none"
    result = subprocess.run(
        [sys.executable, "-m", "graphify", *_COMMANDS[command]],
        cwd=project,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout


def _load_graph(project: Path) -> dict:
    return json.loads((project / "graphify-out" / "graph.json").read_text(encoding="utf-8"))


def _graph_signature(
    graph: dict,
) -> tuple[
    dict[str, str],
    set[tuple[str, str, str, str, str | None]],
]:
    nodes = {n["id"]: str(n.get("source_file") or "") for n in graph["nodes"]}
    links = {
        (
            e["source"],
            e["target"],
            e["relation"],
            str(e.get("confidence") or ""),
            e.get("source_location"),
        )
        for e in graph.get("links", graph.get("edges", []))
    }
    return nodes, links


@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_exact_issue_5725_reproduction_matches_full_build(
    tmp_path: Path, command: str
) -> None:
    """Exact #5725 repro: adding src/m.rs re-extracts src/main.rs with use crate::m::f."""
    initial = {"src/main.rs": "mod m;\nuse crate::m::f;\nfn main() { f(); }\n"}
    added = {"src/m.rs": "pub fn f() {}\n"}

    incremental = tmp_path / "incremental"
    _write(incremental, initial)
    _run_cli(incremental, command)

    before_nodes, before_links = _graph_signature(_load_graph(incremental))
    assert "f" in before_nodes
    assert before_nodes["f"] == ""
    assert ("src_main", "f", "imports_from", "EXTRACTED", "L2") in before_links

    _write(incremental, added)
    _run_cli(incremental, command)

    full = tmp_path / "full"
    _write(full, {**initial, **added})
    _run_cli(full, command)

    inc_graph = _load_graph(incremental)
    full_graph = _load_graph(full)
    inc_nodes, inc_links = _graph_signature(inc_graph)
    full_nodes, full_links = _graph_signature(full_graph)

    assert inc_nodes == full_nodes
    assert inc_links == full_links
    assert inc_nodes["src_m_f"] == "src/m.rs"
    assert ("src_main", "src_m_f", "imports_from", "EXTRACTED", "L2") in inc_links
    assert ("src_main_main", "src_m_f", "calls", "INFERRED", "L3") in inc_links
    assert "f" not in inc_nodes
    assert not any(tgt == "f" for _, tgt, _, _, _ in inc_links)


_E2E_MATRIX: dict[str, tuple[dict[str, str], dict[str, str]]] = {
    "mod_rs": (
        {"src/main.rs": "mod m;\nuse crate::m::f;\nfn main() { f(); }\n"},
        {"src/m/mod.rs": "pub fn f() {}\n"},
    ),
    "nested_module": (
        {
            "Cargo.toml": '[package]\nname = "p"\nversion = "0.1.0"\n',
            "src/lib.rs": "pub mod m;\n",
            "src/m.rs": "pub mod sub;\n",
            "src/user.rs": "use crate::m::sub::f;\npub fn run() { f(); }\n",
        },
        {"src/m/sub.rs": "pub fn f() {}\n"},
    ),
    "nested_mod_rs": (
        {
            "Cargo.toml": '[package]\nname = "p"\nversion = "0.1.0"\n',
            "src/lib.rs": "pub mod m;\n",
            "src/m/mod.rs": "pub mod sub;\n",
            "src/user.rs": "use crate::m::sub::f;\npub fn run() { f(); }\n",
        },
        {"src/m/sub/mod.rs": "pub fn f() {}\n"},
    ),
    "grouped_use": (
        {"src/main.rs": "mod m;\nuse crate::m::{f, g};\nfn main() { f(); g(); }\n"},
        {"src/m.rs": "pub fn f() {}\npub fn g() {}\n"},
    ),
    "alias_use": (
        {"src/main.rs": "mod m;\nuse crate::m::f as local_f;\nfn main() { local_f(); }\n"},
        {"src/m.rs": "pub fn f() {}\n"},
    ),
    "local_declared_mod": (
        {"src/main.rs": "mod m;\nuse m::f;\nfn main() { f(); }\n"},
        {"src/m.rs": "pub fn f() {}\n"},
    ),
    "self_module": (
        {
            "Cargo.toml": '[package]\nname = "p"\nversion = "0.1.0"\n',
            "src/lib.rs": "pub mod m;\nuse self::m::f;\npub fn run() { f(); }\n",
        },
        {"src/m.rs": "pub fn f() {}\n"},
    ),
    "super_module": (
        {
            "Cargo.toml": '[package]\nname = "p"\nversion = "0.1.0"\n',
            "src/lib.rs": "pub mod a;\npub mod b;\n",
            "src/a.rs": "use super::b::f;\npub fn run() { f(); }\n",
        },
        {"src/b.rs": "pub fn f() {}\n"},
    ),
    "no_matching_symbol": (
        {"src/main.rs": "mod m;\nuse crate::m::f;\nfn main() { f(); }\n"},
        {"src/m.rs": "pub fn other() {}\n"},
    ),
    "external_crate_same_module": (
        {
            "Cargo.toml": '[package]\nname = "p"\nversion = "0.1.0"\n',
            "src/lib.rs": "pub mod m;\n",
            "src/main.rs": "use serde::m::f;\nfn main() { serde::m::f(); }\n",
        },
        {"src/m.rs": "pub fn f() {}\n"},
    ),
    "workspace_crate_struct": (
        {
            "a/Cargo.toml": '[package]\nname = "a"\nversion = "0.1.0"\n',
            "a/src/lib.rs": "pub mod m;\n",
            "b/Cargo.toml": '[package]\nname = "b"\nversion = "0.1.0"\n',
            "b/src/main.rs": "use a::m::Thing;\nfn main(_t: Thing) {}\n",
        },
        {"a/src/m.rs": "pub struct Thing;\n"},
    ),
    "attr_path_module": (
        {"src/main.rs": '#[path = "custom/m_impl.rs"]\nmod m;\nuse crate::m::f;\nfn main() { f(); }\n'},
        {"src/custom/m_impl.rs": "pub fn f() {}\n"},
    ),
    "inline_mod_self": (
        {
            "Cargo.toml": '[package]\nname = "p"\nversion = "0.1.0"\n',
            "src/lib.rs": (
                "pub mod inner {\n"
                "    pub mod sub;\n"
                "    use self::sub::f;\n"
                "    pub fn run() { f(); }\n"
                "}\n"
            ),
        },
        {"src/inner/sub.rs": "pub fn f() {}\n"},
    ),
    "raw_ident_module": (
        {"src/main.rs": "mod r#match;\nuse crate::r#match::f;\nfn main() { f(); }\n"},
        {"src/match.rs": "pub fn f() {}\n"},
    ),
}


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("case", sorted(_E2E_MATRIX))
def test_rust_incremental_matches_clean_full_build(
    tmp_path: Path, case: str, command: str
) -> None:
    initial, added = _E2E_MATRIX[case]

    incremental = tmp_path / "incremental"
    _write(incremental, initial)
    _run_cli(incremental, command)
    _write(incremental, added)
    _run_cli(incremental, command)

    full = tmp_path / "full"
    _write(full, {**initial, **added})
    _run_cli(full, command)

    inc_nodes, inc_links = _graph_signature(_load_graph(incremental))
    full_nodes, full_links = _graph_signature(_load_graph(full))
    assert inc_nodes == full_nodes, (
        f"node mismatch for {case}/{command}: "
        f"inc-full={sorted(set(inc_nodes) - set(full_nodes))} "
        f"full-inc={sorted(set(full_nodes) - set(inc_nodes))}"
    )
    assert inc_links == full_links, (
        f"edge mismatch for {case}/{command}: "
        f"inc-full={sorted(inc_links - full_links)} "
        f"full-inc={sorted(full_links - inc_links)}"
    )


def _run_rust_partners(
    tmp_path: Path,
    *,
    files: dict[str, str],
    added_rel: str,
    stored_nodes: list[dict],
    stored_edges: list[dict],
    extra_targets: list[str] | None = None,
    exclude_rels: set[str] | None = None,
    extra_code_files: list[str] | None = None,
) -> list[str]:
    from graphify.watch import _rust_added_import_partners

    _write(tmp_path, files)
    root = tmp_path.resolve()

    def identity(source: str) -> str:
        path = Path(source)
        return (path if path.is_absolute() else root / path).resolve().as_posix()

    code_files = [
        root / rel
        for rel in files
        if rel.endswith(".rs") or rel in (extra_code_files or [])
    ]
    targets = [root / added_rel] + [root / rel for rel in (extra_targets or [])]
    exclude = {root / rel for rel in (exclude_rels or set())}
    found = _rust_added_import_partners(
        targets,
        code_files,
        stored_nodes,
        stored_edges,
        identity,
        root,
        exclude,
    )
    return sorted(path.relative_to(root).as_posix() for path in found)


def test_selector_matches_crate_m_f_when_m_rs_or_mod_rs_added(tmp_path: Path) -> None:
    files = {
        "src/main.rs": "mod m;\nuse crate::m::f;\nfn main() { f(); }\n",
        "src/m.rs": "pub fn f() {}\n",
    }
    nodes = [
        {"id": "src_main", "source_file": "src/main.rs"},
        {"id": "f", "source_file": ""},
    ]
    edges = [
        {
            "source": "src_main",
            "target": "f",
            "relation": "imports_from",
            "source_file": "src/main.rs",
            "_origin": "ast",
        }
    ]
    assert _run_rust_partners(
        tmp_path / "plain",
        files=files,
        added_rel="src/m.rs",
        stored_nodes=nodes,
        stored_edges=edges,
    ) == ["src/main.rs"]

    mod_files = {
        "src/main.rs": "mod m;\nuse crate::m::f;\nfn main() { f(); }\n",
        "src/m/mod.rs": "pub fn f() {}\n",
    }
    assert _run_rust_partners(
        tmp_path / "modrs",
        files=mod_files,
        added_rel="src/m/mod.rs",
        stored_nodes=nodes,
        stored_edges=edges,
    ) == ["src/main.rs"]


def test_selector_rejects_wrong_module_and_unrelated_added_file(tmp_path: Path) -> None:
    nodes = [
        {"id": "src_main", "source_file": "src/main.rs"},
        {"id": "f", "source_file": ""},
    ]
    edges = [
        {
            "source": "src_main",
            "target": "f",
            "relation": "imports_from",
            "source_file": "src/main.rs",
            "_origin": "ast",
        }
    ]

    # Added src/n.rs does not satisfy use crate::m::f.
    assert (
        _run_rust_partners(
            tmp_path / "wrong_added",
            files={
                "src/main.rs": "mod m;\nmod n;\nuse crate::m::f;\n",
                "src/n.rs": "pub fn f() {}\n",
            },
            added_rel="src/n.rs",
            stored_nodes=nodes,
            stored_edges=edges,
        )
        == []
    )

    # Added src/m.rs does not satisfy use crate::n::f.
    assert (
        _run_rust_partners(
            tmp_path / "wrong_import",
            files={
                "src/main.rs": "mod m;\nmod n;\nuse crate::n::f;\n",
                "src/m.rs": "pub fn f() {}\n",
            },
            added_rel="src/m.rs",
            stored_nodes=nodes,
            stored_edges=edges,
        )
        == []
    )


def test_selector_ignores_external_crate_and_other_workspace_crate(tmp_path: Path) -> None:
    # External crate path must not match local src/m.rs.
    assert (
        _run_rust_partners(
            tmp_path / "ext",
            files={
                "Cargo.toml": '[package]\nname = "app"\nversion = "0.1.0"\n',
                "src/lib.rs": "pub mod m;\n",
                "src/main.rs": "use serde::m::f;\n",
                "src/m.rs": "pub fn f() {}\n",
            },
            added_rel="src/m.rs",
            stored_nodes=[
                {"id": "src_main", "source_file": "src/main.rs"},
                {"id": "f", "source_file": ""},
            ],
            stored_edges=[
                {
                    "source": "src_main",
                    "target": "f",
                    "relation": "imports_from",
                    "source_file": "src/main.rs",
                    "_origin": "ast",
                }
            ],
        )
        == []
    )

    # Same-named module added in crate_a must not widen importer in crate_b.
    assert (
        _run_rust_partners(
            tmp_path / "cross_crate",
            files={
                "crate_a/Cargo.toml": '[package]\nname = "crate-a"\nversion = "0.1.0"\n',
                "crate_a/src/lib.rs": "pub mod m;\n",
                "crate_a/src/m.rs": "pub fn f() {}\n",
                "crate_b/Cargo.toml": '[package]\nname = "crate-b"\nversion = "0.1.0"\n',
                "crate_b/src/main.rs": "mod m;\nuse crate::m::f;\n",
            },
            added_rel="crate_a/src/m.rs",
            stored_nodes=[
                {"id": "crate_a_src_lib", "source_file": "crate_a/src/lib.rs"},
                {"id": "crate_b_src_main", "source_file": "crate_b/src/main.rs"},
                {"id": "f", "source_file": ""},
            ],
            stored_edges=[
                {
                    "source": "crate_b_src_main",
                    "target": "f",
                    "relation": "imports_from",
                    "source_file": "crate_b/src/main.rs",
                    "_origin": "ast",
                }
            ],
        )
        == []
    )


def test_selector_checks_declared_module_boundaries_and_nested_context(tmp_path: Path) -> None:
    # Undeclared m in lib.rs must not widen.
    assert (
        _run_rust_partners(
            tmp_path / "undeclared",
            files={
                "Cargo.toml": '[package]\nname = "app"\nversion = "0.1.0"\n',
                "src/lib.rs": "pub mod other;\n",
                "src/user.rs": "use crate::m::f;\n",
                "src/m.rs": "pub fn f() {}\n",
            },
            added_rel="src/m.rs",
            stored_nodes=[
                {"id": "src_lib", "source_file": "src/lib.rs"},
                {"id": "src_user", "source_file": "src/user.rs"},
                {"id": "f", "source_file": ""},
            ],
            stored_edges=[
                {
                    "source": "src_user",
                    "target": "f",
                    "relation": "imports_from",
                    "source_file": "src/user.rs",
                    "_origin": "ast",
                }
            ],
        )
        == []
    )

    # Nested undeclared sub in m.rs must not widen.
    assert (
        _run_rust_partners(
            tmp_path / "nested_undeclared",
            files={
                "Cargo.toml": '[package]\nname = "app"\nversion = "0.1.0"\n',
                "src/lib.rs": "pub mod m;\n",
                "src/m.rs": "pub fn noop() {}\n",
                "src/user.rs": "use crate::m::sub::f;\n",
                "src/m/sub.rs": "pub fn f() {}\n",
            },
            added_rel="src/m/sub.rs",
            stored_nodes=[
                {"id": "src_lib", "source_file": "src/lib.rs"},
                {"id": "src_m", "source_file": "src/m.rs"},
                {"id": "src_user", "source_file": "src/user.rs"},
                {"id": "f", "source_file": ""},
            ],
            stored_edges=[
                {
                    "source": "src_user",
                    "target": "f",
                    "relation": "imports_from",
                    "source_file": "src/user.rs",
                    "_origin": "ast",
                }
            ],
        )
        == []
    )

    # Inline #[cfg(test)] mod tests using super::m::f resolves to src/main.rs's mod m.
    assert _run_rust_partners(
        tmp_path / "inline_super",
        files={
            "src/main.rs": (
                "mod m;\n"
                "#[cfg(test)]\n"
                "mod tests {\n"
                "    use super::m::f;\n"
                "    fn t() { f(); }\n"
                "}\n"
            ),
            "src/m.rs": "pub fn f() {}\n",
        },
        added_rel="src/m.rs",
        stored_nodes=[
            {"id": "src_main", "source_file": "src/main.rs"},
            {"id": "f", "source_file": ""},
        ],
        stored_edges=[
            {
                "source": "src_main",
                "target": "f",
                "relation": "imports_from",
                "source_file": "src/main.rs",
                "_origin": "ast",
            }
        ],
    ) == ["src/main.rs"]


def test_selector_deduplicates_skips_targets_excluded_and_handles_absolute_source_file(
    tmp_path: Path,
) -> None:
    root = (tmp_path / "proj").resolve()
    files = {
        "src/main.rs": "mod m;\nuse crate::m::{f, g};\n",
        "src/ignored.rs": "mod m;\nuse crate::m::f;\n",
        "src/m.rs": "pub fn f() {}\npub fn g() {}\n",
    }
    nodes = [
        {"id": "src_main", "source_file": str(root / "src/main.rs")},
        {"id": "src_ignored", "source_file": "src/ignored.rs"},
        {"id": "f", "source_file": ""},
        {"id": "g", "source_file": ""},
    ]
    edges = [
        {
            "source": "src_main",
            "target": "f",
            "relation": "imports_from",
            "source_file": str(root / "src/main.rs"),
            "_origin": "ast",
        },
        {
            "source": "src_main",
            "target": "g",
            "relation": "imports_from",
            "source_file": "src/main.rs",
            "_origin": "ast",
        },
        {
            "source": "src_ignored",
            "target": "f",
            "relation": "imports_from",
            "source_file": "src/ignored.rs",
            "_origin": "ast",
        },
    ]

    # Multiple uses in src/main.rs select it once; excluded src/ignored.rs is skipped.
    assert _run_rust_partners(
        root,
        files=files,
        added_rel="src/m.rs",
        stored_nodes=nodes,
        stored_edges=edges,
        exclude_rels={"src/ignored.rs"},
    ) == ["src/main.rs"]

    # Already-targeted importer is not returned again.
    assert (
        _run_rust_partners(
            root,
            files=files,
            added_rel="src/m.rs",
            stored_nodes=nodes,
            stored_edges=edges,
            extra_targets=["src/main.rs"],
            exclude_rels={"src/ignored.rs"},
        )
        == []
    )


def test_selector_skips_rust_parsing_when_added_file_is_not_rust(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import graphify.extractors.rust as rust_mod

    if hasattr(rust_mod, "_rust_use_path_facts"):
        def _boom(*_args, **_kwargs):
            raise AssertionError("non-Rust added file must not trigger Rust AST parsing")

        monkeypatch.setattr(rust_mod, "_rust_use_path_facts", _boom)

    assert (
        _run_rust_partners(
            tmp_path,
            files={
                "src/main.rs": "mod m;\nuse crate::m::f;\n",
                "src/m.py": "def f():\n    return 1\n",
            },
            added_rel="src/m.py",
            extra_code_files=["src/m.py"],
            stored_nodes=[
                {"id": "src_main", "source_file": "src/main.rs"},
                {"id": "f", "source_file": ""},
            ],
            stored_edges=[
                {
                    "source": "src_main",
                    "target": "f",
                    "relation": "imports_from",
                    "source_file": "src/main.rs",
                    "_origin": "ast",
                }
            ],
        )
        == []
    )


def test_selector_resolves_attr_path_and_does_not_match_default_filename(tmp_path: Path) -> None:
    nodes = [
        {"id": "src_main", "source_file": "src/main.rs"},
        {"id": "f", "source_file": ""},
    ]
    edges = [
        {
            "source": "src_main",
            "target": "f",
            "relation": "imports_from",
            "source_file": "src/main.rs",
            "_origin": "ast",
        }
    ]
    attr_main = '#[path = "custom/m_impl.rs"]\nmod m;\nuse crate::m::f;\n'
    assert _run_rust_partners(
        tmp_path / "custom_hit",
        files={"src/main.rs": attr_main, "src/custom/m_impl.rs": "pub fn f() {}\n"},
        added_rel="src/custom/m_impl.rs",
        stored_nodes=nodes,
        stored_edges=edges,
    ) == ["src/main.rs"]

    assert (
        _run_rust_partners(
            tmp_path / "default_miss",
            files={"src/main.rs": attr_main, "src/m.rs": "pub fn f() {}\n"},
            added_rel="src/m.rs",
            stored_nodes=nodes,
            stored_edges=edges,
        )
        == []
    )


def test_selector_resolves_inline_mod_self_module(tmp_path: Path) -> None:
    assert _run_rust_partners(
        tmp_path / "inline_self",
        files={
            "src/lib.rs": "pub mod inner {\n    pub mod sub;\n    use self::sub::f;\n}\n",
            "src/inner/sub.rs": "pub fn f() {}\n",
        },
        added_rel="src/inner/sub.rs",
        stored_nodes=[
            {"id": "src_lib", "source_file": "src/lib.rs"},
            {"id": "f", "source_file": ""},
        ],
        stored_edges=[
            {
                "source": "src_lib",
                "target": "f",
                "relation": "imports_from",
                "source_file": "src/lib.rs",
                "_origin": "ast",
            }
        ],
    ) == ["src/lib.rs"]

    assert _run_rust_partners(
        tmp_path / "nested_inline_self",
        files={
            "src/main.rs": (
                "mod a {\n"
                "    mod b {\n"
                "        mod sub;\n"
                "        use self::sub::f;\n"
                "    }\n"
                "}\n"
            ),
            "src/a/b/sub.rs": "pub fn f() {}\n",
        },
        added_rel="src/a/b/sub.rs",
        stored_nodes=[
            {"id": "src_main", "source_file": "src/main.rs"},
            {"id": "f", "source_file": ""},
        ],
        stored_edges=[
            {
                "source": "src_main",
                "target": "f",
                "relation": "imports_from",
                "source_file": "src/main.rs",
                "_origin": "ast",
            }
        ],
    ) == ["src/main.rs"]

    assert (
        _run_rust_partners(
            tmp_path / "wrong_top_level_sub",
            files={
                "src/lib.rs": "pub mod inner {\n    pub mod sub;\n    use self::sub::f;\n}\n",
                "src/sub.rs": "pub fn f() {}\n",
            },
            added_rel="src/sub.rs",
            stored_nodes=[
                {"id": "src_lib", "source_file": "src/lib.rs"},
                {"id": "f", "source_file": ""},
            ],
            stored_edges=[
                {
                    "source": "src_lib",
                    "target": "f",
                    "relation": "imports_from",
                    "source_file": "src/lib.rs",
                    "_origin": "ast",
                }
            ],
        )
        == []
    )


def test_selector_resolves_raw_identifier_modules(tmp_path: Path) -> None:
    nodes = [
        {"id": "src_main", "source_file": "src/main.rs"},
        {"id": "f", "source_file": ""},
    ]
    edges = [
        {
            "source": "src_main",
            "target": "f",
            "relation": "imports_from",
            "source_file": "src/main.rs",
            "_origin": "ast",
        }
    ]
    assert _run_rust_partners(
        tmp_path / "raw_rs",
        files={
            "src/main.rs": "mod r#match;\nuse crate::r#match::f;\n",
            "src/match.rs": "pub fn f() {}\n",
        },
        added_rel="src/match.rs",
        stored_nodes=nodes,
        stored_edges=edges,
    ) == ["src/main.rs"]

    assert _run_rust_partners(
        tmp_path / "raw_mod_rs",
        files={
            "src/main.rs": "mod r#match;\nuse crate::r#match::f;\n",
            "src/match/mod.rs": "pub fn f() {}\n",
        },
        added_rel="src/match/mod.rs",
        stored_nodes=nodes,
        stored_edges=edges,
    ) == ["src/main.rs"]

    assert _run_rust_partners(
        tmp_path / "raw_inline",
        files={
            "src/lib.rs": "pub mod r#type {\n    pub mod r#match;\n    use self::r#match::f;\n}\n",
            "src/type/match.rs": "pub fn f() {}\n",
        },
        added_rel="src/type/match.rs",
        stored_nodes=[
            {"id": "src_lib", "source_file": "src/lib.rs"},
            {"id": "f", "source_file": ""},
        ],
        stored_edges=[
            {
                "source": "src_lib",
                "target": "f",
                "relation": "imports_from",
                "source_file": "src/lib.rs",
                "_origin": "ast",
            }
        ],
    ) == ["src/lib.rs"]

    assert _run_rust_partners(
        tmp_path / "raw_super",
        files={
            "Cargo.toml": '[package]\nname = "p"\nversion = "0.1.0"\n',
            "src/lib.rs": "pub mod r#match;\npub mod other;\n",
            "src/match.rs": "use super::other::f;\n",
            "src/other.rs": "pub fn f() {}\n",
        },
        added_rel="src/other.rs",
        stored_nodes=[
            {"id": "src_lib", "source_file": "src/lib.rs"},
            {"id": "src_match", "source_file": "src/match.rs"},
            {"id": "f", "source_file": ""},
        ],
        stored_edges=[
            {
                "source": "src_match",
                "target": "f",
                "relation": "imports_from",
                "source_file": "src/match.rs",
                "_origin": "ast",
            }
        ],
    ) == ["src/match.rs"]
