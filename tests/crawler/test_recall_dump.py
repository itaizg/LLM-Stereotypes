"""``crawler eval dump``: staged, one-generation publish, with fakes only (spec 005)."""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import multiprocessing
import sys
import threading
import time
from collections.abc import Callable, Coroutine, Sequence
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
import yaml
from crawler_fakes import FakeReserve, FakeResolver, VirtualClock
from recall_fixtures import T0, Web, label, put, queries, search, url, urlset, write

from crawler.cli import main
from crawler.config import HUB_MAX_BYTES, HUB_PARALLEL_BYTES, REJECTED_SAMPLE_SIZE
from crawler.evals.recall import dump as dump_module
from crawler.evals.recall.dump import (
    DumpFailed,
    Plan,
    brave_lang,
    budget_text,
    check_limits,
    make_plan,
    run_dump,
)
from crawler.evals.recall.hub_links import Links, outbound, read_links
from crawler.evals.recall.label import (
    LANDING_HUB,
    PAPER_HUB,
    SelectedHub,
    answer_label,
    read_labels,
    select_hubs,
)
from crawler.evals.recall.recordings import (
    ExpectedFile,
    HubRecording,
    LabelValue,
    RecordingError,
    Recordings,
    RobotsOutcome,
    VerifiedIndexEntry,
    has_secret,
    load_tree,
    recording_files,
)
from crawler.guard import load_safety
from crawler.lexicon import load_lexicon
from crawler.netsafe import SafeClient, SafeResponse
from crawler.probe import RobotsCache
from crawler.sample import read_page
from crawler.slots import HostSlots

LEX = load_lexicon()
DOMAIN = "satsuite.collegeboard.org"
ORIGIN = f"https://{DOMAIN}"
DOMAINS = {"sat": (DOMAIN,)}
KEYS = {"tavily": "tv-test", "brave": "bv-test"}
CDX = "https://index.commoncrawl.org/CC-MAIN-2026-40-index"


async def nap(seconds: float) -> None:
    return None


class Providers:
    """Fake Tavily and Brave: scripted results, every call recorded."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []  # provider, query, extra
        self.tavily: dict[str, list[tuple[str, str]]] = {}
        self.brave: dict[tuple[str, int], tuple[list[tuple[str, str]], bool]] = {}
        self.on_call: Callable[[], None] | None = None
        self.fail_after: int | None = None
        self.fail_status = 429
        self.fail_text = "quota"

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.on_call:
            self.on_call()
        if self.fail_after is not None and len(self.calls) >= self.fail_after:
            return httpx.Response(self.fail_status, json={"error": self.fail_text})
        if request.url.host == "api.tavily.com":
            body = json.loads(request.content)
            self.calls.append(
                ("tavily", body["query"], str(body.get("include_domains")))
            )
            rows = self.tavily.get(body["query"]) or [
                (url("generic"), "SAT practice test")
            ]
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"url": u, "title": t, "content": "SNIPPET must never be kept"}
                        for u, t in rows
                    ]
                },
            )
        query = request.url.params["q"]
        page = int(request.url.params["offset"]) + 1
        self.calls.append(("brave", query, f"p{page}"))
        rows, more = self.brave.get((query, page)) or ([(url("braveone"), "t")], False)
        return httpx.Response(
            200,
            json={
                "query": {"more_results_available": more},
                "web": {
                    "results": [
                        {"url": u, "title": t, "description": "SNIPPET"}
                        for u, t in rows
                    ]
                },
            },
        )


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "dumps"
        self.providers = Providers()
        self.web = Web()
        clock = VirtualClock()
        self.api = httpx.AsyncClient(
            transport=httpx.MockTransport(self.providers.handler)
        )
        self.safe = SafeClient(
            httpx.AsyncClient(transport=httpx.MockTransport(self.web.handler)),
            FakeResolver(),
            HostSlots(FakeReserve(clock), clock, 5.0, 4),
            monotonic=clock.now,
        )

    def seed(self, rec: Recordings | None = None) -> Recordings:
        rec = rec or Recordings(queries=queries("sat-01"))
        write(self.root, rec)
        return rec

    def plan(
        self,
        *,
        exam: str | None = None,
        only: str | None = None,
        hubs: Sequence[SelectedHub] = (),
    ) -> Plan:
        return make_plan(
            load_tree(self.root).queries, DOMAINS, exam=exam, only=only, hubs=hubs
        )

    def dump(self, plan: Plan, *, verified: list[VerifiedIndexEntry] | None = None):
        return asyncio.run(
            run_dump(
                plan,
                self.root,
                client=self.api,
                safe=self.safe,
                robots=RobotsCache(),
                keys=KEYS,
                lexicon=LEX,
                domains_by_exam=DOMAINS,
                verified=verified,
                now=T0,
                pause=nap,
                sleep=nap,
            )
        )


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def snapshot(root: Path) -> dict[str, str]:
    return recording_files(root)


# --- plain searches -------------------------------------------------------------------


def test_a_search_dump_records_both_providers_and_brave_page_two(world: World) -> None:
    world.seed()
    first = [(url(f"p1-{n}"), f"title {n}") for n in range(20)]
    second = [(url(f"p2-{n}"), f"title {n}") for n in range(5)]
    query = "sat practice test sat-01"
    world.providers.brave[(query, 1)] = (first, True)
    world.providers.brave[(query, 2)] = (second, False)
    result = world.dump(world.plan(only="search"))
    rec = load_tree(world.root)
    assert result.searches == 3
    page2 = rec.searches["search/sat-01.brave.p2.json"]
    assert [h.rank for h in page2.hits] == [21, 22, 23, 24, 25]  # global rank
    assert rec.searches["search/sat-01.brave.p1.json"].more_results_available is True
    assert "search/sat-01.tavily.p1.json" in rec.searches


def test_page_two_is_not_requested_when_page_one_says_there_is_no_more(
    world: World,
) -> None:
    world.seed()
    world.dump(world.plan(only="search"))
    pages = [c[2] for c in world.providers.calls if c[0] == "brave"]
    assert pages == ["p1"]


def test_recorded_urls_are_redacted_and_no_snippet_is_kept(world: World) -> None:
    world.seed()
    signed = "https://u:pw@files.example/a.pdf?id=7&X-Amz-Signature=abc&token=zzz#top"
    world.providers.tavily["sat practice test sat-01"] = [(signed, "A paper")]
    world.dump(world.plan(only="search"))
    rec = load_tree(world.root)
    hit = rec.searches["search/sat-01.tavily.p1.json"].hits[0]
    assert hit.url == "https://files.example/a.pdf?id=7" and hit.redacted
    assert not has_secret(hit.url)
    text = "".join(p.read_text() for p in world.root.rglob("*.json"))
    assert "SNIPPET" not in text and "pw@" not in text and "zzz" not in text


def test_the_dump_asks_nothing_of_an_unrelated_exam(world: World) -> None:
    rec = Recordings(queries=queries("sat-01"))
    world.seed(rec)
    plan = world.plan(exam="sat", only="search")
    assert [q.id for q in plan.queries] == ["sat-01"]
    with pytest.raises(RecordingError, match="no exam"):
        world.plan(exam="nonesuch")


# --- staging and publishing -----------------------------------------------------------


def test_a_dump_that_fails_before_publish_leaves_the_tree_untouched(
    world: World,
) -> None:
    world.seed()
    before = snapshot(world.root)
    manifest = (world.root / "MANIFEST.json").read_bytes()
    world.providers.fail_after = 1  # Tavily answers, Brave hits its quota
    with pytest.raises(DumpFailed, match="quota"):
        world.dump(world.plan(only="search"))
    assert snapshot(world.root) == before
    assert (world.root / "MANIFEST.json").read_bytes() == manifest
    assert not list(world.root.parent.glob(".dumps-staging-*"))
    load_tree(world.root)  # still a valid tree


def test_a_stale_staging_directory_is_deleted_at_the_next_start(world: World) -> None:
    world.seed()
    stale = world.root.parent / ".dumps-staging-20200101T000000"
    (stale / "search").mkdir(parents=True)
    (stale / "search" / "leftover.json").write_text("{}")
    world.dump(world.plan(only="search"))
    assert not stale.exists()


def test_nothing_in_the_tree_changes_while_the_dump_is_still_recording(
    world: World,
) -> None:
    world.seed()
    before = snapshot(world.root)
    seen: list[bool] = []
    world.providers.on_call = lambda: seen.append(snapshot(world.root) == before)
    world.dump(world.plan(only="search"))
    assert seen and all(seen)
    assert snapshot(world.root) != before  # and then it did publish


def test_publishing_leaves_a_tree_the_loader_accepts(world: World) -> None:
    world.seed()
    world.dump(world.plan(only="search"))
    load_tree(world.root)


def test_a_refresh_of_one_exam_leaves_another_exams_files_alone(world: World) -> None:
    rec = Recordings(queries=queries("sat-01"))
    other = queries("enem-01", exam="enem")
    rec.queries = type(rec.queries)(
        version=1, queries=(*rec.queries.queries, *other.queries)
    )
    put(rec, search("enem-01", "tavily", 1, [url("old", "download.inep.gov.br")]))
    world = World(world_root := Path(str(world_dir(world))))
    del world_root
    world.seed(rec)
    kept = (world.root / "search" / "enem-01.tavily.p1.json").read_bytes()
    world.dump(world.plan(exam="sat", only="search"))
    assert (world.root / "search" / "enem-01.tavily.p1.json").read_bytes() == kept
    assert (world.root / "search" / "sat-01.tavily.p1.json").exists()


def world_dir(world: World) -> Path:
    return world.root.parent / "second"


# --- labels and expected files --------------------------------------------------------


def test_the_labels_merge_keeps_confirmed_labels_and_adds_new_urls_unconfirmed(
    world: World,
) -> None:
    rec = Recordings(queries=queries("sat-01"))
    kept = url("generic")
    rec.labels = [
        label("sat", kept, "irrelevant", suggested="exam_file"),
        label("sat", url("gone"), "hub"),
    ]
    world.seed(rec)
    world.dump(world.plan(only="search"))
    labels = {x.url: x for x in read_labels(world.root)}
    assert labels[kept].label == "irrelevant" and labels[kept].confirmed
    assert url("gone") in labels  # a label for a URL no longer recorded stays
    new = labels[url("braveone")]
    assert (new.confirmed, new.confirmed_at) == (False, None)


def test_a_confirmation_saved_while_the_dump_ran_is_not_overwritten(
    world: World,
) -> None:
    rec = Recordings(queries=queries("sat-01"))
    keep = url("generic")
    rec.labels = [label("sat", keep, "exam_file", confirmed=False)]
    world.seed(rec)
    saved: list[bool] = []

    def confirm_midway() -> None:
        if not saved:
            answer_label(world.root, "sat", keep, "hub", T0)
            saved.append(True)

    world.providers.on_call = confirm_midway
    world.dump(world.plan(only="search"))
    final = {x.url: x for x in read_labels(world.root)}[keep]
    assert (final.label, final.confirmed) == ("hub", True)


def test_expected_yaml_is_carried_over_untouched(world: World) -> None:
    rec = Recordings(queries=queries("sat-01"))
    hub = f"{ORIGIN}/practice/paper"
    rec.hubs[hub] = HubRecording(
        url=hub, exam="sat", source="anchor", outcome="ok", recorded_at=T0
    )
    rec.expected[hub] = [ExpectedFile(url=url("a"), role="paper")]
    world.seed(rec)
    before = (world.root / "expected.yaml").read_bytes()
    world.dump(world.plan(only="search"))
    assert (world.root / "expected.yaml").read_bytes() == before
    assert (world.root / "hubs").exists()


def test_a_dump_never_creates_expected_yaml(world: World) -> None:
    world.seed()
    world.dump(world.plan(only="search"))
    assert not (world.root / "expected.yaml").exists()


# --- site lists -----------------------------------------------------------------------


def serve_site(world: World) -> None:
    world.web.add(f"{ORIGIN}/robots.txt", f"Sitemap: {ORIGIN}/s.xml\n".encode())
    world.web.add(
        f"{ORIGIN}/s.xml",
        urlset(
            f"{ORIGIN}/media/pdf/sat-practice-test-1.pdf",
            f"{ORIGIN}/media/pdf/sat-practice-test-2.pdf",
            f"{ORIGIN}/about/careers",
        ),
    )
    row = json.dumps({"url": f"{ORIGIN}/media/pdf/sat-practice-test-3.pdf"})
    world.web.add(
        "https://index.commoncrawl.org/collinfo.json",
        json.dumps([{"id": "CC-MAIN-2026-40", "cdx-api": CDX}]).encode(),
    )
    world.web.add(CDX, row.encode())
    world.providers.brave[(f"site:{DOMAIN} ext:pdf sat practice test sat-01", 1)] = (
        [(f"{ORIGIN}/media/pdf/sat-practice-test-4.pdf", "SAT practice test 4")],
        False,
    )


def test_site_lists_are_recorded_for_every_method_with_their_totals(
    world: World,
) -> None:
    world.seed()
    serve_site(world)
    verified = [VerifiedIndexEntry(exam="sat", url=url("v"), role="paper")]
    result = world.dump(world.plan(only="sites"), verified=verified)
    rec = load_tree(world.root)
    by_source = {s.source: s for s in rec.sites.values()}
    assert set(by_source) == {
        "operator_brave",
        "operator_tavily",
        "sitemap",
        "commoncrawl",
    }
    sitemap = by_source["sitemap"]
    # Three listed, two relevant: the careers page is filtered, but counted.
    assert (sitemap.total_listed, len(sitemap.candidates), sitemap.complete) == (
        3,
        2,
        True,
    )
    assert by_source["commoncrawl"].crawl_id == "CC-MAIN-2026-40"
    assert result.sites == 4
    assert rec.verified_index == verified
    assert DOMAIN in rec.robots


def test_every_relevant_url_is_kept_never_a_shortened_list(world: World) -> None:
    world.seed()
    serve_site(world)
    many = [f"{ORIGIN}/media/pdf/sat-practice-test-{n}.pdf" for n in range(300)]
    world.web.add(f"{ORIGIN}/s.xml", urlset(*many))
    world.dump(world.plan(only="sites"))
    sitemap = next(
        s for s in load_tree(world.root).sites.values() if s.source == "sitemap"
    )
    assert len(sitemap.candidates) == 300


def test_a_repeatable_sample_of_rejected_urls_is_recorded_for_labelling(
    world: World,
) -> None:
    world.seed()
    serve_site(world)
    other = [f"{ORIGIN}/about/page-{n}" for n in range(100)]
    paper = f"{ORIGIN}/media/pdf/sat-practice-test-1.pdf"
    world.web.add(f"{ORIGIN}/s.xml", urlset(paper, *other))
    world.dump(world.plan(only="sites"))
    rec = load_tree(world.root)
    sitemap = next(s for s in rec.sites.values() if s.source == "sitemap")
    sample = {u for u, _ in sitemap.rejected_sample}
    assert sitemap.rejected_listed == 100
    assert len(sample) == REJECTED_SAMPLE_SIZE and sample < set(other)
    assert sample <= {x.url for x in rec.labels if not x.confirmed}
    # Only recorded, never requested, so robots.txt outcomes do not cover them.
    assert not any("/about/" in p for p in rec.robots[DOMAIN].allowed_paths)
    world.web.add(f"{ORIGIN}/s.xml", urlset(*reversed(other), paper))
    world.dump(world.plan(only="sites"))
    again = next(
        s for s in load_tree(world.root).sites.values() if s.source == "sitemap"
    )
    assert {u for u, _ in again.rejected_sample} == sample


def test_an_incomplete_method_is_recorded_incomplete_with_its_reason(
    world: World,
) -> None:
    world.seed()
    serve_site(world)
    world.web.add(CDX, b"busy", status=503)
    world.dump(world.plan(only="sites"))
    cc = next(
        s for s in load_tree(world.root).sites.values() if s.source == "commoncrawl"
    )
    assert (cc.complete, cc.incomplete_reason) == (False, "backoff")


def test_operator_lists_hold_only_the_domain_and_say_when_more_exists(
    world: World,
) -> None:
    world.seed()
    serve_site(world)
    paper = f"{ORIGIN}/media/pdf/sat-practice-test-9.pdf"
    query = f"site:{DOMAIN} {world.plan(only='sites').queries[0].text}"
    world.providers.brave[(query, 1)] = (
        [("https://other.example/sat-practice-test.pdf", "SAT"), (paper, "SAT")],
        True,
    )
    world.dump(world.plan(only="sites"))
    brave = next(
        s for s in load_tree(world.root).sites.values() if s.source == "operator_brave"
    )
    found = [u for u, _ in brave.candidates]
    assert paper in found and not any("other.example" in u for u in found)
    assert (brave.complete, brave.incomplete_reason) == (False, "result_limit")


def test_a_skipped_result_keeps_the_ranks_of_the_others() -> None:
    raw = [("/paper.pdf", "t"), ("https://[bad/", "t"), (url("a"), "t")]
    assert [(h.url, h.rank) for h in dump_module._hits(raw, 21)] == [(url("a"), 23)]


def test_an_unreadable_robots_file_is_asked_for_once(world: World) -> None:
    world.web.add(f"{ORIGIN}/robots.txt", b"", status=503)
    outcome = asyncio.run(
        dump_module.robots_outcome(
            world.safe,
            RobotsCache(),
            DOMAIN,
            [f"{ORIGIN}/{n}.pdf" for n in range(4)],
            T0,
        )
    )
    assert len(outcome.disallowed_paths) == 4 and not outcome.allowed_paths
    assert len([u for u in world.web.log if u.endswith("/robots.txt")]) == 1


def test_operator_queries_are_three_per_domain(world: World) -> None:
    world.seed()
    serve_site(world)
    world.dump(world.plan(only="sites"))
    operator = [c for c in world.providers.calls if c[1].startswith("site:")]
    domain_filtered = [c for c in world.providers.calls if c[2] == f"['{DOMAIN}']"]
    assert len(operator) + len(domain_filtered) == 3


def test_a_site_refresh_keeps_search_recordings(world: World) -> None:
    world.seed()
    serve_site(world)
    world.dump(world.plan(only="search"))
    before = {k: v for k, v in snapshot(world.root).items() if k.startswith("search/")}
    world.dump(world.plan(only="sites"))
    after = {k: v for k, v in snapshot(world.root).items() if k.startswith("search/")}
    assert after == before


def test_an_unsafe_domain_is_refused_and_nothing_is_written(world: World) -> None:
    world.seed()
    before = snapshot(world.root)
    plan = make_plan(
        load_tree(world.root).queries,
        {"sat": ("a/../b.example",)},
        exam=None,
        only="sites",
    )
    with pytest.raises(RecordingError, match="not a hostname"):
        world.dump(plan)
    assert snapshot(world.root) == before
    assert not list(world.root.parent.glob(".dumps-staging-*"))


def test_recorded_urls_carry_no_secret_after_a_full_dump(world: World) -> None:
    world.seed()
    serve_site(world)
    world.providers.tavily["sat practice test sat-01"] = [
        ("https://x.example/a.pdf?sig=1&key=2", "t")
    ]
    world.dump(world.plan())
    for path in world.root.rglob("*.json"):
        assert "sig=1" not in path.read_text() and "key=2" not in path.read_text()


# --- the budget prompt and its limits -------------------------------------------------


def test_the_budget_prompt_counts_each_kind_apart(world: World) -> None:
    world.seed()
    text = budget_text(world.plan())
    assert "1 to Tavily" in text and "2 to Brave" in text
    assert "operator queries: 3" in text and "1 domains" in text
    assert "Common Crawl requests: 2" in text and "the 40 allowed" in text
    assert "classifier calls: 0" in text


def test_more_common_crawl_requests_than_the_limit_is_refused() -> None:
    domains = {"x": tuple(f"d{n}.example" for n in range(21))}
    plan = make_plan(queries("q-1", exam="x"), domains, exam=None, only="sites")
    assert plan.cc_requests == 42
    with pytest.raises(RecordingError, match="over the limit of 40"):
        check_limits(plan)


def run_cli(env: dict[str, str], *argv: str) -> int:
    return main(["eval", "dump", *argv], env=env, now=lambda: T0)


def dump_env(tmp_path: Path, domains: int) -> dict[str, str]:
    root = tmp_path / "dumps"
    write(root, Recordings(queries=queries("q-1", exam="x")))
    catalog = tmp_path / "catalog.yaml"
    catalog.write_text(
        yaml.safe_dump(
            {"exams": {"x": {"domains": [f"d{n}.example" for n in range(domains)]}}}
        )
    )
    return {
        "CRAWLER_EVAL_DUMPS": str(root),
        "PIPELINE_CATALOG": str(catalog),
        "PIPELINE_EVAL_DSN": "postgresql://unused",
        "TAVILY_API_KEY": "t",
        "BRAVE_API_KEY": "b",
    }


def test_the_cli_exits_7_before_any_request_when_over_the_common_crawl_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_cli(dump_env(tmp_path, 21)) == 7
    assert "over the limit of 40" in capsys.readouterr().err


def test_the_cli_exits_7_without_keys(tmp_path: Path) -> None:
    env = dump_env(tmp_path, 1)
    del env["BRAVE_API_KEY"]
    assert run_cli(env) == 7


def test_the_cli_exits_3_when_nobody_can_approve(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = run_cli(dump_env(tmp_path, 1), "--only", "search")
    out = capsys.readouterr()
    assert code == 3
    assert "classifier calls: 0" in out.out  # the budget was shown first


def test_standing_approval_is_not_supported_by_a_dump(tmp_path: Path) -> None:
    assert run_cli(dump_env(tmp_path, 1), "--approve-standing") == 2


def test_the_verdicts_step_says_it_is_not_built(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_cli(dump_env(tmp_path, 1), "--only", "verdicts") == 1
    assert "not implemented" in capsys.readouterr().err


def test_a_dump_url_path_never_becomes_a_file_path(world: World) -> None:
    world.seed()
    world.providers.tavily["sat practice test sat-01"] = [
        ("https://x.example/../../etc/passwd.pdf", "t")
    ]
    world.dump(world.plan(only="search"))
    names = {
        p.relative_to(world.root).as_posix()
        for p in world.root.rglob("*")
        if p.is_file()
    }
    assert all(not n.startswith("..") for n in names)
    assert urlsplit(
        "https://x.example/../../etc/passwd.pdf"
    ).path  # recorded as text only


def test_a_search_only_dump_needs_no_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = dump_env(tmp_path, 1)
    del env["PIPELINE_EVAL_DSN"]
    assert run_cli(env, "--only", "search") == 3  # reaches the approval, not exit 7


def test_a_site_dump_without_a_database_exits_7_before_any_request(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = dump_env(tmp_path, 1)
    del env["PIPELINE_EVAL_DSN"]
    assert run_cli(env, "--only", "sites") == 7
    assert "PIPELINE_EVAL_DSN" in capsys.readouterr().err


def test_a_rejected_request_names_the_query_page_and_the_providers_reason(
    world: World,
) -> None:
    world.seed()
    world.providers.fail_after = 1
    world.providers.fail_status = 422
    world.providers.fail_text = "offset must be 0 to 9"
    with pytest.raises(DumpFailed) as stop:
        world.dump(world.plan(only="search"))
    message = str(stop.value)
    assert "http 422" in message and "page 1 of 'sat practice test sat-01'" in message
    assert "offset must be 0 to 9" in message


@pytest.mark.parametrize(
    ("query_lang", "sent"),
    [
        ("en", "en"),
        ("ja", "ja"),
        ("ko", "ko"),
        ("he", "he"),
        ("pt-BR", "pt-br"),
        ("zh-Hans", "zh-hans"),
        ("pt", "pt"),
    ],
)
def test_brave_gets_the_language_tag_it_accepts(query_lang: str, sent: str) -> None:
    assert brave_lang(query_lang) == sent


# --- hubs -----------------------------------------------------------------------------

LABELLED_HUB = f"{ORIGIN}/prep/sat-practice-hub"


def html(*links: tuple[str, str]) -> bytes:
    rows = "".join(f'<a href="{u}">{a}</a>' for u, a in links)
    return f"<html><head><title>SAT</title></head><body>{rows}</body></html>".encode()


def serve_hubs(world: World) -> None:
    web = world.web
    web.add(
        PAPER_HUB,
        html(
            (f"{ORIGIN}/media/pdf/sat-practice-test-1.pdf", "Practice Test 1"),
            (f"{ORIGIN}/media/pdf/sat-practice-test-1-answers.pdf", "Answers"),
            (
                f"{ORIGIN}/practice/practice-tests/paper/more",
                "SAT paper practice tests",
            ),
            ("https://elsewhere.example/sat-practice-test.pdf", "Mirror"),
            (f"{ORIGIN}/about/careers", "Careers"),
        ),
        **{"content-type": "text/html"},
    )
    web.add(
        f"{ORIGIN}/practice/practice-tests/paper/more",
        html((f"{ORIGIN}/media/pdf/sat-practice-test-9.pdf", "Practice Test 9")),
        **{"content-type": "text/html"},
    )
    web.add(
        LANDING_HUB,
        html((PAPER_HUB, "SAT paper practice tests")),
        **{"content-type": "text/html"},
    )
    web.add(
        LABELLED_HUB,
        html((f"{ORIGIN}/media/pdf/sat-practice-test-5.pdf", "SAT practice test 5")),
        **{"content-type": "text/html"},
    )


def seed_hub_labels(world: World, *extra: tuple[str, LabelValue]) -> None:
    rec = Recordings(queries=queries("sat-01"))
    rec.labels = [label("sat", LABELLED_HUB, "hub")] + [
        label("sat", link, value) for link, value in extra
    ]
    put(rec, search("sat-01", "tavily", 1, [LABELLED_HUB]))
    world.seed(rec)


def hub_plan(world: World, *, exam: str | None = None) -> Plan:
    return world.plan(exam=exam, only="hubs", hubs=select_hubs(load_tree(world.root)))


def hubs_by_url(world: World) -> dict[str, HubRecording]:
    return {h.url: h for h in load_tree(world.root).hubs.values()}


def test_a_hub_dump_records_links_status_children_and_robots(world: World) -> None:
    seed_hub_labels(world)
    serve_hubs(world)
    result = world.dump(hub_plan(world))
    hubs = hubs_by_url(world)
    paper = hubs[PAPER_HUB]
    assert (paper.outcome, paper.status, paper.source) == ("ok", 200, "anchor")
    # Every link on the page is kept, with its anchor, including the off-site one.
    assert (
        f"{ORIGIN}/media/pdf/sat-practice-test-1.pdf",
        "Practice Test 1",
    ) in paper.links
    assert ("https://elsewhere.example/sat-practice-test.pdf", "Mirror") in paper.links
    # Only the same-site hub that passes the shared rule is followed and recorded.
    assert paper.children == (f"{ORIGIN}/practice/practice-tests/paper/more",)
    assert f"{ORIGIN}/practice/practice-tests/paper/more" in hubs
    assert hubs[LABELLED_HUB].source == "e1_label" and hubs[LABELLED_HUB].rank == 1
    assert result.hubs == 4 and result.hubs_blocked == 0
    robots = load_tree(world.root).robots[DOMAIN]
    assert "/practice/practice-tests/paper" in robots.allowed_paths


def test_a_hub_dump_sends_no_query_and_leaves_the_other_recordings_alone(
    world: World,
) -> None:
    seed_hub_labels(world)
    serve_hubs(world)
    before = snapshot(world.root)
    world.dump(hub_plan(world))
    after = snapshot(world.root)
    assert world.providers.calls == []
    changed = {n for n in after if before.get(n) != after[n]}
    assert all(n.startswith("hubs/") or n == "robots.yaml" for n in changed)
    assert not (world.root / "expected.yaml").exists()


def test_a_hub_dump_never_writes_or_changes_expected_yaml(world: World) -> None:
    rec = Recordings(queries=queries("sat-01"))
    rec.labels = [label("sat", LABELLED_HUB, "hub")]
    rec.expected = {PAPER_HUB: [ExpectedFile(url=url("a"), role="paper")]}
    world.seed(rec)
    serve_hubs(world)
    kept = (world.root / "expected.yaml").read_text()
    world.dump(hub_plan(world))
    assert (world.root / "expected.yaml").read_text() == kept
    assert load_tree(world.root).expected[PAPER_HUB] == [
        ExpectedFile(url=url("a"), role="paper")
    ]


def test_a_403_is_blocked_with_no_retry_and_no_links(world: World) -> None:
    seed_hub_labels(world)
    serve_hubs(world)
    world.web.add(LABELLED_HUB, b"forbidden", status=403)
    result = world.dump(hub_plan(world))
    hub = hubs_by_url(world)[LABELLED_HUB]
    assert (hub.outcome, hub.status, hub.links) == ("blocked", 403, ())
    assert world.web.log.count(LABELLED_HUB) == 1
    assert result.hubs_blocked == 1


def test_a_page_robots_disallows_is_blocked_and_never_requested(world: World) -> None:
    seed_hub_labels(world)
    serve_hubs(world)
    world.web.add(f"{ORIGIN}/robots.txt", b"User-agent: *\nDisallow: /prep/\n")
    world.dump(hub_plan(world))
    hub = hubs_by_url(world)[LABELLED_HUB]
    assert (hub.outcome, hub.status) == ("blocked", None)
    assert LABELLED_HUB not in world.web.log
    assert (
        "/prep/sat-practice-hub"
        in load_tree(world.root).robots[DOMAIN].disallowed_paths
    )


def test_a_missing_page_is_unreachable_and_a_server_error_is_retried_once(
    world: World,
) -> None:
    seed_hub_labels(world)
    serve_hubs(world)
    world.web.add(LABELLED_HUB, b"", status=500)
    world.web.add(LANDING_HUB, b"", status=404)
    result = world.dump(hub_plan(world))
    hubs = hubs_by_url(world)
    assert (hubs[LABELLED_HUB].outcome, hubs[LABELLED_HUB].status) == (
        "unreachable",
        500,
    )
    assert (hubs[LANDING_HUB].outcome, hubs[LANDING_HUB].status) == ("unreachable", 404)
    assert world.web.log.count(LABELLED_HUB) == 2
    assert world.web.log.count(LANDING_HUB) == 1
    assert result.hubs_unreachable == 2


def test_a_hub_that_is_not_a_web_page_has_nothing_to_harvest(world: World) -> None:
    seed_hub_labels(world)
    serve_hubs(world)
    world.web.add(
        LABELLED_HUB, b"%PDF-1.7 not a page", **{"content-type": "application/pdf"}
    )
    world.dump(hub_plan(world))
    hub = hubs_by_url(world)[LABELLED_HUB]
    assert (hub.outcome, hub.links) == ("unreachable", ())


def test_every_hop_1_page_of_a_hub_is_recorded_however_many_there_are(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Parsed here and not in a process each: 60 process starts would take half a minute.
    monkeypatch.setattr(
        dump_module,
        "read_links",
        lambda response, own: outbound(read_page(response).links, own),
    )
    seed_hub_labels(world)
    serve_hubs(world)
    more = [
        (f"{ORIGIN}/practice/practice-tests/paper/p{n}", "SAT paper practice tests")
        for n in range(60)
    ]
    world.web.add(PAPER_HUB, html(*more), **{"content-type": "text/html"})
    for link, _ in more:
        world.web.add(link, html(), **{"content-type": "text/html"})
    world.dump(hub_plan(world))
    hubs = hubs_by_url(world)
    assert len(hubs[PAPER_HUB].children) == 60
    assert {u for u in hubs if "/paper/p" in u} == set(hubs[PAPER_HUB].children)
    assert all(hubs[u].outcome == "ok" for u in hubs[PAPER_HUB].children)


def test_a_page_linked_from_two_hubs_is_fetched_once(world: World) -> None:
    seed_hub_labels(world)
    serve_hubs(world)
    shared = f"{ORIGIN}/practice/practice-tests/paper/more"
    world.web.add(
        LANDING_HUB,
        html((shared, "SAT paper practice tests")),
        **{"content-type": "text/html"},
    )
    world.dump(hub_plan(world))
    assert world.web.log.count(shared) == 1
    assert hubs_by_url(world)[LANDING_HUB].children == (shared,)


def test_a_hub_dump_keeps_what_a_site_dump_recorded_for_the_same_host(
    world: World,
) -> None:
    rec = Recordings(queries=queries("sat-01"))
    rec.labels = [label("sat", LABELLED_HUB, "hub")]
    rec.robots[DOMAIN] = RobotsOutcome(
        host=DOMAIN,
        allowed_paths=("/media/pdf/older.pdf", "/prep/sat-practice-hub"),
        disallowed_paths=("/private",),
        recorded_at=T0,
    )
    world.seed(rec)
    serve_hubs(world)
    world.dump(hub_plan(world))
    robots = load_tree(world.root).robots[DOMAIN]
    assert "/media/pdf/older.pdf" in robots.allowed_paths
    assert "/private" in robots.disallowed_paths
    assert "/prep/sat-practice-hub" in robots.allowed_paths


def test_a_new_hub_dump_replaces_the_old_hub_files_of_that_scope(world: World) -> None:
    seed_hub_labels(world)
    serve_hubs(world)
    world.dump(hub_plan(world))
    assert LABELLED_HUB in hubs_by_url(world)
    # The person re-labels it: the next dump no longer selects it.
    rec = load_tree(world.root)
    rec.labels = [label("sat", LABELLED_HUB, "irrelevant")]
    write(world.root, rec)
    world.dump(hub_plan(world))
    assert LABELLED_HUB not in hubs_by_url(world)
    assert PAPER_HUB in hubs_by_url(world)


def test_the_hub_budget_prompt_names_hosts_and_no_classifier_calls(
    world: World,
) -> None:
    seed_hub_labels(world)
    text = budget_text(hub_plan(world))
    assert "hub pages: 3 selected" in text and DOMAIN in text
    assert "search queries: 0; classifier calls: 0" in text


def test_a_hub_dump_needs_no_search_keys_but_needs_the_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = dump_env(tmp_path, 1)
    del env["TAVILY_API_KEY"], env["BRAVE_API_KEY"]
    assert run_cli(env, "--only", "hubs") == 3  # reaches the approval
    assert "hub pages: 2 selected" in capsys.readouterr().out
    del env["PIPELINE_EVAL_DSN"]
    assert run_cli(env, "--only", "hubs") == 7
    assert "PIPELINE_EVAL_DSN" in capsys.readouterr().err


def test_a_hub_dump_for_an_exam_with_no_hub_exits_7(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_cli(dump_env(tmp_path, 1), "--only", "hubs", "--exam", "x") == 7
    assert "no hubs are selected" in capsys.readouterr().err


# --- logs (constitution: logs for evaluation and development scripts) -----------


def log_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "crawler.evals"]


def test_a_hub_dump_logs_each_page_with_its_count_and_a_published_line(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    seed_hub_labels(world)
    serve_hubs(world)
    with caplog.at_level(logging.INFO, logger="crawler.evals"):
        world.dump(hub_plan(world))
    lines = log_lines(caplog)
    assert any(line.startswith("staging in ") for line in lines)
    assert "hub pages: starting, 3 to do" in lines
    assert any(
        line.startswith("hub pages 1 of 3  sat " + PAPER_HUB)
        and "ok (http 200)" in line
        for line in lines
    )
    assert "hop-1 pages: starting, 1 to do" in lines
    assert any(line.startswith("hop-1 pages 1 of 1  ") for line in lines)
    assert any(line.startswith("robots outcomes 1 of 1  ") for line in lines)
    assert any(line.startswith("published recordings ") for line in lines)


def test_a_blocked_and_a_retried_hub_page_are_logged_with_their_reason(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    seed_hub_labels(world)
    serve_hubs(world)
    world.web.add(LABELLED_HUB, b"", status=403)
    world.web.add(LANDING_HUB, b"", status=503)
    with caplog.at_level(logging.INFO, logger="crawler.evals"):
        world.dump(hub_plan(world))
    lines = log_lines(caplog)
    assert any(f"hub {LANDING_HUB}: http 503, retrying" in line for line in lines)
    assert any(
        line.endswith("s") and "blocked (http 403), 0 links" in line for line in lines
    )


def test_a_logged_hub_url_has_its_secret_parameters_removed(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    hub = SelectedHub("sat", f"{LABELLED_HUB}?token=sekret-abc&page=2", "e1_label", 1)
    with caplog.at_level(logging.INFO, logger="crawler.evals"):
        asyncio.run(dump_module.record_hubs([hub], world.safe, RobotsCache(), LEX, T0))
    text = "\n".join(log_lines(caplog))
    assert "sekret-abc" not in text
    assert f"{LABELLED_HUB}?page=2" in text


def test_a_search_dump_logs_each_query_with_its_count(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    world.seed()
    with caplog.at_level(logging.INFO, logger="crawler.evals"):
        world.dump(world.plan(only="search"))
    lines = log_lines(caplog)
    assert "search queries: starting, 1 to do" in lines
    assert any(
        line.startswith("search queries 1 of 1  sat-01  ") and "hits" in line
        for line in lines
    )
    assert not any(value in line for line in lines for value in KEYS.values())


def test_a_dump_that_fails_logs_why_before_it_raises(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    world.seed()
    world.providers.fail_after = 1  # Tavily answers, Brave hits its quota
    with (
        caplog.at_level(logging.INFO, logger="crawler.evals"),
        pytest.raises(DumpFailed),
    ):
        world.dump(world.plan(only="search"))
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any("FAILED DumpFailed" in line for line in errors)
    assert any("dump stopped before publishing (DumpFailed)" in line for line in errors)


def test_the_command_writes_its_plan_and_the_approval_result_to_a_log_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_cli(dump_env(tmp_path, 1), "--only", "search") == 3
    capsys.readouterr()
    (log_file,) = tmp_path.glob("dump-*.log")
    text = log_file.read_text(encoding="utf-8")
    assert "crawler eval dump --only search --exam (all)" in text
    assert "plan, as shown for approval:" in text
    assert "tv-test" not in text  # keys are never written


# --- hubs on different hosts run in parallel -------------------------------------


def parallel_world(
    world: World,
    handler: Callable[[httpx.Request], Coroutine[None, None, httpx.Response]],
) -> None:
    """Route the world's safe client through an async handler that can hold requests."""
    clock = VirtualClock()
    world.safe = SafeClient(
        httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        FakeResolver(),
        HostSlots(FakeReserve(clock), clock, 5.0, 4),
        monotonic=clock.now,
    )


def hub_on(host: str, path: str = "/hub") -> SelectedHub:
    return SelectedHub("sat", f"https://{host}{path}", "e1_label", 1)


def serve_page(world: World, host: str, path: str = "/hub") -> None:
    world.web.add(
        f"https://{host}{path}",
        html((f"https://{host}/media/sat-practice-test.pdf", "Practice Test")),
        **{"content-type": "text/html"},
    )


def test_hubs_on_different_hosts_are_fetched_at_the_same_time(world: World) -> None:
    gate = asyncio.Barrier(2)

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/hub":
            # Each hub waits for the other: a sequential dump never gets past the first.
            await asyncio.wait_for(gate.wait(), 1)
        return world.web.handler(request)

    parallel_world(world, handler)
    serve_page(world, "a.example")
    serve_page(world, "b.example")
    result = asyncio.run(
        dump_module.record_hubs(
            [hub_on("a.example"), hub_on("b.example")],
            world.safe,
            RobotsCache(),
            LEX,
            T0,
        )
    )
    assert {r.outcome for r in result.recorded.values()} == {"ok"}
    assert set(result.outcomes) == {"a.example", "b.example"}


def test_one_host_is_fetched_one_page_at_a_time_and_its_robots_file_once(
    world: World,
) -> None:
    in_flight = {"now": 0, "most": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/hub"):
            in_flight["now"] += 1
            in_flight["most"] = max(in_flight["most"], in_flight["now"])
            await asyncio.sleep(0.01)
            in_flight["now"] -= 1
        return world.web.handler(request)

    parallel_world(world, handler)
    serve_page(world, "a.example", "/hub1")
    serve_page(world, "a.example", "/hub2")
    serve_page(world, "a.example", "/hub3")
    hubs = [hub_on("a.example", f"/hub{n}") for n in (1, 2, 3)]
    asyncio.run(dump_module.record_hubs(hubs, world.safe, RobotsCache(), LEX, T0))
    assert in_flight["most"] == 1
    robots_reads = [u for u in world.web.log if u.endswith("/robots.txt")]
    assert robots_reads == ["https://a.example/robots.txt"]


def test_the_recordings_do_not_depend_on_which_host_answers_first(
    world: World,
) -> None:
    def run(slow_host: str) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/hub" and request.headers["host"] == slow_host:
                await asyncio.sleep(0.02)
            return world.web.handler(request)

        parallel_world(world, handler)
        serve_page(world, "a.example")
        serve_page(world, "b.example")
        out = asyncio.run(
            dump_module.record_hubs(
                [hub_on("a.example"), hub_on("b.example")],
                world.safe,
                RobotsCache(),
                LEX,
                T0,
            )
        )
        # Lists, not dicts: the order the recordings come back in must hold too.
        return (
            [(n, r.model_dump_json()) for n, r in out.recorded.items()],
            [(h, o.model_dump_json()) for h, o in out.outcomes.items()],
        )

    assert run("a.example") == run("b.example")


def test_a_failure_on_one_host_stops_the_others_and_is_raised_as_itself(
    world: World,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/hub":
            if request.headers["host"] == "a.example":
                raise RuntimeError("boom")
            await asyncio.sleep(30)  # b.example would take far longer than the test
        return world.web.handler(request)

    parallel_world(world, handler)
    serve_page(world, "a.example")
    serve_page(world, "b.example")
    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(
            asyncio.wait_for(
                dump_module.record_hubs(
                    [hub_on("a.example"), hub_on("b.example")],
                    world.safe,
                    RobotsCache(),
                    LEX,
                    T0,
                ),
                5,
            )
        )


def test_a_large_hub_page_is_read_to_its_last_link(world: World) -> None:
    # A size of its own, not HUB_MAX_BYTES: the limit Itai chose must not shrink unseen.
    filler = b"<p>" + b"x" * (99 * 1024 * 1024) + b"</p>"
    last = f"{ORIGIN}/media/pdf/sat-practice-test-9.pdf"
    body = filler + f'<a href="{last}">Practice test 9</a>'.encode()
    world.web.add(LABELLED_HUB, body, **{"content-type": "text/html"})
    hub = SelectedHub("sat", LABELLED_HUB, "e1_label", 1)
    recorded = asyncio.run(dump_module.record_hub(world.safe, RobotsCache(), hub, T0))
    assert recorded.outcome == "ok"
    assert [u for u, _ in recorded.links] == [last]


def test_a_compressed_hub_page_that_fills_memory_is_refused_whole(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    link = f'<a href="{ORIGIN}/sat-practice-test-9.pdf">Practice test 9</a>'.encode()
    bomb = gzip.compress(link + b" " * (HUB_MAX_BYTES + 1))
    assert len(bomb) < 1_000_000
    world.web.add(
        LABELLED_HUB, bomb, **{"content-type": "text/html", "content-encoding": "gzip"}
    )
    hub = SelectedHub("sat", LABELLED_HUB, "e1_label", 1)
    recorded = asyncio.run(dump_module.record_hub(world.safe, RobotsCache(), hub, T0))
    assert (recorded.outcome, recorded.links) == ("unreachable", ())
    assert recorded.status == 200
    assert "refused" in caplog.text


@pytest.mark.parametrize(
    ("body", "charset"),
    [
        (b"<b>" * 1001, "utf-8"),
        (("<b>" * 1001).encode("utf-16"), "utf-16"),
        (b"+ADw-b+AD4-" * 1001, "utf-7"),  # not one "<" byte in it
    ],
)
def test_a_page_of_too_many_tags_is_refused_before_it_is_parsed(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    body: bytes,
    charset: str,
) -> None:
    monkeypatch.setattr(dump_module, "read_links", partial(read_links, max_tags=1000))
    kind = f"text/html; charset={charset}"
    world.web.add(LABELLED_HUB, body, **{"content-type": kind})
    hub = SelectedHub("sat", LABELLED_HUB, "e1_label", 1)
    recorded = asyncio.run(dump_module.record_hub(world.safe, RobotsCache(), hub, T0))
    assert (recorded.outcome, recorded.links) == ("unreachable", ())
    assert "1001 tags, refused" in caplog.text


def test_a_page_that_stalls_the_parser_is_stopped_and_refused(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Each unclosed link holds all that follow, so the parse time grows with the square
    # of the size: 1 MB takes minutes.
    body = b"<a href=/x.pdf>" * (2**20 // 15)
    monkeypatch.setattr(dump_module, "read_links", partial(read_links, timeout_s=2.0))
    world.web.add(LABELLED_HUB, body, **{"content-type": "text/html"})
    hub = SelectedHub("sat", LABELLED_HUB, "e1_label", 1)
    started = time.monotonic()
    recorded = asyncio.run(dump_module.record_hub(world.safe, RobotsCache(), hub, T0))
    assert time.monotonic() - started < 20
    assert (recorded.outcome, recorded.links) == ("unreachable", ())
    assert "not parsed in 2 s, refused" in caplog.text
    assert multiprocessing.active_children() == []


@pytest.mark.skipif(sys.platform != "linux", reason="macOS ignores the memory limit")
def test_a_page_that_needs_too_much_memory_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    small = partial(read_links, memory_bytes=512 * 1024 * 1024)
    monkeypatch.setattr(dump_module, "read_links", small)
    hub = SelectedHub("sat", LABELLED_HUB, "e1_label", 1)

    def record(body: bytes) -> str:
        world.web.add(LABELLED_HUB, body, **{"content-type": "text/html"})
        page = dump_module.record_hub(world.safe, RobotsCache(), hub, T0)
        return asyncio.run(page).outcome

    assert record(b"<b>x</b>") == "ok"  # the limit leaves room for an ordinary page
    assert record(b"<b>x</b>" * 400_000) == "unreachable"
    assert "the parser process died, refused" in caplog.text


def test_a_parser_process_that_dies_refuses_the_page(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    # Killed from outside, as the system does when memory runs out.
    def kill_children() -> None:
        while not (children := multiprocessing.active_children()):
            time.sleep(0.01)
        for child in children:
            child.kill()

    body = b"<a href=/x.pdf>" * (2**20 // 15)
    world.web.add(LABELLED_HUB, body, **{"content-type": "text/html"})
    hub = SelectedHub("sat", LABELLED_HUB, "e1_label", 1)
    killer = threading.Thread(target=kill_children, daemon=True)
    killer.start()
    recorded = asyncio.run(dump_module.record_hub(world.safe, RobotsCache(), hub, T0))
    assert recorded.outcome == "unreachable"
    assert "the parser process died, refused" in caplog.text


class Overlap:
    """How many calls were inside at once, at most."""

    def __init__(self) -> None:
        self.now = self.most = self.calls = 0

    def __enter__(self) -> None:
        self.now += 1
        self.calls += 1
        self.most = max(self.most, self.now)

    def __exit__(self, *_: object) -> None:
        self.now -= 1


def test_large_pages_of_different_hosts_are_read_and_parsed_one_at_a_time(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts = ["a.example", "b.example", "c.example"]
    small, large, parsing = Overlap(), Overlap(), Overlap()
    get, read_links = world.safe.get, dump_module.read_links

    async def counted_get(url: str, **options: Any) -> SafeResponse:
        if urlsplit(url).path != "/hub":
            return await get(url, **options)
        with small if options["max_bytes"] == HUB_PARALLEL_BYTES else large:
            await asyncio.sleep(0.02)
            return await get(url, **options)

    def counted_parse(response: SafeResponse, own: str) -> Links:
        with parsing:
            time.sleep(0.02)
            return read_links(response, own)

    monkeypatch.setattr(world.safe, "get", counted_get)
    monkeypatch.setattr(dump_module, "read_links", counted_parse)
    filler = b"<p>" + b"x" * HUB_PARALLEL_BYTES + b"</p>"
    for host in hosts:
        link = f'<a href="https://{host}/sat-practice-test.pdf">Practice Test</a>'
        world.web.add(
            f"https://{host}/hub",
            filler + link.encode(),
            **{"content-type": "text/html"},
        )
    out = asyncio.run(
        dump_module.record_hubs(
            [hub_on(h) for h in hosts], world.safe, RobotsCache(), LEX, T0
        )
    )
    assert [len(r.links) for r in out.recorded.values()] == [1, 1, 1]
    assert (small.calls, small.most) == (3, 3)  # the first reads still overlap
    assert (large.calls, large.most) == (3, 1)
    assert (parsing.calls, parsing.most) == (3, 1)


def test_a_blocklisted_host_is_not_asked_for_robots_txt(world: World) -> None:
    listed = "pornhub.com"  # in the committed blocklist
    outcome = asyncio.run(
        dump_module.robots_outcome(
            world.safe,
            RobotsCache(load_safety()),
            listed,
            [f"https://{listed}/sat-practice-test.pdf"],
            T0,
        )
    )
    assert outcome.disallowed_paths and not outcome.allowed_paths
    assert world.web.log == []
