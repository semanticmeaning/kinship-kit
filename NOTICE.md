# Атрибуция / Attribution

Навык `skills/kinship-kit` (методика, правила доказательности) и справочники `skills/kinship-kit/references/`
основаны на навыке **ex-ussr-kinship-research** v1.11.0 — https://github.com/DenisSergeevitch/ex-ussr-kinship-research,
© 2026 Denis Shiryaev, лицензия MIT. Текст лицензии исходника сохранён в `LICENSE`.

Изменения kinship-kit: CLI `kin` вместо скриптов исходника, реестры упоминаний, мест, гипотез и задач,
журнал отрицательных поисков, публикационный набор с фильтром приватности, сайт-схема.

Раздел «Возобновление дела» в `references/research-coordination.md` выборочно адаптирован из версии 1.46.0
того же навыка (MIT, © 2026 Denis Shiryaev). Это не полная синхронизация всех справочников с этой версией.

В 0.8.14 также выборочно адаптированы девять справочников снимка 1.46.0: metric-books-scans,
government-portals, russia-records-access, relatives-interview, armenia-south-caucasus, germany-forced-labour,
orenburg-chelyabinsk-verkhneuralsk, regional-routes-mari-pavlodar-uzbekistan и familysearch-mcp.
Реестры и команды заменены на модель kin; внешние маршруты/ограничения проверены отдельно.
Список файлов, SHA-256 исходников и границы новой проверки — `references/reference-verification.md` внутри навыка.
Авторство и MIT сохранены; полная синхронизация с 1.46.0 или текущей версией upstream не заявляется.

Локальный импорт поисковых находок (`kin/search_leads.py`, `references/search-import.md`) в 0.8.15
выборочно адаптирован из `scripts/register_search.py` снимка 1.46.0 того же навыка (MIT, © 2026 Denis Shiryaev).
Исходный SHA-256: `f1c13f9256ed3ab785018fa98abfd3f645c02a6b280fb7529d8e9f807f7cbc0f`.
Сохранены идеи снимков-наводок, учёта охвата и повторного использования карточек; запись/откат и поля — native kin.
Исходные клиенты сетевого поиска этим переносом не включены.

Локальный анализатор `kin/familysearch_fragments.py` в 0.8.16 выборочно адаптирован из
`scripts/familysearch.py` и `scripts/familysearch_browser.py` снимка 1.46.0 того же навыка (MIT, © 2026 Denis Shiryaev).
SHA-256 исходников: `33f4d1d17ae362a31710d485489a28edcc88457c81628e60349465f4a6bc4be0` и
`9818dc7d3b8b3ce345c91346805895bce6ef7fd6f06ec6bb469db58ba4622f27` соответственно.
Сохранены наблюдаемые тексты/индексные имена и ограниченный охват; адаптированы CLI/MCP, локальные ID,
сохранение всех локаторов дублирующейся карточки и детерминированный вывод. Сетевой доступ не включён.

Правила оценки результата и подготовки платного шага (`references/research-results.md`) выборочно адаптированы
из [agentic-genealogy](https://github.com/kravtsovd/agentic-genealogy), commit
`5558e99dcd306374647e0c7865882dd87f59ed16`, документы `docs/02-how-an-agent-misleads-you.md` и `docs/07-economics.md`.
© 2026 Daniel Kravtsov and contributors, MIT; полный текст лицензии — `skills/kinship-kit/licenses/agentic-genealogy-MIT.txt`.
Используются форматы и правила решений kinship-kit; другие части исходного проекта не включены.

Иконки пола на карточках сайта-схемы (`skills/kinship-kit/kin/web/icons/`): kareemovic2000, Noun Project, лицензия CC BY 3.0
(указано в легенде сайта).

Шрифт сайта-схемы Inter (`skills/kinship-kit/kin/web/fonts/`): © 2016 The Inter Project Authors, лицензия
SIL Open Font License 1.1 (текст — `fonts/OFL.txt`, копируется в каждую сборку сайта). Файлы — подмножества Google Fonts, без изменений.

Демонстрационное дело (`examples/demo`) полностью вымышлено: люди, места, архивы и шифры не существуют.

Подложка карты Natural Earth 1:110m: public domain, условия — https://www.naturalearthdata.com/about/terms-of-use/.
Снимок `nvkelso/natural-earth-vector` commit `ca96624a56bd078437bca8184e78163e5039ad19`,
`geojson/ne_110m_land.geojson`. Оставлены внешние контуры, координаты округлены до трёх знаков.
Происхождение, контрольные суммы и изменения — `skills/kinship-kit/licenses/natural-earth.md`.

Помощник GWAR в 0.8.18 (`kin/gwar.py`, `kin/gwar_http.py`) выборочно адаптирован из `scripts/gwar.py`
и `scripts/research_common.py` снимка ex-ussr-kinship-research 1.46.0 (MIT, © 2026 Denis Shiryaev).
SHA-256: `64d1058f9c3de3d5bb5921280d368a42a092347023b342c30768da0a4f48f9a0` и
`8c6d25a5f795316ca9baf80aa624c6b5eb980813416c98d3bb019eab459af7eb`.
Public CA certificates, их происхождение и DER-хеши — `skills/kinship-kit/kin/ca/README.md`.
