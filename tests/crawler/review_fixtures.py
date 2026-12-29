"""A small world for the review page: labels, the runs that judged them, a report."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from pathlib import Path

from judge_fixtures import Case, world_recordings
from recall_fixtures import T0, write

from crawler.evals.recall.judge.benchmark import score, write_report
from crawler.evals.recall.judge.classify import (
    ClassifierName,
    RunStore,
    Verdict,
    instructions_fingerprint,
)
from crawler.evals.recall.judge.items import (
    JudgedItem,
    Scored,
    ScoredSet,
    load_definitions,
)
from crawler.evals.recall.recordings import (
    ConfidenceLevel,
    HitLabel,
    JudgeRecord,
    LabelValue,
    Pair,
)

GATE = "judge_20261223-141237"
MODELS: Mapping[ClassifierName, str] = {"a": "model-a", "b": "model-b"}


def record(
    value: LabelValue = "hub", *, gate: str = GATE, at: datetime = T0
) -> JudgeRecord:
    return JudgeRecord(
        models=Pair[str](a="model-a", b="model-b"),
        labels=Pair[LabelValue](a=value, b=value),
        confidence=Pair[ConfidenceLevel](a="high", b="high"),
        measured_on=Pair[str](a="search", b="search"),
        gate_run_id=gate,
        run_id="judge-label_1",
        reasons=Pair[str](a="a says so", b="b says so"),
        carry_over="family",
        recorded_at=at,
    )


def judged(
    link: str, value: LabelValue = "hub", *, gate: str = GATE, at: datetime = T0
) -> HitLabel:
    """A label the judge recorded and nobody has looked at."""
    return HitLabel(
        exam="sat",
        url=link,
        label=value,
        suggested=value,
        confirmed=True,
        confirmed_at=at,
        source="judge",
        judge=record(value, gate=gate, at=at),
    )


def link(n: int) -> str:
    return f"https://site.example/sat/{n:03d}"


def tree(root: Path, labels: Iterable[HitLabel]) -> Path:
    """Recordings that hold every labelled address, with these labels."""
    labels = list(labels)
    rec = world_recordings(
        [Case(x.exam, x.url, x.label, x.suggested, f"title {x.url}") for x in labels]
    )
    rec.labels = labels
    write(root, rec)
    return root


def item(url: str) -> JudgedItem:
    return JudgedItem(exam="sat", url=url, method="search", detail="search:tavily")


def said(
    classifier: ClassifierName,
    url: str,
    label: LabelValue | None,
    confidence: ConfidenceLevel = "high",
) -> Verdict:
    return Verdict(
        classifier=classifier,
        model=MODELS[classifier],
        exam="sat",
        url=url,
        label=label,
        confidence=confidence,
        reason=f"{classifier} says {label}",
        batch_id="b1",
    )


def judge_run(
    results: Path,
    run_id: str,
    verdicts: Iterable[Verdict],
    references: Mapping[str, LabelValue] | None = None,
) -> Path:
    """The files of one run; with ``references`` it is a benchmark with a report."""
    store = RunStore(results / run_id)
    verdicts = list(verdicts)
    store.append_verdicts(verdicts)
    store.write_plan({"instructions": instructions_fingerprint(load_definitions())})
    if references is not None:
        report = score(
            ScoredSet(
                [Scored(item(u), v, "irrelevant") for u, v in references.items()]
            ),
            verdicts,
            [],
            run_id=run_id,
            date="2026-12-23",
            models={"a": MODELS["a"], "b": MODELS["b"]},
            settings={},
            high_target=0.95,
            recall_floor=0.90,
        )
        write_report(report, store.directory)
    return store.directory


def later(hours: int) -> datetime:
    return T0 + timedelta(hours=hours)
