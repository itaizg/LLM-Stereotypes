"""``crawler eval judge review``: what the review page shows and saves, as JSON.

The page itself is in the run console, which may not import the crawler: it runs this
command and passes the JSON on (contracts/review-page.md). So the rules about labels
stay here, and work without the console. Free: no model and no web request.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from collections.abc import Collection, Iterable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from crawler.contracts import Contract
from crawler.evals.recall.cli import EXIT_OK, UsageProblem, dumps_root
from crawler.evals.recall.judge import JUDGE_RESULTS
from crawler.evals.recall.judge.benchmark import (
    BenchmarkReport,
    Rate,
    read_report,
    wilson,
)
from crawler.evals.recall.judge.classify import (
    ClassifierName,
    RunStore,
    Verdict,
    instructions_fingerprint,
)
from crawler.evals.recall.judge.combine import combine
from crawler.evals.recall.judge.items import (
    LABEL_VALUES,
    ItemKey,
    JudgedItem,
    judged_items,
    load_definitions,
)
from crawler.evals.recall.judge.record import (
    Prompt,
    Save,
    SpotRule,
    judge_record,
    labels_version,
    newest_gate,
    save_decisions,
    spot_tally,
    to_check,
)
from crawler.evals.recall.recordings import (
    ConfidenceLevel,
    HitLabel,
    LabelValue,
    RecordingError,
    load_tree,
)

MAX_SAVE_CHARS = 1_000_000
BOTH: tuple[ClassifierName, ...] = ("a", "b")
# Long lists the page does not show: they are in the run's report files.
NOT_SHOWN = {"requests", "disagreements", "check_reference"}

Because = Literal[
    "disagree", "low_confidence", "missing_verdict", "not_recorded", "unverified"
]
Pair = dict[ClassifierName, "Answer | None"]


class Answer(Contract):
    """One classifier's answer, wherever it was kept."""

    model: str
    label: LabelValue | None
    confidence: ConfidenceLevel
    reason: str


class Row(Contract):
    exam: str
    url: str
    title: str
    method: str
    label: LabelValue
    verdicts: Pair
    because: Because | None = None
    spot_check: Literal["confirmed", "overturned"] | None = None


class SpotCheck(Contract):
    rows: list[Row]
    overturned: Rate
    needed: int
    limit: float
    stopped: bool
    elsewhere: int


class CheckReference(Contract):
    run_id: str
    rows: list[Row]
    decided: int


class State(Contract):
    labels_version: str
    queue: list[Row]
    unjudged: int
    recorded: list[Row]
    spot_check: SpotCheck
    check_reference: CheckReference | None
    report: dict[str, Any] | None
    rules_changed: bool


# --- what earlier runs left -----------------------------------------------------------


def _run_dirs(results_root: Path, name: str) -> list[Path]:
    """Runs that have the file ``name``, oldest first: a folder is named by its time."""
    return sorted(path.parent for path in results_root.glob(f"judge*/{name}"))


def load_report(directory: Path) -> BenchmarkReport:
    return load_report_file(directory / "report.json")


def load_report_file(path: Path) -> BenchmarkReport:
    try:
        return read_report(path)
    except (OSError, ValueError) as error:
        name = f"{path.parent.name}/{path.name}"
        raise RecordingError(
            f"{name} cannot be read ({type(error).__name__})"
        ) from None


def newest_passed(results_root: Path) -> str | None:
    """The newest benchmark that passed: it alone may let the judge record labels."""
    for directory in reversed(_run_dirs(results_root, "report.json")):
        report = load_report(directory)
        if report.passed:
            return report.run_id
    return None


def _rules_changed(directory: Path) -> bool:
    """True unless the run says it used today's label rules; the first runs do not."""
    try:
        plan = json.loads(RunStore(directory).plan_path.read_text(encoding="utf-8"))
        used = plan["instructions"]
    except (OSError, ValueError, KeyError, TypeError):
        return True
    return used != instructions_fingerprint(load_definitions())


def _newest_verdicts(
    results_root: Path, wanted: Collection[ItemKey]
) -> dict[ItemKey, dict[ClassifierName, Verdict]]:
    """Both verdicts of each wanted item, from the newest run that has any for it."""
    newest: dict[ItemKey, dict[ClassifierName, Verdict]] = {}
    if not wanted:
        return newest
    for directory in _run_dirs(results_root, "verdicts.jsonl"):
        of_run: dict[ItemKey, dict[ClassifierName, Verdict]] = {}
        for verdict in RunStore(directory).latest().values():
            if verdict.pass_no == 1 and verdict.key in wanted:
                of_run.setdefault(verdict.key, {})[verdict.classifier] = verdict
        newest |= of_run
    return newest


def prompted_before(
    labels: Iterable[HitLabel], results_root: Path
) -> dict[ItemKey, LabelValue]:
    """The reference label each judge-prompted decision was made about (FR-029).

    It comes from the report that prompted it. If that report is gone the label is not
    in the result, and the benchmark leaves the item out.
    """
    prompted = {
        (label.exam, label.url): label.prompted_by_judge
        for label in labels
        if label.prompted_by_judge
    }
    before: dict[ItemKey, LabelValue] = {}
    if not prompted:
        return before
    for directory in _run_dirs(results_root, "report.json"):
        report = load_report(directory)
        for item in report.check_reference:
            key = (item.exam, item.url)
            if prompted.get(key) == report.run_id:
                # The report keeps it as plain text; narrow it to a label.
                before.update((key, v) for v in LABEL_VALUES if v == item.reference)
    return before


# --- the state ------------------------------------------------------------------------


def _recorded_answers(label: HitLabel) -> Pair:
    record = judge_record(label)
    if record is None:
        return {"a": None, "b": None}
    models, labels = record.models, record.labels
    confidence, reasons = record.confidence, record.reasons
    return {
        "a": Answer(
            model=models.a,
            label=labels.a,
            confidence=confidence.a,
            reason=reasons.a,
        ),
        "b": Answer(
            model=models.b,
            label=labels.b,
            confidence=confidence.b,
            reason=reasons.b,
        ),
    }


def _row(label: HitLabel, item: JudgedItem | None, verdicts: Pair, **more: Any) -> Row:
    return Row(
        exam=label.exam,
        url=label.url,
        title=item.title if item else "",
        method=item.detail if item else "",
        label=label.label,
        verdicts=verdicts,
        **more,
    )


def _queue_row(
    label: HitLabel, item: JudgedItem, found: Mapping[ClassifierName, Verdict]
) -> Row:
    a, b = found.get("a"), found.get("b")
    combined = combine(a, b, exam=label.exam, url=label.url)
    answers: Pair = {
        name: Answer(
            model=verdict.model,
            label=verdict.label,
            confidence=verdict.confidence,
            reason=verdict.reason,
        )
        if (verdict := found.get(name))
        else None
        for name in BOTH
    }
    # Agreed and still unconfirmed: the judge was not allowed to record it.
    because: Because = combined.queued_because or "not_recorded"
    return _row(label, item, answers, because=because)


def _check_reference(
    report: BenchmarkReport,
    labels: Mapping[ItemKey, HitLabel],
    items: Mapping[ItemKey, JudgedItem],
) -> CheckReference:
    """The report's list without what a person has already decided on such a list."""
    rows, decided = [], 0
    for found in report.check_reference:
        key = (found.exam, found.url)
        label = labels.get(key)
        if label is None:
            continue
        if label.prompted_by_judge:
            decided += 1
            continue
        if label.label != found.reference:
            continue  # changed since: this is no longer what the benchmark contradicted
        answers: Pair = {
            name: Answer.model_validate(
                {
                    "model": report.models[name],
                    "label": found.label,
                    "confidence": "high",
                    "reason": found.reasons.get(name, ""),
                }
            )
            for name in BOTH
        }
        rows.append(_row(label, items.get(key), answers))
    return CheckReference(run_id=report.run_id, rows=rows, decided=decided)


def build_state(
    labels: Iterable[HitLabel],
    items: Mapping[ItemKey, JudgedItem],
    *,
    version: str,
    results_root: Path,
    rule: SpotRule,
) -> State:
    by_key = {(label.exam, label.url): label for label in labels}
    open_ = {k for k, label in by_key.items() if not label.confirmed and k in items}
    verdicts = _newest_verdicts(results_root, open_)
    queue, recorded, sample = [], [], []
    for key, label in sorted(by_key.items()):
        item = items.get(key)
        if item is not None and key in verdicts:
            queue.append(_queue_row(label, item, verdicts[key]))
        elif label.source == "judge":
            answers = _recorded_answers(label)
            if label.unverified:
                queue.append(_row(label, item, answers, because="unverified"))
                continue
            row = _row(label, item, answers, spot_check=label.spot_check)
            recorded.append(row)
            if to_check(label, rule):
                sample.append(row)
    tally = spot_tally(
        by_key.values(), newest_gate(by_key.values(), newest_passed(results_root))
    )
    directory = next(iter(reversed(_run_dirs(results_root, "report.json"))), None)
    report = load_report(directory) if directory else None
    return State(
        labels_version=version,
        queue=queue,
        unjudged=len(open_) - len(verdicts),
        recorded=recorded,
        spot_check=SpotCheck(
            rows=sample,
            overturned=wilson(tally.overturned, tally.checked),
            needed=rule.minimum,
            limit=rule.limit,
            stopped=rule.stops(tally),
            elsewhere=tally.elsewhere,
        ),
        check_reference=_check_reference(report, by_key, items) if report else None,
        report=report.model_dump(mode="json", exclude=NOT_SHOWN) if report else None,
        rules_changed=directory is not None and _rules_changed(directory),
    )


# --- the command ----------------------------------------------------------------------


def read_save(text: str) -> Save:
    if len(text) > MAX_SAVE_CHARS:
        raise UsageProblem("the save is too large")
    try:
        return Save.model_validate_json(text)
    except ValidationError as error:
        first = error.errors(include_url=False, include_input=False)[0]
        where = ".".join(str(part) for part in first["loc"])
        raise UsageProblem(f"not a save: {where} {first['msg']}".strip()) from None


def spot_rule(args: argparse.Namespace) -> SpotRule:
    if not 0 < args.spot_rate <= 1 or not 0 <= args.overturn_limit < 1:
        raise UsageProblem(
            "--spot-rate must be above 0 and at most 1, --overturn-limit from 0 to 1"
        )
    if args.spot_min < 1:
        raise UsageProblem("--spot-min must be at least 1")
    return SpotRule(args.spot_rate, args.spot_min, args.overturn_limit, args.spot_seed)


def _review(
    args: argparse.Namespace,
    env: Mapping[str, str],
    now: datetime,
    save: Save | None,
    results_root: Path,
) -> State:
    rule = spot_rule(args)
    root = Path(args.dumps) if args.dumps else dumps_root(env)
    version = labels_version(root)  # before the labels: a later change is then refused
    rec = load_tree(root)
    items = {item.key: item for item in judged_items(rec)[0]}

    def state(labels: Iterable[HitLabel], at: str) -> State:
        return build_state(
            labels, items, version=at, results_root=results_root, rule=rule
        )

    current = state(rec.labels, version)
    if save is None:
        return current
    listed = current.check_reference
    prompt = (
        Prompt(listed.run_id, {(row.exam, row.url) for row in listed.rows})
        if listed
        else None
    )
    labels = save_decisions(
        root,
        save,
        prompt=prompt,
        rule=rule,
        now=now,
        passed=newest_passed(results_root),
    )
    return state(labels, labels_version(root))


def run_review(
    args: argparse.Namespace,
    env: Mapping[str, str],
    now: datetime,
    *,
    results_root: Path = JUDGE_RESULTS,
) -> int:
    save = read_save(sys.stdin.read(MAX_SAVE_CHARS + 1)) if args.save else None
    # Standard output is the JSON alone; a wait for the lock prints a message.
    with contextlib.redirect_stdout(sys.stderr):
        state = _review(args, env, now, save, results_root)
    print(json.dumps(state.model_dump(mode="json"), ensure_ascii=False))
    return EXIT_OK
