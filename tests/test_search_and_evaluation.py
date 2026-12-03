"""Search profiles, page reading, places, remote work and scoring. Invented data only."""
import copy
import json
import unittest
from datetime import date
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError

from core.evaluation import (
    APPLY,
    REJECT,
    REVIEW,
    Facts,
    best_judgement,
    judge,
    required_language,
    required_years,
    title_matches,
)
from core.geo import HYBRID, ONSITE, REMOTE_FULL, REMOTE_LIKELY, distance_km, in_area, work_mode
from core.search_profiles import ProfileError, build_queries, build_url, parse_profiles, slug
from parsers.stepstone import SiteRefused, apply_detail, check_refused, collect, parse_search, vacancy_link

ROOT = Path(__file__).resolve().parents[1]
DATA = json.loads((ROOT / "data" / "search_profiles.example.json").read_text(encoding="utf-8"))
PROFILES = parse_profiles(DATA)
SUPPORT, PROGRAMMING = PROFILES.tracks["support"], PROFILES.tracks["programming"]
AUGSBURG, REMOTE = PROFILES.areas["augsburg"], PROFILES.areas["remote"]
FACTS = Facts(german="B2", english="A2", years=0, degree=True)
TODAY = date(2026, 12, 1)
LINK = "https://www.stepstone.de/stellenangebote--X-Augsburg-Beispiel-AG--1-inline.html"
GOOD = (
    "Wir suchen Verstärkung und freuen uns auf Berufseinsteiger. Sie betreuen Windows Clients, "
    "Active Directory und Microsoft 365. Sie arbeiten mit einem Ticketsystem. Gute Deutschkenntnisse."
)


def job(**changes):
    base = {
        "title": "IT Support Mitarbeiter (m/w/d)",
        "company": "Beispiel AG",
        "link": LINK,
        "raw_location": "Augsburg",
        "section": "main",
        "description": GOOD,
        "published": "2026-11-28",
        "labels": [],
        "matches": [["support", "augsburg"]],
        "geo": [],
    }
    base.update(changes)
    return base


class TestProfiles(unittest.TestCase):
    def broken(self, change):
        data = copy.deepcopy(DATA)
        change(data)
        with self.assertRaises(ProfileError):
            parse_profiles(data)

    def test_wrong_profiles_are_refused(self):
        for change in (
            lambda d: d.pop("tracks"),
            lambda d: d.update(tracks=[]),
            lambda d: d.update(pages=0),
            lambda d: d.update(pause_seconds=0),
            lambda d: d.update(max_age_days=5),
            lambda d: d["tracks"][0].update(keywords=[]),
            lambda d: d["tracks"][0].update(areas=["nowhere"]),
            lambda d: d["tracks"][0].update(title_include=["("]),
            lambda d: d["tracks"].append(d["tracks"][0]),
            lambda d: d["areas"][0].update(latitude=0),
            lambda d: d["areas"][0].update(kind="moon"),
        ):
            self.broken(change)

    def test_addresses_use_only_filters_that_work(self):
        local = build_url("IT Support", AUGSBURG, 2, 7, True)
        self.assertEqual(
            local, "https://www.stepstone.de/jobs/it-support/in-augsburg?radius=25&am=INTERNAL&ag=age_7&page=2"
        )
        remote = build_url("C++ 100% Büro", REMOTE, 1, 0, False)
        self.assertEqual(remote, "https://www.stepstone.de/jobs/c-100-buero/in-home-office")
        self.assertEqual(slug("München"), "muenchen")

    def test_limit_keeps_every_track_and_area(self):
        data = copy.deepcopy(DATA)
        data["max_queries"] = 6
        queries = build_queries(parse_profiles(data))
        self.assertEqual((len(queries), len({(q.track, q.area) for q in queries})), (6, 6))

    def test_first_pages_come_before_second_pages(self):
        pages = [q.page for q in build_queries(PROFILES)]
        self.assertEqual(pages, sorted(pages))


def result_page(items):
    return f'<script>x = {{"selectedFilters":{{}},"items":{json.dumps(items)},"z":1}}</script>'


def item(number=1, **changes):
    base = {
        "harmonisedId": "a", "id": number, "title": f"IT  Support {number}", "companyName": "Beispiel AG",
        "url": f"https://www.stepstone.de/stellenangebote--X--{number}-inline.html?rltr=1", "location": "Augsburg",
        "section": "main", "datePosted": "2026-11-28T01:00:00Z", "labels": [{"type": "QUICK_APPLY"}],
        "textSnippet": "Text", "jobBenefitsHtml": "<ul><li>Homeoffice</li></ul>", "isAnonymous": False,
    }
    base.update(changes)
    return base


class TestPages(unittest.TestCase):
    def test_cards_are_read_with_clean_links(self):
        (found,) = parse_search(result_page([item()]))
        self.assertEqual(found["link"], "https://www.stepstone.de/stellenangebote--X--1-inline.html")
        self.assertEqual((found["title"], found["company"]), ("IT Support 1", "Beispiel AG"))
        self.assertEqual((found["published"], found["labels"]), ("2026-11-28", ["QUICK_APPLY"]))

    def test_unreadable_page_is_not_an_empty_result(self):
        for page in ("", "<html></html>", '"items":[{"harmonisedId":'):
            self.assertIsNone(parse_search(page))

    def test_foreign_links_and_anonymous_companies(self):
        self.assertEqual(parse_search(result_page([item(url="https://evil.de/stellenangebote--X--1-inline.html")])), [])
        self.assertEqual(vacancy_link("https://www.stepstone.de.evil.de/stellenangebote--X--1-inline.html"), "")
        self.assertEqual(vacancy_link("http://www.stepstone.de/stellenangebote--X--1-inline.html"), "")
        self.assertEqual(parse_search(result_page([item(isAnonymous=True)]))[0]["company"], "")

    def test_detail_reads_advert_place_and_remote(self):
        posting = {
            "@type": "JobPosting", "jobLocation": [{"geo": {"latitude": 48.4, "longitude": 10.9}}, {}],
            "description": "<p>Aus LD</p>", "hiringOrganization": {"name": "LD AG"}, "jobLocationType": "TELECOMMUTE",
        }
        found = apply_detail(job(description="", company=""), {"ld": ["kaputt", json.dumps(posting)], "description": ""})
        self.assertEqual((found["description"], found["company"], found["geo"]), ("Aus LD", "LD AG", [(48.4, 10.9)]))
        self.assertEqual(found["work_mode"], REMOTE_FULL)
        nothing = apply_detail(job(description=""), {"ld": [], "description": ""})
        self.assertEqual(nothing["description"], "")

    def test_home_office_label_of_the_card_is_kept(self):
        found = apply_detail(job(card_location="Berlin, Home-Office"), {"location": "Berlin", "description": "Text"})
        self.assertEqual(found["work_mode"], REMOTE_LIKELY)

    def test_refusal_stops(self):
        for status, title in ((403, ""), (429, ""), (410, "Access Denied"), (200, "Access Denied"), (200, "Captcha")):
            with self.subTest(status=status), self.assertRaises(SiteRefused):
                check_refused(status, title)
        check_refused(200, "IT Support: 5 Jobs")
        check_refused(410, "Diese Stelle ist nicht mehr verfügbar")

    class FakeReader:
        def __init__(self, answers):
            self.answers, self.opened = list(answers), []

        def search(self, url):
            self.opened.append(url)
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    def collect(self, answers, count):
        reader = self.FakeReader(answers)
        jobs, problems = collect(reader, build_queries(PROFILES)[:count], log=lambda text: None)
        return jobs, problems, reader

    def page(self, *numbers, section="main"):
        return parse_search(result_page([item(n, section=section) for n in numbers]))

    def test_vacancy_found_twice_keeps_both_places(self):
        jobs, _, _ = self.collect([self.page(1), self.page(1, 2)], 2)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0]["matches"], [["support", "augsburg"], ["support", "munich"]])

    def test_similar_results_are_ignored(self):
        self.assertEqual(self.collect([self.page(1, section="semantic")], 1)[0], [])

    def test_failed_pages_are_reported_and_refusal_is_not_swallowed(self):
        jobs, problems, _ = self.collect([None, PlaywrightError("timeout"), self.page(3)], 3)
        self.assertEqual((len(jobs), len(problems)), (1, 2))
        with self.assertRaises(SiteRefused):
            self.collect([self.page(1), SiteRefused("403"), self.page(2)], 3)

    def test_short_page_ends_its_own_lane_only(self):
        data = copy.deepcopy(DATA)
        data["tracks"] = data["tracks"][:1]
        data["tracks"][0].update(keywords=["IT Support"], areas=["augsburg", "munich"])
        queries = build_queries(parse_profiles(data))
        reader = self.FakeReader([self.page(1), self.page(*range(1, 26)), self.page(30)])
        collect(reader, queries, log=lambda text: None)
        self.assertEqual([u.split("in-")[1][:7] for u in reader.opened], ["augsbur", "muenche", "muenche"])


class TestPlaces(unittest.TestCase):
    def test_distance(self):
        self.assertAlmostEqual(distance_km(48.3705, 10.8978, 48.1372, 11.5755), 56, delta=2)

    def test_towns_near_augsburg_need_no_list(self):
        friedberg, berlin = [(48.355, 10.98)], [(52.52, 13.40)]
        self.assertTrue(in_area(job(geo=friedberg, raw_location="Friedberg"), AUGSBURG)[0])
        self.assertIs(in_area(job(geo=berlin), AUGSBURG)[0], False)
        self.assertTrue(in_area(job(geo=berlin + friedberg), AUGSBURG)[0])
        self.assertIsNone(in_area(job(section="semantic"), AUGSBURG)[0])

    def test_partial_home_office_is_never_remote(self):
        for text in (
            "Homeoffice möglich", "2 Tage Homeoffice pro Woche", "bis zu 3 Tage mobiles Arbeiten", "Hybrides Arbeiten",
            "bis zu 100 % Homeoffice möglich", "bis zu 60 % Homeoffice", "Support für Remote-Standorte",
            "Hybrid, nach der Einarbeitung 100 % remote im Einzelfall, 2 Tage Homeoffice",
        ):
            with self.subTest(text=text):
                self.assertNotEqual(work_mode(job(description=text)), ONSITE)
                expected = REMOTE_LIKELY if "Einzelfall" in text else HYBRID
                self.assertEqual(work_mode(job(description=text)), expected)

    def test_full_remote_and_onsite(self):
        for text in ("100 % remote", "100% Remote-Arbeit", "Full-Remote", "vollständig remote", "ausschließlich im Homeoffice", "remote only"):
            with self.subTest(text=text):
                self.assertEqual(work_mode(job(description=text)), REMOTE_FULL)
        for text in ("Arbeit vor Ort", "kein Homeoffice möglich", "kein Remote"):
            with self.subTest(text=text):
                self.assertEqual(work_mode(job(description=text)), ONSITE)

    def test_home_office_place_is_only_likely(self):
        likely = job(description="Aufgaben", raw_location="bundesweit, Home-Office")
        self.assertEqual(work_mode(likely), REMOTE_LIKELY)
        self.assertIsNone(in_area(likely, REMOTE)[0])
        self.assertIs(in_area(job(description="Homeoffice möglich"), REMOTE)[0], False)
        labeled = job(description="Homeoffice möglich, 2 Tage Homeoffice", raw_location="bundesweit, Home-Office")
        self.assertIsNone(in_area(labeled, REMOTE)[0])
        self.assertEqual(work_mode(job(title="Support Engineer – Konstanz oder remote")), REMOTE_LIKELY)

    def test_invisible_characters_do_not_hide_words(self):
        self.assertEqual(work_mode(job(description="2 Tage Home\u00adoffice")), HYBRID)
        self.assertEqual(title_matches("DevOps Administrator\u200b (m/w/d)", SUPPORT, PROFILES), "")


class TestRequirements(unittest.TestCase):
    def test_years(self):
        for text, years in (
            ("mindestens 3 jahre berufserfahrung", 3), ("3+ jahre erfahrung", 3), ("2 bis 4 jahre berufserfahrung", 2),
            ("5 years of experience", 5), ("erfahrung von mindestens 2 jahren", 2), ("mehrjährige berufserfahrung", 3),
            ("seit 30 jahren am markt, erfahrung zählt", 0), ("seit 25 jahren erfahrung im markt", 0), ("erste berufserfahrung", 0), ("", 0),
        ):
            with self.subTest(text=text):
                self.assertEqual(required_years(text), years)

    def test_languages(self):
        for text, level in (
            ("sehr gute deutschkenntnisse", "C1"), ("gute deutschkenntnisse", "B2"), ("deutsch als muttersprache", "C2"),
            ("deutsch b2", "B2"), ("deutsch mindestens c1", "C1"), ("verhandlungssichere deutschkenntnisse", "C1"),
            ("wir suchen deutschkenntnisse", ""), ("", ""),
        ):
            with self.subTest(text=text):
                self.assertEqual(required_language(text, r"deutsch|german"), level)
        for text, german, english in (
            ("sehr gute deutsch und englischkenntnisse", "C1", "C1"),
            ("sehr gute deutsch und gute englischkenntnisse in wort und schrift", "C1", "B2"),
            ("sehr gute deutschkenntnisse (mind. c1) sowie gute englischkenntnisse (b1/b2)", "C1", "B1"),
            ("deutsch (level b2 oder höher) und englischkenntnisse (level b1)", "B2", "B1"),
            ("deutsch (muttersprache) und englisch (verhandlungssicher)", "C2", "C1"),
            ("sehr gute deutschkenntnisse, gute englischkenntnisse sind von vorteil", "C1", ""),
            ("fluent english required; german is a plus", "", "C1"),
            ("native level (c2) german and fluent english", "C2", "C1"),
            ("deutsch sicher, englisch gut", "C1", "B2"),
        ):
            with self.subTest(text=text):
                self.assertEqual(required_language(text, r"deutsch(?!land)|german(?!y)"), german)
                self.assertEqual(required_language(text, r"englisch|english"), english)
        both = "gute deutschkenntnisse. sehr gute englischkenntnisse"
        self.assertEqual(required_language(both, r"englisch|english"), "C1")
        self.assertEqual(required_language(both, r"deutsch|german"), "B2")


class TestTitles(unittest.TestCase):
    def fits(self, title, track):
        return title_matches(title, track, PROFILES) == ""

    def test_titles_the_old_filter_lost(self):
        for title in ("Microsoft 365 Administrator (m/w/d)", "Fachinformatiker Systemintegration (m/w/d)", "(Junior) Technical Support (m/w/d) - CAD Software", "IT-Administrator*in im First-Level-Support", "Helpdesk-Mitarbeiter", "Netzwerk- und Firewall-Administrator", "ERP-Systembetreuer/in", "IT-Servicetechniker (m/w/d)", "IT-Systemtechniker", "Onsite Techniker IT", "IT-Systemkaufmann / Fachinformatiker"):
            with self.subTest(title=title):
                self.assertTrue(self.fits(title, SUPPORT))
        for title in ("Junior Software Developer - (m/w/d)", "Python Entwickler (m/w/d)", "Full-Stack Developer (m/w/d)", "Fachinformatiker Anwendungsentwicklung", "(Junior) DevOps Engineer"):
            with self.subTest(title=title):
                self.assertTrue(self.fits(title, PROGRAMMING))

    def test_wrong_levels_and_jobs_are_excluded(self):
        for title in ("Senior Python Entwickler", "Teamleiter IT-Support", "IT Lead", "Head of IT Support", "Solution Architect Python", "Werkstudent IT Support", "Praktikum IT Support", "Ausbildung Fachinformatiker", "Working Student IT", "AI Developer Intern", "Teamlead IT Support", "Managing Consultant IT Support", "Freelance Python Developer", "Dozent für Python"):
            with self.subTest(title=title):
                self.assertFalse(self.fits(title, SUPPORT) or self.fits(title, PROGRAMMING))
        self.assertFalse(self.fits("Mechatroniker Servicetechniker", SUPPORT))
        self.assertFalse(self.fits("SPS-Programmierer (m/w/d)", PROGRAMMING))


class TestJudgement(unittest.TestCase):
    def judge(self, area=AUGSBURG, facts=FACTS, track=SUPPORT, **changes):
        return judge(job(**changes), track, area, PROFILES, facts, TODAY)

    def test_good_vacancy_is_applied_to_and_explained(self):
        result = self.judge()
        self.assertEqual(result.verdict, APPLY, result)
        self.assertEqual(sum(int(r.split()[0]) for r in result.reasons), result.score)

    def test_hard_blockers(self):
        for changes, blocker in (
            ({"description": ""}, "description_missing"),
            ({"company": ""}, "company_unknown"),
            ({"title": "Senior IT Support"}, "title_excluded:senior"),
            ({"title": "Koch"}, "title_not_for_this_track"),
            ({"geo": [(52.52, 13.40)]}, "distance_km:"),
            ({"description": GOOD + " Mindestens 5 Jahre Berufserfahrung."}, "experience_years:5"),
        ):
            with self.subTest(blocker=blocker):
                result = self.judge(**changes)
                self.assertEqual(result.verdict, REJECT)
                self.assertTrue(result.blockers[0].startswith(blocker), result.blockers)

    def test_unknown_place_goes_to_a_person_even_with_a_high_score(self):
        self.assertEqual(self.judge(section="semantic").verdict, REVIEW)
        likely = self.judge(area=REMOTE, raw_location="bundesweit, Home-Office")
        self.assertEqual((likely.verdict, likely.questions), (REVIEW, ["remote_not_confirmed"]))

    def test_stricter_requirements_cost_points(self):
        base = self.judge().score
        for text in ("Deutsch C1.", "Deutsch als Muttersprache.", "Mindestens 3 Jahre Berufserfahrung.", "Verhandlungssicheres Englisch."):
            with self.subTest(text=text):
                self.assertLess(self.judge(description=f"{GOOD.replace('Gute Deutschkenntnisse.', '')} {text}").score, base)

    def test_unknown_facts_become_questions_and_known_ones_count(self):
        text = GOOD + " Führerschein Klasse B."
        self.assertEqual(self.judge(description=text).questions, ["driver_license"])
        without = Facts(german="B2", english="A2", years=0, degree=True, driver_license=False)
        self.assertEqual(self.judge(description=text, facts=without).blockers, ["driver_license_needed"])
        boat = self.judge(description=GOOD + " Wir sponsern Deinen Bootsführerschein.", facts=without)
        self.assertEqual(boat.verdict, APPLY)
        wished = GOOD + " Führerschein Klasse B von Vorteil."
        self.assertEqual(self.judge(description=wished, facts=without).verdict, APPLY)
        home = Facts(german="B2", english="A2", years=0, degree=True, night_shifts=False)
        shifts = GOOD + " Arbeit im Schichtdienst."
        self.assertLess(self.judge(description=shifts, facts=home).score, self.judge(description=shifts).score)
        owner = Facts(german="B2", english="A2", years=0, degree=True, driver_license=True)
        self.assertEqual(self.judge(description=text, facts=owner).questions, [])

    def test_wishes_of_the_candidate_count(self):
        open_minded = Facts(german="B2", english="B1", years=2.5, degree=True, max_years=5, tolerated_german_gap=1)
        c1 = GOOD.replace("Gute", "Sehr gute")
        self.assertEqual(self.judge(description=c1, facts=open_minded).verdict, APPLY)
        self.assertLess(self.judge(description=c1).score, self.judge(description=c1, facts=open_minded).score)
        for years, verdict in ((3, APPLY), (5, APPLY), (6, REJECT)):
            with self.subTest(years=years):
                text = f"{GOOD} Mindestens {years} Jahre Berufserfahrung."
                self.assertEqual(self.judge(description=text, facts=open_minded).verdict, verdict)

    def test_old_and_unreadable_dates_do_not_break(self):
        for published in ("", "bald", "2025-01-01", "2027-01-01"):
            with self.subTest(published=published):
                self.assertNotIn("+1 published this week", self.judge(published=published).reasons)

    def test_vacancy_found_by_the_other_search_is_judged_by_its_own_track(self):
        result = best_judgement(job(matches=[["programming", "augsburg"]]), PROFILES, FACTS, TODAY)
        self.assertEqual((result.verdict, result.track), (APPLY, "support"))

    def test_best_match_wins(self):
        remote = job(matches=[["support", "remote"], ["support", "augsburg"]])
        self.assertEqual(best_judgement(remote, PROFILES, FACTS, TODAY).area, "augsburg")


if __name__ == "__main__":
    unittest.main()
