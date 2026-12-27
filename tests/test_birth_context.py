"""Варианты рождения и роли мест: только вымышленные материалы и действительный браузер."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_document_links as documents  # noqa: E402
import test_identity_versions as browser  # noqa: E402
from helpers import Base  # noqa: E402
from kin import audit, site, site_publish  # noqa: E402
from kin.store import REGISTERS, Case, KinError  # noqa: E402


class BirthFixture(Base):
    def setUp(self):
        super().setUp()
        self.source = self.add_source('synthetic-birth', text='[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Запись рождения')
        self.p = self.person('Ветлугин Николай', 'deceased', 'identity-confirmed', '--birth', '1900-09-06')
        self.q = self.person('Ветлугин Пётр', 'deceased', 'identity-confirmed', '--birth', '1870')
        self.kin('case','set','root_person='+self.p)

    def add(self, register, **values):
        return Case(self.case).add(register, values, 'Test Author')[REGISTERS[register]['id']]

    def claim(self, date='', kind='birth', people=None, **extra):
        return self.add('claims', claim_type=kind, subject_person_ids=';'.join(people or [self.p]), date=date,
                        statement='Сведения из вымышленного документа', artifact_ids=self.source,
                        status='single-source', **extra)

    def context(self, **values):
        self.configure({self.p: values})

    def configure(self, contexts):
        case=Case(self.case)
        with case.lock():
            case.config.setdefault('site',{})['birth_context']=contexts
            case.save_config('Test Author','synthetic-context',{})

    def data(self, profile='private'):
        out=site.build(Case(self.case),profile)
        return json.loads((out/'tree.json').read_text(encoding='utf-8')),out

    def person_data(self, profile='private'):
        return next(p for p in self.data(profile)[0]['persons'] if p['id']==self.p)

    def probe(self, script='', lang='ru', profile='private'):
        _,out=self.data(profile)
        code="""
        (function probe(){
          if(!LAY){setTimeout(probe,20);return;}
          try {
            focusPerson(__PERSON__);S.ptab='family';renderPanel();
            const snapshot=()=>({text:document.getElementById('pbody').textContent,
              rows:[...document.querySelectorAll('#pbody .tl .ev')].map(e=>({text:e.textContent,cid:e.dataset.c||null})),
              sources:[...document.querySelectorAll('#pbody .tl [data-c]')].map(e=>e.dataset.c),
              card:cardEls.get(__PERSON__)?.textContent||''});
            __SCRIPT__
            const pre=document.createElement('pre');pre.id='result';pre.textContent=JSON.stringify(result);document.body.appendChild(pre);
          }catch(e){const pre=document.createElement('pre');pre.id='result';pre.textContent=JSON.stringify({error:String(e)});document.body.appendChild(pre);}
        })();
        """.replace('__PERSON__',json.dumps(self.p)).replace('__SCRIPT__',script or 'const result=snapshot();')
        return browser.TestPairViewer.probe(self,out,code,lang)


class TestBirthContext(BirthFixture):
    def test_conflicting_dates_keep_every_source_without_changing_registers(self):
        one=self.claim('1900-09-06')
        two=self.claim('1900-09-08')
        case=Case(self.case)
        before={r:case.path(r).read_bytes() for r in ('persons','claims','relationships')}
        p=self.person_data()
        self.assertEqual([(v['value'],v['claim'],v['lv']) for v in p['b']['options']],
                         [('1900-09-06',one,'doc1'),('1900-09-08',two,'doc1')])
        self.assertTrue(p['b']['conflict'])
        self.assertFalse(p['b']['ok'])
        self.assertTrue(all(v['ok'] for v in p['b']['options']))
        for r,contents in before.items():
            self.assertEqual(case.path(r).read_bytes(),contents)

    def test_same_value_keeps_two_sources_and_a_single_source_is_not_promoted(self):
        one=self.claim('1900-09-06')
        two=self.claim('1900-09-06')
        p=self.person_data()
        self.assertEqual({v['claim'] for v in p['b']['options']},{one,two})
        self.assertEqual({v['lv'] for v in p['b']['options']},{'doc1'})
        self.assertFalse(p['b']['conflict'])

    def test_uncertainty_precision_and_estimate_are_preserved(self):
        self.claim('1900-09?')
        self.claim('1899/1901')
        self.claim('../1900')
        p=self.person_data()
        self.assertEqual([v['value'] for v in p['b']['options']],['1900-09?','1899/1901','../1900'])
        self.assertEqual(p['b']['estimate'],'06.09.1900')
        self.assertIn('?',p['b']['options'][0]['t'])
        self.assertIn('1899',p['b']['options'][1]['t'])

    def test_missing_estimate_can_show_existing_birth_claims(self):
        Case(self.case).update(self.p,{'birth_estimate':''},'Test Author')
        self.claim('1900')
        p=self.person_data()
        self.assertIsNone(p['b'])
        self.assertEqual(p['birth_options'][0]['value'],'1900')
        self.assertEqual(Case(self.case).index('persons')[self.p]['birth_estimate'],'')

    def test_child_record_does_not_create_birth_variants_for_a_parent(self):
        mid=self.add('mentions',artifact_id=self.source,person_id=self.q,name_as_written='Вымышленный отец',
                     role='father',link_status='confirmed')
        child=self.add('mentions',artifact_id=self.source,person_id=self.p,name_as_written='Вымышленный ребёнок',
                       role='child',link_status='confirmed')
        self.claim('1900-09-06',people=[self.q,self.p],mention_ids=mid+';'+child)
        data,_=self.data()
        father=next(p for p in data['persons'] if p['id']==self.q)
        self.assertNotIn('options',father['b'])
        self.assertEqual(len(next(p for p in data['persons'] if p['id']==self.p)['b']['options']),1)

    def test_birth_baptism_and_unsourced_places_remain_distinct(self):
        self.claim('1900-09-06',place='Кленовка')
        bapt=self.claim('1900-09-08',kind='baptism',place='Церковь в Дубровке')
        self.context(place={'t':'Церковь в Дубровке','claim':bapt,'role':'baptism','note':'Место обряда'})
        p=self.person_data()
        self.assertEqual({v['role'] for v in p['birth_places']},{'birth','baptism'})
        self.assertEqual([v['value'] for v in p['b']['options']],['1900-09-06'])
        b=next(v for v in p['birth_places'] if v['role']=='baptism')
        self.assertFalse(b['ok'])
        self.assertEqual(b['date'],'08.09.1900')

    def test_legacy_place_without_event_is_related_not_a_birthplace(self):
        Case(self.case).update(self.p,{'places':'Кленовка'},'Test Author')
        p=self.person_data()
        self.assertEqual(p['birth_places'],[{'t':'Кленовка','role':'related','ok':False}])

    def test_age_and_registration_are_source_bound_and_do_not_calculate_birth(self):
        cid=self.claim('1930',kind='residence',place='Дубровка')
        self.context(ages=[{'year':1930,'claim':cid,'text':'Возраст указан как 29 лет; расчёт приблизительный.'}],
                     place={'t':'Дубровка','claim':cid,'role':'registration'})
        p=self.person_data()
        self.assertEqual(p['b']['t'],'06.09.1900')
        self.assertNotIn('options',p['b'])
        self.assertEqual(p['ages'][0]['year'],1930)
        self.assertEqual(p['birth_places'][0]['role'],'registration')
        self.assertFalse(p['birth_places'][0]['ok'])

    def test_note_is_specific_to_date_and_claim(self):
        one=self.claim('1900-09-06')
        two=self.claim('1900-09-06')
        self.context(dates={'1900-09-06':{'claim':two,'note':'Второе независимое чтение'}})
        options=self.person_data()['b']['options']
        self.assertNotIn('note',next(o for o in options if o['claim']==one))
        self.assertEqual(next(o for o in options if o['claim']==two)['note'],'Второе независимое чтение')

    def test_rejected_context_is_not_resurrected(self):
        cid=self.claim('1900-09-08')
        self.context(dates={'1900-09-08':{'claim':cid,'note':'Отвергнутая версия'}},
                     ages=[{'year':1930,'claim':cid,'text':'Не использовать'}])
        Case(self.case).update(cid,{'status':'rejected'},'Test Author')
        p=self.person_data()
        self.assertNotIn('options',p['b'])
        self.assertEqual(p['ages'],[])

    def test_invalid_context_fails_audit_and_build(self):
        cid=self.claim('1900-09-06')
        foreign=self.claim('1870',people=[self.q])
        invalid=[[],{self.p:[]},{self.p:{'other':{}}},
                 {self.p:{'dates':{'1900':{'claim':cid}}}},
                 {self.p:{'dates':{'1900-09-06':{'claim':foreign}}}},
                 {self.p:{'place':{'t':'Кленовка','claim':cid,'role':'unknown'}}},
                 {self.p:{'place':{'t':'Кленовка','claim':cid,'role':'birth'}}},
                 {self.p:{'ages':[{'year':True,'claim':cid,'text':'Возраст'}]}},
                 {self.p:{'ages':[{'year':1930,'claim':foreign,'text':'Чужой возраст'}]}}]
        for value in invalid:
            with self.subTest(value=value):
                self.configure(value)
                self.assertTrue(audit.run(Case(self.case))['errors'])
                with self.assertRaises(KinError):
                    self.data()

    def test_public_and_private_denials_remove_hidden_claim_context(self):
        one=self.claim('1900-09-06')
        hidden=self.claim('1900-09-08',people=[self.p,self.q])
        child=self.add('mentions',artifact_id=self.source,person_id=self.p,name_as_written='Вымышленный ребёнок',
                       role='child',link_status='confirmed')
        Case(self.case).update(hidden,{'mention_ids':child},'Test Author')
        self.context(dates={'1900-09-08':{'claim':hidden,'note':'Приватное пояснение'}},
                     ages=[{'year':1930,'claim':hidden,'text':'Приватный возраст'}])
        for publication in ('living','deny'):
            changes={'living_status':'living'} if publication=='living' else {'publication':'deny'}
            Case(self.case).update(self.q,changes,'Test Author')
            profiles=('public',) if publication=='living' else ('public','private')
            for profile in profiles:
                p=self.person_data(profile)
                self.assertEqual([v['claim'] for v in p['b']['options']],[one])
                self.assertEqual(p['ages'],[])
                self.assertNotIn('Приватное',json.dumps(p,ensure_ascii=False))

    def test_context_metadata_changes_publication_fingerprint_and_site_version(self):
        cid=self.claim('1900-09-06')
        before=self.data()[0]['meta']['version']
        digest=site_publish.input_digest(Case(self.case),'private')
        self.context(dates={'1900-09-06':{'claim':cid,'note':'Проверенное пояснение'}})
        self.assertNotEqual(self.data()[0]['meta']['version'],before)
        self.assertNotEqual(site_publish.input_digest(Case(self.case),'private'),digest)

    def test_ru_en_real_panel_modes_and_source_click(self):
        one=self.claim('1900-09-06')
        two=self.claim('1900-09-08')
        Case(self.case).update(two,{'status':'hypothesis'},'Test Author')
        for lang in ('ru','en'):
            result=self.probe("""
              const hyp=snapshot();setMode('conf',false);const conf=snapshot();
              setMode('hyp',false);const back=snapshot();
              const source=document.querySelector('#pbody .tl [data-c="__CID__"]');
              if(!source)throw new Error('No source row');source.click();
              const opened=document.getElementById('pbody').textContent;const result={hyp,conf,back,opened};
            """.replace('__CID__',one),lang)
            self.assertIn(one,result['hyp']['sources'])
            self.assertIn(two,result['hyp']['sources'])
            self.assertIn('08.09.1900',result['hyp']['text'])
            self.assertNotIn(two,result['conf']['sources'])
            self.assertNotIn('08.09.1900',result['conf']['text'])
            self.assertEqual(result['hyp'],result['back'])
            self.assertIn('Сведения из вымышленного документа',result['opened'])

    def test_real_panel_has_role_labels_and_age_without_new_birth_date(self):
        cid=self.claim('1930',kind='residence',place='Кленовка')
        self.context(place={'t':'Кленовка','claim':cid,'role':'parents-residence'},
                     ages=[{'year':1930,'claim':cid,'text':'29 лет; год рождения приблизительный.'}])
        for lang in ('ru','en'):
            r=self.probe(lang=lang)
            self.assertIn('Место родителей' if lang=='ru' else 'Residence of parents',r['text'])
            self.assertIn('Возраст в документе' if lang=='ru' else 'Age in the document',r['text'])
            self.assertNotIn('1901',r['text'])

    def test_missing_estimate_does_not_expose_weak_years_in_confirmed_mode(self):
        Case(self.case).update(self.p,{'birth_estimate':''},'Test Author')
        weak=self.claim('1850-01-02')
        Case(self.case).update(weak,{'status':'hypothesis'},'Test Author')
        for mixed in (False,True):
            if mixed:
                self.claim('1905-04-03')
            result=self.probe("""
              const hyp=snapshot();setMode('conf',false);const conf=snapshot();
              setMode('hyp',false);const back=snapshot();const result={hyp,conf,back};
            """)
            self.assertIn('1850',result['hyp']['text'])
            self.assertNotIn('1850',result['conf']['text'])
            self.assertNotIn('1850',result['conf']['card'])
            self.assertEqual(result['hyp'],result['back'])
            if mixed:
                self.assertIn('1905',result['conf']['text'])
            self.assertIsNone(self.person_data()['b'])

    def test_different_year_options_stay_with_their_heading_and_estimate(self):
        self.claim('1880-01-02')
        self.claim('1901-02-03')
        age=self.claim('1890',kind='residence')
        self.context(ages=[{'year':1890,'claim':age,'text':'Возраст в промежуточном документе'}])
        result=self.probe()
        rows=[r['text'] for r in result['rows']]
        heading=rows.index('Сведения о рождении')
        self.assertIn('Оценка в карточке',rows[heading+1])
        self.assertIn('02.01.1880',rows[heading+2])
        self.assertIn('03.02.1901',rows[heading+3])
        self.assertIn('Возраст в документе',rows[heading+4])

    def test_family_birth_source_without_estimate_is_not_duplicated_as_a_generic_event(self):
        Case(self.case).update(self.p,{'birth_estimate':''},'Test Author')
        Case(self.case).update(self.source,{'kind':'family-oral'},'Test Author')
        cid=self.claim('1900-09-06')
        result=self.probe()
        self.assertEqual(result['sources'].count(cid),1)
        self.assertNotIn('Сведения из вымышленного документа',[r['text'] for r in result['rows']])

    def test_real_source_opens_the_addressed_pdf_page(self):
        path=Path(self.tmp.name)/'synthetic-book.pdf'
        documents.write_pdf(path)
        aid=json.loads(self.kin('source','add',str(path),'--title','Вымышленная книга','--kind','document-image','--json').stdout)['artifact_id']
        cid=self.claim('1900-09-08')
        Case(self.case).update(cid,{'artifact_ids':aid},'Test Author')
        case=Case(self.case)
        with case.lock():
            case.config.setdefault('site',{})['document_links']={cid:[{'artifact':aid,'pdf_page':2}]}
            case.save_config('Test Author','synthetic-page',{})
        result=self.probe("""
          document.querySelector('#pbody .tl [data-c="__CID__"]').click();
          const button=document.querySelector('#pbody [data-doc]');if(!button)throw new Error('No document action');button.click();
          const result={url:document.querySelector('#stage iframe')?.getAttribute('src'),page:G[gi]?.pdf_page};
        """.replace('__CID__',cid))
        self.assertTrue(result['url'].endswith('#page=2'),result)
        self.assertEqual(result['page'],2)
