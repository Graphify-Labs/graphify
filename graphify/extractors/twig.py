"""Twig template extractor: composition, macro imports, and library attachments.

Regex-based by design, mirroring ``extractors/blade.py``. Twig's tag grammar is
regular enough for composition extraction, and staying dependency-free avoids
pulling a tree-sitter grammar in for a template language.

Two dialects are resolved to real files rather than left as stubs:

* **Drupal Single Directory Components** -- ``{% include 'mytheme:card' %}``.
  The provider (``mytheme``) is a Drupal extension machine name, so its root is
  the nearest ancestor holding ``mytheme.info.yml``, and the component template
  lives at ``<root>/components/**/card/card.twig``.
* **Path references** -- ``{% extends 'layout.html.twig' %}``, resolved against
  any enclosing ``templates/`` root and then the referring file's own directory.
  A namespaced ``@name/path.html.twig`` resolves only when ``name`` is the
  referring file's own Drupal extension, which Drupal maps to
  ``<extension>/templates``. Any other namespace (Symfony's, a base theme's) is
  configured outside the template, so it stays a stub.

A reference that resolves becomes an edge to that file's node, so templates link
to templates. A reference that does not resolve still emits an edge, to a stub
node carrying the raw reference: the include is a fact of the source even when
its target sits outside the scanned corpus.
"""
from __future__ import annotations

import re
from pathlib import Path

from graphify.extractors.base import _blank_spans, _corpus_relative_path, _make_id

# `{# ... #}` comments and `{% verbatim %}` blocks (`raw` before Twig 2): Twig
# prints neither as code. Stripped before extraction: component docblocks carry
# "Usage:" examples, and reading those as real tags gives a component an include
# edge to itself. One left-to-right pass, so whichever opens first wins.
_TWIG_LITERAL_TEXT = re.compile(
    r"\{#.*?#\}|\{%[-~]?\s*(verbatim|raw)\s*[-~]?%\}.*?\{%[-~]?\s*end\1\s*[-~]?%\}",
    re.DOTALL,
)

# Twig strings live only inside `{{ ... }}` and `{% ... %}`: a quote in the HTML
# around them is text. The end of a tag is searched for outside its strings,
# because a string may hold `%}` or `}}`.
_TWIG_OPEN = re.compile(r"\{[{%]")
_TWIG_TAG_END = {"{{": re.compile(r"['\"]|\}\}"), "{%": re.compile(r"['\"]|%\}")}
_TWIG_STRING = re.compile(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'')


def _blank_twig_strings(src: str) -> str:
    """`src` with every string inside a Twig tag or print blanked, offsets unchanged."""
    out = list(src)
    pos = 0
    while (opener := _TWIG_OPEN.search(src, pos)) is not None:
        end = _TWIG_TAG_END[opener.group(0)]
        pos = len(src)
        i = opener.end()
        while (tok := end.search(src, i)) is not None:
            if tok.group(0) not in "'\"":
                pos = tok.end()
                break
            string = _TWIG_STRING.match(src, tok.start())
            if string is None:  # an unclosed quote: step past it
                i = tok.end()
                continue
            for j in range(string.start(), string.end()):
                if out[j] != "\n":
                    out[j] = " "
            i = string.end()
    return "".join(out)


# `{% include 'x' %}` and friends. The optional `-` or `~` is Twig's whitespace
# control (`{%- include ... %}`, `{%~ include ... %}`).
_TWIG_TAG_REF = re.compile(
    r"\{%[-~]?\s*(include|embed|extends|import|use)\s+(['\"])([^'\"]+)\2"
)

# `{% from 'x' import macro %}` puts the template before the keyword, so it
# cannot share the pattern above.
_TWIG_FROM_REF = re.compile(r"\{%[-~]?\s*from\s+(['\"])([^'\"]+)\1\s+import\b")

# The function forms, `{{ include('x') }}` and `{{ source('x') }}`. Not after a
# `.`: `image.source('large')` is an attribute call, never a template function.
_TWIG_FN_REF = re.compile(r"(?<![\w.])(include|source)\(\s*(['\"])([^'\"]+)\2")

# `{% block content %}` -- a named extension point this template defines.
_TWIG_BLOCK = re.compile(r"\{%[-~]?\s*block\s+([A-Za-z_]\w*)")

# Drupal's `{{ attach_library('mytheme/component') }}`.
_TWIG_ATTACH_LIBRARY = re.compile(r"\battach_library\(\s*(['\"])([^'\"]+)\1")

_TAG_RELATIONS = {
    "include": "includes",
    "embed": "embeds",
    "extends": "extends",
    "import": "imports_macro",
    "use": "uses_template",
    "from": "imports_macro",
    "source": "includes",
}

# `provider:component-name` -- Drupal SDC. Provider machine names are
# `[a-z0-9_]`; component names additionally allow `-`.
_SDC_REF = re.compile(r"^([a-z][a-z0-9_]*):([a-z0-9][a-z0-9_-]*)$")

# How far up the tree to look for a `<provider>.info.yml` or a `templates/` root.
_MAX_WALK_UP = 12

# Component index per Drupal extension root, keyed by that root's path string.
# Module-level dicts rather than functools.lru_cache, matching the caching
# convention in extractors/resolution.py: no mtime component, so extract()
# clears both per run.
_SDC_INDEX_CACHE: dict[str, dict[str, Path]] = {}

# Resolved extension root per (start dir, provider); None means "not found".
_PROVIDER_ROOT_CACHE: dict[tuple[str, str], "Path | None"] = {}


def _provider_root(start: Path, provider: str) -> "Path | None":
    """Nearest ancestor of *start* that is the Drupal extension named *provider*.

    Identified by `<provider>.info.yml`, the file every Drupal theme and module
    carries at its root.
    """
    key = (str(start), provider)
    if key in _PROVIDER_ROOT_CACHE:
        return _PROVIDER_ROOT_CACHE[key]
    root: "Path | None" = None
    current = start
    for _ in range(_MAX_WALK_UP):
        try:
            if (current / f"{provider}.info.yml").is_file():
                root = current
                break
        except OSError:
            break
        parent = current.parent
        if parent == current:
            break
        current = parent
    _PROVIDER_ROOT_CACHE[key] = root
    return root


def _sdc_index(root: Path) -> dict[str, Path]:
    """Map SDC component name -> its template, for one extension root.

    An SDC component is a directory whose template shares its name
    (`components/molecules/card/card.twig`), so the stem-equals-parent test
    identifies component templates without reading any YAML.
    """
    key = str(root)
    cached = _SDC_INDEX_CACHE.get(key)
    if cached is not None:
        return cached
    index: dict[str, Path] = {}
    components = root / "components"
    if components.is_dir():
        try:
            # Sorted, so a duplicate component name resolves the same way on every filesystem.
            for template in sorted(components.rglob("*.twig")):
                if template.stem == template.parent.name:
                    index.setdefault(template.stem, template)
        except OSError:
            pass
    _SDC_INDEX_CACHE[key] = index
    return index


def _climbs_above_root(name: str) -> bool:
    """True when *name* climbs above the directory it is resolved from.

    Mirrors Twig's ``FilesystemLoader::validateName``: ``..`` lowers the depth,
    ``.`` keeps it, any other segment raises it, and Twig refuses a name whose
    depth drops below zero. ``partials/../base.twig`` is valid; ``../base.twig``
    is not, so every candidate below stays under its own base directory.
    """
    level = 0
    for part in name.split("/"):
        if part == "..":
            level -= 1
        elif part != ".":
            level += 1
        if level < 0:
            return True
    return False


def _resolve_namespaced_ref(raw: str, path: Path) -> "Path | None":
    """Resolve `@name/rest` when `name` is the referring file's own Drupal extension.

    Drupal maps `@<extension>` to `<extension>/templates`. Any other namespace maps
    to a directory configured outside the template, so a same-named local file is
    no evidence that it is the one Twig loads: a subtheme's `block.html.twig` is
    not the `@classy/block/block.html.twig` its variants extend.
    """
    namespace, _, name = raw[1:].partition("/")
    name = name.lstrip("/")
    if not namespace or not name or _climbs_above_root(name):
        return None
    root = _provider_root(path.parent, namespace)
    if root is None:
        return None
    candidate = root / "templates" / name
    try:
        if candidate.is_file() and not candidate.samefile(path):
            return candidate
    except OSError:
        pass
    return None


def _resolve_path_ref(raw: str, path: Path) -> "Path | None":
    """Resolve a non-SDC reference against the referring file's own tree."""
    if raw.startswith("@"):
        return _resolve_namespaced_ref(raw, path)
    # Twig strips a leading `/` before it validates a name, so this does too.
    relative = raw.lstrip("/")
    if not relative or _climbs_above_root(relative):
        return None
    # Twig looks a name up in its loader roots, so every `templates/` root comes
    # before the referrer's own folder, which is only a fallback.
    candidates: list[Path] = []
    current = path.parent
    for _ in range(_MAX_WALK_UP):
        templates = current / "templates"
        try:
            if templates.is_dir():
                candidates.append(templates / relative)
        except OSError:
            break
        parent = current.parent
        if parent == current:
            break
        current = parent
    candidates.append(path.parent / relative)
    for candidate in candidates:
        try:
            # A template is never its own parent: Twig would recurse, so the match is elsewhere.
            if candidate.is_file() and not candidate.samefile(path):
                return candidate
        except OSError:
            continue
    return None


def _resolve_twig_ref(raw: str, path: Path) -> "Path | None":
    """Resolve a Twig template reference to a real file, or None."""
    sdc = _SDC_REF.match(raw)
    if sdc:
        provider, name = sdc.groups()
        root = _provider_root(path.parent, provider)
        if root is None:
            return None
        return _sdc_index(root).get(name)
    return _resolve_path_ref(raw, path)


def extract_twig(path: Path) -> dict:
    """Extract include/embed/extends/import composition from a Twig template."""
    try:
        src = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"error": f"cannot read {path}"}
    src = _blank_spans(src, _TWIG_LITERAL_TEXT)
    # Same offsets as `src`, with Twig strings blanked: `{{ "{% include 'a' %}" }}`
    # prints text, so a reference that starts inside a string is no dependency.
    code = _blank_twig_strings(src)

    str_path = str(path)
    file_nid = _make_id(str_path)
    nodes = [{"id": file_nid, "label": path.name, "file_type": "code",
              "source_file": str_path, "source_location": None}]
    edges: list[dict] = []
    seen_nodes = {file_nid}
    seen_edges: set[tuple[str, str, "str | None"]] = set()

    def line_of(offset: int) -> str:
        return f"L{src.count(chr(10), 0, offset) + 1}"

    def add(target_id: str, label: str, relation: str, location: str,
            target_file: "str | None" = None, shared: bool = False) -> None:
        # `shared`: a library belongs to no one template; a sourceless node is never salted per file.
        """Emit one edge, and a node for the target only when we own it.

        A reference that resolved to another file in the corpus gets NO node
        here: that file mints its own file node when it is extracted, and
        emitting a second one with the same id makes
        ``_disambiguate_colliding_node_ids`` rename the pair apart, which severs
        exactly the link we were trying to draw. Instead the edge carries a
        ``target_file`` stamp and the target canonicalizes onto the real node
        downstream — the pattern `extract_markdown` uses for doc-to-doc links.
        """
        if target_file is None and target_id not in seen_nodes:
            seen_nodes.add(target_id)
            nodes.append({"id": target_id, "label": label, "file_type": "code",
                          "source_file": "" if shared else str_path, "source_location": None})
        # One edge per (target, relation, stamp): a template that includes the
        # same component twice is one dependency, and duplicate parallel edges
        # trip graphify's own same-endpoint-collapse diagnostic. The stamp keeps
        # two files that share an id (`a/b.twig`, `a_b.twig`) as two edges.
        key = (target_id, relation, target_file)
        if key in seen_edges:
            return
        seen_edges.add(key)
        edge = {"source": file_nid, "target": target_id, "relation": relation,
                "confidence": "EXTRACTED", "confidence_score": 1.0,
                "source_file": str_path, "source_location": location,
                "weight": 1.0}
        if target_file is not None:
            edge["target_file"] = target_file
        edges.append(edge)

    def add_template_ref(raw: str, relation: str, offset: int) -> None:
        raw = raw.strip()
        if not raw:
            return
        resolved = _resolve_twig_ref(raw, path)
        if resolved is not None:
            target_file = _corpus_relative_path(resolved, path)
            add(_make_id(target_file), resolved.name, relation, line_of(offset),
                target_file=target_file)
        else:
            add(_make_id(raw), raw, relation, line_of(offset))

    for m in _TWIG_TAG_REF.finditer(src):
        if code[m.start()].isspace():
            continue
        add_template_ref(m.group(3), _TAG_RELATIONS[m.group(1)], m.start())

    for m in _TWIG_FROM_REF.finditer(src):
        if code[m.start()].isspace():
            continue
        add_template_ref(m.group(2), _TAG_RELATIONS["from"], m.start())

    for m in _TWIG_FN_REF.finditer(src):
        if code[m.start()].isspace():
            continue
        add_template_ref(m.group(3), _TAG_RELATIONS[m.group(1)], m.start())

    for m in _TWIG_BLOCK.finditer(src):
        if code[m.start()].isspace():
            continue
        name = m.group(1)
        add(_make_id(str_path, "block", name), name, "defines_block",
            line_of(m.start()))

    for m in _TWIG_ATTACH_LIBRARY.finditer(src):
        if code[m.start()].isspace():
            continue
        library = m.group(2)
        add(_make_id("drupal-library", library), library, "attaches_library", line_of(m.start()),
            shared=True)

    return {"nodes": nodes, "edges": edges}
