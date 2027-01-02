# Architecture

graphify is a Claude Code skill backed by a Python library. The skill orchestrates the library; the library can be used standalone.

## Pipeline

```
detect()  →  extract()  →  build()  →  cluster()  →  analyze helpers  →  report.generate()  →  export.to_*()
```

Each stage lives in its own module and they communicate through plain Python dicts and NetworkX graphs. While designed to minimize shared state, some stages (like extractors) rely on ambient module-level state around the active scan root. Most stages are a single function; `analyze.py` and `export.py` are sets of sibling functions rather than one entry point.

## Module responsibilities

Bash script invocation edges can follow a single preceding top-level directory
assignment in a path such as `bash "$ROOT/lib/job.sh"`. Extensionless targets
need a Bash or sh shebang and a path operand. Bare commands are looked up on
`PATH` by the shell, so Graphify does not bind them to same-named local scripts.

A Bash `source "$VAR/x.sh"` whose script never sets `VAR` takes its folder from
a file that script sourced earlier at top level (on an earlier line, or before
it on the same line, as in `. env.sh; . "$VAR/x.sh"`) and that sets `VAR` at
its own top level; the last such load in execution order decides, ahead of a value passed down by
a loading script. An assignment or `unset` in a branch, loop, `&&`/`||` list
or function body of the loaded file, a load inside a function body or one
that may not run (in an `if`, a loop or an `&&`/`||` list), or an unknown
value leaves the source unresolved. Only directly sourced files carry their variables back.

Signatures below are the real ones - `tests/test_architecture_doc.py` imports every symbol named here, so this table cannot drift from the code.

| Module | Entry point(s) | Input → Output |
|--------|----------------|----------------|
| `detect.py` | `detect(root)` | directory → scan summary dict: `files` grouped by category, plus `total_files`, `total_words`, `warning`, `scan_root`, … |
| `extract.py` | `extract(paths, *, root=None, ...)`, `collect_files(target)` | **list** of file paths → `{nodes, edges}` dict. `collect_files` expands a directory into that list, and lives here, not in `detect.py` |
| `build.py` | `build(extractions)`, `build_from_json(extraction)` | extraction dict(s) → `nx.Graph` |
| `cluster.py` | `cluster(G)` | graph → `{community_id: [node_id, ...]}` (the graph is not mutated) |
| `analyze.py` | `god_nodes(G)`, `surprising_connections(G)`, `suggest_questions(G, communities, community_labels)`, `find_import_cycles(G)`, `graph_diff(G_old, G_new)` | graph → one list/dict per analysis. There is no single `analyze()` entry point |
| `report.py` | `generate(G, communities, cohesion_scores, community_labels, ...)` | graph + analysis → GRAPH_REPORT.md string |
| `export.py` | `to_json`, `to_html`, `to_obsidian`, `to_svg`, `to_graphml`, `to_canvas`, `to_cypher` | graph → graph.json, graph.html, Obsidian vault, graph.svg, … one function per format |
| `wiki.py` | `to_wiki(G, communities, output_dir, ...)` | graph → one markdown article per community + `index.md` |
| `callflow_html.py` | `write_callflow_html(...)` | graphify-out files → Mermaid architecture/call-flow HTML |
| `ingest.py` | `ingest(url, target_dir, ...)` | URL → file saved to corpus dir |
| `cache.py` | `check_semantic_cache(files, root)`, `save_semantic_cache(nodes, edges, ...)` | files → cached nodes / edges / hyperedges + the list of files still needing extraction |
| `security.py` | `validate_url`, `safe_fetch`, `validate_graph_path`, `sanitize_label` | URL / path / label → validated value, or raises |
| `validate.py` | `validate_extraction(data)`, `assert_valid(data)` | extraction dict → **list of schema error strings** (`validate_extraction` returns them; `assert_valid` raises) |
| `serve.py` | `serve(graph_path)`, `serve_http(graph_path, *, host, port, ...)` | graph file path → MCP stdio server / HTTP server |
| `watch.py` | `watch(watch_path, debounce=3.0)`, `check_update(watch_path)` | directory → rebuild on change; `check_update` reports whether a re-extraction is pending |
| `benchmark.py` | `run_benchmark(graph_path)` | graph file → corpus vs subgraph token comparison |

Detection counts words from text and converted documents. Supported raster images,
audio and video stay in the discovered corpus, but their raw bytes are never decoded
for word counting; detection also bypasses any older cached counts for them. SVG
remains text-readable, and PDF/Office files retain their existing text converters.
This avoids reading and splitting entire binary media files just to size the corpus.

Cold file hashing streams raw-content files larger than 1 MiB into the same
salted SHA-256 key. Smaller files can share their read buffer with extraction.
Semantic Markdown still reads the file before stripping frontmatter for hashing.

Affected-node walks lazily index each visited supertype's method edges by label
for the duration of the walk. Override resolution applies the existing overload
checks to matching methods in edge order.

### Calling `extract()` from your own code

`extract()` takes a **list** of paths, and `root` is keyword-only and optional:

```python
from pathlib import Path
from graphify.extract import extract

paths = [Path("src/lib/content.ts"), Path("src/pages/index.astro")]
result = extract(paths, root=Path(".").resolve())   # pass root explicitly
```

Always pass `root`. Node ids and `source_file` values are derived relative to it; when it is omitted, `extract()` infers one from the paths you passed, which is the common parent of *that list* rather than your project root. A single-file call therefore anchors to that file's own directory, and ids can end up carrying path segments from the machine they were extracted on.

Document twin reconciliation may fold a Markdown page/file node into its semantic
`_doc` twin, carrying missing page metadata forward. A `_doc` suffix alone does
not identify a twin: real headings and explicitly AST-origin records stay
distinct, and the semantic survivor keeps its own provenance.

Deletion/exclusion pruning matches corpus paths, not physical file targets.
Absolute and relative spellings and symlinked scan roots identify the same
corpus entry; distinct symlink aliases inside that root remain separate entries.
Excluding one alias must preserve any still-included target or sibling alias.

Incremental CLI extraction shares one read of the saved graph for source
pruning, recovery of manifest entries with missing output, and AST resolution
context. Unchanged runs skip building resolver context. Removals and exclusions
can still schedule AST work to reconcile surviving declarations and IDs.

When an import target ID collides with a C-family header, an explicit target
path takes priority. Unhinted native includes keep the header fallback. Other
languages require a unique compatible file candidate before remapping.

A resolved JS or TS stylesheet import or re-export uses the indexed CSS file
when available. Otherwise, the dependency uses a source-less reference keyed
by the portable stylesheet path, including its extension. Both graph writers
preserve this identity without resolving it through code IDs or aliases.

Hook rebuilds reconcile persisted sources against the current corpus even
when no changed file is eligible for extraction. Changes to in-scope ignore
files also refresh the eligible AST corpus so newly included files can enter
the graph.

`graphify extract` re-extracts all in-scope code when a tracked JS/TS resolver
input is added, edited, deleted or leaves the scan. The resolvers read the
fresh AST batch without context from the saved graph, and the usual merge
preserves existing semantic records. Recognized lockfiles are tracked in the
manifest and stay outside the extraction corpus. An incomplete AST refresh
leaves the previous manifest in place so the refresh can retry. A failed YAML,
TOML or JSON file never blocks the save. Any other failed source blocks it when
it has saved records or is a JS/TS module file (Vue, Svelte and Astro
included) that imports can resolve to. A Helm template that never parsed is
retried without blocking the save.

Editing a Python package's `__init__.py` refreshes its live importers in
both incremental commands. The walk continues through package initializers
that can re-export a binding, stopping at ordinary clients. A function-local
import or a reciprocal package import may retain only the resolved symbol
edge. Importers of a previously re-exported symbol are therefore rechecked
too, including direct imports of the same definition. The resolver reads
named export bindings from reachable unchanged initializers without
replacing their graph records. A wildcard alone supplies no static binding.
When a function imports a name the resolver cannot trace, it retains a
deferred dependency on the indexed package initializer. This lets a later
explicit export refresh the function without claiming a call target or an
import-time cycle. Older graphs missing both the package link and the
resolved symbol need a forced rebuild to recover the dependency.

Returning or assigning a Python function imported through an unconditional
module-level `from ... import ... as ...` binding emits an inferred
`indirect_call`, not a direct call. It resolves only to a module-level function
in the imported file, not to an unrelated same-named symbol. A rebound alias,
nearer local import, or unavailable target does not get such an edge. This
does not trace through re-exports or provide a general references search.
Use `graphify update . --force` to recover these edges for unchanged callers
in an existing graph.

Wiki community audits and relationships on directed graphs include incoming
and outgoing edges. Each incident edge contributes once per community,
including distinct reciprocal and parallel edges.

C calls through struct function-pointer fields stay unresolved unless evidence
identifies the target. A bare name match is insufficient for field callees.
AST cache schema 53 retires older call facts.

Go resolves a selector against its visible lexical binding before considering
a same-named import. An unknown local receiver does not resolve as a package.
AST cache schema 54 retires older call facts.

A Go method value in a slice, array, map or struct literal (such as
`[]Handler{s.Ready}`) produces an INFERRED `indirect_call` with `collection`
context at the selector's line. Nested literals and package variable
initializers use the same receiver lookup as callback arguments. This covers
typed receivers and a field on the enclosing method's own receiver. Map keys,
package functions and ambiguous selectors contribute no method-value edge.
A type-switch alias uses its case's single named type. Multiple types, `nil`,
`default` and variables declared by a select receive shadow outer names
without supplying a concrete receiver. A direct call between the same nodes
keeps priority. AST cache schema 68 invalidates earlier extractions. Run
`graphify update . --force` to refresh unchanged callers in an existing graph.

Required extraction fields use string IDs, labels, relations and source paths.
Assembly retains numeric-ID compatibility, skips malformed identities or
relations and uses existing fallback rules for missing display and source data.
Cypher file export preserves node and relationship source attribution.
Parallel relationships receive distinct ordinals within each directed
endpoint pair and relationship type, so the same script can be replayed.
The ordinals apply to that exported snapshot.
Linux watch reconciles the corpus after a watched subtree moves or is
removed, even when watchdog sends only a directory event.
Markdown AST cache keys include frontmatter because extraction records
page metadata and wikilinks. Semantic keys retain the body-only digest.
A body line such as `- is_a::[[Pattern Form]]` records the author's predicate
and line in `declared_predicates` on the page's `references` edge. Multiple
declarations to one page share that edge and retain their original spelling.

Full AST extraction keeps co-indexed symlink aliases and their targets
as distinct source identities. An explicit resolved import target
uses the indexed real file when it is present.

Semantic cache writes can recover the source of an unattributed edge
when both endpoints have unique provenance in the same file. Normal
file scope and dangling-reference checks still apply.

The corpus-wide stub rewire never binds a name referenced from code to a YAML
mapping-key node (`command:` in a docker-compose file): keys are data, not
definitions. A stub referenced only from YAML files keeps the previous rule.

Semantic file-mention folding and saved-graph loss checks use a basename
and path-suffix index. Ambiguous labels remain unresolved.

## Extraction output schema

`extracted_sources` authorizes replacement only for successful AST extractions
and deliberate declines. `failed_sources` overrides that authority in both raw
and clustered incremental merges, preserving the source's last good AST records.
The CLI reports incompleteness and clears failed sources' manifest hashes so a
later successful extraction can replace those records normally.

When incremental `extract --no-cluster` dispatches no files, the manifest
still drops stale rows but retains the existing content stamps. Re-reading
sources at that point could stamp an edit made after detection even though the
graph still describes the old bytes. A timestamp-only touch keeps the previous
stamp, so later scans still compare content while the file has the touched mtime.

JS/TS incremental symbol resolution reads export facts from live, unchanged
modules reached by the fresh batch's imports and re-exports. It follows
re-export chains and imports used by re-exported local bindings. Unchanged
files supply resolver facts only, with their existing graph nodes and edges
retaining source ownership. This lets a changed caller resolve through a
barrel exactly as in a full build. The live module inventory accepts both bare
file labels and directory-qualified labels used to disambiguate duplicate
basenames. Rebuild graphs already missing these edges with `graphify update . --force`.

Semantic response recovery requires one authoritative graph fragment. Multiple
independent nonempty candidates or a top-level array of two or more fragments
enter hollow-response retry; exhausted retries leave the files partial and
uncached. A single-element array whose one element is a valid fragment is
accepted. Nested candidates and repeated identical graph payloads do not create
ambiguity. A complete top-level object remains authoritative, and recovery
retains its bounded candidate scan. Older semantic cache entries cannot reveal
whether their response contained discarded fragments. Regenerate affected cached
output with `graphify extract <root> --force`; this bypasses the semantic cache
read and replaces its entries with the new extraction.

The shared extractor includes the enclosing type ID in nested declaration IDs,
so `Left.Builder` and `Right.Builder` in one file remain distinct. Ruby retains
its already-qualified class labels; TypeScript namespace paths qualify their
contained type IDs. Type metadata records a label-based `type_path`, including
C# generic arity. Exported field tables use this path and namespace, not raw
node IDs, to survive cache relocation and corpus ID remapping.

Tree-sitter TypeScript 0.23 can parse generic tagged templates as comparisons
or put their opening backtick in an error node. Extraction and import
resolution share a compatibility pass for tags such as `sql<number>`, with
the opening angle adjacent to an identifier or member expression. It
verifies the type arguments against the generic-call
grammar or against a parsed instantiation next to the error. It then blanks
only the type arguments, preserving byte offsets and line breaks for the
tag and its substitutions. Comparisons and unverified syntax keep their
original source.

TypeScript object type aliases own nodes for direct method signatures and
properties with an explicit function type. This includes inline objects wrapped
in an unqualified `Readonly` when the alias's scope does not shadow that name.
The extractor retains each member's source location. Nested object members,
other wrappers, and properties whose callability requires type resolution stay
outside this extraction. These declarations can be reached through a resolved
typed receiver and are excluded from bare call lookup. AST cache schema 58
invalidates cached extractions that omitted function-typed properties.

TypeScript named callables own directly declared function-valued `const`
bindings. A directly returned object can also contribute methods from
function-valued properties and method declarations with identifier keys.
Their bodies own their call edges, including calls through imported aliases.
Local bindings resolve in lexical scope and these nodes cannot serve as
module imports or bare cross-file call targets. Anonymous callbacks retain
their enclosing caller. The extractor records inline method definitions and
leaves returned aliases and calls through factory instances to separate analysis.

Inside these indexed callable bodies, a bare call through `const alias = imported`
uses the nearest lexical binding. The declaration must precede the call site in
source, and the initializer must identify a module-level runtime import that
resolves through explicit exports or re-exports to one indexed function. The
edge retains the calling body's node and call location, even inside an anonymous
callback. Re-export resolution follows module-level runtime bindings, so a
type-only import or an alias in an unrelated function cannot supply the target.
Shadowed, reassigned, and dynamic bindings stay unresolved, and the local alias
is never registered as a module-wide alias. JS/TS symbol resolution
bypasses the per-file AST cache for these caller formats. When only the target
changes, use `graphify extract <root> --force` to refresh an unchanged caller's
persisted call edges.

A TS/JS static call that names its class in source, such as `Repo.save()`,
resolves as `EXTRACTED` to the class's own method when the caller's file sees
the class. It does not need a type annotation or typed field anywhere in the
corpus, so plain JavaScript resolves it too. In `this.Repo.save()`, `Repo` is a
field even when a class has the same name. The call is `INFERRED` from the
field's type on the owning class, including a JavaScript assignment such as
`this.Repo = new Repo()`. The field name alone cannot establish a call edge.

TypeScript also resolves a call through a local `const` initialized from one
property of an explicitly typed parameter, including calls inside a closure.
The parameter's annotation can be an object literal or a non-generic object
type alias in the same file, with the same unshadowed `Readonly` support.
The property needs a direct, required signature with a simple type name that
resolves to a same-file declaration or an unaliased named import. Receiver and
parameter bindings follow lexical scope. The call links to the type's exact
method as `INFERRED`.

Direct calls such as `deps.port.inspect()` also follow property declarations
from an explicitly typed parameter. The path can cross inline object types,
named object aliases and interfaces. Each annotation resolves in the file
that declares it, including named imports resolved through re-exports.
An optional property needs a non-null assertion or optional access on that
property's value, as in `deps.port?.inspect()` or `deps.config?.port.inspect()`.
Optional invocation such as `deps.port.inspect?.()` guards only the method.
An unshadowed `Pick` with literal keys permits only selected properties.
Computed properties, optional access on the root parameter, unresolved types,
and ambiguous declarations leave the call unlinked. AST cache schema 62
refreshes cached callers with these receiver facts.

TypeScript calls through local object destructuring such as
`const { commitQueries, retire: finish } = owner; finish()` can also produce
`INFERRED` edges. The receiver must be a required parameter annotated with a
non-generic named object alias or interface visible in the same file or via an
unaliased named import. The binding must be an unannotated `const` declaration
directly in a block, and the property must be a unique, directly declared
required method or a function-typed property of an object alias. Merged
interfaces in the same file contribute methods across their module-scope
declarations. The method needs an unambiguous spelling and its own graph node.
Overloads and accessors stay outside this resolution. Calls inside closures
retain the actual caller and call line. Default, computed, rest and nested
bindings, reassignments, and unresolved or ambiguous owners stay unlinked.
Changed callers reuse these member facts from unchanged declarations in the
persisted graph. Rebuild existing graphs with `graphify extract . --code-only --force`
to populate the new facts for unchanged declarations and callers, or to
refresh unchanged callers after their owner type changes. AST cache schema 60
invalidates cached embedded TypeScript scripts without these facts.

Java preserves package/import context for qualified receivers, typed
locals/parameters/fields, casts, and declared factory returns. Nested member
types inherited from resolved supertypes participate in lexical lookup; ambiguous
inherited types stay unlinked. Qualified type paths bind their lexical prefix
before following member types, without falling back to an unrelated owner.
A qualified creation such as `new Host.Base()` uses that same type lookup.
Only an explicit constructor on the resolved type can supply the constructor
target. An implicit constructor is represented by the type itself. Incremental
updates revisit callers of a changed Java type or constructor so adding or
removing the explicit constructor can move the call between these nodes.
Inherited field types, including static-field chains, resolve in their declaring
type's package/import and lexical context rather than the calling subclass's.
A Java method reference (`svc::run`, `this::run`, `Type::run`) types its receiver
the same way and links as an INFERRED `indirect_call`; `Type::new`, an overloaded
name, and a reference outside a method or constructor body get no edge.
C# passes the complete declared receiver name to
its namespace/alias/nested-type resolver, honoring lexical shadowing before
absolute namespace matches. Qualified member-type lookup includes resolved
base classes, with directly declared nested types hiding inherited candidates.
Kotlin declarations persist their package as namespace metadata so explicit
singleton imports also resolve against unchanged files; import aliases constrain
only their local binding name. An unqualified Kotlin function reference (`::isOk`)
links as an INFERRED `indirect_call`; a qualified one (`svc::run`) gets no edge.
A Kotlin function parameter shadows a same-named method only when it can
accept the call. For a literal, a variable of known primitive or string type,
or a lambda, the cross-file pass can rule out a callback input that resolves
to a unique Kotlin class. Missing, ambiguous and aliased external declarations
remain unresolved. The caller records the input names so incremental updates
can recheck the call even when an alias replaces a class in another file.
Swift preserves qualified nested receiver names
in static calls and parameter/property annotations and resolves names in
the caller's lexical type scopes before module-level definitions; an unrelated
nested declaration does not shadow a top-level type. Qualified constructor
initializers retain their complete type path for local receiver typing without
reintroducing bare-method fallback. Static calls do not require
a local variable-type table. Ambiguous or absent
explicit targets stay unlinked rather than falling back to an unrelated name.

AST cache schema 47 retires flat nested IDs and incomplete scope facts.
Unchanged type metadata is preserved by CLI/watch incremental resolution.
Editing a Java provider also refreshes its recorded importers, indexed Java
package peers, and transitive import/re-export dependents in both incremental
commands. Package membership comes from persisted Java type facts, not directory
names, so callers without imports are included. This conservatively
includes body-only edits, since provider declarations can change which method an
unchanged caller selects. Files outside these dependencies and no-op updates stay
out of the batch.
Dependencies without a recorded import path or shared indexed package still
require a forced rebuild, including references from a newly adopted package.
Existing persisted graphs and source-evidence artifacts with old IDs require
a full code rebuild: `graphify extract . --code-only --force`.

Unresolved Python direct calls through unconditional top-level `from ... import ...`
statements constrain name-based fallback to the imported name and module. An
external import does not bind to an unrelated same-named corpus symbol, and an
alias cannot acquire a second target named after the alias. This guard runs after
per-file cache loading, including on changed-file extractions with unchanged
resolution context; it does not change callback or function-local import handling.
Explicitly supplied callers outside the scan root retain their existing fallback.
Previously emitted false edges are removed when their caller is re-extracted.
The binding is constrained to the module the import names directly; a call through
a plain (non-package) module that re-exports a same-named symbol from elsewhere is
left unresolved rather than chased one hop further, so a genuinely ambiguous
re-export is dropped instead of guessed (package `__init__` re-exports still
resolve through the symbol-resolution pass).

A Python lambda parameter shadows same-named callables in its body. Bare calls
through that parameter and references to it as a callback skip both in-file
lookup and corpus fallback. The binding check applies Python's Unicode
identifier normalization and class-private name mangling. A lambda's own
parameters do not shadow names in its default expressions.
AST cache schema 54 invalidates fragments built before this rule. For an
existing graph, run `graphify update . --force` to refresh unchanged callers.

A nested Python function also sees the parameters and locals of every enclosing
function (class bodies are skipped, as in Python). A captured variable passed
as a callback, listed in a collection or called bare is a value, so it never
binds to a same-named function in the corpus. A `def` in an enclosing function
is not such a binding and still resolves through the lexical scope map. A name
declared `global` in the nested function or a function between it and the
binding names the module binding, and a comprehension target stays inside its
comprehension, so neither hides a module-level callable.

Maven manifest ingestion parses XML namespace declarations before normalizing
tags in the root namespace for package and dependency lookups. Default and
prefixed declarations share the same package identity; foreign namespaces and
managed/plugin dependency scopes do not become project dependencies.

Terraform/HCL per-file AST results record the scope used to mint their node IDs.
After a cache hit, extraction consumes that scope to rewrite node IDs and edge
endpoints relative to the current scan root, including when the cache was copied
from another checkout. Module-source topology is still resolved against the
current permitted corpus. The scope marker is internal and is not exported in
the graph. AST cache schema 33 retires entries without this marker; the semantic
cache is unchanged. Existing graphs with stale absolute Terraform IDs need a full
code rebuild: `graphify extract . --code-only --force`.

Every extractor returns:

```json
{
  "nodes": [
    {"id": "unique_string", "label": "human name", "source_file": "path", "source_location": "L42"}
  ],
  "edges": [
    {"source": "id_a", "target": "id_b", "relation": "calls|imports|uses|...", "confidence": "EXTRACTED|INFERRED|AMBIGUOUS"}
  ]
}
```

`validate.py` enforces this schema before `build()` consumes it.

`graphify section` and the `get_section` MCP tool return the text of a Markdown
heading's section (`graphify/sections.py`). The section's end is found at read
time from the current file, not stored: it is the line before the next heading
of the same or a shallower level, by the extractor's own heading, fence and
frontmatter rules, so a section includes its subsections and an edit inside it
never leaves a stale range. Reads are confined to the project root, the body
goes through `redact_secrets`, and the text never enters graph.json, so graphs
built before this existed work without a rebuild.

Validation reports list/object enum values as schema errors. Graph assembly
repairs structured `file_type` values to `concept` and structured `confidence`
values to `INFERRED`, without fabricating a confidence score, so malformed
semantic fields cannot abort an otherwise usable build.

JS/TS calls through default imports of directly default-exported object literals reuse existing static method nodes.
Members match the imported module path, exact label and source line. Lexically shadowed receivers, constructor calls,
spread, computed keys, accessors, duplicate keys and dynamic aliases are not inferred. These files bypass the per-file
AST cache, so resolving these cross-file calls does not require an AST cache schema bump.

A CommonJS `require('<string>')` is an `imports_from` edge wherever it appears, not only as a declarator's value:
an array element, a call argument, an object value, an assignment, a bare statement or a return value. At module
level the edge comes from the file; inside a function body it comes from that callable, as a declared require there
does. A computed specifier, `require.resolve(...)` and `obj.require(...)` name no known module and give no edge.


## Semantic provenance during file-node folding

`build_from_json()` normally folds an evidence-free semantic mention of a
filename into its unique AST file-self node (Pass 2b, #3344); references to
that mention are rewired to the AST node. A cross-source semantic record that
contains its own `rationale`, source URL, author/contributor, capture time,
or metadata is **not** a disposable mention: a label-only fold would discard
its explanation or attribution. Such records remain separate even when their
label matches a unique AST file node. This is intentionally conservative:
a richly annotated mention may remain distinct until an explicit
provenance-preserving merge is available. The saved-semantic-node shrink guard
uses the same rule and still rejects any unexplained loss. Same-source AST/semantic twins that are evidence-free keep their
existing exact-path merge rule (#4389/#4391), but an independently evidenced
semantic YAML/document record is retained across a later AST extractor
upgrade. If AST disambiguation path-qualifies a file-node label, the shrink
guard accounts for a plain same-source fold using the exact source identity
instead of accepting a mere basename collision.

## External import stubs on re-cluster

`cluster-only` and `label` keep external import stubs already present in
`graph.json`, even when a filtered graph has no remaining links to them.
Pruning those stubs belongs to extraction. The normal shrink guard still
checks the graph before the report or labels are written.

## Edge direction in graph.json

`graph.json` is written `"directed": false`, but every link is directed: **arc order is the direction** (`source` → `target`, #563). Older canonicalized files carry it in `_src`/`_tgt` markers instead, and those win where present (#2309).

A plain `json_graph.node_link_graph()` load loses this: an undirected graph re-orders each edge's endpoints by node-list position. Load through `paths.load_node_link_graph()` (or apply `paths.restore_arc_direction()` to the raw dict first), which stamps `_src`/`_tgt` on every edge. Then read direction as `data.get("_src", u)` / `data.get("_tgt", v)`, never from `u, v`. Anything that writes graph.json back out pops the markers into arc order first, as `export.to_json()` does.

## Confidence labels

| Label | Meaning |
|-------|---------|
| `EXTRACTED` | Relationship is explicitly stated in the source (e.g., an import statement, a direct call) |
| `INFERRED` | Relationship is a reasonable deduction (e.g., call-graph second pass, co-occurrence in context) |
| `AMBIGUOUS` | Relationship is uncertain; flagged for human review in GRAPH_REPORT.md |

Go member calls, including same-file calls, resolve through declared receiver types and
carry `INFERRED` confidence. Bare calls to package-level functions remain `EXTRACTED`;
unknown or ambiguous receivers do not bind by method name alone. AST cache schema 37
retires Go entries created before these receiver-binding rules.

A C++ type reference written with a project qualifier (`Clock::duration`,
`net::Conn`) binds only to a definition whose qualified name ends with what was
written, in the same file or across files. A same-tail declaration under
another qualifier, a field, or a definition without a recorded qualified name
(such as a class-scoped alias) is not a match; the reference then keeps a
sourceless stub of its own. `std::` names keep their own stubs (#5219).
A qualifier that is a namespace alias declared in the same file
(`namespace N = outer::net; N::Conn`) is expanded to the namespace it stands
for first, and a namespace- or file-scope `using`/`typedef` alias records its
qualified name, so `Clock::duration` binds to `namespace Clock { using duration = ...; }`.

C++ member chains such as `client.actions->Execute()` use lexical local/parameter
bindings and class-scoped field declarations, including fields in unchanged headers.
Raw pointers and single-type-argument `std::unique_ptr<T>` / `std::shared_ptr<T>`
receivers are supported; `.` does not unwrap a smart pointer. Resolved instance
calls are `INFERRED` static-type relationships, not proof of runtime dispatch.
Unknown/shadowed types, ambiguous class identities, unresolved aliases, custom
pointer wrappers, containers, and computed receivers are not guessed. AST cache
schema 41 retires entries without receiver chains and persistent class fields.

C++ receiver types also follow ordinary `using` and `typedef` aliases, including
raw-pointer and supported smart-pointer aliases. Lookup preserves spelling,
lexical block/namespace/class scope and declaration order, and only traverses
explicit includes preceding the receiver declaration. Alias targets resolve in
their declaring scope; unsupported aliases still hide outer declarations.
Qualified-name prefixes also block outer lookup. Namespace aliases and later
class-scoped declarations in complete-class contexts remain unresolved.
Anonymous namespaces retain their enclosing named lexical scope through an
internal lookup placeholder. This placeholder never becomes a class identity;
anonymous-local types and unknown aliases still block outer lookup.
Direct namespace directives and qualified using declarations participate in this
lookup. Alias templates, dependent targets, transitive using directives, arbitrary
template types and cyclic or ambiguous aliases remain unresolved. Alias expansion
stops after 32 steps. Conditional aliases remain unknown shadowing declarations,
except inside a whole-file `#ifndef`/`#define` header guard without alternatives or
an `#undef`. File nodes persist
lexical type/alias facts and include offsets; class nodes persist field declaration
offsets, so unchanged headers support incremental receiver resolution.
C++ parsing normalizes CRLF to LF before collecting lookup facts and call sites,
keeping their byte coordinates consistent across line endings without editing
source files. Mixed LF/CRLF files use the same coordinates.
Field spellings and aliases resolve where declared; an exact forward-declared
type may then be completed by a unique definition visible at the member call.
Definition facts preserve same-file declaration order. Missing, unincluded or
ambiguous definitions remain unresolved, and base types still require completeness
at their declaring class rather than at a later call.
Includes nested in namespace, class or function scopes do not supply global type
visibility; their injected declarations are not modeled. Header guards and global
linkage wrappers preserve ordinary include visibility.

C++ inherited receiver fields and methods follow literal, explicitly reachable
base types. A class declaration hides the same name in every base, including
unknown fields, aliases, nested types and enum constants. Multiple inheritance
resolves only one unambiguous member path; diamonds, unknown/dependent bases,
virtual-base paths, inherited overload families and walks exceeding 32 classes
stay unresolved. Calls retain their declared static receiver target, without
inferring runtime virtual dispatch. AST cache schema 51 retires entries without
the lexical type and inheritance facts or with pre-normalization byte offsets.
This pass covers explicit receiver calls and field chains; unqualified bare calls
retain the existing lexical resolver. Smart-pointer recognition requires an
unshadowed `std` prefix (or explicit `::std`); custom wrappers remain unresolved.
Rebuild existing graphs with `graphify extract . --code-only --force` to populate
unchanged headers before relying on changed-file-only updates.

C++ plain class/struct forwards fold into a unique exactly qualified definition
only when one declaration file reaches the other through unconditional, exactly
resolved quoted includes in the scanned corpus. The definition keeps its ID and
source site; `metadata.cpp_declaration_sites` retains every folded forward site.
`_cpp_reconcile_files` records the source and include-proof files so CLI/watch
updates re-extract the live group after an edit, deletion, or exclusion. New pairs
refresh exact-identity candidates from the permitted unchanged corpus before
the same proof checks run. A whole-file `#ifndef NAME` / `#define NAME` guard is
recognized structurally; feature expressions are never evaluated. Unrelated
same-name files, multiple definitions, templates/specializations, nested/local or
anonymous scopes, and other conditional declarations/includes stay separate.
A common third file including both declarations
does not establish equivalence in this pass.
Non-template members with empty parameter lists also fold a unique declaration/body pair
under one proven owner when literal return type, return pointer/reference shape,
cv/ref qualifiers and noexcept spelling match, backed by the same exact include
proof. The declaration keeps its ID and source site, and the body site remains
in `definition_file` / `definition_location`; body calls are rewired to that ID.
Persisted `_cpp_member_records` retain unsupported or multiple syntax records so
overload families, normalized-name collisions, multiple bodies, conditional
members, pure/defaulted/deleted methods and uncertain signatures do not fold.
Parameter-bearing methods, equivalent type aliases/spellings, templates and
general overload resolution remain outside this repair.
AST cache schema 43 retires records without class/member facts and exact include proofs;
rebuild existing graphs with `graphify extract . --code-only --force`.

C++ template wrappers preserve member ownership, including reference-returning
declarations and matching same-file qualified definitions. Explicit calls such
as `worker.Tick<int>()` resolve through the existing declared-receiver rules;
dependent, unknown and ambiguous receivers do not acquire guessed targets.
This includes dependent `typename` locals/fields and template-template parameters;
an inner template's own parameter names do not shadow the surrounding corpus.
These are method-family nodes, not overload/specialization resolution. Same-file
primary owners such as `template<class T> void Box<T>::Run()` reuse a declared
member only with unique owner/member declarations, plain ordered type parameters,
and matching parameterless primitive-returning signatures (including cv/ref and
bare noexcept qualifiers). Specializations, overloads, dependent signatures,
constrained/defaulted/variadic templates, nested or shadowed owners, and cross-file
template declaration/definition merging remain outside this bounded normalization.

When conditional directives break an initializer or argument list, C++ extraction
can recover separate, byte-preserving branch views. It does not evaluate defines,
read includes, invoke a preprocessor or enumerate configuration combinations.
Recovery is bounded to 128 conditional groups and 32 branch views; malformed,
still-invalid, conflicting, unattributable or over-budget inputs retain their original parse
errors. File-node `metadata.cpp_conditional_recovery` records original errors,
branch ranges and coverage; guarded records carry `metadata.cpp_conditions`.
The file range map also applies to later resolver-created edges and parked C++
calls; cross-repository linking carries the representative callsite's guards to
its inferred edge while retaining the existing callee/receiver deduplication.
This is static branch-wise syntax coverage, not proof that all branches execute together.
AST cache schema 43 invalidates older template and conditional recovery records.

## Adding a new language extractor

1. Add an `extract_<lang>(path: Path) -> dict` function following the existing pattern (tree-sitter parse → walk nodes → collect `nodes` and `edges` → call-graph second pass for INFERRED `calls` edges). New languages go in their own module under `graphify/extractors/` - see `graphify/extractors/MIGRATION.md`; `extract.py` re-exports them while the existing ones are ported out of it.
2. Register the file suffix in `extract()`'s dispatch table and in `collect_files()` (both in `extract.py`).
3. Add the suffix to `CODE_EXTENSIONS` in `detect.py` and `_WATCHED_EXTENSIONS` in `watch.py`.
4. Add the tree-sitter package to `pyproject.toml` dependencies.
5. Add a fixture file to `tests/fixtures/` and tests to `tests/test_languages.py`.

## Search hook scope

The search hook omits project hints when a structured Grep path or every literal
target of a simple grep/rg command resolves outside the project. Mixed targets,
implicit paths, shell composition/expansion, wrappers, unknown options and
unmapped Windows shell drive paths retain the advisory hint. It does not execute
shell input or change search permissions.

## Security

All external input passes through `graphify/security.py` before use:

- URLs → `validate_url()` (http/https only) + `_NoFileRedirectHandler` (blocks file:// redirects)
- Fetched content → `safe_fetch()` / `safe_fetch_text()` (size cap, timeout)
- Graph file paths → `validate_graph_path()` (must resolve inside `graphify-out/`)
- Node labels → `sanitize_label()` (strips control chars, caps 256 chars)

See `SECURITY.md` for the full threat model.

## Testing

`analyze.suggest_questions()` interleaves candidates across question types before
applying its result limit (seven by default). This keeps ambiguous relationships
from hiding bridge, inferred-relationship, isolation, and low-cohesion signals.
The existing candidate order within each type is preserved; if the limit is smaller
than the number of available types, their generation order determines priority.

One test file per module under `tests/`. Run with:

```bash
pytest tests/ -q
```

The test suite is designed to avoid network access and uncontrolled filesystem effects; most tests are isolated with temporary directories and environment fixtures.

Python nested class ids include their enclosing class id. Same-named nested
classes under different parents retain separate definitions, methods, and
containment edges; top-level class ids are unchanged. AST cache schema 7 prevents
older cached definitions from retaining the collapsed identities.

Python injected fields retain an unchanged parameter/local's declared class
through `self.field = value`. A local assigned a member-call result can use the
resolved method's single scalar return-type reference. The link uses the exact
producer call's byte span, not a same-line argument or a bare method name.
Unknown types, conflicting assignments, shadowed names, container returns, and
ambiguous return references emit no inferred call. Resulting call edges remain
`INFERRED`. Changed-caller rebuilds carry unchanged methods' return-type references
as resolver context. Changes to a producer's return annotation require a full
rebuild to recompute unchanged callers' inferred relationships.

Python direct module-level constructor assignments (`g = Service()`) retain the
class for member-call resolution inside functions, including an imported alias
or a lowercase class rebound to its instance. The constructor must be declared
or imported before the assignment and resolve to a unique visible class by exact
spelling. Local shadowing, other module bindings, conditional assignments and
dynamic namespace mutation leave these calls unresolved. Qualified constructors
and decorated classes are not inferred by this pass. Edges remain `INFERRED`;
AST cache schema 37 retires Python entries without the instance marker.

A Python method called on a fresh instance, `Cls().m()` or `mod.Cls().m()`,
is typed by the class its constructor names, as `obj = Cls(); obj.m()` is. The
class must be unique, visible from the caller's file and own `m`. A factory or
alternate constructor (`make().m()`, `Cls.from_url().m()`) names no class and
stays unresolved. Edges are `INFERRED`.

C# partial types merge across files by their path inside the namespace,
enclosing types first and each with its arity (`` Outer`1.Inner ``), within one
assembly. Nested halves merge only under the same enclosing chain, and `Foo` and
`Foo<T>` stay separate types. AST cache schema 9 retires cached C# results that
lack this path. The merge runs after colliding ids are salted apart by path, so
a half whose file stem collides with another file's (`Spec.cs` and `_Spec.cs`,
`Cfg/Helpers.cs` and `Cfg_Helpers.cs`) still merges and keeps its members.

PHP class names written in source (`Foo::class`, `Foo::BAR` class constants and
enum cases, plus type hints) resolve with PHP's own name-resolution rules in
`_resolve_php_type_references`: `use` alias, same namespace, or a leading-`\`
FQCN, each tying the reference to the one declaration with that FQN (`EXTRACTED`).
For `Foo::class` and type hints the extractor records the name as written on the
edge (`_php_raw`, stripped before output); `Foo::BAR` is parked as a `raw_calls`
entry instead (next paragraph) that the same pass annotates with the scope's
resolved class (`php_scope_nid`). `self`/`static` map to the enclosing class. A name imported
from outside the corpus keeps the shared FQN-labelled external stub; a
`::class` that resolves to neither is dropped, never guessed. Not covered:
`Foo::class` in a method's parameter default, a `new \A\B()` or static call
written with a qualified name (those still resolve by bare name), and
`namespace` blocks that mix several namespaces in one file. AST cache schema 18
retires results without the written name.

C# constructors (instance, static and a type's primary constructor) are nodes
owned by their type through a `method` edge, labeled `.TypeName()` with
metadata `kind: "constructor"`. The id is the one a method named after the type
would get, `_make_id(type_id, TypeName)`; each further signature is salted like
a method overload, a static constructor is its own `static` signature, and when
a member spelled like the type in another case (`foo()` in `Foo`) already owns
that id, the constructor takes a salted one, so no existing id moves. Calls in
a constructor's body and `: base(...)`/`: this(...)` arguments are its calls.
`new X(...)` keeps its edge to the type and also links the constructor whose
parameter count fits, as do `: base(...)`/`: this(...)`; two fitting overloads,
an unresolved base or an unbound type give no constructor edge. Constructors
stay out of every name-keyed call index. AST cache schema 40 retires C# entries
without them.

C# property and indexer accessor bodies (and expression bodies) are walked
with the member as the caller, and the member counts as owned by its type for
unqualified, `this.`/`base.` and partial-type lookups, like a method. It is never
a call target by name. An indexer is a `this[]` node (`defines`, context
`field`) with id `_make_id(type_id, "this")`, salted per signature and away
from a member spelled `This`. A user-defined operator or conversion is a
`.operator +()` / `.operator int()` node owned through `method`, with id
`_make_id(type_id, "operator", sha1(signature)[:6])`, since several conversions
share one parameter list. Existing ids do not move. AST cache schema 40.

A C# call receiver written as a dotted path of identifiers
(`Acme.Audio.Mixer.Reset()`, `Audio.Mixer.Instance.Play()`, `?.` forms, or a
`var` initialized from such a path) is read as a type path when no local,
parameter, or field/property visible through the caller's type, its bases,
enclosing types or `using static` is named like its head. A type or alias head
follows the qualified-name rules above; any other head is a namespace, bound at
the innermost enclosing namespace that declares it, with no fallback outward.
The whole path naming a type is a static call (`EXTRACTED`); a type path plus
one static member types the receiver by that member's declared type
(`INFERRED`), as `T.P.M()` does. A head that is both a type and a namespace,
a head that any nested type in the corpus is named like (whether it would read
as a type or as a namespace), and a path whose two readings both resolve stay
unlinked. `global::` receivers and longer static-member chains are not read.
The head check shares the limits of the receiver table it reuses: a name bound
only by a `catch` clause, a pattern, a `using`/`for` declaration, a query range
variable or a primary-constructor parameter, a member inherited from a base
type outside the corpus, and a type brought in by a `using` directive inside a
namespace block from outside the corpus are not seen as hiding a namespace.

R extraction preserves symbol-only bindings such as `%||%` as separate nodes.
When normal ID normalization removes an entire binding name, its UTF-8 bytes
provide a deterministic operator suffix within the same lexical owner. Its double
underscore separators cannot collide with an ordinary normalized binding ID. Local
call resolution stops if malformed scope metadata cycles.

PHP `Scope::MEMBER` accesses (`class_constant_access_expression`, member other than
`class`) are the only ones not emitted by the extractor: each is parked as a
`raw_calls` entry tagged `php_const_ref` and bound exactly once by the
`php_class_constant_refs` resolver (`Foo::class` stays with the paragraph above, so one
access never yields two edges). The scope class is the one `_resolve_php_type_references`
found with the PHP name rules; a member that is a case of that enum gets a
`references_constant` edge to the case node, any other member (PHP class constants are
not nodes) links to the class with the same relation. A same-named type in another
namespace is never picked, and an unresolved name gets no edge. Only a file the name pass
skipped (multi-namespace file, no parser) falls back to a unique unqualified name, and an
ambiguous one binds nothing. `self`/`static` resolve to the enclosing type; `parent` and
`$var::` get no edge. Case names match case-sensitively. `Enum::from/tryFrom/cases()`
(implicit statics with no method node) are `calls` edges to the enum, whose scope is
still found by unique name. AST cache schema 18.

PHP enum cases (`case_of` targets) are excluded from the cross-file call-resolution
indexes, including the case-folded one PHP functions use: cases are case-sensitive
constants and never call targets, so a global helper such as `app()` cannot bind to
`Enum::APP`. Incremental rebuilds forward `case_of` context edges so unchanged enum
files are excluded the same way. Other languages are unchanged (Swift payload cases
and Rust variants are callable).

PHP methods (`method` targets) are excluded from those indexes too: a plain function call
needs a function, and a method call carries a receiver (`$this->`, `Foo::`) that the member-call
resolvers handle. `dispatch(new X)` (the Laravel helper) therefore no longer binds to an
in-corpus static method named `dispatch`.

Laravel routes are modelled by `graphify/extractors/laravel/`, a registry resolver
(`laravel_routes`, PHP suffixes) that runs only for a Laravel project: `artisan` at the
scan root, or `laravel/framework` in `composer.json`. Any other PHP corpus comes out
byte-identical, even if it calls `Route::get`. `extract()` hands the pass its scan root
through `set_scan_context`; the pass reads route files with tree-sitter-php, resolving
every class name with `_php_fqn_from_raw`. It adds one node per route definition
(`metadata.kind == "laravel_route"`; label `GET /branches/{branch}`; metadata `verbs`,
full `uri` after group prefixes, `name` after group `as`/`name()` prefixes, `middleware`
as written after group inheritance minus `withoutMiddleware`, `abilities` from `can:`,
`action`, `partial`), contained by its route file, and two edge relations sourced at the
route: `handled_by` to the controller method (own, trait or in-corpus ancestor; a method
only a vendor class could declare gets no edge), the closure node, or the component class
of a full-page Livewire route, and `uses_middleware` to in-corpus middleware classes.
`EXTRACTED` means the route statement names the target; `INFERRED` marks what a
convention or a config table supplies: `Route::resource` expansion, and middleware
reached through an alias, a group (`web`, `api`, `$middlewareGroups`, `group()`) or the
global stack (`via` names which). Group context is inherited through closures,
`->group(__DIR__.'/x.php')`, `require`, `loadRoutesFrom`, `bootstrap/app.php`
`withRouting(web:, api:, then:)` and route service providers; an inheritance chain that
cannot be read as literals, or a route file nothing loads, still yields the route with
`partial: true` and a `partial_reason`. Filament panel providers become one
`filament_panel` node with `uses_middleware` edges for `->middleware()` and
`->authMiddleware()`. `route_name_index(nodes)` maps a route name to its node ids.
Not modelled: `Route::macro`/package-registered routes, resource
`shallow()`/`parameters()` (flagged `partial`), `creatable()`/`destroyable()`
singletons, `Route::group` string `namespace` beyond a literal, a route file included
from two groups (the first context wins), and Filament resource/page routes.

Order of the Laravel passes: `laravel_routes` first (route nodes), then, still inside
that resolver, the view/Blade/Livewire pass (it reads route metadata such as the `view` of
`Route::view`), then the second registry resolver `laravel_web`. Both later passes only
read route nodes, so both run after the routes exist. The two passes never emit the same
edge: view passes own `renders` to Blade files plus Blade-to-Blade/component/Livewire
edges, `laravel_web` owns `renders` to Inertia page files and `calls_route` /
`references_route`. The Blade text scan of `laravel_web` (`route('x')`) resolves the
Blade file through the same file node the view pass uses, so it adds no stub nodes.

`laravel_web` (`laravel/web.py`, same Laravel gate, runs after `laravel_routes` because it
needs the route nodes), links Laravel to Inertia/Vue:

- **Inertia pages** (`inertia.py`). `Route::inertia('/x', 'P', [...])` is a route node
  (`route_kind: inertia`, `inertia_page`, `inertia_props`). The page root is read from
  the `resolve:` option of the app entry (`resources/js|ts/{app,ssr,main,index}.*`:
  `resolvePageComponent(\`./Pages/${name}.vue\`, import.meta.glob('./Pages/**/*.vue'))`,
  `import(\`./Pages/${name}.vue\`)`); with no readable mapping the roots are
  `resources/{js,ts}/{Pages,pages}`. A literal name in `Inertia::render('P')`,
  `inertia('P')`, `inertia()->render('P')` or a route node becomes a `renders` edge
  (`EXTRACTED`) from the enclosing method, closure (Fortify `loginView(fn () => ...)`)
  or route node to the page *file* node. A dynamic name, a name no file matches, or one
  two files match (`About.vue` and `About.js`) gets no edge.
- **Props contract.** The edge carries `props` (literal keys of the array,
  `compact('a')`, `array_merge`, `->with()`) and `props_partial` when any part was not
  spelled out. The page node gets `inertia_page`, `inertia_props_passed`, and, when it
  declares props (`defineProps` object/array/type literal/same-file `interface` or
  `type`, `withDefaults`, Options-API `props`), `inertia_props_declared`,
  `inertia_props_undeclared` (passed, not declared) and `inertia_props_unused`
  (declared, never passed; skipped when a render call was partial, and `errors` plus
  the keys of `share()` of a class extending `Inertia\Middleware`, recorded as
  `inertia_shared_props` on that class, are not counted). Metadata only, never edges.
- **Named routes** (`ziggy.py`). A string-literal name in `route('x')` (Vue `<script>`
  via the AST, Vue template text, `.js`/`.ts`), PHP `route()`/`to_route()`/
  `redirect()->route()`/`Redirect::route()`/`URL::route()` and Blade text becomes a
  `calls_route` edge to the route node(s) with that name (`route_name_index`);
  `route().current('x')` becomes `references_route`. The source is the enclosing named
  function/method/closure when the graph has a node for it, else the file (a template
  usage belongs to the component). A name defined twice links every definition as
  `INFERRED` with `ambiguous`. Unknown names, computed names, `current('a.*')`
  wildcards, `$request->route('param')` and comments get no edge.

Edges are emitted for files extracted in the current run; the page contract reads every
rendering PHP file. Not modelled: pages resolved through a custom resolver function,
`Inertia::render` through a variable component, props passed through a variable
or `->toArray()`, React/Svelte page props, `ziggy` generated files, and auto-registered
(unimported) Vue components. Template-only component usage needs no pass: a template
component is always imported in `<script>`, which the JS import edges already cover.

JS side, independent of Laravel: a `}` and its `from '...'` on separate lines
(`export {\n  default as Tabs\n}\nfrom './Tabs.vue'`) is joined byte-for-byte before parsing
(tree-sitter ends the statement at `}`), and a named import through a barrel's
`export { default as X } from './X.vue'` resolves to the `.vue`/`.svelte` file node
when the barrel exports that name from exactly one module.

Laravel views, Blade and Livewire are modelled by the same package (`laravel/views.py`,
`viewcalls.py`, `blade.py`, `livewire.py`, driven by `viewpass.py` at the end of the
routes resolver; same gate, same scan root). One resolver maps a view name to the Blade
file node: `resources/views` plus literal `config/view.php` paths, `ns::a.b` through
`loadViewsFrom` / `View::addNamespace|prependNamespace|replaceNamespace` with literal
paths (a published `resources/views/vendor/<ns>/` wins), anonymous components
(`components/a/b.blade.php`, `a/b/index.blade.php`, `a/b/b.blade.php`,
`Blade::anonymousComponentPath(path[, prefix])`, `<x-ns::a>`), class components
(`App\View\Components\A\B`, `Blade::component`, `Blade::componentNamespace`; a class beats
an anonymous view) and view-name helpers recognised from their body
(`function theme_view($view, $area) { return "theme-{$area}::{$view}"; }`). A name that
is dynamic, matches no file, or matches several distinct files gets no edge, and a namespace
registered once with a non-literal path is never resolved. Runtime-decided locations (a
theme system's `replaceNamespace("theme-{$area}", ...)`) are declared by the project in
`.graphifyrc` (`laravel.view_namespace.<ns>=dir[,dir]`, `laravel.component_path[.prefix]=dir`;
first listed directory wins) and the edges that use them are `INFERRED` with
`via: "graphifyrc"`. Edges: blade file -> blade file `extends` / `includes` (`@include` and
its `If/When/Unless/First` forms, `@each`) / `uses_component` (`@component`); blade file ->
component class or anonymous component file `uses_component` (`<x-name>`); blade file ->
Livewire class or single-file component `uses_component` (`<livewire:name>`,
`@livewire('name' | \Fq\Class::class)`); PHP callable (or route node for `Route::view`) ->
blade file `renders` (`view()`, `View::make`, `view()->make`, `->view()` / `->markdown()`,
Livewire's `->layout('x')`, `loadView`, `new Content(view:|markdown:|html:|text:)`, `$view` properties and view-name
helper calls; literal names only); Livewire class -> its view `renders` (`EXTRACTED` when
`render()` returns one literal view, `INFERRED` for the `livewire.<name>` convention of a
class without `render()`); blade file -> Livewire method `binds_method` for
`wire:click|submit|...="save"` (arguments stripped; `$refresh`/`$set`/expressions give
nothing) and `$wire.save()`, only when exactly one component owns the view (`INFERRED`
when ownership came from the convention). A Livewire class is a class whose `extends`
reaches `Livewire\Component`; its names are `Livewire::component` registrations plus
`App\Livewire`-relative kebab-cased paths (a class elsewhere has none). Livewire 4
single-file components (`⚡name.blade.php`) become a `livewire_component` node with
`method` edges. Section/yield/stack names and `wire:model` properties are metadata on the
Blade file node (`metadata.blade`, `metadata.livewire`), not nodes. The legacy Blade
extractor's fake stub targets are flagged (`_drop`) and removed by `extract()` for every
Blade file of a Laravel project; outside one the old output is unchanged. Not modelled:
the `#[Layout]` attribute, `@includeFirst` beyond its first element, Volt functional
components, multi-file Livewire components, `Fortify::*View('name')`,
`Mail::send('view', ...)`, a class constant in `@livewire(...)` imported by `@php use`,
partials included from a Livewire view (they get no owner), `module_path()`-style path
helpers, a theme view that exists in two themes without a `.graphifyrc` choice, a plain view name
(`@include("partials/login-screen")`) that only resolves through a view directory a theme system
prepends to the finder at run time (`.graphifyrc` declares namespaces, not extra plain roots), and a
component name defined by both a class and a single-file component (ambiguous, no edge).

The Laravel data layer is a registry resolver (runs after `laravel_web`), `laravel_data` (`laravel/data.py`, same
gate and scan root; readers in `eloquent.py`, `migrations.py`, `validation.py`, `filament.py`,
`inflect.py`). Which classes are Eloquent models, FormRequests or Filament resources comes from
the resolved `inherits` edges (an in-corpus chain ending in an FQN-labelled external stub such
as `Illuminate\Database\Eloquent\Model`, `Illuminate\Foundation\Auth\User`, `...\Relations\Pivot`);
every class written in a body goes through `PhpFile.class_fqn` (`_php_fqn_from_raw`) and
`SymbolIndex.resolve_class`, so a name that is not exactly one in-corpus declaration gets no edge.
* Relations: a relation method (`return $this->hasMany(X::class, ...)`, first call on `$this`)
  yields `eloquent_<snake type>` (`eloquent_has_one`, `_has_many`, `_belongs_to`, `_belongs_to_many`,
  `_has_one_through`, `_has_many_through`, `_morph_one`, `_morph_many`, `_morph_to_many`,
  `_morphed_by_many`; `morphTo` has no static target) from the relation method node to the related
  class (`EXTRACTED`, `eloquent_type`, `method`, literal keys such as `foreign_key`, `pivot_table`),
  `eloquent_through` / `eloquent_pivot` to the intermediate / `->using()` model, and the method node
  gets `metadata.eloquent_relation`. The graph keeps one edge per node pair, so the model -> model
  summary edge (same relation names) names the pair by its first relation in source order and lists the
  others (an inverse `hasMany`, a through relation) in `also`; the method-level edges lose nothing.
* `casts_to` model -> class for `$casts` / `casts()` entries `'attr' => X::class` (`attributes`);
  primitives (`'datetime'`) are model metadata (`metadata.eloquent.casts`) only.
* `uses_model` calling method / closure -> model for `Model::where()` style static calls whose
  method no in-corpus model, ancestor or trait declares (`methods`); `self::`/`static::` and calls
  the call resolver already binds are not repeated. Related Phase-0 `references_constant` edges on a
  pair a typed edge covers in the same direction are superseded (`_drop`) at extraction; the opposite
  direction and incremental order are handled by `build.py` (see "One edge per node pair").
* Migrations: every `Schema::create|table|drop|dropIfExists|rename` in an `up()` of a
  `migrations/*.php` file is replayed in file-name order onto one `table:<name>` node per table
  (label = name, `metadata.kind == "db_table"` with `columns`, `foreign_keys`, `migrations`), contained by
  the migration that creates it; `alters_table` from the others. `foreign_key_to` table -> table:
  `references()->on()` / `constrained('t')` `EXTRACTED`, `constrained()` (plural of the column without
  `_id`) and `foreignIdFor(X::class)` `INFERRED` (`via`). A non-literal table name, raw SQL and
  composite keys are not modelled.
* `maps_to_table` model -> table node: `protected $table` (own or in-corpus ancestor) `EXTRACTED`,
  otherwise the naming convention `Str::plural(Str::snake(basename))` `INFERRED`, only when a migration
  defines the table. No convention for abstract models, Pivots or a `getTable()` override. The
  pluraliser (`inflect.py`) ports Doctrine's rule order; irregular words outside its lists are wrong,
  which is why the convention edge is `INFERRED`.
* Validation: in `rules()` of a FormRequest / Livewire component and in `->validate([...])`,
  `Validator::make`, `validator()`: `'exists:t,col'`, `'unique:t'` (also `connection.table` and a model
  FQCN), `Rule::exists|unique('t' | X::class)` -> `validates_table` to the table node (`fields`,
  `rules`; the model route is `INFERRED` when the model's table is by convention); `Rule::enum(X::class)`,
  `new Enum(X::class)` and `new MyRule(...)` -> `validates_with` to the in-corpus class (`rule_kind`).
  A string cut by a variable is read up to the dynamic part; a table name it may have shortened is dropped.
  Both branches of a ternary rule set (`'f' => $c ? [..] : [..]`) are read. `->validate($rules)` /
  `Validator::make($data, $rules)` with a variable read the arrays assigned to it earlier in the same
  function (`$rules = [..]`, `array_merge` of literal arrays, `$rules['field'] = ..`); a property
  (`$this->rules`) or a call result gives nothing. A class that `implements`
  `Maatwebsite\Excel\Concerns\WithValidation` owns its `rules()` like a form request.
* Filament: a class reaching `Filament\Resources\Resource` -> `filament_resource_for` (its
  `$model`), `filament_page` (`getPages()` entries, `Pages\ListX::route('/')` or `::class`, with `keys`
  and `route`) and `filament_relation_manager` (`getRelations()`, also inside `RelationGroup::make`).
Not modelled: relation methods in traits, relations built from variables or `$this->related()`,
Livewire `#[Validate]` attributes, `Rule::when`/macro rules, Filament `getModel()` and cluster
registration, `Schema` calls in non-`migrations/` files, and a table name stored in config.

Laravel runtime wiring (`laravel/runtime.py`, `console.py`, `dispatch.py`, `container.py`,
helpers in `phpread.py`; registry resolver `laravel_runtime`, same gate, runs after
`laravel_data`) models what the framework connects at run time. Class names go through
`PhpFile.class_fqn` (`_php_fqn_from_raw`) and `SymbolIndex.resolve_class`; whether a class is a
job, an event or a command is read from its own source (`extends` / `implements` / trait
`use`, resolved the same way), never from the graph's `inherits` edges, so an incremental
rebuild sees the same answer. A vendor ancestor (`ShouldQueue`, `Dispatchable`) is judged by its
FQN, which is why `X::dispatch()` works even though the trait it comes from does not resolve.

- **Commands and scheduler** (`console.py`). The class node of a command gets
  `command_name` / `command_signature` / `command_source` metadata (`$signature` before the
  first argument or option, else `$name`, else `#[AsCommand(name:)]`; the class must extend
  something named `*Command` or carry the attribute). `Artisan::command('sig', fn)` is a
  `laravel_command` node with a `handled_by` edge to its closure. One `laravel_schedule` node
  per `Schedule::command|job|call` statement (facade, `$schedule` parameter typed `Schedule`,
  or a variable named `$schedule`; `Console\Kernel::schedule`, `routes/console.php`,
  `withSchedule`), with `frequency` (the chain as written), `options`, and `cron` (the literal
  of `->cron('...')`, or derived from `daily()` / `dailyAt('13:00')` / `everyFiveMinutes()` /
  `weekdays()` ... with `cron_source: literal|derived`; no `cron` when the chain holds a method
  the table does not know). `schedules` goes entry -> command class, closure command, job class or
  closure; a name no in-corpus command declares (vendor), or that two declare, leaves the entry
  with `unresolved` and no edge. `invokes_command`: method/closure -> command for
  `Artisan::call|queue('sig' ...)` and `$this->call|callSilent('sig' | X::class)`.
- **Jobs and events** (`dispatch.py`). `dispatches`: caller -> job for `X::dispatch|dispatchSync|
  dispatchNow|dispatchAfterResponse|dispatchIf|dispatchUnless`, `dispatch(new X)`,
  `dispatch_sync/now`, `Bus::dispatch(new X)`, `Bus::chain|batch([...])` (nested arrays),
  `->chain([...])`, `X::withChain`, `$this->dispatch(new X)` and `Queue::push`. A static
  `X::dispatch()` needs the class (or an in-corpus ancestor / trait) to list the Bus
  `Dispatchable`, `ShouldQueue` or `Queueable`, and the corpus not to define `dispatch` itself;
  a class under `Jobs/` that has some vendor ancestor and calls an unseen `dispatch` is
  `INFERRED` (`via: jobs-directory`). `dispatches_event`: `event(new E)`, `broadcast`,
  `Event::dispatch|until`, `E::dispatch()` with the Events `Dispatchable`. `notifies`
  (`->notify(new N)`, `Notification::send`), `sends_mail` (`Mail::...->send|queue|later(new M)`).
  `listens_to`, listener or closure -> event: `Event::listen(E::class, L::class | [L::class, 'm'] |
  'L@m' | closure)` and `Event::listen(fn (E $e) => ...)`, `$listen` / `events()` / `listens()` of a
  `*ServiceProvider` (`JobPipeline::make([J::class, ...])` makes each job the listener),
  `subscribe(Dispatcher $events)` bodies, `#[ListensTo]`; `EXTRACTED`. Laravel's auto-discovery
  (`handle*` / `__invoke` first parameter typed with the event, in a class under `app/Listeners`)
  is `INFERRED` (`via: auto-discovery`) and skipped where a registration already pairs the two.
  A vendor event is the external stub node of the imported class (no stub, no edge).
  `observes`, observer -> model: `Model::observe(O::class | [..] | new O)` (also `static::`),
  `#[ObservedBy]`.
- **Container** (`container.py`). `binds`: `$this->app|app()|App::` `bind|singleton|scoped|instance`
  (and `*If`) with `A::class` and a concrete given as `B::class`, `fn () => new B`,
  `function () { return $app->make(B::class); }`, plus `$bindings` / `$singletons`; `EXTRACTED`.
  The source is the abstract (in-corpus class, else the external stub of the imported vendor
  class), or the registering method when the abstract is a string alias; the edge says
  `abstract`, `binding`, `conditional` (inside an `if`) and `alternatives` (the abstract has other
  concretes or an unreadable binding). Self-bindings and closures that do more than create one
  class give no edge. `facade_for`: a class declaring `getFacadeAccessor()` -> the class it
  returns (`EXTRACTED`), -> the one concrete a string accessor is bound to (`EXTRACTED`), and a
  second edge to the one concrete an abstract accessor is bound to (`INFERRED`, `via: binding`).
- **Graph collapse.** See "One edge per node pair" below: `build.py` keeps the runtime edge over
  a `Foo::class` mention, and `binds` over `implements` / `inherits` / `mixes_in`.

Not modelled: string event names (`Event::listen('user.created', ...)`), `dispatch($variable)`,
model `$dispatchesEvents`, `withEvents(discover: [...])` directories other than `app/Listeners`,
contextual bindings (`when()->needs()->give()`), `extend` / `alias`, bindings registered by
packages, a `$schedule` that is not typed or named `schedule`, `Schedule::exec`, schedule
frequencies the cron table does not know (the entry keeps `frequency`, no `cron`),
`Artisan::call(X::class)`, `$aliases` of a command, and resolving a call on an interface-typed
property to the bound concrete method (the typed-receiver edge still points at the contract; the
`binds` / `facade_for` edges are what link it to the concrete class).

Laravel authorization and keys (`laravel/authz.py`, `keys.py`, driven by `authzkeys.py`;
registry resolver `laravel_authz_keys`, same gate, runs after `laravel_web` (and last of the Laravel passes) because it reads the route
nodes). Nodes: `laravel_ability` (label `ability:create-branches`, id = slug + hash of the name),
`laravel_config_key` (`config:app.name`), `laravel_translation_key` (`lang:messages.welcome`).
- **Abilities.** A node exists for a literal `Gate::define('x', ...)` (also `Gate::resource`,
  which defines `res.view` etc. for the policy methods that exist) and for a name some check uses that
  equals the string value of exactly one in-corpus enum case (spatie-style `PermissionEnum`; the link
  ability -> case is `references_constant`, `INFERRED`, rule in the edge). `Gate::define($dynamic, ..)`
  and abilities nothing defines get no node. `handled_by` (`EXTRACTED`) goes to the closure, the
  `[C::class, 'm']` / `'C@m'` / invokable method; a closure the extractor has no node for gets none.
  `checks_ability` (`EXTRACTED`, the name is written in the source) goes from the enclosing method /
  closure (the file for Blade) to the ability for `Gate::allows|denies|check|authorize|inspect|any|none`
  (also through `Gate::forUser()`), `->can|cannot|cant|canAny()` on any non-`Route` receiver,
  `$this->authorize()`, `$this->middleware('can:x')` and Blade `@can|@cannot|@canany|@elsecan` /
  `->can()` text; from a route node for the `can:` entries of its effective middleware (`can:x`,
  `->can('x')`). The argument may be a literal, `Enum::CASE->value` or `Enum::CASE`. `Gate`, `Config` and
  `Lang` count only when the written name resolves (PHP name rules) to the Laravel facade or the global
  alias.
- **Policies.** `policy_for` (policy class -> model): `Gate::policy(M::class, P::class)`, the
  `$policies` array and `#[UsePolicy(P::class)]` are `EXTRACTED` (two different policies for one model
  = none); Laravel's `guessPolicyName` convention (deepest `...\Policies\XPolicy` that exists) is
  `INFERRED`. When a check names the model statically (`X::class`, `new X`, a typed parameter of the
  enclosing function; Blade only a qualified `Fq\X::class`; route `can:ability,Fq\X`) and the policy
  declares (or inherits) the ability as a method, `checks_ability` goes to that policy method
  (`INFERRED`, `via` = how the policy was found) instead of an ability node. An unknown model, a model
  without a policy or a missing method gives nothing.
- **Config keys.** `config/**/*.php` and files registered with `$this->mergeConfigFrom(literal path,
  'key')` give one node per literal leaf (`app.name`), contained by the file; a list (no string keys), or
  an array nested deeper than 4 levels, is a leaf; numeric/computed keys are skipped; `env('X', d)`
  names go to `metadata.env` / `env_default`. `config('a.b')`, `config([..])` (`access: set`),
  `Config::get|string|...`, `config()->get()`, `app('config')->get()` and Blade `config('a.b')` give
  `reads_config`: `EXTRACTED` to the exact leaf, `INFERRED` (`resolved_as: parent`) to the nearest leaf
  above the key (`config('app.providers.0')`), `INFERRED` (`resolved_as: file`) to the config file for
  a key naming a whole branch of one file. Two files defining one key = every definition, `ambiguous`.
  One edge per (usage, key): repeated reads collapse onto the first.
- **Translation keys.** `{lang,resources/lang}/<locale>/<group>.php` (nested arrays to `group.a.b`)
  and `loadTranslationsFrom(literal path, 'ns')` (`ns::group.key`) give one node per key across all
  locales (`metadata.locales`, `missing_locales`; source file = the `en` file, else the first locale),
  JSON lang files (`lang/<locale>.json`) one node per string. A key gets a node only when some usage
  reads it: defining every string added +40% nodes on two of the six measured apps (the
  lang files hold more strings than the code reads), so unused keys stay out of the graph (the
  pass logs `translation_keys_defined` / `translation_keys_used`). `__()`, `trans()`, `trans_choice()`,
  `Lang::get|choice|has`, Blade `@lang` give `uses_translation` (`EXTRACTED`); JSON keys win over
  `group.key` as in Laravel. A `group.key`-shaped name no file defines is not linked; the usage file
  records it in `metadata.missing_translation_keys` (and a count; free text such as `__('Save')` is just a
  default-locale string and is not reported). Keys of an array branch (`__('messages.errors')`) are not
  missing and get no edge.
- Edges and nodes are emitted for files extracted in this run, like the route pass; the indexes read every
  file. Not modelled: `Gate::before/after`, `authorizeResource`, `permission:`/`role:` middleware
  (spatie), abilities from `$user->hasPermissionTo()`, class constants as ability names, a model passed
  through a property or a call, `lang/vendor/` overrides, JSON translations of package paths,
  `module_path()` / `config_path()` style paths in `mergeConfigFrom`, `config()` keys built at runtime,
  config values returned by `array_merge(...)` and Vue/JS `$t()` calls.

**Final order of the Laravel passes.** `laravel_routes` (route nodes, then the view/Blade/Livewire
pass inside it) -> `laravel_web` -> `laravel_data` -> `laravel_runtime` -> `laravel_authz_keys`
(`extract.py` registration order). Only `laravel_web` and `laravel_authz_keys` read the route
nodes, so they must come after the routes; `laravel_data` and `laravel_runtime` read class and
method nodes plus source files and are independent of each other and of the authz pass. They never
emit the same relation, with one overlap: `laravel_authz_keys` links an ability to an enum case with
`references_constant`, a pair neither of the others touches.

**Incremental rebuilds.** Every Laravel pass emits an edge only for the files it was handed
(`fresh`), but the edges join files through names declared elsewhere (`route('x')` in a Vue file
and the route named `x`; `Schedule::command('sig')` and the command declaring `sig`; a model and the
migration that creates its table; `config('a.b')` and the config file). A hook rebuild
(`_rebuild_code(changed_paths=...)`) re-extracts only the changed files, which left an unchanged
file's edge stale after its target was renamed and missing after the target appeared.
`laravel.project.widen_incremental_targets` closes that: when a changed or deleted file is PHP, Blade,
Vue or JS/TS in a Laravel project, `extract_targets` becomes every such file of the project (the
per-file AST cache makes the unchanged ones cheap), so the passes run over the same input as a
`--force` build and the old Laravel edges of every one of those files are replaced by reconcile's
ordinary source-file ownership. A change to anything else (Markdown, JSON) and any non-Laravel
project keep the exact changed-files-only behaviour. `tests/test_laravel_incremental.py` compares the
incremental graph with a fresh full build. Not covered: a changed `lang/*.json` or `composer.json`
alone (not code files, so the rebuild is skipped as before).

**Cost of the Laravel passes.** Every pass walks the PHP trees it needs, so the walk is the cost.
`phpsrc.typed_nodes(root, types)` lists the nodes of given types through tree-sitter's query engine
(document order, an enclosing node before the nodes in it, identical to a filtering depth-first walk) and
replaces the Python-level whole-tree walks (calls, class declarations, `use`/namespace headers,
assignments, `Schema` calls). The remaining shared work is memoized for the run: a node's root-relative
path and a file's namespace (`symbols.py`, cleared with the scan context). A PHP tree is not kept
between passes (about 40x the source size, so a large app would hold gigabytes).

**One edge per node pair.** The built graph keeps one edge per node pair, and the PHP extractor
adds a plain `references_constant` for every `Foo::class` mention, so two facts about one pair
would otherwise be decided by edge sort order (relation name). Two places handle it, and they
agree on the rule "the wiring edge stays, the plain mention is noted, nothing is lost":

- At extraction, `laravel_data` marks a same-direction `references_constant` that a typed
  `eloquent_*` / `uses_model` / validation / Filament edge covers with `_drop` (it carries the
  mention's line already), and its model -> model summary edge names a pair by its first relation
  and lists the others in `also`.
- In `build_from_json` (`build.py`), `_outranks_class_mention` covers every wiring relation:
  the runtime ones (`schedules`, `invokes_command`, `dispatches`, `dispatches_event`, `notifies`,
  `sends_mail`, `listens_to`, `observes`, `binds`, `facade_for`) and the data ones (`eloquent_*`,
  `filament_*`, `casts_to`, `uses_model`, `maps_to_table`, `foreign_key_to`, `validates_table`,
  `validates_with`). Against `references_constant` on the same pair - in either direction and
  whichever arrives first - the wiring edge is kept and `references_constant` is added to its
  `also_relations`. A `binds` edge likewise beats `implements` / `inherits` / `mixes_in` on its
  pair and records the type link in `also_relations`. This covers what extraction cannot: the
  reverse direction (`Branch` mentions `Client::class` while `Client` -> `Branch` is
  `eloquent_has_many`), and the runtime edges, which the data pass does not see.

### Same-ID AST / semantic provenance during extractor upgrades (#4896)

A newly supported AST extractor can mint an ID that is already owned by an
independently evidenced semantic node in a saved graph, even when the two nodes
refer to the same file. Watch reconciliation retains the saved semantic ID and
its rationale/attribution, assigns the fresh AST record a deterministic
ID-derived AST suffix, and rewrites only fresh AST edge/hyperedge
references. This applies to full and incremental re-extractions; incrementally
rebuilt sources are not positive evidence of semantic deletion. The shrink
guard refuses same-ID losses of semantic provenance even when the total node
count grows, preventing the ordinary missing-ID guard from being bypassed.
If multiple new AST records already share that ID, all use one deterministic
AST successor ID: this retains their preexisting AST coalescing behavior while
ensuring they cannot overwrite independent semantic provenance.
