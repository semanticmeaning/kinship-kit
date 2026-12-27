"""Ближайшая семья при выборе человека: настоящие карточки и фильтры на вымышленных делах."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_identity_versions as browser  # noqa: E402
from helpers import Base  # noqa: E402
from kin import site  # noqa: E402
from kin.store import REGISTERS, Case  # noqa: E402


class FamilyFixture(Base):
    def setUp(self):
        super().setUp()
        self.source = self.add_source('synthetic-family', text='[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Вымышленная семья для теста')
        self.ids = {}
        for key, name, sex, year in (
            ('root', 'Ветлугин Николай', 'm', '1950'), ('father', 'Ветлугин Пётр', 'm', '1895'),
            ('target', 'Ветлугин Иван', 'm', '1900'), ('grandpa', 'Ветлугин Фёдор', 'm', '1870'),
            ('grandma', 'Луговая Анна', 'f', '1872'), ('spouse', 'Корнева Мария', 'f', '1902'),
            ('child', 'Ветлугин Сергей', 'm', '1925'), ('half', 'Ветлугин Дмитрий', 'm', '1905'),
            ('nephew', 'Ветлугин Андрей', 'm', '1930'), ('inlaw', 'Луговая Елена', 'f', '1927')):
            self.ids[key] = self.add('persons', preferred_label=name, sex=sex, birth_estimate=year,
                                     living_status='deceased', status='identity-confirmed')
        for a, b in (('father', 'root'), ('grandpa', 'father'), ('grandma', 'father'),
                     ('grandpa', 'target'), ('grandma', 'target'), ('target', 'child'), ('spouse', 'child'),
                     ('grandpa', 'half'), ('half', 'nephew')):
            self.rel(a, 'parent-of', b)
        self.rel('target', 'spouse-of', 'spouse')
        self.rel('child', 'spouse-of', 'inlaw')
        case = Case(self.case)
        with case.lock():
            case.config['root_person'] = self.ids['root']
            case.save_config('Test Author', 'synthetic-root', {})

    def add(self, register, **values):
        row = Case(self.case).add(register, values, 'Test Author')
        return row[REGISTERS[register]['id']]

    def rel(self, a, kind, b, status='single-source'):
        return self.add('relationships', person_a_id=self.ids.get(a, a), person_b_id=self.ids.get(b, b),
                        relationship_type=kind, status=status, supporting_artifact_ids=self.source)

    def data(self, profile='private'):
        out = site.build(Case(self.case), profile)
        return json.loads((out / 'tree.json').read_text(encoding='utf-8')), out

    def probe(self, script, lang='ru', profile='private', fragment=None):
        _, out = self.data(profile)
        wrapped = """
        (function probe() {
          if (!LAY) { setTimeout(probe, 20); return; }
          try {
            const ids=__IDS__;
            const state = () => ({vis:[...VIS].filter(id=>!P.get(id).pot), family:[...S.familyShown],
              priority:[...S.familySiblings], forced:[...S.forced], expanded:[...S.expanded],
              selected:S.sel, positions:Object.fromEntries([...LAY.pos].map(([id,p])=>[id,{x:p.x,y:p.y}])),
              lit:[...cardEls].filter(([id,el])=>el.classList.contains('nfk')).map(([id])=>id),
              extra:cardEls.get(S.sel)?.querySelector('.ex')?.textContent || ''});
            const tap = id => {
              focusPerson(id,false);
              const el=cardEls.get(id), r=el.getBoundingClientRect(), vp=document.getElementById('vp');
              const capture=vp.setPointerCapture; vp.setPointerCapture=()=>{};
              try { for (const type of ['pointerdown','pointerup']) el.dispatchEvent(new PointerEvent(type,
                {bubbles:true,clientX:r.left+r.width/2,clientY:r.top+r.height/2,pointerId:42,pointerType:'mouse'})); }
              finally {vp.setPointerCapture=capture;}
            };
            __SCRIPT__
            const pre=document.createElement('pre');pre.id='result';pre.textContent=JSON.stringify(result);document.body.appendChild(pre);
          } catch(e) {const pre=document.createElement('pre');pre.id='result';pre.textContent=JSON.stringify({error:String(e)});document.body.appendChild(pre);}
        })();
        """.replace('__IDS__', json.dumps(self.ids)).replace('__SCRIPT__', script)
        if fragment:
            wrapped = "history.replaceState(null,'','#'+" + json.dumps(fragment) + ");\n" + wrapped
        return browser.TestPairViewer.probe(self, out, wrapped, lang)


class TestSelectionFamily(FamilyFixture):
    def test_real_card_click_reveals_family_highlights_it_and_does_not_expand_further(self):
        script = """
          relayout(null,false); const initial=state();
          tap(ids.father); relayout(ids.father,false); const parent=state();
          if (!cardEls.has(ids.target)) throw new Error('Sibling did not appear after selecting the parent');
          tap(ids.target); relayout(ids.target,false); highlight(); const selected=state();
          deselect(); relayout(null,false); const cleared=state();
          const result={initial,parent,selected,cleared};
        """
        for lang in ('ru', 'en'):
            with self.subTest(lang=lang):
                result = self.probe(script, lang)
                family = {self.ids[k] for k in ('target','grandpa','grandma','father','half','spouse','child')}
                self.assertNotIn(self.ids['target'], result['initial']['vis'])
                self.assertIn(self.ids['target'], result['parent']['vis'])
                self.assertLessEqual(family, set(result['selected']['vis']))
                self.assertLessEqual(family, set(result['selected']['lit']))
                self.assertFalse({self.ids['nephew'],self.ids['inlaw']} & set(result['selected']['vis']))
                self.assertEqual(result['selected']['extra'], '')
                self.assertEqual(result['selected']['forced'], [])
                self.assertEqual(result['selected']['expanded'], [])
                self.assertEqual(set(result['initial']['vis']), set(result['cleared']['vis']))

    def test_side_panel_navigation_switching_and_manual_expansion(self):
        result = self.probe("""
          focusPerson(ids.target); relayout(ids.target,false); const target=state();
          const link=document.querySelector('#pbody [data-go="'+ids.child+'"]');
          if (!link) throw new Error('No actual child link'); link.click(); relayout(ids.child,false); const child=state();
          deselect(); S.expanded.add(ids.grandpa); relayout(null,false);
          select(ids.target); relayout(ids.target,false); deselect(); relayout(null,false); const manual=state();
          const result={target,child,manual};
        """)
        self.assertIn(self.ids['spouse'], result['target']['vis'])
        self.assertIn(self.ids['child'], result['target']['vis'])
        self.assertEqual(result['child']['selected'], self.ids['child'])
        self.assertIn(self.ids['inlaw'], result['child']['vis'])
        self.assertNotIn(self.ids['half'], result['child']['family'])
        self.assertIn(self.ids['grandpa'], result['manual']['expanded'])
        self.assertIn(self.ids['half'], result['manual']['vis'])

    def test_initial_deep_link_reveals_immediate_family(self):
        result = self.probe('const result=state();', fragment=self.ids['target'])
        self.assertEqual(result['selected'],self.ids['target'])
        self.assertLessEqual({self.ids[k] for k in ('grandpa','grandma','father','half','spouse','child')},set(result['vis']))
        self.assertNotIn(self.ids['nephew'],result['vis'])

    def test_configured_version_slot_is_not_resurrected_by_selection(self):
        alternative = self.add('persons', preferred_label='Корнев Фёдор', sex='m', birth_estimate='1870',
                               living_status='deceased', status='candidate')
        case=Case(self.case)
        with case.lock():
            case.config['site']={'versions':{'version_groups':[{'slot':[self.ids['grandpa']], 'versions':[[alternative]]}]}}
            case.save_config('Test Author','synthetic-version',{})
        result=self.probe("""
          focusPerson(ids.target); relayout(ids.target,false); const hypotheses=state();
          setMode('conf'); relayout(ids.target,false); const confirmed=state(); const result={hypotheses,confirmed};
        """)
        self.assertNotIn(self.ids['grandpa'],result['hypotheses']['vis'])
        self.assertNotIn(self.ids['grandpa'],result['hypotheses']['family'])
        self.assertIn(alternative,result['hypotheses']['vis'])
        self.assertIn(self.ids['grandpa'],result['confirmed']['vis'])
        self.assertNotIn(alternative,result['confirmed']['vis'])

    def test_modes_do_not_promote_weak_or_rejected_relatives(self):
        self.ids['weak'] = self.add('persons', preferred_label='Корнева Надежда', sex='f', birth_estimate='1903',
                                    living_status='deceased', status='identity-confirmed')
        self.ids['candidate'] = self.add('persons', preferred_label='Ветлугин Возможный', sex='m', birth_estimate='1901',
                                         living_status='deceased', status='candidate')
        self.ids['rejected'] = self.add('persons', preferred_label='Луговой Отвергнутый', sex='m', birth_estimate='1870',
                                        living_status='deceased', status='identity-confirmed')
        self.rel('target','spouse-of','weak','hypothesis')
        self.rel('grandpa','parent-of','candidate','hypothesis')
        self.rel('rejected','parent-of','target','rejected')
        before, _ = self.data()
        result = self.probe("""
          const levels=JSON.stringify(E.filter(e=>!e.syn).map(e=>[e.id,e.lv,e.st])); focusPerson(ids.target); const modes={};
          for (const mode of ['conf','hyp','rej']) {setMode(mode); relayout(ids.target,false); modes[mode]=state();}
          setMode('conf'); select(ids.candidate); relayout(null,false); const candidate=state();
          const result={modes,candidate,unchanged:levels===JSON.stringify(E.filter(e=>!e.syn).map(e=>[e.id,e.lv,e.st]))};
        """)
        self.assertTrue(result['unchanged'])
        self.assertFalse({self.ids['weak'],self.ids['candidate']} & set(result['modes']['conf']['vis']))
        self.assertIn(self.ids['weak'], result['modes']['hyp']['vis'])
        for mode in ('conf','hyp','rej'):
            self.assertNotIn(self.ids['rejected'], result['modes'][mode]['family'])
        self.assertNotIn(self.ids['candidate'], result['candidate']['vis'])
        self.assertEqual(before, self.data()[0])

    def test_selected_rejected_card_remains_highlighted_without_auto_family(self):
        self.ids['off']=self.add('persons',preferred_label='Корнев Отвергнутый',sex='m',birth_estimate='1901',
                                 living_status='deceased',status='unlikely')
        self.rel('target','other','off','hypothesis')
        result=self.probe("""
          setMode('rej'); focusPerson(ids.off); relayout(ids.off,false); highlight(); const result=state();
        """)
        self.assertIn(self.ids['off'],result['vis'])
        self.assertIn(self.ids['off'],result['lit'])
        self.assertEqual(result['family'],[])

    def test_manual_expansion_of_an_auto_shown_relative_survives_selection_reset(self):
        result=self.probe("""
          tap(ids.father); relayout(ids.father,false); tap(ids.target); relayout(ids.target,false);
          const button=cardEls.get(ids.child)?.querySelector('[data-ex]');
          if (!button) throw new Error('No actual expansion button on auto-shown child');
          button.click(); relayout(ids.target,false); const expanded=state();
          deselect(); relayout(null,false); const cleared=state(); tap(ids.root); relayout(ids.root,false);
          const result={expanded,cleared,switched:state()};
        """)
        for state in result.values():
            self.assertIn(self.ids['child'],state['expanded'])
            self.assertIn(self.ids['child'],state['vis'])
            self.assertIn(self.ids['inlaw'],state['vis'])

    def test_sibling_placeholder_group_is_not_transitive_evidence(self):
        for key, name in (('a','Корнев Алексей'),('b','Луговой Борис'),('c','Корнев Виктор')):
            self.ids[key] = self.add('persons', preferred_label=name, sex='m', living_status='deceased', status='identity-confirmed')
        self.rel('a','sibling-of','b')
        self.rel('b','sibling-of','c')
        result = self.probe("""
          focusPerson(ids.a); relayout(ids.a,false); const family=state();
          const pot=D.persons.find(p=>p.pot && VIS.has(p.id)); select(pot.id); relayout(pot.id,false); highlight();
          const result={...family,pot:state()};
        """)
        self.assertIn(self.ids['b'], result['vis'])
        self.assertNotIn(self.ids['c'], result['family'])
        self.assertNotIn(self.ids['c'], result['vis'])
        self.assertEqual(set(result['priority']), {self.ids['b']})
        self.assertIn(result['pot']['selected'],result['pot']['lit'])

    def test_documented_siblings_stay_near_before_candidate_cloud(self):
        candidates=[]
        for i in range(10):
            pid=self.add('persons', preferred_label=f'Корнев Кандидат{i}', sex='m', living_status='deceased',
                         status='candidate', birth_estimate='1900')
            self.rel('target','other',pid,'hypothesis');candidates.append(pid)
        result = self.probe("""
          focusPerson(ids.target); relayout(ids.target,false); const result=state();
        """)
        pos=result['positions']; target=pos[self.ids['target']]
        siblings=[self.ids['father'],self.ids['half']]
        self.assertEqual(set(result['priority']), set(siblings))
        # По обе стороны пары сперва стоят именные братья, за ними исследовательские кандидаты.
        for sibling in siblings:
            sx=pos[sibling]['x']; side=1 if sx>target['x'] else -1
            same_side=[c for c in candidates if (pos[c]['x']-target['x'])*side>0]
            for candidate in same_side:
                self.assertLess(abs(sx-target['x']),abs(pos[candidate]['x']-target['x']))
        boxes=[(pid,p) for pid,p in pos.items() if pid.startswith('P-')]
        for i,(aid,a) in enumerate(boxes):
            for bid,b in boxes[i+1:]:
                self.assertFalse(abs(a['x']-b['x'])<176 and abs(a['y']-b['y'])<64,(aid,bid))

    def test_selected_dense_family_has_no_overlapping_tracks(self):
        if not site.find_chrome():
            self.skipTest('нужен Chrome или Chromium')
        for i in range(7):
            pid=self.add('persons',preferred_label=f'Корнев Кандидат{i}',sex='m',living_status='deceased',
                         status='candidate',birth_estimate='1900')
            self.rel('target','other',pid,'hypothesis')
        _,out=self.data()
        for mode in ('hyp','conf'):
            with self.subTest(mode=mode):
                result=site.layout_probe(out,'check=1&all=1&mode='+mode+'#'+self.ids['target'])
                self.assertIsNotNone(result)
                self.assertEqual({k:result[k] for k in ('under','near','overlap')},
                                 {'under':0,'near':0,'overlap':0},result)
        # A background tab may deliver an old first RAF timestamp and then pause frames.
        # The requested initial mode must already be fully drawn without waiting for that RAF.
        page=self.case/'delayed-frame.html'
        stalled="let oneFrame=false;window.requestAnimationFrame=cb=>{if(!oneFrame){oneFrame=true;setTimeout(()=>cb(-100),10);}return 0;};\n"
        page.write_text(site.WEB.joinpath('index.html').read_text(encoding='utf-8').replace(
            "fetch('tree.json'",stalled+"fetch('tree.json'",1),encoding='utf-8')
        result=site.layout_probe(out,'check=1&all=1&mode=conf#'+self.ids['target'],page)
        self.assertIsNotNone(result)
        self.assertEqual({k:result[k] for k in ('under','near','overlap')},
                         {'under':0,'near':0,'overlap':0},result)

    def test_public_and_private_denials_never_reappear_through_selection(self):
        Case(self.case).update(self.ids['spouse'], {'publication':'deny'}, 'Test Author')
        Case(self.case).update(self.ids['child'], {'living_status':'living'}, 'Test Author')
        for profile in ('private','public'):
            with self.subTest(profile=profile):
                result=self.probe("""
                  focusPerson(ids.target); relayout(ids.target,false); focusPerson(ids.spouse); select(ids.spouse);
                  const absent=selectionFamily(ids.spouse); const result={...state(),absent:[...absent.members]};
                """, profile=profile)
                self.assertNotIn(self.ids['spouse'],result['vis'])
                self.assertNotIn(self.ids['spouse'],result['family'])
                self.assertEqual(result['absent'],[])
                if profile=='public':
                    self.assertNotIn(self.ids['child'],result['vis'])
                else:
                    self.assertIn(self.ids['child'],result['vis'])
