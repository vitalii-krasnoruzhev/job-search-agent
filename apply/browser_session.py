"""Browser start, profiles and page cleanup."""
import platform
from pathlib import Path


def _safe_close(page):
    if page is None:
        return False
    try:
        page.close()
        return True
    except Exception:
        return False


def _cleanup_vacancy_pages(context, baseline_page_ids, debug_output):
    current_pages = list(context.pages)
    new_pages = [page for page in current_pages if id(page) not in baseline_page_ids]
    closed_count = 0
    for page in new_pages:
        if _safe_close(page):
            closed_count += 1

    if debug_output:
        print(f"New pages opened during vacancy: {len(new_pages)}")
        print(f"Cleanup closed extra page: {'yes' if closed_count > 0 else 'no'}")

    return len(new_pages), closed_count


def _cleanup_all_context_pages(context):
    pages = list(context.pages)
    closed_count = 0
    for page in pages:
        if _safe_close(page):
            closed_count += 1
    return len(pages), closed_count


def _cleanup_startup_profile_pages_keep_one(context):
    pages = list(context.pages)
    strategy = "keep_one_page"
    created_seed_page = False
    if not pages:
        try:
            seeded_page = context.new_page()
            seeded_page.goto("about:blank", wait_until="domcontentloaded", timeout=2000)
            created_seed_page = True
            strategy = "seed_blank_page"
        except Exception:
            seeded_page = None
        pages = list(context.pages)
        if seeded_page is not None and seeded_page not in pages:
            pages.append(seeded_page)

    if not pages:
        return 0, 0, 0, "keep_one_page_failed"

    keep_page = pages[0]
    for candidate in pages:
        try:
            if not candidate.is_closed():
                keep_page = candidate
                break
        except Exception:
            continue

    closed_count = 0
    for page in pages:
        if page is keep_page:
            continue
        if _safe_close(page):
            closed_count += 1

    try:
        keep_page.goto("about:blank", wait_until="domcontentloaded", timeout=2000)
    except Exception:
        pass

    pages_after = list(context.pages)
    kept_alive = 1 if pages_after else 0
    if created_seed_page:
        strategy = "seed_blank_page"
    return len(pages), kept_alive, closed_count, strategy


def _maybe_pause_before_cleanup(entry, pause_enabled, debug_output):
    should_pause = (
        pause_enabled
        and entry.get("supported_for_autofill")
        and entry.get("apply_flow_type") == "stepstone_single_apply"
        and entry.get("wizard_final_state") == "pre_submit_ready"
    )
    if not should_pause:
        return False
    print("Paused for manual review before cleanup. Press Enter to continue.")
    if debug_output:
        print("Paused for manual review before cleanup")
    try:
        input()
    except EOFError:
        pass
    return True


def _probe_os_default_chrome_path(browser_engine):
    system_name = platform.system().lower()
    candidates = []
    if browser_engine in {"auto", "chrome"}:
        if system_name == "windows":
            candidates = [
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            ]
        elif system_name == "darwin":
            candidates = [
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            ]
        elif system_name == "linux":
            candidates = [
                "/usr/bin/google-chrome",
                "/usr/bin/google-chrome-stable",
            ]

    for candidate in candidates:
        if Path(candidate).exists():
            return candidate, True, candidates
    return "", False, candidates


def _build_persistent_launch_plan(
    browser_engine, configured_exec_path, configured_exec_found, default_exec_path_found
):
    plan = []
    if browser_engine == "auto":
        if configured_exec_found:
            plan.append("configured_path")
        if default_exec_path_found:
            plan.append("os_default_path")
        plan.extend(["chrome_channel", "edge_channel", "chromium_fallback"])
    elif browser_engine == "chrome":
        if configured_exec_found:
            plan.append("configured_path")
        if default_exec_path_found:
            plan.append("os_default_path")
        plan.extend(["chrome_channel", "chromium_fallback"])
    elif browser_engine == "edge":
        plan.extend(["edge_channel", "chromium_fallback"])
    else:
        plan.append("chromium_fallback")

    # Deduplicate while preserving order.
    deduped = []
    seen = set()
    for item in plan:
        if item in seen:
            continue
        seen.add(item)
        deduped.append(item)
    return deduped


def _launch_persistent_profile_context(
    playwright,
    user_data_dir,
    chrome_profile_directory,
    browser_engine,
    configured_exec_path,
    configured_exec_found,
    os_default_exec_path,
    os_default_exec_found,
):
    launch_args = (
        [f"--profile-directory={chrome_profile_directory}"]
        if chrome_profile_directory
        else None
    )
    plan = _build_persistent_launch_plan(
        browser_engine,
        configured_exec_path,
        configured_exec_found,
        os_default_exec_found,
    )
    launch_errors = {}
    context = None
    launch_method = "none"

    for launch_step in plan:
        if context is not None:
            break
        try:
            if launch_step == "configured_path":
                context = playwright.chromium.launch_persistent_context(
                    user_data_dir,
                    service_workers="block",
                    headless=False,
                    executable_path=configured_exec_path,
                    args=launch_args,
                )
                launch_method = "configured_path"
            elif launch_step == "os_default_path":
                context = playwright.chromium.launch_persistent_context(
                    user_data_dir,
                    service_workers="block",
                    headless=False,
                    executable_path=os_default_exec_path,
                    args=launch_args,
                )
                launch_method = "os_default_path"
            elif launch_step == "chrome_channel":
                context = playwright.chromium.launch_persistent_context(
                    user_data_dir,
                    service_workers="block",
                    headless=False,
                    channel="chrome",
                    args=launch_args,
                )
                launch_method = "chrome_channel"
            elif launch_step == "edge_channel":
                context = playwright.chromium.launch_persistent_context(
                    user_data_dir,
                    service_workers="block",
                    headless=False,
                    channel="msedge",
                    args=launch_args,
                )
                launch_method = "edge_channel"
            else:
                context = playwright.chromium.launch_persistent_context(
                    user_data_dir,
                    service_workers="block",
                    headless=False,
                    args=launch_args,
                )
                launch_method = "chromium_fallback"
        except Exception as exc:
            launch_errors[launch_step] = str(exc)

    return context, launch_method, launch_errors, plan
