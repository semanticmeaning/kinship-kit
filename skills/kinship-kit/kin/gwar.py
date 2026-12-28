"""WWI source searches and saved-card comparisons, never identity or kinship decisions.

Selectively adapted from gwar.py, ex-ussr-kinship-research 1.46.0,
© 2026 Denis Shiryaev, MIT (LICENSE). Native kin checkpoint/CLI/access checks.
"""
from __future__ import annotations

import csv
import difflib
import hashlib
import json
import os
import re
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote, urlsplit

from .gwar_http import BASE, SourceClient, SourceError
from .search_leads import _bad_constant, _object, encode, fingerprint
from .store import KinError, now_iso, sha256_file

KINDS = {"reports": "chelovek_donesenie", "hospitals": "chelovek_gospital",
         "awards": "chelovek_nagrazhdenie", "pows": "chelovek_plen"}
MAX_SAVED = 128 * 1024 * 1024
PLACE_UNITS = (("gubernia", re.compile(r"\b(?:губ(?:ерния)?|обл(?:асть)?)\.?$")),
               ("uezd", re.compile(r"\b(?:уезд|у)\.?$")), ("volost", re.compile(r"\bвол(?:ость)?\.?$")))
SETTLEMENT_TYPE = re.compile(r"^(?:селение|село|деревня|дер|хутор|местечко|колония|слобода|н\.\s?п|с|д|х|м|к|сл)\.?\s+")
timestamp = now_iso


def _read(path):
    with Path(path).open('rb') as stream:
        raw = stream.read(MAX_SAVED+1)
    if len(raw) > MAX_SAVED:
        raise KinError('Выдача GWAR превышает 128 MiB.')
    try:
        value = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_object, parse_constant=_bad_constant)
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
    except (ValueError, UnicodeError, RecursionError) as e:
        raise KinError('Некорректный сохранённый JSON GWAR.') from e
    return value, hashlib.sha256(raw).hexdigest()


def output_path(path):
    p = Path(path).expanduser().absolute()
    if p.is_symlink() or p.exists() and not p.is_file():
        raise KinError('Выход GWAR должен быть обычным файлом, не симлинком.')
    p = p.resolve()
    if p.is_relative_to(Path(__file__).resolve().parent.parent):
        raise KinError('Храните результаты исследования вне папки навыка.')
    protect_artifact(p)
    return p


def protect_artifact(path):
    """Working checkpoints must never replace a registered native source (including hardlinks)."""
    for root in path.parents:
        registry = root / 'registry' / 'artifacts.csv'
        if not (root / 'case.json').is_file() or not registry.is_file():
            continue
        with registry.open(encoding='utf-8-sig', newline='') as stream:
            for row in csv.DictReader(stream):
                file = row.get('file', '')
                if not file:
                    continue
                source = (root / file).resolve()
                if source.is_relative_to(root) and (source == path or source.is_file() and path.exists() and source.samefile(path)):
                    raise KinError('Зарегистрированный артефакт A неизменяем; выберите отдельный рабочий файл GWAR.')
        break


class Checkpoint:
    def __init__(self, path):
        self.path = output_path(path)
        self.expected = None
        self.data = None
        if self.path.exists():
            self.data, self.expected = _read(self.path)
            if not isinstance(self.data, dict):
                raise KinError('Контрольная точка GWAR должна содержать JSON-объект, чужой файл не заменяется.')

    def save(self, data):
        if self.path.is_symlink() or self.path.resolve() != self.path:
            raise KinError('Путь выдачи GWAR заменён симлинком; перезапись остановлена.')
        protect_artifact(self.path)
        current = sha256_file(self.path) if self.path.exists() else None
        if current != self.expected:
            raise KinError('Выдача GWAR изменена другим процессом; перезапись остановлена.')
        content = (json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)+'\n').encode('utf-8')
        if len(content) > MAX_SAVED:
            raise KinError('Контрольная точка GWAR превышает 128 MiB; предыдущая копия сохранена.')
        fd, tmp = tempfile.mkstemp(prefix='.'+self.path.name+'.', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.path)
        finally:
            Path(tmp).unlink(missing_ok=True)
        self.expected = hashlib.sha256(content).hexdigest()


@contextmanager
def checkpoint_file(path):
    dest = output_path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    lock = dest.with_name('.'+dest.name+'.lock')
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as e:
        raise KinError('Выдача GWAR занята; проверьте процесс перед удалением lock-файла.') from e
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(str(os.getpid()))
        yield Checkpoint(dest)
    finally:
        lock.unlink(missing_ok=True)


def write_new(path, data, inputs=()):
    dest = output_path(path)
    if dest.exists() or any(dest == Path(p).expanduser().resolve() for p in inputs):
        raise KinError('Нужен новый выходной файл; исходники и прежние отчёты не перезаписываются.')
    with checkpoint_file(dest) as cp:
        if cp.data is not None:
            raise KinError('Нужен новый выходной файл GWAR.')
        cp.save(data)


def hit_key(hit):
    return encode([hit.get('_index', ''), hit.get('_type', ''), str(hit['_id'])])


def validate_hits(hits):
    if not isinstance(hits, list):
        raise SourceError('GWAR: нужен список hits.')
    for hit in hits:
        if not isinstance(hit, dict) or type(hit.get('_id')) not in (str, int) or not str(hit['_id']).strip() \
                or not isinstance(hit.get('_source'), dict) \
                or any(not isinstance(hit.get(k, ''), str) for k in ('_index', '_type')):
            raise SourceError('GWAR: карточка без ID или исходных полей.')


def fetch_page(client, fields, offset, size, entities, builder='Heroes'):
    if builder not in {'Heroes', 'HeroesStranitsa'}:
        raise SourceError('Неизвестный поисковый builder GWAR.')
    body = {'indices': ['gwar'], 'entities': entities, 'queryFields': fields, 'filterFields': {},
            'facetField': None, 'from': offset, 'size': size, 'builderType': builder}
    data = client.request('/gt_data/?builder='+builder, body)
    if isinstance(data, dict) and 'response' in data:
        data = data['response']
    box = data.get('hits') if isinstance(data, dict) else None
    if not isinstance(box, dict):
        raise SourceError('GWAR: неожиданный формат выдачи.')
    total = box.get('total')
    if isinstance(total, dict):
        if total.get('relation') != 'eq':
            raise SourceError('GWAR не сообщил точный счётчик; полнота неизвестна.')
        total = total.get('value')
    hits = box.get('hits')
    validate_hits(hits)
    if type(total) is not int or total < 0 or len(hits) > size or offset+len(hits) > total:
        raise SourceError('GWAR: неверный точный счётчик/объём страницы.')
    return hits, total


def _snapshot(data):
    if not isinstance(data, dict) or data.get('source') != 'gwar' or not isinstance(data.get('coverage'), dict) \
            or type(data['coverage'].get('complete')) is not bool:
        raise SourceError('Нужна сохранённая выдача source=gwar с coverage.complete.')
    validate_hits(data.get('hits'))
    total = data.get('total', data['coverage'].get('reported_total'))
    complete = (type(total) is int and total >= 0 and len({hit_key(h) for h in data['hits']}) == total
                and data['coverage']['complete'] and not data.get('blocked') and not data.get('error'))
    return complete


def collect(client, fields, entities, limit, state=None, persist=None):
    if not isinstance(fields, dict) or not fields or any(not isinstance(v, str) or not v.strip() for v in fields.values()) \
            or set(fields) - {'last_name', 'first_name', 'middle_name', 'event_place', 'military_unit_name',
                              'birth_place', 'birth_place_gubernia', 'birth_place_volost'}:
        raise KinError('Нужны непустые поля поиска GWAR.')
    if not entities or any(e not in KINDS.values() for e in entities) or len(set(entities)) != len(entities):
        raise KinError('Нужны уникальные виды карточек GWAR.')
    if type(limit) is not int or not 1 <= limit <= 100000:
        raise KinError('--max-records: от 1 до 100000.')
    identity = {'source': 'gwar', 'query': fields, 'entities': entities}
    fresh = state is None
    if fresh:
        state = {**identity, 'fingerprint': fingerprint(identity), 'total': None, 'hits': [], 'next_offset': 0,
                 'started_at': timestamp(), 'captured_at': timestamp(), 'coverage': {'complete': False}}
    else:
        _snapshot(state)
        total, offset = state.get('total'), state.get('next_offset')
        if 'total' not in state or any(state.get(k) != v for k, v in identity.items()) or state.get('fingerprint') != fingerprint(identity) \
                or type(offset) is not int or offset < len(state['hits']) or len(state['hits']) > limit \
                or total is not None and (type(total) is not int or total < offset) \
                or total is None and (offset or state['hits']) \
                or len({hit_key(h) for h in state['hits']}) != len(state['hits']) \
                or state['coverage']['complete'] and not _snapshot(state):
            raise KinError('Контрольная точка GWAR не соответствует запросу, счётчикам или лимиту.')
        if _snapshot(state) or len(state['hits']) >= limit or total is not None and offset >= total:
            return state  # cached read never changes capture time or file bytes
        state = {**state, 'hits': list(state['hits'])}
    hits = {hit_key(h): h for h in state['hits']}
    state['blocked'], state['error'] = None, None
    reason = ''
    def finish():
        state['hits'] = list(hits.values())
        complete = state['total'] is not None and len(hits) == state['total'] and not reason and not state['blocked'] and not state['error']
        state['coverage'] = {'complete': bool(complete), 'retrieved_records': len(hits), 'reported_total': state['total'],
                             'limit': limit, 'reason': '' if complete else reason or 'limit-or-source-window-incomplete',
                             'scope': 'returned-source-records-not-population-census'}
        state['updated_at'] = timestamp()
        if persist:
            persist(state)
    try:
        client.request('/heroes/', as_json=False)
        while len(hits) < limit and (state['total'] is None or state['next_offset'] < state['total']):
            page, total = fetch_page(client, fields, state['next_offset'], min(1000, limit-len(hits)), entities)
            if state['total'] is not None and state['total'] != total:
                raise SourceError('Счётчик GWAR изменился; начните новую выдачу другим файлом.')
            candidate = dict(hits)
            for h in page:
                key = hit_key(h)
                if key in candidate and candidate[key]['_source'] != h['_source']:
                    raise SourceError('Карточка GWAR изменилась во время получения выдачи; сохранён прежний снимок.')
                candidate.setdefault(key, h)
            gained = len(candidate)-len(hits)
            hits = candidate
            state.update(total=total, next_offset=state['next_offset']+len(page), captured_at=timestamp())
            if not gained and len(hits) < total:
                reason = 'empty-or-repeated-page-before-total'
            finish()
            if not gained:
                break
    except SourceError as e:
        state['blocked' if e.status in {401, 403, 429, 503} else 'error'] = {'status': e.status, 'message': str(e)}
        reason = 'source-unavailable-or-format-unverified'
    finish()
    return state


def search(fields, kinds, limit, path, client=None):
    if not kinds or any(k not in KINDS for k in kinds):
        raise KinError('Неизвестный вид карточки GWAR.')
    with checkpoint_file(path) as cp:
        return collect(client or SourceClient(), fields, [KINDS[k] for k in kinds], limit, cp.data, cp.save)


def saved_cards(states):
    cards, inputs = {}, []
    for name, state in states:
        complete = _snapshot(state)
        inputs.append({'file': str(name), 'query': state.get('query'), 'complete': complete})
        for hit in state['hits']:
            key = hit_key(hit)
            if key in cards and cards[key]['_source'] != hit['_source']:
                raise SourceError('Версии одной карточки GWAR различаются; сравните исходные файлы.')
            cards.setdefault(key, hit)
    if not inputs:
        raise KinError('Нужна хотя бы одна сохранённая выдача GWAR.')
    return cards, inputs


def analyze(paths, kind, target=None):
    states, provenance = [], []
    for path in paths:
        data, digest = _read(Path(path).expanduser())
        states.append((str(path), data))
        provenance.append({'path': str(Path(path).resolve()), 'sha256': digest})
    result = (places if kind == 'places' else surnames)(states, target)
    result['input_files'] = provenance
    return result


def parse_scan(value):
    raw = str(value or '')
    result = {'image_path': None, 'image_url': None, 'zones': [], 'raw': raw}
    if re.search(r'<!DOCTYPE|<!ENTITY', raw, re.I):
        result['warning'] = 'XML declarations not parsed'
        return result
    match = re.search(r'''[^\s"'<>]+\.(?:jpe?g|png|tiff?)(?=[\s"'<>]|$)''', raw, re.I)
    if match:
        path = match[0]
        try:
            parsed = urlsplit(path)
        except ValueError:
            parsed = urlsplit('')
            path = ''
            result['warning'] = 'Malformed image URL in source metadata'
        if parsed.scheme or parsed.netloc:
            path = parsed.path.removeprefix('/cdn/imagesfww/') if parsed.scheme == 'https' and parsed.netloc == 'gwar.mil.ru' \
                and parsed.path.startswith('/cdn/imagesfww/') else ''
        path = path.lstrip('/')
        if path and not any(p in {'.', '..'} for p in path.split('/')) and not re.search(r'[%\\:?#\x00-\x1f]', path):
            result.update(image_path=path, image_url=BASE+'/cdn/imagesfww/'+quote(path, safe='/-_.'))
    try:
        try:
            root = ET.fromstring(raw)
        except ET.ParseError:
            root = ET.fromstring('<root>'+raw+'</root>')
        result['zones'] = [dict(e.attrib) for e in root.iter() if e.tag.rsplit('}', 1)[-1] == 's']
    except ET.ParseError:
        result['warning'] = 'XML fragment not parsed'
    return result


def pages(client, ids):
    if not ids or len(ids) > 1000 or any(type(i) is not int or i < 1 for i in ids):
        raise KinError('Нужны 1–1000 положительных pages_id.')
    wanted = list(dict.fromkeys(ids))
    rows = []
    blocked = None
    try:
        client.request('/heroes/', as_json=False)
        for pid in wanted:
            hits, total = fetch_page(client, {'linkedPages': [pid]}, 0, 100, ['stranitsa'], 'HeroesStranitsa')
            unique = {}
            for hit in hits:
                key = hit_key(hit)
                if key in unique and unique[key]['_source'] != hit['_source']:
                    raise SourceError('Метаданные одной страницы GWAR противоречат друг другу; источник не подтверждён.')
                unique.setdefault(key, hit)
            records = []
            for hit in unique.values():
                source = hit['_source']
                doc = source.get('documents_id')
                docs = doc if isinstance(doc, list) else [doc]
                urls = [BASE+f'/heroes/document/{d}/?page_id={pid}' for d in docs
                        if type(d) in (str, int) and re.fullmatch(r'[1-9][0-9]*', str(d))]
                records.append({'id': hit['_id'], 'source': source, 'document_urls': list(dict.fromkeys(urls)),
                                **parse_scan(source.get('obraz_s_oblastyami', ''))})
            rows.append({'pages_id': pid, 'total': total, 'returned_records': len(hits), 'complete': len(unique) == total,
                         'records': records, 'reason': 'duplicate-record-ids' if len(unique) != len(hits) else ''})
    except SourceError as e:
        blocked = {'status': e.status, 'message': str(e)}
    return {'source': 'gwar-pages', 'captured_at': timestamp(), 'query': {'pages': wanted}, 'pages': rows,
            'blocked': blocked, 'pending_pages': wanted[len(rows):],
            'coverage': {'complete': not blocked and len(rows) == len(wanted) and all(r['complete'] for r in rows),
                         'scope': 'selected-page-metadata-not-image-reading'}}


def access(client=None):
    client = client or SourceClient()
    try:
        client.request('/heroes/', as_json=False)
        hits, total = fetch_page(client, {'last_name': 'Кодекссинтетическийпроверка'}, 0, 1, [KINDS['reports']])
        return {'source': 'gwar-access', 'checked_at': timestamp(), 'available': True, 'api': True,
                'tls_verified': True, 'probe': 'synthetic-nonperson', 'reported_total': total, 'retrieved': len(hits)}
    except SourceError as e:
        return {'source': 'gwar-access', 'checked_at': timestamp(), 'available': False, 'api': False,
                'blocked': {'status': e.status, 'message': str(e)}}

def place_parts(source):
    """Split the card's place into units and the settlement, keeping each string as written."""
    parts = {unit: str(source.get("birth_place_" + unit) or "").strip() for unit, _ in PLACE_UNITS}
    rest = []
    for token in (item.strip() for item in str(source.get("birth_place") or "").split(",")):
        if not token:
            continue
        unit = next((name for name, pattern in PLACE_UNITS if pattern.search(token.lower())), None)
        if unit and not parts[unit]:
            parts[unit] = token
        elif not unit:
            rest.append(token)
    parts["settlement"] = ", ".join(rest)
    return parts

def name_key(name):
    return "".join(char for char in unicodedata.normalize("NFC", name).lower().replace("ё", "е")
                   if char.isalpha())

def place_key(name):
    name = SETTLEMENT_TYPE.sub("", name.lower().replace("ё", "е").strip())
    return re.sub(r"[^a-zа-яіїєґăâîșțş]", "", name)

def similarity(left, right, key=place_key, vowels="аеиоуыэюяіїєйăâîьъ"):
    left, right = key(left), key(right)
    if not left or not right:
        return 0.0
    skeleton = ["".join(char for char in value if char not in vowels) for value in (left, right)]
    scores = [difflib.SequenceMatcher(None, left, right).ratio()]
    if all(skeleton):
        scores.append(difflib.SequenceMatcher(None, *skeleton).ratio())
    return round(max(scores), 2)

def places(states, target=None):
    """Group settlement spellings of saved cards by gubernia, uezd and volost; no network access."""
    cards, inputs = saved_cards(states)
    groups = {}
    for hit in cards.values():
        parts = place_parts(hit.get("_source") or {})
        group = groups.setdefault((parts["gubernia"], parts["uezd"], parts["volost"]), {})
        entry = group.setdefault(parts["settlement"], {"as_written": parts["settlement"], "cards": 0, "card_ids": [], "card_keys": []})
        entry["cards"] += 1
        entry["card_ids"].append(hit["_id"])
        entry["card_keys"].append(hit_key(hit))
    result = []
    for (gubernia, uezd, volost), settlements in groups.items():
        items = list(settlements.values())
        for item in items:
            if target:
                item["similarity"] = similarity(target, item["as_written"])
        items.sort(key=lambda item: (-item.get("similarity", 0), -item["cards"], item["as_written"]))
        result.append({"gubernia": gubernia, "uezd": uezd, "volost": volost, "settlements": items})
    result.sort(key=lambda group: (-max((item.get("similarity", 0) for item in group["settlements"]), default=0),
                                   group["gubernia"], group["uezd"], group["volost"]))
    return {"source": "gwar-places", "captured_at": timestamp(), "target": target, "inputs": inputs,
            "cards": len(cards), "groups": result,
            "coverage": {"complete": all(item["complete"] for item in inputs),
                         "scope": "spellings-in-saved-cards-not-settlement-list"}}

def surnames(states, target=None):
    """Group surname spellings of saved cards and rank them against a target; no network access."""
    cards, inputs = saved_cards(states)
    spellings = {}
    fields = ("first_name", "middle_name", "birth_place", "birth_place_volost",
              "birth_place_uezd", "birth_place_gubernia")
    for key, hit in cards.items():
        source = hit["_source"]
        written = str(source.get("last_name") or "")
        card = {"card_id": hit["_id"], "card_key": key}
        card.update({field: source[field] for field in fields if source.get(field)})
        spellings.setdefault(written if written.strip() else "", []).append(card)
    items = [{"as_written": written, "cards": len(rows), "card_context": rows}
             for written, rows in spellings.items()]
    target_key = name_key(target) if target else ""
    if target_key:
        for item in items:
            item["similarity"] = similarity(target, item["as_written"], key=name_key,
                                            vowels="аеиоуыэюяіїєйăâîьъaeiouy")
    items.sort(key=lambda item: (not item["as_written"], -item.get("similarity", 0),
                                 bool(target_key) and name_key(item["as_written"]) != target_key,
                                 -item["cards"], item["as_written"]))
    return {"source": "gwar-surnames", "captured_at": timestamp(), "target": target, "inputs": inputs,
            "cards": len(cards), "surnames": items,
            "coverage": {"complete": all(item["complete"] for item in inputs),
                         "scope": "surname-spellings-in-saved-cards-not-kinship"}}
