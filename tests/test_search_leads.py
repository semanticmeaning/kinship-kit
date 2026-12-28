"""Импорт только синтетических поисковых наводок, без автоматического отождествления."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import KIN, Base  # noqa: E402
from kin import publish, search_leads  # noqa: E402
from kin.mcp_server import Server
from kin.store import Case, KinError  # noqa: E402


def manual():
    return {"source": "manual", "source_or_domain": "synthetic.invalid", "query": "[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Поиск",
            "items": [{"id": "card-1", "source_title": "[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Наводка",
                       "source_url_or_path": "https://synthetic.invalid/card/1", "snapshot": {"text": "Учебная карточка"}}]}


def fs():
    return {"source": "familysearch", "query": {"surname": "[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ]"},
            "coverage": {"complete": True}, "candidates": [{"rid": "synthetic-record",
            "locations": [{"frame": 2}], "record": {"persons": {"p1": {"principal": True, "ark": "synthetic-record"}},
            "captured_at": "2026-12-28T00:00:00Z"}}]}


def gwar():
    return {"source": "gwar", "query": {"surname": "[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ]"},
            "coverage": {"complete": True}, "hits": [{"_index": "synthetic", "_type": "chelovek_donesenie",
            "_id": "123", "_score": 1, "_source": {"last_name": "[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ]", "event_date_from": "неизвестно"}}]}


class TestSearchLeads(Base):
    def write_input(self, data):
        path = Path(self.tmp.name) / "results.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def load(self, data, *options):
        return json.loads(self.kin("search", "import", str(self.write_input(data)), "--goal", "Учебная проверка",
                                   *options, "--json").stdout)

    def state(self):
        return {p.relative_to(self.case).as_posix(): p.read_bytes() for p in self.case.rglob("*") if p.is_file()}

    def test_manual_keeps_exact_report_and_payload_without_inventing_facts(self):
        data = manual()
        data['items'][0]['record_date'] = 'около 1900 (так в индексе)'
        rep = self.load(data)
        self.assertEqual(rep['result'], 'partial')
        case = Case(self.case)
        report = case.get(rep['report_artifact'])[1]
        self.assertEqual((self.case / report['file']).read_bytes(), self.write_input(data).read_bytes())
        lead = case.get(rep['lead_artifacts'][0])[1]
        self.assertEqual(lead['record_date'], '')
        self.assertEqual(json.loads((self.case / lead['file']).read_text(encoding="utf-8"))['record']['snapshot'], data['items'][0]['snapshot'])
        self.assertTrue(lead['file'].endswith('search-lead.json'))
        self.assertEqual(lead['kind'], 'other')
        for a in case.rows('artifacts'):
            self.assertEqual(a['sha256'], hashlib.sha256((self.case / a['file']).read_bytes()).hexdigest())
            self.assertEqual((a['scan_publication'], a['independence_group'], a['directness']), ('deny', '', ''))
        for register in ('persons', 'mentions', 'claims', 'relationships'):
            self.assertEqual(case.rows(register), [])
        self.assertEqual(self.audit()['errors'], [])

    def test_exact_repeat_is_noop_including_journal_and_sources(self):
        first = self.load(manual())
        before = self.state()
        second = self.load(manual())
        self.assertEqual((second['new_artifacts'], second['new_search']), (0, False))
        self.assertEqual(first['search_id'], second['search_id'])
        self.assertEqual(before, self.state())

    def test_dry_run_predicts_and_writes_nothing(self):
        before = self.state()
        preview = self.load(manual(), '--dry-run')
        self.assertEqual(before, self.state())
        actual = self.load(manual())
        self.assertEqual({**preview, 'dry_run': False}, actual)

    def test_all_coverage_statuses_and_no_false_not_found(self):
        cases = [({}, 'partial'), ({'coverage': {'complete': True}}, 'not-found'),
                 ({'coverage': {'complete': True, 'unresolved_pages': [2]}}, 'partial'),
                 ({'coverage': {'complete': True, 'not_indexed_pages': [2]}}, 'partial'),
                 ({'coverage': {'complete': True, 'index_completeness': 'not-established'}}, 'partial'),
                 ({'coverage': {'complete': True, 'blocked_pages': [2]}}, 'blocked'),
                 ({'coverage': {'complete': True}, 'blocked': {'reason': 'нет доступа'}}, 'blocked'),
                 ({'coverage': {'complete': True}, 'errors': ['неполная выдача']}, 'error')]
        for i, (extra, expected) in enumerate(cases):
            with self.subTest(expected=expected, extra=extra):
                d = {**manual(), **extra, 'items': [], 'query': f'Разный учебный запрос {i}'}
                rep = self.load(d, '--new-basis', 'Отдельный синтетический сценарий')
                self.assertEqual(rep['result'], expected)
                self.assertEqual(rep['lead_artifacts'], [])
                row = Case(self.case).get(rep['search_id'])[1]
                self.assertEqual(row['artifact_ids'], rep['report_artifact'])
                self.assertIn('не', row['disallowed_conclusions'].lower())

    def test_familysearch_local_observation_keeps_locator_and_locations(self):
        data = fs()
        data['candidates'][0]['record']['identifier_kind'] = 'local-browser-observation'
        rep = self.load(data)
        lead = Case(self.case).get(rep['lead_artifacts'][0])[1]
        stored = json.loads((self.case / lead['file']).read_text(encoding="utf-8"))
        self.assertEqual(stored['locations'], [{'frame': 2}])
        self.assertEqual(stored['record']['identifier_kind'], 'local-browser-observation')
        self.assertEqual(lead['originality'], 'index')
        self.assertEqual(rep['result'], 'found')

    def test_changed_capture_and_score_reuse_card_but_keep_new_report(self):
        for factory in (fs, gwar):
            d = factory()
            one = self.load(d)
            if d['source'] == 'familysearch':
                d['candidates'][0]['record']['captured_at'] = '2026-12-29T00:00:00Z'
            else:
                d['hits'][0]['_score'] = 999
                d['hits'][0]['sort'] = [5]
            two = self.load(d)
            self.assertEqual(one['lead_artifacts'], two['lead_artifacts'])
            self.assertNotEqual(one['report_artifact'], two['report_artifact'])
            self.assertEqual(two['new_artifacts'], 1)

    def test_changed_card_preserved_as_new_source(self):
        d = gwar()
        first = self.load(d)
        d['hits'][0]['_source']['last_name'] = '[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Исправленный текст'
        second = self.load(d)
        self.assertNotEqual(first['lead_artifacts'], second['lead_artifacts'])
        self.assertEqual(second['new_artifacts'], 2)

    def test_duplicate_items_and_manual_namespaces(self):
        d = manual()
        d['items'].append(copy.deepcopy(d['items'][0]))
        first = self.load(d)
        self.assertEqual((first['new_artifacts'], len(first['lead_artifacts'])), (2, 1))
        d['source_or_domain'] = 'other-synthetic.invalid'
        second = self.load(d, '--new-basis', 'Другой учебный источник')
        self.assertNotEqual(first['lead_artifacts'], second['lead_artifacts'])

    def test_invalid_last_item_and_ambiguous_json_write_nothing(self):
        for factory, field in ((manual, 'items'), (fs, 'candidates'), (gwar, 'hits')):
            d = factory(); d[field].append(None)
            before = self.state()
            res = self.kin('search', 'import', str(self.write_input(d)), '--goal', 'Тест', ok=False)
            self.assertNotEqual(res.returncode, 0)
            self.assertNotIn('Traceback', res.stderr)
            self.assertEqual(before, self.state())
        for content in ('{"source":"manual","source":"gwar"}', '{"x":NaN}'):
            f = self.write_input({}); f.write_text(content, encoding='utf-8')
            before = self.state()
            res = self.kin('search', 'import', str(f), '--goal', 'Тест', ok=False)
            self.assertNotEqual(res.returncode, 0)
            self.assertEqual(before, self.state())

    def test_malformed_nested_and_coverage_inputs_do_not_crash(self):
        bad = [[], {**manual(), 'coverage': {'complete': 'false'}}, {**manual(), 'items': 'x'},
               {**manual(), 'items': [{'id': 'x', 'source_title': 'x', 'snapshot': []}]},
               {**fs(), 'coverage': None}, {**fs(), 'candidates': [{'rid': 'r', 'record': {'persons': {'p': []}}}]},
               {**gwar(), 'hits': [{'id': 'x', '_source': {}}]}]
        for d in bad:
            with self.subTest(data=d):
                before = self.state()
                r = self.kin('search', 'import', str(self.write_input(d)), '--goal', 'Тест', ok=False)
                self.assertNotEqual(r.returncode, 0)
                self.assertNotIn('Traceback', r.stderr)
                self.assertEqual(before, self.state())

    def test_task_link_and_repeated_search_guard(self):
        self.kin('task', 'new', 'metric-books', '--goal', 'Учебная задача')
        first = self.load(manual(), '--task', 'T-0001')
        self.assertEqual(Case(self.case).get('T-0001')[1]['search_ids'], first['search_id'])
        self.assertFalse(self.load(manual(), '--task', 'T-0001')['new_search'])
        changed = manual(); changed['captured_at'] = '2026-12-29T00:00:00Z'
        before = self.state()
        result = self.kin('search', 'import', str(self.write_input(changed)), '--goal', 'Учебная проверка', '--task', 'T-0001', ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(before, self.state())
        second = self.load(changed, '--task', 'T-0001', '--new-basis', 'Получена новая часть выдачи')
        self.assertNotEqual(second['search_id'], first['search_id'])
        self.assertEqual(len(Case(self.case).rows('searches')), 2)

    def test_task_attempt_limit_and_invalid_task_are_atomic(self):
        self.kin('task', 'new', 'metric-books', '--goal', 'Учебная задача')
        for i in range(3):
            d = manual(); d['coverage'] = {'complete': True}; d['query'] = f'Окно {i}'
            self.load(d, '--task', 'T-0001')
        for task in ('T-0001', 'T-9999'):
            before = self.state()
            d = manual(); d['query'] = 'Совсем другой запрос'
            r = self.kin('search', 'import', str(self.write_input(d)), '--goal', 'Тест', '--task', task, ok=False)
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(before, self.state())

    def test_transaction_rolls_back_after_task_update_failure(self):
        self.kin('task', 'new', 'metric-books', '--goal', 'Учебная задача')
        before = self.state()
        with mock.patch.object(Case, 'update', side_effect=KinError('Искусственный сбой')), self.assertRaises(KinError):
            search_leads.import_leads(Case(self.case), self.write_input(manual()), 'Цель', task='T-0001')
        self.assertEqual(before, self.state())

    def test_existing_unregistered_destination_not_overwritten(self):
        orphan = self.case / 'sources/A-0001__search-report.json'
        orphan.write_text('чужой файл', encoding='utf-8')
        before = self.state()
        r = self.kin('search', 'import', str(self.write_input(manual())), '--goal', 'Цель', ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(before, self.state())

    def test_corrupted_snapshot_not_reused(self):
        rep = self.load(manual())
        row = Case(self.case).get(rep['lead_artifacts'][0])[1]
        f = self.case / row['file']; f.chmod(0o644); f.write_text('corrupted', encoding='utf-8')
        before = self.state()
        r = self.kin('search', 'import', str(self.write_input(manual())), '--goal', 'Учебная проверка', ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(before, self.state())

    def test_concurrent_exact_import_creates_one_batch(self):
        f = self.write_input(manual())
        args = [sys.executable, str(KIN), 'search', 'import', str(f), '--goal', 'Цель', '--case', str(self.case), '--json']
        procs = [subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8') for _ in range(2)]
        results = []
        for p in procs:
            stdout, stderr = p.communicate(timeout=30)
            self.assertEqual(p.returncode, 0, stderr)
            results.append(json.loads(stdout))
        self.assertEqual(sorted(r['new_artifacts'] for r in results), [0, 2])
        self.assertEqual(len(Case(self.case).rows('searches')), 1)
        self.assertEqual(self.audit()['errors'], [])

    def test_public_export_contains_no_unreferenced_search_material(self):
        rep = self.load(manual())
        pack, _ = publish.build(Case(self.case), 'public')
        self.assertFalse(pack['sources'])
        self.assertNotIn('Учебная карточка', json.dumps(pack, ensure_ascii=False))
        self.assertTrue(rep['report_artifact'])

    def test_mcp_input_must_be_in_case_or_explicit_inbox(self):
        path = self.write_input(manual())
        server = Server(str(self.case))
        args = ['search', 'import', str(path), '--goal', 'Цель', '--dry-run', '--json']
        with mock.patch.dict(os.environ, {'KIN_MCP_INBOX': ''}):
            message, error = server.run_kin(args)
            self.assertTrue(error)
            self.assertIn('KIN_MCP_INBOX', message)
            self.assertTrue(server._blocked(['--lang', 'en', *args]))
        with mock.patch.dict(os.environ, {'KIN_MCP_INBOX': str(path.parent)}):
            message, error = server.run_kin(args)
            self.assertFalse(error, message)
            self.assertTrue(json.loads(message)['dry_run'])
        inside = self.case / 'inbox.json'; inside.write_bytes(path.read_bytes())
        with mock.patch.dict(os.environ, {'KIN_MCP_INBOX': ''}):
            self.assertFalse(server._blocked(['search', 'import', str(inside), '--goal', 'Цель']))

    def test_symlink_sources_and_input_escape_rejected(self):
        if os.name == 'nt':
            self.skipTest('Создание symlink требует отдельного права Windows')
        outside = Path(self.tmp.name) / 'outside'; outside.mkdir()
        link = self.case / 'input.json'; link.symlink_to(self.write_input(manual()))
        with mock.patch.dict(os.environ, {'KIN_MCP_INBOX': ''}):
            self.assertTrue(Server(str(self.case))._blocked(['search', 'import', str(link), '--goal', 'Цель']))
        link.unlink()
        sources = self.case / 'sources'
        (sources / 'README.md').unlink(); sources.rmdir(); sources.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(KinError):
            search_leads.import_leads(Case(self.case), self.write_input(manual()), 'Цель')
        self.assertEqual(list(outside.iterdir()), [])
        sources.unlink(); sources.mkdir()

    def test_referenced_report_still_has_no_public_file_or_private_metadata(self):
        rep = self.load(manual())
        pid = self.person('[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Учебный человек')
        self.kin('claim', 'add', '--type', 'birth', '--subject', pid, '--statement', 'Учебная версия рождения',
                 '--status', 'hypothesis', '--sources', rep['report_artifact'])
        pack, _ = publish.build(Case(self.case), 'public')
        self.assertEqual(len(pack['sources']), 1)
        public_source = pack['sources'][0]
        for field in ('file', 'sha256', 'notes', 'provenance'):
            self.assertNotIn(field, public_source)
        from kin import tree_data
        _, manifest = tree_data.build(Case(self.case), 'public', pack)
        self.assertFalse(manifest)

    def test_whitespace_new_basis_cannot_bypass_task_limit(self):
        self.kin('task', 'new', 'metric-books', '--goal', 'Учебная задача')
        for i in range(3):
            d = manual(); d['coverage'] = {'complete': True}; d['query'] = f'Окно {i}'
            self.load(d, '--task', 'T-0001')
        d = manual(); d['query'] = 'Совсем другой запрос'
        before = self.state()
        for basis in ('   ', '\t\n'):
            r = self.kin('search', 'import', str(self.write_input(d)), '--goal', 'Тест',
                         '--task', 'T-0001', '--new-basis', basis, ok=False)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn('лимит', r.stderr)
            self.assertEqual(before, self.state())

    def test_donor_browser_query_list_with_and_without_patterns(self):
        # Форма browser_import из familysearch_browser.py 1.46.0; все сведения вымышлены.
        for patterns in ([], [{'layer': 'name', 'label': 'synthetic', 'pattern': 'СИНТЕТИЧЕСКИЙ'}]):
            d = fs()
            d.update(transport='browser', query=patterns)
            d['coverage'] = {'complete': False, 'scope': 'targeted-browser-fragments', 'observed_rows': 1,
                             'matched_rows': 1, 'pages': [], 'index_completeness': 'not-established',
                             'unresolved_pages': [], 'not_indexed_pages': [], 'blocked_pages': []}
            record = d['candidates'][0]['record']
            record.update(browser_text='[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Учебная строка',
                          browser_url='https://www.familysearch.org/ark:/61903/3:1:SYNTHETIC-DEMO',
                          identifier_kind='local-browser-observation', raw={'browser_row': {'observed_id': 'synthetic-1'}})
            record['persons']['p1']['ark'] = ''
            rep = self.load(d, '--new-basis', 'Отдельный синтетический режим фильтра')
            row = Case(self.case).get(rep['search_id'])[1]
            self.assertEqual(json.loads(row['query']), patterns)
            self.assertEqual(row['result'], 'partial')
            source = Case(self.case).get(rep['lead_artifacts'][0])[1]
            self.assertEqual(source['url'], record['browser_url'])
        for patterns in ([None], [{'pattern': 'x'}]):
            d = fs(); d.update(transport='browser', query=patterns)
            before = self.state()
            r = self.kin('search', 'import', str(self.write_input(d)), '--goal', 'Тест', ok=False)
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(before, self.state())

    def test_empty_query_stays_invalid_outside_browser_format(self):
        for factory in (manual, fs, gwar):
            d = factory(); d['query'] = []
            before = self.state()
            r = self.kin('search', 'import', str(self.write_input(d)), '--goal', 'Тест', ok=False)
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(before, self.state())
