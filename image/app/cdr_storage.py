"""Storage backends for call detail records.

SQLite is the only backend so far. Another one (e.g. PostgreSQL) is a further
CdrStorage subclass plus one entry in BACKENDS; the recorder and the HTTP
service only use the methods of CdrStorage.
"""

import sqlite3
from abc import ABC, abstractmethod
from contextlib import closing
from pathlib import Path

# A record is a dict with exactly these keys, plus "id" once it is stored.
# Times are Unix timestamps.
FIELDS = (
    "call_id",
    "account",
    "local_number",
    "direction",  # incoming, outgoing
    "number",
    "name",
    "started",
    "answered",  # None if the call was not answered
    "ended",  # None while the call is running
    "result",  # None while running, then missed, answered, outgoing
    "notify",  # None (nothing to send), pending, sent, failed
    "attempts",
    "next_attempt",
)


class CdrStorage(ABC):
    @abstractmethod
    def add(self, record):
        """Store a new record and return its id."""

    @abstractmethod
    def update(self, record_id, **changes):
        """Change single fields of a record."""

    @abstractmethod
    def latest(self, account, call_id):
        """The newest record of this call id, or None."""

    @abstractmethod
    def finished(self, limit):
        """Finished calls, newest first."""

    @abstractmethod
    def due(self, now):
        """Records with a pending notification whose next attempt is due."""

    @abstractmethod
    def purge(self, before):
        """Delete records started before the timestamp and return their number."""


class SqliteStorage(CdrStorage):
    SCHEMA = """
    CREATE TABLE IF NOT EXISTS calls (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        call_id TEXT NOT NULL,
        account TEXT NOT NULL,
        local_number TEXT NOT NULL,
        direction TEXT NOT NULL,
        number TEXT NOT NULL,
        name TEXT NOT NULL,
        started INTEGER NOT NULL,
        answered INTEGER,
        ended INTEGER,
        result TEXT,
        notify TEXT,
        attempts INTEGER NOT NULL,
        next_attempt INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS calls_call_id ON calls (account, call_id);
    CREATE INDEX IF NOT EXISTS calls_started ON calls (started);
    """

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.executescript(self.SCHEMA)
        self.path.chmod(0o600)

    def _connect(self):
        # One connection per operation, so the server threads never share one.
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def _query(self, sql, parameters=()):
        with closing(self._connect()) as db:
            return [dict(row) for row in db.execute(sql, parameters)]

    def _write(self, sql, parameters):
        with closing(self._connect()) as db, db:
            return db.execute(sql, parameters)

    def add(self, record):
        columns = ", ".join(FIELDS)
        marks = ", ".join("?" for _ in FIELDS)
        sql = f"INSERT INTO calls ({columns}) VALUES ({marks})"
        return self._write(sql, [record[field] for field in FIELDS]).lastrowid

    def update(self, record_id, **changes):
        if unknown := set(changes) - set(FIELDS):
            raise ValueError(f"unknown field(s): {', '.join(sorted(unknown))}")
        assignments = ", ".join(f"{field} = ?" for field in changes)
        self._write(f"UPDATE calls SET {assignments} WHERE id = ?", [*changes.values(), record_id])

    def latest(self, account, call_id):
        rows = self._query(
            "SELECT * FROM calls WHERE account = ? AND call_id = ? ORDER BY id DESC LIMIT 1",
            (account, call_id),
        )
        return rows[0] if rows else None

    def finished(self, limit):
        return self._query(
            "SELECT * FROM calls WHERE result IS NOT NULL ORDER BY started DESC, id DESC LIMIT ?",
            (limit,),
        )

    def due(self, now):
        return self._query(
            "SELECT * FROM calls WHERE notify = 'pending' AND next_attempt <= ? ORDER BY id",
            (now,),
        )

    def purge(self, before):
        return self._write("DELETE FROM calls WHERE started < ?", (before,)).rowcount


BACKENDS = {"sqlite": lambda settings: SqliteStorage(settings.get("path", "/cdr/cdr.db"))}


def create_storage(settings):
    """Build the backend from the "cdr.database" section of config.json."""
    kind = settings.get("type", "sqlite")
    if kind not in BACKENDS:
        raise ValueError(f"cdr.database.type: unsupported, allowed: {', '.join(BACKENDS)}")
    return BACKENDS[kind](settings)
