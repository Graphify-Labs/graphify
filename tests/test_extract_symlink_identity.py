from pathlib import Path

import pytest

from graphify.extract import extract


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("relative", [False, True])
def test_coextracted_alias_keeps_real_target_ids(
    tmp_path, monkeypatch, requires_symlinks, reverse, relative,
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "app.py").write_text(
        "from b import beta\ndef main():\n    return beta()\n", encoding="utf-8",
    )
    (tmp_path / "b.py").write_text("def beta():\n    return 2\n", encoding="utf-8")
    (tmp_path / "link.py").symlink_to("b.py")
    names = ["app.py", "b.py", "link.py"]
    if reverse:
        names.reverse()
    paths = [Path(n) if relative else tmp_path / n for n in names]
    for _ in range(2):
        result = extract(paths, root=tmp_path, cache_root=tmp_path, parallel=False)
        nodes = {n["id"]: n["source_file"] for n in result["nodes"]}
        assert {k: nodes.get(k) for k in ("b", "b_beta", "link", "link_beta")} == {
            "b": "b.py", "b_beta": "b.py", "link": "link.py", "link_beta": "link.py",
        }
        assert any(e["source"] == "app_main" and e["target"] == "b_beta"
                   and e["relation"] == "calls" for e in result["edges"])
        assert all(e["target"] not in {"link", "link_beta"}
                   for e in result["edges"] if e.get("source_file") == "app.py")


def test_symlinked_root_preserves_python_module_imports(tmp_path, requires_symlinks):
    real_root = tmp_path / "real_repo"
    pkg = real_root / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "mod.py").write_text("def hello():\n    return 1\n", encoding="utf-8")
    (pkg / "main.py").write_text(
        "from . import mod\n\ndef run():\n    return mod.hello()\n",
        encoding="utf-8",
    )

    linked_root = tmp_path / "linked_repo"
    linked_root.symlink_to(real_root, target_is_directory=True)
    linked_pkg = linked_root / "pkg"
    paths = [linked_pkg / "__init__.py", linked_pkg / "mod.py", linked_pkg / "main.py"]

    result = extract(paths, root=linked_root, cache_root=linked_root, parallel=False)
    edges = {(e["source"], e["relation"], e["target"]) for e in result["edges"]}
    assert ("pkg_main", "imports_from", "pkg_mod") in edges
    assert ("pkg_main_run", "calls", "pkg_mod_hello") in edges