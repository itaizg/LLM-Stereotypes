from __future__ import annotations

import sqlite3
import stat
from pathlib import Path

import pytest

from orchestration.console import store as storage

NOW = "2026-01-01T00:00:00.000Z"
HOSTILE = "x'; DROP TABLE runs;-- <script>alert(1)</script>"


def add(store: storage.Store, request_id: str | None = None) -> int:
    run_id, _ = store.add_run(
        "acquisition",
        ("sat",),
        [("discover", "sat"), ("fetch", "sat")],
        request_id=request_id,
        at=NOW,
    )
    return run_id


def test_a_run_and_its_steps_survive_reopening(home: Path) -> None:
    run_id = add(storage.Store(home))

    run = storage.Store(home).run(run_id)

    assert run is not None
    assert (run.kind, run.exams, run.state) == ("acquisition", ("sat",), "queued")
    steps = storage.Store(home).steps(run_id)
    assert [(s.name, s.exam, s.state) for s in steps] == [
        ("discover", "sat", "waiting"),
        ("fetch", "sat", "waiting"),
    ]


def test_the_folder_is_private(home: Path) -> None:
    storage.Store(home)

    assert stat.S_IMODE(home.stat().st_mode) == 0o700


def test_the_history_folder_can_be_moved_by_setting(tmp_path: Path) -> None:
    assert storage.home_folder({"RUN_CONSOLE_HOME": str(tmp_path)}) == tmp_path
    assert storage.home_folder({}).name == "llm-stereotypes-console"


def test_a_repeated_request_finds_the_first_run(home: Path) -> None:
    store = storage.Store(home)

    assert add(store, "abc") == add(store, "abc")
    assert len(store.queued()) == 1


def test_only_one_of_two_writers_changes_a_state(home: Path) -> None:
    store = storage.Store(home)
    run_id = add(store)

    assert store.set_run_state(run_id, "queued", "cancelled", at=NOW)
    assert not store.set_run_state(run_id, "queued", "running", at=NOW)
    run = store.run(run_id)
    assert run is not None and run.state == "cancelled" and run.ended_at == NOW


def test_hostile_text_is_stored_and_read_back_unchanged(home: Path) -> None:
    store = storage.Store(home)
    run_id = add(store, HOSTILE)
    step = store.steps(run_id)[0]

    store.set_step_state(step.id, "waiting", "failed", summary=HOSTILE)

    assert store.steps(run_id)[0].summary == HOSTILE
    run = store.run(run_id)
    assert run is not None and run.request_id == HOSTILE


def test_attempts_are_numbered_and_finished(home: Path) -> None:
    store = storage.Store(home)
    step = store.steps(add(store))[0]

    first = store.add_attempt(step.id, "logs/1/0-discover-1.log", at=NOW)
    store.finish_attempt(first, "finished", at=NOW, exit_code=1, headline="error: x")
    store.add_attempt(step.id, "logs/1/0-discover-2.log", at=NOW)

    attempts = store.attempts(step.id)
    assert [a.number for a in attempts] == [1, 2]
    assert (attempts[0].exit_code, attempts[0].headline) == (1, "error: x")
    assert attempts[1].ended_at is None


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE runs",
        "DELETE FROM runs",
        "ATTACH DATABASE ':memory:' AS other",
        "PRAGMA journal_mode = DELETE",
    ],
)
def test_a_serving_connection_cannot_destroy_history(home: Path, sql: str) -> None:
    store = storage.Store(home)

    with pytest.raises(sqlite3.DatabaseError), store.session() as session:
        session.execute(sql)
