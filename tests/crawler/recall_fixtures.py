"""Small builders for recall-eval tests: recordings, labels, a tree and a fake web."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx

from crawler.evals.recall.recordings import (
    DumpHit,
    HitLabel,
    LabelValue,
    Provider,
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
    provider: Provider,
    page: Literal[1, 2],
    urls: list[str],
    *,
    start: int = 1,
) -> SearchDump:
    return SearchDump(
        query_id=query_id,
        provider=provider,
        page=page,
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
    rejected: list[str] | None = None,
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
        rejected_listed=None if rejected is None else len(rejected),
        rejected_sample=tuple((u, None) for u in rejected or ()),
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


Reply = tuple[int, bytes, dict[str, str]]


def sync(test: Callable[..., Any]) -> Callable[..., None]:
    """Run an async test body to completion (the suite has no async plugin)."""

    @functools.wraps(test)
    def run(*args: Any, **kwargs: Any) -> None:
        asyncio.run(test(*args, **kwargs))

    return run


def urlset(*urls: str) -> bytes:
    rows = "".join(f"<url><loc>{u}</loc></url>" for u in urls)
    return (
        '<?xml version="1.0"?>'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{rows}</urlset>'
    ).encode()


def index(*children: str) -> bytes:
    rows = "".join(f"<sitemap><loc>{u}</loc></sitemap>" for u in children)
    return (
        '<?xml version="1.0"?>'
        f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{rows}'
        "</sitemapindex>"
    ).encode()


class Web:
    """Routes by full URL (without the query) to a status, body and headers."""

    def __init__(self) -> None:
        self.routes: dict[str, Reply | Callable[[httpx.Request], Reply]] = {}
        self.log: list[str] = []

    def add(
        self, url: str, body: bytes = b"", status: int = 200, **headers: str
    ) -> None:
        self.routes[url] = (status, body, headers)

    def handler(self, request: httpx.Request) -> httpx.Response:
        host = request.headers["host"]
        full = f"https://{host}{request.url.raw_path.decode()}"
        self.log.append(full)
        route = self.routes.get(full.partition("?")[0])
        if route is None:
            return httpx.Response(404, content=b"")
        status, body, headers = route if isinstance(route, tuple) else route(request)
        return httpx.Response(status, content=body, headers=headers)
