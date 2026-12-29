"""``crawler eval judge review``: the state the page shows, and its saves (US5)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
from judge_fixtures import no_outside_network  # noqa: F401
from recall_fixtures import label
from review_fixtures import GATE, item, judge_run, judged, later, link, said, tree

from crawler.cli import main, parser
from crawler.evals.recall.cli import EXIT_PRECONDITION, EXIT_USAGE
from crawler.evals.recall.judge.items import build_scored_set, load_definitions
from crawler.evals.recall.judge.record import SpotRule
from crawler.evals.recall.judge.review import prompted_before, run_review, spot_rule
from crawler.evals.recall.label import read_labels
from crawler.evals.recall.recordings import HitLabel, RecordingError, load_tree

pytestmark = pytest.mark.usefixtures("no_outside_network")


class Review:
    """The command on one tree, called as the console calls it."""

    def __init__(
        self,
        tmp: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        self.dumps, self.results = tmp / "dumps", tmp / "results"
        self._patch, self._capsys = monkeypatch, capsys

    def __call__(self, *flags: str) -> dict[str, Any]:
        args = parser().parse_args(
            ["eval", "judge", "review", "--dumps", str(self.dumps), *flags]
        )
        assert run_review(args, {}, later(5), results_root=self.results) == 0
        return json.loads(self._capsys.readouterr().out)

    def save(self, view: str, answers: dict[str, str], *flags: str) -> dict[str, Any]:
        shown = self(*flags)
        listed = view == "check_reference"
        payload = {
            "view": view,
            "labels_version": shown["labels_version"],
            "run_id": shown["check_reference"]["run_id"] if listed else None,
            "answers": [
                {"exam": "sat", "url": url, "label": value}
                for url, value in answers.items()
            ],
        }
        self._patch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
        return self("--save", *flags)


@pytest.fixture
def review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Review:
    return Review(tmp_path, monkeypatch, capsys)


def urls(rows: list[dict[str, Any]]) -> list[str]:
    return [row["url"] for row in rows]


# --- what is shown --------------------------------------------------------------------


def test_the_queue_says_why_each_item_waits(review: Review) -> None:
    withdrawn = HitLabel.model_validate({**dict(judged(link(5))), "unverified": True})
    waiting = [label("sat", link(n), "hub", confirmed=False) for n in range(5)]
    tree(review.dumps, [*waiting, withdrawn, label("sat", link(6), "hub")])
    judge_run(
        review.results,
        "judge-label_1",
        [
            said("a", link(0), "hub"),
            said("b", link(0), "irrelevant"),
            said("a", link(1), "hub", "low"),
            said("b", link(1), "hub"),
            said("a", link(2), "hub"),
            said("a", link(3), "hub"),
            said("b", link(3), "hub"),
        ],
    )

    state = review()

    assert {row["url"]: row["because"] for row in state["queue"]} == {
        link(0): "disagree",
        link(1): "low_confidence",
        link(2): "missing_verdict",
        link(3): "not_recorded",
        link(5): "unverified",
    }
    assert state["unjudged"] == 1  # item 4: no run has looked at it
    first = state["queue"][0]
    assert first["title"] == f"title {link(0)}" and first["method"] == "search:tavily"
    assert first["verdicts"]["b"] == {
        "model": "model-b",
        "label": "irrelevant",
        "confidence": "high",
        "reason": "b says irrelevant",
    }
    assert state["queue"][2]["verdicts"]["b"] is None
    assert state["queue"][4]["verdicts"]["a"]["reason"] == "a says so"


def test_the_newest_run_that_has_an_item_supplies_its_verdicts(review: Review) -> None:
    tree(review.dumps, [label("sat", link(n), "hub", confirmed=False) for n in (0, 1)])
    old = [said("a", link(0), "hub"), said("b", link(0), "irrelevant")]
    judge_run(review.results, "judge-label_1", old)
    judge_run(review.results, "judge-label_2", [said("a", link(0), "exam_file")])

    [row] = review()["queue"]

    assert row["verdicts"]["a"]["label"] == "exam_file"
    assert row["verdicts"]["b"] is None  # never mixed with an older run's answer


def test_an_empty_project_shows_empty_lists(review: Review) -> None:
    tree(review.dumps, [label("sat", link(0), "hub")])

    state = review()

    assert state["queue"] == state["recorded"] == state["spot_check"]["rows"] == []
    assert state["check_reference"] is state["report"] is None
    assert state["rules_changed"] is False


def test_the_report_comes_without_its_long_lists(review: Review) -> None:
    tree(review.dumps, [label("sat", link(0), "hub")])
    judge_run(review.results, GATE, benchmark_answers(1), {link(0): "hub"})

    state = review()

    assert state["report"]["run_id"] == GATE and state["report"]["passed"] is False
    assert not {"requests", "disagreements", "check_reference"} & set(state["report"])
    assert state["rules_changed"] is False


def test_a_run_that_does_not_name_todays_rules_is_marked(review: Review) -> None:
    tree(review.dumps, [label("sat", link(0), "hub")])
    run = judge_run(review.results, GATE, benchmark_answers(1), {link(0): "hub"})
    (run / "plan.json").write_text("{}")

    assert review()["rules_changed"] is True


# --- saves ----------------------------------------------------------------------------


def benchmark_answers(count: int) -> list[Any]:
    """Both classifiers call every item irrelevant, sure of it."""
    return [
        said(name, link(n), "irrelevant") for n in range(count) for name in ("a", "b")
    ]


def test_a_queue_decision_leaves_the_queue_and_is_the_persons(review: Review) -> None:
    waiting = [label("sat", link(n), "hub", confirmed=False) for n in range(2)]
    tree(review.dumps, waiting)
    judge_run(review.results, "judge-label_1", benchmark_answers(2))

    state = review.save("queue", {link(0): "exam_file"})

    assert urls(state["queue"]) == [link(1)]
    saved = {row.url: row for row in read_labels(review.dumps)}[link(0)]
    assert (saved.label, saved.source) == ("exam_file", "person")


def test_thirty_checks_with_two_overturned_stop_the_judge(review: Review) -> None:
    tree(review.dumps, [judged(link(n)) for n in range(35)])
    answers = {link(n): "irrelevant" if n < 2 else "hub" for n in range(30)}

    state = review.save("spot_check", answers, "--spot-rate", "1")

    spot = state["spot_check"]
    assert (spot["overturned"]["k"], spot["overturned"]["n"]) == (2, 30)
    assert spot["overturned"]["low"] < 2 / 30 < spot["overturned"]["high"]
    assert spot["stopped"] is True and spot["rows"] == []
    assert urls(state["queue"]) == [link(n) for n in range(30, 35)]
    assert urls(state["recorded"]) == [link(n) for n in range(2, 30)]


def test_check_reference_items_leave_the_list_once_decided(review: Review) -> None:
    tree(review.dumps, [label("sat", link(n), "hub") for n in range(3)])
    references: dict[str, Any] = {link(n): "hub" for n in range(3)}
    judge_run(review.results, GATE, benchmark_answers(3), references)

    before = review()["check_reference"]
    after = review.save("check_reference", {link(0): "irrelevant", link(1): "hub"})

    assert len(before["rows"]) == 3 and before["decided"] == 0
    assert before["rows"][0]["verdicts"]["a"]["label"] == "irrelevant"
    assert urls(after["check_reference"]["rows"]) == [link(2)]
    assert after["check_reference"]["decided"] == 2


def test_a_label_changed_since_the_benchmark_is_not_listed(review: Review) -> None:
    tree(
        review.dumps, [label("sat", link(0), "exam_file"), label("sat", link(1), "hub")]
    )
    references: dict[str, Any] = {link(n): "hub" for n in range(2)}
    judge_run(review.results, GATE, benchmark_answers(2), references)

    assert urls(review()["check_reference"]["rows"]) == [link(1)]


def test_a_decision_about_an_older_benchmark_is_refused(
    review: Review, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree(review.dumps, [label("sat", link(0), "hub")])
    judge_run(review.results, GATE, benchmark_answers(1), {link(0): "hub"})
    save = {
        "view": "check_reference",
        "labels_version": review()["labels_version"],
        "run_id": GATE,
        "answers": [{"exam": "sat", "url": link(0), "label": "irrelevant"}],
    }
    newer = "judge_20270101-000000"
    judge_run(review.results, newer, benchmark_answers(1), {link(0): "hub"})
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(save)))

    with pytest.raises(RecordingError, match="newer benchmark"):
        review("--save")


def test_a_kept_label_is_still_scored_and_a_corrected_one_is_not(
    review: Review,
) -> None:
    """The next benchmark must not be scored on answers it talked a person into."""
    tree(review.dumps, [label("sat", link(n), "hub") for n in range(3)])
    references: dict[str, Any] = {link(n): "hub" for n in range(3)}
    judge_run(review.results, GATE, benchmark_answers(3), references)
    items = [item(link(n)) for n in range(3)]

    def scored() -> Any:
        labels = load_tree(review.dumps).labels
        before = prompted_before(labels, review.results)
        return build_scored_set(
            items, labels, load_definitions(), prompted_before=before
        )

    first = scored()
    review.save("check_reference", {link(0): "irrelevant", link(1): "hub"})
    second = scored()

    assert [row.item.url for row in second.rows] == [link(1), link(2)]
    assert second.left_out == {"judge_prompted_correction": 1}
    assert first.fingerprint != second.fingerprint


# --- refusals through the real command ------------------------------------------------


def command(review: Review, text: str, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    return main(
        ["eval", "judge", "review", "--save", "--dumps", str(review.dumps)], env={}
    )


ANSWER = {"exam": "sat", "url": link(0), "label": "hub"}


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        {"view": "queue", "labels_version": "x", "answers": []},
        {"view": "queue", "labels_version": "x", "answers": [ANSWER] * 2},
        {"view": "queue", "labels_version": "x", "answers": [ANSWER] * 101},
        {"view": "other", "labels_version": "x", "answers": [ANSWER]},
        {
            "view": "queue",
            "labels_version": "x",
            "answers": [{**ANSWER, "label": "maybe"}],
        },
    ],
)
def test_something_that_is_not_a_save_exits_two_and_writes_nothing(
    review: Review,
    payload: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tree(review.dumps, [label("sat", link(0), "hub", confirmed=False)])
    before = (review.dumps / "labels.yaml").read_bytes()
    text = payload if isinstance(payload, str) else json.dumps(payload)

    assert command(review, text, monkeypatch) == EXIT_USAGE

    out, err = capsys.readouterr()
    assert out == "" and "Traceback" not in err
    assert (review.dumps / "labels.yaml").read_bytes() == before


def test_an_old_version_exits_seven_and_writes_nothing(
    review: Review, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tree(review.dumps, [label("sat", link(0), "hub", confirmed=False)])
    before = (review.dumps / "labels.yaml").read_bytes()
    save = {"view": "queue", "labels_version": "old", "answers": [ANSWER]}

    assert command(review, json.dumps(save), monkeypatch) == EXIT_PRECONDITION

    out, err = capsys.readouterr()
    assert out == "" and "labels changed" in err
    assert (review.dumps / "labels.yaml").read_bytes() == before


def test_missing_recordings_exit_seven(
    review: Review, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["eval", "judge", "review", "--dumps", str(review.dumps)]

    assert main(args, env={}) == EXIT_PRECONDITION
    assert capsys.readouterr().out == ""


def test_the_flags_default_to_the_rule_the_spec_names() -> None:
    args = parser().parse_args(["eval", "judge", "review"])

    assert spot_rule(args) == SpotRule()


@pytest.mark.parametrize(
    "flags", [("--spot-rate", "0"), ("--overturn-limit", "1"), ("--spot-min", "0")]
)
def test_a_rule_that_makes_no_sense_exits_two(
    review: Review, flags: tuple[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    tree(review.dumps, [label("sat", link(0), "hub")])
    args = ["eval", "judge", "review", "--dumps", str(review.dumps), *flags]

    assert main(args, env={}) == EXIT_USAGE
    assert capsys.readouterr().out == ""
