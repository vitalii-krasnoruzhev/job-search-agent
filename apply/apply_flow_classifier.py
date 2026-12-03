from urllib.parse import urlparse


def _text_has_any(text, tokens):
    lowered = (text or "").lower()
    return any(token in lowered for token in tokens)


def classify_apply_flow(url, page_text=""):
    if not url:
        url = ""

    lower_url = url.lower()
    domain = urlparse(url).netloc.lower()

    if domain and "stepstone" not in domain:
        return "external_employer_site"

    if "dynamic-apply" in lower_url and "workflow=singleapply" in lower_url:
        return "stepstone_single_apply"
    if "dynamic-apply" in lower_url and "workflow=applyexpress" in lower_url:
        return "stepstone_apply_express"
    if "/application/dynamic-apply" in lower_url and "workflow=" in lower_url:
        return "stepstone_apply_express"
    if "/application/external/cv-download" in lower_url:
        return "stepstone_external_cv_download"
    if "/application/confirmation/success" in lower_url:
        return "stepstone_confirmation_success"

    text = (page_text or "").lower()
    if _text_has_any(text, ["zusammenfassung deiner bewerbung"]):
        return "stepstone_apply_express"
    if _text_has_any(text, ["zusammenfassung"]) and _text_has_any(
        text, ["vorname", "nachname", "e-mail", "email", "telefon"]
    ):
        return "stepstone_apply_express"
    if _text_has_any(text, ["lebenslauf", "dokumente", "anhang"]) and _text_has_any(
        text, ["zusammenfassung", "deine bewerbung"]
    ):
        return "stepstone_apply_express"

    if _text_has_any(text, ["schritt 1 von", "schritt 1"]):
        if _text_has_any(text, ["vorname", "nachname", "telefon", "e-mail", "email"]):
            return "stepstone_single_apply"

    if _text_has_any(text, ["lebenslauf", "cv"]) and _text_has_any(
        text, ["download", "herunterladen", "hochgeladen"]
    ):
        return "stepstone_external_cv_download"

    if _text_has_any(text, ["bewerbung erfolgreich", "vielen dank", "danke für deine bewerbung"]):
        return "stepstone_confirmation_success"

    if "stepstone" in domain:
        return "unknown"

    return "unknown"
