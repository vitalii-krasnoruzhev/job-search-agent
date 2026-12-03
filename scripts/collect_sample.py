"""Collects vacancies for labeling, without login and without applying.

The sample also holds titles the rules reject: otherwise a good vacancy lost by
the rules could never be noticed.

  python scripts/collect_sample.py [number of vacancies to read, default 90]
"""
import json
import os
import random
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.evaluation import pairs, title_matches  # noqa: E402
from core.search_profiles import build_queries, load_profiles  # noqa: E402
from parsers.stepstone import Reader, SiteRefused, collect  # noqa: E402

SAMPLE_FILE = ROOT / "data" / "vacancy_sample.json"


def write(path, data):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, path)


def choose(jobs, profiles, limit, seed=1):
    """Half from fitting titles, a quarter from rejected ones, spread over the tracks."""
    generator = random.Random(seed)
    groups = {}
    for job in jobs:
        fits = any(not title_matches(job["title"], profiles.tracks[t], profiles) for t, _ in pairs(job, profiles))
        groups.setdefault((fits, *job["matches"][0]), []).append(job)
    for group in groups.values():
        generator.shuffle(group)
    chosen = []
    for fits, share in ((True, 0.75), (False, 0.25)):
        lanes = [group for key, group in sorted(groups.items()) if key[0] == fits]
        target = len(chosen) + round(limit * share)
        while any(lanes) and len(chosen) < target:
            for lane in lanes:
                if lane and len(chosen) < target:
                    chosen.append(lane.pop())
    return chosen


def main(limit):
    profiles = load_profiles(ROOT / "data" / "search_profiles.json")
    result = {"jobs": [], "seen": 0, "problems": [], "refused": ""}
    with Reader(profiles.pause_seconds) as reader:
        try:
            jobs, result["problems"] = collect(reader, build_queries(profiles))
            result["seen"] = len(jobs)
            result["titles"] = [{"title": j["title"], "matches": j["matches"]} for j in jobs]
            print("found:", len(jobs), Counter(tuple(m) for j in jobs for m in j["matches"]))
            for number, job in enumerate(choose(jobs, profiles, limit), start=1):
                try:
                    complete = reader.detail(job)
                except SiteRefused:
                    raise
                except Exception as exc:
                    print("- vacancy failed:", str(exc).splitlines()[0])
                    continue
                if complete:
                    result["jobs"].append(job)
                print(f"{number}: {'read' if complete else 'no advert text'}", flush=True)
        except SiteRefused as exc:
            result["refused"] = str(exc)
            print("STOPPED, the site refused:", exc)
    write(SAMPLE_FILE, result)
    print("written:", len(result["jobs"]), "problems:", len(result["problems"]))
    return 1 if result["refused"] else 0


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 90))
