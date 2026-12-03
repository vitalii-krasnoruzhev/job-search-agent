import json
import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import main
from core.store import NOT_SENT, REAL, SENT, TEST, Store, StoreError, build_from_snapshot, default_path
from scripts import history

ROWS = [
    {"link": "https://a/1", "company": "Müller AG", "title": "Support", "status": "ready_for_review"},
    {"link": "", "company": "Ohne Link GmbH", "title": "Helpdesk", "status": "draft"},
    {"link": "", "company": "Noch eine GmbH", "title": "Admin", "status": "draft", "notes": "x"},
]
VACANCY = {"link": "https://a/1", "company": "Müller AG", "title": "Support"}


class StoreTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.path = self.dir / "sub" / "h.sqlite3"

    def new(self):
        store = Store(self.path, create=True)
        self.addCleanup(store.close)
        return store

    def filled(self):
        store = self.new()
        store.load(REAL)
        store.save(REAL, ROWS)
        return store


class TestHistory(StoreTest):
    def test_rows_survive_unchanged_and_in_order(self):
        self.filled().close()
        with Store(self.path) as store:
            self.assertEqual(store.load(REAL), ROWS)
            self.assertEqual(store.load(TEST), [])

    def test_only_the_owner_can_read_the_file(self):
        self.new()
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_missing_database_stops(self):
        with self.assertRaisesRegex(StoreError, "missing"):
            Store(self.path)
        self.assertFalse(self.path.exists())

    def test_existing_database_is_never_recreated(self):
        self.filled().close()
        with self.assertRaises(StoreError):
            Store(self.path, create=True)
        with Store(self.path) as store:
            self.assertEqual(len(store.load(REAL)), 3)

    def test_damaged_empty_or_foreign_file_stops(self):
        self.path.parent.mkdir(parents=True)
        foreign = sqlite3.connect(self.dir / "foreign.sqlite3")
        foreign.execute("CREATE TABLE x (y)")
        foreign.commit()
        foreign.close()
        for content in (b"", b"not a database" * 100, (self.dir / "foreign.sqlite3").read_bytes()):
            with self.subTest(size=len(content)):
                self.path.write_bytes(content)
                with self.assertRaises(StoreError):
                    Store(self.path)
                self.assertEqual(self.path.read_bytes(), content)

    def test_real_history_cannot_shrink_but_test_history_can(self):
        store = self.filled()
        with self.assertRaisesRegex(StoreError, "refusing"):
            store.save(REAL, ROWS[:2])
        self.assertEqual(store.load(REAL), ROWS)
        store.load(TEST)
        store.save(TEST, ROWS)
        store.save(TEST, [])
        self.assertEqual(store.load(REAL), ROWS)

    def test_two_runs_cannot_overwrite_each_other(self):
        first = self.filled()
        first.load(REAL)
        with Store(self.path) as second:
            second.load(REAL)
            second.save(REAL, ROWS + [{"link": "https://a/2"}])
        with self.assertRaisesRegex(StoreError, "another run"):
            first.save(REAL, ROWS + [{"link": "https://a/3"}])
        self.assertEqual([r["link"] for r in first.load(REAL)], ["https://a/1", "", "", "https://a/2"])

    def test_saving_without_loading_is_refused(self):
        self.filled().close()
        with Store(self.path) as store, self.assertRaises(StoreError):
            store.save(REAL, ROWS)

    def test_failed_save_changes_nothing(self):
        store = self.filled()
        with self.assertRaises(sqlite3.IntegrityError):
            store.save(REAL, ROWS + [dict(ROWS[0], title="doppelt")])
        self.assertEqual(store.load(REAL), ROWS)

    def test_default_path_is_outside_documents(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("JOB_AGENT_DB", None)
            self.assertNotIn("Documents", default_path().parts)


class TestAttempts(StoreTest):
    def test_crash_after_open_blocks_the_next_run(self):
        self.new().open_attempt(VACANCY)
        with Store(self.path) as again:
            self.assertEqual(again.blocked_links(), {"https://a/1"})
            with self.assertRaises(StoreError):
                again.open_attempt(VACANCY)

    def test_possibly_sent_blocks_and_not_sent_does_not(self):
        store = self.new()
        store.open_attempt(VACANCY)
        self.assertTrue(store.settle("https://a/1", False, "stopped"))
        self.assertEqual(store.blocked_links(), set())
        store.open_attempt(VACANCY)
        self.assertTrue(store.settle("https://a/1", True, "confirmation"))
        self.assertEqual(store.blocked_links(), {"https://a/1"})
        self.assertFalse(store.settle("https://a/1", False, "late"))
        self.assertEqual(store.blocked_links(), {"https://a/1"})

    def test_attempt_needs_a_link(self):
        with self.assertRaises(StoreError):
            self.new().open_attempt({"company": "X"})

    def test_person_confirms_sent(self):
        store = self.filled()
        store.open_attempt(VACANCY)
        store.resolve(1, sent=True)
        self.assertEqual(store.attempts()[0]["state"], SENT)
        self.assertEqual(store.blocked_links(), {"https://a/1"})
        rows = store.load(REAL)
        self.assertEqual((len(rows), rows[0]["status"]), (3, "applied"))

    def test_person_confirms_sent_for_an_unknown_vacancy(self):
        store = self.new()
        store.open_attempt(VACANCY)
        store.resolve(1, sent=True)
        self.assertEqual(store.load(REAL)[0]["status"], "applied")

    def test_person_confirms_not_sent_only_once(self):
        store = self.new()
        store.open_attempt(VACANCY)
        store.resolve(1, sent=False)
        self.assertEqual((store.attempts()[0]["state"], store.blocked_links()), (NOT_SENT, set()))
        with self.assertRaises(StoreError):
            store.resolve(1, sent=True)


class TestBackup(StoreTest):
    def test_backup_restores_everything(self):
        store = self.filled()
        store.open_attempt(VACANCY)
        backup = self.dir / "backup.json"
        store.export(backup)
        with build_from_snapshot(json.loads(backup.read_text(encoding="utf-8")), self.dir / "new.sqlite3") as copy:
            self.assertEqual(copy.snapshot(), store.snapshot())
            self.assertEqual(copy.blocked_links(), {"https://a/1"})

    def test_previous_backup_is_kept(self):
        store = self.new()
        backup = self.dir / "backup.json"
        store.export(backup)
        store.load(REAL)
        store.save(REAL, ROWS)
        store.export(backup)
        previous = json.loads((self.dir / "backup.json.previous").read_text(encoding="utf-8"))
        self.assertEqual(previous["applications"][REAL], [])

    def test_bad_backup_leaves_no_database(self):
        good = {"schema": 1, "applications": {REAL: ROWS, TEST: []}, "attempts": []}
        bad = (
            {},
            [],
            dict(good, schema=2),
            dict(good, applications={REAL: []}),
            dict(good, applications={REAL: [ROWS[0], ROWS[0]], TEST: []}),
            dict(good, attempts=[{"id": 1}]),
        )
        for snapshot in bad:
            with self.subTest(snapshot=str(snapshot)[:60]), self.assertRaises(StoreError):
                build_from_snapshot(snapshot, self.path)
            self.assertFalse(self.path.exists())

    def test_restore_that_differs_from_the_backup_is_discarded(self):
        good = {"schema": 1, "applications": {REAL: ROWS, TEST: []}, "attempts": []}
        with mock.patch.object(Store, "snapshot", return_value={}), self.assertRaises(StoreError):
            build_from_snapshot(good, self.path)
        self.assertFalse(self.path.exists())

    def test_import_keeps_every_old_record(self):
        old = {REAL: self.dir / "a.json", TEST: self.dir / "t.json"}
        old[REAL].write_text(json.dumps(ROWS), encoding="utf-8")
        before = old[REAL].read_bytes()
        backup = self.dir / "backup.json"
        self.assertEqual(history.import_json(old, self.path, backup), {REAL: 3, TEST: 0})
        with Store(self.path) as store:
            self.assertEqual(store.load(REAL), ROWS)
        self.assertEqual(old[REAL].read_bytes(), before)
        self.assertTrue(backup.exists())
        with self.assertRaises(StoreError):
            history.import_json(old, self.path, backup)

    def test_import_without_the_old_history_is_refused(self):
        old = {REAL: self.dir / "a.json", TEST: self.dir / "t.json"}
        with self.assertRaises(StoreError):
            history.import_json(old, self.path, self.dir / "b.json")
        self.assertFalse(self.path.exists())


class TestMain(StoreTest):
    def test_run_stops_before_any_search_without_a_database(self):
        with mock.patch.dict(os.environ, {"JOB_AGENT_DB": str(self.path)}), mock.patch.object(
            main, "run"
        ) as search, self.assertRaises(StoreError):
            main.main()
        search.assert_not_called()

    def test_backup_is_written_even_when_the_run_fails(self):
        self.filled().close()
        backup = self.dir / "backup.json"
        with mock.patch.dict(os.environ, {"JOB_AGENT_DB": str(self.path)}), mock.patch.object(
            main, "HISTORY_BACKUP_FILE", backup
        ), mock.patch.object(main, "run", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                main.main()
        self.assertEqual(json.loads(backup.read_text(encoding="utf-8"))["applications"][REAL], ROWS)


if __name__ == "__main__":
    unittest.main()
