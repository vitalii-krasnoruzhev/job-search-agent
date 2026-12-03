import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import HTTPServer
from pathlib import Path
from unittest import mock

from core.evaluation import Facts
from core.search_profiles import parse_profiles
from scripts import label
from scripts.collect_sample import choose

ROOT = Path(__file__).resolve().parents[1]
PROFILES = parse_profiles(json.loads((ROOT / "data" / "search_profiles.example.json").read_text(encoding="utf-8")))
FACTS = Facts(german="B2", english="A2", years=0, degree=True)


def job(number, title="IT Support", **changes):
    return dict(
        {"link": f"https://a/{number}", "title": title, "company": "Beispiel AG", "raw_location": "Augsburg", "section": "main",
         "description": "Berufseinsteiger willkommen. Windows, Active Directory.", "matches": [["support", "augsburg"]], "geo": []},
        **changes,
    )


class TestLabels(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "labels.json"
        self.jobs = [job(n) for n in range(3)]
        self.labels = label.Labels(self.jobs, self.path)

    def test_answers_survive_a_restart_and_can_be_taken_back(self):
        first = self.labels.state()["job"]["link"]
        self.labels.answer(first, "fit", "gut")
        self.labels.answer(first, "no", "doppelt")
        again = label.Labels(self.jobs, self.path)
        self.assertEqual((again.state()["done"], again.labels[0]["answer"]), (1, "fit"))
        self.assertNotEqual(again.state()["job"]["link"], first)
        again.back()
        self.assertEqual(label.Labels(self.jobs, self.path).state()["job"]["link"], first)

    def test_wrong_answers_are_refused(self):
        for link, answer in (("https://b/1", "fit"), ("https://a/1", "super")):
            with self.assertRaises(ValueError):
                self.labels.answer(link, answer, "")

    def test_page_never_receives_the_rules_opinion(self):
        self.assertEqual(
            set(self.labels.state()["job"]),
            {"link", "title", "company", "raw_location", "work_type", "contract", "published", "description"},
        )

    def test_server_accepts_only_its_own_page(self):
        server = HTTPServer(("127.0.0.1", 0), None)
        port = server.server_address[1]
        server.RequestHandlerClass = label.make_handler(self.labels, "secret", port)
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

        answer = json.dumps({"link": "https://a/1", "answer": "fit"}).encode()
        self.assertEqual(call("/"), 200)
        self.assertEqual(call("/", Host="evil.example"), 404)
        self.assertEqual(call("/answer", answer), 403)
        self.assertEqual(call("/answer", answer, **{"X-Token": "secret", "Host": "evil.example"}), 403)
        self.assertEqual(call("/answer", b"[]", **{"X-Token": "secret"}), 400)
        self.assertEqual(self.labels.labels, [])
        self.assertEqual(call("/answer", answer, **{"X-Token": "secret"}), 200)
        self.assertEqual(len(self.labels.labels), 1)


class TestPort(unittest.TestCase):
    def test_taken_port_gives_a_clear_message_and_opens_nothing(self):
        other = HTTPServer(("127.0.0.1", 0), None)
        self.addCleanup(other.server_close)
        with mock.patch.multiple(
            label, PORT=other.server_address[1], read=lambda path, default: {"jobs": [job(1)]}, Labels=mock.Mock()
        ), mock.patch.object(label.webbrowser, "open") as opened:
            with self.assertRaisesRegex(SystemExit, "another program"):
                label.serve()
        opened.assert_not_called()


class TestReport(unittest.TestCase):
    def test_lost_and_wrong_are_counted(self):
        rows = [(job(1), "fit"), (job(2, "Senior IT Support"), "fit"), (job(3), "no"), (job(4, "Koch"), "no")]
        result = label.report([{"job": j, "answer": a, "why": ""} for j, a in rows], PROFILES, FACTS)
        self.assertEqual((result["fits"], result["share"], len(result["lost"])), (2, 0.5, 1))
        self.assertEqual(len(result["wrong"]), 1)

    def test_no_wanted_vacancy_is_not_a_success(self):
        self.assertIsNone(label.report([], PROFILES, FACTS)["share"])

    def test_sample_holds_rejected_titles_and_every_place(self):
        jobs = [job(n) for n in range(40)] + [job(n, "Koch") for n in range(40, 80)]
        jobs += [job(n, matches=[["support", "munich"]]) for n in range(80, 85)]
        chosen = choose(jobs, PROFILES, 20)
        self.assertEqual(len({j["link"] for j in chosen}), 20)
        self.assertEqual(sum(j["title"] == "Koch" for j in chosen), 5)
        self.assertEqual(sum(j["matches"] == [["support", "munich"]] for j in chosen), 5)


if __name__ == "__main__":
    unittest.main()
