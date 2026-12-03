import json


def load_json(file_path):
    with open(file_path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def get_list(value, default):
    return value if isinstance(value, list) else default


def cv_files(value):
    """Track id -> CV file; anything malformed counts as not configured."""
    if not isinstance(value, dict):
        return {}
    return {str(k): v for k, v in value.items() if isinstance(v, str) and v.strip()}


def cv_for_track(settings, track):
    """The CV of the vacancy's track, else the one general CV, else empty."""
    return settings.get("cv_files", {}).get(track or "", "") or settings.get("cv_file_path", "")


def load_settings(profile_file):
    profile = load_json(profile_file)
    browser_engine = str(profile.get("browser_engine", "auto") or "auto").strip().lower()
    if browser_engine not in {"auto", "chrome", "edge", "chromium"}:
        browser_engine = "auto"
    autofill_values = {
        "salutation": profile.get("salutation", ""),
        "first_name": profile.get("first_name", ""),
        "last_name": profile.get("last_name", ""),
        "email": profile.get("email", ""),
        "phone": profile.get("phone", ""),
        "city": profile.get("city", ""),
        "address": profile.get("address", ""),
        "postal_code": profile.get("postal_code", ""),
        "salary_expectation": profile.get("salary_expectation", ""),
        "earliest_start_date": profile.get("earliest_start_date", ""),
    }

    return {
        "excluded_keywords": get_list(profile.get("excluded_keywords"), []),
        "test_mode": bool(profile.get("test_mode", True)),
        "test_debug_output": bool(profile.get("test_debug_output", False)),
        "reset_test_history_on_start": bool(profile.get("reset_test_history_on_start", False)),
        "test_query_limit": max(1, int(profile.get("test_query_limit", 6))),
        "test_detail_limit": max(0, int(profile.get("test_detail_limit", 10))),
        "test_letter_limit": max(0, int(profile.get("test_letter_limit", 3))),
        "detail_limit": max(0, int(profile.get("detail_limit", 60))),
        "letter_limit": max(0, int(profile.get("letter_limit", 10))),
        "apply_discovery_in_test": bool(profile.get("apply_discovery_in_test", False)),
        "apply_follow_external_links": bool(profile.get("apply_follow_external_links", False)),
        "supported_apply_flows": get_list(profile.get("supported_apply_flows"), ["stepstone_single_apply"]),
        "apply_discovery_scan_limit": int(profile.get("apply_discovery_scan_limit", 10)),
        "apply_discovery_target_matches": int(profile.get("apply_discovery_target_matches", 1)),
        "stepstone_storage_state_path": profile.get("stepstone_storage_state_path", ""),
        "apply_use_authenticated_session": bool(profile.get("apply_use_authenticated_session", False)),
        "apply_use_chrome_profile": bool(profile.get("apply_use_chrome_profile", False)),
        "chrome_user_data_dir": profile.get("chrome_user_data_dir", ""),
        "chrome_profile_directory": profile.get("chrome_profile_directory", ""),
        "chrome_executable_path": profile.get("chrome_executable_path", ""),
        "browser_engine": browser_engine,
        "auto_bootstrap_if_profile_invalid": bool(profile.get("auto_bootstrap_if_profile_invalid", True)),
        "autofill_values": autofill_values,
        "unrestricted_work_permit": profile.get("unrestricted_work_permit") is True,
        "letter_model_url": profile.get("letter_model_url", "http://127.0.0.1:1234/v1"),
        "letter_model": profile.get("letter_model", "google/gemma-4-26b-a4b-qat"),
        "cv_file_path": profile.get("cv_file_path", ""),
        "cv_files": cv_files(profile.get("cv_files")),
        "letter_github": profile.get("letter_github") is True,
        "pause_before_cleanup_on_safe_presubmit": bool(
            profile.get("pause_before_cleanup_on_safe_presubmit", False)
        ),
        "continue_scanning_after_safe_presubmit": bool(
            profile.get("continue_scanning_after_safe_presubmit", False)
        ),
    }
