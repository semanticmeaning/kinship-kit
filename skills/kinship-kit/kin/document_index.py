"""Документальный указатель M/A. Упоминание не превращается в новую личность."""
from __future__ import annotations

from . import document_links
from .store import Case, KinError


def selected(case: Case, profile: str, visible: set[str]) -> list[dict]:
    out = []
    for m in case.rows('mentions'):
        pid = case.resolve_person(m['person_id']) if m.get('person_id') else ''
        if pid and pid not in visible:
            continue
        if profile == 'public' and (not pid or m.get('link_status') != 'confirmed'):
            continue
        out.append({**m, 'person_id': pid})
    return out


def load(case: Case) -> dict:
    site = case.config.get('site', {})
    if not isinstance(site, dict):
        raise KinError('site должен быть объектом.')
    cfg = site.get('document_index', {})
    if not isinstance(cfg, dict) or set(cfg) - {'locators'} or not isinstance(cfg.get('locators', {}), dict):
        raise KinError('site.document_index содержит только объект locators: M → список привязок.')
    mentions = case.index('mentions')
    out = {}
    for mid, entries in cfg.get('locators', {}).items():
        if mid not in mentions or not isinstance(entries, list):
            raise KinError('site.document_index.locators: нужны существующее M и список привязок.')
        out[mid] = document_links.parse_entries(case, entries, {mentions[mid]['artifact_id']}, f'site.document_index.locators.{mid}')
    return out


def build(case: Case, profile: str, visible: set[str], sources: dict, files: dict) -> dict:
    links = load(case)
    rows = []
    for m in selected(case, profile, visible):
        aid = m['artifact_id']
        if aid not in sources:
            continue
        source = sources[aid]
        rows.append({'id': m['mention_id'], 'person': m['person_id'], 'name': m['name_as_written'],
                     'role': m.get('role', ''), 'date': m.get('date_as_written', ''), 'age': m.get('age_as_written', ''),
                     'place': m.get('place_as_written', ''), 'link_status': m.get('link_status') or 'unlinked',
                     'details': m.get('details', '') if profile == 'private' else '',
                     'artifact': aid, 'source': source['title'], 'reference': source.get('reference', ''),
                     'url': source.get('url', ''), 'docs': document_links.for_artifacts(files, links, [aid], m['mention_id'])})
    return {'rows': rows, 'scope': 'linked-confirmed-published-sources' if profile == 'public' else 'available-mentions'}
