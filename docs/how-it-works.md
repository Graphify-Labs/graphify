# How graphify works

## The three passes

graphify processes your files in three passes:

**Pass 1 — Code structure (free, no API calls)**
Tree-sitter parses your code files and extracts classes, functions, imports, call graphs, and inline comments. This runs locally with no LLM involved. About 40 languages are supported: 33 are parsed with tree-sitter grammars and 8 (Dart, Apex, COBOL, Razor, Blade, Liquid, Pascal and Robot Framework) use built-in parsers. A few languages need an optional extra, e.g. `pip install "graphifyy[sql]"`; graphify tells you which extra to install if one is missing. SQL files get special treatment: tables, views, foreign keys, and JOIN relationships are extracted deterministically. Inside a Shopify theme (a `layout/theme.liquid` ancestor), the JSON templates, section groups and `config/settings_data.json` are linked to the sections and theme blocks they place, and `t:` keys in schemas to `locales/*.default.schema.json`. In `.liquid` files, `presets[].blocks`, `enabled_on`/`disabled_on` and the asset filters `asset_url`, `asset_img_url` and `inline_asset_content` add edges too; a `content_for 'blocks'` in a section whose schema accepts `@theme` gets `INFERRED` edges to every public `blocks/*.liquid`.

Code files are not sent to the LLM semantic extractor in the normal pipeline. If a corpus contains only code files, Pass 3 is skipped entirely; semantic extraction is reserved for docs, papers, images, and transcripts.

**Pass 2 — Video and audio (local, no API calls)**
Video and audio files are transcribed with faster-whisper. To focus the transcript on your domain, the transcription prompt is seeded with your top god nodes (the most-connected concepts in your code graph so far). Transcripts are cached — re-runs skip already-processed files.

**Pass 3 — Docs, papers, images (LLM subagents, costs tokens)**
Your assistant's subagents (or, with `graphify extract --backend`, a model such as Gemini, Kimi, OpenAI, DeepSeek or a local Ollama model) run in parallel over markdown, PDFs, images, and transcripts. Each subagent reads a batch of files and outputs a JSON fragment: nodes, edges, and any group relationships. The fragments are merged into a single graph.

Before Pass 3, converters turn supported pointer/binary/notebook formats into
Markdown sidecars under `graphify-out/converted/`. Jupyter notebooks (`.ipynb`)
are converted with the stdlib (code cells as fenced blocks using the kernel
language, Markdown cells verbatim, raw cells as fenced plain text and outputs
stripped). The 128 MiB JSON input limit includes stored outputs. No extra
installation is needed. Detection lists valid notebooks
with no cell text in `empty_notebooks`. An empty notebook retires its previous
document on incremental updates. An unreadable notebook reports a conversion
failure instead. If a Markdown, raw or heading cell lacks a source field,
the reader can still return other cells for inspection. Detection waits for
a complete export before creating or replacing a sidecar. It keeps a prior
document intact in the meantime. Unknown cell types are skipped alongside supported cells.
If all cells are unsupported, conversion fails so the notebook is not
mistaken for an empty document. Legacy worksheets support heading cells
and code stored in `input`.

Newly indexed notebooks record their relative source and a project identifier
in the manifest. This lets an incremental scan retire a deleted notebook's
document even when `--out` is external. Older rows without that evidence
need a scan with the original notebook present before deletion can be tracked.
The notebook path emits one document sidecar in source-cell order. Fenced code
is input to the document pass; it is not automatically extracted as per-language
AST code. Kernel metadata supplies the fence label, with a generic fallback;
cell-level Databricks magics are not language-routed. Output stripping reduces
noise but does not redact secrets in source or Markdown. Review inputs before
semantic extraction. Sidecars are compared by content so output-only reruns do
not rewrite them. These properties do not establish runtime data lineage or a
measured token saving.

Office files (`.docx`, `.xlsx`) use the `[office]` extra. Google Workspace
shortcuts (`.gdoc`, `.gsheet`, `.gslides`) are opt-in with `--google-workspace`
or `GRAPHIFY_GOOGLE_WORKSPACE=1` and require an authenticated `gws` CLI.

---

## How community detection works

Communities are found using the [Leiden algorithm](https://www.nature.com/articles/s41598-019-41695-z) — a graph-clustering method that groups nodes by edge density. Nodes with many connections between them end up in the same community.

**No embeddings needed.** The semantic similarity edges that the model extracts (`semantically_similar_to`) are already in the graph, so they influence community shape directly. The graph structure is the similarity signal — there's no separate embedding step or vector database.

---

## Confidence tagging

Every relationship is tagged with one of three labels:

| Tag | Meaning |
|-----|---------|
| `EXTRACTED` | Found directly in the source (e.g. a function call, an import) |
| `INFERRED` | A reasonable inference the model made, with a `confidence_score` (0.0–1.0) |
| `AMBIGUOUS` | Uncertain — flagged in the report for manual review |

EXTRACTED edges always have confidence 1.0. INFERRED edges use a discrete rubric:
- **0.95** — near-certain (explicit cross-file reference, one plausible target)
- **0.85** — strong evidence (naming + context align)
- **0.75** — reasonable (contextual but not explicit)
- **0.65** — weak (naming similarity only)
- **0.55** — speculative

---

## Token benchmark

The first run extracts and builds the graph — this costs tokens. Every subsequent query reads the compact graph instead of raw files. That's where the savings compound.

On a mixed corpus (Karpathy repos + 5 papers + 4 images, 52 files): **71.5x fewer tokens per query** vs reading the raw files directly.

| Corpus | Files | Reduction |
|--------|-------|-----------|
| Karpathy repos + papers + images | 52 | **71.5x** |
| graphify source + Transformer paper | 4 | **5.4x** |
| httpx (synthetic Python library) | 6 | ~1x |

Token reduction scales with corpus size. Six files already fits in a context window — the graph value there is structural clarity, not compression. At 52 files the savings compound quickly.

Each `worked/` folder in the repo has the raw input files and actual output (`GRAPH_REPORT.md`, `graph.json`) so you can run it yourself and verify.

---

## Parallel extraction

Code files are extracted in parallel using `ProcessPoolExecutor` — bypasses Python's GIL for genuine multiprocessing. Doc/paper/image batches are dispatched as parallel LLM subagents. On a corpus of 84 code files, parallel AST extraction runs in about 1.66x less time than sequential.

---

## SHA256 cache

Every extracted file is fingerprinted by content hash. Re-runs skip unchanged files entirely — only new or modified files go through extraction again. The cache lives in `graphify-out/cache/`.

---

## The graph format

The output `graph.json` uses NetworkX's node-link format. Each node has:
- `id` — stable identifier
- `label` — human-readable name
- `file_type` — `code`, `document`, `paper`, `image`, `rationale`, `concept`
- `source_file` — where it came from

See [RFC: file-level node summaries](node-summaries-rfc.md) for two proposed
ways to add compact optional summaries for AI navigation.

Each edge has:
- `source`, `target` — node IDs
- `relation` — verb phrase (e.g. `calls`, `imports`, `implements`, `semantically_similar_to`)
- `confidence` — `EXTRACTED`, `INFERRED`, or `AMBIGUOUS`
- `confidence_score` — float (INFERRED only)
- `source_file` — where the relationship was found
- `also_seen` — optional; when the same relation between the same two nodes was found more than once, the edge keeps the highest-confidence copy and lists each other copy's `confidence`, `confidence_score`, `source_file` and `source_location` here, weakest first. `graphify path` shows their tags next to the edge's own (`[AMBIGUOUS/INFERRED]`)

Hyperedges (group relationships connecting 3+ nodes) live in `G.graph["hyperedges"]`.
