"""Judges a vacancy and explains every point of the score."""
import json
import re
from dataclasses import dataclass
from datetime import date

from core.geo import flatten, in_area

APPLY, REVIEW, REJECT = "apply", "review", "reject"
APPLY_FROM, REVIEW_FROM = 8, 4
LEVELS = {"A1": 1, "A2": 2, "B1": 3, "B2": 4, "C1": 5, "C2": 6}


class FactsError(Exception):
    pass


@dataclass(frozen=True)
class Facts:
    german: str
    english: str
    years: float
    degree: bool
    driver_license: object = None  # True, False or None for "not known"
    night_shifts: object = None
    travel: object = None
    max_years: int = 4  # adverts asking for more are rejected
    tolerated_german_gap: int = 0  # levels above the own one that cost nothing


@dataclass
class Judgement:
    verdict: str
    score: int
    track: str
    area: str
    reasons: list
    blockers: list
    questions: list


def evaluation_summary(judgement):
    """What the review queue shows about a judgement: plain data, short lists."""
    return {
        "verdict": judgement.verdict, "score": judgement.score, "track": judgement.track, "area": judgement.area,
        "reasons": [str(r) for r in judgement.reasons][:8], "blockers": [str(b) for b in judgement.blockers][:8],
        "questions": [str(q) for q in judgement.questions][:8],
    }


def load_facts(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        facts = Facts(**data)
    except FileNotFoundError as exc:
        raise FactsError(f"copy {path.stem}.example.json to {path.name} and edit it") from exc
    except (TypeError, ValueError) as exc:
        raise FactsError(f"{path.name} is wrong: {exc}") from exc
    if facts.german not in LEVELS or facts.english not in LEVELS or not 0 <= facts.years <= 60 or facts.max_years < facts.years:
        raise FactsError(f"{path.name}: language levels or years are wrong")
    return facts


def title_matches(title, track, profiles):
    """Empty string when the title fits the track, else the reason."""
    text = flatten(title)
    for pattern in (*profiles.title_exclude, *track.title_exclude):
        if re.search(pattern, text):
            return f"title_excluded:{re.search(pattern, text).group(0)}"
    if not any(re.search(pattern, text) for pattern in track.title_include):
        return "title_not_for_this_track"
    return ""


_YEARS = re.compile(
    r"(\d{1,2}) ?\+?(?: ?(?:bis|to|/|oder|–) ?(\d{1,2}))? ?\+? ?(?:jahre?n?|years?)\b(?=[^.;\n]{0,70}(?:erfahrung|experience|praxis))"
    r"|(?:erfahrung|experience|praxis)[^.;\n]{0,50}?(?:mindestens|mind\.?|min\.?|at least|von|über) (\d{1,2}) ?\+? ?(?:jahre?n?|years?)"
)
_SEVERAL = re.compile(r"mehrjährig\w* [^.;\n]{0,40}(?:erfahrung|praxis)|several years|langjährig\w* [^.;\n]{0,40}erfahrung")
_BEGINNER = re.compile(
    r"berufseinsteiger|quereinsteiger|einsteiger|absolvent|junior|\btrainee\b|erste (?:praktische |berufliche )?(?:berufs)?erfahrung|"
    r"auch ohne (?:berufs)?erfahrung|entry level|keine (?:berufs)?erfahrung (?:nötig|erforderlich|notwendig)"
)


def required_years(text):
    """Smallest stated requirement; company history ("seit 30 Jahren") does not count."""
    values = []
    for match in _YEARS.finditer(text):
        value = int(next(g for g in match.groups() if g))
        if value <= 15:
            values.append(value)
    if values:
        return min(values)
    return 3 if _SEVERAL.search(text) else 0


_OTHER_LANGUAGES = r"deutsch|german|englisch|english|französisch|french|spanisch|italienisch"
_LEVEL_WORDS = (
    ("C2", r"\bc2\b|muttersprach\w*|native"),
    ("C1", r"\bc1\b|verhandlungssicher\w*|fließend\w*|fluent\w*|sehr gut\w*|very good|ausgezeichnet\w*|excellent|sicher\w*|proficien\w*"),
    ("B2", r"\bb2\b|\bgut\w*|\bgood"),
    ("B1", r"\bb1\b|grundkenntnis\w*|grundlegend\w*|\bbasic"),
)
_OPTIONAL = r"von vorteil|wünschenswert|\ba plus\b|advantage|nice to have|idealerweise|\bbonus\b"


def _levels(text):
    """(position, level) of every level word, longest reading first."""
    found, taken = [], []
    for level, pattern in _LEVEL_WORDS:
        for match in re.finditer(pattern, text):
            if not any(a < match.end() and match.start() < b for a, b in taken):
                taken.append(match.span())
                found.append((match.start(), level))
    return sorted(found)


def required_language(text, names):
    """Strictest level the advert demands in this language, or an empty string."""
    strictest = ""
    text = re.sub(r"\b(mind|min|bzw|inkl|ca)\.", r"\1", text)
    for clause in re.split(r"[.;\n•·]", text):
        for name in re.finditer(names, clause):
            after = clause[name.end():]
            next_language = re.search(_OTHER_LANGUAGES, after)
            own = after[: next_language.start()] if next_language else after
            if re.search(_OPTIONAL, own[:60]) or re.search(r"idealerweise[^,]{0,30}$", clause[: name.start()]):
                continue
            # "Deutsch (mind. C1)" names its own level; otherwise the nearest word before counts.
            bracket = re.match(r"\w*[^(,]{0,25}\(([^)]{0,40})", own) or re.match(r"\w*[- ]{1,3}((?:[abc][12][/ ]*)+)", own)
            levels = _levels(bracket.group(1)) if bracket else []
            # "Englisch gut": the word right behind the language.
            behind = [found for start, found in _levels(own[:30]) if not own[:start].strip()]
            if not levels and behind and re.match(r"\s*\w+(?: \w+)?\s*(?:[,()]|$|in wort)", own):
                levels = [(0, behind[0])]
            if levels:
                level = min((found for _, found in levels), key=LEVELS.get)
            else:
                before = _levels(clause[max(0, name.start() - 70): name.start()])
                later = _levels(own[:30])
                if not before and not later:
                    continue
                level = before[-1][1] if before else later[0][1]
            strictest = max(strictest, level, key=lambda value: LEVELS.get(value, 0))
    return strictest


def _days_old(published, today):
    try:
        return (today - date.fromisoformat(published)).days
    except (TypeError, ValueError):
        return None


def judge(job, track, area, profiles, facts, today=None):
    today = today or date.today()
    score, reasons, blockers, questions = 0, [], [], []

    def add(points, reason):
        nonlocal score
        score += points
        reasons.append(f"{points:+d} {reason}")

    problem = title_matches(job.get("title", ""), track, profiles)
    if problem:
        blockers.append(problem)
    else:
        add(4, "title fits the track")
    description = job.get("description") or ""
    if not description:
        blockers.append("description_missing")
    if not job.get("company"):
        blockers.append("company_unknown")

    fits, place = in_area(job, area)
    if fits is False:
        blockers.append(place)
    elif fits is None:
        questions.append(place)
    else:
        add(1, f"place: {place}")

    lines = re.sub("[\u00ad\u200b-\u200d\ufeff]", "", description.lower())
    lines = re.sub(r"[\u2010-\u2015-]", " ", lines)
    lines = re.sub(r"[ \t]+", " ", lines)
    title = flatten(job.get("title"))

    years = required_years(lines)
    beginner = bool(_BEGINNER.search(title) or _BEGINNER.search(lines))
    if years > facts.max_years:
        blockers.append(f"experience_years:{years}")
    elif years > facts.years + 1:
        add(-1 if beginner or facts.max_years >= 5 else -3, f"asks for {years} years of experience")
    if beginner:
        add(3, "open to beginners")

    german = required_language(lines, r"deutsch(?!land)|german(?!y)")
    if german:
        gap = LEVELS[german] - LEVELS[facts.german] - facts.tolerated_german_gap
        add({0: 1, 1: -2}.get(max(0, gap), -4), f"German {german}")
    english = required_language(lines, r"englisch|english")
    if english:
        gap = LEVELS[english] - LEVELS[facts.english]
        if gap > 0:
            add(-min(3, gap), f"English {english}")
    if len(re.findall(r"\b(?:the|and|with|you|our)\b", lines)) > 2 * len(re.findall(r"\b(?:und|der|die|mit|wir)\b", lines)):
        add(-2, "advert is in English")

    hits = [pattern for pattern in track.skills if re.search(pattern, lines)]
    if hits:
        add(min(4, len(hits)), f"known skills: {len(hits)}")
    if any(re.search(pattern, f"{title}\n{lines}") for pattern in track.preferred):
        add(2, "preferred technology")

    if re.search(r"(?:abgeschlossenes|abgeschlossene[sn]?) (?:\w+ )?studium|bachelor|master", lines) and not facts.degree:
        add(-2, "asks for a degree")
    for pattern, fact, name in (
        (r"(?<!boots)(?<!stapler)führerschein|driving licen[cs]e|driver'?s licen[cs]e", facts.driver_license, "driver_license"),
        (r"schicht(?:dienst|arbeit|betrieb|bereitschaft)|nachtschicht", facts.night_shifts, "shift_work"),
        (r"reisebereitschaft|reisetätigkeit|willingness to travel", facts.travel, "travel"),
    ):
        demanded = [c for c in re.split(r"[.;\n•·]", lines) if re.search(pattern, c) and not re.search(_OPTIONAL, c)]
        if demanded:
            if name == "driver_license" and fact is False:
                blockers.append("driver_license_needed")
            elif fact is None:
                questions.append(name)
            elif fact is False:
                add(-3, f"asks for {name}")

    age = _days_old(job.get("published"), today)
    if age is not None and 0 <= age <= 7:
        add(1, "published this week")
    if "NO_COVER_LETTER" in job.get("labels", []):
        questions.append("no_cover_letter_wanted")

    unsure = [q for q in questions if q in {"remote_not_confirmed", "place_unknown"}]
    if blockers or score < REVIEW_FROM:
        verdict = REJECT
    elif score < APPLY_FROM or unsure:
        verdict = REVIEW
    else:
        verdict = APPLY
    return Judgement(verdict, score, track.id, area.id, reasons, blockers, questions)


def pairs(job, profiles):
    """Every track in the areas where the vacancy was found: a search for one
    direction often brings vacancies of the other."""
    areas = {area for _, area in job["matches"]}
    return [(t, a) for t in profiles.tracks for a in profiles.tracks[t].areas if a in areas]


def best_judgement(job, profiles, facts, today=None):
    """The best of every track and area the vacancy was found in."""
    order = {APPLY: 2, REVIEW: 1, REJECT: 0}
    results = [
        judge(job, profiles.tracks[track], profiles.areas[area], profiles, facts, today)
        for track, area in pairs(job, profiles)
    ]
    return max(results, key=lambda j: (order[j.verdict], j.score, -len(j.blockers)))
