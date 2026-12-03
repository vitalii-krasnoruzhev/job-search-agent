"""Reads StepStone search and vacancy pages from the data embedded in them."""
import html
import json
import re
import time
from urllib.parse import urlparse

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from core.geo import work_mode

GOTO_TIMEOUT_MS = 30000
DESCRIPTION_MAX_CHARS = 12000
_ITEMS = re.compile(r'"items":\s*(?=\[\{"harmonisedId")')
_DETAIL_SCRIPT = """
() => {
  const pick = a => { const e = document.querySelector(`[data-at='${a}']`); return e ? e.innerText.trim() : ''; };
  return {
    title: pick('header-job-title') || (document.querySelector('h1') || {innerText: ''}).innerText.trim(),
    company: pick('metadata-company-name'),
    location: pick('metadata-location'),
    work_type: pick('metadata-work-type'),
    contract: pick('metadata-contract-type'),
    description: pick('job-ad-content'),
    ld: [...document.querySelectorAll("script[type='application/ld+json']")].map(e => e.textContent),
  };
}
"""


class SiteRefused(Exception):
    """The site refused a request. The run stops; nothing is retried or bypassed."""


def plain(text):
    text = re.sub(r"<(?:br|/p|/li|/div|/h\d)[^>]*>", "\n", text or "", flags=re.IGNORECASE)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())


def vacancy_link(url):
    parsed = urlparse(url or "")
    host_ok = parsed.netloc in {"www.stepstone.de", "stepstone.de"}
    if parsed.scheme == "https" and host_ok and re.search(r"/stellenangebote--.+-inline\.html$", parsed.path):
        return f"https://www.stepstone.de{parsed.path}"
    return ""


def parse_search(page_html):
    """Jobs of a result page, or None when the page has no readable result data."""
    found = _ITEMS.search(page_html)
    if not found:
        return None
    try:
        items, _ = json.JSONDecoder().raw_decode(page_html[found.end():])
    except ValueError:
        return None
    jobs = []
    for item in items:
        link = vacancy_link(item.get("url"))
        title = " ".join((item.get("title") or "").split())
        company = " ".join((item.get("companyName") or "").split())
        if not link or not title:
            continue
        jobs.append(
            {
                "link": link,
                "source_url": link,
                "source": "stepstone",
                "id": str(item.get("id") or ""),
                "title": title,
                "company": "" if item.get("isAnonymous") else company,
                "raw_location": " ".join((item.get("location") or "").split()),
                "section": item.get("section") or "",
                "published": (item.get("datePosted") or "")[:10],
                "labels": sorted(
                    label.get("type", "") for label in item.get("labels") or [] if isinstance(label, dict)
                ),
                "snippet": plain(f"{item.get('textSnippet') or ''}<br>{item.get('jobBenefitsHtml') or ''}"),
                "description": "",
            }
        )
    return jobs


def _postings(scripts):
    for raw in scripts:
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                yield item


def _as_list(value):
    return value if isinstance(value, list) else [value] if value else []


def apply_detail(job, raw):
    """Merge one vacancy page into a job. No advert text means no description."""
    posting = next(_postings(raw.get("ld") or []), {})
    geo = []
    for place in _as_list(posting.get("jobLocation")):
        point = (place or {}).get("geo") or {}
        try:
            geo.append((float(point["latitude"]), float(point["longitude"])))
        except (KeyError, TypeError, ValueError):
            continue
    organization = posting.get("hiringOrganization")
    ld_company = organization.get("name", "") if isinstance(organization, dict) else ""
    job.update(
        title=" ".join((raw.get("title") or job["title"]).split()),
        company=" ".join((raw.get("company") or job["company"] or ld_company).split()),
        raw_location=" ".join((raw.get("location") or job["raw_location"]).split()),
        work_type=raw.get("work_type") or "",
        contract=raw.get("contract") or "",
        description=(raw.get("description") or plain(posting.get("description")))[:DESCRIPTION_MAX_CHARS],
        geo=geo,
        telecommute=posting.get("jobLocationType") == "TELECOMMUTE",
        published=job.get("published") or (posting.get("datePosted") or "")[:10],
    )
    if "home-office" in (job.get("card_location") or "").lower() and "home-office" not in job["raw_location"].lower():
        job["raw_location"] += ", Home-Office"
    job["work_mode"] = work_mode(job)
    job["city"] = job["raw_location"].split(",")[0]
    return job


def check_refused(status, title):
    if status in {401, 403, 410, 429, 503} and (status != 410 or "denied" in title.lower()):
        raise SiteRefused(f"status {status}: {title}")
    if re.search(r"access denied|captcha|attention required|zugriff verweigert", title, re.IGNORECASE):
        raise SiteRefused(title)


class Reader:
    """One browser without login; every page load is spaced out."""

    def __init__(self, pause_seconds):
        self.pause_seconds = pause_seconds
        self._last = None

    def __enter__(self):
        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(headless=True)
        self._page = self._browser.new_page()
        return self

    def __exit__(self, *args):
        self._browser.close()
        self._playwright.stop()

    def _open(self, url):
        if self._last is not None:
            time.sleep(max(0, self.pause_seconds - (time.monotonic() - self._last)))
        try:
            response = self._page.goto(url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
        finally:
            self._last = time.monotonic()
        status = response.status if response else 0
        check_refused(status, self._page.title())
        return status

    def search(self, url):
        status = self._open(url)
        if status != 200:
            return None
        return parse_search(self._page.content())

    def detail(self, job):
        status = self._open(job["link"])
        if status != 200:
            return False
        job["card_location"] = job["raw_location"]
        apply_detail(job, self._page.evaluate(_DETAIL_SCRIPT))
        return bool(job["description"])


def collect(reader, queries, log=print):
    """Return (jobs, problems). A vacancy found twice keeps every track and area."""
    jobs, problems = {}, []
    exhausted = set()
    for query in queries:
        lane = (query.track, query.area, query.keyword)
        if lane in exhausted:
            continue
        try:
            found = reader.search(query.url)
        except PlaywrightError as exc:
            found = None
            log(f"- page failed: {str(exc).splitlines()[0]}")
        if found is None:
            problems.append(query.url)
            exhausted.add(lane)
            continue
        main = [job for job in found if job["section"] in {"main", ""}]
        if len(found) < 25 or not main:
            exhausted.add(lane)
        log(f"{query.track}/{query.area}: {query.keyword} p{query.page}: {len(main)} of {len(found)}")
        for job in main:
            known = jobs.setdefault(job["link"], dict(job, matches=[]))
            match = [query.track, query.area]
            if match not in known["matches"]:
                known["matches"].append(match)
    return list(jobs.values()), problems
