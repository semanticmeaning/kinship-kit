# Справочники навыка kinship-kit

Методические справочники взяты из навыка [ex-ussr-kinship-research](https://github.com/DenisSergeevitch/ex-ussr-kinship-research)
v1.11.0 (MIT, © 2026 Denis Shiryaev) и адаптированы. Лицензия с указанием авторства — `../LICENSE`
(копия `LICENSE` репозитория, входит в установку навыка); [атрибуция](https://github.com/semanticmeaning/kinship-kit/blob/main/NOTICE.md).

Раздел «Возобновление дела» в `research-coordination.md` выборочно обновлён по версии 1.46.0 этого навыка;
остальные справочники не объявляются полностью синхронизированными с 1.46.0.
В 0.8.14 добавлены девять выборочных адаптаций снимка 1.46.0. Состав, происхождение и проверенные/непроверенные
внешние сведения — [reference-verification.md](reference-verification.md); остальные материалы этим обновлением
не объявляются синхронизированными. Наличие описания коннектора не означает его установки или авторизации.
`research-results.md` — отдельная адаптация идей agentic-genealogy с привязкой к полям `kin`;
источники и лицензия указаны в самом документе и в атрибуции выше. Оба текста лицензий входят в копию навыка.

## Соответствие исходному навыку

| В исходнике | В kinship-kit |
|---|---|
| `artifact-register.csv` | `registry/artifacts.csv` (`kin source add`) |
| `person-register.csv` | `registry/persons.csv` (`kin person add`) + `registry/mentions.csv` — запись о человеке в источнике отдельно от личности |
| `claims-register.csv` | `registry/claims.csv` (`kin claim add`); конкурирующие версии — `competing_claim_ids` |
| `relationship-register.csv` | `registry/relationships.csv` (`kin rel add`) |
| `search-log.csv` | `registry/searches.csv` (`kin add searches`) — с полями для отрицательных результатов |
| `research-state.md` (очередь) | `registry/hypotheses.csv`, `registry/tasks.csv`; состояние — `kin status` |
| `audit_evidence.py` | `kin audit` |
| `init_case.py` | `kin init` |
| `hash_artifact.py` | `kin source add` (sha256 автоматически) |
| `register_search.py` | `kin search import` — локальные выдачи manual/FamilySearch/GWAR; [форматы, охват и повторы](search-import.md) |
| `familysearch.py`, `familysearch_browser.py` | `kin search familysearch` — [локальный поиск по фрагментам](familysearch-fragments.md), без сети |
| `gwar.py` | `kin search gwar access/search/volost/page/places/surnames` (0.8.18); методика и ограничения — ww1-search.md |
| `build_pdf.py`, `scan_montage.py` | **ещё не перенесены** — упоминания `scripts/…` относятся к исходному навыку |

## Что где читать

| Файл | Когда |
|---|---|
| `evidence-protocol.md` | Оценка источника, независимость, статусы утверждений |
| `source-strategy.md`, `seed-sources.md` | Выбор источников по периоду и региону |
| `ex-ussr-locale-guide.md` | Имена, отчества, старая орфография, административное деление |
| `privacy-and-safety.md` | Живые люди, согласие, передача данных |
| `correspondence.md` | Запросы в архивы и библиотеки |
| `search-result-validation.md` | Проверка найденной записи |
| `ww1-search.md`, `chechnya-deportation.md`, `bessarabia-moldova.md`, `habsburg-galicia-bukovina.md` | Специальные направления |
| `photo-search.md`, `familysearch-indexes.md`, `browser-and-captcha.md` | Инструменты и сайты |
| `downloaders.md` | Выгрузка сканов из онлайн-просмотрщиков архивов: готовые адаптеры, новый сайт, правила |
| `field-lessons.md`, `research-coordination.md` | Практика и работа нескольких исполнителей |
| `research-results.md` | Ожидаемый и фактический результат, пауза/возобновление, обоснование платного шага |
| [metric-books-scans.md](metric-books-scans.md) | Точечное чтение метрической записи, охват книги, нечитаемое и обработанные копии |
| [government-portals.md](government-portals.md) | Выбор официальной услуги, заявителя и способа получения документа |
| [russia-records-access.md](russia-records-access.md) | ЗАГС, репрессии/реабилитация, доступ к делам и захоронения |
| [relatives-interview.md](relatives-interview.md) | Открытые вопросы, происхождение рассказа, согласие и фиксация ответа |
| [armenia-south-caucasus.md](armenia-south-caucasus.md) | Имена/общины, историческая юрисдикция и хранители Южного Кавказа |
| [germany-forced-labour.md](germany-forced-labour.md) | Arolsen, немецкие актовые книги, угон, перемещение и фильтрация |
| [orenburg-chelyabinsk-verkhneuralsk.md](orenburg-chelyabinsk-verkhneuralsk.md) | Войсковые/гражданские маршруты Южного Урала и происхождение индексов |
| [regional-routes-mari-pavlodar-uzbekistan.md](regional-routes-mari-pavlodar-uzbekistan.md) | Региональные каталоги, кадровые документы и эвакуация |
| [familysearch-mcp.md](familysearch-mcp.md) | Проверка реально подключённых инструментов, scope, запись и сверка результата |

## Фиксация результата в kin

Новые справочники используют `registry/…` и CLI kin. Локальная регистрация выдачи — [search-import.md](search-import.md). Старые `audit_evidence.py`, `register_search.py`,
`familysearch.py` и названия прежних CSV не являются установленными командами этого набора.
Чтение артефакта, разрешение личности, подтверждение родства и запись в удалённое древо — отдельные действия.

Пример выполняется внутри отдельного синтетического дела. `inbox/excerpt.txt` — заранее созданная учебная
выписка с пометкой `[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ]`, а не материал реальной семьи:

```bash
kin source add inbox/excerpt.txt --title "[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Выписка" --kind document-image --provenance "Учебная выписка, создана для примера" --json
kin add searches --set date=2026-12-28 --set "source=Учебный материал" --set "query=Просмотрена предоставленная выписка" --set result=partial --set "source_limits=Охват исходной книги неизвестен" --set "allowed_conclusions=Прочитана только предоставленная выписка" --set "disallowed_conclusions=Нельзя исключать другие записи в книге" --json
kin audit --json
```

Для устного рассказа используйте kind `family-oral` и разрешённые сведения об информанте/дате в provenance.
Неизвестный охват нельзя превращать в полный отрицательный поиск. Длительная работа отражается в существующих
T/S/Q; состав и поля реестров смотрите через `kin schema <реестр>`. `kin audit` проверяет локальную структуру
и доказательность по правилам набора, но не подтверждает чтение источника или правильность удалённой операции.
