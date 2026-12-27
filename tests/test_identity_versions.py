"""Три вымышленных кандидата: адресные основания пары, отсутствие привязки и публикация."""
from __future__ import annotations

import functools
import html
import http.server
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skills' / 'kinship-kit'))
from kin import audit, site  # noqa: E402
from kin.store import Case, KinError  # noqa: E402
from test_document_links import DocumentFixture  # noqa: E402


class PairFixture(DocumentFixture):
    def setUp(self):
        super().setUp()
        self.kin('update', self.q, 'preferred_label=Корнев Николай')
        self.r = self.person('Луговой Николай', 'deceased', 'candidate', '--birth', '1881')
        self.shared = self.identity(self.p + ';' + self.q + ';' + self.r, 'Общее сравнение кандидатов', 'Общий план')

    def identity(self, subjects, text, next_action):
        return json.loads(self.kin('claim', 'add', '--type', 'identity', '--subject', subjects,
                                   '--statement', text, '--sources', self.book, '--status', 'hypothesis',
                                   '--rationale', 'За: совпадает имя. Против: различается возраст.',
                                   '--next', next_action, '--json').stdout)['claim_id']

    def pair(self, a, b, page, cid=None):
        return {'pair': [a, b], 'claim': cid or self.shared,
                'documents': [{'artifact': self.book, 'pdf_page': page, 'locator': f'Запись {page}'}]}

    def pairs(self, entries):
        case = Case(self.case)
        with case.lock():
            case.config.setdefault('site', {})['identity_versions'] = entries
            case.save_config('Test Author', 'identity-versions', {})

    @staticmethod
    def edge(data, a, b):
        return next(e for e in data['edges'] if e['t'] == 'identity' and {e['a'], e['b']} == {a, b})


class TestIdentityVersions(PairFixture):
    def test_one_existing_claim_three_candidates_and_separate_pages(self):
        before = Case(self.case).path('claims').read_bytes()
        self.pairs([self.pair(self.p, self.q, 1), self.pair(self.p, self.r, 2)])
        data, out = self.data()
        ab, ac, bc = (self.edge(data, *pair) for pair in ((self.p, self.q), (self.p, self.r), (self.q, self.r)))
        self.assertEqual([d['pdf_page'] for d in ab['docs']], [1])
        self.assertEqual([d['pdf_page'] for d in ac['docs']], [2])
        self.assertEqual(ab['claims'], [self.shared])
        self.assertEqual(ac['claims'], [self.shared])
        self.assertEqual(ab['lv'], 'research')
        self.assertEqual(bc['pair_binding'], 'missing')
        self.assertEqual([bc[k] for k in ('docs', 'arts', 'why', 'need')], [[], [], '', ''])
        self.assertEqual(len(list((out / 'docs' / self.book).iterdir())), 1)
        self.assertEqual(Case(self.case).path('claims').read_bytes(), before)
        self.assertEqual(audit.run(Case(self.case))['errors'], [])

    def test_selected_claim_supplies_its_own_rationale_and_next_step(self):
        ab = self.identity(self.p + ';' + self.q, 'Сравнить первую пару', 'Проверить восприемников')
        ac = self.identity(self.p + ';' + self.r, 'Сравнить вторую пару', 'Проверить двор')
        self.kin('update', ac, 'rationale=Возраст в другой записи')
        self.pairs([self.pair(self.p, self.q, 1, ab), self.pair(self.p, self.r, 2, ac)])
        data, _ = self.data()
        self.assertEqual(self.edge(data, self.p, self.q)['need'], 'Проверить восприемников')
        self.assertEqual(self.edge(data, self.p, self.r)['need'], 'Проверить двор')
        self.assertEqual(self.edge(data, self.p, self.r)['why'], 'Возраст в другой записи')

    def test_exact_two_person_claim_keeps_existing_documents(self):
        self.kin('update', self.shared, 'subject_person_ids=' + self.p + ';' + self.q)
        self.pages()
        data, _ = self.data()
        edge = self.edge(data, self.p, self.q)
        self.assertEqual(edge['pair_binding'], 'claim')
        self.assertTrue(edge['docs'])
        self.assertEqual(edge['need'], 'Общий план')

    def test_no_binding_does_not_assign_shared_pages_or_plan_to_a_pair(self):
        self.configure({self.shared: [{'artifact': self.book, 'pdf_page': 1}]})
        data, _ = self.data()
        for e in data['edges']:
            if e['t'] == 'identity':
                self.assertEqual(e['pair_binding'], 'missing')
                self.assertEqual(e['docs'], [])
                self.assertEqual(e['need'], '')

    def test_public_filters_captions_pages_and_next_steps(self):
        self.pairs([self.pair(self.p, self.q, 1), self.pair(self.p, self.r, 2)])
        data, _ = self.data('public')
        self.assertEqual(self.edge(data, self.p, self.q)['docs'][0]['pdf_page'], 1)
        self.assertEqual(self.edge(data, self.p, self.q)['need'], '')
        self.kin('update', self.book, 'scan_publication=deny')
        data, out = self.data('public')
        self.assertEqual(self.edge(data, self.p, self.q)['docs'], [])
        self.assertFalse(any(p.is_file() for p in (out / 'docs').rglob('*')))
        self.kin('update', self.r, 'publication=deny')
        data, _ = self.data('public')
        text = json.dumps(data, ensure_ascii=False)
        self.assertNotIn(self.r, text)
        self.assertNotIn(self.shared, text)  # общий C тоже скрыт: один из его субъектов запрещён

    def test_hidden_selected_claim_cannot_supply_a_visible_pair(self):
        self.kin('update', self.shared, 'statement=Нейтральное общее сравнение')
        self.pairs([self.pair(self.p, self.q, 1)])
        self.kin('update', self.r, 'living_status=living')
        # Отдельный видимый C не должен наследовать подпись скрытого выбранного C.
        visible = self.identity(self.p + ';' + self.q, 'Видимое сравнение', 'Видимый план')
        data, _ = self.data('public')
        edge = self.edge(data, self.p, self.q)
        self.assertEqual(edge['claims'], [visible])
        self.assertEqual(edge['pair_binding'], 'missing')
        self.assertEqual(edge['docs'], [])
        self.assertNotIn(self.shared, json.dumps(data))

    def test_invalid_configuration_fails_audit_and_build(self):
        good = self.pair(self.p, self.q, 1)
        for entries in (None, {}, [None], [{}], [dict(good, extra=True)],
                        [dict(good, pair=[self.p, self.p])], [dict(good, pair=[self.p, 'P-9999'])],
                        [dict(good, pair=[True, self.q])], [dict(good, claim=self.c1)],
                        [dict(good, claim=[])], [dict(good, documents={})],
                        [good, dict(good, pair=[self.q, self.p])],
                        [dict(good, documents=[{'artifact': self.book}])],
                        [dict(good, documents=[{'artifact': self.book, 'pdf_page': True}])],
                        [dict(good, documents=[{'artifact': 'A-9999', 'pdf_page': 1}])]):
            with self.subTest(entries=entries):
                self.pairs(entries)
                self.assertTrue(any('identity_versions' in e for e in audit.run(Case(self.case))['errors']))
                with self.assertRaises(KinError):
                    site.build(Case(self.case), 'private')

    def test_unrelated_or_closed_claim_and_unlinked_source_are_rejected(self):
        other = self.identity(self.p + ';' + self.r, 'Иная пара', 'Иной план')
        for entry in (self.pair(self.p, self.q, 1, other), self.pair(self.p, self.q, 1)):
            self.pairs([entry])
            if entry['claim'] == self.shared:
                self.kin('update', self.shared, 'status=rejected')
            with self.assertRaises(KinError):
                self.data()
        self.kin('update', self.shared, 'status=hypothesis')
        unrelated = self.add_source('unrelated')
        entry = self.pair(self.p, self.q, 1)
        entry['documents'] = [{'artifact': unrelated}]
        self.pairs([entry])
        with self.assertRaises(KinError):
            self.data()

    def test_pdf_alias_uses_resolved_file_type_for_required_page(self):
        case = Case(self.case)
        alias = case.root / 'sources' / 'alias-without-extension'
        try:
            alias.symlink_to(case.root / case.index('artifacts')[self.book]['file'])
        except OSError:
            self.skipTest('создание симлинков недоступно')
        original = case.index('artifacts')[self.book]
        self.book = case.add('artifacts', {**{k: v for k, v in original.items() if k != 'artifact_id'},
                                           'file': 'sources/alias-without-extension'}, 'Test Author')['artifact_id']
        self.kin('update', self.shared, 'artifact_ids=' + self.book)
        entry = self.pair(self.p, self.q, 1)
        entry['documents'][0].pop('pdf_page')
        self.pairs([entry])
        self.assertTrue(any('pdf_page' in e for e in audit.run(Case(self.case))['errors']))
        with self.assertRaises(KinError):
            self.data()


class TestPairViewer(PairFixture):
    def probe(self, out, script, lang):
        chrome = site.find_chrome()
        if not chrome:
            self.skipTest('нужен Chrome или Chromium')
        page = site.translate(site.WEB.joinpath('index.html').read_text(encoding='utf-8'), lang)
        (out / 'probe.html').write_text(page.replace('</script>', script + '</script>', 1), encoding='utf-8')
        handler = type('Handler', (site._Quiet,), {'allowed_hosts': frozenset({'unset'})})
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(handler, directory=str(out)))
        port = server.server_address[1]
        handler.allowed_hosts = frozenset({f'127.0.0.1:{port}'})
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        args = [chrome, '--headless=new', '--disable-gpu', '--no-first-run',
                '--user-data-dir=' + str(self.case.parent / ('chrome-pair-' + lang)),
                '--virtual-time-budget=12000', '--dump-dom', f'http://127.0.0.1:{port}/probe.html']
        if hasattr(os, 'geteuid') and os.geteuid() == 0:
            args.insert(1, '--no-sandbox')
        try:
            result = subprocess.run(args, capture_output=True, text=True, encoding='utf-8', timeout=60)
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=5)
        match = re.search(r'<pre id="result"[^>]*>(.*?)</pre>', result.stdout, re.S)
        self.assertIsNotNone(match, result.stderr[-1000:])
        data = json.loads(html.unescape(match.group(1)))
        self.assertNotIn('error', data)
        return data

    def test_real_pair_buttons_open_separate_pages_and_missing_pair_has_no_button(self):
        ab = self.identity(self.p + ';' + self.q, 'Сравнить первую пару', 'Проверить восприемников')
        ac = self.identity(self.p + ';' + self.r, 'Сравнить вторую пару', 'Проверить двор')
        entries = [self.pair(self.p, self.q, 1, ab), self.pair(self.p, self.r, 2, ac)]
        entries[0]['documents'][0]['note'] = '<img id="injected" src=x onerror="window.injected=1">'
        self.pairs(entries)
        _, out = self.data()
        script = """
        (async function probe() {
          if (!LAY) { setTimeout(probe, 20); return; }
          relayout(null, false); S.sel = __PERSON__; S.tab = 'person'; S.ptab = 'research'; renderPanel();
          const cells = [...document.querySelectorAll('#q-identity .pv')], results = [];
          for (const cell of cells) {
            const button = cell.querySelector('[data-doc]');
            if (!button) throw new Error('Missing pair document button');
            button.click();
            const frame = document.querySelector('#stage iframe');
            results.push({url: frame.getAttribute('src'), text: cell.textContent,
              caption: document.getElementById('vcap').textContent, status: (await fetch(frame.src)).status});
          }
          S.sel = __OTHER__; renderPanel();
          const missing = [...document.querySelectorAll('#q-identity .pv')].find(cell => !cell.querySelector('[data-doc]'));
          const missingText = missing?.textContent;
          showEdge(D.edges.find(e => e.pair_binding === 'missing'));
          const missingEdge = document.getElementById('pbody').textContent;
          showEdge({...D.edges.find(e => e.pair_binding === 'explicit'), docs: []});
          const emptyEdge = document.getElementById('pbody').textContent;
          const pre = document.createElement('pre'); pre.id = 'result';
          pre.textContent = JSON.stringify({results, missing: missingText, missingEdge, emptyEdge,
            injected: !!window.injected || !!document.getElementById('injected')}); document.body.appendChild(pre);
        })().catch(e => {const pre = document.createElement('pre'); pre.id='result'; pre.textContent=JSON.stringify({error:String(e)});document.body.appendChild(pre);});
        """.replace('__PERSON__', json.dumps(self.p)).replace('__OTHER__', json.dumps(self.q))
        for lang in ('ru', 'en'):
            with self.subTest(lang=lang):
                data = self.probe(out, script, lang)
                self.assertFalse(data['injected'])
                self.assertEqual(len(data['results']), 2)
                self.assertEqual([r['url'].partition('#')[2] for r in data['results']], ['page=1', 'page=2'])
                self.assertTrue(all(r['status'] == 200 for r in data['results']))
                self.assertIn('Проверить восприемников', data['results'][0]['text'])
                self.assertNotIn('Проверить двор', data['results'][0]['text'])
                self.assertIn('Проверить двор', data['results'][1]['text'])
                self.assertIn('have not been assigned' if lang == 'en' else 'не привязаны', data['missing'])
                self.assertIn('have not been assigned' if lang == 'en' else 'не привязаны', data['missingEdge'])
                self.assertIn('No documents are available' if lang == 'en' else 'Нет доступных документов', data['emptyEdge'])

    def test_other_exact_pair_claim_remains_visible_without_configuration(self):
        self.kin('update', self.shared, 'subject_person_ids=' + self.p + ';' + self.q)
        self.kin('update', self.shared, 'statement=Первое сравнение')
        second = self.identity(self.p + ';' + self.q, 'Второе сравнение', 'Второй план')
        self.configure({self.shared: [{'artifact': self.book, 'pdf_page': 1}],
                        second: [{'artifact': self.book, 'pdf_page': 2}]})
        _, out = self.data()
        script = """
        (function probe() {
          if (!LAY) { setTimeout(probe, 20); return; }
          relayout(null, false); S.sel = __PERSON__; S.tab = 'person'; S.ptab = 'research'; renderPanel();
          const box = document.getElementById('q-identity');
          const pre = document.createElement('pre'); pre.id = 'result';
          pre.textContent = JSON.stringify({text: box.textContent, pages: [...box.querySelectorAll('[data-doc]')]
            .flatMap(b => DOCREF.get(b.dataset.doc).docs.map(d => d.pdf_page))}); document.body.appendChild(pre);
        })();
        """.replace('__PERSON__', json.dumps(self.p))
        for lang in ('ru', 'en'):
            with self.subTest(lang=lang):
                data = self.probe(out, script, lang)
                for text in ('Первое сравнение', 'Второе сравнение', 'Общий план', 'Второй план'):
                    self.assertIn(text, data['text'])
                self.assertCountEqual(data['pages'], [1, 2])
