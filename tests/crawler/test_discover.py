"""Site discovery: sitemaps and the Common Crawl index, against fake servers only."""

from __future__ import annotations

import asyncio
import functools
import gzip
import json
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from crawler_fakes import FakeReserve, FakeResolver, VirtualClock

from crawler.discover import (
    Crawl,
    RequestBudget,
    latest_crawl,
    read_commoncrawl,
    read_sitemaps,
)
from crawler.netsafe import SafeClient
from crawler.probe import RobotsCache
from crawler.slots import HostSlots

DOMAIN = "www.dnc.ac.jp"
ORIGIN = f"https://{DOMAIN}"
CDX = "https://index.commoncrawl.org/CC-MAIN-2026-40-index"
CRAWL = Crawl("CC-MAIN-2026-40", CDX)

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
        status, body, headers = route(request) if callable(route) else route
        return httpx.Response(status, content=body, headers=headers)


@pytest.fixture
def web() -> Web:
    return Web()


@pytest.fixture
def safe(web: Web) -> SafeClient:
    clock = VirtualClock()
    slots = HostSlots(FakeReserve(clock), clock, 5.0, 4)
    client = httpx.AsyncClient(transport=httpx.MockTransport(web.handler))
    return SafeClient(client, FakeResolver(), slots, monotonic=clock.now)


async def sitemaps(safe: SafeClient, **kw: int) -> object:
    return await read_sitemaps(safe, RobotsCache(), DOMAIN, **kw)


@sync
async def test_sitemap_lines_in_robots_txt_are_read(web: Web, safe: SafeClient) -> None:
    web.add(f"{ORIGIN}/robots.txt", f"Sitemap: {ORIGIN}/maps/main.xml\n".encode())
    web.add(f"{ORIGIN}/maps/main.xml", urlset(f"{ORIGIN}/a.pdf", f"{ORIGIN}/b.pdf"))
    listing = await read_sitemaps(safe, RobotsCache(), DOMAIN)
    assert listing.urls == (f"{ORIGIN}/a.pdf", f"{ORIGIN}/b.pdf")
    assert (listing.total_listed, listing.complete, listing.reason) == (2, True, None)


@sync
async def test_the_default_location_is_tried_without_a_sitemap_line(
    web: Web, safe: SafeClient
) -> None:
    web.add(f"{ORIGIN}/robots.txt", b"User-agent: *\nAllow: /\n")
    web.add(f"{ORIGIN}/sitemap.xml", urlset(f"{ORIGIN}/a.pdf"))
    assert (await read_sitemaps(safe, RobotsCache(), DOMAIN)).urls == (
        f"{ORIGIN}/a.pdf",
    )


@sync
async def test_a_site_with_no_sitemap_lists_nothing_and_is_not_incomplete(
    web: Web, safe: SafeClient
) -> None:
    listing = await read_sitemaps(safe, RobotsCache(), DOMAIN)
    assert (listing.urls, listing.total_listed, listing.complete) == ((), 0, True)


@sync
async def test_an_index_is_followed_one_level_to_the_same_host_only(
    web: Web, safe: SafeClient
) -> None:
    web.add(f"{ORIGIN}/robots.txt", f"Sitemap: {ORIGIN}/index.xml\n".encode())
    web.add(
        f"{ORIGIN}/index.xml",
        index(f"{ORIGIN}/one.xml", "https://evil.example/two.xml"),
    )
    web.add(f"{ORIGIN}/one.xml", urlset(f"{ORIGIN}/a.pdf"))
    web.add("https://evil.example/two.xml", urlset("https://evil.example/x.pdf"))
    listing = await read_sitemaps(safe, RobotsCache(), DOMAIN)
    assert listing.urls == (f"{ORIGIN}/a.pdf",)
    assert not any("evil.example" in url for url in web.log)


@sync
async def test_a_second_index_level_is_not_followed_and_is_reported(
    web: Web, safe: SafeClient
) -> None:
    web.add(f"{ORIGIN}/robots.txt", f"Sitemap: {ORIGIN}/index.xml\n".encode())
    web.add(f"{ORIGIN}/index.xml", index(f"{ORIGIN}/inner.xml"))
    web.add(f"{ORIGIN}/inner.xml", index(f"{ORIGIN}/deep.xml"))
    listing = await read_sitemaps(safe, RobotsCache(), DOMAIN)
    assert (listing.complete, listing.reason) == (False, "nested_index")
    assert f"{ORIGIN}/deep.xml" not in web.log


@sync
async def test_gzip_sitemaps_are_read(web: Web, safe: SafeClient) -> None:
    web.add(f"{ORIGIN}/robots.txt", f"Sitemap: {ORIGIN}/s.xml.gz\n".encode())
    web.add(f"{ORIGIN}/s.xml.gz", gzip.compress(urlset(f"{ORIGIN}/a.pdf")))
    assert (await read_sitemaps(safe, RobotsCache(), DOMAIN)).urls == (
        f"{ORIGIN}/a.pdf",
    )


@sync
async def test_a_gzip_file_that_expands_past_the_limit_is_refused_before_parsing(
    web: Web, safe: SafeClient
) -> None:
    big = urlset(*(f"{ORIGIN}/{n}.pdf" for n in range(2000)))
    web.add(f"{ORIGIN}/robots.txt", f"Sitemap: {ORIGIN}/s.xml.gz\n".encode())
    web.add(f"{ORIGIN}/s.xml.gz", gzip.compress(big))
    listing = await read_sitemaps(safe, RobotsCache(), DOMAIN, max_bytes=10_000)
    assert (listing.complete, listing.reason) == (False, "size_limit")
    assert listing.urls == ()


@sync
async def test_a_file_over_the_download_limit_is_incomplete(
    web: Web, safe: SafeClient
) -> None:
    web.add(f"{ORIGIN}/robots.txt", f"Sitemap: {ORIGIN}/s.xml\n".encode())
    web.add(f"{ORIGIN}/s.xml", urlset(*(f"{ORIGIN}/{n}.pdf" for n in range(2000))))
    listing = await read_sitemaps(safe, RobotsCache(), DOMAIN, max_bytes=10_000)
    assert (listing.complete, listing.reason) == (False, "size_limit")


@sync
async def test_more_urls_than_the_limit_keeps_the_first_and_says_so(
    web: Web, safe: SafeClient
) -> None:
    web.add(f"{ORIGIN}/robots.txt", f"Sitemap: {ORIGIN}/s.xml\n".encode())
    web.add(f"{ORIGIN}/s.xml", urlset(*(f"{ORIGIN}/{n}.pdf" for n in range(10))))
    listing = await read_sitemaps(safe, RobotsCache(), DOMAIN, max_urls=4)
    assert len(listing.urls) == 4 and listing.total_listed == 10
    assert (listing.complete, listing.reason) == (False, "url_limit")


@sync
async def test_a_doctype_or_entity_is_refused_before_parsing(
    web: Web, safe: SafeClient
) -> None:
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><urlset>&a;</urlset>'
    web.add(f"{ORIGIN}/robots.txt", f"Sitemap: {ORIGIN}/s.xml\n".encode())
    web.add(f"{ORIGIN}/s.xml", bomb)
    listing = await read_sitemaps(safe, RobotsCache(), DOMAIN)
    assert (listing.complete, listing.reason) == (False, "unsafe_xml")


@sync
async def test_malformed_xml_is_incomplete_not_a_crash(
    web: Web, safe: SafeClient
) -> None:
    web.add(f"{ORIGIN}/robots.txt", f"Sitemap: {ORIGIN}/s.xml\n".encode())
    web.add(f"{ORIGIN}/s.xml", b"<urlset><url><loc>x")
    assert (await read_sitemaps(safe, RobotsCache(), DOMAIN)).reason == "bad_xml"


@sync
async def test_a_403_is_recorded_as_blocked_and_never_retried(
    web: Web, safe: SafeClient
) -> None:
    web.add(f"{ORIGIN}/robots.txt", f"Sitemap: {ORIGIN}/s.xml\n".encode())
    web.add(f"{ORIGIN}/s.xml", b"forbidden", status=403)
    listing = await read_sitemaps(safe, RobotsCache(), DOMAIN)
    assert listing.complete is False and listing.reason.startswith("blocked")
    assert web.log.count(f"{ORIGIN}/s.xml") == 1


@sync
async def test_a_sitemap_robots_disallows_is_blocked_and_not_fetched(
    web: Web, safe: SafeClient
) -> None:
    web.add(
        f"{ORIGIN}/robots.txt",
        f"User-agent: *\nDisallow: /maps/\nSitemap: {ORIGIN}/maps/s.xml\n".encode(),
    )
    web.add(f"{ORIGIN}/maps/s.xml", urlset(f"{ORIGIN}/a.pdf"))
    listing = await read_sitemaps(safe, RobotsCache(), DOMAIN)
    assert listing.reason.startswith("blocked")
    assert f"{ORIGIN}/maps/s.xml" not in web.log


@sync
async def test_urls_are_normalised_and_deduplicated(web: Web, safe: SafeClient) -> None:
    web.add(f"{ORIGIN}/robots.txt", f"Sitemap: {ORIGIN}/s.xml\n".encode())
    web.add(
        f"{ORIGIN}/s.xml",
        urlset(f"{ORIGIN}/a.pdf", f"{ORIGIN}/a.pdf#top", "https://other.example/b.pdf"),
    )
    listing = await read_sitemaps(safe, RobotsCache(), DOMAIN)
    assert listing.urls == (f"{ORIGIN}/a.pdf",)
    assert listing.total_listed == 3


# --- Common Crawl ---------------------------------------------------------------------


def cdx(*urls: str) -> bytes:
    return "\n".join(json.dumps({"url": u, "status": "200"}) for u in urls).encode()


def filters(request: httpx.Request) -> list[str]:
    return parse_qs(urlsplit(str(request.url)).query).get("filter", [])


async def no_sleep(seconds: float) -> None:
    no_sleep.slept.append(seconds)  # type: ignore[attr-defined]


no_sleep.slept = []  # type: ignore[attr-defined]


@sync
async def test_two_requests_per_domain_pdf_filter_then_everything(
    web: Web, safe: SafeClient
) -> None:
    no_sleep.slept.clear()  # type: ignore[attr-defined]

    def reply(request: httpx.Request) -> Reply:
        if "=mime:application/pdf" in filters(request):
            return 200, cdx(f"{ORIGIN}/a.pdf"), {}
        return 200, cdx(f"{ORIGIN}/a.pdf", f"{ORIGIN}/hub"), {}

    web.routes[CDX] = reply
    budget = RequestBudget(40)
    listing = await read_commoncrawl(safe, CRAWL, DOMAIN, budget, sleep=no_sleep)
    assert listing.urls == (f"{ORIGIN}/a.pdf", f"{ORIGIN}/hub")
    assert (listing.complete, listing.crawl_id) == (True, "CC-MAIN-2026-40")
    assert budget.used == 2
    assert all("filter" in entry for entry in web.log)


@sync
async def test_the_run_limit_ends_a_domain_early_and_says_so(
    web: Web, safe: SafeClient
) -> None:
    web.add(CDX, cdx(f"{ORIGIN}/a.pdf"))
    budget = RequestBudget(1)
    listing = await read_commoncrawl(safe, CRAWL, DOMAIN, budget, sleep=no_sleep)
    assert listing.urls == (f"{ORIGIN}/a.pdf",)
    assert (listing.complete, listing.reason) == (False, "request_limit")
    assert len(web.log) == 1


@sync
async def test_a_429_backs_off_then_succeeds(web: Web, safe: SafeClient) -> None:
    no_sleep.slept.clear()  # type: ignore[attr-defined]
    calls = {"n": 0}

    def reply(request: httpx.Request) -> Reply:
        calls["n"] += 1
        if calls["n"] == 1:
            return 429, b"slow down", {"retry-after": "7"}
        return 200, cdx(f"{ORIGIN}/a.pdf"), {}

    web.routes[CDX] = reply
    listing = await read_commoncrawl(
        safe, CRAWL, DOMAIN, RequestBudget(40), sleep=no_sleep
    )
    assert listing.complete and no_sleep.slept[0] == 7.0  # type: ignore[attr-defined]


@sync
async def test_a_persistent_503_stops_the_domain_without_sending_the_next_query(
    web: Web, safe: SafeClient
) -> None:
    web.add(CDX, b"busy", status=503)
    budget = RequestBudget(40)
    listing = await read_commoncrawl(
        safe, CRAWL, DOMAIN, budget, sleep=no_sleep, backoff=(1.0, 2.0)
    )
    assert (listing.complete, listing.reason) == (False, "backoff")
    assert budget.used == 3  # one try and two retries of the first query only


@sync
async def test_no_captures_is_an_empty_complete_listing(
    web: Web, safe: SafeClient
) -> None:
    web.add(CDX, b'{"message": "No Captures found"}', status=404)
    listing = await read_commoncrawl(
        safe, CRAWL, DOMAIN, RequestBudget(40), sleep=no_sleep
    )
    assert (listing.urls, listing.complete) == ((), True)


@sync
async def test_a_full_row_page_is_reported_incomplete(
    web: Web, safe: SafeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("crawler.discover.CC_ROW_LIMIT", 2)
    web.add(CDX, cdx(f"{ORIGIN}/a.pdf", f"{ORIGIN}/b.pdf"))
    listing = await read_commoncrawl(
        safe, CRAWL, DOMAIN, RequestBudget(40), sleep=no_sleep
    )
    assert (listing.complete, listing.reason) == (False, "row_limit")


@sync
async def test_other_hosts_in_the_index_are_dropped(web: Web, safe: SafeClient) -> None:
    web.add(CDX, cdx(f"{ORIGIN}/a.pdf", "https://other.example/b.pdf"))
    listing = await read_commoncrawl(
        safe, CRAWL, DOMAIN, RequestBudget(40), sleep=no_sleep
    )
    assert listing.urls == (f"{ORIGIN}/a.pdf",)


@sync
async def test_the_newest_crawl_is_read_from_collinfo(
    web: Web, safe: SafeClient
) -> None:
    web.add(
        "https://index.commoncrawl.org/collinfo.json",
        json.dumps([{"id": "CC-MAIN-2026-40", "cdx-api": CDX}, {"id": "old"}]).encode(),
    )
    assert await latest_crawl(safe) == CRAWL


@sync
async def test_an_unusable_crawl_list_is_none(web: Web, safe: SafeClient) -> None:
    web.add("https://index.commoncrawl.org/collinfo.json", b"not json")
    assert await latest_crawl(safe) is None
