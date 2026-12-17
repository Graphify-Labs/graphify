"""Repository-source MATLAB inheritance coverage (issue #4)."""
from copy import deepcopy

import pytest

from graphify.extract import extract
from graphify.extractors.resolution import _matlab_inheritance_edges


def _class(source, name, *, namespace="", bases=(), repo=None):
    common = {"file_type": "code", "source_file": source}
    if repo is not None:
        common["repo"] = repo
    prefix = f"{repo}::" if repo is not None else ""
    return [
        {
            **common,
            "id": f"{prefix}{source}:file",
            "label": source,
            "metadata": {
                "language": "matlab",
                "kind": "matlab_file",
                "namespace": namespace,
                "matlab_file_kind": "class",
                "matlab_primary_name": name,
            },
        },
        {
            **common,
            "id": f"{prefix}{source}:class:{name}",
            "label": name,
            "source_location": "L1",
            "metadata": {
                "language": "matlab",
                "kind": "matlab_class",
                "namespace": namespace,
                "scope_chain": [],
                "matlab_superclasses": [
                    {"name": base, "source_location": f"L{row}"}
                    for row, base in enumerate(bases, start=2)
                ],
            },
        },
    ]


def test_exact_source_matches_preserve_written_bases_and_input_records():
    nodes = (
        _class("src/Child.m", "Child", bases=("tools.io.Base", "Sibling", "handle"))
        + _class("lib/+tools/+io/Base.m", "Base", namespace="tools.io")
        + _class("src/Sibling.m", "Sibling")
    )
    original = deepcopy(nodes)

    assert _matlab_inheritance_edges(nodes) == [
        {
            "source": "src/Child.m:class:Child",
            "target": "lib/+tools/+io/Base.m:class:Base",
            "relation": "inherits",
            "confidence": "EXTRACTED",
            "source_file": "src/Child.m",
            "source_location": "L2",
            "weight": 1.0,
        },
        {
            "source": "src/Child.m:class:Child",
            "target": "src/Sibling.m:class:Sibling",
            "relation": "inherits",
            "confidence": "EXTRACTED",
            "source_file": "src/Child.m",
            "source_location": "L3",
            "weight": 1.0,
        },
    ]
    assert nodes == original


@pytest.mark.parametrize(
    ("child_path", "base_path", "base_namespace", "written"),
    [
        ("src/@Child/Child.m", "src/Base.m", "", "Base"),
        ("src/Child.m", "src/@Base/Base.m", "", "Base"),
        ("src/@Child/Child.m", "src/@Base/Base.M", "", "Base"),
        ("@Child/Child.m", "+pkg/Base.m", "pkg", "pkg.Base"),
    ],
)
def test_class_folders_can_supply_either_inheritance_endpoint(
    child_path, base_path, base_namespace, written,
):
    child = _class(child_path, "Child", bases=(written,))
    base = _class(base_path, "Base", namespace=base_namespace)
    assert [(edge["source"], edge["target"]) for edge in _matlab_inheritance_edges(child + base)] == [
        (child[1]["id"], base[1]["id"])
    ]


def test_extracted_class_folders_resolve_qualified_inheritance(tmp_path):
    base = tmp_path / "lib/+pkg/+inner/@Base/Base.m"
    child = tmp_path / "src/+derived/@Child/Child.m"
    for path, declaration in ((base, "Base"), (child, "Child < pkg.inner.Base")):
        path.parent.mkdir(parents=True)
        path.write_text(f"classdef {declaration}\nend\n", encoding="utf-8")

    result = extract([base, child], root=tmp_path, cache_root=tmp_path, parallel=False)
    sources = {node["id"]: node["source_file"] for node in result["nodes"]}
    assert [
        (sources[edge["source"]], sources[edge["target"]])
        for edge in result["edges"]
        if edge["relation"] == "inherits"
    ] == [("src/+derived/@Child/Child.m", "lib/+pkg/+inner/@Base/Base.m")]


@pytest.mark.parametrize(
    ("child_path", "child_namespace", "base_path", "base_namespace", "written"),
    [
        ("Child.m", "", "elsewhere/Base.m", "", "Base"),
        ("Child.m", "", "+pkg/Base.m", "pkg", "Base"),
        ("+pkg/Child.m", "pkg", "+pkg/Base.m", "pkg", "Base"),
        ("Child.m", "", "+pkg/Base.m", "pkg", "pkg.base"),
        ("Child.m", "", "+pkg/Base.m", "pkg", "Pkg.Base"),
        ("Child.m", "", "base.m", "", "Base"),
        ("Child.m", "", "private/+pkg/Base.m", "pkg", "pkg.Base"),
        ("Child.m", "", "+pkg/@Base/Base.m", "", "pkg.Base"),
        ("Child.m", "", "private/+pkg/@Base/Base.m", "pkg", "pkg.Base"),
        ("Child.m", "", "+pkg/@Owner/Base.m", "pkg", "pkg.Base"),
        ("Child.m", "", "@Owner/+pkg/@Base/Base.m", "pkg", "pkg.Base"),
        ("Child.m", "", "elsewhere/@Base/Base.m", "", "Base"),
        ("@Owner/Child.m", "", "+pkg/Base.m", "pkg", "pkg.Base"),
        ("private/@Child/Child.m", "", "+pkg/Base.m", "pkg", "pkg.Base"),
        ("+pkg/@Child/Child.m", "pkg", "+pkg/@Base/Base.m", "pkg", "Base"),
        ("private/Child.m", "", "+pkg/Base.m", "pkg", "pkg.Base"),
        ("Child.m", "", "+outer/ordinary/+pkg/Base.m", "pkg", "outer.pkg.Base"),
        ("Child.m", "", "+bad-name/Base.m", "bad-name", "bad-name.Base"),
        ("Child.m", "", "Base.invalid", "", "Base"),
    ],
)
def test_only_exact_namespace_or_unpacked_sibling_matches(
    child_path, child_namespace, base_path, base_namespace, written
):
    nodes = _class(child_path, "Child", namespace=child_namespace, bases=(written,))
    nodes += _class(base_path, "Base", namespace=base_namespace)
    assert _matlab_inheritance_edges(nodes) == []


def test_namespace_chain_stops_at_ordinary_directory():
    nodes = _class("Child.m", "Child", bases=("pkg.Base",))
    nodes += _class("+outer/ordinary/+pkg/Base.m", "Base", namespace="pkg")
    edges = _matlab_inheritance_edges(nodes)
    assert [(edge["source"], edge["target"]) for edge in edges] == [
        ("Child.m:class:Child", "+outer/ordinary/+pkg/Base.m:class:Base")
    ]

def test_package_scan_root_metadata_namespace_supplies_qualified_inheritance():
    nodes = _class("Base.m", "Base", namespace="pkg")
    nodes += _class("Child.m", "Child", namespace="pkg", bases=("pkg.Base",))
    edges = _matlab_inheritance_edges(nodes)
    assert [(edge["source"], edge["target"], edge["relation"]) for edge in edges] == [
        ("Child.m:class:Child", "Base.m:class:Base", "inherits")
    ]


def test_duplicate_package_roots_and_class_declarations_are_ambiguous():
    nodes = _class("Child.m", "Child", bases=("pkg.Base", "Sibling"))
    nodes += _class("one/+pkg/Base.m", "Base", namespace="pkg")
    nodes += _class("two/+pkg/Base.m", "Base", namespace="pkg")
    nodes += _class("Sibling.m", "Sibling")
    duplicate = deepcopy(nodes[-1])
    duplicate["id"] += ":L10"
    duplicate["source_location"] = "L10"
    nodes.append(duplicate)
    assert _matlab_inheritance_edges(nodes) == []


def test_sibling_files_differing_only_in_suffix_case_are_ambiguous():
    child = _class("Child.m", "Child", bases=("Base",))
    bases = _class("Base.m", "Base") + _class("Base.M", "Base")
    assert _matlab_inheritance_edges(child + bases) == []


@pytest.mark.parametrize(
    ("child_path", "base_path"),
    [
        ("src/Child.m", "./src/Base.m"),
        ("src/Child.m", "src//Base.m"),
        ("./src//Child.m", "./src//Base.m"),
        ("./src/Child.m", "./src/@Base/Base.m"),
        ("src\\Child.m", "src\\Base.m"),
    ],
)
def test_sibling_lookup_normalizes_stored_source_paths(child_path, base_path):
    child = _class(child_path, "Child", bases=("Base",))
    base = _class(base_path, "Base")
    edges = _matlab_inheritance_edges(child + base)
    assert [(edge["source"], edge["target"]) for edge in edges] == [
        (child[1]["id"], base[1]["id"])
    ]


def test_absolute_sibling_paths_normalize_without_merging_relative_paths():
    child = _class("/src/Child.m", "Child", bases=("Base",))
    base = _class("/src//Base.m", "Base")
    edges = _matlab_inheritance_edges(child + base)
    assert [(edge["source"], edge["target"]) for edge in edges] == [
        (child[1]["id"], base[1]["id"])
    ]
    relative_base = _class("src/Base.m", "Base")
    assert _matlab_inheritance_edges(child + relative_base) == []


@pytest.mark.parametrize(
    "prefix", ["/x/private/proj/src", "/x/@scope/proj/src"]
)
def test_absolute_checkout_ancestor_private_or_at_does_not_disqualify(prefix):
    child = _class(f"{prefix}/Child.m", "Child", bases=("Base",))
    base = _class(f"{prefix}/Base.m", "Base")
    edges = _matlab_inheritance_edges(child + base)
    assert [(edge["source"], edge["target"]) for edge in edges] == [
        (child[1]["id"], base[1]["id"])
    ]


def test_absolute_in_repo_private_below_shared_prefix_still_rejected():
    child = _class("/x/proj/src/Child.m", "Child", bases=("pkg.Base",))
    base = _class("/x/proj/private/+pkg/Base.m", "Base", namespace="pkg")
    assert _matlab_inheritance_edges(child + base) == []


def test_relative_all_under_private_rejected():
    child = _class("private/Child.m", "Child", bases=("Base",))
    base = _class("private/Base.m", "Base")
    assert _matlab_inheritance_edges(child + base) == []


def test_relative_all_under_at_folder_rejected():
    child = _class("@scope/Child.m", "Child", bases=("Base",))
    base = _class("@scope/Base.m", "Base")
    assert _matlab_inheritance_edges(child + base) == []


def test_mixed_absolute_private_ancestor_child_and_relative_base_stay_unmatched():
    child = _class("/x/private/proj/src/Child.m", "Child", bases=("Base",))
    base = _class("src/Base.m", "Base")
    assert _matlab_inheritance_edges(child + base) == []


def test_mixed_spelling_duplicate_siblings_stay_ambiguous():
    child = _class("src/Child.m", "Child", bases=("Base",))
    bases = _class("src/Base.m", "Base") + _class("./src/Base.m", "Base")
    assert _matlab_inheritance_edges(child + bases) == []


@pytest.mark.parametrize(
    ("base_paths", "namespace", "written"),
    [
        (("src/Base.m", "src/@Base/Base.m"), "", "Base"),
        (("one/+pkg/@Base/Base.m", "two/+pkg/Base.m"), "pkg", "pkg.Base"),
    ],
)
def test_class_folder_candidates_preserve_duplicate_ambiguity(base_paths, namespace, written):
    nodes = _class("src/@Child/Child.m", "Child", bases=(written,))
    for path in base_paths:
        nodes += _class(path, "Base", namespace=namespace)
    assert _matlab_inheritance_edges(nodes) == []


@pytest.mark.parametrize(
    ("record", "field", "value"),
    [
        (0, "matlab_file_kind", "script"),
        (0, "matlab_primary_name", "Other"),
        (0, "namespace", "other"),
        (1, "namespace", "other"),
        (1, "scope_chain", ["Owner"]),
        (1, "scope_chain", None),
        (1, "language", "objc"),
    ],
)
def test_uncertain_primary_class_context_is_not_a_target(record, field, value):
    child = _class("Child.m", "Child", bases=("pkg.Base",))
    base = _class("+pkg/Base.m", "Base", namespace="pkg")
    base[record]["metadata"][field] = value
    assert _matlab_inheritance_edges(child + base) == []


def test_missing_file_context_and_filename_declaration_mismatch_fail_closed():
    child = _class("Child.m", "Child", bases=("Base",))
    base = _class("Base.m", "Base")
    assert _matlab_inheritance_edges(child + base[1:]) == []
    assert _matlab_inheritance_edges(child + _class("Base.m", "Other")) == []
    assert _matlab_inheritance_edges(child + _class("Other.m", "Base")) == []


@pytest.mark.parametrize("duplicate_path", ["two/+pkg/Base.m", "two/+pkg/@Base/Base.m"])
def test_malformed_duplicate_package_root_cannot_make_another_root_unique(duplicate_path):
    nodes = _class("Child.m", "Child", bases=("pkg.Base",))
    nodes += _class("one/+pkg/Base.m", "Base", namespace="pkg")
    nodes += _class(duplicate_path, "Wrong", namespace="pkg")
    assert _matlab_inheritance_edges(nodes) == []


def test_self_inheritance_and_unsupported_or_external_references_stay_metadata():
    nodes = _class(
        "+pkg/Child.m", "Child", namespace="pkg",
        bases=("pkg.Child", "handle", "matlab.mixin.Copyable", "pkg.Base(x)", "pkg..Base", " pkg.Base"),
    )
    nodes[-1]["metadata"]["matlab_superclasses"].extend([
        {"raw": "pkg.Base{T}", "source_location": "L9"},
        {"name": "pkg.Base", "source_location": None},
        {"name": "pkg.Base", "source_location": "L0"},
        {"name": None, "source_location": "L12"},
        None,
    ])
    nodes += _class("+pkg/Base.m", "Base", namespace="pkg")
    original = deepcopy(nodes)
    assert _matlab_inheritance_edges(nodes) == []
    assert nodes == original


def test_external_spelling_can_match_a_real_eligible_repository_class():
    nodes = _class("Child.m", "Child", bases=("handle", "matlab.mixin.Copyable"))
    nodes += _class("handle.m", "handle")
    nodes += _class("+matlab/+mixin/Copyable.m", "Copyable", namespace="matlab.mixin")
    assert [edge["target"] for edge in _matlab_inheritance_edges(nodes)] == [
        "handle.m:class:handle", "+matlab/+mixin/Copyable.m:class:Copyable",
    ]


def test_repository_tags_partition_identical_source_paths_and_namespaces():
    nodes = []
    for repo in (None, "one", "two"):
        nodes += _class("Child.m", "Child", bases=("pkg.Base", "Base"), repo=repo)
        nodes += _class("+pkg/Base.m", "Base", namespace="pkg", repo=repo)
        nodes += _class("Base.m", "Base", repo=repo)
    edges = _matlab_inheritance_edges(nodes)
    assert {(edge["source"], edge["target"]) for edge in edges} == {
        ("Child.m:class:Child", "+pkg/Base.m:class:Base"),
        ("Child.m:class:Child", "Base.m:class:Base"),
        ("one::Child.m:class:Child", "one::+pkg/Base.m:class:Base"),
        ("one::Child.m:class:Child", "one::Base.m:class:Base"),
        ("two::Child.m:class:Child", "two::+pkg/Base.m:class:Base"),
        ("two::Child.m:class:Child", "two::Base.m:class:Base"),
    }
    assert _matlab_inheritance_edges(list(reversed(nodes))) == edges
    assert _matlab_inheritance_edges(nodes[3:] + nodes[:3]) == edges


@pytest.mark.parametrize("base_path", ["Base.m", "@Base/Base.m"])
def test_foreign_repository_and_untagged_candidates_cannot_fill_missing_bases(base_path):
    nodes = _class("@Child/Child.m", "Child", bases=("pkg.Base", "Base"), repo="child")
    nodes += _class(f"+pkg/{base_path}", "Base", namespace="pkg", repo="foreign")
    nodes += _class(base_path, "Base")
    assert _matlab_inheritance_edges(nodes) == []


def test_nonsource_nodes_cannot_supply_class_targets():
    child = _class("Child.m", "Child", bases=("Base",))
    for field, value in (
        ("external", True), ("file_type", "document"), ("id", None),
        ("metadata.kind", "matlab_function"),
    ):
        base = _class("Base.m", "Base")
        if field == "metadata.kind":
            base[-1]["metadata"]["kind"] = value
        else:
            base[-1][field] = value
        assert _matlab_inheritance_edges(child + base) == []


def test_non_file_nodes_cannot_establish_source_context():
    child = _class("Child.m", "Child", bases=("Base",))
    base = _class("Base.m", "Base")
    base[0]["metadata"]["kind"] = "matlab_class"
    assert _matlab_inheritance_edges(child + base) == []
