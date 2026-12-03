from urllib.parse import urlparse


STEPSTONE_NON_APPLICATION_PATH_TOKENS = (
    "/ueber-uns",
    "/about",
    "/impressum",
    "/datenschutz",
    "/kontakt",
    "/hilfe",
    "/magazin",
    "/blog",
    "/faq",
)

STEPSTONE_POSITIVE_TARGET_TOKENS = (
    "/application/",
    "dynamic-apply",
    "workflow=singleapply",
    "workflow=applyexpress",
    "/application/external/",
)


def _is_stepstone_domain(domain):
    return "stepstone" in (domain or "").lower()


def _extract_domain(url):
    try:
        return urlparse(url or "").netloc.lower()
    except Exception:
        return ""


def _is_non_application_stepstone_target(url):
    if not url:
        return False
    try:
        path = (urlparse(url).path or "").lower()
    except Exception:
        return False
    if not path:
        return False
    return any(token in path for token in STEPSTONE_NON_APPLICATION_PATH_TOKENS)


def _has_stepstone_positive_target_signal(url):
    lowered = (url or "").lower()
    return any(token in lowered for token in STEPSTONE_POSITIVE_TARGET_TOKENS)


def classify_transition_failure(
    *,
    click_path_used="",
    click_note="",
    target_url="",
    popup_opened=False,
    page_changed=False,
    apply_context_detected=False,
):
    if page_changed or apply_context_detected:
        return {
            "apply_transition_classification": "transition_validated",
            "transition_failure_stage": "",
            "candidate_rejected_reason": "",
        }

    normalized_path = (click_path_used or "").strip().lower()
    normalized_note = (click_note or "").strip().lower()

    if normalized_note == "apply_button_click_failed" or normalized_path == "failed":
        return {
            "apply_transition_classification": "click_failed_no_transition",
            "transition_failure_stage": "click_pipeline_failed",
            "candidate_rejected_reason": "apply_click_failed",
        }

    if target_url:
        return {
            "apply_transition_classification": "transition_without_apply_context",
            "transition_failure_stage": "target_detected_without_apply_context",
            "candidate_rejected_reason": "no_apply_context_after_target_detected",
        }

    if popup_opened:
        return {
            "apply_transition_classification": "transition_without_apply_context",
            "transition_failure_stage": "popup_opened_without_apply_context",
            "candidate_rejected_reason": "popup_not_application_context",
        }

    if normalized_path in {"direct_target", "popup", "primary_click", "force_click", "js_click"}:
        return {
            "apply_transition_classification": "transition_without_apply_context",
            "transition_failure_stage": "post_click_no_apply_context",
            "candidate_rejected_reason": "no_apply_context_after_click",
        }

    return {
        "apply_transition_classification": "no_transition_detected",
        "transition_failure_stage": "no_navigation_detected",
        "candidate_rejected_reason": "no_transition_detected",
    }


def classify_target_page(
    *,
    url="",
    flow_type="unknown",
    clear_apply_context=False,
    authenticated_apply_page_detected=False,
):
    lower_flow = (flow_type or "unknown").strip().lower()
    domain = _extract_domain(url)
    stepstone_domain = _is_stepstone_domain(domain)

    result = {
        "target_page_classification": "unknown_target",
        "non_application_target_detected": False,
        "stepstone_apply_variant_detected": "",
        "confirmation_like_page_detected": False,
        "apply_transition_classification": "transitioned_to_unknown_target",
        "candidate_rejected_reason": "",
    }

    if domain and not stepstone_domain:
        result["target_page_classification"] = "external_employer_site"
        result["apply_transition_classification"] = "transitioned_to_external_employer_site"
        result["candidate_rejected_reason"] = "external_target"
        return result

    if lower_flow == "external_employer_site":
        result["target_page_classification"] = "external_employer_site"
        result["apply_transition_classification"] = "transitioned_to_external_employer_site"
        result["candidate_rejected_reason"] = "external_target"
        return result

    if lower_flow == "stepstone_confirmation_success":
        result["target_page_classification"] = "stepstone_confirmation_like_state"
        result["stepstone_apply_variant_detected"] = "stepstone_confirmation_success"
        result["confirmation_like_page_detected"] = True
        result["apply_transition_classification"] = "transitioned_to_confirmation_like_state"
        result["candidate_rejected_reason"] = "confirmation_like_state"
        return result

    if lower_flow in {"stepstone_apply_express", "stepstone_external_cv_download"}:
        result["target_page_classification"] = "stepstone_apply_variant_unsupported"
        result["stepstone_apply_variant_detected"] = lower_flow
        result["apply_transition_classification"] = (
            "transitioned_to_stepstone_apply_variant_unsupported"
        )
        result["candidate_rejected_reason"] = f"unsupported_variant:{lower_flow}"
        return result

    if lower_flow == "stepstone_single_apply":
        result["target_page_classification"] = "stepstone_supported_single_apply"
        result["stepstone_apply_variant_detected"] = "stepstone_single_apply"
        result["apply_transition_classification"] = "transitioned_to_stepstone_single_apply"
        return result

    if stepstone_domain:
        non_application_target = (
            _is_non_application_stepstone_target(url)
            and not _has_stepstone_positive_target_signal(url)
            and not clear_apply_context
            and not authenticated_apply_page_detected
        )
        if non_application_target:
            result["target_page_classification"] = "stepstone_non_application_target"
            result["non_application_target_detected"] = True
            result["apply_transition_classification"] = "transitioned_to_non_application_target"
            result["candidate_rejected_reason"] = "non_application_target"
            return result

        if (
            _has_stepstone_positive_target_signal(url)
            or clear_apply_context
            or authenticated_apply_page_detected
        ):
            result["target_page_classification"] = "stepstone_application_variant_detected"
            result["stepstone_apply_variant_detected"] = "stepstone_application_variant"
            result["apply_transition_classification"] = (
                "transitioned_to_stepstone_application_variant"
            )
            return result

        result["target_page_classification"] = "stepstone_unknown_target"
        result["apply_transition_classification"] = "transitioned_to_unknown_stepstone_target"
        result["candidate_rejected_reason"] = "stepstone_target_not_application_like"
        return result

    return result
