"""Site discovery: sitemaps and the Common Crawl index, against fake servers only."""

from __future__ import annotations

import gzip
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from crawler_fakes import FakeReserve, FakeResolver, VirtualClock
from recall_fixtures import Reply, Web, index, sync, urlset

from crawler.discover import (
    Crawl,
    RequestBudget,
    latest_crawl,
    read_commoncrawl,
    read_sitemaps,
)
from crawler.guard import load_safety
from crawler.netsafe import SafeClient
from crawler.probe import RobotsCache
from crawler.slots import HostSlots

DOMAIN = "www.dnc.ac.jp"
ORIGIN = f"https://{DOMAIN}"
CDX = "https://index.commoncrawl.org/CC-MAIN-2026-40-index"
CRAWL = Crawl("CC-MAIN-2026-40", CDX)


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
async def test_odd_ports_and_urls_that_do_not_parse_are_skipped(
    web: Web, safe: SafeClient
) -> None:
    lines = (f"{ORIGIN}:8443/x.xml", "https://[bad/x.xml", f"{ORIGIN}/s.xml")
    robots = "".join(f"Sitemap: {line}\n" for line in lines)
    web.add(f"{ORIGIN}/robots.txt", robots.encode())
    web.add(
        f"{ORIGIN}/s.xml",
        urlset(f"{ORIGIN}/a.pdf", "https://[bad/b.pdf", f"{ORIGIN}:99999/c.pdf"),
    )
    listing = await read_sitemaps(safe, RobotsCache(), DOMAIN)
    assert (listing.urls, listing.complete) == ((f"{ORIGIN}/a.pdf",), True)
    assert not any("8443" in url for url in web.log)


@sync
async def test_a_gzip_sitemap_is_read_to_its_end_or_reported(
    web: Web, safe: SafeClient
) -> None:
    whole = urlset(f"{ORIGIN}/a.pdf", f"{ORIGIN}/b.pdf")
    web.add(f"{ORIGIN}/robots.txt", f"Sitemap: {ORIGIN}/s.xml.gz\n".encode())
    two_members = gzip.compress(whole[:60]) + gzip.compress(whole[60:])
    web.add(f"{ORIGIN}/s.xml.gz", two_members)
    assert len((await read_sitemaps(safe, RobotsCache(), DOMAIN)).urls) == 2
    web.add(f"{ORIGIN}/s.xml.gz", gzip.compress(whole)[:-8])
    listing = await read_sitemaps(safe, RobotsCache(), DOMAIN)
    assert (listing.complete, listing.reason) == (False, "bad_gzip")


@sync
async def test_the_index_address_must_be_common_crawls_own(
    web: Web, safe: SafeClient
) -> None:
    for api in ("https://evil.example/index", CDX.replace("https", "http")):
        web.add(
            "https://index.commoncrawl.org/collinfo.json",
            json.dumps([{"id": "CC-MAIN-2026-40", "cdx-api": api}]).encode(),
        )
        assert await latest_crawl(safe) is None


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


BOMB = '<!DOCTYPE x [<!ENTITY a "aaaa">]><urlset><url><loc>&a;</loc></url></urlset>'


@pytest.mark.parametrize(
    "bomb",
    [
        f'<?xml version="1.0"?>{BOMB}'.encode(),
        f'<?xml version="1.0" encoding="utf-16"?>{BOMB}'.encode("utf-16"),
        f"<!--{'x' * 70_000}-->{BOMB}".encode(),
        b'<!DOCTYPE urlset SYSTEM "http://169.254.169.254/x"><urlset></urlset>',
    ],
    ids=["plain", "utf-16", "after a long comment", "external"],
)
@sync
async def test_a_doctype_or_entity_is_refused(
    web: Web, safe: SafeClient, bomb: bytes
) -> None:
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
    assert listing.complete is False and (listing.reason or "").startswith("blocked")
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
    assert (listing.reason or "").startswith("blocked")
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


class NoSleep:
    """Stands in for ``asyncio.sleep`` and keeps the waits it was asked for."""

    def __init__(self) -> None:
        self.slept: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.slept.append(seconds)


no_sleep = NoSleep()


@sync
async def test_two_requests_per_domain_pdf_filter_then_everything(
    web: Web, safe: SafeClient
) -> None:
    no_sleep.slept.clear()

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
    no_sleep.slept.clear()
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
    assert listing.complete and no_sleep.slept[0] == 7.0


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


@sync
async def test_a_blocklisted_site_gets_no_robots_or_sitemap_request(
    web: Web, safe: SafeClient
) -> None:
    listing = await read_sitemaps(safe, RobotsCache(load_safety()), "pornhub.com")
    assert (listing.complete, listing.reason) == (False, "refused: unsafe_source")
    assert web.log == []


@sync
async def test_a_robots_txt_redirect_to_a_blocklisted_host_is_not_followed(
    web: Web, safe: SafeClient
) -> None:
    target = "https://pornhub.com/robots.txt"
    web.add(f"{ORIGIN}/robots.txt", status=302, location=target)
    listing = await read_sitemaps(safe, RobotsCache(load_safety()), DOMAIN)
    assert listing.reason == "refused: unsafe_source"
    assert web.log == [f"{ORIGIN}/robots.txt"]
