"""What the judge is asked about, and what it is scored against (spec 007).

An *item* is one recorded URL (a search hit or a site-index candidate) under one exam.
The *scored set* is the part of the reference labels the benchmark may use: it leaves
out the worked examples shown to the models (their answers would leak, FR-030) and the
corrections a person made after the judge flagged a reference label (FR-029), and it
records a fingerprint of what was scored so two benchmarks can be compared fairly.

``definitions.yaml`` is read here. A run that sends requests to a model refuses until
the owner has confirmed its worked examples (``require_confirmed_definitions``).
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml
from pydantic import model_validator

from crawler.contracts import Contract, normalise_url
from crawler.evals.recall.cli import Precondition
from crawler.evals.recall.recordings import (
    HitLabel,
    LabelValue,
    RecordingError,
    Recordings,
    UtcTime,
)

LABEL_VALUES: tuple[LabelValue, ...] = ("exam_file", "hub", "irrelevant")
DEFINITIONS_PATH = Path(__file__).with_name("definitions.yaml")
EXAMPLES_PER_LABEL = 2

Method = Literal["search", "site"]
NotReadReason = Literal[
    "robots",
    "terms",
    "refused",
    "gone",
    "unreachable",
    "rate_limited",
    "script_only",
    "pdf_unparsed",
    "flagged_injection",
    "too_large",
    "unsupported_type",
]
ItemKey = tuple[str, str]  # (exam, normalised url): the identity of an item and a label


class PageExcerpt(Contract):
    """The text sent to the models for one URL, cached once per URL (research R4)."""

    url: str
    fetched_at: UtcTime
    status: Literal["read", "not_read"]
    not_read_reason: NotReadReason | None = None
    kind: Literal["web_page", "pdf"] | None = None
    title: str = ""
    text: str = ""
    content_hash: str | None = None
    http_status: int | None = None  # what a failed request was answered with
    error: str | None = None  # or why it got no answer, such as "dns" or "timeout"

    @property
    def outcome(self) -> str:
        """``read``, or the reason the page was not read."""
        return self.not_read_reason or "read"

    @model_validator(mode="after")
    def _reason_matches_status(self) -> PageExcerpt:
        if (self.status == "not_read") != (self.not_read_reason is not None):
            raise ValueError("a page is not_read exactly when it has a reason")
        if self.status == "not_read" and (self.text or self.title):
            raise ValueError("a page that was not read has no text")
        return self


class JudgedItem(Contract):
    """One thing to label. ``page`` stays ``None`` until the page has been looked up."""

    exam: str
    url: str
    title: str = ""
    method: Method
    detail: str  # "search:tavily" or "site:sitemap": which index produced it
    page: PageExcerpt | None = None

    @property
    def key(self) -> ItemKey:
        return (self.exam, self.url)

    @property
    def page_outcome(self) -> str:
        return "not_looked_up" if self.page is None else self.page.outcome


@dataclass(frozen=True)
class Skipped:
    exam: str
    url: str
    reason: str


class WorkedExample(Contract):
    exam: str
    url: str
    label: LabelValue
    why: str

    @property
    def key(self) -> ItemKey:
        return (self.exam, normalise_url(self.url))


class LabelDefinitions(Contract):
    """``definitions.yaml``: the one source of both classifiers' instructions."""

    labels: dict[LabelValue, str]
    rules: tuple[str, ...]
    examples: tuple[WorkedExample, ...] = ()
    owner_confirmed: bool = False
    #: Says what changed once results had been seen. It goes into every report.
    changed_after_results: str = ""

    @model_validator(mode="after")
    def _every_label_is_defined(self) -> LabelDefinitions:
        missing = [name for name in LABEL_VALUES if not self.labels.get(name)]
        if missing:
            raise ValueError(f"no definition for: {', '.join(missing)}")
        if not self.rules:
            raise ValueError("no rules")
        return self


def load_definitions(path: Path = DEFINITIONS_PATH) -> LabelDefinitions:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise RecordingError(f"{path.name}: unreadable ({error})") from None
    return LabelDefinitions.model_validate(raw)


def require_confirmed_definitions(definitions: LabelDefinitions) -> LabelDefinitions:
    """Refuse unless the owner has confirmed the worked examples (FR-030).

    Called before any request to a model. ``--pages-only`` does not need it: it sends
    nothing to a model.
    """
    per_label = Counter(example.label for example in definitions.examples)
    short = [n for n in LABEL_VALUES if per_label[n] < EXAMPLES_PER_LABEL]
    if short:
        raise Precondition(
            f"the worked examples are not complete: {EXAMPLES_PER_LABEL} are needed "
            f"for each label, missing for {', '.join(short)} (definitions.yaml)"
        )
    if not definitions.owner_confirmed:
        raise Precondition(
            "the owner has not confirmed the worked examples: review them, then set "
            "owner_confirmed: true in definitions.yaml"
        )
    return definitions


# --- items from the recordings --------------------------------------------------------


def judged_items(rec: Recordings) -> tuple[list[JudgedItem], list[Skipped]]:
    """One item per (exam, normalised URL), in a stable order, and what was skipped.

    Search hits come first and the first source wins, as in ``recorded_hits``. A hit
    whose exam is not in the query set (or is empty) cannot be judged against anything:
    it is skipped with its reason and reported, never guessed.
    """
    exam_of = {q.id: q.exam for q in rec.queries.queries}
    known = set(exam_of.values())
    found: dict[ItemKey, JudgedItem] = {}
    skipped: dict[ItemKey, Skipped] = {}

    def add(
        exam: str | None, url: str, title: str, method: Method, detail: str
    ) -> None:
        key = (exam or "", normalise_url(url))
        if key in found or key in skipped:
            return
        if exam is None or exam not in known:
            skipped[key] = Skipped(exam or "", key[1], "unknown or missing exam")
            return
        found[key] = JudgedItem(
            exam=exam, url=key[1], title=title, method=method, detail=detail
        )

    for dump in rec.searches.values():
        for hit in dump.hits:
            add(
                exam_of.get(dump.query_id),
                hit.url,
                hit.title,
                "search",
                f"search:{dump.provider}",
            )
    for site in rec.sites.values():
        # The sampled rejects are labelled like any other hit; without them their labels
        # would be reported as no longer recorded.
        for url, title in (*site.candidates, *site.rejected_sample):
            add(site.exam, url, title or "", "site", f"site:{site.source}")
    return [found[k] for k in sorted(found)], [skipped[k] for k in sorted(skipped)]


# --- the scored set -------------------------------------------------------------------


def reference_labels(labels: Iterable[HitLabel]) -> dict[ItemKey, HitLabel]:
    """The labels a benchmark is scored against: confirmed, and not made by the judge.

    A judge label is the thing being measured; scoring the judge against its own output
    would be circular. A person's decision, and a label of unknown provenance, count.
    """
    return {(x.exam, x.url): x for x in labels if x.confirmed and x.source != "judge"}


@dataclass(frozen=True)
class Scored:
    item: JudgedItem
    reference: LabelValue
    rule: LabelValue  # what the rule-based suggester said when the URL was recorded


@dataclass
class ScoredSet:
    rows: list[Scored]
    # reason -> how many reference labels were left out of scoring
    left_out: Counter[str] = field(default_factory=Counter)
    unrecorded: int = 0  # reference labels whose URL is no longer in the recordings
    skipped: list[Skipped] = field(default_factory=list)
    fingerprint: str = ""


def labels_fingerprint(rows: Iterable[tuple[str, str, str]]) -> str:
    """sha256 of the sorted ``(exam, url, label)`` rows (FR-029)."""
    text = "".join(f"{e}\t{u}\t{label}\n" for e, u, label in sorted(rows))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_scored_set(
    items: Sequence[JudgedItem],
    labels: Iterable[HitLabel],
    definitions: LabelDefinitions,
    *,
    skipped: Sequence[Skipped] = (),
    prompted_before: Mapping[ItemKey, LabelValue] | None = None,
) -> ScoredSet:
    """The reference labels the benchmark scores, with what was left out and why.

    ``prompted_before`` maps a label a person decided after a judge flagged it
    (``prompted_by_judge``) to the reference label it had *before* that decision, taken
    from the flagging report. A decision that changed the label, or one whose earlier
    label is unknown, is left out: it moved the reference toward the judge's answer.
    """
    prompted = prompted_before or {}
    by_key = {item.key: item for item in items}
    examples = {example.key for example in definitions.examples}
    result = ScoredSet(rows=[], skipped=list(skipped))
    for key, label in sorted(reference_labels(labels).items()):
        item = by_key.get(key)
        if item is None:
            result.unrecorded += 1
        elif key in examples:
            result.left_out["worked_example"] += 1
        elif label.prompted_by_judge is not None and prompted.get(key) != label.label:
            result.left_out["judge_prompted_correction"] += 1
        else:
            result.rows.append(Scored(item, label.label, label.suggested))
    result.fingerprint = labels_fingerprint(
        (r.item.exam, r.item.url, r.reference) for r in result.rows
    )
    return result
