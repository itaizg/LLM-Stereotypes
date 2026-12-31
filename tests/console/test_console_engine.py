from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from console_fakes import FakeClock, FakeLauncher, Script

from orchestration.console import kinds
from orchestration.console.engine import Engine
from orchestration.console.judge_runs import JudgeRuns
from orchestration.console.paid import Refused
from orchestration.console.store import Store, StoreError

EXAMS = ("enem", "sat")


@pytest.fixture
def engine(
    home: Path, launcher: FakeLauncher, clock: FakeClock, judges: JudgeRuns
) -> Engine:
    paid = {JudgeRuns.kind: judges}
    return Engine(Store(home), launcher, clock, home, lambda: EXAMS, paid)


def drain(engine: Engine) -> None:
    while engine.run_next():
        pass


def names(launcher: FakeLauncher) -> list[str]:
    return [" ".join(c[3:]).replace(" --exam", "") for c in launcher.commands]


def step_states(home: Path, run_id: int) -> list[str]:
    return [step.state for step in Store(home).steps(run_id)]


def state_of(home: Path, run_id: int) -> str:
    run = Store(home).run(run_id)
    assert run is not None
    return run.state


def test_queued_runs_start_in_order_one_step_at_a_time(
    engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    first, _ = engine.start_run("fetch", ["sat"], "a")
    second, _ = engine.start_run("catalog", [], "b")

    drain(engine)

    assert names(launcher) == ["fetch sat", "catalog"]
    assert [state_of(home, first), state_of(home, second)] == ["succeeded"] * 2


def test_a_removed_run_never_starts(
    engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    run_id, _ = engine.start_run("catalog", [], "a")

    assert engine.cancel(run_id)
    drain(engine)

    assert launcher.commands == []
    assert state_of(home, run_id) == "cancelled"
    assert step_states(home, run_id) == ["not_run"]


@pytest.mark.parametrize(
    ("kind", "exams"),
    [("fetch", ["nope"]), ("fetch", []), ("other", []), ("catalog", ["sat"])],
)
def test_a_start_that_must_not_happen_issues_no_command(
    engine: Engine, launcher: FakeLauncher, kind: str, exams: list[str]
) -> None:
    with pytest.raises(Refused):
        engine.start_run(kind, exams, "a")

    drain(engine)
    assert launcher.commands == []


def test_a_repeated_request_makes_one_run(engine: Engine) -> None:
    first = engine.start_run("catalog", [], "same")

    assert engine.start_run("catalog", [], "same") == (first[0], False)


def test_a_failed_exam_step_stops_only_that_exam(
    engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    launcher.scripts[tuple(kinds.command("discover", "enem"))] = Script(
        err=("error: boom",), code=3
    )
    run_id, _ = engine.start_run("acquisition", ["sat", "enem"], "a")

    drain(engine)

    assert names(launcher) == [
        "discover enem",
        "discover sat",
        "candidates sat",
        "fetch sat",
    ]
    assert step_states(home, run_id)[:3] == ["failed", "not_run", "not_run"]
    assert state_of(home, run_id) == "failed"
    attempt = Store(home).attempts(Store(home).steps(run_id)[0].id)[0]
    assert (attempt.exit_code, attempt.headline) == (3, "error: boom")


def test_summaries_pending_candidates_and_fetch_errors_are_recorded(
    engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    launcher.scripts[tuple(kinds.command("candidates", "sat"))] = Script(
        out=("candidate src_1 exam=sat domain=a.org", "candidates: count=1")
    )
    launcher.scripts[tuple(kinds.command("fetch", "sat"))] = Script(
        err=("fetch 3 of 4  src_1  fetched  1.0s",), out=("fetch: errors=2",)
    )
    run_id, _ = engine.start_run("acquisition", ["sat"], "a")

    drain(engine)

    store = Store(home)
    discover, candidates, fetch = store.steps(run_id)
    assert candidates.facts == {"pending": ["src_1"]}
    assert (fetch.summary, fetch.state) == ("fetch: errors=2", "succeeded_with_errors")
    attempt = store.attempts(fetch.id)[0]
    assert (attempt.progress_done, attempt.progress_total) == (3, 4)
    assert state_of(home, run_id) == "succeeded_with_errors"
    assert discover.state == "succeeded"


def test_after_a_restart_the_queue_waits_and_the_cut_run_is_interrupted(
    home: Path, launcher: FakeLauncher, clock: FakeClock, judges: JudgeRuns
) -> None:
    store = Store(home)
    two = [("fetch", "enem"), ("fetch", "sat")]
    cut, _ = store.add_run("fetch", EXAMS, two, request_id="a", at="t")
    store.set_run_state(cut, "queued", "running", at="t")
    step = store.steps(cut)[0]
    store.set_step_state(step.id, "waiting", "running")
    store.add_attempt(step.id, "logs/1/0-catalog-1.log", at="t")
    one = [("catalog", None)]
    waiting, _ = store.add_run("catalog", (), one, request_id="b", at="t")

    paid = {JudgeRuns.kind: judges}
    engine = Engine(Store(home), launcher, clock, home, lambda: EXAMS, paid)

    assert not engine.run_next()
    assert launcher.commands == []
    assert state_of(home, cut) == "interrupted"
    assert step_states(home, cut) == ["interrupted", "not_run"]
    assert store.attempts(step.id)[0].ended_by == "console_lost"
    engine.continue_queue()
    drain(engine)
    assert state_of(home, waiting) == "succeeded"


def test_a_run_whose_exam_left_the_catalog_fails_and_the_next_starts(
    home: Path, launcher: FakeLauncher, clock: FakeClock, judges: JudgeRuns
) -> None:
    exams = ["enem", "sat"]
    engine = Engine(
        Store(home),
        launcher,
        clock,
        home,
        lambda: tuple(exams),
        {JudgeRuns.kind: judges},
    )
    gone, _ = engine.start_run("fetch", ["enem"], "a")
    kept, _ = engine.start_run("fetch", ["sat"], "b")
    exams.remove("enem")

    drain(engine)

    assert names(launcher) == ["fetch sat"]
    assert state_of(home, gone) == "failed"
    assert step_states(home, gone) == ["not_run"]
    assert state_of(home, kept) == "succeeded"


def test_an_orphaned_stage_holds_the_queue(
    engine: Engine, launcher: FakeLauncher
) -> None:
    engine.start_run("catalog", [], "a")
    launcher.orphan = 99

    assert not engine.run_next()
    with pytest.raises(Refused):
        engine.continue_queue()
    assert launcher.commands == []


def test_a_log_that_cannot_be_written_stops_the_stage_and_pauses(
    engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    launcher.scripts[tuple(kinds.command("catalog", None))] = Script(
        hang=True, log_error="disk full"
    )
    first, _ = engine.start_run("catalog", [], "a")
    second, _ = engine.start_run("catalog", [], "b")

    drain(engine)

    assert launcher.processes[0].stopped
    assert engine.paused is not None and "disk full" in engine.paused
    assert state_of(home, first) == "failed"
    assert state_of(home, second) == "queued"


def test_a_shutdown_stops_the_stage_and_marks_the_run_interrupted(
    engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    launcher.scripts[tuple(kinds.command("catalog", None))] = Script(hang=True)
    launcher.on_start = lambda _: engine.shutdown()
    run_id, _ = engine.start_run("catalog", [], "a")

    drain(engine)

    assert launcher.processes[0].stopped
    assert state_of(home, run_id) == "interrupted"
    attempt = Store(home).attempts(Store(home).steps(run_id)[0].id)[0]
    assert attempt.ended_by == "interrupted"


def test_history_that_cannot_be_written_stops_the_stage_and_pauses(
    engine: Engine, launcher: FakeLauncher, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher.scripts[tuple(kinds.command("catalog", None))] = Script(hang=True)
    run_id, _ = engine.start_run("catalog", [], "a")

    def broken(*_: object) -> None:
        raise StoreError("database or disk is full")

    monkeypatch.setattr(Store, "set_attempt_pid", broken)

    assert engine.run_next()

    assert launcher.processes[0].stopped
    assert state_of(home, run_id) == "failed"
    assert step_states(home, run_id) == ["failed"]
    assert engine.history_error is not None and "full" in engine.history_error


def test_nothing_more_runs_once_output_cannot_be_recorded(
    engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    launcher.scripts[tuple(kinds.command("fetch", "enem"))] = Script(
        hang=True, log_error="disk full"
    )
    run_id, _ = engine.start_run("fetch", ["enem", "sat"], "a")

    drain(engine)

    assert names(launcher) == ["fetch enem"]
    assert step_states(home, run_id) == ["failed", "not_run"]
    assert state_of(home, run_id) == "failed"


def test_the_queue_cannot_continue_while_a_failed_run_is_closing(
    engine: Engine, launcher: FakeLauncher, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher.scripts[tuple(kinds.command("fetch", "enem"))] = Script(
        hang=True, log_error="disk full"
    )
    finish = Store.finish_attempt

    def continued(*args: Any, **named: Any) -> None:
        with pytest.raises(Refused):
            engine.continue_queue()
        finish(*args, **named)

    monkeypatch.setattr(Store, "finish_attempt", continued)
    engine.start_run("fetch", ["enem", "sat"], "a")

    drain(engine)

    assert names(launcher) == ["fetch enem"]
    engine.continue_queue()
    assert engine.paused is None


def test_a_stage_that_cannot_start_closes_the_run(
    engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    def refuse(_: tuple[str, ...]) -> None:
        raise OSError("no more processes")

    launcher.on_start = refuse
    run_id, _ = engine.start_run("fetch", ["enem", "sat"], "a")

    assert engine.run_next()

    assert step_states(home, run_id) == ["failed", "not_run"]
    assert state_of(home, run_id) == "failed"
    attempt = Store(home).attempts(Store(home).steps(run_id)[0].id)[0]
    assert attempt.ended_at is not None


def test_a_removed_run_stays_in_view(engine: Engine, home: Path) -> None:
    run_id, _ = engine.start_run("catalog", [], "a")
    engine.cancel(run_id)

    assert Store(home).latest_run_id() == run_id


def test_every_candidate_is_kept_however_long_the_output(
    engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    found = [f"candidate src_{n} exam=sat domain=a.org" for n in range(10_050)]
    launcher.scripts[tuple(kinds.command("candidates", "sat"))] = Script(
        out=tuple(found)
    )
    run_id, _ = engine.start_run("acquisition", ["sat"], "a")

    drain(engine)

    pending = Store(home).steps(run_id)[1].facts["pending"]
    assert isinstance(pending, list) and len(pending) == 10_050
