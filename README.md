# job-agent

A job search assistant in Python. It collects vacancies, judges them with an explanation for every point, writes cover letters and prepares applications for human review. It is designed to stop before anything is sent.

Working prototype: see [ROADMAP.md](ROADMAP.md) for what is planned and what is known not to work yet.

## How a run works

1. **Search.** Queries are built from search tracks (what kind of job) and areas (where). Result data is read from the page itself; results the site only considers "similar" are ignored.
2. **Title check.** Titles no track wants are dropped before their page is opened.
3. **Reading.** The full advert, place, working model and date of each remaining vacancy.
4. **Judgement.** `apply`, `review` or `reject`, with the reason for every point, hard blockers and open questions.
5. **Letters.** Only for `apply`. A local language model drafts the body for this advert; the result is checked and saved as PDF.
6. **Preparation.** Optional, in test mode: the form is opened and filled, and left before the final button.

## Design decisions

- **A wrong application is worse than a missed one.** Unknown place, unconfirmed remote work or an unanswered question goes to a person.
- **Two layers against sending by mistake:** an allowlist of buttons and a network guard that blocks requests which could carry an application.
- **Attempts are recorded before the first click.** After a crash the vacancy stays blocked until a person resolves it.
- **An unusable history stops the run.** An empty one would cause repeated applications.
- **Partial home office is not remote work.** "Homeoffice möglich" and "bis zu 100 %" do not count as fully remote.
- **The model may word things well, not make them up.** Every letter is built from a list of facts. Code refuses products, numbers, certificates, worn phrases and exaggerations that are not in it, and facts moved to another place of work. A second pass looks for invented statements. What fails six times becomes no letter.
- **Personal texts stay on this computer.** Only a model on localhost may be used, and it never gets contact data.
- **A letter belongs to one vacancy.** A record with link, company, title and checksum is compared before it may be attached.
- **A refusal by the site ends the run.** Nothing is retried or bypassed, and page loads are spaced out.
- **Tests are tested.** Protections are broken on purpose one by one to check that a test notices.

## Structure

| Path | Purpose |
|---|---|
| `main.py` | the run |
| `core/search_profiles.py` | tracks, areas, queries |
| `parsers/stepstone.py` | search and vacancy pages |
| `core/geo.py` | distance and working model |
| `core/evaluation.py` | requirements, score, verdict |
| `core/candidate.py`, `core/local_model.py` | facts about the candidate; local model |
| `core/letter_writer.py`, `core/letters.py` | drafting and checking a letter; finished letter |
| `core/pdf.py`, `scripts/make_cv.py` | PDF; one CV per track |
| `core/apply_pool.py` | which vacancies may be opened |
| `core/store.py` | SQLite history, attempts, backups |
| `apply/` | the application form: guard, checks, steps, fields, uploads, browser |
| `scripts/history.py` | history status, backup, restore, answers for unclear attempts |
| `scripts/collect_sample.py`, `scripts/label.py` | collect vacancies, label them by hand, measure the rules |
| `scripts/review_queue.py` | local review page: vacancy, judgement and letter; approve, edit or skip. It sends nothing |
| `tests/` | no network and no real data |

## Setup

```bash
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

Copy the examples in `data/` and edit them:

| File | Content |
|---|---|
| `candidate_profile.json` | contact data for forms, modes and limits |
| `candidate_facts.json` | languages, experience, degree; `null` means "not known" and becomes a question |
| `candidate_cv.json` | CV, facts for letters, words a letter must never contain |
| `search_profiles.json` | tracks, areas, limits |

Letters need LM Studio with its local server and the model named in `letter_model` of the profile (default `google/gemma-4-26b-a4b-qat`). Without it a run works, but writes no letters. A track without facts gets no letters. In a fact, `anchor` marks sentences about this fact (for example a place of work): they may then name nothing from other facts, and none of the words in `not_with`.

The history database is created once, from older JSON files with `python scripts/history.py import-json`, or from a backup with `restore`. A first start without any history: put `[]` into `data/applications.json` and import it.

## Use

```bash
python main.py
python scripts/make_cv.py
python scripts/history.py status
python scripts/collect_sample.py 90
python scripts/label.py
python scripts/label.py report
python scripts/review_queue.py          # review page for ready letters
python scripts/review_queue.py stats    # how many letters needed a change
python -m unittest discover -s tests -p 'test_*.py'
```

`data/run_results.json` explains every verdict. Operating notes are in [RUNBOOK.md](RUNBOOK.md).

Personal data, sessions, CVs, templates, letters and history never belong to this repository; tests check that.
