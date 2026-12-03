"""Search tracks (what kind of job) and areas (where), and the queries they make."""
import json
import re
from dataclasses import dataclass, field
from urllib.parse import quote, urlencode

AGES = {1: "age_1", 7: "age_7", 30: "age_30"}
_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


class ProfileError(Exception):
    pass


@dataclass(frozen=True)
class Area:
    id: str
    kind: str  # "local" or "remote"
    location: str
    radius_km: int = 25
    latitude: float = 0.0
    longitude: float = 0.0


@dataclass(frozen=True)
class Track:
    id: str
    name: str
    keywords: tuple
    title_include: tuple
    title_exclude: tuple
    skills: tuple
    preferred: tuple
    areas: tuple


@dataclass(frozen=True)
class Query:
    track: str
    area: str
    keyword: str
    page: int
    url: str


@dataclass(frozen=True)
class Profiles:
    tracks: dict
    areas: dict
    pages: int
    max_age_days: int
    stepstone_apply_only: bool
    pause_seconds: float
    max_queries: int
    title_exclude: tuple = field(default=())


def slug(text):
    """Only plain letters, digits and dashes: the site refuses unusual addresses."""
    cleaned = (text or "").lower().translate(_UMLAUTS)
    return re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-")


def build_url(keyword, area, page, max_age_days, stepstone_apply_only):
    location = "home-office" if area.kind == "remote" else slug(area.location)
    parameters = {}
    if area.kind == "local":
        parameters["radius"] = area.radius_km
    if stepstone_apply_only:
        parameters["am"] = "INTERNAL"
    if max_age_days:
        parameters["ag"] = AGES[max_age_days]
    if page > 1:
        parameters["page"] = page
    query = f"?{urlencode(parameters)}" if parameters else ""
    return f"https://www.stepstone.de/jobs/{quote(slug(keyword))}/in-{quote(location)}{query}"


def _patterns(values, name):
    try:
        for value in values:
            re.compile(value)
    except (re.error, TypeError) as exc:
        raise ProfileError(f"{name}: not a valid pattern: {exc}") from exc
    return tuple(values)


def parse_profiles(data):
    try:
        areas = {}
        for item in data["areas"]:
            area = Area(**item)
            if area.kind not in {"local", "remote"} or area.id in areas:
                raise ProfileError(f"area {area.id}: wrong kind or repeated id")
            if area.kind == "local" and not (
                47 <= area.latitude <= 55.2 and 5.5 <= area.longitude <= 15.2 and 0 < area.radius_km <= 200
            ):
                raise ProfileError(f"area {area.id}: coordinates or radius are wrong")
            areas[area.id] = area
        tracks = {}
        for item in data["tracks"]:
            track = Track(
                id=item["id"],
                name=item["name"],
                keywords=tuple(item["keywords"]),
                title_include=_patterns(item["title_include"], item["id"]),
                title_exclude=_patterns(item.get("title_exclude", []), item["id"]),
                skills=_patterns(item.get("skills", []), item["id"]),
                preferred=_patterns(item.get("preferred", []), item["id"]),
                areas=tuple(item["areas"]),
            )
            if track.id in tracks or not track.keywords or not track.title_include or not track.areas:
                raise ProfileError(f"track {track.id}: repeated or empty")
            if any(not slug(word) for word in track.keywords) or set(track.areas) - set(areas):
                raise ProfileError(f"track {track.id}: unusable keyword or unknown area")
            tracks[track.id] = track
        profiles = Profiles(
            tracks=tracks,
            areas=areas,
            pages=int(data["pages"]),
            max_age_days=int(data["max_age_days"]),
            stepstone_apply_only=bool(data["stepstone_apply_only"]),
            pause_seconds=float(data["pause_seconds"]),
            max_queries=int(data["max_queries"]),
            title_exclude=_patterns(data.get("title_exclude", []), "title_exclude"),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ProfileError(f"search profiles are incomplete: {exc!r}") from exc
    if not tracks or not 1 <= profiles.pages <= 10 or profiles.max_age_days not in {0, *AGES}:
        raise ProfileError("no tracks, or pages/max_age_days out of range")
    if profiles.pause_seconds < 2 or not 1 <= profiles.max_queries <= 200:
        raise ProfileError("pause_seconds must be at least 2, max_queries 1 to 200")
    return profiles


def load_profiles(path):
    try:
        return parse_profiles(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError as exc:
        raise ProfileError(f"copy {path.stem}.example.json to {path.name} and edit it") from exc
    except json.JSONDecodeError as exc:
        raise ProfileError(f"{path.name} is not valid JSON: {exc}") from exc


def build_queries(profiles):
    """Breadth first, so a query limit never silences a whole track or area."""
    lanes = [
        [(track, profiles.areas[area], keyword) for keyword in track.keywords]
        for track in profiles.tracks.values()
        for area in track.areas
    ]
    queries = []
    for page in range(1, profiles.pages + 1):
        for index in range(max(len(lane) for lane in lanes)):
            for lane in lanes:
                if index < len(lane):
                    track, area, keyword = lane[index]
                    url = build_url(
                        keyword, area, page, profiles.max_age_days, profiles.stepstone_apply_only
                    )
                    queries.append(Query(track.id, area.id, keyword, page, url))
    return queries[: profiles.max_queries]
