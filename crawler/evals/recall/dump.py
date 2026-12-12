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
"""

from __future__ import annotations

import asyncio
import os
import shutil
import time
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import yaml

from crawler.config import (
    CC_MAX_REQUESTS_PER_RUN,
    SEARCH_MAX_RESULTS,
    SEARCH_RETRIES,
    SEARCH_TIMEOUT_S,
)
from crawler.contracts import TITLE_MAX, clip, normalise_url
from crawler.discover import (
    Crawl,
    Listing,
    RequestBudget,
    latest_crawl,
    read_commoncrawl,
    read_sitemaps,
)
from crawler.evals.recall.label import read_labels
from crawler.evals.recall.recordings import (
    DumpHit,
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
    load_tree,
    recording_files,
    redact_url,
    safe_hostname,
    safe_path,
    search_name,
    site_name,
    write_manifest,
)
from crawler.evals.recall.suggest import merge_suggestions, recorded_hits
from crawler.guard import sanitise_for_model
from crawler.harvest import looks_relevant
from crawler.lexicon import Lexicon
from crawler.netsafe import Refused, SafeClient
from crawler.probe import RobotsCache
from crawler.search import BRAVE_URL, QUOTA_CODES, TAVILY_URL

STAGING_PREFIX = ".dumps-staging-"
PROVIDER_GAP_S = 1.1  # Brave's free plan allows about one request a second
BRAVE_PAGES = 2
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

    @property
    def plain_tavily(self) -> int:
        return len(self.queries) if self.search else 0

    @property
    def plain_brave(self) -> int:
        """Page 1 for every query; page 2 only when page 1 says there is more."""
        return len(self.queries) * BRAVE_PAGES if self.search else 0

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
    return "\n".join(
        [
            "crawler eval dump will send, at most:",
            f"  plain queries: {plan.plain_tavily} to Tavily, "
            f"{plan.plain_brave} to Brave "
            "(page 2 only when page 1 says there is more)",
            f"  operator queries: {plan.operator_queries} "
            f"(3 per domain, {plan.domain_count} domains)",
            f"  Common Crawl requests: {plan.cc_requests} "
            f"(2 per domain, limit {CC_MAX_REQUESTS_PER_RUN} per run), "
            "plus one crawl-list request",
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
    for url, title in raw:
        try:
            clean, changed = redact_url(url)
        except RecordingError:
            continue  # not a URL: nothing to record
        found.append(
            DumpHit(
                url=clean,
                title=clip(sanitise_for_model(title), TITLE_MAX),
                rank=start + len(found),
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
) -> dict[str, SearchDump]:
    """Plain searches: Tavily page 1, Brave pages 1 and 2 (page 2 if offered)."""
    found: dict[str, SearchDump] = {}
    for query in plan.queries:
        tavily = await call_tavily(client, keys["tavily"], query.text, pause)
        dump = SearchDump(
            query_id=query.id,
            provider="tavily",
            page=1,
            recorded_at=now,
            hits=_hits(tavily, 1),
        )
        found[search_name(dump)] = dump
        for page in range(1, BRAVE_PAGES + 1):
            await pause(PROVIDER_GAP_S)
            raw, more = await call_brave(
                client, keys["brave"], query.text, query.lang, page, pause
            )
            dump = SearchDump(
                query_id=query.id,
                provider="brave",
                page=page,  # type: ignore[arg-type]
                recorded_at=now,
                more_results_available=more,
                hits=_hits(raw, (page - 1) * SEARCH_MAX_RESULTS + 1),
            )
            found[search_name(dump)] = dump
            if not more:
                break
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
    """The relevant URLs of a listing, all of them, with the total before the filter."""
    candidates: list[tuple[str, str | None]] = []
    for url in listing.urls:
        title = titles.get(url, "")
        if looks_relevant(url, title, lexicon):
            clean, _ = redact_url(url)
            candidates.append((clean, clip(title, TITLE_MAX) if title else None))
    return SiteCandidateList(
        exam=exam,
        domain=domain,
        source=source,
        recorded_at=now,
        total_listed=listing.total_listed,
        complete=listing.complete,
        incomplete_reason=listing.reason if not listing.complete else None,
        crawl_id=listing.crawl_id,
        candidates=tuple(sorted(candidates, key=lambda c: c[0])),
    )


async def _operator_listing(
    plan_queries: tuple[Query, ...],
    domain: str,
    client: httpx.AsyncClient,
    keys: Mapping[str, str],
    pause: Pause,
) -> tuple[Listing, Listing, dict[str, str]]:
    """Brave ``site:`` queries (with and without ``ext:pdf``) and Tavily's filter.

    The terms are the exam's first plain query, so each method looks for the same.
    """
    first = plan_queries[0]
    brave: dict[str, str] = {}
    for operator in (
        f"site:{domain} ext:pdf {first.text}",
        f"site:{domain} {first.text}",
    ):
        await pause(PROVIDER_GAP_S)
        raw, _ = await call_brave(client, keys["brave"], operator, first.lang, 1, pause)
        brave.update({normalise_url(u): t for u, t in raw})
    tavily = {
        normalise_url(u): t
        for u, t in await call_tavily(
            client, keys["tavily"], first.text, pause, domain=domain
        )
    }
    return (
        Listing(tuple(brave), len(brave), True),
        Listing(tuple(tavily), len(tavily), True),
        {**tavily, **brave},
    )


async def robots_outcome(
    safe: SafeClient,
    robots: RobotsCache,
    host: str,
    urls: Collection[str],
    now: datetime,
) -> RobotsOutcome:
    """Which recorded URLs on ``host`` robots.txt allows (E3's fake web serves it)."""
    allowed: set[str] = set()
    disallowed: set[str] = set()
    for url in urls:
        parts = urlsplit(url)
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        try:
            ok = await robots.allowed(safe, url)
        except Refused:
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
) -> tuple[dict[str, SiteCandidateList], dict[str, RobotsOutcome]]:
    """Operator, sitemap and Common Crawl lists for each official domain of the plan."""
    lists: dict[str, SiteCandidateList] = {}
    by_host: dict[str, set[str]] = {}
    budget = RequestBudget()
    crawl: Crawl | None = None
    if plan.cc_requests:
        crawl = await latest_crawl(safe)
    for exam, domains in plan.domains.items():
        exam_queries = tuple(q for q in plan.queries if q.exam == exam)
        for domain in domains:
            host = safe_hostname(domain)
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
            for source, listing, titles in methods:
                recorded = _list(exam, host, source, now, listing, titles, lexicon)
                lists[site_name(recorded)] = recorded
                for url, _ in recorded.candidates:
                    by_host.setdefault(urlsplit(url).hostname or host, set()).add(url)
    outcomes = {
        host: await robots_outcome(safe, robots, host, sorted(urls), now)
        for host, urls in sorted(by_host.items())
    }
    return lists, outcomes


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
) -> None:
    """Overwrite the parts this dump re-recorded; leave every other file as copied."""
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
) -> DumpResult:
    """Record, stage and publish. Approval has already been given by the caller."""
    started = time.monotonic()
    staging = start_staging(root, now)
    try:
        searches: dict[str, SearchDump] = {}
        sites: dict[str, SiteCandidateList] = {}
        outcomes: dict[str, RobotsOutcome] = {}
        if plan.search:
            searches = await record_search(plan, client, keys, now, pause)
        if plan.sites:
            sites, outcomes = await record_sites(
                plan, client, safe, robots, keys, lexicon, now, pause, sleep=sleep
            )
        stage_recordings(
            staging,
            searches,
            sites,
            outcomes,
            verified,
            replaced_exams=set(plan.domains) if plan.sites else set(),
            replaced_queries={q.id for q in plan.queries} if plan.search else set(),
        )
        before = {(x.exam, x.url) for x in read_labels(root)}
        manifest = publish(root, staging, now, lexicon, domains_by_exam)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    after = {(x.exam, x.url) for x in read_labels(root)}
    return DumpResult(
        searches=len(searches),
        sites=len(sites),
        hits=sum(len(s.hits) for s in searches.values()),
        candidates=sum(len(s.candidates) for s in sites.values()),
        labels_new=len(after - before),
        manifest=manifest,
        seconds=time.monotonic() - started,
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
    return "\n".join(
        [
            f"dump published: recordings {result.manifest[:12]}, {result.seconds:.0f}s",
            f"  search dumps: {result.searches}, hits recorded: {result.hits}",
            f"  site lists: {result.sites}, relevant candidates: {result.candidates}",
            f"  new labels to confirm: {result.labels_new} (run `crawler eval label`)",
            "  hubs and verdicts: not part of this build's dump (T036, T047)",
        ]
    )


def handle_dump(args: Any, env: Mapping[str, str], now: datetime) -> int:
    """``crawler eval dump``: asks for the budget first, then records and publishes."""
    import sys

    from crawler.config import RunConfig
    from crawler.evals.recall.cli import (
        EXIT_FAILED,
        NotApproved,
        Precondition,
        UsageProblem,
        dumps_root,
        emit,
    )
    from crawler.evals.recall.e0 import CATALOG_ENV, RUN_ID, exam_domains
    from crawler.evals.recall.isolate import isolated_eval
    from crawler.guard import load_safety
    from crawler.lexicon import load_lexicon
    from crawler.netsafe import SystemResolver
    from crawler.slots import HostSlots, Reserve, postgres_reserve
    from pipeline.web import SystemClock, new_client

    if args.approve_standing:
        raise UsageProblem(
            "--approve-standing has no meaning for a dump yet: approve at the terminal"
        )
    if args.only in {"hubs", "verdicts"}:
        print(
            f"crawler eval dump --only {args.only}: not implemented in this build",
            file=sys.stderr,
        )
        return EXIT_FAILED
    keys = {
        "tavily": env.get("TAVILY_API_KEY", ""),
        "brave": env.get("BRAVE_API_KEY", ""),
    }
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
    plan = make_plan(queries, domains, exam=args.exam, only=args.only)
    check_limits(plan)
    if plan.sites and not env.get("PIPELINE_DSN"):
        raise Precondition(
            "set PIPELINE_DSN: site lists book host slots in the pipeline database"
        )
    verified = verified_entries(env)
    print(budget_text(plan))
    if not sys.stdin.isatty():
        raise NotApproved("a dump needs a person at the terminal to approve it")
    if input("Approve this spend? [y/N] ").strip().lower() not in {"y", "yes"}:
        raise NotApproved("the dump was not approved")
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
        raise AssertionError("a search-only dump fetches nothing from official sites")

    if plan.sites:
        # Only site fetching books host slots, so only it needs the database.
        with isolated_eval(env["PIPELINE_DSN"]) as store:
            result = asyncio.run(live(postgres_reserve(store.slot_conn)))
    else:
        result = asyncio.run(live(no_slots))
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
