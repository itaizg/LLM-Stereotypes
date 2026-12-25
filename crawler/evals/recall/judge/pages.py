"""Page text for the judge: fetched politely, cleaned, cut, and cached once per URL.

Why a page is read at all: a title and a URL often cannot tell a hub from an exam file,
and the page can. Why it is read so carefully: these are third-party sites we do not
own, and a labelling run must not become a scraper. A page is fetched only when

* robots.txt allows it, and
* the crawler's terms check does not find terms against it, or the consent file covers
  the site. A site with no readable terms page counts as free use (owner decision
  2026-12-22). The same rules apply to a site a redirect leads to.

Fetches then follow the host's ``Crawl-delay`` when it is longer than the default of one
request per second per host, and at most ``hosts`` hosts are worked on at once. A host
that answers "too fast" is asked more slowly, and left for a later run if it goes on.

Everything that comes back is data: it is parsed with the crawler's own reader, cleaned
with ``sanitise_for_model``, and withheld whole when ``injection_signals`` finds
instruction-like phrasing in it. Only text is kept, never file bytes (FR-002).

A page that is not read is a result, not an error: it keeps its reason so the benchmark
can count it and the models are told it was not read. Requests that failed are also
appended to ``page_failures.jsonl`` beside the cache, to show which sites to look at.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Literal, cast

from crawler.config import SAMPLE_MAX_BYTES, SAMPLE_MAX_PDF_BYTES, SAMPLE_TIMEOUT_S
from crawler.consent import Consent
from crawler.contracts import (
    Kind,
    ReasonCode,
    clip,
    domain_of,
    normalise_url,
    redact_url,
)
from crawler.evals.recall.judge import JUDGE_RESULTS
from crawler.evals.recall.judge.classify import (
    EXCERPT_CHARS,
    TITLE_CHARS,
    retry_after,
)
from crawler.evals.recall.judge.items import NotReadReason, PageExcerpt
from crawler.evals.recall.progress import Progress, log
from crawler.guard import (
    SeenUrls,
    detect_type,
    injection_signals,
    sanitise_for_model,
)
from crawler.netsafe import Refused, SafeClient, SafeResponse
from crawler.probe import RobotsCache
from crawler.runstate import RunState, Services
from crawler.sample import content_hash, read_page
from crawler.terms import consent_gate

PAGES_DIR = JUDGE_RESULTS / "pages"
FETCH_RATE = 1.0  # page requests per second per host
FETCH_HOSTS = 4  # hosts worked on at once
# A host that refuses quick requests. 403 counts only once the host has served a page:
# before that it means "not for you", and asking again changes nothing.
TOO_FAST = frozenset({429, 503})
SLOW_S = 3.0  # the gap after a first refusal; it doubles on each further one
SLOW_MAX_S = 12.0
REFUSED_TRIES = 3  # the request and two more
GIVE_UP_AFTER = 3  # pages in a row that stay refused after every try
GONE = frozenset({404, 410})
# Requests that failed, as opposed to pages a rule kept us away from.
FAILURES: frozenset[NotReadReason] = frozenset({"gone", "unreachable", "rate_limited"})
FAILURES_FILE = "page_failures.jsonl"

TermsVerdict = Literal["allowed", "restrictive", "unavailable"]
TermsCheck = Callable[[str], Awaitable[TermsVerdict]]

# How a refused or failed request reads to the models and the report. Anything not
# listed is a failure of the page, not a rule that kept us away from it.
REFUSAL_REASONS: Mapping[ReasonCode, NotReadReason] = {
    ReasonCode.BLOCKED: "robots",
    ReasonCode.NON_PUBLIC_ADDRESS: "refused",
    ReasonCode.BAD_SCHEME: "refused",
    ReasonCode.UNSAFE_SOURCE: "refused",
    ReasonCode.TOO_MANY_REDIRECTS: "refused",
}
# A page that was down or held back is worth another try next run; other outcomes are
# stable.
NOT_CACHED: frozenset[NotReadReason] = frozenset({"unreachable", "rate_limited"})


class TermsKeptOut(Exception):
    """A redirect led to a site whose terms restrict automated use."""


def make_terms_check(
    safe: SafeClient, robots: RobotsCache, consent: Consent
) -> TermsCheck:
    """The crawler's terms check, run in memory.

    ``consent_gate`` needs a run state and services, but of those it touches only the
    per-run terms cache, the seen-URL set and the safe client (research R4). A stand-in
    with just those lets it run with no database and no model; a test calls the real
    function through it, so a change to what it needs fails there, not in a paid run.
    """
    state = cast("RunState", SimpleNamespace(terms={}, seen=SeenUrls(strict=False)))
    services = cast("Services", SimpleNamespace(safe=safe, consent=consent))

    async def check(url: str) -> TermsVerdict:
        restrictive = await consent_gate(url, state, services, robots)
        if restrictive is not None:
            return "restrictive"
        found = state.terms.get(domain_of(url))
        return "allowed" if found is not None and found.terms_url else "unavailable"

    return check


class HostPacer:
    """At most one request per ``interval`` per host, on an injectable clock."""

    def __init__(
        self,
        rate_per_s: float = FETCH_RATE,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if rate_per_s <= 0:
            raise ValueError("the fetch rate must be above zero")
        self._interval = 1.0 / rate_per_s
        self._clock, self._sleep = clock, sleep
        self._next: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._slowed: dict[str, float] = {}

    def interval(self, crawl_delay: float | None, host: str = "") -> float:
        """The gap to keep: the longest of the run's, the host's own ``Crawl-delay``
        and the one its refusals taught us."""
        slowed = self._slowed.get(host, 0.0)
        return max(self._interval, crawl_delay or 0.0, slowed)

    def slow(self, host: str, asked_s: float = 0.0) -> float:
        """``host`` refused us: widen its gap and hold its next request back, for
        ``asked_s`` (its ``Retry-After``) when that is longer. Returns the wait."""
        before = self._slowed.get(host)
        gap = SLOW_S if before is None else min(before * 2, SLOW_MAX_S)
        self._slowed[host] = gap
        now = self._clock()
        pause = max(gap, asked_s)
        self._next[host] = max(self._next.get(host, now), now + pause)
        return pause

    async def wait(self, host: str, crawl_delay: float | None = None) -> None:
        async with self._locks[host]:
            now = self._clock()
            start = max(now, self._next.get(host, now))
            if start > now:
                await self._sleep(start - now)
            self._next[host] = start + self.interval(crawl_delay, host)


def cache_path(directory: Path, url: str) -> Path:
    digest = hashlib.sha256(normalise_url(url).encode("utf-8")).hexdigest()
    return directory / f"{digest[:24]}.json"


def failure_word(refused: Refused) -> str:
    """Why no answer came, without the URL or host a ``Refused`` may carry."""
    if refused.reason is ReasonCode.TIMEOUT:
        return "timeout"
    if refused.reason is ReasonCode.CONNECTION_ERROR:
        return refused.detail or "connection"  # "dns" or the error's type name
    return refused.reason.value


def outcome_of(page: PageExcerpt) -> str:
    """One page's progress line: ``read``, or why not and what the site answered."""
    if page.status == "read":
        return "read"
    detail = page.error or (f"HTTP {page.http_status}" if page.http_status else "")
    return f"not read: {page.not_read_reason}" + (f" ({detail})" if detail else "")


def reason_counts(pages: Iterable[PageExcerpt]) -> Counter[str]:
    """``read`` plus each reason a page was not read, for the plan and the report."""
    return Counter(p.outcome for p in pages)


class PageCache:
    """One file per normalised URL under ``directory``.

    ``excerpt_chars`` is applied when a page is read back as well as when it is fetched,
    so a cache made with a longer cut serves a shorter one. A cache made with a shorter
    cut cannot serve a longer one; that is a rerun's cost to bear.
    """

    def __init__(
        self, directory: Path = PAGES_DIR, excerpt_chars: int = EXCERPT_CHARS
    ) -> None:
        self.directory = directory
        self.excerpt_chars = excerpt_chars

    @property
    def failures_file(self) -> Path:
        """The failure log sits beside the cache, not in it."""
        return self.directory.parent / FAILURES_FILE

    def get(self, url: str) -> PageExcerpt | None:
        path = cache_path(self.directory, url)
        if not path.is_file():
            return None
        page = PageExcerpt.model_validate_json(path.read_text(encoding="utf-8"))
        if page.status == "read" and len(page.text) > self.excerpt_chars:
            return page.model_copy(update={"text": page.text[: self.excerpt_chars]})
        return page

    def put(self, page: PageExcerpt) -> None:
        if page.not_read_reason in NOT_CACHED:
            return
        path = cache_path(self.directory, page.url)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(page.model_dump_json(), encoding="utf-8")
        temporary.replace(path)

    def pending(self, urls: Iterable[str]) -> list[str]:
        """The URLs with nothing cached: the page requests a run would make."""
        seen: dict[str, None] = {}
        for url in urls:
            if self.get(url) is None:
                seen[normalise_url(url)] = None
        return list(seen)


class PageReader:
    """Reads pages for the judge: the policy above, through a ``PageCache``."""

    def __init__(
        self,
        safe: SafeClient,
        robots: RobotsCache,
        terms: TermsCheck,
        consent: Consent,
        *,
        directory: Path = PAGES_DIR,
        excerpt_chars: int = EXCERPT_CHARS,
        pacer: HostPacer | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._safe, self._robots, self._terms, self._consent = (
            safe,
            robots,
            terms,
            consent,
        )
        self.cache = PageCache(directory, excerpt_chars)
        self.excerpt_chars = excerpt_chars
        self._pacer = pacer or HostPacer()
        self._now = now
        self._served: set[str] = set()  # hosts that gave us a page in this run
        self._refused: Counter[str] = Counter()  # pages in a row, per host

    def cached(self, url: str) -> PageExcerpt | None:
        return self.cache.get(url)

    def pending(self, urls: Iterable[str]) -> list[str]:
        return self.cache.pending(urls)

    # --- one page ------------------------------------------------------------------

    def _not_read(
        self,
        url: str,
        reason: NotReadReason,
        *,
        http_status: int | None = None,
        error: str | None = None,
    ) -> PageExcerpt:
        return PageExcerpt(
            url=url,
            fetched_at=self._now(),
            status="not_read",
            not_read_reason=reason,
            http_status=http_status,
            error=error,
        )

    def _record_failure(self, page: PageExcerpt) -> None:
        row = {
            "url": redact_url(page.url),
            "host": domain_of(page.url),
            "reason": page.not_read_reason,
            "status": page.http_status,
            "error": page.error,
            "time": page.fetched_at.isoformat(),
        }
        path = self.cache.failures_file
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    async def read(self, url: str) -> PageExcerpt:
        """The page for ``url``: from the cache, else fetched if the policy allows."""
        url = normalise_url(url)
        if (hit := self.cached(url)) is not None:
            return hit
        page = await self._fetch(url)
        if page.not_read_reason in FAILURES:
            self._record_failure(page)
        self.cache.put(page)
        return page

    async def _fetch(self, url: str) -> PageExcerpt:
        try:
            if not await self._robots.allowed(self._safe, url):
                return self._not_read(url, "robots")
            if not self._consent.covers(domain_of(url)):
                verdict = await self._terms(url)
                # A site with no readable terms page has set no terms against us; the
                # owner's decision (2026-12-22) is to treat that as free use. robots.txt
                # was already checked above and still applies.
                if verdict == "restrictive":
                    return self._not_read(url, "terms")
            response, refused_with = await self._request(url)
        except TermsKeptOut:
            return self._not_read(url, "terms")
        except Refused as refused:
            reason = REFUSAL_REASONS.get(refused.reason, "unreachable")
            word = failure_word(refused) if reason == "unreachable" else None
            return self._not_read(url, reason, error=word)
        if response is None:
            return self._not_read(url, "rate_limited", http_status=refused_with)
        if response.status != 200:
            reason = "gone" if response.status in GONE else "unreachable"
            return self._not_read(url, reason, http_status=response.status)
        content_type = response.headers.get("content-type") or ""
        kind = detect_type(response.body, content_type)
        if kind == "disallowed":
            return self._not_read(url, "unsupported_type")
        if response.truncated or (
            kind == "html" and len(response.body) > SAMPLE_MAX_BYTES
        ):
            return self._not_read(url, "too_large")
        parsed = await asyncio.to_thread(read_page, response)
        if parsed.kind is Kind.PDF and not parsed.parsed:
            return self._not_read(url, "pdf_unparsed")
        if parsed.script_only:
            return self._not_read(url, "script_only")
        title = sanitise_for_model(parsed.title)
        text = " ".join(sanitise_for_model(parsed.text).split())
        # The reader's text starts with the <title>; it is sent once, as the title.
        if title and text.startswith(" ".join(title.split())):
            text = text[len(" ".join(title.split())) :].lstrip()
        if injection_signals(f"{title}\n{text}"):
            return self._not_read(url, "flagged_injection")
        return PageExcerpt(
            url=url,
            fetched_at=self._now(),
            status="read",
            kind=parsed.kind.value,  # type: ignore[arg-type]
            title=clip(title, TITLE_CHARS),
            text=text[: self.excerpt_chars],
            content_hash=content_hash(text, response.body),
        )

    def _too_fast(self, host: str, status: int) -> bool:
        return status in TOO_FAST or (status == 403 and host in self._served)

    def _hop_check(self, start: str) -> Callable[[str], Awaitable[bool]]:
        """robots.txt before every hop, and for a redirect to another host the terms
        and pace of that host too: they were checked for the first host only."""
        robots = self._robots.checker(self._safe)

        async def allow(hop: str) -> bool:
            if not await robots(hop):
                return False
            host = domain_of(hop)
            if host != start:
                covered = self._consent.covers(host)
                if not covered and await self._terms(hop) == "restrictive":
                    raise TermsKeptOut(host)
                delay = await self._robots.crawl_delay(self._safe, hop)
                await self._pacer.wait(host, delay)
            return True

        return allow

    async def _request(self, url: str) -> tuple[SafeResponse | None, int | None]:
        """The answer for ``url``; or ``None`` and the last status when the host keeps
        refusing the pace (no status when it was already given up on)."""
        host = domain_of(url)
        delay = await self._robots.crawl_delay(self._safe, url)
        status: int | None = None
        for attempt in range(1, REFUSED_TRIES + 1):
            if self._refused[host] >= GIVE_UP_AFTER:
                return None, status
            await self._pacer.wait(host, delay)
            response = await self._safe.get(
                url,
                max_bytes=SAMPLE_MAX_PDF_BYTES,
                timeout_s=SAMPLE_TIMEOUT_S,
                allow=self._hop_check(host),
            )
            if not self._too_fast(host, response.status):
                self._refused[host] = 0
                if response.status == 200:
                    self._served.add(host)
                return response, None
            status = response.status
            wait = self._pacer.slow(host, retry_after(response.headers, 0.0))
            log.warning(
                "pages: %s answered %s (try %d of %d); next request in %.0fs",
                host, response.status, attempt, REFUSED_TRIES, wait,
            )  # fmt: skip
        self._refused[host] += 1
        if self._refused[host] == GIVE_UP_AFTER:
            log.warning(
                "pages: %s refused %d pages in a row; leaving its other pages for a "
                "later run",
                host, GIVE_UP_AFTER,
            )  # fmt: skip
        return None, status

    # --- many pages ----------------------------------------------------------------

    async def fetch_all(
        self, urls: Sequence[str], *, hosts: int = FETCH_HOSTS
    ) -> dict[str, PageExcerpt]:
        """Read every URL, one host at a time within a host and ``hosts`` hosts at once.

        Logs one line per page (its outcome and time) and ends with the counts by
        reason, so a run that reads little says why. Pages already cached cost nothing.
        """
        unique = list(dict.fromkeys(normalise_url(u) for u in urls))
        by_host: dict[str, list[str]] = defaultdict(list)
        for url in unique:
            by_host[domain_of(url)].append(url)
        todo = len(self.pending(unique))
        progress = Progress()
        progress.phase("pages", todo)
        results: dict[str, PageExcerpt] = {}
        gate = asyncio.Semaphore(max(hosts, 1))

        async def one_host(host_urls: list[str]) -> None:
            async with gate:
                for url in host_urls:
                    fresh = self.cached(url) is None
                    if not fresh:
                        results[url] = await self.read(url)
                        continue
                    with progress.unit(redact_url(url)) as unit:
                        page = await self.read(url)
                        unit.outcome = outcome_of(page)
                    results[url] = page

        async with progress.heartbeat():
            await asyncio.gather(*(one_host(group) for group in by_host.values()))
        counts = reason_counts(results.values())
        log.info(
            "pages: %d URLs, %d fetched this run, %s",
            len(results),
            todo,
            ", ".join(f"{name} {n}" for name, n in sorted(counts.items())) or "none",
        )
        return results
