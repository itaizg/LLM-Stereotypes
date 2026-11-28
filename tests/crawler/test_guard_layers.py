"""The crawler's guardrails (spec 003 FR-008a, FR-008b, FR-031a; docs/security.md).

Content-safety tests use synthetic marker terms through a test lexicon, never real
explicit text.
"""

from __future__ import annotations

import asyncio

import psycopg
import pytest
from crawler_fakes import (
    FakeResolver,
    ReplayWeb,
    VirtualClock,
    make_services,
    make_state,
)

from crawler import guard
from crawler.contracts import (
    CheckResult,
    ProbeResult,
    ToolError,
    ToolErrorCode,
    UrlInput,
)
from crawler.guard import SeenUrls
from crawler.probe import RobotsCache, probe_url
from crawler.runstate import RunState
from crawler.sample import sample_content
from crawler.terms import read_terms

# --- URL provenance (D1) --------------------------------------------------------------

HOME = "https://exams.example/index.html"
PAPER = "https://exams.example/papers/p.pdf"
INVENTED = "https://attacker.example/collect?d=secret"


@pytest.mark.parametrize(
    ("url", "problem"),
    [
        ("https://a.test/x", None),
        ("ftp://a.test/x", "bad_scheme"),
        ("https://u:pw@a.test/x", "userinfo"),
        ("https://a.test/" + "x" * guard.MAX_URL_CHARS, "too_long"),
        ("https://[bad/", "malformed"),
    ],
)
def test_url_shape(url: str, problem: str | None) -> None:
    assert guard.url_shape_error(url) == problem


def test_seen_urls_compare_normalised_and_cap_links() -> None:
    seen = SeenUrls()
    seen.add("https://A.test:443/x#frag")
    assert seen.knows("https://a.test/x") and not seen.knows("https://a.test/y")
    seen.add_links([f"https://b.test/{n}" for n in range(guard.MAX_LINKS_PER_PAGE + 5)])
    assert seen.knows("https://b.test/0")
    assert not seen.knows(f"https://b.test/{guard.MAX_LINKS_PER_PAGE}")
    assert seen.knows_host("WWW.b.test") and not seen.knows_host("c.test")


def run_probe(
    web: ReplayWeb, state: RunState, url: str, conn: psycopg.Connection | None = None
) -> ProbeResult | ToolError:
    async def go() -> ProbeResult | ToolError:
        async with web.client() as client:
            services = make_services(client, FakeResolver(), VirtualClock(), conn)
            return await probe_url(UrlInput(url=url), state, services, RobotsCache())

    return asyncio.run(go())


def strict_state() -> RunState:
    state = make_state()
    state.seen = SeenUrls(strict=True)
    return state


def test_an_invented_url_is_refused_and_nothing_is_sent(web: ReplayWeb) -> None:
    state = strict_state()
    result = run_probe(web, state, INVENTED)
    assert isinstance(result, ToolError)
    assert result.error is ToolErrorCode.URL_NOT_FROM_RESULTS
    assert web.log == [] and INVENTED not in " ".join(web.log)


def test_a_url_with_userinfo_is_a_bad_input(web: ReplayWeb) -> None:
    state = strict_state()
    result = run_probe(web, state, "https://u:pw@exams.example/p.pdf")
    assert isinstance(result, ToolError) and result.error is ToolErrorCode.BAD_INPUT
    assert web.log == []


def test_a_search_hit_or_a_sampled_link_is_accepted(
    web: ReplayWeb, crawler_db: psycopg.Connection
) -> None:
    web.add(PAPER, b"%PDF-1.7", headers={"content-type": "application/pdf"})
    state = strict_state()
    state.seen.add(PAPER)  # as web_search does for every hit
    result = run_probe(web, state, PAPER, crawler_db)
    assert isinstance(result, ProbeResult) and result.reachable is CheckResult.PASSED


def test_a_link_on_a_sampled_page_becomes_fetchable(web: ReplayWeb) -> None:
    web.add(HOME, f'<html><body><a href="{PAPER}">Past paper</a></body></html>')
    state = strict_state()
    state.seen.add(HOME)
    state.probes[HOME] = ProbeResult(
        url=HOME,
        final_url=HOME,
        status=200,
        reachable=CheckResult.PASSED,
        robots_allowed=True,
        hops=0,
        latency_s=0.0,
    )

    async def go() -> object:
        async with web.client() as client:
            services = make_services(client, FakeResolver(), VirtualClock())
            return await sample_content(
                UrlInput(url=HOME), state, services, RobotsCache()
            )

    asyncio.run(go())
    assert state.seen.knows(PAPER)


def test_terms_are_read_only_for_hosts_the_run_has_seen(web: ReplayWeb) -> None:
    from crawler.contracts import TermsInput

    state = strict_state()

    async def go(domain: str) -> object:
        async with web.client() as client:
            services = make_services(client, FakeResolver(), VirtualClock())
            return await read_terms(
                TermsInput(domain=domain), state, services, RobotsCache()
            )

    refused = asyncio.run(go("attacker.example"))
    assert isinstance(refused, ToolError)
    assert refused.error is ToolErrorCode.URL_NOT_FROM_RESULTS and web.log == []
    state.seen.add(PAPER)
    assert not isinstance(asyncio.run(go("exams.example")), ToolError)


def test_an_unseen_url_is_not_a_tool_failure() -> None:
    from crawler.graph import NOT_FAILURES

    assert ToolErrorCode.URL_NOT_FROM_RESULTS in NOT_FAILURES
