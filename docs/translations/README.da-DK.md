<p align="center">
  <a href="https://graphify.com"><img src="https://raw.githubusercontent.com/Graphify-Labs/graphify/v8/docs/graphify-logo.png" width="360" height="189" alt="Graphify"/></a>
</p>

<p align="center">
  <a href="https://trendshift.io/repositories/25296?utm_source=repository-badge&amp;utm_medium=badge&amp;utm_campaign=badge-repository-25296" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/repositories/25296" alt="Graphify-Labs%2Fgraphify | Trendshift" width="250" height="55"/></a>
</p>

<div align="center">
<details><summary><b>Read this in other languages</b></summary>

<a href="../../README.md">English</a> | <a href="README.zh-CN.md">简体中文</a> | <a href="README.ja-JP.md">日本語</a> | <a href="README.ko-KR.md">한국어</a> | <a href="README.de-DE.md">Deutsch</a> | <a href="README.fr-FR.md">Français</a> | <a href="README.es-ES.md">Español</a> | <a href="README.hi-IN.md">हिन्दी</a> | <a href="README.pt-BR.md">Português</a> | <a href="README.ru-RU.md">Русский</a> | <a href="README.ar-SA.md">العربية</a> | <a href="README.fa-IR.md">فارسی</a> | <a href="README.it-IT.md">Italiano</a> | <a href="README.pl-PL.md">Polski</a> | <a href="README.nl-NL.md">Nederlands</a> | <a href="README.tr-TR.md">Türkçe</a> | <a href="README.uk-UA.md">Українська</a> | <a href="README.vi-VN.md">Tiếng Việt</a> | <a href="README.id-ID.md">Bahasa Indonesia</a> | <a href="README.sv-SE.md">Svenska</a> | <a href="README.el-GR.md">Ελληνικά</a> | <a href="README.ro-RO.md">Română</a> | <a href="README.cs-CZ.md">Čeština</a> | <a href="README.fi-FI.md">Suomi</a> | <a href="README.da-DK.md">Dansk</a> | <a href="README.no-NO.md">Norsk</a> | <a href="README.hu-HU.md">Magyar</a> | <a href="README.th-TH.md">ภาษาไทย</a> | <a href="README.uz-UZ.md">Oʻzbekcha</a> | <a href="README.zh-TW.md">繁體中文</a> | <a href="README.fil-PH.md">Filipino</a> | <a href="README.he-IL.md">עברית</a>

</details>
</div>

<p align="center">
  <a href="https://pypi.org/project/graphifyy/"><img src="https://img.shields.io/pypi/v/graphifyy" alt="PyPI"/></a>
  <a href="https://github.com/Graphify-Labs/graphify/actions/workflows/ci.yml"><img src="https://github.com/Graphify-Labs/graphify/actions/workflows/ci.yml/badge.svg?branch=v8" alt="CI"/></a>
  <a href="../../LICENSE"><img src="https://img.shields.io/badge/License-Apache%202.0-blue" alt="License: Apache-2.0"/></a>
  <a href="https://pepy.tech/project/graphifyy"><img src="https://img.shields.io/pepy/dt/graphifyy?color=blue&label=downloads" alt="Downloads"/></a>
  <a href="https://docs.graphify.com"><img src="https://img.shields.io/badge/Docs-docs.graphify.com-0b7285?style=flat&logo=readthedocs&logoColor=white" alt="Docs"/></a>
  <a href="https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss"><img src="https://img.shields.io/badge/Graphify%20Cloud-app.graphify.com-118d4f?style=flat&logoColor=white" alt="Graphify Cloud"/></a>
  <a href="https://discord.gg/graphify"><img src="https://img.shields.io/badge/Discord-Join-5865F2?style=flat&logo=discord&logoColor=white" alt="Discord"/></a>
  <a href="https://www.youtube.com/@graphifylabs"><img src="https://img.shields.io/badge/YouTube-Graphify%20Labs-FF0000?style=flat&logo=youtube&logoColor=white" alt="YouTube"/></a>
  <a href="https://www.linkedin.com/company/graphify-labs"><img src="https://img.shields.io/badge/LinkedIn-Graphify%20Labs-0077B5?logo=linkedin" alt="LinkedIn"/></a>
  <a href="https://www.ycombinator.com/companies/graphify-labs"><img src="https://img.shields.io/badge/Y%20Combinator-S26-F0652F?style=flat&logo=ycombinator&logoColor=white" alt="YC S26"/></a>
</p>

<p align="center">
  <b>Delt kodebasekontekst for agenter og mennesker.</b>
  <br/>
  Gør din kodebase til en forespørgbar vidensgraf. Spor afhængigheder, forstå hvordan komponenter hænger sammen, og giv din kodeassistent genbrugelig kontekst på tværs af sessioner.
</p>

<p align="center">
  <a href="https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss"><b>Kom gratis i gang, uden kort &rarr;</b></a> &nbsp;&middot;&nbsp; <b>Graphify Cloud</b> holder den graf altid aktiv gennem hele din SDLC.
</p>

Skriv `/graphify` i din AI-kodeassistent, og den kortlægger hele dit projekt (kode, dokumenter, PDF-filer, billeder, videoer) til en **vidensgraf**, som du kan **forespørge i stedet for at greppe** gennem filer.

- **Kode kortlægges gratis, fuldt lokalt.** Kode parses med tree-sitter AST: deterministisk, ingen LLM, intet forlader din maskine. (Dokumenter, PDF-filer, billeder og video bruger din assistents model eller en konfigureret API-nøgle til en semantisk gennemgang.)
- **Hver kant forklares.** Hver forbindelse mærkes `EXTRACTED` (eksplicit i kilden) eller `INFERRED` (udledt af graphify), så du kan skelne det, der blev læst direkte, fra det, der blev udledt.
- **Ikke et vektorindeks.** Ingen embeddings, intet vektorlager: en rigtig graf, du gennemløber. Stil et spørgsmål, spor stien mellem to ting, eller forklar ét begreb.

> [!NOTE]
> **Vil du have dette altid aktivt?** [Graphify Cloud](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) holder grafen levende gennem hele din SDLC: understøttelse af monorepo og krydsrepo, formel verifikation og kodegennemgang med et fugleperspektiv over din SDLC, plus connectors til Sentry, Jira med mere, så hændelser og sager ligger i samme graf som din kode. **[Kom gratis i gang, uden kort](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)**.

<p align="center">
  <img src="https://raw.githubusercontent.com/Graphify-Labs/graphify/v8/docs/graph-hero.png" alt="graphify's interactive graph.html showing the FastAPI codebase as a force-directed knowledge graph with a legend of detected subsystems" width="900">
</p>
<p align="center">
  <em>FastAPI-kodebasen kortlagt af graphify. Hver knude er et begreb, farver er detekterede delsystemer, og det hele er klikbart i graph.html.</em>
</p>

**Kom godt i gang** (30 sekunder). Kræver Python 3.11.5–3.14 og uv (eller pipx):

```bash
uv tool install --python 3.14 graphifyy      # install the CLI (or: pipx install graphifyy)
graphify install               # sets up Claude Code (the default)
```

Bruger du en anden assistent? Navngiv den eksplicit:

```bash
graphify cursor install              # Cursor
graphify install --platform codex    # Codex (invoke with $graphify, not /graphify)
```

Se [vælg din platform](#install) for alle 20+ assistenter.

Derefter, i din AI-assistent:

```
/graphify .
```

Det er det. Du får **tre filer**:

```
graphify-out/
├── graph.html       open in any browser: click nodes, filter, search
├── GRAPH_REPORT.md  the highlights: key concepts, surprising connections, suggested questions
└── graph.json       the full graph: query it anytime without re-reading your files
```

Den gemte graf inkluderer `graph.schema_version`, så integrationer kan registrere
inkompatible formatændringer, plus `graph.graphify_version`, der identificerer den
Graphify-udgivelse, der frembragte den.

**Én installation, enhver assistent, ethvert OS.** Claude Code, Cursor, Codex, Gemini CLI, GitHub Copilot og 20+ flere, på macOS, Linux og Windows: [vælg din platform](#install).

---

## Se det i aktion

<p align="center">
  <img src="https://raw.githubusercontent.com/Graphify-Labs/graphify/v8/docs/demo-path.svg" alt="graphify path query: a terminal asks for the shortest path between FastAPI and ModelField, and the answer lights up hop by hop across the knowledge graph" width="900">
</p>

Når grafen er bygget, forespørger du den i stedet for at læse filer. Rigtig output, graphify kørt på FastAPI-kodebasen vist ovenfor:

```text
$ graphify explain "APIRouter"
Node: APIRouter
  Source:    routing.py L2210
  Community: 2
  Degree:    47

Connections (47):
  --> RequestValidationError [uses] [INFERRED]
  --> Dependant [uses] [INFERRED]
  --> .get() [method] [EXTRACTED]
  <-- __init__.py [imports] [EXTRACTED]
  ...

$ graphify path "FastAPI" "ModelField"
Shortest path (3 hops):
  FastAPI --uses--> DefaultPlaceholder <--references-- get_request_handler() --references--> ModelField
```

Hver kant bærer et **konfidensmærke** (`EXTRACTED` = eksplicit i kilden, `INFERRED` = udledt ved resolution), så du kan skelne det, der blev læst direkte, fra det, der blev udledt. `graphify query "<question>"` returnerer en afgrænset delgraf for et spørgsmål i almindeligt sprog, og `graphify path A B` sporer, hvordan to ting hænger sammen.

---

## Hvad den gør

Hvad du får ud af kassen:

| Funktion | Hvad du får |
|---|---|
| **Mest forbundne komponenter** | Begreberne, som alt flyder igennem — grafens hubs (også kaldet *god nodes*) |
| **Delsystemer** | Grafen opdelt i sammenhængende grupper (Leiden *fællesskaber*), hver med en LLM-fri etiket |
| **Links på tværs af filer** | `calls` / `imports` / `inherits` / `mixes_in` opløst på tværs af ~40 sprog via tree-sitter AST |
| **Query, path, explain** | Stil et spørgsmål, spor stien mellem to ting, eller forklar ét begreb, alt sammen mod `graph.json` |
| **Begrundelse + dokumentreferencer** | `# NOTE:` / `# WHY:`-kommentarer og ADR/RFC-citater bliver førsteklasses knuder forbundet til koden |
| **Ud over kode** | Dokumenter, PDF-filer, billeder og video/lyd kortlægges alle ind i samme graf |
| **Lokalt først** | Kode parses lokalt med tree-sitter (ingen LLM, intet forlader din maskine); kun den semantiske gennemgang af dokumenter/medier kalder en backend, og kun hvis du konfigurerer en |

> [!TIP]
> Kører du dette på tværs af mange repos eller et monorepo? [Graphify Cloud](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) gør det kontinuerligt og reducerer agenternes tokenforbrug med 80%, med krydsrepolinks, kodegennemgang på tværs af hele SDLC, formel verifikation og Sentry/Jira-connectors. [Kom gratis i gang, uden kort &rarr;](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)

---

## Hvornår du skal gribe til Graphify

Grib til grafen, når du har brug for at forstå en kodebase, ikke bare læse den igennem:

| Situation | Hvad du spørger Graphify om |
|---|---|
| At komme ind i et ukendt projekt | "Forklar, hvordan hovedkomponenterne hænger sammen." |
| At ændre en delt komponent | "Spor dens kaldere og afhængigheder." |
| At undersøge en bug | "Vis stien mellem dette slutpunkt og lagringen." |
| At vende tilbage til tidligere arbejde | "Find de relevante designbeslutninger og noter." |

---

## Benchmarks: 0.497 recall@10, 0 LLM credits

| Benchmark | Mål | graphify | Feltet |
|---|---|---|---|
| LOCOMO (n=300) | recall@10 | **0.497** | mem0 0.048, supermemory 0.149 |
| LOCOMO (n=300) | QA-nøjagtighed | 45.3% | supermemory 49.7%, mem0 27.3% |
| LongMemEval-S (n=50) | QA-nøjagtighed | **76%** | på niveau med tæt RAG |
| ERPNext på tværs af værktøjer (n=6) | dækning af nøglefakta | **82.0%** | grep/read-baseline 70.8% |
| Grafbygning | LLM-kreditter | **0** | pr. token for de fleste systemer |

Hvert system kørte på den samme harness med samme model og budgetter, bedømt af en dommer blindvalideret mod en anden dommer (90.6% enighed, Cohens kappa 0.81). Fulde tabeller pr. system, resultatet for kodeintelligens og reproduktionskommandoer: **[BENCHMARKS.md](../../BENCHMARKS.md)**.

---

## Dokumentation

Fulde vejledninger og reference findes på **[docs.graphify.com](https://docs.graphify.com)**:

- **[Hurtig start](https://docs.graphify.com/quickstart)**: byg din første graf
- **[CLI-reference](https://docs.graphify.com/reference/overview)**: hver kommando og hvert flag
- **[Stil bedre grafspørgsmål](https://docs.graphify.com/guides/querying)**: forespørgselsmønstre
- **[Konfiguration](https://docs.graphify.com/reference/configuration)**: miljøvariabler og tuning
- **[Understøttede input](https://docs.graphify.com/concepts/supported-inputs)**: sprog og filtyper
- **[Teamworkflows](https://docs.graphify.com/guides/team-workflows)** og **[PR-gennemgang](https://docs.graphify.com/guides/pull-requests)**
- **[Fejlfinding](https://docs.graphify.com/troubleshooting)** og **[Sådan virker det](https://docs.graphify.com/concepts/architecture)**

---

## Forudsætninger

| Krav | Minimum | Tjek | Installér |
|---|---|---|---|
| Python | 3.11.5–3.14 | `python --version` | [python.org](https://www.python.org/downloads/) |
| uv *(anbefalet)* | enhver | `uv --version` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| pipx *(alternativ)* | enhver | `pipx --version` | `pip install pipx` |

**macOS hurtig installation (Homebrew):**
```bash
brew install python@3.12 uv
```

**Windows hurtig installation:**
```powershell
winget install astral-sh.uv
```

**Ubuntu/Debian:**
```bash
sudo apt install python3 python3-pip pipx
# or install uv:
curl -LsSf https://astral.sh/uv/install.sh | sh
```

---

## Install

> [!IMPORTANT]
> **Officiel pakke:** PyPI-pakken er `graphifyy` (dobbelt-y). Andre `graphify*`-pakker på PyPI er ikke tilknyttet. CLI-kommandoen er stadig `graphify`.

Det officielle kildekoderepository er [Graphify-Labs/graphify](https://github.com/Graphify-Labs/graphify).

Hurtigstarten med to kommandoer er øverst i denne README. Denne sektion dækker installationsmetoderne, projektafgrænsede installationer og alle understøttede platforme.

**Installationsmetoder** (vælg én):

```bash
uv tool install --python 3.14 graphifyy   # recommended, isolated env (if 'graphify' isn't found after, run: uv tool update-shell)
pipx install graphifyy      # alternative
pip install graphifyy       # may need PATH setup, see Troubleshooting below
```

Kør derefter `graphify install` én gang. Den registrerer, hvilken assistent du kører, og registrerer skillet, så der ikke er nogen opsætning pr. assistent. Åbn din AI-assistent, og skriv `/graphify .`

For at installere assistent-skillet i det aktuelle repository i stedet for din
brugerprofil skal du tilføje `--project`:

```bash
graphify install --project
graphify install --project --platform codex
```

Projektafgrænsede installationer skrives under den aktuelle mappe, for eksempel
`.claude/skills/graphify/SKILL.md` eller `.agents/skills/graphify/SKILL.md` (plus en
`references/`-sidecar, som skillet indlæser efter behov), og
udskriver et `git add`-hint for filer, der kan committes.
Kommandoer pr. platform, der understøtter projektafgrænsede installationer, accepterer samme flag,
for eksempel `graphify claude install --project` eller `graphify codex install --project`.

> [!TIP]
> Støder du på `command not found`, et `pip`-problem på Mac/Windows, PowerShell-citering, `uvx`-brug, PATH-særheder med git-hooks eller strict mode? Se **[Installation](https://docs.graphify.com/installation)** og **[Fejlfinding](https://docs.graphify.com/troubleshooting)**.

<details>
<summary><b>Vælg din platform</b> (20+ assistenter, klik for at udvide)</summary>

| Platform | Installationskommando |
|----------|----------------|
| Claude Code (Linux/Mac) | `graphify install` |
| Claude Code (Windows) | `graphify install` (registreres automatisk) eller `graphify install --platform windows` |
| CodeBuddy | `graphify install --platform codebuddy` |
| Codex | `graphify install --platform codex` (kald med `$graphify`) |
| OpenCode | `graphify install --platform opencode` |
| Kilo Code | `graphify install --platform kilo` |
| GitHub Copilot CLI | `graphify install --platform copilot` |
| VS Code Copilot Chat | `graphify vscode install` |
| Aider | `graphify install --platform aider` |
| OpenClaw | `graphify install --platform claw` |
| Factory Droid | `graphify install --platform droid` |
| Trae | `graphify install --platform trae` |
| Trae CN | `graphify install --platform trae-cn` |
| Gemini CLI | `graphify install --platform gemini` |
| Hermes | `graphify install --platform hermes` |
| Kimi Code | `graphify install --platform kimi` |
| Amp | `graphify amp install` |
| Agent Skills (på tværs af frameworks) | `graphify install --platform agents` (alias `--platform skills`) |
| Kiro IDE/CLI | `graphify kiro install` |
| Pi coding agent | `graphify install --platform pi`, plus `graphify pi guard install` for den indbyggede guard |
| Cursor | `graphify cursor install` |
| Devin CLI | `graphify devin install` |
| Google Antigravity | `graphify antigravity install` |

Codex-brugere skal også have `multi_agent = true` under `[features]` i `~/.codex/config.toml` for parallel ekstraktion. CodeBuddy bruger samme Agent-værktøj og PreToolUse-hookmekanisme som Claude Code. Factory Droid bruger `Task`-værktøjet til parallel afsendelse af subagenter. OpenClaw og Aider bruger sekventiel ekstraktion (understøttelse af parallelle agenter er stadig tidlig på disse platforme). Trae bruger Agent-værktøjet til parallel afsendelse af subagenter og understøtter **ikke** `PreToolUse`-hooks, så AGENTS.md er den altid aktive mekanisme.

`--platform agents` (alias `--platform skills`) retter sig mod de generiske placeringer for [Agent-Skills](https://github.com/anthropics/skills) på tværs af frameworks: specifikationens brugerglobale `~/.agents/skills/` (læses af `npx skills` og specifikationskonforme frameworks) for en global installation, og `./.agents/skills/` for en projektinstallation (`--project`). Det blotte `graphify install` forbliver enkeltplatform (Claude Code) med vilje: brug den navngivne `agents`-platform, når du ønsker, at skillet skal kunne opdages af ethvert framework, der læser `.agents/skills`.

Pi har ingen `PreToolUse`-hook, så `graphify pi guard install` registrerer en indbygget Pi-udvidelse (via Pis egen `pi install <package directory>`), der kører den installerede `graphify hook-guard` før Pis `read`-, `grep`-, `find`- og søgeagtige `bash`-kald. Beslutninger om frisk/forældet graf og `GRAPHIFY_HOOK_STRICT=1`-afvisningen af indekseret læsning én gang pr. session kommer fra samme politik, så Pi matcher Claude Codes hook-adfærd; vejledning ankommer som en `<system-reminder source="graphify">`-styringsbesked. Den kræver Pi 0.58.4 eller nyere: tidligere versioner lader en styringsbesked springe resten af en parallel værktøjskaldsbatch over. Pakken leveres inde i Graphify-installationen, så installér Graphify vedvarende (`uv tool install --python 3.14 graphifyy` eller `pipx install graphifyy`, ikke `uvx`), genstart Pi efter installation eller opgradering, og fjern den med `graphify pi guard uninstall`. Kun lokale filmål inspiceres; hooken kræver `graphify` på en absolut `PATH`-post uden for projektet, er afgrænset til et to-sekunders kald på 256 KiB-ind/64 KiB-ud og fejler åbent. Den samme pakke indlæses også i [Oh My Pi](https://github.com/can1357/oh-my-pi): `omp plugin install "$(graphify pi guard path)"`. Den registrerede sti indeholder Python-versionen og venv'et, så kør `graphify pi guard install` igen efter at have ændret en af dem, og fjern den gamle post med `pi remove <old path>`.

> Codex bruger `$graphify` i stedet for `/graphify`.

</details>

<details>
<summary><b>Valgfrie ekstraer</b> (installér kun det, du har brug for)</summary>

| Ekstra | Hvad det tilføjer | Installér |
|---|---|---|
| `pdf` | PDF-ekstraktion | `uv tool install --python 3.14 "graphifyy[pdf]"` |
| `office` | Understøttelse af `.docx` og `.xlsx` | `uv tool install --python 3.14 "graphifyy[office]"` |
| `google` | Rendering af Google Sheets | `uv tool install --python 3.14 "graphifyy[google]"` |
| `video` | Transskribering af video/lyd (faster-whisper + yt-dlp) | `uv tool install --python 3.14 "graphifyy[video]"` |
| `mcp` | MCP stdio-server | `uv tool install --python 3.14 "graphifyy[mcp]"` |
| `neo4j` | Understøttelse af push til Neo4j | `uv tool install --python 3.14 "graphifyy[neo4j]"` |
| `falkordb` | Understøttelse af push til FalkorDB | `uv tool install --python 3.14 "graphifyy[falkordb]"` |
| `svg` | SVG-grafeksport | `uv tool install --python 3.14 "graphifyy[svg]"` |
| `leiden` | Leiden-fællesskabsdetektering (graspologic på Python < 3.13; indbygget backend på 3.13+) | `uv tool install --python 3.14 "graphifyy[leiden]"` |
| `ollama` | Lokal inferens med Ollama | `uv tool install --python 3.14 "graphifyy[ollama]"` |
| `openai` | OpenAI / OpenAI-kompatible API'er | `uv tool install --python 3.14 "graphifyy[openai]"` |
| `gemini` | Google Gemini API | `uv tool install --python 3.14 "graphifyy[gemini]"` |
| `anthropic` | Anthropic Claude API (`--backend claude`, bruger `ANTHROPIC_API_KEY`) | `uv tool install --python 3.14 "graphifyy[anthropic]"` |
| `bedrock` | AWS Bedrock (bruger IAM, ingen API-nøgle) | `uv tool install --python 3.14 "graphifyy[bedrock]"` |
| `azure` | Azure OpenAI Service (`--backend azure`, bruger `AZURE_OPENAI_API_KEY` + `AZURE_OPENAI_ENDPOINT`) | `uv tool install --python 3.14 "graphifyy[openai]"` |
| `sql` | Ekstraktion af SQL-skema | `uv tool install --python 3.14 "graphifyy[sql]"` |
| `postgres` | Live-introspektion af PostgreSQL (`--postgres DSN`) | `uv tool install --python 3.14 "graphifyy[postgres]"` |
| `dm` | BYOND DreamMaker `.dm`/`.dme` AST-ekstraktion (kan kræve en C-compiler + `python3-dev`, hvis intet wheel matcher din platform) | `uv tool install --python 3.14 "graphifyy[dm]"` |
| `terraform` | Terraform / HCL `.tf`/`.tfvars`/`.hcl` AST-ekstraktion | `uv tool install --python 3.14 "graphifyy[terraform]"` |
| `pascal` | Pascal / Delphi `.pas`/`.dpr`/`.dpk`/`.inc` AST-ekstraktion (mere præcise `calls`/`inherits`-kanter; falder tilbage til en regex-ekstraktor, når den mangler) | `uv tool install --python 3.14 "graphifyy[pascal]"` |
| `ocaml` | OCaml `.ml`/`.mli` AST-ekstraktion | `uv tool install --python 3.14 "graphifyy[ocaml]"` |
| `commonlisp` | Common Lisp `.lisp`/`.cl`/`.lsp`/`.asd` AST-ekstraktion | `uv tool install --python 3.14 "graphifyy[commonlisp]"` |
| `robot` | Robot Framework `.robot`/`.resource`-ekstraktion (suites, testcases, nøgleord, kanter for nøgleordskald og ressource-/biblioteksimport) | `uv tool install --python 3.14 "graphifyy[robot]"` |
| `chinese` | Kinesisk forespørgselssegmentering (jieba) | `uv tool install --python 3.14 "graphifyy[chinese]"` |
| `all` | Alt ovenstående | `uv tool install --python 3.14 "graphifyy[all]"` |

</details>

---

## Få din assistent til altid at bruge grafen

Kør dette én gang i dit projekt, efter du har bygget en graf:

Kør `graphify <platform> install` én gang i dit projekt, for eksempel `graphify claude install` eller `graphify codex install` (eller `graphify install --platform <name>`).

Dette skriver en lille konfigurationsfil, der fortæller din assistent, at den skal konsultere vidensgrafen ved spørgsmål om kodebasen, og foretrække afgrænsede forespørgsler som `graphify query "<question>"` frem for at læse hele rapporten eller greppe rå filer.

- **Hook-platforme** (Claude Code, Gemini CLI): en hook udløses automatisk før søgeagtige værktøjskald (og, på Claude Code, før kildefiler læses én ad gangen via Read/Glob-værktøjerne) og skubber din assistent mod grafstien.
- **Instruktionsfilplatforme** (Codex, OpenCode, Cursor osv.): vedvarende instruktionsfiler (`AGENTS.md`, `.cursor/rules/` osv.) giver den samme forespørgsel-først-vejledning.

`GRAPH_REPORT.md` er stadig tilgængelig til bred arkitekturgennemgang.

Præcis hvilke filer hver platform skriver (CodeBuddys `CODEBUDDY.md` + `PreToolUse`-hooks, Codex' `AGENTS.md`, Kilos indbyggede `.kilo`-plugin, Cursors `alwaysApply`-regel osv.) er dækket i **[Altid aktiv-opsætning](https://docs.graphify.com/open-source/vibe-coding)**.

For at fjerne graphify fra alle platforme på én gang: `graphify uninstall` (tilføj `--purge` for også at slette `graphify-out/`). Eller brug kommandoen pr. platform (f.eks. `graphify claude uninstall`).

### CLI-skills eller MCP-instruktioner?

Instruktionerne, der installeres af `graphify install`, og dem, der følger med en Graphify MCP-forbindelse, beskriver forskellige måder at forespørge en graf på:

| Opsætning | Vejledning, der skal bruges | Forespørgselsadgang |
|---|---|---|
| Lokal CLI og installeret assistent-skill | Platformsinstruktionerne skrevet af `graphify install` | Kør `graphify query`, `graphify path` og `graphify explain` mod den lokale graf (`graphify-out/` som standard). |
| Forbundet Graphify MCP-server | Forbindelsens instruktioner og de værktøjer, som den server angiver | Kald de angivne MCP-værktøjer mod den graf, som den forbindelse serverer. Værktøjsnavne og -beskrivelser kommer fra serveren. |

Begge opfordrer til afgrænsede grafforespørgsler før brede kildesøgninger. Vælg de instruktioner, der matcher de værktøjer, din assistent faktisk kan tilgå; ingen af blokkene etablerer en universel forrangsregel for din assistents instruktionsfiler. Hvis du bruger begge integrationer, så identificér hvilken graf hver forespørger, og vælg en primær forespørgselssti i stedet for at kopiere to ubetingede instruktionsblokke ind i `AGENTS.md`.

`graphify install` installerer den lokale assistent-integration; den etablerer ikke en MCP-forbindelse. En MCP-klient behøver ikke at køre lokale CLI-forespørgsler for at bruge sin forbundne server. En lokalt hostet server har stadig brug for sin egen Graphify-installation og graf, mens en hostet forbindelse kan servere en graf, der ikke findes i klientens arbejdsmappe. Hvis de forventede værktøjer mangler, så tjek den relevante CLI-installation eller MCP-forbindelse i stedet for at behandle den anden opsætnings instruktioner som udskiftelige.

---

## Forbind din agent via MCP

Peg en vilkårlig MCP-kompatibel agent mod en Graphify-graf, og den forespørger grafen direkte i stedet for at greppe filer. Forbind til den hostede graf (Graphify Cloud, gratis plan, uden kort):

```bash
# Claude Code
claude mcp add --transport http graphify https://api.graphify.com/mcp

# Codex
codex mcp add graphify --url https://api.graphify.com/mcp

# Gemini CLI
gemini extensions install https://github.com/Graphify-Labs/Graphify-gemini-extension
```

[![Install in Gemini CLI](https://img.shields.io/badge/Gemini%20CLI-Install%20extension-4285F4?logo=googlegemini&logoColor=white)](https://github.com/Graphify-Labs/Graphify-gemini-extension)

Foretrækker du at blive lokal? Installér stdio-serveren med `uv tool install --python 3.14 "graphifyy[mcp]"`, og kør `graphify-mcp` mod din egen `graph.json` — ingen konto nødvendig.

Når du er forbundet, får din agent disse værktøjer:

| Værktøj | Hvad det gør |
|---|---|
| `query_graph` | Stil et spørgsmål i almindeligt sprog, og få den relevante delgraf tilbage |
| `shortest_path` | Spor, hvordan to knuder hænger sammen |
| `get_node` / `get_neighbors` | Slå en knude op, og hvad den rører ved |
| `get_community` / `god_nodes` | Detekterede klynger og de mest forbundne hubs |
| `get_section` | Læs en mærket region af grafen |
| `graph_stats` | Grafens størrelse, sprog og kantfordeling |

Serveren eksponerer også PR-værktøjer (`list_prs`, `get_pr_impact`, `triage_prs`), så din agent kan gennemgå pull requests med grafkontekst.

---

## Hvad der er i rapporten

`GRAPH_REPORT.md` opsummerer de mest forbundne komponenter, delsystemerne og nøglestierne til bred arkitekturgennemgang. Hvordan grafen bygges, og hvad den indeholder: **[Sådan virker graphify](https://docs.graphify.com/concepts/architecture)**.

---

## Hvilke filer den håndterer: ~40 sprog

graphify parser ~40 programmeringssprog lokalt med tree-sitter AST og kortlægger dokumenter, PDF-filer, billeder og lyd/video gennem en valgfri semantisk gennemgang. Fuld liste: **[Understøttede input](https://docs.graphify.com/concepts/supported-inputs)**.

---

## Almindelige kommandoer

```bash
/graphify .                        # build graph for current folder
/graphify ./docs --update          # re-extract only changed files
/graphify . --cluster-only         # rerun clustering without re-extracting
/graphify . --cluster-only --resolution 1.5      # more granular subsystems
/graphify . --cluster-only --exclude-hubs 99     # suppress utility super-hubs from most-connected-component rankings
/graphify . --no-viz               # skip the HTML, just the report + JSON
/graphify . --wiki                 # build a markdown wiki from the graph
graphify export callflow-html      # Mermaid architecture/call-flow HTML (auto-regenerates on every git commit if hook is installed)

/graphify query "what connects auth to the database?"
/graphify path "UserService" "DatabasePool"
/graphify explain "RateLimiter"

/graphify add https://arxiv.org/abs/1706.03762   # fetch a paper and add it
/graphify add <youtube-url>                       # transcribe and add a video

graphify hook install              # auto-rebuild on commit + branch checkout (run `graphify update .` after `git pull`: see "Recommended workflow" below)
graphify merge-graphs a.json b.json              # combine two graphs

graphify prs                       # PR dashboard: CI state, review status, worktree mapping
graphify prs 42                    # deep dive on PR #42 with graph impact
graphify prs --triage              # AI ranks your review queue (uses whatever backend is configured)
graphify prs --conflicts           # PRs sharing graph subsystems: merge-order risk
```

Se den [fulde kommandoreference](#fuld-kommandoreference) nedenfor.

---

## Ignorering af filer

graphify respekterer `.gitignore` og understøtter `--exclude`-mønstre og en projekt-`.graphifyignore`. Detaljer: **[Konfiguration](https://docs.graphify.com/reference/configuration)**.


## Projektkonfiguration

Opret en `.graphifyrc` i scan-roden til indstillinger, der hører til projektet frem for til en enkelt kørsel. Ét `key=value` pr. linje; linjer, der begynder med `#`, er kommentarer.

**Tvetydige filendelser.** Nogle filendelser betyder forskellige sprog i forskellige projekter: `.inc` er PHP på pfSense, Pascal i et Delphi-træ, SQL eller assembly andre steder; `.h` er C eller C++; `.m` er Objective-C eller MATLAB. graphify er nødt til at vælge én global standard, og når den vælger forkert, fejler filen ikke: den parses som det forkerte sprog og giver en håndfuld tilfældige knuder, så grafen ser befolket ud, mens de rigtige symboler mangler. Erklær, hvad filendelsen betyder i dit repo:

```
# .graphifyrc
# A language name:
language.inc=php
# Or an extension graphify already knows:
language.tpl=.ts
# Baked into the git hooks (see Team setup):
viz_node_limit=0
```

Erklæringen flyder gennem klassificering, valg af ekstraktor, grammatik og resolution, imports, `graphify watch` og AST-cachen (en fil, der genparses under et andet sprog, genbruger aldrig den gamle post), og den samme `.graphifyrc` læses af `extract`, `update`, hooksene, MCP-serveren og `/graphify`-skillet. En tastefejl rapporteres én gang på stderr, og scanningen fortsætter med standarderne. Hvordan erklæringer interagerer med caching, inkrementelle genopbygninger og import-resolution: **[Konfiguration](https://docs.graphify.com/reference/configuration)**.

---

## Teamopsætning

Commit eller del grafen, så hele dit team forespørger mod den samme kontekst, og gennemgå pull requests med grafkontekst. Se **[Del kontekst med dit team](https://docs.graphify.com/guides/team-workflows)** og **[Gennemgå pull requests](https://docs.graphify.com/guides/pull-requests)**.

---

## Brug af grafen direkte

Ud over din AI-assistent kan du forespørge `graph.json` direkte fra CLI'en med `graphify query`, `graphify path` og `graphify explain`. Et navn, der matcher flere knuder, afvises med kandidaterne angivet frem for gættet. Scripts kan læse resultatet fra exit-koden: `0` et svar, `3` et tvetydigt navn, `4` ingen matchende knude. Se **[Stil bedre grafspørgsmål](https://docs.graphify.com/guides/querying)** og **[forespørgselsreferencen](https://docs.graphify.com/reference/query)**.

---

## Miljøvariabler

Backends, API-nøgler, hook-adfærd og tuning styres af miljøvariabler. Fuld tabel: **[Konfiguration](https://docs.graphify.com/reference/configuration)**.

---

## Privatliv

- **Kodefiler**: behandles lokalt via tree-sitter. Intet forlader din maskine. Et korpus med kun kode kræver ingen API-nøgle: `graphify extract` kører fuldt offline. På et blandet repo skal du tilføje `--code-only` for kun at indeksere koden og springe de dokumenter/PDF-filer/billeder over, der ellers ville kræve en LLM.
- **Video / lyd**: transskriberes lokalt med faster-whisper. Intet forlader din maskine.
- **Dokumenter, PDF-filer, billeder**: sendes til din AI-assistent til semantisk ekstraktion (via `/graphify`-skillet, med den model, din IDE-session kører). Headless `graphify extract` kræver `GEMINI_API_KEY` / `GOOGLE_API_KEY` (Gemini), `MOONSHOT_API_KEY` (Kimi), `ANTHROPIC_API_KEY` (Claude), `OPENAI_API_KEY` (OpenAI), `DEEPSEEK_API_KEY` (DeepSeek), en kørende Ollama-instans (`OLLAMA_BASE_URL`), AWS-legitimationsoplysninger via den standardmæssige provider-kæde (Bedrock, ingen API-nøgle nødvendig, bruger IAM), eller `claude`-CLI-binæren (Claude Code, ingen API-nøgle nødvendig, bruger dit Claude-abonnement). Flaget `--dedup-llm` bruger den samme nøgle.
- **Dataophold**: `graphify extract` registrerer automatisk, hvilken provider der skal bruges, baseret på hvilken API-nøgle der er sat (prioritet: Gemini → Kimi → Claude → OpenAI → DeepSeek → Azure → Bedrock → Ollama). Til kode med krav om dataophold skal du bruge `--backend ollama` (fuldt lokal) eller angive et eksplicit `--backend`-flag. Kimi (`MOONSHOT_API_KEY`) ruter til Moonshot AI-servere i Kina.
- **Ingen telemetri**, ingen brugssporing, ingen analyse.
- **Forespørgselslogning**: hvert `graphify query`-, `graphify path`-, `graphify explain`- og MCP `query_graph`-kald logges til `~/.cache/graphify-queries.log` i JSON Lines-format (tidsstempel, spørgsmål, korpus, returnerede knuder, varighed). Fulde delgraf-svar gemmes **ikke** som standard. Sæt `GRAPHIFY_QUERY_LOG_DISABLE=1` for at fravælge, eller `GRAPHIFY_QUERY_LOG=/dev/null` for at dæmpe uden at deaktivere kodestien.

---

## Fejlfinding

Almindelige installations- og ekstraktionsproblemer og deres løsninger: **[Fejlfinding](https://docs.graphify.com/troubleshooting)**.

---

## Fuld kommandoreference

Hver kommando og hvert flag, med eksempler: **[CLI-reference](https://docs.graphify.com/reference/overview)**.

---

## Lær mere

- [docs.graphify.com](https://docs.graphify.com): fuld dokumentation: vejledninger, kommandoreference og integrationer
- [Sådan virker det](../how-it-works.md): ekstraktionspipelinen, fællesskabsdetektering, konfidensscoring, benchmarks
- [ARCHITECTURE.md](../../ARCHITECTURE.md): modulopdeling, hvordan man tilføjer et sprog
- [Valgfrie integrationer](../docker-mcp-sqlite.md): Docker MCP Toolkit + SQLite
- [The Memory Layer](https://safishamsi.gumroad.com/l/qetvlo): bogen om idéerne bag graphify, arkitekturen fra ende til anden

---

## Graphify Cloud

[**Graphify Cloud**](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) er det altid aktive lag bygget oven på graphify. I stedet for en graf, du genopbygger efter behov pr. mappe, holder det én levende graf gennem hele din softwareudviklingslivscyklus:

- **80% færre tokens**: altid aktiv hukommelse betyder, at dine agenter holder op med at genlæse og genforklare kodebasen hver session.
- **Monorepo og krydsrepo**: én forbundet graf på tværs af hver tjeneste og hvert repository, ikke en graf pr. mappe.
- **Formel verifikation**: tjek arkitektur- og afhængighedsinvarianter mod den levende graf.
- **Kodegennemgang med et fugleperspektiv over din SDLC**: se, hvordan en ændring breder sig gennem hele systemet, før du merger.
- **SDLC-connectors**: hent Sentry, Jira med mere ind, så hændelser, sager og kode lever i én graf.
- **Altid aktiv**: opdateres kontinuerligt i baggrunden på tværs af kode, dokumenter og møder.

**[Kom gratis i gang, uden kort &rarr;](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)**

---

## Bidrag

Bidrag er velkomne. Se **[CONTRIBUTING.md](../../CONTRIBUTING.md)** for udviklingsopsætningen, test- og CI-paritetskommandoerne, git-workflowet og hvad der gør et stærkt bidrag (gennemarbejdede eksempler og fejlrapporter om ekstraktion er de mest nyttige). Arkitektur og hvordan man tilføjer et sprog: [ARCHITECTURE.md](../../ARCHITECTURE.md).

Ny her? Sig hej på [Discord](https://discord.gg/graphify) eller i [GitHub Discussions](https://github.com/Graphify-Labs/graphify/discussions).

---

## Bidragydere

<a href="https://github.com/Graphify-Labs/graphify/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=Graphify-Labs/graphify" alt="graphify contributors" />
</a>

Lavet med [contrib.rocks](https://contrib.rocks).

---

## Oversættelser

README'en er tilgængelig på 32 sprog. Brug sprogvælgeren øverst i denne fil for at læse den på dit, eller gennemse [`docs/translations/`](./). For at forbedre en oversættelse eller tilføje en ny skal du åbne en pull request mod den tilsvarende fil der.

---

## Byg videre på graphify

Bygger du noget i graphify-økosystemet? Det opmuntres. Hvis dit projekt bruger "graphify" i sit navn (for eksempel `graphify-dashboard` eller `graphify-action`), så tilføj gerne en kort note til din README, der tydeliggør, at det er community-bygget og ikke tilknyttet eller godkendt af Graphify Labs. "graphify" og graphify-logoet er varemærker tilhørende Graphify Labs; brug dem venligst ikke på en måde, der antyder officiel status.

---

## Fællesskab og links

<p align="center">
  <a href="https://graphify.com"><img src="https://img.shields.io/badge/Website-graphify.com-4c1?style=flat&logo=googlechrome&logoColor=white" alt="Website"/></a>
  <a href="https://discord.gg/graphify"><img src="https://img.shields.io/badge/Discord-Join-5865F2?style=flat&logo=discord&logoColor=white" alt="Discord"/></a>
  <a href="https://x.com/graphify"><img src="https://img.shields.io/badge/X-graphify-000000?logo=x&logoColor=white" alt="X"/></a>
  <a href="https://www.youtube.com/@graphifylabs"><img src="https://img.shields.io/badge/YouTube-Graphify%20Labs-FF0000?style=flat&logo=youtube&logoColor=white" alt="YouTube"/></a>
  <a href="https://github.com/sponsors/safishamsi"><img src="https://img.shields.io/badge/sponsor-safishamsi-ea4aaa?logo=github-sponsors" alt="Sponsor"/></a>
  <a href="https://safishamsi.gumroad.com/l/qetvlo"><img src="https://img.shields.io/badge/Book-The%20Memory%20Layer-2ea44f?style=flat&logo=gitbook&logoColor=white" alt="The Memory Layer"/></a>
</p>
