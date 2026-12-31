"""The console issues the commands Dagster issued (SC-002, FR-032)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from console_fakes import FakeAsk, FakeClock, FakeLauncher

from orchestration.console import kinds, output
from orchestration.console.engine import Engine
from orchestration.console.judge_runs import JudgeRuns
from orchestration.console.store import Store

FIXTURE = Path(__file__).parents[1] / "fixtures/orchestration_acquisition_argv.json"
CONTRACT = json.loads(FIXTURE.read_text(encoding="utf-8"))


def issued(launcher: FakeLauncher, home: Path, *runs: str) -> list[list[str]]:
    exams = tuple(CONTRACT["exams"])
    store, clock = Store(home), FakeClock()
    judges = JudgeRuns(store, clock, FakeAsk())
    engine = Engine(store, launcher, clock, home, lambda: exams, {"judges": judges})
    for number, kind in enumerate(runs):
        chosen = exams if kind in kinds.EXAM_KINDS else ()
        engine.start_run(kind, chosen, str(number))
    while engine.run_next():
        pass
    assert all(c[:3] == (sys.executable, "-m", "pipeline") for c in launcher.commands)
    return [list(command[3:]) for command in launcher.commands]


def test_catalog_and_acquisition_issue_the_recorded_commands(
    launcher: FakeLauncher, home: Path
) -> None:
    assert issued(launcher, home, "catalog", "acquisition") == CONTRACT["argv"]


def test_fetch_only_issues_just_the_fetch_commands(
    launcher: FakeLauncher, home: Path
) -> None:
    fetches = [argv for argv in CONTRACT["argv"] if argv[0] == "fetch"]

    assert issued(launcher, home, "fetch") == fetches


@pytest.mark.parametrize("bad", ["--refresh", "a b", "../x", ""])
def test_an_exam_id_that_could_read_as_an_option_is_refused(bad: str) -> None:
    with pytest.raises(kinds.CatalogError):
        kinds.parse_exams(f"sat\n{bad or '-'}\nexams: count=2")


def test_a_failed_exam_lookup_reports_no_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_: object, **__: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 1, "", "error: planted-secret refused\n")

    monkeypatch.setattr(subprocess, "run", fail)

    with pytest.raises(kinds.CatalogError, match=r"error: \*\*\* refused"):
        kinds.read_exams(output.Masker(("planted-secret",)))
