"""Rule-based label suggestions for recorded hits (spec 005 FR-003a, research R3).

A person confirms or corrects every suggestion, and only confirmed labels count in E1.
The rule is the shared ``looks_relevant`` plus one suggestion-only fact: a document on
an official domain is probably an exam file even when its name carries no term. That
fact changes only what a person reviews; it never adds a URL to a run's worklist.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from crawler.contracts import normalise_url
from crawler.evals.recall.recordings import HitLabel, LabelValue, Recordings
from crawler.harvest import is_document_url, looks_relevant
from crawler.lexicon import Lexicon


@dataclass(frozen=True)
class Hit:
    """One recorded URL a person labels: the exam it was found for, and its title."""

    exam: str
    url: str
    title: str


def on_domain(url: str, domains: Collection[str]) -> bool:
    """True when the URL's host is one of ``domains`` or a subdomain of one."""
    host = (urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith(f".{d}") for d in domains)


def suggest_label(
    url: str, title: str, lexicon: Lexicon, domains: Collection[str] = ()
) -> LabelValue:
    """``exam_file``, ``hub`` or ``irrelevant`` for one URL and title."""
    if is_document_url(url):
        if looks_relevant(url, title, lexicon) or on_domain(url, domains):
            return "exam_file"
        return "irrelevant"
    return "hub" if looks_relevant(url, title, lexicon) else "irrelevant"


def recorded_hits(rec: Recordings) -> list[Hit]:
    """Every URL a person labels, once per (exam, URL), in a stable order.

    Search hits, site candidates, and the sample of URLs the relevance rule rejected.
    """
    exam_of = {q.id: q.exam for q in rec.queries.queries}
    found: dict[tuple[str, str], Hit] = {}
    for dump in rec.searches.values():
        exam = exam_of[dump.query_id]
        for hit in dump.hits:
            found.setdefault(
                (exam, normalise_url(hit.url)), Hit(exam, hit.url, hit.title)
            )
    for site in rec.sites.values():
        for url, title in (*site.candidates, *site.rejected_sample):
            found.setdefault(
                (site.exam, normalise_url(url)), Hit(site.exam, url, title or "")
            )
    return [found[key] for key in sorted(found)]


def merge_suggestions(
    existing: Iterable[HitLabel],
    hits: Iterable[Hit],
    lexicon: Lexicon,
    domains_by_exam: Mapping[str, Collection[str]],
) -> list[HitLabel]:
    """Keep every existing label; add each new URL as an unconfirmed suggestion.

    Labels for URLs no longer recorded stay: they count nowhere, but a person's answer
    is never thrown away by a refresh (recordings rule 4).
    """
    merged = {(label.exam, label.url): label for label in existing}
    for hit in hits:
        key = (hit.exam, normalise_url(hit.url))
        if key in merged:
            continue
        suggestion = suggest_label(
            hit.url, hit.title, lexicon, domains_by_exam.get(hit.exam, ())
        )
        merged[key] = HitLabel(
            exam=hit.exam,
            url=key[1],
            label=suggestion,
            suggested=suggestion,
            confirmed=False,
        )
    return [merged[key] for key in sorted(merged)]
