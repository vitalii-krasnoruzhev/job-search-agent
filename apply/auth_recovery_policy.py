"""Policy helpers for deciding whether global auth trust should be dropped.

This module keeps weak-vs-strong auth-loss evidence rules in one place,
so apply-discovery control flow can stay consistent and testable.
"""

STRONG_GLOBAL_AUTH_LOSS_REASONS = {
    "auth_url_detected_in_apply_context",
    "login_modal_detected_in_apply_context",
    "login_button_visible_in_apply_context",
    "password_input_visible_in_apply_context",
    "login_modal_detected_on_home",
    "login_button_visible_on_home",
    "auth_url_detected_on_home",
}

WEAK_OR_INCONCLUSIVE_REASONS = {
    "apply_trigger_missing",
    "apply_trigger_follow_failed",
    "validation_vacancy_missing",
    "validation_vacancy_open_failed",
    "validation_exception",
    "profile_launch_failed",
}


def assess_global_revalidation_result(revalidation_result, revalidation_meta):
    """Classify global revalidation outcome and whether bootstrap is allowed.

    Returns a dict with keys used directly by apply-discovery diagnostics.
    """
    meta = revalidation_meta if isinstance(revalidation_meta, dict) else {}
    result = str(revalidation_result or "").strip()
    failure_reason = str(
        meta.get("failure_reason") or meta.get("reason") or ""
    ).strip()

    if result == "profile_valid":
        return {
            "global_revalidation_classification": "global_auth_still_valid",
            "global_auth_trust_retained": True,
            "bootstrap_allowed": False,
            "bootstrap_blocked_due_to_weak_evidence": False,
            "revalidation_failure_strength": "none",
            "auth_recovery_trigger_evidence": "profile_valid",
        }

    evidence = failure_reason or result or "unknown"

    if failure_reason in STRONG_GLOBAL_AUTH_LOSS_REASONS:
        return {
            "global_revalidation_classification": "strong_global_auth_loss",
            "global_auth_trust_retained": False,
            "bootstrap_allowed": True,
            "bootstrap_blocked_due_to_weak_evidence": False,
            "revalidation_failure_strength": "strong",
            "auth_recovery_trigger_evidence": evidence,
        }

    if failure_reason in WEAK_OR_INCONCLUSIVE_REASONS or failure_reason == "":
        return {
            "global_revalidation_classification": "inconclusive_global_revalidation",
            "global_auth_trust_retained": True,
            "bootstrap_allowed": False,
            "bootstrap_blocked_due_to_weak_evidence": True,
            "revalidation_failure_strength": "weak",
            "auth_recovery_trigger_evidence": evidence,
        }

    # Unknown non-empty reason is treated as inconclusive by default to avoid
    # collapsing global auth trust on unverified signals.
    return {
        "global_revalidation_classification": "inconclusive_global_revalidation",
        "global_auth_trust_retained": True,
        "bootstrap_allowed": False,
        "bootstrap_blocked_due_to_weak_evidence": True,
        "revalidation_failure_strength": "weak",
        "auth_recovery_trigger_evidence": evidence,
    }
