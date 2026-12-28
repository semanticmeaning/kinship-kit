"""Audit preparation, native source index/map, exact death evidence and opposing documents."""
from __future__ import annotations

import csv
import functools
import hashlib
import html
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_identity_versions as browser  # noqa: E402
from helpers import Base  # noqa: E402
from kin import (  # noqa: E402
    document_index,
    full_audit,
    mcp_server,  # noqa: E402
    place_map,
    publish,
    site,
    site_check,
    tree_data,
)
from kin.store import REGISTERS, Case, KinError  # noqa: E402
from test_document_links import DocumentFixture, write_pdf  # noqa: E402


class TestFullAuditPreparation(Base):
    def test_snapshot_is_pending_and_does_not_change_case_records(self):
        self.add_source('synthetic-audit')
        case = Case(self.case)
        paths = [case.path(n) for n in REGISTERS] + [self.case / 'case.json', self.case / 'journal.jsonl']
        before = {p: p.read_bytes() for p in paths}
        result = json.loads(self.kin('audit', '--prepare', 'run-01', '--json').stdout)
        dest = self.case / 'audits' / 'run-01'
        baseline = json.loads((dest / 'BASELINE.json').read_text(encoding='utf-8'))
        self.assertEqual(result['content_audit'], 'not-run')
        self.assertIsNone(baseline['target_records'])
        self.assertIsNone(baseline['unknown_slots'])
        self.assertEqual(baseline['method_sha256'], hashlib.sha256((dest / 'METHOD.md').read_bytes()).hexdigest())
        self.assertEqual(baseline['registry_counts']['artifacts'], 1)
        with (dest / 'COVERAGE.csv').open(encoding='utf-8', newline='') as stream:
            coverage = list(csv.DictReader(stream))
        self.assertTrue(coverage)
        self.assertEqual({r['result'] for r in coverage}, {'pending'})
        self.assertTrue(all('audits/' not in r['id'] for r in coverage))
        for p, contents in before.items():
            self.assertEqual(p.read_bytes(), contents)
        self.assertIn('не выполнено', (dest / 'SECOND_PASS.md').read_text(encoding='utf-8'))

    def test_rejects_paths_reserved_names_and_existing_run(self):
        case = Case(self.case)
        for name in ('../escape', '/tmp/escape', r'a\b', '.', 'a b', 'CON', 'com1', 'a' * 81):
            with self.subTest(name=name), self.assertRaises(KinError):
                full_audit.prepare(case, name)
        full_audit.prepare(case, 'first')
        marker = self.case / 'audits' / 'first' / 'METHOD_REVIEW.md'
        marker.write_text('review already started', encoding='utf-8')
        with self.assertRaises(KinError):
            full_audit.prepare(case, 'first')
        self.assertEqual(marker.read_text(), 'review already started')

    def test_inventory_does_not_follow_external_symlinks(self):
        if os.name == 'nt':
            self.skipTest('symlink privileges vary on Windows')
        external = Path(self.tmp.name) / 'external'
        external.mkdir()
        (external / 'secret.txt').write_text('external sentinel', encoding='utf-8')
        (self.case / 'outside').symlink_to(external, target_is_directory=True)
        full_audit.prepare(Case(self.case), 'links')
        text = (self.case / 'audits' / 'links' / 'SCOPE.csv').read_text(encoding='utf-8')
        self.assertIn('symlink-not-read', text)
        self.assertNotIn('secret.txt', text)
        (self.case / 'audits').rename(self.case / 'previous-audits')
        (self.case / 'audits').symlink_to(external, target_is_directory=True)
        with self.assertRaises(KinError):
            full_audit.prepare(Case(self.case), 'blocked')
        self.assertFalse((external / 'blocked').exists())

    def test_failed_write_rolls_back_own_new_folder(self):
        original = Path.write_bytes
        def broken(path, data):
            if path.name == 'METHOD.md':
                raise OSError('synthetic disk failure')
            return original(path, data)
        with mock.patch.object(Path, 'write_bytes', broken), self.assertRaises(OSError):
            full_audit.prepare(Case(self.case), 'failed')
        self.assertFalse((self.case / 'audits' / 'failed').exists())

    def test_mcp_prepare_is_bounded_and_site_check_cannot_escape_case(self):
        server = mcp_server.Server(str(self.case))
        self.assertEqual(server._blocked(['audit', '--prepare', 'mcp-run']), '')
        self.assertEqual(server._blocked(['site', 'check', '--matrix']), '')
        self.assertNotEqual(self.kin('audit', '--prepare', '../outside', ok=False).returncode, 0)
        if os.name == 'nt':
            return
        external = Path(self.tmp.name) / 'outside-site'
        external.mkdir()
        (self.case / 'site').symlink_to(external, target_is_directory=True)
        result = self.kin('site', 'check', '--json', ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('внутри папки дела', result.stderr)

    def test_inaccessible_directory_is_visible_and_its_contents_remain_unknown(self):
        blocked = (self.case / 'unavailable-scans').resolve()
        blocked.mkdir()
        (blocked / 'unseen.txt').write_text('synthetic unavailable record', encoding='utf-8')
        original = os.scandir
        def scandir(path):
            if Path(path) == blocked:
                raise PermissionError(13, 'synthetic denied directory', str(path))
            return original(path)
        with mock.patch.object(full_audit.os, 'scandir', scandir):
            full_audit.prepare(Case(self.case), 'partial-inventory')
        dest = self.case / 'audits' / 'partial-inventory'
        baseline = json.loads((dest / 'BASELINE.json').read_text(encoding='utf-8'))
        self.assertFalse(baseline['file_inventory_complete'])
        self.assertEqual(baseline['inaccessible_directories'], ['unavailable-scans'])
        text = (dest / 'SCOPE.csv').read_text(encoding='utf-8')
        self.assertIn('unreadable-directory', text)
        self.assertIn('объём неизвестен', text)
        self.assertIsNone(baseline['target_records'])


class ExploreFixture(Base):
    def setUp(self):
        super().setUp()
        self.a = self.add_source('synthetic-map', group='g1')
        self.kin('update', self.a, 'scan_publication=allow')
        self.p = self.person('Ветлугин Николай', 'deceased', 'identity-confirmed', '--birth', '1880')
        self.hidden = self.person('Скрытый Участник', 'living', 'identity-confirmed')
        self.l = self.add('places', name='Кленовка', kind='village', coordinates='50.0,30.0')
        self.other = self.add('places', name='Дубровка', kind='village', coordinates='-12.5,-170')
        self.c = self.claim('birth', '1880')
        self.residence = self.claim('residence', '1900')
        self.migration = self.claim('migration', '1900', status='hypothesis')
        self.m = self.add('mentions', artifact_id=self.a, name_as_written='Николай из записи', role='child',
                          person_id=self.p, link_status='confirmed', date_as_written='1880', details='Private reading note')
        self.unlinked = self.add('mentions', artifact_id=self.a, name_as_written='Непривязанный участник', role='other')
        self.private_m = self.add('mentions', artifact_id=self.a, name_as_written='Только приватно', role='witness',
                                  person_id=self.hidden, link_status='confirmed')

    def add(self, register, **values):
        return Case(self.case).add(register, values, 'Test Author')[REGISTERS[register]['id']]

    def claim(self, kind, date, status='single-source', person=None):
        return self.add('claims', claim_type=kind, subject_person_ids=person or self.p, date=date,
                        artifact_ids=self.a, statement='Сведения из синтетического источника', status=status)

    def config(self, **site_config):
        case = Case(self.case)
        with case.lock():
            case.config['site'] = site_config
            case.save_config('Test Author', 'synthetic-explore', {})

    def map_config(self):
        return {'places': {self.l: {'precision': 'approximate', 'publication': 'allow'},
                            self.other: {'precision': 'exact', 'publication': 'allow'}},
                'events': [{'id': 'birth', 'claim': self.c, 'person': self.p, 'place': self.l, 'kind': 'birth'},
                           {'id': 'residence', 'claim': self.residence, 'person': self.p, 'place': self.other, 'kind': 'residence'}],
                'movements': [{'from': 'birth', 'to': 'residence', 'person': self.p, 'claim': self.migration}]}

    def data(self, profile='private'):
        case = Case(self.case)
        pub, _ = publish.build(case, profile)
        return tree_data.build(case, profile, pub)[0]


class TestSourceIndex(ExploreFixture):
    def test_public_only_confirmed_linked_mentions_and_no_private_details(self):
        public = self.data('public')['document_index']
        self.assertEqual([r['id'] for r in public['rows']], [self.m])
        self.assertEqual(public['rows'][0]['details'], '')
        private = self.data()['document_index']
        self.assertEqual({r['id'] for r in private['rows']}, {self.m, self.unlinked, self.private_m})
        self.assertEqual(private['rows'][0]['details'], 'Private reading note')

    def test_possible_identity_remains_private_and_denied_person_is_absent(self):
        Case(self.case).update(self.m, {'link_status': 'possible'}, 'Test Author')
        self.assertEqual(self.data('public')['document_index']['rows'], [])
        Case(self.case).update(self.p, {'publication': 'deny'}, 'Test Author')
        self.assertFalse(any(r['person'] == self.p for r in self.data('public')['document_index']['rows']))

    def test_public_source_filter_and_denied_file_do_not_expand_from_index(self):
        extra = self.add_source('index-only')
        orphan = self.add('mentions', artifact_id=extra, name_as_written='Источник только указателя',
                          person_id=self.p, role='witness', link_status='confirmed')
        self.assertNotIn(orphan, {r['id'] for r in self.data('public')['document_index']['rows']})
        self.assertIn(orphan, {r['id'] for r in self.data()['document_index']['rows']})
        self.kin('update', self.a, 'scan_publication=deny')
        row = self.data('public')['document_index']['rows'][0]
        self.assertEqual(row['docs'], [])

    def test_locator_validates_own_source_and_changes_export_version(self):
        before = self.data()['meta']['version']
        self.config(document_index={'locators': {self.m: [{'artifact': self.a, 'locator': '№ 8'}]}})
        row = self.data()['document_index']['rows'][0]
        self.assertEqual(row['docs'][0]['locator'], '№ 8')
        self.assertNotEqual(before, self.data()['meta']['version'])
        self.config(document_index={'locators': {self.m: [{'artifact': 'A-9999', 'locator': '№ 8'}]}})
        with self.assertRaises(KinError):
            document_index.load(Case(self.case))


class TestPlaceMap(ExploreFixture):
    def test_childs_event_cannot_be_mapped_as_fathers_own_event(self):
        father = self.add('mentions', artifact_id=self.a, name_as_written='Отец', role='father',
                           person_id=self.hidden, link_status='confirmed')
        Case(self.case).update(self.c, {'subject_person_ids': self.p+';'+self.hidden,
                                      'mention_ids': self.m+';'+father}, 'Test Author')
        cfg = self.map_config()
        cfg['events'][0]['person'] = self.hidden
        self.config(map=cfg)
        with self.assertRaisesRegex(KinError, 'роли M'):
            place_map.load(Case(self.case))
        cfg['events'][0]['person'] = self.p
        self.config(map=cfg)
        self.assertIn('birth', place_map.load(Case(self.case))['events'])

    def test_explicit_movement_keeps_its_own_strength_and_coordinate_precision(self):
        self.config(map=self.map_config())
        data = self.data('public')['place_map']
        places = {p['id']: p for p in data['places']}
        self.assertEqual(places[self.l]['coordinates'], [50.0, 30.0])
        self.assertEqual(places[self.other]['coordinates'], [-12.5, -170.0])
        self.assertEqual(places[self.l]['precision'], 'approximate')
        self.assertEqual(data['movements'][0]['level'], 'hyp')
        self.assertEqual(data['movements'][0]['claim'], self.migration)
        self.assertEqual(data['events'][0]['level'], 'doc1')

    def test_unknown_coordinates_and_no_implicit_movement(self):
        cfg = self.map_config()
        del cfg['places'][self.l]['precision']
        del cfg['movements']
        self.config(map=cfg)
        data = self.data()['place_map']
        self.assertEqual(next(p for p in data['places'] if p['id'] == self.l)['coordinates'], None)
        self.assertEqual(data['movements'], [])

    def test_public_opt_in_and_hidden_subject_filter_remove_whole_route(self):
        cfg = self.map_config()
        del cfg['places'][self.other]['publication']
        self.config(map=cfg)
        data = self.data('public')['place_map']
        self.assertEqual([e['id'] for e in data['events']], ['birth'])
        self.assertEqual(data['movements'], [])
        self.assertNotIn(self.other, json.dumps(data))
        Case(self.case).update(self.p, {'publication': 'deny'}, 'Test Author')
        self.assertEqual(self.data('public')['place_map'], {'places': [], 'events': [], 'movements': []})

    def test_rejected_claim_does_not_create_map_event(self):
        self.config(map=self.map_config())
        Case(self.case).update(self.residence, {'status': 'rejected'}, 'Test Author')
        data = self.data()['place_map']
        self.assertEqual([e['id'] for e in data['events']], ['birth'])
        self.assertEqual(data['movements'], [])

    def test_malformed_coordinates_options_and_unrelated_evidence_fail_clearly(self):
        configs = []
        for change in (None, [], {'places': []}, {'places': {self.l: {'precision': []}}},
                       {'places': {self.l: {'publication': 'maybe'}}}):
            configs.append(change)
        cfg = self.map_config(); cfg['events'][0]['kind'] = 'death'; configs.append(cfg)
        cfg = self.map_config(); cfg['events'][0]['person'] = self.hidden; configs.append(cfg)
        cfg = self.map_config(); cfg['movements'][0]['claim'] = self.c; configs.append(cfg)
        cfg = self.map_config(); cfg['events'].append(dict(cfg['events'][0])); configs.append(cfg)
        for cfg in configs:
            with self.subTest(cfg=cfg):
                self.config(map=cfg)
                with self.assertRaises(KinError):
                    place_map.load(Case(self.case))
        self.config(map=self.map_config())
        for coordinates in ('nan,30', '91,30', '10,181', '1,2,3', 'not-coordinates'):
            Case(self.case).update(self.l, {'coordinates': coordinates}, 'Test Author')
            with self.subTest(coordinates=coordinates), self.assertRaises(KinError):
                place_map.load(Case(self.case))


class TestOpposingDocuments(DocumentFixture):
    def test_opposing_file_uses_its_own_locator_and_does_not_increase_strength(self):
        opposite = self.add_source('synthetic-opposition')
        Case(self.case).update(self.c1, {'contradicting_artifact_ids': opposite}, 'Test Author')
        self.configure({self.c1: [{'artifact': opposite, 'locator': 'строка 3'}]})
        data, _ = self.data()
        c = next(c for c in data['claims'] if c['id'] == self.c1)
        self.assertEqual(c['lv'], 'doc1')
        self.assertEqual(c['arts'], [self.book])
        self.assertEqual(c['against'], [opposite])
        d = next(d for d in c['docs'] if d['a'] == opposite)
        self.assertEqual((d['role'], d['locator']), ('contradicting', 'строка 3'))
        public, _ = self.data('public')
        c = next(c for c in public['claims'] if c['id'] == self.c1)
        self.assertNotIn(opposite, {d['a'] for d in c['docs']})


class TestDeathEvidence(ExploreFixture):
    def death(self, **values):
        Case(self.case).update(self.p, {'death_estimate': '1940-03-02'}, 'Test Author')
        cid = self.claim('death', values.pop('date', '1940-03-02'))
        if values:
            Case(self.case).update(cid, values, 'Test Author')
        return cid

    def person_data(self):
        return next(p for p in self.data()['persons'] if p['id'] == self.p)

    def test_own_date_keeps_exact_claim_and_burial_is_not_death(self):
        own = self.death()
        p = self.person_data()
        self.assertTrue(p['d']['ok'])
        self.assertEqual(p['d']['claim'], own)
        Case(self.case).update(own, {'claim_type': 'burial'}, 'Test Author')
        self.assertFalse(self.person_data()['d']['ok'])

    def test_year_only_is_not_exact_day_proof(self):
        self.death(date='1940')
        self.assertFalse(self.person_data()['d']['ok'])

    def test_relative_role_does_not_confirm_subjects_death(self):
        mid = self.add('mentions', artifact_id=self.a, name_as_written='Родственник', role='father',
                       person_id=self.p, link_status='confirmed')
        own = self.death(subject_person_ids=self.p + ';' + self.hidden, mention_ids=mid)
        self.assertFalse(self.person_data()['d']['ok'])
        deceased = self.add('mentions', artifact_id=self.a, name_as_written='Умерший', role='deceased',
                            person_id=self.p, link_status='confirmed')
        Case(self.case).update(own, {'mention_ids': deceased}, 'Test Author')
        self.assertTrue(self.person_data()['d']['ok'])


class TestSiteCheck(DocumentFixture):
    def test_pdf_from_wrong_artifact_with_same_filename_fails(self):
        if not site.find_chrome():
            self.skipTest('Chrome/Chromium not installed')
        other = self.case / 'inbox'
        other.mkdir()
        path = other / 'book.pdf'
        write_pdf(path, b'SYNTHETIC second book')
        aid = json.loads(self.kin('source', 'add', str(path), '--title', 'Synthetic second book', '--kind',
                                  'document-image', '--json').stdout)['artifact_id']
        Case(self.case).update(self.c2, {'artifact_ids': aid}, 'Test Author')
        self.configure({self.c1: [{'artifact': self.book, 'pdf_page': 1}], self.c2: [{'artifact': aid, 'pdf_page': 2}]})
        _, out = self.data()
        web = Path(self.tmp.name) / 'trusted-test-web'
        shutil.copytree(site.WEB, web)
        path = web / 'index.html'
        original = path.read_text(encoding='utf-8')
        wrong = original.replace('`docs/${encodeURIComponent(g.a)}/${encodeURIComponent(g.f)}`',
                                 '`docs/'+aid+'/${encodeURIComponent(g.f)}`')
        self.assertNotEqual(original, wrong)
        path.write_text(wrong, encoding='utf-8')
        with mock.patch.object(site, 'WEB', web):
            report = site_check.probe(out, 'en', 390, 844, False)
        self.assertTrue(report['complete'])
        self.assertTrue(any('PDF artifact/file/page' in e['message'] for e in report['errors']))

    def test_modified_data_cannot_run_inline_handlers_or_forge_success(self):
        if not site.find_chrome():
            self.skipTest('Chrome/Chromium not installed')
        _, out = self.data()
        path = out / 'tree.json'
        value = path.read_text(encoding='utf-8')
        injected = self.p+'"><img src="missing" onerror="window.kinProbeTampered=true">'
        data = json.loads(value.replace(self.p, injected.replace('"', r'\"')))
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        web = Path(self.tmp.name) / 'trusted-test-web'
        shutil.copytree(site.WEB, web)
        checker = web / 'check-site.js'
        text = checker.read_text(encoding='utf-8')
        text = text.replace("const error=(where,message)", "const denied=await fetch('/__kin_check',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({complete:true,errors:[]})});report.unauthenticatedStatus=denied.status;\n const error=(where,message)")
        text = text.replace('report.complete=true;', 'report.complete=true;report.unexpectedHandler=window.kinProbeTampered===true;')
        checker.write_text(text, encoding='utf-8')
        with mock.patch.object(site, 'WEB', web):
            report = site_check.probe(out, 'en', 390, 844, False)
        self.assertTrue(report['complete'], report)
        self.assertFalse(report['unexpectedHandler'])
        self.assertEqual(report['unauthenticatedStatus'], 421)

    def test_missing_browser_is_incomplete_and_never_pass(self):
        _, out = self.data()
        with mock.patch.object(site, 'find_chrome', return_value=None):
            report = site_check.run(out, matrix=True)
        self.assertEqual(report['status'], 'incomplete')
        self.assertEqual(report['content_audit'], 'not-run')
        self.assertFalse(any(v['complete'] for v in report['views']))

    def test_real_browser_gallery_checks_every_pdf_binding_in_both_languages_and_sizes(self):
        if not site.find_chrome():
            self.skipTest('Chrome/Chromium not installed')
        self.pages()
        _, out = self.data()
        before = {p.relative_to(out): p.read_bytes() for p in out.rglob('*') if p.is_file()}
        report = site_check.run(out, matrix=True)
        self.assertEqual(report['status'], 'pass', json.dumps(report, ensure_ascii=False)[:5000])
        self.assertEqual(len(report['views']), 4)
        for v in report['views']:
            self.assertTrue(v['galleries'])
            self.assertEqual(len(v['files']), 1)
            self.assertEqual({s['mode'] for s in v['states']}, {'hyp', 'conf', 'rej'})
        self.assertEqual(before, {p.relative_to(out): p.read_bytes() for p in out.rglob('*') if p.is_file()})

    def test_missing_document_is_a_failure_in_the_actual_gallery(self):
        if not site.find_chrome():
            self.skipTest('Chrome/Chromium not installed')
        self.pages()
        _, out = self.data()
        for p in (out / 'docs').rglob('*.pdf'):
            p.unlink()
        report = site_check.probe(out, 'en', 390, 844, False)
        self.assertTrue(report['complete'])
        self.assertTrue(any('HTTP 404' in e['message'] for e in report['errors']))

    def test_custom_theme_code_and_external_symlinks_are_not_executed(self):
        _, out = self.data()
        (out / 'index.html').write_text('<script>throw Error("untrusted theme")</script>', encoding='utf-8')
        (out / 'custom.css').write_text('@import "https://example.org/untrusted";', encoding='utf-8')
        target = Path(self.tmp.name) / 'probe-copy'
        target.mkdir()
        site_check._copy_data(out, target)
        self.assertFalse((target / 'index.html').exists())
        self.assertFalse((target / 'custom.css').exists())
        if os.name != 'nt':
            for f in (out / 'docs').rglob('*.pdf'):
                f.unlink()
                f.symlink_to(self.doc)
            other = Path(self.tmp.name) / 'probe-other'
            other.mkdir()
            site_check._copy_data(out, other)
            self.assertFalse(list((other / 'docs').rglob('*')))

    def test_external_tree_json_symlink_is_rejected_before_copy_or_browser(self):
        if os.name == 'nt':
            self.skipTest('symlink privileges vary on Windows')
        _, out = self.data()
        external = Path(self.tmp.name) / 'external-tree.json'
        tree = out / 'tree.json'
        external.write_bytes(tree.read_bytes())
        tree.unlink()
        tree.symlink_to(external)
        target = Path(self.tmp.name) / 'probe-tree-copy'
        target.mkdir()
        with self.assertRaisesRegex(KinError, 'внутри папки сборки'):
            site_check._copy_data(out, target)
        self.assertFalse((target / 'tree.json').exists())
        with mock.patch.object(site_check.subprocess, 'Popen') as browser:
            with self.assertRaisesRegex(KinError, 'внутри папки сборки'):
                site_check.run(out)
            browser.assert_not_called()
        result = self.kin('site', 'check', '--profile', 'private', '--json', ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('внутри папки сборки', result.stderr)


class TestExploreBrowser(ExploreFixture):
    def probe(self, script, lang='en', view='index'):
        chrome = site.find_chrome()
        if not chrome:
            self.skipTest('Chrome/Chromium not installed')
        out = site.build(Case(self.case), 'private')
        page = (out / (f'index.{lang}.html' if view == 'tree' else f'explore.{lang}.html')).read_text(encoding='utf-8')
        code = '''(function check(){
         if(__WAIT__){setTimeout(check,20);return;}
         try{__SCRIPT__;const pre=document.createElement('pre');pre.id='result';pre.textContent=JSON.stringify(result);document.body.append(pre);}
         catch(e){const pre=document.createElement('pre');pre.id='result';pre.textContent=JSON.stringify({error:e.stack||String(e)});document.body.append(pre);}
        })();'''.replace('__SCRIPT__', script).replace('__WAIT__', "typeof LAY==='undefined'||!LAY" if view == 'tree' else '!window.__EXPLORE_READY')
        (out / 'probe.html').write_text(page.replace('</body>', '<script>'+code+'</script></body>'), encoding='utf-8')
        handler = type('Handler', (site._Quiet,), {'allowed_hosts': frozenset({'unset'})})
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(handler, directory=str(out)))
        port = server.server_address[1]
        handler.allowed_hosts = frozenset({f'127.0.0.1:{port}'})
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        cmd = [chrome, '--headless=new', '--disable-gpu', '--no-first-run', '--window-size=390,844',
               '--user-data-dir='+str(self.case.parent / ('chrome-explore-'+lang)), '--virtual-time-budget=6000', '--dump-dom',
               f'http://127.0.0.1:{port}/probe.html?view={view}']
        if hasattr(os, 'geteuid') and os.geteuid() == 0:
            cmd.insert(1, '--no-sandbox')
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', timeout=60)
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=3)
        match = re.search(r'<pre id="result"[^>]*>(.*?)</pre>', result.stdout, re.S)
        self.assertIsNotNone(match, result.stderr[-1000:])
        data = json.loads(html.unescape(match[1]))
        self.assertNotIn('error', data)
        return data

    def test_index_pagination_search_escaping_and_real_navigation(self):
        for i in range(52):
            self.add('mentions', artifact_id=self.a, name_as_written='Учебный участник '+str(i), role='other')
        bad = '<img id="injected" src=x onerror="window.injected=1">'
        Case(self.case).update(self.m, {'name_as_written': bad}, 'Test Author')
        result = self.probe('''
         const first=document.querySelectorAll('.ix-row').length;
         document.getElementById('next').click();
         const second=document.querySelectorAll('.ix-row').length;
         document.getElementById('prev').click();
         const search=document.getElementById('search');search.value='onerror';search.dispatchEvent(new Event('input'));
         const result={first,second,filtered:document.querySelectorAll('.ix-row').length,
          injected:!!document.getElementById('injected')||!!window.injected,
          text:document.getElementById('index-results').textContent,
          tree:document.getElementById('tree-link').getAttribute('href'),
          map:document.getElementById('map-link').getAttribute('href'),
          language:document.getElementById('language-link').getAttribute('href'),
          overflow:document.documentElement.scrollWidth>innerWidth,
          external:performance.getEntriesByType('resource').filter(r=>new URL(r.name).origin!==location.origin).map(r=>r.name)};
        ''')
        self.assertEqual((result['first'], result['second'], result['filtered']), (50, 5, 1))
        self.assertFalse(result['injected'])
        self.assertIn(bad, result['text'])
        self.assertEqual(result['tree'], 'index.en.html')
        self.assertEqual(result['map'], 'explore.en.html?view=map')
        self.assertEqual(result['language'], 'explore.ru.html?view=index')
        self.assertFalse(result['overflow'])
        self.assertEqual(result['external'], [])

    def test_mobile_tree_menu_exposes_index_and_map_in_both_languages(self):
        for lang in ('ru', 'en'):
            data = self.probe('''
             document.getElementById('mburger').click();
             const links=['m-indexlink','m-maplink'].map(id=>{const a=document.getElementById(id);return {href:new URL(a.href).pathname.split('/').pop()+new URL(a.href).search,height:a.getBoundingClientRect().height,text:a.textContent};});
             const result={links,open:!document.getElementById('mmenu').hidden,overflow:document.documentElement.scrollWidth>innerWidth};
            ''', lang, 'tree')
            self.assertTrue(data['open'])
            self.assertEqual([a['href'] for a in data['links']], [f'explore.{lang}.html?view=index', f'explore.{lang}.html?view=map'])
            self.assertTrue(all(a['height'] >= 44 for a in data['links']))
            self.assertEqual([a['text'] for a in data['links']], ['Index', 'Map'] if lang == 'en' else ['Указатель', 'Карта'])
            self.assertFalse(data['overflow'])

    def test_map_explicit_route_filters_keyboard_and_dateline_split(self):
        self.config(map=self.map_config())
        for lang in ('ru', 'en'):
            result = self.probe('''
             const before=document.querySelectorAll('.route').length;
             const mode=document.getElementById('mode');mode.value='conf';mode.dispatchEvent(new Event('change'));
             const confirmed=document.querySelectorAll('.route').length;
             document.getElementById('clear').click();document.getElementById('zoom-in').click();
             const zoomed=document.getElementById('map-svg').style.width;
             document.querySelector('#map-svg [role=button]').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter'}));
             const filtered=document.querySelectorAll('[data-event]').length;
             document.getElementById('clear').click();
             const path=segment([10,170],[20,-170]);
             const result={before,confirmed,zoomed,filtered,reset:document.querySelectorAll('[data-event]').length,
              meridian:[segment([10,-180],[20,180]),segment([10,180],[20,-180])],
              split:(path.match(/M/g)||[]).length,labels:[...document.querySelectorAll('.map-label')].map(e=>+e.getAttribute('font-size')),
              external:performance.getEntriesByType('resource').filter(r=>new URL(r.name).origin!==location.origin).map(r=>r.name),
              overflow:document.documentElement.scrollWidth>innerWidth};
            ''', lang, 'map')
            self.assertEqual((result['before'], result['confirmed']), (1, 0))
            self.assertEqual((result['filtered'], result['reset']), (1, 2))
            self.assertEqual(result['zoomed'], '150%')
            self.assertEqual(result['split'], 2)
            self.assertTrue(all('NaN' not in p and 'Infinity' not in p for p in result['meridian']))
            self.assertFalse(result['overflow'])
            self.assertEqual(result['external'], [])


class TestGeometryTransfer(Base):
    def test_siblings_can_have_different_evidence_levels_without_layout_failure(self):
        if not site.find_chrome():
            self.skipTest('Chrome/Chromium not installed')
        source = self.add_source('synthetic-mixed-siblings')
        father = self.person('Ветлугин Отец', 'deceased', 'identity-confirmed', '--sex', 'm')
        mother = self.person('Ветлугина Мать', 'deceased', 'identity-confirmed', '--sex', 'f')
        one = self.person('Ветлугин Первый', 'deceased', 'identity-confirmed')
        two = self.person('Ветлугин Второй', 'deceased', 'identity-confirmed')
        self.kin('case', 'set', 'root_person='+one)
        self.kin('rel', 'add', father, 'spouse-of', mother, '--sources', source, '--status', 'single-source')
        for parent in (father, mother):
            self.kin('rel', 'add', parent, 'parent-of', one, '--sources', source, '--status', 'single-source')
            self.kin('rel', 'add', parent, 'parent-of', two, '--sources', source, '--status', 'hypothesis')
        out = site.build(Case(self.case), 'private')
        report = site_check.probe(out, 'en', 390, 844, True)
        self.assertTrue(report['complete'])
        self.assertEqual(report['errors'], [])
        self.assertTrue(any(s['mixed'] for s in report['states']))

    def test_shared_parents_are_not_married_and_dense_negative_layout_stays_visible(self):
        if not site.find_chrome():
            self.skipTest('Chrome/Chromium not installed')
        source = self.add_source('synthetic-parents')
        father = self.person('Ветлугин Отец', 'deceased', 'identity-confirmed', '--sex', 'm')
        mother = self.person('Ветлугина Мать', 'deceased', 'identity-confirmed', '--sex', 'f')
        child = self.person('Ветлугин Ребёнок', 'deceased', 'identity-confirmed')
        self.kin('case', 'set', 'root_person='+child)
        for parent in (father, mother):
            self.kin('rel', 'add', parent, 'parent-of', child, '--sources', source, '--status', 'single-source')
        out = site.build(Case(self.case), 'private')
        template = (site.WEB / 'index.html').read_text(encoding='utf-8')
        levels = template[template.index('  // уровни: шины и скобки'):template.index('  // К4:', template.index('  // уровни: шины и скобки'))]
        script = '''(function probe(){
         if(!LAY){setTimeout(probe,20);return;}
         const pairs=LAY.ve.filter(coParentPair),rings=document.querySelectorAll('#edges circle.sign, #edges-top circle.sign').length;
         showEdge(pairs[0]);const pairLabel=document.getElementById('pbody').textContent;
         const dense=(()=>{let ROW=144,grow=false;const spans=Array.from({length:16},(_,i)=>({l:i,r:1000+i}));
          const byRow=new Map([[760,spans]]);__LEVELS__;
          return {offsets:spans.map(f=>busOffset(f.track)),row:ROW,grow};})();
         const negative=new Map([...S.pos].map(([id,q])=>[id,{...q,x:q.x-9000}]));drawEdges(negative,true);
         const pre=document.createElement('pre');pre.id='result';pre.textContent=JSON.stringify({pairs:pairs.length,rings,dense,
          pairLabel,widths:[document.getElementById('edges'),document.getElementById('edges-top')].map(e=>+e.getAttribute('width'))});document.body.appendChild(pre);
        })();'''.replace('__LEVELS__', levels)
        data = browser.TestPairViewer.probe(self, out, script, 'en')
        self.assertEqual(data['pairs'], 1)
        self.assertEqual(data['rings'], 0)
        self.assertIn('parents of the same child', data['pairLabel'])
        self.assertNotIn('spouses', data['pairLabel'])
        self.assertTrue(all(w > 0 for w in data['widths']))
        dense = data['dense']
        self.assertEqual(len(set(dense['offsets'])), 16)
        self.assertTrue(dense['grow'])
        self.assertGreaterEqual(dense['row'] - 64 - max(dense['offsets']), 16)
