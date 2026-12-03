"""Turns a checked letter body into a PDF with a record of what it belongs to."""
import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path

from core.apply_pool import company_is_known, file_hash, letter_record_path
from core.letter_writer import clean_title, contact_person, learn_sentence
from core.pdf import letter_html

_WORDS = {
    "de": {
        "subject": "Bewerbung als {title}", "greeting": "Sehr geehrte Damen und Herren,",
        "Frau": "Sehr geehrte Frau {name},", "Herr": "Sehr geehrter Herr {name},",
        "salary": "Meine Gehaltsvorstellung liegt bei {salary} brutto im Jahr.", "start": "Ich kann {start} beginnen.",
        "permit": "Ich habe eine uneingeschränkte Arbeitserlaubnis für Deutschland.",
        "github": "Den Quellcode meiner Projekte finden Sie unter {url}.",
        "end": "Über ein persönliches Gespräch freue ich mich.", "closing": "Mit freundlichen Grüßen",
    },
    "en": {
        "subject": "Application: {title}", "greeting": "Dear Sir or Madam,",
        "Frau": "Dear Ms {name},", "Herr": "Dear Mr {name},",
        "salary": "My salary expectation is {salary} gross per year.", "start": "I can start {start}.",
        "permit": "I hold an unrestricted work permit for Germany.",
        "github": "The source code of my projects is at {url}.",
        "end": "I look forward to meeting you in person.", "closing": "Kind regards",
    },
}
_WANTS_SALARY = r"gehalts(?:vorstellung|wunsch|erwartung)|salary (?:expectation|requirement)"
_WANTS_START = r"eintritts(?:termin|datum)|verfügbarkeit|startdatum|frühestmöglich\w* (?:eintritt|start)|earliest (?:possible )?start|availability|notice period"
_START = {"sofort": {"de": "ab sofort", "en": "immediately"}}


def make_safe_filename(text):
    return re.sub(r"_+", "_", "".join(c if c.isalnum() or c in "-_" else "_" for c in text)).strip("_")


def vacancy_file_id(link):
    match = re.search(r"--(\d+)-inline", link or "")
    return match.group(1) if match else hashlib.sha256((link or "").encode("utf-8")).hexdigest()[:12]


def closing_paragraph(description, language, values):
    """Salary and start date only when the advert asks for them."""
    words, text, parts = _WORDS[language], (description or "").lower(), []
    if values.get("unrestricted_work_permit") is True:
        parts.append(words["permit"])
    github = str(values.get("github_url") or "")
    if github.startswith("https://github.com/"):
        parts.append(words["github"].format(url=github.removeprefix("https://")))
    salary = re.sub(r"\D", "", str(values.get("salary_expectation") or ""))
    if salary and re.search(_WANTS_SALARY, text):
        number = f"{int(salary):,}"
        parts.append(words["salary"].format(salary=f"{number.replace(',', '.')} Euro" if language == "de" else f"EUR {number}"))
    start = str(values.get("earliest_start_date") or "")
    if start and re.search(_WANTS_START, text):
        shown = _START.get(start.lower(), {}).get(language) or (f"ab dem {start}" if language == "de" else f"on {start}")
        parts.append(words["start"].format(start=shown))
    return " ".join([*parts, words["end"]])


# Not nouns and never "Sie"/"Ihr": German continues in lower case after the greeting.
_SMALL = (
    "die der das den dem des ein eine einen einem einer in im ins als mit ich durch für seit zu zum zur bei beim nach mein meine "
    "meinen meinem meiner während neben um aus auf an am über unter bereits zwei rund wenn weil da dass ob wer was wie wo "
    "eigenständig neue praktische komplexe technische"
).split()


def after_greeting(text, language):
    first, _, rest = text.partition(" ")
    if language == "de" and first.lower() in _SMALL:
        return f"{first.lower()} {rest}"
    return text


def letter_parts(vacancy, letter, values, today=None):
    words = _WORDS[letter.language]
    person = contact_person(vacancy.get("description"))
    paragraphs = [p for p in letter.body.split("\n\n") if p.strip()]
    paragraphs[0] = after_greeting(paragraphs[0], letter.language)
    learn = learn_sentence(letter.learn, letter.language)
    if learn:
        paragraphs[-1] = f"{paragraphs[-1]} {learn}"
    return {
        "company": " ".join(vacancy["company"].split()),
        "subject": words["subject"].format(title=clean_title(vacancy["title"])),
        "date_text": (today or date.today()).strftime("%d.%m.%Y"),
        "greeting": words[person[0]].format(name=person[1]) if person else words["greeting"],
        "paragraphs": [*paragraphs, closing_paragraph(vacancy.get("description"), letter.language, values)],
        "closing": words["closing"],
        "language": letter.language,
    }


def save_letter(printer, vacancy, letter, candidate, values, output_dir, signature="", model_name=""):
    """The PDF, or None when the letter must not exist."""
    if letter.problems or not company_is_known(vacancy.get("company")) or not clean_title(vacancy.get("title")) or not vacancy.get("link"):
        return None
    parts = letter_parts(vacancy, letter, values)
    name = f"Anschreiben_{make_safe_filename(parts['company'])[:60]}_{vacancy_file_id(vacancy['link'])}.pdf"
    path = printer.save(letter_html(candidate.person, signature=signature, **parts), Path(output_dir) / name)
    record = {
        "link": vacancy["link"], "company": vacancy["company"], "title": vacancy["title"], "sha256": file_hash(path),
        "language": letter.language, "model": model_name, "attempts": letter.attempts,
        "body": letter.body, "learn": letter.learn, "greeting": parts["greeting"], "closing": parts["paragraphs"][-1],
    }
    target = letter_record_path(path)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, target)
    return str(path)


def _write_record(target, record):
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, target)


def shown_body(record):
    """The letter's middle paragraphs exactly as the PDF shows them (no greeting, no closing)."""
    paragraphs = [p for p in record["body"].split("\n\n") if p.strip()]
    if record.get("edited_by_person") or not paragraphs:
        return "\n\n".join(paragraphs)
    language = record.get("language", "de")
    paragraphs[0] = after_greeting(paragraphs[0], language)
    learn = learn_sentence(record.get("learn") or [], language)
    if learn:
        paragraphs[-1] = f"{paragraphs[-1]} {learn}"
    return "\n\n".join(paragraphs)


MAX_PERSON_BODY = 6000


def rewrite_letter(printer, path, body, person, signature="", today=None):
    """The person's own text replaces the body; the PDF and its record change together.

    Greeting, closing paragraph and the vacancy the letter belongs to stay as they were,
    so the check before an application still recognises the letter as this vacancy's.
    """
    path = Path(path)
    target = letter_record_path(path)
    record = json.loads(target.read_text(encoding="utf-8"))
    text = str(body or "").replace("\r\n", "\n")
    if len(text) > MAX_PERSON_BODY:
        raise ValueError("the letter is too long")
    paragraphs = [" ".join(p.split()) for p in text.split("\n\n") if p.strip()]
    if not paragraphs:
        raise ValueError("the letter is empty")
    language = record.get("language", "de")
    words = _WORDS[language]
    parts = {
        "company": " ".join(record["company"].split()),
        "subject": words["subject"].format(title=clean_title(record["title"])),
        "date_text": (today or date.today()).strftime("%d.%m.%Y"),
        "greeting": record["greeting"],
        "paragraphs": [*paragraphs, record["closing"]],
        "closing": words["closing"],
        "language": language,
    }
    temporary = path.with_name(path.stem + ".new.pdf")
    printer.save(letter_html(person, signature=signature, **parts), temporary)
    os.replace(temporary, path)
    record.update(body="\n\n".join(paragraphs), learn=[], sha256=file_hash(path), edited_by_person=True)
    _write_record(target, record)
    return record
