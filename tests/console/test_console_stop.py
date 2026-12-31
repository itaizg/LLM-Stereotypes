"""Stopping a run, time limits and the queue order (FR-016, FR-017, FR-018)."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from console_fakes import FakeClock, FakeLauncher, FakeProcess, Script

from orchestration.console import kinds
from orchestration.console.engine import Engine
from orchestration.console.judge_runs import JudgeRuns
from orchestration.console.store import Store

NOW = "2026-01-01T00:00:00.000Z"
HANGING = Script(hang=True)


@pytest.fixture
def engine(
    home: Path, launcher: FakeLauncher, clock: FakeClock, judges: JudgeRuns
) -> Engine:
    return Engine(
        Store(home),
        launcher,
        clock,
        home,
        lambda: ("enem", "sat"),
        {JudgeRuns.kind: judges},
    )


def when_waiting(monkeypatch: pytest.MonkeyPatch, act: Callable[[], object]) -> None:
    """Run ``act`` whenever the engine looks whether the command has ended."""
    look = FakeProcess.wait

    def wait(self: FakeProcess, timeout_s: float) -> int | None:
        if timeout_s and not self.stopped:
            act()
        return look(self, timeout_s)

    monkeypatch.setattr(FakeProcess, "wait", wait)


def test_stopping_the_active_run_ends_its_command_and_starts_nothing_more(
    engine: Engine,
    launcher: FakeLauncher,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launcher.scripts[tuple(kinds.command("discover", "enem"))] = HANGING
    run_id, _ = engine.start_run("acquisition", ["enem", "sat"], "a")
    after, _ = engine.start_run("catalog", [], "b")
    when_waiting(monkeypatch, lambda: engine.cancel(run_id))

    assert engine.run_next()

    store = Store(home)
    run, steps = store.run(run_id), store.steps(run_id)
    assert run is not None and run.state == "cancelled"
    assert [step.state for step in steps] == ["cancelled"] + ["not_run"] * 5
    assert store.attempts(steps[0].id)[0].ended_by == "cancelled"
    assert launcher.processes[0].stopped and len(launcher.commands) == 1
    assert engine.run_next()  # the next run is not held up, and not stopped too
    following = store.run(after)
    assert following is not None and following.state == "succeeded"


def test_a_run_that_has_ended_cannot_be_stopped(engine: Engine, home: Path) -> None:
    run_id, _ = engine.start_run("catalog", [], "a")
    engine.run_next()

    assert not engine.cancel(run_id)
    assert not engine.cancel(999)
    run = Store(home).run(run_id)
    assert run is not None and run.state == "succeeded"


def test_a_step_is_stopped_at_its_time_limit_and_the_next_exam_goes_on(
    engine: Engine,
    launcher: FakeLauncher,
    clock: FakeClock,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launcher.scripts[tuple(kinds.command("fetch", "enem"))] = HANGING
    run_id, _ = engine.start_run("fetch", ["enem", "sat"], "a")
    when_waiting(monkeypatch, lambda: clock.advance(3600))

    engine.run_next()

    store = Store(home)
    first, second = store.steps(run_id)
    [attempt] = store.attempts(first.id)
    assert (first.state, second.state) == ("failed", "succeeded")
    assert attempt.ended_by == "timed_out"
    assert attempt.headline == "stopped after 360 minutes"
    # Six looks an hour apart, and no more: it ended at the limit, not later.
    assert clock.seconds <= 8 * 3600


def test_the_time_limits_are_the_agreed_ones() -> None:
    steps = ("bucket_check", "copy", "judges", "fetch")

    assert [kinds.limit_s(step) for step in steps] == [120, 1800, 21600, 21600]


def test_a_run_put_back_goes_to_the_end_of_the_queue(home: Path) -> None:
    store = Store(home)
    one = [("bucket_check", None), ("judges", None), ("copy", None)]
    first, second = (
        store.add_run("judges", (), one, request_id=name, at=NOW)[0] for name in "ab"
    )
    store.set_run_state(first, "queued", "failed", at=NOW, reason="broken")

    assert store.requeue(first, "failed", ["copy"], None)

    assert [run.id for run in store.queued()] == [second, first]
    run = store.run(first)
    assert run is not None
    assert (run.reason, run.ended_at, run.started_at) == (None, None, None)
    assert not store.requeue(first, "failed", ["copy"], None)


def test_a_history_from_before_resume_is_upgraded_and_keeps_its_order(
    home: Path,
) -> None:
    run_ids = [
        Store(home).add_run("catalog", (), [("catalog", None)], request_id=n, at=NOW)[0]
        for n in "ab"
    ]
    with sqlite3.connect(home / "history.db") as old:
        old.execute("ALTER TABLE runs DROP COLUMN queue_position")

    store = Store(home)

    assert [run.id for run in store.queued()] == run_ids
    new, _ = store.add_run("catalog", (), [("catalog", None)], request_id="c", at=NOW)
    assert [run.id for run in store.queued()] == [*run_ids, new]


def test_a_removed_run_and_its_steps_end_together(
    engine: Engine, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Written apart, a resume in between would have its new steps marked not run."""
    run_id, _ = engine.start_run("fetch", ["enem"], "a")
    monkeypatch.setattr(
        Store, "set_step_state", lambda *_, **__: pytest.fail("a second write")
    )

    assert engine.cancel(run_id)

    assert [step.state for step in Store(home).steps(run_id)] == ["not_run"]


def test_a_stop_during_the_end_of_a_run_is_not_accepted(
    engine: Engine, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, _ = engine.start_run("catalog", [], "a")
    answers: list[bool] = []
    write = Store.set_run_state

    def stop_while_writing(
        self: Store, run: int, expected: str, state: str, *, at: str, reason: str = ""
    ) -> bool:
        if state == "succeeded":
            ask = threading.Thread(target=lambda: answers.append(engine.cancel(run_id)))
            ask.start()
            ask.join(0.3)  # it has to wait until the end is written
            assert answers == []
        return write(self, run, expected, state, at=at, reason=reason)

    monkeypatch.setattr(Store, "set_run_state", stop_while_writing)
    engine.run_next()
    for thread in threading.enumerate():
        if thread is not threading.current_thread() and not thread.daemon:
            thread.join(5)

    run = Store(home).run(run_id)
    assert answers == [False]
    assert run is not None and run.state == "succeeded"
