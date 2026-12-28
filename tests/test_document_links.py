"""Синтетические документы: разные факты одной книги, локаторы, профили и реальный просмотрщик."""
from __future__ import annotations

import functools
import html
import http.server
import json
import os
import re
import struct
import subprocess
import sys
import threading
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import Base  # noqa: E402
from kin import audit, publish, site  # noqa: E402
from kin.store import Case, KinError  # noqa: E402


def write_pdf(path: Path, visible_text: bytes | None = None) -> None:
    """Две страницы, собственный минимальный PDF без внешних библиотек."""
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>']
    for content in (5, 6):
        font = ' /Resources << /Font << /F1 7 0 R >> >>' if visible_text is not None else ''
        objects.append(f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300]{font} /Contents {content} 0 R >>'.encode())
    objects += [b'<< /Length 0 >>\nstream\n\nendstream'] * 2
    if visible_text is not None:
        stream = b'BT /F1 12 Tf 10 100 Td (' + visible_text + b') Tj ET'
        objects[4] = f'<< /Length {len(stream)} >>\nstream\n'.encode() + stream + b'\nendstream'
        objects += [b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>', b'<< /Producer (kin synthetic fixture) >>']
    data = b'%PDF-1.4\n% ' + '[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ]'.encode() + b'\n'
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += f'{i} 0 obj\n'.encode() + obj + b'\nendobj\n'
    start = len(data)
    size = len(objects) + 1
    data += f'xref\n0 {size}\n0000000000 65535 f \n'.encode()
    data += b''.join(f'{n:010d} 00000 n \n'.encode() for n in offsets)
    data += f'trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n'.encode()
    path.write_bytes(data)


def write_png(path: Path) -> None:
    def chunk(kind, data):
        return struct.pack('!I', len(data)) + kind + data + struct.pack('!I', zlib.crc32(kind + data))
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!2I5B', 1, 1, 8, 2, 0, 0, 0)) +
                     chunk(b'iTXt', b'Comment\0\0\0\0\0' + '[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ]'.encode()) +
                     chunk(b'IDAT', zlib.compress(b'\0\xff\xff\xff')) + chunk(b'IEND', b''))


class DocumentFixture(Base):
    def setUp(self):
        super().setUp()
        path = Path(self.tmp.name) / 'book.pdf'
        write_pdf(path)
        self.book = json.loads(self.kin('source', 'add', str(path), '--title', 'Вымышленная книга', '--kind',
                                        'document-image', '--scan-publication', 'allow', '--json').stdout)['artifact_id']
        self.p = self.person('Ветлугин Николай', 'deceased', 'identity-confirmed', '--birth', '1880')
        self.q = self.person('Корнев Пётр', 'deceased', 'identity-confirmed', '--birth', '1882')
        self.c1 = self.claim('Первая запись')
        self.c2 = self.claim('Вторая запись')

    def claim(self, text, artifact=None, subjects=None):
        return json.loads(self.kin('claim', 'add', '--type', 'other', '--subject', subjects or self.p,
                                   '--statement', text, '--sources', artifact or self.book,
                                   '--status', 'single-source', '--json').stdout)['claim_id']

    def configure(self, links):
        case = Case(self.case)
        with case.lock():
            case.config.setdefault('site', {})['document_links'] = links
            case.save_config('Test Author', 'document-links', {})

    def pages(self):
        self.configure({self.c1: [{'artifact': self.book, 'pdf_page': 1, 'locator': 'л. 7 об., № 4'}],
                        self.c2: [{'artifact': self.book, 'pdf_page': 2, 'locator': 'л. 8, № 5'}]})

    def data(self, profile='private'):
        out = site.build(Case(self.case), profile)
        return json.loads((out / 'tree.json').read_text(encoding='utf-8')), out


class TestDocumentLinks(DocumentFixture):
    def test_pdf_xref_boundary_is_not_a_phone_but_real_contacts_still_block(self):
        path = Path(self.tmp.name) / 'fixture.pdf'
        write_pdf(path)
        self.assertEqual(publish.check_leaks([path], []), [])
        self.assertTrue(publish.check_leaks_text('7\n0000000000', []))
        with path.open('ab') as stream:
            stream.write(b'% contact: ' + ('+' + '7 000 000 00 00').encode() + b'\n')  # check_repo: allow — синтетический номер
        self.assertTrue(any('телефон' in p for p in publish.check_leaks([path], [])))
        contact = ('+' + '7 000 000 00 00').encode()  # check_repo: allow — синтетический номер
        write_pdf(path, b'SYNTHETIC contact: ' + contact)
        self.assertTrue(any(contact.decode() in p for p in publish.check_leaks([path], [])))

    def test_xref_looking_visible_text_cannot_hide_a_phone(self):
        path = Path(self.tmp.name) / 'visible.pdf'
        contact = b'SYNTHETIC contact:\nxref\n0 7\n9000000000 00000 n'
        write_pdf(path, contact)
        problems = publish.check_leaks([path], [])
        self.assertTrue(any('7\n9000000000' in p for p in problems), problems)
        original = path.read_bytes()
        for damaged in (original.replace(b'%%EOF', b'%%broken'),
                        re.sub(rb'startxref\n[0-9]+', b'startxref\n99999999999', original)):
            path.write_bytes(damaged)
            self.assertTrue(publish.check_leaks([path], []))

    def test_two_claims_share_one_file_but_keep_their_own_pages(self):
        self.pages()
        data, out = self.data()
        claims = {c['id']: c for c in data['claims']}
        self.assertEqual(claims[self.c1]['docs'][0]['pdf_page'], 1)
        self.assertEqual(claims[self.c2]['docs'][0]['pdf_page'], 2)
        self.assertEqual(claims[self.c1]['docs'][0]['locator'], 'л. 7 об., № 4')
        self.assertEqual(len(data['arts'][self.book]['files']), 1)
        self.assertEqual(len(list((out / 'docs' / self.book).iterdir())), 1)
        self.assertEqual(audit.run(Case(self.case))['errors'], [])

    def test_relationship_inherits_claim_pages_and_explicit_link_overrides_them(self):
        self.pages()
        rel = json.loads(self.kin('rel', 'add', self.p, 'sibling-of', self.q, '--sources', self.book,
                                  '--claims', self.c1 + ';' + self.c2, '--status', 'single-source', '--json').stdout)['relationship_id']
        data, _ = self.data()
        edge = next(e for e in data['edges'] if e['id'] == rel)
        self.assertEqual([d['pdf_page'] for d in edge['docs']], [1, 2])
        self.configure({rel: [{'artifact': self.book, 'pdf_page': 2, 'note': 'Основание связи'}]})
        data, _ = self.data()
        edge = next(e for e in data['edges'] if e['id'] == rel)
        self.assertEqual([d['pdf_page'] for d in edge['docs']], [2])

    def test_single_file_without_binding_and_multiple_selected_pages(self):
        text = self.add_source('scan', text='[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Отдельная выписка')
        cid = self.claim('Выписка', text)
        data, _ = self.data()
        self.assertEqual(next(c for c in data['claims'] if c['id'] == cid)['docs'],
                         [{'a': text, 'f': ['scan.txt'], 'role': 'supporting'}])
        self.configure({self.c1: [{'artifact': self.book, 'pdf_page': 1}, {'artifact': self.book, 'pdf_page': 2}]})
        data, _ = self.data()
        self.assertEqual([d['pdf_page'] for d in next(c for c in data['claims'] if c['id'] == self.c1)['docs']], [1, 2])

    def test_bad_configuration_fails_audit_and_build(self):
        for value in (None, [], {self.c1: {}}, {'C-9999': []}, {self.c1: [None]},
                      {self.c1: [{'artifact': self.book, 'path': '../secret'}]},
                      {self.c1: [{'artifact': 'A-9999'}]},
                      *({self.c1: [{'artifact': self.book, 'pdf_page': p}]} for p in (True, 0, -1, 1.5, '2', 2**40)),
                      {self.c1: [{'artifact': self.book, 'locator': []}]},
                      {self.c1: [{'artifact': self.book, 'note': '\x00'}]},
                      {self.c1: [{'artifact': self.book, 'pdf_page': 1}] * 2}):
            with self.subTest(value=value):
                self.configure(value)
                self.assertTrue(audit.run(Case(self.case))['errors'])
                with self.assertRaises(KinError):
                    site.build(Case(self.case))

    def test_bad_site_container_gives_validation_error(self):
        case = Case(self.case)
        with case.lock():
            case.config['site'] = None
            case.save_config('Test Author', 'document-links', {})
        self.assertTrue(audit.run(Case(self.case))['errors'])
        with self.assertRaisesRegex(KinError, 'site должен быть объектом'):
            self.data()

    def test_unrelated_artifact_and_page_on_non_pdf_are_rejected(self):
        other = self.add_source('other')
        self.configure({self.c1: [{'artifact': other}]})
        with self.assertRaises(KinError):
            self.data()
        cid = self.claim('Отдельный текст', other)
        self.configure({cid: [{'artifact': other, 'pdf_page': 1}]})
        with self.assertRaisesRegex(KinError, 'только для файла PDF'):
            self.data()

    def test_profile_filtering_and_hidden_claim_metadata(self):
        hidden = self.person('Корнев Алексей', 'living', 'identity-confirmed')
        cid = self.claim('Запись о живом', subjects=hidden)
        self.configure({cid: [{'artifact': self.book, 'pdf_page': 2, 'note': 'Корнев Алексей скрытый локатор'}],
                        self.c1: [{'artifact': self.book, 'pdf_page': 1, 'note': 'Разрешённое пояснение'}]})
        data, _ = self.data('public')
        serialized = json.dumps(data, ensure_ascii=False)
        self.assertNotIn('скрытый локатор', serialized)
        self.assertIn('Разрешённое пояснение', serialized)
        self.kin('update', self.book, 'scan_publication=deny')
        data, out = self.data('public')
        self.assertNotIn('Разрешённое пояснение', json.dumps(data, ensure_ascii=False))
        self.assertFalse((out / 'docs' / self.book).exists())
        self.assertEqual(next(c for c in data['claims'] if c['id'] == self.c1)['docs'], [])

    def test_locator_text_is_checked_for_leaks(self):
        self.person('Луговая Мария', 'living', 'identity-confirmed')
        self.configure({self.c1: [{'artifact': self.book, 'pdf_page': 1, 'note': 'Луговая\nМария'}]})
        with self.assertRaisesRegex(KinError, 'утечки'):
            self.data('public')
        self.configure({self.c1: [{'artifact': self.book, 'pdf_page': 1, 'note': '+' + '7\n000 000 00 00'}]})
        with self.assertRaisesRegex(KinError, 'телефон'):
            self.data('public')

    def test_binding_does_not_add_evidence_or_raise_a_fact(self):
        before, _ = self.data()
        self.pages()
        after, _ = self.data()
        for old, new in zip(before['claims'], after['claims']):
            self.assertEqual({k: v for k, v in old.items() if k != 'docs'}, {k: v for k, v in new.items() if k != 'docs'})


class TestDocumentViewer(DocumentFixture):
    def test_real_buttons_pdf_urls_captions_and_person_gallery_in_both_languages(self):
        chrome = site.find_chrome()
        if not chrome:
            self.skipTest('нужен Chrome или Chromium')
        self.pages()
        case = Case(self.case)
        with case.lock():
            case.config['site']['document_links'][self.c1][0]['note'] = '<img id="injected" src=x onerror="window.injected=1">'
            case.save_config('Test Author', 'document-links', {})
        c3 = self.claim('Запись без точной страницы')
        scan = Path(self.tmp.name) / 'scan.png'
        write_png(scan)
        aid = json.loads(self.kin('source', 'add', str(scan), '--title', 'Отдельный скан', '--kind',
                                  'document-image', '--json').stdout)['artifact_id']
        c4 = self.claim('Запись на отдельном скане', aid)
        _, out = self.data()
        script = """
        (async function probe() {
          if (!LAY) { setTimeout(probe, 20); return; }
          relayout(null, false); S.sel = __PERSON__; S.tab = 'person'; S.ptab = 'research'; renderPanel();
          const results = [];
          for (const id of __CLAIMS__) {
            const button = document.querySelector('#pr [data-doc="' + id + '"]');
            if (!button) throw new Error('No actual document button for ' + id);
            button.click();
            const frame = document.querySelector('#stage iframe');
            const image = document.getElementById('vimg'), file = frame || image;
            const response = await fetch(file.src.split('#')[0]);
            results.push({url: file.getAttribute('src'), caption: document.getElementById('vcap').textContent,
              status: response.status, kind: frame ? 'pdf' : 'img', magic: Array.from(new Uint8Array(await response.arrayBuffer()).slice(0,4)),
              groups: document.querySelectorAll('#vthumbs .tg').length});
          }
          S.ptab = 'family'; renderPanel();
          const gallery = DOCREF.get('P:' + __PERSON__);
          const pre = document.createElement('pre'); pre.id = 'result';
          pre.textContent = JSON.stringify({results, pages: gallery.docs.map(d => d.pdf_page || null),
            injected: !!window.injected || !!document.getElementById('injected')});
          document.body.appendChild(pre);
        })().catch(e => {const pre = document.createElement('pre'); pre.id = 'result'; pre.textContent=JSON.stringify({error:String(e)});document.body.appendChild(pre);});
        """.replace('__PERSON__', json.dumps(self.p)).replace('__CLAIMS__', json.dumps([self.c1, self.c2, c3, c4]))
        for lang in ('ru', 'en'):
            with self.subTest(lang=lang):
                page = site.translate((site.WEB / 'index.html').read_text(encoding='utf-8'), lang)
                (out / 'probe.html').write_text(page.replace('</script>', script + '</script>', 1), encoding='utf-8')
                handler = type('Handler', (site._Quiet,), {'allowed_hosts': frozenset({'unset'})})
                class Server(http.server.ThreadingHTTPServer):
                    def handle_error(self, request, client_address):
                        if not isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
                            super().handle_error(request, client_address)
                server = Server(('127.0.0.1', 0), functools.partial(handler, directory=str(out)))
                port = server.server_address[1]
                handler.allowed_hosts = frozenset({f'127.0.0.1:{port}'})
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                profile = Path(self.tmp.name) / ('chrome-' + lang)
                args = [chrome, '--headless=new', '--disable-gpu', '--no-first-run', f'--user-data-dir={profile}',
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
                self.assertFalse(data['injected'])
                self.assertEqual([r['url'].partition('#')[2] for r in data['results']], ['page=1', 'page=2', '', ''])
                self.assertTrue(all(r['status'] == 200 and r['groups'] == 1 for r in data['results']))
                self.assertEqual([r['magic'] for r in data['results']], [[37, 80, 68, 70]] * 3 + [[137, 80, 78, 71]])
                self.assertIn('л. 7 об., № 4', data['results'][0]['caption'])
                self.assertIn('PDF page: 1' if lang == 'en' else 'Страница PDF: 1', data['results'][0]['caption'])
                self.assertIn('PDF page not specified' if lang == 'en' else 'Страница PDF не указана', data['results'][2]['caption'])
                self.assertEqual(data['results'][3]['kind'], 'img')
                self.assertNotIn('PDF', data['results'][3]['caption'])
                self.assertCountEqual(data['pages'], [1, 2, None, None])
