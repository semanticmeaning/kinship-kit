# Карта кода

Для автора и агентов: где что лежит и куда смотреть при типовых правках. Подробности устройства данных —
`docs/ARCHITECTURE.md`, процесс разработки — `docs/DEVELOPMENT.md`.

## Как устроено

```
реестры CSV в папке дела (registry/*.csv, case.json, journal.jsonl, sources/)
        │  store.py — Case: чтение, проверка схемы, блокировка, транзакции, журнал
        ├──► audit.py, status.py, workflow.py — проверка, состояние, следующий шаг, задачи, ревью
        ├──► exchange.py, gedcom.py, index.py — экспорт/импорт, резервная копия, GEDCOM, поиск
        └──► publish.py — публикационный набор (кто скрыт, проверка утечек)
                 └──► tree_data.py → tree.json ──► site.py + web/index.html — сайт-схема
команда kin: kin.py → cli.py (+ cli_workflow, cli_exchange, cli_services) → функции модулей выше
MCP-сервер: mcp_server.py → тот же kin отдельным процессом (белый список команд)
```

Главное правило: **источник истины — только реестры CSV**. Всё остальное (`publish/`, `site/`, `.kin/index.sqlite`)
производное и пересобирается.

## Модули `skills/kinship-kit/kin/`

| Модуль | Строк | Что делает |
|---|---|---|
| `store.py` | 430 | `Case`: реестры, ID, проверка полей по `schema.json`, блокировка `.kin/write.lock`, `transaction()`, журнал. Начинать чтение отсюда |
| `schema.json` | — | Схема реестров: поля, словари значений, префиксы ID. Старые версии — `schemas/v<N>.json` |
| `migrations.py` | 130 | `kin migrate`: перевод дела со схемы N на N+1 с резервной копией |
| `edtf.py` | 100 | Неполные даты (`1885`, `1855~`, `1890/1905`) |
| `audit.py` | 260 | `kin audit`: правила по разделам 1–8 (схема, источники, слияния, утверждения, противоречия, связи, упоминания, гипотезы и задачи, ревью) и эвристики согласованности (`_consistency`, раздел 5а) |
| `status.py` | 130 | `kin status`: состояние исследования из данных |
| `person_search.py` | 130 | Персональные поиски для private из T/H/S/Q: связи с людьми, метки задач, история и фильтр скрытых участников |
| `familysearch_fragments.py` | 196 | Локальные JSON-наблюдения FamilySearch → шаблоны имён/текста, кандидаты/локаторы и неполный охват для search import |
| `search_leads.py` | 296 | `search import`: локальные manual/FamilySearch/GWAR → выдача/A, карточки/A, охват/S; дедупликация, транзакция, без P/M/C/R |
| `workflow.py` | 540 | Задачи (`TRANSITIONS`, `task_gate`, `rank_tasks`), гипотезы, защита от повторных поисков (`guard_search`), ревью (`checklist`, `submit_review`, `review_ok`), `next_summary` |
| `publish.py` | 320 | Кто виден (`person_visible`), публикационный набор (`build`), слова-запреты (`forbidden_terms`), проверка и замена утечек |
| `tree_data.py` | 500 | `tree.json` для страницы: колена, семьи, линии, уровни доказанности, файлы документов, рассказы, портреты, рамки версий (`site.versions`) |
| `site.py` | 330 | `kin site build/serve`: сборка, перевод страницы, иконки и шрифт, повторная проверка утечек, проверка раскладки в headless Chrome (`check_layout`, `layout_probe`) |
| `web/index.html` | 2210 | Сама страница-схема (HTML+CSS+JS одним файлом) со встроенной самопроверкой (`?check=1`, `?pcheck=1`). `web/i18n-en.json` — английские подписи, `web/fonts/` — шрифт Inter (OFL) |
| `exchange.py` | 270 | Собственный экспорт/импорт без потерь, `backup`/`restore` |
| `gedcom.py` | 520 | GEDCOM 5.5.1 экспорт/импорт |
| `index.py` | 110 | SQLite-индекс и `kin find` |
| `feedback.py` | 245 | Форма «сведения семьи»: служба, черновики, решение исследователя |
| `downloaders.py` | 180 | Сборка скрипта-скачивателя (ядро + адаптер) и импорт выгрузки |
| `updates.py` | 130 | `kin upgrade check/apply` по меткам `vX.Y.Z` на GitHub |
| `mcp_server.py` | 225 | MCP (stdio), белый список `ALLOWED`, ограничения путей |
| `i18n.py` | 135 | Подписи CLI на английском: `t()` — точное совпадение по `PHRASES` |
| `cli.py` | 770 | Парсер (`build_parser`) и основные команды: источники, люди, утверждения, `add/update/show/list`, `audit`, `publish`, `site`, `doctor` |
| `cli_workflow.py` | 645 | Команды процесса: `setup`, `migrate`, `next`, `history`, `task`, `hypothesis`, `search`, `review`, `request`, `agents`, `site publish/theme`, `hooks` |
| `cli_exchange.py` | 155 | `export/import`, `backup/restore`, `gedcom`, `downloader`, `source import-download` |
| `cli_services.py` | 115 | `index/find`, `mcp`, `feedback`, `upgrade` |

Рядом с пакетом (`skills/kinship-kit/`): `SKILL.md` — методика для агента; `references/` — справочники по архивам
и правилам; `roles/` — роли агентов; `templates/tasks/` — шаблоны заданий; `downloaders/` — ядро и адаптеры
скачивателей; `kin.py` — запуск без установки.

## Типовые правки — куда смотреть

**Добавить или изменить поле реестра.** `schema.json` → новая версия схемы и миграция (рецепт — `docs/DEVELOPMENT.md`,
«Изменение схемы данных»). Если поле вводится с командной строки — карта ключей в `cli.py` (`*_MAP`, `_opts`).

**Новое правило аудита.** `audit.py`, функция `run`: выбрать раздел по номеру в комментарии, добавить в `errors`
или `warnings`. Тест — `tests/test_core.py`.

**Новая команда `kin`.** Парсер — в `add_commands` подходящего `cli_*.py` (или `build_parser` в `cli.py`),
логика — в доменном модуле, не в CLI. Через MCP новая команда **закрыта**, пока её не добавить в `ALLOWED`
(`mcp_server.py`) — добавлять, только если она пишет внутрь дела. Подписи через `t()` — с переводом в `i18n.py`.

**Вид сайта.** `web/index.html`. Поменяли русскую подпись — обновите пару в `web/i18n-en.json`
(тест `TestSiteLanguages`). Свои правки дела без изменения набора — `kin site theme` (`theme/custom.css` или
своя копия страницы).

**Ближайшая семья при выборе.** `web/index.html`: `selectionFamily`, `computeVisible`, `select`/`focusPerson`,
`focusSet`, приоритет именных сиблингов в `layout`. Только исходные опубликованные связи, без синтетической
родительской цепочки; фильтры режима сохраняются. Реальные pointer/panel/hash-сценарии — `test_selection_family.py`.

**Что попадает на сайт.** `tree_data.py` (поля `tree.json`) — но только из того, что пропустил `publish.py`.

**Поиск конкретного человека.** `person_search.py`, вызов только из private-ветки `publish.build`;
`tree_data.py` передаёт поле и учитывает T/H/S/Q/V в версии. Плашки/панель — `web/index.html`,
регрессии и реальные RU/EN-карточки — `test_person_search.py`. Стабильные признаки действительности
ревью также входят в `site_publish.input_digest`; сырой журнал не хешируется. Правило — `docs/deploy.md`.

**Точные страницы и подписи к документам.** `document_links.py`: проверка `site.document_links` и выбор привязок
для C/R; `tree_data.py`: после фильтра профиля. Галерея — `web/index.html`, тесты — `test_document_links.py`.
`document_links.pdf_pages` — необязательный pdfinfo и проверка границ в общем валидаторе.
`document_diagnostics.py` — отчёты registry/published, ручные CSV-категории, сравнение; CLI в `cli_workflow.py`.
`test_document_diagnostics.py` проверяет границы страниц/экспорта, приватность и отсутствие записи в дело.

**Основания пары версий личности.** `identity_versions.py`: строгая проверка `site.identity_versions`, существующего C
и адресных документов через `document_links.parse_entries`; `tree_data.py`: выбор после фильтра публикации,
общие основания на 3+ людей не выдаются за адресные. Панель — `web/index.html`, тесты — `test_identity_versions.py`.

**Выкладка сайта.** `site_publish.py`: отдельные папки сборки и выкладки, отпечаток входов, блокировка цели,
закрытие устаревшей версии, замена всей папки и допустимый откат. `site.py`: `build_into`, `validate`.

**Кто скрыт и что считается утечкой.** `publish.py`: `person_visible`, `forbidden_terms`, `check_leaks_text`.
Сборка сайта проверяет утечки ещё раз по всем файлам (`site.build`) и при находке удаляет сборку.

**Порядок `kin next`, правила задач.** `workflow.py`: `rank_tasks`, `task_gate` (согласие, лимит попыток), `TRANSITIONS`.

**Когда нужно ревью и что в чек-листе.** `workflow.py`: `requires_review`, `checklist`, `review_ok`; правила — `docs/REVIEW.md`.

**Новый архив для скачивателя.** `skills/kinship-kit/downloaders/adapters/<id>.js` по образцу соседних;
методика — `references/downloaders.md`; тест сборки — `tests/test_downloaders.py` (проверяет все адаптеры).

**Роль агента или шаблон задания.** `roles/*.md`, `templates/tasks/*.md`; раскладка — `kin agents install`.

**Приёмка результата, пауза, платный шаг.** `references/research-results.md`; объединённое обращение —
`references/correspondence.md`, шаблон `templates/tasks/archive-request.md`.

**Справочник по архивам региона.** `references/*.md` — без изменений кода.

**Выпуск версии.** Версия в трёх местах: `kin/__init__.py`, `SKILL.md`, `pyproject.toml` (сверяет тест);
запись в `CHANGELOG.md`; `sh tools/check.sh` (смотреть код выхода); метка `vX.Y.Z`. Опубликованные метки не переносить.

## Тесты `tests/`

| Файл | Что проверяет |
|---|---|
| `helpers.py` | Общее: `run` (kin отдельным процессом), `Base` (временное дело), демо-дело |
| `test_core.py` | Даты, хранилище, доказательность, публикация и приватность, блокировка и откат, `doctor`, демо |
| `test_workflow.py` | `setup`, миграции, задачи и `next`, повторные поиски, ревью, решения человека, публикация сайта |
| `test_exchange.py` | Экспорт/импорт, резервная копия, GEDCOM |
| `test_site.py` | Выбор публикации, `tree.json`, документы, иконки, языки, рассказы, портреты, рамки версий, раскладка в Chrome |
| `test_site_publish.py` | Сбои сборки/копирования/замены/отката, отзыв разрешений, сухой запуск, чужие файлы, пути и блокировка цели |
| `test_fact_evidence.py` | Роли и значения полей рождения, основания окончания брака, публичный экспорт и реальные знаки в Chrome |
| `test_services.py` | Поиск, MCP (белый список), сведения семьи, обновления, переводы подписей, Python 3.10 |
| `test_downloaders.py` | Сборка всех адаптеров, ядро в настоящем браузере (Chrome через node, если есть) |

Большинство тестов запускает `kin` отдельным процессом — так проверяется то же, что видит пользователь.

## Неочевидное

- `kin.py` лежит рядом с пакетом `kin/` — поэтому версия в `pyproject.toml` записана явно, а установка — только `pipx install -e`.
- Перевод CLI и страницы — по **точному** совпадению русской строки; за полнотой следят тесты `TestTranslations` и `TestSiteLanguages`.
- Реестры меняются только через `Case` (блокировка + журнал). Ручная правка CSV обходит журнал — аудит это заметит не всегда.
- ID последовательные: дело на нескольких машинах — пишет один клон за раз (`docs/ARCHITECTURE.md`, раздел 7).
- `ruff` закреплён на версии в `.github/workflows/check.yml`; обновлять осознанно.
- `tools/check_repo.py` и личный стоп-лист (`~/.config/kinship-kit/denylist.txt`) не дают реальным фамилиям попасть в набор.


**Неизвестный родитель и косвенное родство.** `relation_roles.py`: явные участники/степень существующего C,
проверка родительского basis и слабейшего уровня; `tree_data.py`: только опубликованные основания, колена.
`web/index.html`: `derivedEdge`, `buildParentPaths`/`rebuildParentPaths`, `parentSlot`, `parentDropLevel`,
панель исходной связи. `test_parent_paths.py`: синтетические цепи, разные порядки, режимы, отсутствие именных
догадок, фильтры публикации. Конфигурация — `docs/deploy.md`, «Неизвестные родители и точная степень родства».


**Варианты рождения и роли мест.** `birth_context.py`: общая проверка `subjects`, настройка `site.birth_context`,
производные `b.options` (без оценки — `birth_options`), `birth_places`/`ages` из опубликованных C. `tree_data.py`: подключение к экспорту;
`audit.py`: проверка аннотаций. `web/index.html`: timeline с отдельными основаниями и ограничением режима.
`test_birth_context.py`: варианты, родительские роли, возраст/место, фильтры, реальный переход к C и PDF.


**Браки: конфликты и принятые косвенные выводы.** `marriages.py`: load валидирует R/P/C/A и порядок; build
дополняет только безопасные экспортированные основания после tree_data._marriage_endings. `audit.py`: общая
проверка. `web/index.html`: marriageInfoHTML, marriageEnd и пересчёт по режиму; переводы в i18n-en.json.
Тесты — test_marriages.py (настройки, приватность, неизменность, настоящий Chrome RU/EN), прежние
test_fact_evidence.py продолжают защищать правила прямых окончаний.


**Методика и региональные маршруты.** `skills/kinship-kit/references/README.md` — индекс и native CLI-пример;
`reference-verification.md` — снимок, атрибуция, исходные SHA-256 и границы актуализации девяти дополнений 0.8.14.
Это документы; FamilySearch/региональные MCP не являются новыми реализованными коннекторами kin.

**Импорт поисковых наводок.** `search_leads.py`, CLI — `cli_workflow.cmd_search_import`; форматы и ограничения —
`references/search-import.md`. MCP проверяет путь входного JSON в `mcp_server.Server._blocked`.
Регрессии: `test_search_leads.py` — точный повтор, неполный охват, rollback, параллельность, ограничения доступа/публикации.

**Поиск в сохранённых фрагментах FamilySearch.** `familysearch_fragments.py`, CLI —
`cli_workflow.cmd_search_familysearch`; MCP проверяет каждый фрагмент и config.
`test_familysearch_fragments.py` — pipeline к импорту, локальные ID, все локаторы, конфликты,
охват/пустые страницы, отсутствие перезаписи, стабильность и границы доступа.

## Дополнения 0.8.17

- `full_audit.py` / `references/full-audit.md`: подготовка приватного прогона и предварительная версия метода.
- `document_index.py`: выбор M/A и адресные локаторы; `place_map.py`: явные C/P/L/координаты/перемещения.
- `web/explore.*`, `explore-text.json`, `land.json`: указатель/карта и локальная подложка, общий экспорт tree.json.
- `site_check.py`, `web/check-site.js`, `layoutMetrics` в основном шаблоне: реальный браузер, галереи и матрица.
- `tests/test_audit_site_transfer.py`: регрессии новых команд, приватности, доказательности и браузерных действий.
- `docs/TRANSFER_STATUS.md`: состояние сверки и границы переносов; `references/site-explore.md`: настройки/проверки.

## GWAR (0.8.18)

`gwar.py` — checkpoint/поиск/выбранные страницы/offline-сравнение, `gwar_http.py` — bounded transport;
`kin/ca/` — public certificates scoped к GWAR. CLI — `cmd_search_gwar` / parser в cli_workflow,
MCP input bounds — mcp_server. `tests/test_gwar.py` — синтетические регрессии; методика — ww1-search.md.
