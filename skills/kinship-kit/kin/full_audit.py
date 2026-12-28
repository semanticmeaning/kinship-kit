"""Подготовка приватного прогона полного аудита. Ничего не объявляет прочитанным/верным."""
from __future__ import annotations

import contextlib
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from . import __version__
from .store import REGISTERS, Case, KinError, now_iso, sha256_file

METHOD = Path(__file__).resolve().parent.parent / 'references' / 'full-audit.md'
VERSION = '1.0'
EXCLUDED = {'.git', '.kin', 'publish', 'site', 'audits'}
TABLES = {
    'MENTIONS.csv': ['artifact', 'locator', 'name_as_written', 'role', 'person_id', 'claim_ids', 'relationship_ids', 'result', 'notes'],
    'ASSERTIONS.csv': ['claim_id', 'proposition', 'support', 'opposition', 'current_status', 'proposed_status', 'result', 'limits'],
    'RELATIONS.csv': ['relationship_id', 'participants', 'formula', 'support', 'opposition', 'result', 'limits'],
    'HYPOTHESES.csv': ['id', 'statement', 'support', 'opposition', 'coverage', 'missing', 'next_step', 'result'],
    'UNKNOWN_SLOTS.csv': ['person_id', 'role', 'children', 'checked_sources', 'alternatives', 'reason', 'result'],
    'DOCUMENT_BINDINGS.csv': ['item', 'artifact', 'sha256', 'locator', 'role', 'proposition', 'availability', 'publication', 'result'],
    'FINDINGS.csv': ['aud_id', 'class', 'before', 'reason', 'source_locator', 'after', 'affected', 'regression', 'commit', 'result'],
    'EXPORT_TRACE.csv': ['expected_item', 'registry_item', 'profile', 'export_item', 'difference', 'reason', 'result'],
    'SITE_MATRIX.csv': ['profile', 'language', 'focus', 'mode', 'viewport', 'filter', 'theme', 'scale', 'sequence', 'result', 'evidence'],
}


def prepare(case: Case, name: str) -> dict:
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}', name) or re.fullmatch(r'(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])', name):
        raise KinError('--prepare: имя прогона — 1–80 латинских букв/цифр, дефисов и подчёркиваний; без путей и служебных имён.')
    parent = case.root / 'audits'
    if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
        raise KinError('audits/ должна быть обычной папкой внутри дела.')
    dest = parent / name
    if dest.exists() or dest.is_symlink():
        raise KinError('Такой прогон уже существует; используйте другое имя, прежний отчёт не перезаписывается.')
    method = METHOD.read_bytes()
    with case.lock():
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            raise KinError('audits/ должна быть обычной папкой внутри дела.')
        counts = {n: len(case.rows(n)) for n in REGISTERS}
        hashes = {str(case.path(n).relative_to(case.root)): sha256_file(case.path(n)) for n in REGISTERS}
        hashes['case.json'] = sha256_file(case.root / 'case.json')
        scope = []
        for a in case.rows('artifacts'):
            file = a.get('file', '')
            p = case.root / file if file else None
            available = 'metadata-only'
            if p is not None:
                available = 'available' if p.is_file() and p.resolve().is_relative_to(case.root) else 'missing-or-external'
            scope.append(['artifact', a['artifact_id'], file, a.get('sha256', ''), available, 'unclassified', '', ''])
        inaccessible = []
        def walk_error(error):
            path = Path(error.filename) if error.filename else case.root
            rel = path.relative_to(case.root).as_posix() if path.is_relative_to(case.root) else 'unknown-directory'
            inaccessible.append(rel)
            scope.append(['directory', rel, rel, '', 'unreadable-directory', 'unclassified', '',
                          f'{type(error).__name__}, errno={error.errno}; вложенный объём неизвестен'])
        for root, dirs, files in os.walk(case.root, followlinks=False, onerror=walk_error):
            current = Path(root)
            if current == case.root:
                dirs[:] = [d for d in dirs if d not in EXCLUDED]
            for d in list(dirs):
                p = current / d
                if p.is_symlink():
                    scope.append(['file', p.relative_to(case.root).as_posix(), p.relative_to(case.root).as_posix(), '',
                                  'symlink-not-read', 'unclassified', '', ''])
                    dirs.remove(d)
            for f in files:
                p = current / f
                rel = p.relative_to(case.root).as_posix()
                if p.is_symlink():
                    digest, available = '', 'symlink-not-read'
                else:
                    try:
                        digest, available = sha256_file(p), 'available'
                    except OSError:
                        digest, available = '', 'unreadable'
                scope.append(['file', rel, rel, digest, available, 'unclassified', '', ''])
        scope.sort(key=lambda r: (r[0], r[1]))
        head = None
        if (case.root / '.git').exists():
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                head = subprocess.run(['git', '-C', str(case.root), 'rev-parse', 'HEAD'], capture_output=True,
                                      text=True, encoding='utf-8', check=True, timeout=3, stdin=subprocess.DEVNULL).stdout.strip()
        baseline = {'prepared_at': now_iso(), 'method_version': VERSION, 'method_sha256': hashlib.sha256(method).hexdigest(),
                    'kit_version': __version__, 'case_head': head, 'registry_counts': counts, 'registry_sha256': hashes,
                    'scope_objects': len(scope), 'unclassified_objects': len(scope), 'content_audit': 'not-run',
                    'inaccessible_directories': inaccessible, 'file_inventory_complete': not inaccessible,
                    'target_records': None, 'assertion_propositions': None, 'unknown_slots': None, 'site_states': None,
                    'excluded_top_level_directories': sorted(EXCLUDED)}
        parent.mkdir(exist_ok=True)
        dest.mkdir()  # эксклюзивно, под блокировкой дела
        try:
            (dest / 'METHOD.md').write_bytes(method)
            def table(filename, fields, rows=()):
                with (dest / filename).open('w', encoding='utf-8', newline='') as stream:
                    writer = csv.writer(stream, lineterminator='\n')
                    writer.writerow(fields)
                    writer.writerows(rows)
            table('SCOPE.csv', ['kind', 'id', 'path', 'sha256', 'availability', 'role', 'included', 'reason'], scope)
            table('COVERAGE.csv', ['kind', 'id', 'boundary', 'result', 'checked_by', 'checked_at', 'notes'],
                  ([r[0], r[1], '', 'pending', '', '', ''] for r in scope))
            for filename, fields in TABLES.items():
                table(filename, fields)
            for filename in ('CHANGES.md', 'SECOND_PASS.md', 'METHOD_REVIEW.md'):
                (dest / filename).write_text('# ' + filename[:-3] + '\n\nСтатус: не выполнено.\n\n'
                    'Укажите исходную/итоговую версию, фактический охват, AUD-ID, результат и ограничения.\n'
                    'Для METHOD_REVIEW: недостаток правила / нарушение / недоступность; изменение и перепроверка '
                    'либо конкретное обоснование отсутствия изменений.\n', encoding='utf-8')
            (dest / 'README.md').write_text('# Подготовленный прогон\n\nСнимок и шаблоны, не результат аудита. '
                'Все строки pending; пустые таблицы означают ещё не проведённую инвентаризацию.\n'
                'Начните с METHOD.md, классификации SCOPE и независимого чтения целевых записей. '
                'Добавьте материалы других машин, недоступные источники и неучтённые в реестрах упоминания.\n'
                'Не публикуйте эту папку: она содержит приватные пути/ID дела. '
                'После поздних изменений зафиксируйте дельту и повторную проверку.\n', encoding='utf-8')
            (dest / 'BASELINE.json').write_text(json.dumps(baseline, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
        except BaseException:
            shutil.rmtree(dest)
            raise
    return {'path': str(dest), 'method_version': VERSION, 'scope_objects': len(scope),
            'unclassified_objects': len(scope), 'content_audit': 'not-run', 'registry_counts': counts}
