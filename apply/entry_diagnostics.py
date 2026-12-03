"""Classifying outcomes for the diagnostics of one vacancy."""
from apply.auth_detection import is_auth_url
from apply.constants import (
    AUTH_HEURISTIC_SIGNALS,
    AUTH_REDIRECT_HINTS,
    EXTERNAL_OR_NONREUSABLE_URL_TOKENS,
)
from apply.page_reading import _is_stepstone_domain


def _auth_override_used_by_stronger_apply_signal(auth_required, auth_modal, auth_signals):
    if auth_required or auth_modal:
        return False
    signal_set = set(auth_signals or [])
    return (
        "authenticated_apply_page_detected" in signal_set
        and bool(signal_set.intersection(AUTH_HEURISTIC_SIGNALS))
    )


def _classify_vacancy_level_auth_issue(url, domain, auth_signals, stage, flow_hint="unknown"):
    lower_url = (url or "").lower()
    lower_domain = (domain or "").lower()
    lower_signals = {str(signal).lower() for signal in (auth_signals or []) if signal}
    flow_hint = (flow_hint or "unknown").strip().lower()

    if flow_hint in {"external_employer_site", "stepstone_external_cv_download"}:
        return "external_or_nonreusable_apply_variant"
    if not _is_stepstone_domain(lower_domain) and lower_domain:
        return "external_or_nonreusable_apply_variant"
    if any(token in lower_url for token in EXTERNAL_OR_NONREUSABLE_URL_TOKENS):
        return "external_or_nonreusable_apply_variant"

    if is_auth_url(url) or bool(lower_signals.intersection(AUTH_REDIRECT_HINTS)):
        return "suspicious_redirect"

    if stage == "post_click" and flow_hint in {
        "unknown",
        "stepstone_apply_express",
        "stepstone_confirmation_success",
    }:
        return "unsupported_flow"

    return "per_vacancy_auth_variant"


def _skip_reason_for_local_auth_classification(classification, stage):
    stage_suffix = stage or "unknown_stage"
    if classification == "suspicious_redirect":
        return f"{stage_suffix}_suspicious_redirect"
    if classification == "unsupported_flow":
        return f"{stage_suffix}_unsupported_flow_auth_variant"
    if classification == "external_or_nonreusable_apply_variant":
        return f"{stage_suffix}_external_or_nonreusable_apply_variant"
    return f"{stage_suffix}_auth_local_variant"


def _apply_target_page_diagnostics(entry, target_diagnostics):
    if not target_diagnostics:
        return
    target_page_classification = target_diagnostics.get("target_page_classification", "")
    if target_page_classification:
        entry["target_page_classification"] = target_page_classification
    entry["non_application_target_detected"] = bool(
        target_diagnostics.get("non_application_target_detected", False)
    )
    stepstone_variant = target_diagnostics.get("stepstone_apply_variant_detected", "")
    if stepstone_variant:
        entry["stepstone_apply_variant_detected"] = stepstone_variant
    entry["confirmation_like_page_detected"] = bool(
        target_diagnostics.get("confirmation_like_page_detected", False)
    ) or (
        entry.get("apply_flow_type") == "stepstone_confirmation_success"
    )
    transition_classification = target_diagnostics.get("apply_transition_classification", "")
    if transition_classification:
        entry["apply_transition_classification"] = transition_classification
    candidate_rejected_reason = target_diagnostics.get("candidate_rejected_reason", "")
    if candidate_rejected_reason:
        entry["candidate_rejected_reason"] = candidate_rejected_reason


def _apply_transition_failure_diagnostics(entry, failure_diagnostics):
    if not failure_diagnostics:
        return
    entry["apply_transition_classification"] = failure_diagnostics.get(
        "apply_transition_classification", "transition_failed"
    )
    entry["transition_failure_stage"] = failure_diagnostics.get("transition_failure_stage", "")
    rejected_reason = failure_diagnostics.get("candidate_rejected_reason", "")
    if rejected_reason:
        entry["candidate_rejected_reason"] = rejected_reason


def _skip_reason_for_stepstone_variant(variant):
    if variant == "stepstone_apply_express":
        return "not_yet_supported_apply_express"
    if variant == "stepstone_confirmation_success":
        return "confirmation_success_page"
    if variant == "stepstone_external_cv_download":
        return "pre_step_external_cv_download"
    return "flow_not_supported"
