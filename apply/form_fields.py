"""Recognizing and filling form fields."""
import time

from apply.constants import APPLY_FIELD_TIMEOUT_MS, SALUTATION_SELECT_TIMEOUT_MS
from core.text import safe_text


def _detect_field_kind(field):
    text = " ".join(
        [
            field.get("label", ""),
            field.get("name", ""),
            field.get("id", ""),
            field.get("placeholder", ""),
            field.get("autocomplete", ""),
        ]
    ).lower()
    if not text:
        return ""
    if "vorname" in text or "first name" in text or "firstname" in text:
        return "first_name"
    if "nachname" in text or "last name" in text or "lastname" in text:
        return "last_name"
    if "e-mail" in text or "email" in text:
        return "email"
    if "telefon" in text or "phone" in text or "mobile" in text:
        return "phone"
    if "stadt" in text or "city" in text or "ort" in text:
        return "city"
    if "adresse" in text or "address" in text:
        return "address"
    if "plz" in text or "zip" in text or "postal" in text:
        return "postal_code"
    if "gehalt" in text or "salary" in text or "salary expectation" in text:
        return "salary"
    if "start" in text or "earliest" in text or "eintritt" in text:
        return "start_date"
    if "anschreiben" in text or "cover letter" in text or "motivation" in text:
        return "cover_letter"
    if "lebenslauf" in text or "cv" in text or "resume" in text:
        return "cv_upload"
    if "zustimmung" in text or "consent" in text or "privacy" in text:
        return "consent"
    if "anrede" in text or "salutation" in text:
        return "salutation"
    return ""


def _escape_attr(value):
    return (value or "").replace("\\", "\\\\").replace('"', '\\"')


def _find_field_locator(page, container, field):
    scope = container or page
    candidates = []
    field_id = field.get("id", "")
    if field_id:
        candidates.append(f'[id="{_escape_attr(field_id)}"]')
    field_name = field.get("name", "")
    if field_name:
        candidates.append(f'[name="{_escape_attr(field_name)}"]')
    aria_label = field.get("ariaLabel", "")
    if aria_label:
        candidates.append(f'[aria-label="{_escape_attr(aria_label)}"]')
    placeholder = field.get("placeholder", "")
    if placeholder:
        candidates.append(f'[placeholder="{_escape_attr(placeholder)}"]')

    for selector in candidates:
        try:
            locator = scope.locator(selector)
            if locator.count() > 0:
                return locator.first
        except Exception:
            continue
    return None


def _autofill_fields(page, container, fields, values, allowed_kinds=None):
    autofilled = []
    skipped = []
    allowed = set(allowed_kinds) if allowed_kinds else None
    for field in fields:
        tag = field.get("tag")
        field_type = (field.get("type") or "").lower()
        if tag not in {"input", "textarea"}:
            continue
        if field_type in {"hidden", "file"}:
            continue
        if field_type in {"submit", "button"}:
            continue
        field_kind = field.get("field_kind", "")
        if not field_kind:
            skipped.append(f"unknown_{tag}")
            continue
        if allowed is not None and field_kind not in allowed:
            skipped.append(f"{field_kind}:not_in_scope")
            continue

        value_key = {
            "first_name": "first_name",
            "last_name": "last_name",
            "email": "email",
            "phone": "phone",
            "city": "city",
            "address": "address",
            "postal_code": "postal_code",
            "salary": "salary_expectation",
            "start_date": "earliest_start_date",
        }.get(field_kind)
        if not value_key:
            skipped.append(f"{field_kind}:unsupported")
            continue

        value = values.get(value_key, "")
        if not value:
            skipped.append(f"{field_kind}:missing_value")
            continue

        locator = _find_field_locator(page, container, field)
        if locator is None:
            skipped.append(f"{field_kind}:locator_not_found")
            continue

        try:
            existing = safe_text(locator.input_value(timeout=APPLY_FIELD_TIMEOUT_MS))
        except Exception:
            existing = ""
        if existing and existing.strip() and existing.strip() != value.strip():
            skipped.append(f"{field_kind}:already_filled")
            continue

        try:
            locator.fill(value, timeout=APPLY_FIELD_TIMEOUT_MS)
            autofilled.append(field_kind)
        except Exception:
            skipped.append(f"{field_kind}:fill_failed")

    return autofilled, skipped


def _autofill_select_fields(
    page,
    container,
    fields,
    values,
    allowed_kinds=None,
    debug_output=False,
    select_diagnostics=None,
):
    autofilled = []
    skipped = []
    allowed = set(allowed_kinds) if allowed_kinds else None
    for field in fields:
        if field.get("tag") != "select":
            continue
        field_start = time.perf_counter()
        field_kind = field.get("field_kind", "")
        if not field_kind:
            skipped.append("unknown_select")
            continue
        if allowed is not None and field_kind not in allowed:
            skipped.append(f"{field_kind}:not_in_scope")
            continue

        value_key = {
            "city": "city",
            "salary": "salary_expectation",
            "start_date": "earliest_start_date",
            "salutation": "salutation",
        }.get(field_kind)
        if not value_key:
            skipped.append(f"{field_kind}:unsupported")
            continue

        desired = values.get(value_key, "")
        if not desired:
            skipped.append(f"{field_kind}:missing_value")
            continue

        locator = _find_field_locator(page, container, field)
        if locator is None:
            skipped.append(f"{field_kind}:locator_not_found")
            continue

        options_read_ms = 0.0
        option_count = 0
        matched_label = ""
        select_ms = 0.0
        select_exception = ""
        try:
            options_start = time.perf_counter()
            options = locator.evaluate(
                """(el) =>
                Array.from(el.options || []).map((opt) => ({
                    label: ((opt.textContent || '') + '').trim(),
                    value: (opt.value || '') + ''
                }))"""
            )
            options_read_ms = round((time.perf_counter() - options_start) * 1000, 1)
        except Exception as exc:
            options = []
            options_read_ms = round((time.perf_counter() - field_start) * 1000, 1)
            select_exception = str(exc)

        option_count = len(options)
        matched = None
        matched_value = ""
        desired_lower = desired.lower()
        for option in options:
            label = (option.get("label") or "").strip()
            value = (option.get("value") or "").strip()
            if desired_lower in label.lower():
                matched = label
                matched_value = value
                break
            if value and desired_lower == value.lower():
                matched = label or value
                matched_value = value
                break

        matched_label = matched or ""

        if debug_output and field_kind == "salutation":
            print(f"Salutation option count: {option_count}")
            print(f"Salutation matched option label: {matched_label or '(none)'}")

        if not matched:
            if field.get("required"):
                skipped.append(f"{field_kind}:required_no_match")
            else:
                skipped.append(f"{field_kind}:no_match")
            if select_diagnostics is not None and field_kind == "salutation":
                select_diagnostics["options_read_ms"] = options_read_ms
                select_diagnostics["select_ms"] = 0.0
                select_diagnostics["total_ms"] = round(
                    (time.perf_counter() - field_start) * 1000, 1
                )
                select_diagnostics["option_count"] = option_count
                select_diagnostics["matched_option_label"] = matched_label
                select_diagnostics["select_exception"] = select_exception
            continue

        select_timeout = (
            SALUTATION_SELECT_TIMEOUT_MS
            if field_kind == "salutation"
            else APPLY_FIELD_TIMEOUT_MS
        )
        try:
            select_start = time.perf_counter()
            if matched_value:
                locator.select_option(value=matched_value, timeout=select_timeout)
            else:
                locator.select_option(label=matched, timeout=select_timeout)
            select_ms = round((time.perf_counter() - select_start) * 1000, 1)
            autofilled.append(field_kind)
        except Exception as exc:
            skipped.append(f"{field_kind}:select_failed")
            select_exception = str(exc)
            if debug_output and field_kind == "salutation":
                print(f"Salutation select failed: {select_exception}")

        if select_diagnostics is not None and field_kind == "salutation":
            select_diagnostics["options_read_ms"] = options_read_ms
            select_diagnostics["select_ms"] = select_ms
            select_diagnostics["total_ms"] = round(
                (time.perf_counter() - field_start) * 1000, 1
            )
            select_diagnostics["option_count"] = option_count
            select_diagnostics["matched_option_label"] = matched_label
            select_diagnostics["select_exception"] = select_exception

    return autofilled, skipped
