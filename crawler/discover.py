"""Site discovery: a domain's sitemaps and Common Crawl index entries (research R15).

Both give a complete listing of one site where a search engine gives only its top hits.
Neither fetches a page of the target beyond its robots.txt and sitemap files, and every
request goes through ``SafeClient`` (address policy, host spacing, bounded read), so the
politeness rules of a normal fetch apply. The Common Crawl index is asked politely: two
requests per domain, one at a time, with a back-off on 429 and 503.

A listing never pretends to be complete. When a size limit, a request limit or a
back-off stops a method early, the listing says so with a reason, and E1 reports the
method as incomplete for that domain instead of as full recall. A 403 or a robots
refusal is recorded as ``blocked`` and never retried (FR-020).

Results here are unfiltered: relevance (``looks_relevant``) is the caller's decision,
and ``total_listed`` counts everything the method listed before it.
"""

from __future__ import annotations

import asyncio
import json
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree

import httpx

from crawler.config import (
    CC_MAX_REQUESTS_PER_RUN,
    PROBE_TIMEOUT_S,
    SITEMAP_MAX_BYTES,
    SITEMAP_MAX_INDEX_LEVELS,
    SITEMAP_MAX_URLS,
)
from crawler.contracts import ReasonCode, normalise_url
from crawler.netsafe import Refused, SafeClient
from crawler.probe import RobotsCache

# Not in config.py: these are discovery politeness, not run budgets.
SITEMAP_MAX_FILES = 50  # sitemap files read per domain, the index and its children
CC_ROW_LIMIT = 10_000  # rows asked of one Common Crawl request
CC_MAX_BYTES = 16 * 1024 * 1024
CC_BACKOFF_S = (15.0, 45.0)
CC_RETRY_AFTER_MAX_S = 120.0
COLLINFO_URL = "https://index.commoncrawl.org/collinfo.json"
GZIP_MAGIC = b"\x1f\x8b"
Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class Listing:
    """What one method listed for one domain."""

    urls: tuple[str, ...]
    total_listed: int
    complete: bool
    reason: str | None = None
    crawl_id: str | None = None


def _on_site(url: str, domain: str) -> bool:
    """A web URL on ``domain`` or a subdomain, at the default port. Sites write these
    URLs, so one that does not parse is simply not on the site."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme not in {"http", "https"} or port not in {None, 80, 443}:
        return False
    host = (parts.hostname or "").lower()
    return host == domain or host.endswith(f".{domain}")


def _unique(urls: list[str], domain: str) -> tuple[str, ...]:
    """Normalised, de-duplicated, same-site URLs in first-seen order."""
    seen: dict[str, None] = {}
    for url in urls:
        if _on_site(url, domain):
            seen.setdefault(normalise_url(url), None)
    return tuple(seen)


# --- sitemaps -------------------------------------------------------------------------


class _Stop(Exception):
    """A sitemap read ended early: carries the reason the listing is incomplete."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _unzip(body: bytes, limit: int) -> bytes:
    """Decompress every gzip member, refusing to expand past ``limit`` bytes in all (a
    zip bomb) and refusing a file cut short: its missing URLs would go unnoticed."""
    data = b""
    while body.startswith(GZIP_MAGIC):
        inflater = zlib.decompressobj(wbits=31)
        try:
            # One byte over the limit, so a file of exactly ``limit`` bytes still ends.
            data += inflater.decompress(body, limit - len(data) + 1)
        except zlib.error:
            raise _Stop("bad_gzip") from None
        if len(data) > limit:
            raise _Stop("size_limit")
        if not inflater.eof:
            raise _Stop("bad_gzip")
        body = inflater.unused_data
    return data


class _NoDoctype(ElementTree.TreeBuilder):
    """Refuses a document type, where entities are declared, as soon as one starts.

    The parser reports it, so neither the file's encoding nor its position hides it. A
    search of the raw bytes missed a UTF-16 file and one with a long comment first.
    """

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise _Stop("unsafe_xml")


def _locs(body: bytes) -> tuple[str, list[str]]:
    """The root tag and every ``<loc>`` value of a sitemap or sitemap index."""
    parser = ElementTree.XMLParser(target=_NoDoctype())
    try:
        root = ElementTree.fromstring(body, parser)
    except ElementTree.ParseError:
        raise _Stop("bad_xml") from None
    name = root.tag.rpartition("}")[2]
    found = [
        (node.text or "").strip()
        for node in root.iter()
        if node.tag.rpartition("}")[2] == "loc" and (node.text or "").strip()
    ]
    return name, found


async def _fetch(
    safe: SafeClient, robots: RobotsCache, url: str, max_bytes: int
) -> bytes | None:
    """The sitemap file's bytes, ``None`` for a plain 404; ``_Stop`` otherwise."""
    try:
        response = await safe.get(
            url,
            max_bytes=max_bytes,
            timeout_s=PROBE_TIMEOUT_S,
            allow=robots.checker(safe),
        )
    except Refused as refusal:
        kind = "blocked" if refusal.reason is ReasonCode.BLOCKED else "refused"
        raise _Stop(f"{kind}: {refusal.reason.value}") from None
    if response.status in {401, 403}:
        raise _Stop(f"blocked: http_{response.status}")  # FR-020: never retried
    if response.status == 404:
        return None
    if response.status >= 400:
        raise _Stop(f"http_{response.status}")
    if response.truncated:
        raise _Stop("size_limit")
    body = response.body
    if body.startswith(GZIP_MAGIC):
        body = _unzip(body, max_bytes)
    return body


async def read_sitemaps(
    safe: SafeClient,
    robots: RobotsCache,
    domain: str,
    *,
    max_bytes: int = SITEMAP_MAX_BYTES,
    max_urls: int = SITEMAP_MAX_URLS,
) -> Listing:
    """Every URL in ``domain``'s sitemaps (robots.txt lines, else the default path).

    An index is followed one level, to files on the same host only. A file over
    ``max_bytes`` uncompressed, or more than ``max_urls`` URLs in all, ends the read as
    ``complete=False``. Nothing already read is thrown away.
    """
    origin = f"https://{domain}"
    listed: list[str] = []
    total = 0
    reason: str | None = None
    try:
        queue = await robots.sitemaps(safe, origin) or [f"{origin}/sitemap.xml"]
    except Refused as refusal:
        return Listing((), 0, False, f"refused: {refusal.reason.value}")
    pending = [(url, 0) for url in queue if _on_site(url, domain)]
    done: set[str] = set()
    try:
        while pending:
            url, depth = pending.pop(0)
            if url in done:
                continue
            if len(done) >= SITEMAP_MAX_FILES:
                raise _Stop("file_limit")
            done.add(url)
            body = await _fetch(safe, robots, url, max_bytes)
            if body is None:
                continue
            kind, found = _locs(body)
            if kind == "sitemapindex":
                if depth >= SITEMAP_MAX_INDEX_LEVELS:
                    raise _Stop("nested_index")
                pending.extend(
                    (child, depth + 1) for child in found if _on_site(child, domain)
                )
                continue
            total += len(found)
            listed.extend(found)
            if total > max_urls:
                raise _Stop("url_limit")
    except _Stop as stop:
        reason = stop.reason
    return Listing(_unique(listed[:max_urls], domain), total, reason is None, reason)


# --- Common Crawl ---------------------------------------------------------------------


class RequestBudget:
    """The per-run Common Crawl request limit, shared by every domain of a run."""

    def __init__(self, limit: int = CC_MAX_REQUESTS_PER_RUN) -> None:
        self.limit = limit
        self.used = 0

    def take(self) -> bool:
        if self.used >= self.limit:
            return False
        self.used += 1
        return True


@dataclass(frozen=True)
class Crawl:
    id: str
    cdx_api: str


async def latest_crawl(safe: SafeClient) -> Crawl | None:
    """The newest crawl in ``collinfo.json``, or ``None`` when the list is unusable.

    One request per run, outside the per-domain budget: the list is static metadata.
    """
    try:
        response = await safe.get(
            COLLINFO_URL, max_bytes=1_000_000, timeout_s=PROBE_TIMEOUT_S
        )
        crawls = json.loads(response.body)
        first = crawls[0]
        api = urlsplit(str(first["cdx-api"]))
        if (api.scheme, api.netloc) != ("https", urlsplit(COLLINFO_URL).netloc):
            return None  # queries go to Common Crawl's index and nowhere else
        return Crawl(str(first["id"]), str(first["cdx-api"]))
    except (Refused, ValueError, KeyError, IndexError, TypeError):
        return None


def _retry_after(headers: httpx.Headers, default: float) -> float:
    try:
        value = float(headers.get("retry-after", ""))
    except ValueError:
        return default
    return min(max(value, 0.0), CC_RETRY_AFTER_MAX_S)


async def _cdx(
    safe: SafeClient,
    crawl: Crawl,
    domain: str,
    filters: list[str],
    budget: RequestBudget,
    sleep: Sleep,
    backoff: tuple[float, ...],
) -> tuple[list[str], str | None]:
    """One CDX query: the URLs it returned and why it stopped early, if it did."""
    params = [("url", f"{domain}/*"), ("output", "json"), ("limit", str(CC_ROW_LIMIT))]
    params += [("filter", f) for f in filters]
    url = f"{crawl.cdx_api}?{urlencode(params)}"
    for attempt in range(len(backoff) + 1):
        if not budget.take():
            return [], "request_limit"
        try:
            response = await safe.get(url, max_bytes=CC_MAX_BYTES, timeout_s=60.0)
        except Refused as refusal:
            return [], f"refused: {refusal.reason.value}"
        if response.status in {429, 503}:
            if attempt == len(backoff):
                return [], "backoff"
            await sleep(_retry_after(response.headers, backoff[attempt]))
            continue
        if response.status == 404:
            return [], None  # no captures for this query
        if response.status >= 400:
            return [], f"http_{response.status}"
        rows = []
        for line in response.body.decode("utf-8", errors="replace").splitlines():
            try:
                rows.append(str(json.loads(line)["url"]))
            except (ValueError, KeyError, TypeError):
                continue  # a truncated last line or a message row
        reason = None
        if response.truncated:
            reason = "size_limit"
        elif len(rows) >= CC_ROW_LIMIT:
            reason = "row_limit"
        return rows, reason
    return [], "backoff"


async def read_commoncrawl(
    safe: SafeClient,
    crawl: Crawl,
    domain: str,
    budget: RequestBudget,
    *,
    sleep: Sleep = asyncio.sleep,
    backoff: tuple[float, ...] = CC_BACKOFF_S,
) -> Listing:
    """``domain``'s entries in the Common Crawl index: PDFs, then other pages.

    Two requests: an exact ``application/pdf`` filter, and every successful capture (for
    HTML hubs whose path carries exam terms). Both keep only status 200.
    """
    queries = [
        ["=mime:application/pdf", "=status:200"],
        ["=status:200"],
    ]
    rows: list[str] = []
    reason: str | None = None
    for filters in queries:
        found, stopped = await _cdx(
            safe, crawl, domain, filters, budget, sleep, backoff
        )
        rows.extend(found)
        if stopped and reason is None:
            reason = stopped
        if stopped in {"request_limit", "backoff"}:
            break  # the index asked us to slow down: do not send the next one
    urls = _unique(rows, domain)
    return Listing(urls, len(urls), reason is None, reason, crawl.id)
