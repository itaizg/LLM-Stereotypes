"""Agent runs: commands, copy, trace link and report (spec 008, US5)."""

from __future__ import annotations

import itertools
from pathlib import Path
from typing import Any

import pytest
from console_client import ask as get
from console_client import assert_guarded, post
from console_fakes import AGENT_PLAN, FakeAsk, FakeClock, FakeLauncher, Script

from orchestration.console import output, views
from orchestration.console.agent_runs import AgentRuns, results_folder
from orchestration.console.engine import Engine
from orchestration.console.paid import Asked, NeedsApproval, Refused, to_micro
from orchestration.console.server import ConsoleServer
from orchestration.console.store import Run, Store

OPTIONS: dict[str, object] = {"config": "average_run"}
SHOWN = "c" * 64
NAME = "cr_20260101T000000_0001"
RESULTS = "results/crawler"
TRACE = "https://smith.langchain.com/o/1/projects/p/2/r/3?trace_id=3"
COST = "cost: spent_usd={} reserved_usd={} approved_usd=10.000000"
PREFIX = "2026-01-01T00:00:00.000Z INFO  run=x step=y tool= outcome=ok msg="
START = {
    "kind": "agent",
    "options": OPTIONS,
    "allowance_usd": 10,
    "fingerprint": SHOWN,
    "expected_usd": 1.0,
    "approve": False,
    "request_id": "one",
}


def asked(allowance: float = 10, expected: float = 1.0, approve: bool = False) -> Asked:
    return Asked(to_micro(allowance), SHOWN, to_micro(expected), approve)


@pytest.fixture
def engine(
    home: Path, launcher: FakeLauncher, clock: FakeClock, agents: AgentRuns
) -> Engine:
    paid = {AgentRuns.kind: agents}
    return Engine(Store(home), launcher, clock, home, lambda: ("sat",), paid)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """The first run's folder, as the agent would have made it."""
    made = tmp_path / RESULTS / NAME
    made.mkdir(parents=True)
    return made


@pytest.fixture
def writes(launcher: FakeLauncher, tmp_path: Path) -> None:
    """The agent makes its folder when it starts, as it does in a real run."""

    def start(argv: tuple[str, ...]) -> None:
        if "crawler" in argv:
            (tmp_path / RESULTS / NAME).mkdir(parents=True, exist_ok=True)

    launcher.on_start = start


def says(launcher: FakeLauncher, *lines: str, **how: Any) -> None:
    launcher.by_words["crawler run"] = Script(err=lines, **how)


def ran(launcher: FakeLauncher) -> list[str]:
    return [" ".join(command[2:]) for command in launcher.commands]


def run_of(home: Path) -> Run:
    run = Store(home).run(1)
    assert run is not None
    return run


def states(home: Path) -> list[str]:
    return [step.state for step in Store(home).steps(1)]


def view(home: Path, agents: AgentRuns) -> dict[str, Any]:
    return views.run_view(Store(home), run_of(home), {"agent": agents})


# --- the approval ---------------------------------------------------------------------


@pytest.mark.parametrize("allowance", [1.0, 0.5, 0])
def test_only_a_run_below_its_allowance_starts_without_a_person(
    agents: AgentRuns, home: Path, allowance: float
) -> None:
    with pytest.raises(NeedsApproval):
        agents.start(OPTIONS, asked(allowance), "x")
    assert Store(home).queued() == []

    agents.start(OPTIONS, asked(allowance, approve=True), "x")
    approval = Store(home).approval(1)
    assert approval and (approval.method, approval.approved) == ("by_hand", 1_000_000)


def test_the_plan_is_asked_for_the_chosen_configuration(
    agents: AgentRuns, agent_ask: FakeAsk
) -> None:
    agents.start(OPTIONS, asked(), "x")
    assert agent_ask.calls == [
        ("run", "--config", "configs/average_run.yaml", "--plan-json")
    ]


@pytest.mark.parametrize(
    "options",
    [
        {"config": "../secret"},
        {"config": "configs/average_run.yaml"},
        {"config": "--approval"},
        {"config": "average_run "},
        {"config": "not_there"},
        {"config": "linked"},
        {"config": ["average_run"]},
        {"config": None},
        {},
        {"config": "average_run", "refresh": True},
        "average_run",
    ],
)
def test_only_a_configuration_from_the_folder_reaches_a_command(
    agents: AgentRuns, agent_ask: FakeAsk, tmp_path: Path, options: object
) -> None:
    (tmp_path / "secret.yaml").write_text("x")
    (tmp_path / "configs/linked.yaml").symlink_to(tmp_path / "secret.yaml")

    with pytest.raises(Refused):
        agents.start(options, asked(), "x")

    assert agent_ask.calls == []


@pytest.mark.parametrize(
    ("change", "days"),
    [({"fingerprint": "d" * 64}, 0), ({"expected_usd": 10.0}, 0), ({}, 31)],
)
def test_an_approval_that_no_longer_holds_starts_nothing(
    agents: AgentRuns,
    engine: Engine,
    agent_ask: FakeAsk,
    launcher: FakeLauncher,
    clock: FakeClock,
    home: Path,
    change: dict[str, Any],
    days: int,
) -> None:
    agents.start(OPTIONS, asked(), "x")
    agent_ask.plan |= change
    clock.advance(days * 86_400)

    engine.run_next()

    assert launcher.commands == [] and run_of(home).state == "failed"


def test_a_configuration_removed_after_the_approval_starts_nothing(
    agents: AgentRuns,
    engine: Engine,
    launcher: FakeLauncher,
    home: Path,
    tmp_path: Path,
) -> None:
    agents.start(OPTIONS, asked(), "x")
    (tmp_path / "configs/average_run.yaml").unlink()

    engine.run_next()

    assert launcher.commands == [] and engine.paused is None
    assert "not in configs/" in (run_of(home).reason or "")


# --- the steps ------------------------------------------------------------------------


@pytest.mark.usefixtures("writes")
def test_an_agent_run_checks_the_bucket_runs_once_and_copies(
    agents: AgentRuns, engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    cost = PREFIX + COST.format("0.250000", "0.000000")
    says(launcher, f"{PREFIX}trace: {TRACE}", cost)
    agents.start(OPTIONS, asked(), "x")

    engine.run_next()

    assert ran(launcher) == [
        "pipeline data check",
        f"crawler run --config configs/average_run.yaml --run-id {NAME}"
        f" --approval console --approved-usd 10.000000 --approved-plan {SHOWN}"
        " --approved-by run console (allowance)",
        f"pipeline data push --run {RESULTS}/{NAME} --results {RESULTS}",
    ]
    shown = view(home, agents)
    assert shown["state"] == "succeeded" and shown["trace"] == {"url": TRACE}
    assert shown["approval"]["actual_usd"] == 0.25
    assert shown["resume"] is None and shown["upload"] is None


def test_the_copy_follows_the_agents_own_results_folder(
    home: Path, clock: FakeClock, tmp_path: Path
) -> None:
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs/average_run.yaml").write_text("")
    results = results_folder({"CRAWLER_RESULTS_DIR": "/data/runs"})
    ask = FakeAsk(plan=dict(AGENT_PLAN))
    runs = AgentRuns(Store(home), clock, ask, tmp_path, results=results)
    runs.start(OPTIONS, asked(), "x")
    Store(home).set_external_id(1, NAME)

    copied = runs.command(1, "copy")

    assert copied[-3:] == [f"/data/runs/{NAME}", "--results", "/data/runs"]
    assert results_folder({"CRAWLER_RESULTS_DIR": ""}) == Path(RESULTS)


def test_a_bucket_that_does_not_work_costs_nothing_and_can_be_tried_again(
    agents: AgentRuns, engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    launcher.by_words["data check"] = Script(code=3)
    agents.start(OPTIONS, asked(), "x")

    engine.run_next()

    assert states(home) == ["failed", "not_run", "not_run"]
    assert agents.can_resume(run_of(home)) == "agent"
    with pytest.raises(Refused, match="needs an approval"):
        agents.resume(1, None)
    launcher.by_words.clear()
    agents.resume(1, asked())
    engine.run_next()
    assert states(home)[:2] == ["succeeded", "succeeded"]


@pytest.mark.usefixtures("writes")
@pytest.mark.parametrize(
    ("code", "agent", "run"),
    [
        (6, "succeeded_with_errors", "succeeded_with_errors"),
        (5, "failed", "failed"),
        (3, "failed", "failed"),
        (1, "failed", "failed"),
    ],
)
def test_a_limit_is_not_a_failure_and_nothing_is_ever_tried_again(
    agents: AgentRuns,
    engine: Engine,
    launcher: FakeLauncher,
    home: Path,
    code: int,
    agent: str,
    run: str,
) -> None:
    says(launcher, code=code)
    agents.start(OPTIONS, asked(), "x")

    engine.run_next()

    assert len(launcher.commands) == 3
    assert states(home) == ["succeeded", agent, "succeeded"]
    assert run_of(home).state == run
    assert agents.can_resume(run_of(home)) is None


@pytest.mark.usefixtures("writes")
def test_only_a_failed_copy_is_repeated_and_needs_no_approval(
    agents: AgentRuns, engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    launcher.by_words["data push"] = Script(code=1)
    agents.start(OPTIONS, asked(), "x")
    engine.run_next()
    shown = view(home, agents)
    assert shown["state"] == "failed" and shown["resume"] == "copy"
    assert shown["upload"] is None
    launcher.by_words.clear()
    launcher.commands.clear()

    agents.resume(1, None)
    engine.run_next()

    assert [line.split(" --")[0] for line in ran(launcher)] == ["pipeline data push"]
    assert run_of(home).state == "succeeded"


@pytest.mark.usefixtures("writes")
def test_an_agent_that_takes_too_long_is_stopped_and_its_files_are_copied(
    agents: AgentRuns,
    engine: Engine,
    launcher: FakeLauncher,
    clock: FakeClock,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    says(launcher, COST.format("0.1", "0.2"), hang=True)
    minutes = itertools.count(step=60)
    monkeypatch.setattr(clock, "monotonic", lambda: next(minutes))
    make, started = launcher.on_start, []
    assert make

    def start(argv: tuple[str, ...]) -> None:
        make(argv)
        started.append(clock.monotonic())

    launcher.on_start = start
    agents.start(OPTIONS, asked(), "x")

    engine.run_next()

    _, agent, copy = started
    assert 3 * 3600 <= copy - agent < 3 * 3600 + 600
    assert states(home) == ["succeeded", "failed", "succeeded"]


@pytest.mark.usefixtures("writes")
def test_a_stopped_agent_offers_a_new_run_and_the_upload_command(
    agents: AgentRuns, engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    says(launcher, COST.format("0.100000", "0.250000"), hang=True)
    make = launcher.on_start
    assert make

    def stop(argv: tuple[str, ...]) -> None:
        make(argv)
        if "crawler" in argv:
            engine.cancel(1)

    launcher.on_start = stop
    agents.start(OPTIONS, asked(), "x")

    engine.run_next()

    shown = view(home, agents)
    assert states(home) == ["succeeded", "cancelled", "not_run"]
    assert shown["approval"]["actual_usd"] == 0.35 and shown["approval"]["at_most"]
    assert shown["resume"] is None
    assert shown["upload"] == (
        "uv run --env-file .env --extra pipeline python -m pipeline data push"
        f" --run {RESULTS}/{NAME} --results {RESULTS}"
    )
    with pytest.raises(Refused, match="cannot continue; start a new one"):
        agents.resume(1, asked())


# --- the trace link (FR-050) ----------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "found"),
    [
        (f"trace: {TRACE}", {"url": TRACE}),
        (f"{PREFIX}trace: {TRACE}", {"url": TRACE}),
        (
            "trace: http://localhost:3000/project/p/traces/a",
            {"url": "http://localhost:3000/project/p/traces/a"},
        ),
        ("trace: none, tracing is off", {"note": "tracing is off"}),
        ("a trace: https://a.test/x", None),
        ("cost: spent_usd=1", None),
    ],
)
def test_the_trace_line_is_a_link_or_a_reason(
    line: str, found: dict[str, str] | None
) -> None:
    assert output.trace(line) == found


@pytest.mark.parametrize(
    "address",
    [
        "javascript:alert(1)",
        "data:text/html,x",
        "file:///etc/passwd",
        "//a.test/x",
        "https:///x",
        "https://user:pw@a.test/x",
        "https://user@a.test/x",
        'https://a.test/"onclick=x',
        "https://a.test/a b",
        "https://a.test/<b>",
        "https://a.test/" + "x" * 1_000,
    ],
)
def test_an_address_that_is_not_a_plain_web_address_is_never_a_link(
    address: str,
) -> None:
    found = output.trace(f"trace: {address}")
    assert found == {"note": "the trace address was not a plain web address"}


def test_the_link_is_there_while_the_agent_still_runs(
    agents: AgentRuns, engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    says(launcher, f"trace: {TRACE}", hang=True)
    seen: list[object] = []
    launch = launcher.start

    def start(argv: Any, log_file: Path, on_line: Any) -> Any:
        process = launch(argv, log_file, on_line)
        if "crawler" in argv:
            seen.append((run_of(home).state, view(home, agents)["trace"]))
            engine.cancel(1)
        return process

    launcher.start = start  # ty: ignore[invalid-assignment]
    agents.start(OPTIONS, asked(), "x")

    engine.run_next()

    assert seen == [("running", {"url": TRACE})]
    assert view(home, agents)["trace"] == {"url": TRACE}


@pytest.mark.usefixtures("writes")
def test_the_last_trace_line_counts(
    agents: AgentRuns, engine: Engine, launcher: FakeLauncher, home: Path
) -> None:
    says(launcher, f"trace: {TRACE}", "trace: none, the trace could not be sent")
    agents.start(OPTIONS, asked(), "x")
    engine.run_next()
    assert view(home, agents)["trace"] == {"note": "the trace could not be sent"}


# --- over http ------------------------------------------------------------------------


def test_the_form_offers_the_configurations_and_ten_dollars_every_time(
    server: ConsoleServer,
) -> None:
    form = {"configs": ["average_run", "simple_run"], "last": {}, "allowance_usd": 10}
    assert get(server, "/api/options")[2]["agent"] == form

    assert post(server, "/api/runs", {**START, "allowance_usd": 50})[0] == 201

    assert get(server, "/api/options")[2]["agent"] == {**form, "last": OPTIONS}


def test_a_plan_is_shown_and_a_start_that_needs_approval_gets_it_again(
    server: ConsoleServer, home: Path
) -> None:
    status, answer = post(server, "/api/plan", {"kind": "agent", "options": OPTIONS})
    assert status == 200 and answer["plan"]["fingerprint"] == SHOWN

    status, answer = post(server, "/api/runs", {**START, "allowance_usd": 1})
    assert status == 409 and answer["plan"]["expected_usd"] == 1.0
    assert Store(home).queued() == []


@pytest.mark.parametrize("options", [{"config": "../x"}, {}, None])
def test_a_wrong_configuration_is_422(server: ConsoleServer, options: object) -> None:
    assert post(server, "/api/runs", {**START, "options": options})[0] == 422
    assert post(server, "/api/plan", {"kind": "agent", "options": options})[0] == 422


def test_a_free_run_has_no_plan_and_cannot_be_resumed(server: ConsoleServer) -> None:
    assert post(server, "/api/plan", {"kind": "fetch"})[0] == 422
    free = {"kind": "catalog", "exams": [], "request_id": "free"}
    assert post(server, "/api/runs", free)[0] == 201
    assert post(server, "/api/runs/1/resume", {})[0] == 409


def test_the_report_keeps_its_look_and_can_run_nothing(
    server: ConsoleServer, folder: Path, home: Path
) -> None:
    (folder / "report.html").write_text("<script>alert(1)</script>", encoding="utf-8")
    post(server, "/api/runs", START)
    Store(home).set_external_id(1, NAME)

    status, headers, _ = get(server, "/reports/1")

    assert status == 200 and headers["Content-Type"] == "text/html; charset=utf-8"
    assert_guarded(headers)
    policy = headers["Content-Security-Policy"]
    assert policy.startswith("default-src 'none'; sandbox allow-popups")
    assert "allow-scripts" not in policy and "allow-same-origin" not in policy
    assert "script-src" not in policy and "form-action 'none'" in policy
