"""Keeps the agent from sending an application.

Two independent layers: an allowlist of button texts, and a network guard that
stops requests which could carry an application.
"""
import re
from contextlib import contextmanager
from urllib.parse import urlparse

OPEN_APPLY_TEXTS = {
    "ich bin interessiert",
    "jetzt bewerben",
    "bewerben",
    "zur bewerbung",
    "bewerbung starten",
    "bewerbung fortsetzen",
    "zum bewerbungsformular",
    "apply",
    "apply now",
}
NEXT_TEXTS = {"weiter", "nächster schritt", "next", "continue"}
FINAL_TOKENS = (
    "abschicken",
    "absenden",
    "senden",
    "einreichen",
    "bewerbung abschließen",
    "jetzt bewerben",
    "submit",
    "send application",
)
SUBMISSION_PATTERN = re.compile(
    r"submit|send|complete|finish|finali[sz]e|absenden|abschicken|einreichen", re.IGNORECASE
)
CONFIRMATION_PATTERN = re.compile(r"/confirmation(?:/|$)|/success(?:/|$)", re.IGNORECASE)
CONFIRMATION_TEXTS = (
    "bewerbung erfolgreich",
    "erfolgreich abgeschickt",
    "erfolgreich beworben",
    "bewerbung wurde gesendet",
    "bewerbung wurde versendet",
    "danke für deine bewerbung",
    "vielen dank für deine bewerbung",
    "vielen dank für ihre bewerbung",
    "thank you for your application",
    "application submitted",
)

CLICK, WIZARD, MANUAL = "click", "wizard", "manual"


def normalize(text):
    return " ".join((text or "").split()).strip(" .!›>»→").lower()


def node_texts(node, timeout_ms=1000):
    """Every label of a control: a harmless aria-label must not hide a submit text."""
    texts = []
    for attribute in ("aria-label", "title", "value"):
        try:
            texts.append(node.get_attribute(attribute, timeout=timeout_ms) or "")
        except Exception:
            pass
    try:
        texts.append(node.inner_text(timeout=timeout_ms) or "")
    except Exception:
        pass
    return [t for t in (normalize(text) for text in texts) if t]


def is_final_text(text):
    return any(token in normalize(text) for token in FINAL_TOKENS)


def may_open_apply(node):
    texts = node_texts(node)
    return bool(texts) and all(text in OPEN_APPLY_TEXTS for text in texts)


def may_go_next(node):
    texts = node_texts(node)
    return (
        any(text in NEXT_TEXTS for text in texts)
        and not any(is_final_text(text) for text in texts)
        and normalize(texts[-1]) in NEXT_TEXTS
    )


def page_shows_confirmation(page, timeout_ms=1500):
    try:
        if CONFIRMATION_PATTERN.search(urlparse(page.url).path or ""):
            return True
    except Exception:
        return False
    try:
        text = normalize(page.locator("body").inner_text(timeout=timeout_ms))
    except Exception:
        return False
    return any(token in text for token in CONFIRMATION_TEXTS)


class SubmissionGuard:
    """`click`: nothing but reads. `wizard`: steps and uploads, no submission.

    `manual` is only for a person finishing the form in an open window.
    """

    def __init__(self):
        self.mode = CLICK
        self.blocked = []
        self.passed_writes = []
        self._contexts = []

    def install(self, context):
        if not any(known is context for known in self._contexts):
            context.route("**/*", self._handle)
            self._contexts.append(context)

    def uninstall(self, context):
        if any(known is context for known in self._contexts):
            context.unroute("**/*", self._handle)
            self._contexts = [known for known in self._contexts if known is not context]

    def reset(self):
        self.mode = CLICK
        self.blocked = []
        self.passed_writes = []

    def decide(self, method, url, body=""):
        if self.mode == MANUAL or method.upper() in {"GET", "HEAD", "OPTIONS"}:
            return True
        if self.mode != WIZARD:
            return False
        parsed = urlparse(url)
        operation = re.search(r'"operationName"\s*:\s*"([^"]*)"', body or "")
        named = f"{parsed.path} {parsed.query} {operation.group(1) if operation else ''}"
        return not SUBMISSION_PATTERN.search(named)

    def _handle(self, route):
        request = route.request
        try:
            body = request.post_data or ""
        except Exception:
            body = ""
        method = request.method
        parsed = urlparse(request.url)
        # Host and path only: queries and bodies may hold personal data.
        label = f"{method} {parsed.netloc}{parsed.path}"[:200]
        if self.decide(method, request.url, body):
            if method.upper() not in {"GET", "HEAD", "OPTIONS"}:
                self.passed_writes.append(label)
            route.fallback()
            return
        self.blocked.append(label)
        route.abort("blockedbyclient")


@contextmanager
def read_only(context):
    guard = SubmissionGuard()
    guard.install(context)
    try:
        yield guard
    finally:
        guard.uninstall(context)
