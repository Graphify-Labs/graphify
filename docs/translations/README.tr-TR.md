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
  <b>Ajanlar ve insanlar için paylaşılan kod tabanı bağlamı.</b>
  <br/>
  Kod tabanınızı sorgulanabilir bir bilgi grafiğine dönüştürün. Bağımlılıkları izleyin, bileşenlerin nasıl bağlandığını anlayın ve kodlama ajanınıza oturumlar arasında yeniden kullanılabilir bağlam verin.
</p>

<p align="center">
  <a href="https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss"><b>Ücretsiz başlayın, kart gerekmez &rarr;</b></a> &nbsp;&middot;&nbsp; <b>Graphify Cloud</b> o grafiği tüm SDLC'niz boyunca daima açık tutar.
</p>

Yapay zeka destekli kodlama asistanınıza `/graphify` yazın; tüm projenizi (kod, belgeler, PDF'ler, görseller, videolar) dosyalar arasında **grep yapmak yerine sorgulayabileceğiniz** bir **bilgi grafiğine** eşler.

- **Kod haritaları ücretsiz ve tamamen yerel.** Kod, tree-sitter AST ile ayrıştırılır: deterministik, LLM yok, hiçbir şey makinenizden çıkmaz. (Belgeler, PDF'ler, görseller ve video, anlamsal bir geçiş için asistanınızın modelini ya da yapılandırılmış bir API anahtarını kullanır.)
- **Her kenar açıklanır.** Her bağlantı `EXTRACTED` (kaynakta açıkça belirtilmiş) veya `INFERRED` (graphify tarafından çözümlenmiş) olarak etiketlenir; böylece doğrudan okunanı çıkarımla elde edilenden ayırt edebilirsiniz.
- **Vektör dizini değildir.** Gömme (embedding) yok, vektör deposu yok: gezinebileceğiniz gerçek bir grafik. Bir soru sorun, iki şey arasındaki yolu izleyin veya tek bir kavramı açıklayın.

> [!NOTE]
> **Bunun daima açık olmasını mı istiyorsunuz?** [Graphify Cloud](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss), grafiği tüm SDLC'niz boyunca canlı tutar: monorepo ve repolar arası destek, biçimsel doğrulama ve SDLC'nize kuşbakışı bakışla kod incelemesi; ayrıca Sentry, Jira ve daha fazlası için konektörler sayesinde olaylar ve biletler kodunuzla aynı grafikte yer alır. **[Ücretsiz başlayın, kart gerekmez](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)**.

<p align="center">
  <img src="https://raw.githubusercontent.com/Graphify-Labs/graphify/v8/docs/graph-hero.png" alt="graphify's interactive graph.html showing the FastAPI codebase as a force-directed knowledge graph with a legend of detected subsystems" width="900">
</p>
<p align="center">
  <em>graphify tarafından eşlenen FastAPI kod tabanı. Her düğüm bir kavram, renkler tespit edilen alt sistemler ve bütün yapı graph.html içinde tıklanabilir.</em>
</p>

**Başlayın** (30 saniye). Python 3.11.5–3.14 ve uv (ya da pipx) gerektirir:

```bash
uv tool install --python 3.14 graphifyy      # install the CLI (or: pipx install graphifyy)
graphify install               # sets up Claude Code (the default)
```

Farklı bir asistan mı kullanıyorsunuz? Onu açıkça belirtin:

```bash
graphify cursor install              # Cursor
graphify install --platform codex    # Codex (invoke with $graphify, not /graphify)
```

Tüm 20'den fazla asistan için [platformunuzu seçin](#install) bölümüne bakın.

Ardından, yapay zeka asistanınızda:

```
/graphify .
```

Hepsi bu kadar. **Üç dosya** elde edersiniz:

```
graphify-out/
├── graph.html       open in any browser: click nodes, filter, search
├── GRAPH_REPORT.md  the highlights: key concepts, surprising connections, suggested questions
└── graph.json       the full graph: query it anytime without re-reading your files
```

Kalıcı grafik, entegrasyonların uyumsuz biçim değişikliklerini
algılayabilmesi için `graph.schema_version` değerini ve ayrıca onu üreten
Graphify sürümünü tanımlayan `graph.graphify_version` değerini içerir.

**Tek kurulum, her asistan, her işletim sistemi.** Claude Code, Cursor, Codex, Gemini CLI, GitHub Copilot ve 20'den fazlası; macOS, Linux ve Windows'ta: [platformunuzu seçin](#install).

---

## İş başında görün

<p align="center">
  <img src="https://raw.githubusercontent.com/Graphify-Labs/graphify/v8/docs/demo-path.svg" alt="graphify path query: a terminal asks for the shortest path between FastAPI and ModelField, and the answer lights up hop by hop across the knowledge graph" width="900">
</p>

Grafik oluşturulduktan sonra, dosyaları okumak yerine onu sorgularsınız. Gerçek çıktı, yukarıda gösterilen FastAPI kod tabanında çalıştırılan graphify:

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

Her kenar bir **güven etiketi** taşır (`EXTRACTED` = kaynakta açıkça belirtilmiş, `INFERRED` = çözümleme ile türetilmiş); böylece doğrudan okunanı çıkarımla elde edilenden ayırt edebilirsiniz. `graphify query "<question>"` düz dilde bir soru için kapsamlı bir alt grafik döndürür ve `graphify path A B` herhangi iki şeyin nasıl bağlandığını izler.

---

## Ne yapar

Kutudan çıktığı haliyle elde ettikleriniz:

| Yetenek | Elde ettikleriniz |
|---|---|
| **En çok bağlantılı bileşenler** | Her şeyin üzerinden aktığı kavramlar — grafiğin hub'ları (ayrıca *god nodes* olarak da bilinir) |
| **Alt sistemler** | Grafiğin uyumlu gruplara ayrılmış hali (Leiden *toplulukları*), her biri LLM gerektirmeyen bir etiketle |
| **Dosyalar arası bağlantılar** | `calls` / `imports` / `inherits` / `mixes_in`, tree-sitter AST aracılığıyla ~40 dilde çözümlenir |
| **Sorgula, yol, açıkla** | Bir soru sorun, iki şey arasındaki yolu izleyin veya tek bir kavramı açıklayın; tümü `graph.json` üzerinde |
| **Gerekçe + belge atıfları** | `# NOTE:` / `# WHY:` yorumları ve ADR/RFC atıfları, koda bağlı birinci sınıf düğümler haline gelir |
| **Kodun ötesinde** | Belgeler, PDF'ler, görseller ve video/ses hepsi aynı grafiğe eşlenir |
| **Önce yerel** | Kod yerel olarak tree-sitter ile ayrıştırılır (LLM yok, hiçbir şey makinenizden çıkmaz); yalnızca belgeler/medya üzerindeki anlamsal geçiş bir arka uca çağrı yapar ve yalnızca bir tane yapılandırırsanız |

> [!TIP]
> Bunu birçok repoda veya bir monorepoda mı çalıştırıyorsunuz? [Graphify Cloud](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) bunu sürekli yapar ve ajan token harcamasını %80 azaltır; repolar arası bağlantılar, SDLC genelinde kod incelemesi, biçimsel doğrulama ve Sentry/Jira konektörleri ile birlikte. [Ücretsiz başlayın, kart gerekmez &rarr;](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)

---

## Graphify'a ne zaman başvurmalı

Bir kod tabanını yalnızca baştan sona okumak değil, anlamak istediğinizde grafiğe başvurun:

| Durum | Graphify'a ne sorulmalı |
|---|---|
| Tanımadık bir projeye katılmak | "Ana bileşenlerin nasıl bağlandığını açıklayın." |
| Paylaşılan bir bileşeni değiştirmek | "Onu çağıranları ve bağımlılıklarını izleyin." |
| Bir hatayı araştırmak | "Bu uç nokta ile depolama arasındaki yolu gösterin." |
| Önceki işe geri dönmek | "İlgili tasarım kararlarını ve notları bulun." |

---

## Karşılaştırmalı değerlendirmeler: 0.497 recall@10, 0 LLM credits

| Karşılaştırma | Metrik | graphify | Alan |
|---|---|---|---|
| LOCOMO (n=300) | recall@10 | **0.497** | mem0 0.048, supermemory 0.149 |
| LOCOMO (n=300) | QA doğruluğu | 45.3% | supermemory 49.7%, mem0 27.3% |
| LongMemEval-S (n=50) | QA doğruluğu | **76%** | yoğun RAG ile berabere |
| ERPNext araçlar arası (n=6) | anahtar-olgu kapsamı | **82.0%** | grep/read referansı 70.8% |
| Grafik oluşturma | LLM kredileri | **0** | çoğu sistemde token başına |

Her sistem aynı koşum takımında, aynı model ve bütçelerle çalıştırıldı; ikinci bir yargıca karşı körlemesine doğrulanmış bir yargıç tarafından puanlandı (%90.6 uyum, Cohen kappa 0.81). Tüm sistem bazında tablolar, kod zekası sonucu ve yeniden üretme komutları: **[BENCHMARKS.md](../../BENCHMARKS.md)**.

---

## Belgeler

Tam kılavuzlar ve başvuru kaynakları **[docs.graphify.com](https://docs.graphify.com)** adresinde:

- **[Hızlı başlangıç](https://docs.graphify.com/quickstart)**: ilk grafiğinizi oluşturun
- **[CLI başvurusu](https://docs.graphify.com/reference/overview)**: her komut ve bayrak
- **[Daha iyi grafik soruları sorun](https://docs.graphify.com/guides/querying)**: sorgulama kalıpları
- **[Yapılandırma](https://docs.graphify.com/reference/configuration)**: ortam değişkenleri ve ince ayar
- **[Desteklenen girdiler](https://docs.graphify.com/concepts/supported-inputs)**: diller ve dosya türleri
- **[Ekip iş akışları](https://docs.graphify.com/guides/team-workflows)** ve **[PR incelemesi](https://docs.graphify.com/guides/pull-requests)**
- **[Sorun giderme](https://docs.graphify.com/troubleshooting)** ve **[Nasıl çalışır](https://docs.graphify.com/concepts/architecture)**

---

## Ön koşullar

| Gereksinim | Minimum | Kontrol | Kurulum |
|---|---|---|---|
| Python | 3.11.5–3.14 | `python --version` | [python.org](https://www.python.org/downloads/) |
| uv *(önerilir)* | herhangi | `uv --version` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| pipx *(alternatif)* | herhangi | `pipx --version` | `pip install pipx` |

**macOS hızlı kurulum (Homebrew):**
```bash
brew install python@3.12 uv
```

**Windows hızlı kurulum:**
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
> **Resmi paket:** PyPI paketi `graphifyy`'dir (çift y). PyPI'deki diğer `graphify*` paketleri bağlantılı değildir. CLI komutu yine de `graphify`'dır.

Resmi kaynak deposu [Graphify-Labs/graphify](https://github.com/Graphify-Labs/graphify) adresindedir.

Bu README'nin en üstünde iki komutluk hızlı başlangıç yer alır. Bu bölüm kurulum yöntemlerini, proje kapsamlı kurulumları ve desteklenen her platformu kapsar.

**Kurulum yöntemleri** (birini seçin):

```bash
uv tool install --python 3.14 graphifyy   # recommended, isolated env (if 'graphify' isn't found after, run: uv tool update-shell)
pipx install graphifyy      # alternative
pip install graphifyy       # may need PATH setup, see Troubleshooting below
```

Ardından bir kez `graphify install` çalıştırın. Hangi asistanı çalıştırdığınızı algılar ve beceriyi kaydeder, böylece asistan başına kurulum gerekmez. Yapay zeka asistanınızı açın ve `/graphify .` yazın

Beceriyi kullanıcı profiliniz yerine mevcut depoya kurmak için
`--project` ekleyin:

```bash
graphify install --project
graphify install --project --platform codex
```

Proje kapsamlı kurulumlar mevcut dizinin altına yazar, örneğin
`.claude/skills/graphify/SKILL.md` veya `.agents/skills/graphify/SKILL.md` (artı
becerinin talep üzerine yüklediği bir `references/` yan dosyası) ve
işlenebilecek dosyalar için bir `git add` ipucu yazdırır.
Proje kapsamlı kurulumları destekleyen platform bazlı komutlar aynı bayrağı kabul eder,
örneğin `graphify claude install --project` veya `graphify codex install --project`.

> [!TIP]
> `command not found`, Mac/Windows'ta bir `pip` sorunu, PowerShell tırnak işareti, `uvx` kullanımı, git-hook PATH tuhaflıkları veya katı moda mı takıldınız? Bkz. **[Kurulum](https://docs.graphify.com/installation)** ve **[Sorun giderme](https://docs.graphify.com/troubleshooting)**.

<details>
<summary><b>Platformunuzu seçin</b> (20'den fazla asistan, genişletmek için tıklayın)</summary>

| Platform | Kurulum komutu |
|----------|----------------|
| Claude Code (Linux/Mac) | `graphify install` |
| Claude Code (Windows) | `graphify install` (auto-detected) or `graphify install --platform windows` |
| CodeBuddy | `graphify install --platform codebuddy` |
| Codex | `graphify install --platform codex` (`$graphify` ile çağırın) |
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

Codex kullanıcılarının paralel çıkarım için `~/.codex/config.toml` içinde `[features]` altında `multi_agent = true` ayarına da ihtiyacı vardır. CodeBuddy, Claude Code ile aynı Agent aracını ve PreToolUse hook mekanizmasını kullanır. Factory Droid, paralel alt ajan gönderimi için `Task` aracını kullanır. OpenClaw ve Aider sıralı çıkarım kullanır (paralel ajan desteği bu platformlarda hâlâ erken aşamadadır). Trae, paralel alt ajan gönderimi için Agent aracını kullanır ve `PreToolUse` hook'larını **desteklemez**, bu nedenle AGENTS.md daima açık mekanizmadır.

`--platform agents` (takma ad `--platform skills`), genel çerçeveler arası [Agent-Skills](https://github.com/anthropics/skills) konumlarını hedefler: küresel bir kurulum için spesifikasyonun kullanıcı genelindeki `~/.agents/skills/` (`npx skills` ve spesifikasyona uyumlu çerçeveler tarafından okunur) ve bir proje (`--project`) kurulumu için `./.agents/skills/`. Çıplak `graphify install`, tasarım gereği tek platformlu (Claude Code) kalır: becerinin `.agents/skills` okuyan herhangi bir çerçeve tarafından keşfedilebilir olmasını istediğinizde adlandırılmış `agents` platformunu kullanın.

Pi'nin `PreToolUse` hook'u yoktur, bu nedenle `graphify pi guard install`, Pi'nin `read`, `grep`, `find` ve arama tarzı `bash` çağrılarından önce kurulu `graphify hook-guard`'ı çalıştıran yerel bir Pi uzantısını (Pi'nin kendi `pi install <package directory>` komutuyla) kaydeder. Taze/bayat grafik kararları ve `GRAPHIFY_HOOK_STRICT=1` oturum başına bir kez dizinlenmiş-okuma reddi aynı politikadan gelir, böylece Pi, Claude Code'un hook davranışıyla eşleşir; rehberlik bir `<system-reminder source="graphify">` yönlendirme mesajı olarak gelir. Pi 0.58.4 veya daha yenisini gerektirir: daha eski sürümler, bir yönlendirme mesajının paralel bir araç-çağrısı yığınının geri kalanını atlamasına izin verir. Paket, Graphify kurulumunun içinde gelir, bu nedenle Graphify'ı kalıcı olarak kurun (`uv tool install --python 3.14 graphifyy` veya `pipx install graphifyy`, `uvx` değil), kurulumdan veya yükseltmeden sonra Pi'yi yeniden başlatın ve `graphify pi guard uninstall` ile kaldırın. Yalnızca yerel dosya hedefleri incelenir; hook, proje dışındaki mutlak bir `PATH` girişinde `graphify` gerektirir, iki saniyelik, 256 KiB giriş/64 KiB çıkış bir çağrıyla sınırlıdır ve açık kalır (fails open). Aynı paket [Oh My Pi](https://github.com/can1357/oh-my-pi) içinde de yüklenir: `omp plugin install "$(graphify pi guard path)"`. Kayıtlı yol, Python sürümünü ve venv'i içerir, bu nedenle her ikisini de değiştirdikten sonra `graphify pi guard install`'ı yeniden çalıştırın ve eski girişi `pi remove <old path>` ile kaldırın.

> Codex, `/graphify` yerine `$graphify` kullanır.

</details>

<details>
<summary><b>İsteğe bağlı ekstralar</b> (yalnızca ihtiyacınız olanı kurun)</summary>

| Ekstra | Ne ekler | Kurulum |
|---|---|---|
| `pdf` | PDF çıkarımı | `uv tool install --python 3.14 "graphifyy[pdf]"` |
| `office` | `.docx` ve `.xlsx` desteği | `uv tool install --python 3.14 "graphifyy[office]"` |
| `google` | Google Sheets işleme | `uv tool install --python 3.14 "graphifyy[google]"` |
| `video` | Video/ses transkripsiyonu (faster-whisper + yt-dlp) | `uv tool install --python 3.14 "graphifyy[video]"` |
| `mcp` | MCP stdio sunucusu | `uv tool install --python 3.14 "graphifyy[mcp]"` |
| `neo4j` | Neo4j gönderim desteği | `uv tool install --python 3.14 "graphifyy[neo4j]"` |
| `falkordb` | FalkorDB gönderim desteği | `uv tool install --python 3.14 "graphifyy[falkordb]"` |
| `svg` | SVG grafik dışa aktarımı | `uv tool install --python 3.14 "graphifyy[svg]"` |
| `leiden` | Leiden topluluk tespiti (Python < 3.13'te graspologic; 3.13+ üzerinde yerel arka uç) | `uv tool install --python 3.14 "graphifyy[leiden]"` |
| `ollama` | Ollama yerel çıkarım | `uv tool install --python 3.14 "graphifyy[ollama]"` |
| `openai` | OpenAI / OpenAI uyumlu API'ler | `uv tool install --python 3.14 "graphifyy[openai]"` |
| `gemini` | Google Gemini API | `uv tool install --python 3.14 "graphifyy[gemini]"` |
| `anthropic` | Anthropic Claude API (`--backend claude`, `ANTHROPIC_API_KEY` kullanır) | `uv tool install --python 3.14 "graphifyy[anthropic]"` |
| `bedrock` | AWS Bedrock (IAM kullanır, API anahtarı yok) | `uv tool install --python 3.14 "graphifyy[bedrock]"` |
| `azure` | Azure OpenAI Service (`--backend azure`, `AZURE_OPENAI_API_KEY` + `AZURE_OPENAI_ENDPOINT` kullanır) | `uv tool install --python 3.14 "graphifyy[openai]"` |
| `sql` | SQL şema çıkarımı | `uv tool install --python 3.14 "graphifyy[sql]"` |
| `postgres` | Canlı PostgreSQL iç gözlemi (`--postgres DSN`) | `uv tool install --python 3.14 "graphifyy[postgres]"` |
| `dm` | BYOND DreamMaker `.dm`/`.dme` AST çıkarımı (platformunuza uygun bir wheel yoksa bir C derleyici + `python3-dev` gerekebilir) | `uv tool install --python 3.14 "graphifyy[dm]"` |
| `terraform` | Terraform / HCL `.tf`/`.tfvars`/`.hcl` AST çıkarımı | `uv tool install --python 3.14 "graphifyy[terraform]"` |
| `pascal` | Pascal / Delphi `.pas`/`.dpr`/`.dpk`/`.inc` AST çıkarımı (daha doğru `calls`/`inherits` kenarları; yoksa bir regex çıkarıcıya geri döner) | `uv tool install --python 3.14 "graphifyy[pascal]"` |
| `ocaml` | OCaml `.ml`/`.mli` AST çıkarımı | `uv tool install --python 3.14 "graphifyy[ocaml]"` |
| `commonlisp` | Common Lisp `.lisp`/`.cl`/`.lsp`/`.asd` AST çıkarımı | `uv tool install --python 3.14 "graphifyy[commonlisp]"` |
| `robot` | Robot Framework `.robot`/`.resource` çıkarımı (suitelar, test durumları, anahtar kelimeler, anahtar-kelime çağrısı ve resource/library içe aktarım kenarları) | `uv tool install --python 3.14 "graphifyy[robot]"` |
| `chinese` | Çince sorgu bölütleme (jieba) | `uv tool install --python 3.14 "graphifyy[chinese]"` |
| `all` | Yukarıdakilerin tümü | `uv tool install --python 3.14 "graphifyy[all]"` |

</details>

---

## Asistanınızın grafiği her zaman kullanmasını sağlayın

Bir grafik oluşturduktan sonra bunu projenizde bir kez çalıştırın:

Projenizde bir kez `graphify <platform> install` çalıştırın, örneğin `graphify claude install` veya `graphify codex install` (ya da `graphify install --platform <name>`).

Bu, asistanınıza kod tabanı soruları için bilgi grafiğine başvurmasını ve tam raporu okumak ya da ham dosyalarda grep yapmak yerine `graphify query "<question>"` gibi kapsamlı sorguları tercih etmesini söyleyen küçük bir yapılandırma dosyası yazar.

- **Hook platformları** (Claude Code, Gemini CLI): bir hook, arama tarzı araç çağrılarından önce (ve Claude Code'da, kaynak dosyaları Read/Glob araçlarıyla tek tek okumadan önce) otomatik olarak tetiklenir ve asistanınızı grafik yoluna yönlendirir.
- **Talimat-dosyası platformları** (Codex, OpenCode, Cursor vb.): kalıcı talimat dosyaları (`AGENTS.md`, `.cursor/rules/` vb.) aynı önce-sorgula rehberliğini sağlar.

`GRAPH_REPORT.md` geniş mimari inceleme için hâlâ kullanılabilir.

Her platformun tam olarak hangi dosyaları yazdığı (CodeBuddy'nin `CODEBUDDY.md` + `PreToolUse` hook'ları, Codex'in `AGENTS.md`'si, Kilo'nun yerel `.kilo` eklentisi, Cursor'un `alwaysApply` kuralı vb.) şurada ele alınır: **[Daima açık kurulum](https://docs.graphify.com/open-source/vibe-coding)**.

graphify'ı tüm platformlardan aynı anda kaldırmak için: `graphify uninstall` (`graphify-out/` dizinini de silmek için `--purge` ekleyin). Veya platform bazlı komutu kullanın (ör. `graphify claude uninstall`).

### CLI becerileri mi yoksa MCP talimatları mı?

`graphify install` tarafından kurulan talimatlar ve bir Graphify MCP bağlantısıyla sağlananlar, bir grafiği sorgulamanın farklı yollarını açıklar:

| Kurulum | Kullanılacak rehberlik | Sorgu erişimi |
|---|---|---|
| Yerel CLI ve kurulu asistan becerisi | `graphify install` tarafından yazılan platform talimatları | Yerel grafiğe (varsayılan olarak `graphify-out/`) karşı `graphify query`, `graphify path` ve `graphify explain` çalıştırın. |
| Bağlı Graphify MCP sunucusu | Bağlantının talimatları ve o sunucunun listelediği araçlar | O bağlantının sunduğu grafiğe karşı listelenen MCP araçlarını çağırın. Araç adları ve açıklamaları sunucudan gelir. |

Her ikisi de geniş kaynak aramalarından önce kapsamlı grafik sorgularını teşvik eder. Asistanınızın gerçekten erişebildiği araçlara uyan talimatları seçin; hiçbir blok, asistanınızın talimat dosyaları için evrensel bir öncelik kuralı belirlemez. Her iki entegrasyonu da kullanıyorsanız, her birinin hangi grafiği sorguladığını belirleyin ve `AGENTS.md` içine iki koşulsuz talimat bloğu kopyalamak yerine bir birincil sorgu yolu seçin.

`graphify install`, yerel asistan entegrasyonunu kurar; bir MCP bağlantısı kurmaz. Bir MCP istemcisinin, bağlı sunucusunu kullanmak için yerel CLI sorguları çalıştırmasına gerek yoktur. Yerel olarak barındırılan bir sunucunun hâlâ kendi Graphify kurulumuna ve grafiğine ihtiyacı vardır; barındırılan bir bağlantı ise istemcinin çalışma dizininde bulunmayan bir grafiği sunabilir. Beklenen araçlar eksikse, diğer kurulumun talimatlarını birbirinin yerine kullanılabilir gibi değerlendirmek yerine ilgili CLI kurulumunu veya MCP bağlantısını kontrol edin.

---

## Ajanınızı MCP üzerinden bağlayın

MCP yeteneğine sahip herhangi bir ajanı bir Graphify grafiğine yöneltin; dosyalarda grep yapmak yerine grafiği doğrudan sorgular. Barındırılan grafiğe bağlanın (Graphify Cloud, ücretsiz plan, kart gerekmez):

```bash
# Claude Code
claude mcp add --transport http graphify https://api.graphify.com/mcp

# Codex
codex mcp add graphify --url https://api.graphify.com/mcp

# Gemini CLI
gemini extensions install https://github.com/Graphify-Labs/Graphify-gemini-extension
```

[![Install in Gemini CLI](https://img.shields.io/badge/Gemini%20CLI-Install%20extension-4285F4?logo=googlegemini&logoColor=white)](https://github.com/Graphify-Labs/Graphify-gemini-extension)

Yerel kalmayı mı tercih edersiniz? stdio sunucusunu `uv tool install --python 3.14 "graphifyy[mcp]"` ile kurun ve kendi `graph.json` dosyanıza karşı `graphify-mcp` çalıştırın — hesap gerekmez.

Bağlandıktan sonra, ajanınız şu araçları elde eder:

| Araç | Ne yapar |
|---|---|
| `query_graph` | Düz dilde bir soru sorun, ilgili alt grafiği geri alın |
| `shortest_path` | İki düğümün nasıl bağlandığını izleyin |
| `get_node` / `get_neighbors` | Bir düğümü ve nelere dokunduğunu arayın |
| `get_community` / `god_nodes` | Tespit edilen kümeler ve en çok bağlantılı hub'lar |
| `get_section` | Grafiğin etiketli bir bölgesini okuyun |
| `graph_stats` | Grafiğin boyutu, dilleri ve kenar dökümü |

Sunucu ayrıca PR araçlarını da (`list_prs`, `get_pr_impact`, `triage_prs`) sunar; böylece ajanınız çekme isteklerini grafik bağlamıyla inceleyebilir.

---

## Raporda neler var

`GRAPH_REPORT.md`, geniş mimari inceleme için en çok bağlantılı bileşenleri, alt sistemleri ve anahtar yolları özetler. Grafiğin nasıl oluşturulduğu ve neler içerdiği: **[graphify nasıl çalışır](https://docs.graphify.com/concepts/architecture)**.

---

## Hangi dosyaları işler: ~40 languages

graphify, ~40 programlama dilini yerel olarak tree-sitter AST ile ayrıştırır ve belgeleri, PDF'leri, görselleri ve ses/videoyu isteğe bağlı bir anlamsal geçiş aracılığıyla eşler. Tam liste: **[Desteklenen girdiler](https://docs.graphify.com/concepts/supported-inputs)**.

---

## Yaygın komutlar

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

Aşağıdaki [tam komut başvurusuna](#tam-komut-başvurusu) bakın.

---

## Dosyaları yoksayma

graphify, `.gitignore` dosyasına uyar ve `--exclude` kalıplarını ve proje `.graphifyignore` dosyasını destekler. Ayrıntılar: **[Yapılandırma](https://docs.graphify.com/reference/configuration)**.


## Proje yapılandırması

Bir çalıştırmaya değil projeye ait olan ayarlar için tarama kökünde bir `.graphifyrc` oluşturun. Satır başına bir `key=value`; `#` ile başlayan satırlar yorumdur.

**Belirsiz uzantılar.** Bazı uzantılar farklı projelerde farklı diller anlamına gelir: `.inc`, pfSense'de PHP, bir Delphi ağacında Pascal, başka yerlerde SQL veya assembly'dir; `.h`, C veya C++'tır; `.m`, Objective-C veya MATLAB'dır. graphify'ın tek bir küresel varsayılan seçmesi gerekir ve yanlış seçtiğinde dosya başarısız olmaz: yanlış dil olarak ayrıştırılır ve bir avuç tesadüfi düğüm üretir, böylece gerçek semboller eksikken grafik dolu görünür. Uzantının reponuzda ne anlama geldiğini bildirin:

```
# .graphifyrc
# A language name:
language.inc=php
# Or an extension graphify already knows:
language.tpl=.ts
# Baked into the git hooks (see Team setup):
viz_node_limit=0
```

Bildirim; sınıflandırma, çıkarıcı seçimi, dilbilgisi ve çözümleme, içe aktarmalar, `graphify watch` ve AST önbelleği boyunca akar (farklı bir dil altında yeniden ayrıştırılan bir dosya asla eski girişi yeniden kullanmaz) ve aynı `.graphifyrc`, `extract`, `update`, hook'lar, MCP sunucusu ve `/graphify` becerisi tarafından okunur. Bir yazım hatası stderr'de bir kez bildirilir ve tarama varsayılanlarla devam eder. Bildirimlerin önbellekleme, artımlı yeniden oluşturmalar ve içe aktarma çözümlemesiyle nasıl etkileştiği: **[Yapılandırma](https://docs.graphify.com/reference/configuration)**.

---

## Ekip kurulumu

Tüm ekibinizin aynı bağlamı sorgulaması için grafiği işleyin veya paylaşın ve çekme isteklerini grafik bağlamıyla inceleyin. Bkz. **[Ekibinizle bağlam paylaşın](https://docs.graphify.com/guides/team-workflows)** ve **[Çekme isteklerini inceleyin](https://docs.graphify.com/guides/pull-requests)**.

---

## Grafiği doğrudan kullanma

Yapay zeka asistanınızın ötesinde, `graph.json` dosyasını CLI'den doğrudan `graphify query`, `graphify path` ve `graphify explain` ile sorgulayın. Birden fazla düğümle eşleşen bir ad, tahmin edilmek yerine adaylar listelenerek reddedilir. Komut dosyaları sonucu çıkış kodundan okuyabilir: `0` bir yanıt, `3` belirsiz bir ad, `4` eşleşen düğüm yok. Bkz. **[Daha iyi grafik soruları sorun](https://docs.graphify.com/guides/querying)** ve **[sorgu başvurusu](https://docs.graphify.com/reference/query)**.

---

## Ortam değişkenleri

Arka uçlar, API anahtarları, hook davranışı ve ince ayar, ortam değişkenleriyle kontrol edilir. Tam tablo: **[Yapılandırma](https://docs.graphify.com/reference/configuration)**.

---

## Gizlilik

- **Kod dosyaları**: tree-sitter ile yerel olarak işlenir. Hiçbir şey makinenizden çıkmaz. Yalnızca koddan oluşan bir derlem API anahtarı gerektirmez: `graphify extract` tamamen çevrimdışı çalışır. Karışık bir repoda, yalnızca kodu dizinlemek ve aksi takdirde bir LLM gerektirecek belgeleri/PDF'leri/görselleri atlamak için `--code-only` ekleyin.
- **Video / ses**: faster-whisper ile yerel olarak yazıya dökülür. Hiçbir şey makinenizden çıkmaz.
- **Belgeler, PDF'ler, görseller**: anlamsal çıkarım için yapay zeka asistanınıza gönderilir (`/graphify` becerisi aracılığıyla, IDE oturumunuzun çalıştırdığı modeli kullanarak). Başsız (headless) `graphify extract`, `GEMINI_API_KEY` / `GOOGLE_API_KEY` (Gemini), `MOONSHOT_API_KEY` (Kimi), `ANTHROPIC_API_KEY` (Claude), `OPENAI_API_KEY` (OpenAI), `DEEPSEEK_API_KEY` (DeepSeek), çalışan bir Ollama örneği (`OLLAMA_BASE_URL`), standart sağlayıcı zinciri üzerinden AWS kimlik bilgileri (Bedrock - API anahtarı gerekmez, IAM kullanır) veya `claude` CLI ikili dosyası (Claude Code - API anahtarı gerekmez, Claude aboneliğinizi kullanır) gerektirir. `--dedup-llm` bayrağı aynı anahtarı kullanır.
- **Veri ikametgahı**: `graphify extract`, hangi API anahtarının ayarlandığına bağlı olarak hangi sağlayıcının kullanılacağını otomatik olarak algılar (öncelik: Gemini → Kimi → Claude → OpenAI → DeepSeek → Azure → Bedrock → Ollama). Veri ikametgahı gereksinimleri olan kod için `--backend ollama` (tamamen yerel) kullanın veya açık bir `--backend` bayrağı geçirin. Kimi (`MOONSHOT_API_KEY`), Çin'deki Moonshot AI sunucularına yönlendirir.
- **Telemetri yok**, kullanım takibi yok, analitik yok.
- **Sorgu günlüğü**: her `graphify query`, `graphify path`, `graphify explain` ve MCP `query_graph` çağrısı, JSON Lines biçiminde `~/.cache/graphify-queries.log` dosyasına kaydedilir (zaman damgası, soru, derlem, döndürülen düğümler, süre). Tam alt grafik yanıtları varsayılan olarak saklan**maz**. Devre dışı bırakmak için `GRAPHIFY_QUERY_LOG_DISABLE=1` ayarlayın veya kod yolunu devre dışı bırakmadan susturmak için `GRAPHIFY_QUERY_LOG=/dev/null` ayarlayın.

---

## Sorun giderme

Yaygın kurulum ve çıkarım sorunları ve bunların çözümleri: **[Sorun giderme](https://docs.graphify.com/troubleshooting)**.

---

## Tam komut başvurusu

Örneklerle birlikte her komut ve bayrak: **[CLI başvurusu](https://docs.graphify.com/reference/overview)**.

---

## Daha fazla bilgi

- [docs.graphify.com](https://docs.graphify.com): tam belgeler: kılavuzlar, komut başvurusu ve entegrasyonlar
- [Nasıl çalışır](../how-it-works.md): çıkarım hattı, topluluk tespiti, güven puanlaması, karşılaştırmalar
- [ARCHITECTURE.md](../../ARCHITECTURE.md): modül dökümü, bir dilin nasıl ekleneceği
- [İsteğe bağlı entegrasyonlar](../docker-mcp-sqlite.md): Docker MCP Toolkit + SQLite
- [The Memory Layer](https://safishamsi.gumroad.com/l/qetvlo): graphify'ın ardındaki fikirleri ve mimariyi uçtan uca anlatan kitap

---

## Graphify Cloud

[**Graphify Cloud**](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss), graphify'ın üzerine inşa edilmiş daima açık katmandır. Her klasör için talep üzerine yeniden oluşturduğunuz bir grafik yerine, tüm yazılım geliştirme yaşam döngünüz boyunca tek bir canlı grafiği korur:

- **%80 daha az token**: daima açık bellek, ajanlarınızın her oturumda kod tabanını yeniden okumayı ve yeniden açıklamayı bırakması demektir.
- **Monorepo ve repolar arası**: her hizmet ve depo genelinde tek bir bağlı grafik, klasör başına bir grafik değil.
- **Biçimsel doğrulama**: mimari ve bağımlılık değişmezlerini canlı grafiğe göre kontrol edin.
- **SDLC'nize kuşbakışı bakışla kod incelemesi**: birleştirmeden önce bir değişikliğin tüm sisteme nasıl yayıldığını görün.
- **SDLC konektörleri**: Sentry, Jira ve daha fazlasını çekin; böylece olaylar, biletler ve kod tek bir grafikte yaşar.
- **Daima açık**: kod, belgeler ve toplantılar genelinde arka planda sürekli güncellenir.

**[Ücretsiz başlayın, kart gerekmez &rarr;](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)**

---

## Katkıda bulunma

Katkılar memnuniyetle karşılanır. Geliştirme kurulumu, test ve CI eşitlik komutları, git iş akışı ve güçlü bir katkıyı neyin oluşturduğu (işlenmiş örnekler ve çıkarım hata raporları en yararlı olanlardır) için **[CONTRIBUTING.md](../../CONTRIBUTING.md)** dosyasına bakın. Mimari ve bir dilin nasıl ekleneceği: [ARCHITECTURE.md](../../ARCHITECTURE.md).

Buraya yeni mi geldiniz? [Discord](https://discord.gg/graphify) üzerinde veya [GitHub Discussions](https://github.com/Graphify-Labs/graphify/discussions) içinde selam verin.

---

## Katkıda bulunanlar

<a href="https://github.com/Graphify-Labs/graphify/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=Graphify-Labs/graphify" alt="graphify contributors" />
</a>

[contrib.rocks](https://contrib.rocks) ile yapılmıştır.

---

## Çeviriler

README 32 dilde mevcuttur. Kendi dilinizde okumak için bu dosyanın en üstündeki dil değiştiriciyi kullanın veya [`docs/translations/`](./) dizinine göz atın. Bir çeviriyi iyileştirmek veya yenisini eklemek için oradaki ilgili dosyaya karşı bir çekme isteği açın.

---

## graphify üzerine inşa etme

graphify ekosisteminde bir şeyler mi inşa ediyorsunuz? Buna teşvik ediliyor. Projeniz adında "graphify" kullanıyorsa (örneğin `graphify-dashboard` veya `graphify-action`), lütfen README dosyanıza bunun topluluk tarafından oluşturulduğunu ve Graphify Labs ile bağlantılı olmadığını ya da onun tarafından onaylanmadığını açıklayan kısa bir not ekleyin. "graphify" ve graphify logosu, Graphify Labs'ın markalarıdır; lütfen bunları resmi bir statüyü ima edecek şekilde kullanmayın.

---

## Topluluk ve bağlantılar

<p align="center">
  <a href="https://graphify.com"><img src="https://img.shields.io/badge/Website-graphify.com-4c1?style=flat&logo=googlechrome&logoColor=white" alt="Website"/></a>
  <a href="https://discord.gg/graphify"><img src="https://img.shields.io/badge/Discord-Join-5865F2?style=flat&logo=discord&logoColor=white" alt="Discord"/></a>
  <a href="https://x.com/graphify"><img src="https://img.shields.io/badge/X-graphify-000000?logo=x&logoColor=white" alt="X"/></a>
  <a href="https://www.youtube.com/@graphifylabs"><img src="https://img.shields.io/badge/YouTube-Graphify%20Labs-FF0000?style=flat&logo=youtube&logoColor=white" alt="YouTube"/></a>
  <a href="https://github.com/sponsors/safishamsi"><img src="https://img.shields.io/badge/sponsor-safishamsi-ea4aaa?logo=github-sponsors" alt="Sponsor"/></a>
  <a href="https://safishamsi.gumroad.com/l/qetvlo"><img src="https://img.shields.io/badge/Book-The%20Memory%20Layer-2ea44f?style=flat&logo=gitbook&logoColor=white" alt="The Memory Layer"/></a>
</p>
