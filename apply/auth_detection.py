from core.text import safe_text


AUTH_TEXT_SIGNALS = [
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
]

AUTH_URL_SIGNALS = [
    "/login",
    "/signin",
    "/sign-in",
    "/register",
    "/anmelden",
    "/einloggen",
    "accounts.google.com",
    "oauth",
]

APPLICATION_SUMMARY_TEXT_TOKENS = [
    "zusammenfassung deiner bewerbung",
    "zusammenfassung",
    "bewerbungszusammenfassung",
    "deine bewerbung",
]

APPLICANT_IDENTITY_TOKENS = [
    "vorname",
    "nachname",
    "e-mail",
    "email",
    "telefon",
    "handynummer",
]

CV_SECTION_TOKENS = [
    "lebenslauf",
    "cv",
    "dokumente",
    "anhang",
    "datei",
    "hochgeladen",
]


def get_auth_page_text(page, timeout_ms=800, max_chars=4000):
    try:
        text = safe_text(page.locator("body").inner_text(timeout=timeout_ms))
    except Exception:
        text = ""
    return text[:max_chars]


def is_auth_url(url):
    lowered = (url or "").lower()
    return any(token in lowered for token in AUTH_URL_SIGNALS)


def detect_login_modal(page):
    try:
        return page.locator(
            "[role='dialog'], .modal, .overlay, [class*='modal'], [class*='overlay']"
        ).count() > 0
    except Exception:
        return False


def _text_has_any(text, tokens):
    lowered = (text or "").lower()
    return any(token in lowered for token in tokens)


def _text_match_count(text, tokens):
    lowered = (text or "").lower()
    return sum(1 for token in tokens if token in lowered)


def detect_authenticated_apply_state(page, text_timeout_ms=800, max_text_chars=4000):
    text = get_auth_page_text(
        page, timeout_ms=text_timeout_ms, max_chars=max_text_chars
    )
    lowered = text.lower()
    url = ""
    try:
        url = page.url or ""
    except Exception:
        url = ""
    lower_url = url.lower()

    application_summary_detected = _text_has_any(lowered, APPLICATION_SUMMARY_TEXT_TOKENS)
    applicant_identity_match_count = _text_match_count(lowered, APPLICANT_IDENTITY_TOKENS)
    applicant_identity_visible = applicant_identity_match_count >= 2
    cv_section_visible = _text_has_any(lowered, CV_SECTION_TOKENS)
    applyexpress_page_confirmed = (
        "/application/dynamic-apply" in lower_url
        and ("workflow=applyexpress" in lower_url or "workflow=" in lower_url)
    )

    authenticated_apply_page_detected = bool(
        application_summary_detected
        or (
            applyexpress_page_confirmed
            and (applicant_identity_visible or cv_section_visible)
        )
        or (
            "/application/dynamic-apply" in lower_url
            and applicant_identity_visible
            and cv_section_visible
        )
    )

    return {
        "authenticated_apply_page_detected": authenticated_apply_page_detected,
        "application_summary_detected": application_summary_detected,
        "applicant_identity_visible": applicant_identity_visible,
        "cv_section_visible": cv_section_visible,
        "applyexpress_page_confirmed": applyexpress_page_confirmed,
    }


def detect_auth_gate(page, text_timeout_ms=800, max_text_chars=4000):
    signals = []
    modal_detected = detect_login_modal(page)

    password_input_visible = False
    try:
        if page.locator("input[type='password']").count() > 0:
            password_input_visible = True
            signals.append("password_input")
    except Exception:
        pass

    text = get_auth_page_text(
        page, timeout_ms=text_timeout_ms, max_chars=max_text_chars
    ).lower()
    for token in AUTH_TEXT_SIGNALS:
        if token in text:
            signals.append(token)

    apply_state = detect_authenticated_apply_state(
        page,
        text_timeout_ms=text_timeout_ms,
        max_text_chars=max_text_chars,
    )
    strong_positive_apply_state = apply_state.get("authenticated_apply_page_detected", False)
    if strong_positive_apply_state:
        signals.append("authenticated_apply_page_detected")

    auth_required = modal_detected or bool(signals)
    # If a strong authenticated apply state is visible, don't treat generic
    # login text/button signals as auth-gate failures unless an actual auth form/modal is present.
    if strong_positive_apply_state and not modal_detected and not password_input_visible:
        auth_required = False

    return auth_required, modal_detected, signals
