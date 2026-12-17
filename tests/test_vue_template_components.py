"""Tests for Vue SFC ``<template>`` component usage extraction and Nuxt auto-imports."""
from __future__ import annotations

from pathlib import Path

from graphify.affected import affected_nodes, resolve_seed
from graphify.build import build_from_json
from graphify.extract import _make_id, extract, extract_vue
from graphify.terse import TerseGraph, cmd_callers
import io


def _write(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _extract_repo(tmp_path: Path, files: dict[str, str], *, parallel: bool = False) -> dict:
    paths = [_write(tmp_path / rel, body) for rel, body in files.items()]
    code_paths = [
        p for p in paths
        if p.suffix.lower() in (".vue", ".svelte", ".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")
        and ".nuxt" not in p.parts
        and p.name != "nuxt.config.ts"
        and not p.name.endswith(".d.ts")
    ]
    return extract(code_paths, root=tmp_path, cache_root=tmp_path / "graphify-out", parallel=parallel)


def _call_edges(result: dict) -> list[dict]:
    return [e for e in result.get("edges", []) if e.get("relation") == "calls"]


def _node_by_sf(result: dict) -> dict[str, dict]:
    by_sf: dict[str, dict] = {}
    for n in result.get("nodes", []):
        sf = n.get("source_file", "")
        if sf and n.get("label") == Path(sf).name:
            by_sf[sf] = n
    return by_sf


def test_vue_template_explicit_import_pascal_and_kebab(tmp_path: Path):
    result = _extract_repo(tmp_path, {
        "components/ChildCard.vue": "<template><div>child</div></template>\n",
        "components/LeafBadge.vue": "<template><span>leaf</span></template>\n",
        "App.vue": (
            "<template>\n"
            "  <main>\n"
            "    <ChildCard />\n"
            "    <leaf-badge />\n"
            "    <ChildCard />\n"
            "  </main>\n"
            "</template>\n"
            "<script setup lang=\"ts\">\n"
            "import ChildCard from './components/ChildCard.vue'\n"
            "import LeafBadge from './components/LeafBadge.vue'\n"
            "</script>\n"
        ),
    })
    nodes = _node_by_sf(result)
    app_id = nodes["App.vue"]["id"]
    child_id = nodes["components/ChildCard.vue"]["id"]
    leaf_id = nodes["components/LeafBadge.vue"]["id"]

    calls = {(e["source"], e["target"]): e for e in _call_edges(result)}
    assert (app_id, child_id) in calls
    assert (app_id, leaf_id) in calls
    assert calls[(app_id, child_id)]["confidence"] == "EXTRACTED"
    assert calls[(app_id, child_id)]["source_location"] == "L3"
    assert any(
        ev.get("source_location") == "L5"
        for ev in calls[(app_id, child_id)].get("also_seen", [])
    )
    assert calls[(app_id, leaf_id)]["confidence"] == "EXTRACTED"
    assert calls[(app_id, leaf_id)]["source_location"] == "L4"


def test_vue_template_nested_template_slots_do_not_truncate(tmp_path: Path):
    """Inner <template #slot> / </template> must not close the SFC <template> early."""
    result = _extract_repo(tmp_path, {
        "components/Header.vue": "<template><header /></template>\n",
        "components/Footer.vue": "<template><footer /></template>\n",
        "Page.vue": (
            "<template>\n"
            "  <div>\n"
            "    <template #top>\n"
            "      <Header />\n"
            "    </template>\n"
            "    <template v-if=\"true\">\n"
            "      <Footer />\n"
            "    </template>\n"
            "  </div>\n"
            "</template>\n"
            "<script setup lang=\"ts\">\n"
            "import Header from './components/Header.vue'\n"
            "import Footer from './components/Footer.vue'\n"
            "</script>\n"
        ),
    })
    nodes = _node_by_sf(result)
    page_id = nodes["Page.vue"]["id"]
    calls = {(e["source"], e["target"]) for e in _call_edges(result)}
    assert (page_id, nodes["components/Header.vue"]["id"]) in calls
    assert (page_id, nodes["components/Footer.vue"]["id"]) in calls


def test_vue_template_ignores_comments_mustache_attrs_intrinsic_and_member_tags(tmp_path: Path):
    result = _extract_repo(tmp_path, {
        "components/Ghost.vue": "<template><div /></template>\n",
        "components/Close.vue": "<template><div /></template>\n",
        "components/Comp.vue": "<template><div /></template>\n",
        "components/div.vue": "<template><span /></template>\n",
        "nuxt.config.ts": "export default defineNuxtConfig({})\n",
        "App.vue": (
            "<template>\n"
            "  <!-- <Ghost /> -->\n"
            "  <div :title=\"'<Ghost />'\" v-if=\"a < Ghost\">\n"
            "    <span>{{ count < Ghost ? 'y' : 'n' }}</span>\n"
            "    <svg><linearGradient id=\"g\" /><svg:rect /></svg>\n"
            "    <Icons.Close />\n"
            "    <props.Comp />\n"
            "  </div>\n"
            "</template>\n"
            "<script setup lang=\"ts\">\n"
            "const props = defineProps<{ Comp?: unknown }>()\n"
            "const Icons = {}\n"
            "</script>\n"
        ),
    })
    assert _call_edges(result) == []


def test_vue_template_barrel_and_aliased_imports(tmp_path: Path):
    result = _extract_repo(tmp_path, {
        "components/common/Typography.vue": "<template><p /></template>\n",
        "components/common/TagList.vue": "<template><ul /></template>\n",
        "components/common/index.ts": (
            "export { default as CommonTypography } from './Typography.vue'\n"
            "export { default as CommonTagList } from './TagList.vue'\n"
        ),
        "pages/Home.vue": (
            "<template>\n"
            "  <CommonTypography />\n"
            "  <TagAlias />\n"
            "</template>\n"
            "<script setup lang=\"ts\">\n"
            "import { CommonTypography, CommonTagList as TagAlias } from '../components/common'\n"
            "</script>\n"
        ),
    })
    nodes = _node_by_sf(result)
    home_id = nodes["pages/Home.vue"]["id"]
    calls = {(e["source"], e["target"]): e for e in _call_edges(result)}
    assert (home_id, nodes["components/common/Typography.vue"]["id"]) in calls
    assert (home_id, nodes["components/common/TagList.vue"]["id"]) in calls
    assert calls[(home_id, nodes["components/common/Typography.vue"]["id"])]["confidence"] == "EXTRACTED"


def test_vue_template_async_options_and_ts_component_imports(tmp_path: Path):
    result = _extract_repo(tmp_path, {
        "components/LazyModal.vue": "<template><div /></template>\n",
        "components/Other.vue": "<template><div /></template>\n",
        "components/badges.tsx": "export function CustomBadge() { return <span />; }\n",
        "OptionsHost.vue": (
            "<template>\n"
            "  <LazyModal />\n"
            "  <RenamedOther />\n"
            "  <CustomBadge />\n"
            "</template>\n"
            "<script lang=\"ts\">\n"
            "import { defineAsyncComponent, defineComponent } from 'vue'\n"
            "import Other from './components/Other.vue'\n"
            "import { CustomBadge } from './components/badges'\n"
            "const LazyModal = defineAsyncComponent(() => import('./components/LazyModal.vue'))\n"
            "export default defineComponent({\n"
            "  components: { LazyModal, RenamedOther: Other, CustomBadge },\n"
            "})\n"
            "</script>\n"
        ),
    })
    nodes = _node_by_sf(result)
    host_id = nodes["OptionsHost.vue"]["id"]
    badge_node = next(n for n in result["nodes"] if n["label"] == "CustomBadge()")
    calls = {(e["source"], e["target"]) for e in _call_edges(result)}
    assert (host_id, nodes["components/LazyModal.vue"]["id"]) in calls
    assert (host_id, nodes["components/Other.vue"]["id"]) in calls
    assert (host_id, badge_node["id"]) in calls


def test_nuxt4_auto_imports_by_directory_convention_without_dts(tmp_path: Path):
    result = _extract_repo(tmp_path, {
        "nuxt.config.ts": "export default defineNuxtConfig({ compatibilityDate: '2025-01-01' })\n",
        "app/components/common/Typography.vue": "<template><p /></template>\n",
        "app/components/common/CommonTagList.vue": "<template><ul /></template>\n",
        "app/components/front/project-card/Item.vue": "<template><article /></template>\n",
        "app/components/ui/button/index.vue": "<template><button /></template>\n",
        "app/pages/index.vue": (
            "<template>\n"
            "  <CommonTypography />\n"
            "  <common-tag-list />\n"
            "  <FrontProjectCardItem />\n"
            "  <LazyUiButton />\n"
            "</template>\n"
            "<script setup lang=\"ts\">\n"
            "const x = 1\n"
            "</script>\n"
        ),
    })
    nodes = _node_by_sf(result)
    page_id = nodes["app/pages/index.vue"]["id"]
    calls = {(e["source"], e["target"]): e for e in _call_edges(result)}
    for target_sf in (
        "app/components/common/Typography.vue",
        "app/components/common/CommonTagList.vue",
        "app/components/front/project-card/Item.vue",
        "app/components/ui/button/index.vue",
    ):
        edge = calls.get((page_id, nodes[target_sf]["id"]))
        assert edge is not None, f"missing edge to {target_sf}"
        assert edge["confidence"] == "INFERRED"


def test_nuxt_components_dts_takes_precedence_and_supports_virtual_import(tmp_path: Path):
    result = _extract_repo(tmp_path, {
        "nuxt.config.ts": "export default defineNuxtConfig({})\n",
        ".nuxt/components.d.ts": (
            "export const CommonTypography: typeof import(\"../app/components/common/Typography.vue\")['default']\n"
            "export const LazyCommonTypography: typeof import(\"../app/components/common/Typography.vue\")['default']\n"
            "export const CustomAlias: typeof import(\"../app/components/special/Box.vue\")['default']\n"
            "export const UButton: typeof import(\"../node_modules/@nuxt/ui/Button.vue\")['default']\n"
        ),
        "app/components/common/Typography.vue": "<template><p /></template>\n",
        "app/components/special/Box.vue": "<template><div /></template>\n",
        "app/pages/about.vue": (
            "<template>\n"
            "  <CommonTypography />\n"
            "  <CustomAlias />\n"
            "  <UButton />\n"
            "</template>\n"
            "<script setup lang=\"ts\">\n"
            "import { CustomAlias } from '#components'\n"
            "</script>\n"
        ),
    })
    nodes = _node_by_sf(result)
    about_id = nodes["app/pages/about.vue"]["id"]
    calls = {(e["source"], e["target"]): e for e in _call_edges(result)}
    assert calls[(about_id, nodes["app/components/common/Typography.vue"]["id"])]["confidence"] == "INFERRED"
    assert calls[(about_id, nodes["app/components/special/Box.vue"]["id"])]["confidence"] == "EXTRACTED"


def test_nuxt_config_path_prefix_false_and_ambiguity_fail_closed(tmp_path: Path):
    result = _extract_repo(tmp_path, {
        "nuxt.config.ts": (
            "export default defineNuxtConfig({\n"
            "  components: [\n"
            "    { path: '~/components/common', pathPrefix: false },\n"
            "    '~/components',\n"
            "  ],\n"
            "})\n"
        ),
        "app/components/common/Typography.vue": "<template><p /></template>\n",
        "app/components/common/a/Card.vue": "<template><div /></template>\n",
        "app/components/common/b/Card.vue": "<template><div /></template>\n",
        "app/components/front/Item.vue": "<template><div /></template>\n",
        "app/pages/index.vue": (
            "<template>\n"
            "  <Typography />\n"
            "  <CommonTypography />\n"
            "  <FrontItem />\n"
            "  <Card />\n"
            "</template>\n"
        ),
    })
    nodes = _node_by_sf(result)
    page_id = nodes["app/pages/index.vue"]["id"]
    calls = {(e["source"], e["target"]): e for e in _call_edges(result)}
    assert (page_id, nodes["app/components/common/Typography.vue"]["id"]) in calls
    # Only `<Typography />` (L2) resolved under `pathPrefix: false`; `<CommonTypography />` (L3) did not.
    assert calls[(page_id, nodes["app/components/common/Typography.vue"]["id"])]["source_location"] == "L2"
    assert not calls[(page_id, nodes["app/components/common/Typography.vue"]["id"])].get("also_seen")
    assert (page_id, nodes["app/components/front/Item.vue"]["id"]) in calls
    # Ambiguous <Card /> (matches both common/a/Card.vue and common/b/Card.vue) must fail closed
    assert (page_id, nodes["app/components/common/a/Card.vue"]["id"]) not in calls
    assert (page_id, nodes["app/components/common/b/Card.vue"]["id"]) not in calls


def test_type_only_import_does_not_mask_template_call_in_build_and_callers(tmp_path: Path):
    """Reproduction of #3854-for-Vue: `import type { Props }` + `<CommonTypography>`."""
    result = _extract_repo(tmp_path, {
        "nuxt.config.ts": "export default defineNuxtConfig({})\n",
        "app/components/common/Typography.vue": (
            "<template><p><slot /></p></template>\n"
            "<script setup lang=\"ts\">\n"
            "export interface Props { variant?: string }\n"
            "defineProps<Props>()\n"
            "</script>\n"
        ),
        "app/pages/index.vue": (
            "<template>\n"
            "  <CommonTypography variant=\"h1\">Hi</CommonTypography>\n"
            "</template>\n"
            "<script setup lang=\"ts\">\n"
            "import type { Props } from '../components/common/Typography.vue'\n"
            "const cfg: Props = { variant: 'h1' }\n"
            "</script>\n"
        ),
    })
    G = build_from_json(result, root=tmp_path)
    nodes = _node_by_sf(result)
    page_id = nodes["app/pages/index.vue"]["id"]
    typo_id = nodes["app/components/common/Typography.vue"]["id"]

    # Built graph must keep the runtime `calls` edge rather than overwriting with type_only imports_from
    assert G.has_edge(page_id, typo_id)
    assert G[page_id][typo_id]["relation"] == "calls"

    # Blast radius (`affected_nodes`) reaches index.vue from Typography.vue
    seed = resolve_seed(G, "app/components/common/Typography.vue", root=tmp_path)
    assert seed == typo_id
    hits = affected_nodes(G, seed)
    assert any(h.node_id == page_id for h in hits)

    # `terse.cmd_callers` sees index.vue as a caller of Typography.vue
    raw_graph = {
        "nodes": [{"id": n, **d} for n, d in G.nodes(data=True)],
        "links": [{"source": u, "target": v, **d} for u, v, d in G.edges(data=True)],
    }
    tg = TerseGraph(raw_graph, tmp_path)
    out, err = io.StringIO(), io.StringIO()
    rc = cmd_callers(tg, "Typography.vue", 1, out, err)
    assert rc == 0
    assert "app/pages/index.vue:2" in out.getvalue()


def test_external_import_shadows_nuxt_auto_import(tmp_path: Path):
    result = _extract_repo(tmp_path, {
        "nuxt.config.ts": "export default defineNuxtConfig({})\n",
        "app/components/Button.vue": "<template><button /></template>\n",
        "app/pages/index.vue": (
            "<template><Button /></template>\n"
            "<script setup lang=\"ts\">\n"
            "import { Button } from 'primevue/button'\n"
            "</script>\n"
        ),
    })
    assert _call_edges(result) == []


def test_non_nuxt_vue_project_does_not_guess_unimported_components(tmp_path: Path):
    result = _extract_repo(tmp_path, {
        "src/components/common/Typography.vue": "<template><p /></template>\n",
        "src/App.vue": "<template><CommonTypography /></template>\n",
    })
    assert _call_edges(result) == []


def test_incremental_extract_resolves_to_unchanged_context_vue_component(tmp_path: Path):
    full = _extract_repo(tmp_path, {
        "nuxt.config.ts": "export default defineNuxtConfig({})\n",
        "app/components/common/Typography.vue": "<template><p /></template>\n",
        "app/pages/index.vue": "<template><CommonTypography /></template>\n",
    })
    typo_node = dict(_node_by_sf(full)["app/components/common/Typography.vue"])
    typo_node["source_file"] = "app/components/common/Typography.vue"
    page_path = tmp_path / "app/pages/index.vue"
    incremental = extract(
        [page_path],
        root=tmp_path,
        cache_root=tmp_path / "graphify-out",
        parallel=False,
        resolution_context_nodes=[typo_node],
    )
    page_id = _node_by_sf(incremental)["app/pages/index.vue"]["id"]
    calls = {(e["source"], e["target"]) for e in _call_edges(incremental)}
    assert (page_id, typo_node["id"]) in calls


def test_parallel_vue_extraction_handles_template_calls(tmp_path: Path):
    files = {
        "nuxt.config.ts": "export default defineNuxtConfig({})\n",
        "app/components/common/Typography.vue": "<template><p /></template>\n",
    }
    for i in range(16):
        files[f"app/pages/page_{i}.vue"] = (
            f"<template><CommonTypography /></template>\n"
            f"<script setup lang=\"ts\">const idx = {i}</script>\n"
        )
    result = _extract_repo(tmp_path, files, parallel=True)
    nodes = _node_by_sf(result)
    typo_id = nodes["app/components/common/Typography.vue"]["id"]
    calls = {(e["source"], e["target"]) for e in _call_edges(result)}
    for i in range(16):
        assert (nodes[f"app/pages/page_{i}.vue"]["id"], typo_id) in calls


def test_extract_vue_standalone_emits_direct_import_call(tmp_path: Path):
    _write(tmp_path / "Child.vue", "<template><span /></template>\n")
    parent = _write(
        tmp_path / "Parent.vue",
        "<template><Child /></template>\n"
        "<script setup lang=\"ts\">import Child from './Child.vue'</script>\n",
    )
    result = extract_vue(parent)
    calls = [e for e in result["edges"] if e.get("relation") == "calls"]
    assert len(calls) == 1
    assert calls[0]["target"] == _make_id(str(tmp_path / "Child.vue"))
    assert calls[0]["source_location"] == "L1"


def test_vue_template_local_script_component_and_nuxt_ui_clustering(tmp_path: Path):
    from graphify.cluster import cluster

    result = _extract_repo(tmp_path, {
        "nuxt.config.ts": "export default defineNuxtConfig({})\n",
        "app/components/common/Typography.vue": "<template><p /></template>\n",
        "app/components/common/TagList.vue": "<template><CommonTypography /></template>\n",
        "app/components/common/Description.vue": "<template><CommonTypography /></template>\n",
        "app/pages/index.vue": (
            "<template>\n"
            "  <CommonTagList />\n"
            "  <CommonDescription />\n"
            "  <LocalPill />\n"
            "</template>\n"
            "<script setup lang=\"ts\">\n"
            "function LocalPill() { return null }\n"
            "</script>\n"
        ),
    })
    nodes = _node_by_sf(result)
    page_id = nodes["app/pages/index.vue"]["id"]
    local_pill = next(n for n in result["nodes"] if n["label"] == "LocalPill()")
    calls = {(e["source"], e["target"]) for e in _call_edges(result)}
    assert (page_id, local_pill["id"]) in calls

    import networkx as nx

    G = build_from_json(result, root=tmp_path)
    assert nx.number_connected_components(G) == 1
    communities = cluster(G)
    typo_id = nodes["app/components/common/Typography.vue"]["id"]
    # Connected UI components form a real community instead of floating as singletons
    typo_comm = next(cid for cid, members in communities.items() if typo_id in members)
    assert nodes["app/components/common/TagList.vue"]["id"] in communities[typo_comm]
    assert nodes["app/components/common/Description.vue"]["id"] in communities[typo_comm]


def test_vue_alias_import_does_not_escape_repo_boundary_to_outer_nuxt_project(tmp_path: Path):
    """Nuxt alias fallback (`~/...`, `@/...`) must stop at the repo root boundary."""
    _write(tmp_path / "nuxt.config.ts", "export default defineNuxtConfig({})\n")
    _write(tmp_path / "app/components/OuterComp.vue", "<template><div /></template>\n")
    inner_repo = tmp_path / "repo"
    app_vue = _write(
        inner_repo / "App.vue",
        "<template><OuterComp /></template>\n"
        "<script setup lang=\"ts\">\n"
        "import OuterComp from '~/components/OuterComp.vue'\n"
        "</script>\n",
    )

    inner_result = extract(
        [app_vue],
        root=inner_repo,
        cache_root=inner_repo / "graphify-out",
        parallel=False,
    )
    assert _call_edges(inner_result) == []

    # Positive control: when the outer Nuxt root IS the repo root, `~/...` resolves.
    outer_result = _extract_repo(tmp_path, {
        "nuxt.config.ts": "export default defineNuxtConfig({})\n",
        "app/components/OuterComp.vue": "<template><div /></template>\n",
        "repo/App.vue": (
            "<template><OuterComp /></template>\n"
            "<script setup lang=\"ts\">\n"
            "import OuterComp from '~/components/OuterComp.vue'\n"
            "</script>\n"
        ),
    })
    nodes = _node_by_sf(outer_result)
    assert any(
        e["source"] == nodes["repo/App.vue"]["id"]
        and e["target"] == nodes["app/components/OuterComp.vue"]["id"]
        for e in _call_edges(outer_result)
    )


def test_destructuring_default_rhs_does_not_shadow_nuxt_auto_import(tmp_path: Path):
    """Identifiers on the RHS default of destructuring patterns must not shadow components."""
    result = _extract_repo(tmp_path, {
        "nuxt.config.ts": "export default defineNuxtConfig({})\n",
        "app/components/CommonBadge.vue": "<template><span /></template>\n",
        "app/components/DefaultTag.vue": "<template><span /></template>\n",
        "app/components/ShadowedCard.vue": "<template><div /></template>\n",
        "app/pages/index.vue": (
            "<template>\n"
            "  <CommonBadge />\n"
            "  <DefaultTag />\n"
            "  <ShadowedCard />\n"
            "</template>\n"
            "<script setup lang=\"ts\">\n"
            "const { label: localLabel = CommonBadge, card: ShadowedCard } = {} as Record<string, unknown>\n"
            "const [first = DefaultTag] = [] as unknown[]\n"
            "</script>\n"
        ),
    })
    nodes = _node_by_sf(result)
    page_id = nodes["app/pages/index.vue"]["id"]
    calls = {(e["source"], e["target"]) for e in _call_edges(result)}
    assert (page_id, nodes["app/components/CommonBadge.vue"]["id"]) in calls
    assert (page_id, nodes["app/components/DefaultTag.vue"]["id"]) in calls
    # Real destructured target `ShadowedCard` must still shadow the Nuxt component.
    assert (page_id, nodes["app/components/ShadowedCard.vue"]["id"]) not in calls


def test_extensionless_js_and_svelte_take_precedence_over_vue_sibling(tmp_path: Path):
    """Adding .vue to _JS_RESOLVE_EXTS must not steal extensionless .js or .svelte imports."""
    js_dir = tmp_path / "js_case"
    result_js = _extract_repo(js_dir, {
        "name.js": "export default function name() {}\n",
        "name.vue": "<template><div /></template>\n",
        "caller.ts": "import x from './name'\nexport const v = x\n",
    })
    js_nodes = _node_by_sf(result_js)
    js_imports = {
        (e["source"], e["target"])
        for e in result_js["edges"]
        if e.get("relation") == "imports_from"
    }
    assert (js_nodes["caller.ts"]["id"], js_nodes["name.js"]["id"]) in js_imports
    assert (js_nodes["caller.ts"]["id"], js_nodes["name.vue"]["id"]) not in js_imports

    sv_dir = tmp_path / "svelte_case"
    result_sv = _extract_repo(sv_dir, {
        "Widget.svelte": "<p>svelte</p>\n",
        "Widget.vue": "<template><p>vue</p></template>\n",
        "Host.ts": "import Widget from './Widget'\nexport const w = Widget\n",
    })
    sv_nodes = _node_by_sf(result_sv)
    sv_imports = {
        (e["source"], e["target"])
        for e in result_sv["edges"]
        if e.get("relation") == "imports_from"
    }
    assert (sv_nodes["Host.ts"]["id"], sv_nodes["Widget.svelte"]["id"]) in sv_imports
    assert (sv_nodes["Host.ts"]["id"], sv_nodes["Widget.vue"]["id"]) not in sv_imports
