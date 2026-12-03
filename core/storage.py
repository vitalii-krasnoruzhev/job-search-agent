import json
from datetime import date


def load_json(file_path):
    with open(file_path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def save_json(file_path, data):
    with open(file_path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)


def normalize_status(status):
    allowed = {
        "draft",
        "ready_for_review",
        "applied",
        "interview",
        "rejected",
        "ignored",
        "possibly_sent",
        "approved",
    }
    status_value = (status or "").lower()
    return status_value if status_value in allowed else "applied"


def current_date_string():
    return date.today().strftime("%Y-%m-%d")


def build_application_index(applications):
    links = {}
    company_title = {}
    for app in applications:
        status = normalize_status(app.get("status"))
        link = app.get("link")
        if link:
            links[link] = status
        company = app.get("company")
        title = app.get("title")
        if company and title:
            company_title[(company.lower(), title.lower())] = status
    return links, company_title


def find_application_status(vacancy, link_index, company_title_index):
    link = vacancy.get("link")
    if link and link in link_index:
        return link_index[link]

    company = vacancy.get("company")
    title = vacancy.get("title")
    if company and title:
        key = (company.lower(), title.lower())
        return company_title_index.get(key)

    return None


def find_application_index(applications, vacancy):
    link = vacancy.get("link")
    if link:
        for index, app in enumerate(applications):
            if app.get("link") == link:
                return index

    company = vacancy.get("company")
    title = vacancy.get("title")
    if company and title:
        for index, app in enumerate(applications):
            if app.get("company", "").lower() == company.lower() and app.get(
                "title", ""
            ).lower() == title.lower():
                return index

    return None


def find_application_entry(applications, vacancy):
    index = find_application_index(applications, vacancy)
    if index is None:
        return None
    return applications[index]


def upsert_draft_application(applications, vacancy, cover_letter_path):
    today = current_date_string()
    draft_entry = {
        "company": vacancy.get("company", "Company not listed"),
        "title": vacancy.get("title", "Untitled role"),
        "link": vacancy.get("link", ""),
        "status": "draft",
        "cover_letter_path": cover_letter_path,
        "draft_created_at": today,
        "city": vacancy.get("city", ""),
        "raw_location": vacancy.get("raw_location", ""),
        "source": vacancy.get("source", ""),
        "source_url": vacancy.get("source_url", ""),
        "work_mode": vacancy.get("work_mode", ""),
        "track": vacancy.get("track", ""),
        "evaluation": vacancy.get("evaluation", {}),
    }

    index = find_application_index(applications, vacancy)
    if index is not None:
        existing = applications[index]
        existing_status = normalize_status(existing.get("status"))
        # A letter the person approved in the queue is never replaced by a new run.
        if existing_status in {"applied", "interview", "rejected", "ignored", "possibly_sent", "approved"}:
            return False, "skipped"
        if not existing.get("draft_created_at"):
            existing["draft_created_at"] = today
        existing.update(draft_entry)
        applications[index] = existing
        return True, "updated"

    applications.append(draft_entry)
    return True, "created"


def prepare_final_review(applications):
    ready_entries = []
    changed = False
    today = current_date_string()

    for app in applications:
        status = normalize_status(app.get("status"))
        cover_path = app.get("cover_letter_path")

        if status in {"applied", "interview", "rejected", "ignored", "possibly_sent", "approved"}:
            continue

        if status == "draft" and cover_path:
            app["status"] = "ready_for_review"
            status = "ready_for_review"
            if not app.get("ready_for_review_at"):
                app["ready_for_review_at"] = today
            changed = True

        if status == "ready_for_review" and cover_path:
            if not app.get("ready_for_review_at"):
                app["ready_for_review_at"] = today
                changed = True
            ready_entries.append(app)

    return ready_entries, changed
