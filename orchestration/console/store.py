"""The console's history, in its own SQLite file (research R3).

The only module that uses ``sqlite3`` (constitution V). Two controls guard it: values
travel apart from the SQL, and the connections that serve requests may only select,
insert and update.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, exams TEXT NOT NULL,
    options TEXT NOT NULL DEFAULT '{}', external_id TEXT, state TEXT NOT NULL,
    request_id TEXT UNIQUE, repeats_run_id INTEGER, reason TEXT,
    created_at TEXT NOT NULL, started_at TEXT, ended_at TEXT
);
CREATE TABLE IF NOT EXISTS steps (
    id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, position INTEGER NOT NULL,
    name TEXT NOT NULL, exam TEXT, state TEXT NOT NULL, retry_at TEXT,
    summary TEXT, facts TEXT NOT NULL DEFAULT '{}', UNIQUE (run_id, position)
);
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY, step_id INTEGER NOT NULL, number INTEGER NOT NULL,
    counts_for_retry INTEGER NOT NULL DEFAULT 1, pid INTEGER,
    started_at TEXT NOT NULL, ended_at TEXT, exit_code INTEGER, ended_by TEXT,
    headline TEXT, progress_done INTEGER, progress_total INTEGER,
    log_file TEXT NOT NULL, UNIQUE (step_id, number)
);
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, allowance INTEGER NOT NULL,
    expected INTEGER NOT NULL, approved INTEGER NOT NULL, method TEXT NOT NULL,
    fingerprint TEXT NOT NULL, plan TEXT NOT NULL, approved_at TEXT NOT NULL,
    actual INTEGER, actual_is_upper_bound INTEGER NOT NULL DEFAULT 0
);
"""
_ALLOWED = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_INSERT,
    sqlite3.SQLITE_UPDATE,
    sqlite3.SQLITE_TRANSACTION,
    sqlite3.SQLITE_FUNCTION,
}
# What callers catch when history cannot be written; the driver stays in here.
StoreError = sqlite3.Error
ENDED = ("succeeded", "succeeded_with_errors", "failed", "cancelled", "interrupted")


@dataclass(frozen=True)
class Run:
    id: int
    kind: str
    exams: tuple[str, ...]
    state: str
    request_id: str | None
    reason: str | None
    created_at: str
    started_at: str | None
    ended_at: str | None


@dataclass(frozen=True)
class Step:
    id: int
    run_id: int
    position: int
    name: str
    exam: str | None
    state: str
    summary: str | None
    facts: Mapping[str, object]


@dataclass(frozen=True)
class Attempt:
    id: int
    step_id: int
    number: int
    started_at: str
    ended_at: str | None
    exit_code: int | None
    ended_by: str | None
    headline: str | None
    progress_done: int | None
    progress_total: int | None
    log_file: str


def home_folder(env: Mapping[str, str]) -> Path:
    """Outside the repository and iCloud Drive; ``RUN_CONSOLE_HOME`` moves it."""
    if moved := env.get("RUN_CONSOLE_HOME"):
        return Path(moved)
    return Path.home() / "Library/Application Support/llm-stereotypes-console"


def _authorize(action: int, *_: object) -> int:
    return sqlite3.SQLITE_OK if action in _ALLOWED else sqlite3.SQLITE_DENY


def _run(row: sqlite3.Row) -> Run:
    return Run(
        id=row["id"],
        kind=row["kind"],
        exams=tuple(json.loads(row["exams"])),
        state=row["state"],
        request_id=row["request_id"],
        reason=row["reason"],
        created_at=row["created_at"],
        started_at=row["started_at"],
        ended_at=row["ended_at"],
    )


def _step(row: sqlite3.Row) -> Step:
    return Step(
        id=row["id"],
        run_id=row["run_id"],
        position=row["position"],
        name=row["name"],
        exam=row["exam"],
        state=row["state"],
        summary=row["summary"],
        facts=json.loads(row["facts"]),
    )


def _attempt(row: sqlite3.Row) -> Attempt:
    return Attempt(
        id=row["id"],
        step_id=row["step_id"],
        number=row["number"],
        started_at=row["started_at"],
        ended_at=row["ended_at"],
        exit_code=row["exit_code"],
        ended_by=row["ended_by"],
        headline=row["headline"],
        progress_done=row["progress_done"],
        progress_total=row["progress_total"],
        log_file=row["log_file"],
    )


class Store:
    def __init__(self, home: Path) -> None:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        home.chmod(0o700)
        self._path = home / "history.db"
        setup = sqlite3.connect(self._path)
        try:
            setup.execute("PRAGMA journal_mode=WAL")
            setup.executescript(_SCHEMA)
        finally:
            setup.close()

    @contextmanager
    def session(self) -> Generator[sqlite3.Connection]:
        """One transaction on a connection that cannot delete or change the schema."""
        connection = sqlite3.connect(self._path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.set_authorizer(_authorize)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def add_run(
        self,
        kind: str,
        exams: Sequence[str],
        steps: Sequence[tuple[str, str | None]],
        *,
        request_id: str | None,
        at: str,
    ) -> tuple[int, bool]:
        """Save a queued run with its steps; ``(id, False)`` for a repeated request."""
        with self.session() as db:
            db.execute("BEGIN IMMEDIATE")
            if request_id is not None:
                found = db.execute(
                    "SELECT id FROM runs WHERE request_id = ?", (request_id,)
                ).fetchone()
                if found:
                    return found["id"], False
            cursor = db.execute(
                "INSERT INTO runs (kind, exams, state, request_id, created_at)"
                " VALUES (?, ?, 'queued', ?, ?)",
                (kind, json.dumps(list(exams)), request_id, at),
            )
            run_id = cursor.lastrowid
            assert run_id is not None
            db.executemany(
                "INSERT INTO steps (run_id, position, name, exam, state)"
                " VALUES (?, ?, ?, ?, 'waiting')",
                [(run_id, at_, name, exam) for at_, (name, exam) in enumerate(steps)],
            )
        return run_id, True

    def run(self, run_id: int) -> Run | None:
        with self.session() as db:
            row = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return _run(row) if row else None

    def _runs(self, state: str) -> list[Run]:
        with self.session() as db:
            rows = db.execute(
                "SELECT * FROM runs WHERE state = ? ORDER BY id", (state,)
            ).fetchall()
        return [_run(row) for row in rows]

    def find_request(self, request_id: str) -> int | None:
        with self.session() as db:
            row = db.execute(
                "SELECT id FROM runs WHERE request_id = ?", (request_id,)
            ).fetchone()
        return row["id"] if row else None

    def queued(self) -> list[Run]:
        return self._runs("queued")

    def running(self) -> list[Run]:
        return self._runs("running")

    def latest_run_id(self) -> int | None:
        """The run that started or ended last, for the page to show afterwards.

        A run removed or refused before it started has an end and no start.
        """
        with self.session() as db:
            row = db.execute(
                "SELECT id FROM runs WHERE COALESCE(ended_at, started_at) IS NOT NULL"
                " ORDER BY COALESCE(ended_at, started_at) DESC, id DESC LIMIT 1"
            ).fetchone()
        return row["id"] if row else None

    def set_run_state(
        self, run_id: int, expected: str, state: str, *, at: str, reason: str = ""
    ) -> bool:
        """Change the state only if it is still ``expected``; say whether it did."""
        with self.session() as db:
            cursor = db.execute(
                "UPDATE runs SET state = ?, reason = COALESCE(NULLIF(?, ''), reason),"
                " started_at = COALESCE(?, started_at), ended_at = ?"
                " WHERE id = ? AND state = ?",
                (
                    state,
                    reason,
                    at if state == "running" else None,
                    at if state in ENDED else None,
                    run_id,
                    expected,
                ),
            )
        return cursor.rowcount == 1

    def steps(self, run_id: int) -> list[Step]:
        with self.session() as db:
            rows = db.execute(
                "SELECT * FROM steps WHERE run_id = ? ORDER BY position", (run_id,)
            ).fetchall()
        return [_step(row) for row in rows]

    def set_step_state(
        self,
        step_id: int,
        expected: str,
        state: str,
        *,
        summary: str | None = None,
        facts: Mapping[str, object] | None = None,
    ) -> bool:
        with self.session() as db:
            cursor = db.execute(
                "UPDATE steps SET state = ?, summary = COALESCE(?, summary),"
                " facts = COALESCE(?, facts) WHERE id = ? AND state = ?",
                (
                    state,
                    summary,
                    None if facts is None else json.dumps(dict(facts)),
                    step_id,
                    expected,
                ),
            )
        return cursor.rowcount == 1

    def add_attempt(self, step_id: int, log_file: str, *, at: str) -> int:
        with self.session() as db:
            cursor = db.execute(
                "INSERT INTO attempts (step_id, number, started_at, log_file)"
                " SELECT ?, COALESCE(MAX(number), 0) + 1, ?, ?"
                " FROM attempts WHERE step_id = ?",
                (step_id, at, log_file, step_id),
            )
        assert cursor.lastrowid is not None
        return cursor.lastrowid

    def set_attempt_pid(self, attempt_id: int, pid: int) -> None:
        with self.session() as db:
            db.execute("UPDATE attempts SET pid = ? WHERE id = ?", (pid, attempt_id))

    def set_progress(self, attempt_id: int, done: int, total: int | None) -> None:
        with self.session() as db:
            db.execute(
                "UPDATE attempts SET progress_done = ?, progress_total = ?"
                " WHERE id = ?",
                (done, total, attempt_id),
            )

    def finish_attempt(
        self,
        attempt_id: int,
        ended_by: str,
        *,
        at: str,
        exit_code: int | None = None,
        headline: str = "",
    ) -> None:
        with self.session() as db:
            db.execute(
                "UPDATE attempts SET ended_by = ?, ended_at = ?, exit_code = ?,"
                " headline = ?, counts_for_retry = ? WHERE id = ?",
                (
                    ended_by,
                    at,
                    exit_code,
                    headline or None,
                    ended_by not in ("interrupted", "console_lost"),
                    attempt_id,
                ),
            )

    def attempts(self, step_id: int) -> list[Attempt]:
        with self.session() as db:
            rows = db.execute(
                "SELECT * FROM attempts WHERE step_id = ? ORDER BY number", (step_id,)
            ).fetchall()
        return [_attempt(row) for row in rows]

    def attempt(self, attempt_id: int) -> Attempt | None:
        with self.session() as db:
            row = db.execute(
                "SELECT * FROM attempts WHERE id = ?", (attempt_id,)
            ).fetchone()
        return _attempt(row) if row else None
