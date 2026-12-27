"""Персональные поиски из T/H/S/Q: состояние, история, отсутствие наследования и приватность."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_identity_versions as browser  # noqa: E402
from helpers import Base  # noqa: E402
from kin import publish, site, site_publish, workflow  # noqa: E402
from kin.store import REGISTERS, Case, KinError  # noqa: E402


class SearchFixture(Base):
    def setUp(self):
        super().setUp()
        self.source = self.add_source('synthetic-search', text='[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Запись для теста')
        self.p = self.person('Ветлугин Николай', 'deceased', 'identity-confirmed', '--birth', '1880')
        self.q = self.person('Корнев Пётр', 'deceased', 'identity-confirmed', '--birth', '1882')
        self.claim = self.add('claims', claim_type='birth', subject_person_ids=self.p, statement='Проверить рождение',
                              artifact_ids=self.source, status='hypothesis')
        self.hyp = self.add('hypotheses', statement='Проверить дату рождения', person_ids=self.p,
                            claim_ids=self.claim, status='testing')
        self.task = self.add('tasks', hypothesis_id=self.hyp, goal='Найти запись о рождении', status='ready',
                             cost='free', external_service='no', next_step='Проверить продолжение книги')
        case = Case(self.case)
        case.update(self.p, {'line': 'demo'})
        case.update(self.q, {'line': 'demo'})
        with case.lock():
            case.config['lines'] = [{'id': 'demo', 'title': 'Вымышленная линия', 'focus': [self.p, self.q],
                                     'state': 'Ищем общую ветвь', 'where': 'Вымышленный архив', 'color': '#123456'}]
            case.save_config('Test Author', 'test-lines', {})

    def add(self, register, **values):
        row = Case(self.case).add(register, values, 'Test Author')
        return row[REGISTERS[register]['id']]

    def change(self, rid, **values):
        return Case(self.case).update(rid, values, 'Test Author')

    def hide(self, pid):
        self.change(pid, publication='deny')
        case = Case(self.case)
        with case.lock():
            for line in case.config['lines']:
                line['focus'] = [p for p in line['focus'] if p != pid]
            case.save_config('Test Author', 'test-hidden-focus', {})

    def check(self, **values):
        return self.add('searches', date='2026-12-27', source='Вымышленная книга', result='not-found',
                        target_person_ids=self.p, **values)

    def request(self, **values):
        return self.add('requests', task_id=self.task, recipient='Вымышленный архив', subject='Запись о рождении', **values)

    def data(self, profile='private'):
        out = site.build(Case(self.case), profile)
        return json.loads((out / 'tree.json').read_text(encoding='utf-8')), out

    def person_data(self, profile='private', pid=None):
        data, _ = self.data(profile)
        return next(p for p in data['persons'] if p['id'] == (pid or self.p))

    def accept(self):
        self.change(self.claim, status='single-source')
        case = Case(self.case)
        review = workflow.request_review(case, self.hyp, 'Evidence Reviewer', 'Test Author', 'hypothesis:accepted')
        workflow.submit_review(case, review['review_id'], 'passed', 'Синтетическая запись проверена', [self.source], 'Evidence Reviewer')
        workflow.hypothesis_status(case, self.hyp, 'accepted', 'Версия проверена по записи', 'Test Author')


class TestPersonSearch(SearchFixture):
    def test_only_the_task_targets_receive_status_not_other_people_on_the_line(self):
        p = self.person_data()
        self.assertEqual(p['search']['active'][0]['id'], self.task)
        self.assertEqual(p['search']['active'][0]['state'], 'ready')
        self.assertNotIn('search', self.person_data(pid=self.q))
        self.add('tasks', goal='Задача без установленного участника', status='ready')
        self.assertEqual(len(self.person_data()['search']['active']), 1)

    def test_independent_tasks_and_requests_keep_their_own_states_and_next_steps(self):
        second = self.add('tasks', hypothesis_id=self.hyp, goal='Уточнить состав двора', status='blocked', next_step='Дождаться ответа')
        self.request(status='sent', sent_date='2026-12-26', due_date='2027-01-25')
        self.add('requests', task_id=second, recipient='Другой вымышленный архив', subject='Состав двора', status='ready')
        tasks = {t['id']: t for t in self.person_data()['search']['active']}
        self.assertEqual(tasks[self.task]['state'], 'waiting')
        self.assertEqual(tasks[second]['state'], 'blocked')
        self.assertEqual(tasks[self.task]['next_step'], 'Проверить продолжение книги')
        self.assertEqual(tasks[second]['next_step'], 'Дождаться ответа')
        self.change(self.task, status='in-progress')
        self.assertEqual(self.person_data()['search']['active'][0]['state'], 'working')

    def test_request_progress_and_workflow_gate_are_derived_without_mutating_records(self):
        rid = self.request(status='draft')
        for request_status, state in (('draft', 'request-draft'), ('ready', 'request-ready'), ('sent', 'waiting'), ('answered', 'materials')):
            self.change(rid, status=request_status)
            self.assertEqual(self.person_data()['search']['active'][0]['state'], state)
        self.change(self.task, cost='paid')
        before = {name: Case(self.case).path(name).read_bytes() for name in ('tasks', 'hypotheses', 'searches', 'requests')}
        self.assertEqual(self.person_data()['search']['active'][0]['state'], 'blocked')
        self.assertEqual(before, {name: Case(self.case).path(name).read_bytes() for name in before})

    def test_reviewed_accepted_hypothesis_removes_stale_badge_but_preserves_history(self):
        self.accept()
        result = self.person_data()['search']
        self.assertEqual(result['active'], [])
        self.assertEqual(result['history'][0]['id'], self.task)
        self.assertTrue(result['history'][0]['resolved'])
        self.assertEqual(Case(self.case).index('tasks')[self.task]['status'], 'ready')
        self.change(self.claim, claim_type='other')
        self.assertEqual(len(self.person_data()['search']['active']), 1)

    def test_contextual_facts_do_not_hide_open_search_or_waiting_request(self):
        self.change(self.claim, status='single-source')
        self.change(self.task, goal='Найти второй независимый источник')
        self.request(status='sent')
        for status in ('open', 'testing', 'supported', 'accepted'):
            self.change(self.hyp, status=status)  # accepted без действующего ревью также не скрывает задачу
            search = self.person_data()['search']
            self.assertEqual(search['active'][0]['state'], 'waiting')
            self.assertFalse(search['active'][0]['resolved'])
            self.assertEqual(search['history'], [])
        self.change(self.hyp, status='testing')
        self.accept()
        self.assertEqual(self.person_data()['search']['active'], [])
        self.change(self.claim, statement='Содержательная правка после ревью')
        self.assertEqual(self.person_data()['search']['active'][0]['state'], 'waiting')

    def test_limited_negative_search_and_closed_attempt_do_not_reject_the_hypothesis(self):
        self.check(task_id=self.task, period='1880/1881', source_limits='Часть листов утрачена',
                   allowed_conclusions='В проверенной части записи нет', disallowed_conclusions='Нельзя исключать рождение здесь',
                   repeat_when='Найден дубликат книги', next_step='Проверить дубликат')
        self.change(self.task, next_step='')
        search = self.person_data()['search']['active'][0]
        self.assertEqual(search['next_step'], 'Проверить дубликат')
        self.assertEqual(search['checks'][0]['result'], 'not-found')
        self.change(self.task, status='closed-without-finding', close_reason='Проверен только сохранившийся участок')
        search = self.person_data()['search']
        self.assertEqual(search['active'], [])
        self.assertEqual(search['history'][0]['checks'][0]['source_limits'], 'Часть листов утрачена')
        self.assertEqual(Case(self.case).index('hypotheses')[self.hyp]['status'], 'testing')

    def test_parked_and_rejected_hypotheses_do_not_become_confirmed_facts(self):
        self.change(self.hyp, status='parked', reopen_conditions='Появилась новая книга')
        task = self.person_data()['search']['active'][0]
        self.assertEqual(task['state'], 'paused')
        self.assertEqual(task['reopen_conditions'], 'Появилась новая книга')
        self.change(self.hyp, status='rejected', contradicting_artifact_ids=self.source)
        task = self.person_data()['search']['active'][0]
        self.assertTrue(task['rejected'])
        self.assertFalse(task['resolved'])
        self.change(self.claim, status='single-source')
        self.assertFalse(self.person_data()['search']['active'][0]['resolved'])

    def test_existing_search_targets_link_a_task_without_hypothesis_and_standalone_checks_have_no_badge(self):
        self.change(self.task, hypothesis_id='')
        self.assertNotIn('search', self.person_data())
        self.check(task_id=self.task)
        self.assertEqual(self.person_data()['search']['active'][0]['id'], self.task)
        self.change(self.task, status='completed')
        self.check(query='Отдельная проверка без T')
        data = self.person_data()['search']
        self.assertEqual(data['active'], [])
        self.assertEqual(len(data['checked']), 1)

    def test_task_request_and_hypothesis_edits_invalidate_private_view_version(self):
        first, _ = self.data()
        for mutate in (lambda: self.change(self.task, next_step='Новый шаг'),
                       lambda: self.request(status='draft'),
                       lambda: self.change(self.hyp, reopen_conditions='Новое условие'),
                       lambda: workflow.request_review(Case(self.case), self.hyp, 'Evidence Reviewer', 'Test Author', 'hypothesis:accepted')):
            mutate()
            second, _ = self.data()
            self.assertNotEqual(first['meta']['version'], second['meta']['version'])
            first = second

    def test_journal_only_review_invalidation_updates_versions_and_closes_stale_publication(self):
        self.accept()
        before, _ = self.data()
        dest = self.case.parent / 'live'
        self.kin('site', 'publish', '--profile', 'private', '--to', str(dest), '--password-protected')
        digest = site_publish.input_digest(Case(self.case), 'private')
        self.kin('site', 'publish', '--profile', 'private', '--to', str(dest), '--password-protected')
        self.assertEqual(digest, site_publish.input_digest(Case(self.case), 'private'))
        csv = {name: Case(self.case).path(name).read_bytes() for name in REGISTERS}
        self.change(self.claim, statement=Case(self.case).index('claims')[self.claim]['statement'])
        self.assertEqual(csv, {name: Case(self.case).path(name).read_bytes() for name in REGISTERS})
        after, _ = self.data()
        self.assertNotEqual(before['meta']['version'], after['meta']['version'])
        self.assertNotEqual(digest, site_publish.input_digest(Case(self.case), 'private'))
        self.assertEqual(self.person_data()['search']['active'][0]['id'], self.task)
        result = self.kin('site', 'publish', '--profile', 'private', '--to', str(dest), '--password-protected', ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(dest.exists())

    def test_corrupt_review_journal_cannot_leave_forbidden_person_in_live(self):
        for damaged in (b'\xff', b'null\n'):
            with self.subTest(damaged=damaged):
                fixture = SearchFixture()
                fixture.setUp()
                try:
                    fixture.accept()
                    dest = fixture.case.parent / 'live'
                    args = ('site', 'publish', '--profile', 'private', '--to', str(dest), '--password-protected')
                    fixture.kin(*args)
                    self.assertIn(fixture.p, (dest / 'tree.json').read_text(encoding='utf-8'))
                    fixture.hide(fixture.p)
                    with (fixture.case / 'journal.jsonl').open('ab') as stream:
                        stream.write(damaged)
                    result = fixture.kin(*args, ok=False)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(dest.exists(), 'Непроверяемые входы должны закрыть прежнюю публикацию')
                finally:
                    fixture.tearDown()

    def test_public_omits_all_workflow_metadata_and_hidden_people_remove_whole_task(self):
        self.change(self.task, goal='СЛУЖЕБНАЯ ЦЕЛЬ', constraints='СЛУЖЕБНОЕ ОГРАНИЧЕНИЕ')
        self.request(status='sent', notes='СЛУЖЕБНАЯ ЗАМЕТКА')
        public, _ = self.data('public')
        self.assertNotIn('СЛУЖЕБН', json.dumps(public, ensure_ascii=False))
        self.assertFalse(any('search' in p for p in public['persons']))
        self.change(self.hyp, person_ids=self.p + ';' + self.q)
        self.hide(self.q)
        self.assertNotIn('search', self.person_data())
        self.assertNotIn('СЛУЖЕБН', json.dumps(publish.build(Case(self.case), 'private')[0], ensure_ascii=False))

    def test_hidden_claim_subject_and_task_checks_cannot_reappear_as_standalone_history(self):
        sid = self.check(task_id=self.task)
        self.change(self.claim, subject_person_ids=self.p + ';' + self.q)
        self.hide(self.q)
        self.assertNotIn('search', self.person_data())
        self.assertNotIn(sid, json.dumps(self.data()[0]))

    def test_hidden_search_target_hides_the_task_and_does_not_create_orphan_history(self):
        sid = self.check(task_id=self.task)
        self.change(sid, target_person_ids=self.p + ';' + self.q)
        self.hide(self.q)
        self.assertNotIn('search', self.person_data())
        self.change(sid, task_id='')
        self.change(self.task, search_ids=sid)
        self.assertNotIn('search', self.person_data())

    def test_hypothesis_claim_subjects_and_merged_ids_resolve_to_the_visible_person(self):
        self.change(self.hyp, person_ids='')
        self.assertEqual(self.person_data()['search']['active'][0]['id'], self.task)
        self.change(self.q, status='duplicate', merged_into=self.p, merge_rationale='Дубликат тестовой записи')
        self.change(self.hyp, person_ids=self.q)
        self.assertEqual(self.person_data()['search']['active'][0]['id'], self.task)

    def test_notes_file_paths_assignees_and_reference_numbers_are_not_exported(self):
        self.change(self.task, assignee='СЕКРЕТНЫЙ ИСПОЛНИТЕЛЬ', brief='tasks/secret.md')
        self.request(status='sent', notes='СЕКРЕТНАЯ ЗАМЕТКА', text_file='requests/secret.md', reference_number='СЕКРЕТНЫЙ НОМЕР')
        data, _ = self.data()
        text = json.dumps(data, ensure_ascii=False)
        for secret in ('СЕКРЕТН', 'tasks/secret.md', 'requests/secret.md'):
            self.assertNotIn(secret, text)

    def test_new_text_is_escaped_and_normalized_before_leak_check(self):
        self.change(self.task, goal='<img id="injected" src=x onerror="window.injected=1">', next_step='Два\t слова')
        self.assertEqual(self.person_data()['search']['active'][0]['next_step'], 'Два слова')
        self.change(self.task, next_step='+7\t000\t000\t00\t00')  # check_repo: allow — синтетический номер
        with self.assertRaises(KinError):
            self.data()
        self.assertFalse((self.case / 'site' / 'private').exists())
        self.assertNotIn('search', self.person_data('public'))


class TestPersonSearchViewer(SearchFixture):
    def test_real_cards_tabs_and_history_in_both_languages_and_profiles(self):
        self.request(status='sent', sent_date='2026-12-26', due_date='2027-01-25')
        self.change(self.task, goal='Поиск рождения <img id="injected" src=x onerror="window.injected=1">')
        self.add('tasks', hypothesis_id=self.hyp, goal='Независимый поиск', status='ready', next_step='Проверить другой источник')
        old = self.add('tasks', hypothesis_id=self.hyp, goal='Прежняя попытка', status='closed-without-finding',
                       close_reason='Проверена только часть книги', next_step='Проверить адресный дубликат')
        self.check(task_id=old, period='1880/1881', source_limits='Часть листов утрачена',
                   disallowed_conclusions='Нельзя исключать другие годы')
        self.check(query='Самостоятельная проверка', next_step='Проверить продолжение самостоятельного поиска')
        self.add('tasks', hypothesis_id=self.hyp, goal='Получить материал', status='completed',
                 evidence_artifact_ids=self.source, close_reason='Документ получен', next_step='Разобрать полученный документ')
        for profile in ('private', 'public'):
            _, out = self.data(profile)
            script = """
            (function probe() {
              if (!LAY) { setTimeout(probe, 20); return; }
              try {
                QS.set('lonely', '1'); S.forced.add(__PERSON__); S.forced.add(__OTHER__); relayout(null, false);
                S.sel=__PERSON__; S.tab='person'; S.ptab='family'; renderPanel();
                document.getElementById('t-res').click();
                const panel = document.getElementById('pr'), current = document.getElementById('person-search');
                const person = cardEls.get(__PERSON__), other = cardEls.get(__OTHER__);
                const pre=document.createElement('pre'); pre.id='result';
                pre.textContent=JSON.stringify({current: current?.textContent || '', panel: panel.textContent,
                  personFlag: person?.querySelector('.flag')?.textContent || '', otherFlag: other?.querySelector('.flag')?.textContent || '',
                  cards: !!person && !!other, searchList: searchHTML(),
                  injected: !!window.injected || !!document.getElementById('injected')}); document.body.appendChild(pre);
              } catch(e) {const pre=document.createElement('pre');pre.id='result';pre.textContent=JSON.stringify({error:String(e)});document.body.appendChild(pre);}
            })();
            """.replace('__PERSON__', json.dumps(self.p)).replace('__OTHER__', json.dumps(self.q))
            for lang in ('ru', 'en'):
                with self.subTest(profile=profile, lang=lang):
                    result = browser.TestPairViewer.probe(self, out, script, lang)
                    self.assertTrue(result['cards'])
                    self.assertFalse(result['injected'])
                    self.assertEqual(result['otherFlag'], '')
                    if profile == 'private':
                        self.assertEqual(result['personFlag'], 'Tasks: 2' if lang == 'en' else 'Задач: 2')
                        self.assertIn('Awaiting reply' if lang == 'en' else 'Ждём ответ', result['current'])
                        for text in ('Проверить продолжение книги', 'Проверить другой источник', 'Часть листов утрачена',
                                     'Нельзя исключать другие годы', 'Проверить адресный дубликат',
                                     'Проверить продолжение самостоятельного поиска', 'Разобрать полученный документ'):
                            self.assertIn(text, result['panel'])
                        self.assertIn('Not found within the checked scope' if lang == 'en' else 'В проверенном участке не найдено', result['panel'])
                        self.assertNotIn('data-go="' + self.q + '"', result['searchList'])
                    else:
                        self.assertEqual(result['personFlag'], '')
                        self.assertEqual(result['current'], '')
                        self.assertNotIn('Проверить продолжение книги', result['panel'])

    def test_fact_removes_badge_and_keeps_history_in_the_real_panel(self):
        self.accept()
        _, out = self.data()
        script = """
        (function probe() {
          if (!LAY) { setTimeout(probe, 20); return; }
          QS.set('lonely','1'); S.forced.add(__PERSON__); relayout(null,false); S.sel=__PERSON__; S.tab='person'; S.ptab='research'; renderPanel();
          const pre=document.createElement('pre');pre.id='result';pre.textContent=JSON.stringify({
            flag: cardEls.get(__PERSON__).querySelector('.flag')?.textContent || '',
            active: !!document.getElementById('person-search'), history: document.getElementById('person-search-history').textContent});
          document.body.appendChild(pre);
        })();
        """.replace('__PERSON__', json.dumps(self.p))
        for lang in ('ru', 'en'):
            with self.subTest(lang=lang):
                result = browser.TestPairViewer.probe(self, out, script, lang)
                self.assertEqual(result['flag'], '')
                self.assertFalse(result['active'])
                self.assertIn('Claim established' if lang == 'en' else 'Версия стала фактом', result['history'])
