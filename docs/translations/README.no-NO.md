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
  Gjør kodebasen din til en spørrbar kunnskapsgraf. Spor avhengigheter, forstå hvordan komponenter henger sammen, og gi kodeassistenten din gjenbrukbar kontekst på tvers av økter.
</p>

<p align="center">
  <a href="https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss"><b>Kom gratis i gang, uten kort &rarr;</b></a> &nbsp;&middot;&nbsp; <b>Graphify Cloud</b> holder den grafen alltid på gjennom hele SDLC-en din.
</p>

Skriv `/graphify` i AI-kodeassistenten din, så kartlegger den hele prosjektet ditt (kode, dokumenter, PDF-filer, bilder, videoer) til en **kunnskapsgraf** som du kan **spørre i stedet for å greppe** gjennom filer.

- **Kode kartlegges gratis, helt lokalt.** Kode parses med tree-sitter AST: deterministisk, ingen LLM, ingenting forlater maskinen din. (Dokumenter, PDF-filer, bilder og video bruker assistentens modell, eller en konfigurert API-nøkkel, for en semantisk gjennomgang.)
- **Hver kant forklares.** Hver tilkobling merkes `EXTRACTED` (eksplisitt i kilden) eller `INFERRED` (utledet av graphify), slik at du kan skille det som ble lest direkte fra det som ble utledet.
- **Ikke en vektorindeks.** Ingen embeddings, ingen vektorlagring: en ekte graf som du traverserer. Still et spørsmål, spor stien mellom to ting, eller forklar ett konsept.

> [!NOTE]
> **Vil du ha dette alltid på?** [Graphify Cloud](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) holder grafen levende gjennom hele SDLC-en din: støtte for monorepo og kryssrepo, formell verifisering og kodegjennomgang med fugleperspektiv over SDLC-en din, pluss koblinger for Sentry, Jira og mer, slik at hendelser og saker ligger i samme graf som koden din. **[Kom gratis i gang, uten kort](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)**.

<p align="center">
  <img src="https://raw.githubusercontent.com/Graphify-Labs/graphify/v8/docs/graph-hero.png" alt="graphify's interactive graph.html showing the FastAPI codebase as a force-directed knowledge graph with a legend of detected subsystems" width="900">
</p>
<p align="center">
  <em>FastAPI-kodebasen kartlagt av graphify. Hver node er et konsept, farger er detekterte delsystemer, og alt sammen er klikkbart i graph.html.</em>
</p>

**Kom i gang** (30 sekunder). Krever Python 3.11.5–3.14 og uv (eller pipx):

```bash
uv tool install --python 3.14 graphifyy      # install the CLI (or: pipx install graphifyy)
graphify install               # sets up Claude Code (the default)
```

Bruker du en annen assistent? Navngi den eksplisitt:

```bash
graphify cursor install              # Cursor
graphify install --platform codex    # Codex (invoke with $graphify, not /graphify)
```

Se [velg plattformen din](#install) for alle 20+ assistenter.

Deretter, i AI-assistenten din:

```
/graphify .
```

Det var det. Du får **tre filer**:

```
graphify-out/
├── graph.html       open in any browser: click nodes, filter, search
├── GRAPH_REPORT.md  the highlights: key concepts, surprising connections, suggested questions
└── graph.json       the full graph: query it anytime without re-reading your files
```

Den lagrede grafen inkluderer `graph.schema_version` slik at integrasjoner kan oppdage
inkompatible formatendringer, pluss `graph.graphify_version` som identifiserer den
Graphify-utgivelsen som produserte den.

**Én installasjon, hvilken som helst assistent, hvilket som helst OS.** Claude Code, Cursor, Codex, Gemini CLI, GitHub Copilot og 20+ flere, på macOS, Linux og Windows: [velg plattformen din](#install).

---

## Se det i aksjon

<p align="center">
  <img src="https://raw.githubusercontent.com/Graphify-Labs/graphify/v8/docs/demo-path.svg" alt="graphify path query: a terminal asks for the shortest path between FastAPI and ModelField, and the answer lights up hop by hop across the knowledge graph" width="900">
</p>

Når grafen er bygget, spør du i den i stedet for å lese filer. Ekte output, graphify kjørt på FastAPI-kodebasen vist ovenfor:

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

Hver kant bærer et **konfidensmerke** (`EXTRACTED` = eksplisitt i kilden, `INFERRED` = utledet ved resolusjon), slik at du kan skille det som ble lest direkte fra det som ble utledet. `graphify query "<question>"` returnerer en avgrenset delgraf for et spørsmål i klarspråk, og `graphify path A B` sporer hvordan to ting henger sammen.

---

## Hva den gjør

Hva du får ut av boksen:

| Funksjon | Hva du får |
|---|---|
| **Mest tilkoblede komponenter** | Konseptene som alt flyter gjennom — grafens hubber (også kalt *god nodes*) |
| **Delsystemer** | Grafen delt opp i sammenhengende grupper (Leiden *fellesskap*), hver med en LLM-fri etikett |
| **Lenker på tvers av filer** | `calls` / `imports` / `inherits` / `mixes_in` løst opp på tvers av ~40 språk via tree-sitter AST |
| **Query, path, explain** | Still et spørsmål, spor stien mellom to ting, eller forklar ett konsept, alt mot `graph.json` |
| **Begrunnelse + dokumentreferanser** | `# NOTE:` / `# WHY:`-kommentarer og ADR/RFC-sitater blir førsteklasses noder koblet til koden |
| **Utover kode** | Dokumenter, PDF-filer, bilder og video/lyd kartlegges alle inn i samme graf |
| **Lokalt først** | Kode parses lokalt med tree-sitter (ingen LLM, ingenting forlater maskinen din); kun den semantiske gjennomgangen av dokumenter/medier kaller en backend, og kun hvis du konfigurerer en |

> [!TIP]
> Kjører du dette på tvers av mange repoer eller et monorepo? [Graphify Cloud](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) gjør det kontinuerlig og kutter agentenes tokenforbruk med 80%, med kryssrepolenker, kodegjennomgang på tvers av hele SDLC-en, formell verifisering og Sentry/Jira-koblinger. [Kom gratis i gang, uten kort &rarr;](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)

---

## Når du bør gripe til Graphify

Grip til grafen når du trenger å forstå en kodebase, ikke bare lese gjennom den:

| Situasjon | Hva du spør Graphify om |
|---|---|
| Å komme inn i et ukjent prosjekt | "Forklar hvordan hovedkomponentene henger sammen." |
| Å endre en delt komponent | "Spor kallerne og avhengighetene dens." |
| Å undersøke en bug | "Vis stien mellom dette endepunktet og lagringen." |
| Å gå tilbake til tidligere arbeid | "Finn de relevante designbeslutningene og notatene." |

---

## Benchmarks: 0.497 recall@10, 0 LLM credits

| Benchmark | Mål | graphify | Feltet |
|---|---|---|---|
| LOCOMO (n=300) | recall@10 | **0.497** | mem0 0.048, supermemory 0.149 |
| LOCOMO (n=300) | QA-nøyaktighet | 45.3% | supermemory 49.7%, mem0 27.3% |
| LongMemEval-S (n=50) | QA-nøyaktighet | **76%** | på linje med tett RAG |
| ERPNext på tvers av verktøy (n=6) | dekning av nøkkelfakta | **82.0%** | grep/read-grunnlinje 70.8% |
| Grafbygging | LLM-kreditter | **0** | per token for de fleste systemer |

Hvert system kjørte på samme harness med samme modell og budsjetter, vurdert av en dommer blindvalidert mot en annen dommer (90.6% enighet, Cohens kappa 0.81). Fullstendige tabeller per system, resultatet for kodeintelligens og reproduksjonskommandoer: **[BENCHMARKS.md](../../BENCHMARKS.md)**.

---

## Dokumentasjon

Fullstendige veiledninger og referanse finnes på **[docs.graphify.com](https://docs.graphify.com)**:

- **[Hurtigstart](https://docs.graphify.com/quickstart)**: bygg din første graf
- **[CLI-referanse](https://docs.graphify.com/reference/overview)**: hver kommando og hvert flagg
- **[Still bedre grafspørsmål](https://docs.graphify.com/guides/querying)**: spørringsmønstre
- **[Konfigurasjon](https://docs.graphify.com/reference/configuration)**: miljøvariabler og justering
- **[Støttede input](https://docs.graphify.com/concepts/supported-inputs)**: språk og filtyper
- **[Teamarbeidsflyter](https://docs.graphify.com/guides/team-workflows)** og **[PR-gjennomgang](https://docs.graphify.com/guides/pull-requests)**
- **[Feilsøking](https://docs.graphify.com/troubleshooting)** og **[Slik fungerer det](https://docs.graphify.com/concepts/architecture)**

---

## Forutsetninger

| Krav | Minimum | Sjekk | Installer |
|---|---|---|---|
| Python | 3.11.5–3.14 | `python --version` | [python.org](https://www.python.org/downloads/) |
| uv *(anbefalt)* | hvilken som helst | `uv --version` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| pipx *(alternativ)* | hvilken som helst | `pipx --version` | `pip install pipx` |

**macOS rask installasjon (Homebrew):**
```bash
brew install python@3.12 uv
```

**Windows rask installasjon:**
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
> **Offisiell pakke:** PyPI-pakken er `graphifyy` (dobbel-y). Andre `graphify*`-pakker på PyPI er ikke tilknyttet. CLI-kommandoen er fortsatt `graphify`.

Det offisielle kildekoderepositoriet er [Graphify-Labs/graphify](https://github.com/Graphify-Labs/graphify).

Hurtigstarten med to kommandoer står øverst i denne README-en. Denne seksjonen dekker installasjonsmetodene, prosjektavgrensede installasjoner og hver støttede plattform.

**Installasjonsmetoder** (velg én):

```bash
uv tool install --python 3.14 graphifyy   # recommended, isolated env (if 'graphify' isn't found after, run: uv tool update-shell)
pipx install graphifyy      # alternative
pip install graphifyy       # may need PATH setup, see Troubleshooting below
```

Kjør deretter `graphify install` én gang. Den oppdager hvilken assistent du kjører og registrerer ferdigheten, så det finnes ingen oppsett per assistent. Åpne AI-assistenten din og skriv `/graphify .`

For å installere assistentferdigheten i det gjeldende repositoriet i stedet for
brukerprofilen din, legg til `--project`:

```bash
graphify install --project
graphify install --project --platform codex
```

Prosjektavgrensede installasjoner skrives under den gjeldende katalogen, for eksempel
`.claude/skills/graphify/SKILL.md` eller `.agents/skills/graphify/SKILL.md` (pluss en
`references/`-sidecar som ferdigheten laster ved behov), og
skriver ut et `git add`-hint for filer som kan committes.
Kommandoer per plattform som støtter prosjektavgrensede installasjoner, godtar samme flagg,
for eksempel `graphify claude install --project` eller `graphify codex install --project`.

> [!TIP]
> Støter du på `command not found`, et `pip`-problem på Mac/Windows, PowerShell-siteringer, `uvx`-bruk, PATH-særtrekk med git-hooks eller strict mode? Se **[Installasjon](https://docs.graphify.com/installation)** og **[Feilsøking](https://docs.graphify.com/troubleshooting)**.

<details>
<summary><b>Velg plattformen din</b> (20+ assistenter, klikk for å utvide)</summary>

| Plattform | Installasjonskommando |
|----------|----------------|
| Claude Code (Linux/Mac) | `graphify install` |
| Claude Code (Windows) | `graphify install` (oppdages automatisk) eller `graphify install --platform windows` |
| CodeBuddy | `graphify install --platform codebuddy` |
| Codex | `graphify install --platform codex` (kall med `$graphify`) |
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
| Agent Skills (på tvers av rammeverk) | `graphify install --platform agents` (alias `--platform skills`) |
| Kiro IDE/CLI | `graphify kiro install` |
| Pi coding agent | `graphify install --platform pi`, pluss `graphify pi guard install` for den innebygde vakten |
| Cursor | `graphify cursor install` |
| Devin CLI | `graphify devin install` |
| Google Antigravity | `graphify antigravity install` |

Codex-brukere trenger også `multi_agent = true` under `[features]` i `~/.codex/config.toml` for parallell ekstraksjon. CodeBuddy bruker samme Agent-verktøy og PreToolUse-hookmekanisme som Claude Code. Factory Droid bruker `Task`-verktøyet for parallell utsending av subagenter. OpenClaw og Aider bruker sekvensiell ekstraksjon (støtte for parallelle agenter er fortsatt tidlig på disse plattformene). Trae bruker Agent-verktøyet for parallell utsending av subagenter og støtter **ikke** `PreToolUse`-hooks, så AGENTS.md er den alltid-på-mekanismen.

`--platform agents` (alias `--platform skills`) retter seg mot de generiske plasseringene for [Agent-Skills](https://github.com/anthropics/skills) på tvers av rammeverk: spesifikasjonens brukerglobale `~/.agents/skills/` (leses av `npx skills` og spesifikasjonskonforme rammeverk) for en global installasjon, og `./.agents/skills/` for en prosjektinstallasjon (`--project`). Det bare `graphify install` forblir enkeltplattform (Claude Code) med vilje: bruk den navngitte `agents`-plattformen når du vil at ferdigheten skal kunne oppdages av ethvert rammeverk som leser `.agents/skills`.

Pi har ingen `PreToolUse`-hook, så `graphify pi guard install` registrerer en innebygd Pi-utvidelse (via Pis egen `pi install <package directory>`) som kjører den installerte `graphify hook-guard` før Pis `read`-, `grep`-, `find`- og søkelignende `bash`-kall. Beslutninger om fersk/foreldet graf og den `GRAPHIFY_HOOK_STRICT=1` én-gang-per-økt-nektelsen av indekserte lesinger kommer fra den samme policyen, så Pi matcher Claude Codes hook-atferd; veiledning ankommer som en `<system-reminder source="graphify">`-styringsmelding. Den trenger Pi 0.58.4 eller nyere: tidligere versjoner lot en styringsmelding hoppe over resten av en parallell verktøykallsbatch. Pakken leveres inne i Graphify-installasjonen, så installer Graphify vedvarende (`uv tool install --python 3.14 graphifyy` eller `pipx install graphifyy`, ikke `uvx`), start Pi på nytt etter installasjon eller oppgradering, og fjern den med `graphify pi guard uninstall`. Kun lokale filmål inspiseres; hooken trenger `graphify` på en absolutt `PATH`-oppføring utenfor prosjektet, er begrenset til et to-sekunders, 256 KiB-inn/64 KiB-ut-kall, og feiler åpent. Den samme pakken laster også i [Oh My Pi](https://github.com/can1357/oh-my-pi): `omp plugin install "$(graphify pi guard path)"`. Den registrerte stien inneholder Python-versjonen og venv-en, så kjør `graphify pi guard install` på nytt etter at du har endret en av dem, og fjern den gamle oppføringen med `pi remove <old path>`.

> Codex bruker `$graphify` i stedet for `/graphify`.

</details>

<details>
<summary><b>Valgfrie ekstraer</b> (installer bare det du trenger)</summary>

| Ekstra | Hva det legger til | Installer |
|---|---|---|
| `pdf` | PDF-ekstraksjon | `uv tool install --python 3.14 "graphifyy[pdf]"` |
| `office` | Støtte for `.docx` og `.xlsx` | `uv tool install --python 3.14 "graphifyy[office]"` |
| `google` | Rendering av Google Sheets | `uv tool install --python 3.14 "graphifyy[google]"` |
| `video` | Transkribering av video/lyd (faster-whisper + yt-dlp) | `uv tool install --python 3.14 "graphifyy[video]"` |
| `mcp` | MCP stdio-server | `uv tool install --python 3.14 "graphifyy[mcp]"` |
| `neo4j` | Støtte for push til Neo4j | `uv tool install --python 3.14 "graphifyy[neo4j]"` |
| `falkordb` | Støtte for push til FalkorDB | `uv tool install --python 3.14 "graphifyy[falkordb]"` |
| `svg` | SVG-grafeksport | `uv tool install --python 3.14 "graphifyy[svg]"` |
| `leiden` | Leiden-fellesskapsdetektering (graspologic på Python < 3.13; innebygd backend på 3.13+) | `uv tool install --python 3.14 "graphifyy[leiden]"` |
| `ollama` | Lokal inferens med Ollama | `uv tool install --python 3.14 "graphifyy[ollama]"` |
| `openai` | OpenAI / OpenAI-kompatible API-er | `uv tool install --python 3.14 "graphifyy[openai]"` |
| `gemini` | Google Gemini API | `uv tool install --python 3.14 "graphifyy[gemini]"` |
| `anthropic` | Anthropic Claude API (`--backend claude`, bruker `ANTHROPIC_API_KEY`) | `uv tool install --python 3.14 "graphifyy[anthropic]"` |
| `bedrock` | AWS Bedrock (bruker IAM, ingen API-nøkkel) | `uv tool install --python 3.14 "graphifyy[bedrock]"` |
| `azure` | Azure OpenAI Service (`--backend azure`, bruker `AZURE_OPENAI_API_KEY` + `AZURE_OPENAI_ENDPOINT`) | `uv tool install --python 3.14 "graphifyy[openai]"` |
| `sql` | Ekstraksjon av SQL-skjema | `uv tool install --python 3.14 "graphifyy[sql]"` |
| `postgres` | Live-introspeksjon av PostgreSQL (`--postgres DSN`) | `uv tool install --python 3.14 "graphifyy[postgres]"` |
| `dm` | BYOND DreamMaker `.dm`/`.dme` AST-ekstraksjon (kan trenge en C-kompilator + `python3-dev` hvis ingen wheel matcher plattformen din) | `uv tool install --python 3.14 "graphifyy[dm]"` |
| `terraform` | Terraform / HCL `.tf`/`.tfvars`/`.hcl` AST-ekstraksjon | `uv tool install --python 3.14 "graphifyy[terraform]"` |
| `pascal` | Pascal / Delphi `.pas`/`.dpr`/`.dpk`/`.inc` AST-ekstraksjon (mer nøyaktige `calls`/`inherits`-kanter; faller tilbake til en regex-ekstraktor når den mangler) | `uv tool install --python 3.14 "graphifyy[pascal]"` |
| `ocaml` | OCaml `.ml`/`.mli` AST-ekstraksjon | `uv tool install --python 3.14 "graphifyy[ocaml]"` |
| `commonlisp` | Common Lisp `.lisp`/`.cl`/`.lsp`/`.asd` AST-ekstraksjon | `uv tool install --python 3.14 "graphifyy[commonlisp]"` |
| `robot` | Robot Framework `.robot`/`.resource`-ekstraksjon (suiter, testtilfeller, nøkkelord, kanter for nøkkelordkall og ressurs-/biblioteksimport) | `uv tool install --python 3.14 "graphifyy[robot]"` |
| `chinese` | Kinesisk spørringssegmentering (jieba) | `uv tool install --python 3.14 "graphifyy[chinese]"` |
| `all` | Alt ovenfor | `uv tool install --python 3.14 "graphifyy[all]"` |

</details>

---

## Få assistenten din til alltid å bruke grafen

Kjør dette én gang i prosjektet ditt etter at du har bygget en graf:

Kjør `graphify <platform> install` én gang i prosjektet ditt, for eksempel `graphify claude install` eller `graphify codex install` (eller `graphify install --platform <name>`).

Dette skriver en liten konfigurasjonsfil som forteller assistenten din at den skal konsultere kunnskapsgrafen for spørsmål om kodebasen, og foretrekke avgrensede spørringer som `graphify query "<question>"` fremfor å lese hele rapporten eller greppe rå filer.

- **Hook-plattformer** (Claude Code, Gemini CLI): en hook utløses automatisk før søkelignende verktøykall (og, på Claude Code, før kildefiler leses én etter én via Read/Glob-verktøyene) og dytter assistenten din mot grafstien.
- **Instruksjonsfilplattformer** (Codex, OpenCode, Cursor osv.): vedvarende instruksjonsfiler (`AGENTS.md`, `.cursor/rules/` osv.) gir den samme spørring-først-veiledningen.

`GRAPH_REPORT.md` er fortsatt tilgjengelig for bred arkitekturgjennomgang.

Nøyaktig hvilke filer hver plattform skriver (CodeBuddys `CODEBUDDY.md` + `PreToolUse`-hooks, Codex' `AGENTS.md`, Kilos innebygde `.kilo`-plugin, Cursors `alwaysApply`-regel osv.) er dekket i **[Alltid-på-oppsett](https://docs.graphify.com/open-source/vibe-coding)**.

For å fjerne graphify fra alle plattformer på én gang: `graphify uninstall` (legg til `--purge` for også å slette `graphify-out/`). Eller bruk kommandoen per plattform (f.eks. `graphify claude uninstall`).

### CLI-ferdigheter eller MCP-instruksjoner?

Instruksjonene installert av `graphify install` og de som følger med en Graphify MCP-tilkobling, beskriver ulike måter å spørre en graf på:

| Oppsett | Veiledning å bruke | Spørringstilgang |
|---|---|---|
| Lokal CLI og installert assistentferdighet | Plattforminstruksjonene skrevet av `graphify install` | Kjør `graphify query`, `graphify path` og `graphify explain` mot den lokale grafen (`graphify-out/` som standard). |
| Tilkoblet Graphify MCP-server | Tilkoblingens instruksjoner og verktøyene som den serveren lister | Kall de listede MCP-verktøyene mot grafen som den tilkoblingen server. Verktøynavn og beskrivelser kommer fra serveren. |

Begge oppmuntrer til avgrensede grafspørringer før brede kildesøk. Velg instruksjonene som matcher verktøyene assistenten din faktisk har tilgang til; ingen av blokkene etablerer en universell presedensregel for assistentens instruksjonsfiler. Hvis du bruker begge integrasjonene, identifiser hvilken graf hver av dem spør, og velg én primær spørringssti i stedet for å kopiere to ubetingede instruksjonsblokker inn i `AGENTS.md`.

`graphify install` installerer den lokale assistentintegrasjonen; den etablerer ikke en MCP-tilkobling. En MCP-klient trenger ikke å kjøre lokale CLI-spørringer for å bruke sin tilkoblede server. En lokalt vertsbasert server trenger fortsatt sin egen Graphify-installasjon og graf, mens en vertsbasert tilkobling kan servere en graf som ikke er til stede i klientens arbeidskatalog. Hvis de forventede verktøyene mangler, sjekk den relevante CLI-installasjonen eller MCP-tilkoblingen i stedet for å behandle det andre oppsettets instruksjoner som utbyttbare.

---

## Koble til agenten din via MCP

Pek en hvilken som helst MCP-kompatibel agent mot en Graphify-graf, så spør den grafen direkte i stedet for å greppe filer. Koble til den vertsbaserte grafen (Graphify Cloud, gratis plan, uten kort):

```bash
# Claude Code
claude mcp add --transport http graphify https://api.graphify.com/mcp

# Codex
codex mcp add graphify --url https://api.graphify.com/mcp

# Gemini CLI
gemini extensions install https://github.com/Graphify-Labs/Graphify-gemini-extension
```

[![Install in Gemini CLI](https://img.shields.io/badge/Gemini%20CLI-Install%20extension-4285F4?logo=googlegemini&logoColor=white)](https://github.com/Graphify-Labs/Graphify-gemini-extension)

Vil du heller holde deg lokal? Installer stdio-serveren med `uv tool install --python 3.14 "graphifyy[mcp]"` og kjør `graphify-mcp` mot din egen `graph.json` – ingen konto nødvendig.

Når du er tilkoblet, får agenten din disse verktøyene:

| Verktøy | Hva det gjør |
|---|---|
| `query_graph` | Still et spørsmål i klarspråk, og få tilbake den relevante delgrafen |
| `shortest_path` | Spor hvordan to noder henger sammen |
| `get_node` / `get_neighbors` | Slå opp en node og hva den berører |
| `get_community` / `god_nodes` | Detekterte klynger og de mest tilkoblede hubbene |
| `get_section` | Les en merket region av grafen |
| `graph_stats` | Grafens størrelse, språk og kantfordeling |

Serveren eksponerer også PR-verktøy (`list_prs`, `get_pr_impact`, `triage_prs`), slik at agenten din kan gjennomgå pull requests med grafkontekst.

---

## Hva som er i rapporten

`GRAPH_REPORT.md` oppsummerer de mest tilkoblede komponentene, delsystemene og nøkkelstiene for bred arkitekturgjennomgang. Hvordan grafen bygges og hva den inneholder: **[Slik fungerer graphify](https://docs.graphify.com/concepts/architecture)**.

---

## Hvilke filer den håndterer: ~40 språk

graphify parser ~40 programmeringsspråk lokalt med tree-sitter AST, og kartlegger dokumenter, PDF-filer, bilder og lyd/video gjennom en valgfri semantisk gjennomgang. Full liste: **[Støttede input](https://docs.graphify.com/concepts/supported-inputs)**.

---

## Vanlige kommandoer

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

Se den [fullstendige kommandoreferansen](#fullstendig-kommandoreferanse) nedenfor.

---

## Ignorering av filer

graphify respekterer `.gitignore` og støtter `--exclude`-mønstre og en prosjekt-`.graphifyignore`. Detaljer: **[Konfigurasjon](https://docs.graphify.com/reference/configuration)**.


## Prosjektkonfigurasjon

Opprett en `.graphifyrc` i skanneroten for innstillinger som hører til prosjektet snarere enn til én kjøring. Én `key=value` per linje; linjer som begynner med `#` er kommentarer.

**Tvetydige filendelser.** Noen filendelser betyr ulike språk i ulike prosjekter: `.inc` er PHP på pfSense, Pascal i et Delphi-tre, SQL eller assembly andre steder; `.h` er C eller C++; `.m` er Objective-C eller MATLAB. graphify må velge én global standard, og når den velger feil, feiler ikke filen: den parses som feil språk og gir en håndfull tilfeldige noder, så grafen ser befolket ut mens de ekte symbolene mangler. Deklarer hva filendelsen betyr i repoet ditt:

```
# .graphifyrc
# A language name:
language.inc=php
# Or an extension graphify already knows:
language.tpl=.ts
# Baked into the git hooks (see Team setup):
viz_node_limit=0
```

Deklarasjonen flyter gjennom klassifisering, valg av ekstraktor, grammatikk og resolusjon, imports, `graphify watch` og AST-cachen (en fil som reparses under et annet språk, gjenbruker aldri den gamle oppføringen), og den samme `.graphifyrc` leses av `extract`, `update`, hookene, MCP-serveren og `/graphify`-ferdigheten. En skrivefeil rapporteres én gang på stderr, og skanningen fortsetter med standardverdiene. Hvordan deklarasjoner samvirker med caching, inkrementelle ombygginger og importresolusjon: **[Konfigurasjon](https://docs.graphify.com/reference/configuration)**.

---

## Teamoppsett

Commit eller del grafen slik at hele teamet ditt spør mot den samme konteksten, og gjennomgå pull requests med grafkontekst. Se **[Del kontekst med teamet ditt](https://docs.graphify.com/guides/team-workflows)** og **[Gjennomgå pull requests](https://docs.graphify.com/guides/pull-requests)**.

---

## Bruke grafen direkte

Utover AI-assistenten din kan du spørre `graph.json` rett fra CLI-en med `graphify query`, `graphify path` og `graphify explain`. Et navn som matcher flere noder, avvises med kandidatene listet opp i stedet for gjettet. Skript kan lese utfallet fra exit-koden: `0` et svar, `3` et tvetydig navn, `4` ingen matchende node. Se **[Still bedre grafspørsmål](https://docs.graphify.com/guides/querying)** og **[spørringsreferansen](https://docs.graphify.com/reference/query)**.

---

## Miljøvariabler

Backends, API-nøkler, hook-atferd og justering styres av miljøvariabler. Full tabell: **[Konfigurasjon](https://docs.graphify.com/reference/configuration)**.

---

## Personvern

- **Kodefiler**: behandles lokalt via tree-sitter. Ingenting forlater maskinen din. Et korpus med kun kode krever ingen API-nøkkel: `graphify extract` kjører helt offline. På et blandet repo, legg til `--code-only` for å indeksere bare koden og hoppe over dokumenter/PDF-filer/bilder som ellers ville trenge en LLM.
- **Video / lyd**: transkriberes lokalt med faster-whisper. Ingenting forlater maskinen din.
- **Dokumenter, PDF-filer, bilder**: sendes til AI-assistenten din for semantisk ekstraksjon (via `/graphify`-ferdigheten, med modellen IDE-økten din kjører). Headless `graphify extract` krever `GEMINI_API_KEY` / `GOOGLE_API_KEY` (Gemini), `MOONSHOT_API_KEY` (Kimi), `ANTHROPIC_API_KEY` (Claude), `OPENAI_API_KEY` (OpenAI), `DEEPSEEK_API_KEY` (DeepSeek), en kjørende Ollama-instans (`OLLAMA_BASE_URL`), AWS-legitimasjon via den standardmessige leverandørkjeden (Bedrock – ingen API-nøkkel nødvendig, bruker IAM), eller `claude`-CLI-binæren (Claude Code – ingen API-nøkkel nødvendig, bruker Claude-abonnementet ditt). Flagget `--dedup-llm` bruker samme nøkkel.
- **Datalagring**: `graphify extract` oppdager automatisk hvilken leverandør som skal brukes basert på hvilken API-nøkkel som er satt (prioritet: Gemini → Kimi → Claude → OpenAI → DeepSeek → Azure → Bedrock → Ollama). For kode med krav til datalagring, bruk `--backend ollama` (helt lokal) eller angi et eksplisitt `--backend`-flagg. Kimi (`MOONSHOT_API_KEY`) rutes til Moonshot AI-servere i Kina.
- **Ingen telemetri**, ingen bruksporing, ingen analyse.
- **Spørringslogging**: hvert `graphify query`-, `graphify path`-, `graphify explain`- og MCP `query_graph`-kall logges til `~/.cache/graphify-queries.log` i JSON Lines-format (tidsstempel, spørsmål, korpus, returnerte noder, varighet). Fullstendige delgraf-svar lagres **ikke** som standard. Sett `GRAPHIFY_QUERY_LOG_DISABLE=1` for å melde deg av, eller `GRAPHIFY_QUERY_LOG=/dev/null` for å dempe uten å deaktivere kodestien.

---

## Feilsøking

Vanlige installasjons- og ekstraksjonsproblemer og løsningene deres: **[Feilsøking](https://docs.graphify.com/troubleshooting)**.

---

## Fullstendig kommandoreferanse

Hver kommando og hvert flagg, med eksempler: **[CLI-referanse](https://docs.graphify.com/reference/overview)**.

---

## Lær mer

- [docs.graphify.com](https://docs.graphify.com): full dokumentasjon: veiledninger, kommandoreferanse og integrasjoner
- [Slik fungerer det](../how-it-works.md): ekstraksjonspipelinen, fellesskapsdetektering, konfidensscoring, benchmarks
- [ARCHITECTURE.md](../../ARCHITECTURE.md): moduloversikt, hvordan man legger til et språk
- [Valgfrie integrasjoner](../docker-mcp-sqlite.md): Docker MCP Toolkit + SQLite
- [The Memory Layer](https://safishamsi.gumroad.com/l/qetvlo): boken om ideene bak graphify, arkitekturen fra ende til ende

---

## Graphify Cloud

[**Graphify Cloud**](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) er det alltid-på-laget bygget oppå graphify. I stedet for en graf du bygger på nytt ved behov per mappe, holder det én levende graf gjennom hele programvareutviklingslivssyklusen din:

- **80% færre tokens**: alltid-på-minne betyr at agentene dine slutter å lese om og forklare om kodebasen hver økt.
- **Monorepo og kryssrepo**: én sammenkoblet graf på tvers av hver tjeneste og hvert repository, ikke en graf per mappe.
- **Formell verifisering**: sjekk arkitektur- og avhengighetsinvarianter mot den levende grafen.
- **Kodegjennomgang med fugleperspektiv over SDLC-en din**: se hvordan en endring sprer seg gjennom hele systemet før du merger.
- **SDLC-koblinger**: hent inn Sentry, Jira og mer, slik at hendelser, saker og kode lever i én graf.
- **Alltid på**: oppdateres kontinuerlig i bakgrunnen på tvers av kode, dokumenter og møter.

**[Kom gratis i gang, uten kort &rarr;](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)**

---

## Bidra

Bidrag er velkomne. Se **[CONTRIBUTING.md](../../CONTRIBUTING.md)** for utviklingsoppsettet, test- og CI-paritetskommandoene, git-arbeidsflyten og hva som gjør et sterkt bidrag (gjennomarbeidede eksempler og feilrapporter om ekstraksjon er mest nyttige). Arkitektur og hvordan man legger til et språk: [ARCHITECTURE.md](../../ARCHITECTURE.md).

Ny her? Si hei på [Discord](https://discord.gg/graphify) eller i [GitHub Discussions](https://github.com/Graphify-Labs/graphify/discussions).

---

## Bidragsytere

<a href="https://github.com/Graphify-Labs/graphify/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=Graphify-Labs/graphify" alt="graphify contributors" />
</a>

Laget med [contrib.rocks](https://contrib.rocks).

---

## Oversettelser

README-en er tilgjengelig på 32 språk. Bruk språkvelgeren øverst i denne filen for å lese den på ditt eget, eller bla gjennom [`docs/translations/`](./). For å forbedre en oversettelse eller legge til en ny, åpne en pull request mot den tilsvarende filen der.

---

## Bygge på graphify

Bygger du noe i graphify-økosystemet? Det oppmuntres. Hvis prosjektet ditt bruker "graphify" i navnet sitt (for eksempel `graphify-dashboard` eller `graphify-action`), legg gjerne til en kort merknad i README-en din som tydeliggjør at det er community-bygget og ikke tilknyttet eller godkjent av Graphify Labs. "graphify" og graphify-logoen er varemerker tilhørende Graphify Labs; vennligst ikke bruk dem på en måte som antyder offisiell status.

---

## Fellesskap og lenker

<p align="center">
  <a href="https://graphify.com"><img src="https://img.shields.io/badge/Website-graphify.com-4c1?style=flat&logo=googlechrome&logoColor=white" alt="Website"/></a>
  <a href="https://discord.gg/graphify"><img src="https://img.shields.io/badge/Discord-Join-5865F2?style=flat&logo=discord&logoColor=white" alt="Discord"/></a>
  <a href="https://x.com/graphify"><img src="https://img.shields.io/badge/X-graphify-000000?logo=x&logoColor=white" alt="X"/></a>
  <a href="https://www.youtube.com/@graphifylabs"><img src="https://img.shields.io/badge/YouTube-Graphify%20Labs-FF0000?style=flat&logo=youtube&logoColor=white" alt="YouTube"/></a>
  <a href="https://github.com/sponsors/safishamsi"><img src="https://img.shields.io/badge/sponsor-safishamsi-ea4aaa?logo=github-sponsors" alt="Sponsor"/></a>
  <a href="https://safishamsi.gumroad.com/l/qetvlo"><img src="https://img.shields.io/badge/Book-The%20Memory%20Layer-2ea44f?style=flat&logo=gitbook&logoColor=white" alt="The Memory Layer"/></a>
</p>
