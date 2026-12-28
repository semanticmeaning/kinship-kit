"""Поиск по сохранённым фрагментам индекса FamilySearch, без сетевых обращений.

Выборочно адаптировано из familysearch.py / familysearch_browser.py снимка
ex-ussr-kinship-research 1.46.0, © 2026 Denis Shiryaev, MIT (LICENSE).
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from .search_leads import _bad_constant, _object, fingerprint
from .store import KinError


def _read(path: Path) -> tuple[dict, dict]:
    path = path.expanduser()
    content = path.read_bytes()
    try:
        data = json.loads(content.decode("utf-8-sig"), object_pairs_hook=_object, parse_constant=_bad_constant)
    except (ValueError, UnicodeError, RecursionError) as e:
        raise KinError(f"{path.name}: некорректный JSON ({e})") from e
    if not isinstance(data, dict):
        raise KinError(f"{path.name}: ожидается JSON-объект.")
    return data, {"path": str(path.resolve()), "sha256": hashlib.sha256(content).hexdigest()}


def compile_patterns(config: dict | None = None, surnames=(), beacons=()) -> list:
    if config is None:
        config = {}
    if not isinstance(config, dict) or set(config) - {"_comment", "surnames", "beacons"}:
        raise KinError("Неизвестные поля конфигурации поиска.")
    definitions = []
    for layer, extra in (("surnames", surnames), ("beacons", beacons)):
        values = config.get(layer, {})
        if not isinstance(values, dict):
            raise KinError(f"{layer}: ожидается объект метка → выражение.")
        definitions.extend((layer, label, pattern) for label, pattern in values.items())
        definitions.extend((layer, pattern, pattern) for pattern in extra)
    result, labels = [], set()
    for layer, label, pattern in definitions:
        if not isinstance(label, str) or not label.strip() or label in labels or not isinstance(pattern, str) or not pattern:
            raise KinError("Пустая/повторная метка или некорректное выражение.")
        labels.add(label)
        try:
            result.append((layer, label, re.compile(pattern, re.IGNORECASE)))
        except re.error as e:
            raise KinError(f"Некорректное регулярное выражение для метки {label}.") from e
    return result


def _url(value, kind: str = ""):
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        raise KinError("Нужна HTTPS-ссылка FamilySearch без учётных данных.")
    try:
        parsed = urlsplit(value)
    except ValueError as e:
        raise KinError("Некорректная ссылка FamilySearch.") from e
    if parsed.scheme != "https" or parsed.netloc not in ("www.familysearch.org", "familysearch.org"):
        raise KinError("Нужна HTTPS-ссылка FamilySearch без учётных данных.")
    if kind and not re.fullmatch(r"/ark:/61903/" + re.escape(kind) + r":[^/]+", parsed.path):
        raise KinError("Нужна наблюдаемая устойчивая ссылка записи или изображения FamilySearch.")
    return parsed


def _page(snapshot: dict) -> dict:
    rows, scope = snapshot.get("rows"), snapshot.get("scope")
    if not isinstance(rows, list) or not isinstance(scope, dict):
        raise KinError("Фрагмент должен содержать rows (список) и scope (объект).")
    _url(snapshot.get("url"))
    if "loading" in snapshot and type(snapshot["loading"]) is not bool:
        raise KinError("loading должен быть boolean.")
    state = snapshot.get("index_state", "indexed" if rows else "unresolved")
    if state not in ("indexed", "not-indexed", "unresolved", "blocked"):
        raise KinError("Неизвестное состояние индекса.")
    if snapshot.get("loading"):
        state = "unresolved"
    evidence = snapshot.get("state_evidence", "")
    captured = snapshot.get("captured_at", "")
    if not isinstance(evidence, str) or not isinstance(captured, str):
        raise KinError("state_evidence и captured_at должны быть строками.")
    if state == "not-indexed" and not evidence.strip():
        raise KinError("Отсутствие индекса требует явного сообщения источника в state_evidence.")
    if (state == "indexed") != bool(rows):
        raise KinError("Состояние индекса не соответствует строкам; незагруженные строки не считаются просмотренными.")
    return {"url": snapshot["url"], "scope": scope, "captured_at": captured,
            "index_state": state, "state_evidence": evidence}


def _row(row, context: dict) -> tuple[str, dict, dict, dict]:
    if not isinstance(row, dict) or not isinstance(row.get("name"), str) or not row["name"].strip() \
            or not isinstance(row.get("text"), str):
        raise KinError("В строке нужны исходные name, text и ссылка url.")
    observed_id = row.get("observed_id")
    if observed_id is not None and (not isinstance(observed_id, str) or not observed_id.strip()):
        raise KinError("Локальный observed_id должен быть непустой строкой.")
    parsed = _url(row.get("url"), "3:1" if observed_id else "1:1")
    if row.get("image_url"):
        _url(row["image_url"], "3:1")
    elif "image_url" in row and not isinstance(row["image_url"], str):
        raise KinError("image_url должен быть строкой.")
    ark = "" if observed_id else parsed.path.split("1:1:")[-1]
    # Это ID локального наблюдения, а не придуманный RID/ARK. row-1 на разных кадрах не сливается.
    rid = "browser-observation:" + fingerprint({"url": row["url"], "observed_id": observed_id}) if observed_id else ark
    people = row.get("people")
    if people is not None and not isinstance(people, list):
        raise KinError("people должен быть списком наблюдённых имён.")
    people = people or [{"name": row["name"]}]
    if any(not isinstance(p, dict) or not isinstance(p.get("name"), str) or not p["name"].strip()
           or not isinstance(p.get("label", ""), str) for p in people):
        raise KinError("В people нужны непустое name и строковая label, если она указана.")
    persons = {(f"observed-{i}" if row.get("people") else "principal"):
               {"name": p["name"], "names": [p["name"]], "ark": ark if i == 1 else "", "principal": i == 1,
                "indexed_label": p.get("label", "")} for i, p in enumerate(people, 1)}
    original = dict(row)
    record = {"persons": persons, "browser_text": row["text"], "browser_url": row["url"],
              "identifier_kind": "local-browser-observation" if observed_id else "record-ark",
              "captured_at": context["captured_at"], "raw": {"browser_row": original}}
    location = {"page_url": context["url"], "image_url": row.get("image_url", ""), "scope": context["scope"]}
    return rid, record, location, original


def analyze(files: list[Path], surnames=(), beacons=(), config_path: Path | None = None) -> dict:
    if not files:
        raise KinError("Нужен хотя бы один сохранённый фрагмент.")
    config, config_meta = _read(config_path) if config_path is not None else ({}, None)
    patterns = compile_patterns(config, surnames, beacons)
    inputs, pages, records = [], [], {}
    occurrences = 0
    for path in files:
        data, info = _read(Path(path))
        context = _page(data)
        inputs.append(info)
        pages.append(context)
        for row in data["rows"]:
            rid, record, location, original = _row(row, context)
            occurrences += 1
            if rid in records:
                existing = records[rid]
                if existing["record"]["raw"]["browser_row"] != original:
                    raise KinError("Наблюдения одной записи различаются; сохраните версии раздельно или уточните observed_id.")
                if location not in existing["locations"]:
                    existing["locations"].append(location)
                continue
            records[rid] = {"rid": rid, "record": record, "locations": [location]}
    candidates, registry, hits = [], [], {}
    for rid, item in records.items():
        record = item["record"]
        original = record["raw"]["browser_row"]
        people = record["persons"]
        ark = next(iter(people.values()))["ark"]
        matches = []
        for layer, label, regex in patterns:
            person_matches = [pid for pid, person in people.items() if regex.search(person["name"])]
            if regex.search(original["name"]) or regex.search(original["text"]) or person_matches:
                for pid in person_matches or [None]:
                    match = {"rid": rid, "pid": pid, "name": people[pid]["name"] if pid else original["name"],
                             "principal": people[pid]["principal"] if pid else None, "ark": ark,
                             "layer": layer, "label": label, "match_scope": "observed-fragment"}
                    hits.setdefault(label, []).append(match)
                    matches.append(match)
        registry.append({"rid": rid, "name": original["name"], "ark": ark,
                         "indexed_text": original["text"], "url": original["url"]})
        if not patterns or matches:
            candidates.append({**item, "matches": matches})
    coverage = {"complete": False, "scope": "targeted-browser-fragments", "observed_rows": len(records),
                "observed_row_occurrences": occurrences, "matched_rows": len(candidates), "pages": pages,
                "index_completeness": "not-established"}
    for state, field in (("unresolved", "unresolved_pages"), ("not-indexed", "not_indexed_pages"), ("blocked", "blocked_pages")):
        coverage[field] = list(dict.fromkeys(p["url"] for p in pages if p["index_state"] == state))
    result = {"source": "familysearch", "transport": "browser", "registry": registry, "hits": hits,
              "candidates": candidates, "inputs": inputs,
              "query": [{"layer": layer, "label": label, "pattern": regex.pattern} for layer, label, regex in patterns],
              "coverage": coverage}
    if config_meta is not None:
        result["pattern_config"] = config_meta
    # Нет текущего analyzed_at: один и тот же ввод/порядок/шаблоны дают одинаковые байты для повторного импорта.
    return result


def write_result(path: Path, result: dict, read_paths: list[Path]) -> None:
    path = path.expanduser()
    if any(path.resolve() == p.expanduser().resolve() for p in read_paths):
        raise KinError("Выходной файл не должен заменять исходный фрагмент или конфигурацию.")
    content = (json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    created = False
    try:
        with path.open("xb") as stream:
            created = True
            stream.write(content)
    except BaseException:
        if created:
            path.unlink(missing_ok=True)
        raise
