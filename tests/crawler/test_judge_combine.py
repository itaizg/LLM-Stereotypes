"""The two-classifier combine rule (spec 007, FR-024)."""

from __future__ import annotations

import pytest

from crawler.evals.recall.judge.classify import ClassifierName, Verdict
from crawler.evals.recall.judge.combine import CombinedVerdict, combine
from crawler.evals.recall.recordings import ConfidenceLevel, LabelValue

EXAM, URL = "sat", "https://site.example/sat/001"


def verdict(
    classifier: ClassifierName,
    label: LabelValue | None,
    confidence: ConfidenceLevel = "high",
) -> Verdict:
    return Verdict(
        classifier=classifier,
        model="m",
        exam=EXAM,
        url=URL,
        label=label,
        confidence=confidence,
        reason="r" if label else "timeout",
        batch_id="b",
    )


def both(a: Verdict | None, b: Verdict | None) -> CombinedVerdict:
    return combine(a, b, exam=EXAM, url=URL)


@pytest.mark.parametrize("label", ["exam_file", "hub", "irrelevant"])
def test_the_same_label_with_both_high_is_recorded(label: LabelValue) -> None:
    result = both(verdict("a", label), verdict("b", label))
    assert (result.label, result.route, result.queued_because) == (
        label,
        "record",
        None,
    )
    assert (result.exam, result.url) == (EXAM, URL)


@pytest.mark.parametrize(
    ("low_a", "low_b"), [("low", "high"), ("high", "low"), ("low", "low")]
)
def test_the_same_label_with_either_low_goes_to_review_as_low_confidence(
    low_a: ConfidenceLevel, low_b: ConfidenceLevel
) -> None:
    result = both(verdict("a", "hub", low_a), verdict("b", "hub", low_b))
    assert (result.label, result.route) == (None, "review")
    assert result.queued_because == "low_confidence"


def test_different_labels_go_to_review_as_disagree_even_when_both_are_high() -> None:
    result = both(verdict("a", "hub"), verdict("b", "exam_file"))
    assert (result.label, result.route, result.queued_because) == (
        None,
        "review",
        "disagree",
    )


def test_a_disagreement_outranks_low_confidence() -> None:
    result = both(verdict("a", "hub", "low"), verdict("b", "irrelevant", "low"))
    assert result.queued_because == "disagree"


@pytest.mark.parametrize("missing", ["a", "b"])
def test_a_missing_verdict_goes_to_review_as_missing_verdict(
    missing: ClassifierName,
) -> None:
    present = verdict("b" if missing == "a" else "a", "hub")
    absent_with_label_none = verdict(missing, None)
    for gone in (None, absent_with_label_none):
        pair = (gone, present) if missing == "a" else (present, gone)
        result = both(*pair)
        assert (result.route, result.queued_because) == ("review", "missing_verdict")


def test_low_confidence_outranks_a_missing_verdict() -> None:
    result = both(verdict("a", "hub", "low"), None)
    assert result.queued_because == "low_confidence"


def test_both_missing_is_a_missing_verdict() -> None:
    assert both(None, None).queued_because == "missing_verdict"
    assert both(verdict("a", None), verdict("b", None)).route == "review"
