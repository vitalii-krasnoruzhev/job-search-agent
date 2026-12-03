"""The agent must not be able to send an application. Local pages only."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from playwright.sync_api import sync_playwright

from apply import apply_candidates, apply_discovery, form_fields, page_reading, uploads, wizard
from apply.auth_session_validation import _follow_apply_trigger
from apply.presubmit_checks import missing_required_fields, presubmit_problems
from apply.submission_guard import CLICK, MANUAL, WIZARD, SubmissionGuard, page_shows_confirmation
from core.store import Store

HOST = "https://www.stepstone.de"
VACANCY = f"{HOST}/stellenangebote--X--1-inline.html"


class BrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.pages = {}
        self.writes = []
        self.reads = []
        self.context = self.browser.new_context(service_workers="block")
        self.addCleanup(self.context.close)
        self.context.route("**/*", self.serve)

    def serve(self, route):
        """A fake site: nothing ever reaches the network."""
        request = route.request
        if request.method != "GET":
            self.writes.append(request.url)
            route.fulfill(status=200, content_type="text/html", body="<p>ok</p>")
            return
        path = request.url.split("?")[0]
        self.reads.append(path)
        route.fulfill(
            status=200,
            content_type="text/html; charset=utf-8",
            body=self.pages.get(path, "<p>leer</p>"),
        )

    def open(self, body, url=VACANCY):
        self.pages[url] = f"<html><body>{body}</body></html>"
        page = self.context.new_page()
        page.goto(url)
        return page


class TestNetworkGuard(BrowserTest):
    def fetch(self, page, url, body="{}"):
        return page.evaluate(
            "([u, b]) => fetch(u, {method: 'POST', body: b}).then(() => 'sent', () => 'blocked')",
            [url, body],
        )

    def test_click_mode_blocks_every_write(self):
        page = self.open("")
        guard = SubmissionGuard()
        guard.install(self.context)
        for path in ("/application/apply", "/graphql", "/anything"):
            self.assertEqual(self.fetch(page, HOST + path), "blocked")
        page.evaluate("navigator.sendBeacon('/beacon', 'x')")
        page.wait_for_timeout(200)
        self.assertEqual(self.writes, [])
        self.assertGreaterEqual(len(guard.blocked), 3)

    def test_native_form_post_is_blocked(self):
        page = self.open("<form method=post action='/application/go'><button>x</button></form>")
        guard = SubmissionGuard()
        guard.install(self.context)
        page.evaluate("document.forms[0].submit()")
        page.wait_for_timeout(300)
        self.assertEqual(self.writes, [])
        self.assertTrue(guard.blocked)

    def test_popup_is_guarded_too(self):
        page = self.open("<a id=a target=_blank href='/popup'>x</a>")
        self.pages[f"{HOST}/popup"] = "<script>fetch('/apply',{method:'POST'})</script>"
        SubmissionGuard().install(self.context)
        with page.expect_popup() as popup:
            page.click("#a")
        popup.value.wait_for_timeout(300)
        self.assertEqual(self.writes, [])

    def test_wizard_mode_passes_steps_and_uploads_but_not_submission(self):
        page = self.open("")
        guard = SubmissionGuard()
        guard.install(self.context)
        guard.mode = WIZARD
        self.assertEqual(self.fetch(page, f"{HOST}/application/step/2"), "sent")
        self.assertEqual(self.fetch(page, f"{HOST}/application/upload"), "sent")
        for path in ("/application/submit", "/api/sendApplication", "/application/complete"):
            self.assertEqual(self.fetch(page, HOST + path), "blocked", path)
        body = json.dumps({"operationName": "SubmitApplication"})
        self.assertEqual(self.fetch(page, f"{HOST}/graphql", body), "blocked")
        self.assertEqual(len(self.writes), 2)

    def test_manual_mode_is_the_only_one_that_sends(self):
        guard = SubmissionGuard()
        url = f"{HOST}/application/submit"
        self.assertEqual(
            {m: self._decide(guard, m, url) for m in (CLICK, WIZARD, MANUAL)},
            {CLICK: False, WIZARD: False, MANUAL: True},
        )

    def _decide(self, guard, mode, url):
        guard.mode = mode
        return guard.decide("POST", url)

    def test_logs_hold_no_query_or_body(self):
        page = self.open("")
        guard = SubmissionGuard()
        guard.install(self.context)
        self.fetch(page, f"{HOST}/x?email=geheim", "telefon=geheim")
        self.assertTrue(guard.blocked)
        self.assertNotIn("geheim", json.dumps(guard.blocked))


class TestButtons(BrowserTest):
    def click_next(self, body):
        page = self.open(f"<div id=r></div>{body}")
        result = wizard._click_next_button(page)
        return result, page.locator("#r").inner_text()

    def test_only_an_exact_next_button_is_clicked(self):
        hit = "onclick=\"document.querySelector('#r').textContent='hit'\""
        for label, clicked in (
            ("Weiter", True),
            ("Nächster Schritt", True),
            ("Weiter und bewerben", False),
            ("Weiterleiten", False),
            ("Fertig", False),
        ):
            with self.subTest(label=label):
                result, text = self.click_next(f"<button {hit}>{label}</button>")
                self.assertEqual((result[0], text == "hit"), (clicked, clicked))

    def test_visible_submit_button_stops_the_step_in_any_order(self):
        hit = "onclick=\"document.querySelector('#r').textContent='hit'\""
        next_button = f"<button {hit}>Weiter</button>"
        for final in ("Bewerbung abschicken", "Absenden", "Jetzt bewerben", "Bewerbung einreichen"):
            for body in (next_button + f"<button>{final}</button>", f"<button>{final}</button>" + next_button):
                with self.subTest(body=body):
                    result, text = self.click_next(body)
                    self.assertEqual((result, text), ((False, True, True), ""))

    def test_hidden_labels_cannot_disguise_a_submit_button(self):
        hit = "onclick=\"document.querySelector('#r').textContent='hit'\""
        for attributes, label in (("aria-label='Weiter'", "Absenden"), ("title='Absenden'", "Weiter")):
            result, text = self.click_next(f"<button {hit} {attributes}>{label}</button>")
            self.assertEqual((result[0], text), (False, ""))

    def test_two_next_buttons_are_ambiguous(self):
        self.assertFalse(self.click_next("<button>Weiter</button><button>Weiter</button>")[0][0])

    def open_click(self, body):
        page = self.open(f"<div id=r>0</div>{body}")
        node = page.locator("#b")
        result = apply_candidates._click_apply_candidate(page, {"node": node, "text": node.inner_text()})
        return result, page.locator("#r").inner_text()

    COUNT = "onclick=\"let r=document.querySelector('#r');r.textContent=+r.textContent+1\""

    def test_unclear_open_click_happens_once(self):
        result, count = self.open_click(f"<button id=b type=button {self.COUNT}>Ich bin interessiert</button>")
        self.assertEqual(count, "1")
        self.assertTrue(result[4]["button_clicked"])

    def test_one_click_apply_and_unknown_buttons_are_not_clicked(self):
        for label in ("Schnellbewerbung", "1-Klick-Bewerbung", "Schnell bewerben", "Weiter", "Absenden"):
            with self.subTest(label=label):
                result, count = self.open_click(f"<button id=b type=button {self.COUNT}>{label}</button>")
                self.assertEqual((result[3], count), ("apply_button_not_allowed", "0"))

    def test_form_submit_button_is_not_clicked(self):
        result, count = self.open_click(f"<form><button id=b type=submit {self.COUNT}>Jetzt bewerben</button></form>")
        self.assertEqual((result[3], count), ("apply_button_is_submit", "0"))

    def test_dangerous_links_are_not_followed(self):
        for href in ("/application/confirmation/success", "/application/submit", "javascript:send()"):
            with self.subTest(href=href):
                result, _ = self.open_click(f"<a id=b href='{href}'>Jetzt bewerben</a>")
                self.assertEqual((result[1], result[3]), ("", "apply_link_not_allowed"))

    def test_login_check_cannot_send(self):
        page = self.open("<button onclick=\"fetch('/apply',{method:'POST'})\">Jetzt bewerben</button>")
        self.assertEqual(_follow_apply_trigger(page, {"kind": "button"}, 2000), (False, ""))
        page = self.open("<button onclick=\"fetch('/apply',{method:'POST'})\">Schnell bewerben</button>")
        self.assertEqual(_follow_apply_trigger(page, {"kind": "button"}, 2000), (False, ""))
        self.assertEqual(self.writes, [])


class TestPresubmit(BrowserTest):
    def test_step_number_is_detected(self):
        for number in (1, 2, 3):
            page = self.open(f"<h2>Schritt {number} von 3</h2>")
            self.assertEqual(wizard._detect_wizard_step(page)[0], number)
        page = self.open("<p>Schritt 1 von 3</p><p>Schritt 2 von 3</p>")
        self.assertEqual(wizard._detect_wizard_step(page)[0], 0)
        page = self.open("<p>Schritt 1 von 3</p><p style='display:none'>Schritt 2 von 3</p>")
        self.assertEqual(wizard._detect_wizard_step(page)[0], 1)

    def test_every_kind_of_missing_answer_is_found(self):
        for body in (
            "<input required>",
            "<input aria-required=true>",
            "<label>Gehalt * <input></label>",
            "<select required><option value=''>-</option></select>",
            "<textarea required></textarea>",
            "<input type=radio name=q value=a><input type=radio name=q value=b>",
            "<input type=checkbox required>",
            "<input type=file required style='display:none'>",
            "<input value=x aria-invalid=true>",
            "<div role=radiogroup aria-label=Frage>Ja Nein</div>",
            "<div role=combobox aria-required=true>wählen</div>",
        ):
            with self.subTest(body=body):
                self.assertEqual(len(missing_required_fields(self.open(body))), 1)

    def test_complete_and_hidden_fields_are_fine(self):
        page = self.open(
            "<input required value=x><input><input type=radio name=q checked>"
            "<input type=checkbox required checked><div style='display:none'><input required></div>"
        )
        self.assertEqual(missing_required_fields(page), [])

    def test_unreadable_form_is_a_problem(self):
        page = self.open("")
        page.close()
        self.assertEqual(missing_required_fields(page), ["form_could_not_be_checked"])

    def test_cv_and_letter_must_be_proven(self):
        page = self.open("")
        self.assertEqual(presubmit_problems(page, "already_attached", "uploaded"), [])
        for cv, letter in (("", "uploaded"), ("missing_config", "uploaded"), ("uploaded", "upload_not_proven"), ("uploaded", "slot_not_found")):
            self.assertEqual(len(presubmit_problems(page, cv, letter)), 1)

    def test_missing_cv_is_not_taken_for_an_attached_one(self):
        for text in ("Kein Lebenslauf vorhanden", "Lebenslauf fehlt", "Lebenslauf"):
            page = self.open(f"<div class='upload-box'>{text}</div>")
            self.assertEqual(uploads._detect_attached_cv(page, text)[0], False, text)
        page = self.open("<p>Lebenslauf.pdf Hochgeladen am 01.12.2026</p>")
        self.assertTrue(uploads._detect_attached_cv(page, "Lebenslauf.pdf Hochgeladen am 01.12.2026")[0])

    def test_upload_is_checked_in_the_input(self):
        file = self.dir / "Anschreiben_1.docx"
        file.write_bytes(b"x")
        page = self.open("<input type=file id=f>")
        self.assertFalse(uploads._upload_is_proven(page, page.locator("#f"), str(file)))
        page.locator("#f").set_input_files(str(file))
        self.assertTrue(uploads._upload_is_proven(page, page.locator("#f"), str(file)))

    def test_confirmation_is_recognized(self):
        self.assertTrue(page_shows_confirmation(self.open("", f"{HOST}/application/confirmation/success")))
        self.assertTrue(page_shows_confirmation(self.open("Vielen Dank für deine Bewerbung!")))
        self.assertFalse(page_shows_confirmation(self.open("Jetzt bewerben")))


WIZARD_HTML = """
<style>.s{display:none}.s.on{display:block}</style>
<div class="s on" id=s1><h2>Schritt 1 von 3</h2><p>Wie lauten deine Kontaktdaten?</p>
<label for=fn>Vorname *</label><input id=fn name=firstName required>
<button type=button onclick="go(2)">Weiter</button></div>
<div class=s id=s2><h2>Schritt 2 von 3</h2><p>Lebenslauf.pdf Hochgeladen am 01.12.2026</p>
<button type=button onclick="go(3)">Weiter</button></div>
<div class=s id=s3><h2>Schritt 3 von 3</h2><p>Willst du zusatzliche dokumente mitschicken</p>
<label for=doc>Anschreiben</label><input type=file id=doc name=coverLetter>%s
<button type=button onclick="fetch('/application/final',{method:'POST'})">Bewerbung abschicken</button></div>
<script>function go(n){for(const e of document.querySelectorAll('.s'))e.classList.toggle('on',e.id=='s'+n)}</script>
"""


class TestWizard(BrowserTest):
    def run_wizard(self, extra="", letter=True):
        page = self.open(WIZARD_HTML % extra)
        path = self.dir / "Anschreiben_1.docx"
        path.write_bytes(b"x")
        fields = page_reading._extract_form_fields(page)
        for field in fields:
            field["field_kind"] = form_fields._detect_field_kind(field)
        entry = {"notes": [], "skip_reason": "", "wizard_stop_reason": ""}
        wizard._handle_stepstone_wizard(
            page, entry, None, fields, page_reading._get_page_text(page),
            {"first_name": "Max"}, "", str(path) if letter else "", False,
        )
        self.assertEqual(self.writes, [])
        return entry

    def test_complete_form_stops_ready_before_the_last_button(self):
        entry = self.run_wizard()
        self.assertEqual(entry["wizard_final_state"], "pre_submit_ready", entry)
        self.assertEqual((entry["cv_status"], entry["cover_letter_status"]), ("already_attached", "uploaded"))

    def test_unanswered_question_is_not_ready(self):
        entry = self.run_wizard("<label for=q>Deutschkenntnisse *</label><input id=q>")
        self.assertEqual((entry["wizard_final_state"], entry["skip_reason"]), ("", "needs_user_input"))
        self.assertEqual(entry["presubmit_problems"], ["required:Deutschkenntnisse *"])

    def test_missing_letter_is_not_ready(self):
        self.assertEqual(self.run_wizard(letter=False)["wizard_final_state"], "")


class TestWholeRun(BrowserTest):
    """run_apply_discovery against the fake site, with a real browser."""

    def blocked_after_restart(self):
        with Store(self.dir / "h.sqlite3") as store:
            return store.blocked_links()

    def run_agent(self, pages):
        self.pages.update(pages)
        items = [
            {
                "score": 9,
                "vacancy": {"title": "Support", "company": "Beispiel AG", "link": link, "cover_letter_path": ""},
            }
            for link in (VACANCY, f"{HOST}/stellenangebote--Y--2-inline.html")
        ]
        self.ledger = Store(self.dir / "h.sqlite3", create=True)
        self.addCleanup(self.ledger.close)
        original = apply_discovery.sync_playwright
        test = self

        class FakeBrowser:
            def new_context(self, **kwargs):
                return test.context

            def close(self):
                pass

        class FakePlaywright:
            def __enter__(self):
                fake = mock.Mock()
                fake.chromium.launch.return_value = FakeBrowser()
                return fake

            def __exit__(self, *args):
                return False

        self.assertIsNotNone(original)
        settings = {
            "supported_apply_flows": ["stepstone_single_apply"],
            "apply_discovery_scan_limit": 5,
            "apply_discovery_target_matches": 5,
            "auto_bootstrap_if_profile_invalid": False,
            "apply_follow_external_links": False,
        }
        with mock.patch.object(apply_discovery, "sync_playwright", FakePlaywright):
            return apply_discovery.run_apply_discovery(
                items, settings, self.dir / "diagnostics.json", self.ledger
            )

    def test_one_click_post_is_blocked_and_not_repeated(self):
        button = (
            "<html><body><h1>Support</h1><button type=button data-testid='harmonised-apply-button' "
            "onclick=\"fetch('/application/oneclick',{method:'POST'})\">Ich bin interessiert</button></body></html>"
        )
        results = self.run_agent({VACANCY: button})
        self.assertEqual(self.writes, [])
        self.assertEqual(len(results[0]["submission_requests_blocked"]), 1)
        self.assertFalse(results[0]["final_submit_attempted"])
        self.assertEqual(self.blocked_after_restart(), set())

    def test_confirmation_after_click_is_recorded_and_stops_the_run(self):
        link = f"{HOST}/application/confirm-page"
        page = (
            "<html><body><h1>Support</h1><button type=button data-testid='harmonised-apply-button' "
            f"onclick=\"location.href='{link}'\">Ich bin interessiert</button></body></html>"
        )
        results = self.run_agent(
            {VACANCY: page, link: "<html><body>Vielen Dank für deine Bewerbung!</body></html>"}
        )
        self.assertTrue(results[0]["final_submit_attempted"])
        self.assertEqual(len(results), 1)
        self.assertEqual(self.blocked_after_restart(), {VACANCY})
        self.assertTrue((self.dir / "diagnostics.json").exists())

    def test_second_button_is_not_tried_after_an_unclear_click(self):
        button = "<button type=button onclick=\"fetch('/ping')\">Jetzt bewerben</button>"
        results = self.run_agent({VACANCY: f"<html><body>{button}{button}</body></html>"})
        self.assertEqual(results[0]["candidate_count_found"], 2)
        self.assertEqual(self.reads.count(f"{HOST}/ping"), 1)

    def test_crash_after_the_click_keeps_the_vacancy_blocked(self):
        page = "<html><body><button type=button data-testid='harmonised-apply-button'>Ich bin interessiert</button></body></html>"
        with mock.patch.object(apply_discovery, "_click_apply_candidate", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.run_agent({VACANCY: page})
        self.assertEqual(self.blocked_after_restart(), {VACANCY})


if __name__ == "__main__":
    unittest.main()
