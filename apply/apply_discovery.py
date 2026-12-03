"""Opens selected vacancies and stops before the final button."""
import time
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from apply.apply_candidates import (
    _click_apply_candidate,
    _collect_apply_candidates,
    _find_stepstone_button_candidate,
    _find_strong_candidate,
)
from apply.apply_flow_classifier import classify_apply_flow
from apply.auth_detection import detect_auth_gate, detect_authenticated_apply_state
from apply.auth_recovery_policy import assess_global_revalidation_result
from apply.bootstrap_recovery import (
    recover_auth_via_real_bootstrap,
    validate_persistent_profile_context,
)
from apply.browser_session import (
    _build_persistent_launch_plan,
    _cleanup_all_context_pages,
    _cleanup_startup_profile_pages_keep_one,
    _cleanup_vacancy_pages,
    _launch_persistent_profile_context,
    _maybe_pause_before_cleanup,
    _probe_os_default_chrome_path,
    _safe_close,
)
from apply.constants import (
    APPLY_CANDIDATE_LIMIT,
    APPLY_FIELD_TIMEOUT_MS,
    APPLY_GOTO_TIMEOUT_MS,
    APPLY_MAX_ATTEMPTS,
    GLOBAL_AUTH_REVALIDATION_THRESHOLD,
    HEADLESS,
    POST_CLICK_PAGE_READY_TIMEOUT_MS,
    STEPSTONE_HOME_URL,
)
from apply.entry_diagnostics import (
    _apply_target_page_diagnostics,
    _apply_transition_failure_diagnostics,
    _auth_override_used_by_stronger_apply_signal,
    _classify_vacancy_level_auth_issue,
    _skip_reason_for_local_auth_classification,
    _skip_reason_for_stepstone_variant,
)
from apply.form_fields import _detect_field_kind
from apply.page_reading import (
    _count_meaningful_fields,
    _extract_domain,
    _extract_form_fields,
    _find_form_container,
    _get_body_snippet,
    _get_page_text,
    _is_stepstone_domain,
    _resolve_file_path,
    _resolve_project_path,
    _validate_transition,
    _wait_for_apply_render,
)
from apply.submission_guard import (
    CLICK,
    MANUAL,
    SubmissionGuard,
    WIZARD,
    page_shows_confirmation,
)
from apply.transition_classification import classify_target_page, classify_transition_failure
from apply.wizard import (
    _detect_wizard_step,
    _detect_wizard_step_type,
    _handle_stepstone_wizard,
    _has_clear_apply_context,
    _is_step1_ready,
    _wait_for_step1_ready_fast,
)
from core.config import cv_for_track
from core.storage import save_json
from core.text import safe_text


def run_apply_discovery(ranked_items, settings, diagnostics_path, ledger):
    if not ranked_items:
        save_json(diagnostics_path, [])
        print(f"Diagnostics written to {diagnostics_path}")
        return []

    scan_limit = int(settings.get("apply_discovery_scan_limit", 10))
    target_matches = int(settings.get("apply_discovery_target_matches", 1))
    supported_flows = settings.get("supported_apply_flows", ["stepstone_single_apply"])
    follow_external = bool(settings.get("apply_follow_external_links", True))

    debug_output = bool(settings.get("test_debug_output", False))
    test_mode = bool(settings.get("test_mode", False))
    candidate_limit = APPLY_CANDIDATE_LIMIT + 2 if test_mode else APPLY_CANDIDATE_LIMIT
    autofill_values = settings.get("autofill_values", {})
    cv_file_path = _resolve_file_path(settings.get("cv_file_path", ""))
    pause_before_cleanup = bool(
        settings.get("pause_before_cleanup_on_safe_presubmit", False)
    )
    continue_after_safe_presubmit = bool(
        settings.get("continue_scanning_after_safe_presubmit", False)
    )
    if debug_output and cv_file_path:
        print(f"Configured CV path: {cv_file_path}")
    if debug_output:
        print(f"Pause before cleanup enabled: {'yes' if pause_before_cleanup else 'no'}")
        print(
            "Continue scanning after safe pre-submit: "
            f"{'yes' if continue_after_safe_presubmit else 'no'}"
        )
        print("Hard no-submit guard active: yes")
    print("")
    print("Running apply discovery...")
    print(f"Apply discovery scan limit: {scan_limit}")
    print(f"Apply discovery target matches: {target_matches}")
    print(f"Supported apply flows: {supported_flows}")
    results = []
    supported_found = 0
    guard = SubmissionGuard()
    attempt = {"link": "", "entry": None, "stop": False}

    def note_submission(entry):
        """Sticky: once a page looked like a sent application, it stays recorded."""
        flags = (
            entry.get("confirmation_like_page_detected")
            or entry.get("apply_flow_type") == "stepstone_confirmation_success"
            or entry.get("wizard_stop_reason") == "unexpected_confirmation_success_page"
        )
        if flags or (
            context is not None and any(page_shows_confirmation(p) for p in list(context.pages))
        ):
            entry["possible_submission_detected"] = True
        return entry.get("possible_submission_detected", False)

    def settle_attempt():
        entry = attempt["entry"]
        if not attempt["link"] or entry is None:
            return
        possibly_sent = bool(
            entry.get("possible_submission_detected") or entry.get("manual_review_opened")
        )
        entry["final_submit_attempted"] = bool(entry.get("possible_submission_detected"))
        entry["submission_requests_blocked"] = list(guard.blocked)
        entry["wizard_write_requests"] = list(guard.passed_writes)
        reason = (
            entry.get("wizard_stop_reason") or entry.get("skip_reason") or "unclassified"
        )
        if possibly_sent:
            attempt["stop"] = bool(entry.get("possible_submission_detected"))
            print("WARNING: the application may have been sent. Check it by hand.")
            print(f"- {entry.get('company', '')}: {entry.get('vacancy_title', '')}")
        ledger.settle(attempt["link"], possibly_sent, reason)
        save_json(diagnostics_path, results)
        attempt["link"], attempt["entry"] = "", None

    def pause_for_person(entry, enabled):
        guard.mode = MANUAL
        try:
            if _maybe_pause_before_cleanup(entry, enabled, debug_output):
                entry["manual_review_opened"] = True
        finally:
            guard.mode = CLICK
        note_submission(entry)

    storage_state_path = settings.get("stepstone_storage_state_path", "")
    authenticated_requested = bool(settings.get("apply_use_authenticated_session", False))
    chrome_profile_requested = bool(settings.get("apply_use_chrome_profile", False))
    chrome_user_data_dir = settings.get("chrome_user_data_dir", "")
    chrome_profile_directory = settings.get("chrome_profile_directory", "")
    chrome_executable_path = settings.get("chrome_executable_path", "")
    auto_bootstrap_if_profile_invalid = bool(
        settings.get("auto_bootstrap_if_profile_invalid", True)
    )
    browser_engine = str(settings.get("browser_engine", "auto") or "auto").strip().lower()
    if browser_engine not in {"auto", "chrome", "edge", "chromium"}:
        browser_engine = "auto"
    resolved_storage_path = ""
    storage_found = False
    if storage_state_path:
        resolved_storage_path = str(
            (Path(__file__).resolve().parents[1] / storage_state_path).resolve()
        )
        storage_found = Path(resolved_storage_path).exists()

    chrome_dir_resolved = ""
    chrome_dir_found = False
    chrome_dir_is_system = False
    chrome_dir_has_data = False
    if chrome_user_data_dir:
        chrome_dir_resolved = _resolve_project_path(chrome_user_data_dir)
        normalized_path = chrome_dir_resolved.replace("/", "\\").lower()
        if "\\google\\chrome\\user data" in normalized_path:
            chrome_dir_is_system = True
        chrome_dir_found = Path(chrome_dir_resolved).exists() and not chrome_dir_is_system
        if chrome_dir_found:
            try:
                chrome_dir_has_data = any(Path(chrome_dir_resolved).iterdir())
            except Exception:
                chrome_dir_has_data = False
    chrome_exec_resolved = ""
    chrome_exec_found = False
    if chrome_executable_path:
        chrome_exec_resolved = str(Path(chrome_executable_path).expanduser().resolve())
        chrome_exec_found = Path(chrome_exec_resolved).exists()
    (
        os_default_chrome_path,
        os_default_chrome_found,
        os_default_candidates,
    ) = _probe_os_default_chrome_path(browser_engine)

    print(f"Authenticated apply session enabled: {'yes' if authenticated_requested else 'no'}")
    print(f"Chrome profile mode enabled: {'yes' if chrome_profile_requested else 'no'}")
    print(f"Browser engine requested: {browser_engine}")
    print(f"Auto bootstrap enabled: {'yes' if auto_bootstrap_if_profile_invalid else 'no'}")
    if chrome_profile_requested:
        print(
            f"Isolated Chrome user data dir: {chrome_dir_resolved or '(not set)'}"
        )
        print(
            f"Isolated Chrome user data dir found: {'yes' if chrome_dir_found else 'no'}"
        )
        if chrome_dir_is_system:
            print(
                "Warning: chrome_user_data_dir points to system Chrome User Data. "
                "Use an isolated project-owned directory instead."
            )
        print(
            f"Bootstrap required: {'yes' if (not chrome_dir_found or not chrome_dir_has_data) else 'no'}"
        )
    print(
        "OS-aware browser path probe result: "
        f"{'found' if os_default_chrome_found else 'not_found'}"
    )
    if debug_output and os_default_candidates:
        print("OS-aware path candidates: " + ", ".join(os_default_candidates))
    if os_default_chrome_found:
        print(f"OS-aware browser path selected: {os_default_chrome_path}")
    print(f"Chrome executable path found: {'yes' if chrome_exec_found else 'no'}")
    if chrome_profile_directory:
        print(f"Chrome profile directory: {chrome_profile_directory}")
    print(f"Storage state file found: {'yes' if storage_found else 'no'}")
    chrome_profile_config_valid = bool(chrome_dir_resolved) and not chrome_dir_is_system
    session_mode = "none"
    auth_strategy_selected = "none"
    storage_state_validation_attempted = False
    storage_state_validation_passed = False
    storage_state_validation_result = "not_checked"
    storage_state_validation_meta = {}
    fallback_to_chrome_profile = False

    chrome_launch_used = "none"
    persistent_launch_failed = False
    profile_validation_result = "not_checked"
    profile_validation_meta = {}
    browser = None
    project_root = Path(__file__).resolve().parents[1]

    def _validate_profile_context_for_apply(
        current_context,
        validation_label="runtime_revalidation",
    ):
        return validate_persistent_profile_context(
            context=current_context,
            project_root=project_root,
            stepstone_home_url=STEPSTONE_HOME_URL,
            goto_timeout_ms=APPLY_GOTO_TIMEOUT_MS,
            debug_output=debug_output,
            validation_label=validation_label,
        )

    with sync_playwright() as playwright:
        context = None
        if authenticated_requested and storage_found:
            storage_state_validation_attempted = True
            browser = playwright.chromium.launch(headless=HEADLESS)
            try:
                context = browser.new_context(
                    storage_state=resolved_storage_path, service_workers="block"
                )
            except Exception as exc:
                context = None
                storage_state_validation_result = "profile_launch_failed"
                storage_state_validation_meta = {
                    "error": f"storage_state_context_launch_failed: {exc}"
                }
                print(f"Storage state validation: failed")
                print(
                    "Storage state validation detail: "
                    f"{storage_state_validation_meta['error']}"
                )
            else:
                storage_state_validation_result, storage_state_validation_meta = (
                    _validate_profile_context_for_apply(
                        context, validation_label="storage_state_validation"
                    )
                )
                storage_state_validation_passed = (
                    storage_state_validation_result == "profile_valid"
                )
                print(
                    f"Storage state validation: {'passed' if storage_state_validation_passed else 'failed'}"
                )
                if not storage_state_validation_passed:
                    try:
                        context.close()
                    except Exception:
                        pass
                    context = None

            if storage_state_validation_passed and context is not None:
                session_mode = "storage_state"
                auth_strategy_selected = "storage_state"
                profile_validation_result = "profile_valid"
                profile_validation_meta = storage_state_validation_meta
            else:
                fallback_to_chrome_profile = bool(
                    chrome_profile_requested and chrome_profile_config_valid
                )
                try:
                    browser.close()
                except Exception:
                    pass
                browser = None
        elif authenticated_requested and not storage_found:
            print("Storage state validation: failed")
            print("Storage state validation detail: storage_state_file_missing")
            fallback_to_chrome_profile = bool(
                chrome_profile_requested and chrome_profile_config_valid
            )

        if session_mode != "storage_state" and chrome_profile_requested and chrome_profile_config_valid:
            context = None
            if chrome_profile_config_valid:
                try:
                    Path(chrome_dir_resolved).mkdir(parents=True, exist_ok=True)
                except Exception as exc:
                    print(f"Warning: Could not prepare chrome_user_data_dir: {exc}")
                chrome_dir_found = Path(chrome_dir_resolved).exists()
                try:
                    chrome_dir_has_data = any(Path(chrome_dir_resolved).iterdir())
                except Exception:
                    chrome_dir_has_data = False
            else:
                chrome_dir_has_data = False

            profile_validation_result = (
                "profile_missing" if not chrome_dir_has_data else "not_checked"
            )
            if not chrome_profile_config_valid:
                profile_validation_result = "profile_missing"

            (
                context,
                chrome_launch_used,
                launch_errors,
                launch_plan,
            ) = _launch_persistent_profile_context(
                playwright,
                chrome_dir_resolved,
                chrome_profile_directory,
                browser_engine,
                chrome_exec_resolved,
                chrome_exec_found,
                os_default_chrome_path,
                os_default_chrome_found,
            )
            if context is None:
                profile_validation_result = "profile_launch_failed"
            else:
                profile_validation_result, profile_validation_meta = (
                    _validate_profile_context_for_apply(context)
                )

            if debug_output:
                print("Persistent launch plan: " + ", ".join(launch_plan))
            for launch_step, launch_error in launch_errors.items():
                if launch_step == "configured_path":
                    print(f"Warning: Configured executable launch failed: {launch_error}")
                elif launch_step == "os_default_path":
                    print(f"Warning: OS default browser path launch failed: {launch_error}")
                elif launch_step == "chrome_channel":
                    print(f"Warning: Chrome channel launch failed: {launch_error}")
                elif launch_step == "edge_channel":
                    print(f"Warning: Edge channel launch failed: {launch_error}")
                elif launch_step == "chromium_fallback":
                    print(f"Warning: Chromium profile launch failed: {launch_error}")

            print(f"Profile validation result: {profile_validation_result}")
            if (
                profile_validation_result != "profile_valid"
                and auto_bootstrap_if_profile_invalid
            ):
                bootstrap_reason = "not_authenticated"
                if profile_validation_result == "profile_missing":
                    bootstrap_reason = "missing"
                elif profile_validation_result == "profile_launch_failed":
                    bootstrap_reason = "launch_failed"
                (
                    context,
                    chrome_launch_used_retry,
                    profile_validation_result,
                    profile_validation_meta,
                    _,
                ) = recover_auth_via_real_bootstrap(
                    playwright=playwright,
                    context=context,
                    reason=bootstrap_reason,
                    debug_output=debug_output,
                    chrome_dir_resolved=chrome_dir_resolved,
                    chrome_profile_directory=chrome_profile_directory,
                    browser_engine=browser_engine,
                    chrome_exec_resolved=chrome_exec_resolved,
                    chrome_exec_found=chrome_exec_found,
                    os_default_chrome_path=os_default_chrome_path,
                    os_default_chrome_found=os_default_chrome_found,
                    launch_persistent_profile_context=_launch_persistent_profile_context,
                    validate_profile_context=_validate_profile_context_for_apply,
                )
                if chrome_launch_used_retry != "none":
                    chrome_launch_used = chrome_launch_used_retry

            if profile_validation_result != "profile_valid":
                persistent_launch_failed = True
            else:
                session_mode = "chrome_profile"
                auth_strategy_selected = "chrome_profile"
        else:
            if session_mode != "storage_state":
                browser = playwright.chromium.launch(headless=HEADLESS)
                context = browser.new_context(service_workers="block")
                chrome_launch_used = "none"
                session_mode = "none"
                auth_strategy_selected = "none"

        if not storage_state_validation_attempted:
            print("Storage state validation: skipped")
        print(
            f"Falling back to chrome_profile: {'yes' if fallback_to_chrome_profile else 'no'}"
        )
        print(f"auth strategy selected: {auth_strategy_selected}")
        print(f"Authenticated apply session mode: {session_mode}")
        global_auth_already_valid = bool(
            session_mode == "storage_state"
            and storage_state_validation_passed
            and profile_validation_result == "profile_valid"
        )
        global_auth_issue_count = 0
        print(f"global_auth_already_valid: {'yes' if global_auth_already_valid else 'no'}")
        if global_auth_already_valid:
            print(
                "Per-vacancy auth recovery suppression enabled while storage_state stays globally valid"
            )

        launch_plan_for_logs = _build_persistent_launch_plan(
            browser_engine,
            chrome_exec_resolved,
            chrome_exec_found,
            os_default_chrome_found,
        )
        chrome_exec_attempted = "configured_path" in launch_plan_for_logs
        default_path_attempted = "os_default_path" in launch_plan_for_logs
        chrome_channel_attempted = "chrome_channel" in launch_plan_for_logs
        edge_channel_attempted = "edge_channel" in launch_plan_for_logs

        if session_mode == "chrome_profile":
            print("Chrome profile launch headful: yes")
            print(f"Chrome executable launch attempted: {'yes' if chrome_exec_attempted else 'no'}")
            print(
                f"OS default browser path launch attempted: {'yes' if default_path_attempted else 'no'}"
            )
            print(f"Chrome channel launch attempted: {'yes' if chrome_channel_attempted else 'no'}")
            print(f"Edge channel launch attempted: {'yes' if edge_channel_attempted else 'no'}")
        if chrome_profile_requested:
            print(
                f"Using isolated Chrome profile: {'yes' if chrome_launch_used != 'none' else 'no'}"
            )
            print(
                f"Persistent launch failed gracefully: {'yes' if persistent_launch_failed else 'no'}"
            )
        print(f"Browser launch method selected: {chrome_launch_used}")
        print(
            f"Using Chrome via executable_path: {'yes' if chrome_launch_used == 'configured_path' else 'no'}"
        )
        print(
            f"Using Chrome via OS default path: {'yes' if chrome_launch_used == 'os_default_path' else 'no'}"
        )
        print(
            f"Using Chrome via channel: {'yes' if chrome_launch_used == 'chrome_channel' else 'no'}"
        )
        print(f"Using Edge via channel: {'yes' if chrome_launch_used == 'edge_channel' else 'no'}")
        print(f"Using Chromium fallback: {'yes' if chrome_launch_used == 'chromium_fallback' else 'no'}")

        if persistent_launch_failed:
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass
            save_json(diagnostics_path, [])
            print(f"Diagnostics written to {diagnostics_path}")
            return []

        startup_pages_before_cleanup = 0
        startup_pages_kept_alive = 0
        startup_pages_closed = 0
        startup_cleanup_strategy = "not_applicable"
        if session_mode == "chrome_profile":
            (
                startup_pages_before_cleanup,
                startup_pages_kept_alive,
                startup_pages_closed,
                startup_cleanup_strategy,
            ) = _cleanup_startup_profile_pages_keep_one(context)
        if debug_output:
            print(f"Startup profile pages before cleanup: {startup_pages_before_cleanup}")
            print(f"Startup profile pages kept alive: {startup_pages_kept_alive}")
            print(f"Startup profile pages closed: {startup_pages_closed}")
            print(f"Startup cleanup strategy: {startup_cleanup_strategy}")

        abort_scan_due_to_auth_recovery_failure = False
        for index, item in enumerate(ranked_items[:scan_limit], start=1):
            settle_attempt()
            if attempt["stop"]:
                print("Run stopped: an application may have been sent.")
                break
            baseline_page_ids = {id(existing) for existing in list(context.pages)}
            vacancy = item.get("vacancy", item)
            score = item.get("score", 0) if isinstance(item, dict) else 0
            title = vacancy.get("title", "Untitled role")
            company = vacancy.get("company", "")
            link = vacancy.get("link", "")
            print(f"Discovering apply flow for ranked vacancy #{index}: {title}")
            entry = {
                "vacancy_title": title,
                "company": company,
                "score": score,
                "source_link": link,
                "scan_index": index,
                "apply_button_found": False,
                "authenticated_session_requested": authenticated_requested,
                "authenticated_session_used": session_mode == "storage_state",
                "storage_state_found": storage_found,
                "chrome_profile_requested": chrome_profile_requested,
                "chrome_profile_used": session_mode == "chrome_profile",
                "auth_strategy_selected": auth_strategy_selected,
                "global_auth_already_valid": global_auth_already_valid,
                "auth_recovery_suppressed_due_to_valid_storage_state": False,
                "vacancy_level_auth_issue_classification": "",
                "skipped_due_to_local_auth_variant": False,
                "global_revalidation_required": False,
                "global_revalidation_classification": "",
                "global_auth_trust_retained": global_auth_already_valid,
                "bootstrap_blocked_due_to_weak_evidence": False,
                "revalidation_failure_strength": "",
                "auth_recovery_trigger_evidence": "",
                "chrome_executable_found": chrome_exec_found,
                "chrome_launch_method": chrome_launch_used,
                "vacancy_auth_required_detected": False,
                "vacancy_auth_modal_detected": False,
                "vacancy_auth_text_matches": [],
                "vacancy_auth_signals_found": [],
                "post_click_auth_url": "",
                "post_click_auth_title": "",
                "post_click_auth_body_snippet": "",
                "auth_stage_detected": "none",
                "click_attempted": False,
                "click_succeeded": False,
                "click_path_used": "",
                "popup_wait_ms": 0.0,
                "primary_click_ms": 0.0,
                "force_click_ms": 0.0,
                "js_click_ms": 0.0,
                "post_click_detection_ms": 0.0,
                "apply_click_total_ms": 0.0,
                "post_click_page_ready_ms": 0.0,
                "post_click_auth_gate_check_ms": 0.0,
                "early_flow_classification_ms": 0.0,
                "step1_ready_check_ms": 0.0,
                "render_wait_total_ms": 0.0,
                "transition_validated": False,
                "transition_failure_reason": "",
                "transition_failure_stage": "",
                "apply_transition_classification": "",
                "page_changed_after_click": False,
                "same_page_after_click": False,
                "popup_opened": False,
                "apply_context_detected": False,
                "step1_detected_immediately": False,
                "immediate_wizard_handling_used": False,
                "unsupported_flow_classified_early": False,
                "render_wait_skipped": False,
                "fast_skip_applied": False,
                "apply_button_text": "",
                "apply_target_url": "",
                "apply_target_domain": "",
                "target_page_classification": "",
                "non_application_target_detected": False,
                "stepstone_apply_variant_detected": "",
                "confirmation_like_page_detected": False,
                "candidate_rejected_reason": "",
                "discovered_page_url": "",
                "discovered_page_title": "",
                "apply_flow_type": "unknown",
                "supported_for_autofill": False,
                "skip_reason": "",
                "candidate_count_found": 0,
                "candidate_count_considered": 0,
                "candidate_attempts_made": 0,
                "candidate_rank_reason": "",
                "candidate_attempt_reasons": [],
                "fallback_used": False,
                "strong_candidate_found": False,
                "form_detected": False,
                "form_container_selector": "",
                "form_fields": [],
                "field_count_meaningful": 0,
                "file_inputs_found": 0,
                "submit_buttons_found": 0,
                "step_label": "",
                "autofill_attempted": False,
                "autofilled_fields": [],
                "skipped_fields": [],
                "file_handling_attempted": False,
                "cv_status": "not_attempted",
                "cover_letter_status": "not_attempted",
                "cover_letter_widget_found": False,
                "cover_letter_hidden_input_found": False,
                "resolved_cover_letter_path": "",
                "cover_letter_file_exists": False,
                "cover_letter_path_source": "missing",
                "cover_letter_upload_skipped_missing_path": False,
                "wizard_supported": False,
                "wizard_step_label": "",
                "wizard_step_reached": "",
                "wizard_step_type": "",
                "salutation_step_start_ms": 0.0,
                "salutation_options_read_ms": 0.0,
                "salutation_select_ms": 0.0,
                "salutation_total_ms": 0.0,
                "salutation_option_count": 0,
                "salutation_matched_option_label": "",
                "salutation_select_exception": "",
                "wizard_step_clicks": 0,
                "wizard_final_state": "",
                "wizard_stop_reason": "",
                "final_submit_attempted": False,
                "final_submit_button_seen": False,
                "final_submit_blocked": False,
                "unknown_flow_step_indicator": False,
                "unknown_flow_note": "",
                "authenticated_apply_page_detected": False,
                "application_summary_detected": False,
                "applicant_identity_visible": False,
                "cv_section_visible": False,
                "applyexpress_page_confirmed": False,
                "validation_overridden_by_stronger_positive_signal": False,
                "notes": [],
            }
            entry_appended = False

            if not link:
                entry["notes"].append("missing_link")
                results.append(entry)
                entry_appended = True
                continue

            page = context.new_page()
            target_page = None
            try:
                page.goto(link, wait_until="domcontentloaded", timeout=APPLY_GOTO_TIMEOUT_MS)
            except Exception as exc:
                entry["notes"].append(f"open_failed: {exc}")
                results.append(entry)
                entry_appended = True
                _cleanup_vacancy_pages(context, baseline_page_ids, debug_output)
                continue

            auth_required, auth_modal, auth_signals = detect_auth_gate(page)
            entry["vacancy_auth_required_detected"] = auth_required
            entry["vacancy_auth_modal_detected"] = auth_modal
            entry["vacancy_auth_text_matches"] = auth_signals
            entry["vacancy_auth_signals_found"] = auth_signals
            entry["validation_overridden_by_stronger_positive_signal"] = (
                entry["validation_overridden_by_stronger_positive_signal"]
                or _auth_override_used_by_stronger_apply_signal(
                    auth_required, auth_modal, auth_signals
                )
            )
            if auth_required:
                entry["auth_stage_detected"] = "vacancy_open"
                if global_auth_already_valid:
                    global_auth_issue_count += 1
                    auth_issue_classification = _classify_vacancy_level_auth_issue(
                        url=page.url,
                        domain=_extract_domain(page.url),
                        auth_signals=auth_signals,
                        stage="vacancy_open",
                        flow_hint=entry.get("apply_flow_type", "unknown"),
                    )
                    entry["global_auth_already_valid"] = True
                    entry["auth_recovery_suppressed_due_to_valid_storage_state"] = True
                    entry["vacancy_level_auth_issue_classification"] = auth_issue_classification
                    entry["skipped_due_to_local_auth_variant"] = True
                    entry["global_revalidation_classification"] = "local_vacancy_flow_noise"
                    entry["global_auth_trust_retained"] = True
                    entry["bootstrap_blocked_due_to_weak_evidence"] = True
                    entry["revalidation_failure_strength"] = "none"
                    entry["auth_recovery_trigger_evidence"] = auth_issue_classification
                    entry["global_revalidation_required"] = (
                        global_auth_issue_count >= GLOBAL_AUTH_REVALIDATION_THRESHOLD
                    )
                    print("global_auth_already_valid: yes")
                    print("auth_recovery_suppressed_due_to_valid_storage_state: yes")
                    print(
                        "vacancy_level_auth_issue_classification: "
                        f"{entry['vacancy_level_auth_issue_classification']}"
                    )
                    print("skipped_due_to_local_auth_variant: yes")
                    print(
                        "global_revalidation_required: "
                        f"{'yes' if entry['global_revalidation_required'] else 'no'}"
                    )

                    if entry["global_revalidation_required"]:
                        print(
                            "Repeated vacancy-level auth issues detected while storage_state is valid"
                        )
                        print("Running global storage_state revalidation before any bootstrap")
                        (
                            global_revalidation_result,
                            global_revalidation_meta,
                        ) = _validate_profile_context_for_apply(
                            context, validation_label="storage_state_global_revalidation"
                        )
                        revalidation_decision = assess_global_revalidation_result(
                            global_revalidation_result,
                            global_revalidation_meta,
                        )
                        entry["global_revalidation_classification"] = revalidation_decision.get(
                            "global_revalidation_classification", ""
                        )
                        entry["global_auth_trust_retained"] = bool(
                            revalidation_decision.get("global_auth_trust_retained", True)
                        )
                        entry["bootstrap_blocked_due_to_weak_evidence"] = bool(
                            revalidation_decision.get(
                                "bootstrap_blocked_due_to_weak_evidence", False
                            )
                        )
                        entry["revalidation_failure_strength"] = revalidation_decision.get(
                            "revalidation_failure_strength", ""
                        )
                        entry["auth_recovery_trigger_evidence"] = revalidation_decision.get(
                            "auth_recovery_trigger_evidence", ""
                        )
                        print(
                            "Global storage_state revalidation classification: "
                            f"{entry['global_revalidation_classification']}"
                        )
                        print(
                            "global_auth_trust_retained: "
                            f"{'yes' if entry['global_auth_trust_retained'] else 'no'}"
                        )
                        print(
                            "bootstrap_blocked_due_to_weak_evidence: "
                            f"{'yes' if entry['bootstrap_blocked_due_to_weak_evidence'] else 'no'}"
                        )
                        print(
                            "revalidation_failure_strength: "
                            f"{entry['revalidation_failure_strength'] or 'none'}"
                        )
                        if entry["auth_recovery_trigger_evidence"]:
                            print(
                                "auth_recovery_trigger_evidence: "
                                f"{entry['auth_recovery_trigger_evidence']}"
                            )

                        if entry["global_auth_trust_retained"]:
                            global_auth_issue_count = 0
                            if entry["global_revalidation_classification"] == "global_auth_still_valid":
                                entry["notes"].append("global_storage_state_revalidation_passed")
                            else:
                                entry["notes"].append(
                                    "global_storage_state_revalidation_inconclusive"
                                )
                                if entry["bootstrap_blocked_due_to_weak_evidence"]:
                                    entry["notes"].append(
                                        "bootstrap_blocked_due_to_weak_evidence"
                                    )
                        else:
                            global_auth_already_valid = False
                            entry["global_auth_already_valid"] = False
                            entry["auth_recovery_suppressed_due_to_valid_storage_state"] = False
                            entry["skipped_due_to_local_auth_variant"] = False
                            if entry["auth_recovery_trigger_evidence"]:
                                entry["notes"].append(
                                    "auth_recovery_trigger_evidence: "
                                    f"{entry['auth_recovery_trigger_evidence']}"
                                )
                            if global_revalidation_meta.get("error"):
                                entry["notes"].append(
                                    "global_storage_state_revalidation_error: "
                                    f"{global_revalidation_meta['error']}"
                                )
                            else:
                                entry["notes"].append(
                                    "global_storage_state_revalidation_result: "
                                    f"{global_revalidation_result}"
                                )

                    if global_auth_already_valid:
                        entry["skip_reason"] = _skip_reason_for_local_auth_classification(
                            entry["vacancy_level_auth_issue_classification"],
                            "vacancy_open",
                        )
                        entry["notes"].append(
                            "auth_recovery_suppressed_due_to_valid_storage_state"
                        )
                        results.append(entry)
                        entry_appended = True
                        summary_parts = [
                            f"Strong fast-path: {'yes' if False else 'no'}",
                            "Candidates found: 0",
                            "Considered: 0",
                            "Attempts: 0",
                            "Reason: ",
                            "Flow: unknown",
                            "Supported: no",
                            "Click: no",
                            "Transition: no",
                            "Auth gate: vacancy_open",
                            f"Skip: {entry['skip_reason']}",
                        ]
                        print("Apply discovery summary: " + " | ".join(summary_parts))
                        print(
                            f"Supported matches found so far: {supported_found}/{target_matches}"
                        )
                        _cleanup_vacancy_pages(context, baseline_page_ids, debug_output)
                        continue

                    print("global_auth_already_valid: no")
                    print(
                        "Storage-state global auth trust lost after revalidation; auth recovery may run"
                    )

                (
                    context,
                    chrome_launch_used_retry,
                    recovery_validation_result,
                    recovery_validation_meta,
                    recovery_ok,
                ) = recover_auth_via_real_bootstrap(
                    playwright=playwright,
                    context=context,
                    reason="vacancy_auth_required",
                    debug_output=debug_output,
                    chrome_dir_resolved=chrome_dir_resolved,
                    chrome_profile_directory=chrome_profile_directory,
                    browser_engine=browser_engine,
                    chrome_exec_resolved=chrome_exec_resolved,
                    chrome_exec_found=chrome_exec_found,
                    os_default_chrome_path=os_default_chrome_path,
                    os_default_chrome_found=os_default_chrome_found,
                    launch_persistent_profile_context=_launch_persistent_profile_context,
                    validate_profile_context=_validate_profile_context_for_apply,
                )
                if chrome_launch_used_retry != "none":
                    chrome_launch_used = chrome_launch_used_retry
                entry["chrome_launch_method"] = chrome_launch_used
                if context is not None:
                    baseline_page_ids = {id(existing) for existing in list(context.pages)}
                if not recovery_ok:
                    entry["skip_reason"] = "auth_recovery_failed"
                    entry["notes"].append("auth_recovery_failed")
                    if recovery_validation_meta.get("error"):
                        entry["notes"].append(
                            f"auth_recovery_error: {recovery_validation_meta['error']}"
                        )
                    else:
                        entry["notes"].append(
                            f"auth_recovery_result: {recovery_validation_result}"
                        )
                    results.append(entry)
                    entry_appended = True
                    summary_parts = [
                        f"Strong fast-path: {'yes' if False else 'no'}",
                        f"Candidates found: 0",
                        f"Considered: 0",
                        f"Attempts: 0",
                        f"Reason: ",
                        f"Flow: unknown",
                        f"Supported: no",
                        f"Click: no",
                        f"Transition: no",
                        "Auth gate: vacancy_open",
                        "Skip: auth_recovery_failed",
                    ]
                    print("Apply discovery summary: " + " | ".join(summary_parts))
                    print(f"Supported matches found so far: {supported_found}/{target_matches}")
                    print(
                        "Stopping apply discovery because auth recovery did not produce a reusable session"
                    )
                    if context is not None:
                        _cleanup_vacancy_pages(context, baseline_page_ids, debug_output)
                    abort_scan_due_to_auth_recovery_failure = True
                    break
                entry["notes"].append("auth_recovery_succeeded")

                _safe_close(page)
                if context is None:
                    entry["skip_reason"] = "auth_recovery_failed"
                    entry["notes"].append("auth_recovery_context_missing")
                    results.append(entry)
                    entry_appended = True
                    abort_scan_due_to_auth_recovery_failure = True
                    break
                page = context.new_page()

                try:
                    page.goto(
                        link,
                        wait_until="domcontentloaded",
                        timeout=APPLY_GOTO_TIMEOUT_MS,
                    )
                except Exception as exc:
                    entry["notes"].append(f"reopen_after_auth_recovery_failed: {exc}")
                    entry["skip_reason"] = "vacancy_reopen_failed_after_auth_recovery"
                    results.append(entry)
                    entry_appended = True
                    summary_parts = [
                        f"Strong fast-path: {'yes' if False else 'no'}",
                        f"Candidates found: 0",
                        f"Considered: 0",
                        f"Attempts: 0",
                        f"Reason: ",
                        f"Flow: unknown",
                        f"Supported: no",
                        f"Click: no",
                        f"Transition: no",
                        "Auth gate: vacancy_open",
                        "Skip: vacancy_reopen_failed_after_auth_recovery",
                    ]
                    print("Apply discovery summary: " + " | ".join(summary_parts))
                    print(f"Supported matches found so far: {supported_found}/{target_matches}")
                    _cleanup_vacancy_pages(context, baseline_page_ids, debug_output)
                    continue

                auth_required, auth_modal, auth_signals = detect_auth_gate(page)
                entry["vacancy_auth_required_detected"] = auth_required
                entry["vacancy_auth_modal_detected"] = auth_modal
                entry["vacancy_auth_text_matches"] = auth_signals
                entry["vacancy_auth_signals_found"] = auth_signals
                entry["validation_overridden_by_stronger_positive_signal"] = (
                    entry["validation_overridden_by_stronger_positive_signal"]
                    or _auth_override_used_by_stronger_apply_signal(
                        auth_required, auth_modal, auth_signals
                    )
                )
                if debug_output:
                    print(f"Auth gate detected: {'yes' if auth_required else 'no'}")
                if auth_required:
                    entry["skip_reason"] = "vacancy_auth_required"
                    results.append(entry)
                    entry_appended = True
                    summary_parts = [
                        f"Strong fast-path: {'yes' if False else 'no'}",
                        f"Candidates found: 0",
                        f"Considered: 0",
                        f"Attempts: 0",
                        f"Reason: ",
                        f"Flow: unknown",
                        f"Supported: no",
                        f"Click: no",
                        f"Transition: no",
                        "Auth gate: vacancy_open",
                        "Skip: vacancy_auth_required",
                    ]
                    print("Apply discovery summary: " + " | ".join(summary_parts))
                    print(f"Supported matches found so far: {supported_found}/{target_matches}")
                    _cleanup_vacancy_pages(context, baseline_page_ids, debug_output)
                    continue

            strong_candidate = _find_strong_candidate(page)
            button_candidate = None
            if strong_candidate:
                entry["notes"].append("fast_path_candidate_found")
            else:
                button_candidate = _find_stepstone_button_candidate(page)
            if debug_output:
                print(f"Pre-click page count: {len(context.pages)}")

            candidates = []
            fallback_scan_used = False
            if strong_candidate:
                candidates.append(strong_candidate)
                entry["candidate_count_found"] = 1
            elif button_candidate:
                candidates.append(button_candidate)
                entry["candidate_count_found"] = 1
            else:
                broad_candidates = _collect_apply_candidates(page)
                entry["candidate_count_found"] = len(broad_candidates)
                candidates = broad_candidates[:candidate_limit]
                fallback_scan_used = True

            entry["fallback_used"] = fallback_scan_used
            entry["strong_candidate_found"] = bool(strong_candidate)

            if not candidates:
                entry["notes"].append("no_apply_button_found")
                print("Apply button found: no")
                results.append(entry)
                entry_appended = True
                _cleanup_vacancy_pages(context, baseline_page_ids, debug_output)
                continue

            entry["candidate_count_considered"] = len(candidates)
            if debug_output and candidates:
                print("Candidate list:")
                for idx, cand in enumerate(candidates, start=1):
                    cand_text = cand.get("text", "")
                    cand_href = cand.get("href", "")
                    cand_score = cand.get("score", 0)
                    cand_reason = cand.get("reason", "")
                    print(
                        f"- #{idx} text='{cand_text}' href='{cand_href}' score={cand_score} reason={cand_reason}"
                    )

            attempts = 0
            candidate_index = 0
            while attempts < APPLY_MAX_ATTEMPTS and candidate_index < len(candidates):
                if attempts and note_submission(entry):
                    break
                if entry.get("button_clicked"):
                    # A second click after an unclear first one could send twice.
                    break
                chosen = candidates[candidate_index]
                candidate_index += 1
                entry["skip_reason"] = ""
                entry["transition_failure_reason"] = ""
                entry["transition_failure_stage"] = ""
                entry["apply_transition_classification"] = ""
                entry["candidate_rejected_reason"] = ""
                entry["apply_flow_type"] = "unknown"
                entry["target_page_classification"] = ""
                entry["non_application_target_detected"] = False
                entry["stepstone_apply_variant_detected"] = ""
                entry["confirmation_like_page_detected"] = False
                entry["unknown_flow_step_indicator"] = False
                entry["unknown_flow_note"] = ""
                entry["candidate_rank_reason"] = chosen.get("reason", "")
                entry["candidate_attempt_reasons"].append(entry["candidate_rank_reason"])
                attempts += 1
                entry["candidate_attempts_made"] = attempts
                if debug_output:
                    print(f"Candidate attempts made: {attempts}")
                    print(f"Chosen apply candidate reason: {entry['candidate_rank_reason']}")
                    print(
                        "Chosen candidate: "
                        f"text='{chosen.get('text', '')}' "
                        f"href='{chosen.get('href', '')}' "
                        f"score={chosen.get('score', 0)}"
                    )

                target_page = None
                entry["click_attempted"] = True
                original_url = page.url
                click_started_at = time.perf_counter()
                if not attempt["link"]:
                    ledger.open_attempt(vacancy)
                    attempt["link"], attempt["entry"] = link, entry
                    guard.reset()
                guard.mode = CLICK
                guard.install(context)
                (
                    apply_text,
                    target_url,
                    target_page,
                    click_note,
                    click_diag,
                ) = _click_apply_candidate(page, chosen)
                entry["apply_click_total_ms"] = round(
                    (time.perf_counter() - click_started_at) * 1000, 1
                )
                entry["popup_wait_ms"] = click_diag.get("popup_wait_ms", 0.0)
                entry["primary_click_ms"] = click_diag.get("primary_click_ms", 0.0)
                entry["force_click_ms"] = click_diag.get("force_click_ms", 0.0)
                entry["js_click_ms"] = click_diag.get("js_click_ms", 0.0)
                entry["post_click_detection_ms"] = click_diag.get(
                    "post_click_detection_ms", 0.0
                )
                entry["click_path_used"] = click_diag.get("click_path_used", "")
                entry["button_clicked"] = bool(click_diag.get("button_clicked"))
                if note_submission(entry):
                    entry["skip_reason"] = "confirmation_success_page"
                    break
                click_error = click_diag.get("click_error", "")
                if click_error and debug_output:
                    print(f"Click pipeline warning: {click_error}")
                if debug_output:
                    print(f"apply_click_total_ms: {entry['apply_click_total_ms']}")
                    print(f"popup_wait_ms: {entry['popup_wait_ms']}")
                    print(f"primary_click_ms: {entry['primary_click_ms']}")
                    print(f"force_click_ms: {entry['force_click_ms']}")
                    print(f"js_click_ms: {entry['js_click_ms']}")
                    print(
                        "post_click_detection_ms: "
                        f"{entry['post_click_detection_ms']}"
                    )
                    print(f"click_path_used: {entry['click_path_used']}")
                entry["apply_button_found"] = True
                entry["apply_button_text"] = apply_text
                entry["apply_target_url"] = target_url
                entry["apply_target_domain"] = _extract_domain(target_url)
                if (
                    entry["click_path_used"] == "direct_target"
                    and entry["apply_target_url"]
                    and target_page is None
                ):
                    try:
                        page.goto(
                            entry["apply_target_url"],
                            wait_until="domcontentloaded",
                            timeout=APPLY_GOTO_TIMEOUT_MS,
                        )
                        target_page = page
                        if debug_output:
                            print("Direct target opened via explicit navigation: yes")
                    except Exception as exc:
                        entry["notes"].append(f"direct_target_open_failed: {exc}")
                        entry["candidate_rejected_reason"] = "direct_target_open_failed"
                        if debug_output:
                            print(f"Direct target open failed: {exc}")
                if (
                    entry["apply_target_domain"] and "stepstone" not in entry["apply_target_domain"]
                ):
                    entry["apply_flow_type"] = "external_employer_site"

                initial_target_diagnostics = classify_target_page(
                    url=entry["apply_target_url"],
                    flow_type=entry["apply_flow_type"],
                    clear_apply_context=False,
                    authenticated_apply_page_detected=False,
                )
                _apply_target_page_diagnostics(entry, initial_target_diagnostics)

                if entry["target_page_classification"] == "stepstone_non_application_target":
                    entry["skip_reason"] = "non_application_target"
                    entry["notes"].append("candidate_rejected_non_application_target")
                    entry["fast_skip_applied"] = True
                    if debug_output:
                        rejected_path = (
                            urlparse(entry["apply_target_url"]).path or entry["apply_target_url"]
                        )
                        print(f"Rejected candidate target: {rejected_path}")
                        print("Candidate rejected as non-application target")
                        print("Trying next candidate after invalid target")
                    if target_page and target_page is not page:
                        _safe_close(target_page)
                        if debug_output:
                            print("Cleanup: closed target/apply page")
                    continue
                if (
                    entry["target_page_classification"] == "external_employer_site"
                    and not follow_external
                ):
                    entry["skip_reason"] = "external_site_not_supported"
                    entry["notes"].append("external_follow_disabled")
                    print(f"Apply target: {entry['apply_target_domain']}")
                    if target_page and target_page is not page:
                        _safe_close(target_page)
                        if debug_output:
                            print("Cleanup: closed target/apply page")
                    continue
                if click_note:
                    entry["notes"].append(click_note)
                    if click_note == "apply_button_is_submit":
                        entry["apply_transition_classification"] = "candidate_blocked_submit_button"
                        entry["candidate_rejected_reason"] = "apply_button_is_submit"
                        entry["transition_failure_stage"] = "candidate_guard"
                        entry["skip_reason"] = "apply_button_is_submit"
                        if target_page and target_page is not page:
                            target_page.close()
                        continue
                entry["click_succeeded"] = click_note == "" and (
                    entry["apply_target_url"] or target_page is not None
                )

                entry["popup_opened"] = target_page is not None and target_page is not page
                active_page = target_page or page
                page_changed, apply_context = _validate_transition(
                    active_page, original_url
                )
                entry["page_changed_after_click"] = page_changed
                entry["same_page_after_click"] = not page_changed
                entry["apply_context_detected"] = apply_context
                entry["transition_validated"] = page_changed or apply_context
                if entry["transition_validated"] and not entry["click_succeeded"]:
                    entry["click_succeeded"] = True
                if not entry["transition_validated"]:
                    transition_failure = classify_transition_failure(
                        click_path_used=entry["click_path_used"],
                        click_note=click_note,
                        target_url=entry["apply_target_url"],
                        popup_opened=entry["popup_opened"],
                        page_changed=page_changed,
                        apply_context_detected=apply_context,
                    )
                    _apply_transition_failure_diagnostics(entry, transition_failure)
                    if entry["target_page_classification"] == "stepstone_apply_variant_unsupported":
                        entry["skip_reason"] = _skip_reason_for_stepstone_variant(
                            entry["stepstone_apply_variant_detected"]
                        )
                    elif entry["target_page_classification"] == "stepstone_confirmation_like_state":
                        entry["skip_reason"] = "confirmation_success_page"
                    elif entry["target_page_classification"] == "stepstone_non_application_target":
                        entry["skip_reason"] = "non_application_target"
                        entry["notes"].append("candidate_rejected_non_application_target")
                        entry["fast_skip_applied"] = True
                    elif entry["target_page_classification"] == "external_employer_site":
                        entry["skip_reason"] = "external_site_not_supported"
                    else:
                        entry["transition_failure_reason"] = "no_apply_transition"
                        entry["skip_reason"] = "transition_failed"
                    if target_page and target_page is not page:
                        _safe_close(target_page)
                    continue

                early_flow_started_at = time.perf_counter()
                flow_probe_url = entry["apply_target_url"] or active_page.url
                early_flow = classify_apply_flow(flow_probe_url, "")
                early_apply_state = detect_authenticated_apply_state(
                    active_page,
                    text_timeout_ms=APPLY_FIELD_TIMEOUT_MS,
                    max_text_chars=4000,
                )
                entry["authenticated_apply_page_detected"] = early_apply_state.get(
                    "authenticated_apply_page_detected", False
                )
                entry["application_summary_detected"] = early_apply_state.get(
                    "application_summary_detected", False
                )
                entry["applicant_identity_visible"] = early_apply_state.get(
                    "applicant_identity_visible", False
                )
                entry["cv_section_visible"] = early_apply_state.get(
                    "cv_section_visible", False
                )
                entry["applyexpress_page_confirmed"] = early_apply_state.get(
                    "applyexpress_page_confirmed", False
                )
                if (
                    early_flow == "unknown"
                    and _is_stepstone_domain(_extract_domain(flow_probe_url))
                    and "/application/external/" in flow_probe_url.lower()
                ):
                    early_flow = "stepstone_external_cv_download"
                if (
                    early_flow == "unknown"
                    and _is_stepstone_domain(_extract_domain(flow_probe_url))
                    and entry["authenticated_apply_page_detected"]
                ):
                    early_flow = "stepstone_apply_express"
                    entry["notes"].append("flow_inferred_from_authenticated_apply_state")
                entry["early_flow_classification_ms"] = round(
                    (time.perf_counter() - early_flow_started_at) * 1000, 1
                )
                early_unsupported = early_flow in {
                    "stepstone_external_cv_download",
                    "stepstone_confirmation_success",
                }
                if early_flow == "stepstone_apply_express" and not entry["authenticated_apply_page_detected"]:
                    early_unsupported = True
                if early_unsupported:
                    entry["unsupported_flow_classified_early"] = True
                    entry["render_wait_skipped"] = True
                    entry["fast_skip_applied"] = True
                    entry["apply_flow_type"] = early_flow
                    early_target_diagnostics = classify_target_page(
                        url=flow_probe_url,
                        flow_type=early_flow,
                        clear_apply_context=False,
                        authenticated_apply_page_detected=entry[
                            "authenticated_apply_page_detected"
                        ],
                    )
                    _apply_target_page_diagnostics(entry, early_target_diagnostics)
                    entry["discovered_page_url"] = active_page.url
                    try:
                        entry["discovered_page_title"] = safe_text(active_page.title())
                    except Exception:
                        entry["discovered_page_title"] = ""
                    entry["skip_reason"] = _skip_reason_for_stepstone_variant(early_flow)
                    if debug_output:
                        print("Unsupported flow classified early: yes")
                        print(
                            "authenticated_apply_page_detected: "
                            f"{'yes' if entry['authenticated_apply_page_detected'] else 'no'}"
                        )
                        print(
                            "application_summary_detected: "
                            f"{'yes' if entry['application_summary_detected'] else 'no'}"
                        )
                        print(
                            "applicant_identity_visible: "
                            f"{'yes' if entry['applicant_identity_visible'] else 'no'}"
                        )
                        print(
                            f"cv_section_visible: {'yes' if entry['cv_section_visible'] else 'no'}"
                        )
                        print(
                            "applyexpress_page_confirmed: "
                            f"{'yes' if entry['applyexpress_page_confirmed'] else 'no'}"
                        )
                        print("Render wait skipped: yes")
                        print("Fast skip applied: yes")
                        print(
                            f"early_flow_classification_ms: {entry['early_flow_classification_ms']}"
                        )
                    break

                ready_started_at = time.perf_counter()
                try:
                    active_page.wait_for_load_state(
                        "domcontentloaded", timeout=POST_CLICK_PAGE_READY_TIMEOUT_MS
                    )
                except Exception:
                    pass
                entry["post_click_page_ready_ms"] = round(
                    (time.perf_counter() - ready_started_at) * 1000, 1
                )

                auth_check_started_at = time.perf_counter()
                post_auth_required, post_auth_modal, post_auth_signals = detect_auth_gate(
                    active_page
                )
                entry["validation_overridden_by_stronger_positive_signal"] = (
                    entry["validation_overridden_by_stronger_positive_signal"]
                    or _auth_override_used_by_stronger_apply_signal(
                        post_auth_required, post_auth_modal, post_auth_signals
                    )
                )
                entry["post_click_auth_gate_check_ms"] = round(
                    (time.perf_counter() - auth_check_started_at) * 1000, 1
                )
                if post_auth_required:
                    entry["auth_stage_detected"] = "post_click"
                    entry["vacancy_auth_required_detected"] = True
                    entry["vacancy_auth_modal_detected"] = post_auth_modal
                    entry["vacancy_auth_text_matches"] = post_auth_signals
                    entry["vacancy_auth_signals_found"] = post_auth_signals
                    entry["post_click_auth_url"] = active_page.url
                    try:
                        entry["post_click_auth_title"] = safe_text(active_page.title())
                    except Exception:
                        entry["post_click_auth_title"] = ""
                    entry["post_click_auth_body_snippet"] = _get_body_snippet(active_page)
                    entry["skip_reason"] = "auth_gate_after_click"
                    if debug_output:
                        print(
                            f"post_click_auth_gate_check_ms: {entry['post_click_auth_gate_check_ms']}"
                        )
                        print(
                            f"Auth gate page URL: {entry['post_click_auth_url'] or '(empty)'}"
                        )
                        print(
                            f"Auth gate page title: {entry['post_click_auth_title'] or '(empty)'}"
                        )
                        print(
                            "Auth gate body snippet: "
                            f"{entry['post_click_auth_body_snippet'] or '(empty)'}"
                        )
                    if global_auth_already_valid:
                        global_auth_issue_count += 1
                        auth_issue_classification = _classify_vacancy_level_auth_issue(
                            url=entry["post_click_auth_url"] or active_page.url,
                            domain=entry.get("apply_target_domain")
                            or _extract_domain(entry["post_click_auth_url"] or active_page.url),
                            auth_signals=post_auth_signals,
                            stage="post_click",
                            flow_hint=entry.get("apply_flow_type", "unknown"),
                        )
                        entry["global_auth_already_valid"] = True
                        entry["auth_recovery_suppressed_due_to_valid_storage_state"] = True
                        entry["vacancy_level_auth_issue_classification"] = auth_issue_classification
                        entry["skipped_due_to_local_auth_variant"] = True
                        entry["global_revalidation_classification"] = "local_vacancy_flow_noise"
                        entry["global_auth_trust_retained"] = True
                        entry["bootstrap_blocked_due_to_weak_evidence"] = True
                        entry["revalidation_failure_strength"] = "none"
                        entry["auth_recovery_trigger_evidence"] = auth_issue_classification
                        entry["global_revalidation_required"] = (
                            global_auth_issue_count >= GLOBAL_AUTH_REVALIDATION_THRESHOLD
                        )
                        print("global_auth_already_valid: yes")
                        print("auth_recovery_suppressed_due_to_valid_storage_state: yes")
                        print(
                            "vacancy_level_auth_issue_classification: "
                            f"{entry['vacancy_level_auth_issue_classification']}"
                        )
                        print("skipped_due_to_local_auth_variant: yes")
                        print(
                            "global_revalidation_required: "
                            f"{'yes' if entry['global_revalidation_required'] else 'no'}"
                        )

                        if entry["global_revalidation_required"]:
                            print(
                                "Repeated vacancy-level auth issues detected while storage_state is valid"
                            )
                            print(
                                "Running global storage_state revalidation before any bootstrap"
                            )
                            (
                                global_revalidation_result,
                                global_revalidation_meta,
                            ) = _validate_profile_context_for_apply(
                                context, validation_label="storage_state_global_revalidation"
                            )
                            revalidation_decision = assess_global_revalidation_result(
                                global_revalidation_result,
                                global_revalidation_meta,
                            )
                            entry["global_revalidation_classification"] = revalidation_decision.get(
                                "global_revalidation_classification", ""
                            )
                            entry["global_auth_trust_retained"] = bool(
                                revalidation_decision.get("global_auth_trust_retained", True)
                            )
                            entry["bootstrap_blocked_due_to_weak_evidence"] = bool(
                                revalidation_decision.get(
                                    "bootstrap_blocked_due_to_weak_evidence", False
                                )
                            )
                            entry["revalidation_failure_strength"] = revalidation_decision.get(
                                "revalidation_failure_strength", ""
                            )
                            entry["auth_recovery_trigger_evidence"] = revalidation_decision.get(
                                "auth_recovery_trigger_evidence", ""
                            )
                            print(
                                "Global storage_state revalidation classification: "
                                f"{entry['global_revalidation_classification']}"
                            )
                            print(
                                "global_auth_trust_retained: "
                                f"{'yes' if entry['global_auth_trust_retained'] else 'no'}"
                            )
                            print(
                                "bootstrap_blocked_due_to_weak_evidence: "
                                f"{'yes' if entry['bootstrap_blocked_due_to_weak_evidence'] else 'no'}"
                            )
                            print(
                                "revalidation_failure_strength: "
                                f"{entry['revalidation_failure_strength'] or 'none'}"
                            )
                            if entry["auth_recovery_trigger_evidence"]:
                                print(
                                    "auth_recovery_trigger_evidence: "
                                    f"{entry['auth_recovery_trigger_evidence']}"
                                )
                            if entry["global_auth_trust_retained"]:
                                global_auth_issue_count = 0
                                if entry["global_revalidation_classification"] == "global_auth_still_valid":
                                    entry["notes"].append(
                                        "global_storage_state_revalidation_passed"
                                    )
                                else:
                                    entry["notes"].append(
                                        "global_storage_state_revalidation_inconclusive"
                                    )
                                    if entry["bootstrap_blocked_due_to_weak_evidence"]:
                                        entry["notes"].append(
                                            "bootstrap_blocked_due_to_weak_evidence"
                                        )
                            else:
                                global_auth_already_valid = False
                                entry["global_auth_already_valid"] = False
                                entry["auth_recovery_suppressed_due_to_valid_storage_state"] = (
                                    False
                                )
                                entry["skipped_due_to_local_auth_variant"] = False
                                if entry["auth_recovery_trigger_evidence"]:
                                    entry["notes"].append(
                                        "auth_recovery_trigger_evidence: "
                                        f"{entry['auth_recovery_trigger_evidence']}"
                                    )
                                if global_revalidation_meta.get("error"):
                                    entry["notes"].append(
                                        "global_storage_state_revalidation_error: "
                                        f"{global_revalidation_meta['error']}"
                                    )
                                else:
                                    entry["notes"].append(
                                        "global_storage_state_revalidation_result: "
                                        f"{global_revalidation_result}"
                                    )

                        if global_auth_already_valid:
                            entry["skip_reason"] = _skip_reason_for_local_auth_classification(
                                entry["vacancy_level_auth_issue_classification"],
                                "post_click",
                            )
                            entry["notes"].append(
                                "auth_recovery_suppressed_due_to_valid_storage_state"
                            )
                            break

                        print("global_auth_already_valid: no")
                        print(
                            "Storage-state global auth trust lost after revalidation; auth recovery may run"
                        )
                    resume_url = entry["post_click_auth_url"] or active_page.url
                    (
                        context,
                        chrome_launch_used_retry,
                        recovery_validation_result,
                        recovery_validation_meta,
                        recovery_ok,
                    ) = recover_auth_via_real_bootstrap(
                        playwright=playwright,
                        context=context,
                        reason="auth_gate_after_click",
                        debug_output=debug_output,
                        chrome_dir_resolved=chrome_dir_resolved,
                        chrome_profile_directory=chrome_profile_directory,
                        browser_engine=browser_engine,
                        chrome_exec_resolved=chrome_exec_resolved,
                        chrome_exec_found=chrome_exec_found,
                        os_default_chrome_path=os_default_chrome_path,
                        os_default_chrome_found=os_default_chrome_found,
                        launch_persistent_profile_context=_launch_persistent_profile_context,
                        validate_profile_context=_validate_profile_context_for_apply,
                    )
                    if chrome_launch_used_retry != "none":
                        chrome_launch_used = chrome_launch_used_retry
                    entry["chrome_launch_method"] = chrome_launch_used
                    if context is not None:
                        baseline_page_ids = {id(existing) for existing in list(context.pages)}
                    if not recovery_ok:
                        entry["skip_reason"] = "auth_recovery_failed"
                        entry["notes"].append("auth_recovery_failed")
                        if recovery_validation_meta.get("error"):
                            entry["notes"].append(
                                f"auth_recovery_error: {recovery_validation_meta['error']}"
                            )
                        else:
                            entry["notes"].append(
                                f"auth_recovery_result: {recovery_validation_result}"
                            )
                        print(
                            "Stopping apply discovery because auth recovery did not produce a reusable session"
                        )
                        abort_scan_due_to_auth_recovery_failure = True
                        break

                    if context is None:
                        entry["skip_reason"] = "auth_recovery_failed"
                        entry["notes"].append("auth_recovery_context_missing")
                        abort_scan_due_to_auth_recovery_failure = True
                        break

                    try:
                        resumed_page = context.new_page()
                        resumed_page.goto(
                            resume_url or link,
                            wait_until="domcontentloaded",
                            timeout=APPLY_GOTO_TIMEOUT_MS,
                        )
                    except Exception as exc:
                        entry["skip_reason"] = "auth_recovery_resume_failed"
                        entry["notes"].append(f"auth_recovery_resume_failed: {exc}")
                        abort_scan_due_to_auth_recovery_failure = True
                        break

                    active_page = resumed_page
                    page = resumed_page
                    target_page = resumed_page

                    post_auth_required, post_auth_modal, post_auth_signals = detect_auth_gate(
                        active_page
                    )
                    entry["vacancy_auth_required_detected"] = post_auth_required
                    entry["vacancy_auth_modal_detected"] = post_auth_modal
                    entry["vacancy_auth_text_matches"] = post_auth_signals
                    entry["vacancy_auth_signals_found"] = post_auth_signals
                    entry["validation_overridden_by_stronger_positive_signal"] = (
                        entry["validation_overridden_by_stronger_positive_signal"]
                        or _auth_override_used_by_stronger_apply_signal(
                            post_auth_required, post_auth_modal, post_auth_signals
                        )
                    )
                    if debug_output:
                        print(f"Auth gate detected: {'yes' if post_auth_required else 'no'}")
                    if post_auth_required:
                        entry["skip_reason"] = "auth_gate_after_click"
                        break
                    entry["skip_reason"] = ""
                    entry["notes"].append("auth_recovery_succeeded")

                step1_ready_started_at = time.perf_counter()
                immediate_step1 = _wait_for_step1_ready_fast(active_page)
                entry["step1_detected_immediately"] = immediate_step1
                step1_fast_path = immediate_step1
                if not step1_fast_path:
                    pre_render_text = _get_page_text(active_page)
                    step1_fast_path = _is_step1_ready(active_page, pre_render_text)
                entry["step1_ready_check_ms"] = round(
                    (time.perf_counter() - step1_ready_started_at) * 1000, 1
                )
                entry["immediate_wizard_handling_used"] = step1_fast_path
                if debug_output:
                    print(
                        f"Step 1 fast-path detected: {'yes' if step1_fast_path else 'no'}"
                    )
                    print(
                        f"Step 1 page detected immediately: {'yes' if immediate_step1 else 'no'}"
                    )
                    print(
                        "Immediate wizard handling path used: "
                        f"{'yes' if step1_fast_path else 'no'}"
                    )
                    print(f"step1_ready_check_ms: {entry['step1_ready_check_ms']}")
                if step1_fast_path:
                    entry["render_wait_skipped"] = True
                    entry["render_wait_total_ms"] = 0.0
                    if debug_output:
                        print("Starting step 1 handling immediately")
                        print("Render wait skipped: yes")
                else:
                    render_wait_started_at = time.perf_counter()
                    _wait_for_apply_render(active_page, timeout_ms=2000)
                    entry["render_wait_total_ms"] = round(
                        (time.perf_counter() - render_wait_started_at) * 1000, 1
                    )
                    if debug_output:
                        print("Render wait skipped: no")
                        print(f"render_wait_total_ms: {entry['render_wait_total_ms']}")

                entry["discovered_page_url"] = active_page.url
                try:
                    entry["discovered_page_title"] = safe_text(active_page.title())
                except Exception:
                    entry["discovered_page_title"] = ""

                flow_url = entry["apply_target_url"] or entry["discovered_page_url"]
                entry["apply_target_domain"] = (
                    _extract_domain(flow_url) or entry["apply_target_domain"]
                )
                page_text = _get_page_text(active_page)
                entry["apply_flow_type"] = classify_apply_flow(flow_url, page_text)
                full_apply_state = detect_authenticated_apply_state(
                    active_page,
                    text_timeout_ms=APPLY_FIELD_TIMEOUT_MS,
                    max_text_chars=4000,
                )
                entry["authenticated_apply_page_detected"] = (
                    entry["authenticated_apply_page_detected"]
                    or full_apply_state.get("authenticated_apply_page_detected", False)
                )
                entry["application_summary_detected"] = (
                    entry["application_summary_detected"]
                    or full_apply_state.get("application_summary_detected", False)
                )
                entry["applicant_identity_visible"] = (
                    entry["applicant_identity_visible"]
                    or full_apply_state.get("applicant_identity_visible", False)
                )
                entry["cv_section_visible"] = (
                    entry["cv_section_visible"]
                    or full_apply_state.get("cv_section_visible", False)
                )
                entry["applyexpress_page_confirmed"] = (
                    entry["applyexpress_page_confirmed"]
                    or full_apply_state.get("applyexpress_page_confirmed", False)
                )
                if (
                    entry["apply_flow_type"] == "unknown"
                    and entry["authenticated_apply_page_detected"]
                    and _is_stepstone_domain(entry["apply_target_domain"])
                ):
                    entry["apply_flow_type"] = "stepstone_apply_express"
                    entry["notes"].append(
                        "flow_reclassified_from_unknown_to_applyexpress_authenticated_state"
                    )
                if entry["apply_flow_type"] == "unknown" and entry["transition_validated"]:
                    step_num, step_label = _detect_wizard_step(active_page)
                    if step_num > 0:
                        entry["unknown_flow_step_indicator"] = True
                        entry["unknown_flow_note"] = "step_indicator_present"
                    if (
                        entry["apply_target_domain"]
                        and "stepstone" in entry["apply_target_domain"]
                        and ("bewerbung" in page_text.lower() or "application" in flow_url.lower())
                    ):
                        entry["unknown_flow_note"] = "stepstone_apply_like_not_wizard"

                container, selector = _find_form_container(active_page)
                if selector:
                    entry["form_container_selector"] = selector
                fields = _extract_form_fields(active_page, container)
                for field in fields:
                    field["label"] = safe_text(field.get("label", ""))
                    field["placeholder"] = safe_text(field.get("placeholder", ""))
                    field["ariaLabel"] = safe_text(field.get("ariaLabel", ""))
                    field["field_kind"] = _detect_field_kind(field)

                entry["form_fields"] = fields
                entry["form_detected"] = len(fields) > 0
                entry["field_count_meaningful"] = _count_meaningful_fields(fields)
                entry["file_inputs_found"] = sum(
                    1 for field in fields if field.get("type") == "file"
                )
                entry["submit_buttons_found"] = sum(
                    1
                    for field in fields
                    if field.get("tag") == "button"
                    and field.get("type") == "submit"
                )
                clear_apply_context = _has_clear_apply_context(
                    active_page, page_text, fields
                )
                effective_target_url = entry["discovered_page_url"] or flow_url
                post_render_target_diagnostics = classify_target_page(
                    url=effective_target_url,
                    flow_type=entry["apply_flow_type"],
                    clear_apply_context=clear_apply_context,
                    authenticated_apply_page_detected=entry[
                        "authenticated_apply_page_detected"
                    ],
                )
                _apply_target_page_diagnostics(entry, post_render_target_diagnostics)
                if entry["target_page_classification"] == "stepstone_non_application_target":
                    entry["skip_reason"] = "non_application_target"
                    entry["notes"].append("candidate_rejected_non_application_target")
                    entry["fast_skip_applied"] = True
                    if debug_output:
                        rejected_path = (
                            urlparse(effective_target_url).path or effective_target_url
                        )
                        print(f"Rejected candidate target: {rejected_path}")
                        print("Candidate rejected as non-application target")
                        print("Trying next candidate after invalid target")
                    if target_page and target_page is not page:
                        _safe_close(target_page)
                        if debug_output:
                            print("Cleanup: closed target/apply page")
                    elif page.url != original_url:
                        try:
                            page.goto(
                                original_url,
                                wait_until="domcontentloaded",
                                timeout=APPLY_GOTO_TIMEOUT_MS,
                            )
                        except Exception:
                            pass
                    continue
                if (
                    entry["target_page_classification"] == "stepstone_unknown_target"
                    and _is_stepstone_domain(entry["apply_target_domain"])
                ):
                    entry["skip_reason"] = "stepstone_target_not_application_like"
                    entry["notes"].append("candidate_rejected_no_apply_signal")
                    entry["fast_skip_applied"] = True
                    if debug_output:
                        print("Candidate rejected as non-application target")
                        print("Trying next candidate after invalid target")
                    if target_page and target_page is not page:
                        _safe_close(target_page)
                        if debug_output:
                            print("Cleanup: closed target/apply page")
                    elif page.url != original_url:
                        try:
                            page.goto(
                                original_url,
                                wait_until="domcontentloaded",
                                timeout=APPLY_GOTO_TIMEOUT_MS,
                            )
                        except Exception:
                            pass
                    continue

                if entry["apply_flow_type"] == "unknown" and entry["transition_validated"]:
                    if entry["apply_target_domain"] and "stepstone" in entry["apply_target_domain"]:
                        field_kinds = {field.get("field_kind") for field in fields}
                        if entry["field_count_meaningful"] >= 3 and (
                            {"first_name", "last_name", "email"} & field_kinds
                        ):
                            entry["apply_flow_type"] = "stepstone_single_apply"
                            entry["notes"].append("flow_inferred_from_fields")

                if entry["apply_flow_type"] == "stepstone_external_cv_download":
                    try:
                        body_text = safe_text(
                            active_page.locator("body").inner_text(timeout=APPLY_FIELD_TIMEOUT_MS)
                        ).lower()
                    except Exception:
                        body_text = ""
                    if "lebenslauf" in body_text and (
                        "hochgeladen" in body_text or "vorhanden" in body_text
                    ):
                        entry["notes"].append("cv_preselected_detected")
                    entry["notes"].append("external_cv_download_step")

                if (
                    entry["apply_flow_type"].startswith("stepstone_")
                    and entry["apply_flow_type"] != "stepstone_single_apply"
                    and not entry["stepstone_apply_variant_detected"]
                ):
                    entry["stepstone_apply_variant_detected"] = entry["apply_flow_type"]

                if entry["apply_flow_type"] != "stepstone_single_apply":
                    entry["supported_for_autofill"] = False
                    if entry["apply_flow_type"] == "stepstone_apply_express":
                        if entry["authenticated_apply_page_detected"]:
                            entry["skip_reason"] = "applyexpress_authenticated_apply_state_detected"
                            entry["notes"].append("applyexpress_authenticated_state_detected")
                        else:
                            entry["skip_reason"] = "not_yet_supported_apply_express"
                    elif entry["apply_flow_type"] == "stepstone_external_cv_download":
                        entry["skip_reason"] = "pre_step_external_cv_download"
                    elif entry["apply_flow_type"] == "stepstone_confirmation_success":
                        entry["skip_reason"] = "confirmation_success_page"
                        entry["notes"].append("unexpected_confirmation_success_page")
                        entry["confirmation_like_page_detected"] = True
                    elif entry["apply_flow_type"] == "external_employer_site":
                        entry["skip_reason"] = "external_site_not_supported"
                    elif entry["apply_flow_type"] != "unknown":
                        entry["skip_reason"] = "flow_not_supported"
                    else:
                        if entry["target_page_classification"] == "stepstone_application_variant_detected":
                            entry["skip_reason"] = "stepstone_apply_variant_unmapped"
                            entry["candidate_rejected_reason"] = (
                                entry["candidate_rejected_reason"]
                                or "stepstone_apply_variant_unmapped"
                            )
                        else:
                            entry["skip_reason"] = "unknown_flow"
                else:
                    entry["supported_for_autofill"] = (
                        entry["apply_flow_type"] in supported_flows and entry["form_detected"]
                    )
                    if not entry["form_detected"]:
                        entry["skip_reason"] = "form_not_detected"
                    elif not entry["supported_for_autofill"]:
                        entry["skip_reason"] = "flow_not_supported"
                    else:
                        step_num, step_label = _detect_wizard_step(active_page)
                        entry["step_label"] = step_label
                        wizard_type = _detect_wizard_step_type(page_text, fields)
                        entry["wizard_step_type"] = wizard_type
                        if step_num == 0 and wizard_type == "unknown":
                            entry["supported_for_autofill"] = False
                            entry["wizard_supported"] = False
                            entry["skip_reason"] = "single_apply_no_supported_step_detected"
                        else:
                            entry["autofill_attempted"] = True
                            raw_cover_letter_path = vacancy.get("cover_letter_path", "")
                            # The CV of this vacancy's track (support or programming), else the general one.
                            vacancy_cv_path = _resolve_file_path(cv_for_track(settings, vacancy.get("track")))
                            entry["resolved_cv_path"] = vacancy_cv_path or ""
                            cover_letter_path = _resolve_file_path(raw_cover_letter_path)
                            entry["resolved_cover_letter_path"] = (
                                cover_letter_path or raw_cover_letter_path or ""
                            )
                            entry["cover_letter_file_exists"] = bool(cover_letter_path)
                            if cover_letter_path:
                                entry["cover_letter_path_source"] = (
                                    vacancy.get("cover_letter_path_source")
                                    or "direct_vacancy_metadata"
                                )
                            else:
                                entry["cover_letter_path_source"] = "missing"
                            entry["cover_letter_upload_skipped_missing_path"] = not bool(
                                cover_letter_path
                            )
                            if debug_output:
                                print(
                                    "Resolved cover letter path: "
                                    f"{entry['resolved_cover_letter_path'] or '(empty)'}"
                                )
                                print(
                                    f"Cover letter file exists: {'yes' if entry['cover_letter_file_exists'] else 'no'}"
                                )
                                print(
                                    "Cover letter upload skipped because path missing: "
                                    f"{'yes' if entry['cover_letter_upload_skipped_missing_path'] else 'no'}"
                                )
                                print(
                                    f"Cover letter path source: {entry['cover_letter_path_source']}"
                                )
                            guard.mode = WIZARD
                            try:
                                _handle_stepstone_wizard(
                                    active_page,
                                    entry,
                                    container,
                                    fields,
                                    page_text,
                                    autofill_values,
                                    vacancy_cv_path,
                                    cover_letter_path,
                                    debug_output,
                                )
                            finally:
                                guard.mode = CLICK
                            if note_submission(entry):
                                break

                if not entry["apply_transition_classification"]:
                    if entry["transition_validated"]:
                        if entry["apply_flow_type"] == "stepstone_single_apply":
                            entry["apply_transition_classification"] = (
                                "transitioned_to_stepstone_single_apply"
                            )
                        else:
                            entry["apply_transition_classification"] = (
                                "transition_validated_unclassified"
                            )
                    else:
                        entry["apply_transition_classification"] = "transition_failed"

                if entry["skip_reason"] and not entry["candidate_rejected_reason"]:
                    entry["candidate_rejected_reason"] = entry["skip_reason"]

                if (
                    entry["validation_overridden_by_stronger_positive_signal"]
                    and "validation_overridden_by_stronger_positive_signal"
                    not in entry["notes"]
                ):
                    entry["notes"].append("validation_overridden_by_stronger_positive_signal")

                print(f"Apply button found: yes")
                if entry["apply_target_domain"]:
                    print(f"Apply target: {entry['apply_target_domain']}")
                if entry["apply_target_url"]:
                    print(f"Apply target URL: {entry['apply_target_url']}")
                print(f"Apply flow type: {entry['apply_flow_type']}")
                print(
                    "apply_transition_classification: "
                    f"{entry['apply_transition_classification'] or 'n/a'}"
                )
                print(
                    "target_page_classification: "
                    f"{entry['target_page_classification'] or 'n/a'}"
                )
                print(
                    "non_application_target_detected: "
                    f"{'yes' if entry['non_application_target_detected'] else 'no'}"
                )
                if entry["stepstone_apply_variant_detected"]:
                    print(
                        "stepstone_apply_variant_detected: "
                        f"{entry['stepstone_apply_variant_detected']}"
                    )
                print(
                    "confirmation_like_page_detected: "
                    f"{'yes' if entry['confirmation_like_page_detected'] else 'no'}"
                )
                if entry["candidate_rejected_reason"]:
                    print(f"candidate_rejected_reason: {entry['candidate_rejected_reason']}")
                if entry["transition_failure_stage"]:
                    print(f"transition_failure_stage: {entry['transition_failure_stage']}")
                if debug_output or entry["authenticated_apply_page_detected"]:
                    print(
                        "authenticated_apply_page_detected: "
                        f"{'yes' if entry['authenticated_apply_page_detected'] else 'no'}"
                    )
                    print(
                        "application_summary_detected: "
                        f"{'yes' if entry['application_summary_detected'] else 'no'}"
                    )
                    print(
                        "applicant_identity_visible: "
                        f"{'yes' if entry['applicant_identity_visible'] else 'no'}"
                    )
                    print(
                        f"cv_section_visible: {'yes' if entry['cv_section_visible'] else 'no'}"
                    )
                    print(
                        "applyexpress_page_confirmed: "
                        f"{'yes' if entry['applyexpress_page_confirmed'] else 'no'}"
                    )
                    print(
                        "validation_overridden_by_stronger_positive_signal: "
                        f"{'yes' if entry['validation_overridden_by_stronger_positive_signal'] else 'no'}"
                    )
                if entry["apply_flow_type"] == "unknown" and entry["transition_validated"]:
                    print(
                        f"Step indicator present: {'yes' if entry['unknown_flow_step_indicator'] else 'no'}"
                    )
                    if entry["discovered_page_url"]:
                        print(f"Unknown flow URL: {entry['discovered_page_url']}")
                print(
                    f"Supported for autofill: {'yes' if entry['supported_for_autofill'] else 'no'}"
                )
                print(
                    f"Supported wizard detected: {'yes' if entry['wizard_supported'] else 'no'}"
                )
                if entry["wizard_step_reached"]:
                    print(f"Wizard step reached: {entry['wizard_step_reached']}")
                if entry["wizard_step_type"]:
                    print(f"Wizard step type: {entry['wizard_step_type']}")
                if entry["wizard_step_reached"] and entry["wizard_step_type"]:
                    print(
                        "Final wizard state: "
                        f"step={entry['wizard_step_reached']} type={entry['wizard_step_type']}"
                    )
                if "wizard_step1_handled" in entry["notes"]:
                    print("Wizard step 1 handled")
                if "wizard_step2_handled" in entry["notes"]:
                    print("Wizard step 2 handled")
                if "wizard_step3_handled" in entry["notes"]:
                    print("Wizard step 3 handled")
                if entry["wizard_stop_reason"] == "stopped_before_final_submit":
                    print("Stopped at safe pre-submit state")
                if entry["wizard_stop_reason"]:
                    print(f"Wizard stop reason: {entry['wizard_stop_reason']}")
                if debug_output:
                    print(
                        f"Final submit button seen: {'yes' if entry['final_submit_button_seen'] else 'no'}"
                    )
                    print(
                        f"Final submit blocked: {'yes' if entry['final_submit_blocked'] else 'no'}"
                    )
                print(
                    f"Autofill attempted: {'yes' if entry['autofill_attempted'] else 'no'}"
                )
                if entry["autofill_attempted"]:
                    print(
                        f"Autofilled fields count: {len(entry['autofilled_fields'])}"
                    )
                    if entry["autofilled_fields"]:
                        print(
                            "Autofilled fields: "
                            + ", ".join(entry["autofilled_fields"])
                        )
                    if entry["skipped_fields"]:
                        print("Skipped fields: " + ", ".join(entry["skipped_fields"]))
                print(
                    f"File handling attempted: {'yes' if entry['file_handling_attempted'] else 'no'}"
                )
                if entry["file_handling_attempted"]:
                    print(f"CV status: {entry['cv_status']}")
                    print(
                        f"Cover letter upload widget found: {'yes' if entry['cover_letter_widget_found'] else 'no'}"
                    )
                    print(
                        f"Hidden file input found for cover letter: {'yes' if entry['cover_letter_hidden_input_found'] else 'no'}"
                    )
                    print(f"Cover letter status: {entry['cover_letter_status']}")
                if debug_output and entry["autofill_attempted"]:
                    print(
                        "Resolved cover letter path: "
                        f"{entry['resolved_cover_letter_path'] or '(empty)'}"
                    )
                    print(
                        f"Cover letter file exists: {'yes' if entry['cover_letter_file_exists'] else 'no'}"
                    )
                    print(
                        "Cover letter upload skipped because path missing: "
                        f"{'yes' if entry['cover_letter_upload_skipped_missing_path'] else 'no'}"
                    )
                    print(
                        f"Cover letter path source: {entry['cover_letter_path_source']}"
                    )
                if entry["skip_reason"]:
                    print(f"Skip reason: {entry['skip_reason']}")
                if entry["global_revalidation_classification"]:
                    print(
                        "global_revalidation_classification: "
                        f"{entry['global_revalidation_classification']}"
                    )
                    print(
                        "global_auth_trust_retained: "
                        f"{'yes' if entry['global_auth_trust_retained'] else 'no'}"
                    )
                    print(
                        "bootstrap_blocked_due_to_weak_evidence: "
                        f"{'yes' if entry['bootstrap_blocked_due_to_weak_evidence'] else 'no'}"
                    )
                    print(
                        "revalidation_failure_strength: "
                        f"{entry['revalidation_failure_strength'] or 'none'}"
                    )
                    if entry["auth_recovery_trigger_evidence"]:
                        print(
                            "auth_recovery_trigger_evidence: "
                            f"{entry['auth_recovery_trigger_evidence']}"
                        )
                print(f"Meaningful fields detected: {entry['field_count_meaningful']}")

                if entry["apply_flow_type"] == "unknown" and entry["field_count_meaningful"] < 2:
                    entry["skip_reason"] = "weak_flow_no_form"
                    entry["notes"].append("fast_skip_unknown_flow")
                    entry["fast_skip_applied"] = True
                    break

                if entry["supported_for_autofill"] or entry["apply_flow_type"] != "unknown":
                    break

                if strong_candidate and not fallback_scan_used and attempts < APPLY_MAX_ATTEMPTS:
                    broad_candidates = _collect_apply_candidates(page)
                    entry["candidate_count_found"] = len(broad_candidates)
                    fallback_scan_used = True
                    extra_candidates = [
                        candidate
                        for candidate in broad_candidates[:APPLY_CANDIDATE_LIMIT]
                        if candidate.get("href") != chosen.get("href")
                        or candidate.get("text") != chosen.get("text")
                    ]
                    candidates.extend(extra_candidates)
                    entry["candidate_count_considered"] = len(candidates)
                    if debug_output:
                        print(f"Fallback broad candidate scan used: yes")

            note_submission(entry)
            results.append(entry)
            entry_appended = True
            if (
                entry["supported_for_autofill"]
                and entry.get("wizard_stop_reason") != "unexpected_confirmation_success_page"
            ):
                if entry.get("wizard_final_state") == "pre_submit_ready":
                    supported_found += 1
            elif (
                entry.get("wizard_stop_reason") == "unexpected_confirmation_success_page"
                and debug_output
            ):
                print("Unexpected confirmation treated as final success: no")
            if debug_output:
                print(
                    "Unsupported flow classified early: "
                    f"{'yes' if entry['unsupported_flow_classified_early'] else 'no'}"
                )
                print(f"apply_click_total_ms: {entry['apply_click_total_ms']}")
                print(f"popup_wait_ms: {entry['popup_wait_ms']}")
                print(f"primary_click_ms: {entry['primary_click_ms']}")
                print(f"force_click_ms: {entry['force_click_ms']}")
                print(f"js_click_ms: {entry['js_click_ms']}")
                print(f"post_click_detection_ms: {entry['post_click_detection_ms']}")
                print(f"click_path_used: {entry['click_path_used']}")
                print(f"post_click_page_ready_ms: {entry['post_click_page_ready_ms']}")
                print(
                    f"post_click_auth_gate_check_ms: {entry['post_click_auth_gate_check_ms']}"
                )
                print(
                    f"early_flow_classification_ms: {entry['early_flow_classification_ms']}"
                )
                print(f"step1_ready_check_ms: {entry['step1_ready_check_ms']}")
                print(f"render_wait_total_ms: {entry['render_wait_total_ms']}")
                print(
                    f"Render wait skipped: {'yes' if entry['render_wait_skipped'] else 'no'}"
                )
                print(
                    f"Fast skip applied: {'yes' if entry['fast_skip_applied'] else 'no'}"
                )
                print(
                    "Step 1 page detected immediately: "
                    f"{'yes' if entry['step1_detected_immediately'] else 'no'}"
                )
                print(
                    "Immediate wizard handling path used: "
                    f"{'yes' if entry['immediate_wizard_handling_used'] else 'no'}"
                )
            summary_parts = [
                f"Strong fast-path: {'yes' if strong_candidate else 'no'}",
                f"Candidates found: {entry['candidate_count_found']}",
                f"Considered: {entry['candidate_count_considered']}",
                f"Attempts: {entry['candidate_attempts_made']}",
                f"Reason: {entry['candidate_rank_reason']}",
                f"Flow: {entry['apply_flow_type']}",
                f"Supported: {'yes' if entry['supported_for_autofill'] else 'no'}",
                f"Click: {'yes' if entry['click_succeeded'] else 'no'}",
                f"Click path: {entry['click_path_used'] or 'n/a'}",
                f"Transition: {'yes' if entry['transition_validated'] else 'no'}",
                f"Transition class: {entry['apply_transition_classification'] or 'n/a'}",
                f"Target class: {entry['target_page_classification'] or 'n/a'}",
                f"Auth gate: {entry['auth_stage_detected']}",
                f"Final submit blocked: {'yes' if entry['final_submit_blocked'] else 'no'}",
            ]
            if entry["skip_reason"]:
                summary_parts.append(f"Skip: {entry['skip_reason']}")
            print("Apply discovery summary: " + " | ".join(summary_parts))
            print(f"Supported matches found so far: {supported_found}/{target_matches}")
            reached_safe_presubmit = (
                entry.get("wizard_stop_reason") == "stopped_before_final_submit"
                and entry.get("supported_for_autofill")
                and entry.get("apply_flow_type") == "stepstone_single_apply"
            )
            pause_enabled_for_entry = pause_before_cleanup
            if continue_after_safe_presubmit and reached_safe_presubmit:
                pause_enabled_for_entry = False
                print("Safe pre-submit reached successfully")
                print("Final submit still not clicked")
                print("Continuing scan to test more apply variants")
                if debug_output and pause_before_cleanup:
                    print(
                        "Manual review pause skipped because "
                        "continue_scanning_after_safe_presubmit is enabled"
                    )
            if supported_found >= target_matches:
                if continue_after_safe_presubmit and reached_safe_presubmit:
                    if context is not None:
                        _cleanup_vacancy_pages(context, baseline_page_ids, debug_output)
                    continue
                if entry["wizard_stop_reason"] == "unexpected_confirmation_success_page":
                    if debug_output:
                        print("Unexpected confirmation treated as final success: no")
                pause_for_person(entry, pause_enabled_for_entry)
                if debug_output:
                    print("Cleanup before early exit: yes")
                if context is not None:
                    _cleanup_vacancy_pages(context, baseline_page_ids, debug_output)
                break

            pause_for_person(entry, pause_enabled_for_entry)
            if context is not None:
                _cleanup_vacancy_pages(context, baseline_page_ids, debug_output)
            if abort_scan_due_to_auth_recovery_failure:
                break
            if entry["wizard_stop_reason"] == "unexpected_confirmation_success_page" and debug_output:
                print("Unexpected confirmation treated as final success: no")

        settle_attempt()
        if context is not None:
            final_pages_before_shutdown, final_pages_closed = _cleanup_all_context_pages(context)
        else:
            final_pages_before_shutdown, final_pages_closed = 0, 0
        if debug_output:
            print(
                f"Final profile pages before shutdown cleanup: {final_pages_before_shutdown}"
            )
            print(f"Final profile pages closed: {final_pages_closed}")
        if context is not None:
            context.close()
        if session_mode != "chrome_profile" and browser is not None:
            browser.close()

    save_json(diagnostics_path, results)
    print(f"Diagnostics written to {diagnostics_path}")
    return results
