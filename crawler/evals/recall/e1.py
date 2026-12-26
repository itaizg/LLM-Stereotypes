"""E1: how many relevant files does each discovery method find? (FR-004, FR-004a)

Pure replay over the committed recordings: no network, no clock, no randomness, so two
runs agree. "Relevant" means a person confirmed the label ``exam_file`` or ``hub``; an
unconfirmed suggestion is never relevant. It is reported as ``unlabelled`` and, unless
the caller allows it, stops the eval, because a number built on guesses is not a number
(FR-003a).

Why per (exam, domain): sitemaps and the Common Crawl index enumerate one site, so the
methods are comparable only on the same site. The domains are the ones the dump recorded
site lists for, which are the catalog's official domains.

The site lists hold only URLs that pass the relevance rule, so the counts per method say
nothing about files the rule rejects. ``filter_misses`` measures those separately, from
a labelled random sample of each list's rejected URLs. They never count as found.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from crawler.contracts import normalise_url
from crawler.evals.recall.intervals import intervals, shown
from crawler.evals.recall.progress import Progress, log, run_log
from crawler.evals.recall.recordings import (
    E1Count,
    E1FilterMiss,
    E1Method,
    E1Metrics,
    EvalResult,
    Provider,
    RecordingError,
    Recordings,
    SearchMethod,
    SiteSource,
    load_tree,
    recordings_version,
)
from crawler.evals.recall.suggest import on_domain, recorded_hits
from crawler.evals.structure import Rate, rate

PROVIDER_MAX = {"tavily": 20, "brave": 40}
RELEVANT = frozenset({"exam_file", "hub"})
METHODS: tuple[SearchMethod, ...] = (
    "plain_tavily",
    "plain_brave",
    "brave_page2",
    "operator",
    "sitemap",
    "commoncrawl",
)
SITE_METHOD: dict[SiteSource, SearchMethod] = {
    "operator_brave": "operator",
    "operator_tavily": "operator",
    "sitemap": "sitemap",
    "commoncrawl": "commoncrawl",
}
METHOD_ORDER = {source: rank for rank, source in enumerate(SITE_METHOD)}
Relevant = Callable[[str, str], bool]


class UnconfirmedLabels(RecordingError):
    """Hits that count in E1 have no confirmed label (the CLI exits 7)."""


def _verified(rec: Recordings) -> dict[str, set[str]]:
    """Per exam: the URLs a person verified (the ledger's) and the E2 expected files."""
    found: dict[str, set[str]] = defaultdict(set)
    for entry in rec.verified_index:
        found[entry.exam].add(normalise_url(entry.url))
    for hub_url, files in rec.expected.items():
        hub = rec.hubs.get(hub_url)
        if hub is not None:
            found[hub.exam].update(normalise_url(f.url) for f in files)
    return found


def _plain_method(provider: str, page: int) -> str:
    if provider == "tavily":
        return "plain_tavily"
    return "plain_brave" if page == 1 else "brave_page2"


def compute_e1(rec: Recordings, *, allow_unlabelled: bool = False) -> E1Metrics:
    """The E1 metrics for ``rec``; ``UnconfirmedLabels`` if a hit is unconfirmed."""
    confirmed = {(x.exam, x.url): x.label for x in rec.labels if x.confirmed}
    exam_of = {q.id: q.exam for q in rec.queries.queries}

    def is_relevant(exam: str, url: str) -> bool:
        return confirmed.get((exam, normalise_url(url))) in RELEVANT

    hits = recorded_hits(rec)
    present = {(h.exam, normalise_url(h.url)) for h in hits}
    unlabelled = {key for key in present if key not in confirmed}
    if unlabelled and not allow_unlabelled:
        raise UnconfirmedLabels(
            f"{len(unlabelled)} hits have no confirmed label: "
            "run `crawler eval label`, or pass --allow-unlabelled"
        )

    # Per (query, provider): every hit on every page, so Brave counts its top 40.
    grouped: dict[tuple[str, Provider], list[str]] = defaultdict(list)
    for dump in rec.searches.values():
        grouped[(dump.query_id, dump.provider)].extend(h.url for h in dump.hits)
    counts: list[E1Count] = []
    merged: dict[str, set[str]] = defaultdict(set)
    ceiling: dict[str, bool] = {}
    totals: dict[str, int] = defaultdict(int)
    for (query_id, provider), urls in sorted(grouped.items()):
        exam = exam_of[query_id]
        tally = {"exam_file": 0, "hub": 0, "irrelevant": 0, "unlabelled": 0}
        for url in urls:
            label = confirmed.get((exam, normalise_url(url)), "unlabelled")
            tally[label] += 1
            if label in RELEVANT:
                merged[query_id].add(normalise_url(url))
        counts.append(E1Count(query_id=query_id, provider=provider, **tally))
        ceiling[f"{query_id}/{provider}"] = len(urls) < PROVIDER_MAX[provider]
        relevant = tally["exam_file"] + tally["hub"]
        totals[f"exam:{exam}"] += relevant
        totals[f"provider:{provider}"] += relevant
        totals[f"exam:{exam}/provider:{provider}"] += relevant
    totals["unlabelled"] = len(unlabelled)

    methods, all_methods, shares = _by_method(rec, is_relevant, totals)
    in_use = [x for x in rec.labels if x.confirmed and (x.exam, x.url) in present]
    corrections = sum(1 for x in in_use if x.label != x.suggested)
    corrected = rate(corrections, len(in_use))
    return E1Metrics(
        counts=tuple(counts),
        merged_unique_relevant={q: len(u) for q, u in sorted(merged.items())},
        ceiling=dict(sorted(ceiling.items())),
        totals=dict(sorted(totals.items())),
        suggestion_corrections=corrections,
        suggestion_correction_rate=corrected.value if corrected else None,
        methods=methods,
        all_methods=all_methods,
        filter_misses=_filter_misses(rec, confirmed),
        intervals=intervals({"suggestion_correction_rate": corrected, **shares}),
        labels_complete=not unlabelled,
    )


def _filter_misses(
    rec: Recordings, confirmed: Mapping[tuple[str, str], str]
) -> tuple[E1FilterMiss, ...]:
    """Per site list: how many sampled rejects a person says were relevant after all.

    Per list and not pooled, because each list gives the same sample size whatever its
    length, so a plain pool would weigh a short list like a long one.
    """
    rows: list[E1FilterMiss] = []
    for site in sorted(
        rec.sites.values(), key=lambda s: (s.exam, s.domain, METHOD_ORDER[s.source])
    ):
        labels = [
            confirmed.get((site.exam, normalise_url(url)))
            for url, _ in site.rejected_sample
        ]
        labelled = sum(1 for x in labels if x is not None)
        missed = sum(1 for x in labels if x in RELEVANT)
        share = rate(missed, labelled)
        rows.append(
            E1FilterMiss(
                exam=site.exam,
                domain=site.domain,
                source=site.source,
                rejected=site.rejected_listed,
                labelled=labelled,
                missed=missed,
                miss_rate=share.value if share else None,
                ci_low=share.low if share else None,
                ci_high=share.high if share else None,
            )
        )
    return tuple(rows)


def _miss_line(row: E1FilterMiss) -> str:
    head = f"  {row.exam} {row.domain} {row.source}: "
    if row.rejected is None:
        return head + "not measured (recorded before rejected URLs were sampled)"
    if row.rejected == 0:
        return head + "nothing rejected"
    if row.miss_rate is None or row.ci_low is None or row.ci_high is None:
        return head + f"{row.rejected} rejected, no confirmed label in the sample"
    return head + (
        f"{row.missed} of {row.labelled} sampled were relevant = {row.miss_rate:.1%} "
        f"[95% CI {row.ci_low:.1%}, {row.ci_high:.1%}], {row.rejected} rejected"
    )


def _by_method(
    rec: Recordings, is_relevant: Relevant, totals: dict[str, int]
) -> tuple[
    tuple[E1Method, ...],
    dict[str, float | int | bool | None],
    dict[str, Rate | None],
]:
    """Per (exam, domain, method): relevant, unique gain and verified files found."""
    exam_of = {q.id: q.exam for q in rec.queries.queries}
    verified = _verified(rec)
    domains: dict[str, set[str]] = defaultdict(set)
    for site in rec.sites.values():
        domains[site.exam].add(site.domain)

    urls: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    complete: dict[tuple[str, str, str], bool] = {}
    plain: dict[tuple[str, str], set[str]] = defaultdict(set)
    for dump in rec.searches.values():
        exam = exam_of[dump.query_id]
        method = _plain_method(dump.provider, dump.page)
        plain[(exam, method)].update(normalise_url(h.url) for h in dump.hits)
        for domain in domains.get(exam, ()):
            complete.setdefault((exam, domain, method), True)
            urls[(exam, domain, method)].update(
                normalise_url(h.url) for h in dump.hits if on_domain(h.url, [domain])
            )
    listed: dict[str, set[str]] = defaultdict(set)
    for site in rec.sites.values():
        key = (site.exam, site.domain, SITE_METHOD[site.source])
        found = {normalise_url(u) for u, _ in site.candidates}
        urls[key] |= found
        listed[site.exam] |= found
        complete[key] = complete.get(key, True) and site.complete

    rows: list[E1Method] = []
    for exam in sorted(domains):
        for domain in sorted(domains[exam]):
            keys = {
                m: (exam, domain, m) for m in METHODS if (exam, domain, m) in complete
            }
            relevant = {
                m: {u for u in urls[k] if is_relevant(exam, u)} for m, k in keys.items()
            }
            official = {u for u in verified[exam] if on_domain(u, [domain])}
            for method, key in keys.items():
                others: set[str] = set().union(
                    *(r for m, r in relevant.items() if m != method)
                )
                rows.append(
                    E1Method(
                        exam=exam,
                        domain=domain,
                        method=method,
                        relevant=len(relevant[method]),
                        unique_gain=len(relevant[method] - others),
                        verified_found=len(urls[key] & official),
                        complete=complete[key],
                    )
                )

    all_methods: dict[str, float | int | bool | None] = {}
    shares: dict[str, Rate | None] = {}
    for exam in sorted(domains):
        mine = [r for r in rows if r.exam == exam]
        found_all: set[str] = set()
        for r in mine:
            found_all |= urls[(exam, r.domain, r.method)]
        official = {u for u in verified[exam] if on_domain(u, sorted(domains[exam]))}
        hit = found_all & official
        all_methods[f"{exam}.relevant"] = sum(
            1 for u in found_all if is_relevant(exam, u)
        )
        all_methods[f"{exam}.verified_total"] = len(official)
        all_methods[f"{exam}.verified_found"] = len(hit)
        share = shares[f"{exam}.verified_share"] = rate(len(hit), len(official))
        all_methods[f"{exam}.verified_share"] = share.value if share else None
        all_methods[f"{exam}.complete"] = all(r.complete for r in mine)
        # Page-2 gain over every host: relevant page-2 URLs no other method listed.
        rest = (
            listed[exam] | plain[(exam, "plain_tavily")] | plain[(exam, "plain_brave")]
        )
        gain = {u for u in plain[(exam, "brave_page2")] if is_relevant(exam, u)}
        totals[f"page2_gain:{exam}"] = len(gain - rest)
    return tuple(rows), all_methods, shares


def run_e1(
    root: Path, *, allow_unlabelled: bool, now: datetime | None = None
) -> EvalResult:
    rec = load_tree(root)
    return EvalResult(
        eval="e1",
        mode="replay",
        recordings_version=recordings_version(root),
        ran_at=now or datetime.now(UTC),
        metrics=compute_e1(rec, allow_unlabelled=allow_unlabelled),
    )


def table(result: EvalResult) -> str:
    m = result.metrics
    assert isinstance(m, E1Metrics)
    lines = [
        f"E1 discovery recall (replay, recordings {result.recordings_version[:12]})",
        "",
        "query             provider  exam_file  hub  irrelevant  unlabelled",
    ]
    for c in m.counts:
        cap = (
            "  provider ceiling" if m.ceiling.get(f"{c.query_id}/{c.provider}") else ""
        )
        lines.append(
            f"{c.query_id:<17} {c.provider:<8} {c.exam_file:>9} {c.hub:>4} "
            f"{c.irrelevant:>11} {c.unlabelled:>11}{cap}"
        )
    lines += ["", "merged unique relevant per query (both providers)"]
    lines += [f"  {q:<16} {n}" for q, n in m.merged_unique_relevant.items()]
    if m.methods:
        lines += ["", "exam / domain / method: relevant, unique gain, verified found"]
        for r in m.methods:
            note = "" if r.complete else "  INCOMPLETE: a lower bound, not recall"
            lines.append(
                f"  {r.exam} {r.domain} {r.method}: {r.relevant}, {r.unique_gain}, "
                f"{r.verified_found}{note}"
            )
    for name, value in m.all_methods.items():
        text = value
        if name.endswith(".verified_share"):
            text = shown(value, m.intervals.get(name))
        lines.append(f"  all methods {name} = {text}")
    if m.filter_misses:
        lines += ["", "relevance rule: exam files and hubs among the URLs it rejected"]
        lines += [_miss_line(row) for row in m.filter_misses]
    corrected = shown(
        m.suggestion_correction_rate, m.intervals.get("suggestion_correction_rate")
    )
    lines += [
        "",
        f"suggestions corrected: {m.suggestion_corrections}, rate {corrected}",
        f"labels_complete: {m.labels_complete}",
    ]
    return "\n".join(lines)


def handle_e1(args: Any, env: Any, now: datetime) -> int:
    from crawler.evals.recall.cli import dumps_root, emit

    root = dumps_root(env)
    with run_log(None):
        progress = Progress()
        progress.phase("e1 replay", 1)
        with progress.unit(str(root)):
            result = run_e1(root, allow_unlabelled=args.allow_unlabelled, now=now)
        log.info("e1: finished, %s", progress.status())
    emit(args, "e1", result.model_dump(mode="json"), table(result), now)
    return 0
