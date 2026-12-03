import json
import platform
import socket
import subprocess
import sys
import time
import urllib.request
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


CDP_HOST = "127.0.0.1"
CDP_PORT_START = 9222
CDP_PORT_SCAN_LIMIT = 25


def load_profile_config():
    profile_path = PROJECT_ROOT / "data" / "candidate_profile.json"
    if not profile_path.exists():
        print(f"Missing candidate profile: {profile_path}")
        sys.exit(1)
    with profile_path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    return PROJECT_ROOT, data


def _resolve_path(root, path_value):
    path = Path(path_value).expanduser()
    if not path.is_absolute():
        path = (root / path).resolve()
    return path


def _is_local_tcp_port_free(host, port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) != 0


def _pick_remote_debugging_port(host=CDP_HOST, start=CDP_PORT_START, scan_limit=CDP_PORT_SCAN_LIMIT):
    for offset in range(scan_limit):
        candidate = start + offset
        if _is_local_tcp_port_free(host, candidate):
            return candidate
    return start


def _wait_for_cdp_ready(cdp_url, timeout_seconds=15):
    version_url = cdp_url.rstrip("/") + "/json/version"
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(version_url, timeout=1.2) as response:
                if response.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


def _resolve_storage_state_path(root, profile):
    raw = str(profile.get("stepstone_storage_state_path", "") or "").strip()
    if not raw:
        return None
    path = _resolve_path(root, raw)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _failed_validation_result(failure_reason):
    return {
        "validation_strength": "strong",
        "validation_confidence": "low",
        "validation_classification": "strong_fail",
        "reusable_auth_confirmed": False,
        "profile_ready_for_reuse": False,
        "stepstone_logged_in": False,
        "auth_still_required": True,
        "login_modal_detected": False,
        "login_button_visible_in_apply_context": False,
        "validation_vacancy_opened": False,
        "apply_trigger_checked": False,
        "failure_reason": failure_reason,
        "validation_error": "",
        "error": "",
        "validation_source": "live_cdp_session",
        "validation_launch_method": "none",
        "reused_live_authenticated_browser_session": False,
        "storage_state_export_source": "live_cdp_session",
        "storage_state_exported": False,
        "storage_state_path": "",
        "storage_state_export_error": "",
        # compatibility aliases
        "passed": False,
        "reason": failure_reason,
        "login_button_visible": False,
        "vacancy_opened": False,
        "apply_context_login_button_visible": False,
    }


def _validate_bootstrap_result_from_live_session(root, cdp_url, storage_state_path):
    print("validation source: live_cdp_session")
    print("storage state export source: live_cdp_session")
    with sync_playwright() as playwright:
        browser = None
        try:
            browser = playwright.chromium.connect_over_cdp(cdp_url)
            print("connecting to existing chrome session: yes")
        except Exception as exc:
            print("connecting to existing chrome session: no")
            print(f"Live CDP connection failed: {exc}")
            failed = _failed_validation_result("live_cdp_connect_failed")
            failed["validation_error"] = str(exc)
            failed["error"] = str(exc)
            return failed

        contexts = list(browser.contexts)
        if not contexts:
            print("Live Chrome session contexts detected: 0")
            failed = _failed_validation_result("live_cdp_context_missing")
            return failed

        context = contexts[0]
        print("Live Chrome session contexts detected: yes")
        storage_state_exported = False
        storage_state_export_error = ""

        validation = run_strong_stepstone_auth_validation(
            context=context,
            project_root=root,
            stepstone_home_url=DEFAULT_STEPSTONE_HOME_URL,
            goto_timeout_ms=DEFAULT_VALIDATION_GOTO_TIMEOUT_MS,
            emit_logs=True,
            validation_label="bootstrap",
        )
        validation["validation_launch_method"] = "connect_over_cdp"
        validation["validation_source"] = "live_cdp_session"
        validation["reused_live_authenticated_browser_session"] = True

        if storage_state_path:
            try:
                context.storage_state(path=str(storage_state_path))
                storage_state_exported = True
                print(f"Storage state exported: yes ({storage_state_path})")
            except Exception as exc:
                storage_state_export_error = str(exc)
                print(f"Storage state exported: no ({exc})")
        else:
            print("Storage state exported: skipped (stepstone_storage_state_path not configured)")

        validation["storage_state_export_source"] = "live_cdp_session"
        validation["storage_state_exported"] = storage_state_exported
        validation["storage_state_path"] = str(storage_state_path) if storage_state_path else ""
        validation["storage_state_export_error"] = storage_state_export_error
        return validation


def main():
    root, profile = load_profile_config()
    chrome_user_data_dir = profile.get("chrome_user_data_dir", "")
    chrome_profile_directory = profile.get("chrome_profile_directory", "")
    chrome_executable_path = profile.get("chrome_executable_path", "")

    if not chrome_user_data_dir:
        print("chrome_user_data_dir is not set in data/candidate_profile.json.")
        sys.exit(1)

    if not chrome_executable_path:
        print("chrome_executable_path is not set in data/candidate_profile.json.")
        sys.exit(1)

    user_data_dir = _resolve_path(root, chrome_user_data_dir)
    user_data_dir.mkdir(parents=True, exist_ok=True)

    chrome_exec = _resolve_path(root, chrome_executable_path)
    if not chrome_exec.exists():
        print(f"chrome_executable_path not found: {chrome_exec}")
        sys.exit(1)

    remote_debug_port = _pick_remote_debugging_port()
    cdp_url = f"http://{CDP_HOST}:{remote_debug_port}"
    storage_state_path = _resolve_storage_state_path(root, profile)

    args = [
        str(chrome_exec),
        f"--user-data-dir={user_data_dir}",
        f"--remote-debugging-port={remote_debug_port}",
        f"--remote-debugging-address={CDP_HOST}",
    ]
    if chrome_profile_directory:
        args.append(f"--profile-directory={chrome_profile_directory}")
    args.append(DEFAULT_STEPSTONE_HOME_URL)

    print("Bootstrapping isolated Chrome profile for StepStone.")
    print("Opening Chrome is not enough; bootstrap success requires post-bootstrap validation.")
    print("Launching real Chrome bootstrap: yes")
    print("Using Playwright bootstrap: no")
    print(f"User data dir: {user_data_dir}")
    if chrome_profile_directory:
        print(f"Profile directory: {chrome_profile_directory}")
    print(f"Chrome executable: {chrome_exec}")
    print("Manual login required: yes")
    print("A visible Chrome window will open. Please log in manually.")
    print("Keep Chrome open for live validation (do not close before pressing Enter).")
    print(f"CDP endpoint: {cdp_url}")
    if platform.system().lower() == "darwin":
        print("On macOS, after validation fully quit Chrome with Command + Q before resuming automation.")
    print("After login is complete, return here and press Enter to validate this same live Chrome session.")

    try:
        process = subprocess.Popen(args)
    except Exception as exc:
        print(f"Failed to launch Chrome: {exc}")
        sys.exit(1)

    cdp_ready = _wait_for_cdp_ready(cdp_url, timeout_seconds=15)
    print(f"real chrome launched with remote debugging: {'yes' if cdp_ready else 'no'}")

    try:
        input("After manual login is complete (keep Chrome open), press Enter to run live-session validation...")
    except EOFError:
        pass

    validation = _validate_bootstrap_result_from_live_session(
        root=root,
        cdp_url=cdp_url,
        storage_state_path=storage_state_path,
    )

    print_auth_validation_summary(validation)
    print(
        "reused live authenticated browser session: "
        f"{'yes' if validation.get('reused_live_authenticated_browser_session') else 'no'}"
    )
    print(
        f"Bootstrap validation result: {'passed' if validation.get('reusable_auth_confirmed') else 'failed'}"
    )
    print(
        f"StepStone login appears active: {'yes' if validation.get('stepstone_logged_in') else 'no'}"
    )
    print(
        f"StepStone still asks for login: {'yes' if validation.get('auth_still_required') else 'no'}"
    )
    print(
        f"Login button visible: {'yes' if validation.get('login_button_visible') else 'no'}"
    )
    print(
        f"Login/register modal detected: {'yes' if validation.get('login_modal_detected') else 'no'}"
    )
    print(
        f"Validation vacancy opened: {'yes' if validation.get('validation_vacancy_opened') else 'no'}"
    )
    print(
        "Apply trigger auth check started: "
        f"{'yes' if validation.get('apply_trigger_checked') else 'no'}"
    )
    print(
        "Login button still visible in apply context: "
        f"{'yes' if validation.get('login_button_visible_in_apply_context') else 'no'}"
    )
    print(
        f"Reusable StepStone auth confirmed: {'yes' if validation.get('reusable_auth_confirmed') else 'no'}"
    )
    print(
        f"Storage state export source: {validation.get('storage_state_export_source', 'live_cdp_session')}"
    )
    print(
        f"Storage state exported: {'yes' if validation.get('storage_state_exported') else 'no'}"
    )
    if validation.get("storage_state_path"):
        print(f"Storage state path: {validation['storage_state_path']}")
    if validation.get("storage_state_export_error"):
        print(f"Storage state export error: {validation['storage_state_export_error']}")

    if validation.get("reusable_auth_confirmed"):
        print("Profile ready for reuse: yes")
    else:
        print("Bootstrap validation failed: StepStone auth is not reusable yet")
        print("Profile ready for reuse: no")
        if validation.get("failure_reason"):
            print(f"Validation failure reason: {validation['failure_reason']}")
        print("Recommended next step: manual login did not persist for apply flow")
        print("Recommended next actions:")
        print("- Verify chrome://version Profile Path points to the project-owned profile")
        print("- Confirm login happened in the isolated profile, not system Chrome profile")
        print("- Google-linked login may still be blocked or non-reusable in automation contexts")

    print("Before returning to automation, close Chrome manually to release the profile lock.")
    if platform.system().lower() == "darwin":
        print("On macOS, fully quit Chrome with Command + Q.")
    try:
        input("After closing Chrome manually, press Enter to finish bootstrap...")
    except EOFError:
        pass

    forced_termination_used = False
    chrome_already_closed = process.poll() is not None
    print(f"Chrome already closed by user: {'yes' if chrome_already_closed else 'no'}")
    print("waiting for Chrome process to exit cleanly")
    if not chrome_already_closed:
        try:
            process.wait(timeout=8)
            chrome_already_closed = process.poll() is not None
        except subprocess.TimeoutExpired:
            print("Warning: Chrome process is still running.")
            print("Please close Chrome manually before continuing automation.")
            try:
                input("After closing Chrome manually, press Enter to continue...")
            except EOFError:
                pass
            try:
                process.wait(timeout=8)
                chrome_already_closed = process.poll() is not None
            except subprocess.TimeoutExpired:
                chrome_already_closed = process.poll() is not None

    if not chrome_already_closed and process.poll() is None:
        print("Warning: Chrome is still running after manual close wait.")
        print("Using forced termination as last resort.")
        forced_termination_used = True
        try:
            process.terminate()
            process.wait(timeout=5)
        except Exception:
            try:
                process.kill()
            except Exception:
                pass

    print(f"forced termination used: {'yes' if forced_termination_used else 'no'}")


if __name__ == "__main__":
    main()
