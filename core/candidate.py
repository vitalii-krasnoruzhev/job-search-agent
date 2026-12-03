"""What may be said about the candidate: the CV and the facts letters are built from."""
import json
import re
from dataclasses import dataclass


class CandidateError(Exception):
    pass


@dataclass(frozen=True)
class Fact:
    id: str
    de: str
    en: str = ""
    anchor: str = ""  # words that tie a sentence to this fact: it may then name nothing from other facts
    not_with: str = ""  # and none of these words


@dataclass(frozen=True)
class Candidate:
    person: dict
    tracks: dict  # track id -> {"facts": [...], "headline": ..., "cv": ...}
    facts: dict
    never: tuple  # patterns that must not appear in a letter
    data: dict

    def facts_for(self, track):
        return [self.facts[i] for i in self.tracks.get(track, {}).get("facts", [])]


def parse_candidate(data):
    try:
        facts = {}
        for item in data["facts"]:
            fact = Fact(**item)
            if not fact.id or not fact.de or fact.id in facts:
                raise CandidateError(f"fact {fact.id!r}: empty or repeated")
            re.compile(fact.anchor)
            re.compile(fact.not_with)
            facts[fact.id] = fact
        for name, track in data["tracks"].items():
            if set(track["facts"]) - set(facts) or not track["facts"]:
                raise CandidateError(f"track {name}: unknown or missing facts")
        for pattern in data.get("never", []):
            re.compile(pattern)
        for key in ("name", "street", "city", "phone", "email"):
            if not str(data["person"][key]).strip():
                raise CandidateError(f"person.{key} is empty")
        return Candidate(data["person"], data["tracks"], facts, tuple(data.get("never", [])), data)
    except (KeyError, TypeError, AttributeError, re.error) as exc:
        raise CandidateError(f"candidate file is incomplete: {exc!r}") from exc


def load_candidate(path):
    try:
        return parse_candidate(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError as exc:
        raise CandidateError(f"copy {path.stem}.example.json to {path.name} and edit it") from exc
    except ValueError as exc:
        raise CandidateError(f"{path.name} is not valid JSON: {exc}") from exc
