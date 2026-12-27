"""E2: how many expected exam files does harvesting find on the hub set? (FR-006)

Pure replay: each recorded hub's links go through ``harvest``, the function the crawler
will run, and the files it keeps are scored against the files people listed in
``expected.yaml``. A hub's hop-1 pages are the ``hubs`` harvest returns that were
recorded too, so the eval measures the one-hop rule (R7) and not a separate list.

A blocked hub stays in the report with its outcome and is left out of the overall
numbers, because a site that refuses the crawler says nothing about harvesting. A
selected hub with no recording stops the eval: a missing hub must never read as a hub
that yielded nothing.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from crawler.contracts import normalise_url
from crawler.evals.recall.intervals import intervals, shown
from crawler.evals.recall.label import select_hubs
from crawler.evals.recall.progress import Progress, log, run_log
from crawler.evals.recall.recordings import (
    E2Hub,
    E2Metrics,
    EvalResult,
    HubRecording,
    RateInterval,
    RecordingError,
    Recordings,
    load_tree,
    recordings_version,
)
from crawler.evals.structure import Rate, rate
from crawler.harvest import harvest
from crawler.lexicon import Lexicon, load_lexicon


def _value(measured: Rate | None) -> float | None:
    return measured.value if measured else None


def harvested_files(
    hub: HubRecording, hubs: dict[str, HubRecording], lexicon: Lexicon
) -> dict[str, int]:
    """Normalised file URL → the smallest hop at which harvesting found it."""
    found: dict[str, int] = {}
    if hub.outcome != "ok":
        return found
    first = harvest(hub.links, lexicon, base_url=hub.url)
    for f in first.files:
        found.setdefault(f.url, 0)
    for page in first.hubs:
        child = hubs.get(page)
        if child is None or child.outcome != "ok":
            continue
        for f in harvest(child.links, lexicon, base_url=child.url).files:
            found.setdefault(f.url, 1)
    return found


def compute_e2(rec: Recordings, lexicon: Lexicon) -> E2Metrics:
    recorded = {normalise_url(h.url): h for h in rec.hubs.values()}
    expected = {normalise_url(u): files for u, files in rec.expected.items()}
    selected = select_hubs(rec)
    missing = [h.url for h in selected if normalise_url(h.url) not in recorded]
    if missing:
        raise RecordingError(
            f"{len(missing)} selected hubs have no recording "
            f"(first: {missing[0]}); run crawler eval dump --only hubs"
        )
    rows: list[E2Hub] = []
    totals = {"expected": 0, "harvested": 0, "true_positive": 0}
    blocked: list[str] = []
    for chosen in selected:
        hub = recorded[normalise_url(chosen.url)]
        found = harvested_files(hub, recorded, lexicon)
        wanted = {
            normalise_url(f.url) for f in expected.get(normalise_url(hub.url), [])
        }
        hits = wanted & found.keys()
        by_hop = {"0": 0, "1": 0}
        for url in hits:
            by_hop[str(found[url])] += 1
        measured = hub.outcome != "blocked"  # a refusal is not a yield of zero
        recall = rate(len(hits), len(wanted)) if measured else None
        precision = rate(len(hits), len(found)) if measured else None
        rows.append(
            E2Hub(
                url=hub.url,
                expected=len(wanted),
                harvested=len(found),
                true_positive=len(hits),
                recall=_value(recall),
                precision=_value(precision),
                by_hop=by_hop,
                outcome=hub.outcome,
                intervals=intervals({"recall": recall, "precision": precision}),
            )
        )
        if hub.outcome == "blocked":
            blocked.append(hub.url)
            continue
        totals["expected"] += len(wanted)
        totals["harvested"] += len(found)
        totals["true_positive"] += len(hits)
    # Files of one hub are found or missed together, so the real uncertainty of the
    # overall rates is wider than these intervals.
    recall = rate(totals["true_positive"], totals["expected"])
    precision = rate(totals["true_positive"], totals["harvested"])
    return E2Metrics(
        hubs=tuple(rows),
        recall=_value(recall),
        precision=_value(precision),
        intervals=intervals({"recall": recall, "precision": precision}),
        blocked=tuple(blocked),
    )


def run_e2(
    root: Path, *, now: datetime | None = None, lexicon: Lexicon | None = None
) -> EvalResult:
    return EvalResult(
        eval="e2",
        mode="replay",
        recordings_version=recordings_version(root),
        ran_at=now or datetime.now(UTC),
        metrics=compute_e2(load_tree(root), lexicon or load_lexicon()),
    )


def _pct(value: float | None, found: RateInterval | None) -> str:
    if value is None:
        return "n/a"
    if found is None:
        return f"{value:.0%} [no CI]"
    return f"{value:.0%} [{found.low:.0%}, {found.high:.0%}]"


def table(result: EvalResult) -> str:
    m = result.metrics
    assert isinstance(m, E2Metrics)
    lines = [
        f"E2 browse yield (replay, recordings {result.recordings_version[:12]})",
        "",
        "expected  harvested  found  hop0  hop1  "
        f"{'recall [95% CI]':>17}  {'precision [95% CI]':>18}  outcome  hub",
    ]
    for h in m.hubs:
        lines.append(
            f"{h.expected:>8} {h.harvested:>10} {h.true_positive:>6} "
            f"{h.by_hop.get('0', 0):>5} {h.by_hop.get('1', 0):>5} "
            f"{_pct(h.recall, h.intervals.get('recall')):>17}  "
            f"{_pct(h.precision, h.intervals.get('precision')):>18}  "
            f"{h.outcome:<7}  {h.url}"
        )
    lines += [
        "",
        "overall (hubs not blocked):",
        f"  recall {shown(m.recall, m.intervals.get('recall'))}",
        f"  precision {shown(m.precision, m.intervals.get('precision'))}",
        f"blocked: {len(m.blocked)}" + "".join(f"\n  {u}" for u in m.blocked),
    ]
    return "\n".join(lines)


def handle_e2(args: Any, env: Any, now: datetime) -> int:
    from crawler.evals.recall.cli import dumps_root, emit

    root = dumps_root(env)
    with run_log(None):
        progress = Progress()
        progress.phase("e2 replay", 1)
        with progress.unit(str(root)):
            result = run_e2(root, now=now)
        log.info("e2: finished, %s", progress.status())
    emit(args, "e2", result.model_dump(mode="json"), table(result), now)
    return 0
