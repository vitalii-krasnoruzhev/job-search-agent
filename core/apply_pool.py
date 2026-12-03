"""Decides which vacancies may be opened for an application.

Fail closed: only finally selected vacancies, never an excluded title, never a
repeat, and only with a letter written for exactly this vacancy.
"""
import hashlib
import json
import re
from pathlib import Path

from core.storage import build_application_index, find_application_status

FINAL_STATUSES = {"applied", "interview", "rejected", "ignored", "possibly_sent"}
PLACEHOLDER_COMPANIES = {"company", "company not listed", "passe ich gut zu dieser stelle?"}

def company_is_known(company):
    cleaned = " ".join((company or "").split()).lower()
    return bool(cleaned) and cleaned not in PLACEHOLDER_COMPANIES


def title_is_excluded(title, excluded_keywords):
    return any(
        re.search(rf"(?<!\w){re.escape(word)}(?!\w)", title or "", re.IGNORECASE)
        for word in excluded_keywords
        if word
    )


def letter_record_path(path):
    return Path(path).with_suffix(".json")


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def letter_problem(path_value, vacancy):
    """Empty string when the letter belongs to this vacancy, else the reason."""
    if not path_value or not Path(path_value).is_file():
        return "letter_missing"
    try:
        record = json.loads(letter_record_path(path_value).read_text(encoding="utf-8"))
        unchanged = record["sha256"] == file_hash(path_value) and Path(path_value).read_bytes()[:5] == b"%PDF-"
        link, company, title = record["link"], record["company"], record["title"]
    except (OSError, ValueError, KeyError, TypeError):
        return "letter_unreadable"
    if not unchanged:
        return "letter_changed"
    if not company or company != vacancy.get("company"):
        return "letter_for_other_company"
    if not title or not link or title != vacancy.get("title") or link != vacancy.get("link"):
        return "letter_for_other_vacancy"
    return ""


def build_apply_pool(selected, histories, settings, blocked_links=()):
    """Return (pool, rejected). `histories` is every application list that counts."""
    indexes = [build_application_index(history) for history in histories]
    blocked = set(blocked_links)
    seen = set()
    pool, rejected = [], []
    for item in selected:
        vacancy = item.get("vacancy", {})
        link = vacancy.get("link", "")
        statuses = {find_application_status(vacancy, *index) for index in indexes}
        key = (
            (vacancy.get("company") or "").strip().lower(),
            (vacancy.get("title") or "").strip().lower(),
        )
        if not link:
            reason = "link_missing"
        elif item.get("score", 0) < settings["score_threshold"]:
            reason = "below_threshold"
        elif title_is_excluded(vacancy.get("title", ""), settings["excluded_keywords"]):
            reason = "excluded_title"
        elif not company_is_known(vacancy.get("company")):
            reason = "company_unknown"
        elif not vacancy.get("description"):
            reason = "description_missing"
        elif statuses & FINAL_STATUSES:
            reason = "already_handled"
        elif link in blocked:
            reason = "earlier_attempt_unresolved"
        elif link in seen or key in seen:
            reason = "duplicate_in_run"
        else:
            reason = letter_problem(vacancy.get("cover_letter_path", ""), vacancy)
        if reason:
            rejected.append({"link": link, "title": vacancy.get("title", ""), "reason": reason})
            continue
        seen.update((link, key))
        vacancy["cover_letter_path_source"] = "direct_vacancy_metadata"
        pool.append(item)
    return pool, rejected
