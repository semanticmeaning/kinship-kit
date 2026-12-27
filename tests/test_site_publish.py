"""Синтетические проверки выкладки: сбои, откат, отзыв разрешений, границы файлов."""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import Base  # noqa: E402
from kin import site, site_publish  # noqa: E402
from kin.store import Case, KinError  # noqa: E402


class TestSitePublish(Base):
    def setUp(self):
        super().setUp()
        self.target = Path(self.tmp.name) / "www"
        self.state = self.target.parent / ".www.kin-publish"
        self.person_id = self.person("Ветлугин Николай", "deceased", "identity-confirmed", "--birth", "1880")

    def publish(self, profile="public", **kwargs):
        return site_publish.publish(Case(self.case), profile, self.target, **kwargs)

    def snapshot(self):
        return {p.relative_to(self.target).as_posix(): p.read_bytes()
                for p in self.target.rglob("*") if p.is_file()}

    def test_build_and_copy_failures_preserve_complete_current_site(self):
        self.publish()
        original = self.snapshot()
        with mock.patch.object(site, "build_into", side_effect=OSError("build failed")), self.assertRaises(OSError):
            self.publish()
        self.assertEqual(self.snapshot(), original)
        copy = shutil.copy2
        calls = []

        def interrupted(src, dest, *args, **kwargs):
            # Сбой именно при переносе НОВОЙ сборки, после первого успешного файла.
            if Path(src).parent.name.startswith("build-"):
                calls.append(src)
                if len(calls) == 2:
                    raise OSError("copy failed")
            return copy(src, dest, *args, **kwargs)

        with mock.patch.object(site_publish.shutil, "copy2", side_effect=interrupted), self.assertRaises(OSError):
            self.publish()
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.snapshot(), original)
        self.assertFalse((self.state / "previous").exists())
        self.assertEqual(list(self.state.iterdir()), [])

    def test_rename_failure_rolls_back_complete_version(self):
        self.publish()
        original = self.snapshot()
        replace = os.replace

        def interrupted(src, dest):
            if Path(src).name.startswith("stage-") and Path(dest) == self.target:
                raise OSError("switch failed")
            return replace(src, dest)

        with mock.patch.object(site_publish.os, "replace", side_effect=interrupted), self.assertRaises(OSError):
            self.publish()
        self.assertEqual(self.snapshot(), original)
        self.assertFalse((self.state / "previous").exists())

    def test_failed_rollback_leaves_closed_copy_and_retry_recovers(self):
        self.publish()
        replace = os.replace

        def interrupted(src, dest):
            if Path(dest) == self.target:
                raise OSError("destination busy")
            return replace(src, dest)

        with mock.patch.object(site_publish.os, "replace", side_effect=interrupted), self.assertRaisesRegex(KinError, "Сбой замены и отката"):
            self.publish()
        self.assertFalse(self.target.exists())
        self.assertTrue((self.state / "previous" / "tree.json").is_file())
        self.publish()
        self.assertTrue((self.target / "index.html").is_file())
        self.assertFalse((self.state / "previous").exists())

    def test_revocation_closes_old_site_even_when_audit_or_build_fails(self):
        for profile in ("public", "private"):
            with self.subTest(profile=profile):
                self.kin("update", self.person_id, "publication=allow")
                self.publish(profile)
                (self.target / "extra.txt").write_text("посторонний файл", encoding="utf-8")
                self.kin("update", self.person_id, "publication=deny")
                with (mock.patch.object(site_publish.audit, "run", return_value={"errors": ["bad"]}),
                      self.assertRaisesRegex(KinError, "ошибок аудита")):
                    self.publish(profile)
                self.assertFalse(self.target.exists())
                self.assertTrue((self.state / "previous" / "tree.json").is_file())
                self.publish(profile)
                self.assertNotIn(self.person_id, (self.target / "tree.json").read_text(encoding="utf-8"))
                self.assertTrue((self.target / "extra.txt").exists())

    def test_revoked_scan_and_stories_are_not_restored_after_switch_error(self):
        person = self.person_id
        artifact = self.add_source("scan", text="[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Запись о рождении")
        self.kin("update", artifact, "scan_publication=allow")
        self.kin("claim", "add", "--type", "birth", "--subject", person, "--statement", "Рождение в 1880 году",
                 "--date", "1880", "--sources", artifact, "--status", "single-source")
        stories = self.case / "stories"
        stories.mkdir(exist_ok=True)
        (stories / f"{person}.md").write_text("Рассказ вымышленного человека", encoding="utf-8")
        self.kin("case", "set", "privacy.public_stories=allow", "--by", "Тестовый Пользователь")
        self.publish()
        self.assertTrue(list((self.target / "docs").iterdir()))
        self.kin("update", artifact, "scan_publication=deny")
        self.kin("case", "set", "privacy.public_stories=deny", "--by", "Тестовый Пользователь")
        replace = os.replace

        def interrupted(src, dest):
            if Path(src).name.startswith("stage-"):
                raise OSError("switch failed")
            return replace(src, dest)

        with mock.patch.object(site_publish.os, "replace", side_effect=interrupted), self.assertRaises(OSError):
            self.publish()
        self.assertFalse(self.target.exists())
        self.publish()
        self.assertFalse([p for p in (self.target / "docs").rglob("*") if p.is_file()])
        self.assertNotIn("Рассказ", (self.target / "tree.json").read_text(encoding="utf-8"))

    def test_legacy_manifest_and_profile_change_never_allow_unsafe_rollback(self):
        self.publish("private")
        manifest = self.target / site_publish.MANIFEST
        data = json.loads(manifest.read_text(encoding="utf-8"))
        del data["input_digest"]
        manifest.write_text(json.dumps(data), encoding="utf-8")
        with mock.patch.object(site, "build_into", side_effect=OSError("failed")), self.assertRaises(OSError):
            self.publish()
        self.assertFalse(self.target.exists())
        self.publish()
        self.assertEqual(json.loads((self.target / "tree.json").read_text(encoding="utf-8"))["meta"]["profile"], "public")

    def test_dry_run_changes_neither_live_nor_journal(self):
        self.publish()
        original = self.snapshot()
        self.kin("update", self.person_id, "publication=deny")
        journal = (self.case / "journal.jsonl").read_bytes()
        self.publish(dry_run=True)
        self.assertEqual(self.snapshot(), original)
        self.assertEqual((self.case / "journal.jsonl").read_bytes(), journal)
        self.assertFalse((self.state / "previous").exists())

    def test_changed_inputs_during_failed_build_close_live(self):
        self.publish()

        def interrupted(*args, **kwargs):
            # Имитация редактора вне блокировки Case.lock, а не второго штатного писателя.
            path = self.case / "registry" / "persons.csv"
            path.write_bytes(path.read_bytes().replace(b"identity-confirmed", b"identity-probable"))
            raise OSError("build failed")

        with mock.patch.object(site, "build_into", side_effect=interrupted), self.assertRaises(OSError):
            self.publish()
        self.assertFalse(self.target.exists())

    def test_changed_inputs_after_validation_block_switch(self):
        self.publish()
        validate = site.validate

        def changed(case, profile, out, **kwargs):
            validate(case, profile, out, **kwargs)
            if not kwargs.get("layout", True):
                path = self.case / "registry" / "persons.csv"
                path.write_bytes(path.read_bytes().replace(b"identity-confirmed", b"identity-probable"))

        with mock.patch.object(site, "validate", side_effect=changed), self.assertRaisesRegex(KinError, "Входы изменились"):
            self.publish()
        self.assertFalse(self.target.exists())

    def test_cleanup_warning_does_not_report_successful_switch_as_failed(self):
        self.publish()
        remove = shutil.rmtree

        def failed_cleanup(path, *args, **kwargs):
            if Path(path) == self.state / "previous":
                raise OSError("cleanup busy")
            return remove(path, *args, **kwargs)

        with mock.patch.object(site_publish.shutil, "rmtree", side_effect=failed_cleanup):
            self.assertIn("tree.json", self.publish())
        self.assertTrue((self.target / "index.html").exists())
        self.assertTrue((self.state / "previous").exists())

    def test_leftover_previous_cannot_block_revocation(self):
        self.publish()
        shutil.copytree(self.target, self.state / "previous")  # результат ошибки очистки после успешного switch
        self.kin("update", self.person_id, "publication=deny")
        with mock.patch.object(site, "build_into", side_effect=OSError("failed")), self.assertRaises(OSError):
            self.publish()
        self.assertFalse(self.target.exists())
        self.assertTrue((self.state / "previous").is_dir())
        self.assertEqual(len(list(self.state.glob("retired-*"))), 1)
        self.publish()
        self.assertNotIn(self.person_id, (self.target / "tree.json").read_text(encoding="utf-8"))

    def test_busy_previous_cannot_block_closing_revoked_live(self):
        self.publish()
        previous = self.state / "previous"
        shutil.copytree(self.target, previous)
        self.kin("update", self.person_id, "publication=deny")
        replace = os.replace

        def busy(src, dest):
            if Path(src) == previous and Path(dest).name.startswith("retired-"):
                raise PermissionError("previous busy")
            return replace(src, dest)

        with mock.patch.object(site_publish.os, "replace", side_effect=busy), self.assertRaisesRegex(KinError, "Сайт закрыт"):
            self.publish()
        self.assertFalse(self.target.exists())
        quarantine, = self.state.glob("quarantine-*")
        self.assertTrue((quarantine / "tree.json").exists())
        with self.assertRaisesRegex(KinError, "закрытая актуальная копия"):
            self.publish()
        shutil.rmtree(previous)
        os.replace(quarantine, previous)  # ручное восстановление источника чужих файлов, не live
        self.publish()
        self.assertNotIn(self.person_id, (self.target / "tree.json").read_text(encoding="utf-8"))

    def test_unmanaged_docs_do_not_inherit_scan_permission(self):
        self.publish()
        (self.target / "docs").mkdir(exist_ok=True)
        extra = self.target / "docs" / "unmanaged.txt"
        extra.write_text(f"Ветлугин Николай {self.person_id}", encoding="utf-8")
        self.kin("update", self.person_id, "publication=deny")
        with self.assertRaisesRegex(KinError, "скрытое сведение"):
            self.publish()
        self.assertFalse(self.target.exists())

    def test_existing_permissions_and_group_are_preserved(self):
        if os.name == "nt":
            self.skipTest("Windows использует ACL вместо POSIX mode/uid/gid")
        self.target.mkdir(mode=0o700)
        groups = [g for g in os.getgroups() if g != os.getgid()]
        gid = groups[0] if groups else (65534 if os.getuid() == 0 else os.getgid())
        os.chown(self.target, -1, gid)
        for mode in (0o700, 0o750, 0o2750):
            with self.subTest(mode=oct(mode)):
                self.target.chmod(mode)
                self.publish("private")
                self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), mode)
                self.assertEqual(self.target.stat().st_gid, gid)

    def test_new_target_respects_private_umask(self):
        if os.name == "nt":
            self.skipTest("Windows использует ACL вместо POSIX umask")
        previous_umask = os.umask(0o077)
        try:
            self.publish("private")
        finally:
            os.umask(previous_umask)
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o700)

    def test_restricted_umask_preserves_managed_owner_and_setgid_group(self):
        if os.name == "nt":
            self.skipTest("Windows использует ACL вместо POSIX mode/uid/gid")
        self.target.mkdir(mode=0o750)
        groups = [g for g in os.getgroups() if g != os.getgid()]
        gid = groups[0] if groups else (65534 if os.getuid() == 0 else os.getgid())
        os.chown(self.target, -1, gid)
        self.target.chmod(0o2750)
        previous_umask = os.umask(0o027)
        try:
            self.publish("private")
            index = self.target / "index.html"
            self.assertEqual(index.stat().st_gid, gid)
            artifact = self.add_source("scan", text="[СИНТЕТИЧЕСКИЙ ДОКУМЕНТ] Запись о рождении")
            self.kin("claim", "add", "--type", "birth", "--subject", self.person_id, "--statement", "Рождение",
                     "--sources", artifact, "--status", "single-source")
            self.publish("private")
        finally:
            os.umask(previous_umask)
        self.assertEqual(index.stat().st_gid, gid)
        self.assertEqual(stat.S_IMODE(index.stat().st_mode), 0o640)
        docs = list((self.target / "docs").iterdir())
        self.assertTrue(docs)
        for doc in docs:
            self.assertEqual(doc.stat().st_gid, gid)
        if os.getuid() == 0:
            for path in (self.target, index):
                os.chown(path, 65534, 65534)
                path.chmod(0o600 if path.is_file() else 0o700)
            previous_umask = os.umask(0o077)
            try:
                self.publish("private")
            finally:
                os.umask(previous_umask)
            self.assertEqual((index.stat().st_uid, index.stat().st_gid), (65534, 65534))
            self.assertEqual(stat.S_IMODE(index.stat().st_mode), 0o600)

    def test_unmanaged_ownership_preserved_when_publisher_is_root(self):
        if os.name == "nt" or os.getuid() != 0:
            self.skipTest("Проверка владельца другой учётной записи требует POSIX root")
        self.publish("private")
        personal = self.target / "personal"
        personal.mkdir()
        extra = personal / "extra.txt"
        extra.write_text("вымышленный файл", encoding="utf-8")
        for path in (self.target, personal, extra):
            os.chown(path, 65534, 65534)
            path.chmod(0o600 if path.is_file() else 0o750)
        self.publish("private")
        for path in (self.target, personal, extra):
            self.assertEqual((path.stat().st_uid, path.stat().st_gid), (65534, 65534))
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600 if path.is_file() else 0o750)

    def test_git_metadata_refused_but_pages_docs_target_supported(self):
        self.publish()
        (self.target / ".git").mkdir()
        with self.assertRaisesRegex(KinError, "Git-метаданные"):
            self.publish()
        (self.target / ".git").rmdir()
        repo = self.target.parent / "pages-repo"
        (repo / ".git").mkdir(parents=True)
        self.target = repo / "docs"
        self.publish()
        self.publish()
        self.assertTrue((repo / ".git").exists())
        self.assertTrue((self.target / "index.html").exists())

    def test_state_directory_must_be_private(self):
        if os.name == "nt":
            self.skipTest("Windows использует ACL вместо POSIX mode")
        self.state.mkdir(mode=0o755)
        with self.assertRaisesRegex(KinError, "0700"):
            self.publish()
        self.assertFalse(self.target.exists())

    def test_unmanaged_files_checked_and_collisions_not_overwritten(self):
        self.publish()
        (self.target / "extra.txt").write_text("Тестовое сообщение user@example.invalid", encoding="utf-8")  # check_repo: allow
        with self.assertRaisesRegex(KinError, "утечки"):
            self.publish()
        self.assertTrue((self.target / "index.html").exists())
        (self.target / "extra.txt").unlink()
        manifest = self.target / site_publish.MANIFEST
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["files"].remove("robots.txt")
        manifest.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(KinError, "пересекается"):
            self.publish()
        self.assertTrue((self.target / "robots.txt").exists())

    def test_manifest_paths_and_types_are_validated_without_touching_live(self):
        self.publish()
        manifest = self.target / site_publish.MANIFEST
        original = manifest.read_bytes()
        for files in ("tree.json", [None], ["../escape"], ["/escape"], ["C:/escape"], ["docs\\escape"],
                      ["tree.json", "tree.json"], ["docs", "docs/a.txt"], ["NUL.txt"], ["a/../b"], ["a//b"]):
            with self.subTest(files=files):
                manifest.write_text(json.dumps({"profile": "public", "files": files}), encoding="utf-8")
                with self.assertRaises(KinError):
                    self.publish()
                self.assertTrue((self.target / "tree.json").exists())
        manifest.write_bytes(original)

    def test_target_lock_stops_other_writer(self):
        with site_publish._locked(self.target), self.assertRaisesRegex(KinError, "Выкладка занята"):
            self.publish()
        self.assertFalse(self.target.exists())

    def test_symlinks_refused_before_copying_or_deleting(self):
        self.publish()
        link = self.target / "outside"
        try:
            link.symlink_to(self.case, target_is_directory=True)
        except OSError:
            self.skipTest("ОС не разрешает создание symlink")
        with self.assertRaisesRegex(KinError, "ссылки"):
            self.publish()
        self.assertTrue((self.case / "case.json").exists())
        link.unlink()

    def test_layout_failure_blocks_publish_but_absent_chrome_is_a_note(self):
        with mock.patch.dict(os.environ, {"KIN_SKIP_LAYOUT_CHECK": "0"}):
            with (mock.patch.object(site, "check_layout", return_value=["предупреждение: сломана раскладка"]),
                  self.assertRaisesRegex(KinError, "проверка раскладки")):
                self.publish()
            self.assertFalse(self.target.exists())
            with mock.patch.object(site, "find_chrome", return_value=None):
                self.publish()
        self.assertTrue((self.target / "index.html").is_file())

    def test_failed_local_build_leaves_no_partial_site(self):
        local = site.build(Case(self.case), "public")

        def interrupted(case, profile, out, **kwargs):
            (out / "index.html").write_text("partial", encoding="utf-8")
            raise OSError("failed")

        with mock.patch.object(site, "build_into", side_effect=interrupted), self.assertRaises(OSError):
            site.build(Case(self.case), "public")
        self.assertFalse(local.exists())
