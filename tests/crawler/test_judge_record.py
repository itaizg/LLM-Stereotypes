"""A person's decisions, the spot-check sample and the stop rule (spec 007, US5)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from recall_fixtures import T0, label
from review_fixtures import GATE, judged, later, link, tree

from crawler.evals.recall.e1 import compute_e1
from crawler.evals.recall.judge.record import (
    Prompt,
    Save,
    SpotRule,
    View,
    apply_stop,
    decide,
    labels_version,
    model_family,
    newest_gate,
    save_decisions,
    spot_tally,
    to_check,
)
from crawler.evals.recall.label import read_labels, select_hubs, write_labels
from crawler.evals.recall.recordings import (
    HitLabel,
    LabelValue,
    RecordingError,
    load_tree,
)

RULE = SpotRule()
ALL = SpotRule(rate=1.0)
NOW = later(5)


def checked(count: int, overturned: int, *, gate: str = GATE) -> list[HitLabel]:
    """``count`` spot-checked judge labels, the first ``overturned`` of them changed."""
    return [
        decide(
            "spot_check",
            judged(f"https://{gate}.example/{n}", gate=gate),
            "irrelevant" if n < overturned else "hub",
            prompt=None,
            rule=ALL,
            now=NOW,
        )
        for n in range(count)
    ]


# --- the sample -----------------------------------------------------------------------


def test_the_sample_is_the_lowest_tenth_of_the_items_hashes() -> None:
    labels = [judged(link(n)) for n in range(400)]
    lowest = int("1" + "0" * 64, 16) // 10

    def by_hand(row: HitLabel) -> bool:
        text = f"sat|{row.url}|spec-007".encode()
        return int(hashlib.sha256(text).hexdigest(), 16) < lowest

    sample = [row.url for row in labels if to_check(row, RULE)]
    assert sample == [row.url for row in labels if by_hand(row)]
    assert 20 <= len(sample) <= 60


def test_only_judge_labels_that_count_and_are_unchecked_are_sampled() -> None:
    by_person = label("sat", link(0), "hub")
    withdrawn = HitLabel.model_validate({**dict(judged(link(1))), "unverified": True})

    assert to_check(judged(link(2)), ALL)
    assert not to_check(by_person, ALL)
    assert not to_check(withdrawn, ALL)
    assert not any(to_check(row, ALL) for row in checked(2, 1))


# --- the stop rule --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("count", "overturned", "stops"),
    [
        (30, 2, True),  # 6.7%
        (29, 29, False),  # too few checks to say anything
        (30, 1, False),  # 3.3%
        (40, 2, False),  # exactly 5% is still allowed
        (0, 0, False),
    ],
)
def test_the_stop_needs_thirty_checks_and_more_than_five_percent(
    count: int, overturned: int, stops: bool
) -> None:
    assert RULE.stops(spot_tally(checked(count, overturned), GATE)) is stops


def test_a_stop_withdraws_only_labels_nobody_has_reviewed() -> None:
    reviewed = checked(30, 2)
    waiting = [judged(link(n)) for n in range(3)]
    by_person = label("sat", link(9), "hub")

    after = apply_stop([*reviewed, *waiting, by_person], RULE, GATE)

    assert after[:30] == reviewed
    assert [row.unverified for row in after[30:33]] == [True] * 3
    assert after[33] == by_person


def test_labels_of_a_newer_benchmark_start_a_new_count() -> None:
    old = checked(30, 2)
    new = [judged(link(n), gate="judge_newer", at=later(24)) for n in range(3)]

    assert newest_gate([*old, *new], None) == "judge_newer"
    assert not any(row.unverified for row in apply_stop([*old, *new], RULE, None))


def test_a_newer_benchmark_that_passed_ends_the_stop_before_any_new_label() -> None:
    old = [*checked(30, 2), judged(link(0))]

    assert apply_stop(old, RULE, None)[-1].unverified
    assert not apply_stop(old, RULE, "judge_20270101-000000")[-1].unverified
    assert apply_stop(old, RULE, "judge_20260101-000000")[-1].unverified  # an older one


def test_overturns_outside_the_spot_check_are_shown_but_not_counted() -> None:
    overturned = decide(
        "recorded", judged(link(0)), "irrelevant", prompt=None, rule=RULE, now=NOW
    )
    tally = spot_tally([*checked(29, 1), overturned], GATE)

    assert (tally.checked, tally.overturned, tally.elsewhere) == (29, 1, 1)


# --- one decision ---------------------------------------------------------------------


def test_a_queued_item_becomes_the_persons_label() -> None:
    waiting = label("sat", link(0), "irrelevant", confirmed=False)

    after = decide("queue", waiting, "hub", prompt=None, rule=RULE, now=NOW)

    assert (after.label, after.confirmed, after.source) == ("hub", True, "person")
    assert after.confirmed_at == NOW
    assert after.judge is after.overturned is None


@pytest.mark.parametrize(("value", "keeps"), [("hub", False), ("irrelevant", True)])
def test_reviewing_a_withdrawn_label_clears_the_flag(
    value: LabelValue, keeps: bool
) -> None:
    before = judged(link(0))
    withdrawn = HitLabel.model_validate({**dict(before), "unverified": True})

    after = decide("queue", withdrawn, value, prompt=None, rule=RULE, now=NOW)

    assert after.unverified is None and after.counted
    assert after.source == "person"
    assert after.overturned == (before.judge if keeps else None)


def test_overturning_keeps_what_the_judge_said() -> None:
    before = judged(link(0))

    after = decide("recorded", before, "exam_file", prompt=None, rule=RULE, now=NOW)

    assert after.overturned == before.judge
    assert (after.label, after.source, after.judge) == ("exam_file", "person", None)


def test_changing_a_label_already_spot_checked_counts_as_overturned() -> None:
    [kept] = checked(1, 0)

    after = decide("recorded", kept, "irrelevant", prompt=None, rule=RULE, now=NOW)

    assert (kept.spot_check, after.spot_check) == ("confirmed", "overturned")


def test_a_check_reference_decision_names_the_benchmark_that_asked() -> None:
    row = label("sat", link(0), "hub")
    prompt = Prompt(GATE, {("sat", link(0))})

    after = decide(
        "check_reference", row, "irrelevant", prompt=prompt, rule=RULE, now=NOW
    )

    assert after.prompted_by_judge == GATE and after.source == "person"


@pytest.mark.parametrize("view", ["queue", "recorded", "spot_check", "check_reference"])
def test_an_item_that_is_not_in_the_view_is_refused(view: View) -> None:
    decided = label("sat", link(0), "hub")

    with pytest.raises(RecordingError, match="nothing to decide"):
        decide(view, decided, "hub", prompt=None, rule=RULE, now=NOW)


# --- the write ------------------------------------------------------------------------


def save_of(root: Path, view: str, answers: dict[str, LabelValue]) -> Save:
    return Save.model_validate(
        {
            "view": view,
            "labels_version": labels_version(root),
            "answers": [
                {"exam": "sat", "url": url, "label": value}
                for url, value in answers.items()
            ],
        }
    )


def files(root: Path) -> dict[str, bytes]:
    found = [p for p in root.rglob("*") if p.is_file() and p.name != ".lock"]
    return {str(p.relative_to(root)): p.read_bytes() for p in found}


def test_a_save_writes_only_the_decided_rows_and_the_tree_still_loads(
    tmp_path: Path,
) -> None:
    before = [label("sat", link(n), "hub", confirmed=n > 1) for n in range(4)]
    root = tree(tmp_path, before)

    save = save_of(root, "queue", {link(0): "irrelevant"})
    save_decisions(root, save, prompt=None, rule=RULE, now=NOW)

    after = {row.url: row for row in load_tree(root).labels}
    assert after[link(0)].label == "irrelevant" and after[link(0)].confirmed
    assert [after[row.url] for row in before[1:]] == before[1:]


@pytest.mark.parametrize("bad", [link(3), "https://site.example/unknown"])
def test_one_bad_answer_writes_nothing(tmp_path: Path, bad: str) -> None:
    labels = [label("sat", link(n), "hub", confirmed=n > 1) for n in range(4)]
    root = tree(tmp_path, labels)
    before = files(root)

    save = save_of(root, "queue", {link(0): "irrelevant", bad: "hub"})
    with pytest.raises(RecordingError, match="nothing was saved"):
        save_decisions(root, save, prompt=None, rule=RULE, now=NOW)

    assert files(root) == before


def test_labels_changed_since_the_page_loaded_are_not_overwritten(
    tmp_path: Path,
) -> None:
    labels = [label("sat", link(n), "hub", confirmed=False) for n in range(2)]
    root = tree(tmp_path, labels)
    first = save_of(root, "queue", {link(0): "irrelevant"})
    second = save_of(root, "queue", {link(1): "irrelevant"})
    save_decisions(root, first, prompt=None, rule=RULE, now=NOW)
    before = files(root)

    with pytest.raises(RecordingError, match="labels changed"):
        save_decisions(root, second, prompt=None, rule=RULE, now=NOW)

    assert files(root) == before


def test_two_labels_for_one_address_are_refused_not_dropped(tmp_path: Path) -> None:
    root = tree(tmp_path, [label("sat", link(0), "hub", confirmed=False)])
    write_labels(root, read_labels(root) * 2)
    before = files(root)

    with pytest.raises(RecordingError, match="two labels"):
        save_decisions(
            root,
            save_of(root, "queue", {link(0): "hub"}),
            prompt=None,
            rule=RULE,
            now=NOW,
        )

    assert files(root) == before


def test_the_save_that_reaches_the_limit_withdraws_the_rest(tmp_path: Path) -> None:
    waiting = [judged(link(n)) for n in range(5)]
    root = tree(tmp_path, [*checked(29, 1), *waiting])

    save = save_of(root, "spot_check", {link(0): "irrelevant"})
    save_decisions(root, save, prompt=None, rule=ALL, now=NOW)

    after = {row.url: row for row in read_labels(root)}
    assert after[link(0)].spot_check == "overturned"
    assert all(after[link(n)].unverified for n in range(1, 5))


# --- the evals ------------------------------------------------------------------------


def test_the_evals_leave_out_withdrawn_labels(tmp_path: Path) -> None:
    withdrawn = HitLabel.model_validate({**dict(judged(link(0))), "unverified": True})
    kept = judged(link(1))
    rec = load_tree(tree(tmp_path, [withdrawn, kept]))

    assert compute_e1(rec, allow_unlabelled=True).totals["unlabelled"] == 1
    hubs = {hub.url for hub in select_hubs(rec)}
    assert kept.url in hubs and withdrawn.url not in hubs
    assert withdrawn.confirmed_at == T0


# --- carry-over -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        ("gemini-3.6-flash", "gemini-3.8-flash", True),
        ("gemini-3.6-flash", "models/gemini-3.6-flash-preview", True),
        ("gpt-6.1-terra", "gpt-6.2-terra-2026-12-01", True),
        ("gemini-3.6-flash", "gemini-3.6-pro", False),
        ("gpt-6.1-terra", "gpt-6.1", False),
        ("gemini-3.6-flash", "gpt-6.1-terra", False),
    ],
)
def test_a_model_family_is_the_name_without_its_version(
    one: str, other: str, same: bool
) -> None:
    assert (model_family(one) == model_family(other)) is same
