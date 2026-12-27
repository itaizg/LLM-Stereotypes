"""The structure eval's reported rates (crawler/evals/structure.py)."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from crawler.evals import structure
from crawler.evals.structure import GoldFile, Outcome, rate, summarise


def outcome(role: str, passed: bool) -> Outcome:
    file = GoldFile("exam", "exam-2024", role, "https://e.example/a.pdf", Path("a"))
    return Outcome(file, passed, 0, (), 0, None)


def test_a_rate_carries_its_wilson_interval() -> None:
    result = rate(8, 10)
    assert result is not None and result.value == 0.8
    # Published Wilson bounds for 8 of 10.
    assert (result.low, result.high) == pytest.approx((0.4902, 0.9433), abs=1e-4)
    assert str(result) == "0.800 (95% CI 0.490 to 0.943, 8/10)"


def test_a_perfect_rate_still_shows_uncertainty() -> None:
    none, every = rate(0, 20), rate(20, 20)
    assert none is not None and none.low == 0 and none.high > 0.1
    assert every is not None and every.high == 1 and every.low < 0.9


def test_a_rate_over_no_files_is_missing_not_zero() -> None:
    assert rate(0, 0) is None


def test_the_summary_reports_both_rates_with_their_counts() -> None:
    outcomes = [outcome("paper", True), outcome("paper", False), outcome("key", False)]
    summary = summarise(outcomes)
    recall, false_pass = summary["paper_recall"], summary["key_false_pass_rate"]
    assert (recall.part, recall.whole) == (1, 2)
    assert (false_pass.part, false_pass.whole) == (0, 1)


def test_each_file_is_logged_with_its_outcome_and_count(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    results = [outcome("paper", True), outcome("key", False)]
    by_role = {o.file.role: o for o in results}
    monkeypatch.setattr(structure, "evaluate", lambda file: by_role[file.role])
    with caplog.at_level(logging.INFO, logger="crawler.evals"):
        assert structure.evaluate_all([o.file for o in results]) == results
    lines = [r.getMessage() for r in caplog.records]
    assert lines[0] == "structure eval: starting, 2 to do"
    assert "1 of 2  exam paper https://e.example/a.pdf  passed" in lines[1]
    assert "2 of 2  exam key https://e.example/a.pdf  failed" in lines[2]
    assert "finished" in lines[3]
