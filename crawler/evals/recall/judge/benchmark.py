"""Scoring the two classifiers against the reference labels, and the gate (FR-005/6/7).

Why a gate and not a score: the judge may only record labels without review if it is
measurably better than what we already have. "Better" is a causal-style question, so it
is answered the way the harness answers one: a paired, per-item contrast with a
bootstrap interval, a Holm correction across the contrasts made, and a refusal to call
a difference whose interval includes zero anything but "not distinguishable from noise".
The harness's own ``contrast_from_means`` and ``holm_correction`` do the statistics;
nothing here re-implements them.

Every rate carries a Wilson 95% interval. Items a classifier gave no answer for are
counted by cause and left out of that classifier's comparisons (FR-007): they are never
agreement and never disagreement.
"""

from __future__ import annotations

import json
import random
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path

from scipy.stats import binomtest

from crawler.contracts import Contract, redact_url
from crawler.evals.recall.judge.classify import ClassifierName, RequestRecord, Verdict
from crawler.evals.recall.judge.combine import combine
from crawler.evals.recall.judge.items import (
    LABEL_VALUES,
    ItemKey,
    Scored,
    ScoredSet,
)
from crawler.evals.recall.recordings import ConfidenceLevel
from harness.stats import ContrastResult, contrast_from_means, holm_correction

ALPHA = 0.05
N_BOOTSTRAP = 2_000
BOOTSTRAP_SEED = 20261221
STABILITY_SEED = 20261221
RULE = "rule"
BASELINE = "always-irrelevant"

NOTES = (
    "The reference labels were made by an AI, with the owner's review of its "
    "low-confidence items. Which label came from which is not recorded.",
    "A model's stated confidence is not assumed to be calibrated. It counts only "
    "through the measured agreement per confidence level.",
)


# --- rates ----------------------------------------------------------------------------


class Rate(Contract):
    """``k`` of ``n`` with a Wilson 95% interval; no rate or interval at n = 0."""

    k: int
    n: int
    rate: float | None = None
    low: float | None = None
    high: float | None = None

    def text(self) -> str:
        if self.rate is None or self.low is None or self.high is None:
            return f"{self.k} of {self.n} (no items)"
        return (
            f"{self.k}/{self.n} = {self.rate:.1%} "
            f"(95% CI {self.low:.1%} to {self.high:.1%})"
        )


def wilson(k: int, n: int) -> Rate:
    if n == 0:
        return Rate(k=k, n=n)
    interval = binomtest(k, n).proportion_ci(confidence_level=0.95, method="wilson")
    return Rate(k=k, n=n, rate=k / n, low=interval.low, high=interval.high)


# --- report contracts -----------------------------------------------------------------


class Check(Contract):
    """One gate check: what was measured, its interval, and the verdict in words."""

    name: str
    passed: bool
    text: str
    difference: float | None = None  # paired difference in agreement, 0..1
    ci_low: float | None = None
    ci_high: float | None = None
    p_raw: float | None = None  # McNemar, before Holm
    p_holm: float | None = None
    rate: Rate | None = None  # for the proportion checks


class ClassifierScore(Contract):
    classifier: ClassifierName
    model: str
    compared: int  # items with a verdict: the ones every rate below is over
    agreement: Rate
    confusion: dict[str, dict[str, int]]  # reference label -> classifier label -> items
    no_verdict: dict[str, int]  # cause -> items (FR-007)
    by_confidence: dict[str, Rate]  # agreement among its high / low verdicts
    rule_on_same_items: Rate


class ClassifierGate(Contract):
    vs_rule: Check
    vs_irrelevant: Check
    recall: Check
    passed: bool


class Combined(Contract):
    """The two classifiers together (FR-020, FR-024)."""

    both_labelled: int
    classifiers_agree: Rate  # same label, among items both gave a label for
    routed_to_review: Rate  # of all scored items
    recorded: int  # items both agreed on with high confidence
    wrong: int  # of those, labels that differ from the reference label
    unstable: (
        int  # of the rest, ones a re-run would not have recorded the same (FR-022)
    )
    high_confidence: Check


class ChangeRates(Contract):
    changed: Rate  # items whose label changed on the re-run, of items with both labels
    by_confidence: dict[str, Rate]  # by the first run's confidence level
    missing: int  # sampled items one of the two runs has no label for


class Stability(Contract):
    selected: int
    per_label: dict[str, int]
    per_classifier: dict[str, ChangeRates]


class CheckItem(Contract):
    """An item both classifiers labelled the same, with high confidence, against the
    reference label: the reference may be what is wrong (FR-029)."""

    exam: str
    url: str
    method: str
    reference: str
    label: str
    reasons: dict[str, str]


class Disagreement(Contract):
    exam: str
    url: str
    method: str
    reference: str
    rule: str
    verdicts: dict[str, str]  # classifier -> "label, confidence: reason"


class ItemCounts(Contract):
    total: int
    per_label: dict[str, int]
    pages: dict[str, int]  # "read" and each reason a page was not read
    page_read_share: Rate
    left_out: dict[str, int]
    unrecorded: int
    skipped: int


class RequestSummary(Contract):
    requests: int
    seconds: float
    retries: int
    input_tokens: int
    output_tokens: int
    by_status: dict[str, int]
    by_outcome: dict[str, int]
    cut_off: int = 0  # replies that met the output limit


class BenchmarkReport(Contract):
    run_id: str
    date: str
    models: dict[str, str]
    settings: dict[str, str | int | float | None]
    items: ItemCounts
    labels_fingerprint: str
    rule: Rate
    per_classifier: dict[str, ClassifierScore]
    gate: dict[str, ClassifierGate]
    combined: Combined
    stability: Stability
    check_reference: list[CheckItem]
    disagreements: list[Disagreement]
    requests: list[RequestRecord]
    request_summary: RequestSummary
    passed: bool
    failed_checks: list[str]
    notes: list[str]
    # At most this, over every start of the run; None when no limit was kept.
    cost_usd: float | None = None


# --- text for a contrast --------------------------------------------------------------


def _points(value: float) -> str:
    return f"{value * 100:+.1f} points"


def _contrast_check(
    name: str, who: str, control: str, result: ContrastResult, holm_p: float
) -> Check:
    """A pass needs all of: a positive difference, an interval above zero, and a
    Holm-adjusted p below 0.05. When the interval and the p disagree the check fails and
    the text says which one did not hold, with both numbers (FR-006)."""
    interval = f"95% CI {_points(result.ci_low)} to {_points(result.ci_high)}"
    numbers = (
        f"difference {_points(result.mean_diff)} ({interval}; "
        f"Holm-adjusted p = {holm_p:.3g})"
    )
    excludes_zero = result.ci_low > 0 or result.ci_high < 0
    if result.ci_high < 0:
        text = (
            f"{who} is worse than {control}: {numbers}; "
            "the interval is below zero. Fail."
        )
    elif not excludes_zero:
        text = f"{who} vs {control}: {numbers}, not distinguishable from noise. Fail."
    elif holm_p >= ALPHA:
        text = (
            f"{who} vs {control}: {numbers}. The interval excludes zero but the "
            f"Holm-adjusted p is not below {ALPHA}, so the check fails."
        )
    elif result.mean_diff <= 0:
        text = f"{who} vs {control}: {numbers}. The difference is not positive. Fail."
    else:
        text = f"{who} beats {control}: {numbers}. Pass."
    passed = result.mean_diff > 0 and result.ci_low > 0 and holm_p < ALPHA
    return Check(
        name=name,
        passed=passed,
        text=text,
        difference=result.mean_diff,
        ci_low=result.ci_low,
        ci_high=result.ci_high,
        p_raw=result.mcnemar_p,
        p_holm=holm_p,
    )


def _no_comparison(name: str, who: str) -> Check:
    return Check(
        name=name, passed=False, text=f"{who} gave no verdicts to compare. Fail."
    )


def _proportion_check(name: str, what: str, rate: Rate, target: float) -> Check:
    """Pass on the measured value; say so when the interval reaches below the mark."""
    if rate.rate is None or rate.low is None:
        return Check(
            name=name,
            passed=False,
            text=f"{what}: no items to measure: fail",
            rate=rate,
        )
    measured = f"{what} {rate.text()}, target {target:.0%}"
    if rate.rate < target:
        return Check(name=name, passed=False, text=f"{measured}: fail", rate=rate)
    if rate.low < target:
        return Check(
            name=name,
            passed=True,
            text=f"{measured}: pass (interval includes {rate.low:.1%})",
            rate=rate,
        )
    return Check(name=name, passed=True, text=f"{measured}: pass", rate=rate)


# --- scoring --------------------------------------------------------------------------

Index = dict[tuple[ClassifierName, int, ItemKey], Verdict]
NAMES: tuple[ClassifierName, ...] = ("a", "b")


def _index(verdicts: Sequence[Verdict]) -> Index:
    """The last verdict per (classifier, pass, item): a resumed run's rows win."""
    return {(v.classifier, v.pass_no, v.key): v for v in verdicts}


def _pair_key(key: ItemKey) -> str:
    return f"{key[0]}\t{key[1]}"


def select_stability(
    rows: Sequence[Scored], per_label: int, seed: int = STABILITY_SEED
) -> list[ItemKey]:
    """``per_label`` items of each reference label (all of them when there are fewer),
    drawn with a seed so a resumed run re-runs the same items (FR-022)."""
    chosen: list[ItemKey] = []
    for label in LABEL_VALUES:
        pool = sorted(r.item.key for r in rows if r.reference == label)
        picker = random.Random(f"{seed}:{label}")
        chosen.extend(picker.sample(pool, min(per_label, len(pool))))
    return sorted(chosen)


def stability_per_label(total: int) -> int:
    """A re-run of ``total`` items is split evenly over the three reference labels."""
    return total // len(LABEL_VALUES)


def _score_classifier(
    name: ClassifierName, model: str, rows: Sequence[Scored], index: Index
) -> tuple[ClassifierScore, list[Scored]]:
    compared: list[Scored] = []
    confusion: dict[str, dict[str, int]] = {
        r: dict.fromkeys(LABEL_VALUES, 0) for r in LABEL_VALUES
    }
    no_verdict: Counter[str] = Counter()
    by_level: dict[ConfidenceLevel, list[int]] = {"high": [0, 0], "low": [0, 0]}
    for row in rows:
        verdict = index.get((name, 1, row.item.key))
        if verdict is None:
            no_verdict["not_sent"] += 1
            continue
        if verdict.label is None:
            no_verdict[verdict.reason] += 1
            continue
        compared.append(row)
        confusion[row.reference][verdict.label] += 1
        by_level[verdict.confidence][1] += 1
        if verdict.label == row.reference:
            by_level[verdict.confidence][0] += 1
    agree = sum(confusion[label][label] for label in LABEL_VALUES)
    score = ClassifierScore(
        classifier=name,
        model=model,
        compared=len(compared),
        agreement=wilson(agree, len(compared)),
        confusion=confusion,
        no_verdict=dict(sorted(no_verdict.items())),
        by_confidence={k: wilson(*v) for k, v in by_level.items()},
        rule_on_same_items=wilson(
            sum(r.rule == r.reference for r in compared), len(compared)
        ),
    )
    return score, compared


def _contrasts(
    name: ClassifierName, compared: Sequence[Scored], index: Index
) -> tuple[ContrastResult, ContrastResult] | None:
    if not compared:
        return None
    mine, rule, baseline = {}, {}, {}
    for row in compared:
        label = index[(name, 1, row.item.key)].label
        key = _pair_key(row.item.key)
        mine[key] = float(label == row.reference)
        rule[key] = float(row.rule == row.reference)
        baseline[key] = float(row.reference == "irrelevant")
    return (
        contrast_from_means(
            mine, rule, name, RULE, n_bootstrap=N_BOOTSTRAP, seed=BOOTSTRAP_SEED
        ),
        contrast_from_means(
            mine, baseline, name, BASELINE, n_bootstrap=N_BOOTSTRAP, seed=BOOTSTRAP_SEED
        ),
    )


def _recall(
    name: ClassifierName, rows: Sequence[Scored], index: Index, floor: float
) -> Check:
    hit = total = 0
    for row in rows:
        if row.reference != "exam_file":
            continue
        verdict = index.get((name, 1, row.item.key))
        if verdict is None or verdict.label is None:
            continue
        total += 1
        hit += verdict.label == "exam_file"
    return _proportion_check(
        "exam_file recall", f"{name} exam_file recall", wilson(hit, total), floor
    )


def _method(row: Scored) -> str:
    return row.item.detail


def _stability(
    rows: Sequence[Scored], index: Index, selected: Collection[ItemKey]
) -> Stability:
    chosen = [r for r in rows if r.item.key in selected]
    per_label = Counter(r.reference for r in chosen)
    per_classifier: dict[str, ChangeRates] = {}
    for name in NAMES:
        changed = [0, 0]
        by_level: dict[str, list[int]] = {"high": [0, 0], "low": [0, 0]}
        missing = 0
        for row in chosen:
            first = index.get((name, 1, row.item.key))
            again = index.get((name, 2, row.item.key))
            if (
                first is None
                or again is None
                or first.label is None
                or again.label is None
            ):
                missing += 1
                continue
            moved = first.label != again.label
            changed[1] += 1
            changed[0] += moved
            by_level[first.confidence][1] += 1
            by_level[first.confidence][0] += moved
        per_classifier[name] = ChangeRates(
            changed=wilson(*changed),
            by_confidence={k: wilson(*v) for k, v in by_level.items()},
            missing=missing,
        )
    return Stability(
        selected=len(chosen),
        per_label={label: per_label.get(label, 0) for label in LABEL_VALUES},
        per_classifier=per_classifier,
    )


def _combined(
    rows: Sequence[Scored],
    index: Index,
    selected: Collection[ItemKey],
    target: float,
) -> tuple[Combined, list[CheckItem]]:
    both = agree = review = recorded = wrong = unstable = 0
    check_reference: list[CheckItem] = []
    for row in rows:
        key = row.item.key
        a, b = index.get(("a", 1, key)), index.get(("b", 1, key))
        verdict = combine(a, b, exam=row.item.exam, url=row.item.url)
        if (
            a is not None
            and b is not None
            and a.label is not None
            and b.label is not None
        ):
            both += 1
            agree += a.label == b.label
        if verdict.route == "review":
            review += 1
            continue
        recorded += 1
        if verdict.label != row.reference:
            wrong += 1
            assert a is not None and b is not None and verdict.label is not None
            check_reference.append(
                CheckItem(
                    exam=row.item.exam,
                    url=row.item.url,
                    method=_method(row),
                    reference=row.reference,
                    label=verdict.label,
                    reasons={"a": a.reason, "b": b.reason},
                )
            )
            continue
        # A verdict that a re-run would not have recorded the same way counts as a
        # miss. With no re-run answer from both classifiers there is nothing to compare.
        a2, b2 = index.get(("a", 2, key)), index.get(("b", 2, key))
        if key in selected and a2 is not None and b2 is not None:
            again = combine(a2, b2, exam=row.item.exam, url=row.item.url)
            if not (again.route == "record" and again.label == verdict.label):
                unstable += 1
    check = _proportion_check(
        "high-confidence agreement",
        "combined high-confidence agreement",
        wilson(recorded - wrong - unstable, recorded),
        target,
    )
    return (
        Combined(
            both_labelled=both,
            classifiers_agree=wilson(agree, both),
            routed_to_review=wilson(review, len(rows)),
            recorded=recorded,
            wrong=wrong,
            unstable=unstable,
            high_confidence=check,
        ),
        check_reference,
    )


def _summarise(requests: Sequence[RequestRecord]) -> RequestSummary:
    return RequestSummary(
        requests=len(requests),
        seconds=round(sum(r.seconds for r in requests), 1),
        retries=sum(r.retries for r in requests),
        input_tokens=sum(r.input_tokens or 0 for r in requests),
        output_tokens=sum(r.output_tokens or 0 for r in requests),
        by_status=dict(Counter(str(r.status) for r in requests)),
        by_outcome=dict(Counter(r.outcome for r in requests)),
        cut_off=sum(r.cut_off for r in requests),
    )


def score(
    scored: ScoredSet,
    verdicts: Sequence[Verdict],
    requests: Sequence[RequestRecord],
    *,
    run_id: str,
    date: str,
    models: Mapping[str, str],
    settings: Mapping[str, str | int | float | None],
    high_target: float,
    recall_floor: float,
    stability_keys: Collection[ItemKey] = (),
    incomplete: str | None = None,
    extra_notes: Sequence[str] = (),
) -> BenchmarkReport:
    """The whole report for one run. Reports only what the run produced: an item a
    classifier never answered is counted as such, not guessed at."""
    rows, index = scored.rows, _index(verdicts)
    per_classifier: dict[str, ClassifierScore] = {}
    compared: dict[str, list[Scored]] = {}
    for name in NAMES:
        per_classifier[name], compared[name] = _score_classifier(
            name,
            models.get(name, ""),
            rows,
            index,  # type: ignore[arg-type]
        )
    contrasts = {n: _contrasts(n, compared[n], index) for n in NAMES}
    raw = []
    for name in NAMES:
        pair = contrasts[name]
        raw += [pair[0].mcnemar_p, pair[1].mcnemar_p] if pair else [1.0, 1.0]
    adjusted = holm_correction(raw)
    gate: dict[str, ClassifierGate] = {}
    for slot, name in enumerate(NAMES):
        pair = contrasts[name]
        who = f"classifier {name}"
        if pair is None:
            vs_rule, vs_irrelevant = (
                _no_comparison("beats the rule", who),
                _no_comparison("beats always-irrelevant", who),
            )
        else:
            vs_rule = _contrast_check(
                "beats the rule", who, RULE, pair[0], adjusted[slot * 2]
            )
            vs_irrelevant = _contrast_check(
                "beats always-irrelevant",
                who,
                BASELINE,
                pair[1],
                adjusted[slot * 2 + 1],
            )
        recall = _recall(name, rows, index, recall_floor)
        gate[name] = ClassifierGate(
            vs_rule=vs_rule,
            vs_irrelevant=vs_irrelevant,
            recall=recall,
            passed=vs_rule.passed and vs_irrelevant.passed and recall.passed,
        )
    selected = set(stability_keys)
    combined, check_reference = _combined(rows, index, selected, high_target)
    pages = Counter(r.item.page_outcome for r in rows)
    items = ItemCounts(
        total=len(rows),
        per_label={
            label: sum(r.reference == label for r in rows) for label in LABEL_VALUES
        },
        pages=dict(sorted(pages.items())),
        page_read_share=wilson(pages.get("read", 0), len(rows)),
        left_out=dict(sorted(scored.left_out.items())),
        unrecorded=scored.unrecorded,
        skipped=len(scored.skipped),
    )
    failed = [
        f"{name}: {check.text}"
        for name in NAMES
        for check in (gate[name].vs_rule, gate[name].vs_irrelevant, gate[name].recall)
        if not check.passed
    ]
    if not combined.high_confidence.passed:
        failed.append(combined.high_confidence.text)
    if incomplete is not None:
        # A subset of the items can pass where the whole set would not.
        failed.append(f"the run is incomplete: {incomplete}")
    disagreements = _disagreements(rows, index)
    return BenchmarkReport(
        run_id=run_id,
        date=date,
        models=dict(models),
        settings=dict(settings),
        items=items,
        labels_fingerprint=scored.fingerprint,
        rule=wilson(sum(r.rule == r.reference for r in rows), len(rows)),
        per_classifier=per_classifier,
        gate=gate,
        combined=combined,
        stability=_stability(rows, index, selected),
        check_reference=check_reference,
        disagreements=disagreements,
        requests=list(requests),
        request_summary=_summarise(requests),
        passed=not failed,
        failed_checks=failed,
        notes=[*NOTES, *extra_notes],
    )


def _disagreements(rows: Sequence[Scored], index: Index) -> list[Disagreement]:
    found: list[Disagreement] = []
    for row in rows:
        verdicts: dict[str, str] = {}
        for name in NAMES:
            v = index.get((name, 1, row.item.key))  # type: ignore[arg-type]
            if v is not None and v.label is not None and v.label != row.reference:
                verdicts[name] = f"{v.label}, {v.confidence}: {v.reason}"
        if verdicts:
            found.append(
                Disagreement(
                    exam=row.item.exam,
                    url=row.item.url,
                    method=_method(row),
                    reference=row.reference,
                    rule=row.rule,
                    verdicts=verdicts,
                )
            )
    return found


# --- files ----------------------------------------------------------------------------


def _confusion_table(score_: ClassifierScore) -> list[str]:
    head = "| reference \\ answered | " + " | ".join(LABEL_VALUES) + " |"
    lines = [head, "|---|" + "---|" * len(LABEL_VALUES)]
    for ref in LABEL_VALUES:
        cells = " | ".join(str(score_.confusion[ref][a]) for a in LABEL_VALUES)
        lines.append(f"| {ref} | {cells} |")
    return lines


def render_markdown(report: BenchmarkReport) -> str:
    """The report a person reads. Same numbers as ``report.json``, in words."""
    trial = "test_run" in report.settings
    word = "PASSED" if report.passed else "FAILED"
    out = [f"# Judge {'test run' if trial else 'benchmark'} {report.run_id}", ""]
    out += [
        "**TEST RUN**: the numbers below mean nothing."
        if trial
        else f"**{word}**"
        + ("" if report.passed else ": the judge stays advice only."),
        "",
    ]
    for line in report.failed_checks:
        out.append(f"- {line}")
    out += [
        "",
        f"Date {report.date}. Models: "
        + ", ".join(f"{k} = {v}" for k, v in sorted(report.models.items()))
        + ".",
        "",
    ]
    out += ["## Settings", ""] + [
        f"- {k}: {v}" for k, v in sorted(report.settings.items())
    ]
    out += ["", f"Reference labels fingerprint: `{report.labels_fingerprint}`", ""]
    items = report.items
    out += [
        "## Items",
        "",
        f"- scored: {items.total} ("
        + ", ".join(f"{k} {v}" for k, v in items.per_label.items())
        + ")",
        "- pages: " + (", ".join(f"{k} {v}" for k, v in items.pages.items()) or "none"),
        f"- share of pages read: {items.page_read_share.text()}",
        "- left out: "
        + (", ".join(f"{k} {v}" for k, v in items.left_out.items()) or "none"),
        f"- reference labels whose URL is no longer recorded: {items.unrecorded}",
        f"- recorded URLs skipped (unknown exam): {items.skipped}",
        f"- the rule's agreement on all scored items: {report.rule.text()}",
        "",
    ]
    for name in NAMES:
        s, g = report.per_classifier[name], report.gate[name]
        out += [
            f"## Classifier {name}: {s.model}",
            "",
            f"Agreement with the reference labels: {s.agreement.text()} "
            f"({s.compared} items with a verdict).",
            f"The rule on the same items: {s.rule_on_same_items.text()}.",
            f"Agreement among its high verdicts: {s.by_confidence['high'].text()}; "
            f"among its low verdicts: {s.by_confidence['low'].text()}.",
            "No verdict: "
            + (", ".join(f"{k} {v}" for k, v in s.no_verdict.items()) or "none")
            + ".",
            "",
            *_confusion_table(s),
            "",
            f"**Gate: {'pass' if g.passed else 'fail'}**",
            "",
            f"- (a) {g.vs_rule.text}",
            f"- (b) {g.vs_irrelevant.text}",
            f"- (c) {g.recall.text}",
            "",
        ]
    c, stability = report.combined, report.stability
    out += [
        "## Both classifiers together",
        "",
        f"- the two classifiers give the same label: {c.classifiers_agree.text()}",
        f"- sent to review: {c.routed_to_review.text()}",
        f"- {c.high_confidence.text}",
        f"- recorded without review: {c.recorded}; "
        f"wrong against the reference: {c.wrong}; "
        f"would not have been recorded again on a re-run: {c.unstable}",
        "",
        "## Stability re-run",
        "",
        (
            f"{stability.selected} items re-run ("
            + ", ".join(f"{k} {v}" for k, v in stability.per_label.items())
            + ")."
            if stability.selected
            else "No items were re-run."
        ),
        "",
    ]
    for name, rates in stability.per_classifier.items():
        out.append(
            f"- classifier {name} changed its label: {rates.changed.text()}; "
            f"after a high verdict: {rates.by_confidence['high'].text()}; "
            f"after a low verdict: {rates.by_confidence['low'].text()}; "
            f"items without both labels: {rates.missing}"
        )
    out += ["", f"## Check the reference ({len(report.check_reference)})", ""]
    out += [
        f"- {x.exam} {redact_url(x.url)}: reference {x.reference}, both said {x.label}"
        for x in report.check_reference
    ]
    out += [
        "",
        f"## Disagreements with the reference ({len(report.disagreements)})",
        "",
    ]
    out += [
        f"- {d.exam} {redact_url(d.url)} ({d.method}): "
        f"reference {d.reference}, rule {d.rule}; "
        + "; ".join(f"{k}: {v}" for k, v in sorted(d.verdicts.items()))
        for d in report.disagreements
    ]
    r = report.request_summary
    out += [
        "",
        "## Requests",
        "",
        f"{r.requests} requests, {r.seconds}s in total, {r.retries} retries, "
        f"{r.input_tokens} tokens in, {r.output_tokens} tokens out. "
        f"By status: {r.by_status}. By outcome: {r.by_outcome}. "
        f"Cut off at the output limit: {r.cut_off}.",
        "",
        "Cost: "
        + ("not measured." if report.cost_usd is None else f"${report.cost_usd:.4f}."),
        "",
        "## Notes",
        "",
        *[f"- {note}" for note in report.notes],
        "",
    ]
    return "\n".join(out)


def write_report(report: BenchmarkReport, directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    payload = json.loads(report.model_dump_json())
    (directory / "report.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (directory / "report.md").write_text(render_markdown(report), encoding="utf-8")


def read_report(path: Path) -> BenchmarkReport:
    return BenchmarkReport.model_validate_json(path.read_text(encoding="utf-8"))
