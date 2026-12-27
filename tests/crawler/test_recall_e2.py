"""E2 replay: browse yield of the hub set against people's expected files (FR-006)."""

from __future__ import annotations

from pathlib import Path

import pytest
from recall_fixtures import T0, label, put, queries, search, write

from crawler.cli import main
from crawler.evals.recall.e2 import compute_e2, run_e2, table
from crawler.evals.recall.label import LANDING_HUB, PAPER_HUB
from crawler.evals.recall.recordings import (
    E2Hub,
    E2Metrics,
    ExpectedFile,
    HubRecording,
    RecordingError,
    Recordings,
)
from crawler.lexicon import load_lexicon

LEX = load_lexicon()
MEDIA = "https://satsuite.collegeboard.org/media/pdf"
PAPERS = [f"{MEDIA}/sat-practice-test-{n}-digital.pdf" for n in (4, 5, 6)]
KEYS = [f"{MEDIA}/sat-practice-test-{n}-answers-digital.pdf" for n in (4, 5, 6)]
OTHER = "https://example.org/sat/past-papers"
BLOCKED = "https://testbase.co.uk/past-papers/"


def hub(
    url: str,
    links: list[tuple[str, str]],
    *,
    source: str = "anchor",
    outcome: str = "ok",
    children: tuple[str, ...] = (),
) -> HubRecording:
    return HubRecording.model_validate(
        {
            "url": url,
            "exam": "sat",
            "source": source,
            "rank": None if source == "anchor" else 1,
            "status": 200 if outcome == "ok" else 403,
            "outcome": outcome,
            "links": links if outcome == "ok" else [],
            "children": children,
            "recorded_at": T0,
        }
    )


def build(*, with_children: bool = True) -> Recordings:
    rec = Recordings(queries=queries("sat-01"))
    put(rec, search("sat-01", "brave", 1, [OTHER, BLOCKED]))
    rec.labels = [label("sat", OTHER, "hub"), label("sat", BLOCKED, "hub")]
    paper_links = [(p, "Download") for p in PAPERS] + [(k, "Download") for k in KEYS]
    paper_links += [("/about/careers", "Careers"), ("/media/pdf/menu.pdf", "Menu")]
    landing_links = [("/practice/practice-tests/paper", "SAT paper practice tests")]
    for item in (
        hub(PAPER_HUB, paper_links),
        hub(LANDING_HUB, landing_links, children=(PAPER_HUB,)),
        hub(OTHER, [(PAPERS[0], "SAT practice test 4")], source="e1_label"),
        hub(BLOCKED, [], source="e1_label", outcome="blocked"),
    ):
        if with_children or item.url != LANDING_HUB:
            rec.hubs[item.url] = item
    paper_expected = [ExpectedFile(url=u, role="paper") for u in PAPERS]
    paper_expected += [ExpectedFile(url=u, role="key") for u in KEYS]
    rec.expected = {
        PAPER_HUB: paper_expected,
        LANDING_HUB: [ExpectedFile(url=u, role="paper", hop=1) for u in PAPERS],
        OTHER: [
            ExpectedFile(url=PAPERS[0], role="paper"),
            ExpectedFile(url=f"{MEDIA}/sat-practice-test-9-digital.pdf", role="paper"),
        ],
        BLOCKED: [ExpectedFile(url=f"{MEDIA}/x.pdf", role="paper")],
    }
    return rec


def by_url(rec: Recordings) -> dict[str, E2Hub]:
    return {h.url: h for h in compute_e2(rec, LEX).hubs}


def test_recall_and_precision_are_scored_against_expected_files() -> None:
    hubs = by_url(build())
    paper = hubs[PAPER_HUB]
    assert (paper.expected, paper.harvested, paper.true_positive) == (6, 7, 6)
    assert paper.recall == 1.0 and paper.precision == pytest.approx(6 / 7)
    other = hubs[OTHER]
    assert (other.expected, other.harvested, other.true_positive) == (2, 1, 1)
    assert other.recall == 0.5 and other.precision == 1.0


def test_files_one_hop_away_are_counted_at_hop_1() -> None:
    hubs = by_url(build())
    assert hubs[PAPER_HUB].by_hop == {"0": 6, "1": 0}
    landing = hubs[LANDING_HUB]
    assert landing.by_hop == {"0": 0, "1": 3}
    assert landing.true_positive == 3 and landing.recall == 1.0


def test_a_blocked_hub_is_listed_and_left_out_of_overall_recall() -> None:
    m = compute_e2(build(), LEX)
    assert m.blocked == (BLOCKED,)
    blocked = by_url(build())[BLOCKED]
    assert blocked.outcome == "blocked" and blocked.recall is None
    # overall: (6 + 3 + 1) of (6 + 3 + 2) expected; blocked hub not counted
    assert m.recall == pytest.approx(10 / 11)
    assert m.precision == pytest.approx(10 / (7 + 7 + 1))


def test_recall_and_precision_are_reported_with_their_intervals() -> None:
    m = compute_e2(build(), LEX)
    # Computed apart from this code with the Wilson formula, for 10 of 11 and 10 of 15.
    recall, precision = m.intervals["recall"], m.intervals["precision"]
    assert (recall.part, recall.whole, recall.low, recall.high) == (
        10, 11, 0.6226, 0.9838,
    )  # fmt: skip
    assert (precision.part, precision.whole, precision.low, precision.high) == (
        10, 15, 0.4171, 0.8482,
    )  # fmt: skip
    hubs = by_url(build())
    paper = hubs[PAPER_HUB].intervals
    assert (paper["recall"].low, paper["recall"].high) == (0.6097, 1.0)
    assert (paper["precision"].low, paper["precision"].high) == (0.4869, 0.9743)
    assert hubs[BLOCKED].intervals == {}  # not measured, so there is no interval


def test_the_table_prints_no_measured_rate_without_its_interval(
    tmp_path: Path,
) -> None:
    write(tmp_path, build())
    result = run_e2(tmp_path, now=T0)
    text = table(result)
    assert "recall 0.9091 (95% CI 0.623 to 0.984, 10/11)" in text
    assert "precision 0.6667 (95% CI 0.417 to 0.848, 10/15)" in text
    assert "100% [61%, 100%]" in text and "86% [49%, 97%]" in text
    # A result saved before intervals existed says so, and does not pass as complete.
    m = result.metrics
    assert isinstance(m, E2Metrics)
    old_hubs = tuple(h.model_copy(update={"intervals": {}}) for h in m.hubs)
    old = m.model_copy(update={"intervals": {}, "hubs": old_hubs})
    text = table(result.model_copy(update={"metrics": old}))
    assert "recall 0.9091 (recorded without an interval)" in text
    assert "100% [no CI]" in text


def test_every_hub_in_the_set_is_reported_never_skipped() -> None:
    urls = [h.url for h in compute_e2(build(), LEX).hubs]
    assert sorted(urls) == sorted([PAPER_HUB, LANDING_HUB, OTHER, BLOCKED])


def test_a_selected_hub_without_a_recording_stops_the_eval() -> None:
    with pytest.raises(RecordingError, match="dump --only hubs"):
        compute_e2(build(with_children=False), LEX)


def test_two_runs_agree_and_the_command_writes_a_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("crawler.evals.recall.cli.RESULTS", tmp_path / "results")
    root = tmp_path / "dumps"
    write(root, build())
    first = run_e2(root, now=T0)
    assert first == run_e2(root, now=T0)
    assert "blocked" in table(first)
    env = {"CRAWLER_EVAL_DUMPS": str(root)}
    assert main(["eval", "e2"], env=env, now=lambda: T0) == 0
    printed = capsys.readouterr()
    assert "E2 browse yield" in printed.out
    assert "e2 replay 1 of 1" in printed.err and "e2: finished" in printed.err
    assert len(list((tmp_path / "results").rglob("e2.json"))) == 1
