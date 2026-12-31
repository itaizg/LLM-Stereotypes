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
    created_at TEXT NOT NULL, started_at TEXT, ended_at TEXT,
    queue_position INTEGER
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
    options: Mapping[str, object]
    external_id: str | None


@dataclass(frozen=True)
class Approval:
    """What a person agreed a paid run may spend, in micro-dollars."""

    allowance: int
    expected: int
    approved: int
    method: str
    fingerprint: str
    plan: Mapping[str, object]
    approved_at: str
    actual: int | None = None
    actual_is_upper_bound: bool = False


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
        options=json.loads(row["options"]),
        external_id=row["external_id"],
    )


def _approve(db: sqlite3.Connection, run_id: int, approval: Approval) -> None:
    db.execute(
        "INSERT INTO approvals (run_id, allowance, expected, approved, method,"
        " fingerprint, plan, approved_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            run_id,
            approval.allowance,
            approval.expected,
            approval.approved,
            approval.method,
            approval.fingerprint,
            json.dumps(dict(approval.plan)),
            approval.approved_at,
        ),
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
            columns = [row[1] for row in setup.execute("PRAGMA table_info(runs)")]
            if "queue_position" not in columns:
                setup.execute("ALTER TABLE runs ADD COLUMN queue_position INTEGER")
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
        options: Mapping[str, object] | None = None,
        approval: Approval | None = None,
    ) -> tuple[int, bool]:
        """Save a queued run with its steps; ``(id, False)`` for a repeated request.

        A paid run's approval is saved with it, so neither exists without the other.
        """
        with self.session() as db:
            db.execute("BEGIN IMMEDIATE")
            if request_id is not None:
                found = db.execute(
                    "SELECT id FROM runs WHERE request_id = ?", (request_id,)
                ).fetchone()
                if found:
                    return found["id"], False
            cursor = db.execute(
                "INSERT INTO runs (kind, exams, options, state, request_id,"
                " created_at, queue_position)"
                " VALUES (?, ?, ?, 'queued', ?, ?,"
                " (SELECT COALESCE(MAX(COALESCE(queue_position, id)), 0) + 1"
                " FROM runs))",
                (
                    kind,
                    json.dumps(list(exams)),
                    json.dumps(dict(options or {})),
                    request_id,
                    at,
                ),
            )
            run_id = cursor.lastrowid
            assert run_id is not None
            db.executemany(
                "INSERT INTO steps (run_id, position, name, exam, state)"
                " VALUES (?, ?, ?, ?, 'waiting')",
                [(run_id, at_, name, exam) for at_, (name, exam) in enumerate(steps)],
            )
            if approval is not None:
                _approve(db, run_id, approval)
        return run_id, True

    def requeue(
        self,
        run_id: int,
        ended: str,
        steps: Sequence[str],
        approval: Approval | None,
    ) -> bool:
        """Put an ended run back in the queue, last, with ``steps`` to do again."""
        with self.session() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "UPDATE runs SET state = 'queued', reason = NULL, started_at = NULL,"
                " ended_at = NULL, queue_position ="
                " (SELECT COALESCE(MAX(COALESCE(queue_position, id)), 0) + 1"
                " FROM runs)"
                " WHERE id = ? AND state = ?",
                (run_id, ended),
            )
            if cursor.rowcount != 1:
                return False
            db.executemany(
                "UPDATE steps SET state = 'waiting', summary = NULL, facts = '{}'"
                " WHERE run_id = ? AND name = ?",
                [(run_id, name) for name in steps],
            )
            if approval is not None:
                _approve(db, run_id, approval)
        return True

    def approval(self, run_id: int) -> Approval | None:
        """The one that counts: the latest, since every resume asks again."""
        with self.session() as db:
            row = db.execute(
                "SELECT * FROM approvals WHERE run_id = ? ORDER BY id DESC LIMIT 1",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        return Approval(
            allowance=row["allowance"],
            expected=row["expected"],
            approved=row["approved"],
            method=row["method"],
            fingerprint=row["fingerprint"],
            plan=json.loads(row["plan"]),
            approved_at=row["approved_at"],
            actual=row["actual"],
            actual_is_upper_bound=bool(row["actual_is_upper_bound"]),
        )

    def spent_before(self, run_id: int) -> int:
        """The most all approvals before the latest one can have cost, together."""
        with self.session() as db:
            row = db.execute(
                "SELECT COALESCE(SUM(actual), 0) AS total FROM approvals"
                " WHERE run_id = ? AND id <"
                " (SELECT MAX(id) FROM approvals WHERE run_id = ?)",
                (run_id, run_id),
            ).fetchone()
        return row["total"]

    def set_actual(self, run_id: int, spent: int, reserved: int) -> None:
        """What the latest approval has cost: at most this while some is reserved."""
        with self.session() as db:
            db.execute(
                "UPDATE approvals SET actual = ?, actual_is_upper_bound = ? WHERE id ="
                " (SELECT MAX(id) FROM approvals WHERE run_id = ?)",
                (spent + reserved, reserved > 0, run_id),
            )

    def set_external_id(self, run_id: int, external_id: str) -> None:
        with self.session() as db:
            db.execute(
                "UPDATE runs SET external_id = ? WHERE id = ?", (external_id, run_id)
            )

    def last_options(self, kind: str) -> Mapping[str, object]:
        with self.session() as db:
            row = db.execute(
                "SELECT options FROM runs WHERE kind = ? ORDER BY id DESC LIMIT 1",
                (kind,),
            ).fetchone()
        return json.loads(row["options"]) if row else {}

    def run(self, run_id: int) -> Run | None:
        with self.session() as db:
            row = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return _run(row) if row else None

    def _runs(self, state: str) -> list[Run]:
        with self.session() as db:
            rows = db.execute(
                "SELECT * FROM runs WHERE state = ?"
                # A history from before this column has no positions.
                " ORDER BY COALESCE(queue_position, id)",
                (state,),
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

    def end_queued(self, run_id: int, state: str, *, at: str, reason: str) -> bool:
        """End a waiting run and its steps in one go, so no resume comes in between."""
        with self.session() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "UPDATE runs SET state = ?, reason = NULLIF(?, ''), ended_at = ?"
                " WHERE id = ? AND state = 'queued'",
                (state, reason, at, run_id),
            )
            if cursor.rowcount == 1:
                db.execute(
                    "UPDATE steps SET state = 'not_run'"
                    " WHERE run_id = ? AND state = 'waiting'",
                    (run_id,),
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

    def set_facts(self, step_id: int, facts: Mapping[str, object]) -> None:
        """What a step has already said about itself while it still runs."""
        with self.session() as db:
            db.execute(
                "UPDATE steps SET facts = ? WHERE id = ?",
                (json.dumps(dict(facts)), step_id),
            )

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
