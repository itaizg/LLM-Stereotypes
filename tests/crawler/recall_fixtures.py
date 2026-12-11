"""Small builders for recall-eval tests: recordings, labels and a tree on disk."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from crawler.evals.recall.recordings import (
    DumpHit,
    HitLabel,
    LabelValue,
    Query,
    QuerySet,
    Recordings,
    SearchDump,
    SiteCandidateList,
    SiteSource,
    write_tree,
)

T0 = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
DOMAIN = "satsuite.collegeboard.org"
BASE = f"https://{DOMAIN}/media/pdf"


def url(name: str, host: str = DOMAIN) -> str:
    return f"https://{host}/media/pdf/{name}.pdf"


def queries(*ids: str, exam: str = "sat") -> QuerySet:
    return QuerySet(
        version=1,
        queries=tuple(
            Query(id=i, exam=exam, lang="en", text=f"{exam} practice test {i}")
            for i in ids
        ),
    )


def search(
    query_id: str,
    provider: str,
    page: int,
    urls: list[str],
    *,
    start: int = 1,
) -> SearchDump:
    return SearchDump(
        query_id=query_id,
        provider=provider,  # type: ignore[arg-type]
        page=page,  # type: ignore[arg-type]
        recorded_at=T0,
        more_results_available=provider == "brave" and page == 1,
        hits=tuple(
            DumpHit(url=u, title=f"title {i}", rank=start + i)
            for i, u in enumerate(urls)
        ),
    )


def site(
    exam: str,
    domain: str,
    source: SiteSource,
    urls: list[str],
    *,
    complete: bool = True,
    reason: str | None = None,
) -> SiteCandidateList:
    return SiteCandidateList(
        exam=exam,
        domain=domain,
        source=source,
        recorded_at=T0,
        total_listed=len(urls) + 3,
        complete=complete,
        incomplete_reason=reason,
        crawl_id="CC-MAIN-2026-40" if source == "commoncrawl" else None,
        candidates=tuple((u, None) for u in urls),
    )


def label(
    exam: str,
    link: str,
    value: LabelValue,
    *,
    suggested: LabelValue | None = None,
    confirmed: bool = True,
) -> HitLabel:
    return HitLabel(
        exam=exam,
        url=link,
        label=value,
        suggested=suggested or value,
        confirmed=confirmed,
        confirmed_at=T0 if confirmed else None,
    )


def put(rec: Recordings, *dumps: SearchDump | SiteCandidateList) -> None:
    for item in dumps:
        if isinstance(item, SearchDump):
            rec.searches[f"search/{item.query_id}.{item.provider}.p{item.page}"] = item
        else:
            rec.sites[f"sites/{item.exam}/{item.domain}.{item.source}"] = item


def write(root: Path, rec: Recordings) -> str:
    """Write ``rec`` as a real tree (with its manifest); return the manifest hash."""
    return write_tree(root, rec, recorded_at=T0)
