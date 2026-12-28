"""Только вымышленные наблюдения FamilySearch; сеть и авторизация не используются."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import Base, run  # noqa: E402
from kin import familysearch_fragments as fs  # noqa: E402
from kin.mcp_server import Server  # noqa: E402
from kin.store import Case, KinError  # noqa: E402


def fragment():
    return {"url": "https://www.familysearch.org/ark:/61903/3:1:SYNTHETIC-PAGE",
            "scope": {"image": "[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Один кадр"}, "captured_at": "2026-12-28T00:00:00Z",
            "rows": [{"name": "[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Учебное имя",
                      "text": "[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Учебная строка 1900",
                      "url": "https://www.familysearch.org/ark:/61903/1:1:SYNTHETIC-RECORD"}]}


class TestFamilySearchFragments(Base):
    def save(self, data, name='fragment.json'):
        path = Path(self.tmp.name) / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        return path

    def state(self):
        return {p.relative_to(self.case).as_posix(): p.read_bytes() for p in self.case.rglob('*') if p.is_file()}

    def test_end_to_end_analyze_then_import_creates_only_leads(self):
        inp = self.save(fragment()); out = Path(self.tmp.name) / 'results.json'
        before = self.state()
        self.kin('search', 'familysearch', str(inp), '--surnames', 'учебное', '--out', str(out))
        self.assertEqual(self.state(), before)
        result = json.loads(out.read_text(encoding='utf-8'))
        self.assertEqual(len(result['candidates']), 1)
        self.assertFalse(result['coverage']['complete'])
        rep = json.loads(self.kin('search', 'import', str(out), '--goal', 'Учебная проверка', '--json').stdout)
        self.assertEqual(rep['result'], 'partial')
        case = Case(self.case)
        self.assertEqual(len(case.rows('artifacts')), 2)
        for name in ('persons', 'mentions', 'claims', 'relationships'):
            self.assertFalse(case.rows(name))
        self.assertTrue(all(a['scan_publication'] == 'deny' and not a['independence_group'] for a in case.rows('artifacts')))
        self.assertEqual(self.audit()['errors'], [])

    def test_config_cli_patterns_and_matching_secondary_name(self):
        data = fragment()
        data['rows'][0]['people'] = [{'name': '[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Первое имя'},
                                   {'name': '[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Второе имя', 'label': 'подпись источника'}]
        cfg = self.save({'surnames': {'second': 'второе'}}, 'patterns.json')
        result = fs.analyze([self.save(data)], beacons=['1900'], config_path=cfg)
        hit = result['hits']['second'][0]
        self.assertEqual(hit['pid'], 'observed-2')
        self.assertFalse(hit['principal'])
        self.assertEqual(result['candidates'][0]['record']['persons']['observed-2']['indexed_label'], 'подпись источника')
        self.assertEqual(result['pattern_config']['sha256'], hashlib.sha256(cfg.read_bytes()).hexdigest())
        self.assertEqual({q['layer'] for q in result['query']}, {'surnames', 'beacons'})

    def test_text_only_match_not_assigned_to_person(self):
        result = fs.analyze([self.save(fragment())], beacons=['1900'])
        hit = result['hits']['1900'][0]
        self.assertIsNone(hit['pid']); self.assertIsNone(hit['principal'])
        self.assertEqual(hit['match_scope'], 'observed-fragment')

    def test_no_patterns_includes_all_rows_and_empty_query(self):
        result = fs.analyze([self.save(fragment())])
        self.assertEqual(result['query'], [])
        self.assertEqual(len(result['candidates']), 1)
        self.assertFalse(result['hits'])

    def test_no_match_is_partial_after_import(self):
        inp = self.save(fragment()); out = Path(self.tmp.name) / 'results.json'
        self.kin('search', 'familysearch', str(inp), '--surnames', 'NO-SYNTHETIC-MATCH', '--out', str(out))
        data = json.loads(out.read_text(encoding='utf-8'))
        self.assertEqual(data['coverage']['observed_rows'], 1)
        self.assertEqual(data['coverage']['matched_rows'], 0)
        self.assertEqual(len(data['registry']), 1)
        rep = json.loads(self.kin('search', 'import', str(out), '--goal', 'Учебная проверка', '--json').stdout)
        self.assertEqual(rep['result'], 'partial')
        self.assertEqual(rep['lead_artifacts'], [])

    def test_empty_pages_unknown_not_indexed_and_blocked(self):
        for state, field, expected in (('unresolved', 'unresolved_pages', 'partial'),
                                       ('not-indexed', 'not_indexed_pages', 'partial'),
                                       ('blocked', 'blocked_pages', 'blocked')):
            with self.subTest(state=state):
                d = fragment(); d.update(rows=[], index_state=state, state_evidence='[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Наблюдаемое сообщение')
                inp = self.save(d); result = fs.analyze([inp])
                self.assertEqual(result['coverage'][field], [d['url']])
                out = Path(self.tmp.name) / (state+'.json'); fs.write_result(out, result, [inp])
                rep = json.loads(self.kin('search', 'import', str(out), '--goal', state,
                                          '--new-basis', 'Отдельный учебный сценарий', '--json').stdout)
                self.assertEqual(rep['result'], expected)
                self.assertFalse(result['coverage']['complete'])

    def test_loading_and_inconsistent_states_rejected(self):
        bad = [{'loading': True}, {'index_state': 'blocked'}, {'index_state': 'indexed', 'rows': []},
               {'index_state': 'not-indexed', 'rows': [], 'state_evidence': ''}, {'loading': 'false'}]
        for change in bad:
            with self.subTest(change=change), self.assertRaises(KinError):
                fs.analyze([self.save({**fragment(), **change})])
        d = fragment(); d.update(rows=[], loading=True)
        self.assertEqual(fs.analyze([self.save(d)])['coverage']['unresolved_pages'], [d['url']])

    def test_repeated_record_keeps_all_locations_and_inputs(self):
        a = fragment(); b = copy.deepcopy(a)
        b['url'] = 'https://www.familysearch.org/ark:/61903/3:1:SYNTHETIC-OTHER'
        b['scope'] = {'image': '[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Другой фрагмент'}
        result = fs.analyze([self.save(a, 'a.json'), self.save(b, 'b.json')])
        self.assertEqual(result['coverage']['observed_rows'], 1)
        self.assertEqual(result['coverage']['observed_row_occurrences'], 2)
        self.assertEqual(len(result['inputs']), 2)
        self.assertEqual(len(result['candidates']), 1)
        self.assertEqual(len(result['candidates'][0]['locations']), 2)

    def test_conflicting_record_is_not_silently_selected(self):
        a = fragment(); b = copy.deepcopy(a); b['rows'][0]['text'] += ' иной текст'
        with self.assertRaises(KinError):
            fs.analyze([self.save(a, 'a.json'), self.save(b, 'b.json')])

    def test_local_observation_ids_namespaced_by_image(self):
        d = fragment(); row = d['rows'][0]
        row.update(observed_id='row-1', url='https://www.familysearch.org/ark:/61903/3:1:SYNTHETIC-ONE')
        second = copy.deepcopy(row); second['url'] = 'https://www.familysearch.org/ark:/61903/3:1:SYNTHETIC-TWO'
        d['rows'].append(second)
        result = fs.analyze([self.save(d)])
        self.assertEqual(len({c['rid'] for c in result['candidates']}), 2)
        for c in result['candidates']:
            self.assertTrue(c['rid'].startswith('browser-observation:'))
            self.assertEqual(c['record']['identifier_kind'], 'local-browser-observation')
            self.assertFalse(c['record']['persons']['principal']['ark'])
            self.assertEqual(c['record']['raw']['browser_row']['observed_id'], 'row-1')

    def test_hashes_utf8_bom_and_original_row_fields_preserved(self):
        d = fragment(); d['rows'][0]['extra_observed_label'] = 'необязательная подпись'
        inp = self.save(d); inp.write_bytes(b'\xef\xbb\xbf'+inp.read_bytes()); before = inp.read_bytes()
        result = fs.analyze([inp])
        self.assertEqual(result['inputs'][0]['sha256'], hashlib.sha256(before).hexdigest())
        self.assertEqual(inp.read_bytes(), before)
        self.assertEqual(result['candidates'][0]['record']['raw']['browser_row'], d['rows'][0])
        self.assertEqual(result['coverage']['pages'][0]['captured_at'], d['captured_at'])

    def test_stable_output_rerun_is_noop_in_search_import(self):
        inp = self.save(fragment())
        first = self.kin('search', 'familysearch', str(inp)).stdout
        second = self.kin('search', 'familysearch', str(inp)).stdout
        self.assertEqual(first, second)
        out = Path(self.tmp.name) / 'results.json'; out.write_text(first, encoding='utf-8')
        args = ['search', 'import', str(out), '--goal', 'Учебная проверка', '--json']
        self.kin(*args); before = self.state(); rep = json.loads(self.kin(*args).stdout)
        self.assertFalse(rep['new_search']); self.assertEqual(rep['new_artifacts'], 0)
        self.assertEqual(before, self.state())

    def test_invalid_patterns_and_duplicate_labels(self):
        cases = [([], [], []), ({'unknown': {}}, [], []), ({'surnames': []}, [], []),
                 ({'surnames': {'a': '['}}, [], []), ({'surnames': {'a': ''}}, [], []),
                 ({'surnames': {'same': 'x'}, 'beacons': {'same': 'y'}}, [], []),
                 ({}, ['same'], ['same'])]
        for config, names, words in cases:
            with self.subTest(config=config, names=names), self.assertRaises(KinError):
                fs.compile_patterns(config, names, words)

    def test_malformed_nested_rows_fail_without_traceback_or_output(self):
        cases = [{'rows': [None]}, {'rows': [{'name': '', 'text': 'x'}]}, {'scope': []}, {'captured_at': {}},
                 {'rows': [{**fragment()['rows'][0], 'people': 'bad'}]},
                 {'rows': [{**fragment()['rows'][0], 'people': [{'name': 'x', 'label': []}]}]},
                 {'rows': [{**fragment()['rows'][0], 'observed_id': ' '}]}, {'state_evidence': 1}]
        for i, change in enumerate(cases):
            inp = self.save({**fragment(), **change}); out = Path(self.tmp.name) / f'bad-{i}.json'
            r = self.kin('search', 'familysearch', str(inp), '--out', str(out), ok=False)
            self.assertNotEqual(r.returncode, 0); self.assertNotIn('Traceback', r.stderr)
            self.assertFalse(out.exists())

    def test_urls_reject_other_hosts_credentials_and_wrong_ark_kind(self):
        bad = ['https://familysearch.org.invalid/ark:/61903/1:1:ID', 'http://www.familysearch.org/ark:/61903/1:1:ID',
               'https://name:password@www.familysearch.org/ark:/61903/1:1:ID',  # check_repo: allow — synthetic credentials, rejection test
               'https://www.familysearch.org/ark:/61903/3:1:SYNTHETIC', 'https://[bad',
               'https://www.familysearch.org/ark:/61903/1:1:BAD\nID', 1]
        for url in bad:
            d = fragment(); d['rows'][0]['url'] = url
            with self.subTest(url=url), self.assertRaises(KinError):
                fs.analyze([self.save(d)])

    def test_strict_json_and_bad_config_fail_before_output(self):
        for content in ('[]', '{"rows":[],"rows":[]}', '{"x":NaN}'):
            inp = self.save({}); inp.write_text(content, encoding='utf-8')
            with self.assertRaises(KinError):
                fs.analyze([inp])
        inp = self.save(fragment()); cfg = self.save([], 'config.json')
        with self.assertRaises(KinError):
            fs.analyze([inp], config_path=cfg)

    def test_output_never_overwrites_input_config_or_existing_file(self):
        inp = self.save(fragment()); cfg = self.save({'surnames': {}}, 'config.json')
        result = fs.analyze([inp], config_path=cfg)
        for path in (inp, cfg):
            before = path.read_bytes()
            with self.assertRaises(KinError):
                fs.write_result(path, result, [inp, cfg])
            self.assertEqual(before, path.read_bytes())
        out = self.save({'unrelated': True}, 'output.json'); before = out.read_bytes()
        with self.assertRaises(FileExistsError):
            fs.write_result(out, result, [inp, cfg])
        self.assertEqual(out.read_bytes(), before)

    def test_standalone_command_works_without_a_case(self):
        inp = self.save(fragment())
        data = json.loads(run('search', 'familysearch', str(inp)).stdout)
        self.assertEqual(data['source'], 'familysearch')
        self.assertFalse(data['coverage']['complete'])

    def test_mcp_checks_every_fragment_and_config_and_allows_inbox(self):
        outside = self.save(fragment()); inside = self.case / 'fragment.json'; inside.write_bytes(outside.read_bytes())
        config = self.save({'surnames': {'synthetic': 'учебное'}}, 'config.json')
        server = Server(str(self.case))
        with mock.patch.dict(os.environ, {'KIN_MCP_INBOX': ''}):
            self.assertIn('KIN_MCP_INBOX', server._blocked(['search', 'familysearch', str(inside), str(outside)]))
            self.assertIn('KIN_MCP_INBOX', server._blocked(['search', 'familysearch', str(inside), '--config', str(config)]))
            text, error = server.run_kin(['search', 'familysearch', str(inside)])
            self.assertFalse(error, text); self.assertEqual(json.loads(text)['source'], 'familysearch')
        with mock.patch.dict(os.environ, {'KIN_MCP_INBOX': str(outside.parent)}):
            self.assertFalse(server._blocked(['search', 'familysearch', str(inside), str(outside), '--config', str(config)]))

    def test_mcp_output_and_case_switch_are_blocked(self):
        inp = self.case / 'fragment.json'; inp.write_bytes(self.save(fragment()).read_bytes())
        server = Server(str(self.case))
        self.assertTrue(server._blocked(['search', 'familysearch', str(inp), '--out', str(self.case / 'out.json')]))
        self.assertTrue(server._blocked(['--case', str(self.case.parent / 'other'), 'search', 'familysearch', str(inp)]))

    def test_mcp_symlink_fragment_and_config_escape_are_blocked(self):
        if os.name == 'nt':
            self.skipTest('Создание symlink требует отдельного права Windows')
        target = self.save(fragment()); link = self.case / 'link.json'; link.symlink_to(target)
        inside = self.case / 'input.json'; inside.write_bytes(target.read_bytes())
        server = Server(str(self.case))
        with mock.patch.dict(os.environ, {'KIN_MCP_INBOX': ''}):
            for args in (['search', 'familysearch', str(link)],
                         ['search', 'familysearch', str(inside), '--config', str(link)]):
                self.assertIn('KIN_MCP_INBOX', server._blocked(args))

    def test_header_name_is_searched_without_assigning_it_to_people(self):
        data = fragment()
        row = data['rows'][0]
        row['name'] = '[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Заголовочное имя'
        row['text'] = '[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Текст 1900'
        row['people'] = [{'name': '[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Другое имя'}]
        result = fs.analyze([self.save(data)], surnames=['заголовочное'])
        self.assertEqual(len(result['candidates']), 1)
        hit = result['hits']['заголовочное'][0]
        self.assertEqual(hit['name'], row['name'])
        self.assertIsNone(hit['pid']); self.assertIsNone(hit['principal'])
        observed = result['candidates'][0]['record']['persons']
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed['observed-1']['name'], row['people'][0]['name'])
