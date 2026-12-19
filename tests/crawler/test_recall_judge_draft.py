"""The draft judge: sampling, prompts, verdicts, failures and the Gemini call."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import httpx
import pytest

from crawler.evals.recall.judge_draft import (
    ENDPOINT,
    MODEL,
    RETRY_AFTER_MAX_S,
    HubResult,
    Judge,
    build_prompt,
    file_links,
    gemini,
    hub_items,
    judge_draft,
    main,
    parse_answer,
    read_report,
    spread,
    write_report,
)
from crawler.evals.recall.recordings import ExpectedFile, HubRecording, Recordings
from tests.crawler.recall_fixtures import T0, queries, sync, url, write

LOGGER = "crawler.evals"
HUB = "https://exams.example/papers"
CHILD = "https://exams.example/papers/more"
NOW = T0


def page(
    at: str, links: list[tuple[str, str]], children: tuple[str, ...] = ()
) -> HubRecording:
    return HubRecording(
        url=at,
        exam="sat",
        source="anchor",
        outcome="ok",
        links=tuple(links),
        children=children,
        recorded_at=T0,
    )


def recordings() -> Recordings:
    rec = Recordings(queries=queries("sat-01"))
    rec.hubs[HUB] = page(
        HUB,
        [
            (url("test-1"), "Practice test 1"),
            (url("test-1-key"), "Answers"),
            (url("flyer"), "Flyer"),
            (CHILD, "More"),
            ("https://exams.example/about", "About"),
        ],
        (CHILD,),
    )
    rec.hubs[CHILD] = page(CHILD, [(url("test-2"), "Practice test 2")])
    return rec


DRAFT = [
    ExpectedFile(url=url("test-1"), role="paper", hop=0),
    ExpectedFile(url=url("test-1-key"), role="paper", hop=0),  # wrong role on purpose
]


def test_file_links_are_the_documents_on_the_hub_and_on_its_recorded_children() -> None:
    rec = recordings()
    found = file_links(rec, rec.hubs[HUB])
    assert sorted((hop, u) for hop, u, _ in found.values()) == [
        (0, url("flyer")),
        (0, url("test-1-key")),
        (0, url("test-1")),
        (1, url("test-2")),
    ]


def test_spread_takes_evenly_spaced_items_not_the_first_ones() -> None:
    assert spread(list(range(100)), 4) == [0, 25, 50, 75]
    assert spread([1, 2], 5) == [1, 2]


def test_a_hub_sample_has_both_sections_and_the_true_totals() -> None:
    rec = recordings()
    items, kept, left_out = hub_items(rec, rec.hubs[HUB], DRAFT, 10)
    assert (kept, left_out) == (2, 2)
    assert [(i.id, i.section) for i in items] == [
        ("k1", "kept"),
        ("k2", "kept"),
        ("x1", "left_out"),
        ("x2", "left_out"),
    ]
    assert (items[0].url, items[0].anchor) == (url("test-1-key"), "Answers")
    assert items[0].role == "paper"  # the draft's role, to be judged


def test_the_prompt_hides_secret_url_parameters_and_names_the_allowed_answers() -> None:
    rec = recordings()
    secret = "https://exams.example/files/t.pdf?token=hunter2"
    rec.hubs[HUB] = page(HUB, [(secret, "T")])
    items, _, _ = hub_items(rec, rec.hubs[HUB], [], 5)
    text = build_prompt(rec.hubs[HUB], items)
    assert "hunter2" not in text
    assert "wrong_role" in text and "should_include" in text and "JSON only" in text


def test_parse_answer_accepts_a_fenced_block() -> None:
    reply = '```json\n{"items": [{"id": "k1", "verdict": "agree"}]}\n```'
    assert parse_answer(reply) == {"k1": ("agree", "")}


def answering(verdicts: dict[str, str]) -> tuple[list[str], Judge]:
    prompts: list[str] = []

    async def judge(prompt: str) -> str:
        prompts.append(prompt)
        rows = [
            {"id": k, "verdict": v, "reason": "because"} for k, v in verdicts.items()
        ]
        return json.dumps({"items": rows})

    return prompts, judge


@sync
async def test_verdicts_are_counted_and_only_disagreements_are_flagged() -> None:
    prompts, judge = answering(
        {"k1": "agree", "k2": "wrong_role", "x1": "agree", "x2": "should_include"}
    )
    [result] = await judge_draft(
        recordings(),
        {HUB: DRAFT},
        judge,
        heartbeat_s=60,
    )
    assert len(prompts) == 1  # one call per hub
    assert result.verdicts == {
        "kept:agree": 1,
        "kept:wrong_role": 1,
        "left_out:agree": 1,
        "left_out:should_include": 1,
    }
    assert [(f["section"], f["verdict"]) for f in result.flagged] == [
        ("kept", "wrong_role"),
        ("left_out", "should_include"),
    ]
    assert result.error is None and result.unjudged == 0


@sync
async def test_a_missing_or_unknown_verdict_is_unjudged_not_counted_as_agreement() -> (
    None
):
    _, judge = answering({"k1": "agree", "k2": "maybe"})  # no answers for x1, x2
    [result] = await judge_draft(
        recordings(),
        {HUB: DRAFT},
        judge,
        heartbeat_s=60,
    )
    assert result.unjudged == 3
    assert result.verdicts["kept:agree"] == 1
    assert "left_out:agree" not in result.verdicts


@sync
async def test_a_failing_hub_is_reported_and_the_others_still_run(
    caplog: pytest.LogCaptureFixture,
) -> None:
    rec = recordings()
    other = "https://other.example/papers"
    rec.hubs[other] = page(other, [(url("o-1"), "Other test")])
    calls = 0

    async def judge(prompt: str) -> str:
        nonlocal calls
        calls += 1
        if other in prompt:
            raise httpx.ConnectError("no route")
        return json.dumps({"items": []})

    with caplog.at_level(logging.INFO, logger=LOGGER):
        results = await judge_draft(
            rec,
            {HUB: DRAFT, other: [ExpectedFile(url=url("o-1"), role="paper")]},
            judge,
            heartbeat_s=60,
        )
    assert calls == 2
    assert [(r.hub, bool(r.error)) for r in results] == [(HUB, False), (other, True)]
    lines = [r.getMessage() for r in caplog.records if r.name == LOGGER]
    assert any("judge hubs 2 of 2" in x and "FAILED ConnectError" in x for x in lines)
    assert any(x.startswith("judge hubs 1 of 2") and "flagged" in x for x in lines)


@sync
async def test_a_hub_missing_from_the_recordings_is_skipped_with_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, judge = answering({})
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        results = await judge_draft(
            recordings(),
            {HUB: DRAFT, "https://gone.example/x?key=abc": []},
            judge,
            heartbeat_s=60,
        )
    assert [r.hub for r in results] == [HUB]
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "not recorded" in text and "abc" not in text


def transport(
    replies: list[httpx.Response], seen: list[httpx.Request]
) -> httpx.MockTransport:
    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return replies.pop(0)

    return httpx.MockTransport(handler)


def ok(text: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


@sync
async def test_gemini_sends_the_model_and_key_and_returns_the_text() -> None:
    seen: list[httpx.Request] = []
    async with httpx.AsyncClient(transport=transport([ok("hi")], seen)) as client:
        assert await gemini(client, MODEL, "k-123")("question") == "hi"
    [request] = seen
    assert str(request.url) == ENDPOINT
    assert request.headers["authorization"] == "Bearer k-123"
    body = json.loads(request.content)
    assert body["model"] == "gemini-4-hydrogen"
    assert body["messages"] == [{"role": "user", "content": "question"}]


def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Replace the judge's sleep with a recorder, so a test waits for nothing."""
    waited: list[float] = []

    async def instant(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr("crawler.evals.recall.judge_draft.asyncio.sleep", instant)
    return waited


@sync
async def test_gemini_waits_in_growing_steps_on_a_busy_answer_and_never_logs_the_key(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    waited = sleeps(monkeypatch)
    seen: list[httpx.Request] = []
    replies = [
        httpx.Response(503),
        httpx.Response(429),
        httpx.Response(503),
        ok("fine"),
    ]
    with caplog.at_level(logging.INFO, logger=LOGGER):
        async with httpx.AsyncClient(transport=transport(replies, seen)) as client:
            assert await gemini(client, MODEL, "k-secret")("q") == "fine"
    assert len(seen) == 4
    assert waited == [5.0, 30.0, 120.0]
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "retry 3 of 3 in 120s" in text and "k-secret" not in text


@sync
async def test_gemini_gives_up_when_the_model_stays_busy_after_every_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waited = sleeps(monkeypatch)
    seen: list[httpx.Request] = []
    replies = [httpx.Response(503)] * 4
    async with httpx.AsyncClient(transport=transport(replies, seen)) as client:
        with pytest.raises(httpx.HTTPStatusError) as raised:
            await gemini(client, MODEL, "k")("q")
    assert raised.value.response.status_code == 503
    assert len(seen) == 4 and len(waited) == 3  # one first try and three retries


@sync
async def test_gemini_prefers_the_servers_retry_after_but_within_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waited = sleeps(monkeypatch)
    replies = [
        httpx.Response(429, headers={"retry-after": "7"}),
        httpx.Response(503, headers={"retry-after": "99999"}),
        httpx.Response(503, headers={"retry-after": "soon"}),
        ok("fine"),
    ]
    async with httpx.AsyncClient(transport=transport(replies, [])) as client:
        await gemini(client, MODEL, "k")("q")
    assert waited == [7.0, RETRY_AFTER_MAX_S, 120.0]  # junk falls back to the step


@sync
async def test_gemini_raises_on_an_unknown_model_instead_of_returning_nothing() -> None:
    seen: list[httpx.Request] = []
    async with httpx.AsyncClient(
        transport=transport(
            [httpx.Response(404, json={"error": "no such model"})], seen
        )
    ) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await gemini(client, "no-such-model", "k")("q")
    assert len(seen) == 1  # a 404 is not retried


def overloaded() -> httpx.HTTPStatusError:
    request = httpx.Request("POST", ENDPOINT)
    return httpx.HTTPStatusError(
        "busy", request=request, response=httpx.Response(503, request=request)
    )


def many_hubs(count: int) -> tuple[Recordings, dict[str, list[ExpectedFile]]]:
    rec, draft = recordings(), {}
    for i in range(count):
        hub = f"https://other{i}.example/papers"
        rec.hubs[hub] = page(hub, [(url(f"o{i}"), "Other test")])
        draft[hub] = [ExpectedFile(url=url(f"o{i}"), role="paper")]
    return rec, draft


@sync
async def test_the_run_stops_after_three_overloaded_hubs_and_leaves_the_rest_untried(
    caplog: pytest.LogCaptureFixture,
) -> None:
    rec, draft = many_hubs(6)
    asked = 0

    async def judge(prompt: str) -> str:
        nonlocal asked
        asked += 1
        raise overloaded()

    with caplog.at_level(logging.INFO, logger=LOGGER):
        results = await judge_draft(rec, draft, judge, heartbeat_s=60)
    assert asked == 3 and len(results) == 3 and all(r.error for r in results)
    assert "3 hubs not tried" in " ".join(r.getMessage() for r in caplog.records)


@sync
async def test_a_good_hub_or_another_kind_of_error_restarts_the_overloaded_count() -> (
    None
):
    rec, draft = many_hubs(6)
    outcomes = iter(["busy", "busy", "ok", "busy", "busy", "broken"])

    async def judge(prompt: str) -> str:
        match next(outcomes):
            case "busy":
                raise overloaded()
            case "broken":
                raise httpx.ConnectError("no route")
            case _:
                return json.dumps({"items": []})

    results = await judge_draft(rec, draft, judge, heartbeat_s=60)
    assert len(results) == 6  # never three busy hubs in a row


@sync
async def test_a_hub_with_nothing_to_ask_does_not_hide_an_overload() -> None:
    rec, draft = many_hubs(3)
    empty = "https://empty.example/papers"
    rec.hubs[empty] = page(empty, [])
    draft[empty] = []
    draft = {empty: [], **draft}  # the empty hub goes first, then three busy ones

    async def judge(prompt: str) -> str:
        raise overloaded()

    results = await judge_draft(rec, draft, judge, heartbeat_s=60)
    assert [bool(r.error) for r in results] == [False, True, True, True]


@sync
async def test_a_resumed_run_gets_the_hubs_a_stopped_run_never_tried() -> None:
    rec, draft = many_hubs(5)

    async def busy(prompt: str) -> str:
        raise overloaded()

    first = await judge_draft(rec, draft, busy, heartbeat_s=60)
    done = {r.hub for r in first if not r.error}  # what read_report would keep: none

    async def fine(prompt: str) -> str:
        return json.dumps({"items": []})

    second = await judge_draft(rec, draft, fine, heartbeat_s=60, skip=done)
    assert len(first) == 3 and len(second) == 5 and not any(r.error for r in second)


def test_main_without_a_key_sends_nothing_and_exits_7(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    draft = tmp_path / "draft.yaml"
    draft.write_text("{}\n", encoding="utf-8")
    assert main([str(draft)], {}, NOW) == 7
    assert "GEMINI_API_KEY" in capsys.readouterr().err


def test_main_asks_a_person_at_the_terminal_and_exits_3_without_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dumps = tmp_path / "dumps"
    write(dumps, recordings())
    draft = tmp_path / "draft.yaml"
    draft.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    monkeypatch.setattr("crawler.evals.recall.judge_draft.RESULTS", tmp_path / "out")
    code = main([str(draft), "--dumps", str(dumps)], {"GEMINI_API_KEY": "k"}, NOW)
    assert code == 3
    assert not (tmp_path / "out" / "judge-draft-20261209T100000.json").exists()


@sync
async def test_a_timeout_is_retried_once_and_then_raised_with_its_name() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("slow", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(httpx.ReadTimeout):
            await gemini(client, MODEL, "k")("q")
    assert calls == 2


@sync
async def test_reasoning_effort_is_sent_only_when_asked_for() -> None:
    seen: list[httpx.Request] = []
    replies = [ok("a"), ok("b")]
    async with httpx.AsyncClient(transport=transport(replies, seen)) as client:
        await gemini(client, MODEL, "k")("q")
        await gemini(client, MODEL, "k", reasoning_effort="low")("q")
    assert "reasoning_effort" not in json.loads(seen[0].content)
    assert json.loads(seen[1].content)["reasoning_effort"] == "low"


@sync
async def test_each_hub_is_handed_over_as_it_finishes_and_skipped_hubs_are_not_asked(
    caplog: pytest.LogCaptureFixture,
) -> None:
    rec = recordings()
    other = "https://other.example/papers"
    rec.hubs[other] = page(other, [(url("o-1"), "Other test")])
    draft = {HUB: DRAFT, other: [ExpectedFile(url=url("o-1"), role="paper")]}
    saved: list[str] = []
    prompts, judge = answering({})
    await judge_draft(
        rec,
        draft,
        judge,
        heartbeat_s=60,
        skip={HUB},
        on_result=lambda r: saved.append(r.hub),
    )
    assert saved == [other] and len(prompts) == 1 and other in prompts[0]


@sync
async def test_a_failed_hub_names_the_kind_of_error_even_when_it_has_no_text() -> None:
    async def judge(prompt: str) -> str:
        raise httpx.ReadTimeout("")

    [result] = await judge_draft(recordings(), {HUB: DRAFT}, judge, heartbeat_s=60)
    assert result.error == "ReadTimeout"


def test_a_report_round_trips_and_a_resume_drops_the_failed_hubs(
    tmp_path: Path,
) -> None:
    good = HubResult(HUB, "sat", 2, 2, sampled=4)
    good.verdicts["kept:agree"] = 4
    bad = HubResult("https://b.example/x", "sat", 1, 0, error="ReadTimeout")
    path = tmp_path / "r.json"
    write_report(path, MODEL, [good, bad])
    assert json.loads(path.read_text())["summary"]["failed_hubs"] == 1
    assert read_report(path) == [good]
