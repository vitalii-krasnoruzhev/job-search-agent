import json
import tempfile
import unittest
from pathlib import Path

import main
from core.apply_pool import build_apply_pool, file_hash, letter_problem, letter_record_path, title_is_excluded
from core.letters import save_letter, vacancy_file_id
from tests.test_letters import CANDIDATE, FakePrinter, a_letter

SETTINGS = {"score_threshold": 6, "excluded_keywords": ["Senior", "Lead"]}


class TestApplyPool(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)

    def save(self, vacancy, letter=None):
        return save_letter(FakePrinter(), vacancy, letter or a_letter(), CANDIDATE, {}, self.dir / "out")

    def item(self, number=1, company="Beispiel AG", title="IT Support (m/w/d)", score=9, letter=True):
        vacancy = {
            "link": f"https://www.stepstone.de/stellenangebote--X--{number}-inline.html",
            "company": company,
            "title": title,
            "description": "Aufgaben",
        }
        if letter:
            vacancy["cover_letter_path"] = self.save(vacancy)
        return {"vacancy": vacancy, "score": score}

    def reasons(self, items, histories=((),), blocked=()):
        pool, rejected = build_apply_pool(items, [list(h) for h in histories], SETTINGS, blocked)
        return len(pool), [r["reason"] for r in rejected]

    def test_valid_vacancy_is_accepted(self):
        self.assertEqual(self.reasons([self.item()]), (1, []))

    def test_letter_of_another_company_is_never_used(self):
        own = self.item(1, company="Beispiel AG")
        other = self.item(2, company="Andere GmbH", letter=False)
        other["vacancy"]["cover_letter_path"] = own["vacancy"]["cover_letter_path"]
        self.assertEqual(self.reasons([other]), (0, ["letter_for_other_company"]))

    def test_main_has_no_letter_guessing(self):
        self.assertFalse(hasattr(main, "_find_generated_cover_letter_fallback"))
        self.assertEqual(self.reasons([self.item(letter=False)]), (0, ["letter_missing"]))

    def test_letter_of_another_vacancy_is_rejected(self):
        vacancy = self.item()["vacancy"]
        path = vacancy["cover_letter_path"]
        self.assertEqual(letter_problem(path, vacancy), "")
        for change in ({"title": "Netzwerkadministrator"}, {"link": "https://www.stepstone.de/other"}):
            self.assertEqual(letter_problem(path, {**vacancy, **change}), "letter_for_other_vacancy")

    def test_changed_or_unrecorded_letter_is_rejected(self):
        vacancy = self.item()["vacancy"]
        path = Path(vacancy["cover_letter_path"])
        original = path.read_bytes()
        path.write_bytes(original + b"x")
        self.assertEqual(letter_problem(path, vacancy), "letter_changed")
        # Even with a matching record the file has to be a PDF.
        path.write_bytes(b"no pdf")
        record = json.loads(letter_record_path(path).read_text(encoding="utf-8"))
        letter_record_path(path).write_text(json.dumps({**record, "sha256": file_hash(path)}), encoding="utf-8")
        self.assertEqual(letter_problem(path, vacancy), "letter_changed")
        for text in ("", "[]", "{}"):
            letter_record_path(path).write_text(text, encoding="utf-8")
            self.assertEqual(letter_problem(path, vacancy), "letter_unreadable")
        letter_record_path(path).unlink()
        self.assertEqual(letter_problem(path, vacancy), "letter_unreadable")

    def test_same_company_and_title_get_separate_letter_files(self):
        first, second = self.item(1), self.item(2)
        self.assertNotEqual(first["vacancy"]["cover_letter_path"], second["vacancy"]["cover_letter_path"])
        self.assertNotEqual(vacancy_file_id("https://a/x"), vacancy_file_id("https://a/y"))

    def test_no_letter_without_company_title_or_link(self):
        good = {"company": "Beispiel AG", "title": "IT Support", "link": "https://a/1", "description": "x"}
        self.assertTrue(self.save(good))
        for change in ({"company": ""}, {"company": "Company not listed"}, {"company": "Passe ich gut zu dieser Stelle?"},
                       {"title": ""}, {"title": "(m/w/d)"}, {"link": ""}):
            with self.subTest(change=change):
                self.assertIsNone(self.save({**good, **change}))

    def test_a_letter_with_problems_is_never_saved(self):
        vacancy = self.item(letter=False)["vacancy"]
        self.assertIsNone(self.save(vacancy, a_letter(problems=["invented: 'x'"])))
        self.assertFalse((self.dir / "out").exists())

    def test_unselected_quality_is_rejected(self):
        low = self.item(1, score=5)
        senior = self.item(2, title="Senior Administrator")
        empty = self.item(3, title="Helpdesk")
        empty["vacancy"]["description"] = ""
        self.assertEqual(
            self.reasons([low, senior, empty]),
            (0, ["below_threshold", "excluded_title", "description_missing"]),
        )

    def test_excluded_words_match_whole_words_in_title(self):
        self.assertTrue(title_is_excluded("IT Lead (m/w/d)", ["Lead"]))
        self.assertFalse(title_is_excluded("Leadership-freier Support", ["Lead"]))

    def test_every_history_blocks_repeats_even_under_a_new_link(self):
        for status in ("applied", "interview", "rejected", "ignored", "possibly_sent"):
            with self.subTest(status=status):
                real = [{"company": "beispiel ag", "title": "it support (m/w/d)", "link": "old", "status": status}]
                self.assertEqual(self.reasons([self.item()], histories=([], real)), (0, ["already_handled"]))

    def test_one_vacancy_is_not_taken_twice_in_a_run(self):
        self.assertEqual(self.reasons([self.item(1), self.item(2)]), (1, ["duplicate_in_run"]))

    def test_unresolved_attempt_blocks(self):
        item = self.item()
        self.assertEqual(
            self.reasons([item], blocked=[item["vacancy"]["link"]]), (0, ["earlier_attempt_unresolved"])
        )


if __name__ == "__main__":
    unittest.main()
