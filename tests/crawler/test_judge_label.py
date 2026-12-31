"""``crawler eval judge label``, end to end on a small recorded world (spec 007)."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from judge_fixtures import (
    KEY_ENV,
    SECRET_A,
    SECRET_B,
    Case,
    FakeClassifier,
    no_outside_network,  # noqa: F401
    overloaded,
    serving,
)
from recall_fixtures import T0
from review_fixtures import GATE, judge_run, judged, later, tree
from test_judge_cli import (
    FIXTURE_DEFINITIONS,
    UNCONFIRMED_DEFINITIONS,
    make_cases,
    make_web,
    right,
)

from crawler.cli import main
from crawler.consent import Consent
from crawler.evals.recall.cli import (
    EXIT_ADVICE_ONLY,
    EXIT_FAILED,
    EXIT_OK,
    EXIT_USAGE,
    NotApproved,
    Precondition,
    UsageProblem,
)
from crawler.evals.recall.judge.benchmark import read_report, write_report
from crawler.evals.recall.judge.classify import (
    ClassifierName,
    instructions_fingerprint,
)
from crawler.evals.recall.judge.items import load_definitions
from crawler.evals.recall.judge.labelling import run_label
from crawler.evals.recall.judge.record import SpotRule, decide
from crawler.evals.recall.label import read_labels, write_labels
from crawler.evals.recall.recordings import HitLabel, load_tree

pytestmark = pytest.mark.usefixtures("no_outside_network")

NOW = later(30)
COUNT = 12
PERSONS = 3  # of the twelve items, the first three were confirmed by a person


def row(case: Case, *, confirmed: bool) -> HitLabel:
    return HitLabel(
        exam=case.exam,
        url=case.url,
        label=case.reference if confirmed else "irrelevant",
        suggested="irrelevant",
        confirmed=confirmed,
        confirmed_at=T0 if confirmed else None,
    )


def write_gate(
    results: Path, *, passed: bool = True, run_id: str = GATE, rules: str | None = None
) -> Path:
    """A benchmark's folder. Only the fields that the label command reads matter."""
    directory = judge_run(results, run_id, [], {})
    found = read_report(directory / "report.json")
    used = instructions_fingerprint(load_definitions(FIXTURE_DEFINITIONS))
    changes = {
        "passed": passed,
        "failed_checks": [] if passed else ["combined agreement 82.4% below 95%"],
        "settings": {"instructions": rules or used},
    }
    write_report(found.model_copy(update=changes), directory)
    return directory / "report.json"


@dataclass
class World:
    tmp: Path
    cases: list[Case] = field(default_factory=lambda: make_cases(COUNT))
    answers: list[str] = field(default_factory=lambda: ["y"])
    terminal: bool = True
    env: dict[str, str] = field(default_factory=lambda: dict(KEY_ENV))
    definitions: Path = FIXTURE_DEFINITIONS

    def __post_init__(self) -> None:
        self.results = self.tmp / "results"
        self.gate = write_gate(self.results)
        self.dumps = tree(
            self.tmp / "dumps",
            [row(c, confirmed=n < PERSONS) for n, c in enumerate(self.cases)],
        )
        self.web = make_web(self.cases)
        self.fresh_fakes()

    def fresh_fakes(self) -> None:
        self.fakes: dict[ClassifierName, FakeClassifier] = {
            "a": FakeClassifier("a", "model-a", right(self.cases)),
            "b": FakeClassifier("b", "model-b", right(self.cases)),
        }

    def run(self, *flags: str, ask: Callable[[str], str] | None = None) -> int:
        args = main.__globals__["parser"]().parse_args(
            [
                "eval", "judge", "label", "--gate", str(self.gate),
                "--model-a", "model-a", "--model-b", "model-b",
                "--fetch-rate", "1000", "--dumps", str(self.dumps), *flags,
            ]
        )  # fmt: skip
        return run_label(
            args,
            self.env,
            NOW,
            definitions_path=self.definitions,
            ask=ask or (lambda _: self.answers.pop(0)),
            interactive=lambda: self.terminal,
            classifiers=self.fakes,
            open_safe=lambda: serving(self.web),
            results_root=self.results,
            pages_dir=self.tmp / "pages",
            consent=Consent(),
        )

    @property
    def run_dir(self) -> Path:
        [directory] = self.results.glob("judge-label_*")
        return directory

    @property
    def summary(self) -> dict[str, Any]:
        return json.loads((self.run_dir / "labelling.json").read_text("utf-8"))

    @property
    def labels(self) -> dict[str, HitLabel]:
        return {label.url: label for label in read_labels(self.dumps)}

    @property
    def by_judge(self) -> list[HitLabel]:
        return [x for x in self.labels.values() if x.source == "judge"]

    def files(self) -> dict[Path, bytes]:
        found = (p for p in self.dumps.rglob("*") if p.is_file() and p.name != ".lock")
        return {p.relative_to(self.dumps): p.read_bytes() for p in found}

    def nothing_sent(self) -> bool:
        return not self.web.log and not any(f.asked for f in self.fakes.values())


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


# --- what is recorded -----------------------------------------------------------------


def test_items_both_are_sure_of_become_judge_labels_with_their_origin(
    world: World,
) -> None:
    before = world.labels
    assert world.run() == EXIT_OK
    after = world.labels
    for case in world.cases[:PERSONS]:
        assert after[case.url] == before[case.url]  # a person's label is never touched
    for case in world.cases[PERSONS:]:
        label = after[case.url]
        assert (label.label, label.confirmed, label.source) == (
            case.reference,
            True,
            "judge",
        )
        origin = label.judge
        assert origin is not None
        assert (origin.models.a, origin.models.b) == ("model-a", "model-b")
        assert (origin.labels.a, origin.labels.b) == (case.reference, case.reference)
        assert (origin.confidence.a, origin.confidence.b) == ("high", "high")
        assert (origin.measured_on.a, origin.measured_on.b) == ("model-a", "model-b")
        assert origin.gate_run_id == GATE and origin.carry_over == "any"
        assert origin.run_id == world.run_dir.name and origin.recorded_at == NOW
    assert world.summary["recorded"] == COUNT - PERSONS
    load_tree(world.dumps)  # the manifest matches what was written


def test_only_the_labels_file_and_its_manifest_change(world: World) -> None:
    before = world.files()
    world.run()
    after = world.files()
    changed = {str(p) for p in after if after[p] != before.get(p)}
    assert changed == {"labels.yaml", "MANIFEST.json"}


def test_only_unconfirmed_items_are_sent(world: World) -> None:
    world.run()
    assert {v["url"] for v in verdicts(world)} == {c.url for c in world.cases[PERSONS:]}


def verdicts(world: World) -> list[dict[str, str]]:
    text = (world.run_dir / "verdicts.jsonl").read_text("utf-8")
    return [json.loads(line) for line in text.splitlines()]


def test_what_they_are_not_both_sure_of_stays_unconfirmed(world: World) -> None:
    unsure, apart, silent = (c.url for c in world.cases[PERSONS : PERSONS + 3])
    says_a, says_b = right(world.cases), right(world.cases)
    says_a[unsure] = (world.cases[PERSONS].reference, "low")
    other = "hub" if world.cases[PERSONS + 1].reference != "hub" else "irrelevant"
    says_a[apart] = (other, "high")
    says_b[silent] = ("not a label", "high")
    world.fakes["a"].script, world.fakes["b"].script = says_a, says_b
    assert world.run() == EXIT_OK
    assert not any(world.labels[url].confirmed for url in (unsure, apart, silent))
    assert len(world.by_judge) == COUNT - PERSONS - 3
    assert sum(world.summary["queued"].values()) == 3


def test_a_label_a_person_confirmed_during_the_run_is_kept(world: World) -> None:
    url = world.cases[-1].url

    def confirm_meanwhile(_: str) -> str:
        labels = read_labels(world.dumps)
        write_labels(
            world.dumps,
            [
                row(world.cases[-1], confirmed=True).model_copy(update={"label": "hub"})
                if x.url == url
                else x
                for x in labels
            ],
        )
        return "y"

    assert world.run(ask=confirm_meanwhile) == EXIT_OK
    assert world.labels[url].label == "hub" and world.labels[url].judge is None


# --- when the judge may not record ----------------------------------------------------


def advice_only(world: World, *flags: str) -> str:
    """The run finishes and keeps its answers, but the labels stay as they were."""
    before = world.files()
    assert world.run(*flags) == EXIT_ADVICE_ONLY
    assert world.files() == before
    assert len(verdicts(world)) == 2 * (COUNT - PERSONS)
    return " ".join(world.summary["refusals"])


def test_a_failed_benchmark_records_nothing_and_names_the_check(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    write_gate(world.results, passed=False)
    assert "82.4% below 95%" in advice_only(world)
    plan = capsys.readouterr().out.split("Approve")[0]
    assert "recording: NOTHING" in plan  # said before the person approves the spend


def test_a_benchmark_under_other_label_rules_records_nothing(world: World) -> None:
    write_gate(world.results, rules="old")
    assert "other label rules" in advice_only(world)


def test_a_model_the_benchmark_did_not_measure_needs_carry_over(world: World) -> None:
    said = advice_only(world, "--carry-over", "exact", "--model-b", "model-c")
    assert "model-b" in said and "model-c" in said


def test_a_newer_passed_benchmark_replaces_the_one_given(world: World) -> None:
    write_gate(world.results, run_id="judge_20261228-100000")
    assert "judge_20261228-100000" in advice_only(world)


def test_the_stop_rule_records_nothing_until_a_new_benchmark(world: World) -> None:
    rule = SpotRule(rate=1.0, minimum=2)
    overturned = [
        decide(
            "spot_check",
            judged(c.url, gate=GATE),
            "irrelevant",
            prompt=None,
            rule=rule,
            now=T0,
        )
        for c in world.cases[:PERSONS]
    ]
    rest = [row(c, confirmed=False) for c in world.cases[PERSONS:]]
    write_labels(world.dumps, [*overturned, *rest])
    said = advice_only(world, "--spot-rate", "1.0", "--spot-min", "2")
    assert "new benchmark must pass" in said


# --- approval, options and resume -----------------------------------------------------


def test_nothing_is_sent_without_a_persons_yes(world: World) -> None:
    before = world.files()
    world.answers = ["n"]
    with pytest.raises(NotApproved):
        world.run()
    world.terminal = False
    with pytest.raises(NotApproved, match="person at the terminal"):
        world.run()
    assert world.nothing_sent() and world.files() == before


def test_a_missing_key_or_unconfirmed_rules_refuse_before_asking(world: World) -> None:
    world.env = {"GEMINI_API_KEY": SECRET_A}
    with pytest.raises(Precondition, match="OPENAI_API_KEY"):
        world.run()
    world.env = dict(KEY_ENV)
    world.definitions = UNCONFIRMED_DEFINITIONS
    with pytest.raises(Precondition, match="has not confirmed"):
        world.run()
    assert world.nothing_sent() and world.answers == ["y"]


def test_the_command_needs_a_gate_and_known_options(world: World) -> None:
    flags = ["eval", "judge", "label", "--model-a", "x", "--model-b", "y"]
    try:
        code = main(flags, env={}, now=lambda: NOW)
    except SystemExit as stop:  # argparse's own exit
        code = stop.code
    assert code == EXIT_USAGE
    for wrong in (("--exam", "nope"), ("--fetch-rate", "0"), ("--spot-rate", "2")):
        with pytest.raises(UsageProblem):
            world.run(*wrong)
    benchmark = world.results / GATE
    with pytest.raises(UsageProblem, match="cannot be mixed"):
        world.run("--resume", str(benchmark))
    assert world.nothing_sent()


def test_one_exam_only(world: World) -> None:
    assert world.run("--exam", "sat") == EXIT_OK
    assert len(world.by_judge) == COUNT - PERSONS


def test_a_stopped_run_is_resumed_for_the_rest_only(world: World) -> None:
    flags = ("--batch-items", "2")
    world.fakes["a"].steps = [None, overloaded(), overloaded(), overloaded()]
    assert world.run(*flags) == EXIT_FAILED
    first = len(world.by_judge)
    assert first == 2  # one batch had both answers
    world.fresh_fakes()
    world.answers = ["y"]
    assert world.run(*flags, "--resume", str(world.run_dir)) == EXIT_OK
    assert (world.fakes["a"].asked, world.fakes["b"].asked) == (4, 0)
    assert len(world.by_judge) == COUNT - PERSONS


def test_items_a_model_did_not_answer_are_named_with_the_way_to_ask_again(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.fakes["b"].steps = [overloaded()]
    assert world.run("--batch-items", "3") == EXIT_OK
    said = capsys.readouterr().out
    assert "3 items have no answer from one of them" in said and "--resume" in said
    assert len(world.by_judge) == COUNT - PERSONS - 3


def test_nothing_left_to_label_asks_and_sends_nothing(world: World) -> None:
    world.run()
    world.fresh_fakes()
    world.web.log.clear()
    assert world.run("--resume", str(world.run_dir)) == EXIT_OK
    assert world.nothing_sent()


def test_no_key_is_printed_or_kept(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.run()
    seen = capsys.readouterr()
    kept = "".join(p.read_text("utf-8") for p in world.run_dir.iterdir())
    for secret in (SECRET_A, SECRET_B):
        assert secret not in seen.out + seen.err + kept
