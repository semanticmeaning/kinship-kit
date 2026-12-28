"""Локальные поисковые выдачи → неизменяемые наводки A и журнал S, без решений о людях.

Выборочно адаптировано из register_search.py, ex-ussr-kinship-research 1.46.0,
© 2026 Denis Shiryaev, MIT (LICENSE). Реестры, транзакции и ограничения — native kin.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import quote, urlsplit

from . import edtf, workflow
from .store import Case, KinError, _safe_source_path, join_ids, sha256_file, split_ids

LEAD_MARKER = "kin-search-lead:v1:"
REPORT_MARKER = "kin-search-report:v1:"


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(value) -> str:
    return hashlib.sha256(encode(value).encode("utf-8")).hexdigest()


def _object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise KinError(f"Повторное поле JSON: {key}")
        out[key] = value
    return out


def _bad_constant(value):
    raise KinError(f"Некорректное число JSON: {value}")


def _text(value) -> str:
    return " ".join(str(value or "").split())


def _url(value) -> str:
    if not isinstance(value, str):
        return ""
    try:
        u = urlsplit(value)
        return value if u.scheme in ("http", "https") and u.hostname and not u.username and not u.password else ""
    except ValueError:
        return ""


def _key(item: dict) -> str:
    # Меняется дата получения или поисковый рейтинг — карточка остаётся той же.
    record = {k: v for k, v in item["record"].items() if k != "captured_at"}
    if item["source"] == "gwar":
        record = {k: v for k, v in record.items() if k not in ("_score", "sort", "_explanation")}
    return fingerprint({"source": item["source"], "id": item["record_id"], "record": record,
                        "locations": item.get("locations", [])})


def _items(data: dict) -> list[dict]:
    source = data["source"]
    field = {"manual": "items", "familysearch": "candidates", "gwar": "hits"}[source]
    if not isinstance(data.get(field), list):
        raise KinError(f"Нужен список {field}.")
    out = []
    for item in data[field]:
        if not isinstance(item, dict):
            raise KinError(f"Элемент {field} должен быть объектом.")
        meta = {}
        if source == "manual":
            if not isinstance(item.get("id"), str) or not item["id"].strip() \
                    or not isinstance(item.get("source_title"), str) or not item["source_title"].strip():
                raise KinError("manual: нужны непустые строки id и source_title.")
            fields = ("source_url_or_path", "repository_or_archive", "archival_reference", "record_date",
                      "place_as_written", "names_as_written", "language_script", "summary")
            if set(item) - {"id", "source_title", "snapshot", *fields}:
                raise KinError("manual: неизвестные поля карточки.")
            if any(not isinstance(item[f], str) for f in fields if f in item) \
                    or ("snapshot" in item and not isinstance(item["snapshot"], dict)):
                raise KinError("manual: метаданные должны быть строками, snapshot — объектом.")
            rid, title = item["id"], item["source_title"]
            record = {"source_or_domain": data["source_or_domain"], **item}
            meta = {"url": _url(item.get("source_url_or_path")),
                    "repository": item.get("repository_or_archive", ""),
                    "archival_reference": item.get("archival_reference", ""),
                    "record_date": item.get("record_date", ""),
                    "place_as_written": item.get("place_as_written", ""),
                    "language_script": item.get("language_script", "")}
        elif source == "familysearch":
            rid, record = item.get("rid"), item.get("record")
            if not isinstance(rid, (str, int)) or isinstance(rid, bool) or not str(rid).strip() \
                    or not isinstance(record, dict) or not isinstance(record.get("persons"), dict) or not record["persons"] \
                    or any(not isinstance(p, dict) for p in record["persons"].values()):
                raise KinError("Некорректный кандидат FamilySearch.")
            if not isinstance(item.get("locations", []), list):
                raise KinError("FamilySearch: locations должен быть списком.")
            people = record["persons"]
            principal = next((p for p in people.values() if p.get("principal")), next(iter(people.values())))
            ark = principal.get("ark", "")
            url = _url(record.get("browser_url")) or _url(ark)
            if not url and isinstance(ark, str) and ark and not urlsplit(ark).scheme:
                url = "https://www.familysearch.org/ark:/61903/1:1:" + quote(ark, safe="")
            meta = {"url": url, "repository": "FamilySearch; архив оригинала уточнить"}
            title = "FamilySearch — индекс записи " + str(rid)
        else:
            rid, record = item.get("_id"), item
            if not isinstance(rid, (str, int)) or isinstance(rid, bool) or not str(rid).strip() \
                    or not isinstance(item.get("_source"), dict):
                raise KinError("Некорректная карточка GWAR.")
            rid = encode([item.get("_index", ""), item.get("_type", ""), str(rid)])
            title = "GWAR — карточка " + _text(item["_id"])
            url = "https://gwar.mil.ru/heroes/"
            if item.get("_type") in ("chelovek_donesenie", "chelovek_gospital", "chelovek_plen") \
                    and re.fullmatch(r"[0-9]+", str(item["_id"])):
                url += f"{item['_type']}{item['_id']}/"
            meta = {"url": url, "repository": "GWAR; архив оригинала уточнить"}
        payload = {"format": "kin-search-lead-v1", "source": source, "record_id": str(rid), "record": record,
                   "locations": item.get("locations", []) if source == "familysearch" else [],
                   "captured_at": record.get("captured_at", data.get("captured_at", ""))}
        out.append({"payload": payload, "key": _key(payload), "title": _text(title), "meta": meta})
    return out


def _read(input_path: Path):
    raw = input_path.expanduser().read_bytes()
    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_object, parse_constant=_bad_constant)
    except (ValueError, UnicodeError, RecursionError) as e:
        raise KinError(f"Не удалось прочитать поисковый JSON: {e}") from e
    if not isinstance(data, dict) or data.get("source") not in ("manual", "familysearch", "gwar"):
        raise KinError("Нужен JSON source: manual, familysearch или gwar.")
    if data["source"] == "manual" and (not isinstance(data.get("source_or_domain"), str) or not data["source_or_domain"].strip()):
        raise KinError("manual: нужен source_or_domain.")
    query = data.get("query")
    browser_query = data["source"] == "familysearch" and data.get("transport") == "browser" and isinstance(query, list)
    if browser_query:
        if any(not isinstance(q, dict) or any(not isinstance(q.get(k), str) for k in ("layer", "label", "pattern")) for q in query):
            raise KinError("FamilySearch browser: query должен содержать объекты layer/label/pattern.")
        # [] — валидный просмотр всех наблюдавшихся строк без фильтра, а не несуществующий поисковый запрос.
    else:
        query = query or ({"apid": data["apid"]} if data.get("apid") else None)
        if not isinstance(query, (str, dict)) or not query or isinstance(query, str) and not query.strip():
            raise KinError("Нужен непустой query (строка/объект), browser-query FamilySearch или apid.")
    coverage = data.get("coverage", {"complete": False} if data["source"] == "manual" else None)
    if not isinstance(coverage, dict) or type(coverage.get("complete")) is not bool:
        raise KinError("Нужен coverage.complete: true/false.")
    blocked = bool(data.get("blocked") or coverage.get("blocked_pages"))
    complete = (coverage["complete"] and not blocked and not coverage.get("unresolved_pages")
                and not coverage.get("not_indexed_pages") and coverage.get("index_completeness") not in ("not-established", "unknown"))
    items = _items(data)  # весь вход проверяется до записи
    failed = bool(data.get("error") or data.get("errors") or coverage.get("errors"))
    result = "error" if failed else "blocked" if blocked else "partial" if not complete else "found" if items else "not-found"
    source = {"familysearch": "familysearch.org", "gwar": "gwar.mil.ru"}.get(data["source"]) or data["source_or_domain"]
    return raw, data, items, coverage, result, _text(source), query


def _stored(case: Case, marker: str) -> dict | None:
    matches = [a for a in case.rows("artifacts") if a.get("notes") == marker]
    if len(matches) > 1:
        raise KinError("Повторные служебные ключи источников; проверьте реестр.")
    if not matches:
        return None
    a = matches[0]
    path = case.root / a["file"]
    if not _safe_source_path(a["file"]) or not path.is_file() or path.is_symlink() \
            or not path.resolve().is_relative_to(case.root / "sources") or sha256_file(path) != a["sha256"]:
        raise KinError(f"{a['artifact_id']}: сохранённый поисковый снимок отсутствует или изменён.")
    return a


def import_leads(case: Case, input_path: Path, goal: str, actor: str = "user", task: str = "",
                 new_basis: str = "", dry_run: bool = False) -> dict:
    """Только локальный импорт. Все реестры/журнал и созданные файлы — одна откатываемая операция."""
    raw, data, items, coverage, result, source, query = _read(input_path)
    goal = _text(goal)
    new_basis = _text(new_basis)
    if not goal:
        raise KinError("Нужна цель поиска --goal.")
    input_sha = hashlib.sha256(raw).hexdigest()
    search_key = fingerprint({"input": input_sha, "goal": goal, "task": task})
    sources = case.root / "sources"
    if sources.is_symlink() or not sources.is_dir():
        raise KinError("sources/ должна быть обычной папкой внутри дела.")
    today = dt.date.today().isoformat()
    with case.transaction():
        created = []
        try:
            planned = []
            next_number = int(case.next_id("artifacts")[2:])

            def plan(marker, content, title, kind, meta):
                nonlocal next_number
                previous = _stored(case, marker)
                if previous:
                    if marker.startswith(REPORT_MARKER):
                        valid = previous["sha256"] == input_sha
                    else:
                        try:
                            old = json.loads((case.root / previous["file"]).read_text(encoding="utf-8"))
                            valid = old.get("format") == "kin-search-lead-v1" and _key(old) == marker[len(LEAD_MARKER):]
                        except (ValueError, KeyError, TypeError, AttributeError):
                            valid = False
                    if not valid:
                        raise KinError(f"{previous['artifact_id']}: снимок не соответствует ключу импорта.")
                    return previous["artifact_id"]
                for row, _ in planned:
                    if row["notes"] == marker:
                        return row["artifact_id"]
                aid = f"A-{next_number:04d}"
                next_number += 1
                row = {"artifact_id": aid, "title": title, "kind": kind,
                       "file": f"sources/{aid}__search-{'report' if marker.startswith(REPORT_MARKER) else 'lead'}.json",
                       "sha256": hashlib.sha256(content).hexdigest(), "captured_at": today,
                       "scan_publication": "deny",
                       "originality": "derivative" if marker.startswith(REPORT_MARKER) else "index" if kind == "index-record" else "",
                       "provenance": "Локальный импорт поисковой выдачи; captured_at — дата регистрации. "
                                     "Исходные даты получения и метаданные сохранены в JSON. Оригинал не проверен.",
                       "summary": "Наводка; личность, родство и независимость требуют отдельной проверки.",
                       "notes": marker, **{k: _text(v) for k, v in meta.items()}}
                if row.get("record_date") and not edtf.is_valid(row["record_date"]):
                    row["record_date"] = ""  # исходное написание остаётся в неизменяемом JSON
                errors = case.validate("artifacts", row)
                if errors:
                    raise KinError("\n".join(errors))
                dest = case.root / row["file"]
                if dest.exists() or dest.is_symlink():
                    raise KinError(f"{dest.name}: файл без записи; проверьте kin audit.")
                planned.append((row, content))
                return aid

            report_id = plan(REPORT_MARKER + input_sha, raw, "Поисковая выдача — " + source, "other", {})
            leads = []
            for item in items:
                aid = plan(LEAD_MARKER + item["key"], (encode(item["payload"]) + "\n").encode("utf-8"),
                           item["title"], "other" if data["source"] == "manual" else "index-record", item["meta"])
                if aid not in leads:
                    leads.append(aid)
            metadata = {"kin_search_import": search_key, "input_sha256": input_sha, "report_artifact": report_id,
                        "coverage": coverage, "goal": goal, "blocked": data.get("blocked", False)}
            values = {"date": today, "source": source, "query": _text(query) if isinstance(query, str) else encode(query),
                      "task_id": task, "result": result, "source_limits": encode(metadata),
                      "artifact_ids": join_ids([report_id, *leads]), "new_basis": _text(new_basis),
                      "allowed_conclusions": "Результат относится только к сохранённой выдаче и указанному охвату.",
                      "disallowed_conclusions": "Не подтверждает личность, родство или отсутствие записи вне охвата; копии не независимы.",
                      "next_step": "Проверить оригиналы, различить кандидатов и установить независимость."}
            previous_search = None
            for s in case.rows("searches"):
                try:
                    meta = json.loads(s.get("source_limits", ""))
                except ValueError:
                    continue
                if isinstance(meta, dict) and meta.get("kin_search_import") == search_key:
                    if any(s.get(k, "") != values[k] for k in ("source", "query", "task_id", "result", "artifact_ids")) or planned:
                        raise KinError(f"{s['search_id']}: запись импорта изменена; проверьте реестр.")
                    previous_search = s["search_id"]
                    break
            if not previous_search:
                workflow.guard_search(case, values)
                if task:
                    register, t = case.get(task)
                    if register != "tasks":
                        raise KinError("--task должен ссылаться на T-запись.")
                    if not new_basis and len(split_ids(t.get("search_ids", ""))) >= int(workflow.limits(case)["max_attempts_per_task"]):
                        raise KinError("Исчерпан лимит попыток задачи; нужно --new-basis.")
                errors = case.validate("searches", values, new_ids={"artifacts": {r["artifact_id"] for r, _ in planned}})
                if errors:
                    raise KinError("\n".join(errors))
            rep = {"dry_run": dry_run, "new_artifacts": len(planned), "report_artifact": report_id,
                   "lead_artifacts": leads, "search_id": previous_search or case.next_id("searches"),
                   "new_search": previous_search is None, "result": result,
                   "persons_created": 0, "claims_created": 0, "relationships_created": 0}
            if dry_run or previous_search:
                return rep
            for row, content in planned:
                path = case.root / row["file"]
                with path.open("xb") as stream:
                    created.append(path)
                    stream.write(content)
                path.chmod(0o444)
                case.add("artifacts", row, actor)
            s = case.add("searches", values, actor)
            if task:
                case.update(task, {}, actor, append={"search_ids": s["search_id"]})
            return rep
        except BaseException:
            # Удаляем только созданные нами файлы, пока ещё держим блокировку; затем transaction откатит CSV/журнал.
            for path in created:
                path.chmod(0o644)
                path.unlink()
            raise
