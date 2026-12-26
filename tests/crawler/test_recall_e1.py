"""E1 replay: counts, unique gain, incomplete methods and unlabelled hits (FR-004)."""

from __future__ import annotations

from pathlib import Path

import pytest
from recall_fixtures import DOMAIN, T0, label, put, queries, search, site, url, write

from crawler.cli import main
from crawler.evals.recall.e1 import (
    UnconfirmedLabels,
    compute_e1,
    run_e1,
    table,
)
from crawler.evals.recall.recordings import (
    E1Metrics,
    ExpectedFile,
    HubRecording,
    Recordings,
    VerifiedIndexEntry,
)
from crawler.evals.structure import rate

A, B, D, E, G, H, L, J, K = (url(n) for n in "abdeghijk")
C = url("c", "other.example")  # not an official host
F = url("f", "elsewhere.example")  # relevant, but not an official host


def build(*, labelled: bool = True) -> Recordings:
    rec = Recordings(queries=queries("sat-01"))
    put(
        rec,
        search("sat-01", "tavily", 1, [A, B, C]),
        search("sat-01", "brave", 1, [A, D]),
        search("sat-01", "brave", 2, [E, F], start=21),
        site("sat", DOMAIN, "operator_brave", [A, J]),
        site("sat", DOMAIN, "operator_tavily", [A]),
        site("sat", DOMAIN, "sitemap", [A, D, G, H]),
        site(
            "sat",
            DOMAIN,
            "commoncrawl",
            [A, G, L],
            complete=False,
            reason="request limit",
        ),
    )
    if labelled:
        rec.labels = [
            label("sat", A, "exam_file"),
            label("sat", B, "hub", suggested="irrelevant"),
            label("sat", C, "irrelevant"),
            label("sat", D, "exam_file"),
            label("sat", E, "exam_file", suggested="hub"),
            label("sat", F, "exam_file"),
            label("sat", G, "exam_file"),
            label("sat", H, "exam_file"),
            label("sat", L, "exam_file"),
            label("sat", J, "exam_file"),
        ]
    rec.verified_index = [
        VerifiedIndexEntry(exam="sat", url=u, role="paper") for u in (A, G, K)
    ]
    return rec


def method(rec: Recordings, name: str):
    rows = [m for m in compute_e1(rec).methods if m.method == name]
    assert len(rows) == 1
    return rows[0]


def test_counts_per_query_and_provider() -> None:
    counts = {(c.query_id, c.provider): c for c in compute_e1(build()).counts}
    tavily = counts[("sat-01", "tavily")]
    assert (tavily.exam_file, tavily.hub, tavily.irrelevant, tavily.unlabelled) == (
        1,
        1,
        1,
        0,
    )
    brave = counts[("sat-01", "brave")]  # both pages: the top 40
    assert (brave.exam_file, brave.irrelevant) == (4, 0)


def test_merged_top_40_counts_each_url_once() -> None:
    metrics = compute_e1(build())
    # A, B, D, E and F: A appears in both providers and counts once.
    assert metrics.merged_unique_relevant == {"sat-01": 5}


def test_a_provider_below_its_maximum_is_reported_as_a_ceiling() -> None:
    ceiling = compute_e1(build()).ceiling
    assert ceiling == {"sat-01/brave": True, "sat-01/tavily": True}


def test_a_provider_at_its_maximum_is_not_a_ceiling() -> None:
    rec = Recordings(queries=queries("sat-01"))
    twenty = [url(f"t{n}") for n in range(20)]
    put(rec, search("sat-01", "tavily", 1, twenty))
    rec.labels = [label("sat", u, "irrelevant") for u in twenty]
    assert compute_e1(rec).ceiling == {"sat-01/tavily": False}


def test_totals_per_exam_and_provider() -> None:
    totals = compute_e1(build()).totals
    assert totals["exam:sat/provider:tavily"] == 2
    assert totals["exam:sat/provider:brave"] == 4
    assert totals["provider:tavily"] == 2


def test_unique_gain_per_method() -> None:
    rec = build()
    gains = {m.method: m.unique_gain for m in compute_e1(rec).methods}
    assert gains == {
        "plain_tavily": 1,  # B
        "plain_brave": 0,  # A and D are listed elsewhere
        "brave_page2": 1,  # E
        "operator": 1,  # J
        "sitemap": 1,  # H
        "commoncrawl": 1,  # I
    }


def test_the_page_2_gain_counts_relevant_urls_no_other_method_found() -> None:
    assert compute_e1(build()).totals["page2_gain:sat"] == 2  # E and F


def test_share_of_verified_files_each_method_found() -> None:
    found = {m.method: m.verified_found for m in compute_e1(build()).methods}
    assert found["plain_tavily"] == 1
    assert found["sitemap"] == 2
    assert found["commoncrawl"] == 2
    assert found["brave_page2"] == 0
    overall = compute_e1(build()).all_methods
    assert overall["sat.verified_total"] == 3
    assert overall["sat.verified_found"] == 2
    assert overall["sat.verified_share"] == pytest.approx(2 / 3)


def test_e2_expected_files_join_the_verified_files() -> None:
    rec = build()
    hub = "https://satsuite.collegeboard.org/practice/paper"
    rec.hubs[hub] = HubRecording(
        url=hub, exam="sat", source="anchor", outcome="ok", recorded_at=T0
    )
    rec.expected[hub] = [ExpectedFile(url=D, role="paper")]
    assert compute_e1(rec).all_methods["sat.verified_total"] == 4


def test_an_incomplete_list_is_reported_incomplete_not_as_recall() -> None:
    rec = build()
    assert method(rec, "commoncrawl").complete is False
    assert method(rec, "sitemap").complete is True
    assert compute_e1(rec).all_methods["sat.complete"] is False


def test_operator_is_incomplete_when_either_of_its_lists_is() -> None:
    rec = build()
    key = next(k for k in rec.sites if k.endswith("operator_tavily"))
    rec.sites[key] = site(
        "sat", DOMAIN, "operator_tavily", [A], complete=False, reason="back-off"
    )
    assert method(rec, "operator").complete is False


def test_an_unconfirmed_suggestion_is_unlabelled_and_stops_the_eval() -> None:
    rec = build()
    rec.labels[2] = label("sat", C, "irrelevant", confirmed=False)
    with pytest.raises(UnconfirmedLabels, match="1 hits"):
        compute_e1(rec)


def test_allow_unlabelled_counts_them_apart_and_marks_the_result() -> None:
    rec = build()
    rec.labels[2] = label("sat", C, "irrelevant", confirmed=False)
    metrics = compute_e1(rec, allow_unlabelled=True)
    tavily = next(c for c in metrics.counts if c.provider == "tavily")
    assert tavily.unlabelled == 1 and tavily.irrelevant == 0
    assert metrics.labels_complete is False
    assert metrics.totals["unlabelled"] == 1


def test_a_site_candidate_without_a_label_also_counts_as_unlabelled() -> None:
    rec = build()
    rec.labels = [x for x in rec.labels if x.url != J]
    with pytest.raises(UnconfirmedLabels):
        compute_e1(rec)


def test_a_fully_labelled_set_is_complete() -> None:
    assert compute_e1(build()).labels_complete is True


def test_corrected_suggestions_are_counted() -> None:
    metrics = compute_e1(build())
    assert metrics.suggestion_corrections == 2  # B and E
    assert metrics.suggestion_correction_rate == pytest.approx(2 / 10)


def test_correction_rate_and_verified_share_are_reported_with_intervals() -> None:
    found = compute_e1(build()).intervals
    # Computed apart from this code with the Wilson formula, for 2 of 10 and 2 of 3.
    rate = found["suggestion_correction_rate"]
    assert (rate.part, rate.whole, rate.low, rate.high) == (2, 10, 0.0567, 0.5098)
    share = found["sat.verified_share"]
    assert (share.part, share.whole, share.low, share.high) == (2, 3, 0.2077, 0.9385)


def test_a_label_for_a_url_no_longer_recorded_counts_nowhere() -> None:
    rec = build()
    rec.labels.append(label("sat", url("gone"), "hub", suggested="irrelevant"))
    assert compute_e1(rec).suggestion_corrections == 2


def test_replay_is_deterministic_from_disk(tmp_path: Path) -> None:
    write(tmp_path, build())
    first = run_e1(tmp_path, allow_unlabelled=False, now=T0)
    second = run_e1(tmp_path, allow_unlabelled=False, now=T0)
    assert first == second
    assert first.mode == "replay" and first.recordings_version


def test_the_table_names_incomplete_methods_and_the_provider_ceiling(
    tmp_path: Path,
) -> None:
    write(tmp_path, build())
    text = table(run_e1(tmp_path, allow_unlabelled=False, now=T0))
    assert "INCOMPLETE: a lower bound, not recall" in text
    assert "provider ceiling" in text and "labels_complete: True" in text
    assert "suggestions corrected: 2, rate 0.2 (95% CI 0.057 to 0.510, 2/10)" in text
    assert "sat.verified_share = 0.6667 (95% CI 0.208 to 0.939, 2/3)" in text


def test_the_command_prints_the_table_and_writes_a_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("crawler.evals.recall.cli.RESULTS", tmp_path / "results")
    write(tmp_path / "dumps", build())
    code = main(
        ["eval", "e1"],
        env={"CRAWLER_EVAL_DUMPS": str(tmp_path / "dumps")},
        now=lambda: T0,
    )
    printed = capsys.readouterr()
    assert code == 0 and "E1 discovery recall" in printed.out
    assert "e1 replay 1 of 1" in printed.err and "e1: finished" in printed.err
    assert len(list((tmp_path / "results").rglob("e1.json"))) == 1


def test_the_command_exits_7_when_hits_are_unlabelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("crawler.evals.recall.cli.RESULTS", tmp_path / "results")
    write(tmp_path / "dumps", build(labelled=False))
    env = {"CRAWLER_EVAL_DUMPS": str(tmp_path / "dumps")}
    assert main(["eval", "e1"], env=env, now=lambda: T0) == 7


def test_sampled_rejects_measure_what_the_relevance_rule_misses() -> None:
    rec = build()
    rejects = [url(f"form-{n}") for n in range(10)]
    put(rec, site("sat", DOMAIN, "sitemap", [A, D, G, H], rejected=rejects))
    before = compute_e1(build())
    with pytest.raises(UnconfirmedLabels):  # a person must label the sample too
        compute_e1(rec)
    rec.labels += [
        label("sat", u, "exam_file" if n < 2 else "irrelevant")
        for n, u in enumerate(rejects)
    ]
    metrics = compute_e1(rec)
    row = next(r for r in metrics.filter_misses if r.source == "sitemap")
    assert (row.rejected, row.labelled, row.missed, row.miss_rate) == (10, 10, 2, 0.2)
    assert row.ci_low == pytest.approx(0.0567, abs=1e-3)  # Wilson, 2 of 10
    assert row.ci_high == pytest.approx(0.5098, abs=1e-3)
    # A sampled reject was thrown away, so no method gets credit for finding it.
    assert metrics.methods == before.methods
    assert metrics.all_methods == before.all_methods


def test_a_list_recorded_before_the_sample_says_not_measured(tmp_path: Path) -> None:
    write(tmp_path, build())
    result = run_e1(tmp_path, allow_unlabelled=False, now=T0)
    assert isinstance(result.metrics, E1Metrics)
    assert all(r.rejected is None for r in result.metrics.filter_misses)
    assert "not measured (recorded before rejected URLs were sampled)" in table(result)


def test_an_interval_at_zero_misses_does_not_claim_certainty() -> None:
    share = rate(0, 30)
    assert share is not None
    assert share.low == pytest.approx(0.0, abs=1e-12)
    assert share.high == pytest.approx(0.1135, abs=1e-3)
