"""The rule that turns two classifiers' verdicts into a label or a review (FR-024).

Why it is this strict: one model's confidence is not assumed to be calibrated
(spec, Assumptions). A label is recorded only when both models give the same label and
both say they are sure; every other case goes to a person, with the reason it went.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from crawler.evals.recall.judge.classify import Verdict
from crawler.evals.recall.recordings import LabelValue

Route = Literal["record", "review"]
Because = Literal["disagree", "low_confidence", "missing_verdict"]


@dataclass(frozen=True)
class CombinedVerdict:
    """What to do with one item. ``label`` is set only when it will be recorded."""

    exam: str
    url: str
    label: LabelValue | None
    route: Route
    queued_because: Because | None


def combine(
    a: Verdict | None, b: Verdict | None, *, exam: str, url: str
) -> CombinedVerdict:
    """``record`` iff both have a label, it is the same one, and both are ``high``.

    A review has one reason, the first that applies: the two labels differ
    (``disagree``); else some verdict that exists is ``low`` (``low_confidence``);
    else a classifier gave no verdict (``missing_verdict``). The order puts the most
    informative
    reason first: a disagreement says the item is truly hard, a missing verdict may only
    be an overloaded service.
    """
    given = [v for v in (a, b) if v is not None and v.label is not None]
    labels = {v.label for v in given}
    if len(given) == 2 and len(labels) > 1:
        return CombinedVerdict(exam, url, None, "review", "disagree")
    if any(v.confidence == "low" for v in given):
        return CombinedVerdict(exam, url, None, "review", "low_confidence")
    if len(given) < 2:
        return CombinedVerdict(exam, url, None, "review", "missing_verdict")
    return CombinedVerdict(exam, url, given[0].label, "record", None)
