"""A judge run planned and approved by the run console (spec 008, FR-039 to FR-049)."""

from __future__ import annotations

import json
import signal
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from judge_fixtures import SECRET_A, SECRET_B, no_outside_network  # noqa: F401
from test_judge_cli import Harness, arguments, make_cases

from crawler.cli import main
from crawler.evals.recall.cli import (
    EXIT_LIMIT,
    EXIT_NOT_APPROVED,
    EXIT_OK,
    EXIT_PRECONDITION,
    EXIT_USAGE,
    NotApproved,
    Precondition,
    UsageProblem,
)
from crawler.evals.recall.judge import cli
from crawler.evals.recall.judge.benchmark import read_report
from crawler.evals.recall.judge.cli import handle_judge
from crawler.evals.recall.judge.review import run_review

pytestmark = pytest.mark.usefixtures("no_outside_network")

NOW = datetime(2026, 12, 29, tzinfo=UTC)
MODELS = ("--model-a", "gemini-3.6-flash", "--model-b", "gpt-6.1-terra")
QUIET = ("--stability-items", "0", "--temperature-a", "none", "--temperature-b", "none")


@dataclass
class Providers:
    """Both model endpoints, in memory: every item is answered ``irrelevant``."""

    output_tokens: int = 50
    seen: list[dict[str, Any]] = field(default_factory=list)
    stop_after: int | None = None

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.seen.append(body)
        if self.stop_after is not None and len(self.seen) > self.stop_after:
            raise KeyboardInterrupt
        prompt = body["messages"][0]["content"]
        ids = [
            line[1:-1]
            for line in prompt.split("\n")
            if line.startswith("[i") and line.endswith("]")
        ]
        rows = [
            {"id": i, "label": "irrelevant", "confidence": "high", "reason": "fake"}
            for i in ids
        ]
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({"items": rows})}}],
                "usage": {
                    "prompt_tokens": len(prompt) // 4,
                    "completion_tokens": self.output_tokens,
                },
            },
        )


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    made = Harness(tmp_path, cases=make_cases(60), terminal=False)
    made.answers = []
    return made


@pytest.fixture
def providers(monkeypatch: pytest.MonkeyPatch) -> Providers:
    made = Providers()
    real = cli.build_classifiers

    def build(keys: Any, args: Any, client: Any, meter: Any = None) -> Any:
        fake = httpx.AsyncClient(transport=httpx.MockTransport(made))
        return real(keys, args, fake, meter)

    monkeypatch.setattr(cli, "build_classifiers", build)
    return made


def plan(harness: Harness, capsys: pytest.CaptureFixture[str], *flags: str) -> Any:
    capsys.readouterr()
    code = harness.run(*MODELS, *QUIET, *flags, "--plan-json", classifiers=None)
    assert code == EXIT_OK
    return json.loads(capsys.readouterr().out)


def approved(plan_: Any, usd: float) -> tuple[str, ...]:
    return (
        "--approval", "console", "--approved-usd", str(usd),
        "--approved-plan", plan_["fingerprint"], "--approved-by", "run-console",
    )  # fmt: skip


def start(harness: Harness, *flags: str) -> int:
    return harness.run(*MODELS, *QUIET, *flags, classifiers=None)


# --- the plan -------------------------------------------------------------------------


def test_the_plan_needs_no_keys_and_sends_and_writes_nothing(
    harness: Harness, providers: Providers, capsys: pytest.CaptureFixture[str]
) -> None:
    harness.env = {}
    before = sorted(harness.tmp.rglob("*"))
    found = plan(harness, capsys)
    assert sorted(harness.tmp.rglob("*")) == before
    assert providers.seen == [] and harness.web.log == []
    assert found["expected_usd"] > 0 and found["unknown_cost_reason"] is None
    assert [m["model"] for m in found["models"]] == [MODELS[1], MODELS[3]]
    assert found["models"][0]["role"] == "judge_a"
    assert len(found["fingerprint"]) == 64


def test_a_model_without_a_price_has_no_expected_cost_and_cannot_run(
    harness: Harness, providers: Providers, capsys: pytest.CaptureFixture[str]
) -> None:
    found = plan(harness, capsys, "--model-b", "other")
    assert found["expected_usd"] is None and "other" in found["unknown_cost_reason"]
    with pytest.raises(Precondition, match="no price for other"):
        start(harness, "--model-b", "other", *approved(found, 5))
    assert providers.seen == []


def test_the_fingerprint_changes_with_a_setting_and_not_with_the_page_cache(
    harness: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    first = plan(harness, capsys)["fingerprint"]
    assert plan(harness, capsys)["fingerprint"] == first
    assert plan(harness, capsys, "--batch-items", "7")["fingerprint"] != first
    assert plan(harness, capsys, "--trial")["fingerprint"] != first


# --- approval -------------------------------------------------------------------------


def test_a_run_the_console_approved_needs_no_terminal_and_records_its_cost(
    harness: Harness, providers: Providers, capsys: pytest.CaptureFixture[str]
) -> None:
    found = plan(harness, capsys)
    code = start(harness, *approved(found, 5), "--run-id", "judge_20261229-130000-r7")
    assert code == EXIT_OK and harness.run_dir.name == "judge_20261229-130000-r7"
    report = read_report(harness.run_dir / "report.json")
    assert report.cost_usd is not None and 0 < report.cost_usd < found["expected_usd"]
    saved = json.loads((harness.run_dir / "plan.json").read_text(encoding="utf-8"))
    assert saved["approved_by"] == "run-console" and saved["approved_usd"] == 5
    said = capsys.readouterr()
    assert said.out.splitlines()[-1].startswith("judges: scored=60 no_verdict=0 ")
    assert " target=missed cost_usd=0." in said.out.splitlines()[-1]
    assert "cost: spent_usd=" in said.err and "approved_usd=5.000000" in said.err
    assert SECRET_A not in said.err + said.out and SECRET_B not in said.err + said.out


def test_a_plan_that_is_not_the_approved_one_sends_nothing(
    harness: Harness, providers: Providers, capsys: pytest.CaptureFixture[str]
) -> None:
    found = plan(harness, capsys)
    with pytest.raises(NotApproved, match="not the approved ones"):
        start(harness, "--batch-items", "7", *approved(found, 5))
    assert providers.seen == [] and not (harness.tmp / "results").exists()


@pytest.mark.parametrize(
    "flags",
    [
        ("--approval", "console"),
        ("--approval", "console", "--approved-usd", "5", "--approved-by", "x"),
        ("--approved-usd", "5"),
        ("--run-id", "../../elsewhere"),
        ("--run-id", "trial_20261229-130000"),
        ("--trial", "--pages-only"),
    ],
)
def test_flags_that_do_not_fit_together_are_a_usage_error(
    harness: Harness, providers: Providers, flags: tuple[str, ...]
) -> None:
    with pytest.raises(UsageProblem):
        start(harness, *flags)
    assert providers.seen == []


@pytest.mark.parametrize("amount", ["10000", "-1", "nan", "inf", "ten"])
def test_an_amount_that_is_not_money_is_a_usage_error(amount: str) -> None:
    with pytest.raises(SystemExit) as stopped:
        arguments("--approved-usd", amount)
    assert stopped.value.code == EXIT_USAGE


# --- the limit ------------------------------------------------------------------------


def test_a_run_stops_at_the_amount_keeps_its_work_and_can_be_resumed(
    harness: Harness, providers: Providers, capsys: pytest.CaptureFixture[str]
) -> None:
    small = ("--batch-items", "5")
    found = plan(harness, capsys, *small)
    providers.output_tokens = 20_000
    assert start(harness, *small, *approved(found, 1.5)) == EXIT_LIMIT
    said = capsys.readouterr()
    assert "stopped at the approved amount" in said.err.splitlines()[-1]
    report = read_report(harness.run_dir / "report.json")
    assert report.cost_usd is not None and 0 < report.cost_usd <= 1.5
    assert not report.passed
    reasons = {
        json.loads(line)["reason"]
        for line in (harness.run_dir / "verdicts.jsonl").read_text().splitlines()
    }
    assert "budget_not_tried" in reasons

    left = plan(harness, capsys, *small, "--resume", str(harness.run_dir))
    assert 0 < left["expected_usd"] < found["expected_usd"]
    assert any("already cost" in note for note in left["notes"])
    providers.output_tokens = 50
    resume = ("--resume", str(harness.run_dir))
    assert start(harness, *small, *resume, *approved(left, 9)) == EXIT_OK


def test_an_amount_too_small_for_the_first_request_sends_nothing(
    harness: Harness, providers: Providers, capsys: pytest.CaptureFixture[str]
) -> None:
    assert start(harness, *approved(plan(harness, capsys), 0.01)) == EXIT_LIMIT
    assert providers.seen == [] and harness.web.log == []


# --- the test run ---------------------------------------------------------------------


def test_a_test_run_is_small_and_never_counts(
    harness: Harness, providers: Providers, capsys: pytest.CaptureFixture[str]
) -> None:
    def shown() -> Any:
        capsys.readouterr()
        args = main.__globals__["parser"]().parse_args(
            ["eval", "judge", "review", "--dumps", str(harness.dumps)]
        )
        run_review(args, {}, NOW, results_root=harness.tmp / "results")
        return json.loads(capsys.readouterr().out)

    before = shown()
    whole, small = plan(harness, capsys), plan(harness, capsys, "--trial")
    assert small["expected_usd"] < whole["expected_usd"]
    assert any("test run" in note for note in small["notes"])

    assert start(harness, "--trial", *approved(small, 5)) == EXIT_OK
    said = capsys.readouterr().out
    assert "TEST RUN" in said and "target=test" in said and "PASSED" not in said
    assert harness.run_dir.name.startswith("trial_")
    report = read_report(harness.run_dir / "report.json")
    assert report.items.per_label == {"exam_file": 10, "hub": 10, "irrelevant": 10}
    assert not report.passed and report.stability.selected == 0
    assert any("test run" in check for check in report.failed_checks)
    assert "test run" in (harness.run_dir / "report.md").read_text().splitlines()[0]
    assert shown() == before


def test_a_test_run_and_a_benchmark_cannot_be_mixed(harness: Harness) -> None:
    folder = harness.tmp / "results" / "trial_20261229-130000"
    folder.mkdir(parents=True)
    with pytest.raises(UsageProblem, match="cannot be mixed"):
        start(harness, "--resume", str(folder))


# --- the commands ---------------------------------------------------------------------


def test_the_models_command_lists_what_has_a_price(
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = main.__globals__["parser"]().parse_args(["eval", "judge", "models"])
    assert handle_judge(args, {}, NOW) == EXIT_OK
    found = json.loads(capsys.readouterr().out)
    assert MODELS[1] in found["a"] and MODELS[3] in found["b"]


def test_a_stop_signal_ends_a_run_like_ctrl_c(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def runs(*_: Any) -> int:
        threading.Timer(0.05, signal.raise_signal, [signal.SIGTERM]).start()
        threading.Event().wait(5)
        return EXIT_OK

    monkeypatch.setattr(cli, "run_benchmark", runs)
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(KeyboardInterrupt):
        handle_judge(arguments(), {}, NOW)
    assert signal.getsignal(signal.SIGTERM) == before


def test_the_exit_codes_stay_apart() -> None:
    codes = {EXIT_OK, EXIT_USAGE, EXIT_NOT_APPROVED, EXIT_LIMIT, EXIT_PRECONDITION}
    assert codes == {0, 2, 3, 6, 7}
