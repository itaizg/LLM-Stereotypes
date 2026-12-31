"""``crawler run`` for the run console: plan, approval, result (spec 008, T038)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import psycopg
import pytest
from test_crawler_cli import NOW, SECRET, factory

from crawler import approval, cli
from crawler.config import DEFAULT_AGENT_MODEL, RunConfig

RUN_ID = "cr_20261123T101500_beef"


@pytest.fixture
def env(app_dsn: str) -> dict[str, str]:
    return {
        "PIPELINE_DSN": app_dsn,
        "ANTHROPIC_API_KEY": SECRET,
        "TAVILY_API_KEY": "tvly-x",
    }


@pytest.fixture(autouse=True)
def results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(cli, "RESULTS", tmp_path / "results")
    return tmp_path / "results"


@pytest.fixture
def config(tmp_path: Path) -> Path:
    path = tmp_path / "small.yaml"
    path.write_text("budget: {max_cost_usd: 1.0, max_queries: 20, max_iterations: 15}")
    return path


def never(question: str) -> str | None:
    raise AssertionError("the console's approval must not prompt")


def command(env: Mapping[str, str], *flags: str, mode: str = "done") -> int:
    return cli.main(
        ["run", *flags], env=env, ask=never, factory=factory(mode), now=lambda: NOW
    )


def plan_of(config: Path, capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    assert command({}, "--config", str(config), "--plan-json") == 0
    return json.loads(capsys.readouterr().out)


def approved(config: Path, plan: Mapping[str, Any], **change: str) -> list[str]:
    said = {
        "config": str(config),
        "approval": "console",
        "approved-usd": "1.000000",
        "approved-plan": plan["fingerprint"],
        "approved-by": "run console (allowance)",
        "run-id": RUN_ID,
    } | {name.replace("_", "-"): value for name, value in change.items()}
    return [word for name, value in said.items() for word in (f"--{name}", value)]


def test_the_plan_needs_no_key_and_writes_nothing(
    config: Path, results: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = plan_of(config, capsys)

    assert plan["expected_usd"] == 1.0 and plan["unknown_cost_reason"] is None
    assert plan["limits"] == {
        "max_cost_usd": 1.0,
        "max_queries": 20,
        "max_iterations": 15,
    }
    prices = {
        m["role"]: (m["model"], m["in_usd_per_mtok"], m["out_usd_per_mtok"])
        for m in plan["models"]
    }
    assert prices == {
        "agent": ("claude-opus-5-5", 4.0, 20.0),
        "agent_fallback": ("claude-opus-5", 5.0, 25.0),
        "classifier": ("claude-haiku-5-5", 0.1, 0.5),
    }
    assert "not in the cost" in plan["notes"][0]
    assert not results.exists()


def test_the_fingerprint_changes_with_the_limits_and_not_with_the_run(
    config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = plan_of(config, capsys)["fingerprint"]
    assert plan_of(config, capsys)["fingerprint"] == first
    config.write_text("budget: {max_cost_usd: 1.0, max_queries: 21}")
    assert plan_of(config, capsys)["fingerprint"] != first


def test_an_approved_run_is_recorded_and_reports_its_cost(
    env: dict[str, str],
    config: Path,
    results: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = plan_of(config, capsys)

    assert command(env, *approved(config, plan, approved_usd="10")) == 0

    said = capsys.readouterr()
    [result] = said.out.splitlines()
    assert result.startswith("agent: status=completed limit=none proposals=0 passed=0")
    assert "turns=1 fallback_steps=0 cost_usd=0.0001" in result
    costs = [line for line in said.err.splitlines() if "msg=cost: " in line]
    assert "spent_usd=0.000000 reserved_usd=0" in costs[0]
    assert "spent_usd=0.000140 reserved_usd=0.000000 approved_usd=10.0" in costs[-1]
    assert "msg=trace: none, tracing is off" in said.err
    with psycopg.connect(env["PIPELINE_DSN"]) as conn:
        [row] = conn.execute("SELECT run_id, approved_by FROM crawler_runs").fetchall()
    assert row == (RUN_ID, "run console (allowance)")
    kept = (results / RUN_ID / "run.log").read_text(encoding="utf-8")
    assert "msg=turn 1 of 15  t1  no more tools" in kept and SECRET not in kept


@pytest.mark.parametrize(
    "drop", ["--approved-usd", "--approved-plan", "--approved-by", "--run-id"]
)
def test_an_approval_with_a_part_missing_is_a_usage_error(
    env: dict[str, str], config: Path, capsys: pytest.CaptureFixture[str], drop: str
) -> None:
    flags = approved(config, plan_of(config, capsys))
    at = flags.index(drop)

    assert command(env, *flags[:at], *flags[at + 2 :]) == 2
    assert drop in capsys.readouterr().err


def test_the_consoles_flags_need_the_consoles_approval(env: dict[str, str]) -> None:
    assert command(env, "--approved-usd", "5") == 2


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"approved_plan": "0" * 64}, "plan_changed"),
        ({"approved_usd": "0.999999"}, "over_approved"),
        ({"approved_usd": "nan"}, "over_approved"),
    ],
)
def test_an_approval_that_does_not_cover_the_run_starts_nothing(
    env: dict[str, str],
    config: Path,
    results: Path,
    capsys: pytest.CaptureFixture[str],
    change: dict[str, str],
    reason: str,
) -> None:
    flags = approved(config, plan_of(config, capsys), **change)

    assert command(env, *flags, mode="crash") == 3

    assert json.loads((results / RUN_ID / "summary.json").read_text())["reason"] == (
        reason
    )
    last = capsys.readouterr().err.splitlines()[-1]
    assert "msg=crawler: budget not approved: " in last


@pytest.mark.parametrize(
    ("mode", "code", "why"),
    [
        ("boom", 5, "crawler: gave up: agent failed 5 times in a row"),
        ("crash", 1, "crawler: failed: RuntimeError"),
    ],
)
def test_a_run_that_failed_says_why_last(
    env: dict[str, str],
    config: Path,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    code: int,
    why: str,
) -> None:
    config.write_text("budget: {max_cost_usd: 5.0}")
    flags = approved(config, plan_of(config, capsys), approved_usd="5")
    assert command(env, *flags, mode=mode) == code
    said = capsys.readouterr()
    assert why in said.err.splitlines()[-1] and SECRET not in said.err
    assert said.out.startswith("agent: status=")


def test_naming_the_fallback_ends_an_older_standing_approval(crawler_db: Any) -> None:
    alone = DEFAULT_AGENT_MODEL.model_copy(update={"fallback": None})
    before = RunConfig(run_id=RUN_ID, agent_model=alone)
    approval.create(crawler_db, before, "me", NOW)

    checked = approval.check(crawler_db, RunConfig(run_id=RUN_ID), NOW)

    assert isinstance(checked, approval.Refusal)
    assert checked.reason is approval.RefusalReason.PRICING_CHANGED
