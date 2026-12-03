"""One run: search, judge, write letters, prepare applications. Never sends."""
import sys
import time
from collections import Counter
from pathlib import Path

from apply.apply_discovery import run_apply_discovery
from core.apply_pool import build_apply_pool
from core.candidate import load_candidate
from core.config import load_settings
from core.evaluation import APPLY, APPLY_FROM, REJECT, best_judgement, evaluation_summary, load_facts, pairs, title_matches
from core.letter_writer import write_letter
from core.letters import save_letter
from core.local_model import LocalModel, ModelUnavailable
from core.pdf import PdfPrinter
from core.search_profiles import build_queries, load_profiles
from core.storage import prepare_final_review, save_json, upsert_draft_application
from core.store import REAL, TEST, Store
from parsers.stepstone import Reader, SiteRefused, collect

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
OUTPUT_DIR = BASE_DIR / "output" / "generated_letters"

PROFILE_FILE = DATA_DIR / "candidate_profile.json"
SEARCH_PROFILES_FILE = DATA_DIR / "search_profiles.json"
FACTS_FILE = DATA_DIR / "candidate_facts.json"
CANDIDATE_FILE = DATA_DIR / "candidate_cv.json"
HISTORY_BACKUP_FILE = DATA_DIR / "history_backup.json"
# Also read by the login check, which needs the address of a current vacancy.
VACANCY_LINKS_FILE = DATA_DIR / "stepstone_urls.json"
RUN_RESULTS_FILE = DATA_DIR / "run_results.json"
APPLY_DIAGNOSTICS_FILE = DATA_DIR / "apply_diagnostics.json"


def main():
    # Opened first: without a usable history nothing may be searched or opened.
    with Store() as store:
        try:
            return run(store)
        finally:
            store.export(HISTORY_BACKUP_FILE)


def result_row(job, verdict, **more):
    row = {key: job.get(key, "") for key in ("title", "company", "raw_location", "link", "published", "work_mode")}
    return {**row, "verdict": verdict, **more}


def split_by_title(jobs, profiles):
    """Titles no track wants are dropped before their page is opened."""
    fitting, dropped = [], []
    for job in jobs:
        reasons = [title_matches(job["title"], profiles.tracks[track], profiles) for track, _ in pairs(job, profiles)]
        if "" in reasons:
            fitting.append(job)
        else:
            dropped.append(result_row(job, REJECT, blockers=sorted(set(reasons))))
    fitting.sort(key=lambda job: job.get("published") or "", reverse=True)
    return fitting, dropped


def read_and_judge(reader, jobs, profiles, facts):
    judged, unread = [], []
    for job in jobs:
        try:
            complete = reader.detail(job)
        except SiteRefused:
            raise
        except Exception as exc:
            print(f"- vacancy page failed: {str(exc).splitlines()[0]}")
            complete = False
        if not complete:
            # Not judged and not remembered: the next run may read it.
            unread.append(result_row(job, REJECT, blockers=["page_not_read"]))
            continue
        judgement = best_judgement(job, profiles, facts)
        judged.append({"vacancy": job, "score": judgement.score, "judgement": judgement})
        print(f"{judgement.verdict:7} {judgement.score:3} {job['title']} | {job['company']}")
    judged.sort(key=lambda item: item["score"], reverse=True)
    return judged, unread


def write_letters(selected, candidate, settings, applications):
    """Returns how many letters were made. A missing model means no letters, never unchecked ones."""
    if not selected:
        return 0
    made = 0
    try:
        model = LocalModel(settings["letter_model_url"], settings["letter_model"])
    except ModelUnavailable as exc:
        print(f"- no letters: {exc}")
        return 0
    signature = candidate.data.get("cv", {}).get("signature")
    letter_values = {**settings["autofill_values"], "unrestricted_work_permit": settings.get("unrestricted_work_permit") is True,
                     "github_url": candidate.person.get("github", "") if settings.get("letter_github") else ""}
    with PdfPrinter() as printer:
        for item in selected:
            vacancy, track = item["vacancy"], item["judgement"].track
            if track not in candidate.tracks:
                print(f"- no facts for {track}, no letter: {vacancy['title']}")
                continue
            try:
                letter = write_letter(model, model, vacancy, candidate, track)
            except ModelUnavailable as exc:
                print(f"- no letters, the model does not answer: {exc}")
                break
            path = save_letter(printer, vacancy, letter, candidate, letter_values, OUTPUT_DIR,
                               BASE_DIR / signature if signature else "", model.name)
            if path:
                vacancy["cover_letter_path"] = path
                vacancy["track"] = track
                vacancy["evaluation"] = evaluation_summary(item["judgement"])
                made += 1
                upsert_draft_application(applications, vacancy, path)
            else:
                print(f"- no letter: {vacancy['title']}: {'; '.join(letter.problems)[:300]}")
    return made


def run(store):
    settings = load_settings(PROFILE_FILE)
    profiles = load_profiles(SEARCH_PROFILES_FILE)
    facts = load_facts(FACTS_FILE)
    candidate = load_candidate(CANDIDATE_FILE)
    test_mode = settings["test_mode"]
    scope = TEST if test_mode else REAL
    applications = store.load(scope)
    real_history = applications if scope == REAL else store.load(REAL)
    if test_mode and settings["reset_test_history_on_start"]:
        applications = []
        store.save(TEST, applications)
    print(f"Mode: {scope}")

    queries = build_queries(profiles)
    if test_mode:
        queries = queries[: settings["test_query_limit"]]
    detail_limit = settings["test_detail_limit" if test_mode else "detail_limit"]
    letter_limit = settings["test_letter_limit" if test_mode else "letter_limit"]
    tracked = {a.get("link") for a in (*applications, *real_history)} | store.blocked_links()

    rows, judged, refused = [], [], ""
    with Reader(profiles.pause_seconds) as reader:
        try:
            jobs, problems = collect(reader, queries)
            print(f"Found {len(jobs)} vacancies, pages that could not be read: {len(problems)}")
            new = [job for job in jobs if job["link"] not in tracked]
            fitting, dropped = split_by_title(new, profiles)
            rows.extend(dropped)
            print(f"New: {len(new)}, titles that fit: {len(fitting)}, to be read: {min(len(fitting), detail_limit)}")
            if jobs:
                save_json(VACANCY_LINKS_FILE, [job["link"] for job in jobs])
            judged, unread = read_and_judge(reader, fitting[:detail_limit], profiles, facts)
            rows.extend(unread)
        except SiteRefused as exc:
            refused = str(exc)
            print(f"STOPPED, the site refused: {refused}")
    for item in judged:
        j = item["judgement"]
        rows.append(
            result_row(item["vacancy"], j.verdict, score=j.score, track=j.track, area=j.area,
                       reasons=j.reasons, blockers=j.blockers, questions=j.questions)
        )
    save_json(RUN_RESULTS_FILE, rows)

    selected = [item for item in judged if item["judgement"].verdict == APPLY][:letter_limit]
    letters = write_letters(selected, candidate, settings, applications)
    changed = prepare_final_review(applications)[1] or letters
    # Saved before any form is opened: a crash there must not lose the drafts.
    if changed:
        store.save(scope, applications)

    if test_mode and settings["apply_discovery_in_test"] and not refused:
        pool, rejected = build_apply_pool(
            selected, [applications, real_history], {**settings, "score_threshold": APPLY_FROM}, store.blocked_links()
        )
        print(f"To be opened: {len(pool)}, not opened: {len(rejected)}")
        for item in rejected:
            print(f"- not opened: {item['reason']}: {item['title']}")
        run_apply_discovery(pool, settings, APPLY_DIAGNOSTICS_FILE, store)

    print("Verdicts:", dict(Counter(row["verdict"] for row in rows)), f"| letters: {letters}")
    return 1 if refused else 0


if __name__ == "__main__":
    started = time.monotonic()
    code = main()
    print(f"Total runtime: {time.monotonic() - started:.0f}s")
    sys.exit(code)
