from pathlib import Path
import subprocess
import sys

from apply.auth_session_validation import (
    print_auth_validation_summary,
    run_strong_stepstone_auth_validation,
)


AUTH_GATE_RECOVERY_REASONS = {"not_authenticated", "vacancy_auth_required", "auth_gate_after_click"}


def validate_persistent_profile_context(
    context,
    project_root,
    stepstone_home_url,
    goto_timeout_ms,
    debug_output=False,
    validation_label="runtime_revalidation",
):
    validation_result = run_strong_stepstone_auth_validation(
        context=context,
        project_root=project_root,
        stepstone_home_url=stepstone_home_url,
        goto_timeout_ms=goto_timeout_ms,
        emit_logs=debug_output,
        validation_label=validation_label,
    )
    print_auth_validation_summary(validation_result)

    if validation_result.get("validation_error"):
        return "profile_launch_failed", validation_result

    profile_result = (
        "profile_valid"
        if validation_result.get("reusable_auth_confirmed")
        else "profile_present_but_not_authenticated"
    )
    return profile_result, validation_result


def run_real_chrome_bootstrap_script(debug_output):
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "bootstrap_chrome_profile.py"
    if not script_path.exists():
        print(f"Real Chrome bootstrap script not found: {script_path}")
        return False

    cmd = [sys.executable, str(script_path)]
    print("Real Chrome bootstrap started")
    if debug_output:
        print("Bootstrap command: " + " ".join(cmd))
    try:
        result = subprocess.run(cmd, check=False)
    except Exception as exc:
        print(f"Real Chrome bootstrap failed to start: {exc}")
        return False

    if result.returncode != 0:
        print(f"Real Chrome bootstrap exited with code {result.returncode}")
        return False
    return True


def recover_auth_via_real_bootstrap(
    playwright,
    context,
    reason,
    debug_output,
    chrome_dir_resolved,
    chrome_profile_directory,
    browser_engine,
    chrome_exec_resolved,
    chrome_exec_found,
    os_default_chrome_path,
    os_default_chrome_found,
    launch_persistent_profile_context,
    validate_profile_context,
):
    print(f"Bootstrap triggered because: {reason}")
    print("auth recovery mode: real_bootstrap")
    if reason in AUTH_GATE_RECOVERY_REASONS:
        print("Auth required in project-owned Chrome profile")
    else:
        print("Profile/session bootstrap required in project-owned Chrome profile")
    print("Automation login window is not suitable for Google-linked login")
    print("Switching from automation auth pause to real Chrome bootstrap")
    print("Launching real Chrome bootstrap for manual login")

    if context is not None:
        try:
            context.close()
        except Exception:
            pass

    bootstrap_started = run_real_chrome_bootstrap_script(debug_output)
    if not bootstrap_started:
        print("Real Chrome bootstrap failed before session revalidation")
        print("Revalidation after bootstrap: failed")
        return (
            None,
            "none",
            "profile_launch_failed",
            {"error": "real_bootstrap_start_failed"},
            False,
        )

    print("After bootstrap completes, validating StepStone session again")
    print("Bootstrap returned, validating session")
    (
        recovered_context,
        recovered_launch_method,
        recovery_launch_errors,
        _,
    ) = launch_persistent_profile_context(
        playwright,
        chrome_dir_resolved,
        chrome_profile_directory,
        browser_engine,
        chrome_exec_resolved,
        chrome_exec_found,
        os_default_chrome_path,
        os_default_chrome_found,
    )

    for retry_step, retry_error in recovery_launch_errors.items():
        print(f"Warning: Revalidation launch {retry_step} failed: {retry_error}")

    if recovered_context is None:
        print("Revalidation after bootstrap: failed")
        return (
            None,
            recovered_launch_method,
            "profile_launch_failed",
            {"error": "revalidation_launch_failed_after_bootstrap"},
            False,
        )

    revalidation_result, revalidation_meta = validate_profile_context(recovered_context)
    revalidation_passed = revalidation_result == "profile_valid"
    print(f"Revalidation after bootstrap: {'passed' if revalidation_passed else 'failed'}")
    if debug_output and not revalidation_passed:
        print("Revalidation result detail: " + f"{revalidation_result}")
        if revalidation_meta.get("error"):
            print("Revalidation error detail: " + f"{revalidation_meta['error']}")

    return (
        recovered_context,
        recovered_launch_method,
        revalidation_result,
        revalidation_meta,
        revalidation_passed,
    )
