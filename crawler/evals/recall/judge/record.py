"""What the judge may record, a person's decisions on it, and the stop rule.

Everything here is derived from ``labels.yaml``; there is no second state file, so a
reader can recompute the sample and the stop from the labels alone (research R14).

A save is one locked write: every answer is checked first, so one bad answer leaves the
file as it was, and the stop rule is applied to the result before it is written.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from crawler.contracts import Contract
from crawler.evals.recall.judge.benchmark import BenchmarkReport
from crawler.evals.recall.judge.classify import ClassifierName, Verdict
from crawler.evals.recall.judge.combine import combine
from crawler.evals.recall.judge.items import ItemKey
from crawler.evals.recall.label import LABELS, WAIT_MESSAGE, read_labels, write_labels
from crawler.evals.recall.recordings import (
    CarryOver,
    ConfidenceLevel,
    HitLabel,
    JudgeRecord,
    LabelValue,
    Pair,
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


def _by_key(rows: Sequence[HitLabel]) -> dict[ItemKey, HitLabel]:
    labels = {(label.exam, label.url): label for label in rows}
    if len(labels) != len(rows):
        raise RecordingError("nothing was saved: two labels for one address")
    return labels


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
        labels = _by_key(read_labels(root))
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


# --- what the judge may record (FR-003, FR-023, FR-028) -------------------------------

_VERSION = re.compile(r"v?\d")
_RELEASE = frozenset({"preview", "latest", "exp", "experimental"})


@dataclass(frozen=True)
class Gate:
    """The benchmark a labelling run relies on, and how far its pass carries."""

    report: BenchmarkReport
    carry_over: CarryOver
    models: Pair[str]  # the ones this run uses
    instructions: str  # the fingerprint of the label rules this run uses

    @property
    def run_id(self) -> str:
        return self.report.run_id

    @property
    def measured_on(self) -> Pair[str]:
        measured = self.report.models
        return Pair[str](a=measured.get("a", ""), b=measured.get("b", ""))


@dataclass(frozen=True)
class Recorded:
    count: int
    refusals: list[str]  # why nothing was recorded; empty when the judge was allowed


def model_family(name: str) -> str:
    """The model line without its version: what stays when a new release replaces it.

    Same family means the same words once the version numbers, dates and release words
    ("preview", "latest") are left out: ``gemini-3.6-flash`` and ``gemini-3.8-flash``
    are one family, ``gemini-3.6-flash`` and ``gemini-3.6-pro`` are two.
    """
    parts = re.split(r"[-_:/]", name.lower().removeprefix("models/"))
    return "-".join(p for p in parts if not _VERSION.match(p) and p not in _RELEASE)


def _carries(measured: str, chosen: str, carry_over: CarryOver) -> bool:
    if carry_over == "any":
        return True
    if carry_over == "family":
        return model_family(measured) == model_family(chosen)
    return measured == chosen


def gate_refusals(gate: Gate) -> list[str]:
    """Why this benchmark does not let the judge record; empty when it does."""
    report, measured, models = gate.report, gate.measured_on, gate.models
    found = []
    if not report.passed:
        failed = "; ".join(report.failed_checks) or "it names no failed check"
        found.append(f"benchmark {gate.run_id} did not pass: {failed}")
    if report.settings.get("instructions") != gate.instructions:
        found.append(
            f"benchmark {gate.run_id} was run under other label rules than today's"
        )
    for name, was, now in (("a", measured.a, models.a), ("b", measured.b, models.b)):
        if not _carries(was, now, gate.carry_over):
            found.append(
                f"--carry-over {gate.carry_over}: classifier {name} was measured on "
                f"{was}, not on {now}"
            )
    return found


def stop_refusals(
    labels: Sequence[HitLabel], gate_run_id: str, passed: str | None, rule: SpotRule
) -> list[str]:
    """Why the labels so far do not let the judge record more; empty when they do.

    Only the newest benchmark counts. Labels recorded under an older one would be left
    out of its spot-check, so the stop rule could never reach them.
    """
    newest = newest_gate(labels, max(gate_run_id, passed or ""))
    if newest and newest != gate_run_id:
        return [f"{newest} is a newer benchmark than {gate_run_id}: use that one"]
    tally = spot_tally(labels, gate_run_id)
    if not rule.stops(tally):
        return []
    return [
        f"the judge is stopped: {tally.overturned} of {tally.checked} spot-checked "
        "labels were overturned. A new benchmark must pass first"
    ]


def _judged(
    label: HitLabel, a: Verdict, b: Verdict, *, gate: Gate, run_id: str, now: datetime
) -> HitLabel:
    assert a.label is not None and b.label is not None  # ``combine`` said record
    record = JudgeRecord(
        models=Pair[str](a=a.model, b=b.model),
        labels=Pair[LabelValue](a=a.label, b=b.label),
        confidence=Pair[ConfidenceLevel](a=a.confidence, b=b.confidence),
        measured_on=gate.measured_on,
        gate_run_id=gate.run_id,
        run_id=run_id,
        reasons=Pair[str](a=a.reason, b=b.reason),
        carry_over=gate.carry_over,
        recorded_at=now,
    )
    return _changed(
        label,
        label=a.label,
        confirmed=True,
        confirmed_at=now,
        source="judge",
        judge=record,
    )


def record_verdicts(
    root: Path,
    verdicts: Mapping[ItemKey, Mapping[ClassifierName, Verdict]],
    *,
    gate: Gate,
    run_id: str,
    passed: str | None,
    rule: SpotRule,
    now: datetime,
) -> Recorded:
    """Record what both classifiers were sure of, in one locked write.

    The labels are read again here: a run takes long enough for a person to have
    confirmed some of these items, and a confirmed label is never changed (FR-003).
    """
    with dumps_lock(root, notify=[WAIT_MESSAGE]):
        before = read_labels(root)
        labels = _by_key(before)
        stopped = stop_refusals(before, gate.run_id, passed, rule)
        refusals = [*gate_refusals(gate), *stopped]
        count = 0
        for key, pair in verdicts.items():
            label, a, b = labels.get(key), pair.get("a"), pair.get("b")
            if refusals or label is None or label.confirmed or a is None or b is None:
                continue
            if combine(a, b, exam=label.exam, url=label.url).route == "record":
                labels[key] = _judged(label, a, b, gate=gate, run_id=run_id, now=now)
                count += 1
        after = apply_stop(list(labels.values()), rule, passed)
        if after != before:
            write_labels(root, after)
    return Recorded(count, refusals)
