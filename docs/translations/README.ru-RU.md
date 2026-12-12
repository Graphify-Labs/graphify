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
  <b>Общий контекст кодовой базы для агентов и людей.</b>
  <br/>
  Превратите свою кодовую базу в запрашиваемый граф знаний. Отслеживайте зависимости, понимайте, как связаны компоненты, и давайте своему агенту для программирования переиспользуемый контекст между сессиями.
</p>

<p align="center">
  <a href="https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss"><b>Начните бесплатно, без карты &rarr;</b></a> &nbsp;&middot;&nbsp; <b>Graphify Cloud</b> поддерживает этот граф постоянно активным на протяжении всего вашего SDLC.
</p>

Введите `/graphify` в своём ИИ-ассистенте для программирования, и он отобразит весь ваш проект (код, документацию, PDF, изображения, видео) в виде **графа знаний**, который можно **запрашивать вместо того, чтобы прочёсывать** файлы с помощью grep.

- **Карта кода бесплатно и полностью локально.** Код разбирается с помощью AST tree-sitter: детерминированно, без LLM, ничего не покидает вашу машину. (Для документации, PDF, изображений и видео используется модель вашего ассистента или настроенный API-ключ для семантического прохода.)
- **Каждое ребро объяснено.** Каждая связь помечается как `EXTRACTED` (явно указана в источнике) или `INFERRED` (выведена graphify), поэтому вы всегда видите, что было прочитано напрямую, а что выведено.
- **Это не векторный индекс.** Никаких эмбеддингов, никакого векторного хранилища: настоящий граф, по которому вы перемещаетесь. Задайте вопрос, проследите путь между двумя сущностями или объясните одну концепцию.

> [!NOTE]
> **Хотите, чтобы это работало постоянно?** [Graphify Cloud](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) поддерживает граф в актуальном состоянии на протяжении всего вашего SDLC: поддержка монорепозиториев и межрепозиторных связей, формальная верификация и код-ревью с обзором всего вашего SDLC с высоты птичьего полёта, плюс коннекторы для Sentry, Jira и других сервисов, чтобы инциденты и тикеты находились в том же графе, что и ваш код. **[Начните бесплатно, без карты](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)**.

<p align="center">
  <img src="https://raw.githubusercontent.com/Graphify-Labs/graphify/v8/docs/graph-hero.png" alt="graphify's interactive graph.html showing the FastAPI codebase as a force-directed knowledge graph with a legend of detected subsystems" width="900">
</p>
<p align="center">
  <em>Кодовая база FastAPI, отображённая graphify. Каждый узел: это концепция, цвета: обнаруженные подсистемы, и всё это кликабельно в graph.html.</em>
</p>

**Начало работы** (30 секунд). Нужны Python 3.11.5–3.14 и uv (или pipx):

```bash
uv tool install --python 3.14 graphifyy      # install the CLI (or: pipx install graphifyy)
graphify install               # sets up Claude Code (the default)
```

Используете другого ассистента? Укажите его явно:

```bash
graphify cursor install              # Cursor
graphify install --platform codex    # Codex (invoke with $graphify, not /graphify)
```

См. [выберите свою платформу](#install) для всех 20+ ассистентов.

Затем в вашем ИИ-ассистенте:

```
/graphify .
```

Вот и всё. Вы получаете **три файла**:

```
graphify-out/
├── graph.html       open in any browser: click nodes, filter, search
├── GRAPH_REPORT.md  the highlights: key concepts, surprising connections, suggested questions
└── graph.json       the full graph: query it anytime without re-reading your files
```

Сохранённый граф включает `graph.schema_version`, чтобы интеграции могли
обнаруживать несовместимые изменения формата, а также `graph.graphify_version`, указывающий
выпуск Graphify, которым он был создан.

**Одна установка, любой ассистент, любая ОС.** Claude Code, Cursor, Codex, Gemini CLI, GitHub Copilot и ещё 20+, на macOS, Linux и Windows: [выберите свою платформу](#install).

---

## Посмотрите в действии

<p align="center">
  <img src="https://raw.githubusercontent.com/Graphify-Labs/graphify/v8/docs/demo-path.svg" alt="graphify path query: a terminal asks for the shortest path between FastAPI and ModelField, and the answer lights up hop by hop across the knowledge graph" width="900">
</p>

После того как граф построен, вы запрашиваете его вместо чтения файлов. Реальный вывод, graphify запущен на кодовой базе FastAPI, показанной выше:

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

Каждое ребро несёт **метку уверенности** (`EXTRACTED` = явно указано в источнике, `INFERRED` = выведено через разрешение), поэтому вы всегда видите, что было прочитано напрямую, а что выведено. `graphify query "<question>"` возвращает ограниченный подграф для вопроса на естественном языке, а `graphify path A B` прослеживает, как связаны любые две сущности.

---

## Что он делает

Что вы получаете «из коробки»:

| Возможность | Что вы получаете |
|---|---|
| **Наиболее связанные компоненты** | Концепции, через которые проходит всё — хабы графа (также называются *god nodes*) |
| **Подсистемы** | Граф, разбитый на связные группы (Leiden *communities*), каждая с меткой без участия LLM |
| **Межфайловые связи** | `calls` / `imports` / `inherits` / `mixes_in`, разрешённые для ~40 языков через AST tree-sitter |
| **Query, path, explain** | Задайте вопрос, проследите путь между двумя сущностями или объясните одну концепцию: всё на основе `graph.json` |
| **Обоснование + ссылки на документацию** | Комментарии `# NOTE:` / `# WHY:` и цитаты ADR/RFC становятся полноценными узлами, связанными с кодом |
| **За пределами кода** | Документация, PDF, изображения и видео/аудио: всё отображается в один и тот же граф |
| **Локально в первую очередь** | Код разбирается локально с помощью tree-sitter (без LLM, ничего не покидает вашу машину); только семантический проход по документации/медиа обращается к бэкенду, и только если вы его настроите |

> [!TIP]
> Запускаете это по множеству репозиториев или на монорепозитории? [Graphify Cloud](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss) делает это непрерывно и сокращает расходы агентов на токены на 80%, с межрепозиторными связями, код-ревью в масштабах всего SDLC, формальной верификацией и коннекторами Sentry/Jira. [Начните бесплатно, без карты &rarr;](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)

---

## Когда обращаться к Graphify

Обращайтесь к графу, когда нужно понять кодовую базу, а не просто прочитать её:

| Ситуация | Что спросить у Graphify |
|---|---|
| Подключение к незнакомому проекту | «Объясните, как связаны основные компоненты.» |
| Изменение общего компонента | «Проследите его вызывающие стороны и зависимости.» |
| Расследование бага | «Покажите путь между этим эндпоинтом и хранилищем.» |
| Возвращение к прошлой работе | «Найдите соответствующие проектные решения и заметки.» |

---

## Бенчмарки: 0.497 recall@10, 0 LLM credits

| Бенчмарк | Метрика | graphify | Область |
|---|---|---|---|
| LOCOMO (n=300) | recall@10 | **0.497** | mem0 0.048, supermemory 0.149 |
| LOCOMO (n=300) | точность QA | 45.3% | supermemory 49.7%, mem0 27.3% |
| LongMemEval-S (n=50) | точность QA | **76%** | наравне с плотным RAG |
| ERPNext cross-tool (n=6) | покрытие ключевых фактов | **82.0%** | базовый уровень grep/read 70.8% |
| Построение графа | кредиты LLM | **0** | потокенно для большинства систем |

Каждая система запускалась на одном и том же стенде с одной и той же моделью и бюджетами, оценивалась судьёй, прошедшим слепую валидацию по второму судье (90.6% согласия, каппа Коэна 0.81). Полные таблицы по каждой системе, результат по пониманию кода и команды для воспроизведения: **[BENCHMARKS.md](../../BENCHMARKS.md)**.

---

## Документация

Полные руководства и справочник доступны на **[docs.graphify.com](https://docs.graphify.com)**:

- **[Быстрый старт](https://docs.graphify.com/quickstart)**: постройте свой первый граф
- **[Справочник CLI](https://docs.graphify.com/reference/overview)**: каждая команда и флаг
- **[Как задавать графу более качественные вопросы](https://docs.graphify.com/guides/querying)**: шаблоны запросов
- **[Конфигурация](https://docs.graphify.com/reference/configuration)**: переменные окружения и тонкая настройка
- **[Поддерживаемые входные данные](https://docs.graphify.com/concepts/supported-inputs)**: языки и типы файлов
- **[Командные рабочие процессы](https://docs.graphify.com/guides/team-workflows)** и **[ревью PR](https://docs.graphify.com/guides/pull-requests)**
- **[Устранение неполадок](https://docs.graphify.com/troubleshooting)** и **[Как это работает](https://docs.graphify.com/concepts/architecture)**

---

## Предварительные требования

| Требование | Минимум | Проверка | Установка |
|---|---|---|---|
| Python | 3.11.5–3.14 | `python --version` | [python.org](https://www.python.org/downloads/) |
| uv *(рекомендуется)* | любой | `uv --version` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| pipx *(альтернатива)* | любой | `pipx --version` | `pip install pipx` |

**Быстрая установка на macOS (Homebrew):**
```bash
brew install python@3.12 uv
```

**Быстрая установка на Windows:**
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
> **Официальный пакет:** Пакет на PyPI называется `graphifyy` (двойная «y»). Другие пакеты `graphify*` на PyPI не аффилированы. Команда CLI по-прежнему `graphify`.

Официальный репозиторий исходного кода: [Graphify-Labs/graphify](https://github.com/Graphify-Labs/graphify).

Быстрый старт из двух команд находится в начале этого README. Этот раздел охватывает методы установки, установки на уровне проекта и каждую поддерживаемую платформу.

**Методы установки** (выберите один):

```bash
uv tool install --python 3.14 graphifyy   # recommended, isolated env (if 'graphify' isn't found after, run: uv tool update-shell)
pipx install graphifyy      # alternative
pip install graphifyy       # may need PATH setup, see Troubleshooting below
```

Затем запустите `graphify install` один раз. Он определяет, какого ассистента вы используете, и регистрирует навык, поэтому настройки под каждого ассистента не требуется. Откройте вашего ИИ-ассистента и введите `/graphify .`

Чтобы установить навык ассистента в текущий репозиторий, а не в ваш пользовательский
профиль, добавьте `--project`:

```bash
graphify install --project
graphify install --project --platform codex
```

Установки на уровне проекта записываются в текущую директорию, например
`.claude/skills/graphify/SKILL.md` или `.agents/skills/graphify/SKILL.md` (плюс вспомогательный
каталог `references/`, который навык загружает по запросу), и
выводят подсказку `git add` для файлов, которые можно закоммитить.
Команды для конкретных платформ, поддерживающие установку на уровне проекта, принимают тот же флаг,
например `graphify claude install --project` или `graphify codex install --project`.

> [!TIP]
> Столкнулись с `command not found`, проблемой `pip` на Mac/Windows, экранированием в PowerShell, использованием `uvx`, странностями PATH в git-хуках или строгим режимом? Смотрите **[Installation](https://docs.graphify.com/installation)** и **[Troubleshooting](https://docs.graphify.com/troubleshooting)**.

<details>
<summary><b>Pick your platform</b> (20+ assistants, click to expand)</summary>

| Платформа | Команда установки |
|----------|----------------|
| Claude Code (Linux/Mac) | `graphify install` |
| Claude Code (Windows) | `graphify install` (определяется автоматически) или `graphify install --platform windows` |
| CodeBuddy | `graphify install --platform codebuddy` |
| Codex | `graphify install --platform codex` (вызывается через `$graphify`) |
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
| Agent Skills (кросс-фреймворк) | `graphify install --platform agents` (алиас `--platform skills`) |
| Kiro IDE/CLI | `graphify kiro install` |
| Pi coding agent | `graphify install --platform pi`, плюс `graphify pi guard install` для нативного стража |
| Cursor | `graphify cursor install` |
| Devin CLI | `graphify devin install` |
| Google Antigravity | `graphify antigravity install` |

Пользователям Codex также нужно указать `multi_agent = true` в разделе `[features]` в `~/.codex/config.toml` для параллельного извлечения. CodeBuddy использует тот же механизм инструмента Agent и хука PreToolUse, что и Claude Code. Factory Droid использует инструмент `Task` для параллельной отправки субагентов. OpenClaw и Aider используют последовательное извлечение (поддержка параллельных агентов на этих платформах пока на ранней стадии). Trae использует инструмент Agent для параллельной отправки субагентов и **не** поддерживает хуки `PreToolUse`, поэтому AGENTS.md является постоянно работающим механизмом.

`--platform agents` (алиас `--platform skills`) нацелен на общие кросс-фреймворковые расположения [Agent-Skills](https://github.com/anthropics/skills): пользовательско-глобальное `~/.agents/skills/` из спецификации (читается `npx skills` и фреймворками, совместимыми со спецификацией) для глобальной установки и `./.agents/skills/` для установки на уровне проекта (`--project`). Простая команда `graphify install` по задумке остаётся одноплатформенной (Claude Code): используйте именованную платформу `agents`, когда хотите, чтобы навык был обнаружим любым фреймворком, читающим `.agents/skills`.

У Pi нет хука `PreToolUse`, поэтому `graphify pi guard install` регистрирует нативное расширение Pi (через собственную команду Pi `pi install <package directory>`), которое запускает установленный `graphify hook-guard` перед вызовами `read`, `grep`, `find` и поисковыми вызовами `bash` в Pi. Решения о свежести/устаревании графа и отказ в индексированном чтении раз за сессию при `GRAPHIFY_HOOK_STRICT=1` исходят из той же политики, поэтому Pi повторяет поведение хуков Claude Code; руководство приходит как управляющее сообщение `<system-reminder source="graphify">`. Требуется Pi 0.58.4 или новее: более ранние версии позволяли управляющему сообщению пропустить остаток пакета параллельных вызовов инструментов. Пакет поставляется внутри установки Graphify, поэтому устанавливайте Graphify постоянно (`uv tool install --python 3.14 graphifyy` или `pipx install graphifyy`, не `uvx`), перезапускайте Pi после установки или обновления и удаляйте его командой `graphify pi guard uninstall`. Инспектируются только локальные файловые цели; хуку нужен `graphify` в абсолютной записи `PATH` вне проекта, он ограничен вызовом в две секунды, 256 КиБ на входе / 64 КиБ на выходе, и отказывает «открыто» (fail open). Тот же пакет также загружается в [Oh My Pi](https://github.com/can1357/oh-my-pi): `omp plugin install "$(graphify pi guard path)"`. Зарегистрированный путь содержит версию Python и venv, поэтому повторно запускайте `graphify pi guard install` после изменения любого из них и удаляйте старую запись командой `pi remove <old path>`.

> Codex использует `$graphify` вместо `/graphify`.

</details>

<details>
<summary><b>Optional extras</b> (install only what you need)</summary>

| Extra | Что добавляет | Установка |
|---|---|---|
| `pdf` | Извлечение из PDF | `uv tool install --python 3.14 "graphifyy[pdf]"` |
| `office` | Поддержка `.docx` и `.xlsx` | `uv tool install --python 3.14 "graphifyy[office]"` |
| `google` | Отрисовка Google Sheets | `uv tool install --python 3.14 "graphifyy[google]"` |
| `video` | Транскрибация видео/аудио (faster-whisper + yt-dlp) | `uv tool install --python 3.14 "graphifyy[video]"` |
| `mcp` | Сервер MCP stdio | `uv tool install --python 3.14 "graphifyy[mcp]"` |
| `neo4j` | Поддержка выгрузки в Neo4j | `uv tool install --python 3.14 "graphifyy[neo4j]"` |
| `falkordb` | Поддержка выгрузки в FalkorDB | `uv tool install --python 3.14 "graphifyy[falkordb]"` |
| `svg` | Экспорт графа в SVG | `uv tool install --python 3.14 "graphifyy[svg]"` |
| `leiden` | Обнаружение сообществ методом Leiden (graspologic на Python < 3.13; нативный бэкенд на 3.13+) | `uv tool install --python 3.14 "graphifyy[leiden]"` |
| `ollama` | Локальный инференс Ollama | `uv tool install --python 3.14 "graphifyy[ollama]"` |
| `openai` | API OpenAI / OpenAI-совместимые | `uv tool install --python 3.14 "graphifyy[openai]"` |
| `gemini` | API Google Gemini | `uv tool install --python 3.14 "graphifyy[gemini]"` |
| `anthropic` | API Anthropic Claude (`--backend claude`, использует `ANTHROPIC_API_KEY`) | `uv tool install --python 3.14 "graphifyy[anthropic]"` |
| `bedrock` | AWS Bedrock (использует IAM, без API-ключа) | `uv tool install --python 3.14 "graphifyy[bedrock]"` |
| `azure` | Azure OpenAI Service (`--backend azure`, использует `AZURE_OPENAI_API_KEY` + `AZURE_OPENAI_ENDPOINT`) | `uv tool install --python 3.14 "graphifyy[openai]"` |
| `sql` | Извлечение SQL-схемы | `uv tool install --python 3.14 "graphifyy[sql]"` |
| `postgres` | Живая интроспекция PostgreSQL (`--postgres DSN`) | `uv tool install --python 3.14 "graphifyy[postgres]"` |
| `dm` | Извлечение AST BYOND DreamMaker `.dm`/`.dme` (может потребоваться C-компилятор + `python3-dev`, если под вашу платформу нет готового wheel) | `uv tool install --python 3.14 "graphifyy[dm]"` |
| `terraform` | Извлечение AST Terraform / HCL `.tf`/`.tfvars`/`.hcl` | `uv tool install --python 3.14 "graphifyy[terraform]"` |
| `pascal` | Извлечение AST Pascal / Delphi `.pas`/`.dpr`/`.dpk`/`.inc` (более точные рёбра `calls`/`inherits`; при отсутствии откатывается к regex-экстрактору) | `uv tool install --python 3.14 "graphifyy[pascal]"` |
| `ocaml` | Извлечение AST OCaml `.ml`/`.mli` | `uv tool install --python 3.14 "graphifyy[ocaml]"` |
| `commonlisp` | Извлечение AST Common Lisp `.lisp`/`.cl`/`.lsp`/`.asd` | `uv tool install --python 3.14 "graphifyy[commonlisp]"` |
| `robot` | Извлечение Robot Framework `.robot`/`.resource` (наборы, тест-кейсы, ключевые слова, рёбра вызовов ключевых слов и импортов ресурсов/библиотек) | `uv tool install --python 3.14 "graphifyy[robot]"` |
| `chinese` | Сегментация китайских запросов (jieba) | `uv tool install --python 3.14 "graphifyy[chinese]"` |
| `all` | Всё вышеперечисленное | `uv tool install --python 3.14 "graphifyy[all]"` |

</details>

---

## Заставьте ассистента всегда использовать граф

Запустите это один раз в вашем проекте после построения графа:

Запустите `graphify <platform> install` один раз в вашем проекте, например `graphify claude install` или `graphify codex install` (либо `graphify install --platform <name>`).

Это записывает небольшой конфигурационный файл, который говорит вашему ассистенту обращаться к графу знаний при вопросах о кодовой базе, предпочитая ограниченные запросы вроде `graphify query "<question>"` чтению полного отчёта или grep-поиску по сырым файлам.

- **Платформы с хуками** (Claude Code, Gemini CLI): хук срабатывает автоматически перед вызовами инструментов поискового типа (а в Claude Code: ещё и перед чтением исходных файлов по одному через инструменты Read/Glob) и подталкивает вашего ассистента к пути через граф.
- **Платформы с файлами инструкций** (Codex, OpenCode, Cursor и др.): постоянные файлы инструкций (`AGENTS.md`, `.cursor/rules/` и т. д.) дают то же самое руководство «сначала запрос».

`GRAPH_REPORT.md` по-прежнему доступен для широкого обзора архитектуры.

Какие именно файлы записывает каждая платформа (`CODEBUDDY.md` + хуки `PreToolUse` у CodeBuddy, `AGENTS.md` у Codex, нативный плагин `.kilo` у Kilo, правило `alwaysApply` у Cursor и так далее) описано в **[Настройка постоянной работы](https://docs.graphify.com/open-source/vibe-coding)**.

Чтобы удалить graphify со всех платформ сразу: `graphify uninstall` (добавьте `--purge`, чтобы также удалить `graphify-out/`). Либо используйте команду для конкретной платформы (например, `graphify claude uninstall`).

### CLI skills or MCP instructions?

Инструкции, устанавливаемые `graphify install`, и те, что поставляются с MCP-подключением Graphify, описывают разные способы запрашивать граф:

| Настройка | Какое руководство использовать | Доступ к запросам |
|---|---|---|
| Локальный CLI и установленный навык ассистента | Инструкции платформы, записанные `graphify install` | Запускайте `graphify query`, `graphify path` и `graphify explain` по локальному графу (`graphify-out/` по умолчанию). |
| Подключённый MCP-сервер Graphify | Инструкции подключения и инструменты, перечисленные этим сервером | Вызывайте перечисленные MCP-инструменты по графу, обслуживаемому этим подключением. Имена и описания инструментов приходят от сервера. |

Оба подхода поощряют ограниченные запросы к графу перед широким поиском по исходникам. Выбирайте те инструкции, которые соответствуют инструментам, к которым ваш ассистент действительно имеет доступ; ни один из этих блоков не устанавливает универсального правила приоритета для файлов инструкций вашего ассистента. Если вы используете обе интеграции, определите, какой граф запрашивает каждая, и выберите основной путь запросов вместо копирования двух безусловных блоков инструкций в `AGENTS.md`.

`graphify install` устанавливает локальную интеграцию с ассистентом; он не устанавливает MCP-подключение. MCP-клиенту не нужно запускать локальные CLI-запросы, чтобы использовать свой подключённый сервер. Локально размещённому серверу по-прежнему нужны собственная установка Graphify и граф, тогда как размещённое подключение может обслуживать граф, которого нет в рабочей директории клиента. Если ожидаемые инструменты отсутствуют, проверьте соответствующую установку CLI или MCP-подключение, а не считайте инструкции другой настройки взаимозаменяемыми.

---

## Подключите агента через MCP

Направьте любого агента с поддержкой MCP на граф Graphify, и он будет запрашивать граф напрямую, вместо того чтобы прочёсывать файлы с помощью grep. Подключитесь к размещённому графу (Graphify Cloud, бесплатный тариф, без карты):

```bash
# Claude Code
claude mcp add --transport http graphify https://api.graphify.com/mcp

# Codex
codex mcp add graphify --url https://api.graphify.com/mcp

# Gemini CLI
gemini extensions install https://github.com/Graphify-Labs/Graphify-gemini-extension
```

[![Install in Gemini CLI](https://img.shields.io/badge/Gemini%20CLI-Install%20extension-4285F4?logo=googlegemini&logoColor=white)](https://github.com/Graphify-Labs/Graphify-gemini-extension)

Предпочитаете остаться локально? Установите stdio-сервер командой `uv tool install --python 3.14 "graphifyy[mcp]"` и запустите `graphify-mcp` по вашему собственному `graph.json`: аккаунт не нужен.

После подключения ваш агент получает эти инструменты:

| Инструмент | Что он делает |
|---|---|
| `query_graph` | Задайте вопрос на естественном языке и получите релевантный подграф |
| `shortest_path` | Проследите, как связаны два узла |
| `get_node` / `get_neighbors` | Найдите узел и то, с чем он связан |
| `get_community` / `god_nodes` | Обнаруженные кластеры и наиболее связанные хабы |
| `get_section` | Прочитайте помеченную область графа |
| `graph_stats` | Размер, языки и разбивка рёбер графа |

Сервер также предоставляет инструменты для PR (`list_prs`, `get_pr_impact`, `triage_prs`), чтобы ваш агент мог проверять пул-реквесты с контекстом графа.

---

## Что содержится в отчёте

`GRAPH_REPORT.md` обобщает наиболее связанные компоненты, подсистемы и ключевые пути для широкого обзора архитектуры. Как строится граф и что он содержит: **[Как работает graphify](https://docs.graphify.com/concepts/architecture)**.

---

## Какие файлы он обрабатывает: ~40 языков

graphify разбирает ~40 языков программирования локально с помощью AST tree-sitter и отображает документацию, PDF, изображения и аудио/видео через необязательный семантический проход. Полный список: **[Поддерживаемые входные данные](https://docs.graphify.com/concepts/supported-inputs)**.

---

## Распространённые команды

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

Смотрите [полный справочник команд](#полный-справочник-команд) ниже.

---

## Игнорирование файлов

graphify учитывает `.gitignore` и поддерживает шаблоны `--exclude` и проектный файл `.graphifyignore`. Подробности: **[Конфигурация](https://docs.graphify.com/reference/configuration)**.


## Конфигурация проекта

Создайте `.graphifyrc` в корне сканирования для настроек, которые относятся к проекту, а не к одному запуску. По одному `key=value` на строку; строки, начинающиеся с `#`, являются комментариями.

**Неоднозначные расширения.** Некоторые расширения означают разные языки в разных проектах: `.inc` это PHP на pfSense, Pascal в дереве Delphi, SQL или ассемблер в других местах; `.h` это C или C++; `.m` это Objective-C или MATLAB. graphify вынужден выбрать один глобальный вариант по умолчанию, и когда он выбирает неверно, файл не падает с ошибкой: он разбирается как не тот язык и даёт горстку случайных узлов, поэтому граф выглядит заполненным, в то время как реальные символы отсутствуют. Объявите, что означает расширение в вашем репозитории:

```
# .graphifyrc
# A language name:
language.inc=php
# Or an extension graphify already knows:
language.tpl=.ts
# Baked into the git hooks (see Team setup):
viz_node_limit=0
```

Объявление проходит через классификацию, выбор экстрактора, грамматику и разрешение, импорты, `graphify watch` и кэш AST (файл, повторно разобранный под другим языком, никогда не переиспользует старую запись), и тот же `.graphifyrc` читается `extract`, `update`, хуками, MCP-сервером и навыком `/graphify`. Опечатка один раз сообщается в stderr, и сканирование продолжается с настройками по умолчанию. Как объявления взаимодействуют с кэшированием, инкрементальными пересборками и разрешением импортов: **[Конфигурация](https://docs.graphify.com/reference/configuration)**.

---

## Настройка для команды

Закоммитьте или поделитесь графом, чтобы вся ваша команда запрашивала один и тот же контекст, и проверяйте пул-реквесты с контекстом графа. Смотрите **[Поделитесь контекстом с командой](https://docs.graphify.com/guides/team-workflows)** и **[Проверка пул-реквестов](https://docs.graphify.com/guides/pull-requests)**.

---

## Использование графа напрямую

Помимо вашего ИИ-ассистента, запрашивайте `graph.json` прямо из CLI с помощью `graphify query`, `graphify path` и `graphify explain`. Имя, совпадающее с несколькими узлами, отклоняется с перечислением кандидатов, а не угадывается. Скрипты могут считать результат из кода выхода: `0` ответ, `3` неоднозначное имя, `4` нет подходящего узла. Смотрите **[Как задавать графу более качественные вопросы](https://docs.graphify.com/guides/querying)** и **[справочник по запросам](https://docs.graphify.com/reference/query)**.

---

## Переменные окружения

Бэкенды, API-ключи, поведение хуков и тонкая настройка управляются переменными окружения. Полная таблица: **[Конфигурация](https://docs.graphify.com/reference/configuration)**.

---

## Конфиденциальность

- **Файлы кода**: обрабатываются локально через tree-sitter. Ничего не покидает вашу машину. Корпус, состоящий только из кода, не требует API-ключа: `graphify extract` работает полностью офлайн. На смешанном репозитории добавьте `--code-only`, чтобы проиндексировать только код и пропустить документацию/PDF/изображения, которым иначе потребовался бы LLM.
- **Видео / аудио**: транскрибируется локально с помощью faster-whisper. Ничего не покидает вашу машину.
- **Документация, PDF, изображения**: отправляются вашему ИИ-ассистенту для семантического извлечения (через навык `/graphify`, используя ту модель, на которой работает ваша сессия IDE). Безголовый `graphify extract` требует `GEMINI_API_KEY` / `GOOGLE_API_KEY` (Gemini), `MOONSHOT_API_KEY` (Kimi), `ANTHROPIC_API_KEY` (Claude), `OPENAI_API_KEY` (OpenAI), `DEEPSEEK_API_KEY` (DeepSeek), запущенного экземпляра Ollama (`OLLAMA_BASE_URL`), учётных данных AWS через стандартную цепочку провайдеров (Bedrock: API-ключ не нужен, используется IAM) или бинарника `claude` CLI (Claude Code: API-ключ не нужен, используется ваша подписка Claude). Флаг `--dedup-llm` использует тот же ключ.
- **Резидентность данных**: `graphify extract` автоматически определяет, какого провайдера использовать, по тому, какой API-ключ установлен (приоритет: Gemini → Kimi → Claude → OpenAI → DeepSeek → Azure → Bedrock → Ollama). Для кода с требованиями к резидентности данных используйте `--backend ollama` (полностью локально) или передавайте явный флаг `--backend`. Kimi (`MOONSHOT_API_KEY`) направляет на серверы Moonshot AI в Китае.
- **Нет телеметрии**, нет отслеживания использования, нет аналитики.
- **Журналирование запросов**: каждый вызов `graphify query`, `graphify path`, `graphify explain` и MCP `query_graph` записывается в `~/.cache/graphify-queries.log` в формате JSON Lines (метка времени, вопрос, корпус, возвращённые узлы, длительность). Полные ответы с подграфами по умолчанию **не** сохраняются. Установите `GRAPHIFY_QUERY_LOG_DISABLE=1`, чтобы отказаться, или `GRAPHIFY_QUERY_LOG=/dev/null`, чтобы заглушить без отключения кода.

---

## Устранение неполадок

Распространённые проблемы установки и извлечения и способы их решения: **[Устранение неполадок](https://docs.graphify.com/troubleshooting)**.

---

## Полный справочник команд

Каждая команда и флаг с примерами: **[Справочник CLI](https://docs.graphify.com/reference/overview)**.

---

## Узнать больше

- [docs.graphify.com](https://docs.graphify.com): полная документация: руководства, справочник команд и интеграции
- [Как это работает](../how-it-works.md): конвейер извлечения, обнаружение сообществ, оценка уверенности, бенчмарки
- [ARCHITECTURE.md](../../ARCHITECTURE.md): разбивка по модулям, как добавить язык
- [Необязательные интеграции](../docker-mcp-sqlite.md): Docker MCP Toolkit + SQLite
- [The Memory Layer](https://safishamsi.gumroad.com/l/qetvlo): книга об идеях, лежащих в основе graphify, об архитектуре от начала до конца

---

## Graphify Cloud

[**Graphify Cloud**](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss): это постоянно работающий слой, построенный поверх graphify. Вместо графа, который вы пересобираете по требованию для каждой папки, он поддерживает один живой граф на протяжении всего вашего жизненного цикла разработки ПО:

- **На 80% меньше токенов**: постоянно работающая память означает, что ваши агенты перестают заново перечитывать и заново объяснять кодовую базу в каждой сессии.
- **Монорепозиторий и межрепозиторные связи**: один связный граф по всем сервисам и репозиториям, а не граф на каждую папку.
- **Формальная верификация**: проверяйте архитектурные и зависимостные инварианты по живому графу.
- **Код-ревью с обзором вашего SDLC с высоты птичьего полёта**: видите, как изменение прокатывается по всей системе, прежде чем выполнить слияние.
- **Коннекторы SDLC**: подключайте Sentry, Jira и другие, чтобы инциденты, тикеты и код жили в одном графе.
- **Постоянно работает**: непрерывно обновляется в фоновом режиме по коду, документации и встречам.

**[Начните бесплатно, без карты &rarr;](https://app.graphify.com/signup?utm_source=github&utm_medium=readme&utm_campaign=oss)**

---

## Участие в разработке

Вклад приветствуется. Смотрите **[CONTRIBUTING.md](../../CONTRIBUTING.md)** для настройки среды разработки, команд тестирования и паритета с CI, рабочего процесса git и того, что делает вклад сильным (проработанные примеры и отчёты об ошибках извлечения наиболее полезны). Архитектура и как добавить язык: [ARCHITECTURE.md](../../ARCHITECTURE.md).

Впервые здесь? Поздоровайтесь в [Discord](https://discord.gg/graphify) или в [GitHub Discussions](https://github.com/Graphify-Labs/graphify/discussions).

---

## Участники

<a href="https://github.com/Graphify-Labs/graphify/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=Graphify-Labs/graphify" alt="graphify contributors" />
</a>

Сделано с [contrib.rocks](https://contrib.rocks).

---

## Переводы

README доступен на 32 языках. Используйте переключатель языков вверху этого файла, чтобы прочитать его на своём, или просмотрите [`docs/translations/`](./). Чтобы улучшить перевод или добавить новый, откройте пул-реквест к соответствующему файлу там.

---

## Разработка на основе graphify

Создаёте что-то в экосистеме graphify? Это приветствуется. Если в названии вашего проекта используется «graphify» (например, `graphify-dashboard` или `graphify-action`), пожалуйста, добавьте в ваш README короткую пометку, разъясняющую, что проект создан сообществом и не аффилирован с Graphify Labs и не одобрен ею. «graphify» и логотип graphify являются знаками Graphify Labs; пожалуйста, не используйте их так, чтобы это подразумевало официальный статус.

---

## Сообщество и ссылки

<p align="center">
  <a href="https://graphify.com"><img src="https://img.shields.io/badge/Website-graphify.com-4c1?style=flat&logo=googlechrome&logoColor=white" alt="Website"/></a>
  <a href="https://discord.gg/graphify"><img src="https://img.shields.io/badge/Discord-Join-5865F2?style=flat&logo=discord&logoColor=white" alt="Discord"/></a>
  <a href="https://x.com/graphify"><img src="https://img.shields.io/badge/X-graphify-000000?logo=x&logoColor=white" alt="X"/></a>
  <a href="https://www.youtube.com/@graphifylabs"><img src="https://img.shields.io/badge/YouTube-Graphify%20Labs-FF0000?style=flat&logo=youtube&logoColor=white" alt="YouTube"/></a>
  <a href="https://github.com/sponsors/safishamsi"><img src="https://img.shields.io/badge/sponsor-safishamsi-ea4aaa?logo=github-sponsors" alt="Sponsor"/></a>
  <a href="https://safishamsi.gumroad.com/l/qetvlo"><img src="https://img.shields.io/badge/Book-The%20Memory%20Layer-2ea44f?style=flat&logo=gitbook&logoColor=white" alt="The Memory Layer"/></a>
</p>
