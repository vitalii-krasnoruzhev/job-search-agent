"""Makes one CV per track as PDF from data/candidate_cv.json.

  python scripts/make_cv.py

A project link is printed only when the page opens without login.
"""
import sys
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.candidate import load_candidate  # noqa: E402
from core.pdf import PdfPrinter, cv_html  # noqa: E402

OUTPUT_DIR = ROOT / "output" / "cv"


def is_public(url, tries=3):
    """A short network hiccup must not drop a real link; a private page never opens."""
    if not url.startswith("https://github.com/"):
        return False
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "link-check"}), timeout=15) as answer:
                return answer.status == 200
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return False
        except OSError:
            pass
        time.sleep(2 * (attempt + 1))
    return False


def main():
    candidate = load_candidate(ROOT / "data" / "candidate_cv.json")
    cv, person = candidate.data["cv"], candidate.person
    projects = cv["projects"]
    wanted = {p["url"] for p in projects.values() if p.get("url")}
    links = {url for url in wanted if is_public(url)}
    if links and person.get("github"):
        links.add(person["github"])
    for url in sorted(wanted - links):
        print("not public, link left out:", url)
    stamp = f"{person['city'].split()[-1]}, {date.today():%d.%m.%Y}"
    with PdfPrinter() as printer:
        for track, content in cv["tracks"].items():
            document = cv_html(person, {**cv["common"], **content}, projects, stamp,
                               ROOT / cv.get("photo", ""), ROOT / cv.get("signature", ""), links)
            name = f"Lebenslauf_{person['name'].replace(' ', '_')}_{track}.pdf"
            print("written:", printer.save(document, OUTPUT_DIR / name, preview=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
