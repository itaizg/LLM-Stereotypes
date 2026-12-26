"""``crawler eval dump``: record searches and site lists, then publish one generation.

What it records (spec 005 FR-002, FR-003b, FR-009):
- plain searches: Tavily's top 20 and Brave's top 40 (two pages of 20) per query;
- per official domain, three candidate lists: operator queries, sitemaps and the Common
  Crawl index, each with its ``total_listed`` and a ``complete`` flag;
- a robots outcome for every host a candidate sits on, and the verified-file index.

Why a staged, single-generation publish (recordings rules 4 and 6): a live dump costs
money and takes minutes. If it stops half way, ``dumps/`` must stay exactly as it was,
and replay must never read a mixed set. So everything is written beside the tree, and
only when every step has finished does one locked step move it into place. Labels are
merged against the file as it is *at publish time*, under the lock, so a confirmation a
person saved while the dump ran is never overwritten by an older copy.

A refresh never writes ``expected.yaml``: it is a person's ground truth.

``--only hubs`` is a separate, later step: it needs the labels a person confirmed, so a
plain dump never fetches hubs. It reads each selected hub page and its same-site hop-1
pages once, and records their links; it sends no search query and no classifier call.
The verdicts of the files on those pages belong to ``--only verdicts`` (T047), which
covers every URL a replay can reach.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import time
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
import yaml

from crawler.config import (
    CC_MAX_REQUESTS_PER_RUN,
    HUB_MAX_BYTES,
    HUB_MAX_TAGS,
    HUB_PARALLEL_BYTES,
    HUB_TIMEOUT_S,
    REJECTED_SAMPLE_SIZE,
    SAMPLE_RETRIES,
    SEARCH_MAX_RESULTS,
    SEARCH_RETRIES,
    SEARCH_TIMEOUT_S,
)
from crawler.contracts import TITLE_MAX, ReasonCode, clip, normalise_url
from crawler.discover import (
    Crawl,
    Listing,
    RequestBudget,
    latest_crawl,
    read_commoncrawl,
    read_sitemaps,
)
from crawler.evals.recall.label import SelectedHub, read_labels, select_hubs
from crawler.evals.recall.progress import HEARTBEAT_S, Progress, log, run_log
from crawler.evals.recall.recordings import (
    DumpHit,
    HubRecording,
    Query,
    QuerySet,
    RecordingError,
    RobotsOutcome,
    SearchDump,
    SiteCandidateList,
    SiteSource,
    VerifiedIndexEntry,
    clear_staging,
    dump_json,
    dump_yaml,
    dumps_lock,
    hub_name,
    load_tree,
    recording_files,
    redact_url,
    safe_hostname,
    safe_path,
    safe_slug,
    search_name,
    site_name,
    write_manifest,
)
from crawler.evals.recall.suggest import (
    merge_suggestions,
    on_domain,
    recorded_hits,
)
from crawler.guard import detect_type, sanitise_for_model
from crawler.harvest import harvest, looks_relevant
from crawler.lexicon import Lexicon
from crawler.netsafe import Refused, SafeClient
from crawler.probe import TRANSIENT, RobotsCache
from crawler.sample import read_page
from crawler.search import BRAVE_URL, QUOTA_CODES, TAVILY_URL

STAGING_PREFIX = ".dumps-staging-"
PROVIDER_GAP_S = 1.1  # Brave's free plan allows about one request a second
BRAVE_PAGES: tuple[Literal[1, 2], ...] = (1, 2)
# Hop depth is 1 (R7): a hub's own same-site hubs are read, theirs are not. Every one is
# read, never a shortened list: an expected file on a page that was not recorded could
# not be listed or measured. Depth 1 is what bounds the run.
# Brave's ``search_lang`` takes a bare code for most languages (ja, ko, he, en) but
# rejects "pt" and "zh" with 422: Portuguese and Chinese need the regional tag.
BRAVE_REGIONAL = frozenset({"pt-br", "pt-pt", "zh-hans", "zh-hant", "en-gb"})
Pause = Callable[[float], Awaitable[None]]
RawHit = tuple[str, str]


class DumpFailed(Exception):
    """The dump stopped before publishing; ``dumps/`` was not touched (exit 1)."""


# --- the plan and its budget prompt ---------------------------------------------------


@dataclass(frozen=True)
class Plan:
    """What one dump will send, known before anything is sent."""

    queries: tuple[Query, ...]
    domains: Mapping[str, tuple[str, ...]]
    search: bool
    sites: bool
    hubs: tuple[SelectedHub, ...] = ()
    record_hubs: bool = False
    exam: str | None = None

    @property
    def plain_tavily(self) -> int:
        return len(self.queries) if self.search else 0

    @property
    def plain_brave(self) -> int:
        """Page 1 for every query; page 2 only when page 1 says there is more."""
        return len(self.queries) * len(BRAVE_PAGES) if self.search else 0

    @property
    def domain_count(self) -> int:
        return sum(len(d) for d in self.domains.values()) if self.sites else 0

    @property
    def operator_queries(self) -> int:
        return 3 * self.domain_count

    @property
    def cc_requests(self) -> int:
        return 2 * self.domain_count


def make_plan(
    queries: QuerySet,
    domains: Mapping[str, tuple[str, ...]],
    *,
    exam: str | None,
    only: str | None,
    hubs: Sequence[SelectedHub] = (),
) -> Plan:
    known = {q.exam for q in queries.queries} | set(domains)
    if exam is not None and exam not in known:
        raise RecordingError(f"no exam {exam!r} in the query set or the catalog")
    picked = tuple(q for q in queries.queries if exam in (None, q.exam))
    return Plan(
        queries=tuple(sorted(picked, key=lambda q: q.id)),
        domains={e: d for e, d in sorted(domains.items()) if exam in (None, e)},
        search=only in (None, "search"),
        sites=only in (None, "sites"),
        hubs=tuple(h for h in hubs if exam in (None, h.exam)) if only == "hubs" else (),
        record_hubs=only == "hubs",
        exam=exam,
    )


def check_limits(plan: Plan) -> None:
    """Exit 7 before any request when the Common Crawl count is over the run limit."""
    if plan.cc_requests > CC_MAX_REQUESTS_PER_RUN:
        raise RecordingError(
            f"{plan.cc_requests} Common Crawl requests planned, over the limit of "
            f"{CC_MAX_REQUESTS_PER_RUN} per run: use --exam to dump fewer domains"
        )


def budget_text(plan: Plan) -> str:
    """The numbers a person approves, each counted apart (research R14)."""
    if plan.record_hubs:
        hosts = sorted({urlsplit(h.url).hostname or "" for h in plan.hubs})
        return "\n".join(
            [
                "crawler eval dump --only hubs will fetch, at most:",
                f"  hub pages: {len(plan.hubs)} selected, plus every same-site hop-1 "
                "page each of them links to (one hop, no cap; the count is known only "
                "once the hubs are read, and the log shows it as `n of N`)",
                f"  hosts: {', '.join(hosts)}",
                "  every fetch goes through robots.txt, the address policy and the "
                "shared host-slot spacing; a 403 or a robots refusal is recorded as "
                "blocked, with no retry",
                "  search queries: 0; classifier calls: 0 "
                "(the verdicts of the files on these pages come from "
                "`crawler eval dump --only verdicts`)",
            ]
        )
    return "\n".join(
        [
            "crawler eval dump will send, at most:",
            f"  plain queries: {plan.plain_tavily} to Tavily, "
            f"{plan.plain_brave} to Brave "
            "(page 2 only when page 1 says there is more)",
            f"  operator queries: {plan.operator_queries} "
            f"(3 per domain, {plan.domain_count} domains)",
            f"  Common Crawl requests: {plan.cc_requests} "
            "(2 per domain), plus one crawl-list request; retries when the index asks "
            f"to slow down also count towards the {CC_MAX_REQUESTS_PER_RUN} allowed "
            "per run",
            "  classifier calls: 0 (the validator's verdicts are a separate step)",
            "  sitemap and robots.txt fetches from each official domain, at the "
            "shared host-slot spacing",
        ]
    )


# --- providers ------------------------------------------------------------------------


def _reason(response: httpx.Response) -> str:
    """The provider's own error text (first 800 characters), for the failure message."""
    return " ".join(response.text.split())[:800]


def brave_lang(lang: str) -> str:
    """The ``search_lang`` Brave accepts for a query language such as ``pt-BR``."""
    tag = lang.lower()
    return tag if tag in BRAVE_REGIONAL else tag.split("-", 1)[0]


async def _send(
    send: Callable[[], Awaitable[httpx.Response]],
    provider: str,
    pause: Pause,
    what: str,
) -> httpx.Response:
    """One provider request with the crawler's retries; quota and 4xx end the dump."""
    last = "unavailable"
    for attempt in range(SEARCH_RETRIES + 1):
        try:
            response = await send()
        except httpx.TimeoutException:
            last = "timeout"
        except httpx.TransportError:
            last = "connection error"
        else:
            if response.status_code in QUOTA_CODES:
                raise DumpFailed(
                    f"{provider}: quota or rate limit ({response.status_code}) "
                    f"for {what}: {_reason(response)}"
                )
            if response.status_code >= 500:
                last = f"http {response.status_code}"
            elif response.status_code != 200:
                raise DumpFailed(
                    f"{provider}: http {response.status_code} for {what}: "
                    f"{_reason(response)}"
                )
            else:
                return response
        if attempt < SEARCH_RETRIES:
            log.warning("%s: %s for %s, retrying", provider, last, what)
            await pause(PROVIDER_GAP_S)
    raise DumpFailed(f"{provider}: {last} after {SEARCH_RETRIES + 1} tries for {what}")


def _rows(rows: object) -> list[RawHit]:
    hits: list[RawHit] = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and isinstance(row.get("url"), str):
            hits.append((row["url"], str(row.get("title") or "")))
    return hits[:SEARCH_MAX_RESULTS]


async def call_tavily(
    client: httpx.AsyncClient,
    key: str,
    text: str,
    pause: Pause,
    *,
    domain: str | None = None,
) -> list[RawHit]:
    """Tavily's top 20 for ``text``, restricted to ``domain`` when one is given."""
    body: dict[str, Any] = {"query": text, "max_results": SEARCH_MAX_RESULTS}
    if domain:
        body["include_domains"] = [domain]

    async def send() -> httpx.Response:
        return await client.post(
            TAVILY_URL,
            json=body,
            headers={"Authorization": f"Bearer {key}"},
            timeout=SEARCH_TIMEOUT_S,
        )

    response = await _send(send, "tavily", pause, f"query {text!r}")
    try:
        return _rows(response.json().get("results"))
    except (ValueError, AttributeError):
        raise DumpFailed("tavily: unreadable reply") from None


async def call_brave(
    client: httpx.AsyncClient,
    key: str,
    text: str,
    lang: str | None,
    page: int,
    pause: Pause,
) -> tuple[list[RawHit], bool]:
    """One page of Brave's results and whether it says a next page exists.

    ``offset`` is a page index (research R1): ``offset=1`` returns results 21-40.
    """
    params = {
        "q": text,
        "count": str(SEARCH_MAX_RESULTS),
        "offset": str(page - 1),
        "safesearch": "strict",
    }
    if lang:
        params["search_lang"] = brave_lang(lang)

    async def send() -> httpx.Response:
        return await client.get(
            BRAVE_URL,
            params=params,
            headers={"X-Subscription-Token": key, "Accept": "application/json"},
            timeout=SEARCH_TIMEOUT_S,
        )

    response = await _send(send, "brave", pause, f"page {page} of {text!r}")
    try:
        data = response.json()
        more = bool((data.get("query") or {}).get("more_results_available"))
        return _rows((data.get("web") or {}).get("results")), more
    except (ValueError, AttributeError):
        raise DumpFailed("brave: unreadable reply") from None


def _hits(raw: list[RawHit], start: int) -> tuple[DumpHit, ...]:
    """Redacted, sanitised hits ranked from ``start`` (rank is global across pages)."""
    found: list[DumpHit] = []
    for rank, (url, title) in enumerate(raw, start=start):
        try:
            clean, changed = redact_url(url)
            parts = urlsplit(clean)
        except (RecordingError, ValueError):
            continue  # not a URL: nothing to record, and its rank stays its own
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            continue
        found.append(
            DumpHit(
                url=clean,
                title=clip(sanitise_for_model(title), TITLE_MAX),
                rank=rank,
                redacted=changed,
            )
        )
    return tuple(found)


async def record_search(
    plan: Plan,
    client: httpx.AsyncClient,
    keys: Mapping[str, str],
    now: datetime,
    pause: Pause,
    *,
    progress: Progress | None = None,
) -> dict[str, SearchDump]:
    """Plain searches: Tavily page 1, Brave pages 1 and 2 (page 2 if offered)."""
    progress = progress or Progress()
    progress.phase("search queries", len(plan.queries))
    found: dict[str, SearchDump] = {}
    for query in plan.queries:
        with progress.unit(query.id) as unit:
            tavily = await call_tavily(client, keys["tavily"], query.text, pause)
            dump = SearchDump(
                query_id=query.id,
                provider="tavily",
                page=1,
                recorded_at=now,
                hits=_hits(tavily, 1),
            )
            found[search_name(dump)] = dump
            hits = len(dump.hits)
            for page in BRAVE_PAGES:
                await pause(PROVIDER_GAP_S)
                raw, more = await call_brave(
                    client, keys["brave"], query.text, query.lang, page, pause
                )
                dump = SearchDump(
                    query_id=query.id,
                    provider="brave",
                    page=page,
                    recorded_at=now,
                    more_results_available=more,
                    hits=_hits(raw, (page - 1) * SEARCH_MAX_RESULTS + 1),
                )
                found[search_name(dump)] = dump
                hits += len(dump.hits)
                if not more:
                    break
            unit.outcome = f"{hits} hits from tavily and brave"
    return found


# --- site lists -----------------------------------------------------------------------


def _list(
    exam: str,
    domain: str,
    source: SiteSource,
    now: datetime,
    listing: Listing,
    titles: Mapping[str, str],
    lexicon: Lexicon,
) -> SiteCandidateList:
    """The relevant URLs of a listing, all of them, and a sample of the rejected ones.

    The sample is what lets E1 see the relevance rule's own misses: a person labels it,
    and the share that are exam files estimates how many the rule threw away.
    """
    candidates: list[tuple[str, str | None]] = []
    rejected: dict[str, tuple[str, str | None]] = {}
    for url in listing.urls:
        title = titles.get(url, "")
        clean, _ = redact_url(url)
        entry = (clean, clip(title, TITLE_MAX) if title else None)
        if looks_relevant(url, title, lexicon):
            candidates.append(entry)
        else:
            rejected.setdefault(normalise_url(clean), entry)
    candidates.sort(key=lambda c: c[0])
    return SiteCandidateList(
        exam=exam,
        domain=domain,
        source=source,
        recorded_at=now,
        total_listed=listing.total_listed,
        complete=listing.complete,
        incomplete_reason=listing.reason if not listing.complete else None,
        crawl_id=listing.crawl_id,
        candidates=tuple(candidates),
        rejected_listed=len(rejected),
        rejected_sample=tuple(
            rejected[key] for key in sorted(rejected, key=_draw)[:REJECTED_SAMPLE_SIZE]
        ),
    )


def _draw(url: str) -> str:
    """A fixed random order for URLs: the lowest hashes are the sample.

    Unrelated to what the URL says, so the sample is fair; the same on every refresh, so
    labels are reused; and the same across lists, so a URL that the sitemap and Common
    Crawl both reject tends to be drawn in both and is labelled once.
    """
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


async def _operator_listing(
    plan_queries: tuple[Query, ...],
    domain: str,
    client: httpx.AsyncClient,
    keys: Mapping[str, str],
    pause: Pause,
) -> tuple[Listing, Listing, dict[str, str]]:
    """Brave ``site:`` queries (with and without ``ext:pdf``) and Tavily's filter.

    The terms are the exam's first plain query, so each method looks for the same. A
    provider can ignore the operator, so results from other sites are dropped. Only the
    first page is read: a list with more behind it is marked incomplete.
    """
    first = plan_queries[0]
    brave: dict[str, str] = {}
    more_brave = False
    for operator in (
        f"site:{domain} ext:pdf {first.text}",
        f"site:{domain} {first.text}",
    ):
        await pause(PROVIDER_GAP_S)
        raw, more = await call_brave(
            client, keys["brave"], operator, first.lang, 1, pause
        )
        more_brave = more_brave or more
        brave.update(_on_domain(raw, domain))
    raw = await call_tavily(client, keys["tavily"], first.text, pause, domain=domain)
    tavily = _on_domain(raw, domain)
    more_tavily = len(raw) >= SEARCH_MAX_RESULTS

    def listing(found: Mapping[str, str], more: bool) -> Listing:
        return Listing(
            tuple(found), len(found), not more, "result_limit" if more else None
        )

    return (
        listing(brave, more_brave),
        listing(tavily, more_tavily),
        {**tavily, **brave},
    )


def _on_domain(raw: Sequence[RawHit], domain: str) -> dict[str, str]:
    """Normalised URL to title, for the results that are on ``domain``."""
    found: dict[str, str] = {}
    for url, title in raw:
        try:
            if on_domain(url, (domain,)):
                found[normalise_url(url)] = title
        except ValueError:
            continue  # not a URL
    return found


async def robots_outcome(
    safe: SafeClient,
    robots: RobotsCache,
    host: str,
    urls: Collection[str],
    now: datetime,
) -> RobotsOutcome:
    """Which recorded URLs on ``host`` robots.txt allows (E3's fake web serves it).

    A robots.txt that cannot be read is asked for once, not once per URL.
    """
    allowed: set[str] = set()
    disallowed: set[str] = set()
    unreadable: set[str] = set()
    for url in urls:
        parts = urlsplit(url)
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        origin = f"{parts.scheme}://{parts.netloc}"
        try:
            ok = origin not in unreadable and await robots.allowed(safe, url)
        except Refused:
            unreadable.add(origin)
            ok = False  # robots.txt could not be read: not allowed to fetch
        (allowed if ok else disallowed).add(path or "/")
    return RobotsOutcome(
        host=host,
        allowed_paths=tuple(sorted(allowed)),
        disallowed_paths=tuple(sorted(disallowed)),
        recorded_at=now,
    )


async def record_sites(
    plan: Plan,
    client: httpx.AsyncClient,
    safe: SafeClient,
    robots: RobotsCache,
    keys: Mapping[str, str],
    lexicon: Lexicon,
    now: datetime,
    pause: Pause,
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    progress: Progress | None = None,
) -> tuple[dict[str, SiteCandidateList], dict[str, RobotsOutcome]]:
    """Operator, sitemap and Common Crawl lists for each official domain of the plan."""
    progress = progress or Progress()
    lists: dict[str, SiteCandidateList] = {}
    by_host: dict[str, set[str]] = {}
    budget = RequestBudget()
    crawl: Crawl | None = None
    if plan.cc_requests:
        crawl = await latest_crawl(safe)
    progress.phase("site lists", sum(len(d) for d in plan.domains.values()))
    for exam, domains in plan.domains.items():
        exam_queries = tuple(q for q in plan.queries if q.exam == exam)
        for domain in domains:
            host = safe_hostname(domain)
            with progress.unit(f"{exam} {host}") as unit:
                methods: list[tuple[SiteSource, Listing, Mapping[str, str]]] = []
                if exam_queries:
                    brave, tavily, titles = await _operator_listing(
                        exam_queries, host, client, keys, pause
                    )
                    methods += [
                        ("operator_brave", brave, titles),
                        ("operator_tavily", tavily, titles),
                    ]
                methods.append(("sitemap", await read_sitemaps(safe, robots, host), {}))
                if crawl is None:
                    cc = Listing((), 0, False, "crawl list unavailable")
                else:
                    cc = await read_commoncrawl(safe, crawl, host, budget, sleep=sleep)
                methods.append(("commoncrawl", cc, {}))
                kept = 0
                for source, listing, titles in methods:
                    recorded = _list(exam, host, source, now, listing, titles, lexicon)
                    lists[site_name(recorded)] = recorded
                    kept += len(recorded.candidates)
                    if not listing.complete:
                        log.warning(
                            "%s %s %s: list incomplete: %s",
                            exam,
                            host,
                            source,
                            listing.reason,
                        )
                    for url, _ in recorded.candidates:
                        by_host.setdefault(urlsplit(url).hostname or host, set()).add(
                            url
                        )
                unit.outcome = f"{len(methods)} lists, {kept} relevant candidates"
    outcomes = await _robots_for(safe, robots, by_host, now, progress)
    return lists, outcomes


async def _gather[T](work: Iterable[Coroutine[Any, Any, T]]) -> list[T]:
    """``asyncio.gather`` that stops its siblings when one fails, then re-raises it.

    A dump that fails must stop fetching at once, and its caller must see the failure
    itself (``DumpFailed``, ``RecordingError``), not an ``ExceptionGroup`` around it.
    """
    tasks = [asyncio.ensure_future(item) for item in work]
    try:
        return await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def _robots_for(
    safe: SafeClient,
    robots: RobotsCache,
    by_host: Mapping[str, Collection[str]],
    now: datetime,
    progress: Progress,
) -> dict[str, RobotsOutcome]:
    """One robots outcome per host, hosts in parallel (one host's URLs in order).

    A host reads its own robots.txt once, so hosts never contend; the host slots keep
    each host's requests apart and cap the requests in flight overall.
    """
    progress.phase("robots outcomes", len(by_host))

    async def one(host: str, urls: Collection[str]) -> tuple[str, RobotsOutcome]:
        with progress.unit(host) as unit:
            outcome = await robots_outcome(safe, robots, host, sorted(urls), now)
            unit.outcome = f"{len(urls)} urls checked"
        return host, outcome

    pairs = await _gather(one(host, urls) for host, urls in sorted(by_host.items()))
    return dict(pairs)


# --- hubs -----------------------------------------------------------------------------


def _hub_links(
    links: Sequence[tuple[str, str]], own: str
) -> tuple[tuple[str, str], ...]:
    """Outbound links, redacted and clipped, in page order, with no repeat pair."""
    kept: dict[tuple[str, str], None] = {}
    for link, anchor in links:
        try:
            clean, _ = redact_url(link)
        except RecordingError:
            continue
        if normalise_url(clean) == normalise_url(own):
            continue  # a link to the page itself says nothing about its files
        kept[(clean, clip(sanitise_for_model(" ".join(anchor.split())), TITLE_MAX))] = (
            None
        )
    return tuple(kept)


@dataclass
class HubTurns:
    """What hub pages of different hosts may not do at the same time, to bound memory.

    Taken in this order, always: ``large``, then ``parsing``.
    """

    large: asyncio.Lock = field(default_factory=asyncio.Lock)
    parsing: asyncio.Lock = field(default_factory=asyncio.Lock)


class _TooLong(Exception):
    """A page longer than the limit it was read with; nothing of it is kept."""

    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


async def record_hub(
    safe: SafeClient,
    robots: RobotsCache,
    hub: SelectedHub,
    now: datetime,
    turns: HubTurns | None = None,
) -> HubRecording:
    """One page: its status, its outcome, and its outbound links when it was read.

    A robots refusal and a 403 are ``blocked`` and never retried (FR-020); a missing
    page, a server error that outlasts the retry and a refused address are
    ``unreachable``. The links are what the crawler's own page reader finds.

    The page is read whole: E2 scores its links as the page's full yield, so a cut page
    would look like missed files. A page that does not finish in ``HUB_TIMEOUT_S`` or
    passes ``HUB_MAX_BYTES`` or ``HUB_MAX_TAGS`` is ``unreachable``, never a partial
    ``ok``.

    Hosts are read in parallel, so the limits of one page do not bound the run. A page
    over ``HUB_PARALLEL_BYTES`` is dropped and read again in its ``turns.large``, which
    costs one more request for a very rare page, and pages are parsed one at a time.
    Parsing holds the interpreter lock, so taking turns there costs no time.
    """
    turns = turns or HubTurns()
    clean, _ = redact_url(hub.url)
    try:
        return await _read_hub(safe, robots, hub, now, turns, HUB_PARALLEL_BYTES)
    except _TooLong:
        log.info("hub %s: over %d bytes, read alone", clean, HUB_PARALLEL_BYTES)
    async with turns.large:
        try:
            return await _read_hub(safe, robots, hub, now, turns, HUB_MAX_BYTES)
        except _TooLong as page:
            log.warning("hub %s: over %d bytes, refused", clean, HUB_MAX_BYTES)
            return _hub_recording(hub, now, "unreachable", page.status)


def _hub_recording(
    hub: SelectedHub,
    now: datetime,
    outcome: Literal["ok", "blocked", "unreachable"],
    status: int | None = None,
    links: tuple[tuple[str, str], ...] = (),
) -> HubRecording:
    return HubRecording(
        url=redact_url(hub.url)[0],
        exam=hub.exam,
        source=hub.source,
        rank=hub.rank,
        status=status,
        outcome=outcome,
        links=links,
        recorded_at=now,
    )


async def _read_hub(
    safe: SafeClient,
    robots: RobotsCache,
    hub: SelectedHub,
    now: datetime,
    turns: HubTurns,
    max_bytes: int,
) -> HubRecording:
    """``record_hub`` for one size limit; ``_TooLong`` when the page passes it."""
    clean, _ = redact_url(hub.url)
    result = partial(_hub_recording, hub, now)
    status: int | None = None
    for _attempt in range(SAMPLE_RETRIES + 1):
        try:
            response = await safe.get(
                hub.url,
                max_bytes=max_bytes,
                timeout_s=HUB_TIMEOUT_S,
                allow=robots.checker(safe),
            )
        except Refused as refused:
            if refused.reason is ReasonCode.BLOCKED:
                return result("blocked")
            if refused.reason in TRANSIENT:
                log.warning("hub %s: %s, retrying", clean, refused.reason.value)
                continue
            return result("unreachable")
        status = response.status
        if status >= 500:
            log.warning("hub %s: http %s, retrying", clean, status)
            continue
        if status == 403:
            return result("blocked", status)
        if not 200 <= status < 300:
            return result("unreachable", status)
        content_type = response.headers.get("content-type") or ""
        if detect_type(response.body, content_type) != "html":
            return result("unreachable", status)  # no page to read links from
        if response.truncated:
            raise _TooLong(status)
        if (tags := response.body.count(b"<")) > HUB_MAX_TAGS:
            log.warning("hub %s: %d tags, refused", clean, tags)
            return result("unreachable", status)
        async with turns.parsing:
            page = await asyncio.to_thread(read_page, response)
            return result("ok", status, _hub_links(page.links, hub.url))
    return result("unreachable", status)


@dataclass(frozen=True)
class HubDump:
    recorded: dict[str, HubRecording]  # staged path -> recording
    outcomes: dict[str, RobotsOutcome]


async def record_hubs(
    hubs: Sequence[SelectedHub],
    safe: SafeClient,
    robots: RobotsCache,
    lexicon: Lexicon,
    now: datetime,
    *,
    progress: Progress | None = None,
) -> HubDump:
    """Each selected hub, then the same-site hubs ``harvest`` finds on it (one hop).

    ``children`` lists the hop-1 pages that were recorded, as E2 looks them up. A page
    is read once per exam, however many hubs link to it. Robots outcomes cover the hub
    pages and the harvested files on those same hosts, so no extra host is contacted.

    Different hosts are fetched in parallel; one host's pages go one at a time, in the
    order they were asked for. That is the politeness the host slots enforce anyway
    (one request per host per interval), so a lock per host costs no time and keeps a
    host's robots.txt to a single read. Large pages and parsing take turns across hosts
    (``HubTurns``), so the run's memory is bounded, not only a page's. The
    recordings do not depend on the order in which pages finish.
    """
    progress = progress or Progress()
    done: dict[tuple[str, str], HubRecording] = {}
    started: dict[tuple[str, str], asyncio.Future[HubRecording]] = {}
    host_locks: dict[str, asyncio.Lock] = {}
    turns = HubTurns()

    async def load(hub: SelectedHub, key: tuple[str, str]) -> HubRecording:
        host = urlsplit(hub.url).hostname or ""
        async with host_locks.setdefault(host, asyncio.Lock()):
            with progress.unit(f"{hub.exam} {redact_url(hub.url)[0]}") as unit:
                done[key] = await record_hub(safe, robots, hub, now, turns)
                unit.outcome = _hub_outcome(done[key])
        return done[key]

    async def fetch(hub: SelectedHub) -> HubRecording:
        key = (hub.exam, normalise_url(hub.url))
        if key in done:
            return done[key]
        if key not in started:
            started[key] = asyncio.ensure_future(load(hub, key))
        return await started[key]

    progress.phase("hub pages", len(hubs))
    selected = await _gather(fetch(h) for h in hubs)
    followed: list[tuple[SelectedHub, HubRecording, list[str]]] = []
    for hub, first in zip(hubs, selected, strict=True):
        if first.outcome != "ok":
            continue
        wanted = harvest(first.links, lexicon, base_url=first.url).hubs
        kept = [u for u in wanted if u != normalise_url(first.url)]
        followed.append((hub, first, kept))
    pending = {
        (hub.exam, normalise_url(url)) for hub, _, urls in followed for url in urls
    } - set(done)
    progress.phase("hop-1 pages", len(pending))
    await _gather(
        fetch(SelectedHub(hub.exam, url, hub.source, None))
        for hub, _, urls in followed
        for url in urls
    )
    for hub, first, urls in followed:
        done[(hub.exam, normalise_url(hub.url))] = first.model_copy(
            update={"children": tuple(urls)}
        )
    by_host: dict[str, set[str]] = {}
    for rec in done.values():
        host = urlsplit(rec.url).hostname or ""
        urls = by_host.setdefault(host, set())
        urls.add(rec.url)
        if rec.outcome == "ok":
            urls.update(
                f.url
                for f in harvest(rec.links, lexicon, base_url=rec.url).files
                if urlsplit(f.url).hostname == host
            )
    outcomes = await _robots_for(safe, robots, by_host, now, progress)
    ordered = sorted(done.values(), key=lambda r: (r.exam, r.url))
    return HubDump({hub_name(r): r for r in ordered}, outcomes)


def _hub_outcome(rec: HubRecording) -> str:
    status = "no response" if rec.status is None else f"http {rec.status}"
    return f"{rec.outcome} ({status}), {len(rec.links)} links"


# --- staging and publishing -----------------------------------------------------------


def staging_dir(root: Path, now: datetime) -> Path:
    return root.parent / f"{STAGING_PREFIX}{now:%Y%m%dT%H%M%S}"


def start_staging(root: Path, now: datetime) -> Path:
    """A fresh staging directory holding a copy of the current recordings.

    A stale one from a stopped dump is deleted first (recordings rule 4).
    """
    clear_staging(root.parent)
    staging = staging_dir(root, now)
    for rel in recording_files(root):
        target = safe_path(staging, rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, target)
    staging.mkdir(parents=True, exist_ok=True)
    return staging


def stage(staging: Path, rel: str, text: str) -> None:
    target = safe_path(staging, rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def stage_recordings(
    staging: Path,
    searches: Mapping[str, SearchDump],
    sites: Mapping[str, SiteCandidateList],
    robots: Mapping[str, RobotsOutcome],
    verified: list[VerifiedIndexEntry] | None,
    replaced_exams: Collection[str],
    replaced_queries: Collection[str],
    hubs: Mapping[str, HubRecording] | None = None,
    replaced_hub_exams: Collection[str] | None = None,
) -> None:
    """Overwrite the parts this dump re-recorded; leave every other file as copied.

    ``hubs`` is ``None`` when this dump did not record hubs. Otherwise the hub files of
    ``replaced_hub_exams`` (every exam when ``None``) are swapped for the new ones. A
    hub dump adds to a host's robots entry instead of replacing it: the site dump
    recorded that host's candidate paths, and they must stay.
    """
    if searches or replaced_queries:
        for old in (staging / "search").glob("*.json"):
            if old.name.split(".", 1)[0] in replaced_queries:
                old.unlink()
        for rel, search in searches.items():
            stage(staging, rel, dump_json(search.model_dump(mode="json")))
    if sites or replaced_exams:
        for exam in replaced_exams:
            for old in (staging / "sites" / exam).glob("*.json"):
                old.unlink()
        for rel, site in sites.items():
            stage(staging, rel, dump_json(site.model_dump(mode="json")))
    if hubs is not None:
        wiped = (
            None
            if replaced_hub_exams is None
            else {safe_slug(e, "exam") for e in replaced_hub_exams}
        )
        for folder in sorted((staging / "hubs").glob("*")):
            if folder.is_dir() and (wiped is None or folder.name in wiped):
                for old in folder.glob("*.json"):
                    old.unlink()
        for rel, hub in hubs.items():
            stage(staging, rel, dump_json(hub.model_dump(mode="json")))
    if robots:
        path = staging / "robots.yaml"
        merged: dict[str, Any] = (
            yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if path.is_file()
            else {}
        )
        for host, outcome in robots.items():
            entry = outcome.model_dump(mode="json")
            entry.pop("host")
            before = merged.get(host) if hubs is not None else None
            if before:
                # The new outcome wins for every path it covers; the rest stay.
                covered = set(entry["allowed_paths"]) | set(entry["disallowed_paths"])
                for key in ("allowed_paths", "disallowed_paths"):
                    entry[key] = sorted(
                        set(entry[key]) | (set(before.get(key, ())) - covered)
                    )
            merged[host] = entry
        stage(staging, "robots.yaml", dump_yaml(merged))
    if verified is not None:
        ordered = sorted(verified, key=lambda x: (x.exam, x.url))
        stage(
            staging,
            "verified_index.yaml",
            dump_yaml([x.model_dump(mode="json") for x in ordered]),
        )


def publish(
    root: Path,
    staging: Path,
    now: datetime,
    lexicon: Lexicon,
    domains_by_exam: Mapping[str, Collection[str]],
) -> str:
    """Move the staged generation into ``root`` in one locked step; return the manifest.

    Under the lock: merge labels against the file as it is now, carry ``expected.yaml``
    over unchanged, write the staged manifest, replace every recording file, drop files
    the new generation no longer has, and replace ``MANIFEST.json`` last. A stop before
    the replacements leaves ``root`` untouched; a stop inside leaves a tree the loader
    refuses (rule 3), never a mixed one that replays.
    """
    root.mkdir(parents=True, exist_ok=True)
    with dumps_lock(root, notify=["waiting for a label save to finish…"]):
        merged = merge_suggestions(
            read_labels(root),
            recorded_hits(load_tree(staging, verify=False)),
            lexicon,
            domains_by_exam,
        )
        ordered = sorted(merged, key=lambda x: (x.exam, x.url))
        stage(
            staging,
            "labels.yaml",
            dump_yaml([x.model_dump(mode="json") for x in ordered]),
        )
        expected = root / "expected.yaml"
        if expected.is_file():
            shutil.copy2(expected, staging / "expected.yaml")
        else:
            (staging / "expected.yaml").unlink(missing_ok=True)
        queries = QuerySet.model_validate(
            yaml.safe_load((staging / "queries.yaml").read_text(encoding="utf-8"))
        )
        version = write_manifest(staging, now, queries.version)
        staged = recording_files(staging)
        for rel in sorted(staged):
            target = safe_path(root, rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staging / rel, target)
        for rel in sorted(set(recording_files(root)) - set(staged)):
            (root / rel).unlink()
        os.replace(staging / "MANIFEST.json", root / "MANIFEST.json")
    shutil.rmtree(staging, ignore_errors=True)
    return version


@dataclass(frozen=True)
class DumpResult:
    searches: int
    sites: int
    hits: int
    candidates: int
    labels_new: int
    manifest: str
    seconds: float
    hubs: int = 0
    hubs_blocked: int = 0
    hubs_unreachable: int = 0


async def run_dump(
    plan: Plan,
    root: Path,
    *,
    client: httpx.AsyncClient,
    safe: SafeClient,
    robots: RobotsCache,
    keys: Mapping[str, str],
    lexicon: Lexicon,
    domains_by_exam: Mapping[str, Collection[str]],
    verified: list[VerifiedIndexEntry] | None,
    now: datetime,
    pause: Pause = asyncio.sleep,
    sleep: Pause = asyncio.sleep,
    heartbeat_s: float = HEARTBEAT_S,
) -> DumpResult:
    """Record, stage and publish. Approval has already been given by the caller."""
    started = time.monotonic()
    progress = Progress()
    staging = start_staging(root, now)
    log.info(
        "staging in %s; nothing in %s changes until the dump is published",
        staging,
        root,
    )
    try:
        searches: dict[str, SearchDump] = {}
        sites: dict[str, SiteCandidateList] = {}
        outcomes: dict[str, RobotsOutcome] = {}
        hub_dump: HubDump | None = None
        async with progress.heartbeat(heartbeat_s):
            if plan.search:
                searches = await record_search(
                    plan, client, keys, now, pause, progress=progress
                )
            if plan.sites:
                sites, outcomes = await record_sites(
                    plan,
                    client,
                    safe,
                    robots,
                    keys,
                    lexicon,
                    now,
                    pause,
                    sleep=sleep,
                    progress=progress,
                )
            if plan.record_hubs:
                hub_dump = await record_hubs(
                    plan.hubs, safe, robots, lexicon, now, progress=progress
                )
                outcomes = hub_dump.outcomes
        log.info("recording finished; staging and publishing")
        stage_recordings(
            staging,
            searches,
            sites,
            outcomes,
            verified,
            replaced_exams=set(plan.domains) if plan.sites else set(),
            replaced_queries={q.id for q in plan.queries} if plan.search else set(),
            hubs=hub_dump.recorded if hub_dump else None,
            replaced_hub_exams=None if plan.exam is None else {plan.exam},
        )
        before = {(x.exam, x.url) for x in read_labels(root)}
        manifest = publish(root, staging, now, lexicon, domains_by_exam)
    except BaseException as error:
        log.error(
            "dump stopped before publishing (%s); %s is untouched",
            type(error).__name__,
            root,
        )
        shutil.rmtree(staging, ignore_errors=True)
        raise
    after = {(x.exam, x.url) for x in read_labels(root)}
    log.info(
        "published recordings %s in %.0fs", manifest[:12], time.monotonic() - started
    )
    return DumpResult(
        searches=len(searches),
        sites=len(sites),
        hits=sum(len(s.hits) for s in searches.values()),
        candidates=sum(len(s.candidates) for s in sites.values()),
        labels_new=len(after - before),
        manifest=manifest,
        seconds=time.monotonic() - started,
        hubs=len(hub_dump.recorded) if hub_dump else 0,
        hubs_blocked=sum(r.outcome == "blocked" for r in hub_dump.recorded.values())
        if hub_dump
        else 0,
        hubs_unreachable=sum(
            r.outcome == "unreachable" for r in hub_dump.recorded.values()
        )
        if hub_dump
        else 0,
    )


# --- the command ----------------------------------------------------------------------


def verified_entries(env: Mapping[str, str]) -> list[VerifiedIndexEntry] | None:
    """The pipeline's verified files as index entries, or ``None`` when not reachable.

    ``None`` carries the existing ``verified_index.yaml`` over unchanged, so a dump run
    without the pipeline files never erases what an earlier one recorded.
    """
    from crawler.evals.recall.e0 import (
        BLOB_ROOT_ENV,
        CATALOG_ENV,
        LEDGER_ENV,
        exam_languages,
        gold_files,
        read_ledger,
    )

    if not (env.get(LEDGER_ENV) and env.get(CATALOG_ENV) and env.get(BLOB_ROOT_ENV)):
        return None
    gold, _ = gold_files(
        read_ledger(Path(env[LEDGER_ENV])),
        Path(env[BLOB_ROOT_ENV]),
        exam_languages(Path(env[CATALOG_ENV])),
    )
    return [
        VerifiedIndexEntry(
            exam=f.exam, url=normalise_url(redact_url(f.url)[0]), role=f.role
        )
        for f in gold
    ]


def table(result: DumpResult, plan: Plan) -> str:
    if plan.record_hubs:
        return "\n".join(
            [
                f"dump published: recordings {result.manifest[:12]}, "
                f"{result.seconds:.0f}s",
                f"  hub pages recorded: {result.hubs} "
                f"({result.hubs_blocked} blocked, "
                f"{result.hubs_unreachable} unreachable)",
                "  next: fill in each hub's expected files with `crawler eval hubs`",
            ]
        )
    return "\n".join(
        [
            f"dump published: recordings {result.manifest[:12]}, {result.seconds:.0f}s",
            f"  search dumps: {result.searches}, hits recorded: {result.hits}",
            f"  site lists: {result.sites}, relevant candidates: {result.candidates}",
            f"  new labels to confirm: {result.labels_new} (run `crawler eval label`)",
            "  hubs: `crawler eval dump --only hubs`, after labelling; "
            "verdicts: not part of this build's dump (T047)",
        ]
    )


def handle_dump(args: Any, env: Mapping[str, str], now: datetime) -> int:
    """``crawler eval dump``: asks for the budget first, then records and publishes."""
    import sys

    from crawler.config import RunConfig
    from crawler.evals.recall.cli import (
        EXIT_FAILED,
        RESULTS,
        NotApproved,
        Precondition,
        UsageProblem,
        dumps_root,
        emit,
    )
    from crawler.evals.recall.e0 import CATALOG_ENV, RUN_ID, exam_domains
    from crawler.evals.recall.isolate import EVAL_DSN_ENV, isolated_eval
    from crawler.guard import load_safety
    from crawler.lexicon import load_lexicon
    from crawler.netsafe import SystemResolver
    from crawler.slots import HostSlots, Reserve
    from pipeline.web import SystemClock, new_client

    if args.approve_standing:
        raise UsageProblem(
            "--approve-standing has no meaning for a dump yet: approve at the terminal"
        )
    if args.only == "verdicts":
        print(
            "crawler eval dump --only verdicts: not implemented in this build",
            file=sys.stderr,
        )
        return EXIT_FAILED
    keys = {
        "tavily": env.get("TAVILY_API_KEY", ""),
        "brave": env.get("BRAVE_API_KEY", ""),
    }
    if args.only != "hubs":  # a hub dump sends no search query
        for name, var in (("tavily", "TAVILY_API_KEY"), ("brave", "BRAVE_API_KEY")):
            if not keys[name]:
                raise Precondition(f"{var} is not set")
    if not env.get(CATALOG_ENV):
        raise Precondition(f"set {CATALOG_ENV} (the dump reads the official domains)")
    root = dumps_root(env)
    queries = QuerySet.model_validate(
        yaml.safe_load((root / "queries.yaml").read_text(encoding="utf-8"))
    )
    domains = exam_domains(Path(env[CATALOG_ENV]))
    selected = select_hubs(load_tree(root)) if args.only == "hubs" else []
    plan = make_plan(queries, domains, exam=args.exam, only=args.only, hubs=selected)
    check_limits(plan)
    if plan.record_hubs and not plan.hubs:
        raise Precondition("no hubs are selected: label hits as hub first")
    if (plan.sites or plan.record_hubs) and not env.get(EVAL_DSN_ENV):
        raise Precondition(
            f"set {EVAL_DSN_ENV}: fetching official pages books host slots "
            "in the pipeline database"
        )
    # A hub dump leaves the verified index alone: it is not what it records.
    verified = None if plan.record_hubs else verified_entries(env)
    with run_log(root.parent / f"dump-{now:%Y%m%dT%H%M%S}.log"):
        log.info(
            "crawler eval dump --only %s --exam %s",
            args.only or "(all)",
            args.exam or "(all)",
        )
        log.info("plan, as shown for approval:\n%s", budget_text(plan))
        print(budget_text(plan))
        if not sys.stdin.isatty():
            raise NotApproved("a dump needs a person at the terminal to approve it")
        if input("Approve this spend? [y/N] ").strip().lower() not in {"y", "yes"}:
            raise NotApproved("the dump was not approved")
        log.info("approved at the terminal; starting")
        config = RunConfig.model_validate({"run_id": RUN_ID})

        async def live(reserve: Reserve) -> DumpResult:
            async with new_client() as web, httpx.AsyncClient(timeout=30) as api:
                slots = HostSlots(
                    reserve, SystemClock(), config.host_interval_s, config.concurrency
                )
                return await run_dump(
                    plan,
                    root,
                    client=api,
                    safe=SafeClient(web, SystemResolver(), slots),
                    robots=RobotsCache(load_safety()),
                    keys=keys,
                    lexicon=load_lexicon(),
                    domains_by_exam=domains,
                    verified=verified,
                    now=now,
                )

        def no_slots(host: str, interval_s: float) -> tuple[float, datetime]:
            raise AssertionError(
                "a search-only dump fetches nothing from official sites"
            )

        # One dump at a time: each clears old staging and copies the tree as it starts.
        # Not the recordings' own lock, so labels can still be saved while this runs.
        with dumps_lock(
            RESULTS / "dump-lock", notify=["waiting for another `crawler eval dump`…"]
        ):
            if plan.sites or plan.record_hubs:
                # Only fetching official pages books host slots, in the database.
                log.info("preparing the isolated slot schema in the pipeline database")
                with isolated_eval(env[EVAL_DSN_ENV]) as store:
                    result = asyncio.run(live(store.reserve))
            else:
                result = asyncio.run(live(no_slots))
        log.info("summary:\n%s", table(result, plan))
        emit(
            args,
            "dump",
            {
                "manifest": result.manifest,
                "searches": result.searches,
                "sites": result.sites,
            },
            table(result, plan),
            now,
        )
        return 0
