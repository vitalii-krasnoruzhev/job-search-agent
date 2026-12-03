import json
from pathlib import Path
from urllib.parse import urljoin, urlparse

from apply.submission_guard import (
    CONFIRMATION_PATTERN,
    SUBMISSION_PATTERN,
    may_open_apply,
    page_shows_confirmation,
    read_only,
)

from apply.auth_detection import detect_authenticated_apply_state


DEFAULT_STEPSTONE_HOME_URL = "https://www.stepstone.de/"
DEFAULT_VALIDATION_GOTO_TIMEOUT_MS = 15000

AUTH_URL_SIGNALS = [
    "/login",
    "/signin",
    "/sign-in",
    "/register",
    "/anmelden",
    "/einloggen",
    "accounts.google.com",
    "oauth",
    "/login-registration",
    "/candidate/login",
]


def _as_project_root(project_root):
    if isinstance(project_root, Path):
        return project_root
    return Path(project_root)


def _safe_count(page, selector):
    try:
        return page.locator(selector).count()
    except Exception:
        return 0


def _is_auth_url(url):
    lowered = (url or "").lower()
    return any(token in lowered for token in AUTH_URL_SIGNALS)


def _find_validation_vacancy_url(project_root):
    root = _as_project_root(project_root)
    urls_path = root / "data" / "stepstone_urls.json"
    if urls_path.exists():
        try:
            urls = json.loads(urls_path.read_text(encoding="utf-8"))
        except Exception:
            urls = []
        if isinstance(urls, list):
            for item in urls:
                if isinstance(item, str) and "stepstone" in item and item.startswith("http"):
                    return item

    run_results_path = root / "data" / "run_results.json"
    if run_results_path.exists():
        try:
            rows = json.loads(run_results_path.read_text(encoding="utf-8"))
        except Exception:
            rows = []
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                link = row.get("link", "")
                if isinstance(link, str) and "stepstone" in link and link.startswith("http"):
                    return link
    return ""


def _detect_login_modal(page):
    script = """
    () => {
      const authTokens = ["anmelden", "einloggen", "login", "registrieren", "sign in"];
      const isVisible = (el) => {
        if (!el) return false;
        const style = window.getComputedStyle(el);
        if (!style) return false;
        if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") return false;
        const rect = el.getBoundingClientRect();
        return rect.width > 2 && rect.height > 2;
      };

      const containers = Array.from(
        document.querySelectorAll("[role='dialog'], .modal, [class*='modal'], [class*='overlay']")
      );

      for (const container of containers) {
        if (!isVisible(container)) continue;
        const text = (container.innerText || "").toLowerCase();
        const hasPassword = Array.from(container.querySelectorAll("input[type='password']")).some(isVisible);
        const hasAuthText = authTokens.some((t) => text.includes(t));
        if (hasPassword || hasAuthText) {
          return {
            detected: true,
            signal: (text || "modal_auth").slice(0, 140)
          };
        }
      }

      const visiblePassword = Array.from(document.querySelectorAll("input[type='password']")).some(isVisible);
      if (visiblePassword) {
        return { detected: true, signal: "visible_password_input" };
      }

      return { detected: false, signal: "" };
    }
    """
    try:
        result = page.evaluate(script) or {}
        return bool(result.get("detected")), result.get("signal", "")
    except Exception:
        return False, ""


def _detect_login_button_in_auth_context(page):
    script = """
    () => {
      const authTokens = ["anmelden", "einloggen", "login", "registrieren", "sign in", "create account"];
      const isVisible = (el) => {
        if (!el) return false;
        const style = window.getComputedStyle(el);
        if (!style) return false;
        if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") return false;
        const rect = el.getBoundingClientRect();
        return rect.width > 2 && rect.height > 2;
      };

      const roots = Array.from(
        document.querySelectorAll("header, nav, [role='navigation'], [data-testid*='header'], [class*='header']")
      );
      const scopes = roots.length ? roots : [document.body];

      for (const scope of scopes) {
        const nodes = Array.from(scope.querySelectorAll("a, button, [role='button']"));
        for (const node of nodes) {
          if (!isVisible(node)) continue;
          const text = (node.innerText || node.textContent || "").trim().toLowerCase();
          const aria = (node.getAttribute("aria-label") || "").trim().toLowerCase();
          const href = (node.getAttribute("href") || "").trim().toLowerCase();
          const hrefAuth = href.includes("/login") || href.includes("/signin") || href.includes("login-registration") || href.includes("/register");
          const textAuth = authTokens.some((t) => text.includes(t) || aria.includes(t));
          if (hrefAuth || textAuth) {
            return {
              detected: true,
              signal: (text || aria || href || "auth_cta").slice(0, 140)
            };
          }
        }
      }

      return { detected: false, signal: "" };
    }
    """
    try:
        result = page.evaluate(script) or {}
        return bool(result.get("detected")), result.get("signal", "")
    except Exception:
        return False, ""


def _find_apply_trigger(page):
    script = """
    () => {
      const applyTokens = [
        "jetzt bewerben",
        "schnell bewerben",
        "bewerbung starten",
        "bewerbung fortsetzen",
        "zur bewerbung",
        "bewerben",
        "apply"
      ];
      const negativeTokens = ["anmelden", "einloggen", "login", "registrieren", "newsletter"];
      const isVisible = (el) => {
        if (!el) return false;
        const style = window.getComputedStyle(el);
        if (!style) return false;
        if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") return false;
        const rect = el.getBoundingClientRect();
        return rect.width > 2 && rect.height > 2;
      };

      const nodes = Array.from(document.querySelectorAll("a, button, [role='button']"));
      const isApplyText = (text) => applyTokens.some((t) => text.includes(t));
      const isNegative = (text) => negativeTokens.some((t) => text.includes(t));

      for (const node of nodes) {
        if (!isVisible(node)) continue;
        const text = (node.innerText || node.textContent || "").trim().toLowerCase();
        const href = (node.getAttribute("href") || "").trim();
        const lowerHref = href.toLowerCase();
        if (isNegative(text)) continue;
        const strongHref = lowerHref.includes("/application/") || lowerHref.includes("dynamic-apply") || lowerHref.includes("workflow=");
        if (href && (strongHref || isApplyText(text))) {
          return { kind: "href", href, text: text.slice(0, 140) };
        }
      }

      for (const node of nodes) {
        if (!isVisible(node)) continue;
        const text = (node.innerText || node.textContent || "").trim().toLowerCase();
        if (!text || isNegative(text) || !isApplyText(text)) continue;
        return { kind: "button", text: text.slice(0, 140) };
      }

      return null;
    }
    """
    try:
        result = page.evaluate(script)
        return result if isinstance(result, dict) else None
    except Exception:
        return None


def _follow_apply_trigger(page, trigger, goto_timeout_ms):
    if not trigger:
        return False, ""

    kind = trigger.get("kind", "")
    if kind == "href":
        href = trigger.get("href", "")
        if not href:
            return False, ""
        target_url = urljoin(page.url, href)
        target_path = urlparse(target_url).path
        if CONFIRMATION_PATTERN.search(target_path) or SUBMISSION_PATTERN.search(target_path):
            return False, ""
        page.goto(target_url, wait_until="domcontentloaded", timeout=goto_timeout_ms)
        return True, target_url

    # Login validation must never be able to send an application.
    candidates = page.locator("button, [role='button']")
    try:
        allowed = [
            candidates.nth(i)
            for i in range(candidates.count())
            if candidates.nth(i).is_visible() and may_open_apply(candidates.nth(i))
        ]
    except Exception:
        return False, ""
    if not allowed:
        return False, ""
    with read_only(page.context) as guard:
        try:
            allowed[0].click(timeout=4000)
            page.wait_for_timeout(1500)
        except Exception:
            return False, ""
        if guard.blocked or page_shows_confirmation(page):
            return False, ""
    try:
        page.wait_for_load_state("domcontentloaded", timeout=4000)
    except Exception:
        pass
    return True, page.url


def _new_validation_result():
    return {
        "validation_strength": "strong",
        "validation_confidence": "high",
        "validation_classification": "strong_fail",
        "reusable_auth_confirmed": False,
        "profile_ready_for_reuse": False,
        "stepstone_logged_in": False,
        "auth_still_required": True,
        "login_modal_detected": False,
        "login_modal_detected_on_home": False,
        "login_modal_detected_in_apply_context": False,
        "login_button_visible_in_home_context": False,
        "login_button_visible_in_apply_context": False,
        "validation_vacancy_url": "",
        "validation_vacancy_opened": False,
        "apply_trigger_checked": False,
        "apply_trigger_found": False,
        "apply_trigger_followed": False,
        "auth_url_detected_on_home": False,
        "auth_url_detected_in_apply_context": False,
        "apply_password_input_visible": False,
        "authenticated_apply_page_detected": False,
        "application_summary_detected": False,
        "applicant_identity_visible": False,
        "cv_section_visible": False,
        "applyexpress_page_confirmed": False,
        "validation_overridden_by_stronger_positive_signal": False,
        "failure_reason": "",
        "signal_detail": "",
        "validation_error": "",
        "error": "",
        # compatibility aliases
        "passed": False,
        "reason": "",
        "vacancy_opened": False,
        "login_button_visible": False,
        "apply_context_login_button_visible": False,
    }


def run_strong_stepstone_auth_validation(
    context,
    project_root,
    stepstone_home_url=DEFAULT_STEPSTONE_HOME_URL,
    goto_timeout_ms=DEFAULT_VALIDATION_GOTO_TIMEOUT_MS,
    emit_logs=False,
    validation_label="runtime_revalidation",
):
    result = _new_validation_result()
    page = None
    root = _as_project_root(project_root)

    if emit_logs:
        print(f"Starting strong StepStone auth/session validation ({validation_label})")

    try:
        page = context.new_page()
        page.goto(
            stepstone_home_url,
            wait_until="domcontentloaded",
            timeout=goto_timeout_ms,
        )
        if emit_logs:
            print("Validation page opened")

        home_auth_url = _is_auth_url(page.url)
        home_modal_detected, home_modal_signal = _detect_login_modal(page)
        home_login_visible, home_login_signal = _detect_login_button_in_auth_context(page)

        result["auth_url_detected_on_home"] = home_auth_url
        result["login_modal_detected_on_home"] = home_modal_detected
        result["login_button_visible_in_home_context"] = home_login_visible
        result["login_button_visible"] = home_login_visible

        if emit_logs:
            if home_modal_signal:
                print(f"Logged-out signal detected: {home_modal_signal}")
            elif home_login_signal:
                print(f"Logged-out signal detected: {home_login_signal}")
            else:
                print("Logged-out signal detected: none")

        validation_vacancy_url = _find_validation_vacancy_url(root)
        result["validation_vacancy_url"] = validation_vacancy_url
        vacancy_opened = False
        if validation_vacancy_url:
            try:
                page.goto(
                    validation_vacancy_url,
                    wait_until="domcontentloaded",
                    timeout=goto_timeout_ms,
                )
                vacancy_opened = True
                if emit_logs:
                    print("Validation vacancy opened")
            except Exception as exc:
                if emit_logs:
                    print(f"Validation vacancy opened: no ({exc})")
        else:
            if emit_logs:
                print("Validation vacancy opened: no (no vacancy URL available)")

        result["validation_vacancy_opened"] = vacancy_opened
        result["vacancy_opened"] = vacancy_opened

        apply_trigger_checked = False
        apply_trigger_found = False
        apply_followed = False
        apply_auth_url_detected = False
        apply_modal_detected = False
        apply_modal_signal = ""
        apply_login_visible = False
        apply_login_signal = ""
        apply_password_input_visible = False
        authenticated_apply_signals = {
            "authenticated_apply_page_detected": False,
            "application_summary_detected": False,
            "applicant_identity_visible": False,
            "cv_section_visible": False,
            "applyexpress_page_confirmed": False,
        }

        if vacancy_opened:
            if emit_logs:
                print("Apply trigger auth check started")
            trigger = _find_apply_trigger(page)
            if trigger:
                apply_trigger_found = True
                try:
                    apply_followed, _ = _follow_apply_trigger(page, trigger, goto_timeout_ms)
                except Exception as exc:
                    apply_followed = False
                    if emit_logs:
                        print(f"Apply trigger follow failed: {exc}")
                apply_trigger_checked = True
            else:
                if emit_logs:
                    print("Apply trigger auth check started: no (apply trigger not found)")

            if apply_followed:
                apply_auth_url_detected = _is_auth_url(page.url)
                apply_modal_detected, apply_modal_signal = _detect_login_modal(page)
                apply_login_visible, apply_login_signal = _detect_login_button_in_auth_context(page)
                apply_password_input_visible = _safe_count(page, "input[type='password']") > 0
                authenticated_apply_signals = detect_authenticated_apply_state(
                    page,
                    text_timeout_ms=800,
                    max_text_chars=4000,
                )
            elif apply_trigger_found and emit_logs:
                print("Apply trigger auth check started: no (trigger follow failed)")

        strong_positive_apply_state = bool(
            authenticated_apply_signals.get("authenticated_apply_page_detected")
        )
        positive_override_used = bool(
            strong_positive_apply_state
            and not apply_auth_url_detected
            and not apply_modal_detected
            and not apply_password_input_visible
            and (apply_login_visible or home_login_visible)
        )
        effective_home_login_visible = home_login_visible
        effective_apply_login_visible = apply_login_visible
        if positive_override_used:
            effective_home_login_visible = False
            effective_apply_login_visible = False

        auth_still_required = bool(
            home_auth_url
            or home_modal_detected
            or effective_home_login_visible
            or apply_auth_url_detected
            or apply_modal_detected
            or effective_apply_login_visible
            or apply_password_input_visible
        )

        reusable_auth_confirmed_standard = bool(
            not home_auth_url
            and not home_modal_detected
            and not effective_home_login_visible
            and vacancy_opened
            and apply_trigger_checked
            and apply_trigger_found
            and apply_followed
            and not apply_auth_url_detected
            and not apply_modal_detected
            and not effective_apply_login_visible
            and not apply_password_input_visible
        )
        reusable_auth_confirmed_positive = bool(
            vacancy_opened
            and apply_trigger_checked
            and apply_trigger_found
            and apply_followed
            and strong_positive_apply_state
            and not apply_auth_url_detected
            and not apply_modal_detected
            and not apply_password_input_visible
        )
        reusable_auth_confirmed = bool(
            reusable_auth_confirmed_standard or reusable_auth_confirmed_positive
        )

        failure_reason = ""
        if not validation_vacancy_url:
            failure_reason = "validation_vacancy_missing"
        elif not vacancy_opened:
            failure_reason = "validation_vacancy_open_failed"
        elif not apply_trigger_found:
            failure_reason = "apply_trigger_missing"
        elif not apply_followed:
            failure_reason = "apply_trigger_follow_failed"
        elif apply_auth_url_detected:
            failure_reason = "auth_url_detected_in_apply_context"
        elif apply_modal_detected:
            failure_reason = "login_modal_detected_in_apply_context"
        elif effective_apply_login_visible:
            failure_reason = "login_button_visible_in_apply_context"
        elif apply_password_input_visible:
            failure_reason = "password_input_visible_in_apply_context"
        elif home_modal_detected:
            failure_reason = "login_modal_detected_on_home"
        elif effective_home_login_visible:
            failure_reason = "login_button_visible_on_home"
        elif home_auth_url:
            failure_reason = "auth_url_detected_on_home"

        signal_detail = ""
        if failure_reason:
            signal_detail = next(
                (
                    signal
                    for signal in [
                        apply_modal_signal,
                        apply_login_signal,
                        home_modal_signal,
                        home_login_signal,
                    ]
                    if signal
                ),
                "",
            )
            if signal_detail and emit_logs:
                print(f"Validation signal detail: {signal_detail}")

        classification = "strong_pass" if reusable_auth_confirmed else "strong_fail"
        confidence = "high"
        if not reusable_auth_confirmed and failure_reason in {
            "validation_vacancy_missing",
            "validation_vacancy_open_failed",
            "apply_trigger_missing",
            "apply_trigger_follow_failed",
        }:
            classification = "strong_inconclusive_fail"
            confidence = "medium"

        result.update(
            {
                "validation_confidence": confidence,
                "validation_classification": classification,
                "reusable_auth_confirmed": reusable_auth_confirmed,
                "profile_ready_for_reuse": reusable_auth_confirmed,
                "stepstone_logged_in": reusable_auth_confirmed,
                "auth_still_required": auth_still_required,
                "login_modal_detected": home_modal_detected or apply_modal_detected,
                "login_modal_detected_in_apply_context": apply_modal_detected,
                "login_button_visible_in_apply_context": apply_login_visible,
                "authenticated_apply_page_detected": authenticated_apply_signals.get(
                    "authenticated_apply_page_detected", False
                ),
                "application_summary_detected": authenticated_apply_signals.get(
                    "application_summary_detected", False
                ),
                "applicant_identity_visible": authenticated_apply_signals.get(
                    "applicant_identity_visible", False
                ),
                "cv_section_visible": authenticated_apply_signals.get(
                    "cv_section_visible", False
                ),
                "applyexpress_page_confirmed": authenticated_apply_signals.get(
                    "applyexpress_page_confirmed", False
                ),
                "validation_overridden_by_stronger_positive_signal": positive_override_used,
                "apply_trigger_checked": apply_trigger_checked,
                "apply_trigger_found": apply_trigger_found,
                "apply_trigger_followed": apply_followed,
                "auth_url_detected_in_apply_context": apply_auth_url_detected,
                "apply_password_input_visible": apply_password_input_visible,
                "failure_reason": failure_reason or "",
                "signal_detail": signal_detail,
                # compatibility aliases
                "passed": reusable_auth_confirmed,
                "reason": failure_reason or "",
                "apply_context_login_button_visible": apply_login_visible,
            }
        )

        return result
    except Exception as exc:
        result["failure_reason"] = "validation_exception"
        result["reason"] = "validation_exception"
        result["validation_error"] = str(exc)
        result["error"] = str(exc)
        if emit_logs:
            print(f"Validation exception: {exc}")
        return result
    finally:
        if page is not None:
            try:
                page.close()
            except Exception:
                pass


def print_auth_validation_summary(result, label="Auth validation summary"):
    print(label + ":")
    print(f"- validation_strength: {result.get('validation_strength', 'strong')}")
    print(f"- validation_confidence: {result.get('validation_confidence', 'high')}")
    print(f"- validation_classification: {result.get('validation_classification', 'strong_fail')}")
    print(
        f"- reusable_auth_confirmed: {'yes' if result.get('reusable_auth_confirmed') else 'no'}"
    )
    print(
        f"- validation_vacancy_opened: {'yes' if result.get('validation_vacancy_opened') else 'no'}"
    )
    print(
        f"- apply_trigger_checked: {'yes' if result.get('apply_trigger_checked') else 'no'}"
    )
    print(
        f"- login_modal_detected: {'yes' if result.get('login_modal_detected') else 'no'}"
    )
    print(
        "- login_button_visible_in_apply_context: "
        f"{'yes' if result.get('login_button_visible_in_apply_context') else 'no'}"
    )
    print(
        "- authenticated_apply_page_detected: "
        f"{'yes' if result.get('authenticated_apply_page_detected') else 'no'}"
    )
    print(
        "- application_summary_detected: "
        f"{'yes' if result.get('application_summary_detected') else 'no'}"
    )
    print(
        "- applicant_identity_visible: "
        f"{'yes' if result.get('applicant_identity_visible') else 'no'}"
    )
    print(
        "- cv_section_visible: "
        f"{'yes' if result.get('cv_section_visible') else 'no'}"
    )
    print(
        "- applyexpress_page_confirmed: "
        f"{'yes' if result.get('applyexpress_page_confirmed') else 'no'}"
    )
    print(
        "- validation_overridden_by_stronger_positive_signal: "
        f"{'yes' if result.get('validation_overridden_by_stronger_positive_signal') else 'no'}"
    )
    print(
        "- failure_reason: "
        + (result.get("failure_reason") or "none")
    )
