"""SQLite history of applications and application attempts.

A missing or damaged database stops the run: an empty history would lead to
repeated applications.
"""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
REAL, TEST = "real", "test"
SCOPES = (REAL, TEST)
OPENED, POSSIBLY_SENT, NOT_SENT, SENT = "opened", "possibly_sent", "not_sent", "sent"
BLOCKING = (OPENED, POSSIBLY_SENT, SENT)

_SCHEMA = f"""
CREATE TABLE applications (
    id INTEGER PRIMARY KEY,
    scope TEXT NOT NULL CHECK (scope IN ('real', 'test')),
    link TEXT NOT NULL,
    data TEXT NOT NULL CHECK (json_valid(data))
);
CREATE UNIQUE INDEX one_row_per_link ON applications (scope, link) WHERE link <> '';
CREATE TABLE attempts (
    id INTEGER PRIMARY KEY,
    link TEXT NOT NULL CHECK (link <> ''),
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('opened', 'possibly_sent', 'not_sent', 'sent')),
    reason TEXT NOT NULL DEFAULT '',
    opened_at TEXT NOT NULL,
    settled_at TEXT
);
CREATE UNIQUE INDEX one_blocking_attempt ON attempts (link)
    WHERE state IN ('opened', 'possibly_sent', 'sent');
CREATE TABLE versions (scope TEXT PRIMARY KEY, version INTEGER NOT NULL);
INSERT INTO versions VALUES ('real', 0), ('test', 0);
PRAGMA user_version = {SCHEMA_VERSION};
"""


class StoreError(Exception):
    pass


def default_path():
    configured = os.environ.get("JOB_AGENT_DB")
    if configured:
        return Path(configured).expanduser()
    # Outside Documents on purpose: cloud sync can duplicate or corrupt a database.
    return Path.home() / ".local" / "share" / "job-agent" / "job_agent.sqlite3"


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path=None, create=False):
        self.path = Path(path) if path else default_path()
        exists = self.path.exists()
        if create and exists:
            raise StoreError(f"the history database already exists: {self.path}")
        if not create and not exists:
            raise StoreError(
                f"the history database is missing: {self.path}. "
                "Restore it with: python scripts/history.py restore data/history_backup.json"
            )
        if create:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
        self._db = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        self._versions = {}
        try:
            self._db.execute("PRAGMA synchronous = FULL")
            if create:
                self._db.executescript(f"BEGIN IMMEDIATE; {_SCHEMA} COMMIT;")
            self._check()
        except (sqlite3.Error, StoreError) as exc:
            self._db.close()
            if create:
                self.path.unlink()
            raise StoreError(f"the history database cannot be used: {self.path}: {exc}") from exc

    def _check(self):
        if self._db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise StoreError("integrity check failed")
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION:
            raise StoreError(f"unexpected schema version {version}")

    def close(self):
        self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    @contextmanager
    def _transaction(self):
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield self._db
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    # applications -----------------------------------------------------------
    def _version(self, scope):
        if scope not in SCOPES:
            raise StoreError(f"unknown scope: {scope}")
        return self._db.execute("SELECT version FROM versions WHERE scope = ?", (scope,)).fetchone()[0]

    def load(self, scope):
        version = self._version(scope)
        rows = self._db.execute(
            "SELECT data FROM applications WHERE scope = ? ORDER BY id", (scope,)
        ).fetchall()
        if version != self._version(scope):
            raise StoreError("the history changed while it was being read")
        self._versions[scope] = version
        return [json.loads(row[0]) for row in rows]

    def save(self, scope, applications):
        """Replace a scope that was loaded by this object and not changed since."""
        if scope not in self._versions:
            raise StoreError("load the history before saving it")
        rows = [(scope, a.get("link") or "", json.dumps(a, ensure_ascii=False)) for a in applications]
        with self._transaction() as db:
            if self._version(scope) != self._versions[scope]:
                raise StoreError("the history was changed by another run")
            count = db.execute("SELECT COUNT(*) FROM applications WHERE scope = ?", (scope,)).fetchone()[0]
            if scope == REAL and len(rows) < count:
                raise StoreError("refusing to remove entries from the real history")
            db.execute("DELETE FROM applications WHERE scope = ?", (scope,))
            db.executemany("INSERT INTO applications (scope, link, data) VALUES (?, ?, ?)", rows)
            db.execute("UPDATE versions SET version = version + 1 WHERE scope = ?", (scope,))
        self._versions[scope] += 1

    # attempts ---------------------------------------------------------------
    def blocked_links(self):
        marks = ",".join("?" * len(BLOCKING))
        return {
            row[0]
            for row in self._db.execute(f"SELECT link FROM attempts WHERE state IN ({marks})", BLOCKING)
        }

    def open_attempt(self, vacancy):
        try:
            with self._transaction() as db:
                db.execute(
                    "INSERT INTO attempts (link, company, title, state, opened_at) VALUES (?, ?, ?, ?, ?)",
                    (
                        vacancy.get("link") or "",
                        vacancy.get("company") or "",
                        vacancy.get("title") or "",
                        OPENED,
                        _now(),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise StoreError("this vacancy has no link or an unresolved earlier attempt") from exc

    def settle(self, link, possibly_sent, reason):
        with self._transaction() as db:
            changed = db.execute(
                "UPDATE attempts SET state = ?, reason = ?, settled_at = ? WHERE link = ? AND state = ?",
                (POSSIBLY_SENT if possibly_sent else NOT_SENT, reason or "", _now(), link, OPENED),
            ).rowcount
        return changed == 1

    def attempts(self):
        names = ("id", "link", "company", "title", "state", "reason", "opened_at", "settled_at")
        rows = self._db.execute(f"SELECT {', '.join(names)} FROM attempts ORDER BY id")
        return [dict(zip(names, row)) for row in rows]

    def resolve(self, attempt_id, sent):
        """A person's answer for an attempt whose outcome is unclear."""
        with self._transaction() as db:
            row = db.execute(
                "SELECT link, company, title FROM attempts WHERE id = ? AND state IN (?, ?)",
                (attempt_id, OPENED, POSSIBLY_SENT),
            ).fetchone()
            if row is None:
                raise StoreError("there is no unresolved attempt with this number")
            db.execute(
                "UPDATE attempts SET state = ?, reason = 'resolved_by_person', settled_at = ? WHERE id = ?",
                (SENT if sent else NOT_SENT, _now(), attempt_id),
            )
            if sent:
                found = db.execute(
                    "SELECT id, data FROM applications WHERE scope = ? AND link = ?", (REAL, row[0])
                ).fetchone()
                data = json.loads(found[1]) if found else dict(zip(("link", "company", "title"), row))
                data.update(status="applied", date_applied=_now()[:10])
                if found:
                    db.execute("UPDATE applications SET data = ? WHERE id = ?", (json.dumps(data, ensure_ascii=False), found[0]))
                else:
                    db.execute(
                        "INSERT INTO applications (scope, link, data) VALUES (?, ?, ?)",
                        (REAL, row[0], json.dumps(data, ensure_ascii=False)),
                    )
                db.execute("UPDATE versions SET version = version + 1 WHERE scope = ?", (REAL,))

    # backup -----------------------------------------------------------------
    def snapshot(self):
        self._db.execute("BEGIN")
        try:
            return {
                "schema": SCHEMA_VERSION,
                "applications": {
                    scope: [
                        json.loads(row[0])
                        for row in self._db.execute(
                            "SELECT data FROM applications WHERE scope = ? ORDER BY id", (scope,)
                        )
                    ]
                    for scope in SCOPES
                },
                "attempts": self.attempts(),
            }
        finally:
            self._db.execute("COMMIT")

    def export(self, path):
        path = Path(path)
        temporary = path.with_name(path.name + ".tmp")
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(self.snapshot(), handle, ensure_ascii=False, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            os.replace(path, path.with_name(path.name + ".previous"))
        os.replace(temporary, path)


def build_from_snapshot(snapshot, path):
    """Create a new database from a backup. Nothing is left behind on failure."""
    problems = not isinstance(snapshot, dict) or snapshot.get("schema") != SCHEMA_VERSION
    if problems or set(snapshot.get("applications", {})) != set(SCOPES):
        raise StoreError("the backup has an unexpected format")
    store = Store(path, create=True)
    try:
        for scope in SCOPES:
            store.load(scope)
            store.save(scope, snapshot["applications"][scope])
        with store._transaction() as db:
            db.executemany(
                "INSERT INTO attempts VALUES (:id, :link, :company, :title, :state, :reason, :opened_at, :settled_at)",
                snapshot["attempts"],
            )
        if store.snapshot() != snapshot:
            raise StoreError("the restored history differs from the backup")
    except Exception as exc:
        store.close()
        Path(path).unlink()
        raise StoreError(f"the history could not be restored: {exc}") from exc
    return store
