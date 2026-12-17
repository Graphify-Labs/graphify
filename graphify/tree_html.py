"""tree_html — emit a D3 v7 collapsible-tree HTML view of a graph.

A self-contained printable / browseable tree-of-modules view
intended to complement the existing force-directed ``graph.html``.
Key visual elements:

  * Expand-all / collapse-all / reset-view buttons.
  * Multi-line label wrapping (``wrapText``) with separately-coloured
    name and descendant-count.
  * Depth-based colour palette (top-level directories get distinct
    accent colours; deeper levels follow a level-specific palette).
  * Click-to-toggle subtree.

Tree-data shape:

    {
      "name": "<root label>",
      "total_count": <int>,
      "children": [ { "name", "total_count", "children": [...] }, ... ]
    }

CLI: ``graphify tree [--graph PATH] [--output HTML] [--root PATH]
[--max-children N] [--label NAME]``.

Implementation notes:
  - ``total_count`` is the descendant leaf count, so collapsed nodes
    can show ``(Total Count: 95)`` without needing the children loaded.
  - ``--max-children`` (default 200) caps how many children render
    under any one node; a synthetic ``(+N more)`` leaf appears when the
    cap fires so very wide directories stay usable.
  - The first-level palette is auto-populated from the live top-level
    directories so each gets a stable accent colour.
"""

from __future__ import annotations

import html as _html
import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from graphify.html_theme import (
    THEME_CSS_VARS,
    THEME_INIT_SCRIPT,
    THEME_TOGGLE_CSS,
    THEME_TOGGLE_HTML,
    THEME_TOGGLE_JS,
)

DEFAULT_MAX_CHILDREN = 200


# ── Tree builder (filesystem hierarchy → JSON) ──────────────────


def _common_root(paths: List[str]) -> str:
    if not paths:
        return ""
    parts = [Path(p).parent.parts for p in paths if isinstance(p, str) and p]
    if not parts:
        return ""
    common = parts[0]
    for p in parts[1:]:
        i = 0
        while i < len(common) and i < len(p) and common[i] == p[i]:
            i += 1
        common = common[:i]
    return str(Path(*common)) if common else ""


def _make_truncation_leaf(
    extra: int, total_count: Optional[int] = None,
) -> Dict[str, Any]:
    return {
        "name": f"(+{extra} more)",
        "total_count": extra if total_count is None else total_count,
        "children": [],
    }


def _attach_files(
    file_nodes: List[Dict[str, Any]],
    *,
    root: str,
    max_children: int,
    label: Optional[str],
    directory_ids: set[int],
) -> "tuple[Dict[str, Any], int, Dict[str, List[Dict[str, Any]]]]":
    """Build one directory tree from ``file_nodes`` (all carry ``source_file``).

    Returns ``(root_node, matched_files, by_file)``. ``matched_files`` counts
    the files that sit under ``root``; files outside it attach flat to the
    root. Each call owns its own ``dir_index``, so two calls never share
    directory nodes even when their relative paths are identical.
    """
    root_path = Path(root)

    by_file: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for n in file_nodes:
        if not isinstance(n, dict):
            continue
        src_val = n.get("source_file")
        if isinstance(src_val, str) and src_val.strip():
            by_file[src_val.strip()].append(n)

    # Build dir tree.
    dir_index: Dict[str, Dict[str, Any]] = {}
    label_root = label or root_path.name or root or "/"
    root_node: Dict[str, Any] = {
        "name": label_root, "total_count": 0, "children": [],
    }
    dir_index[str(root_path)] = root_node
    directory_ids.add(id(root_node))

    def _ensure_dir(abs_path: Path) -> Dict[str, Any]:
        key = str(abs_path)
        if key in dir_index:
            return dir_index[key]
        if abs_path == abs_path.parent:
            return root_node
        parent = (_ensure_dir(abs_path.parent)
                  if abs_path.parent != abs_path else root_node)
        node = {"name": abs_path.name, "total_count": 0, "children": []}
        dir_index[key] = node
        directory_ids.add(id(node))
        parent["children"].append(node)
        return node

    matched_files = 0
    for src_file, syms in sorted(by_file.items()):
        src_path = Path(src_file)
        try:
            rel = src_path.relative_to(root_path)
            parent_path = (root_path / rel).parent
            matched_files += 1
        except ValueError:
            parent_path = root_path
        parent_dir = _ensure_dir(parent_path)

        # File node — children are the symbols.
        sym_children: List[Dict[str, Any]] = []
        for n in syms:
            raw_label = n.get("label")
            if raw_label is None:
                raw_label = n.get("id")
            label = str(raw_label) if raw_label is not None else "?"
            # Skip the redundant file-name node graphify emits (bare basename or
            # the directory-qualified form from the #2032 disambiguation pass).
            if n.get("file_type") == "code":
                from graphify.build import _is_file_node_label
                if _is_file_node_label(label, src_file):
                    continue
            sym_children.append({
                "name": label,
                "total_count": 1,
                "children": [],
            })
        # Sort: code symbols first by name, then anything else.
        sym_children.sort(key=lambda c: (
            c["name"].startswith("_"),
            c["name"].lower(),
        ))
        if len(sym_children) > max_children:
            extra = len(sym_children) - max_children
            sym_children = sym_children[:max_children] + [
                _make_truncation_leaf(extra),
            ]
        file_node = {
            "name": src_path.name,
            "total_count": len(sym_children) or 1,
            "children": sym_children,
        }
        parent_dir["children"].append(file_node)

    return root_node, matched_files, by_file


_NO_REPO_LABEL = "(no repo)"


def _repo_groups(
    file_nodes: List[Dict[str, Any]],
) -> "tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]]]":
    """Split nodes into ``({repo tag: nodes}, untagged nodes)``.

    The tag is the ``repo`` attribute set by ``merge-graphs`` / ``global add``.
    Untagged nodes are returned separately so they never count as a repo: only
    real tags decide whether a graph is treated as a merged one.
    """
    groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    untagged: List[Dict[str, Any]] = []
    for n in file_nodes:
        tag = n.get("repo")
        if isinstance(tag, str) and tag:
            groups[tag].append(n)
        else:
            untagged.append(n)
    return groups, untagged


def build_tree(
    graph: Dict[str, Any],
    *,
    root: Optional[str] = None,
    max_children: int = DEFAULT_MAX_CHILDREN,
    project_label: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a ``{name, total_count, children}`` hierarchy.

    Each leaf is either a code symbol (class / top-level function) or
    a synthetic "(+N more)" placeholder for truncated wide directories.
    Each interior node carries the full descendant leaf count, including
    entries hidden by ``max_children``. Directory omission labels count hidden
    immediate entries; their totals count all leaves behind those entries.

    A graph whose nodes carry two or more distinct ``repo`` tags (a
    ``merge-graphs`` / ``global add`` result) gets one top-level root per
    repo, each with its own directory tree, so identical repo-relative paths
    in different repos stay separate. Graphs with fewer than two tags are
    built exactly as before.

    Raises ``ValueError`` for negative ``max_children`` or when an explicit
    ``root`` matches none of the
    graph's ``source_file`` paths — every file would silently attach flat
    to the root and the hierarchy would be lost (#2534).
    """
    if max_children < 0:
        raise ValueError("--max-children must be nonnegative")
    directory_ids: set[int] = set()
    raw_nodes = graph.get("nodes", []) if isinstance(graph, dict) else []
    nodes: List[Dict[str, Any]] = [
        n for n in (raw_nodes if isinstance(raw_nodes, list) else [])
        if isinstance(n, dict)
    ]
    for n in nodes:
        raw_src = n.get("source_file")
        if not isinstance(raw_src, str) or not raw_src.strip():
            # Same alias order as build._fold_node_aliases (`src` last), so a node
            # carrying two conflicting aliases resolves to the identical
            # source_file in the built graph and in this viewer.
            for alias in ("file", "path", "filepath", "src"):
                val = n.get(alias)
                if isinstance(val, str) and val.strip():
                    n["source_file"] = n.pop(alias).strip()
                    break
    file_nodes = [
        n for n in nodes
        if isinstance(n.get("source_file"), str) and n["source_file"].strip()
    ]
    if not file_nodes:
        return {"name": "(empty graph)", "total_count": 0, "children": []}

    explicit_root = root is not None
    groups, untagged = _repo_groups(file_nodes)

    if len(groups) < 2:
        # Zero or one real repo tag: not a merged graph. Every node, tagged or
        # not, goes through the original single-root path.
        if root is None:
            root = _common_root([n["source_file"] for n in file_nodes])
        root_node, matched_files, by_file = _attach_files(
            file_nodes, root=root, max_children=max_children,
            label=project_label, directory_ids=directory_ids,
        )
        total_matched, total_files = matched_files, len(by_file)
        sample = min(by_file)
    else:
        root_node = {
            "name": project_label or "(merged graph)",
            "total_count": 0,
            "children": [],
        }
        directory_ids.add(id(root_node))
        total_matched = total_files = 0
        sample = ""
        ordered = sorted(groups.items())
        if untagged:
            # Kept visible, but only once two real tags made this a merged graph.
            ordered.append((_NO_REPO_LABEL, untagged))
        for tag, group in ordered:
            paths = [n["source_file"] for n in group]
            if root is not None:
                group_root = root
            elif all(not Path(p).is_absolute() for p in paths):
                # repo-relative paths: keep the full directory hierarchy
                group_root = ""
            else:
                group_root = _common_root(paths)
            repo_node, matched, by_file = _attach_files(
                group, root=group_root, max_children=max_children, label=tag,
                directory_ids=directory_ids,
            )
            root_node["children"].append(repo_node)
            total_matched += matched
            total_files += len(by_file)
            sample = sample or min(by_file)

    # An explicit --root that matches NOTHING would silently flatten the whole
    # hierarchy (every file attaches to the root); the common case is passing an
    # absolute checkout path while source_file is stored repo-relative (#2534).
    # A PARTIAL match stays fine — files outside the root legitimately attach flat.
    if explicit_root and total_matched == 0:
        raise ValueError(
            f"--root {root} matched 0 of {total_files} source files "
            f"(source_file paths are stored repo-relative, e.g. {sample!r})"
        )

    # Sort each dir's children + propagate total_count up.
    def _finalise(d: Dict[str, Any]) -> int:
        kids = d.get("children") or []
        kids.sort(key=lambda c: (
            0 if (c.get("children") and len(c["children"]) > 0) else 1,
            c["name"].lower(),
        ))
        if not kids:
            return d.get("total_count") or 1
        child_totals = [_finalise(c) for c in kids]
        d["total_count"] = sum(child_totals) or 1
        if id(d) in directory_ids and len(kids) > max_children:
            d["children"] = kids[:max_children] + [
                _make_truncation_leaf(
                    len(kids) - max_children, sum(child_totals[max_children:]),
                ),
            ]
        return d["total_count"]

    _finalise(root_node)
    return root_node


# ── HTML emitter (single-data-blob substitution) ──────────────────


# Depth palette (themeable via CSS custom properties).
#
# Every tree node/link colour is a (fill, stroke, collapsed-fill) triple that
# lives in a --tree-* CSS variable, so a Light/Dark switch recolours the whole
# tree without a redraw (#5358). The light triples are the values the tree
# shipped before theming and must not change; the dark triples keep each light
# hue and lift its lightness so fills stay >= 2:1 and strokes >= 3:1 against the
# dark --panel, where the light-tuned values (#333333 links, #4A4A4A root) had
# dropped to ~1.5:1 and were effectively invisible.

TREE_PHASE_ROOT = ("#4A4A4A", "#333333", "#6C757D")
TREE_PHASE_ROOT_DARK = ("#6B6B6B", "#9E9E9E", "#C8CBD0")
TREE_PHASE_DEFAULT = ("#BDC3C7", "#95A5A6", "#ECF0F1")
TREE_PHASE_DEFAULT_DARK = ("#626974", "#969CA7", "#C5D0D3")

# Depth-keyed palettes ("2".."6", plus "default" for deeper levels).
TREE_LEVEL_PALETTE = {
    "2": ("#6ab04c", "#508a38", "#a3d391"),
    "3": ("#f0932b", "#d0730f", "#f6c07e"),
    "4": ("#be2edd", "#a01cb3", "#e08bf2"),
    "5": ("#00a8ff", "#007ac1", "#74d2ff"),
    "6": ("#e55039", "#c23620", "#f09a8d"),
    "default": ("#747d8c", "#57606f", "#a4b0be"),
}
TREE_LEVEL_PALETTE_DARK = {
    "2": ("#5B9343", "#8EC577", "#C3E1B7"),
    "3": ("#C37013", "#EEA14E", "#F6D0A2"),
    "4": ("#9A22B4", "#D05BE1", "#E5A5F3"),
    "5": ("#058BD1", "#42B6FA", "#9CDDFC"),
    "6": ("#B9321D", "#E06E5C", "#F1B1A7"),
    "default": ("#616975", "#939BA9", "#C4CBD4"),
}

# Colours for depth-1 directories, cycled by index; every top-level dir gets a
# stable, distinguishable hue.
TREE_DIR_PALETTE = [
    ("#3498DB", "#2980B9", "#AED6F1"), ("#2ECC71", "#27AE60", "#A9DFBF"),
    ("#E74C3C", "#C0392B", "#F5B7B1"), ("#9B59B6", "#8E44AD", "#D7BDE2"),
    ("#F39C12", "#D68910", "#FAD7A0"), ("#1ABC9C", "#117864", "#A2D9CE"),
    ("#34495E", "#1B2631", "#ABB2B9"), ("#E67E22", "#BA4A00", "#F5CBA7"),
    ("#16A085", "#0E6655", "#A2D9CE"), ("#D35400", "#A04000", "#EDBB99"),
    ("#7F8C8D", "#566573", "#D5DBDB"), ("#C0392B", "#7B241C", "#F5B7B1"),
    ("#2E86C1", "#1B4F72", "#A9CCE3"), ("#28B463", "#196F3D", "#A9DFBF"),
    ("#AF7AC5", "#6C3483", "#D2B4DE"),
]
TREE_DIR_PALETTE_DARK = [
    ("#2479B2", "#63AAD9", "#AAD3EE"), ("#2BAB61", "#64D895", "#B6E2C8"),
    ("#BB2B1C", "#D86F64", "#F1ADA7"), ("#7C4493", "#AF76C6", "#D4B9DF"),
    ("#C7800F", "#EDB04F", "#F8D6A0"), ("#1EB89A", "#59E3C8", "#B8E0D8"),
    ("#4E6B88", "#839EB9", "#C7CBD1"), ("#BC661A", "#FA8B42", "#F3C9A5"),
    ("#1EB89A", "#58E4C9", "#B8E0D8"), ("#D15605", "#FA8C42", "#EEC6AA"),
    ("#656A71", "#919FAB", "#C8CBD0"), ("#AC372B", "#D86E64", "#F1ADA7"),
    ("#2D77AA", "#65A9D7", "#B3D1E5"), ("#2AAC61", "#64D895", "#B6E2C8"),
    ("#7C4393", "#AF76C6", "#D4B9DF"),
]

_TREE_COLOR_KINDS = ("fill", "stroke", "collapsed")


def tree_palette_names(dark: bool):
    """Yield (CSS-variable base name, colour triple) for every tree colour."""
    yield "root", (TREE_PHASE_ROOT_DARK if dark else TREE_PHASE_ROOT)
    yield "phase-default", (
        TREE_PHASE_DEFAULT_DARK if dark else TREE_PHASE_DEFAULT
    )
    dirs = TREE_DIR_PALETTE_DARK if dark else TREE_DIR_PALETTE
    for i, triple in enumerate(dirs):
        yield f"l1-{i}", triple
    levels = TREE_LEVEL_PALETTE_DARK if dark else TREE_LEVEL_PALETTE
    for level, triple in levels.items():
        yield ("dx" if level == "default" else f"d{level}"), triple


def tree_palette_css(dark: bool) -> str:
    """Render the --tree-* variable block for one theme."""
    lines = []
    for name, triple in tree_palette_names(dark):
        decls = " ".join(
            f"--tree-{name}-{kind}: {value};"
            for kind, value in zip(_TREE_COLOR_KINDS, triple)
        )
        lines.append("      " + decls)
    return "\n".join(lines)


def tree_palette_index() -> Dict[str, Any]:
    """Describe to the client where each node/link colour lives.

    Values are the full custom-property prefixes (``--tree-…``) so the client
    only appends ``-fill``/``-stroke``/``-collapsed`` and cannot drift from the
    names ``tree_palette_css`` emits.
    """
    return {
        "root": "--tree-root",
        "phaseDefault": "--tree-phase-default",
        "dirs": [f"--tree-l1-{i}" for i in range(len(TREE_DIR_PALETTE))],
        "levels": {
            **{k: f"--tree-d{k}" for k in TREE_LEVEL_PALETTE if k != "default"},
            "default": "--tree-dx",
        },
    }


# We emit a Python f-string with literal CSS/JS braces escaped as {{ }}.
_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>{title}</title>
  {theme_init_script}
  <style>
{theme_css_vars}
    :root {{
      --tree-count: #6ba6e8;
{tree_palette_dark}
    }}
    [data-theme="light"] {{
      --tree-count: #0056b3;
{tree_palette_light}
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      margin: 0;
      padding: 0;
      background: var(--bg);
      color: var(--text);
    }}
    h1 {{
      margin: 20px 0 0 24px;
      font-size: 2.2rem;
      font-weight: bold;
      color: var(--text);
    }}
    .controls {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin: 20px 24px 15px 24px;
      gap: 12px;
      flex-wrap: wrap;
    }}
    .action-buttons {{
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
    }}
    button {{
      padding: 6px 14px;
      background: var(--panel);
      color: var(--text-2);
      border: 1px solid var(--input-border);
      border-radius: 4px;
      font-size: 12px;
      font-family: inherit;
      cursor: pointer;
      transition: background 0.15s ease, color 0.15s ease, border-color 0.15s ease;
    }}
    button:hover {{
      color: var(--text);
      border-color: var(--text-2);
    }}
    #theme-wrap {{
      display: inline-flex;
      gap: 4px;
    }}
    #theme-wrap button {{
      padding: 5px 12px;
      font-size: 11px;
    }}
{theme_toggle_css}
    #theme-wrap button:hover {{
      border-color: var(--text-2);
    }}
    #tree-container {{
      width: calc(100vw - 48px); /* Adjust for body margin/padding */
      height: 85vh;
      overflow: auto;
      border-radius: 8px;
      background: var(--panel);
      margin-left: 24px;
      margin-right: 24px;
      box-shadow: 0 4px 12px rgba(0,0,0,0.15);
      border: 1px solid var(--border);
    }}
    svg {{
      background: var(--panel);
      border-radius: 8px;
      display: block; /* Important for D3 */
    }}
    .node circle {{
      stroke-width: 2.5px;
    }}
    .node text {{ /* Base style for the <text> container */
      font: 13px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      paint-order: stroke fill; /* Ensures text is readable over lines */
      stroke: var(--panel); /* Halo matching container background */
      stroke-width: 3px; /* Halo thickness */
      stroke-linejoin: round;
      stroke-opacity: 0.85; /* Halo opacity */
      fill: var(--text);
    }}
    .link {{
      fill: none;
      stroke-opacity: 0.7;
      stroke-width: 2px;
    }}
  </style>
</head>
<body>
  <h1>{header}</h1>
  <div class="controls">
    <div class="action-buttons">
      <button onclick="expandAll()">Expand All</button>
      <button onclick="collapseAll()">Collapse All</button>
      <button onclick="resetView()">Reset View</button>
    </div>
    {theme_toggle_html}
  </div>
  <div id="tree-container">
    <svg id="tree-svg" width="{svg_width}" height="{svg_height}"></svg>
  </div>

  <script src="https://d3js.org/d3.v7.min.js"></script>
  <script>
    const initialJsonData = {data_json};

    function transformData(jsonData) {{
        // Helper function to recursively build the children structure
        function processNode(node, parentL1StageName) {{
            let displayName = node.name;
            // Append total_count if it exists and is not already in the name
            if (node.total_count !== undefined) {{
                if (!/\(Total Count: \d+\)$/.test(displayName)) {{
                    displayName += ` (Total Count: ${{node.total_count}})`;
                }}
            }}

            const newNode = {{ name: displayName }};

            if (parentL1StageName === "Root") {{
                 newNode.originalStageName = node.name;
            }} else {{
                newNode.originalStageName = parentL1StageName;
            }}

            if (node.children && node.children.length > 0) {{
                const stageNameToPass = (parentL1StageName === "Root") ? node.name : parentL1StageName;
                newNode.children = node.children.map(child => processNode(child, stageNameToPass));
            }}

            return newNode;
        }}

        let rootDisplayName = jsonData.name;
        if (jsonData.total_count !== undefined && !/\(Total Count: \d+\)$/.test(rootDisplayName)) {{
            rootDisplayName += ` (Total Count: ${{jsonData.total_count}})`;
        }}

        return {{
            name: rootDisplayName,
            originalStageName: "Root",
            children: (jsonData.children || []).map(child => processNode(child, "Root"))
        }};
    }}

    const treeData = transformData(initialJsonData);

    // Colours are --tree-* CSS variables (emitted in <style>), so a theme
    // switch recolours nodes and links without a redraw (#5358).
    const TREE_PALETTE = {tree_palette_index};
    const treeColor = (name) => ({{ fill: "var(" + name + "-fill)",
                                    stroke: "var(" + name + "-stroke)",
                                    collapsedFill: "var(" + name + "-collapsed)" }});
    // Auto-populated phaseColors: every depth-1 child of the root gets
    // a stable colour from a bigger palette so all top-level dirs are
    // distinguishable.
    const phaseColors = {{ "Root": treeColor(TREE_PALETTE.root),
                          "Default": treeColor(TREE_PALETTE.phaseDefault) }};
    (initialJsonData.children || []).forEach((c, i) => {{
      const name = TREE_PALETTE.dirs[i % TREE_PALETTE.dirs.length];
      phaseColors[c.name] = treeColor(name);
    }});

    const levelSpecificPalettes = {{ 0: treeColor(TREE_PALETTE.root) }};
    Object.keys(TREE_PALETTE.levels).forEach(level => {{
      levelSpecificPalettes[level] = treeColor(TREE_PALETTE.levels[level]);
    }});

    const svgElement = d3.select("#tree-svg");
    const initialSvgWidth = +svgElement.attr("width");
    const initialSvgHeight = +svgElement.attr("height");
    const margin = {{ top: 40, right: 120, bottom: 80, left: 450 }};
    let width = initialSvgWidth - margin.left - margin.right;
    let height = initialSvgHeight - margin.top - margin.bottom;
    const duration = 500;
    let nodeCounter = 0;
    const g = svgElement.append("g").attr("transform", `translate(${{margin.left}},${{margin.top}})`);
    const treemap = d3.tree().nodeSize([40, 0]);
    let rootNode = d3.hierarchy(treeData, d => d.children);
    rootNode.x0 = 0;
    rootNode.y0 = 0;

    if (rootNode.children) {{
      rootNode.children.forEach(d_child => {{
        if (d_child.children) {{ collapseBranch(d_child); }}
      }});
    }}
    updateTree(rootNode);

    function collapseBranch(d) {{ if (d.children) {{ d._children = d.children; d._children.forEach(collapseBranch); d.children = null; }} }}
    function expandBranch(d) {{ if (d._children) {{ d.children = d._children; d._children = null; }} if (d.children) {{ d.children.forEach(expandBranch); }} }}
    window.expandAll = () => {{ expandBranch(rootNode); updateTree(rootNode); }};
    window.collapseAll = () => {{ if (rootNode.children) {{ rootNode.children.forEach(collapseBranch); }} updateTree(rootNode); }};
    window.resetView = () => {{ if (rootNode.children) {{ rootNode.children.forEach(d_child => {{ if (d_child.children || d_child._children) {{ collapseBranch(d_child); }} }}); }} if (rootNode._children && !rootNode.children) {{ rootNode.children = rootNode._children; rootNode._children = null; }} updateTree(rootNode); }};

    function updateTree(source) {{
      const treeLayoutData = treemap(rootNode);
      let nodes = treeLayoutData.descendants();
      let links = treeLayoutData.descendants().slice(1);

      let minX = 0;
      let maxX = 0;
      if (nodes.length > 0) {{
        minX = d3.min(nodes, d => d.x);
        maxX = d3.max(nodes, d => d.x);
      }}

      let neededHeight = Math.max(initialSvgHeight, maxX - minX + margin.top + margin.bottom + 100);
      svgElement.transition().duration(duration / 2).attr("height", neededHeight);
      g.transition().duration(duration / 2).attr("transform", `translate(${{margin.left}},${{margin.top - minX + 40}})`);

      nodes.forEach(d => {{ d.y = d.depth * 400; }}); // Adjust horizontal separation if needed

      const node = g.selectAll('g.node').data(nodes, d => d.id || (d.id = ++nodeCounter));
      const nodeEnter = node.enter().append('g')
        .attr('class', d => "node" + (d.children || d._children ? " node--internal" : " node--leaf") + (d._children ? " _children" : ""))
        .attr('transform', d => `translate(${{source.y0}},${{source.x0}})`)
        .on('click', (event, d) => {{ if (d.children) {{ d._children = d.children; d.children = null; }} else if (d._children) {{ d.children = d._children; d._children = null; }} updateTree(d); }})
        .style('cursor', d => (d.children || d._children) ? 'pointer' : 'default');

      nodeEnter.append('circle').attr('r', 1e-6);

      nodeEnter.append('text')
        .attr('dy', '.35em')
        .attr('x', d => d.children || d._children ? -14 : 14)
        .attr('text-anchor', d => d.children || d._children ? 'end' : 'start')
        .style("fill-opacity", 1e-6)
        .call(wrapText, 380);

      const nodeUpdate = nodeEnter.merge(node);
      nodeUpdate.transition().duration(duration)
        .attr('transform', d => `translate(${{d.y}},${{d.x}})`)
        .attr('class', d => "node" + (d.children ? " node--internal" : " node--leaf") + (d._children ? " node--internal _children" : ""));

      nodeUpdate.select('circle').attr('r', 8.5)
        .style('fill', d => {{
            let palette;
            if (d.depth === 0) {{
                palette = levelSpecificPalettes[0];
            }} else if (d.depth === 1) {{
                palette = phaseColors[d.data.originalStageName] || phaseColors.Default;
            }} else {{
                palette = levelSpecificPalettes[d.depth] || levelSpecificPalettes.default;
            }}
            if (d._children) return palette.collapsedFill;
            if (d.children) return palette.fill;
            return "var(--panel)";
        }})
        .style('stroke', d => {{
            let palette;
            if (d.depth === 0) {{
                palette = levelSpecificPalettes[0];
            }} else if (d.depth === 1) {{
                palette = phaseColors[d.data.originalStageName] || phaseColors.Default;
            }} else {{
                palette = levelSpecificPalettes[d.depth] || levelSpecificPalettes.default;
            }}
            return palette.stroke;
        }});
      nodeUpdate.select('text').style("fill-opacity", 1).call(wrapText, 380);

      const nodeExit = node.exit().transition().duration(duration).attr('transform', d => `translate(${{source.y}},${{source.x}})`).remove();
      nodeExit.select('circle').attr('r', 1e-6);
      nodeExit.select('text').style('fill-opacity', 1e-6);

      const link = g.selectAll('path.link').data(links, d => d.id);
      const linkEnter = link.enter().insert('path', "g").attr('class', 'link').attr('d', d => {{ const o = {{ x: source.x0, y: source.y0 }}; return diagonal(o, o); }});

      linkEnter.merge(link).transition().duration(duration).attr('d', d => diagonal(d, d.parent))
        .style('stroke', d => {{
            const sourceNode = d.parent;
            if (!sourceNode) return phaseColors.Default.stroke;
            const l1AncestorName = sourceNode.data.originalStageName;
            const colorPalette = phaseColors[l1AncestorName] || phaseColors.Default;
            return colorPalette.stroke;
        }});
      link.exit().transition().duration(duration).attr('d', d => {{ const o = {{ x: source.x, y: source.y }}; return diagonal(o, o); }}).remove();
      nodes.forEach(d => {{ d.x0 = d.x; d.y0 = d.y; }});
    }}

    function diagonal(s, d) {{ return `M ${{s.y}} ${{s.x}} C ${{(s.y + d.y) / 2}} ${{s.x}}, ${{(s.y + d.y) / 2}} ${{d.x}}, ${{d.y}} ${{d.x}}`; }}

    function wrapText(textElements, maxWidth) {{
        const textPartColors = {{
            name: 'var(--text)',
            count: 'var(--tree-count)'
        }};
        const countRegex = /(\s\(Total Count: \d+\))$/;

        textElements.each(function () {{
            const textD3 = d3.select(this);
            const originalNodeText = textD3.datum().data.name;
            const x = parseFloat(textD3.attr("x") || 0);
            const initialDy = textD3.attr("dy");
            const textAnchor = textD3.attr("text-anchor");
            const lineHeight = 1.1;

            textD3.text(null);

            let namePart = originalNodeText;
            let countPartText = "";

            const countMatch = originalNodeText.match(countRegex);
            if (countMatch && originalNodeText.endsWith(countMatch[0])) {{
                namePart = originalNodeText.substring(0, originalNodeText.length - countMatch[0].length).trim();
                countPartText = countMatch[0].trim();
            }}

            const tokens = [];
            namePart.split(/\s+/).filter(Boolean).forEach(word => {{
                tokens.push({{ text: word, type: 'name' }});
            }});
            if (countPartText) {{
                tokens.push({{ text: countPartText, type: 'count' }});
            }}

            if (tokens.length === 0 && originalNodeText) {{
                tokens.push({{ text: originalNodeText, type: 'name' }});
            }}

            let currentTspan = textD3.append("tspan").attr("x", x).attr("dy", initialDy);
            if (textAnchor === "end") currentTspan.attr("text-anchor", "end");

            let lineTokens = [];

            for (let i = 0; i < tokens.length; i++) {{
                const tokenObj = tokens[i];

                lineTokens.push(tokenObj);
                currentTspan.text(lineTokens.map(t => t.text).join(" "));

                if (currentTspan.node().getComputedTextLength() > maxWidth && lineTokens.length > 1) {{
                    lineTokens.pop();

                    currentTspan.text(null);
                    lineTokens.forEach((prevToken, idx) => {{
                        currentTspan.append("tspan")
                            .text((idx > 0 ? " " : "") + prevToken.text)
                            .attr("class", prevToken.type)
                            .style("fill", textPartColors[prevToken.type] || textPartColors.name)
                            .style("font-weight", prevToken.type === 'count' ? "bold" : "normal");
                    }});

                    lineTokens = [tokenObj];
                    currentTspan = textD3.append("tspan").attr("x", x).attr("dy", lineHeight + "em");
                    if (textAnchor === "end") currentTspan.attr("text-anchor", "end");
                }}
            }}

            currentTspan.text(null);
            lineTokens.forEach((token, idx) => {{
                currentTspan.append("tspan")
                    .text((idx > 0 ? " " : "") + token.text)
                    .attr("class", token.type)
                    .style("fill", textPartColors[token.type] || textPartColors.name)
                    .style("font-weight", token.type === 'count' ? "bold" : "normal");
            }});

            if (textD3.selectAll("tspan > tspan").empty() && textD3.select("tspan").text().length === 0 && originalNodeText) {{
                let t = textD3.select("tspan");
                let displayText = originalNodeText;
                t.text(displayText).style("fill", textPartColors.name);
                if (t.node() && t.node().getComputedTextLength() > maxWidth && displayText.length > 20) {{
                    let estimatedChars = Math.floor(maxWidth / (t.node().getComputedTextLength()/displayText.length) );
                    displayText = displayText.substring(0, Math.max(0, estimatedChars - 3)) + "...";
                    t.text(displayText);
                }}
            }}
        }});
    }}

    {theme_toggle_js}
  </script>
</body>
</html>
"""


def emit_html(
    tree: Dict[str, Any],
    *,
    title: str,
    header: str,
    svg_width: int = 6000,
    svg_height: int = 8000,
) -> str:
    # Escape every `<` as < so embedded JSON cannot break out of the <script>
    # element (escaping only `</` leaves the `<!--` + `<script` breakout open, #4124),
    # and HTML-escape values that land in <title>/<h1>.
    data_json = json.dumps(tree, ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c")
    return _HTML_TEMPLATE.format(
        title=_html.escape(title),
        header=_html.escape(header),
        svg_width=svg_width,
        svg_height=svg_height,
        data_json=data_json,
        theme_init_script=THEME_INIT_SCRIPT,
        theme_css_vars=THEME_CSS_VARS,
        theme_toggle_css=THEME_TOGGLE_CSS,
        theme_toggle_html=THEME_TOGGLE_HTML,
        theme_toggle_js=THEME_TOGGLE_JS,
        tree_palette_dark=tree_palette_css(dark=True),
        tree_palette_light=tree_palette_css(dark=False),
        tree_palette_index=json.dumps(tree_palette_index(), separators=(",", ":")),
    )


def write_tree_html(
    graph_path: Path,
    output_path: Path,
    *,
    root: Optional[str] = None,
    max_children: int = DEFAULT_MAX_CHILDREN,
    project_label: Optional[str] = None,
    # kept for CLI compatibility with the older signature; ignored now
    top_k_edges: int = 0,
) -> Path:
    from graphify.security import check_graph_file_size_cap
    check_graph_file_size_cap(graph_path)
    graph = json.loads(graph_path.read_text(encoding="utf-8"))
    if not isinstance(graph, dict):
        graph = {}
    tree = build_tree(graph, root=root, max_children=max_children,
                      project_label=project_label)
    title = f"{tree['name']} — graphify tree viewer"
    header = f"{tree['name']} — Knowledge Graph"
    html = emit_html(tree, title=title, header=header)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html, encoding="utf-8")
    return output_path
