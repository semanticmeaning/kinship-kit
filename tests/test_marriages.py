"""Вымышленные браки: предупреждения, принятые косвенные выводы и границы публикации."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import Base  # noqa: E402
from kin import audit, marriages, publish, site, site_publish, tree_data  # noqa: E402
from kin.store import Case, KinError  # noqa: E402
from test_document_links import write_pdf  # noqa: E402


class MarriageFixture(Base):
    def setUp(self):
        super().setUp()
        self.source = self.add_source('marriage', text='[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Брачная запись')
        self.p = self.person('Ветлугин Николай', 'deceased', 'identity-confirmed', '--birth', '1880')
        self.q = self.person('Корнева Анна', 'deceased', 'identity-confirmed', '--birth', '1882')
        self.r = self.person('Луговая Мария', 'deceased', 'identity-confirmed', '--birth', '1885')
        self.c1 = self.claim([self.p, self.q])
        self.c2 = self.claim([self.p, self.r])
        self.r1 = self.rel(self.q, self.c1)
        self.r2 = self.rel(self.r, self.c2)
        self.configure(versions={'marriage_order': {self.p: [self.q, self.r]}})
        case = Case(self.case)
        with case.lock():
            case.config['root_person'] = self.p
            case.save_config('Test Author', 'synthetic root', {})

    def claim(self, subjects, kind='marriage', **extra):
        return Case(self.case).add('claims', {'claim_type': kind, 'subject_person_ids': ';'.join(subjects),
               'statement': '[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Основание события', 'artifact_ids': self.source,
               'status': 'single-source', **extra})['claim_id']

    def rel(self, partner, cid):
        return Case(self.case).add('relationships', {'person_a_id': self.p, 'person_b_id': partner,
               'relationship_type': 'spouse-of', 'supporting_artifact_ids': self.source,
               'claim_ids': cid, 'status': 'single-source'})['relationship_id']

    def configure(self, **values):
        case = Case(self.case)
        with case.lock():
            case.config.setdefault('site', {}).update(values)
            case.save_config('Test Author', 'synthetic marriage config', {})

    def inference(self, **extra):
        spec = {'person': self.p, 'later_spouse': self.r, 'claim_ids': [self.c2],
                'basis': 'Косвенный вывод по следующему браку; дата смерти не установлена.', **extra}
        self.configure(marriage_end_inferences={self.r1: spec})

    def review(self, **extra):
        spec = {'relationship_ids': [self.r1, self.r2], 'artifact_ids': [self.source],
                'text': 'Порядок известен, причина окончания первого брака не установлена.', **extra}
        self.configure(marriage_reviews={self.p: spec})

    def data(self, profile='private'):
        case = Case(self.case)
        pub, _ = publish.build(case, profile)
        return tree_data.build(case, profile, pub)[0]

    def edge(self, data, rid=None):
        return next(e for e in data['edges'] if e['id'] == (rid or self.r1))


class TestMarriages(MarriageFixture):
    def test_two_active_marriages_warn_without_inventing_ending(self):
        data = self.data()
        self.assertEqual(data['marriage_conflicts'][0]['marriages'], [self.r1, self.r2])
        self.assertTrue(all('end' not in e and e['marriage_state'] == 'active' for e in data['edges']))
        self.assertEqual(self.edge(data)['marriage_order'][self.p], 1)

    def test_missing_order_does_not_infer_widowhood(self):
        self.configure(versions={})
        self.assertEqual(len(self.data()['marriage_conflicts']), 1)
        self.assertTrue(all('marriage_order' not in e and 'end' not in e for e in self.data()['edges']))

    def test_legacy_layout_order_without_spouse_r_does_not_create_marriage(self):
        unrelated = self.person('Корнев Алексей', 'deceased', 'candidate')
        self.configure(versions={'marriage_order': {self.p: [self.q, unrelated]}})
        self.assertEqual(audit.run(Case(self.case))['errors'], [])
        data = self.data()
        self.assertEqual(data['versions']['marriage_order'][self.p], [self.q, unrelated])
        self.assertEqual(len([e for e in data['edges'] if e['t'] == 'spouse']), 2)
        self.assertTrue(all('end' not in e and 'marriage_order' not in e for e in data['edges']))

    def test_empty_order_is_valid_and_does_not_infer_ending(self):
        self.configure(versions={'marriage_order': {self.p: []}})
        self.assertEqual(audit.run(Case(self.case))['errors'], [])
        self.assertEqual(len(self.data()['marriage_conflicts']), 1)

    def test_existing_order_survives_standard_person_merges(self):
        canonical = self.person('Ветлугин Николай второй профиль', 'deceased', 'identity-confirmed', '--birth', '1880')
        wife = self.person('Корнева Анна второй профиль', 'deceased', 'identity-confirmed', '--birth', '1882')
        for duplicate, main in ((self.p, canonical), (self.q, wife)):
            self.kin('person', 'merge', duplicate, main, '--force', '--by', 'Test Author', '--reason', 'Синтетический дубль')
        self.assertEqual(audit.run(Case(self.case))['errors'], [])
        self.assertEqual(marriages.load(Case(self.case))['orders'], {canonical: [wife, self.r]})
        data = self.data()
        self.assertEqual(data['versions']['marriage_order'], {canonical: [wife, self.r]})
        self.assertEqual(data['marriage_conflicts'][0]['person'], canonical)
        self.assertEqual(self.edge(data)['marriage_order'][canonical], 1)

    def test_alias_orders_cannot_conflict_or_repeat_a_canonical_partner(self):
        canonical = self.person('Ветлугин Николай второй профиль', 'deceased', 'identity-confirmed')
        self.kin('person', 'merge', self.p, canonical, '--force', '--by', 'Test Author', '--reason', 'Синтетический дубль')
        self.configure(versions={'marriage_order': {self.p: [self.q, self.r], canonical: [self.r, self.q]}})
        with self.assertRaises(KinError):
            marriages.load(Case(self.case))
        wife = self.person('Корнева Анна второй профиль', 'deceased', 'identity-confirmed')
        self.kin('person', 'merge', self.q, wife, '--force', '--by', 'Test Author', '--reason', 'Синтетический дубль')
        self.configure(versions={'marriage_order': {self.p: [self.q, wife]}})
        with self.assertRaises(KinError):
            marriages.load(Case(self.case))

    def test_explicit_inference_stays_research_and_does_not_create_death_or_change_registers(self):
        before = {name: Case(self.case).path(name).read_bytes() for name in ('persons', 'relationships', 'claims')}
        self.inference()
        data = self.data()
        end = self.edge(data)['end']
        self.assertTrue(end['inferred'])
        self.assertEqual(end['lv'], 'research')
        self.assertEqual(end['claims'], [self.c2])
        self.assertNotIn('date', end)
        self.assertEqual(data['marriage_conflicts'], [])
        self.assertTrue(all(c['type'] != 'death' for c in data['claims']))
        self.assertEqual(before, {name: Case(self.case).path(name).read_bytes() for name in before})

    def test_direct_divorce_overrides_inference(self):
        cid = self.claim([self.p, self.q], kind='divorce')
        self.inference()
        end = self.edge(self.data())['end']
        self.assertEqual(end['claim'], cid)
        self.assertEqual(end['kind'], 'divorce')
        self.assertNotIn('inferred', end)

    def test_native_direct_widowhood_policy_is_preserved(self):
        cid = self.claim([self.p, self.r], kind='widowhood')
        self.assertEqual(self.edge(self.data(), self.r2)['end']['claim'], cid)
        self.assertEqual(self.data()['marriage_conflicts'][0]['marriages'], [self.r1])

    def test_rejected_basis_does_not_apply_inference(self):
        self.inference()
        for status in ('rejected', 'superseded'):
            Case(self.case).update(self.c2, {'status': status})
            with self.subTest(status=status):
                self.assertNotIn('end', self.edge(self.data()))
                self.assertTrue(self.data()['marriage_conflicts'])

    def test_review_explains_gap_but_does_not_resolve_conflict(self):
        self.review()
        data = self.data()
        self.assertIn('причина окончания', data['marriage_conflicts'][0]['review']['text'])
        self.assertTrue(all('end' not in e for e in data['edges']))

    def test_resolved_conflict_does_not_keep_warning(self):
        self.review()
        self.claim([self.p, self.q], kind='divorce')
        self.assertEqual(self.data()['marriage_conflicts'], [])

    def test_three_active_marriages_are_warning_not_inference(self):
        fourth = self.person('Луговая Елена', 'deceased', 'identity-confirmed')
        self.rel(fourth, self.claim([self.p, fourth]))
        self.assertEqual(len(self.data()['marriage_conflicts'][0]['marriages']), 3)
        self.assertTrue(all('end' not in e for e in self.data()['edges']))

    def test_hidden_later_spouse_suppresses_inference_and_review(self):
        self.inference()
        self.review()
        for changes, profiles in (({'living_status': 'living'}, ('public',)),
                                  ({'publication': 'deny'}, ('public', 'private'))):
            Case(self.case).update(self.r, changes)
            for profile in profiles:
                data = self.data(profile)
                self.assertNotIn('end', self.edge(data))
                self.assertNotIn('Косвенный вывод по', json.dumps(data, ensure_ascii=False))
                self.assertEqual(data['marriage_reviews'], {})
                self.assertNotIn('marriage_order', self.edge(data))

    def test_hidden_basis_source_cannot_restore_annotations(self):
        self.inference()
        self.review()
        case = Case(self.case)
        publication, _ = publish.build(case, 'public')
        publication['sources'] = []  # источник исключён из переданного публикационного набора
        data = tree_data.build(case, 'public', publication)[0]
        self.assertFalse(any(e.get('end', {}).get('inferred') for e in data['edges']))
        self.assertEqual(data['marriage_reviews'], {})

    def test_denied_scan_is_not_restored_through_inferred_ending(self):
        self.inference()
        Case(self.case).update(self.source, {'scan_publication': 'deny'})
        data = self.data('public')
        self.assertTrue(self.edge(data)['end']['inferred'])
        self.assertEqual(next(c for c in data['claims'] if c['id'] == self.c2)['docs'], [])
        self.assertEqual(data['arts'][self.source]['files'], [])

    def test_hidden_claim_of_relationship_suppresses_freeform_review(self):
        self.review()
        hidden = self.person('Корнев Алексей', 'living', 'identity-confirmed')
        cid = self.claim([self.p, hidden], kind='other')
        Case(self.case).update(self.r2, {'claim_ids': self.c2 + ';' + cid})
        self.assertEqual(self.data('public')['marriage_reviews'], {})

    def test_invalid_inferences_fail_audit_and_build(self):
        self.inference()
        valid = copy.deepcopy(Case(self.case).config['site']['marriage_end_inferences'])
        for patch in ({'person': self.r}, {'person': []}, {'later_spouse': self.q}, {'later_spouse': 'P-9999'},
                      {'claim_ids': []}, {'claim_ids': [self.c1]}, {'claim_ids': ['C-9999']},
                      {'basis': ''}, {'basis': 'bad\x00'}, {'other': True}):
            value = copy.deepcopy(valid)
            value[self.r1].update(patch)
            self.configure(marriage_end_inferences=value)
            with self.subTest(patch=patch):
                self.assertTrue(audit.run(Case(self.case))['errors'])
                with self.assertRaises(KinError):
                    self.data()

    def test_invalid_reviews_and_orders_fail_cleanly(self):
        for value in (None, [], {self.p: {}}, {self.p: {'relationship_ids': [self.r1], 'artifact_ids': ['A-9999'], 'text': 'x'}}):
            self.configure(marriage_reviews=value)
            with self.subTest(value=value), self.assertRaises(KinError):
                marriages.load(Case(self.case))
        self.configure(marriage_reviews={})
        for seq in ([self.q, self.q], [self.p], ['P-9999'], 'bad', [None]):
            self.configure(versions={'marriage_order': {self.p: seq}})
            with self.subTest(seq=seq), self.assertRaises(KinError):
                marriages.load(Case(self.case))

    def test_unrelated_review_source_and_relationship_are_rejected(self):
        source = self.add_source('unrelated')
        self.review(artifact_ids=[source])
        with self.assertRaises(KinError):
            marriages.load(Case(self.case))
        self.review(relationship_ids=['R-9999'])
        with self.assertRaises(KinError):
            marriages.load(Case(self.case))

    def test_invalid_inference_does_not_guess_ambiguous_later_relationship(self):
        self.rel(self.r, self.c2)
        self.inference()
        with self.assertRaises(KinError):
            marriages.load(Case(self.case))

    def test_annotation_changes_version_and_publication_fingerprint(self):
        before = self.data()['meta']['version']
        digest = site_publish.input_digest(Case(self.case), 'private')
        self.review()
        self.assertNotEqual(before, self.data()['meta']['version'])
        self.assertNotEqual(digest, site_publish.input_digest(Case(self.case), 'private'))

    def test_private_note_leaks_are_still_blocked_in_public_build(self):
        self.person('Корнев Алексей', 'living', 'identity-confirmed')
        self.inference(basis='Корнев Алексей — приватное пояснение')
        with self.assertRaises(KinError):
            site.build(Case(self.case), 'public')

    def test_bad_config_closes_previous_publication(self):
        target = Path(self.tmp.name) / 'www'
        site_publish.publish(Case(self.case), 'public', target)
        self.inference(claim_ids=['C-9999'])
        with self.assertRaises(KinError):
            site_publish.publish(Case(self.case), 'public', target)
        self.assertFalse(target.exists())


class TestMarriagePanel(MarriageFixture):
    def test_real_panel_modes_translations_escaping_and_document_buttons(self):
        if not site.find_chrome():
            self.skipTest('нужен Chrome или Chromium')
        self.inference(basis='<img id="injected" src=x onerror="window.injected=1"> Вывод')
        self.review()
        script = """
        (function marriageProbe() {
          if (!LAY) {setTimeout(marriageProbe, 20); return;}
          relayout(null, false); S.sel=__P__; S.tab='person'; S.ptab='family';
          const results=[];
          for (const mode of ['hyp','conf','hyp']) {
            setMode(mode,false); relayout(null,false); renderPanel();
            const box=document.querySelector('.marriage-info');
            const button=box?.querySelector('[data-doc="__C__"]');
            const reviewButton=box?.querySelector('[data-doc="marriage-review:__PERSON__"]');
            if(button)button.click();
            results.push({mode,warning:!!box?.querySelector('.marriage-warning'),
              inferred:!!box?.querySelector('.marriage-inference'),text:box?.textContent||'',
              docs:button?(DOCREF.get(button.dataset.doc)?.docs||[]).map(d=>d.a):[],
              reviewDocs:reviewButton?(DOCREF.get(reviewButton.dataset.doc)?.docs||[]).map(d=>d.a):[]});
          }
          const pre=document.createElement('pre');pre.id='chk';
          pre.textContent=JSON.stringify({results,injected:!!window.injected||!!document.getElementById('injected')});
          document.body.appendChild(pre);
        })();
        """.replace('__P__', json.dumps(self.p)).replace('__C__', self.c2).replace('__PERSON__', self.p)
        for lang in ('ru', 'en'):
            case = Case(self.case)
            with case.lock():
                case.config['language'] = lang
                case.save_config('Test Author', 'synthetic language', {})
            out = site.build(Case(self.case), 'private')
            page = Path(self.tmp.name) / ('probe-' + lang + '.html')
            template = site.translate((site.WEB / 'index.html').read_text(encoding='utf-8'), lang)
            page.write_text(template.replace('</script>', script + '</script>', 1), encoding='utf-8')
            result = site.layout_probe(out, 'marriagecheck=1', page)
            self.assertIsNotNone(result)
            self.assertFalse(result['injected'])
            self.assertEqual([r['warning'] for r in result['results']], [False, True, False])
            self.assertEqual([r['inferred'] for r in result['results']], [True, False, True])
            self.assertEqual(result['results'][0]['docs'], [self.source])
            self.assertEqual(result['results'][1]['reviewDocs'], [self.source])
            self.assertIn('Inferred ending' if lang == 'en' else 'Косвенный вывод', result['results'][0]['text'])

    def test_review_button_preserves_published_pdf_page_and_locator(self):
        if not site.find_chrome():
            self.skipTest('нужен Chrome или Chromium')
        path = Path(self.tmp.name) / 'book.pdf'
        write_pdf(path)
        aid = json.loads(self.kin('source', 'add', str(path), '--title', 'Синтетическая брачная книга',
                                  '--kind', 'document-image', '--scan-publication', 'allow', '--json').stdout)['artifact_id']
        Case(self.case).update(self.c1, {'artifact_ids': aid})
        Case(self.case).update(self.r1, {'supporting_artifact_ids': aid})
        self.configure(document_links={self.r1: [{'artifact': aid, 'pdf_page': 2, 'locator': 'л. 4, № 2'}]})
        self.review(artifact_ids=[aid])
        out = site.build(Case(self.case), 'public')
        script = """
        (function probeReview() {
          if(!LAY){setTimeout(probeReview,20);return;}
          S.sel=__P__; S.tab='person'; S.ptab='family';setMode('conf',false);renderPanel();
          const button=document.querySelector('[data-doc="marriage-review:__PERSON__"]');
          if(button)button.click();
          const docs=DOCREF.get('marriage-review:__PERSON__')?.docs||[];
          const pre=document.createElement('pre');pre.id='chk';
          pre.textContent=JSON.stringify({button:!!button,docs,url:document.querySelector('#stage iframe')?.getAttribute('src')});
          document.body.appendChild(pre);
        })();
        """.replace('__P__', json.dumps(self.p)).replace('__PERSON__', self.p)
        page = Path(self.tmp.name) / 'review-probe.html'
        page.write_text((site.WEB / 'index.html').read_text(encoding='utf-8').replace('</script>', script + '</script>', 1), encoding='utf-8')
        result = site.layout_probe(out, 'reviewcheck=1', page)
        self.assertIsNotNone(result)
        self.assertTrue(result['button'])
        self.assertEqual([(d['a'], d['pdf_page'], d['locator']) for d in result['docs']], [(aid, 2, 'л. 4, № 2')])
        self.assertTrue(result['url'].endswith('#page=2'), result)
