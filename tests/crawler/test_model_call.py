"""Paying for a model call: retries, reservations and charges (spec 008 FR-041, R9)."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, cast

import anthropic
import httpx2
import pytest
from crawler_fakes import make_state
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import ValidationError

from crawler.classify import ClaudeClassifier
from crawler.config import (
    DEFAULT_AGENT_MODEL,
    DEFAULT_CLASSIFIER_MODEL,
    ModelSpec,
    PricedModel,
)
from crawler.contracts import StopLimit
from crawler.graph import chat_model
from crawler.model_call import NoBudget, charge_of, longest_s, most_tokens, pay

WORST = 0.5
REQUEST = httpx2.Request("POST", "https://api.test/v1/messages")


def http_error(status: int, **headers: str) -> anthropic.APIStatusError:
    sent = {name.replace("_", "-"): value for name, value in headers.items()}
    response = httpx2.Response(status, headers=sent, request=REQUEST)
    return anthropic.APIStatusError("no", response=response, body=None)


TIMEOUT = anthropic.APITimeoutError(REQUEST)
DROPPED = anthropic.APIConnectionError(message="gone", request=REQUEST)


@dataclass
class Call:
    """A model that fails as told, then answers; and the waits in between."""

    errors: list[BaseException]
    tries: int = 0
    waits: list[float] = field(default_factory=list)

    async def __call__(self) -> str:
        self.tries += 1
        if self.errors:
            raise self.errors.pop(0)
        return "answer"

    async def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)


def paid(call: Call, cap: float = 10.0) -> Any:
    state = make_state(budget={"max_cost_usd": cap})

    async def go() -> None:
        assert await state.reserve_cost(WORST)
        await pay(state, WORST, call, lambda _: 0.1, sleep=call.sleep)

    try:
        asyncio.run(go())
    except BaseException as error:
        return state, error
    return state, None


@pytest.mark.parametrize(
    ("errors", "waits", "cost"),
    [
        ([], [], 0.1),
        ([http_error(429)], [5], 0.1),
        ([http_error(500), http_error(529)], [5, 20], 0.1),
        ([TIMEOUT], [5], WORST + 0.1),
        ([DROPPED, TIMEOUT], [5, 20], 2 * WORST + 0.1),
        ([http_error(429, retry_after="12")], [12], 0.1),
        ([http_error(429, retry_after="1")], [5], 0.1),
        ([http_error(503, retry_after="60")], [60], 0.1),
        ([http_error(429, retry_after="Wed, 21 Oct 2020 07:28:00 GMT")], [5], 0.1),
        ([http_error(429, retry_after="soon")], [5], 0.1),
    ],
)
def test_a_passing_problem_is_retried_and_each_attempt_is_charged(
    errors: list[BaseException], waits: list[float], cost: float
) -> None:
    call = Call(list(errors))
    state, error = paid(call)
    assert error is None and call.waits == waits
    assert state.cost_usd == pytest.approx(cost)
    assert state.reserved_usd == pytest.approx(0)


@pytest.mark.parametrize(
    ("errors", "tries", "cost"),
    [
        ([http_error(400)], 1, 0),
        ([http_error(401)], 1, 0),
        ([http_error(429, retry_after="61")], 1, 0),
        ([http_error(429, retry_after="Fri, 01 Jan 2100 00:00:00 GMT")], 1, 0),
        ([http_error(500)] * 3, 3, 0),
        ([TIMEOUT] * 3, 3, 3 * WORST),
        ([http_error(200)], 1, WORST),  # answered, but not readable
        ([ValueError("cannot be read")], 1, WORST),
        ([asyncio.CancelledError()], 1, WORST),
    ],
)
def test_any_other_problem_ends_the_call(
    errors: list[BaseException], tries: int, cost: float
) -> None:
    call = Call(list(errors))
    state, error = paid(call)
    assert isinstance(error, type(errors[-1])) and call.tries == tries
    assert state.cost_usd == pytest.approx(cost)
    assert state.reserved_usd == pytest.approx(0)


def test_a_retry_that_does_not_fit_is_not_sent() -> None:
    call = Call([TIMEOUT])
    state, error = paid(call, cap=0.9)
    assert isinstance(error, NoBudget) and call.tries == 1
    assert state.stop_limit is StopLimit.COST
    assert state.cost_usd + state.reserved_usd <= 0.9


def test_the_longest_call_covers_every_retry() -> None:
    assert longest_s(30) == 3 * 30 + 2 * 60


# --- what an answer cost --------------------------------------------------------------


def part(model: str, sent: int, written: int, cached: int = 0) -> dict[str, Any]:
    return {
        "type": "message",
        "model": model,
        "input_tokens": sent,
        "output_tokens": written,
        "cache_read_input_tokens": cached,
        "cache_creation_input_tokens": None,
    }


def reply(model: str, *parts: Mapping[str, Any]) -> AIMessage:
    usage = {"input_tokens": 1_000, "output_tokens": 100, "total_tokens": 1_100}
    metadata = {"model_name": model, "usage": {"iterations": list(parts) or None}}
    return AIMessage("x", usage_metadata=usage, response_metadata=metadata)


FIRST, SECOND = "claude-opus-5-5", "claude-opus-5"


@pytest.mark.parametrize(
    ("message", "cost", "model"),
    [
        (reply(FIRST), 0.006, FIRST),
        (reply(FIRST + "-20260901"), 0.006, FIRST),
        (reply(FIRST, part(FIRST, 1_000, 100, 500)), 0.008, FIRST),
        # The declined attempt counts as well: $4/$20, then $5/$25.
        (
            reply(SECOND, part(FIRST, 1_000, 10), part(SECOND, 1_000, 100)),
            0.0042 + 0.0075,
            SECOND,
        ),
    ],
)
def test_every_attempt_is_charged_at_its_own_models_price(
    message: AIMessage, cost: float, model: str
) -> None:
    charge = charge_of(DEFAULT_AGENT_MODEL, message, WORST)
    assert charge.cost_usd == pytest.approx(cost)
    assert (charge.model, charge.planned) == (model, True)


@pytest.mark.parametrize(
    ("message", "planned"),
    [
        (reply("claude-other"), False),
        (reply(FIRST, part(FIRST, 1, 1), part("claude-other", 1, 1)), False),
        (AIMessage("no usage at all"), True),
        (reply(SECOND), True),  # nothing about the attempt that was declined
        (reply(FIRST, {"model": FIRST}), True),
    ],
)
def test_what_cannot_be_priced_costs_the_whole_reservation(
    message: AIMessage, planned: bool
) -> None:
    charge = charge_of(DEFAULT_AGENT_MODEL, message, WORST)
    assert (charge.cost_usd, charge.planned) == (WORST, planned)


def test_the_worst_case_holds_both_models_and_the_classifier_has_only_one() -> None:
    alone = DEFAULT_AGENT_MODEL.model_copy(update={"fallback": None})
    second = PricedModel(
        model=SECOND, price_in_usd_per_mtok=5, price_out_usd_per_mtok=25
    )
    assert DEFAULT_AGENT_MODEL.worst_case_usd(1_000) == pytest.approx(
        alone.worst_case_usd(1_000) + second.cost_usd(1_000, 4_096)
    )
    both = {**DEFAULT_CLASSIFIER_MODEL.model_dump(), "fallback": second.model_dump()}
    with pytest.raises(ValidationError, match="no fallback"):
        make_state(classifier_model=both)


def test_an_answer_above_its_reservation_ends_the_spending() -> None:
    async def go() -> None:
        state = make_state(budget={"max_cost_usd": 1.0})
        call = Call([])
        assert await state.reserve_cost(WORST)
        await pay(state, WORST, call, lambda _: 1.1, sleep=call.sleep)
        assert state.cost_usd == pytest.approx(1.1)
        assert not await state.reserve_cost(0.000001)

    asyncio.run(go())


def test_text_that_is_not_ascii_is_counted_as_more_tokens() -> None:
    assert most_tokens("exam" * 100) == 200
    assert most_tokens("高考数学") == 8


# --- the real clients, against a stand-in for the provider ----------------------------


class Provider(HTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Answer)
        self.status = 200
        self.seen: list[tuple[dict[str, Any], str | None]] = []


class Answer(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        provider = cast("Provider", self.server)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        provider.seen.append((body, self.headers.get("anthropic-beta")))
        usage = {**part(SECOND, 1_000, 100), "iterations": []}
        usage["iterations"] = [part(FIRST, 1_000, 10), part(SECOND, 1_000, 100)]
        message = {
            "id": "m",
            "type": "message",
            "role": "assistant",
            "model": SECOND,
            "content": [{"type": "text", "text": "done"}],
            "stop_reason": "end_turn",
            "usage": usage,
        }
        data = json.dumps(message).encode()
        self.send_response(provider.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        """Quiet."""


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> Iterator[Provider]:
    built = Provider()
    monkeypatch.setenv(
        "ANTHROPIC_API_URL", f"http://127.0.0.1:{built.server_address[1]}"
    )
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    threading.Thread(target=built.serve_forever, args=(0.05,), daemon=True).start()
    yield built
    built.shutdown()
    built.server_close()


def ask(spec: ModelSpec) -> Any:
    model = chat_model(spec, "key", {})
    return asyncio.run(model.ainvoke([HumanMessage("go")]))


def test_the_named_fallback_is_sent_and_its_answer_priced(provider: Provider) -> None:
    answer = ask(DEFAULT_AGENT_MODEL)

    [(body, beta)] = provider.seen
    assert body["fallbacks"] == [{"model": SECOND}]
    assert "server-side-fallback-2026-07-01" in (beta or "")
    charge = charge_of(DEFAULT_AGENT_MODEL, answer, WORST)
    assert (charge.model, charge.cost_usd) == (SECOND, pytest.approx(0.0117))


def test_no_fallback_is_sent_when_none_is_named(provider: Provider) -> None:
    ask(DEFAULT_AGENT_MODEL.model_copy(update={"fallback": None}))

    [(body, beta)] = provider.seen
    assert "fallbacks" not in body and "fallback" not in (beta or "")


def test_neither_client_retries_by_itself(provider: Provider) -> None:
    provider.status = 500
    with pytest.raises(anthropic.APIStatusError):
        ask(DEFAULT_AGENT_MODEL)
    assert len(provider.seen) == 1
    classifier = ClaudeClassifier(DEFAULT_CLASSIFIER_MODEL, "key")
    with pytest.raises(anthropic.APIStatusError):
        asyncio.run(classifier.classify("t", "https://a.test", "text"))
    assert len(provider.seen) == 2
