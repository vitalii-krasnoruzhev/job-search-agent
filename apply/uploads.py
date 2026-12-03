"""CV and cover letter uploads."""
import re
from pathlib import Path

from apply.constants import APPLY_FIELD_TIMEOUT_MS
from apply.form_fields import _find_field_locator
from apply.page_reading import _get_page_text
from apply.presubmit_checks import file_is_attached


def _text_has_any(text, tokens):
    lowered = (text or "").lower()
    return any(token in lowered for token in tokens)


def _detect_existing_attachment(text, file_tokens, present_tokens):
    lowered = (text or "").lower()
    if not _text_has_any(lowered, file_tokens):
        return False
    return _text_has_any(lowered, present_tokens)


def _detect_attached_cv(page, page_text):
    lowered = (page_text or "").lower()
    if re.search(r"kein(?:en)? lebenslauf|lebenslauf (?:fehlt|nicht)", lowered):
        return False, ""
    if "lebenslauf" in lowered and "hochgeladen am" in lowered:
        return True, "uploaded_date_text"
    if "lebenslauf" in lowered and any(
        token in lowered for token in ["hochgeladen", "vorhanden", "attached", "uploaded"]
    ):
        return True, "attachment_text"
    try:
        if page.locator("text=/Hochgeladen am/i").count() > 0:
            return True, "uploaded_date_locator"
    except Exception:
        pass
    try:
        if page.locator("text=/Lebenslauf/i").count() > 0 and page.locator("text=/pdf/i").count() > 0:
            return True, "filename_block"
    except Exception:
        pass
    return False, ""


def _find_file_field(fields, field_kind):
    for field in fields:
        if field.get("field_kind") == field_kind and field.get("type") == "file":
            return field
    return None


def _is_hidden_file_input(locator):
    try:
        return bool(
            locator.evaluate(
                """(el) => {
                    const style = window.getComputedStyle(el);
                    return !!(
                        el.hidden ||
                        el.getAttribute('aria-hidden') === 'true' ||
                        style.display === 'none' ||
                        style.visibility === 'hidden' ||
                        style.opacity === '0'
                    );
                }"""
            )
        )
    except Exception:
        return False


def _find_cover_letter_upload_locator(page, container, fields, page_text):
    scope = container or page
    cover_field = _find_file_field(fields, "cover_letter")
    if cover_field is not None:
        locator = _find_field_locator(page, container, cover_field)
        if locator is not None:
            return locator, True, _is_hidden_file_input(locator), "parsed_field"

    try:
        inputs = scope.locator("input[type='file']")
        count = min(inputs.count(), 8)
    except Exception:
        count = 0
        inputs = None

    for index in range(count):
        locator = inputs.nth(index)
        try:
            context_text = locator.evaluate(
                """(el) => {
                    const chunks = [];
                    let node = el;
                    for (let i = 0; i < 5 && node; i += 1, node = node.parentElement) {
                        const text = (node.innerText || '').trim();
                        if (text) chunks.push(text.toLowerCase());
                    }
                    return chunks.join(' ');
                }"""
            )
        except Exception:
            context_text = ""

        if any(
            token in context_text
            for token in [
                "anschreiben",
                "cover letter",
                "motivation",
                "dokumente",
                "zusatzliche dokumente",
                "datei hochladen",
            ]
        ) and not any(token in context_text for token in ["lebenslauf", "cv", "resume"]):
            return locator, True, _is_hidden_file_input(locator), "context_match"

    lowered = (page_text or "").lower()
    if count == 1 and any(
        token in lowered
        for token in ["dokumente", "datei hochladen", "anschreiben", "zusatzliche dokumente"]
    ):
        locator = inputs.nth(0)
        return locator, True, _is_hidden_file_input(locator), "single_step3_input"

    return None, False, False, ""


def _upload_is_proven(page, locator, path_value):
    if file_is_attached(locator, path_value):
        return True
    page.wait_for_timeout(1000)
    return Path(path_value).name.lower() in _get_page_text(page).lower()


def _handle_file_uploads(page, container, fields, cv_path, cover_letter_path, page_text):
    cv_tokens = ["lebenslauf", "cv", "resume"]
    cover_tokens = ["anschreiben", "cover letter", "motivation"]
    present_tokens = ["hochgeladen", "vorhanden", "bereits", "uploaded", "attached"]

    cv_status = "not_attempted"
    cover_status = "not_attempted"

    cv_field = _find_file_field(fields, "cv_upload")
    cv_present = _detect_existing_attachment(page_text, cv_tokens, present_tokens)
    cover_present = _detect_existing_attachment(page_text, cover_tokens, present_tokens)
    cover_locator, cover_widget_found, cover_hidden_input, _ = _find_cover_letter_upload_locator(
        page, container, fields, page_text
    )

    if cv_field is None:
        cv_status = "slot_not_found"
    elif not cv_path:
        cv_status = "missing_config"
    elif cv_present:
        cv_status = "already_attached"
    else:
        locator = _find_field_locator(page, container, cv_field)
        if locator is None:
            cv_status = "slot_not_found"
        else:
            try:
                locator.set_input_files(cv_path, timeout=APPLY_FIELD_TIMEOUT_MS)
                cv_status = "uploaded" if _upload_is_proven(page, locator, cv_path) else "upload_not_proven"
            except Exception:
                cv_status = "upload_failed"

    if not cover_widget_found:
        cover_status = "slot_not_found"
    elif not cover_letter_path:
        cover_status = "missing_generated_file"
    else:
        try:
            cover_locator.set_input_files(cover_letter_path, timeout=APPLY_FIELD_TIMEOUT_MS)
            if _upload_is_proven(page, cover_locator, cover_letter_path):
                cover_status = "replaced" if cover_present else "uploaded"
            else:
                cover_status = "upload_not_proven"
        except Exception:
            cover_status = "upload_failed"

    return cv_status, cover_status, cover_widget_found, cover_hidden_input
