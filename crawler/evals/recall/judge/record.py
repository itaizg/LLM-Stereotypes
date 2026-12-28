"""A person's decisions on the judge's output, the spot-check and the stop rule.

Everything here is derived from ``labels.yaml``; there is no second state file, so a
reader can recompute the sample and the stop from the labels alone (research R14).

A save is one locked write: every answer is checked first, so one bad answer leaves the
file as it was, and the stop rule is applied to the result before it is written.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from crawler.contracts import Contract
from crawler.evals.recall.judge.items import ItemKey
from crawler.evals.recall.label import LABELS, WAIT_MESSAGE, read_labels, write_labels
from crawler.evals.recall.recordings import (
    HitLabel,
    JudgeRecord,
    LabelValue,
    RecordingError,
    dumps_lock,
)

MAX_ANSWERS = 100
View = Literal["queue", "recorded", "spot_check", "check_reference"]


class Decision(Contract):
    exam: str
    url: str
    label: LabelValue

    @property
    def key(self) -> ItemKey:
        return (self.exam, self.url)


class Save(Contract):
    """What the review page sends: the answers given in one view."""

    view: View
    labels_version: str
    run_id: str | None = None  # the benchmark whose "check reference" list was shown
    answers: tuple[Decision, ...] = Field(min_length=1, max_length=MAX_ANSWERS)

    @model_validator(mode="after")
    def _one_answer_per_item(self) -> Save:
        if len({answer.key for answer in self.answers}) != len(self.answers):
            raise ValueError("two answers for one item")
        if (self.view == "check_reference") != (self.run_id is not None):
            raise ValueError("run_id goes with the check_reference view, and only it")
        return self


@dataclass(frozen=True)
class Prompt:
    """The benchmark whose "check reference" list is open, and what is still on it."""

    run_id: str
    open: Collection[ItemKey]


# --- the spot-check and the stop rule (FR-028) ----------------------------------------


@dataclass(frozen=True)
class SpotRule:
    rate: float = 0.10  # share of the judge's labels a person is asked to check
    minimum: int = 30  # checks needed before the stop rule can fire
    limit: float = 0.05  # overturned share above which the judge stops recording
    seed: str = "spec-007"

    def samples(self, label: HitLabel) -> bool:
        """Decided by a hash of the item, so adding labels never changes the sample."""
        text = f"{label.exam}|{label.url}|{self.seed}"
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        return int.from_bytes(digest) < self.rate * 2 ** (8 * len(digest))

    def stops(self, tally: SpotTally) -> bool:
        enough = tally.checked >= self.minimum and tally.checked > 0
        return enough and tally.overturned / tally.checked > self.limit


@dataclass(frozen=True)
class SpotTally:
    checked: int
    overturned: int
    elsewhere: int  # overturned outside the spot-check: shown, never counted


def judge_record(label: HitLabel) -> JudgeRecord | None:
    """What the judge said about this label, also after a person replaced it."""
    return label.judge or label.overturned


def newest_gate(labels: Iterable[HitLabel], passed: str | None) -> str | None:
    """The benchmark whose labels are being checked now.

    ``passed`` is the newest benchmark on this computer that passed. It ends an earlier
    stop before the judge has recorded anything under it. A run id holds its start time,
    so the larger one is the newer one.
    """
    gates = {record.gate_run_id for label in labels if (record := judge_record(label))}
    return max(gates | ({passed} if passed else set()), default=None)


def spot_tally(labels: Iterable[HitLabel], gate_run_id: str | None) -> SpotTally:
    """The checks of labels one benchmark allowed: a new one starts a new count."""
    mine = [
        label
        for label in labels
        if (record := judge_record(label)) and record.gate_run_id == gate_run_id
    ]
    return SpotTally(
        checked=sum(label.spot_check is not None for label in mine),
        overturned=sum(label.spot_check == "overturned" for label in mine),
        elsewhere=sum(
            label.overturned is not None and label.spot_check is None for label in mine
        ),
    )


def to_check(label: HitLabel, rule: SpotRule) -> bool:
    """A sampled judge label that still counts and that nobody has checked."""
    waiting = label.source == "judge" and label.spot_check is None
    return waiting and not label.unverified and rule.samples(label)


def apply_stop(
    labels: Sequence[HitLabel], rule: SpotRule, passed: str | None
) -> list[HitLabel]:
    """While the stop holds, no judge label counts until a person has reviewed it."""
    if not rule.stops(spot_tally(labels, newest_gate(labels, passed))):
        return list(labels)
    return [
        _changed(label, unverified=True)
        if label.source == "judge" and label.spot_check is None
        else label
        for label in labels
    ]


# --- what a decision does to a label --------------------------------------------------


def _changed(label: HitLabel, /, **fields: object) -> HitLabel:
    """A new label, checked again: ``model_copy`` would skip the provenance rules."""
    return HitLabel.model_validate({**dict(label), **fields})


def _by_person(
    label: HitLabel, value: LabelValue, now: datetime, **fields: object
) -> HitLabel:
    """``value`` is the person's; a judge record it contradicts is kept (FR-026)."""
    replaced = label.judge if value != label.label else None
    return _changed(
        label,
        **{
            "label": value,
            "confirmed": True,
            "confirmed_at": now,
            "source": "person",
            "judge": None,
            "overturned": replaced or label.overturned,
            "unverified": None,
            **fields,
        },
    )


def decide(
    view: View,
    label: HitLabel,
    value: LabelValue,
    *,
    prompt: Prompt | None,
    rule: SpotRule,
    now: datetime,
) -> HitLabel:
    """The label after one answer, or ``RecordingError`` if it is not in that view."""
    counted = label.source == "judge" and not label.unverified
    if view == "queue" and (not label.confirmed or label.unverified):
        return _by_person(label, value, now)
    if view == "recorded" and counted and value != label.label:
        checked = "overturned" if label.spot_check else None
        return _by_person(label, value, now, spot_check=checked)
    if view == "spot_check" and to_check(label, rule):
        if value == label.label:
            return _changed(label, spot_check="confirmed")
        return _by_person(label, value, now, spot_check="overturned")
    if view == "check_reference" and prompt and (label.exam, label.url) in prompt.open:
        return _by_person(label, value, now, prompted_by_judge=prompt.run_id)
    raise RecordingError(
        f"nothing was saved: {label.exam} {label.url} has nothing to decide "
        f"in the {view.replace('_', ' ')} view"
    )


# --- the write ------------------------------------------------------------------------


def labels_version(root: Path) -> str:
    """Names the labels a page was built from, so a save can spot a later change."""
    path = root / LABELS
    return hashlib.sha256(path.read_bytes() if path.is_file() else b"").hexdigest()


def save_decisions(
    root: Path,
    save: Save,
    *,
    prompt: Prompt | None,
    rule: SpotRule,
    now: datetime,
    passed: str | None = None,
) -> list[HitLabel]:
    """Write every answer of ``save`` at once and return all labels as they now are."""
    with dumps_lock(root, notify=[WAIT_MESSAGE]):
        if labels_version(root) != save.labels_version:
            raise RecordingError(
                "nothing was saved: the labels changed after this page loaded them"
            )
        if save.run_id and (prompt is None or prompt.run_id != save.run_id):
            raise RecordingError(
                "nothing was saved: there is a newer benchmark than the one shown"
            )
        rows = read_labels(root)
        labels = {(label.exam, label.url): label for label in rows}
        if len(labels) != len(rows):
            raise RecordingError("nothing was saved: two labels for one address")
        for answer in save.answers:
            if answer.key not in labels:
                raise RecordingError(
                    f"nothing was saved: no label for {answer.exam} {answer.url}"
                )
            labels[answer.key] = decide(
                save.view,
                labels[answer.key],
                answer.label,
                prompt=prompt,
                rule=rule,
                now=now,
            )
        result = apply_stop(list(labels.values()), rule, passed)
        write_labels(root, result)
    return result
