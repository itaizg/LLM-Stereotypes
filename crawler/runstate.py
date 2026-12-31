"""The run's shared state and the services the tools use.

``RunState`` is the run's compact worklist (research R1): budgets, what each tool found
for each URL in this run, failure counters and the stop reason. The tools read and write
it; the LLM never sees it directly. Gates read it: ``sample_content`` needs this run's
passing probe, and ``write_proposal`` takes every check result from here, never from
the model (research R4).

Budgets are *reserved* under one lock before a paid or counted call starts, and the
unused part is released after it, so concurrent tool calls in one iteration can never
take the run past its limits (FR-002, contracts/tools.md "Budget reservation").
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol, TypeVar

import httpx

from crawler.config import Budget, RunConfig
from crawler.consent import Consent, load_consent
from crawler.contracts import (
    ProbeResult,
    Provider,
    SampleResult,
    StopLimit,
    TermsResult,
    TicketInput,
)
from crawler.guard import Safety, SeenUrls, load_safety
from crawler.lexicon import Lexicon
from crawler.memory import CrawlerMemory, NullMemory
from crawler.netsafe import SafeClient
from crawler.tracing import Tracing
from pipeline.progress import Log
from pipeline.store import Store

T = TypeVar("T")


class Database:
    """One session, used from worker threads one call at a time."""

    def __init__(self, db: Store) -> None:
        self._db = db
        self._lock = asyncio.Lock()

    async def call(self, fn: Callable[[Store], T]) -> T:
        async with self._lock:
            return await asyncio.to_thread(fn, self._db)


@dataclass(frozen=True)
class Sampled:
    """A sample's result plus what the stated-exam guard needs, kept in memory only.

    ``folded_text`` is never stored, traced or returned to the model (FR-020): it lives
    for the run so ``write_proposal`` can check that a stated exam name appears on the
    page.
    """

    result: SampleResult
    observed_at: datetime | None
    folded_text: str


@dataclass(frozen=True)
class Classification:
    site_type: str | None
    site_type_confidence: float
    page_type: str | None
    page_type_confidence: float
    topic: str | None
    topic_confidence: float
    input_tokens: int
    output_tokens: int
    safety: str = "safe"
    safety_confidence: float = 0.0


class Classifier(Protocol):
    """Site, page and topic labels for a de-tagged sample (research R2, R12)."""

    async def classify(self, title: str, url: str, text: str) -> Classification: ...


class LanguageDetector(Protocol):
    def detect(self, text: str) -> tuple[str, float]: ...


@dataclass
class ProviderSwitch:
    at: str
    from_: Provider
    to: Provider
    reason: str

    def as_json(self) -> dict[str, str]:
        return {"at": self.at, "from": self.from_, "to": self.to, "reason": self.reason}


@dataclass
class RunState:
    config: RunConfig
    memory: CrawlerMemory = field(default_factory=NullMemory)
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    log: Log = field(default=logging.getLogger("crawler.run"))
    approved_usd: float | None = None  # what a person agreed to, when above the limit
    fallback_steps: int = 0
    queries_used: int = 0
    iterations_used: int = 0
    cost_usd: float = 0.0
    reserved_usd: float = 0.0
    stop_limit: StopLimit | None = None
    escalated_tool: str | None = None
    provider: Provider | None = None
    providers_down: set[Provider] = field(default_factory=set)
    provider_switches: list[ProviderSwitch] = field(default_factory=list)
    found: dict[str, TicketInput] = field(default_factory=dict)
    seen: SeenUrls = field(default_factory=SeenUrls)
    suspect: set[str] = field(default_factory=set)
    severe: set[str] = field(default_factory=set)
    probes: dict[str, ProbeResult] = field(default_factory=dict)
    samples: dict[str, Sampled] = field(default_factory=dict)
    terms: dict[str, TermsResult] = field(default_factory=dict)
    answer_key_domains: set[str] = field(default_factory=set)
    # Answer-key files sampled this run, by URL, mapped to their filename tokens with
    # the key words taken out ("2027-suneung-korean_answer.pdf" -> 2027 suneung korean),
    # so a paper named by those tokens can point at its key (sample.sibling_key).
    answer_key_files: dict[str, tuple[str, ...]] = field(default_factory=dict)
    written: dict[str, tuple[str, int, str]] = field(default_factory=dict)
    outcomes: dict[str, str] = field(default_factory=dict)
    started: set[str] = field(default_factory=set)
    failures: dict[str, int] = field(default_factory=dict)
    queries_tried: set[str] = field(default_factory=set)
    dead_hosts: set[str] = field(default_factory=set)
    task_queries: list[str] = field(default_factory=list)
    skips: list[str] = field(default_factory=list)
    tasks_started: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def __post_init__(self) -> None:
        if self.provider is None:
            self.provider = self.config.primary_provider

    # --- budgets ------------------------------------------------------------------

    @property
    def budget(self) -> Budget:
        return self.config.budget

    @property
    def turns_spent(self) -> bool:
        return self.iterations_used >= self.budget.max_iterations

    def usage(self) -> str:
        """What the run has used of each limit, for the summary the agent reads."""
        budget = self.budget
        return (
            f"{self.queries_used}/{budget.max_queries} searches, "
            f"${self.cost_usd:.2f}/${budget.max_cost_usd:.2f} spent, "
            f"{self.iterations_used}/{budget.max_iterations} turns"
        )

    async def reserve_query(self) -> bool:
        async with self.lock:
            if self.queries_used >= self.budget.max_queries:
                self.stop_limit = self.stop_limit or StopLimit.QUERIES
                return False
            self.queries_used += 1
            return True

    async def reserve_cost(self, amount_usd: float) -> bool:
        """Hold ``amount_usd`` against the cost cap, or refuse and stop the run."""
        async with self.lock:
            committed = self.cost_usd + self.reserved_usd
            if committed + amount_usd > self.budget.max_cost_usd:
                self.stop_limit = self.stop_limit or StopLimit.COST
                return False
            self.reserved_usd += amount_usd
            self._say_cost()
            return True

    async def settle_cost(self, reserved_usd: float, actual_usd: float) -> None:
        """Release a reservation and charge what the call actually cost."""
        async with self.lock:
            self.reserved_usd = max(0.0, self.reserved_usd - reserved_usd)
            self.cost_usd += actual_usd
            self._say_cost()

    def _say_cost(self) -> None:
        """The run console reads this line (spec 008, contracts/stage-output.md)."""
        self.log.info(
            "cost: spent_usd=%.6f reserved_usd=%.6f approved_usd=%.6f",
            self.cost_usd,
            self.reserved_usd,
            self.approved_usd or self.budget.max_cost_usd,
        )

    # --- run outcome --------------------------------------------------------------

    def record_failure(self, name: str) -> bool:
        """Count one more failure in a row of ``name``; true once it must escalate."""
        self.failures[name] = self.failures.get(name, 0) + 1
        return self.failures[name] >= self.budget.max_consecutive_failures

    def record_success(self, name: str) -> None:
        self.failures[name] = 0

    @property
    def completeness(self) -> float:
        """The share of URLs this run started work on that got a proposal."""
        if not self.started:
            return 1.0
        done = sum(1 for url in self.started if url in self.written)
        return round(done / len(self.started), 3)

    @property
    def stopped(self) -> bool:
        return self.stop_limit is not None or self.escalated_tool is not None


@dataclass(frozen=True)
class Services:
    """What the tools reach outside the run: network, search, models, store, trace."""

    safe: SafeClient
    lexicon: Lexicon
    tracing: Tracing
    db: Database
    search_client: httpx.AsyncClient
    search_keys: dict[Provider, str]
    classifier: Classifier
    detector: LanguageDetector
    safety: Safety = field(default_factory=load_safety)
    consent: Consent = field(default_factory=load_consent)
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep  # between retries

    async def in_store(self, fn: Callable[[Store], T]) -> T:
        """Run ``fn`` on the store; tools ask for this, not for the session itself."""
        return await self.db.call(fn)
