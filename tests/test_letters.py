"""Letters: no real data, no model and no network."""
import copy
import json
import unittest
from pathlib import Path
from unittest import mock

from core import letter_writer, local_model
from core.candidate import CandidateError, parse_candidate
from core.letter_writer import (
    Letter, advert_language, body_problems, clean_title, contact_person, learn_sentence, learn_terms, sentences, write_letter,
)
from core.letters import after_greeting, closing_paragraph, letter_parts
from core.local_model import BadAnswer, LocalModel, ModelUnavailable
from core.pdf import PdfPrinter, cv_html, letter_html

ROOT = Path(__file__).resolve().parents[1]


def raw_candidate():
    return json.loads((ROOT / "data" / "candidate_cv.example.json").read_text(encoding="utf-8"))


CANDIDATE = parse_candidate(raw_candidate())
VACANCY = {
    "title": "IT-Administrator (m/w/d) VMware", "company": "Beispiel AG", "link": "https://a/1",
    "description": "Wir suchen dich für unser Team. Die Aufgaben sind Support mit Citrix und Windows und 130 Anwender.",
}
GOOD = (
    "Störungen an Arbeitsplatzrechnern, Servern und im Netzwerk habe ich als Systemadministrator in einem Betrieb "
    "zwei Jahre lang behoben. Dabei habe ich Anwender direkt am Arbeitsplatz unterstützt und Lösungen verständlich erklärt.\n\n"
    "Mit Windows, Active Directory und Linux arbeite ich sicher. Ihre Anwender brauchen schnelle Hilfe bei Citrix. Genau "
    "diese Aufgabe übernehme ich gerne. Wiederkehrende Abläufe automatisiere ich mit Python, damit mehr Zeit für schwierige "
    "Fälle bleibt.\n\n"
    "Der Beispiel AG biete ich eine ruhige und strukturierte Arbeitsweise. Bei langer Fehlersuche bleibe ich am Problem, bis "
    "die Ursache gefunden ist, und halte die Lösung für das Team fest. Neue Systeme lerne ich schnell, weil ich mich gern "
    "selbst in Technik einarbeite. Technische Zusammenhänge erkläre ich Kolleginnen und Kollegen so, dass sie im Alltag "
    "ohne Umwege weiterkommen. So entsteht für Ihr Team ein Support, auf den sich die Anwender auch in hektischen Wochen "
    "stützen können. In neue Werkzeuge Ihres Hauses arbeite ich mich zügig ein."
)


def a_letter(**changes):
    return Letter(**{"body": GOOD, "learn": [], "language": "de", "attempts": 1, "problems": [], **changes})


class FakePrinter:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def save(self, document, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"%PDF-" + document.encode())
        return path


class FakeModel:
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def ask(self, system, user, schema, limit=0, temperature=0):
        self.asked.append((system, user))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def draft(body=GOOD, learn=()):
    return {"paragraphs": body.split("\n\n"), "learn": list(learn)}


class TestBodyChecks(unittest.TestCase):
    def problems(self, body, track="support", language="de", vacancy=VACANCY):
        return body_problems(body, CANDIDATE.facts_for(track), vacancy, CANDIDATE, track, language)

    def with_sentence(self, sentence):
        return self.problems(GOOD + " " + sentence)

    def test_good_body_passes(self):
        self.assertEqual(self.problems(GOOD), [])

    def test_inventions_are_found(self):
        for sentence in (
            "Ich arbeite mit Kubernetes.", "Ich administriere Citrix.", "Mit SAP bin ich vertraut, das hilft mir.",
            "Ich nutze MongoDB.", "Meine Erfahrung mit M365 bringe ich ein.", "Ich programmiere in C++.",
            "Ich habe 130 Anwender betreut.", "Ich habe fünf Server betreut.", "Ich habe Hunderte Tickets gelöst.",
            "Ich arbeite gern in Java-Projekten.", "Ich kenne Docker/Ansible.", "Ich habe Power BI genutzt.", "Ich kenne Postgresql.", "Ich schreibe auch php.",
        ):
            with self.subTest(sentence=sentence):
                self.assertRegex(" ".join(self.with_sentence(sentence)), "not in the facts")

    def test_forbidden_statements_are_found(self):
        for sentence in (
            "Ich bin zertifiziert.", "Meine langjährige Erfahrung hilft mir.", "Ich bin Experte.", "Ich spreche fließend Deutsch.",
            "Ich habe ein Team als Teamleiter geführt.", "Leider fehlt mir die Praxis.", "Ich habe keine praktische Erfahrung.",
            "Ich habe Grundkenntnisse in Linux.", "Mit großem Interesse bewerbe ich mich.", "Siehe [Firma].",
            "Als KI helfe ich.", "Mehr unter https://example.com.", "Sehr geehrte Damen und Herren.", "Mein Gehalt soll steigen.",
            "Ich beherrsche Linux.", "Das gehört zu meinen Kernkompetenzen.", "Ich habe fundierte Kenntnisse.",
            "Das liegt mir am Herzen.", "Ich freue mich, wenn du antwortest.", "Ich habe täglich mit Linux gearbeitet.", "Das gehört zu meinen täglichen Aufgaben.",
            "Ich habe einen Führerschein.", "Ich habe jahrelang Software entwickelt.", "I have extensive experience.",
        ):
            with self.subTest(sentence=sentence):
                self.assertNotEqual(self.with_sentence(sentence), [])

    def test_a_fact_is_not_moved_to_another_place_of_work(self):
        self.assertRegex(" ".join(self.with_sentence("Als Systemadministrator habe ich Linux betreut.")), "other fact")
        self.assertRegex(" ".join(self.with_sentence("Im Betrieb habe ich mit Python gearbeitet.")), "other fact")
        self.assertRegex(" ".join(self.with_sentence("Im Betrieb habe ich das Active Directory betreut.")), "other fact")
        self.assertRegex(" ".join(self.with_sentence("Im Betrieb habe ich Tickets gelöst.")), "other fact.*tickets")

    def test_years_are_never_connected_with_programming(self):
        self.assertRegex(" ".join(self.with_sentence("Zwei Jahre habe ich Software entwickelt.")), "programming")

    def test_the_own_title_may_contain_refused_words(self):
        vacancy = {**VACANCY, "title": "IT Expert (m/w/d)"}
        self.assertEqual(self.problems(GOOD + " Als IT Expert passe ich in Ihr Team.", vacancy=vacancy), [])

    def test_ordinary_words_are_not_refused(self):
        self.assertEqual(self.with_sentence("Server habe ich instand gehalten."), [])
        self.assertEqual(self.problems(GOOD + " Ich freue mich auf BEISPIEL."), [])

    def test_form(self):
        self.assertRegex(self.problems("Ich helfe.\n\nGerne.")[0], "length")
        self.assertRegex(" ".join(self.problems("\n\n".join([GOOD.replace(chr(10), " ")] * 3))), "length")
        self.assertRegex(" ".join(self.problems(GOOD.replace("\n\n", " "))), "paragraph")
        first, second, third = GOOD.split("\n\n")
        self.assertRegex(" ".join(self.problems(f"{first} {second}\n\n{third}")), "paragraph")
        short = "\n\n".join([first, second, " ".join(sentences(third)[:2])])
        self.assertTrue(90 <= len(short.split()) < 150)
        self.assertRegex(" ".join(self.problems(short)), "length")
        self.assertRegex(" ".join(self.with_sentence("Ich " + "sehr " * 33 + "gerne.")), "too long")
        self.assertRegex(" ".join(self.with_sentence("Ich komme — gerne.")), "dashes")
        repeated = GOOD.replace("Der Beispiel AG", "Zudem biete ich viel. Zudem bin ich ruhig. Zudem helfe ich. Der Beispiel AG")
        self.assertRegex(" ".join(self.problems(repeated)), "repeated")

    def test_a_sentence_after_the_station_belongs_to_it(self):
        first = GOOD.split("\n\n")[0]
        moved = GOOD.replace(first, first + " Dort habe ich Abläufe mit Python automatisiert.")
        self.assertTrue(any("other fact than admin: python" in p for p in self.problems(moved)))
        turned = GOOD.replace(first, first + " In eigenen Projekten automatisiere ich Abläufe mit Python.")
        self.assertFalse(any("other fact" in p for p in self.problems(turned)))
        later = GOOD.replace("\n\nMit Windows", " Wiederkehrende Abläufe automatisiere ich mit Python.\n\nMit Windows")
        self.assertTrue(any("other fact than admin" in p for p in self.problems(later)))

    def test_programming_track_does_not_know_the_support_facts(self):
        self.assertNotIn("admin", [f.id for f in CANDIDATE.facts_for("programming")])
        self.assertTrue(any("systemadministrator" in p or "number" in p for p in self.problems(GOOD, track="programming")))


class TestWriting(unittest.TestCase):
    CLEAN = {"invented": []}
    CORRECT = {"wrong": []}

    def write(self, model, track="support"):
        return write_letter(model, model, VACANCY, CANDIDATE, track)

    def test_good_draft_is_judged_and_returned(self):
        model = FakeModel(draft(learn=["Citrix", "Windows", "SAP"]), self.CLEAN, self.CORRECT)
        letter = self.write(model)
        self.assertEqual((letter.problems, letter.attempts, letter.learn), ([], 1, ["Citrix"]))
        self.assertEqual(len(model.asked), 3)

    def test_bad_draft_is_rewritten_with_the_reason(self):
        model = FakeModel(draft(GOOD + " Ich kenne Kubernetes."), draft(), self.CLEAN, self.CORRECT)
        letter = self.write(model)
        self.assertEqual((letter.problems, letter.attempts), ([], 2))
        self.assertIn("kubernetes", model.asked[1][1])

    def test_what_the_judge_finds_counts(self):
        found = {"invented": [{"sentence": 1, "reason": "x"}, {"sentence": 99, "reason": "y"}]}
        letter = self.write(FakeModel(*[draft(), found] * letter_writer.ATTEMPTS))
        self.assertEqual((letter.attempts, len(letter.problems)), (letter_writer.ATTEMPTS, 2))

    def test_a_judge_number_outside_the_text_is_not_a_clean_bill(self):
        found = {"invented": [{"sentence": 99, "reason": "y"}]}
        self.assertNotEqual(self.write(FakeModel(*[draft(), found] * letter_writer.ATTEMPTS)).problems, [])

    def test_failing_drafts_keep_their_problems(self):
        letter = self.write(FakeModel(*[draft(GOOD + " Ich kenne SAP.")] * letter_writer.ATTEMPTS))
        self.assertTrue(letter.problems)

    def test_unusable_answers_are_failed_attempts(self):
        for bad in (BadAnswer("x"), {}):
            letter = self.write(FakeModel(bad, draft(), self.CLEAN, self.CORRECT))
            self.assertEqual((letter.problems, letter.attempts), ([], 2))
            self.assertTrue(self.write(FakeModel(*[bad] * letter_writer.ATTEMPTS)).problems)
            # Nothing the judge did not answer for may be used.
            self.assertEqual(self.write(FakeModel(*[draft(), bad] * letter_writer.ATTEMPTS)).problems, ["not judged"])
            self.assertEqual(self.write(FakeModel(*[draft(), self.CLEAN, bad] * letter_writer.ATTEMPTS)).problems, ["grammar not checked"])

    def test_a_grammar_mistake_is_rewritten_with_the_reason(self):
        wrong = {"wrong": [{"sentence": 2, "correct": "Dabei habe ich Anwender am Arbeitsplatz unterstützt."}]}
        model = FakeModel(draft(), self.CLEAN, wrong, draft(), self.CLEAN, self.CORRECT)
        letter = self.write(model)
        self.assertEqual((letter.problems, letter.attempts), ([], 2))
        self.assertIn("grammar", model.asked[3][1])

    def test_a_correction_that_changes_nothing_and_a_wrong_number_do_not_count(self):
        same = {"wrong": [{"sentence": 2, "correct": "Dabei habe ich Anwender direkt am Arbeitsplatz unterstützt, und Lösungen verständlich erklärt!"},
                          {"sentence": 99, "correct": "x"}]}
        self.assertEqual(self.write(FakeModel(draft(), self.CLEAN, same)).problems, [])

    def test_a_missing_model_and_unknown_tracks_stop(self):
        for model in (FakeModel(ModelUnavailable("x")), FakeModel(draft(), ModelUnavailable("x"))):
            with self.assertRaises(ModelUnavailable):
                self.write(model)
        with self.assertRaises(ModelUnavailable):
            self.write(FakeModel(), track="other")

    def test_the_model_gets_no_contact_data(self):
        model = FakeModel(draft(), self.CLEAN, self.CORRECT)
        self.write(model)
        text = str(model.asked).lower()
        for value in CANDIDATE.person.values():
            self.assertNotIn(value.lower(), text)


class TestLearnTerms(unittest.TestCase):
    def terms(self, *terms, description="Wir nutzen Citrix, SAP HANA, REST, LLMs, 1st-Level-Support, Teamgeist, MDM Instanzen, Citrix-Troubleshooting, Microsoft Intune und VMware."):
        return learn_terms(terms, {"description": description}, CANDIDATE.facts_for("support"))

    def test_only_products_of_the_advert_that_are_new(self):
        self.assertEqual(self.terms("Citrix", "Kubernetes", "SAP HANA"), ["Citrix", "SAP HANA"])
        self.assertEqual(self.terms("Windows", "REST", "LLMs", "Teamgeist", "1st-Level-Support", "1st", "MDM Instanzen", "Citrix-Troubleshooting"), [])
        self.assertEqual(self.terms("Microsoft Intune"), ["Microsoft Intune"])
        self.assertEqual(self.terms("Citrix", "Citrix", "SAP HANA", "VMware"), ["Citrix", "SAP HANA"])
        self.assertEqual(self.terms("Citrix, SAP HANA, REST, LLMs, 1st"), [])

    def test_sentence(self):
        self.assertEqual(learn_sentence([], "de"), "")
        self.assertIn("Citrix und VMware", learn_sentence(["Citrix", "VMware"], "de"))


class TestParts(unittest.TestCase):
    def test_title_without_gender_marks(self):
        for title, wanted in (
            ("IT-Administrator (m/w/d)", "IT-Administrator"), ("IT Support (w/m/x) München", "IT Support München"),
            ("System Engineer (m|w|d)", "System Engineer"), ("Support (all genders) – 2 Jahre befristet", "Support – 2 Jahre befristet"),
            ("Entwickler (gn) C/C++", "Entwickler C/C++"), ("Administrator (Windows)", "Administrator (Windows)"),
            ("SPECIALIST (M/W/D)", "SPECIALIST"), ("Techniker m/w/d", "Techniker"),
        ):
            self.assertEqual(clean_title(title), wanted)

    def test_one_named_person_is_addressed(self):
        self.assertEqual(contact_person("Fragen an Frau Anna Muster."), ("Frau", "Muster"))
        self.assertEqual(contact_person("Herrn Dr. Muster"), ("Herr", "Muster"))
        self.assertIsNone(contact_person("Frau Muster oder Herr Beispiel"))
        self.assertIsNone(contact_person("Anna Muster"))
        self.assertIsNone(contact_person(""))

    def test_language_of_the_advert(self):
        self.assertEqual(advert_language("Wir suchen dich für die Arbeit mit der IT und dem Team"), "de")
        self.assertEqual(advert_language("You work with the team and our customers for the best result"), "en")

    def test_sentences_keep_abbreviations(self):
        self.assertEqual(len(sentences("Ich nutze z. B. Linux. Das hilft.")), 2)

    def test_salary_and_start_only_when_asked(self):
        values = {"salary_expectation": "36000", "earliest_start_date": "sofort"}
        self.assertEqual(closing_paragraph("Text", "de", values).count("."), 1)
        asked = closing_paragraph("Bitte Gehaltsvorstellung und Eintrittstermin nennen", "de", values)
        self.assertIn("36.000 Euro", asked)
        self.assertIn("ab sofort", asked)
        self.assertIn("EUR 36,000", closing_paragraph("Please state your salary expectation", "en", values))
        self.assertNotIn("Gehalt", closing_paragraph("Gehaltsvorstellung", "de", {"salary_expectation": ""}))

    def test_work_permit_only_when_the_profile_says_yes(self):
        for flag in (False, None, "yes", "true"):
            self.assertNotIn("Arbeitserlaubnis", closing_paragraph("Text", "de", {"unrestricted_work_permit": flag}))
        self.assertIn("uneingeschränkte Arbeitserlaubnis", closing_paragraph("Text", "de", {"unrestricted_work_permit": True}))
        self.assertIn("unrestricted work permit", closing_paragraph("Text", "en", {"unrestricted_work_permit": True}))

    def test_lower_case_after_the_german_greeting(self):
        for text, language, wanted in (
            ("Die Analyse", "de", "die Analyse"), ("Ich helfe", "de", "ich helfe"), ("Störungen löse ich", "de", "Störungen löse ich"),
            ("Sie suchen", "de", "Sie suchen"), ("Ihre Anwender", "de", "Ihre Anwender"), ("In my job", "en", "In my job"),
        ):
            self.assertEqual(after_greeting(text, language), wanted)
        parts = letter_parts(VACANCY, a_letter(body="Die Hilfe.\n\nDie Arbeit."), {})
        self.assertEqual(parts["paragraphs"][:2], ["die Hilfe.", "Die Arbeit."])

    def test_complete_letter(self):
        vacancy = {**VACANCY, "title": "IT <Admin> (m/w/d)", "description": "Ansprechpartnerin Frau Muster"}
        parts = letter_parts(vacancy, a_letter(learn=["Citrix"]), {})
        self.assertEqual((parts["greeting"], parts["subject"]), ("Sehr geehrte Frau Muster,", "Bewerbung als IT <Admin>"))
        self.assertIn("Citrix", parts["paragraphs"][-2])
        document = letter_html(CANDIDATE.person, **parts)
        self.assertIn("IT &lt;Admin&gt;", document)
        self.assertIn("Beispiel AG", document)


class TestCv(unittest.TestCase):
    def render(self, links=()):
        cv = CANDIDATE.data["cv"]
        return cv_html(CANDIDATE.person, {**cv["common"], **cv["tracks"]["support"]}, cv["projects"], "01.01.2026", links=links)

    def test_only_links_that_open_for_everybody_are_printed(self):
        self.assertNotIn("github.com", self.render())
        self.assertIn("github.com/example/notes", self.render(links={"https://github.com/example/notes"}))

    def test_empty_sections_are_left_out(self):
        self.assertNotIn("Weiteres", self.render())
        self.assertIn("Berufserfahrung", self.render())

    def test_pdf_is_made_without_network(self):
        import tempfile

        with tempfile.TemporaryDirectory() as directory, PdfPrinter() as printer:
            path = printer.save(self.render() + '<img src="http://127.0.0.1:9/x.png">', Path(directory) / "a" / "cv.pdf")
            self.assertEqual(path.read_bytes()[:5], b"%PDF-")
            self.assertEqual([p.name for p in path.parent.iterdir()], ["cv.pdf"])


class TestCandidate(unittest.TestCase):
    def test_wrong_files_stop(self):
        def broken(change):
            data = copy.deepcopy(raw_candidate())
            change(data)
            return data

        for change in (
            lambda d: d.pop("facts"), lambda d: d["facts"].append(dict(d["facts"][0])), lambda d: d["facts"][0].update(de=""),
            lambda d: d["tracks"]["support"].update(facts=["missing"]), lambda d: d["tracks"]["support"].update(facts=[]),
            lambda d: d.update(never=["("]), lambda d: d["person"].update(email=" "), lambda d: d["person"].pop("name"),
            lambda d: d["facts"][0].update(other=1), lambda d: d["facts"][0].update(anchor="("),
            lambda d: d["facts"][0].update(not_with="("),
        ):
            with self.assertRaises(CandidateError):
                parse_candidate(broken(change))


class TestLocalModel(unittest.TestCase):
    def test_only_this_computer(self):
        for url in ("http://example.com/v1", "https://api.example.com", "http://127.0.0.1.example.com", "file:///x", "https://127.0.0.1/v1", ""):
            with self.assertRaises(ModelUnavailable):
                LocalModel(url, "m")
        LocalModel("http://127.0.0.1:1234/v1", "m")

    def answer(self, content):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = content
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch.dict("os.environ", {"http_proxy": "http://example.com"}), mock.patch.object(local_model.urllib.request, "build_opener", return_value=opener) as build:
            result = LocalModel("http://127.0.0.1:1234/v1", "m").ask("s", "u", {})
        self.assertEqual(build.call_args.args[0].proxies, {})
        return result

    def wrap(self, text):
        return json.dumps({"choices": [{"message": {"content": text}}]}).encode()

    def test_answers(self):
        self.assertEqual(self.answer(self.wrap('<think>x</think>{"a": 1}')), {"a": 1})
        for content in (b"", b"{}", self.wrap("no json"), self.wrap("[1]"), self.wrap(None), b'{"choices": []}'):
            with self.assertRaises(BadAnswer):
                self.answer(content)

    def test_no_connection_is_not_a_bad_answer(self):
        with mock.patch.object(local_model.urllib.request, "build_opener") as build:
            build.return_value.open.side_effect = OSError("refused")
            with self.assertRaises(ModelUnavailable) as caught:
                LocalModel("http://127.0.0.1:1234/v1", "m").ask("s", "u", {})
        self.assertNotIsInstance(caught.exception, BadAnswer)


if __name__ == "__main__":
    unittest.main()
