"""What a judge run costs, and the limit it may not pass (spec 008, research R9, R10).

Why reserve before asking: a request is billed after it was sent, so a run that only
added up past costs would pass its limit with the last request. The most a request can
cost is set aside first, and the real cost replaces it when the answer arrives. Each
step is written to the run's folder, so a request that was cut off still counts.

Money is counted in micro-dollars, as whole numbers: a price per million tokens times
the tokens is exactly that.
"""

from __future__ import annotations

import logging
import math
import secrets
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

import yaml
from pydantic import Field, ValidationError, model_validator

from crawler.contracts import Contract
from crawler.evals.recall.recordings import RecordingError

log = logging.getLogger("crawler.evals")

PRICES_PATH = Path(__file__).with_name("prices.yaml")
MICRO = 1_000_000
# The most one reply may hold, sent with every request. The largest of the first full
# run was 1,984 tokens, so only a runaway answer meets it.
MAX_OUTPUT_TOKENS = 32_768
# The estimate's margins (research R10): on that run, real input was 0.81 of the
# estimate, and one request 1.52 times its own.
INPUT_MARGIN = 1.25
EXPECTED_OUTPUT_TOKENS = 8_000
# What the provider wraps around a prompt (roles, separators), generously.
WRAPPER_TOKENS = 100

Tier = Literal["standard", "priority"]


class BudgetReached(Exception):
    """The next request could pass the approved amount, so it was not sent."""


class Price(Contract):
    classifier: Literal["a", "b"]
    model: str = Field(pattern=r"^[a-z0-9][a-z0-9.\-]{0,63}$")
    tier: Tier
    in_usd_per_mtok: float = Field(gt=0, allow_inf_nan=False)
    out_usd_per_mtok: float = Field(gt=0, allow_inf_nan=False)
    source: str = Field(pattern=r"^https://")
    checked: date
    since: date = Field(default=date.min, alias="from")
    until: date = date.max

    @model_validator(mode="after")
    def _in_order(self) -> Price:
        if self.since > self.until:
            raise ValueError("`from` is after `until`")
        return self

    def cost(self, tokens_in: float, tokens_out: float) -> int:
        """Micro-dollars, rounded up."""
        exact = tokens_in * self.in_usd_per_mtok + tokens_out * self.out_usd_per_mtok
        return math.ceil(round(exact, 6))

    def most(self, prompt_bytes: int) -> int:
        """The most one request can cost: no token is shorter than a byte."""
        return self.cost(prompt_bytes + WRAPPER_TOKENS, MAX_OUTPUT_TOKENS)

    def holds_on(self, day: date) -> bool:
        return self.since <= day <= self.until


def load_prices(path: Path = PRICES_PATH) -> tuple[Price, ...]:
    try:
        rows = yaml.safe_load(path.read_text(encoding="utf-8"))
        prices = tuple(Price.model_validate(row) for row in rows or [])
    except (OSError, TypeError, yaml.YAMLError, ValidationError) as error:
        raise RecordingError(f"{path.name} cannot be read: {error}") from None
    for index, one in enumerate(prices):
        for other in prices[index + 1 :]:
            same = (one.model, one.tier) == (other.model, other.tier)
            if same and one.since <= other.until and other.since <= one.until:
                raise RecordingError(
                    f"{path.name}: two prices for {one.model} ({one.tier}) at one time"
                )
    return prices


def price_for(
    prices: Iterable[Price], classifier: str, model: str, tier: Tier, day: date
) -> Price | None:
    """The highest price that holds on ``day`` or the next: a run may pass midnight."""
    days = (day, day + timedelta(days=1))
    found = [
        p
        for p in prices
        if (p.classifier, p.model, p.tier) == (classifier, model, tier)
        and any(p.holds_on(d) for d in days)
    ]
    # Missing on one of the days means the cost is not known for the whole run.
    if not all(any(p.holds_on(d) for p in found) for d in days):
        return None
    return max(found, key=lambda p: (p.out_usd_per_mtok, p.in_usd_per_mtok))


def priced_models(prices: Iterable[Price], day: date) -> dict[str, list[str]]:
    """The models each classifier can be today, at the standard tier."""
    listed = tuple(prices)
    return {
        name: sorted(
            {
                p.model
                for p in listed
                if price_for(listed, name, p.model, "standard", day) is not None
            }
        )
        for name in ("a", "b")
    }


@dataclass(frozen=True)
class Planned:
    """One request a run will make: what the estimate needs to know of it."""

    classifier: str
    tokens_est: int
    prompt_bytes: int


def expected_cost(planned: Sequence[Planned], prices: Mapping[str, Price]) -> int:
    """What the requests should cost, plus room for the last ones to start.

    A request reserves far more output than it is expected to use. Without the room, a
    run approved for exactly its expected cost could not send its last requests.
    """
    total = sum(
        prices[p.classifier].cost(p.tokens_est * INPUT_MARGIN, EXPECTED_OUTPUT_TOKENS)
        for p in planned
    )
    for name in {p.classifier for p in planned}:
        largest = max(p.prompt_bytes for p in planned if p.classifier == name)
        total += prices[name].most(largest)
    return total


class SpendRecord(Contract):
    """One line of ``spend.jsonl``."""

    hold: str
    classifier: str
    event: Literal["reserved", "settled"]
    micro_usd: int


def spent_so_far(records: Iterable[SpendRecord]) -> tuple[int, int]:
    """``(settled, never settled)``: a request that was cut off may have been billed."""
    reserved: dict[str, int] = {}
    settled = 0
    for record in records:
        if record.event == "reserved":
            reserved[record.hold] = record.micro_usd
        else:
            reserved.pop(record.hold, None)
            settled += record.micro_usd
    return settled, sum(reserved.values())


@dataclass
class Budget:
    """The approved amount of one start or resume, shared by both classifiers.

    ``reserve`` checks and takes the money with no ``await`` in between, so the two
    cannot both take the same dollar.
    """

    approved: int
    prices: Mapping[str, Price]
    write: Callable[[SpendRecord], None]
    spent: int = 0
    reached: bool = False
    overcharged: bool = False
    _open: dict[str, tuple[str, int]] = field(default_factory=dict)

    @property
    def reserved(self) -> int:
        return sum(amount for _, amount in self._open.values())

    def reserve(self, classifier: str, prompt: str) -> str:
        """Set aside the most this request can cost, or refuse to send it."""
        most = self.prices[classifier].most(len(prompt.encode("utf-8")))
        if self.overcharged:
            self.reached = True
            raise BudgetReached(
                "a request cost more than the most it should have, so the limit of the "
                "next one cannot be trusted; check prices.yaml and the provider's bill"
            )
        if self.spent + self.reserved + most > self.approved:
            self.reached = True
            raise BudgetReached(
                f"the next request could cost ${most / MICRO:.4f}, more than is left "
                f"of the approved ${self.approved / MICRO:.4f}"
            )
        hold = secrets.token_hex(8)
        self.write(
            SpendRecord(
                hold=hold, classifier=classifier, event="reserved", micro_usd=most
            )
        )
        self._open[hold] = (classifier, most)
        self._say()
        return hold

    def settle(self, hold: str, tokens: tuple[int, int] | None) -> None:
        """Replace the reservation by ``(tokens in, out)``; ``None``: all of it."""
        classifier, most = self._open.pop(hold)
        cost = most if tokens is None else self.prices[classifier].cost(*tokens)
        if cost > most:
            # The provider passed its own output limit: nothing more is sent.
            self.overcharged = True
            log.warning(
                "judge %s: a request cost $%.4f, above its limit of $%.4f",
                classifier, cost / MICRO, most / MICRO,
            )  # fmt: skip
        self.spent += cost
        self.write(
            SpendRecord(
                hold=hold, classifier=classifier, event="settled", micro_usd=cost
            )
        )
        self._say()

    def _say(self) -> None:
        # The run console reads this line (contracts/stage-output.md).
        log.info(
            "cost: spent_usd=%.6f reserved_usd=%.6f approved_usd=%.6f",
            self.spent / MICRO, self.reserved / MICRO, self.approved / MICRO,
        )  # fmt: skip
