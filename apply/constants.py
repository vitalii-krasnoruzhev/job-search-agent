"""Timeouts, limits and text signals of the apply step."""

HEADLESS = True

APPLY_GOTO_TIMEOUT_MS = 15000

APPLY_FIELD_TIMEOUT_MS = 800

SALUTATION_SELECT_TIMEOUT_MS = 2000

APPLY_BUTTON_TIMEOUT_MS = 800

APPLY_RENDER_TIMEOUT_MS = 5000

POST_CLICK_PAGE_READY_TIMEOUT_MS = 1200

POST_CLICK_SNIPPET_MAX_CHARS = 300

APPLY_POPUP_WAIT_TIMEOUT_MS = 900

APPLY_CLICK_TIMEOUT_MS = 1200

APPLY_POST_CLICK_DETECTION_TIMEOUT_MS = 1500

APPLY_POST_CLICK_POLL_MS = 150

APPLY_CANDIDATE_LIMIT = 4

APPLY_MAX_ATTEMPTS = 2

GLOBAL_AUTH_REVALIDATION_THRESHOLD = 2

STEPSTONE_HOME_URL = "https://www.stepstone.de/"

WIZARD_STEP_TEXTS = {
    "step1_contact": [
        "wie lauten deine kontaktdaten",
    ],
    "step2_cv": [
        "lade deinen lebenslauf hoch",
        "lebenslauf hochladen",
    ],
    "step3_documents": [
        "willst du zusatzliche dokumente mitschicken",
        "dokumente",
        "datei hochladen",
    ],
    "step3_questions": [
        "auswahlfragen",
        "gewunschter standort",
        "alternativer standort",
        "verfugbar ab",
        "gehaltsvorstellung",
    ],
}

APPLY_BUTTON_TEXTS = [
    "bewerben",
    "jetzt bewerben",
    "schnell bewerben",
    "apply",
    "bewerbung fortsetzen",
    "bewerbung starten",
    "zum bewerbungsformular",
    "ich bin interessiert",
    "zur bewerbung",
    "weiter",
]

NEGATIVE_BUTTON_TEXTS = [
    "anmelden",
    "login",
    "registrieren",
    "job alert",
    "newsletter",
    "absenden",
    "abschicken",
    "submit",
]

APPLY_CONTEXT_TEXT_TOKENS = [
    "schritt 1 von 3",
    "schritt 2 von 3",
    "schritt 3 von 3",
    "wie lauten deine kontaktdaten",
    "lade deinen lebenslauf hoch",
    "willst du zusatzliche dokumente mitschicken",
    "auswahlfragen",
    "bewerbung",
    "datei hochladen",
]

AUTH_HEURISTIC_SIGNALS = {
    "anmelden",
    "einloggen",
    "login",
    "registrieren",
    "e-mail",
    "email",
    "passwort",
    "mit google",
    "mit apple",
    "sign in",
}

AUTH_REDIRECT_HINTS = {
    "password_input",
    "passwort",
    "mit google",
    "login",
    "anmelden",
    "einloggen",
    "sign in",
}

EXTERNAL_OR_NONREUSABLE_URL_TOKENS = {
    "/application/external/",
    "external/cv-download",
    "apply-external",
}
