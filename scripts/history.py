"""History maintenance.

  python scripts/history.py status
  python scripts/history.py import-json          one-time import of the old JSON files
  python scripts/history.py backup
  python scripts/history.py restore <backup.json>
  python scripts/history.py resolve <number> sent|not-sent
"""
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.store import REAL, SCHEMA_VERSION, SCOPES, TEST, Store, StoreError, build_from_snapshot, default_path  # noqa: E402

BACKUP_FILE = ROOT / "data" / "history_backup.json"
OLD_FILES = {REAL: ROOT / "data" / "applications.json", TEST: ROOT / "data" / "applications_test.json"}


def read_old(path):
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise StoreError(f"unexpected content: {path}")
    return data


def import_json(old_files, database, backup):
    if not old_files[REAL].exists():
        raise StoreError(f"the old history is missing: {old_files[REAL]}")
    snapshot = {
        "schema": SCHEMA_VERSION,
        "applications": {scope: read_old(old_files[scope]) for scope in SCOPES},
        "attempts": [],
    }
    with build_from_snapshot(snapshot, database) as store:
        store.export(backup)
    return {scope: len(snapshot["applications"][scope]) for scope in SCOPES}


def show(store):
    for scope in SCOPES:
        rows = store.load(scope)
        print(f"{scope}: {len(rows)} {dict(Counter(row.get('status') for row in rows))}")
    unresolved = [a for a in store.attempts() if a["state"] in {"opened", "possibly_sent"}]
    print(f"attempts to check by hand: {len(unresolved)}")
    for attempt in unresolved:
        print(f"  {attempt['id']}: {attempt['state']}: {attempt['company']}: {attempt['title']}: {attempt['link']}")


def main(arguments):
    command, rest = (arguments[0], arguments[1:]) if arguments else ("", [])
    if command == "import-json" and not rest:
        print("imported:", import_json(OLD_FILES, default_path(), BACKUP_FILE))
    elif command == "restore" and len(rest) == 1:
        snapshot = json.loads(Path(rest[0]).read_text(encoding="utf-8"))
        with build_from_snapshot(snapshot, default_path()) as store:
            show(store)
    elif command == "resolve" and len(rest) == 2 and rest[1] in {"sent", "not-sent"}:
        with Store() as store:
            store.resolve(int(rest[0]), rest[1] == "sent")
            store.export(BACKUP_FILE)
            show(store)
    elif command == "backup" and not rest:
        with Store() as store:
            store.export(BACKUP_FILE)
            print(f"written: {BACKUP_FILE}")
    elif command == "status" and not rest:
        with Store() as store:
            show(store)
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (StoreError, OSError, ValueError) as exc:
        sys.exit(f"Error: {exc}")
