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
  <b>Contesto della base di codice condiviso per agenti e umani.</b>
  <br/>
  Trasforma la tua base di codice in un grafo della conoscenza interrogabile. Traccia le dipendenze, capisci come i componenti si collegano e dai al tuo agente di programmazione un contesto riutilizzabile tra le sessioni.
</p>

<p align="center">
  <a href="https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss"><b>Inizia gratis, senza carta &rarr;</b></a> &nbsp;&middot;&nbsp; <b>Graphify Cloud</b> mantiene quel grafo sempre attivo lungo tutto il tuo SDLC.
</p>

Digita `/graphify` nel tuo assistente di programmazione con IA e mappa l'intero progetto (codice, documenti, PDF, immagini, video) in un **grafo della conoscenza** che puoi **interrogare invece di fare grep** tra i file.

- **Mappatura del codice gratuita, interamente locale.** Il codice viene analizzato con l'AST di tree-sitter: deterministico, senza LLM, nulla lascia la tua macchina. (Documenti, PDF, immagini e video usano il modello del tuo assistente, o una chiave API configurata, per una passata semantica.)
- **Ogni arco è spiegato.** Ogni connessione è etichettata come `EXTRACTED` (esplicita nella fonte) o `INFERRED` (risolta da graphify), così puoi distinguere ciò che è stato letto direttamente da ciò che è stato inferito.
- **Non è un indice vettoriale.** Niente embedding, niente archivio di vettori: un vero grafo che percorri. Fai una domanda, traccia il percorso tra due cose o spiega un concetto.

> [!NOTE]
> **Lo vuoi sempre attivo?** [Graphify Cloud](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) mantiene il grafo vivo lungo tutto il tuo SDLC: supporto per monorepo e multi-repository, verifica formale e revisione del codice con una visione d'insieme del tuo SDLC, più connettori per Sentry, Jira e altro, così che incidenti e ticket si trovino nello stesso grafo del tuo codice. **[Inizia gratis, senza carta](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)**.

<p align="center">
  <img src="https://raw.githubusercontent.com/Graphify-Labs/graphify/v8/docs/graph-hero.png" alt="graphify's interactive graph.html showing the FastAPI codebase as a force-directed knowledge graph with a legend of detected subsystems" width="900">
</p>
<p align="center">
  <em>La base di codice di FastAPI mappata da graphify. Ogni nodo è un concetto, i colori sono sottosistemi rilevati e il tutto è cliccabile in graph.html.</em>
</p>

**Per iniziare** (30 secondi). Richiede Python 3.11.5–3.14 e uv (o pipx):

```bash
uv tool install --python 3.14 graphifyy      # install the CLI (or: pipx install graphifyy)
graphify install               # sets up Claude Code (the default)
```

Usi un assistente diverso? Nominalo esplicitamente:

```bash
graphify cursor install              # Cursor
graphify install --platform codex    # Codex (invoke with $graphify, not /graphify)
```

Vedi [scegli la tua piattaforma](#install) per tutti gli oltre 20 assistenti.

Poi, nel tuo assistente IA:

```
/graphify .
```

Ecco fatto. Ottieni **tre file**:

```
graphify-out/
├── graph.html       open in any browser: click nodes, filter, search
├── GRAPH_REPORT.md  the highlights: key concepts, surprising connections, suggested questions
└── graph.json       the full graph: query it anytime without re-reading your files
```

Il grafo persistito include `graph.schema_version` così che le integrazioni possano rilevare
modifiche di formato incompatibili, più `graph.graphify_version` che identifica la
versione di Graphify che lo ha prodotto.

**Un'unica installazione, qualsiasi assistente, qualsiasi OS.** Claude Code, Cursor, Codex, Gemini CLI, GitHub Copilot e oltre 20 altri, su macOS, Linux e Windows: [scegli la tua piattaforma](#install).

---

## See it in action

<p align="center">
  <img src="https://raw.githubusercontent.com/Graphify-Labs/graphify/v8/docs/demo-path.svg" alt="graphify path query: a terminal asks for the shortest path between FastAPI and ModelField, and the answer lights up hop by hop across the knowledge graph" width="900">
</p>

Una volta costruito il grafo, lo interroghi invece di leggere i file. Output reale, graphify eseguito sulla base di codice di FastAPI mostrata sopra:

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

Ogni arco porta un **tag di confidenza** (`EXTRACTED` = esplicito nella fonte, `INFERRED` = derivato dalla risoluzione), così puoi distinguere ciò che è stato letto direttamente da ciò che è stato inferito. `graphify query "<question>"` restituisce un sottografo mirato per una domanda in linguaggio naturale, e `graphify path A B` traccia come due cose qualsiasi sono collegate.

---

## What it does

Ciò che ottieni da subito:

| Capacità | Ciò che ottieni |
|---|---|
| **Componenti più connessi** | I concetti attraverso cui passa tutto — gli hub del grafo (detti anche *god nodes*) |
| **Sottosistemi** | Il grafo suddiviso in gruppi coesi (Leiden *comunità*), ciascuno con un'etichetta senza LLM |
| **Collegamenti tra file** | `calls` / `imports` / `inherits` / `mixes_in` risolti attraverso ~40 linguaggi tramite l'AST di tree-sitter |
| **Query, path, explain** | Fai una domanda, traccia il percorso tra due cose o spiega un concetto, il tutto su `graph.json` |
| **Motivazioni + rif. doc** | I commenti `# NOTE:` / `# WHY:` e le citazioni ADR/RFC diventano nodi di prima classe collegati al codice |
| **Oltre il codice** | Documenti, PDF, immagini e video/audio vengono mappati tutti nello stesso grafo |
| **Local-first** | Il codice viene analizzato localmente con tree-sitter (nessun LLM, nulla lascia la tua macchina); solo la passata semantica su documenti/media chiama un backend, e solo se ne configuri uno |

> [!TIP]
> Lo esegui su molti repository o su un monorepo? [Graphify Cloud](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) lo fa di continuo e riduce la spesa in token degli agenti dell'80%, con collegamenti multi-repository, revisione del codice su scala SDLC, verifica formale e connettori Sentry/Jira. [Inizia gratis, senza carta &rarr;](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)

---

## Quando ricorrere a Graphify

Ricorri al grafo quando devi capire una codebase, non solo leggerla da cima a fondo:

| Situazione | Cosa chiedere a Graphify |
|---|---|
| Entrare in un progetto sconosciuto | «Spiega come sono collegati i componenti principali.» |
| Modificare un componente condiviso | «Traccia i suoi chiamanti e le sue dipendenze.» |
| Indagare su un bug | «Mostra il percorso tra questo endpoint e l'archiviazione.» |
| Tornare su un lavoro precedente | «Trova le decisioni di progettazione e le note pertinenti.» |

---

## Benchmarks: 0.497 recall@10, 0 LLM credits

| Benchmark | Metrica | graphify | Campo |
|---|---|---|---|
| LOCOMO (n=300) | recall@10 | **0.497** | mem0 0.048, supermemory 0.149 |
| LOCOMO (n=300) | QA accuracy | 45.3% | supermemory 49.7%, mem0 27.3% |
| LongMemEval-S (n=50) | QA accuracy | **76%** | alla pari con dense RAG |
| ERPNext cross-tool (n=6) | key-fact coverage | **82.0%** | grep/read baseline 70.8% |
| Graph build | LLM credits | **0** | per token per la maggior parte dei sistemi |

Ogni sistema è stato eseguito sullo stesso harness con lo stesso modello e gli stessi budget, valutato da un giudice validato alla cieca contro un secondo giudice (90,6% di accordo, kappa di Cohen 0,81). Le tabelle complete per sistema, il risultato di code-intelligence e i comandi di riproduzione: **[BENCHMARKS.md](../../BENCHMARKS.md)**.

---

## Documentation

Guide complete e riferimento disponibili su **[docs.graphify.com](https://docs.graphify.com)**:

- **[Quickstart](https://docs.graphify.com/quickstart)**: costruisci il tuo primo grafo
- **[CLI reference](https://docs.graphify.com/reference/overview)**: ogni comando e flag
- **[Ask better graph questions](https://docs.graphify.com/guides/querying)**: schemi di interrogazione
- **[Configuration](https://docs.graphify.com/reference/configuration)**: variabili d'ambiente e regolazioni
- **[Supported inputs](https://docs.graphify.com/concepts/supported-inputs)**: linguaggi e tipi di file
- **[Team workflows](https://docs.graphify.com/guides/team-workflows)** e **[PR review](https://docs.graphify.com/guides/pull-requests)**
- **[Troubleshooting](https://docs.graphify.com/troubleshooting)** e **[How it works](https://docs.graphify.com/concepts/architecture)**

---

## Prerequisites

| Requisito | Minimo | Verifica | Installa |
|---|---|---|---|
| Python | 3.11.5–3.14 | `python --version` | [python.org](https://www.python.org/downloads/) |
| uv *(consigliato)* | qualsiasi | `uv --version` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| pipx *(alternativa)* | qualsiasi | `pipx --version` | `pip install pipx` |

**Installazione rapida su macOS (Homebrew):**
```bash
brew install python@3.12 uv
```

**Installazione rapida su Windows:**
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
> **Pacchetto ufficiale:** il pacchetto PyPI è `graphifyy` (doppia y). Altri pacchetti `graphify*` su PyPI non sono affiliati. Il comando CLI resta `graphify`.

Il repository sorgente ufficiale è [Graphify-Labs/graphify](https://github.com/Graphify-Labs/graphify).

Il quickstart a due comandi è in cima a questo README. Questa sezione copre i metodi di installazione, le installazioni con ambito di progetto e ogni piattaforma supportata.

**Metodi di installazione** (scegline uno):

```bash
uv tool install --python 3.14 graphifyy   # recommended, isolated env (if 'graphify' isn't found after, run: uv tool update-shell)
pipx install graphifyy      # alternative
pip install graphifyy       # may need PATH setup, see Troubleshooting below
```

Poi esegui `graphify install` una volta. Rileva quale assistente usi e registra la skill, così non c'è alcuna configurazione per singolo assistente. Apri il tuo assistente IA e digita `/graphify .`

Per installare la skill dell'assistente nel repository corrente anziché nel tuo
profilo utente, aggiungi `--project`:

```bash
graphify install --project
graphify install --project --platform codex
```

Le installazioni con ambito di progetto scrivono sotto la directory corrente, ad esempio
`.claude/skills/graphify/SKILL.md` o `.agents/skills/graphify/SKILL.md` (più un
sidecar `references/` che la skill carica su richiesta), e
stampano un suggerimento `git add` per i file che possono essere committati.
I comandi per piattaforma che supportano le installazioni con ambito di progetto accettano lo stesso flag,
ad esempio `graphify claude install --project` o `graphify codex install --project`.

> [!TIP]
> Ti imbatti in `command not found`, un problema `pip` su Mac/Windows, il quoting di PowerShell, l'uso di `uvx`, stranezze del PATH nei git-hook o la modalità strict? Vedi **[Installation](https://docs.graphify.com/installation)** e **[Troubleshooting](https://docs.graphify.com/troubleshooting)**.

<details>
<summary><b>Pick your platform</b> (20+ assistants, click to expand)</summary>

| Piattaforma | Comando di installazione |
|----------|----------------|
| Claude Code (Linux/Mac) | `graphify install` |
| Claude Code (Windows) | `graphify install` (rilevato automaticamente) o `graphify install --platform windows` |
| CodeBuddy | `graphify install --platform codebuddy` |
| Codex | `graphify install --platform codex` (invocalo con `$graphify`) |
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
| Agent Skills (multi-framework) | `graphify install --platform agents` (alias `--platform skills`) |
| Kiro IDE/CLI | `graphify kiro install` |
| Pi coding agent | `graphify install --platform pi`, più `graphify pi guard install` per il guard nativo |
| Cursor | `graphify cursor install` |
| Devin CLI | `graphify devin install` |
| Google Antigravity | `graphify antigravity install` |

Gli utenti di Codex hanno anche bisogno di `multi_agent = true` sotto `[features]` in `~/.codex/config.toml` per l'estrazione parallela. CodeBuddy usa lo stesso meccanismo di strumento Agent e hook PreToolUse di Claude Code. Factory Droid usa lo strumento `Task` per il dispatch parallelo dei subagenti. OpenClaw e Aider usano l'estrazione sequenziale (il supporto agli agenti paralleli è ancora agli inizi su quelle piattaforme). Trae usa lo strumento Agent per il dispatch parallelo dei subagenti e **non** supporta gli hook `PreToolUse`, quindi AGENTS.md è il meccanismo sempre attivo.

`--platform agents` (alias `--platform skills`) punta alle posizioni generiche multi-framework di [Agent-Skills](https://github.com/anthropics/skills): il `~/.agents/skills/` globale dell'utente previsto dalla specifica (letto da `npx skills` e dai framework conformi alla specifica) per un'installazione globale, e `./.agents/skills/` per un'installazione di progetto (`--project`). Il semplice `graphify install` resta mono-piattaforma (Claude Code) per scelta progettuale: usa la piattaforma denominata `agents` quando vuoi che la skill sia individuabile da qualsiasi framework che legge `.agents/skills`.

Pi non ha un hook `PreToolUse`, quindi `graphify pi guard install` registra un'estensione Pi nativa (tramite il comando `pi install <package directory>` di Pi) che esegue il `graphify hook-guard` installato prima delle chiamate `read`, `grep`, `find` e di tipo ricerca `bash` di Pi. Le decisioni su grafo fresco/obsoleto e il rifiuto una-tantum-per-sessione delle letture indicizzate con `GRAPHIFY_HOOK_STRICT=1` provengono dalla stessa policy, così Pi corrisponde al comportamento degli hook di Claude Code; la guida arriva come messaggio di indirizzamento `<system-reminder source="graphify">`. Richiede Pi 0.58.4 o più recente: le versioni precedenti lasciano che un messaggio di indirizzamento salti il resto di un batch di chiamate a strumenti in parallelo. Il pacchetto è incluso nell'installazione di Graphify, quindi installa Graphify in modo persistente (`uv tool install --python 3.14 graphifyy` o `pipx install graphifyy`, non `uvx`), riavvia Pi dopo l'installazione o l'aggiornamento, e rimuovilo con `graphify pi guard uninstall`. Vengono ispezionati solo i target di file locali; l'hook ha bisogno di `graphify` su una voce `PATH` assoluta esterna al progetto, è limitato a una chiamata di due secondi, 256 KiB in ingresso/64 KiB in uscita, e fallisce in modo aperto. Lo stesso pacchetto si carica anche in [Oh My Pi](https://github.com/can1357/oh-my-pi): `omp plugin install "$(graphify pi guard path)"`. Il percorso registrato contiene la versione di Python e il venv, quindi riesegui `graphify pi guard install` dopo aver cambiato l'uno o l'altro, e rimuovi la vecchia voce con `pi remove <old path>`.

> Codex usa `$graphify` invece di `/graphify`.

</details>

<details>
<summary><b>Optional extras</b> (install only what you need)</summary>

| Extra | Cosa aggiunge | Installa |
|---|---|---|
| `pdf` | Estrazione da PDF | `uv tool install --python 3.14 "graphifyy[pdf]"` |
| `office` | Supporto per `.docx` e `.xlsx` | `uv tool install --python 3.14 "graphifyy[office]"` |
| `google` | Rendering di Google Sheets | `uv tool install --python 3.14 "graphifyy[google]"` |
| `video` | Trascrizione video/audio (faster-whisper + yt-dlp) | `uv tool install --python 3.14 "graphifyy[video]"` |
| `mcp` | Server MCP stdio | `uv tool install --python 3.14 "graphifyy[mcp]"` |
| `neo4j` | Supporto al push su Neo4j | `uv tool install --python 3.14 "graphifyy[neo4j]"` |
| `falkordb` | Supporto al push su FalkorDB | `uv tool install --python 3.14 "graphifyy[falkordb]"` |
| `svg` | Esportazione del grafo in SVG | `uv tool install --python 3.14 "graphifyy[svg]"` |
| `leiden` | Rilevamento di comunità Leiden (graspologic su Python < 3.13; backend nativo su 3.13+) | `uv tool install --python 3.14 "graphifyy[leiden]"` |
| `ollama` | Inferenza locale con Ollama | `uv tool install --python 3.14 "graphifyy[ollama]"` |
| `openai` | API OpenAI / compatibili con OpenAI | `uv tool install --python 3.14 "graphifyy[openai]"` |
| `gemini` | API Google Gemini | `uv tool install --python 3.14 "graphifyy[gemini]"` |
| `anthropic` | API Anthropic Claude (`--backend claude`, usa `ANTHROPIC_API_KEY`) | `uv tool install --python 3.14 "graphifyy[anthropic]"` |
| `bedrock` | AWS Bedrock (usa IAM, nessuna chiave API) | `uv tool install --python 3.14 "graphifyy[bedrock]"` |
| `azure` | Azure OpenAI Service (`--backend azure`, usa `AZURE_OPENAI_API_KEY` + `AZURE_OPENAI_ENDPOINT`) | `uv tool install --python 3.14 "graphifyy[openai]"` |
| `sql` | Estrazione di schemi SQL | `uv tool install --python 3.14 "graphifyy[sql]"` |
| `postgres` | Introspezione live di PostgreSQL (`--postgres DSN`) | `uv tool install --python 3.14 "graphifyy[postgres]"` |
| `dm` | Estrazione AST di BYOND DreamMaker `.dm`/`.dme` (può richiedere un compilatore C + `python3-dev` se nessun wheel corrisponde alla tua piattaforma) | `uv tool install --python 3.14 "graphifyy[dm]"` |
| `terraform` | Estrazione AST di Terraform / HCL `.tf`/`.tfvars`/`.hcl` | `uv tool install --python 3.14 "graphifyy[terraform]"` |
| `pascal` | Estrazione AST di Pascal / Delphi `.pas`/`.dpr`/`.dpk`/`.inc` (archi `calls`/`inherits` più accurati; ripiega su un estrattore regex quando assente) | `uv tool install --python 3.14 "graphifyy[pascal]"` |
| `ocaml` | Estrazione AST di OCaml `.ml`/`.mli` | `uv tool install --python 3.14 "graphifyy[ocaml]"` |
| `commonlisp` | Estrazione AST di Common Lisp `.lisp`/`.cl`/`.lsp`/`.asd` | `uv tool install --python 3.14 "graphifyy[commonlisp]"` |
| `robot` | Estrazione di Robot Framework `.robot`/`.resource` (suite, casi di test, keyword, archi di chiamata a keyword e di importazione di risorse/librerie) | `uv tool install --python 3.14 "graphifyy[robot]"` |
| `chinese` | Segmentazione delle query in cinese (jieba) | `uv tool install --python 3.14 "graphifyy[chinese]"` |
| `all` | Tutto quanto sopra | `uv tool install --python 3.14 "graphifyy[all]"` |

</details>

---

## Make your assistant always use the graph

Esegui questo una volta nel tuo progetto dopo aver costruito un grafo:

Esegui `graphify <platform> install` una volta nel tuo progetto, ad esempio `graphify claude install` o `graphify codex install` (oppure `graphify install --platform <name>`).

Questo scrive un piccolo file di configurazione che indica al tuo assistente di consultare il grafo della conoscenza per le domande sulla base di codice, preferendo query mirate come `graphify query "<question>"` alla lettura dell'intero report o al grep di file grezzi.

- **Piattaforme con hook** (Claude Code, Gemini CLI): un hook si attiva automaticamente prima delle chiamate a strumenti di tipo ricerca (e, su Claude Code, prima di leggere i file sorgente uno per uno tramite gli strumenti Read/Glob) e indirizza il tuo assistente verso il percorso del grafo.
- **Piattaforme con file di istruzioni** (Codex, OpenCode, Cursor, ecc.): file di istruzioni persistenti (`AGENTS.md`, `.cursor/rules/`, ecc.) forniscono la stessa guida query-first.

`GRAPH_REPORT.md` resta disponibile per una revisione ampia dell'architettura.

Quali file esattamente scrive ciascuna piattaforma (il `CODEBUDDY.md` + hook `PreToolUse` di CodeBuddy, l'`AGENTS.md` di Codex, il plugin nativo `.kilo` di Kilo, la regola `alwaysApply` di Cursor e così via) è trattato in **[Always-on setup](https://docs.graphify.com/open-source/vibe-coding)**.

Per rimuovere graphify da tutte le piattaforme in una volta: `graphify uninstall` (aggiungi `--purge` per eliminare anche `graphify-out/`). Oppure usa il comando per piattaforma (ad es. `graphify claude uninstall`).

### CLI skills or MCP instructions?

Le istruzioni installate da `graphify install` e quelle fornite con una connessione MCP di Graphify descrivono modi diversi di interrogare un grafo:

| Configurazione | Guida da usare | Accesso alle query |
|---|---|---|
| CLI locale e skill dell'assistente installata | Le istruzioni della piattaforma scritte da `graphify install` | Esegui `graphify query`, `graphify path` e `graphify explain` sul grafo locale (`graphify-out/` per impostazione predefinita). |
| Server MCP di Graphify connesso | Le istruzioni della connessione e gli strumenti elencati da quel server | Chiama gli strumenti MCP elencati sul grafo servito da quella connessione. I nomi e le descrizioni degli strumenti provengono dal server. |

Entrambi incoraggiano query mirate sul grafo prima di ricerche ampie nella fonte. Scegli le istruzioni che corrispondono agli strumenti a cui il tuo assistente può effettivamente accedere; nessuno dei due blocchi stabilisce una regola di precedenza universale per i file di istruzioni del tuo assistente. Se usi entrambe le integrazioni, individua quale grafo interroga ciascuna e scegli un percorso di query primario invece di copiare due blocchi di istruzioni incondizionati in `AGENTS.md`.

`graphify install` installa l'integrazione locale dell'assistente; non stabilisce una connessione MCP. Un client MCP non ha bisogno di eseguire query CLI locali per usare il suo server connesso. Un server ospitato localmente ha comunque bisogno della propria installazione di Graphify e del proprio grafo, mentre una connessione ospitata può servire un grafo che non è presente nella directory di lavoro del client. Se gli strumenti attesi mancano, controlla la relativa installazione CLI o connessione MCP invece di trattare le istruzioni dell'altra configurazione come intercambiabili.

---

## Connetti il tuo assistente tramite MCP

Punta un qualsiasi assistente compatibile con MCP a un grafo Graphify e interrogherà il grafo direttamente invece di fare grep dei file. Connettiti al grafo ospitato (Graphify Cloud, piano gratuito, senza carta):

```bash
# Claude Code
claude mcp add --transport http graphify https://api.graphify.com/mcp

# Codex
codex mcp add graphify --url https://api.graphify.com/mcp

# Gemini CLI
gemini extensions install https://github.com/Graphify-Labs/Graphify-gemini-extension
```

[![Install in Gemini CLI](https://img.shields.io/badge/Gemini%20CLI-Install%20extension-4285F4?logo=googlegemini&logoColor=white)](https://github.com/Graphify-Labs/Graphify-gemini-extension)

Preferisci restare in locale? Installa il server stdio con `uv tool install --python 3.14 "graphifyy[mcp]"` ed esegui `graphify-mcp` sul tuo `graph.json` — nessun account necessario.

Una volta connesso, il tuo assistente ottiene questi strumenti:

| Strumento | Cosa fa |
|---|---|
| `query_graph` | Poni una domanda in linguaggio naturale e ricevi il sottografo pertinente |
| `shortest_path` | Traccia come due nodi si collegano |
| `get_node` / `get_neighbors` | Cerca un nodo e ciò con cui è in contatto |
| `get_community` / `god_nodes` | Comunità rilevate e gli hub più connessi |
| `get_section` | Leggi una regione etichettata del grafo |
| `graph_stats` | Dimensione, linguaggi e ripartizione degli archi del grafo |

Il server espone anche strumenti per le PR (`list_prs`, `get_pr_impact`, `triage_prs`) così il tuo assistente può revisionare le pull request con il contesto del grafo.

---

## What's in the report

`GRAPH_REPORT.md` riassume i componenti più connessi, i sottosistemi e i percorsi chiave per una revisione ampia dell'architettura. Come viene costruito il grafo e cosa contiene: **[How graphify works](https://docs.graphify.com/concepts/architecture)**.

---

## What files it handles: ~40 languages

graphify analizza ~40 linguaggi di programmazione localmente con l'AST di tree-sitter, e mappa documenti, PDF, immagini e audio/video tramite una passata semantica opzionale. Elenco completo: **[Supported inputs](https://docs.graphify.com/concepts/supported-inputs)**.

---

## Common commands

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

Vedi il [riferimento completo dei comandi](#full-command-reference) più sotto.

---

## Ignoring files

graphify rispetta `.gitignore` e supporta i pattern `--exclude` e un file di progetto `.graphifyignore`. Dettagli: **[Configuration](https://docs.graphify.com/reference/configuration)**.


## Project configuration

Crea un `.graphifyrc` nella radice della scansione per le impostazioni che appartengono al progetto anziché a una singola esecuzione. Un `key=value` per riga; le righe che iniziano con `#` sono commenti.

**Estensioni ambigue.** Alcune estensioni indicano linguaggi diversi in progetti diversi: `.inc` è PHP su pfSense, Pascal in un albero Delphi, SQL o assembly altrove; `.h` è C o C++; `.m` è Objective-C o MATLAB. graphify deve scegliere un unico default globale, e quando sceglie male il file non fallisce: viene analizzato come il linguaggio sbagliato e produce una manciata di nodi incidentali, così il grafo sembra popolato mentre i simboli reali mancano. Dichiara cosa significa l'estensione nel tuo repo:

```
# .graphifyrc
# A language name:
language.inc=php
# Or an extension graphify already knows:
language.tpl=.ts
# Baked into the git hooks (see Team setup):
viz_node_limit=0
```

La dichiarazione fluisce attraverso la classificazione, la selezione dell'estrattore, la grammatica e la risoluzione, le importazioni, `graphify watch` e la cache AST (un file rianalizzato con un linguaggio diverso non riutilizza mai la vecchia voce), e lo stesso `.graphifyrc` viene letto da `extract`, `update`, dagli hook, dal server MCP e dalla skill `/graphify`. Un errore di battitura viene segnalato una volta su stderr e la scansione continua con i default. Come le dichiarazioni interagiscono con il caching, le ricostruzioni incrementali e la risoluzione delle importazioni: **[Configuration](https://docs.graphify.com/reference/configuration)**.

---

## Team setup

Esegui il commit o condividi il grafo in modo che tutto il tuo team interroghi lo stesso contesto, e revisiona le pull request con il contesto del grafo. Vedi **[Share context with your team](https://docs.graphify.com/guides/team-workflows)** e **[Review pull requests](https://docs.graphify.com/guides/pull-requests)**.

---

## Using the graph directly

Oltre al tuo assistente IA, interroga `graph.json` direttamente dalla CLI con `graphify query`, `graphify path` e `graphify explain`. Un nome che corrisponde a più nodi viene rifiutato con l'elenco dei candidati anziché indovinato. Gli script possono leggere l'esito dal codice di uscita: `0` una risposta, `3` un nome ambiguo, `4` nessun nodo corrispondente. Vedi **[Ask better graph questions](https://docs.graphify.com/guides/querying)** e il **[query reference](https://docs.graphify.com/reference/query)**.

---

## Environment variables

Backend, chiavi API, comportamento degli hook e regolazioni sono controllati da variabili d'ambiente. Tabella completa: **[Configuration](https://docs.graphify.com/reference/configuration)**.

---

## Privacy

- **File di codice**: elaborati localmente tramite tree-sitter. Nulla lascia la tua macchina. Un corpus di solo codice non richiede alcuna chiave API: `graphify extract` gira interamente offline. Su un repo misto, aggiungi `--code-only` per indicizzare solo il codice e saltare i documenti/PDF/immagini che altrimenti richiederebbero un LLM.
- **Video / audio**: trascritti localmente con faster-whisper. Nulla lascia la tua macchina.
- **Documenti, PDF, immagini**: inviati al tuo assistente IA per l'estrazione semantica (tramite la skill `/graphify`, usando qualunque modello esegua la tua sessione IDE). In modalità headless, `graphify extract` richiede `GEMINI_API_KEY` / `GOOGLE_API_KEY` (Gemini), `MOONSHOT_API_KEY` (Kimi), `ANTHROPIC_API_KEY` (Claude), `OPENAI_API_KEY` (OpenAI), `DEEPSEEK_API_KEY` (DeepSeek), un'istanza Ollama in esecuzione (`OLLAMA_BASE_URL`), credenziali AWS tramite la catena di provider standard (Bedrock: nessuna chiave API necessaria, usa IAM), o il binario CLI `claude` (Claude Code: nessuna chiave API necessaria, usa il tuo abbonamento Claude). Il flag `--dedup-llm` usa la stessa chiave.
- **Residenza dei dati**: `graphify extract` rileva automaticamente quale provider usare in base a quale chiave API è impostata (priorità: Gemini → Kimi → Claude → OpenAI → DeepSeek → Azure → Bedrock → Ollama). Per codice con requisiti di residenza dei dati, usa `--backend ollama` (interamente locale) o passa un flag `--backend` esplicito. Kimi (`MOONSHOT_API_KEY`) instrada ai server di Moonshot AI in Cina.
- **Nessuna telemetria**, nessun tracciamento dell'uso, nessuna analitica.
- **Logging delle query**: ogni chiamata `graphify query`, `graphify path`, `graphify explain` e MCP `query_graph` viene registrata in `~/.cache/graphify-queries.log` in formato JSON Lines (timestamp, domanda, corpus, nodi restituiti, durata). Le risposte complete del sottografo **non** vengono memorizzate per impostazione predefinita. Imposta `GRAPHIFY_QUERY_LOG_DISABLE=1` per disattivare, o `GRAPHIFY_QUERY_LOG=/dev/null` per silenziarlo senza disabilitare il percorso di codice.

---

## Troubleshooting

Problemi comuni di installazione ed estrazione e le relative soluzioni: **[Troubleshooting](https://docs.graphify.com/troubleshooting)**.

---

## Full command reference

Ogni comando e flag, con esempi: **[CLI reference](https://docs.graphify.com/reference/overview)**.

---

## Learn more

- [docs.graphify.com](https://docs.graphify.com): documentazione completa: guide, riferimento dei comandi e integrazioni
- [How it works](../how-it-works.md): la pipeline di estrazione, il rilevamento delle comunità, lo scoring di confidenza, i benchmark
- [ARCHITECTURE.md](../../ARCHITECTURE.md): suddivisione dei moduli, come aggiungere un linguaggio
- [Optional integrations](../docker-mcp-sqlite.md): Docker MCP Toolkit + SQLite
- [The Memory Layer](https://safishamsi.gumroad.com/l/qetvlo): il libro sulle idee dietro graphify, l'architettura dall'inizio alla fine

---

## Graphify Cloud

[**Graphify Cloud**](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) è lo strato sempre attivo costruito sopra graphify. Invece di un grafo che ricostruisci su richiesta per cartella, mantiene un unico grafo vivo lungo tutto il tuo ciclo di vita dello sviluppo software:

- **80% di token in meno**: una memoria sempre attiva significa che i tuoi agenti smettono di rileggere e rispiegare la base di codice a ogni sessione.
- **Monorepo e multi-repository**: un unico grafo connesso su ogni servizio e repository, non un grafo per cartella.
- **Verifica formale**: controlla gli invarianti di architettura e dipendenze rispetto al grafo vivo.
- **Revisione del codice con una visione d'insieme del tuo SDLC**: osserva come una modifica si propaga nell'intero sistema prima di fare il merge.
- **Connettori SDLC**: integra Sentry, Jira e altro, così che incidenti, ticket e codice vivano in un unico grafo.
- **Sempre attivo**: si aggiorna di continuo in background attraverso codice, documenti e riunioni.

**[Inizia gratis, senza carta &rarr;](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)**

---

## Contributing

I contributi sono benvenuti. Vedi **[CONTRIBUTING.md](../../CONTRIBUTING.md)** per la configurazione di sviluppo, i comandi di test e di parità con la CI, il flusso di lavoro git e cosa rende un contributo solido (gli esempi elaborati e le segnalazioni di bug di estrazione sono i più utili). Architettura e come aggiungere un linguaggio: [ARCHITECTURE.md](../../ARCHITECTURE.md).

Nuovo qui? Saluta su [Discord](https://discord.gg/graphify) o nelle [GitHub Discussions](https://github.com/Graphify-Labs/graphify/discussions).

---

## Contributors

<a href="https://github.com/Graphify-Labs/graphify/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=Graphify-Labs/graphify" alt="graphify contributors" />
</a>

Realizzato con [contrib.rocks](https://contrib.rocks).

---

## Translations

Il README è disponibile in 32 lingue. Usa il selettore di lingua in cima a questo file per leggerlo nella tua, oppure sfoglia [`docs/translations/`](./). Per migliorare una traduzione o aggiungerne una nuova, apri una pull request sul file corrispondente.

---

## Building on graphify

Stai costruendo qualcosa nell'ecosistema di graphify? È incoraggiato. Se il tuo progetto usa «graphify» nel nome (ad esempio `graphify-dashboard` o `graphify-action`), aggiungi una breve nota al tuo README che chiarisca che è costruito dalla comunità e non è affiliato né approvato da Graphify Labs. «graphify» e il logo di graphify sono marchi di Graphify Labs; ti preghiamo di non usarli in un modo che lasci intendere uno status ufficiale.

---

## Community and links

<p align="center">
  <a href="https://graphify.com"><img src="https://img.shields.io/badge/Website-graphify.com-4c1?style=flat&logo=googlechrome&logoColor=white" alt="Website"/></a>
  <a href="https://discord.gg/graphify"><img src="https://img.shields.io/badge/Discord-Join-5865F2?style=flat&logo=discord&logoColor=white" alt="Discord"/></a>
  <a href="https://x.com/graphify"><img src="https://img.shields.io/badge/X-graphify-000000?logo=x&logoColor=white" alt="X"/></a>
  <a href="https://www.youtube.com/@graphifylabs"><img src="https://img.shields.io/badge/YouTube-Graphify%20Labs-FF0000?style=flat&logo=youtube&logoColor=white" alt="YouTube"/></a>
  <a href="https://github.com/sponsors/safishamsi"><img src="https://img.shields.io/badge/sponsor-safishamsi-ea4aaa?logo=github-sponsors" alt="Sponsor"/></a>
  <a href="https://safishamsi.gumroad.com/l/qetvlo"><img src="https://img.shields.io/badge/Book-The%20Memory%20Layer-2ea44f?style=flat&logo=gitbook&logoColor=white" alt="The Memory Layer"/></a>
</p>
