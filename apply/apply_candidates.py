"""Finding and opening the apply button of a vacancy."""
import time
from urllib.parse import urljoin, urlparse

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from apply.constants import (
    APPLY_BUTTON_TEXTS,
    APPLY_BUTTON_TIMEOUT_MS,
    APPLY_CLICK_TIMEOUT_MS,
    APPLY_POPUP_WAIT_TIMEOUT_MS,
    APPLY_POST_CLICK_DETECTION_TIMEOUT_MS,
    APPLY_POST_CLICK_POLL_MS,
    NEGATIVE_BUTTON_TEXTS,
)
from apply.submission_guard import CONFIRMATION_PATTERN, SUBMISSION_PATTERN, may_open_apply
from core.text import safe_text


def _looks_like_apply_text(text):
    lowered = (text or "").lower()
    return any(token in lowered for token in APPLY_BUTTON_TEXTS)


def _score_apply_candidate(text, href):
    lower_text = (text or "").lower()
    lower_href = (href or "").lower()
    score = 0
    reasons = []

    if any(token in lower_text for token in NEGATIVE_BUTTON_TEXTS):
        return -10, "negative_text"

    if "/application/" in lower_href or "dynamic-apply" in lower_href:
        score += 8
        reasons.append("href_application")
    if "workflow=singleapply" in lower_href or "singleapply" in lower_href:
        score += 10
        reasons.append("href_singleapply")
    if "applyexpress" in lower_href or "workflow=applyexpress" in lower_href:
        score += 1
        reasons.append("href_applyexpress")
    if "external/cv-download" in lower_href:
        score += 1
        reasons.append("href_external_cv_download")
    if "bewerbung" in lower_href:
        score += 3
        reasons.append("href_bewerbung")

    if any(token in lower_text for token in APPLY_BUTTON_TEXTS):
        score += 2
        reasons.append("text_apply")

    if lower_text.strip() in {
        "apply",
        "bewerben",
        "jetzt bewerben",
        "bewerbung fortsetzen",
        "bewerbung starten",
        "zur bewerbung",
        "ich bin interessiert",
    }:
        score += 2
        reasons.append("strong_text")

    if href:
        score += 1
        reasons.append("has_href")

    return score, ", ".join(reasons) if reasons else "no_reason"


def _collect_apply_candidates(page):
    candidates = []
    try:
        nodes = page.locator(
            "a, button, input[type='button'], input[type='submit'], [role='button']"
        )
        count = nodes.count()
    except Exception:
        return candidates

    max_scan = min(count, 40)
    for index in range(max_scan):
        node = nodes.nth(index)
        text = _best_element_text(node)
        href = ""
        try:
            href = node.get_attribute("href") or ""
        except Exception:
            href = ""
        if not href:
            try:
                href = node.get_attribute("data-href") or ""
            except Exception:
                href = ""
        if not href:
            try:
                href = node.get_attribute("data-url") or ""
            except Exception:
                href = ""

        test_id = ""
        try:
            test_id = node.get_attribute("data-testid") or ""
        except Exception:
            test_id = ""
        test_id_lower = test_id.lower()

        score, reason = _score_apply_candidate(text, href)
        if test_id_lower:
            if "apply" in test_id_lower or "harmonised-apply-button" in test_id_lower:
                score += 4
                reason = f"{reason},data_testid_apply"

        if score < 3:
            continue
        if not href and not _looks_like_apply_text(text):
            continue
        if not href and score < 4:
            continue
        if not href:
            reason = f"{reason},text_only"

        candidates.append(
            {
                "node": node,
                "text": text,
                "href": href,
                "score": score,
                "reason": reason,
            }
        )

    candidates.sort(key=lambda item: item["score"], reverse=True)
    return candidates


def _find_strong_candidate(page):
    selectors = [
        "a[href*='/application/']",
        "a[href*='dynamic-apply']",
        "a[href*='workflow=SingleApply']",
        "a[href*='workflow=singleapply']",
        "a[href*='/application/external/']",
    ]
    for selector in selectors:
        try:
            locator = page.locator(selector)
            if locator.count() == 0:
                continue
            node = locator.first
            text = _best_element_text(node)
            href = node.get_attribute("href") or ""
            if href:
                score, reason = _score_apply_candidate(text, href)
                return {
                    "node": node,
                    "text": text,
                    "href": href,
                    "score": max(score, 8),
                    "reason": f"fast_path:{reason}",
                }
        except Exception:
            continue

    return None


def _find_stepstone_button_candidate(page):
    selectors = [
        "button[data-testid='harmonised-apply-button']",
        "button[data-testid*='apply']",
        "[role='button'][data-testid*='apply']",
    ]
    for selector in selectors:
        try:
            locator = page.locator(selector)
            if locator.count() == 0:
                continue
            node = locator.first
            text = _best_element_text(node)
            if not _looks_like_apply_text(text):
                continue
            score, reason = _score_apply_candidate(text, "")
            return {
                "node": node,
                "text": text,
                "href": "",
                "score": max(score, 5),
                "reason": f"button_fallback:{reason}",
            }
        except Exception:
            continue
    return None


def _best_element_text(node):
    candidates = []
    for attr in ["aria-label", "title", "value"]:
        try:
            value = safe_text(node.get_attribute(attr) or "")
        except Exception:
            value = ""
        if value:
            candidates.append(value)
    try:
        text = safe_text(node.inner_text(timeout=APPLY_BUTTON_TIMEOUT_MS))
        if text:
            candidates.append(text)
    except Exception:
        pass
    return candidates[0] if candidates else ""


def _click_apply_candidate(page, candidate):
    node = candidate["node"]
    text = candidate["text"]
    original_url = page.url
    click_diag = {
        "popup_wait_ms": 0.0,
        "primary_click_ms": 0.0,
        "force_click_ms": 0.0,
        "js_click_ms": 0.0,
        "post_click_detection_ms": 0.0,
        "click_path_used": "failed",
        "click_error": "",
    }

    target_url = ""
    try:
        target_url = node.get_attribute("href") or ""
    except Exception:
        target_url = ""
    if not target_url:
        try:
            target_url = node.get_attribute("data-href") or ""
        except Exception:
            target_url = ""
    if not target_url:
        try:
            target_url = node.get_attribute("data-url") or ""
        except Exception:
            target_url = ""
    if target_url:
        target_url = urljoin(page.url, target_url)
        parsed_target = urlparse(target_url)
        if (
            parsed_target.scheme not in {"http", "https"}
            or CONFIRMATION_PATTERN.search(parsed_target.path)
            or SUBMISSION_PATTERN.search(parsed_target.path)
        ):
            return text, "", None, "apply_link_not_allowed", click_diag
        click_diag["click_path_used"] = "direct_target"
        return text, target_url, None, "", click_diag

    try:
        button_type = (node.get_attribute("type") or "").lower()
    except Exception:
        button_type = ""
    if button_type == "submit" and node.evaluate("el => !!el.form"):
        return text, "", None, "apply_button_is_submit", click_diag
    if not may_open_apply(node):
        return text, "", None, "apply_button_not_allowed", click_diag

    def _detect_after_click(path_name):
        detection_started = time.perf_counter()
        waited = 0
        while waited <= APPLY_POST_CLICK_DETECTION_TIMEOUT_MS:
            current_url = page.url
            if current_url != original_url:
                click_diag["post_click_detection_ms"] = round(
                    (time.perf_counter() - detection_started) * 1000, 1
                )
                click_diag["click_path_used"] = path_name
                return current_url, page
            try:
                if page.locator("text=/Schritt\\s*\\d+/i").count() > 0:
                    click_diag["post_click_detection_ms"] = round(
                        (time.perf_counter() - detection_started) * 1000, 1
                    )
                    click_diag["click_path_used"] = path_name
                    return current_url, page
            except Exception:
                pass
            page.wait_for_timeout(APPLY_POST_CLICK_POLL_MS)
            waited += APPLY_POST_CLICK_POLL_MS

        click_diag["post_click_detection_ms"] = round(
            (time.perf_counter() - detection_started) * 1000, 1
        )
        return "", None

    try:
        node.scroll_into_view_if_needed(timeout=APPLY_BUTTON_TIMEOUT_MS)
    except Exception:
        pass
    try:
        node.wait_for_element_state("visible", timeout=APPLY_BUTTON_TIMEOUT_MS)
    except Exception:
        pass

    popup_page = None
    popup_started = time.perf_counter()
    click_diag["button_clicked"] = True
    try:
        with page.expect_popup(timeout=APPLY_POPUP_WAIT_TIMEOUT_MS) as popup_info:
            primary_started = time.perf_counter()
            node.click(timeout=APPLY_CLICK_TIMEOUT_MS, no_wait_after=True)
            click_diag["primary_click_ms"] = round(
                (time.perf_counter() - primary_started) * 1000, 1
            )
        popup_page = popup_info.value
    except PlaywrightTimeoutError:
        pass
    except Exception as exc:
        click_diag["click_error"] = str(exc)
    click_diag["popup_wait_ms"] = round((time.perf_counter() - popup_started) * 1000, 1)

    if popup_page is not None:
        click_diag["click_path_used"] = "popup"
        return text, popup_page.url, popup_page, "", click_diag

    same_tab_url, same_tab_page = _detect_after_click("primary_click")
    if same_tab_page is not None:
        return text, same_tab_url, same_tab_page, "", click_diag

    click_diag["click_path_used"] = "failed"
    return text, "", None, "apply_button_click_failed", click_diag
