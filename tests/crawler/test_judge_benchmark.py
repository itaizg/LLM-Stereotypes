"""Scoring and the gate, on small worlds whose numbers are worked out by hand."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pytest
from judge_fixtures import no_outside_network  # noqa: F401

from crawler.evals.recall.judge.benchmark import (
    BenchmarkReport,
    read_report,
    render_markdown,
    score,
    select_stability,
    stability_per_label,
    wilson,
    write_report,
)
from crawler.evals.recall.judge.classify import ClassifierName, RequestRecord, Verdict
from crawler.evals.recall.judge.items import (
    LABEL_VALUES,
    JudgedItem,
    NotReadReason,
    PageExcerpt,
    Scored,
    ScoredSet,
)
from crawler.evals.recall.recordings import ConfidenceLevel, LabelValue
from harness.stats import holm_correction

pytestmark = pytest.mark.usefixtures("no_outside_network")

Z = 1.959963984540054


def wilson_by_hand(k: int, n: int) -> tuple[float, float]:
    """The Wilson 95% interval from its formula, to check the library call against."""
    p = k / n
    denominator = 1 + Z * Z / n
    centre = (p + Z * Z / (2 * n)) / denominator
    half = Z * math.sqrt(p * (1 - p) / n + Z * Z / (4 * n * n)) / denominator
    return centre - half, centre + half


def url(n: int) -> str:
    return f"https://site.example/sat/{n:03d}"


def row(
    n: int,
    reference: LabelValue,
    rule: LabelValue = "irrelevant",
    *,
    page: PageExcerpt | None = None,
) -> Scored:
    item = JudgedItem(
        exam="sat",
        url=url(n),
        title=f"title {n}",
        method="search",
        detail="search:tavily",
        page=page,
    )
    return Scored(item, reference, rule)


def by_three(n: int) -> LabelValue:
    return LABEL_VALUES[n % 3]


def other(label: str) -> LabelValue:
    return next(x for x in LABEL_VALUES if x != label)


def other_or_same(label: str) -> LabelValue:
    """Narrow a plain string to a label, failing loudly on a typo in a test."""
    return next(x for x in LABEL_VALUES if x == label)


def verdict(
    classifier: ClassifierName,
    n: int,
    label: str | None,
    confidence: ConfidenceLevel = "high",
    reason: str | None = None,
    pass_no: Literal[1, 2] = 1,
) -> Verdict:
    return Verdict(
        classifier=classifier,
        model=f"model-{classifier}",
        exam="sat",
        url=url(n),
        label=None if label is None else other_or_same(label),
        confidence=confidence,
        reason=reason or ("r" if label else "timeout"),
        batch_id="b",
        pass_no=pass_no,
    )


def world(rows: list[Scored], **kwargs: Any) -> ScoredSet:
    return ScoredSet(rows=rows, fingerprint="fp-test", **kwargs)


def run(
    scored: ScoredSet,
    verdicts: list[Verdict],
    *,
    selected: set[tuple[str, str]] | None = None,
    requests: list[RequestRecord] | None = None,
    high_target: float = 0.95,
    recall_floor: float = 0.90,
) -> BenchmarkReport:
    return score(
        scored,
        verdicts,
        requests or [],
        run_id="judge_test",
        date="2026-12-21",
        models={"a": "model-a", "b": "model-b"},
        settings={"excerpt_chars": 2000},
        high_target=high_target,
        recall_floor=recall_floor,
        stability_keys=selected or (),
    )


def perfect(rows: list[Scored]) -> list[Verdict]:
    return [
        verdict(c, int(r.item.url[-3:]), r.reference) for r in rows for c in ("a", "b")
    ]


# --- agreement, confusion and no-verdict items ----------------------------------------


def test_agreement_confusion_and_confidence_levels_match_the_hand_count() -> None:
    refs: list[LabelValue] = ["exam_file"] * 4 + ["hub"] * 3 + ["irrelevant"] * 3
    answers: list[tuple[LabelValue, ConfidenceLevel]] = [
        ("exam_file", "high"), ("exam_file", "high"), ("exam_file", "low"),
        ("hub", "high"),  # items 0-3: three right, one hub for an exam_file
        ("hub", "high"), ("hub", "low"), ("irrelevant", "low"),  # hub items: two right
        ("irrelevant", "high"), ("irrelevant", "high"), ("hub", "low"),
    ]  # fmt: skip
    rows = [row(n, ref) for n, ref in enumerate(refs)]
    verdicts = [verdict("a", n, lab, conf) for n, (lab, conf) in enumerate(answers)]
    report = run(world(rows), verdicts)
    a = report.per_classifier["a"]
    assert (a.compared, a.agreement.k, a.agreement.n) == (10, 7, 10)
    low, high = wilson_by_hand(7, 10)
    assert a.agreement.rate == pytest.approx(0.7)
    assert (a.agreement.low, a.agreement.high) == pytest.approx((low, high), rel=1e-6)
    assert a.confusion == {
        "exam_file": {"exam_file": 3, "hub": 1, "irrelevant": 0},
        "hub": {"exam_file": 0, "hub": 2, "irrelevant": 1},
        "irrelevant": {"exam_file": 0, "hub": 1, "irrelevant": 2},
    }
    # high verdicts: items 0, 1, 3, 4, 7, 8 -> five of six right;
    # low verdicts: items 2, 5, 6, 9 -> two of four right
    assert (a.by_confidence["high"].k, a.by_confidence["high"].n) == (5, 6)
    assert (a.by_confidence["low"].k, a.by_confidence["low"].n) == (2, 4)
    for rate in (a.by_confidence["high"], a.by_confidence["low"]):
        assert (
            rate.low is not None and rate.high is not None
        )  # every rate has its interval


def test_a_classifier_that_answered_nothing_has_no_rates_and_every_item_counted() -> (
    None
):
    rows = [row(n, by_three(n)) for n in range(6)]
    report = run(world(rows), [])
    b = report.per_classifier["b"]
    assert b.compared == 0 and b.no_verdict == {"not_sent": 6}
    assert b.agreement.rate is None and b.agreement.low is None
    assert (
        report.gate["b"].passed is False
        and "no verdicts" in report.gate["b"].vs_rule.text
    )


def test_items_without_a_verdict_are_counted_by_cause_and_left_out_of_every_rate() -> (
    None
):
    rows = [row(n, "hub", "hub" if n % 2 else "irrelevant") for n in range(10)]
    verdicts = [verdict("a", n, "hub") for n in range(7)]
    verdicts += [
        verdict("a", 7, None, reason="timeout"),
        verdict("a", 8, None, reason="malformed"),
    ]  # item 9 has no row at all
    a = run(world(rows), verdicts).per_classifier["a"]
    assert a.compared == 7 and a.agreement.n == 7 and a.agreement.k == 7
    assert a.no_verdict == {"malformed": 1, "not_sent": 1, "timeout": 1}
    # The rule is judged on the same seven items: right on the odd ones, 1, 3 and 5.
    assert (a.rule_on_same_items.k, a.rule_on_same_items.n) == (3, 7)


def test_the_rule_is_scored_on_all_items_too() -> None:
    rows = [row(n, "hub", "hub" if n < 4 else "irrelevant") for n in range(10)]
    report = run(world(rows), [])
    assert (report.rule.k, report.rule.n) == (4, 10)
    assert report.rule.low == pytest.approx(wilson_by_hand(4, 10)[0], rel=1e-6)


def test_wilson_matches_the_formula_and_has_no_rate_for_no_items() -> None:
    for k, n in [(0, 5), (5, 5), (3, 8), (83, 1319)]:
        rate = wilson(k, n)
        assert (rate.low, rate.high) == pytest.approx(wilson_by_hand(k, n), rel=1e-6)
    empty = wilson(0, 0)
    assert (empty.rate, empty.low, empty.high) == (None, None, None)
    assert "no items" in empty.text()


# --- the gate -------------------------------------------------------------------------


def clean_world() -> tuple[list[Scored], list[Verdict]]:
    """60 items, a third of each label. Both classifiers are right on every one;
    the rule is right on the first 20 only. Always-irrelevant is right on the 20
    irrelevant ones."""
    rows = [
        row(n, by_three(n), by_three(n) if n < 20 else other(by_three(n)))
        for n in range(60)
    ]
    return rows, perfect(rows)


def test_a_large_injected_difference_passes_every_check_with_the_interval_worded() -> (
    None
):
    rows, verdicts = clean_world()
    report = run(world(rows), verdicts)
    for name in ("a", "b"):
        gate = report.gate[name]
        assert gate.passed and gate.vs_rule.passed and gate.vs_irrelevant.passed
        assert gate.vs_rule.difference == pytest.approx(
            40 / 60
        )  # right on 60, rule on 20
        assert gate.vs_rule.ci_low is not None and gate.vs_rule.ci_low > 0
        assert gate.vs_rule.p_holm is not None and gate.vs_rule.p_holm < 0.05
        assert gate.vs_irrelevant.difference == pytest.approx(40 / 60)
        # 20 of 20 exam_file: the measured value passes but the interval reaches 83.9%
        assert gate.recall.passed
        assert "pass (interval includes 83.9%)" in gate.recall.text
    assert report.combined.high_confidence.passed
    assert "pass (interval includes 94.0%)" in report.combined.high_confidence.text
    assert report.passed and report.failed_checks == []


def test_a_difference_within_its_interval_is_noise_and_fails_gate_a() -> None:
    # Reference by thirds. The classifier is right on 12 of 20 (wrong on 0-7), the
    # rule on 11 (wrong on 0-8): one item apart, +0.05, interval spans zero.
    rows = [
        row(n, by_three(n), other(by_three(n)) if n <= 8 else by_three(n))
        for n in range(20)
    ]
    verdicts = [
        verdict("a", n, other(by_three(n)) if n <= 7 else by_three(n))
        for n in range(20)
    ]
    check = run(world(rows), verdicts).gate["a"].vs_rule
    assert check.difference == pytest.approx(0.05)
    assert check.ci_low is not None and check.ci_low <= 0 <= (check.ci_high or 0)
    assert not check.passed
    assert "not distinguishable from noise" in check.text
    assert "improve" not in check.text.lower() and "better" not in check.text.lower()


def test_beating_the_rule_is_not_beating_always_irrelevant() -> None:
    # 60 items: 50 irrelevant, 10 exam_file. The rule is wrong everywhere. The
    # classifier
    # is right on the 50 irrelevant and on 2 exam_files: two items above the baseline.
    rows = [row(n, "exam_file" if n < 10 else "irrelevant", "hub") for n in range(60)]
    verdicts = [
        verdict("a", n, "exam_file" if n < 2 else ("hub" if n < 10 else "irrelevant"))
        for n in range(60)
    ]
    gate = run(world(rows), verdicts).gate["a"]
    assert gate.vs_rule.passed  # 52 against 0
    assert not gate.vs_irrelevant.passed
    assert gate.vs_irrelevant.difference == pytest.approx(2 / 60)
    assert "not distinguishable from noise" in gate.vs_irrelevant.text
    assert not gate.passed and not gate.recall.passed  # recall 2/10 as well


def test_an_interval_above_zero_with_a_holm_p_above_the_limit_fails_and_says_why() -> (
    None
):
    # 50 items, all irrelevant. The classifier is right on all; the rule is wrong on 5.
    # Five discordant pairs, all in the classifier's favour: exact McNemar
    # p = 2 * 0.5**5
    # = 0.0625, and the bootstrap interval of +0.10 stays above zero.
    rows = [row(n, "irrelevant", "hub" if n < 5 else "irrelevant") for n in range(50)]
    verdicts = [verdict("a", n, "irrelevant") for n in range(50)]
    check = run(world(rows), verdicts).gate["a"].vs_rule
    assert check.difference == pytest.approx(0.10)
    assert check.ci_low is not None and check.ci_low > 0
    assert check.p_raw == pytest.approx(0.0625)
    assert check.p_holm is not None and check.p_holm >= 0.05
    assert not check.passed
    assert "interval excludes zero" in check.text and "Holm-adjusted p" in check.text
    assert "is not below 0.05" in check.text


def test_a_classifier_clearly_worse_than_the_rule_fails_below_zero() -> None:
    rows = [row(n, "irrelevant", "irrelevant") for n in range(50)]
    verdicts = [verdict("a", n, "hub" if n < 30 else "irrelevant") for n in range(50)]
    check = run(world(rows), verdicts).gate["a"].vs_rule
    assert check.difference == pytest.approx(-0.6)
    assert check.ci_high is not None and check.ci_high < 0
    assert not check.passed
    assert "worse than rule" in check.text and "below zero" in check.text


def test_holm_is_taken_across_the_four_contrasts_with_the_harness_function() -> None:
    rows, verdicts = clean_world()
    # Make classifier b weaker so the four raw p-values differ.
    verdicts = [
        verdict("b", int(v.url[-3:]), other(v.label or ""))
        if v.classifier == "b" and int(v.url[-3:]) % 4 == 0
        else v
        for v in verdicts
    ]
    report = run(world(rows), verdicts)
    checks = [
        report.gate["a"].vs_rule,
        report.gate["a"].vs_irrelevant,
        report.gate["b"].vs_rule,
        report.gate["b"].vs_irrelevant,
    ]
    raw = [c.p_raw for c in checks if c.p_raw is not None]
    assert len(raw) == 4 and len(set(raw)) > 1
    assert [c.p_holm for c in checks] == pytest.approx(holm_correction(raw))


def test_a_recall_below_the_floor_fails_and_one_at_it_passes() -> None:
    def recall_for(hits: int) -> tuple[bool, str]:
        rows = [row(n, "exam_file") for n in range(10)]
        verdicts = [
            verdict("a", n, "exam_file" if n < hits else "hub") for n in range(10)
        ]
        check = run(world(rows), verdicts).gate["a"].recall
        return check.passed, check.text

    passed, text = recall_for(9)  # 0.90 measured, equal to the floor
    assert passed and "pass (interval includes 59.6%)" in text
    failed, text = recall_for(8)
    assert not failed and "fail" in text and "pass" not in text
    assert "exam_file recall 8/10 = 80.0%" in text


def test_the_recall_floor_is_a_run_option() -> None:
    rows = [row(n, "exam_file") for n in range(10)]
    verdicts = [verdict("a", n, "exam_file" if n < 8 else "hub") for n in range(10)]
    assert run(world(rows), verdicts, recall_floor=0.75).gate["a"].recall.passed


# --- both classifiers together (FR-020, FR-022, FR-029) -------------------------------


def combined_world() -> tuple[list[Scored], list[Verdict]]:
    """20 items, reference by thirds.

    0-8 both right, high. 9 both wrong (the same label), high. 10-12 both right, a low.
    13-15 a right, b another label, both high. 16-17 a right, b has no answer. 18-19
    neither has an answer.
    """
    rows = [row(n, by_three(n)) for n in range(20)]
    verdicts: list[Verdict] = []
    for n in range(20):
        ref = by_three(n)
        if n <= 8:
            a, b = (ref, "high"), (ref, "high")
        elif n == 9:
            a = b = (other(ref), "high")
        elif n <= 12:
            a, b = (ref, "low"), (ref, "high")
        elif n <= 15:
            a, b = (ref, "high"), (other(ref), "high")
        elif n <= 17:
            a, b = (ref, "high"), (None, "high")
        else:
            a = b = (None, "high")
        verdicts += [verdict("a", n, a[0], a[1]), verdict("b", n, b[0], b[1])]
    return rows, verdicts


def test_the_combined_check_counts_only_high_confidence_agreement() -> None:
    rows, verdicts = combined_world()
    report = run(world(rows), verdicts)
    c = report.combined
    assert (c.recorded, c.wrong, c.unstable) == (10, 1, 0)
    assert (c.both_labelled, c.classifiers_agree.k, c.classifiers_agree.n) == (
        16,
        13,
        16,
    )
    assert (c.routed_to_review.k, c.routed_to_review.n) == (10, 20)
    assert c.routed_to_review.low == pytest.approx(wilson_by_hand(10, 20)[0], rel=1e-6)
    check = c.high_confidence
    assert check.rate is not None and (check.rate.k, check.rate.n) == (9, 10)
    assert (
        not check.passed
        and "combined high-confidence agreement 9/10 = 90.0%" in check.text
    )
    assert not report.passed and any(
        "high-confidence" in x for x in report.failed_checks
    )


def test_check_reference_holds_the_items_both_agreed_on_against_reference() -> None:
    rows, verdicts = combined_world()
    report = run(world(rows), verdicts)
    [item] = report.check_reference
    assert item.url == url(9) and item.reference == by_three(9)
    assert item.label == other(by_three(9)) and item.method == "search:tavily"
    assert set(item.reasons) == {"a", "b"}
    # Not in the list: agreeing with the reference, a low verdict, a disagreement.
    assert {x.url for x in report.check_reference}.isdisjoint(
        {url(n) for n in range(20) if n != 9}
    )


def test_the_combined_target_is_a_run_option_and_passes_on_the_measured_value() -> None:
    rows, verdicts = combined_world()
    report = run(world(rows), verdicts, high_target=0.85)
    assert report.combined.high_confidence.passed
    assert "pass (interval includes" in report.combined.high_confidence.text


def test_a_verdict_that_changes_on_the_rerun_is_a_miss_in_the_combined_check() -> None:
    rows, verdicts = combined_world()
    selected = {("sat", url(n)) for n in range(13)}
    again: list[Verdict] = []
    for n in range(13):
        ref = by_three(n)
        a2 = other(ref) if n in (3, 10) else ref  # a changes on 3 (high) and 10 (low)
        b2 = other(ref) if n == 4 else ref  # b changes on 4 (high)
        if n == 9:
            a2 = b2 = other(ref)  # unchanged (it was wrong the first time)
        again += [
            verdict("a", n, a2, "high", pass_no=2),
            verdict("b", n, b2, "high", pass_no=2),
        ]
    report = run(world(rows), [*verdicts, *again], selected=selected)
    c = report.combined
    # Items 3 and 4 were recorded and right, and would not be recorded again: 2 misses.
    assert (c.recorded, c.wrong, c.unstable) == (10, 1, 2)
    rate = c.high_confidence.rate
    assert rate is not None and (rate.k, rate.n) == (7, 10)
    # Change rates per classifier, overall and per first-run confidence level.
    a, b = report.stability.per_classifier["a"], report.stability.per_classifier["b"]
    assert report.stability.selected == 13
    assert (a.changed.k, a.changed.n) == (2, 13)
    assert (a.by_confidence["high"].k, a.by_confidence["high"].n) == (1, 10)
    assert (a.by_confidence["low"].k, a.by_confidence["low"].n) == (1, 3)
    assert (b.changed.k, b.changed.n) == (1, 13)
    assert (b.by_confidence["high"].k, b.by_confidence["high"].n) == (1, 13)
    assert b.by_confidence["low"].n == 0 and b.by_confidence["low"].rate is None
    assert a.changed.low == pytest.approx(wilson_by_hand(2, 13)[0], rel=1e-6)


def test_a_sampled_item_without_a_rerun_answer_is_counted_not_guessed() -> None:
    rows, verdicts = combined_world()
    selected = {("sat", url(n)) for n in range(5)}
    only_a = [verdict("a", n, by_three(n), pass_no=2) for n in range(5)]
    report = run(world(rows), [*verdicts, *only_a], selected=selected)
    assert report.combined.unstable == 0  # nothing to compare against
    assert report.stability.per_classifier["b"].missing == 5
    assert report.stability.per_classifier["a"].missing == 0


# --- stability selection --------------------------------------------------------------


def pool(per_label: dict[LabelValue, int]) -> list[Scored]:
    rows, n = [], 0
    for label, count in per_label.items():
        for _ in range(count):
            rows.append(row(n, label))
            n += 1
    return rows


def test_the_stability_sample_takes_forty_of_each_label_and_is_seeded() -> None:
    rows = pool({"exam_file": 83, "hub": 466, "irrelevant": 770})
    assert stability_per_label(120) == 40
    chosen = select_stability(rows, stability_per_label(120))
    assert len(chosen) == 120 and chosen == sorted(chosen)
    kinds = {r.item.key: r.reference for r in rows}
    assert [sum(kinds[k] == label for k in chosen) for label in LABEL_VALUES] == [
        40
    ] * 3
    assert chosen == select_stability(rows, 40)  # the same every time
    assert chosen != select_stability(rows, 40, seed=1)  # and the seed is what decides


def test_a_label_with_fewer_items_than_asked_gives_all_it_has() -> None:
    rows = pool({"exam_file": 30, "hub": 100, "irrelevant": 100})
    chosen = select_stability(rows, 40)
    kinds = {r.item.key: r.reference for r in rows}
    assert [sum(kinds[k] == label for k in chosen) for label in LABEL_VALUES] == [
        30,
        40,
        40,
    ]
    assert select_stability(rows, 0) == []


# --- what was counted, left out and sent ----------------------------------------------


def page(
    status: Literal["read", "not_read"], reason: NotReadReason | None = None
) -> PageExcerpt:
    return PageExcerpt(
        url="https://site.example/x",
        fetched_at=datetime(2026, 12, 21, tzinfo=UTC),
        status=status,
        not_read_reason=reason,
        text="words" if status == "read" else "",
    )


def test_items_pages_left_out_and_the_fingerprint_are_reported() -> None:
    from collections import Counter

    rows = [
        row(0, "hub", page=page("read")),
        row(1, "hub", page=page("read")),
        row(2, "hub", page=page("not_read", "robots")),
        row(3, "exam_file", page=page("not_read", "terms")),
        row(4, "irrelevant"),
    ]
    scored = world(
        rows, left_out=Counter({"worked_example": 6, "judge_prompted_correction": 2})
    )
    scored.unrecorded = 4
    report = run(scored, [])
    items = report.items
    assert items.total == 5 and items.per_label == {
        "exam_file": 1,
        "hub": 3,
        "irrelevant": 1,
    }
    assert items.pages == {"not_looked_up": 1, "read": 2, "robots": 1, "terms": 1}
    assert (items.page_read_share.k, items.page_read_share.n) == (2, 5)
    assert items.page_read_share.low == pytest.approx(wilson_by_hand(2, 5)[0], rel=1e-6)
    assert items.left_out == {"judge_prompted_correction": 2, "worked_example": 6}
    assert items.unrecorded == 4
    assert report.labels_fingerprint == "fp-test"


def test_the_request_log_is_summarised() -> None:
    requests = [
        RequestRecord(
            batch_id="b1", classifier="a", model="m", items=10, prompt_tokens_est=900,
            seconds=12.5, status=200, retries=1, input_tokens=800, output_tokens=40,
            outcome="ok",
        ),
        RequestRecord(
            batch_id="b2", classifier="b", model="m", items=10, prompt_tokens_est=900,
            seconds=3.0, status=503, retries=0, outcome="overloaded",
        ),
    ]  # fmt: skip
    summary = run(world([row(0, "hub")]), [], requests=requests).request_summary
    assert (summary.requests, summary.seconds, summary.retries) == (2, 15.5, 1)
    assert (summary.input_tokens, summary.output_tokens) == (800, 40)
    assert summary.by_status == {"200": 1, "503": 1}
    assert summary.by_outcome == {"ok": 1, "overloaded": 1}


# --- the files ------------------------------------------------------------------------


def test_the_report_is_written_as_json_and_markdown_and_round_trips(
    tmp_path: Path,
) -> None:
    rows, verdicts = combined_world()
    report = run(world(rows), verdicts)
    write_report(report, tmp_path / "run")
    assert read_report(tmp_path / "run" / "report.json") == report
    text = (tmp_path / "run" / "report.md").read_text(encoding="utf-8")
    assert text == render_markdown(report)
    assert "FAILED" in text and "stays advice only" in text
    assert (
        "Check the reference (1)" in text and "Disagreements with the reference" in text
    )
    assert report.notes and all(note in text for note in report.notes)


def test_a_passing_report_says_so_and_a_reader_sees_the_same_numbers_twice() -> None:
    rows, verdicts = clean_world()
    report = run(world(rows), verdicts)
    text = render_markdown(report)
    assert "**PASSED**" in text and "FAILED" not in text
    assert "pass (interval includes 83.9%)" in text
    assert (
        report.model_dump() == run(world(rows), verdicts).model_dump()
    )  # deterministic


def test_a_difference_within_noise_is_worded_so_in_the_markdown_too() -> None:
    rows = [
        row(n, by_three(n), other(by_three(n)) if n <= 8 else by_three(n))
        for n in range(20)
    ]
    verdicts = [
        verdict("a", n, other(by_three(n)) if n <= 7 else by_three(n))
        for n in range(20)
    ]
    text = render_markdown(run(world(rows), verdicts))
    assert "not distinguishable from noise" in text and "FAILED" in text
