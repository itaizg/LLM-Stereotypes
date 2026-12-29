"""The spending limit of a judge run (spec 008, research R9, R10). No money, no keys."""

from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path

import httpx
import pytest
from judge_fixtures import SECRET_A, SECRET_B
from recall_fixtures import sync

from crawler.evals.recall.judge import budget as budgets
from crawler.evals.recall.judge.budget import (
    MAX_OUTPUT_TOKENS,
    MICRO,
    Budget,
    BudgetReached,
    Planned,
    Price,
    SpendRecord,
    expected_cost,
    load_prices,
    price_for,
    priced_models,
    spent_so_far,
)
from crawler.evals.recall.judge.classify import (
    PROVIDERS,
    ClassifierName,
    HttpClassifier,
    ModelError,
    RunStore,
)
from crawler.evals.recall.recordings import RecordingError

SECRETS: dict[ClassifierName, str] = {"a": SECRET_A, "b": SECRET_B}
ENTRY = """
- classifier: a
  model: m
  tier: standard
  in_usd_per_mtok: 1
  out_usd_per_mtok: 10
  source: https://prices.example/
  checked: 2026-12-29
"""


def price(classifier: str = "a", **over: object) -> Price:
    fields = {
        "classifier": classifier,
        "model": "m",
        "tier": "standard",
        "in_usd_per_mtok": 1.0,
        "out_usd_per_mtok": 10.0,
        "source": "https://prices.example/",
        "checked": date(2026, 12, 29),
        **over,
    }
    return Price.model_validate(fields)


PRICES = {"a": price("a"), "b": price("b")}
MOST = PRICES["a"].most(1)  # the reservation of a one-byte prompt


def make(approved: int) -> tuple[Budget, list[SpendRecord]]:
    written: list[SpendRecord] = []
    return Budget(approved, PRICES, written.append), written


# --- prices ---------------------------------------------------------------------------


def test_the_committed_prices_load_and_cover_both_judges_around_new_year() -> None:
    prices = load_prices()
    for day in (date(2026, 12, 29), date(2026, 12, 31), date(2027, 1, 1)):
        assert priced_models(prices, day) == {
            "a": ["gemini-3.6-flash"],
            "b": ["gpt-6.1-terra"],
        }


def test_a_run_that_may_pass_midnight_is_priced_at_the_higher_price() -> None:
    old = price(until=date(2026, 12, 31))
    new = price(**{"from": date(2027, 1, 1)}, out_usd_per_mtok=20.0)

    def on(day: date) -> Price | None:
        return price_for([old, new], "a", "m", "standard", day)

    assert on(date(2026, 12, 30)) == old
    assert on(date(2026, 12, 31)) == new
    assert on(date(2027, 1, 1)) == new


def test_a_price_that_ends_with_nothing_after_it_is_unknown() -> None:
    ends = price(until=date(2026, 12, 31))
    assert price_for([ends], "a", "m", "standard", date(2026, 12, 30)) == ends
    assert price_for([ends], "a", "m", "standard", date(2026, 12, 31)) is None


@pytest.mark.parametrize(
    "text",
    [
        ENTRY + "  extra: 1\n",
        ENTRY.replace("out_usd_per_mtok: 10", "out_usd_per_mtok: -1"),
        ENTRY.replace("out_usd_per_mtok: 10", "out_usd_per_mtok: .nan"),
        ENTRY.replace("model: m", "model: --resume"),
        ENTRY + ENTRY,
        "- 3\n",
        "7\n",
    ],
)
def test_a_wrong_price_file_is_refused(tmp_path: Path, text: str) -> None:
    path = tmp_path / "prices.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(RecordingError):
        load_prices(path)


# --- the limit ------------------------------------------------------------------------


def test_two_judges_reserving_together_never_pass_the_amount() -> None:
    budget, _ = make(MOST * 2 - 1)
    budget.reserve("a", "x")
    with pytest.raises(BudgetReached):
        budget.reserve("b", "x")
    assert budget.reached and budget.reserved == MOST


def test_the_real_cost_replaces_the_reservation() -> None:
    budget, written = make(MOST)
    hold = budget.reserve("a", "x")
    assert [r.event for r in written] == ["reserved"]  # written before the request
    budget.settle(hold, (100, 5))
    assert (budget.spent, budget.reserved) == (150, 0)
    budget.settle(_again(budget), None)
    assert budget.spent == 150 + budget.prices["a"].most(0)


def _again(budget: Budget) -> str:
    budget.approved += MOST
    return budget.reserve("a", "")


def test_a_request_that_was_cut_off_counts_in_full_on_a_resume(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    budget = Budget(MOST * 3, PRICES, store.append_spend)
    budget.settle(budget.reserve("a", "x"), (100, 5))
    budget.reserve("b", "x")
    assert spent_so_far(store.load_spend()) == (150, MOST)


@pytest.mark.parametrize("left", [1, 2, 4])
def test_a_run_approved_at_its_expected_cost_can_send_its_last_requests(
    left: int,
) -> None:
    planned = [Planned(name, 1_000, 3_000) for name in ("a", "b") for _ in range(left)]
    budget, _ = make(expected_cost(planned, PRICES))
    for _ in range(left):
        holds = [budget.reserve(name, "x" * 3_000) for name in ("a", "b")]
        for hold in holds:
            budget.settle(hold, (1_250, budgets.EXPECTED_OUTPUT_TOKENS))
    assert not budget.reached and budget.spent <= budget.approved


# --- what each attempt is charged -----------------------------------------------------


def answer(usage: dict[str, int] | None, reason: str = "stop") -> httpx.Response:
    choice = {"message": {"content": "{}"}, "finish_reason": reason}
    body: dict[str, object] = {"choices": [choice]}
    return httpx.Response(200, json=body | ({"usage": usage} if usage else {}))


async def spend(
    *steps: httpx.Response | Exception, name: ClassifierName = "a"
) -> tuple[Budget, list[dict[str, object]], str]:
    """Ask once; the steps are what the provider does with each attempt."""
    queue, seen = list(steps), []

    async def provider(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        step = queue.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    budget, _ = make(100 * MICRO)
    said = ""
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        judge = HttpClassifier(
            name, "m", SECRETS[name], client, PROVIDERS[name], None,
            backoff=(0.0,), meter=budget,
        )  # fmt: skip
        try:
            said = "cut off" if (await judge.ask("x")).cut_off else "answered"
        except ModelError:
            said = "failed"
    assert budget.reserved == 0
    return budget, seen, said


@sync
async def test_the_larger_output_figure_is_charged_and_the_cap_is_sent() -> None:
    usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 40}
    budget, seen, said = await spend(answer(usage))
    assert said == "answered" and budget.spent == 10 + 30 * 10
    assert seen[0]["max_completion_tokens"] == MAX_OUTPUT_TOKENS


@sync
async def test_an_answer_without_a_count_is_charged_in_full() -> None:
    assert (await spend(answer(None)))[0].spent == MOST


@pytest.mark.parametrize(
    "error", [httpx.ReadTimeout("slow"), httpx.ReadError("dropped")]
)
@sync
async def test_an_attempt_without_an_answer_is_charged_in_full(
    error: Exception,
) -> None:
    usage = {"prompt_tokens": 10, "completion_tokens": 5}
    budget, seen, _ = await spend(error, answer(usage))
    paid = 10 + 5 * 10 if len(seen) == 2 else 0
    assert budget.spent == MOST + paid


@sync
async def test_a_refused_attempt_is_free_and_its_retry_is_paid_for() -> None:
    usage = {"prompt_tokens": 10, "completion_tokens": 5}
    busy = httpx.Response(503)
    budget, seen, _ = await spend(busy, answer(usage))
    assert len(seen) == 2 and budget.spent == 60


@pytest.mark.parametrize(
    ("status", "charged"), [(500, True), (502, True), (504, True), (429, False)]
)
@sync
async def test_a_server_error_that_may_be_billed_is_charged_in_full(
    status: int, charged: bool
) -> None:
    usage = {"prompt_tokens": 10, "completion_tokens": 5}
    budget, seen, _ = await spend(httpx.Response(status), answer(usage))
    assert len(seen) == 2 and budget.spent == 60 + (MOST if charged else 0)


def test_after_a_charge_above_its_reservation_nothing_more_is_sent() -> None:
    budget, _ = make(100 * MICRO)
    budget.settle(budget.reserve("a", "x"), (10, 2 * MAX_OUTPUT_TOKENS))

    with pytest.raises(BudgetReached, match="cost more than"):
        budget.reserve("a", "x")

    assert budget.reached and budget.reserved == 0


@sync
async def test_a_reply_that_met_the_output_limit_is_marked() -> None:
    assert (await spend(answer(None, "length")))[2] == "cut off"


@sync
async def test_nothing_is_sent_when_the_amount_is_too_small() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError("a request was sent")

    budget, written = make(MOST - 1)
    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as client:
        judge = HttpClassifier(
            "a", "m", SECRET_A, client, PROVIDERS["a"], None, meter=budget
        )
        with pytest.raises(BudgetReached):
            await asyncio.wait_for(judge.ask("x"), 5)
    assert written == []
