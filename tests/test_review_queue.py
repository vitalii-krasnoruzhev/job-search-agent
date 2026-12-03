import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import HTTPServer
from pathlib import Path

from core.apply_pool import letter_problem, letter_record_path
from core.config import cv_files, cv_for_track
from core.evaluation import Judgement, evaluation_summary
from core.letters import closing_paragraph, rewrite_letter, save_letter, shown_body
from core.storage import prepare_final_review, upsert_draft_application
from core.store import REAL, TEST, Store
from scripts import review_queue
from tests.test_letters import CANDIDATE, VACANCY, FakePrinter, a_letter


class QueueCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.db = self.dir / "history.sqlite3"
        self.edits = self.dir / "edits.jsonl"
        Store(self.db, create=True).close()
        self.queue = review_queue.Queue(self.db, REAL, FakePrinter, CANDIDATE.person, edits_path=self.edits)

    def add(self, number, score=50, learn=()):
        vacancy = {**VACANCY, "link": f"https://a/{number}", "title": f"IT Support {number}"}
        path = save_letter(FakePrinter(), vacancy, a_letter(learn=list(learn)), CANDIDATE, {}, self.dir / "out")
        vacancy.update(track="support", evaluation={"verdict": "apply", "score": score, "reasons": ["+10 Windows"]})
        with Store(self.db) as store:
            applications = store.load(REAL)
            upsert_draft_application(applications, vacancy, path)
            store.save(REAL, applications)
        return vacancy, path

    def entries(self, scope=REAL):
        with Store(self.db) as store:
            return {a["link"]: a for a in store.load(scope)}

    def log(self):
        return [json.loads(line) for line in self.edits.read_text(encoding="utf-8").splitlines()]


class TestQueue(QueueCase):
    def test_best_score_first_and_nothing_left_is_said(self):
        self.assertEqual(self.queue.state(), {"item": None, "left": 0, "hidden": 0, "today": {}})
        self.add(1, score=40)
        self.add(2, score=80)
        state = self.queue.state()
        self.assertEqual((state["left"], state["item"]["link"]), (2, "https://a/2"))
        self.assertEqual(state["item"]["evaluation"]["reasons"], ["+10 Windows"])
        self.assertEqual(state["item"]["track"], "support")
        self.assertEqual(state["item"]["problem"], "")

    def test_shown_text_is_the_text_of_the_pdf(self):
        vacancy, path = self.add(1, learn=["Citrix"])
        body = self.queue.state()["item"]["body"]
        self.assertIn("Citrix", body.split("\n\n")[-1])
        for paragraph in body.split("\n\n"):
            self.assertIn(paragraph.replace("<", "&lt;"), Path(path).read_text(encoding="utf-8", errors="ignore"))

    def test_approve_marks_it_and_never_sends(self):
        self.add(1)
        state = self.queue.approve("https://a/1")
        self.assertEqual(state["left"], 0)
        self.assertEqual(state["today"], {"approve": 1})
        entry = self.entries()["https://a/1"]
        self.assertEqual(entry["status"], "approved")
        self.assertIn("approved_at", entry)
        self.assertNotIn("applied_at", entry)
        self.assertEqual(self.log()[0]["action"], "approve")

    def test_a_changed_pdf_cannot_be_approved_or_edited(self):
        _, path = self.add(1)
        Path(path).write_bytes(b"%PDF-other")
        self.assertEqual(self.queue.state()["item"]["problem"], "letter_changed")
        with self.assertRaisesRegex(ValueError, "letter_changed"):
            self.queue.approve("https://a/1")
        with self.assertRaises(ValueError):
            self.queue.edit("https://a/1", "Neuer Text.")
        self.assertEqual(self.entries()["https://a/1"]["status"], "draft")
        self.assertFalse(self.edits.exists())

    def test_drafts_without_a_letter_file_are_counted_not_shown(self):
        _, path = self.add(1)
        self.add(2)
        Path(path).unlink()
        state = self.queue.state()
        self.assertEqual((state["left"], state["hidden"], state["item"]["link"]), (1, 1, "https://a/2"))
        with self.assertRaises(ValueError):
            self.queue.approve("https://a/1")

    def test_skip_keeps_the_reason(self):
        self.add(1)
        self.queue.skip("https://a/1", "zu weit" * 100)
        entry = self.entries()["https://a/1"]
        self.assertEqual(entry["status"], "ignored")
        self.assertEqual(len(entry["skip_reason"]), review_queue.MAX_WHY)

    def test_unknown_or_decided_vacancy_is_refused(self):
        self.add(1)
        for call in (lambda: self.queue.approve("https://a/9"), lambda: self.queue.skip("https://a/9")):
            with self.assertRaises(ValueError):
                call()
        self.queue.approve("https://a/1")
        with self.assertRaises(ValueError):
            self.queue.skip("https://a/1")
        self.assertEqual(self.entries()["https://a/1"]["status"], "approved")

    def test_edit_rewrites_pdf_and_record_together(self):
        vacancy, path = self.add(1, learn=["Citrix"])
        before = self.queue.state()["item"]["body"]
        state = self.queue.edit("https://a/1", "Erster   Absatz.\r\n\r\nZweiter Absatz.\n\n\n")
        self.assertEqual(state["item"]["body"], "Erster Absatz.\n\nZweiter Absatz.")
        self.assertTrue(state["item"]["edited"])
        self.assertEqual(letter_problem(path, vacancy), "")  # still recognised as this vacancy's letter
        pdf = Path(path).read_text(encoding="utf-8", errors="ignore")
        self.assertIn("Zweiter Absatz.", pdf)
        self.assertIn("Sehr geehrte Damen und Herren,", pdf)
        self.assertNotIn("Citrix", pdf)
        self.assertFalse(list(Path(path).parent.glob("*.new.pdf")))
        row = self.log()[0]
        self.assertEqual((row["action"], row["before"], row["after"]), ("edit", before, "Erster Absatz.\n\nZweiter Absatz."))
        self.queue.approve("https://a/1")
        self.assertEqual(self.entries()["https://a/1"]["status"], "approved")

    def test_empty_or_huge_edit_changes_nothing(self):
        _, path = self.add(1)
        record = letter_record_path(path).read_text(encoding="utf-8")
        for text in ("", " \n\n ", "x" * 7000):
            with self.assertRaises(ValueError):
                self.queue.edit("https://a/1", text)
        self.assertEqual(letter_record_path(path).read_text(encoding="utf-8"), record)

    def test_scopes_stay_apart(self):
        self.add(1)
        test_queue = review_queue.Queue(self.db, TEST, FakePrinter, CANDIDATE.person, edits_path=self.edits)
        self.assertEqual(test_queue.state()["left"], 0)
        with self.assertRaises(ValueError):
            test_queue.approve("https://a/1")

    def test_stats_count_each_letter_once(self):
        for n in range(4):
            self.add(n)
        self.queue.edit("https://a/0", "Text.")
        self.queue.edit("https://a/0", "Text zwei.")
        self.queue.approve("https://a/0")
        self.queue.approve("https://a/1")
        self.queue.skip("https://a/2")
        table = review_queue.stats(self.edits)
        self.assertEqual((table[REAL, "edited"], table[REAL, "as_written"], table[REAL, "skipped"]), (1, 1, 1))


class TestApprovedIsKept(QueueCase):
    def test_a_new_run_does_not_replace_an_approved_letter(self):
        vacancy, path = self.add(1)
        self.queue.approve("https://a/1")
        with Store(self.db) as store:
            applications = store.load(REAL)
            changed, how = upsert_draft_application(applications, {**vacancy, "track": "programming"}, "/other.pdf")
            self.assertEqual((changed, how), (False, "skipped"))
            self.assertEqual(prepare_final_review(applications), ([], False))


class TestServer(QueueCase):
    def test_server_accepts_only_its_own_page(self):
        self.add(1)
        server = HTTPServer(("127.0.0.1", 0), None)
        port = server.server_address[1]
        server.RequestHandlerClass = review_queue.make_handler(self.queue, "secret", port)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def call(path, data=None, **headers):
            request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers)
            try:
                with urllib.request.urlopen(request) as response:
                    return response.status
            except urllib.error.HTTPError as error:
                return error.code

        approve = json.dumps({"link": "https://a/1"}).encode()
        self.assertEqual(call("/"), 200)
        self.assertEqual(call("/", Host="evil.example"), 404)
        self.assertEqual(call("/approve", approve), 403)
        self.assertEqual(call("/approve", approve, **{"X-Token": "secret", "Host": "evil.example"}), 403)
        self.assertEqual(call("/approve", b"[]", **{"X-Token": "secret"}), 400)
        self.assertEqual(call("/send", approve, **{"X-Token": "secret"}), 404)
        self.assertEqual(self.entries()["https://a/1"]["status"], "draft")
        self.assertEqual(call("/approve", approve, **{"X-Token": "secret"}), 200)
        self.assertEqual(self.entries()["https://a/1"]["status"], "approved")

    def test_page_has_no_send_button(self):
        self.assertNotIn("/send", review_queue.PAGE)
        self.assertNotIn("Отправить", review_queue.PAGE.replace("Готово к отправке", ""))


class TestLinksAndCv(unittest.TestCase):
    def test_github_line_only_for_a_github_profile(self):
        for value in ("", None, "http://github.com/x", "https://gitlab.com/x", "https://evil.example/https://github.com/"):
            self.assertNotIn("Quellcode", closing_paragraph("Text", "de", {"github_url": value}))
        de = closing_paragraph("Text", "de", {"github_url": "https://github.com/example", "unrestricted_work_permit": True})
        self.assertIn("Den Quellcode meiner Projekte finden Sie unter github.com/example.", de)
        self.assertTrue(de.index("Arbeitserlaubnis") < de.index("Quellcode") < de.index("Gespräch"))
        self.assertIn("github.com/example", closing_paragraph("Text", "en", {"github_url": "https://github.com/example"}))

    def test_cv_of_the_track_else_the_general_one(self):
        settings = {"cv_files": cv_files({"support": "a.pdf", "programming": " ", "x": 3}), "cv_file_path": "general.pdf"}
        self.assertEqual(settings["cv_files"], {"support": "a.pdf"})
        self.assertEqual(cv_for_track(settings, "support"), "a.pdf")
        self.assertEqual(cv_for_track(settings, "programming"), "general.pdf")
        self.assertEqual(cv_for_track(settings, None), "general.pdf")
        self.assertEqual(cv_for_track({}, "support"), "")
        self.assertEqual(cv_files(["a.pdf"]), {})

    def test_summary_is_plain_data(self):
        judgement = Judgement("apply", 70, "support", "augsburg", ["+10 a"] * 20, [], ["Führerschein?"])
        summary = evaluation_summary(judgement)
        self.assertEqual(len(summary["reasons"]), 8)
        self.assertEqual(json.loads(json.dumps(summary)), summary)

    def test_untouched_record_shows_learn_sentence_edited_one_does_not(self):
        record = {"body": "Die Hilfe.\n\nDie Arbeit.", "learn": ["Citrix"], "language": "de"}
        self.assertTrue(shown_body(record).startswith("die Hilfe."))
        self.assertIn("Citrix", shown_body(record))
        self.assertEqual(shown_body({**record, "edited_by_person": True}), "Die Hilfe.\n\nDie Arbeit.")

    def test_rewrite_refuses_a_missing_record(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(OSError):
                rewrite_letter(FakePrinter(), Path(directory) / "x.pdf", "Text.", CANDIDATE.person)


if __name__ == "__main__":
    unittest.main()
