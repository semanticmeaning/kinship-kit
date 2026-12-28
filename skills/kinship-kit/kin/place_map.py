"""Явные события/перемещения на карте; никаких геокодеров и догадок по свободному тексту."""
from __future__ import annotations

import math
import re

from . import birth_context
from .store import Case, KinError, split_ids

KINDS = {'birth', 'baptism', 'death', 'burial', 'residence', 'marriage', 'occupation', 'military', 'migration', 'origin', 'other'}
CLOSED = {'rejected', 'superseded'}


def _coords(value: str):
    if not value.strip():
        return None
    parts = re.split(r'[,;\s]+', value.strip())
    try:
        lat, lon = map(float, parts)
    except (ValueError, TypeError):
        raise KinError('Координаты места: широта,долгота, десятичная точка; например 60.0,30.0.') from None
    if not math.isfinite(lat) or not math.isfinite(lon) or not -90 <= lat <= 90 or not -180 <= lon <= 180:
        raise KinError('Координаты места вне диапазона широты/долготы.')
    return [lat, lon]


def load(case: Case) -> dict:
    site = case.config.get('site', {})
    if not isinstance(site, dict):
        raise KinError('site должен быть объектом.')
    cfg = site.get('map', {})
    if not isinstance(cfg, dict) or set(cfg) - {'places', 'events', 'movements'}:
        raise KinError('site.map содержит только places, events и movements.')
    options, events, movements = cfg.get('places', {}), cfg.get('events', []), cfg.get('movements', [])
    if not isinstance(options, dict) or not isinstance(events, list) or not isinstance(movements, list):
        raise KinError('site.map: places — объект, events/movements — списки.')
    places, persons, claims = case.index('places'), case.index('persons'), case.index('claims')
    mentions = case.index('mentions')
    configured = {}
    for lid, value in options.items():
        if lid not in places or not isinstance(value, dict) or set(value) - {'precision', 'publication'}:
            raise KinError('site.map.places: существующее L и precision/publication.')
        if not isinstance(value.get('precision', 'unknown'), str) or not isinstance(value.get('publication', 'deny'), str) \
                or value.get('precision', 'unknown') not in {'exact', 'approximate', 'unknown'} \
                or value.get('publication', 'deny') not in {'allow', 'deny'}:
            raise KinError('site.map.places: precision exact/approximate/unknown, publication allow/deny.')
        configured[lid] = {'precision': value.get('precision', 'unknown'), 'publication': value.get('publication', 'deny'),
                           'coords': _coords(places[lid].get('coordinates', ''))}
    parsed = {}
    for e in events:
        if not isinstance(e, dict) or set(e) != {'id', 'claim', 'person', 'place', 'kind'}:
            raise KinError('site.map.events: id, claim, person, place, kind обязательны.')
        eid, cid, pid, lid, kind = (e[x] for x in ('id', 'claim', 'person', 'place', 'kind'))
        if not isinstance(eid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,60}', eid) or eid in parsed:
            raise KinError('site.map.events.id: уникальная метка из латинских букв/цифр, _ и -.')
        if not all(isinstance(v, str) for v in (cid, pid, lid, kind)) or cid not in claims or pid not in persons or lid not in places:
            raise KinError('site.map.events: нужны существующие C/P/L.')
        subject = case.resolve_person(pid)
        if subject not in {case.resolve_person(p) for p in split_ids(claims[cid]['subject_person_ids'])}:
            raise KinError('site.map.events: человек должен быть участником C.')
        if kind not in KINDS or claims[cid]['claim_type'] != ('other' if kind == 'origin' else kind):
            raise KinError('site.map.events.kind должен совпадать с типом C; origin задаётся явно для C типа other.')
        roles = {'birth': {'child', 'subject'}, 'baptism': {'child', 'subject'},
                 'death': {'deceased', 'subject'}, 'burial': {'deceased', 'subject'}}
        if kind in roles and subject not in birth_context.subjects(case, claims[cid], mentions, allowed_roles=roles[kind]):
            raise KinError('site.map.events: событие относится к ребёнку/умершему, а не к родственнику или свидетелю; проверьте роли M.')
        parsed[eid] = {**e, 'person': subject}
    seen = set()
    for m in movements:
        if not isinstance(m, dict) or set(m) != {'from', 'to', 'person', 'claim'} \
                or not all(isinstance(v, str) for v in m.values()):
            raise KinError('site.map.movements: from, to, person, claim.')
        a, b = parsed.get(m['from']), parsed.get(m['to'])
        cid, pid = m['claim'], case.resolve_person(m['person'])
        key = (m['from'], m['to'], pid, cid)
        if not a or not b or a is b or a['person'] != pid or b['person'] != pid or cid not in claims \
                or claims[cid]['claim_type'] != 'migration' \
                or pid not in {case.resolve_person(p) for p in split_ids(claims[cid]['subject_person_ids'])} or key in seen:
            raise KinError('site.map.movements: разные события одного человека и собственное C типа migration, без дублей.')
        seen.add(key)
    return {'places': configured, 'events': parsed, 'movements': movements}


def build(case: Case, profile: str, visible: set[str], claims: dict) -> dict:
    cfg = load(case)
    places = case.index('places')
    allowed_places, events = {}, []
    for eid, e in cfg['events'].items():
        c = claims.get(e['claim'])
        if not c or e['person'] not in visible or c['st'] in CLOSED:
            continue
        lid = e['place']
        option = cfg['places'].get(lid, {'precision': 'unknown', 'publication': 'deny', 'coords': None})
        if profile == 'public' and option['publication'] != 'allow':
            continue
        p = places[lid]
        allowed_places[lid] = {'id': lid, 'name': p['name'], 'modern_name': p.get('modern_name', ''),
                               'jurisdictions': p.get('jurisdictions', ''), 'precision': option['precision'],
                               'coordinates': option['coords'] if option['precision'] != 'unknown' else None}
        raw = case.index('claims')[e['claim']]
        events.append({'id': eid, 'person': e['person'], 'place': lid, 'kind': e['kind'], 'claim': e['claim'],
                       'text': c['text'], 'date': raw.get('date', ''), 'level': c['lv'], 'status': c['st'], 'docs': c['docs']})
    visible_events = {e['id'] for e in events}
    movements = []
    for m in cfg['movements']:
        c = claims.get(m['claim'])
        if m['from'] in visible_events and m['to'] in visible_events and c and c['st'] not in CLOSED:
            movements.append({**m, 'person': case.resolve_person(m['person']), 'level': c['lv'], 'status': c['st'], 'text': c['text'], 'docs': c['docs']})
    return {'places': list(allowed_places.values()), 'events': events, 'movements': movements}
