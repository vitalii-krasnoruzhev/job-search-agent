"""The whole run with a fake site: nothing touches the network or real data."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import main
from core.apply_pool import letter_record_path
from core.local_model import ModelUnavailable
from core.store import REAL, TEST, Store
from parsers.stepstone import SiteRefused, parse_search
from tests.test_letters import FakePrinter, a_letter, raw_candidate
from tests.test_search_and_evaluation import GOOD, item, result_page

ROOT = Path(__file__).resolve().parents[1]


class FakeReader:
    pages, details, refuse_detail = {}, {}, False

    def __init__(self, pause):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def search(self, url):
        items = self.pages.get("/it-support/in-augsburg" in url, [])
        return parse_search(result_page(items)) if items else []

    def detail(self, job):
        if self.refuse_detail:
            raise SiteRefused("403")
        job.update(description=self.details.get(job["id"], GOOD), work_mode="onsite", geo=[])
        return bool(job["description"])


class TestRun(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        profiles = json.loads((ROOT / "data" / "search_profiles.example.json").read_text(encoding="utf-8"))
        self.write("candidate_cv.json", raw_candidate())
        self.writer = mock.Mock(side_effect=lambda *args: a_letter())
        self.write("search_profiles.json", profiles)
        self.write("candidate_facts.json", {"german": "B2", "english": "A2", "years": 0, "degree": True})
        self.store = Store(self.dir / "h.sqlite3", create=True)
        self.addCleanup(self.store.close)
        FakeReader.pages = {True: [item(1), item(2, title="Senior IT Support"), item(3, title="Koch"), item(4)]}
        FakeReader.details = {"4": GOOD + " Mindestens 6 Jahre Berufserfahrung."}
        FakeReader.refuse_detail = False

    def write(self, name, data):
        (self.dir / name).write_text(json.dumps(data), encoding="utf-8")

    def run_main(self, **profile):
        self.write("candidate_profile.json", {"test_mode": False, "excluded_keywords": ["Senior"], **profile})
        self.discovery = mock.Mock()
        patches = {
            "Reader": FakeReader, "BASE_DIR": self.dir, "OUTPUT_DIR": self.dir / "letters",
            "PROFILE_FILE": self.dir / "candidate_profile.json", "SEARCH_PROFILES_FILE": self.dir / "search_profiles.json",
            "FACTS_FILE": self.dir / "candidate_facts.json", "VACANCY_LINKS_FILE": self.dir / "links.json",
            "RUN_RESULTS_FILE": self.dir / "results.json", "APPLY_DIAGNOSTICS_FILE": self.dir / "diag.json",
            "run_apply_discovery": self.discovery, "CANDIDATE_FILE": self.dir / "candidate_cv.json",
            "PdfPrinter": FakePrinter, "write_letter": self.writer,
        }
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.multiple(main, **patches):
            code = main.run(self.store)
        self.rows = {row["link"].split("--")[-1][0]: row for row in json.loads((self.dir / "results.json").read_text(encoding="utf-8"))}
        return code

    def test_only_the_right_vacancy_gets_a_letter(self):
        self.assertEqual(self.run_main(), 0)
        self.assertEqual({k: r["verdict"] for k, r in self.rows.items()}, {"1": "apply", "2": "reject", "3": "reject", "4": "reject"})
        self.assertEqual(self.rows["4"]["blockers"], ["experience_years:6"])
        (letter,) = (self.dir / "letters").glob("*.pdf")
        record = json.loads(letter_record_path(letter).read_text(encoding="utf-8"))
        self.assertEqual((record["company"], record["link"]), ("Beispiel AG", self.rows["1"]["link"]))
        (record,) = self.store.load(REAL)
        self.assertEqual((record["link"], record["status"]), (self.rows["1"]["link"], "ready_for_review"))

    def test_pages_of_unwanted_titles_are_not_opened_and_the_limit_holds(self):
        with mock.patch.object(FakeReader, "detail", autospec=True, side_effect=FakeReader.detail) as detail:
            self.run_main()
            self.assertEqual(sorted(call.args[1]["id"] for call in detail.call_args_list), ["1", "4"])
            detail.reset_mock()
            self.run_main(detail_limit=1)
            self.assertEqual(detail.call_count, 1)

    def test_second_run_does_not_repeat(self):
        self.run_main()
        self.run_main()
        self.assertNotIn("1", self.rows)
        self.assertEqual(len(self.store.load(REAL)), 1)

    def test_test_mode_also_knows_the_real_history(self):
        self.run_main()
        self.run_main(test_mode=True, apply_discovery_in_test=True)
        self.assertNotIn("1", self.rows)
        self.assertEqual(self.store.load(TEST), [])
        self.assertEqual(self.discovery.call_args.args[0], [])

    def test_unresolved_attempt_is_not_found_again(self):
        self.store.open_attempt({"link": "https://www.stepstone.de/stellenangebote--X--1-inline.html"})
        self.run_main()
        self.assertNotIn("1", self.rows)

    def test_test_mode_hands_over_only_accepted_vacancies(self):
        self.run_main(test_mode=True, apply_discovery_in_test=True)
        self.assertEqual([i["vacancy"]["id"] for i in self.discovery.call_args.args[0]], ["1"])
        self.assertEqual(self.store.load(REAL), [])

    def test_normal_mode_never_opens_a_form(self):
        self.run_main(apply_discovery_in_test=True)
        self.discovery.assert_not_called()

    def test_drafts_are_saved_before_a_form_is_opened(self):
        with self.assertRaises(RuntimeError):
            with mock.patch.object(main, "build_apply_pool", side_effect=RuntimeError("boom")):
                self.run_main(test_mode=True, apply_discovery_in_test=True)
        self.assertEqual(len(self.store.load(TEST)), 1)

    def test_refusal_stops_without_forms_and_is_reported(self):
        FakeReader.refuse_detail = True
        self.assertEqual(self.run_main(test_mode=True, apply_discovery_in_test=True), 1)
        self.discovery.assert_not_called()

    def test_unread_page_is_not_remembered(self):
        FakeReader.details = {"1": "", "4": ""}
        self.run_main()
        self.assertEqual(self.rows["1"]["blockers"], ["page_not_read"])
        self.assertEqual(self.store.load(REAL), [])

    def test_track_without_facts_writes_nothing(self):
        candidate = raw_candidate()
        del candidate["tracks"]["support"]
        self.write("candidate_cv.json", candidate)
        self.run_main()
        self.writer.assert_not_called()
        self.assertEqual(self.store.load(REAL), [])

    def test_a_silent_model_or_a_refused_letter_leaves_no_draft(self):
        for effect in (ModelUnavailable("timeout"), lambda *args: a_letter(problems=["length"])):
            self.writer = mock.Mock(side_effect=effect)
            self.assertEqual(self.run_main(), 0)
            self.writer.assert_called_once()
            self.assertEqual(self.store.load(REAL), [])

    def test_a_model_elsewhere_gets_nothing(self):
        self.run_main(letter_model_url="http://example.com/v1")
        self.writer.assert_not_called()
        self.assertEqual(self.store.load(REAL), [])


if __name__ == "__main__":
    unittest.main()
