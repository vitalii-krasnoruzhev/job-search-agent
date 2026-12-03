"""Where a job really is: distance to an area and how remote it is."""
import math
import re

REMOTE_FULL, REMOTE_LIKELY, HYBRID, ONSITE = "remote_full", "remote_likely", "hybrid", "onsite"

_FULL = re.compile(
    r"100 ?% ?(?:remote|home ?office)|(?:remote|home ?office)[^.]{0,20}100 ?%"
    r"|\b(?:full|fully|vollständig|komplett|ausschließlich|rein)[ -](?:remote|im home ?office)"
    r"|\bremote (?:only|first)\b|remote innerhalb deutschlands|deutschlandweit remote"
)
_UP_TO = re.compile(r"bis zu (?:100 ?%|\d+ ?%|\d+ tage)")
_LIMIT = re.compile(
    r"[1-4](?:[ -]+(?:bis|-|–)?[ -]*[1-5])? tage?(?: pro| in der|/| je)? ?(?:woche)?[^.]{0,30}(?:home ?office|remote|mobil)"
    r"|(?:home ?office|remote|mobil)[^.]{0,30}[1-4] tage?|hybrid|teilweise (?:home ?office|remote)"
    r"|(?:home ?office|remote)[- ](?:möglich|option|anteil|tage)|(?:bis zu )?[1-9]\d ?% (?:home ?office|remote)"
)
_ANY = re.compile(r"home ?office|\bremote\b|mobiles arbeiten|mobile arbeit")
_NONE = re.compile(r"\bkein(?:e|en)? (?:100 ?% )?(?:home ?office|remote)(?:[- ]\w+)?")


def flatten(text):
    # Soft hyphens and zero-width characters split words invisibly.
    text = re.sub("[\u00ad\u200b-\u200d\ufeff]", "", (text or "").lower())
    return re.sub(r"[\s\u2010-\u2015-]+", " ", text)


def distance_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 6371 * 2 * math.asin(math.sqrt(a))


def work_mode(job):
    """Careful on purpose: a partial home office must not look like a remote job."""
    location = flatten(job.get("raw_location"))
    meta = flatten(job.get("work_type"))
    text = _NONE.sub(" ", flatten(" ".join((job.get("title", ""), meta, job.get("description", "")))))
    text_without_up_to = _UP_TO.sub(" ", text)
    if job.get("telecommute") or _FULL.search(text_without_up_to):
        if "hybrid" in flatten(job.get("title")):
            return HYBRID
        # Both a full and a limited home office in one advert: a person decides.
        return REMOTE_LIKELY if _LIMIT.search(_FULL.sub(" ", text)) else REMOTE_FULL
    # The site's own Home-Office place outweighs phrases like "Homeoffice möglich".
    if "home office" in location or "remote" in location or re.search(r"\boder remote\b", flatten(job.get("title"))):
        return REMOTE_LIKELY
    if _LIMIT.search(text):
        return HYBRID
    if _ANY.search(text):
        return HYBRID
    return ONSITE


def in_area(job, area):
    """Return (fits, explanation). Unknown places are left to a person, not dropped."""
    if area.kind == "remote":
        mode = job.get("work_mode") or work_mode(job)
        if mode == REMOTE_FULL:
            return True, "fully_remote"
        if mode == REMOTE_LIKELY:
            return None, "remote_not_confirmed"
        return False, f"not_remote:{mode}"
    points = job.get("geo") or []
    if points:
        nearest = min(distance_km(area.latitude, area.longitude, lat, lon) for lat, lon in points)
        # The site measures to the town border, so allow a little more than the radius.
        return nearest <= area.radius_km + 5, f"distance_km:{nearest:.0f}"
    if job.get("section") == "main":
        return True, "main_result_of_the_area_search"
    return None, "place_unknown"
