"""``crawler eval judge benchmark``, end to end on a small recorded world (spec 007)."""

from __future__ import annotations

import argparse
import io
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from crawler_fakes import ReplayWeb
from judge_fixtures import (
    KEY_ENV,
    SECRET_A,
    SECRET_B,
    Case,
    FakeClassifier,
    html,
    no_outside_network,  # noqa: F401
    overloaded,
    prose,
    serving,
    status_error,
    world_tree,
)
from recall_fixtures import sync

from crawler.cli import main
from crawler.consent import Consent
from crawler.evals.recall.cli import (
    EXIT_FAILED,
    EXIT_NOT_APPROVED,
    EXIT_OK,
    EXIT_USAGE,
    NotApproved,
    Precondition,
    UsageProblem,
)
from crawler.evals.recall.judge import classify, pages
from crawler.evals.recall.judge.benchmark import read_report
from crawler.evals.recall.judge.classify import ClassifierName
from crawler.evals.recall.judge.cli import build_classifiers, run_benchmark
from crawler.evals.recall.judge.items import DEFINITIONS_PATH

pytestmark = pytest.mark.usefixtures("no_outside_network")

NOW = datetime(2026, 12, 21, 9, 30, 0, tzinfo=UTC)
FIXTURE_DEFINITIONS = Path(__file__).parent / "fixtures" / "definitions_ok.yaml"
UNCONFIRMED_DEFINITIONS = (
    Path(__file__).parent / "fixtures" / "definitions_unconfirmed.yaml"
)
LABELS = ("exam_file", "hub", "irrelevant")
HOSTS = 5
COUNT = 30


def make_cases(count: int = COUNT) -> list[Case]:
    return [
        Case(
            "sat",
            f"https://site{n % HOSTS}.example/sat/page{n:03d}",
            LABELS[n % 3],  # type: ignore[arg-type]
            "irrelevant",
            f"title {n}",
        )
        for n in range(count)
    ]


def make_web(cases: list[Case]) -> ReplayWeb:
    web = ReplayWeb()
    for case in cases:
        web.add(case.url, html(case.title, prose()))
    return web


def right(cases: list[Case]) -> dict[str, tuple[str, str]]:
    return {c.url: (c.reference, "high") for c in cases}


def arguments(*flags: str) -> argparse.Namespace:
    """The parsed ``judge benchmark`` flags. Fetching is fast: tests never sleep."""
    top = main.__globals__["parser"]()
    return top.parse_args(
        [
            "eval", "judge", "benchmark",
            "--model-a", "model-a", "--model-b", "model-b",
            "--fetch-rate", "1000",
            *flags,
        ]
    )  # fmt: skip


@dataclass
class Harness:
    tmp: Path
    cases: list[Case] = field(default_factory=make_cases)
    answers: list[str] = field(default_factory=lambda: ["y"])
    prompts: list[str] = field(default_factory=list)
    terminal: bool = True
    env: dict[str, str] = field(default_factory=lambda: dict(KEY_ENV))
    definitions: Path = FIXTURE_DEFINITIONS

    def __post_init__(self) -> None:
        self.dumps = world_tree(self.tmp / "dumps", self.cases)
        self.web = make_web(self.cases)
        self.fakes: dict[ClassifierName, FakeClassifier] = {
            "a": FakeClassifier("a", "model-a", right(self.cases)),
            "b": FakeClassifier("b", "model-b", right(self.cases)),
        }

    def ask(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else ""

    def run(self, *flags: str, **over: object) -> int:
        args = arguments("--dumps", str(self.dumps), *flags)
        consent = Consent(frozenset(f"site{i}.example" for i in range(HOSTS)))
        options: dict[str, object] = {
            "definitions_path": self.definitions,
            "ask": self.ask,
            "interactive": lambda: self.terminal,
            "classifiers": self.fakes,
            "open_safe": lambda: serving(self.web),
            "results_root": self.tmp / "results",
            "pages_dir": self.tmp / "pages",
            "consent": consent,
        }
        options.update(over)
        return run_benchmark(args, self.env, NOW, **options)  # type: ignore[arg-type]

    @property
    def run_dir(self) -> Path:
        [directory] = (self.tmp / "results").iterdir()
        return directory

    @property
    def model_requests(self) -> int:
        return sum(f.asked for f in self.fakes.values())

    @property
    def labels_bytes(self) -> bytes:
        return (self.dumps / "labels.yaml").read_bytes()


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


# --- a whole run ----------------------------------------------------------------------


def test_a_run_writes_the_report_and_the_run_files(harness: Harness) -> None:
    assert harness.run("--stability-items", "6") == EXIT_OK
    for name in (
        "report.json",
        "report.md",
        "verdicts.jsonl",
        "requests.jsonl",
        "run.log",
        "plan.json",
    ):
        assert (harness.run_dir / name).is_file(), name
    report = read_report(harness.run_dir / "report.json")
    assert report.models == {"a": "model-a", "b": "model-b"}
    assert report.items.total == COUNT and report.items.per_label == {
        "exam_file": 10,
        "hub": 10,
        "irrelevant": 10,
    }
    plan = json.loads((harness.run_dir / "plan.json").read_text(encoding="utf-8"))
    assert plan["key_variables"] == ["GEMINI_API_KEY", "OPENAI_API_KEY"]
    assert plan["models"] == {"a": "model-a", "b": "model-b"}


def test_every_item_is_counted_once_as_agree_disagree_no_verdict_or_left_out(
    harness: Harness,
) -> None:
    # Spoil the run: a is wrong on some, silent on others; b times out on a batch.
    wrong = harness.cases[:4]
    harness.fakes["a"].script = {
        **right(harness.cases),
        **{
            c.url: ("hub" if c.reference != "hub" else "irrelevant", "high")
            for c in wrong
        },
    }
    harness.fakes["b"].steps = [classify_timeout()]
    assert harness.run("--stability-items", "0", "--batch-items", "10") == EXIT_OK
    report = read_report(harness.run_dir / "report.json")
    on_file = COUNT
    assert (
        report.items.total
        + sum(report.items.left_out.values())
        + report.items.unrecorded
        == on_file
    )
    for name in ("a", "b"):
        s = report.per_classifier[name]
        agree = sum(s.confusion[label][label] for label in LABELS)
        disagree = sum(sum(row.values()) for row in s.confusion.values()) - agree
        assert agree + disagree == s.compared
        assert s.compared + sum(s.no_verdict.values()) == report.items.total
    assert report.per_classifier["a"].agreement.k == COUNT - 4
    assert sum(report.per_classifier["b"].no_verdict.values()) == 10
    assert report.per_classifier["b"].no_verdict == {"timeout": 10}


def classify_timeout() -> Exception:
    from judge_fixtures import timed_out

    return timed_out()


def test_the_labels_file_is_byte_identical_after_a_run(harness: Harness) -> None:
    before = {
        p.relative_to(harness.dumps): p.read_bytes()
        for p in harness.dumps.rglob("*")
        if p.is_file()
    }
    harness.run("--stability-items", "6")
    after = {
        p.relative_to(harness.dumps): p.read_bytes()
        for p in harness.dumps.rglob("*")
        if p.is_file()
    }
    assert after == before  # labels.yaml, expected.yaml and every recording
    assert harness.labels_bytes == before[Path("labels.yaml")]


def test_progress_is_logged_to_the_console_and_to_run_log(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="crawler.evals"):
        harness.run("--stability-items", "0", "--batch-items", "10")
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "pages: starting" in text and "judge a: starting" in text
    assert "judge b: starting" in text
    log_file = (harness.run_dir / "run.log").read_text(encoding="utf-8")
    assert "judge a" in log_file and "pages" in log_file


def test_a_stability_pass_reruns_the_sampled_items_and_reports_change_rates(
    harness: Harness,
) -> None:
    assert harness.run("--stability-items", "6") == EXIT_OK
    report = read_report(harness.run_dir / "report.json")
    assert report.stability.selected == 6
    assert report.stability.per_label == {"exam_file": 2, "hub": 2, "irrelevant": 2}
    for name in ("a", "b"):
        assert report.stability.per_classifier[name].changed.n == 6
        assert report.stability.per_classifier[name].changed.k == 0
    rows = [
        json.loads(line)
        for line in (harness.run_dir / "verdicts.jsonl").read_text().splitlines()
    ]
    assert sum(r["pass_no"] == 2 for r in rows) == 12  # six items, two classifiers


def test_a_run_with_no_stability_items_says_none_were_rerun(harness: Harness) -> None:
    assert harness.run("--stability-items", "0") == EXIT_OK
    assert "No items were re-run." in (harness.run_dir / "report.md").read_text()


def test_keys_never_reach_a_file_or_the_output(
    harness: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    harness.run("--stability-items", "6")
    seen = capsys.readouterr()
    assert SECRET_A not in seen.out + seen.err and SECRET_B not in seen.out + seen.err
    for path in harness.tmp.rglob("*"):
        if path.is_file() and path.suffix in {
            ".json",
            ".jsonl",
            ".md",
            ".log",
            ".yaml",
        }:
            text = path.read_text(encoding="utf-8")
            assert SECRET_A not in text and SECRET_B not in text, path


# --- before any request ---------------------------------------------------------------


def nothing_sent(harness: Harness) -> None:
    assert harness.model_requests == 0 and harness.web.log == []


def test_the_plan_is_printed_and_approval_asked_before_anything_is_sent(
    harness: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    harness.answers = ["n"]
    with pytest.raises(NotApproved):
        harness.run()
    out = capsys.readouterr().out
    assert "model-a" in out and "model-b" in out
    assert "generativelanguage.googleapis.com" in out and "api.openai.com" in out
    assert "GEMINI_API_KEY" in out and "OPENAI_API_KEY" in out
    assert SECRET_A not in out and SECRET_B not in out
    assert f"items scored: {COUNT}" in out and "requests per classifier" in out
    assert harness.prompts == ["Approve this spend? [y/N] "]
    nothing_sent(harness)


def test_no_terminal_means_no_approval_and_nothing_is_sent(harness: Harness) -> None:
    harness.terminal = False
    with pytest.raises(NotApproved, match="person at the terminal"):
        harness.run()
    assert harness.prompts == []
    nothing_sent(harness)


def test_through_the_command_no_terminal_exits_three_with_nothing_sent(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    code = main(
        [
            "eval", "judge", "benchmark", "--dumps", str(harness.dumps),
            "--model-a", "m-a", "--model-b", "m-b",
        ],
        env=dict(KEY_ENV),
        now=lambda: NOW,
    )  # fmt: skip
    # The repo's own definitions are confirmed, so the run gets as far as asking.
    assert code == EXIT_NOT_APPROVED
    seen = capsys.readouterr()
    assert "Judge benchmark plan" in seen.out
    assert "person at the terminal" in seen.err


def test_a_missing_key_refuses_by_name_and_sends_nothing(
    harness: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    harness.env = {"GEMINI_API_KEY": SECRET_A}
    with pytest.raises(Precondition, match="OPENAI_API_KEY"):
        harness.run()
    seen = capsys.readouterr()
    assert SECRET_A not in seen.out + seen.err
    nothing_sent(harness)
    assert harness.prompts == []  # refused before asking for approval


def test_unconfirmed_definitions_refuse_a_model_run_and_send_nothing(
    harness: Harness,
) -> None:
    harness.definitions = UNCONFIRMED_DEFINITIONS
    with pytest.raises(Precondition, match="has not confirmed"):
        harness.run()
    nothing_sent(harness)
    assert harness.prompts == []


def test_bad_options_are_a_usage_problem_not_a_crash(harness: Harness) -> None:
    for flags in (
        ("--fetch-rate", "0"),
        ("--stability-items", "-1"),
        ("--stability-items", "10"),
        ("--high-target", "1.5"),
        ("--fetch-hosts", "0"),
    ):
        with pytest.raises(UsageProblem):
            harness.run(*flags)
    nothing_sent(harness)


def test_both_models_are_required_for_a_model_run() -> None:
    top = main.__globals__["parser"]()
    args = top.parse_args(["eval", "judge", "benchmark"])
    with pytest.raises(UsageProblem, match="--model-a and --model-b"):
        run_benchmark(args, {}, NOW)
    assert main(["eval", "judge", "benchmark"], env={}, now=lambda: NOW) == EXIT_USAGE


def test_the_parser_defaults_equal_the_constants_they_repeat() -> None:
    args = main.__globals__["parser"]().parse_args(["eval", "judge", "benchmark"])
    assert args.batch_tokens == classify.BATCH_TOKENS
    assert args.batch_items == classify.BATCH_ITEMS
    assert args.excerpt_chars == classify.EXCERPT_CHARS
    assert args.fetch_rate == pages.FETCH_RATE and args.fetch_hosts == pages.FETCH_HOSTS
    assert (args.high_target, args.recall_floor, args.stability_items) == (
        0.95,
        0.9,
        120,
    )
    assert (args.temperature_a, args.temperature_b, args.timeout) == (0.0, 0.0, 120.0)
    none = main.__globals__["parser"]().parse_args(
        ["eval", "judge", "benchmark", "--temperature-a", "none"]
    )
    assert none.temperature_a is None


# --- overload, stop and resume --------------------------------------------------------


def test_three_overloaded_batches_in_a_row_stop_the_run_and_resume_sends_only_the_rest(
    harness: Harness,
) -> None:
    flags = ("--stability-items", "0", "--batch-items", "5")
    harness.fakes["a"].steps = [None, overloaded(), overloaded(), overloaded()]
    assert harness.run(*flags) == EXIT_FAILED
    first = harness.fakes["a"]
    assert first.asked == 4  # one good batch, three overloaded, two never tried
    report = read_report(harness.run_dir / "report.json")
    assert not report.passed and any("incomplete" in x for x in report.failed_checks)
    # Resume with a healthy classifier: only the 25 unanswered items, in 5 batches.
    harness.fakes["a"] = FakeClassifier("a", "model-a", right(harness.cases))
    harness.fakes["b"] = FakeClassifier("b", "model-b", right(harness.cases))
    harness.answers = ["y"]
    assert harness.run(*flags, "--resume", str(harness.run_dir)) == EXIT_OK
    assert harness.fakes["a"].asked == 5
    assert harness.fakes["b"].asked == 0  # b answered all 30 items the first time
    report = read_report(harness.run_dir / "report.json")
    assert report.per_classifier["a"].compared == COUNT and report.passed in (
        True,
        False,
    )
    assert not any("incomplete" in x for x in report.failed_checks)


def test_one_provider_overloaded_stops_only_that_classifier(harness: Harness) -> None:
    flags = ("--stability-items", "0", "--batch-items", "5")
    harness.fakes["a"].steps = [overloaded()] * 10
    assert harness.run(*flags) == EXIT_FAILED
    assert harness.fakes["a"].asked == 3 and harness.fakes["b"].asked == 6
    report = read_report(harness.run_dir / "report.json")
    assert report.per_classifier["b"].compared == COUNT
    assert report.per_classifier["a"].compared == 0
    assert sum(report.per_classifier["a"].no_verdict.values()) == COUNT
    # Resume: a is repeated for its 30 items only; b makes no request.
    harness.fakes = {
        "a": FakeClassifier("a", "model-a", right(harness.cases)),
        "b": FakeClassifier("b", "model-b", right(harness.cases)),
    }
    harness.answers = ["y"]
    assert harness.run(*flags, "--resume", str(harness.run_dir)) == EXIT_OK
    assert harness.fakes["a"].asked == 6 and harness.fakes["b"].asked == 0


def test_an_interrupt_exits_130_and_keeps_finished_batches(
    harness: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    harness.fakes["a"].steps = [None, KeyboardInterrupt()]  # type: ignore[list-item]
    code = harness.run("--stability-items", "0", "--batch-items", "5")
    assert code == 130
    assert "--resume" in capsys.readouterr().err
    assert (harness.run_dir / "verdicts.jsonl").is_file()


# --- pages only -----------------------------------------------------------------------


def test_pages_only_prints_totals_asks_and_sends_nothing_to_a_model(
    harness: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness.run("--pages-only") == EXIT_OK
    out = capsys.readouterr().out
    assert f"{COUNT} page requests to {HOSTS} hosts" in out
    assert harness.prompts == [
        f"Proceed with {COUNT} page requests to {HOSTS} hosts? [y/N] "
    ]
    assert harness.model_requests == 0
    assert len([u for u in harness.web.log if "/sat/page" in u]) == COUNT
    assert "read 30" in out and "30 URLs" in out
    summary = json.loads(
        next((harness.tmp / "results").glob("pages_*/pages-summary.json")).read_text()
    )
    assert summary == {"read": COUNT}


def test_pages_only_without_a_terminal_fetches_nothing(harness: Harness) -> None:
    harness.terminal = False
    with pytest.raises(NotApproved):
        harness.run("--pages-only")
    assert harness.web.log == [] and harness.model_requests == 0


def test_pages_only_declined_fetches_nothing(harness: Harness) -> None:
    harness.answers = ["no"]
    with pytest.raises(NotApproved, match="not approved"):
        harness.run("--pages-only")
    assert harness.web.log == []


def test_a_second_pages_only_run_fetches_nothing_new(
    harness: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    harness.run("--pages-only")
    seen = list(harness.web.log)
    capsys.readouterr()
    harness.prompts.clear()
    assert harness.run("--pages-only") == EXIT_OK
    assert harness.web.log == seen
    assert harness.prompts == []  # nothing to contact, so nothing to ask
    assert "0 page requests to 0 hosts" in capsys.readouterr().out


def test_pages_only_needs_no_keys_and_no_confirmed_definitions(
    harness: Harness,
) -> None:
    harness.env = {}
    harness.definitions = DEFINITIONS_PATH
    assert harness.run("--pages-only") == EXIT_OK


def test_pages_fetched_once_serve_the_model_run_too(harness: Harness) -> None:
    harness.run("--pages-only")
    seen = list(harness.web.log)
    harness.answers = ["y"]
    assert harness.run("--stability-items", "0") == EXIT_OK
    assert harness.web.log == seen  # the benchmark read the cache, not the sites


# --- the test request before any page (run-failures-plan.md, step 2) ------------------


def request_log(harness: Harness) -> list[dict]:
    text = (harness.run_dir / "requests.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def test_a_billing_error_ends_the_run_before_any_page_or_item(harness: Harness) -> None:
    harness.fakes["b"].probe_steps = [status_error(402)]
    with pytest.raises(Precondition) as raised:
        harness.run()
    said = str(raised.value)
    assert "openai: no API credit (HTTP 402); add credit, then run again" in said
    assert "No page was read and no item was sent" in said
    nothing_sent(harness)
    assert harness.fakes["a"].probes == 1  # both are tested, to show every problem
    assert [r["batch_id"] for r in request_log(harness)] == ["preflight"] * 2


def test_a_wrong_model_name_on_both_is_reported_for_both(harness: Harness) -> None:
    for name in ("a", "b"):
        harness.fakes[name].probe_steps = [status_error(404)]
    with pytest.raises(Precondition) as raised:
        harness.run()
    said = str(raised.value)
    assert "gemini: model-a refused the request (HTTP 404)" in said
    assert "openai: model-b refused the request (HTTP 404)" in said
    nothing_sent(harness)


@pytest.mark.parametrize("failure", [overloaded(), classify_timeout()])
def test_an_overload_or_timeout_on_the_test_request_does_not_end_the_run(
    harness: Harness, failure: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    harness.fakes["a"].probe_steps = [failure]
    with caplog.at_level(logging.WARNING, logger="crawler.evals"):
        assert harness.run("--stability-items", "0") == EXIT_OK
    assert any("test request failed" in r.getMessage() for r in caplog.records)
    first = request_log(harness)[0]
    assert first["batch_id"] == "preflight" and first["items"] == 0
    assert harness.fakes["a"].asked == 1


def test_the_plan_names_the_test_request_and_none_is_sent_without_approval(
    harness: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    harness.answers = ["n"]
    with pytest.raises(NotApproved):
        harness.run()
    assert "plus 1 test request each" in capsys.readouterr().out
    assert [f.probes for f in harness.fakes.values()] == [0, 0]


def test_a_resumed_report_keeps_the_id_of_its_run(harness: Harness) -> None:
    flags = ("--stability-items", "0")
    harness.run(*flags)
    kept = harness.tmp / "results" / "judge_kept"
    harness.run_dir.rename(kept)
    harness.answers = ["y"]
    assert harness.run(*flags, "--resume", str(kept)) == EXIT_OK
    report = json.loads((kept / "report.json").read_text())
    assert report["run_id"] == "judge_kept"


def test_a_second_run_started_in_the_same_second_is_refused(harness: Harness) -> None:
    harness.run("--stability-items", "0")
    asked = harness.model_requests
    harness.answers = ["y"]
    with pytest.raises(Precondition, match="already exists"):
        harness.run("--stability-items", "0")
    assert harness.model_requests == asked


def test_a_resume_with_nothing_left_sends_no_test_request(harness: Harness) -> None:
    assert harness.run("--stability-items", "6") == EXIT_OK
    harness.answers = ["y"]
    assert harness.run("--stability-items", "6", "--resume", str(harness.run_dir)) == 0
    assert [f.probes for f in harness.fakes.values()] == [1, 1]


# --- a resume keeps each model's set-up once it has answers ---------------------------


def stopped_half_way(harness: Harness, *, a_answers: int = 1) -> tuple[str, ...]:
    """``b`` answers everything and ``a`` only ``a_answers`` batches before it stops.

    Returns the flags that resume it.
    """
    flags = ("--stability-items", "0", "--batch-items", "5")
    harness.fakes["a"].steps = [*[None] * a_answers, *[overloaded()] * 3]
    assert harness.run(*flags) == EXIT_FAILED
    harness.answers = ["y"]
    return (*flags, "--resume", str(harness.run_dir))


def test_a_resume_after_the_definitions_changed_is_refused_and_sends_nothing(
    harness: Harness, tmp_path: Path
) -> None:
    resume = stopped_half_way(harness)
    changed = tmp_path / "definitions_changed.yaml"
    text = harness.definitions.read_text(encoding="utf-8")
    text = text.replace("rules:\n", "rules:\n  - One more rule.\n")
    changed.write_text(text, "utf-8")
    harness.definitions = changed
    asked = harness.model_requests
    with pytest.raises(Precondition, match="label definitions"):
        harness.run(*resume)
    assert harness.model_requests == asked


def test_the_report_says_that_a_rule_changed_after_results(
    harness: Harness, tmp_path: Path
) -> None:
    noted = tmp_path / "definitions_noted.yaml"
    text = harness.definitions.read_text(encoding="utf-8")
    noted.write_text(f"{text}\nchanged_after_results: A rule moved later.\n", "utf-8")
    harness.definitions = noted
    harness.run("--stability-items", "0")
    report = (harness.run_dir / "report.md").read_text(encoding="utf-8")
    assert "- A rule moved later." in report
    assert "instructions" in report


@pytest.mark.parametrize(
    ("changed", "named"),
    [
        (("--model-a", "other"), "--model-a was model-a, now other"),
        (("--model-b", "other"), "--model-b was model-b, now other"),
        (("--temperature-a", "none"), "--temperature-a was 0.0, now not sent"),
        (("--temperature-b", "1"), "--temperature-b was 0.0, now 1.0"),
        (("--excerpt-chars", "500"), "--excerpt-chars was 2000, now 500"),
    ],
)
def test_a_resume_with_another_set_up_is_refused_and_sends_nothing(
    harness: Harness, changed: tuple[str, str], named: str
) -> None:
    resume = stopped_half_way(harness)
    plan = (harness.run_dir / "plan.json").read_bytes()
    asked, probes = harness.model_requests, harness.fakes["a"].probes
    prompts, fetched = len(harness.prompts), list(harness.web.log)
    with pytest.raises(Precondition) as raised:
        harness.run(*resume, *changed)
    assert named in str(raised.value) and "Nothing was sent" in str(raised.value)
    assert (harness.run_dir / "plan.json").read_bytes() == plan
    assert (harness.model_requests, harness.fakes["a"].probes) == (asked, probes)
    assert len(harness.prompts) == prompts and harness.web.log == fetched


def test_a_model_with_no_answers_can_be_swapped_and_the_other_keeps_its_answers(
    harness: Harness,
) -> None:
    resume = stopped_half_way(harness, a_answers=0)
    harness.fakes = {
        "a": FakeClassifier("a", "model-c", right(harness.cases)),
        "b": FakeClassifier("b", "model-b", right(harness.cases)),
    }
    swapped = ("--model-a", "model-c", "--temperature-a", "none")
    assert harness.run(*resume, *swapped) == EXIT_OK
    assert harness.fakes["a"].asked == 6 and harness.fakes["b"].asked == 0
    report = read_report(harness.run_dir / "report.json")
    assert report.models == {"a": "model-c", "b": "model-b"}
    assert report.per_classifier["a"].compared == COUNT
    # model-c has the answers now, so the run keeps it.
    harness.answers = ["y"]
    with pytest.raises(Precondition, match="--model-a was model-c, now model-a"):
        harness.run(*resume)


def test_a_run_with_no_answers_can_be_resumed_with_another_model(
    harness: Harness,
) -> None:
    flags = ("--stability-items", "0", "--batch-items", "5")
    for name in ("a", "b"):
        harness.fakes[name].steps = [overloaded()] * 3
    assert harness.run(*flags) == EXIT_FAILED
    harness.answers = ["y"]
    resume = (*flags, "--resume", str(harness.run_dir), "--model-a", "model-c")
    assert harness.run(*resume) == EXIT_OK


def test_a_resume_that_cannot_check_the_set_up_is_refused(harness: Harness) -> None:
    resume = stopped_half_way(harness)
    (harness.run_dir / "plan.json").unlink()
    with pytest.raises(Precondition, match="cannot be checked"):
        harness.run(*resume)


# --- the priority tier (run-failures-plan.md, step 8) ---------------------------------


@pytest.mark.parametrize(
    ("flags", "tier"), [((), None), (("--service-tier-a", "priority"), "priority")]
)
@sync
async def test_the_tier_is_sent_only_when_asked_and_only_to_gemini(
    flags: tuple[str, ...], tier: str | None
) -> None:
    seen: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        built = build_classifiers(
            {"a": SECRET_A, "b": SECRET_B}, arguments(*flags), client
        )
        await built["a"].probe()
        await built["a"].ask("q")
        await built["b"].ask("q")
    gemini, gemini_again, openai = (json.loads(r.content) for r in seen)
    assert gemini.get("service_tier") == gemini_again.get("service_tier") == tier
    assert "service_tier" not in openai


def test_the_plan_and_the_settings_name_the_tier(
    harness: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    flags = ("--stability-items", "0", "--service-tier-a", "priority")
    assert harness.run(*flags) == EXIT_OK
    assert "priority tier (costs more" in capsys.readouterr().out
    plan = json.loads((harness.run_dir / "plan.json").read_text(encoding="utf-8"))
    assert plan["settings"]["service_tier_a"] == "priority"


def test_the_tier_is_standard_by_default_and_takes_no_other_value(
    harness: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness.run("--stability-items", "0") == EXIT_OK
    assert "priority" not in capsys.readouterr().out
    plan = json.loads((harness.run_dir / "plan.json").read_text(encoding="utf-8"))
    assert plan["settings"]["service_tier_a"] == "standard"
    with pytest.raises(SystemExit):
        arguments("--service-tier-a", "flex")
