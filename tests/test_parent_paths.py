"""Пустые места и косвенное родство: вымышленные источники, действительный экспорт и Chrome."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_identity_versions as browser  # noqa: E402
from helpers import Base  # noqa: E402
from kin import audit, relation_roles, site  # noqa: E402
from kin.store import REGISTERS, Case, KinError  # noqa: E402


class PathFixture(Base):
    def setUp(self):
        super().setUp()
        self.source = self.add_source('synthetic-paths', text='[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Вымышленные связи')
        self.ids = {}
        for key, name, sex, year in (
            ('A', 'Ветлугин Иван', 'm', '1900'), ('B', 'Ветлугин Пётр', 'm', '1902'),
            ('C', 'Ветлугина Анна', 'f', '1904'), ('F', 'Ветлугин Фёдор', 'm', '1870'),
            ('U', 'Луговая Мария', 'f', '1872'), ('X', 'Корнев Павел', 'm', '1871'),
            ('Y', 'Корнева Елена', 'f', '1873'), ('G', 'Ветлугин Николай', 'm', '1840')):
            self.ids[key] = self.add('persons', preferred_label=name, sex=sex, birth_estimate=year,
                                     living_status='deceased', status='identity-confirmed')
        self.roles({})

    def add(self, register, **values):
        return Case(self.case).add(register, values, 'Test Author')[REGISTERS[register]['id']]

    def rel(self, a, b, kind='parent-of', status='single-source'):
        return self.add('relationships', person_a_id=self.ids[a], person_b_id=self.ids[b], relationship_type=kind,
                        status=status, supporting_artifact_ids=self.source)

    def claim(self, a, b, kind='kinship', status='single-source'):
        return self.add('claims', subject_person_ids=self.ids[a] + ';' + self.ids[b], claim_type=kind,
                        status=status, artifact_ids=self.source, statement='Родство в вымышленном источнике',
                        rationale='Вымышленное основание', next_action='Уточнить сторону родства')

    def roles(self, values):
        case = Case(self.case)
        with case.lock():
            case.config['root_person'] = self.ids['A']
            case.config.setdefault('site', {})['relation_roles'] = values
            case.save_config('Test Author', 'synthetic-roles', {})

    def role(self, a, b, t, **extra):
        return {'a': self.ids[a], 'b': self.ids[b], 't': t, **extra}

    def data(self, profile='private'):
        out = site.build(Case(self.case), profile)
        return json.loads((out / 'tree.json').read_text(encoding='utf-8')), out

    def probe(self, script, lang='ru', profile='private'):
        data, out = self.data(profile)
        wrapped = """
        (function probe() {
          if (!LAY) {setTimeout(probe,20);return;}
          try {
            const ids=__IDS__;
            const snapshot=()=>({
              people:D.persons.filter(p=>p.pot).sort((a,b)=>a.id.localeCompare(b.id)),
              generated:E.filter(e=>e.syn).sort((a,b)=>a.id.localeCompare(b.id)),
              original:E.filter(e=>!e.syn).sort((a,b)=>a.id.localeCompare(b.id)||a.a.localeCompare(b.a)||a.b.localeCompare(b.b)),
              childLevels:Object.fromEntries(D.persons.filter(p=>!p.pot).flatMap(p=>{
                const es=E.filter(e=>e.t==='parent'&&e.b===p.id&&!e.hide&&edgeShown(e));
                return es.length?[[p.id,parentDropLevel(es)]]:[];})),
              visible:[...VIS].sort(),selected:S.sel,panel:document.getElementById('pbody').textContent,
              namedParents:E.filter(e=>e.t==='parent'&&!P.get(e.a).pot).map(e=>[e.a,e.b,e.lv]).sort()});
            __SCRIPT__
            const pre=document.createElement('pre');pre.id='result';pre.textContent=JSON.stringify(result);document.body.appendChild(pre);
          } catch(e) {const pre=document.createElement('pre');pre.id='result';pre.textContent=JSON.stringify({error:String(e)});document.body.appendChild(pre);}
        })();
        """.replace('__IDS__',json.dumps(self.ids)).replace('__SCRIPT__',script)
        return browser.TestPairViewer.probe(self,out,wrapped,lang), data


class TestParentPaths(PathFixture):
    def test_unknown_parents_have_distinct_slots_and_spouse_is_not_assigned(self):
        for a,b in (('F','A'),('U','A'),('F','B'),('F','C')):
            self.rel(a,b)
        self.rel('F','U','spouse-of')
        result,data=self.probe("""
          S.all=true;relayout(null,false);focusPerson(ids.B);relayout(ids.B,false);
          const result=snapshot();
        """)
        slots=[e for e in result['generated'] if e.get('parentSlot')]
        self.assertEqual({e['b'] for e in slots},{self.ids['B'],self.ids['C']})
        self.assertEqual(len({e['parentSlot'] for e in slots}),2)
        self.assertEqual(len({e['a'] for e in slots}),1)
        block=next(p for p in result['people'] if p['id']==slots[0]['a'])
        self.assertEqual(block['role'],'вторые родители')
        self.assertEqual(block['name'],'')
        self.assertIn('один и тот же родитель или разные родители',result['panel'])
        self.assertEqual({(a,b) for a,b,_ in result['namedParents']},
                         {(e['a'],e['b']) for e in data['edges'] if e['t']=='parent'})
        self.assertTrue(all(e['lv']=='pot' and e['derivedFrom'] and e['why'] for e in slots))

    def test_sibling_does_not_inherit_the_named_parent_and_order_does_not_choose_a_version(self):
        self.rel('F','A')
        self.rel('A','B','sibling-of',status='hypothesis')
        self.rel('B','C','sibling-of',status='hypothesis')
        result,_=self.probe("""
          const runs=[];
          for(const mode of ['hyp','conf','hyp']) {
            setMode(mode);relayout(null,false);const first=snapshot();
            sourceEdges.reverse();rebuildParentPaths();relayout(null,false);const reversed=snapshot();
            runs.push({mode,first,reversed});
          }
          const result={runs};
        """)
        for run in result['runs']:
            self.assertEqual(run['first'],run['reversed'])
            self.assertEqual(run['first']['namedParents'],[[self.ids['F'],self.ids['A'],'doc1']])
            self.assertFalse(any(e.get('derivedFrom') and any(x.startswith('R-0002') or x.startswith('R-0003')
                                 for x in e['derivedFrom']) for e in run['first']['generated']))

    def test_sibling_empty_path_has_provenance_and_survives_mode_switching(self):
        rid=self.rel('A','B','sibling-of')
        for lang in ('ru','en'):
            result,_=self.probe("""
              const runs=[];for(const m of ['hyp','conf','hyp']) {
                setMode(m);S.all=true;relayout(null,false);focusPerson(ids.A);relayout(ids.A,false);runs.push(snapshot());
              }const result={runs};
            """,lang)
            self.assertEqual(result['runs'][0],result['runs'][2])
            for run in result['runs']:
                generated=[e for e in run['generated'] if rid in e['derivedFrom']]
                self.assertEqual(len(generated),2)
                self.assertTrue(all(e['lv']=='pot' for e in generated))
                self.assertEqual(len(run['people']),1)
                self.assertEqual(run['people'][0]['sex'],'U')
                self.assertTrue(run['original'][0]['hide'])
                self.assertTrue(run['original'][0]['parentPath'])
                self.assertIn('unknown' if lang=='en' else 'не установлены',run['panel'])

    def test_parent_drop_uses_weakest_named_basis_not_the_empty_slot(self):
        self.rel('F','A')
        weak=self.rel('U','A',status='hypothesis')
        result,_=self.probe("""
          const runs=[];for(const m of ['hyp','conf','hyp']) {
            setMode(m);S.all=true;relayout(null,false);runs.push(snapshot());
          }const result={runs};
        """)
        self.assertEqual([r['childLevels'][self.ids['A']] for r in result['runs']],['research','doc1','research'])
        self.assertEqual([e['lv'] for e in result['runs'][0]['original'] if e['id']==weak],['research'])
        self.assertTrue(any(e.get('parentSlot') for e in result['runs'][1]['generated']))

    def test_cousin_path_uses_empty_ancestors_when_named_hypotheses_are_hidden(self):
        for a,b in (('F','A'),('U','B'),('G','F'),('G','U')):
            self.rel(a,b,status='hypothesis')
        cid=self.claim('A','B')
        self.roles({cid:[self.role('A','B','cousin')]})
        result,data=self.probe("""
          const runs=[];for(const m of ['hyp','conf','hyp']) {
            setMode(m);S.all=true;relayout(null,false);focusPerson(ids.A);relayout(ids.A,false);runs.push(snapshot());
          }const result={runs};
        """)
        edge=next(e for e in data['edges'] if e['id']==cid)
        self.assertEqual(edge['t'],'cousin')
        self.assertEqual(edge['lv'],'doc1')
        for run in result['runs']:
            relation=next(e for e in run['original'] if e['id']==cid)
            self.assertTrue(relation['hide'] and relation['parentPath'])
        fallback=[e for e in result['runs'][1]['generated'] if cid in e['derivedFrom']]
        self.assertEqual(len(fallback),4)
        self.assertTrue(all(e['lv']=='pot' for e in fallback))

    def test_derived_uncle_is_capped_by_parent_chain_and_does_not_create_a_relationship(self):
        basis=[self.rel('G','F'),self.rel('G','X',status='hypothesis'),self.rel('F','A')]
        cid=self.claim('X','A')
        self.roles({cid:[self.role('X','A','kinship',rel='uncle-of',basis=basis)]})
        before=Case(self.case).path('relationships').read_bytes()
        data,_=self.data()
        edge=next(e for e in data['edges'] if e['id']==cid)
        self.assertEqual(edge['lv'],'research')
        self.assertEqual(set(edge['basis']),set(basis))
        self.assertIn('Вычислено по родительским связям',edge['why'])
        self.assertEqual(Case(self.case).path('relationships').read_bytes(),before)
        self.assertEqual(audit.run(Case(self.case))['errors'],[])

    def test_documented_uncle_has_anonymous_path_and_addressed_source(self):
        cid=self.claim('X','A')
        self.roles({cid:[self.role('X','A','kinship',rel='uncle-of')]})
        result,_=self.probe("""
          S.all=true;relayout(null,false);focusPerson(ids.A);relayout(ids.A,false);
          const first=snapshot(), original=sourceEdges.slice(), orders=[
            es=>es.reverse(),es=>es.sort((a,b)=>a.id.localeCompare(b.id)),
            es=>es.filter((_,i)=>i%2).concat(es.filter((_,i)=>i%2===0)).reverse()];
          const others=orders.map(order=>{sourceEdges=order(original.slice());rebuildParentPaths();relayout(null,false);return snapshot();});
          const result={first,others};
        """)
        first=result['first']
        for other in result['others']:
            self.assertEqual(first,other)
        self.assertEqual(len(first['people']),2)
        generated=[e for e in first['generated'] if cid in e['derivedFrom']]
        self.assertEqual(len(generated),3)
        self.assertTrue(all(e['lv']=='pot' and e['arts']==[self.source] and e['docs'] for e in generated))
        self.assertEqual(first['namedParents'],[])
        self.assertIn('дядя',first['panel'])
        self.assertIn('сторона родства остаются открыты',first['panel'])

    def test_living_basis_is_available_privately_but_does_not_reappear_publicly(self):
        basis=[self.rel('G','F'),self.rel('G','X'),self.rel('F','A')]
        cid=self.claim('X','A')
        self.roles({cid:[self.role('X','A','kinship',rel='uncle-of',basis=basis)]})
        Case(self.case).update(self.ids['G'],{'living_status':'living','birth_estimate':'1950'},'Test Author')
        private,_=self.data()
        self.assertIn(cid,{e['id'] for e in private['edges']})
        public,_=self.data('public')
        self.assertNotIn(self.ids['G'],json.dumps(public))
        self.assertNotIn(cid,{e['id'] for e in public['edges']})

    def test_removed_cycle_basis_does_not_get_an_anonymous_replacement(self):
        basis=[self.rel('G','F'),self.rel('G','X'),self.rel('F','A')]
        self.rel('A','G')
        cid=self.claim('X','A')
        self.roles({cid:[self.role('X','A','kinship',rel='uncle-of',basis=basis)]})
        data,_=self.data()
        self.assertNotIn(cid,{e['id'] for e in data['edges']})
        self.assertIn(cid,{c['id'] for c in data['claims']})

    def test_invalid_roles_and_parent_chains_fail_audit_and_build(self):
        basis=[self.rel('F','A')]
        cid=self.claim('A','B')
        invalid=[[],{cid:None},{cid:[self.role('A','A','sibling')]},
                 {cid:[self.role('A','G','sibling')]},{cid:[self.role('A','B','parent')]},
                 {cid:[self.role('A','B','kinship',rel='cousin-of')]},
                 {cid:[self.role('A','B','sibling',basis=basis)]},
                 {cid:[self.role('A','B','sibling',basis=['R-9999'])]},
                 {cid:[self.role('A','B','sibling',extra='unsupported')]}]
        for value in invalid:
            with self.subTest(value=value):
                self.roles(value)
                self.assertTrue(audit.run(Case(self.case))['errors'])
                with self.assertRaises(KinError):
                    self.data()

    def test_hidden_basis_is_not_reconstructed_in_either_profile(self):
        basis=[self.rel('G','F'),self.rel('G','X'),self.rel('F','A')]
        cid=self.claim('X','A')
        self.roles({cid:[self.role('X','A','kinship',rel='uncle-of',basis=basis)]})
        Case(self.case).update(self.ids['G'],{'publication':'deny'},'Test Author')
        for profile in ('private','public'):
            data,_=self.data(profile)
            self.assertNotIn(self.ids['G'],json.dumps(data))
            self.assertFalse(any(e['id']==cid for e in data['edges']))

    def test_role_without_degree_stays_in_panel_without_invented_path(self):
        cid=self.claim('A','B')
        self.roles({cid:[self.role('A','B','kinship')]})
        result,_=self.probe("focusPerson(ids.A);relayout(ids.A,false);const result=snapshot();")
        edge=next(e for e in result['original'] if e['id']==cid)
        self.assertTrue(edge['hide'])
        self.assertNotIn('parentPath',edge)
        self.assertFalse(any(cid in e['derivedFrom'] for e in result['generated']))
        self.assertIn('Ветлугин Пётр',result['panel'])

    def test_empty_role_list_keeps_context_claim_without_a_line(self):
        cid=self.claim('A','B',status='hypothesis')
        self.roles({cid:[]})
        data,_=self.data()
        self.assertIn(cid,{c['id'] for c in data['claims']})
        self.assertNotIn(cid,{e['id'] for e in data['edges']})
        self.assertEqual(relation_roles.load(Case(self.case)),{cid:[]})

    def test_explicit_sibling_roles_replace_implicit_generation_pair(self):
        self.rel('F','A')
        cid=self.add('claims',subject_person_ids=';'.join(self.ids[k] for k in ('A','F','X')),
                     claim_type='sibling',status='hypothesis',artifact_ids=self.source,
                     statement='Вымышленное сравнение с контекстным участником')
        plain,_=self.data()
        expected={p['id']:p['gen'] for p in plain['persons']}
        self.roles({cid:[]})
        context,_=self.data()
        gens={p['id']:p['gen'] for p in context['persons']}
        self.assertEqual(gens[self.ids['A']],0)
        self.assertEqual(gens[self.ids['F']],-1)
        self.roles({cid:[self.role('F','X','sibling')]})
        explicit,_=self.data()
        gens={p['id']:p['gen'] for p in explicit['persons']}
        self.assertEqual(gens[self.ids['F']],gens[self.ids['X']])
        self.assertEqual(gens[self.ids['A']],0)
        self.assertEqual(expected[self.ids['A']],0)

    def test_active_role_wins_over_rejected_role_in_both_config_orders(self):
        old=self.claim('A','B','sibling','rejected')
        current=self.claim('A','B','sibling','hypothesis')
        pair=self.role('A','B','sibling')
        for values in ({old:[pair],current:[pair]},{current:[pair],old:[pair]}):
            self.roles(values)
            data,_=self.data()
            self.assertEqual([(e['id'],e['lv']) for e in data['edges'] if e['t']=='sibling'],[(current,'research')])

    def test_exact_degree_preserves_documented_sibling_component(self):
        self.rel('A','B','sibling-of')
        cid=self.claim('A','X')
        self.roles({cid:[self.role('A','X','kinship',rel='uncle-of')]})
        case=Case(self.case)
        with case.lock():
            case.config['root_person']=self.ids['X']
            case.save_config('Test Author','synthetic-root',{})
        data,_=self.data()
        gens={p['id']:p['gen'] for p in data['persons']}
        self.assertEqual(gens[self.ids['X']],0)
        self.assertEqual(gens[self.ids['A']],-1)
        self.assertEqual(gens[self.ids['A']],gens[self.ids['B']])

    def test_incompatible_degree_does_not_rewrite_the_known_family(self):
        self.rel('G','F')
        self.rel('F','A')
        cid=self.claim('A','G')
        self.roles({cid:[self.role('A','G','kinship',rel='uncle-of')]})
        result,data=self.probe("focusPerson(ids.A);relayout(ids.A,false);const result=snapshot();")
        gens={p['id']:p['gen'] for p in data['persons']}
        self.assertEqual((gens[self.ids['A']],gens[self.ids['F']],gens[self.ids['G']]),(0,-1,-2))
        relation=next(e for e in result['original'] if e['id']==cid)
        self.assertNotIn('parentPath',relation)
        self.assertFalse(any(cid in e['derivedFrom'] for e in result['generated']))
        self.assertIn('Для показа цепочки нужно установить сторону родства',result['panel'])
