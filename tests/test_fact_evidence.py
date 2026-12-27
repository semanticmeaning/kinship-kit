"""Подтверждения полей и состояния брака проверяются на синтетических делах."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import Base  # noqa: E402
from kin import publish, site, tree_data  # noqa: E402
from kin.store import Case  # noqa: E402


class ExportFixture(Base):
    def setUp(self):
        super().setUp()
        self.source = self.add_source(group="synthetic-event")

    def snapshot(self, profile="private"):
        case = Case(self.case)
        publication, _ = publish.build(case, profile)
        return tree_data.build(case, profile, publication)[0]

    def claim(self, subjects, kind="birth", **values):
        row = {"claim_type": kind, "subject_person_ids": ";".join(subjects),
               "statement": "Синтетическое событие", "artifact_ids": self.source, "status": "single-source", **values}
        return Case(self.case).add("claims", row)["claim_id"]

    def mention(self, person, role, **values):
        row = {"artifact_id": self.source, "name_as_written": "Синтетическое упоминание", "person_id": person,
               "role": role, "link_status": "confirmed", **values}
        return Case(self.case).add("mentions", row)["mention_id"]


class TestBirthEvidence(ExportFixture):
    def setUp(self):
        super().setUp()
        self.father = self.person("Ветлугин Павел", "deceased", "identity-confirmed", "--birth", "1880", "--places", "Кленовка")
        self.child = self.person("Ветлугин Алексей", "deceased", "identity-confirmed", "--birth", "1910", "--places", "Дубровка")

    def people(self, profile="private"):
        return {p["id"]: p for p in self.snapshot(profile)["persons"]}

    def test_child_record_confirms_only_child_regardless_of_order(self):
        mentions = [self.mention(self.father, "father"), self.mention(self.child, "child")]
        cid = self.claim([self.child, self.father], date="1910", place="Дубровка", mention_ids=";".join(mentions))
        for order in [[self.child, self.father], [self.father, self.child]]:
            Case(self.case).update(cid, {"subject_person_ids": ";".join(order)})
            with self.subTest(order=order):
                people = self.people()
                self.assertTrue(people[self.child]["b"]["ok"])
                self.assertTrue(people[self.child]["place"]["ok"])
                self.assertFalse(people[self.father]["b"]["ok"])
                self.assertFalse(people[self.father]["place"]["ok"])

    def test_single_participant_with_parent_role_is_not_the_child(self):
        mid = self.mention(self.father, "father")
        self.claim([self.father], date="1880", place="Кленовка", mention_ids=mid)
        parent = self.people()[self.father]
        self.assertFalse(parent["b"]["ok"])
        self.assertFalse(parent["place"]["ok"])

    def test_value_precision_and_uncertainty_must_match(self):
        self.claim([self.father], date="1880-01-02", place="Кленовка")
        for value, expected in [("1880", False), ("1880-01", False), ("1880-01-02", True),
                                ("1880-01-02~", False), ("1880-01-02?", False), ("1881", False)]:
            Case(self.case).update(self.father, {"birth_estimate": value})
            with self.subTest(value=value):
                self.assertEqual(self.people()[self.father]["b"]["ok"], expected)
        Case(self.case).update(self.father, {"places": "Дубровка"})
        self.assertFalse(self.people()[self.father]["place"]["ok"])

    def test_legacy_single_subject_is_supported_but_a_group_needs_roles(self):
        cid = self.claim([self.child], date="1910", place="Дубровка")
        self.assertTrue(self.people()[self.child]["b"]["ok"])
        Case(self.case).update(cid, {"subject_person_ids": self.child + ";" + self.father})
        self.assertFalse(self.people()[self.child]["b"]["ok"])

    def test_own_record_not_childs_event_sets_birth_conflicts(self):
        own = self.mention(self.father, "child")
        parent = self.mention(self.father, "father")
        child = self.mention(self.child, "child")
        self.claim([self.father], date="1880", mention_ids=own)
        self.claim([self.child, self.father], date="1910", mention_ids=child + ";" + parent)
        birth = self.people()[self.father]["b"]
        self.assertTrue(birth["ok"])
        self.assertFalse(birth["conflict"])

    def test_baptism_is_not_a_birth_date_or_birthplace(self):
        self.claim([self.child], kind="baptism", date="1910", place="Дубровка")
        person = self.people()[self.child]
        self.assertFalse(person["b"]["ok"])
        self.assertFalse(person["place"]["ok"])

    def test_supported_birthplace_precedes_other_person_places(self):
        Case(self.case).update(self.child, {"places": "Кленовка;Дубровка"})
        self.claim([self.child], date="1910", place="Дубровка")
        self.assertEqual(self.people()[self.child]["place"], {"t": "Дубровка", "ok": True})

    def test_unconfirmed_or_foreign_mentions_do_not_confirm_roles(self):
        other = self.add_source("other", group="synthetic-other")
        mid = self.mention(self.child, "child", link_status="possible")
        self.claim([self.child], date="1910", mention_ids=mid)
        self.assertFalse(self.people()[self.child]["b"]["ok"])
        Case(self.case).update(mid, {"link_status": "confirmed", "artifact_id": other})
        self.assertFalse(self.people()[self.child]["b"]["ok"])

    def test_conflicting_roles_are_not_resolved_by_order(self):
        roles = [self.mention(self.child, "child"), self.mention(self.child, "father")]
        self.claim([self.child], date="1910", mention_ids=";".join(roles))
        self.assertFalse(self.people()[self.child]["b"]["ok"])

    def test_public_export_does_not_expose_hidden_mention_participants(self):
        Case(self.case).update(self.father, {"living_status": "living"})
        roles = [self.mention(self.child, "child"), self.mention(self.father, "father")]
        self.claim([self.child], date="1910", place="Дубровка", mention_ids=";".join(roles))
        data = self.snapshot("public")
        self.assertNotIn(self.father, json.dumps(data))
        child = next(p for p in data["persons"] if p["id"] == self.child)
        self.assertTrue(child["b"]["ok"])


class MarriageFixture(ExportFixture):
    def setUp(self):
        super().setUp()
        self.husband = self.person("Ветлугин Пётр", "deceased", "identity-confirmed", "--birth", "1880")
        self.wife = self.person("Сомова Мария", "deceased", "identity-confirmed", "--birth", "1885")
        self.kin("case", "set", "root_person=" + self.husband)
        self.kin("rel", "add", self.husband, "spouse-of", self.wife, "--sources", self.source, "--status", "single-source")

    def ending(self, kind="widowhood", **values):
        return self.claim([self.husband, self.wife], kind=kind, **values)

    def spouse(self):
        return next(e for e in self.snapshot()["edges"] if e["t"] == "spouse")


class TestMarriageEvidence(MarriageFixture):
    def test_case_alias_keeps_document_sources(self):
        case = Case(self.case / ".." / self.case.name)
        publication, _ = publish.build(case, "private")
        data, _ = tree_data.build(case, "private", publication)
        spouse = next(e for e in data["edges"] if e["t"] == "spouse")
        self.assertEqual([doc["a"] for doc in spouse["docs"]], [self.source])
        self.assertEqual(case.root, self.case.resolve())

    def test_rejected_and_superseded_endings_do_not_end_marriage(self):
        cid = self.ending(status="rejected")
        for status in ("rejected", "superseded"):
            Case(self.case).update(cid, {"status": status})
            with self.subTest(status=status):
                self.assertNotIn("end", self.spouse())

    def test_rejected_ending_does_not_override_a_documented_one(self):
        valid = self.ending()
        self.ending("divorce", status="rejected")
        self.assertEqual(self.spouse()["end"]["claim"], valid)

    def test_ending_level_cannot_exceed_its_own_evidence(self):
        self.ending("divorce", status="hypothesis")
        self.assertEqual(self.spouse()["end"]["lv"], "research")

    def test_ending_level_cannot_exceed_the_relationship(self):
        Case(self.case).update("R-0001", {"status": "hypothesis"})
        self.ending("divorce")
        self.assertEqual(self.spouse()["end"]["lv"], "research")

    def test_competing_hypotheses_do_not_choose_a_state_by_row_order(self):
        self.ending("divorce", status="hypothesis")
        self.ending("widowhood", status="hypothesis")
        self.assertNotIn("end", self.spouse())

    def test_documented_ending_wins_over_a_hypothesis(self):
        valid = self.ending("widowhood")
        self.ending("divorce", status="hypothesis")
        self.assertEqual(self.spouse()["end"]["claim"], valid)

    def test_death_after_documented_divorce_does_not_replace_divorce(self):
        divorce = self.ending("divorce")
        self.ending("widowhood")
        self.assertEqual(self.spouse()["end"]["claim"], divorce)

    def test_multi_person_ending_does_not_guess_the_first_pair(self):
        other = self.person("Ветлугин Иван", "deceased", "identity-confirmed")
        self.claim([self.husband, self.wife, other], kind="widowhood")
        self.assertNotIn("end", self.spouse())


class TestMarriageSigns(MarriageFixture):
    def setUp(self):
        super().setUp()
        if not site.find_chrome():
            self.skipTest("нужен Chrome или Chromium")

    def probe(self, query="factcheck=1"):
        out = site.build(Case(self.case), "private")
        page = Path(self.tmp.name) / "probe.html"
        script = """
        (function factProbe() {
          const mode = QS.get('mode');
          if (!LAY || (mode && S.mode !== mode)) { setTimeout(factProbe, 20); return; }
          // Проверяем конечные знаки выбранного режима, а не промежуточный кадр его анимации.
          relayout(null, false);
          S.sel = D.persons.find(p => p.direct)?.id || D.persons[0].id;
          S.tab = 'person'; S.ptab = 'research'; renderPanel();
          const button = document.querySelector('#pr [data-doc^="e:R-0001:"]');
          const ending = D.claims.find(c => c.type === 'divorce' || c.type === 'widowhood');
          const pre = document.createElement('pre'); pre.id = 'chk';
          pre.textContent = JSON.stringify({
            weak: document.querySelectorAll('#edges .sign.e-research').length,
            rings: document.querySelectorAll('#edges circle.sign').length,
            framed: LAY.exE.size,
            relationshipText: button?.closest('.pf')?.textContent || '',
            relationshipSources: button ? (DOCREF.get(button.dataset.doc)?.docs || []).map(d => d.a) : [],
            endingSources: ending ? ending.docs.map(d => d.a) : [],
            endingVisibleInLife: !!ending && document.querySelector('#pf').textContent.includes(ending.text)
          });
          document.body.appendChild(pre);
        })();
        """
        html = (site.WEB / "index.html").read_text(encoding="utf-8")
        page.write_text(html.replace("</script>", script + "</script>", 1), encoding="utf-8")
        result = site.layout_probe(out, query, page)
        self.assertIsNotNone(result)
        return result

    def test_hypothetical_divorce_is_weak_and_hidden_in_confirmed_mode(self):
        self.ending("divorce", status="hypothesis")
        self.assertEqual(self.probe()["weak"], 1)
        confirmed = self.probe("factcheck=1&mode=conf")
        self.assertEqual(confirmed["weak"], 0)
        self.assertEqual(confirmed["rings"], 2)

    def test_multiple_marriages_without_endings_do_not_invent_former_spouses(self):
        for label in ("Корнева Анна", "Луговая Елена"):
            partner = self.person(label, "deceased", "identity-confirmed", "--birth", "1885")
            self.kin("rel", "add", self.husband, "spouse-of", partner, "--sources", self.source, "--status", "single-source")
        result = self.probe()
        self.assertEqual(result["framed"], 0)
        self.assertEqual(result["rings"], 6)

    def test_family_ending_is_not_attributed_to_marriage_document(self):
        document = Path(self.tmp.name) / "family-message.txt"
        document.write_text("[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Сообщение о разводе", encoding="utf-8")
        result = self.kin("source", "add", str(document), "--title", "Синтетическое семейное сообщение",
                          "--kind", "family-oral", "--group", "synthetic-family", "--json")
        family = json.loads(result.stdout)["artifact_id"]
        text = "Синтетическое сообщение семьи о разводе"
        self.ending("divorce", artifact_ids=family, statement=text)
        shown = self.probe()
        self.assertNotIn(text, shown["relationshipText"])
        self.assertEqual(shown["relationshipSources"], [self.source])
        self.assertEqual(shown["endingSources"], [family])
        self.assertTrue(shown["endingVisibleInLife"])
