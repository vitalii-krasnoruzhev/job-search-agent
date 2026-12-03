"""The three-step StepStone form. Never clicks the final button."""
import re
import time
from urllib.parse import urlparse

from apply.apply_flow_classifier import classify_apply_flow
from apply.constants import (
    APPLY_CLICK_TIMEOUT_MS,
    APPLY_CONTEXT_TEXT_TOKENS,
    APPLY_FIELD_TIMEOUT_MS,
    WIZARD_STEP_TEXTS,
)
from apply.form_fields import _autofill_fields, _autofill_select_fields, _detect_field_kind
from apply.page_reading import (
    _count_meaningful_fields,
    _extract_form_fields,
    _find_form_container,
    _get_page_text,
)
from apply.presubmit_checks import presubmit_problems
from apply.submission_guard import is_final_text, may_go_next, node_texts
from apply.uploads import _detect_attached_cv, _handle_file_uploads
from core.text import safe_text


def _detect_wizard_step(page):
    texts = []
    try:
        locator = page.locator("text=/Schritt\\s*\\d+\\s*von\\s*3/i")
        count = locator.count()
        for idx in range(min(count, 5)):
            try:
                if not locator.nth(idx).is_visible():
                    continue
                text = safe_text(locator.nth(idx).inner_text(timeout=APPLY_FIELD_TIMEOUT_MS))
                if text:
                    texts.append(text)
            except Exception:
                continue
    except Exception:
        pass

    steps = []
    for text in texts:
        match = re.search(r"Schritt\s*(\d)\s*von\s*3", text, flags=re.IGNORECASE)
        if match:
            steps.append(int(match.group(1)))

    # Several visible step labels are ambiguous: do not guess the current one.
    if len(set(steps)) == 1:
        return steps[0], ", ".join(texts)
    return 0, ""


def _detect_wizard_step_type(page_text, fields):
    lowered = (page_text or "").lower()
    for key, tokens in WIZARD_STEP_TEXTS.items():
        if any(token in lowered for token in tokens):
            return key

    parts = []
    for field in fields:
        parts.extend(
            [
                (field.get("label", "") or ""),
                (field.get("name", "") or ""),
                (field.get("id", "") or ""),
                (field.get("placeholder", "") or ""),
            ]
        )
    field_text = " ".join(parts).lower()
    if any(token in field_text for token in ["anrede", "vorname", "nachname", "telefon"]):
        return "step1_contact"
    if any(token in field_text for token in ["lebenslauf", "cv", "resume"]):
        return "step2_cv"
    if any(token in field_text for token in ["dokument", "datei hochladen"]):
        return "step3_documents"
    if any(
        token in field_text
        for token in ["standort", "verfugbar", "gehalt", "gehaltsvorstellung"]
    ):
        return "step3_questions"
    return "unknown"


def _confirm_step2(page):
    page_text = _get_page_text(page)
    step_num, step_texts = _detect_wizard_step(page)
    if step_num == 2:
        return True, "step_marker", step_texts
    lowered = page_text.lower()
    if "lade deinen lebenslauf hoch" in lowered:
        return True, "cv_text", step_texts
    if "lebenslauf" in lowered and "hochladen" in lowered:
        return True, "cv_upload_text", step_texts
    try:
        cv_block = page.locator("text=/Lebenslauf/i")
        if cv_block.count() > 0:
            return True, "cv_block", step_texts
    except Exception:
        pass
    try:
        file_inputs = page.locator("input[type='file']")
        if file_inputs.count() > 0:
            return True, "file_input", step_texts
    except Exception:
        pass
    return False, "", step_texts


def _is_step1_ready(page, page_text):
    lowered = (page_text or "").lower()
    if "wie lauten deine kontaktdaten" in lowered:
        return True
    try:
        if page.locator("text=/Wie lauten deine Kontaktdaten\\??/i").count() > 0:
            return True
    except Exception:
        pass
    step_num, _ = _detect_wizard_step(page)
    if step_num == 1:
        return True
    try:
        contact_markers = page.locator("text=/Anrede|Vorname|Nachname|Telefonnummer/i")
        if contact_markers.count() >= 2:
            return True
    except Exception:
        pass
    return False


def _wait_for_step1_ready_fast(page, timeout_ms=1200, poll_ms=150):
    waited = 0
    while waited <= timeout_ms:
        if _is_step1_ready(page, ""):
            return True
        page.wait_for_timeout(poll_ms)
        waited += poll_ms
    return False


def _is_confirmation_success_state(page, page_text):
    flow = classify_apply_flow(page.url, page_text)
    if flow == "stepstone_confirmation_success":
        return True, "classifier"

    # Never treat active wizard pages as success pages.
    step_num, _ = _detect_wizard_step(page)
    if step_num > 0:
        return False, "none"

    lowered = (page_text or "").lower()
    thank_you_tokens = [
        "vielen dank",
        "danke fur deine bewerbung",
        "thank you",
        "thank you for your application",
    ]
    success_tokens = [
        "bewerbung erfolgreich",
        "erfolgreich abgeschickt",
        "application successful",
        "application submitted",
        "bewerbung wurde gesendet",
    ]

    path = ""
    try:
        path = (urlparse(page.url).path or "").lower()
    except Exception:
        path = ""

    confirmation_path = any(
        token in path
        for token in ["/application/confirmation/", "/confirmation/success", "/success"]
    )
    thank_you = any(token in lowered for token in thank_you_tokens)
    success = any(token in lowered for token in success_tokens)

    if confirmation_path and thank_you:
        return True, "thank_you_combo"
    if thank_you and success:
        return True, "thank_you_combo"

    return False, "none"


def _click_next_button(page):
    """Click the only allowed "next" button; never when a submit button is visible."""
    candidates = page.locator(
        "button, input[type='button'], input[type='submit'], [role='button']"
    )
    allowed = []
    try:
        for index in range(candidates.count()):
            node = candidates.nth(index)
            if not node.is_visible():
                continue
            if any(is_final_text(text) for text in node_texts(node)):
                return False, True, True
            if may_go_next(node):
                allowed.append(node)
    except Exception:
        return False, False, False
    if len(allowed) != 1:
        return False, False, False
    try:
        allowed[0].click(timeout=APPLY_CLICK_TIMEOUT_MS)
    except Exception:
        return False, False, False
    return True, False, False


def _has_clear_apply_context(page, page_text, fields):
    step_num, _ = _detect_wizard_step(page)
    if step_num > 0:
        return True

    lowered = (page_text or "").lower()
    if any(token in lowered for token in APPLY_CONTEXT_TEXT_TOKENS):
        return True

    if _count_meaningful_fields(fields) < 3:
        return False

    field_kinds = {field.get("field_kind", "") for field in fields}
    apply_like_kinds = {
        "salutation",
        "first_name",
        "last_name",
        "email",
        "phone",
        "cv_upload",
        "cover_letter",
        "salary",
        "start_date",
    }
    return bool(field_kinds & apply_like_kinds)


def _handle_stepstone_wizard(
    page,
    entry,
    container,
    fields,
    page_text,
    values,
    cv_path,
    cover_letter_path,
    debug_output,
):
    step_num, step_label = _detect_wizard_step(page)
    step_type = _detect_wizard_step_type(page_text, fields)
    if step_num == 0 and step_type == "unknown":
        entry["wizard_supported"] = False
        entry["wizard_stop_reason"] = "single_apply_no_supported_step_detected"
        entry["wizard_step_type"] = "unknown"
        return False

    entry["wizard_supported"] = True
    entry["wizard_step_label"] = step_label
    entry["wizard_step_reached"] = f"{step_num}/3"
    entry["wizard_step_type"] = step_type
    if debug_output:
        print("Hard no-submit guard active: yes")

    all_autofilled = []
    all_skipped = []
    step_clicks = 0

    def _wait_for_step_change(expected, timeout_ms=9000, poll_ms=600):
        waited = 0
        last_step_texts = ""
        while waited < timeout_ms:
            detected, step_texts = _detect_wizard_step(page)
            last_step_texts = step_texts
            if detected == expected:
                return True, "step_marker", step_texts
            if expected == 2:
                confirmed, reason, step_texts = _confirm_step2(page)
                last_step_texts = step_texts
                if confirmed:
                    return True, reason, step_texts
            if expected == 3:
                page_text_lower = _get_page_text(page).lower()
                if any(
                    token in page_text_lower
                    for token in [
                        "schritt 3 von 3",
                        "auswahlfragen",
                        "willst du zusatzliche dokumente mitschicken",
                    ]
                ):
                    return True, "step3_text", step_texts
            page.wait_for_timeout(poll_ms)
            waited += poll_ms
        return False, "timeout", last_step_texts

    start_step = step_num if step_num > 0 else 1
    for current_step in range(start_step, 4):
        entry["wizard_step_reached"] = f"{current_step}/3"
        detected_type = _detect_wizard_step_type(page_text, fields)
        if detected_type != "unknown":
            entry["wizard_step_type"] = detected_type
        confirmation_match, confirmation_reason = _is_confirmation_success_state(page, page_text)
        if debug_output:
            print(f"Confirmation detector matched via: {confirmation_reason}")
        if confirmation_match:
            entry["wizard_stop_reason"] = "unexpected_confirmation_success_page"
            entry["skip_reason"] = "unexpected_confirmation_success_page"
            entry["notes"].append("unexpected_confirmation_success_page")
            if debug_output:
                print("Unexpected confirmation/success page detected")
            break
        if current_step == 1:
            text_allowed = {"first_name", "last_name", "phone", "email"}
            salutation_attempted_immediately = True
            salutation_step_start_ms = round(time.perf_counter() * 1000, 1)
            salutation_timing = {}
            if debug_output:
                print("Step 1 salutation-first path used: yes")
                print(
                    "Salutation select attempted immediately: "
                    f"{'yes' if salutation_attempted_immediately else 'no'}"
                )
            select_filled, select_skipped = _autofill_select_fields(
                page,
                container,
                fields,
                values,
                allowed_kinds={"salutation"},
                debug_output=debug_output,
                select_diagnostics=salutation_timing,
            )
            entry["salutation_step_start_ms"] = salutation_step_start_ms
            entry["salutation_options_read_ms"] = salutation_timing.get(
                "options_read_ms", 0.0
            )
            entry["salutation_select_ms"] = salutation_timing.get("select_ms", 0.0)
            entry["salutation_total_ms"] = salutation_timing.get("total_ms", 0.0)
            entry["salutation_option_count"] = salutation_timing.get("option_count", 0)
            entry["salutation_matched_option_label"] = salutation_timing.get(
                "matched_option_label", ""
            )
            entry["salutation_select_exception"] = salutation_timing.get(
                "select_exception", ""
            )
            if debug_output:
                print("Salutation handled before text fields: yes")
                print("Text autofill started after salutation: yes")
                print(
                    f"salutation_step_start_ms: {entry['salutation_step_start_ms']}"
                )
                print(
                    f"salutation_options_read_ms: {entry['salutation_options_read_ms']}"
                )
                print(f"salutation_select_ms: {entry['salutation_select_ms']}")
                print(f"salutation_total_ms: {entry['salutation_total_ms']}")
            autofilled, skipped = _autofill_fields(
                page, container, fields, values, allowed_kinds=text_allowed
            )
            autofilled.extend(select_filled)
            skipped.extend(select_skipped)
            all_autofilled.extend(autofilled)
            all_skipped.extend(skipped)
            entry["notes"].append("wizard_step1_handled")
            if "salutation" in select_filled and debug_output:
                print(f"Salutation selected: {values.get('salutation', '')}")
            if any(item == "salutation:missing_value" for item in select_skipped):
                entry["wizard_stop_reason"] = "salutation_missing_in_config"
                if debug_output:
                    print("Salutation missing in config")
                break
            if any(item == "salutation:required_no_match" for item in select_skipped):
                entry["wizard_stop_reason"] = "required_salutation_missing"
                if debug_output:
                    print("Salutation required but no matching option found")
                break
            if any(item == "salutation:already_filled" for item in select_skipped) and debug_output:
                print("Salutation already filled")
            clicked, final_seen, final_blocked = _click_next_button(page)
            entry["final_submit_button_seen"] = entry.get("final_submit_button_seen", False) or final_seen
            entry["final_submit_blocked"] = entry.get("final_submit_blocked", False) or final_blocked
            if debug_output:
                print(f"Final submit button seen: {'yes' if final_seen else 'no'}")
                print(f"Final submit blocked: {'yes' if final_blocked else 'no'}")
            if final_blocked:
                entry["wizard_stop_reason"] = "final_submit_blocked"
                entry["skip_reason"] = "final_submit_blocked"
                break
            if not clicked:
                entry["wizard_stop_reason"] = "step1_next_not_found"
                break
            step_clicks += 1
            if debug_output:
                print("Continue clicked on step 1")
            ok, reason, step_texts = _wait_for_step_change(2)
            if debug_output and step_texts:
                print(f"Detected step labels: {step_texts}")
            if ok:
                entry["wizard_step_reached"] = "2/3"
                entry["wizard_step_type"] = "step2_cv"
                if debug_output:
                    print("Step transition confirmed: step1 -> step2")
                    print(f"Step 2 marker found via: {reason}")
            else:
                entry["wizard_stop_reason"] = "step1_transition_not_confirmed"
                if debug_output:
                    print("Step transition failed: no visible step2 signal")
                break
        elif current_step == 2:
            attached_cv_detected, attached_cv_reason = _detect_attached_cv(page, page_text)
            if debug_output:
                print(
                    f"Attached CV detected on step 2: {'yes' if attached_cv_detected else 'no'}"
                )
            if attached_cv_detected:
                cv_status = "already_attached"
                if debug_output:
                    print("Step 2 proceeding with existing CV")
                    print(f"CV detect reason: {attached_cv_reason}")
            else:
                if debug_output:
                    print("Step 2 required upload because no attached CV was found")
                cv_status, _, _, _ = _handle_file_uploads(
                    page,
                    container,
                    fields,
                    cv_path,
                    "",
                    page_text,
                )
            entry["cv_status"] = cv_status
            entry["file_handling_attempted"] = True
            entry["notes"].append("wizard_step2_handled")
            if debug_output:
                print(f"CV status: {entry['cv_status']}")
            clicked, final_seen, final_blocked = _click_next_button(page)
            entry["final_submit_button_seen"] = entry.get("final_submit_button_seen", False) or final_seen
            entry["final_submit_blocked"] = entry.get("final_submit_blocked", False) or final_blocked
            if debug_output:
                print(f"Final submit button seen: {'yes' if final_seen else 'no'}")
                print(f"Final submit blocked: {'yes' if final_blocked else 'no'}")
            if final_blocked:
                entry["wizard_stop_reason"] = "final_submit_blocked"
                entry["skip_reason"] = "final_submit_blocked"
                break
            if not clicked:
                entry["wizard_stop_reason"] = "step2_next_not_found"
                break
            step_clicks += 1
            ok, _, step_texts = _wait_for_step_change(3)
            if debug_output and step_texts:
                print(f"Detected step labels: {step_texts}")
            if not ok:
                entry["wizard_stop_reason"] = "step2_no_step_change"
                break
            entry["wizard_step_reached"] = "3/3"
        elif current_step == 3:
            allowed = {"city", "salary", "start_date"}
            autofilled, skipped = _autofill_select_fields(
                page, container, fields, values, allowed_kinds=allowed
            )
            text_filled, text_skipped = _autofill_fields(
                page, container, fields, values, allowed_kinds=allowed
            )
            autofilled.extend(text_filled)
            skipped.extend(text_skipped)
            all_autofilled.extend(autofilled)
            all_skipped.extend(skipped)
            if any("required_no_match" in item for item in skipped):
                entry["wizard_stop_reason"] = "required_select_missing"
                break
            if cover_letter_path:
                _, cover_status, cover_widget_found, cover_hidden_input = _handle_file_uploads(
                    page,
                    container,
                    fields,
                    "",
                    cover_letter_path,
                    page_text,
                )
                entry["cover_letter_status"] = cover_status
                entry["cover_letter_widget_found"] = cover_widget_found
                entry["cover_letter_hidden_input_found"] = cover_hidden_input
                entry["file_handling_attempted"] = True
                entry["cover_letter_upload_skipped_missing_path"] = False
            else:
                entry["cover_letter_status"] = "missing_generated_file_path"
                entry["cover_letter_upload_skipped_missing_path"] = True
                entry["notes"].append("cover_letter_path_missing")
            entry["notes"].append("wizard_step3_handled")
            entry["presubmit_problems"] = presubmit_problems(
                page, entry.get("cv_status", ""), entry.get("cover_letter_status", "")
            )
            entry["wizard_stop_reason"] = (
                "stopped_needs_user_input"
                if entry["presubmit_problems"]
                else "stopped_before_final_submit"
            )
            if entry["presubmit_problems"]:
                entry["skip_reason"] = "needs_user_input"
            break

        page.wait_for_timeout(500)
        page_text = _get_page_text(page)
        container, _ = _find_form_container(page)
        fields = _extract_form_fields(page, container)
        for field in fields:
            field["label"] = safe_text(field.get("label", ""))
            field["placeholder"] = safe_text(field.get("placeholder", ""))
            field["ariaLabel"] = safe_text(field.get("ariaLabel", ""))
            field["field_kind"] = _detect_field_kind(field)
        refreshed_step, refreshed_label = _detect_wizard_step(page)
        refreshed_type = _detect_wizard_step_type(page_text, fields)
        if refreshed_step > 0:
            entry["wizard_step_reached"] = f"{refreshed_step}/3"
            entry["wizard_step_label"] = refreshed_label
        if refreshed_type != "unknown":
            entry["wizard_step_type"] = refreshed_type

    page_text = _get_page_text(page)
    container, _ = _find_form_container(page)
    fields = _extract_form_fields(page, container)
    for field in fields:
        field["label"] = safe_text(field.get("label", ""))
        field["placeholder"] = safe_text(field.get("placeholder", ""))
        field["ariaLabel"] = safe_text(field.get("ariaLabel", ""))
        field["field_kind"] = _detect_field_kind(field)
    final_step_num, final_step_label = _detect_wizard_step(page)
    final_step_type = _detect_wizard_step_type(page_text, fields)
    existing_step_num = 0
    try:
        existing_step_num = int(str(entry.get("wizard_step_reached", "0/3")).split("/")[0])
    except Exception:
        existing_step_num = 0
    if final_step_num > existing_step_num:
        entry["wizard_step_reached"] = f"{final_step_num}/3"
    if final_step_label:
        entry["wizard_step_label"] = final_step_label
    if final_step_type != "unknown":
        entry["wizard_step_type"] = final_step_type
    elif (
        entry.get("wizard_step_reached") == "3/3"
        and entry.get("wizard_step_type") == "step2_cv"
    ):
        if "auswahlfragen" in page_text.lower():
            entry["wizard_step_type"] = "step3_questions"
        else:
            entry["wizard_step_type"] = "step3_documents"

    entry["autofilled_fields"] = all_autofilled
    entry["skipped_fields"] = all_skipped
    entry["wizard_step_clicks"] = step_clicks
    entry["wizard_final_state"] = (
        "pre_submit_ready" if entry["wizard_stop_reason"] == "stopped_before_final_submit" else ""
    )
    return True
