"""``crawler run`` shows that it works (spec 008 FR-021, SC-004)."""

from __future__ import annotations

import asyncio
import io
import json
from typing import Any

import anthropic
import httpx
import httpx2
import pytest
from crawler_fakes import FakeResolver, VirtualClock, make_services, make_state
from langchain_core.messages import AIMessage, BaseMessage
from test_graph import fake_tool

from crawler.contracts import Contract, SearchResult, UrlInput
from crawler.graph import Crawler
from crawler.logs import RunLog, configure_logging
from crawler.runstate import RunState

SECRET = "sk-ant-SECRET-0000"
PAGE = "https://exam.example/secret-page.pdf"
USAGE = {"input_tokens": 1_000, "output_tokens": 100, "total_tokens": 1_100}


class Slow:
    """Asks for two tools, drops one request, then ends; every call takes a while."""

    def __init__(self) -> None:
        self.calls = 0

    async def ainvoke(self, input: list[BaseMessage]) -> BaseMessage:
        self.calls += 1
        await asyncio.sleep(0.08)
        if self.calls == 2:
            request = httpx2.Request("POST", "https://api.test")
            raise anthropic.APIConnectionError(message=SECRET, request=request)
        if self.calls > 1:
            return AIMessage("done", usage_metadata=USAGE)
        calls = [
            {"name": "probe_url", "args": {"url": PAGE}, "id": str(n)} for n in (1, 2)
        ]
        return AIMessage("", tool_calls=calls, usage_metadata=USAGE)


def run_lines(state: RunState, model: Any, stream: io.StringIO) -> list[str]:
    async def probe(args: UrlInput) -> Contract:
        return SearchResult(hits=(), provider="tavily", queries_used=0)

    async def no_wait(seconds: float) -> None:
        assert seconds == 5

    async def go() -> None:
        async with httpx.AsyncClient() as client:
            services = make_services(client, FakeResolver(), VirtualClock())
            object.__setattr__(services, "sleep", no_wait)
            tools = {"probe_url": fake_tool("probe_url", UrlInput, probe)}
            await Crawler(state, services, model, tools, heartbeat_s=0.02).run()

    asyncio.run(go())
    return [line.split("msg=", 1)[-1] for line in stream.getvalue().splitlines()]


@pytest.fixture
def lines() -> list[str]:
    stream = io.StringIO()
    state = make_state(budget={"max_iterations": 15})
    state.log = RunLog(configure_logging({}, stream), "cr_x", (SECRET,))
    return run_lines(state, Slow(), stream)


def test_the_run_says_what_it_will_do_and_each_turn_as_it_ends(
    lines: list[str],
) -> None:
    said = [line for line in lines if not line.startswith(("cost:", "still"))]
    assert said[0].startswith("trace: none, ")
    assert said[1] == "turn: starting, 15 to do"
    assert said[2].startswith("turn 1 of 15  t1  probe_url x2  ")
    assert said[3] == "retry model call: APIConnectionError, attempt 2 in 5s"
    assert said[4].startswith("turn 2 of 15  t2  no more tools  ")


def test_a_slow_model_call_is_never_silent(lines: list[str]) -> None:
    beats = [line for line in lines if line.startswith("still working: ")]
    assert len(beats) >= 3
    assert "turn 0 of 15 done, last: t1 (running)" in beats[0]


def test_each_attempt_reserves_and_settles_on_a_line_of_its_own(
    lines: list[str],
) -> None:
    costs = [line for line in lines if line.startswith("cost: ")]
    assert len(costs) == 6  # three attempts, before and after
    assert all("reserved_usd=0.000000" in line for line in costs[1::2])
    assert not any("reserved_usd=0.000000" in line for line in costs[::2])


def test_no_line_holds_a_secret_or_an_address(lines: list[str]) -> None:
    text = json.dumps(lines)
    assert SECRET not in text and "exam.example" not in text


def test_a_step_that_the_fallback_answered_is_counted() -> None:
    class Second:
        async def ainvoke(self, input: list[BaseMessage]) -> BaseMessage:
            part = {"input_tokens": 1_000, "output_tokens": 100}
            tried = [{"model": "claude-opus-5-5", **part, "output_tokens": 0}]
            tried.append({"model": "claude-opus-5", **part})
            named = {"model_name": "claude-opus-5", "usage": {"iterations": tried}}
            return AIMessage("done", usage_metadata=USAGE, response_metadata=named)

    state = make_state()
    run_lines(state, Second(), io.StringIO())
    assert state.fallback_steps == 1
    assert state.cost_usd == pytest.approx(0.004 + 0.0075)
