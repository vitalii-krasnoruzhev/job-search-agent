import json
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_DIRS = {"browser_profiles", "generated_letters", "output", "__pycache__", ".tmp.driveupload"}
FORBIDDEN_NAMES = {
    "candidate_profile.json",
    "applications.json",
    "applications_test.json",
    "run_results.json",
    "apply_diagnostics.json",
    "apply_ledger.json",
    "history_backup.json",
    "candidate_facts.json",
    "candidate_cv.json",
    "search_profiles.json",
    "vacancy_sample.json",
    "vacancy_labels.json",
    "NEXT_STEPS.md",
    "SESSION_LOG.md",
    "PROMPT_RULES.md",
    "PROJECT_CONTEXT.md",
    "Cookies",
    "Login Data",
}
FORBIDDEN_SUFFIXES = {".docx", ".pdf", ".jpeg", ".jpg", ".png", ".pyc", ".db", ".sqlite", ".sqlite3"}


def is_private(path_text):
    path = Path(path_text)
    return bool(
        FORBIDDEN_DIRS.intersection(path.parts)
        or path.name in FORBIDDEN_NAMES
        or path.suffix.lower() in FORBIDDEN_SUFFIXES
        or "storage_state" in path.name
        and path.suffix == ".json"
    )


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


class TestPrivateFilesNotTracked(unittest.TestCase):
    def test_no_private_file_is_tracked(self):
        result = git("ls-files", "-z")
        self.assertEqual(result.returncode, 0, result.stderr)
        tracked = [name for name in result.stdout.split("\0") if name]
        self.assertTrue(tracked)
        self.assertEqual([name for name in tracked if is_private(name)], [])

    def test_no_personal_value_in_tracked_text(self):
        profile_path = ROOT / "data" / "candidate_profile.json"
        if not profile_path.exists():
            self.skipTest("no local profile to compare with")
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
        values = {}
        for key in ("first_name", "last_name", "email", "address", "postal_code"):
            value = str(profile.get(key) or "").strip().lower()
            if len(value) >= 4:
                values[key] = value
        cv_path = ROOT / "data" / "candidate_cv.json"
        if cv_path.exists():
            person = json.loads(cv_path.read_text(encoding="utf-8"))["person"]
            for key in ("email", "street", "city"):
                values[f"cv.{key}"] = person[key].strip().lower()
        self.assertFalse([k for k, v in values.items() if k.endswith("email") and v.endswith("@example.com")])
        phone = re.sub(r"\D", "", str(profile.get("phone") or ""))[-8:]
        leaks = []
        for name in filter(None, git("ls-files", "-z").stdout.split("\0")):
            path = ROOT / name
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
            leaks += [(name, key) for key, value in values.items() if value in text]
            if len(phone) == 8 and phone in re.sub(r"\D", "", text):
                leaks.append((name, "phone"))
        self.assertEqual(leaks, [])

    def test_commits_use_noreply_addresses(self):
        emails = set(git("log", "--format=%ae%n%ce").stdout.split())
        self.assertTrue(emails)
        self.assertEqual(sum(not e.endswith("noreply.github.com") for e in emails), 0)

    def test_private_files_are_ignored(self):
        for name in (
            "data/candidate_profile.json",
            "data/stepstone_storage_state.json",
            "data/applications.json",
            "data/candidate_facts.json",
            "data/search_profiles.json",
            "data/vacancy_labels.json",
            "data/vacancy_sample.json",
            "data/history_backup.json.previous",
            "templates/anschreiben_template.docx",
            "templates/photo.jpeg",
            "templates/signature.png",
            "data/candidate_cv.json",
            "data/candidate_cv.json.tmp",
            "output/cv/cv.pdf",
            "output/generated_letters/letter.json",
            "templates/lebenslauf.pdf",
            "browser_profiles/any/Default/Login Data",
            "output/generated_letters/letter.docx",
        ):
            with self.subTest(name=name):
                self.assertEqual(git("check-ignore", "--no-index", "-q", name).returncode, 0)

    def test_example_profile_is_not_ignored_and_has_no_session(self):
        name = "data/candidate_profile.example.json"
        self.assertEqual(git("check-ignore", "--no-index", "-q", name).returncode, 1)
        profile = json.loads((ROOT / name).read_text(encoding="utf-8"))
        self.assertTrue(profile["email"].endswith("@example.com"))
        self.assertTrue(profile["test_mode"])
        self.assertFalse(profile["apply_discovery_in_test"])
        self.assertFalse(profile["apply_use_authenticated_session"])


if __name__ == "__main__":
    unittest.main()
