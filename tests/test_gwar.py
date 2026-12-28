"""Synthetic GWAR responses; tests never query people or contact the live service."""
from __future__ import annotations

import copy
import http.client
import io
import json
import os
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import Base  # noqa: E402
from kin import gwar, gwar_http, mcp_server, search_leads  # noqa: E402
from kin.cli import build_parser  # noqa: E402
from kin.store import REGISTERS, Case, KinError  # noqa: E402


def hit(identifier='1', surname='Учебнов', **fields):
    return {'_index': 'gwar', '_type': 'chelovek_donesenie', '_id': identifier,
            '_source': {'last_name': surname, 'first_name': 'Учебный',
                        'birth_place': 'д. Вымышленная, Учебная вол.', **fields}}


def response(hits, total):
    return {'response': {'hits': {'hits': hits, 'total': {'value': total, 'relation': 'eq'}}}}


class Client:
    def __init__(self, *pages):
        self.pages = list(pages)
        self.calls = []

    def request(self, path, body=None, as_json=True):
        self.calls.append((path, copy.deepcopy(body)))
        if body is None:
            return '<html>synthetic form</html>'
        item = self.pages.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class GwarFixture(Base):
    def setUp(self):
        super().setUp()
        self.path = self.case / 'inbox' / 'gwar.json'
        self.query = {'last_name': 'Учебнов'}

    def search(self, client, limit=2):
        return gwar.search(self.query, ['reports'], limit, self.path, client)

    def saved(self):
        return json.loads(self.path.read_text(encoding='utf-8'))


class TestGwarCheckpoint(GwarFixture):
    def test_limit_resume_and_cached_read_preserve_exact_snapshot(self):
        first = self.search(Client(response([hit('1'), hit('2')], 3)))
        self.assertFalse(first['coverage']['complete'])
        self.assertEqual(first['next_offset'], 2)
        before = self.path.read_bytes()
        cached = Client()
        self.search(cached)
        self.assertEqual(cached.calls, [])
        self.assertEqual(before, self.path.read_bytes())
        next_client = Client(response([hit('3')], 3))
        done = self.search(next_client, 10)
        self.assertTrue(done['coverage']['complete'])
        self.assertEqual(next_client.calls[1][1]['from'], 2)
        self.assertEqual([h['_id'] for h in done['hits']], ['1', '2', '3'])
        before = self.path.read_bytes()
        self.search(Client(), 100)
        self.assertEqual(before, self.path.read_bytes())

    def test_denial_keeps_previous_hits_and_resume_can_continue(self):
        self.search(Client(response([hit('1')], 2)), 1)
        blocked = self.search(Client(gwar.SourceError('synthetic denial', 403)), 10)
        self.assertEqual(len(blocked['hits']), 1)
        self.assertEqual(blocked['blocked']['status'], 403)
        self.assertFalse(blocked['coverage']['complete'])
        done = self.search(Client(response([hit('2')], 2)), 10)
        self.assertTrue(done['coverage']['complete'])
        self.assertIsNone(done['blocked'])

    def test_zero_counter_is_complete_but_unavailable_source_is_not_empty(self):
        result = self.search(Client(response([], 0)))
        self.assertTrue(result['coverage']['complete'])
        self.path.unlink()
        result = self.search(Client(gwar.SourceError('unavailable', 503)))
        self.assertIsNone(result['total'])
        self.assertFalse(result['coverage']['complete'])
        self.assertTrue(result['blocked'])

    def test_counter_drift_and_conflicting_page_never_replace_previous_records(self):
        self.search(Client(response([hit('1')], 3)), 1)
        for page in [response([hit('2')], 4), response([hit('2'), hit('1', 'Другое написание')], 3)]:
            with self.subTest(page=page):
                result = self.search(Client(page), 10)
                self.assertEqual([h['_id'] for h in result['hits']], ['1'])
                self.assertEqual(result['next_offset'], 1)
                self.assertFalse(result['coverage']['complete'])
                self.assertTrue(result['error'])

    def test_repeated_or_empty_page_does_not_make_full_coverage(self):
        self.search(Client(response([hit('1')], 3)), 1)
        repeated = self.search(Client(response([hit('1')], 3)), 10)
        self.assertFalse(repeated['coverage']['complete'])
        self.assertIn('repeated', repeated['coverage']['reason'])
        empty = self.search(Client(response([], 3)), 10)
        self.assertFalse(empty['coverage']['complete'])

    def test_unique_keys_do_not_collide_on_separator_characters(self):
        a = hit('a|b')
        b = hit('b')
        b['_type'] += '|a'
        self.assertNotEqual(gwar.hit_key(a), gwar.hit_key(b))

    def test_checkpoint_counts_fingerprint_query_and_complete_flag_are_validated(self):
        self.search(Client(response([hit('1')], 3)), 1)
        original = self.saved()
        modifications = [dict(fingerprint='wrong'), dict(query={'last_name': 'Другая фамилия'}),
                         dict(next_offset=-1), dict(total=True), dict(hits=[hit('1'), hit('1')]),
                         dict(coverage={'complete': True})]
        missing_total = copy.deepcopy(original)
        del missing_total['total']
        missing_total.update(hits=[], next_offset=0)
        self.path.write_text(json.dumps(missing_total), encoding='utf-8')
        with self.assertRaises(KinError):
            self.search(Client(), 10)
        for changed in modifications:
            state = {**original, **changed}
            self.path.write_text(json.dumps(state), encoding='utf-8')
            before = self.path.read_bytes()
            client = Client()
            with self.subTest(changed=changed), self.assertRaises(KinError):
                self.search(client, 10)
            self.assertEqual(client.calls, [])
            self.assertEqual(before, self.path.read_bytes())

    def test_unknown_total_bad_hits_and_inexact_counter_do_not_claim_completeness(self):
        for data in [{'hits': {'hits': [], 'total': {'value': 100, 'relation': 'gte'}}},
                     response([{'_id': '1'}], 1), response([], True), response([hit('1'), hit('2')], 1), {}]:
            with self.subTest(data=data):
                self.path.unlink(missing_ok=True)
                result = self.search(Client(data), 10)
                self.assertFalse(result['coverage']['complete'])
                self.assertTrue(result['error'])

    def test_lock_wrong_file_and_concurrent_edit_are_not_overwritten(self):
        self.path.parent.mkdir()
        lock = self.path.with_name('.'+self.path.name+'.lock')
        lock.write_text('synthetic occupied lock', encoding='utf-8')
        with self.assertRaises(KinError):
            self.search(Client())
        self.assertTrue(lock.exists())
        lock.unlink()
        for value in [None, [], {'unrelated': 'file'}]:
            self.path.write_text(json.dumps(value), encoding='utf-8')
            before = self.path.read_bytes()
            with self.assertRaises(KinError):
                self.search(Client())
            self.assertEqual(before, self.path.read_bytes())
        self.path.unlink()
        self.search(Client(response([hit('1')], 3)), 1)
        parent = self
        class EditingClient(Client):
            def request(self, path, body=None, as_json=True):
                if body is not None:
                    parent.path.write_text('human edit', encoding='utf-8')
                return super().request(path, body, as_json)
        with self.assertRaises(KinError):
            self.search(EditingClient(response([hit('2')], 3)), 10)
        self.assertEqual(self.path.read_text(), 'human edit')
        self.assertFalse(lock.exists())

    def test_atomic_write_failure_keeps_previous_checkpoint(self):
        self.search(Client(response([hit('1')], 3)), 1)
        before = self.path.read_bytes()
        with mock.patch.object(gwar.os, 'replace', side_effect=OSError('synthetic write failure')), self.assertRaises(OSError):
            self.search(Client(response([hit('2')], 3)), 10)
        self.assertEqual(before, self.path.read_bytes())

    def test_replaced_checkpoint_symlink_is_rejected_before_target_is_read(self):
        if os.name == 'nt':
            self.skipTest('Windows symlink privileges vary')
        self.search(Client(response([hit()], 1)))
        cp = gwar.Checkpoint(self.path)
        self.path.unlink()
        self.path.symlink_to(self.doc)
        with mock.patch.object(gwar, 'sha256_file') as digest, self.assertRaises(KinError):
            cp.save(cp.data)
        digest.assert_not_called()

    def test_symlink_output_and_skill_folder_are_rejected(self):
        with self.assertRaises(KinError):
            gwar.output_path(Path(gwar.__file__).parent / 'never.json')
        if os.name == 'nt':
            return
        self.path.parent.mkdir()
        self.path.symlink_to(self.doc)
        with self.assertRaises(KinError):
            self.search(Client())

    def test_invalid_queries_limits_and_unknown_types_do_not_request_source(self):
        client = Client()
        for fields, entities, limit in [({}, ['chelovek_donesenie'], 1), ({'last_name': ''}, ['chelovek_donesenie'], 1),
                                         (self.query, ['other'], 1), (self.query, ['chelovek_donesenie'], 0),
                                         (self.query, ['chelovek_donesenie'], 100001)]:
            with self.assertRaises(KinError):
                gwar.collect(client, fields, entities, limit)
        self.assertEqual(client.calls, [])


class TestGwarAnalysis(GwarFixture):
    def test_grouping_keeps_source_spellings_and_deduplicates_card_context(self):
        self.search(Client(response([hit('1'), hit('2', 'Учебновъ', birth_place='дер. Вымышленная, Учебная вол.')], 2)))
        result = gwar.analyze([self.path, self.path], 'places', 'Вымышленная')
        self.assertEqual(result['cards'], 2)
        self.assertEqual(result['groups'][0]['volost'], 'Учебная вол.')
        self.assertEqual(len(result['groups'][0]['settlements']), 2)
        names = gwar.analyze([self.path], 'surnames', 'Учебнов')
        self.assertEqual({x['as_written'] for x in names['surnames']}, {'Учебнов', 'Учебновъ'})
        self.assertTrue(all(x['similarity'] >= 0 for x in names['surnames']))
        self.assertEqual(len(result['input_files'][0]['sha256']), 64)

    def test_conflicting_snapshots_fail_and_unknown_coverage_stays_partial(self):
        state = self.search(Client(response([hit()], 1)))
        changed = copy.deepcopy(state)
        changed['hits'][0]['_source']['last_name'] = 'Другой'
        with self.assertRaises(KinError):
            gwar.surnames([('one', state), ('two', changed)])
        del state['total']
        del state['coverage']['reported_total']
        self.assertFalse(gwar.places([('unknown', state)])['coverage']['complete'])

    def test_new_reports_cannot_overwrite_inputs_or_existing_files(self):
        self.search(Client(response([hit()], 1)))
        before = self.path.read_bytes()
        with self.assertRaises(KinError):
            gwar.write_new(self.path, {'hello': 'world'}, [self.path])
        self.assertEqual(before, self.path.read_bytes())


class TestGwarPages(Base):
    def test_duplicate_page_ids_are_partial_and_conflicts_preserve_previous_pages(self):
        duplicate = gwar.pages(Client(response([hit(), hit()], 2)), [10])
        self.assertFalse(duplicate['coverage']['complete'])
        self.assertEqual(len(duplicate['pages'][0]['records']), 1)
        self.assertEqual(duplicate['pages'][0]['reason'], 'duplicate-record-ids')
        conflict = gwar.pages(Client(response([hit('first')], 1), response([hit(), hit(surname='Другое')], 2)), [10, 11])
        self.assertFalse(conflict['coverage']['complete'])
        self.assertEqual(len(conflict['pages']), 1)
        self.assertEqual(conflict['pending_pages'], [11])

    def test_scan_coordinates_and_viewer_links_are_metadata_only(self):
        h = hit('page-1', documents_id='123', obraz_s_oblastyami='<?xml version="1.0"?><r image="folder/test.jpg"><s x="10" y="20"/></r>')
        client = Client(response([h], 1))
        data = gwar.pages(client, [10, 10])
        row = data['pages'][0]['records'][0]
        self.assertEqual(row['zones'], [{'x': '10', 'y': '20'}])
        self.assertEqual(row['image_url'], 'https://gwar.mil.ru/cdn/imagesfww/folder/test.jpg')
        self.assertEqual(row['document_urls'], ['https://gwar.mil.ru/heroes/document/123/?page_id=10'])
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(client.calls[1][1]['builderType'], 'HeroesStranitsa')

    def test_denial_preserves_previous_pages_and_lists_pending_ids(self):
        data = gwar.pages(Client(response([hit()], 1), gwar.SourceError('blocked', 429)), [10, 11])
        self.assertFalse(data['coverage']['complete'])
        self.assertEqual(len(data['pages']), 1)
        self.assertEqual(data['pending_pages'], [11])

    def test_scan_parser_does_not_invent_external_or_parent_paths(self):
        for value in ['https://evil.example/scan.jpg', '../scan.jpg', 'folder/%2e%2e/scan.jpg',
                      'https://[broken.jpg',
                      '<!DOCTYPE r [<!ENTITY x "no">]><r image="scan.jpg"/>']:
            self.assertIsNone(gwar.parse_scan(value)['image_url'], value)
        fragment = '<s x="1"/><s x="2"/>'
        self.assertEqual(len(gwar.parse_scan(fragment)['zones']), 2)


class TestGwarHttp(Base):
    def test_interrupted_http_body_is_controlled_and_checkpoint_is_saved(self):
        client = gwar_http.SourceClient()
        broken = self.reply(b'')
        broken.__enter__.return_value.read.side_effect = http.client.IncompleteRead(b'{', 10)
        out = self.case / 'inbox' / 'interrupted.json'
        with mock.patch.object(client.opener, 'open', side_effect=[self.reply(b'<html>form</html>'), broken]):
            result = gwar.search({'last_name': 'Учебнов'}, ['reports'], 1, out, client)
        self.assertFalse(result['coverage']['complete'])
        self.assertTrue(result['error'])
        self.assertTrue(out.is_file())
        self.assertIsNone(result['total'])

    def reply(self, text):
        response = mock.MagicMock()
        response.__enter__.return_value.read.side_effect = lambda limit: text[:limit]
        return response

    def test_tls_verifies_hostname_with_only_scoped_context(self):
        client = gwar_http.SourceClient()
        handler = next(h for h in client.opener.handlers if isinstance(h, urllib.request.HTTPSHandler))
        self.assertTrue(handler._context.check_hostname)
        self.assertEqual(handler._context.verify_mode, ssl.CERT_REQUIRED)

    def test_fixed_origin_redirect_and_path_restrictions(self):
        redirect = gwar_http.SameOriginRedirect()
        request = urllib.request.Request(gwar.BASE+'/heroes/')
        for url in ['http://gwar.mil.ru/heroes/', 'https://evil.example/', 'https://gwar.mil.ru:444/']:
            with self.assertRaises(KinError):
                redirect.redirect_request(request, None, 302, 'redirect', {}, url)
        post = urllib.request.Request(gwar.BASE+'/gt_data/', data=b'{}')
        with self.assertRaises(KinError):
            redirect.redirect_request(post, None, 302, 'redirect', {}, gwar.BASE+'/heroes/')
        client = gwar_http.SourceClient()
        with mock.patch.object(client.opener, 'open') as op, self.assertRaises(KinError):
            client.request('//evil.example/')
        op.assert_not_called()

    def test_no_retry_for_access_denial_or_source_errors(self):
        for status in [401, 403, 429, 503]:
            client = gwar_http.SourceClient()
            error = urllib.error.HTTPError(gwar.BASE, status, 'synthetic', {'Retry-After': '60'}, io.BytesIO())
            with mock.patch.object(client.opener, 'open', side_effect=error) as op, self.assertRaises(gwar.SourceError) as caught:
                client.request('/gt_data/?builder=Heroes', {})
            self.assertEqual(caught.exception.status, status)
            self.assertEqual(op.call_count, 1)

    def test_html_captcha_invalid_json_and_large_responses_are_not_results(self):
        for content in [b'<html>Access page</html>', b'{"x":1,"x":2}', b'{"x":NaN}', b'not-json',
                        b'{"x":"\\ud800"}',
                        b'<div class="smartcaptcha"></div>']:
            client = gwar_http.SourceClient()
            with mock.patch.object(client.opener, 'open', return_value=self.reply(content)), self.assertRaises(KinError):
                client.request('/gt_data/?builder=Heroes', {})
        with mock.patch.object(gwar_http, 'MAX_RESPONSE', 3), \
                mock.patch.object(client.opener, 'open', return_value=self.reply(b'12345')), self.assertRaises(KinError):
            client.request('/gt_data/?builder=Heroes', {})


class TestGwarIntegration(GwarFixture):
    def test_registered_source_cannot_be_used_as_mutable_checkpoint(self):
        self.search(Client(response([hit()], 2)), 1)
        aid = json.loads(self.kin('source', 'add', str(self.path), '--title', 'Synthetic raw search',
                                  '--kind', 'index-record', '--json').stdout)['artifact_id']
        source = self.case / Case(self.case).index('artifacts')[aid]['file']
        before = source.read_bytes()
        with self.assertRaisesRegex(KinError, 'неизменяем'):
            gwar.search(self.query, ['reports'], 10, source, Client())
        self.assertEqual(source.read_bytes(), before)

    def test_search_import_creates_only_leads_and_source_coverage(self):
        self.search(Client(response([hit()], 1)))
        case = Case(self.case)
        protected = {n: case.path(n).read_bytes() for n in ('persons', 'mentions', 'claims', 'relationships')}
        result = search_leads.import_leads(case, self.path, 'Синтетический поиск', 'Test Author')
        self.assertEqual(result['result'], 'found')
        self.assertTrue(all(a['scan_publication'] == 'deny' for a in case.rows('artifacts')))
        self.assertTrue(any(a['kind'] == 'index-record' for a in case.rows('artifacts')))
        for n, data in protected.items():
            self.assertEqual(case.path(n).read_bytes(), data)
        again = search_leads.import_leads(case, self.path, 'Синтетический поиск', 'Test Author')
        self.assertEqual(result['search_id'], again['search_id'])

    def test_blocked_search_never_imports_as_not_found(self):
        self.search(Client(gwar.SourceError('synthetic block', 403)))
        result = search_leads.import_leads(Case(self.case), self.path, 'Проверить ограничение', 'Test Author')
        self.assertEqual(result['result'], 'blocked')

    def test_native_cli_offline_stdout_and_mcp_inbox_bounds(self):
        self.search(Client(response([hit()], 1)))
        before = {n: Case(self.case).path(n).read_bytes() for n in REGISTERS}
        result = json.loads(self.kin('search', 'gwar', 'surnames', '--input', str(self.path)).stdout)
        self.assertEqual(result['cards'], 1)
        for n, data in before.items():
            self.assertEqual(Case(self.case).path(n).read_bytes(), data)
        server = mcp_server.Server(str(self.case))
        self.assertEqual(server._blocked(['search', 'gwar', 'places', '--input', str(self.path)]), '')
        self.assertEqual(server._blocked(['search', 'gwar', 'places', '--input', str(self.path), '--target', 'Учебнов']), '')
        self.assertIn('KIN_MCP_INBOX', server._blocked(['search', 'gwar', 'places', '--input', str(self.doc)]))
        self.assertTrue(server._blocked(['search', 'gwar', 'search', '--surname', 'Учебнов', '--out', str(self.path)]))
        self.assertEqual(server._blocked(['search', 'gwar', 'access']), '')

    def test_cli_field_mapping_and_document_types_are_explicit(self):
        args = build_parser().parse_args(['search', 'gwar', 'search', '--birth-place', 'Учебная', '--kind', 'pows', '--out', 'new.json'])
        self.assertEqual(args.birth_place, 'Учебная')
        self.assertEqual(args.kind, ['pows'])
        self.assertEqual(gwar.KINDS['pows'], 'chelovek_plen')
