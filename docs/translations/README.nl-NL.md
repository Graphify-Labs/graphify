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
  <b>Gedeelde codebasecontext voor agents en mensen.</b>
  <br/>
  Maak van je codebase een bevraagbare kennisgraaf. Traceer afhankelijkheden, begrijp hoe componenten met elkaar verbonden zijn, en geef je codeerassistent herbruikbare context over sessies heen.
</p>

<p align="center">
  <a href="https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss"><b>Begin gratis, geen kaart nodig &rarr;</b></a> &nbsp;&middot;&nbsp; <b>Graphify Cloud</b> houdt die graaf altijd-aan gedurende je hele SDLC.
</p>

Typ `/graphify` in je AI-codeerassistent en die brengt je hele project (code, documentatie, PDF's, afbeeldingen, video's) in kaart als een **kennisgraaf** die je kunt **bevragen in plaats van door bestanden te grepen**.

- **Code wordt gratis en volledig lokaal in kaart gebracht.** Code wordt geparset met tree-sitter AST: deterministisch, geen LLM, niets verlaat je machine. (Documentatie, PDF's, afbeeldingen en video gebruiken het model van je assistent, of een geconfigureerde API-sleutel, voor een semantische verwerkingsslag.)
- **Elke verbinding wordt verklaard.** Elke connectie krijgt het label `EXTRACTED` (expliciet in de bron) of `INFERRED` (opgelost door graphify), zodat je kunt onderscheiden wat rechtstreeks is ingelezen en wat is afgeleid.
- **Geen vectorindex.** Geen embeddings, geen vectoropslag: een echte graaf die je doorloopt. Stel een vraag, traceer het pad tussen twee dingen, of laat één concept uitleggen.

> [!NOTE]
> **Wil je dit altijd-aan?** [Graphify Cloud](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) houdt de graaf live gedurende je hele SDLC: ondersteuning voor monorepo's en repo-overstijgende verbanden, formele verificatie en code review met een vogelvluchtperspectief op je SDLC, plus connectoren voor Sentry, Jira en meer, zodat incidenten en tickets in dezelfde graaf zitten als je code. **[Begin gratis, geen kaart nodig](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)**.

<p align="center">
  <img src="https://raw.githubusercontent.com/Graphify-Labs/graphify/v8/docs/graph-hero.png" alt="graphify's interactive graph.html showing the FastAPI codebase as a force-directed knowledge graph with a legend of detected subsystems" width="900">
</p>
<p align="center">
  <em>De FastAPI-codebase in kaart gebracht door graphify. Elke node is een concept, kleuren zijn gedetecteerde subsystemen, en het geheel is klikbaar in graph.html.</em>
</p>

**Aan de slag** (30 seconden). Vereist Python 3.11.5–3.14 en uv (of pipx):

```bash
uv tool install --python 3.14 graphifyy      # install the CLI (or: pipx install graphifyy)
graphify install               # sets up Claude Code (the default)
```

Gebruik je een andere assistent? Benoem die expliciet:

```bash
graphify cursor install              # Cursor
graphify install --platform codex    # Codex (invoke with $graphify, not /graphify)
```

Zie [kies je platform](#install) voor alle 20+ assistenten.

Vervolgens, in je AI-assistent:

```
/graphify .
```

Dat is alles. Je krijgt **drie bestanden**:

```
graphify-out/
├── graph.html       open in any browser: click nodes, filter, search
├── GRAPH_REPORT.md  the highlights: key concepts, surprising connections, suggested questions
└── graph.json       the full graph: query it anytime without re-reading your files
```

De opgeslagen graaf bevat `graph.schema_version` zodat integraties
incompatibele formaatwijzigingen kunnen detecteren, plus `graph.graphify_version` dat de
Graphify-release identificeert die de graaf heeft geproduceerd.

**Eén installatie, elke assistent, elk OS.** Claude Code, Cursor, Codex, Gemini CLI, GitHub Copilot en nog 20+ andere, op macOS, Linux en Windows: [kies je platform](#install).

---

## Zie het in actie

<p align="center">
  <img src="https://raw.githubusercontent.com/Graphify-Labs/graphify/v8/docs/demo-path.svg" alt="graphify path query: a terminal asks for the shortest path between FastAPI and ModelField, and the answer lights up hop by hop across the knowledge graph" width="900">
</p>

Zodra de graaf is gebouwd, bevraag je die in plaats van bestanden te lezen. Echte uitvoer, graphify uitgevoerd op de hierboven getoonde FastAPI-codebase:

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

Elke verbinding draagt een **betrouwbaarheidslabel** (`EXTRACTED` = expliciet in de bron, `INFERRED` = afgeleid via resolutie), zodat je kunt onderscheiden wat rechtstreeks is ingelezen en wat is afgeleid. `graphify query "<question>"` geeft een afgebakende subgraaf terug voor een vraag in gewone taal, en `graphify path A B` traceert hoe twee dingen met elkaar verbonden zijn.

---

## Wat het doet

Wat je meteen uit de doos krijgt:

| Capability | What you get |
|---|---|
| **Meest verbonden componenten** | De concepten waar alles doorheen stroomt — de hubs van de graaf (ook wel *god nodes*) |
| **Subsystemen** | De graaf opgedeeld in samenhangende groepen (Leiden *communities*), elk met een LLM-vrij label |
| **Cross-file-verbanden** | `calls` / `imports` / `inherits` / `mixes_in` opgelost over ~40 talen via tree-sitter AST |
| **Query, path, explain** | Stel een vraag, traceer het pad tussen twee dingen, of laat één concept uitleggen, allemaal tegen `graph.json` |
| **Onderbouwing + docverwijzingen** | `# NOTE:` / `# WHY:`-opmerkingen en ADR/RFC-citaten worden eersterangs nodes die aan de code zijn gekoppeld |
| **Verder dan code** | Documentatie, PDF's, afbeeldingen en video/audio komen allemaal in dezelfde graaf terecht |
| **Local-first** | Code wordt lokaal geparset met tree-sitter (geen LLM, niets verlaat je machine); alleen de semantische verwerkingsslag over documentatie/media roept een backend aan, en alleen als je er een configureert |

> [!TIP]
> Draai je dit over veel repo's of een monorepo? [Graphify Cloud](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) doet het continu en verlaagt het tokenverbruik van agents met 80%, met repo-overstijgende verbanden, code review over je hele SDLC, formele verificatie en connectoren voor Sentry/Jira. [Begin gratis, geen kaart nodig &rarr;](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)

---

## Wanneer je naar Graphify grijpt

Grijp naar de graaf wanneer je een codebase moet begrijpen, niet alleen doorlezen:

| Situatie | Wat je aan Graphify vraagt |
|---|---|
| Een onbekend project binnenkomen | "Leg uit hoe de belangrijkste componenten met elkaar verbonden zijn." |
| Een gedeelde component wijzigen | "Traceer de aanroepers en afhankelijkheden ervan." |
| Een bug onderzoeken | "Toon het pad tussen dit eindpunt en de opslag." |
| Eerder werk opnieuw bekijken | "Vind de relevante ontwerpbeslissingen en notities." |

---

## Benchmarks: 0.497 recall@10, 0 LLM credits

| Benchmark | Metric | graphify | Field |
|---|---|---|---|
| LOCOMO (n=300) | recall@10 | **0.497** | mem0 0.048, supermemory 0.149 |
| LOCOMO (n=300) | QA accuracy | 45.3% | supermemory 49.7%, mem0 27.3% |
| LongMemEval-S (n=50) | QA accuracy | **76%** | tied with dense RAG |
| ERPNext cross-tool (n=6) | key-fact coverage | **82.0%** | grep/read baseline 70.8% |
| Graph build | LLM credits | **0** | per-token for most systems |

Elk systeem draaide op hetzelfde harnas met hetzelfde model en dezelfde budgetten, beoordeeld door een jury die blind is gevalideerd tegen een tweede jury (90,6% overeenstemming, Cohen's kappa 0,81). Volledige tabellen per systeem, het code-intelligence-resultaat en reproductiecommando's: **[BENCHMARKS.md](../../BENCHMARKS.md)**.

---

## Documentatie

Volledige handleidingen en naslag staan op **[docs.graphify.com](https://docs.graphify.com)**:

- **[Quickstart](https://docs.graphify.com/quickstart)**: bouw je eerste graaf
- **[CLI reference](https://docs.graphify.com/reference/overview)**: elk commando en elke flag
- **[Ask better graph questions](https://docs.graphify.com/guides/querying)**: querypatronen
- **[Configuration](https://docs.graphify.com/reference/configuration)**: omgevingsvariabelen en afstemming
- **[Supported inputs](https://docs.graphify.com/concepts/supported-inputs)**: talen en bestandstypen
- **[Team workflows](https://docs.graphify.com/guides/team-workflows)** en **[PR review](https://docs.graphify.com/guides/pull-requests)**
- **[Troubleshooting](https://docs.graphify.com/troubleshooting)** en **[How it works](https://docs.graphify.com/concepts/architecture)**

---

## Vereisten

| Requirement | Minimum | Check | Install |
|---|---|---|---|
| Python | 3.11.5–3.14 | `python --version` | [python.org](https://www.python.org/downloads/) |
| uv *(aanbevolen)* | any | `uv --version` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| pipx *(alternatief)* | any | `pipx --version` | `pip install pipx` |

**Snelle installatie op macOS (Homebrew):**
```bash
brew install python@3.12 uv
```

**Snelle installatie op Windows:**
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
> **Officieel pakket:** Het PyPI-pakket is `graphifyy` (dubbele y). Andere `graphify*`-pakketten op PyPI zijn niet gelieerd. Het CLI-commando blijft `graphify`.

De officiële bronrepository is [Graphify-Labs/graphify](https://github.com/Graphify-Labs/graphify).

De quickstart met twee commando's staat bovenaan deze README. Deze sectie behandelt de installatiemethoden, project-gebonden installaties en elk ondersteund platform.

**Installatiemethoden** (kies er één):

```bash
uv tool install --python 3.14 graphifyy   # recommended, isolated env (if 'graphify' isn't found after, run: uv tool update-shell)
pipx install graphifyy      # alternative
pip install graphifyy       # may need PATH setup, see Troubleshooting below
```

Draai daarna `graphify install` één keer. Het detecteert welke assistent je draait en registreert de skill, zodat er geen configuratie per assistent nodig is. Open je AI-assistent en typ `/graphify .`

Om de assistent-skill in de huidige repository te installeren in plaats van in je
gebruikersprofiel, voeg `--project` toe:

```bash
graphify install --project
graphify install --project --platform codex
```

Project-gebonden installaties schrijven onder de huidige map, bijvoorbeeld
`.claude/skills/graphify/SKILL.md` of `.agents/skills/graphify/SKILL.md` (plus een
`references/`-bijbestand dat de skill op aanvraag laadt), en
tonen een `git add`-hint voor bestanden die gecommit kunnen worden.
Per-platform commando's die project-gebonden installaties ondersteunen accepteren dezelfde flag,
bijvoorbeeld `graphify claude install --project` of `graphify codex install --project`.

> [!TIP]
> Loop je tegen `command not found` aan, een `pip`-probleem op Mac/Windows, PowerShell-quoting, `uvx`-gebruik, git-hook-PATH-eigenaardigheden of strict mode? Zie **[Installation](https://docs.graphify.com/installation)** en **[Troubleshooting](https://docs.graphify.com/troubleshooting)**.

<details>
<summary><b>Pick your platform</b> (20+ assistants, click to expand)</summary>

| Platform | Install command |
|----------|----------------|
| Claude Code (Linux/Mac) | `graphify install` |
| Claude Code (Windows) | `graphify install` (auto-detected) or `graphify install --platform windows` |
| CodeBuddy | `graphify install --platform codebuddy` |
| Codex | `graphify install --platform codex` (aanroepen met `$graphify`) |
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
| Agent Skills (cross-framework) | `graphify install --platform agents` (alias `--platform skills`) |
| Kiro IDE/CLI | `graphify kiro install` |
| Pi coding agent | `graphify install --platform pi`, plus `graphify pi guard install` voor de native guard |
| Cursor | `graphify cursor install` |
| Devin CLI | `graphify devin install` |
| Google Antigravity | `graphify antigravity install` |

Codex-gebruikers hebben ook `multi_agent = true` nodig onder `[features]` in `~/.codex/config.toml` voor parallelle extractie. CodeBuddy gebruikt hetzelfde Agent-tool- en PreToolUse-hookmechanisme als Claude Code. Factory Droid gebruikt het `Task`-tool voor parallelle subagent-dispatch. OpenClaw en Aider gebruiken sequentiële extractie (parallelle agent-ondersteuning staat op die platforms nog in de kinderschoenen). Trae gebruikt het Agent-tool voor parallelle subagent-dispatch en ondersteunt **geen** `PreToolUse`-hooks, dus AGENTS.md is daar het altijd-aan mechanisme.

`--platform agents` (alias `--platform skills`) richt zich op de generieke cross-framework [Agent-Skills](https://github.com/anthropics/skills)-locaties: de door de spec gedefinieerde gebruikersbrede `~/.agents/skills/` (gelezen door `npx skills` en spec-conforme frameworks) voor een globale installatie, en `./.agents/skills/` voor een project-installatie (`--project`). Het kale `graphify install` blijft bewust single-platform (Claude Code): gebruik het benoemde `agents`-platform wanneer je wilt dat de skill vindbaar is voor elk framework dat `.agents/skills` leest.

Pi heeft geen `PreToolUse`-hook, dus `graphify pi guard install` registreert een native Pi-extensie (via Pi's eigen `pi install <package directory>`) die de geïnstalleerde `graphify hook-guard` uitvoert vóór Pi's `read`-, `grep`-, `find`- en zoek-achtige `bash`-aanroepen. Beslissingen over een verse/verouderde graaf en de `GRAPHIFY_HOOK_STRICT=1` eenmalige-per-sessie weigering van een geïndexeerde lezing komen uit datzelfde beleid, dus Pi komt overeen met het hookgedrag van Claude Code; de richtlijn arriveert als een `<system-reminder source="graphify">`-stuurbericht. Het vereist Pi 0.58.4 of nieuwer: eerdere versies laten een stuurbericht de rest van een parallelle batch tool-aanroepen overslaan. Het pakket wordt meegeleverd binnen de Graphify-installatie, dus installeer Graphify persistent (`uv tool install --python 3.14 graphifyy` of `pipx install graphifyy`, niet `uvx`), herstart Pi na installeren of upgraden, en verwijder het met `graphify pi guard uninstall`. Alleen lokale bestandsdoelen worden geïnspecteerd; de hook heeft `graphify` nodig op een absolute `PATH`-entry buiten het project, is begrensd tot een aanroep van twee seconden, 256 KiB-in/64 KiB-uit, en faalt open. Hetzelfde pakket laadt ook in [Oh My Pi](https://github.com/can1357/oh-my-pi): `omp plugin install "$(graphify pi guard path)"`. Het geregistreerde pad bevat de Python-versie en venv, dus voer `graphify pi guard install` opnieuw uit na het wijzigen van een van beide, en verwijder de oude entry met `pi remove <old path>`.

> Codex gebruikt `$graphify` in plaats van `/graphify`.

</details>

<details>
<summary><b>Optional extras</b> (install only what you need)</summary>

| Extra | What it adds | Install |
|---|---|---|
| `pdf` | PDF-extractie | `uv tool install --python 3.14 "graphifyy[pdf]"` |
| `office` | Ondersteuning voor `.docx` en `.xlsx` | `uv tool install --python 3.14 "graphifyy[office]"` |
| `google` | Google Sheets-rendering | `uv tool install --python 3.14 "graphifyy[google]"` |
| `video` | Video-/audiotranscriptie (faster-whisper + yt-dlp) | `uv tool install --python 3.14 "graphifyy[video]"` |
| `mcp` | MCP stdio-server | `uv tool install --python 3.14 "graphifyy[mcp]"` |
| `neo4j` | Ondersteuning voor pushen naar Neo4j | `uv tool install --python 3.14 "graphifyy[neo4j]"` |
| `falkordb` | Ondersteuning voor pushen naar FalkorDB | `uv tool install --python 3.14 "graphifyy[falkordb]"` |
| `svg` | SVG-graafexport | `uv tool install --python 3.14 "graphifyy[svg]"` |
| `leiden` | Leiden-communitydetectie (graspologic op Python < 3.13; native backend op 3.13+) | `uv tool install --python 3.14 "graphifyy[leiden]"` |
| `ollama` | Lokale inferentie met Ollama | `uv tool install --python 3.14 "graphifyy[ollama]"` |
| `openai` | OpenAI / OpenAI-compatibele API's | `uv tool install --python 3.14 "graphifyy[openai]"` |
| `gemini` | Google Gemini API | `uv tool install --python 3.14 "graphifyy[gemini]"` |
| `anthropic` | Anthropic Claude API (`--backend claude`, gebruikt `ANTHROPIC_API_KEY`) | `uv tool install --python 3.14 "graphifyy[anthropic]"` |
| `bedrock` | AWS Bedrock (gebruikt IAM, geen API-sleutel) | `uv tool install --python 3.14 "graphifyy[bedrock]"` |
| `azure` | Azure OpenAI Service (`--backend azure`, gebruikt `AZURE_OPENAI_API_KEY` + `AZURE_OPENAI_ENDPOINT`) | `uv tool install --python 3.14 "graphifyy[openai]"` |
| `sql` | SQL-schema-extractie | `uv tool install --python 3.14 "graphifyy[sql]"` |
| `postgres` | Live PostgreSQL-introspectie (`--postgres DSN`) | `uv tool install --python 3.14 "graphifyy[postgres]"` |
| `dm` | BYOND DreamMaker `.dm`/`.dme` AST-extractie (vereist mogelijk een C-compiler + `python3-dev` als er geen wheel bij je platform past) | `uv tool install --python 3.14 "graphifyy[dm]"` |
| `terraform` | Terraform / HCL `.tf`/`.tfvars`/`.hcl` AST-extractie | `uv tool install --python 3.14 "graphifyy[terraform]"` |
| `pascal` | Pascal / Delphi `.pas`/`.dpr`/`.dpk`/`.inc` AST-extractie (nauwkeurigere `calls`/`inherits`-verbindingen; valt terug op een regex-extractor bij afwezigheid) | `uv tool install --python 3.14 "graphifyy[pascal]"` |
| `ocaml` | OCaml `.ml`/`.mli` AST-extractie | `uv tool install --python 3.14 "graphifyy[ocaml]"` |
| `commonlisp` | Common Lisp `.lisp`/`.cl`/`.lsp`/`.asd` AST-extractie | `uv tool install --python 3.14 "graphifyy[commonlisp]"` |
| `robot` | Robot Framework `.robot`/`.resource`-extractie (suites, testcases, keywords, keyword-call- en resource-/library-importverbindingen) | `uv tool install --python 3.14 "graphifyy[robot]"` |
| `chinese` | Chinese query-segmentatie (jieba) | `uv tool install --python 3.14 "graphifyy[chinese]"` |
| `all` | Alles hierboven | `uv tool install --python 3.14 "graphifyy[all]"` |

</details>

---

## Laat je assistent altijd de graaf gebruiken

Draai dit één keer in je project nadat je een graaf hebt gebouwd:

Draai `graphify <platform> install` één keer in je project, bijvoorbeeld `graphify claude install` of `graphify codex install` (of `graphify install --platform <name>`).

Dit schrijft een klein configuratiebestand dat je assistent vertelt om de kennisgraaf te raadplegen voor vragen over de codebase, met voorkeur voor afgebakende queries zoals `graphify query "<question>"` boven het lezen van het volledige rapport of het grepen van ruwe bestanden.

- **Hook-platforms** (Claude Code, Gemini CLI): een hook vuurt automatisch af vóór zoek-achtige tool-aanroepen (en, op Claude Code, vóór het één voor één lezen van bronbestanden via de Read-/Glob-tools) en stuurt je assistent richting het graafpad.
- **Instructiebestand-platforms** (Codex, OpenCode, Cursor, enz.): persistente instructiebestanden (`AGENTS.md`, `.cursor/rules/`, enz.) bieden dezelfde query-first-richtlijn.

`GRAPH_REPORT.md` blijft beschikbaar voor een brede architectuurbeoordeling.

Precies welke bestanden elk platform schrijft (CodeBuddy's `CODEBUDDY.md` + `PreToolUse`-hooks, Codex's `AGENTS.md`, Kilo's native `.kilo`-plugin, Cursor's `alwaysApply`-regel, enzovoort) wordt behandeld in **[Always-on setup](https://docs.graphify.com/open-source/vibe-coding)**.

Om graphify in één keer van alle platforms te verwijderen: `graphify uninstall` (voeg `--purge` toe om ook `graphify-out/` te verwijderen). Of gebruik het per-platform commando (bijv. `graphify claude uninstall`).

### CLI-skills of MCP-instructies?

De instructies die door `graphify install` worden geïnstalleerd en die bij een Graphify MCP-verbinding worden meegeleverd, beschrijven verschillende manieren om een graaf te bevragen:

| Setup | Guidance to use | Query access |
|---|---|---|
| Lokale CLI en geïnstalleerde assistent-skill | De platforminstructies geschreven door `graphify install` | Draai `graphify query`, `graphify path` en `graphify explain` tegen de lokale graaf (standaard `graphify-out/`). |
| Verbonden Graphify MCP-server | De instructies van de verbinding en de tools die die server opsomt | Roep de opgesomde MCP-tools aan tegen de graaf die door die verbinding wordt geserveerd. Toolnamen en -beschrijvingen komen van de server. |

Beide moedigen afgebakende graafqueries aan vóór brede bronzoekopdrachten. Kies de instructies die passen bij de tools waar je assistent daadwerkelijk toegang toe heeft; geen van beide blokken stelt een universele voorrangsregel vast voor de instructiebestanden van je assistent. Als je beide integraties gebruikt, bepaal dan welke graaf elke bevraagt en kies één primair querypad in plaats van twee onvoorwaardelijke instructieblokken in `AGENTS.md` te kopiëren.

`graphify install` installeert de lokale assistent-integratie; het brengt geen MCP-verbinding tot stand. Een MCP-client hoeft geen lokale CLI-queries uit te voeren om zijn verbonden server te gebruiken. Een lokaal gehoste server heeft nog steeds een eigen Graphify-installatie en graaf nodig, terwijl een gehoste verbinding een graaf kan serveren die niet in de werkmap van de client aanwezig is. Als de verwachte tools ontbreken, controleer dan de relevante CLI-installatie of MCP-verbinding in plaats van de instructies van de andere opzet als uitwisselbaar te behandelen.

---

## Verbind je agent via MCP

Richt een willekeurige MCP-geschikte agent op een Graphify-graaf en die bevraagt de graaf rechtstreeks in plaats van bestanden te grepen. Maak verbinding met de gehoste graaf (Graphify Cloud, gratis abonnement, geen kaart):

```bash
# Claude Code
claude mcp add --transport http graphify https://api.graphify.com/mcp

# Codex
codex mcp add graphify --url https://api.graphify.com/mcp

# Gemini CLI
gemini extensions install https://github.com/Graphify-Labs/Graphify-gemini-extension
```

[![Install in Gemini CLI](https://img.shields.io/badge/Gemini%20CLI-Install%20extension-4285F4?logo=googlegemini&logoColor=white)](https://github.com/Graphify-Labs/Graphify-gemini-extension)

Liever lokaal blijven? Installeer de stdio-server met `uv tool install --python 3.14 "graphifyy[mcp]"` en draai `graphify-mcp` tegen je eigen `graph.json` — geen account nodig.

Zodra je verbonden bent, krijgt je agent deze tools:

| Tool | Wat het doet |
|---|---|
| `query_graph` | Stel een vraag in gewone taal en krijg de relevante subgraaf terug |
| `shortest_path` | Traceer hoe twee nodes met elkaar verbonden zijn |
| `get_node` / `get_neighbors` | Zoek een node op en wat die raakt |
| `get_community` / `god_nodes` | Gedetecteerde clusters en de meest verbonden hubs |
| `get_section` | Lees een gelabelde regio van de graaf |
| `graph_stats` | Omvang, talen en de verdeling van verbindingen in de graaf |

De server stelt ook PR-tooling beschikbaar (`list_prs`, `get_pr_impact`, `triage_prs`) zodat je agent pull requests kan beoordelen met graafcontext.

---

## Wat er in het rapport staat

`GRAPH_REPORT.md` vat de meest verbonden componenten, subsystemen en belangrijkste paden samen voor een brede architectuurbeoordeling. Hoe de graaf wordt gebouwd en wat die bevat: **[How graphify works](https://docs.graphify.com/concepts/architecture)**.

---

## Welke bestanden het verwerkt: ~40 languages

graphify parset ~40 programmeertalen lokaal met tree-sitter AST, en brengt documentatie, PDF's, afbeeldingen en audio/video in kaart via een optionele semantische verwerkingsslag. Volledige lijst: **[Supported inputs](https://docs.graphify.com/concepts/supported-inputs)**.

---

## Veelgebruikte commando's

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

Zie de [volledige commandoreferentie](#volledige-commandoreferentie) hieronder.

---

## Bestanden negeren

graphify respecteert `.gitignore` en ondersteunt `--exclude`-patronen en een project-`.graphifyignore`. Details: **[Configuration](https://docs.graphify.com/reference/configuration)**.


## Projectconfiguratie

Maak een `.graphifyrc` in de scan-root voor instellingen die bij het project horen in plaats van bij één run. Eén `key=value` per regel; regels die met `#` beginnen zijn commentaar.

**Dubbelzinnige extensies.** Sommige extensies betekenen in verschillende projecten verschillende talen: `.inc` is PHP op pfSense, Pascal in een Delphi-boom, SQL of assembly elders; `.h` is C of C++; `.m` is Objective-C of MATLAB. graphify moet één globale standaard kiezen, en wanneer het verkeerd kiest faalt het bestand niet: het wordt als de verkeerde taal geparset en levert een handvol toevallige nodes op, zodat de graaf gevuld lijkt terwijl de echte symbolen ontbreken. Verklaar wat de extensie in jouw repo betekent:

```
# .graphifyrc
# A language name:
language.inc=php
# Or an extension graphify already knows:
language.tpl=.ts
# Baked into the git hooks (see Team setup):
viz_node_limit=0
```

De verklaring stroomt door classificatie, extractorselectie, grammatica en resolutie, imports, `graphify watch` en de AST-cache (een bestand dat onder een andere taal opnieuw wordt geparset hergebruikt nooit de oude entry), en dezelfde `.graphifyrc` wordt gelezen door `extract`, `update`, de hooks, de MCP-server en de `/graphify`-skill. Een typefout wordt één keer op stderr gemeld en de scan gaat verder met de standaardwaarden. Hoe verklaringen samenwerken met caching, incrementele herbouw en import-resolutie: **[Configuration](https://docs.graphify.com/reference/configuration)**.

---

## Teamopzet

Commit of deel de graaf zodat je hele team dezelfde context bevraagt, en beoordeel pull requests met graafcontext. Zie **[Share context with your team](https://docs.graphify.com/guides/team-workflows)** en **[Review pull requests](https://docs.graphify.com/guides/pull-requests)**.

---

## De graaf rechtstreeks gebruiken

Naast je AI-assistent kun je `graph.json` rechtstreeks vanaf de CLI bevragen met `graphify query`, `graphify path` en `graphify explain`. Een naam die op meerdere nodes past wordt geweigerd met de kandidaten erbij vermeld in plaats van geraden. Scripts kunnen de uitkomst uit de exitcode aflezen: `0` een antwoord, `3` een dubbelzinnige naam, `4` geen overeenkomende node. Zie **[Ask better graph questions](https://docs.graphify.com/guides/querying)** en de **[query reference](https://docs.graphify.com/reference/query)**.

---

## Omgevingsvariabelen

Backends, API-sleutels, hookgedrag en afstemming worden geregeld via omgevingsvariabelen. Volledige tabel: **[Configuration](https://docs.graphify.com/reference/configuration)**.

---

## Privacy

- **Codebestanden**: lokaal verwerkt via tree-sitter. Niets verlaat je machine. Een corpus met alleen code vereist geen API-sleutel: `graphify extract` draait volledig offline. In een gemengde repo voeg je `--code-only` toe om alleen de code te indexeren en de documentatie/PDF's/afbeeldingen over te slaan die anders een LLM nodig zouden hebben.
- **Video / audio**: lokaal getranscribeerd met faster-whisper. Niets verlaat je machine.
- **Documentatie, PDF's, afbeeldingen**: verstuurd naar je AI-assistent voor semantische extractie (via de `/graphify`-skill, met welk model je IDE-sessie ook draait). Headless `graphify extract` vereist `GEMINI_API_KEY` / `GOOGLE_API_KEY` (Gemini), `MOONSHOT_API_KEY` (Kimi), `ANTHROPIC_API_KEY` (Claude), `OPENAI_API_KEY` (OpenAI), `DEEPSEEK_API_KEY` (DeepSeek), een draaiende Ollama-instantie (`OLLAMA_BASE_URL`), AWS-credentials via de standaard provider chain (Bedrock - geen API-sleutel nodig, gebruikt IAM), of de `claude` CLI-binary (Claude Code - geen API-sleutel nodig, gebruikt je Claude-abonnement). De `--dedup-llm`-flag gebruikt dezelfde sleutel.
- **Dataresidentie**: `graphify extract` detecteert automatisch welke provider te gebruiken op basis van welke API-sleutel is ingesteld (prioriteit: Gemini → Kimi → Claude → OpenAI → DeepSeek → Azure → Bedrock → Ollama). Voor code met dataresidentie-eisen gebruik je `--backend ollama` (volledig lokaal) of geef je een expliciete `--backend`-flag mee. Kimi (`MOONSHOT_API_KEY`) routeert naar Moonshot AI-servers in China.
- **Geen telemetrie**, geen gebruiksregistratie, geen analytics.
- **Query-logging**: elke aanroep van `graphify query`, `graphify path`, `graphify explain` en MCP `query_graph` wordt gelogd naar `~/.cache/graphify-queries.log` in JSON Lines-formaat (tijdstempel, vraag, corpus, teruggegeven nodes, duur). Volledige subgraaf-antwoorden worden standaard **niet** opgeslagen. Stel `GRAPHIFY_QUERY_LOG_DISABLE=1` in om je af te melden, of `GRAPHIFY_QUERY_LOG=/dev/null` om het stil te zetten zonder het codepad uit te schakelen.

---

## Troubleshooting

Veelvoorkomende installatie- en extractieproblemen en hun oplossingen: **[Troubleshooting](https://docs.graphify.com/troubleshooting)**.

---

## Volledige commandoreferentie

Elk commando en elke flag, met voorbeelden: **[CLI reference](https://docs.graphify.com/reference/overview)**.

---

## Meer informatie

- [docs.graphify.com](https://docs.graphify.com): volledige documentatie: handleidingen, commandoreferentie en integraties
- [How it works](../how-it-works.md): de extractiepijplijn, communitydetectie, betrouwbaarheidsscoring, benchmarks
- [ARCHITECTURE.md](../../ARCHITECTURE.md): moduleoverzicht, hoe je een taal toevoegt
- [Optional integrations](../docker-mcp-sqlite.md): Docker MCP Toolkit + SQLite
- [The Memory Layer](https://safishamsi.gumroad.com/l/qetvlo): het boek over de ideeën achter graphify, de architectuur van begin tot eind

---

## Graphify Cloud

[**Graphify Cloud**](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) is de altijd-aan laag bovenop graphify. In plaats van een graaf die je per map op aanvraag opnieuw bouwt, houdt het één live graaf bij over je hele softwareontwikkelingslevenscyclus:

- **80% minder tokens**: altijd-aan geheugen betekent dat je agents stoppen met het telkens opnieuw lezen en uitleggen van de codebase elke sessie.
- **Monorepo en repo-overstijgend**: één verbonden graaf over elke service en repository, niet een graaf per map.
- **Formele verificatie**: controleer architecturale en afhankelijkheidsinvarianten tegen de live graaf.
- **Code review met een vogelvluchtperspectief op je SDLC**: zie hoe een wijziging door het hele systeem rimpelt voordat je mergt.
- **SDLC-connectoren**: haal Sentry, Jira en meer binnen, zodat incidenten, tickets en code in één graaf samenkomen.
- **Altijd-aan**: werkt continu bij op de achtergrond over code, documentatie en meetings.

**[Begin gratis, geen kaart nodig &rarr;](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)**

---

## Bijdragen

Bijdragen zijn welkom. Zie **[CONTRIBUTING.md](../../CONTRIBUTING.md)** voor de ontwikkelopzet, de test- en CI-pariteitscommando's, de git-workflow en wat een sterke bijdrage maakt (uitgewerkte voorbeelden en extractiebugrapporten zijn het nuttigst). Architectuur en hoe je een taal toevoegt: [ARCHITECTURE.md](../../ARCHITECTURE.md).

Nieuw hier? Zeg hallo op [Discord](https://discord.gg/graphify) of in [GitHub Discussions](https://github.com/Graphify-Labs/graphify/discussions).

---

## Bijdragers

<a href="https://github.com/Graphify-Labs/graphify/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=Graphify-Labs/graphify" alt="graphify contributors" />
</a>

Gemaakt met [contrib.rocks](https://contrib.rocks).

---

## Vertalingen

De README is beschikbaar in 32 talen. Gebruik de taalwisselaar bovenaan dit bestand om hem in jouw taal te lezen, of blader door [`docs/translations/`](./). Om een vertaling te verbeteren of een nieuwe toe te voegen, open je een pull request tegen het bijbehorende bestand daar.

---

## Voortbouwen op graphify

Bouw je iets in het graphify-ecosysteem? Dat wordt aangemoedigd. Als je project "graphify" in de naam gebruikt (bijvoorbeeld `graphify-dashboard` of `graphify-action`), voeg dan een korte opmerking toe aan je README die verduidelijkt dat het door de community is gebouwd en niet gelieerd is aan of onderschreven wordt door Graphify Labs. "graphify" en het graphify-logo zijn merken van Graphify Labs; gebruik ze alsjeblieft niet op een manier die een officiële status suggereert.

---

## Community en links

<p align="center">
  <a href="https://graphify.com"><img src="https://img.shields.io/badge/Website-graphify.com-4c1?style=flat&logo=googlechrome&logoColor=white" alt="Website"/></a>
  <a href="https://discord.gg/graphify"><img src="https://img.shields.io/badge/Discord-Join-5865F2?style=flat&logo=discord&logoColor=white" alt="Discord"/></a>
  <a href="https://x.com/graphify"><img src="https://img.shields.io/badge/X-graphify-000000?logo=x&logoColor=white" alt="X"/></a>
  <a href="https://www.youtube.com/@graphifylabs"><img src="https://img.shields.io/badge/YouTube-Graphify%20Labs-FF0000?style=flat&logo=youtube&logoColor=white" alt="YouTube"/></a>
  <a href="https://github.com/sponsors/safishamsi"><img src="https://img.shields.io/badge/sponsor-safishamsi-ea4aaa?logo=github-sponsors" alt="Sponsor"/></a>
  <a href="https://safishamsi.gumroad.com/l/qetvlo"><img src="https://img.shields.io/badge/Book-The%20Memory%20Layer-2ea44f?style=flat&logo=gitbook&logoColor=white" alt="The Memory Layer"/></a>
</p>
