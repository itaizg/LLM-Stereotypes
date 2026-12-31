"""Judge runs: cost, approval, recheck, commands, copy and resume (spec 008, US5)."""

from __future__ import annotations

import sys
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest
from console_client import ask as get
from console_client import assert_guarded, post
from console_fakes import FakeAsk, FakeClock, FakeLauncher, Script

from orchestration.console.engine import Engine
from orchestration.console.judge import CommandError
from orchestration.console.judge_runs import JudgeRuns
from orchestration.console.paid import (
    Asked,
    NeedsApproval,
    Refused,
    to_micro,
)
from orchestration.console.server import ConsoleServer
from orchestration.console.store import Approval, Run, Store

OPTIONS: dict[str, object] = {"model_a": "model-a", "model_b": "model-b", "trial": True}
FULL = {**OPTIONS, "trial": False}
SHOWN = "a" * 64
FOLDER = "results/crawler/evals/judge"
NAME = "trial_20260101-000000-r1"
COST = "cost: spent_usd={} reserved_usd={} approved_usd=10.000000"


def asked(allowance: float = 10, expected: float = 1.5, approve: bool = False) -> Asked:
    return Asked(to_micro(allowance), SHOWN, to_micro(expected), approve)


@pytest.fixture
def engine(
    home: Path, launcher: FakeLauncher, clock: FakeClock, judges: JudgeRuns
) -> Engine:
    paid = {JudgeRuns.kind: judges}
    return Engine(Store(home), launcher, clock, home, lambda: ("sat",), paid)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """The first run's folder, as the judges would have made it."""
    made = tmp_path / FOLDER / NAME
    made.mkdir(parents=True)
    return made


def script(launcher: FakeLauncher, step: str, **said: Any) -> None:
    words = {"check": "data check", "judges": "judge benchmark", "copy": "data push"}
    launcher.by_words[words[step]] = Script(**said)


def ran(launcher: FakeLauncher) -> list[str]:
    return [" ".join(command[2:]) for command in launcher.commands]


def run_of(home: Path, run_id: int = 1) -> Run:
    run = Store(home).run(run_id)
    assert run is not None
    return run


def approval_of(home: Path) -> Approval:
    approval = Store(home).approval(1)
    assert approval is not None
    return approval


def states(home: Path) -> list[str]:
    return [step.state for step in Store(home).steps(1)]


# --- the approval rule (contracts/http-api.md) ----------------------------------------


def test_a_run_below_its_allowance_is_approved_up_to_the_allowance(
    judges: JudgeRuns, home: Path
) -> None:
    run_id, created = judges.start(OPTIONS, asked(allowance=2), "x")

    assert created and run_of(home, run_id).state == "queued"
    approval = approval_of(home)
    assert (approval.method, approval.approved) == ("allowance", 2_000_000)
    assert (approval.expected, approval.allowance) == (1_500_000, 2_000_000)
    assert approval.fingerprint == SHOWN and approval.plan["models"]


@pytest.mark.parametrize("allowance", [1.5, 1, 0])
def test_any_other_run_waits_for_a_person_and_is_approved_at_its_cost(
    judges: JudgeRuns, home: Path, allowance: float
) -> None:
    with pytest.raises(NeedsApproval) as needed:
        judges.start(OPTIONS, asked(allowance), "x")
    assert needed.value.plan.shown["expected_usd"] == 1.5
    assert Store(home).queued() == []

    judges.start(OPTIONS, asked(allowance, approve=True), "x")

    approval = approval_of(home)
    assert (approval.method, approval.approved) == ("by_hand", 1_500_000)


@pytest.mark.parametrize(
    "change",
    [
        {"expected_usd": None, "unknown_cost_reason": "no price for model-a"},
        {"expected_usd": 1.6},
        {"fingerprint": "b" * 64},
    ],
)
def test_an_unknown_risen_or_changed_plan_is_never_approved(
    judges: JudgeRuns, ask: FakeAsk, home: Path, change: dict[str, Any]
) -> None:
    ask.plan |= change

    with pytest.raises(NeedsApproval):
        judges.start(OPTIONS, asked(approve=True), "x")

    assert Store(home).queued() == []


@pytest.mark.parametrize("amount", [None, "", "ten", "5", True, -1, 1e9, float("nan")])
def test_an_allowance_that_is_not_an_amount_is_refused(amount: object) -> None:
    with pytest.raises(Refused):
        to_micro(amount)


def test_dollars_become_whole_micro_dollars_and_never_fewer() -> None:
    assert [to_micro(n) for n in (0, 0.29, 7.123457, 0.0000001)] == [
        0,
        290_000,
        7_123_457,
        1,
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"model_a": "--approval"},
        {"model_a": "a b"},
        {"model_b": ""},
        {"model_b": None},
        {"trial": "yes"},
        {"extra": 1},
    ],
)
def test_a_model_name_that_could_read_as_an_option_starts_no_command(
    judges: JudgeRuns, ask: FakeAsk, change: dict[str, object]
) -> None:
    with pytest.raises(Refused):
        judges.start({**OPTIONS, **change}, asked(), "x")

    assert ask.calls == []


def test_a_repeated_request_is_one_run(judges: JudgeRuns, home: Path) -> None:
    first = judges.start(OPTIONS, asked(), "same")

    assert judges.start(OPTIONS, asked(), "same") == (first[0], False)
    assert len(Store(home).queued()) == 1


# --- the three steps ------------------------------------------------------------------


def test_a_test_run_checks_the_bucket_runs_the_judges_and_copies(
    judges: JudgeRuns,
    engine: Engine,
    launcher: FakeLauncher,
    folder: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The folder appears only when the judges start, as it does in a real run.
    folder.rmdir()
    launcher.on_start = lambda argv: (
        folder.mkdir(exist_ok=True) if "benchmark" in argv else None
    )
    script(launcher, "check", out=("data check: written=1 read=1",))
    script(
        launcher,
        "judges",
        out=("judges: scored=30 no_verdict=0 target=test cost_usd=0.0412",),
        err=(
            "judge a 1 of 2  x  ok  1.0s",
            "judge b 2 of 2  x  ok  1.0s",
            COST.format("0.030000", "0.200000"),
            COST.format("0.041200", "0.000000"),
        ),
    )
    judges.start(OPTIONS, asked(), "x")

    engine.run_next()

    models = "--model-a model-a --model-b model-b"
    assert ran(launcher) == [
        "pipeline data check",
        f"crawler eval judge benchmark {models} --temperature-a none"
        f" --temperature-b none --trial --run-id {NAME} --approval console"
        f" --approved-usd 10.000000 --approved-plan {SHOWN}"
        " --approved-by run console (allowance)",
        f"pipeline data push --run {FOLDER}/{NAME}",
    ]
    assert launcher.commands[0][0] == sys.executable
    assert (run_of(home).state, states(home)) == ("succeeded", ["succeeded"] * 3)
    check, scored, _ = Store(home).steps(1)
    assert check.summary and scored.summary and "target=test" in scored.summary
    attempt = Store(home).attempts(scored.id)[0]
    assert (attempt.progress_done, attempt.progress_total) == (3, 4)
    approval = approval_of(home)
    assert (approval.actual, approval.actual_is_upper_bound) == (41_200, False)


def test_a_bucket_that_does_not_work_costs_nothing(
    judges: JudgeRuns, engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    script(launcher, "check", err=("refused: DATA_BUCKET is not set",), code=3)
    judges.start(FULL, asked(), "x")

    engine.run_next()

    assert ran(launcher) == ["pipeline data check"]
    assert states(home) == ["failed", "not_run", "not_run"]
    assert approval_of(home).actual is None


def test_failed_judges_are_not_tried_again_but_what_they_wrote_is_copied(
    judges: JudgeRuns,
    engine: Engine,
    launcher: FakeLauncher,
    folder: Path,
    home: Path,
) -> None:
    script(launcher, "judges", err=("crawler eval judge: stopped at $10",), code=6)
    judges.start(OPTIONS, asked(), "x")
    Store(home).set_external_id(1, NAME)

    engine.run_next()

    assert len(launcher.commands) == 3
    assert (run_of(home).state, states(home)) == (
        "failed",
        ["succeeded", "failed", "succeeded"],
    )
    scored = Store(home).steps(1)[1]
    assert Store(home).attempts(scored.id)[0].headline == (
        "crawler eval judge: stopped at $10"
    )


def test_judges_that_wrote_nothing_leave_nothing_to_copy(
    judges: JudgeRuns, engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    script(launcher, "judges", code=2)
    judges.start(OPTIONS, asked(), "x")

    engine.run_next()

    assert states(home) == ["succeeded", "failed", "not_run"]


def test_a_stopped_run_records_the_most_it_can_have_cost_and_copies_nothing(
    judges: JudgeRuns,
    engine: Engine,
    launcher: FakeLauncher,
    folder: Path,
    home: Path,
) -> None:
    line = COST.format("0.100000", "0.250000")
    script(launcher, "judges", err=(line,), hang=True)

    def stop(argv: tuple[str, ...]) -> None:
        if "benchmark" in argv:
            engine.cancel(1)

    launcher.on_start = stop
    judges.start(OPTIONS, asked(), "x")

    engine.run_next()

    assert (run_of(home).state, states(home)) == (
        "cancelled",
        ["succeeded", "cancelled", "not_run"],
    )
    approval = approval_of(home)
    assert (approval.actual, approval.actual_is_upper_bound) == (350_000, True)


# --- checked again just before the start (FR-047) -------------------------------------


@pytest.mark.parametrize(
    ("change", "days", "reason"),
    [
        ({"fingerprint": "b" * 64}, 0, "changed since the approval"),
        ({"expected_usd": None}, 0, "changed since the approval"),
        ({"expected_usd": 10.0}, 0, "gone up"),
        ({}, 31, "30 days old"),
    ],
)
def test_an_approval_that_no_longer_holds_starts_nothing(
    judges: JudgeRuns,
    engine: Engine,
    ask: FakeAsk,
    launcher: FakeLauncher,
    clock: FakeClock,
    home: Path,
    change: dict[str, Any],
    days: int,
    reason: str,
) -> None:
    judges.start(OPTIONS, asked(), "x")
    ask.plan |= change
    clock.advance(days * 86_400)

    assert engine.run_next()

    assert launcher.commands == []
    assert run_of(home).state == "failed" and reason in (run_of(home).reason or "")


def test_a_cost_approved_by_hand_may_not_rise_at_all(
    judges: JudgeRuns, engine: Engine, ask: FakeAsk, launcher: FakeLauncher
) -> None:
    judges.start(OPTIONS, asked(allowance=1, approve=True), "x")
    ask.plan["expected_usd"] = 1.500001

    engine.run_next()

    assert launcher.commands == []


def test_a_plan_that_cannot_be_made_again_starts_nothing_and_blocks_nothing(
    judges: JudgeRuns, engine: Engine, ask: FakeAsk, launcher: FakeLauncher, home: Path
) -> None:
    judges.start(OPTIONS, asked(), "x")
    ask.error = CommandError(HTTPStatus.CONFLICT, "no recordings")

    assert engine.run_next()

    assert launcher.commands == [] and engine.paused is None
    assert "no recordings" in (run_of(home).reason or "")


# --- resume ---------------------------------------------------------------------------


def test_resuming_failed_judges_needs_a_new_approval_and_repeats_all_three_steps(
    judges: JudgeRuns,
    engine: Engine,
    ask: FakeAsk,
    launcher: FakeLauncher,
    folder: Path,
    home: Path,
) -> None:
    script(launcher, "judges", code=1)
    judges.start(OPTIONS, asked(), "x")
    Store(home).set_external_id(1, NAME)
    engine.run_next()
    launcher.commands.clear()
    ask.calls.clear()
    with pytest.raises(Refused, match="approval"):
        judges.resume(1, None)

    Store(home).set_actual(1, 200_000, 50_000)
    judges.resume(1, asked(allowance=3))
    engine.run_next()
    assert Store(home).spent_before(1) == 250_000

    where = f"--resume {FOLDER}/{NAME}"
    assert all(where in " ".join(call) for call in ask.calls)
    assert len(launcher.commands) == 3
    assert where in ran(launcher)[1] and "--run-id" not in ran(launcher)[1]
    assert "--approved-usd 3.000000" in ran(launcher)[1]


def test_only_a_failed_copy_is_repeated_and_needs_no_approval(
    judges: JudgeRuns,
    engine: Engine,
    ask: FakeAsk,
    launcher: FakeLauncher,
    folder: Path,
    home: Path,
) -> None:
    script(launcher, "copy", code=1, err=("error: TransferError: timeout",))
    judges.start(OPTIONS, asked(), "x")
    Store(home).set_external_id(1, NAME)
    engine.run_next()
    assert states(home) == ["succeeded", "succeeded", "failed"]
    assert judges.can_resume(run_of(home)) == "copy"
    launcher.commands.clear()
    ask.calls.clear()

    judges.resume(1, None)
    engine.run_next()

    assert ran(launcher) == [f"pipeline data push --run {FOLDER}/{NAME}"]
    assert ask.calls == []


@pytest.mark.parametrize("state", ["queued", "running", "succeeded"])
def test_a_run_that_did_not_break_off_cannot_be_resumed(
    judges: JudgeRuns, home: Path, state: str
) -> None:
    judges.start(OPTIONS, asked(), "x")
    Store(home).set_run_state(1, "queued", state, at="t")

    with pytest.raises(Refused):
        judges.resume(1, asked())
    assert judges.can_resume(run_of(home)) is None


# --- the requests ---------------------------------------------------------------------

START = {
    "kind": "judges",
    "options": OPTIONS,
    "request_id": "x",
    "allowance_usd": 10,
    "fingerprint": SHOWN,
    "expected_usd": 1.5,
}


def test_the_form_offers_the_models_the_last_choice_and_ten_dollars(
    server: ConsoleServer,
) -> None:
    assert post(server, "/api/runs", {**START, "allowance_usd": 50})[0] == 201

    _, _, form = get(server, "/api/judge")

    assert form == {
        "a": ["model-a"],
        "b": ["model-b"],
        "last": OPTIONS,
        "allowance_usd": 10,
    }


def test_a_plan_is_shown_and_saves_nothing(server: ConsoleServer, home: Path) -> None:
    body = {"kind": "judges", "options": OPTIONS}

    status, answer = post(server, "/api/plan", body)

    assert status == 200 and answer["plan"]["fingerprint"] == SHOWN
    assert answer["plan"]["expected_usd"] == 1.5
    assert Store(home).queued() == []


def test_a_start_that_needs_approval_answers_with_the_plan(
    server: ConsoleServer, home: Path
) -> None:
    status, answer = post(server, "/api/runs", {**START, "allowance_usd": 1})

    assert status == 409 and answer["plan"]["expected_usd"] == 1.5
    assert Store(home).queued() == []

    approved = {**START, "allowance_usd": 1, "approve": True}
    status, answer = post(server, "/api/runs", approved)

    assert status == 201 and answer["approval"]["method"] == "by_hand"
    assert answer["approval"]["approved_usd"] == 1.5
    assert post(server, "/api/runs", approved)[0] == 200


@pytest.mark.parametrize(
    "change",
    [
        {"allowance_usd": "10"},
        {"allowance_usd": None},
        {"allowance_usd": -1},
        {"fingerprint": None},
        {"approve": "yes"},
        {"request_id": ""},
        {"options": {**OPTIONS, "model_a": "--resume"}},
    ],
)
def test_a_start_with_a_wrong_value_is_422_and_saves_nothing(
    server: ConsoleServer, home: Path, change: dict[str, object]
) -> None:
    assert post(server, "/api/runs", {**START, **change})[0] == 422
    assert Store(home).queued() == []


@pytest.mark.parametrize(
    "bad",
    [
        {"fingerprint": "short"},
        {"expected_usd": "free"},
        {"expected_usd": -1},
        {"models": None},
        {"limits": []},
    ],
)
def test_something_that_is_not_a_plan_is_a_failure_of_the_command(
    server: ConsoleServer, ask: FakeAsk, home: Path, bad: dict[str, Any]
) -> None:
    ask.plan |= bad

    assert post(server, "/api/runs", START)[0] == 502
    assert Store(home).queued() == []


def test_a_removed_judge_run_can_be_resumed_from_the_page(
    server: ConsoleServer, home: Path
) -> None:
    post(server, "/api/runs", START)
    assert post(server, "/api/runs/1/cancel", {})[0] == 200
    _, _, seen = get(server, "/api/runs/1")
    assert seen["resume"] == "judges"
    status, answer = post(server, "/api/plan", {"resume_run_id": 1})
    assert status == 200 and answer["plan"]["fingerprint"] == SHOWN

    assert post(server, "/api/runs/1/resume", {})[0] == 409
    fields = ("allowance_usd", "fingerprint", "expected_usd")
    status, answer = post(
        server, "/api/runs/1/resume", {name: START[name] for name in fields}
    )

    assert status == 202 and answer["state"] == "queued"
    assert run_of(home).state == "queued"
    assert post(server, "/api/runs/9/resume", {})[0] == 404


def test_a_report_is_served_as_text_that_can_run_nothing(
    server: ConsoleServer, folder: Path, home: Path
) -> None:
    (folder / "report.md").write_text("<script>alert(1)</script>", encoding="utf-8")
    post(server, "/api/runs", START)
    assert get(server, "/reports/1")[0] == 404  # no folder is known yet
    Store(home).set_external_id(1, NAME)

    status, headers, body = get(server, "/reports/1")

    assert status == 200 and body == "<script>alert(1)</script>"
    assert headers["Content-Type"] == "text/plain; charset=utf-8"
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert_guarded(headers)
    assert "default-src 'none'; sandbox" in headers["Content-Security-Policy"]
    assert get(server, "/api/runs/1")[2]["report"] is True


@pytest.mark.parametrize("name", ["../../secret", "judge_20260101-000000", "", "."])
def test_a_report_or_folder_outside_the_judges_own_is_never_used(
    judges: JudgeRuns, folder: Path, tmp_path: Path, home: Path, name: str
) -> None:
    secret = tmp_path / FOLDER / name
    secret.mkdir(parents=True, exist_ok=True)
    (secret / "report.md").write_text("private", encoding="utf-8")
    judges.start(OPTIONS, asked(), "x")
    Store(home).set_external_id(1, name)

    assert judges.report(run_of(home)) is None
    assert not judges.has_files(1)


def test_a_report_that_links_elsewhere_is_not_served(
    judges: JudgeRuns, folder: Path, tmp_path: Path, home: Path
) -> None:
    (tmp_path / "secret.txt").write_text("private", encoding="utf-8")
    (folder / "report.md").symlink_to(tmp_path / "secret.txt")
    judges.start(OPTIONS, asked(), "x")
    Store(home).set_external_id(1, NAME)

    assert judges.report(run_of(home)) is None


def test_a_link_to_another_run_is_never_this_run(
    judges: JudgeRuns, folder: Path, home: Path
) -> None:
    (folder / "report.md").write_text("another run", encoding="utf-8")
    linked = "trial_20260101-000000-r2"
    (folder.parent / linked).symlink_to(folder)
    own = folder.parent / "trial_20260101-000000-r3"
    own.mkdir()
    (own / "report.md").symlink_to(folder / "report.md")
    judges.start(OPTIONS, asked(), "x")

    Store(home).set_external_id(1, linked)
    assert not judges.has_files(1) and judges.report(run_of(home)) is None
    Store(home).set_external_id(1, own.name)
    assert judges.has_files(1) and judges.report(run_of(home)) is None
