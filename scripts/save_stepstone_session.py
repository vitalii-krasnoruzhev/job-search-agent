import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from apply.auth_session_validation import (  # noqa: E402
    DEFAULT_STEPSTONE_HOME_URL,
    DEFAULT_VALIDATION_GOTO_TIMEOUT_MS,
    print_auth_validation_summary,
    run_strong_stepstone_auth_validation,
)


def _confirm_overwrite():
    answer = input("Storage state already exists. Overwrite? (y/N): ").strip().lower()
    return answer == "y"


def _load_candidate_profile():
    profile_path = PROJECT_ROOT / "data" / "candidate_profile.json"
    if not profile_path.exists():
        return {}
    try:
        with profile_path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _resolve_target_storage_path(argv):
    skip_validation = False
    override_target = ""
    for arg in argv[1:]:
        if arg == "--skip-validation":
            skip_validation = True
        elif not override_target:
            override_target = arg
        else:
            print(f"Ignoring unexpected argument: {arg}")

    profile = _load_candidate_profile()
    configured_target = str(profile.get("stepstone_storage_state_path", "") or "").strip()
    target = override_target or configured_target or "data/stepstone_storage_state.json"
    storage_path = (PROJECT_ROOT / target).resolve()
    return storage_path, skip_validation, target


def _launch_browser(playwright):
    try:
        browser = playwright.chromium.launch(channel="chrome", headless=False)
        print("Using installed Chrome for manual login.")
        return browser, "chrome"
    except Exception:
        print("Warning: Chrome channel not available. Falling back to Playwright Chromium.")
        print(
            "Google/social login may be blocked in this fallback browser. "
            "Use normal StepStone login if needed."
        )
        browser = playwright.chromium.launch(headless=False)
        return browser, "chromium"


def _print_save_summary(storage_path):
    file_exists = storage_path.exists()
    file_size = storage_path.stat().st_size if file_exists else 0
    print(f"Storage state file created: {'yes' if file_exists and file_size > 0 else 'no'}")
    print(f"Storage state file path: {storage_path}")
    print(f"Storage state file size bytes: {file_size}")
    return file_exists and file_size > 0


def main():
    storage_path, skip_validation, configured_target = _resolve_target_storage_path(sys.argv)
    storage_path.parent.mkdir(parents=True, exist_ok=True)

    if storage_path.exists():
        print(f"Storage state already exists at: {storage_path}")
        if not _confirm_overwrite():
            print("Keeping existing storage state.")
            return

    print("Saving StepStone storage state via manual login flow.")
    print(f"Storage state target from config/args: {configured_target}")
    print(f"Resolved storage state path: {storage_path}")
    print("Please complete StepStone login manually in the opened browser window.")

    validation = None
    with sync_playwright() as playwright:
        browser, channel = _launch_browser(playwright)
        context = browser.new_context()
        page = context.new_page()
        page.goto(DEFAULT_STEPSTONE_HOME_URL, wait_until="domcontentloaded")
        input("Press Enter to save storage state...")
        context.storage_state(path=str(storage_path))
        print(f"Browser channel used: {channel}")

        if skip_validation:
            print("Storage state validation: skipped (--skip-validation)")
        else:
            validation = run_strong_stepstone_auth_validation(
                context=context,
                project_root=PROJECT_ROOT,
                stepstone_home_url=DEFAULT_STEPSTONE_HOME_URL,
                goto_timeout_ms=DEFAULT_VALIDATION_GOTO_TIMEOUT_MS,
                emit_logs=True,
                validation_label="storage_state_save",
            )
            print_auth_validation_summary(validation, label="Storage state validation summary")
            print(
                "Storage state validation: "
                f"{'passed' if validation.get('reusable_auth_confirmed') else 'failed'}"
            )

        browser.close()

    saved_ok = _print_save_summary(storage_path)
    if not saved_ok:
        print("Storage state save failed: file was not written correctly.")
        return

    if validation and not validation.get("reusable_auth_confirmed"):
        print("Storage state created, but validation indicates auth is not reusable yet.")
        if validation.get("failure_reason"):
            print(f"Validation failure reason: {validation['failure_reason']}")


if __name__ == "__main__":
    main()
