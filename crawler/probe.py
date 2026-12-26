"""``probe_url``: is the URL reachable *for us* (check 1, FR-011, FR-009)?

The probe reads robots.txt for the crawler's user agent first; a disallowed path is
``blocked`` and the page itself is never requested (FR-012). Otherwise it reads at most
64 KB of the page through ``netsafe`` and looks for login, paywall and CAPTCHA signals.
It records its result in the run state, which is what unlocks ``sample_content`` for
that URL (research R4).

It refuses, without sending anything, a URL whose current revision a person approved
(FR-016b), a URL whose last failure was permanent or whose transient re-check is not
due yet (FR-016a, ``crawler_url_status``), and a host memory marks dead (US4), unless
the run has ``refresh`` set.

Terms come before the candidate (FR-012a): the site's terms are read first, and a site
whose terms are restrictive without recorded consent is never requested. A redirect to
another site is checked the same way before the probe can pass, so ``sample_content``
never reads such a site.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import psycopg

from crawler.config import (
    MAX_TRANSIENT_ATTEMPTS,
    PROBE_MAX_BYTES,
    PROBE_RETRIES,
    PROBE_TIMEOUT_S,
    RECHECK_AFTER_DAYS,
)
from crawler.contracts import (
    CheckResult,
    ProbeResult,
    ReasonCode,
    TicketInput,
    ToolError,
    ToolErrorCode,
    UrlInput,
    domain_of,
    normalise_url,
)
from crawler.guard import Safety, refuse_url
from crawler.netsafe import Refused, SafeClient, SafeResponse
from crawler.runstate import RunState, Services
from crawler.terms import consent_gate
from pipeline.web import USER_AGENT

DESCRIPTION = (
    "Check whether a URL is reachable for us: follows redirects safely, checks "
    "robots.txt, and looks for login, paywall or CAPTCHA signals. Reads at most 64 KB."
)

ROBOTS_MAX_BYTES = 512 * 1024

_LOGIN_PATH = re.compile(r"/(log-?in|sign-?in|auth|account/login)\b", re.I)
_PASSWORD = re.compile(rb"<input[^>]+type=[\"']?password", re.I)
_CAPTCHA = re.compile(
    rb"g-recaptcha|h-captcha|hcaptcha|cf-challenge|cf_chl_|captcha", re.I
)
_PAYWALL = re.compile(
    rb"paywall|subscribe to (continue|read)|subscribers only|assine para "
    rb"(ler|continuar)",
    re.I,
)

TRANSIENT = frozenset(
    {ReasonCode.TIMEOUT, ReasonCode.HTTP_5XX, ReasonCode.CONNECTION_ERROR}
)


@dataclass(frozen=True)
class UrlStatus:
    last_reason: str | None
    last_reason_class: str | None
    transient_attempts: int
    last_checked_at: datetime
    last_size_bytes: int | None
    last_etag: str | None
    approved: bool = False


def read_url_status(conn: psycopg.Connection, normalised_url: str) -> UrlStatus | None:
    row = conn.execute(
        "SELECT s.last_reason, s.last_reason_class, s.transient_attempts, "
        "s.last_checked_at, s.last_size_bytes, s.last_etag, COALESCE(("
        "SELECT p.review_state = 'approved' FROM crawler_proposals p "
        "WHERE p.normalised_url = s.normalised_url ORDER BY p.revision DESC LIMIT 1"
        "), false) FROM crawler_url_status s WHERE s.normalised_url = %s",
        (normalised_url,),
    ).fetchone()
    return None if row is None else UrlStatus(*row)


class RobotsCache:
    """robots.txt per origin, read through ``netsafe`` and the host slots."""

    def __init__(self, safety: Safety | None = None) -> None:
        self._rules: dict[str, RobotFileParser | bool] = {}
        self._safety = safety

    async def allowed(self, safe: SafeClient, url: str) -> bool:
        """False when robots.txt disallows ``url``; ``Refused`` if it cannot be read."""
        parts = urlsplit(url)
        rules = await self._rules_for(safe, f"{parts.scheme}://{parts.netloc}")
        if isinstance(rules, bool):
            return rules
        return rules.can_fetch(USER_AGENT, url)

    async def crawl_delay(self, safe: SafeClient, url: str) -> float | None:
        """The ``Crawl-delay`` in seconds robots.txt asks of this crawler, if any.

        Read from the same cached robots.txt as ``allowed``, so asking costs no request
        once the origin has been read. ``Refused`` if robots.txt cannot be read.
        """
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        rules = self._rules.get(origin)
        if rules is None:
            rules = await self._read(safe, origin)
            self._rules[origin] = rules
        if isinstance(rules, bool):
            return None
        delay = rules.crawl_delay(USER_AGENT)
        try:
            return None if delay is None else max(float(delay), 0.0)
        except ValueError:
            return None

    async def sitemaps(self, safe: SafeClient, origin: str) -> list[str]:
        """The ``Sitemap:`` lines of ``origin``'s robots.txt, from the same one read."""
        rules = await self._rules_for(safe, origin)
        return [] if isinstance(rules, bool) else list(rules.site_maps() or [])

    def checker(self, safe: SafeClient) -> Callable[[str], Awaitable[bool]]:
        """The per-hop ``allow`` hook for ``SafeClient.get``."""

        async def allow(url: str) -> bool:
            # Every hop: a redirect must not lead from a clean host to a listed one.
            return await self.allowed(safe, url)

        return allow

    def _refuse_listed(self, url: str) -> None:
        """A blocklisted host is sent nothing at all, not even a robots.txt request."""
        host = urlsplit(url).hostname or ""
        if self._safety is not None and self._safety.blocked_category(host) is not None:
            raise Refused(ReasonCode.UNSAFE_SOURCE, host)

    async def _rules_for(self, safe: SafeClient, origin: str) -> RobotFileParser | bool:
        self._refuse_listed(origin)
        rules = self._rules.get(origin)
        if rules is None:
            rules = await self._read(safe, origin)
            self._rules[origin] = rules
        return rules

    async def _read(self, safe: SafeClient, origin: str) -> RobotFileParser | bool:
        async def not_listed(url: str) -> bool:
            self._refuse_listed(url)  # robots.txt itself can redirect to a listed host
            return True

        response = await safe.get(
            f"{origin}/robots.txt",
            max_bytes=ROBOTS_MAX_BYTES,
            timeout_s=PROBE_TIMEOUT_S,
            allow=not_listed,
        )
        if response.status in {401, 403}:
            return False  # as urllib.robotparser: access to robots.txt denied
        if 400 <= response.status < 500:
            return True  # no robots.txt
        if response.status >= 500:
            raise Refused(ReasonCode.HTTP_5XX, "robots.txt")
        parser = RobotFileParser()
        parser.parse(response.body.decode("utf-8", errors="replace").splitlines())
        return parser


def refusal(
    status: UrlStatus | None, now: datetime, refresh: bool, consented: bool = False
) -> ToolErrorCode | None:
    """Skip an approved URL (FR-016b), a permanent failure, and a transient one until
    it is due (FR-016a). ``consent_required`` is re-checked once consent is recorded.
    """
    if status is None or refresh:
        return None
    if status.approved:
        return ToolErrorCode.SKIPPED_APPROVED
    if status.last_reason is None:
        return None
    if status.last_reason == ReasonCode.CONSENT_REQUIRED and consented:
        return None
    if status.last_reason_class == "permanent":
        return ToolErrorCode.SKIPPED_PERMANENT_FAILURE
    due = status.last_checked_at + timedelta(days=RECHECK_AFTER_DAYS)
    if status.transient_attempts >= MAX_TRANSIENT_ATTEMPTS or now < due:
        return ToolErrorCode.SKIPPED_RECHECK_WAIT
    return None


def _signals(response: SafeResponse) -> ReasonCode | None:
    body = response.body
    if response.status == 402 or _PAYWALL.search(body):
        return ReasonCode.PAYWALL
    if _CAPTCHA.search(body) and response.status in {200, 403, 429}:
        return ReasonCode.CAPTCHA
    if response.status == 401 or _LOGIN_PATH.search(urlsplit(response.final_url).path):
        return ReasonCode.LOGIN_WALL
    if _PASSWORD.search(body):
        return ReasonCode.LOGIN_WALL
    return None


def _consent_required(url: str, final_url: str | None = None) -> ProbeResult:
    """Not requested (or not passed): the site's terms need consent first (FR-012a)."""
    return ProbeResult(
        url=url,
        final_url=final_url or url,
        status=None,
        hops=0,
        robots_allowed=False,
        latency_s=0.0,
        reachable=CheckResult.NOT_RUN,
        reason=ReasonCode.CONSENT_REQUIRED,
    )


def _failed(
    url: str,
    reason: ReasonCode,
    *,
    robots_allowed: bool,
    latency_s: float = 0.0,
    status: int | None = None,
    final_url: str | None = None,
    hops: int = 0,
) -> ProbeResult:
    return ProbeResult(
        url=url,
        final_url=final_url or url,
        status=status,
        hops=hops,
        robots_allowed=robots_allowed,
        login_signal=reason is ReasonCode.LOGIN_WALL,
        paywall_signal=reason is ReasonCode.PAYWALL,
        captcha_signal=reason is ReasonCode.CAPTCHA,
        latency_s=latency_s,
        reachable=CheckResult.FAILED,
        reason=reason,
    )


async def _get_with_retries(
    safe: SafeClient, url: str, robots: RobotsCache
) -> SafeResponse:
    last: Refused | None = None
    for _attempt in range(PROBE_RETRIES + 1):
        try:
            response = await safe.get(
                url,
                max_bytes=PROBE_MAX_BYTES,
                timeout_s=PROBE_TIMEOUT_S,
                allow=robots.checker(safe),
            )
        except Refused as refused:
            if refused.reason not in TRANSIENT:
                raise
            last = refused
            continue
        if response.status >= 500:
            last = Refused(ReasonCode.HTTP_5XX, str(response.status))
            continue
        return response
    raise last if last is not None else Refused(ReasonCode.CONNECTION_ERROR)


async def probe_url(
    args: UrlInput, state: RunState, services: Services, robots: RobotsCache
) -> ProbeResult | ToolError:
    url = args.url
    if (refused_url := refuse_url(url, state.seen)) is not None:
        state.skips.append(f"{refused_url.error}:{normalise_url(url)}")
        return refused_url
    norm = normalise_url(url)
    host = domain_of(url)
    if services.safety.blocked_category(host) is not None:
        state.started.add(norm)
        state.found.setdefault(norm, TicketInput(url=url))
        result = _failed(url, ReasonCode.UNSAFE_SOURCE, robots_allowed=False)
        state.probes[norm] = result
        return result
    if host in state.dead_hosts and not state.config.refresh:
        state.skips.append(f"dead_host:{host}")
        return ToolError(error=ToolErrorCode.SKIPPED_DEAD_HOST, retryable=False)
    status = await services.db.call(lambda conn: read_url_status(conn, norm))
    skip = refusal(
        status, state.now(), state.config.refresh, services.consent.covers(host)
    )
    if skip is not None:
        state.skips.append(f"{skip}:{norm}")
        return ToolError(error=skip, retryable=False)
    state.started.add(norm)
    state.found.setdefault(norm, TicketInput(url=url))
    try:
        allowed = await robots.allowed(services.safe, url)
    except Refused as refused:
        result = _failed(url, refused.reason, robots_allowed=False)
        state.probes[norm] = result
        return result
    if not allowed:
        result = _failed(url, ReasonCode.BLOCKED, robots_allowed=False)
        state.probes[norm] = result
        return result
    # Terms before the candidate: a site that needs consent is never requested.
    if await consent_gate(url, state, services, robots) is not None:
        result = _consent_required(url)
        state.probes[norm] = result
        return result
    try:
        response = await _get_with_retries(services.safe, url, robots)
    except Refused as refused:
        result = _failed(
            url, refused.reason, robots_allowed=refused.reason is not ReasonCode.BLOCKED
        )
        state.probes[norm] = result
        return result
    reason = _signals(response)
    if reason is None and 400 <= response.status < 500:
        reason = ReasonCode.HTTP_4XX
    if reason is not None:
        result = _failed(
            url,
            reason,
            robots_allowed=True,
            latency_s=response.latency_s,
            status=response.status,
            final_url=response.final_url,
            hops=response.hops,
        )
        state.probes[norm] = result
        return result
    final_host = domain_of(response.final_url)
    if final_host != host:
        # A redirect to another site: its terms decide before anything is sampled.
        state.seen.add(response.final_url)
        if await consent_gate(response.final_url, state, services, robots) is not None:
            result = _consent_required(url, response.final_url)
            state.probes[norm] = result
            return result
    length = response.headers.get("content-length")
    size = int(length) if length and length.isdigit() else None
    etag = response.headers.get("etag")
    unchanged = (
        not state.config.refresh
        and status is not None
        and status.last_reason is None
        and size is not None
        and etag is not None
        and status.last_size_bytes == size
        and status.last_etag == etag
    )
    state.seen.add(response.final_url)
    result = ProbeResult(
        url=url,
        final_url=response.final_url,
        status=response.status,
        content_type=(response.headers.get("content-type") or "")[:100] or None,
        size_bytes=size,
        etag=etag[:200] if etag else None,
        hops=response.hops,
        robots_allowed=True,
        latency_s=response.latency_s,
        reachable=CheckResult.PASSED,
        unchanged=unchanged,
    )
    state.probes[norm] = result
    return result
