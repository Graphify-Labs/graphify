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
  <b>Konteks codebase bersama untuk agen dan manusia.</b>
  <br/>
  Ubah codebase Anda menjadi knowledge graph yang dapat di-query. Telusuri dependency, pahami bagaimana komponen terhubung, dan beri agen pengkodean Anda konteks yang dapat digunakan kembali lintas sesi.
</p>

<p align="center">
  <a href="https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss"><b>Mulai gratis, tanpa kartu &rarr;</b></a> &nbsp;&middot;&nbsp; <b>Graphify Cloud</b> menjaga graf itu selalu aktif di sepanjang seluruh SDLC Anda.
</p>

Ketik `/graphify` di asisten pengkodean AI Anda dan ia akan memetakan seluruh proyek Anda (kode, dokumen, PDF, gambar, video) menjadi sebuah **knowledge graph** yang dapat Anda **query alih-alih grep** melalui berkas.

- **Pemetaan kode gratis, sepenuhnya lokal.** Kode diurai dengan tree-sitter AST: deterministik, tanpa LLM, tidak ada yang keluar dari mesin Anda. (Dokumen, PDF, gambar, dan video menggunakan model asisten Anda, atau API key yang dikonfigurasi, untuk tahap semantik.)
- **Setiap edge dijelaskan.** Setiap koneksi ditandai `EXTRACTED` (eksplisit di sumber) atau `INFERRED` (diselesaikan oleh graphify), sehingga Anda bisa membedakan mana yang dibaca langsung dari mana yang disimpulkan.
- **Bukan vector index.** Tanpa embeddings, tanpa vector store: sebuah graf nyata yang Anda telusuri. Ajukan pertanyaan, telusuri jalur antara dua hal, atau jelaskan satu konsep.

> [!NOTE]
> **Ingin ini selalu aktif?** [Graphify Cloud](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) menjaga graf tetap hidup di sepanjang SDLC Anda: dukungan monorepo dan cross-repo, verifikasi formal, dan tinjauan kode dengan pandangan menyeluruh atas SDLC Anda, plus konektor untuk Sentry, Jira, dan lainnya sehingga insiden dan tiket berada di graf yang sama dengan kode Anda. **[Mulai gratis, tanpa kartu](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)**.

<p align="center">
  <img src="https://raw.githubusercontent.com/Graphify-Labs/graphify/v8/docs/graph-hero.png" alt="graphify's interactive graph.html showing the FastAPI codebase as a force-directed knowledge graph with a legend of detected subsystems" width="900">
</p>
<p align="center">
  <em>Codebase FastAPI yang dipetakan oleh graphify. Setiap node adalah sebuah konsep, warna adalah subsistem yang terdeteksi, dan semuanya dapat diklik di graph.html.</em>
</p>

**Mulai** (30 detik). Membutuhkan Python 3.11.5–3.14 dan uv (atau pipx):

```bash
uv tool install --python 3.14 graphifyy      # install the CLI (or: pipx install graphifyy)
graphify install               # sets up Claude Code (the default)
```

Menggunakan asisten yang berbeda? Sebutkan secara eksplisit:

```bash
graphify cursor install              # Cursor
graphify install --platform codex    # Codex (invoke with $graphify, not /graphify)
```

Lihat [pilih platform Anda](#install) untuk semua 20+ asisten.

Kemudian, di asisten AI Anda:

```
/graphify .
```

Begitu saja. Anda mendapatkan **tiga berkas**:

```
graphify-out/
├── graph.html       open in any browser: click nodes, filter, search
├── GRAPH_REPORT.md  the highlights: key concepts, surprising connections, suggested questions
└── graph.json       the full graph: query it anytime without re-reading your files
```

Graf yang disimpan menyertakan `graph.schema_version` sehingga integrasi dapat mendeteksi
perubahan format yang tidak kompatibel, plus `graph.graphify_version` yang mengidentifikasi
rilis Graphify yang menghasilkannya.

**Satu instalasi, asisten apa pun, OS apa pun.** Claude Code, Cursor, Codex, Gemini CLI, GitHub Copilot, dan 20+ lainnya, di macOS, Linux, dan Windows: [pilih platform Anda](#install).

---

## Lihat cara kerjanya

<p align="center">
  <img src="https://raw.githubusercontent.com/Graphify-Labs/graphify/v8/docs/demo-path.svg" alt="graphify path query: a terminal asks for the shortest path between FastAPI and ModelField, and the answer lights up hop by hop across the knowledge graph" width="900">
</p>

Setelah graf dibangun, Anda meng-query-nya alih-alih membaca berkas. Output nyata, graphify dijalankan pada codebase FastAPI yang ditampilkan di atas:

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

Setiap edge membawa **confidence tag** (`EXTRACTED` = eksplisit di sumber, `INFERRED` = diturunkan melalui resolusi), sehingga Anda bisa membedakan mana yang dibaca langsung dari mana yang disimpulkan. `graphify query "<question>"` mengembalikan subgraf yang dibatasi cakupannya untuk pertanyaan bahasa biasa, dan `graphify path A B` menelusuri bagaimana dua hal apa pun terhubung.

---

## Apa yang dilakukannya

Apa yang Anda dapatkan langsung dari awal:

| Kemampuan | Apa yang Anda dapatkan |
|---|---|
| **Komponen yang paling banyak terhubung** | Konsep yang dilalui oleh segalanya — hub dari graf (juga disebut *god nodes*) |
| **Subsistem** | Graf yang dibagi menjadi kelompok-kelompok yang kohesif (Leiden *komunitas*), masing-masing dengan label tanpa LLM |
| **Cross-file links** | `calls` / `imports` / `inherits` / `mixes_in` diselesaikan lintas berkas di ~40 bahasa melalui tree-sitter AST |
| **Query, path, explain** | Ajukan pertanyaan, telusuri jalur antara dua hal, atau jelaskan satu konsep, semuanya terhadap `graph.json` |
| **Rationale + doc refs** | Komentar `# NOTE:` / `# WHY:` dan kutipan ADR/RFC menjadi node kelas satu yang tertaut ke kode |
| **Beyond code** | Dokumen, PDF, gambar, dan video/audio semuanya dipetakan ke graf yang sama |
| **Local-first** | Kode diurai secara lokal dengan tree-sitter (tanpa LLM, tidak ada yang keluar dari mesin Anda); hanya tahap semantik atas dokumen/media yang memanggil backend, dan hanya jika Anda mengonfigurasi satu |

> [!TIP]
> Menjalankan ini di banyak repo atau sebuah monorepo? [Graphify Cloud](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) melakukannya secara terus-menerus dan memangkas pengeluaran token agen hingga 80%, dengan tautan cross-repo, tinjauan kode seluruh SDLC, verifikasi formal, dan konektor Sentry/Jira. [Mulai gratis, tanpa kartu &rarr;](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)

---

## Kapan harus menggunakan Graphify

Gunakan graf ketika Anda perlu memahami sebuah codebase, bukan hanya membacanya:

| Situasi | Apa yang harus ditanyakan ke Graphify |
|---|---|
| Bergabung dengan proyek yang tidak dikenal | "Jelaskan bagaimana komponen utama terhubung." |
| Mengubah komponen bersama | "Telusuri callers dan dependencies-nya." |
| Menyelidiki sebuah bug | "Tunjukkan jalur antara endpoint ini dan storage." |
| Meninjau kembali pekerjaan sebelumnya | "Temukan design decisions dan catatan yang relevan." |

---

## Benchmarks: 0.497 recall@10, 0 LLM credits

| Benchmark | Metric | graphify | Field |
|---|---|---|---|
| LOCOMO (n=300) | recall@10 | **0.497** | mem0 0.048, supermemory 0.149 |
| LOCOMO (n=300) | QA accuracy | 45.3% | supermemory 49.7%, mem0 27.3% |
| LongMemEval-S (n=50) | QA accuracy | **76%** | tied with dense RAG |
| ERPNext cross-tool (n=6) | key-fact coverage | **82.0%** | grep/read baseline 70.8% |
| Graph build | LLM credits | **0** | per-token for most systems |

Setiap sistem dijalankan pada harness yang sama dengan model dan anggaran yang sama, dinilai oleh seorang juri yang divalidasi secara buta terhadap juri kedua (kesepakatan 90,6%, Cohen's kappa 0,81). Tabel lengkap per sistem, hasil code-intelligence, dan perintah reproduksi: **[BENCHMARKS.md](../../BENCHMARKS.md)**.

---

## Dokumentasi

Panduan lengkap dan referensi tersedia di **[docs.graphify.com](https://docs.graphify.com)**:

- **[Quickstart](https://docs.graphify.com/quickstart)**: bangun graf pertama Anda
- **[CLI reference](https://docs.graphify.com/reference/overview)**: setiap perintah dan flag
- **[Ask better graph questions](https://docs.graphify.com/guides/querying)**: pola query
- **[Configuration](https://docs.graphify.com/reference/configuration)**: variabel lingkungan dan penyetelan
- **[Supported inputs](https://docs.graphify.com/concepts/supported-inputs)**: bahasa dan jenis berkas
- **[Team workflows](https://docs.graphify.com/guides/team-workflows)** dan **[PR review](https://docs.graphify.com/guides/pull-requests)**
- **[Troubleshooting](https://docs.graphify.com/troubleshooting)** dan **[How it works](https://docs.graphify.com/concepts/architecture)**

---

## Prasyarat

| Persyaratan | Minimum | Periksa | Instal |
|---|---|---|---|
| Python | 3.11.5–3.14 | `python --version` | [python.org](https://www.python.org/downloads/) |
| uv *(disarankan)* | apa saja | `uv --version` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| pipx *(alternatif)* | apa saja | `pipx --version` | `pip install pipx` |

**Instal cepat macOS (Homebrew):**
```bash
brew install python@3.12 uv
```

**Instal cepat Windows:**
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
> **Paket resmi:** Paket PyPI adalah `graphifyy` (dua-y). Paket `graphify*` lain di PyPI tidak berafiliasi. Perintah CLI tetap `graphify`.

Repositori sumber resmi adalah [Graphify-Labs/graphify](https://github.com/Graphify-Labs/graphify).

Quickstart dua-perintah ada di bagian atas README ini. Bagian ini mencakup metode instalasi, instalasi dengan cakupan proyek, dan setiap platform yang didukung.

**Metode instalasi** (pilih salah satu):

```bash
uv tool install --python 3.14 graphifyy   # recommended, isolated env (if 'graphify' isn't found after, run: uv tool update-shell)
pipx install graphifyy      # alternative
pip install graphifyy       # may need PATH setup, see Troubleshooting below
```

Kemudian jalankan `graphify install` sekali. Ia mendeteksi asisten mana yang Anda jalankan dan mendaftarkan skill, jadi tidak ada penyiapan per asisten. Buka asisten AI Anda dan ketik `/graphify .`

Untuk menginstal skill asisten ke repositori saat ini alih-alih ke profil pengguna
Anda, tambahkan `--project`:

```bash
graphify install --project
graphify install --project --platform codex
```

Instalasi dengan cakupan proyek menulis di bawah direktori saat ini, misalnya
`.claude/skills/graphify/SKILL.md` atau `.agents/skills/graphify/SKILL.md` (plus sebuah
sidecar `references/` yang dimuat skill sesuai kebutuhan), dan
mencetak petunjuk `git add` untuk berkas yang dapat di-commit.
Perintah per platform yang mendukung instalasi dengan cakupan proyek menerima flag yang sama,
misalnya `graphify claude install --project` atau `graphify codex install --project`.

> [!TIP]
> Mengalami `command not found`, masalah `pip`-di-Mac/Windows, kutipan PowerShell, penggunaan `uvx`, keanehan PATH git-hook, atau strict mode? Lihat **[Installation](https://docs.graphify.com/installation)** dan **[Troubleshooting](https://docs.graphify.com/troubleshooting)**.

<details>
<summary><b>Pilih platform Anda</b> (20+ asisten, klik untuk memperluas)</summary>

| Platform | Install command |
|----------|----------------|
| Claude Code (Linux/Mac) | `graphify install` |
| Claude Code (Windows) | `graphify install` (auto-detected) or `graphify install --platform windows` |
| CodeBuddy | `graphify install --platform codebuddy` |
| Codex | `graphify install --platform codex` (panggil dengan `$graphify`) |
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
| Pi coding agent | `graphify install --platform pi`, plus `graphify pi guard install` for the native guard |
| Cursor | `graphify cursor install` |
| Devin CLI | `graphify devin install` |
| Google Antigravity | `graphify antigravity install` |

Pengguna Codex juga memerlukan `multi_agent = true` di bawah `[features]` dalam `~/.codex/config.toml` untuk ekstraksi paralel. CodeBuddy menggunakan mekanisme Agent tool dan PreToolUse hook yang sama seperti Claude Code. Factory Droid menggunakan tool `Task` untuk pengiriman subagent paralel. OpenClaw dan Aider menggunakan ekstraksi berurutan (dukungan agen paralel masih awal di platform tersebut). Trae menggunakan Agent tool untuk pengiriman subagent paralel dan **tidak** mendukung `PreToolUse` hooks, jadi AGENTS.md adalah mekanisme yang selalu aktif.

`--platform agents` (alias `--platform skills`) menargetkan lokasi [Agent-Skills](https://github.com/anthropics/skills) cross-framework generik: lokasi user-global `~/.agents/skills/` sesuai spesifikasi (dibaca oleh `npx skills` dan framework yang patuh spesifikasi) untuk instalasi global, dan `./.agents/skills/` untuk instalasi proyek (`--project`). Perintah `graphify install` polos tetap single-platform (Claude Code) secara desain: gunakan platform bernama `agents` ketika Anda ingin skill dapat ditemukan oleh framework apa pun yang membaca `.agents/skills`.

Pi tidak memiliki hook `PreToolUse`, jadi `graphify pi guard install` mendaftarkan ekstensi Pi native (melalui `pi install <package directory>` milik Pi sendiri) yang menjalankan `graphify hook-guard` yang terpasang sebelum pemanggilan `read`, `grep`, `find`, dan `bash` bergaya pencarian milik Pi. Keputusan graf fresh/stale dan penolakan pembacaan terindeks sekali-per-sesi `GRAPHIFY_HOOK_STRICT=1` berasal dari kebijakan yang sama, jadi Pi menyamai perilaku hook Claude Code; panduan tiba sebagai pesan steering `<system-reminder source="graphify">`. Ia membutuhkan Pi 0.58.4 atau yang lebih baru: versi sebelumnya membiarkan pesan steering melewati sisa batch pemanggilan tool paralel. Paket ini dikirim di dalam instalasi Graphify, jadi instal Graphify secara persisten (`uv tool install --python 3.14 graphifyy` atau `pipx install graphifyy`, bukan `uvx`), mulai ulang Pi setelah menginstal atau memutakhirkan, dan hapus dengan `graphify pi guard uninstall`. Hanya target berkas lokal yang diperiksa; hook membutuhkan `graphify` di entri `PATH` absolut di luar proyek, dibatasi pada pemanggilan dua detik, 256 KiB-masuk/64 KiB-keluar, dan fails open. Paket yang sama juga dimuat di [Oh My Pi](https://github.com/can1357/oh-my-pi): `omp plugin install "$(graphify pi guard path)"`. Path yang terdaftar berisi versi Python dan venv, jadi jalankan ulang `graphify pi guard install` setelah mengubah salah satunya, dan hapus entri lama dengan `pi remove <old path>`.

> Codex menggunakan `$graphify` alih-alih `/graphify`.

</details>

<details>
<summary><b>Ekstra opsional</b> (instal hanya yang Anda butuhkan)</summary>

| Extra | Apa yang ditambahkan | Install |
|---|---|---|
| `pdf` | Ekstraksi PDF | `uv tool install --python 3.14 "graphifyy[pdf]"` |
| `office` | Dukungan `.docx` dan `.xlsx` | `uv tool install --python 3.14 "graphifyy[office]"` |
| `google` | Rendering Google Sheets | `uv tool install --python 3.14 "graphifyy[google]"` |
| `video` | Transkripsi video/audio (faster-whisper + yt-dlp) | `uv tool install --python 3.14 "graphifyy[video]"` |
| `mcp` | Server MCP stdio | `uv tool install --python 3.14 "graphifyy[mcp]"` |
| `neo4j` | Dukungan push Neo4j | `uv tool install --python 3.14 "graphifyy[neo4j]"` |
| `falkordb` | Dukungan push FalkorDB | `uv tool install --python 3.14 "graphifyy[falkordb]"` |
| `svg` | Ekspor graf SVG | `uv tool install --python 3.14 "graphifyy[svg]"` |
| `leiden` | Deteksi komunitas Leiden (graspologic di Python < 3.13; backend native di 3.13+) | `uv tool install --python 3.14 "graphifyy[leiden]"` |
| `ollama` | Inferensi lokal Ollama | `uv tool install --python 3.14 "graphifyy[ollama]"` |
| `openai` | OpenAI / API yang kompatibel dengan OpenAI | `uv tool install --python 3.14 "graphifyy[openai]"` |
| `gemini` | Google Gemini API | `uv tool install --python 3.14 "graphifyy[gemini]"` |
| `anthropic` | Anthropic Claude API (`--backend claude`, menggunakan `ANTHROPIC_API_KEY`) | `uv tool install --python 3.14 "graphifyy[anthropic]"` |
| `bedrock` | AWS Bedrock (menggunakan IAM, tanpa API key) | `uv tool install --python 3.14 "graphifyy[bedrock]"` |
| `azure` | Azure OpenAI Service (`--backend azure`, menggunakan `AZURE_OPENAI_API_KEY` + `AZURE_OPENAI_ENDPOINT`) | `uv tool install --python 3.14 "graphifyy[openai]"` |
| `sql` | Ekstraksi schema SQL | `uv tool install --python 3.14 "graphifyy[sql]"` |
| `postgres` | Introspeksi PostgreSQL langsung (`--postgres DSN`) | `uv tool install --python 3.14 "graphifyy[postgres]"` |
| `dm` | Ekstraksi AST BYOND DreamMaker `.dm`/`.dme` (mungkin perlu compiler C + `python3-dev` jika tidak ada wheel yang cocok dengan platform Anda) | `uv tool install --python 3.14 "graphifyy[dm]"` |
| `terraform` | Ekstraksi AST Terraform / HCL `.tf`/`.tfvars`/`.hcl` | `uv tool install --python 3.14 "graphifyy[terraform]"` |
| `pascal` | Ekstraksi AST Pascal / Delphi `.pas`/`.dpr`/`.dpk`/`.inc` (edge `calls`/`inherits` lebih akurat; mundur ke ekstraktor regex bila tidak ada) | `uv tool install --python 3.14 "graphifyy[pascal]"` |
| `ocaml` | Ekstraksi AST OCaml `.ml`/`.mli` | `uv tool install --python 3.14 "graphifyy[ocaml]"` |
| `commonlisp` | Ekstraksi AST Common Lisp `.lisp`/`.cl`/`.lsp`/`.asd` | `uv tool install --python 3.14 "graphifyy[commonlisp]"` |
| `robot` | Ekstraksi Robot Framework `.robot`/`.resource` (suites, test cases, keywords, edge keyword-call dan resource/library import) | `uv tool install --python 3.14 "graphifyy[robot]"` |
| `chinese` | Segmentasi query bahasa Mandarin (jieba) | `uv tool install --python 3.14 "graphifyy[chinese]"` |
| `all` | Semua yang di atas | `uv tool install --python 3.14 "graphifyy[all]"` |

</details>

---

## Buat asisten Anda selalu menggunakan graf

Jalankan ini sekali di proyek Anda setelah membangun graf:

Jalankan `graphify <platform> install` sekali di proyek Anda, misalnya `graphify claude install` atau `graphify codex install` (atau `graphify install --platform <name>`).

Ini menulis berkas konfigurasi kecil yang memberi tahu asisten Anda untuk berkonsultasi dengan knowledge graph untuk pertanyaan tentang codebase, lebih memilih query yang dibatasi cakupannya seperti `graphify query "<question>"` daripada membaca seluruh laporan atau grep berkas mentah.

- **Platform hook** (Claude Code, Gemini CLI): sebuah hook otomatis aktif sebelum pemanggilan tool bergaya pencarian (dan, di Claude Code, sebelum membaca berkas sumber satu per satu melalui tool Read/Glob) dan mengarahkan asisten Anda ke jalur graf.
- **Platform berkas instruksi** (Codex, OpenCode, Cursor, dll.): berkas instruksi persisten (`AGENTS.md`, `.cursor/rules/`, dll.) memberikan panduan query-first yang sama.

`GRAPH_REPORT.md` tetap tersedia untuk tinjauan arsitektur secara luas.

Berkas apa yang persisnya ditulis setiap platform (`CODEBUDDY.md` + `PreToolUse` hooks milik CodeBuddy, `AGENTS.md` milik Codex, plugin `.kilo` native milik Kilo, aturan `alwaysApply` milik Cursor, dan seterusnya) dibahas di **[Always-on setup](https://docs.graphify.com/open-source/vibe-coding)**.

Untuk menghapus graphify dari semua platform sekaligus: `graphify uninstall` (tambahkan `--purge` untuk juga menghapus `graphify-out/`). Atau gunakan perintah per platform (mis. `graphify claude uninstall`).

### CLI skills atau instruksi MCP?

Instruksi yang dipasang oleh `graphify install` dan instruksi yang disuplai dengan koneksi Graphify MCP menjelaskan cara yang berbeda untuk meng-query sebuah graf:

| Penyiapan | Panduan yang digunakan | Akses query |
|---|---|---|
| CLI lokal dan skill asisten yang terpasang | Instruksi platform yang ditulis oleh `graphify install` | Jalankan `graphify query`, `graphify path`, dan `graphify explain` terhadap graf lokal (`graphify-out/` secara default). |
| Server MCP Graphify yang terhubung | Instruksi koneksi dan tool yang didaftarkan oleh server tersebut | Panggil tool MCP yang terdaftar terhadap graf yang dilayani oleh koneksi tersebut. Nama dan deskripsi tool berasal dari server. |

Keduanya mendorong query graf yang dibatasi cakupannya sebelum pencarian sumber yang luas. Pilih instruksi yang sesuai dengan tool yang benar-benar dapat diakses asisten Anda; tidak ada blok yang menetapkan aturan prioritas universal untuk berkas instruksi asisten Anda. Jika Anda menggunakan kedua integrasi, identifikasi graf mana yang di-query masing-masing dan pilih satu jalur query utama alih-alih menyalin dua blok instruksi tanpa syarat ke dalam `AGENTS.md`.

`graphify install` memasang integrasi asisten lokal; ia tidak membangun koneksi MCP. Klien MCP tidak perlu menjalankan query CLI lokal untuk menggunakan server yang terhubung dengannya. Server yang di-host secara lokal tetap memerlukan instalasi dan graf Graphify-nya sendiri, sementara koneksi yang di-host mungkin melayani graf yang tidak ada di direktori kerja klien. Jika tool yang diharapkan tidak ada, periksa instalasi CLI atau koneksi MCP yang relevan alih-alih memperlakukan instruksi penyiapan yang lain sebagai dapat dipertukarkan.

---

## Hubungkan agen Anda melalui MCP

Arahkan agen apa pun yang berkemampuan MCP ke sebuah graf Graphify dan ia akan meng-query graf secara langsung alih-alih mem-grep berkas. Hubungkan ke graf yang di-host (Graphify Cloud, paket gratis, tanpa kartu):

```bash
# Claude Code
claude mcp add --transport http graphify https://api.graphify.com/mcp

# Codex
codex mcp add graphify --url https://api.graphify.com/mcp

# Gemini CLI
gemini extensions install https://github.com/Graphify-Labs/Graphify-gemini-extension
```

[![Install in Gemini CLI](https://img.shields.io/badge/Gemini%20CLI-Install%20extension-4285F4?logo=googlegemini&logoColor=white)](https://github.com/Graphify-Labs/Graphify-gemini-extension)

Lebih suka tetap lokal? Instal server stdio dengan `uv tool install --python 3.14 "graphifyy[mcp]"` dan jalankan `graphify-mcp` terhadap `graph.json` Anda sendiri — tanpa perlu akun.

Setelah terhubung, agen Anda mendapatkan tool berikut:

| Tool | Apa yang dilakukannya |
|---|---|
| `query_graph` | Ajukan pertanyaan dalam bahasa biasa, dapatkan kembali subgraf yang relevan |
| `shortest_path` | Telusuri bagaimana dua node terhubung |
| `get_node` / `get_neighbors` | Cari sebuah node dan apa yang bersinggungan dengannya |
| `get_community` / `god_nodes` | Klaster yang terdeteksi dan hub yang paling banyak terhubung |
| `get_section` | Baca sebuah region graf yang berlabel |
| `graph_stats` | Ukuran, bahasa, dan rincian edge dari graf |

Server juga mengekspos tooling PR (`list_prs`, `get_pr_impact`, `triage_prs`) sehingga agen Anda dapat meninjau pull request dengan konteks graf.

---

## Apa yang ada di laporan

`GRAPH_REPORT.md` merangkum komponen yang paling banyak terhubung, subsistem, dan jalur utama untuk tinjauan arsitektur secara luas. Bagaimana graf dibangun dan apa isinya: **[How graphify works](https://docs.graphify.com/concepts/architecture)**.

---

## Berkas apa yang ditanganinya: ~40 bahasa

graphify mengurai ~40 bahasa pemrograman secara lokal dengan tree-sitter AST, dan memetakan dokumen, PDF, gambar, dan audio/video melalui tahap semantik opsional. Daftar lengkap: **[Supported inputs](https://docs.graphify.com/concepts/supported-inputs)**.

---

## Perintah umum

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

Lihat [referensi perintah lengkap](#referensi-perintah-lengkap) di bawah.

---

## Mengabaikan berkas

graphify menghormati `.gitignore` dan mendukung pola `--exclude` serta berkas `.graphifyignore` proyek. Detail: **[Configuration](https://docs.graphify.com/reference/configuration)**.


## Konfigurasi proyek

Buat sebuah `.graphifyrc` di root pemindaian untuk pengaturan yang menjadi milik proyek alih-alih satu kali jalan. Satu `key=value` per baris; baris yang diawali `#` adalah komentar.

**Ekstensi ambigu.** Beberapa ekstensi berarti bahasa yang berbeda di proyek yang berbeda: `.inc` adalah PHP di pfSense, Pascal di pohon Delphi, SQL atau assembly di tempat lain; `.h` adalah C atau C++; `.m` adalah Objective-C atau MATLAB. graphify harus memilih satu default global, dan ketika ia memilih yang salah berkas tidak gagal: ia diurai sebagai bahasa yang salah dan menghasilkan beberapa node insidental, sehingga graf tampak terisi padahal simbol yang sebenarnya hilang. Deklarasikan apa arti ekstensi itu di repo Anda:

```
# .graphifyrc
# A language name:
language.inc=php
# Or an extension graphify already knows:
language.tpl=.ts
# Baked into the git hooks (see Team setup):
viz_node_limit=0
```

Deklarasi ini mengalir melalui klasifikasi, pemilihan ekstraktor, grammar dan resolusi, imports, `graphify watch`, dan cache AST (berkas yang diurai ulang dengan bahasa yang berbeda tidak pernah menggunakan kembali entri lama), dan `.graphifyrc` yang sama dibaca oleh `extract`, `update`, hooks, server MCP, dan skill `/graphify`. Kesalahan ketik dilaporkan sekali di stderr dan pemindaian berlanjut dengan default. Bagaimana deklarasi berinteraksi dengan caching, pembangunan ulang inkremental, dan resolusi impor: **[Configuration](https://docs.graphify.com/reference/configuration)**.

---

## Penyiapan tim

Commit atau bagikan graf agar seluruh tim Anda meng-query konteks yang sama, dan tinjau pull request dengan konteks graf. Lihat **[Share context with your team](https://docs.graphify.com/guides/team-workflows)** dan **[Review pull requests](https://docs.graphify.com/guides/pull-requests)**.

---

## Menggunakan graf secara langsung

Di luar asisten AI Anda, query `graph.json` langsung dari CLI dengan `graphify query`, `graphify path`, dan `graphify explain`. Nama yang cocok dengan beberapa node akan ditolak dengan kandidatnya didaftarkan alih-alih ditebak. Skrip dapat membaca hasilnya dari exit code: `0` sebuah jawaban, `3` nama yang ambigu, `4` tidak ada node yang cocok. Lihat **[Ask better graph questions](https://docs.graphify.com/guides/querying)** dan **[query reference](https://docs.graphify.com/reference/query)**.

---

## Variabel lingkungan

Backend, API key, perilaku hook, dan penyetelan dikendalikan oleh variabel lingkungan. Tabel lengkap: **[Configuration](https://docs.graphify.com/reference/configuration)**.

---

## Privasi

- **Berkas kode**: diproses secara lokal melalui tree-sitter. Tidak ada yang keluar dari mesin Anda. Corpus yang hanya berisi kode tidak memerlukan API key: `graphify extract` berjalan sepenuhnya offline. Pada repo campuran, tambahkan `--code-only` untuk mengindeks hanya kode dan melewati dokumen/PDF/gambar yang jika tidak akan memerlukan LLM.
- **Video / audio**: ditranskripsikan secara lokal dengan faster-whisper. Tidak ada yang keluar dari mesin Anda.
- **Dokumen, PDF, gambar**: dikirim ke asisten AI Anda untuk ekstraksi semantik (melalui skill `/graphify`, menggunakan model apa pun yang dijalankan sesi IDE Anda). `graphify extract` headless memerlukan `GEMINI_API_KEY` / `GOOGLE_API_KEY` (Gemini), `MOONSHOT_API_KEY` (Kimi), `ANTHROPIC_API_KEY` (Claude), `OPENAI_API_KEY` (OpenAI), `DEEPSEEK_API_KEY` (DeepSeek), instance Ollama yang berjalan (`OLLAMA_BASE_URL`), kredensial AWS melalui provider chain standar (Bedrock - tidak perlu API key, menggunakan IAM), atau binary CLI `claude` (Claude Code - tidak perlu API key, menggunakan langganan Claude Anda). Flag `--dedup-llm` menggunakan key yang sama.
- **Data residency**: `graphify extract` otomatis mendeteksi provider mana yang digunakan berdasarkan API key mana yang disetel (prioritas: Gemini → Kimi → Claude → OpenAI → DeepSeek → Azure → Bedrock → Ollama). Untuk kode dengan persyaratan data-residency, gunakan `--backend ollama` (sepenuhnya lokal) atau berikan flag `--backend` eksplisit. Kimi (`MOONSHOT_API_KEY`) merutekan ke server Moonshot AI di Tiongkok.
- **Tanpa telemetri**, tanpa pelacakan penggunaan, tanpa analitik.
- **Pencatatan query**: setiap pemanggilan `graphify query`, `graphify path`, `graphify explain`, dan MCP `query_graph` dicatat ke `~/.cache/graphify-queries.log` dalam format JSON Lines (timestamp, pertanyaan, corpus, node yang dikembalikan, durasi). Respons subgraf lengkap **tidak** disimpan secara default. Setel `GRAPHIFY_QUERY_LOG_DISABLE=1` untuk menonaktifkan, atau `GRAPHIFY_QUERY_LOG=/dev/null` untuk membungkam tanpa menonaktifkan jalur kode.

---

## Troubleshooting

Masalah instalasi dan ekstraksi umum beserta perbaikannya: **[Troubleshooting](https://docs.graphify.com/troubleshooting)**.

---

## Referensi perintah lengkap

Setiap perintah dan flag, dengan contoh: **[CLI reference](https://docs.graphify.com/reference/overview)**.

---

## Pelajari lebih lanjut

- [docs.graphify.com](https://docs.graphify.com): dokumentasi lengkap: panduan, referensi perintah, dan integrasi
- [How it works](../how-it-works.md): pipeline ekstraksi, deteksi komunitas, penilaian confidence, benchmark
- [ARCHITECTURE.md](../../ARCHITECTURE.md): rincian modul, cara menambahkan bahasa
- [Optional integrations](../docker-mcp-sqlite.md): Docker MCP Toolkit + SQLite
- [The Memory Layer](https://safishamsi.gumroad.com/l/qetvlo): buku tentang gagasan di balik graphify, arsitektur dari ujung ke ujung

---

## Graphify Cloud

[**Graphify Cloud**](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) adalah lapisan yang selalu aktif yang dibangun di atas graphify. Alih-alih graf yang Anda bangun ulang sesuai permintaan per folder, ia menjaga satu graf hidup di sepanjang seluruh siklus hidup pengembangan perangkat lunak Anda:

- **80% lebih sedikit token**: memori yang selalu aktif berarti agen Anda berhenti membaca ulang dan menjelaskan ulang codebase di setiap sesi.
- **Monorepo dan cross-repo**: satu graf terhubung di seluruh layanan dan repositori, bukan satu graf per folder.
- **Verifikasi formal**: periksa invarian arsitektur dan dependensi terhadap graf yang hidup.
- **Tinjauan kode dengan pandangan menyeluruh atas SDLC Anda**: lihat bagaimana sebuah perubahan beriak ke seluruh sistem sebelum Anda merge.
- **Konektor SDLC**: tarik Sentry, Jira, dan lainnya, sehingga insiden, tiket, dan kode berada dalam satu graf.
- **Selalu aktif**: diperbarui terus-menerus di latar belakang di seluruh kode, dokumen, dan rapat.

**[Mulai gratis, tanpa kartu &rarr;](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)**

---

## Berkontribusi

Kontribusi disambut baik. Lihat **[CONTRIBUTING.md](../../CONTRIBUTING.md)** untuk penyiapan pengembangan, perintah test dan CI-parity, alur kerja git, dan apa yang membuat kontribusi kuat (worked examples dan laporan bug ekstraksi adalah yang paling berguna). Arsitektur dan cara menambahkan bahasa: [ARCHITECTURE.md](../../ARCHITECTURE.md).

Baru di sini? Sapa di [Discord](https://discord.gg/graphify) atau di [GitHub Discussions](https://github.com/Graphify-Labs/graphify/discussions).

---

## Kontributor

<a href="https://github.com/Graphify-Labs/graphify/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=Graphify-Labs/graphify" alt="graphify contributors" />
</a>

Dibuat dengan [contrib.rocks](https://contrib.rocks).

---

## Terjemahan

README tersedia dalam 32 bahasa. Gunakan pengalih bahasa di bagian atas berkas ini untuk membacanya dalam bahasa Anda, atau jelajahi [`docs/translations/`](./). Untuk meningkatkan terjemahan atau menambahkan yang baru, buka pull request terhadap berkas yang sesuai di sana.

---

## Membangun di atas graphify

Sedang membangun sesuatu di ekosistem graphify? Itu dianjurkan. Jika proyek Anda menggunakan "graphify" dalam namanya (misalnya `graphify-dashboard` atau `graphify-action`), harap tambahkan catatan singkat ke README Anda yang menjelaskan bahwa proyek itu dibangun komunitas dan tidak berafiliasi dengan atau didukung oleh Graphify Labs. "graphify" dan logo graphify adalah merek milik Graphify Labs; harap jangan menggunakannya dengan cara yang menyiratkan status resmi.

---

## Komunitas dan tautan

<p align="center">
  <a href="https://graphify.com"><img src="https://img.shields.io/badge/Website-graphify.com-4c1?style=flat&logo=googlechrome&logoColor=white" alt="Website"/></a>
  <a href="https://discord.gg/graphify"><img src="https://img.shields.io/badge/Discord-Join-5865F2?style=flat&logo=discord&logoColor=white" alt="Discord"/></a>
  <a href="https://x.com/graphify"><img src="https://img.shields.io/badge/X-graphify-000000?logo=x&logoColor=white" alt="X"/></a>
  <a href="https://www.youtube.com/@graphifylabs"><img src="https://img.shields.io/badge/YouTube-Graphify%20Labs-FF0000?style=flat&logo=youtube&logoColor=white" alt="YouTube"/></a>
  <a href="https://github.com/sponsors/safishamsi"><img src="https://img.shields.io/badge/sponsor-safishamsi-ea4aaa?logo=github-sponsors" alt="Sponsor"/></a>
  <a href="https://safishamsi.gumroad.com/l/qetvlo"><img src="https://img.shields.io/badge/Book-The%20Memory%20Layer-2ea44f?style=flat&logo=gitbook&logoColor=white" alt="The Memory Layer"/></a>
</p>
