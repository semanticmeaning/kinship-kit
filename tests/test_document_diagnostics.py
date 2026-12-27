"""Синтетические отчёты: опровержения, страницы, неизменность и границы экспорта."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_document_links as fixtures  # noqa: E402
from kin import audit, document_links, identity_versions, site_publish  # noqa: E402
from kin import document_diagnostics as diag
from kin.store import Case, KinError  # noqa: E402


class TestPdfInspection(unittest.TestCase):
    def test_optional_inspector_failures_and_output(self):
        path = Path('synthetic.pdf')
        with mock.patch.object(shutil, 'which', return_value=None):
            self.assertIsNone(document_links.pdf_pages(path))
        with mock.patch.object(shutil, 'which', return_value='pdfinfo'):
            for error in (OSError('absent'), subprocess.TimeoutExpired('pdfinfo', 5),
                          subprocess.CalledProcessError(1, 'pdfinfo')):
                with mock.patch.object(subprocess, 'run', side_effect=error):
                    self.assertIsNone(document_links.pdf_pages(path))
            for output, expected in (('Pages: 2\n', 2), ('Pages: 0\n', None), ('Broken\n', None)):
                with mock.patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, output)) as run:
                    self.assertEqual(document_links.pdf_pages(path), expected)
                    self.assertEqual(run.call_args.args[0], ['pdfinfo', str(path.resolve())])
                    self.assertEqual(run.call_args.kwargs['timeout'], 5)
                    self.assertNotIn('shell', run.call_args.kwargs)

    def test_real_synthetic_pdf_when_pdfinfo_is_available(self):
        import tempfile
        if not shutil.which('pdfinfo'):
            self.skipTest('необязательный pdfinfo не установлен')
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'fixture.pdf'
            fixtures.write_pdf(path)
            self.assertEqual(document_links.pdf_pages(path), 2)


class TestDocumentDiagnostics(fixtures.DocumentFixture):
    def setUp(self):
        super().setUp()
        self.inspector = mock.patch.object(document_links, 'pdf_pages', return_value=2)
        self.inspector.start()
        self.addCleanup(self.inspector.stop)

    def report(self, **kwargs):
        return diag.report(Case(self.case), **kwargs)

    def pair(self, report, iid, aid=None):
        return next(p for p in report['pairs'] if p['item_id'] == iid and p['artifact_id'] == (aid or self.book))

    def exported(self, profile='public'):
        data, out = self.data(profile)
        return data, out / 'tree.json'

    def save_export(self, path, data):
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    def test_registry_support_refutations_and_inherited_claim_sources(self):
        other = self.add_source('refutation')
        self.kin('update', self.c1, 'contradicting_artifact_ids=' + other)
        rel = json.loads(self.kin('rel', 'add', self.p, 'sibling-of', self.q, '--sources', self.book,
                                  '--claims', self.c1, '--status', 'single-source', '--json').stdout)['relationship_id']
        missing = self.case / Case(self.case).index('artifacts')[other]['file']
        missing.chmod(0o644)  # источники неизменяемы; Windows не удаляет read-only файл
        missing.unlink()
        report = self.report()
        self.assertEqual(self.pair(report, self.c1, other)['source_roles'], ['contradicting'])
        self.assertEqual(self.pair(report, self.c1, other)['reasons'], ['source-file-missing'])
        self.assertEqual(self.pair(report, rel, other)['source_roles'], ['inherited-contradicting'])
        self.assertEqual(self.pair(report, rel)['source_roles'], ['inherited-supporting', 'supporting'])

    def test_valid_bindings_inheritance_and_override(self):
        self.pages()
        rel = json.loads(self.kin('rel', 'add', self.p, 'sibling-of', self.q, '--sources', self.book,
                                  '--claims', self.c1 + ';' + self.c2, '--status', 'single-source', '--json').stdout)['relationship_id']
        self.assertEqual(self.report()['count'], 0)
        self.configure({self.c1: [{'artifact': self.book, 'pdf_page': 1}],
                        rel: [{'artifact': self.book, 'pdf_page': 99}]})
        self.assertEqual(self.pair(self.report(), rel)['reasons'], ['pdf-page-out-of-range'])

    def test_out_of_range_is_reported_but_rejected_by_audit_and_builder(self):
        self.configure({self.c1: [{'artifact': self.book, 'pdf_page': 99}]})
        self.assertEqual(self.pair(self.report(), self.c1)['reasons'], ['pdf-page-out-of-range'])
        self.assertTrue(audit.run(Case(self.case))['errors'])
        with self.assertRaisesRegex(KinError, 'превышает число страниц'):
            self.data()

    def test_explicit_relationship_binding_overrides_invalid_inherited_binding(self):
        rel = json.loads(self.kin('rel', 'add', self.p, 'sibling-of', self.q, '--sources', self.book,
                                  '--claims', self.c1, '--status', 'single-source', '--json').stdout)['relationship_id']
        self.configure({self.c1: [{'artifact': self.book, 'pdf_page': 'bad'}],
                        rel: [{'artifact': self.book, 'pdf_page': 2}]})
        report = self.report()
        self.assertIn('invalid-binding', self.pair(report, self.c1)['reasons'])
        self.assertNotIn(rel, [p['item_id'] for p in report['pairs']])
        self.configure({self.c1: [{'artifact': self.book, 'pdf_page': 'bad'}]})
        self.assertIn('invalid-binding', self.pair(self.report(), rel)['reasons'])

    def test_invalid_other_artifact_does_not_discard_valid_inherited_binding(self):
        other = self.add_source('other')
        self.kin('update', self.c1, 'artifact_ids=' + self.book + ';' + other)
        rel = json.loads(self.kin('rel', 'add', self.p, 'sibling-of', self.q, '--sources', self.book,
                                  '--claims', self.c1, '--status', 'single-source', '--json').stdout)['relationship_id']
        self.configure({self.c1: [{'artifact': self.book, 'pdf_page': 2}, {'artifact': other, 'pdf_page': 99}]})
        report = self.report()
        self.assertIn('invalid-binding', self.pair(report, rel, other)['reasons'])
        self.assertFalse(any(p['artifact_id'] == self.book and p['item_id'] in {self.c1, rel} for p in report['pairs']))

    def test_unknown_count_remains_unverified_and_does_not_break_existing_bindings(self):
        self.pages()
        with mock.patch.object(document_links, 'pdf_pages', return_value=None):
            self.assertEqual(self.pair(self.report(), self.c1)['reasons'], ['pdf-page-unverified'])
            self.assertEqual(audit.run(Case(self.case))['errors'], [])
            self.data()
            self.configure({})
            self.assertEqual(self.pair(self.report(), self.c1)['reasons'], ['pdf-page-unbound', 'pdf-page-unverified'])

    def test_one_page_and_non_pdf_do_not_require_page_binding(self):
        text = self.add_source('extract', text='[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Выписка')
        self.claim('Отдельная выписка', text)
        with mock.patch.object(document_links, 'pdf_pages', return_value=1):
            self.assertEqual(self.report()['count'], 0)

    def test_bad_binding_is_diagnosable_without_leaking_its_contents(self):
        self.configure({self.c1: [{'artifact': self.book, 'pdf_page': 'secret synthetic note'}]})
        report = self.report()
        self.assertIn('invalid-binding', self.pair(report, self.c1)['reasons'])
        self.assertEqual(report['issues'], [{'item_id': self.c1, 'reason': 'invalid-binding'}])
        self.assertNotIn('secret synthetic note', json.dumps(report))
        self.configure({'C-9999': []})
        with self.assertRaises(KinError):
            self.report()

    def test_identity_pair_pages_share_bounds_and_are_in_registry_diagnostics(self):
        cid = json.loads(self.kin('claim', 'add', '--type', 'identity', '--subject', self.p + ';' + self.q,
                                  '--statement', 'Сравнить кандидатов', '--sources', self.book,
                                  '--status', 'hypothesis', '--json').stdout)['claim_id']
        case = Case(self.case)
        with case.lock():
            case.config.setdefault('site', {})['identity_versions'] = [{'pair': [self.p, self.q], 'claim': cid,
                                                        'documents': [{'artifact': self.book, 'pdf_page': 99}]}]
            case.save_config('Test Author', 'synthetic identity pages', {})
        self.assertIn('pdf-page-out-of-range', self.pair(self.report(), cid)['reasons'])
        with self.assertRaisesRegex(KinError, 'превышает число страниц'):
            identity_versions.load(Case(self.case))

    def test_published_report_reads_actual_export_only_and_records_digest(self):
        _, path = self.exported()
        expected = hashlib.sha256(path.read_bytes()).hexdigest()
        case = Case(self.case)
        with mock.patch.object(case, 'index', side_effect=AssertionError('registry read')):
            report = diag.report(case, scope='published', export=path)
        self.assertEqual(report['export']['sha256'], expected)
        self.assertEqual(self.pair(report, self.c1)['reasons'], ['pdf-page-unbound'])
        self.assertNotIn(str(self.case), json.dumps(report))
        self.assertNotIn('Ветлугин', json.dumps(report, ensure_ascii=False))

    def test_hidden_claims_and_denied_files_are_not_reconstructed(self):
        hidden = self.person('Луговая Мария', 'living', 'identity-confirmed')
        cid = self.claim('Скрытая запись', subjects=hidden)
        self.kin('update', self.book, 'scan_publication=deny')
        _, path = self.exported()
        report = self.report(scope='published', export=path)
        self.assertNotIn(cid, [p['item_id'] for p in report['pairs']])
        self.assertEqual(self.pair(report, self.c1)['reasons'], ['file-not-published'])

    def test_published_missing_file_is_distinct_from_unpublished(self):
        self.pages()
        data, path = self.exported()
        file = path.parent / 'docs' / self.book / data['arts'][self.book]['files'][0]['n']
        file.unlink()
        self.assertEqual(self.pair(self.report(scope='published', export=path), self.c1)['reasons'], ['published-file-missing'])

    def test_published_page_bounds_and_missing_links_are_diagnosed(self):
        self.pages()
        data, path = self.exported()
        data['claims'][0]['docs'][0]['pdf_page'] = 99
        data['claims'][1]['docs'] = []
        self.save_export(path, data)
        report = self.report(scope='published', export=path)
        self.assertEqual(self.pair(report, self.c1)['reasons'], ['pdf-page-out-of-range'])
        self.assertEqual(self.pair(report, self.c2)['reasons'], ['document-link-missing'])

    def test_export_validation_and_path_traversal_fail_cleanly(self):
        data, path = self.exported()
        for bad in (None, {}, {**data, 'claims': None}, {**data, 'arts': {self.book: {'files': [{}]}}},
                    *({**data, 'arts': {self.book: {'type': t, 'files': []}}} for t in ([], {}, None))):
            self.save_export(path, bad)
            with self.assertRaises(KinError):
                self.report(scope='published', export=path)
        for name in ('../outside.pdf', '/outside.pdf', 'C:\\outside.pdf', '\x00.pdf'):
            bad = json.loads(json.dumps(data))
            bad['arts'][self.book]['files'][0]['n'] = name
            self.save_export(path, bad)
            with self.assertRaises(KinError):
                self.report(scope='published', export=path)
        self.save_export(path, data)
        with self.assertRaises(KinError):
            self.report(scope='published', profile='private', export=path)
        path.write_text('{broken', encoding='utf-8')
        with self.assertRaises(KinError):
            self.report(scope='published', export=path)
        with self.assertRaises(KinError):
            self.report(scope='published', export=path.with_name('absent.json'))

    def test_symlink_cannot_escape_export(self):
        data, path = self.exported()
        file = path.parent / 'docs' / self.book / data['arts'][self.book]['files'][0]['n']
        outside = Path(self.tmp.name) / 'outside.pdf'
        fixtures.write_pdf(outside)
        file.unlink()
        try:
            file.symlink_to(outside)
        except OSError:
            self.skipTest('ОС не разрешает символьные ссылки')
        with self.assertRaisesRegex(KinError, 'за пределы экспорта'):
            self.report(scope='published', export=path)

    def test_windows_junction_is_rejected_even_when_it_stays_inside_export(self):
        data, path = self.exported()
        file = path.parent / 'docs' / self.book / data['arts'][self.book]['files'][0]['n']
        original = Path.lstat

        def reparse(part, *args, **kwargs):
            info = original(part, *args, **kwargs)
            if part == file.parent:
                return mock.Mock(st_mode=info.st_mode, st_file_attributes=1024)
            return info

        with mock.patch.object(Path, 'lstat', reparse), self.assertRaisesRegex(KinError, 'за пределы экспорта'):
            self.report(scope='published', export=path)

    def test_compare_and_categories_are_annotations_and_do_not_mutate_case(self):
        before = self.report()
        previous = Path(self.tmp.name) / 'previous.json'
        previous.write_text(json.dumps(before), encoding='utf-8')
        categories = Path(self.tmp.name) / 'categories.csv'
        categories.write_text(f'item_id,artifact_id,category\n{self.c1},{self.book},проверить вручную\n', encoding='utf-8')
        self.configure({self.c2: [{'artifact': self.book, 'pdf_page': 2}]})
        snapshot = {p.relative_to(self.case): p.read_bytes() for p in self.case.rglob('*') if p.is_file()}
        report = self.report(compare=previous, categories=categories)
        self.assertEqual(self.pair(report, self.c1)['category'], 'проверить вручную')
        self.assertEqual(report['comparison'], {'added': [], 'removed': [{'item_id': self.c2, 'artifact_id': self.book}]})
        self.assertEqual(snapshot, {p.relative_to(self.case): p.read_bytes() for p in self.case.rglob('*') if p.is_file()})
        self.assertEqual(before['count'], 2)

    def test_compare_rejects_other_scope_profile_case_and_malformed_pairs(self):
        report = self.report()
        previous = Path(self.tmp.name) / 'previous.json'
        for patch in ({'scope': 'published'}, {'profile': 'public'}, {'case_id': 'another-case'},
                      {'pairs': [None]}, {'pairs': report['pairs'] * 2}, {'schema': 'other'}):
            previous.write_text(json.dumps({**report, **patch}), encoding='utf-8')
            with self.assertRaises(KinError):
                self.report(compare=previous)

    def test_categories_validate_header_values_and_conflicting_duplicates(self):
        categories = Path(self.tmp.name) / 'categories.csv'
        for text in ('item_id,artifact_id\n', 'item_id,artifact_id,category\nC-0001,A-0001,\n',
                     f'item_id,artifact_id,category\n{self.c1},{self.book},one\n{self.c1},{self.book},two\n'):
            categories.write_text(text, encoding='utf-8')
            with self.assertRaises(KinError):
                self.report(categories=categories)

    def test_cli_json_and_export_scope_guard(self):
        report = json.loads(self.kin('site', 'documents', '--json').stdout)
        self.assertEqual(report['schema'], diag.SCHEMA)
        self.assertEqual(report['scope'], 'registry')
        self.assertEqual(report['count'], 2)
        self.assertIn('Проверено пар', self.kin('site', 'documents').stdout)
        self.assertNotEqual(self.kin('site', 'documents', '--export', 'tree.json', ok=False).returncode, 0)

    def test_invalid_page_closes_previous_publication(self):
        self.pages()
        target = Path(self.tmp.name) / 'www'
        site_publish.publish(Case(self.case), 'public', target)
        self.assertTrue((target / 'tree.json').exists())
        self.configure({self.c1: [{'artifact': self.book, 'pdf_page': 99}]})
        with self.assertRaises(KinError):
            site_publish.publish(Case(self.case), 'public', target)
        self.assertFalse(target.exists())
