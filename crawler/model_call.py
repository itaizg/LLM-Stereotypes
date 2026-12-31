"""One way to pay for a model call: reserve, try, retry, and charge what it cost.

The clients' own retries are off (``max_retries`` 0). They would be billed without the
run knowing, so an approved amount could be passed (spec 008 FR-041, research R9). Here
each attempt holds its worst case before it is sent and is charged on its own: an
answer at its token usage, an HTTP error at nothing, and anything that may have been
billed without saying so (a timeout, a dropped connection, an answer that cannot be
read) at the whole reservation.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from crawler.config import ModelSpec
from crawler.runstate import RunState

RETRY_WAITS_S = (5.0, 20.0)
MOST_ATTEMPTS = len(RETRY_WAITS_S) + 1
LONGEST_RETRY_AFTER_S = 60.0

Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class Attempt:
    """One model's part of an answer: a declined one and its fallback are two."""

    model: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class Charge:
    cost_usd: float
    model: str  # the one that answered
    input_tokens: int
    output_tokens: int
    planned: bool = True  # False when a model without an approved price answered


class NoBudget(Exception):
    """A retry did not fit in what is left; the run is stopping at its cost limit."""


def most_tokens(text: str) -> int:
    """A deliberately high count, so that a reservation is not below the real cost.

    Two characters per token for ASCII, and two tokens for any other character: much of
    what the agent reads is Chinese, Japanese or Hebrew. It is still an estimate. If an
    answer costs more, the run is charged for it and nothing more is sent past the cap.
    """
    other = sum(not char.isascii() for char in text)
    return (len(text) - other) // 2 + 2 * other


def longest_s(timeout_s: float) -> float:
    """The longest a call and all its retries can take."""
    return MOST_ATTEMPTS * timeout_s + len(RETRY_WAITS_S) * LONGEST_RETRY_AFTER_S


def _status(error: BaseException) -> int | None:
    status = getattr(error, "status_code", None)
    return status if isinstance(status, int) else None


def _was_free(error: BaseException) -> bool:
    """An HTTP error is not billed; a readable status below 400 means it answered."""
    status = _status(error)
    return status is not None and status >= 400


def _wait_s(error: Exception, tried: int) -> float | None:
    """How long to wait before trying again, or ``None`` to give up."""
    import anthropic

    status = _status(error)
    dropped = isinstance(error, anthropic.APIConnectionError)  # timeouts included
    if not dropped and not (status == 429 or (status or 0) >= 500):
        return None
    if tried >= len(RETRY_WAITS_S):
        return None
    wait = max(RETRY_WAITS_S[tried], _retry_after_s(error))
    return wait if wait <= LONGEST_RETRY_AFTER_S else None


def _retry_after_s(error: Exception) -> float:
    headers = getattr(getattr(error, "response", None), "headers", None) or {}
    value = str(headers.get("retry-after", 0))
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:  # the header may hold a date instead
        until = parsedate_to_datetime(value)
        return max(0.0, (until - datetime.now(UTC)).total_seconds())
    except (ValueError, TypeError):  # neither, or a date without a time zone
        return 0.0


async def pay[T](
    state: RunState,
    worst_usd: float,
    call: Callable[[], Awaitable[T]],
    charge: Callable[[T], float],
    *,
    sleep: Sleep = asyncio.sleep,
) -> T:
    """The answer of ``call``, paid for. The caller has reserved the first attempt.

    That is where a call that does not fit is refused, before anything is counted or
    traced. Raises the last error, or ``NoBudget``.
    """
    tried = 0
    while True:
        cost = worst_usd  # also when the run is stopped in the middle of the call
        try:
            answer = await call()
            cost = charge(answer)
            return answer
        except BaseException as error:
            if _was_free(error):
                cost = 0.0
            wait = _wait_s(error, tried) if isinstance(error, Exception) else None
            if wait is None:
                raise
            reason = type(error).__name__
        finally:
            await state.settle_cost(worst_usd, cost)
        tried += 1
        state.log.warning(
            "retry model call: %s, attempt %d in %.0fs", reason, tried + 1, wait
        )
        await sleep(wait)
        if not await state.reserve_cost(worst_usd):
            raise NoBudget("the retry does not fit in the run's cost limit")


# --- what an answer cost --------------------------------------------------------------


def _attempts(usage: Mapping[str, Any]) -> Sequence[Attempt]:
    """Every attempt in the answer: the top-level usage covers only the last one."""
    return [
        Attempt(
            str(part["model"]),
            sum(
                int(part.get(name) or 0)
                for name in (
                    "input_tokens",
                    "cache_read_input_tokens",
                    "cache_creation_input_tokens",
                )
            ),
            int(part["output_tokens"]),
        )
        for part in usage.get("iterations") or ()
    ]


def _is(model: str, name: str) -> bool:
    """The provider may answer with a dated name for the one that was asked."""
    return re.fullmatch(re.escape(name) + r"(-\d{8})?", model) is not None


def charge_of(spec: ModelSpec, reply: object, worst_usd: float) -> Charge:
    """What a reply cost, each attempt at its own model's price.

    Every attempt counts, also a declined one that may not be billed. Without usage,
    without the declined attempt's part of it, or with a model that is not in the
    plan, it is the whole reservation.
    """
    metadata = getattr(reply, "response_metadata", None) or {}
    answered = str(metadata.get("model_name") or spec.model)
    totals = getattr(reply, "usage_metadata", None) or {}
    sent = int(totals.get("input_tokens", 0))
    written = int(totals.get("output_tokens", 0))
    try:
        found = _attempts(metadata.get("usage") or {})
    except (KeyError, TypeError, ValueError):
        return Charge(worst_usd, answered, sent, written)
    if not found and totals:
        if not _is(answered, spec.model):
            # A fallback answered, so a declined attempt is missing from the usage.
            planned = spec.fallback is not None and _is(answered, spec.fallback.model)
            return Charge(worst_usd, answered, sent, written, planned)
        found = [Attempt(answered, sent, written)]
    prices = [spec, *([spec.fallback] if spec.fallback else [])]
    cost = 0.0
    for attempt in found:
        price = next((p for p in prices if _is(attempt.model, p.model)), None)
        if price is None:
            return Charge(worst_usd, attempt.model, sent, written, planned=False)
        cost += price.cost_usd(attempt.input_tokens, attempt.output_tokens)
        answered = price.model
    return Charge(cost if found else worst_usd, answered, sent, written)
