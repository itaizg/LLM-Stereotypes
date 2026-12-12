"""``crawler eval dump``: staged, one-generation publish, with fakes only (spec 005)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
import yaml
from crawler_fakes import FakeReserve, FakeResolver, VirtualClock
from recall_fixtures import T0, Web, label, put, queries, search, url, urlset, write

from crawler.cli import main
from crawler.evals.recall.dump import (
    DumpFailed,
    Plan,
    brave_lang,
    budget_text,
    check_limits,
    make_plan,
    run_dump,
)
from crawler.evals.recall.label import answer_label, read_labels
from crawler.evals.recall.recordings import (
    ExpectedFile,
    HubRecording,
    RecordingError,
    Recordings,
    VerifiedIndexEntry,
    has_secret,
    load_tree,
    recording_files,
)
from crawler.lexicon import load_lexicon
from crawler.netsafe import SafeClient
from crawler.probe import RobotsCache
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

    def plan(self, **kw: object) -> Plan:
        base = {"exam": None, "only": None}
        return make_plan(
            load_tree(self.root).queries,
            DOMAINS,
            **{**base, **kw},  # type: ignore[arg-type]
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
    assert "Common Crawl requests: 2" in text and "limit 40" in text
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
        "PIPELINE_DSN": "postgresql://unused",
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


@pytest.mark.parametrize("part", ["hubs", "verdicts"])
def test_the_later_steps_say_they_are_not_built(
    tmp_path: Path, part: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_cli(dump_env(tmp_path, 1), "--only", part) == 1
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
    del env["PIPELINE_DSN"]
    assert run_cli(env, "--only", "search") == 3  # reaches the approval, not exit 7


def test_a_site_dump_without_a_database_exits_7_before_any_request(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = dump_env(tmp_path, 1)
    del env["PIPELINE_DSN"]
    assert run_cli(env, "--only", "sites") == 7
    assert "PIPELINE_DSN" in capsys.readouterr().err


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
