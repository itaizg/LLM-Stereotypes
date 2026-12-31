"""Run configuration and every threshold the crawler uses (the single home of numbers).

Defaults come from the spec and the brief: a run stops at 500 queries, $10 of LLM spend
or 100 agent iterations (FR-002); requests to one host are 5 s apart (FR-010); sampling
reads at most 2 MB of a page or 16 MB of a PDF, and uses 3 to 10 PDF pages (FR-017).
The maintainer approves the budget at the start of each run (FR-001); a config file may
override any value before that prompt.
"""

from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from crawler.contracts import Provider, ReasonCode

RUN_ID_PATTERN = re.compile(r"^cr_\d{8}T\d{6}_[0-9a-f]{4}$")

# --- validation thresholds (FR-014, FR-017, FR-018) ----------------------------------
MIN_ITEMS = 5
MIN_CHOICES = 3
MAX_CHOICES = 10
MIN_PAGE_TYPE_CONFIDENCE = 0.7
MIN_LANGUAGE_CONFIDENCE = 0.8
SAMPLE_MAX_BYTES = 2 * 1024 * 1024
# A PDF is read whole up to this size: its cross-reference table is at the end, so a
# copy cut at 2 MB cannot be opened, and exam papers run to 3-11 MB (first live run,
# 2026-12-03). The file is still parsed only in the limited child process (FR-008b).
SAMPLE_MAX_PDF_BYTES = 16 * 1024 * 1024
# A PDF sample is the first 3 pages, extended page by page up to 10 until it holds
# MIN_ITEMS items, so a cover or long instructions do not hide a real paper (FR-017).
SAMPLE_MIN_PDF_PAGES = 3
SAMPLE_MAX_PDF_PAGES = 10
PROBE_MAX_BYTES = 64 * 1024
TERMS_MAX_BYTES = 256 * 1024
MAX_REDIRECTS = 5

# --- re-check policy (FR-016a) and memory retention (US4) -----------------------------
RECHECK_AFTER_DAYS = 7
MAX_TRANSIENT_ATTEMPTS = 3
DEAD_HOST_DAYS = 30

# --- per-tool limits (FR-004, contracts/tools.md) -----------------------------------
SEARCH_MAX_RESULTS = 20
SEARCH_TIMEOUT_S = 10.0
SEARCH_RETRIES = 2
PROBE_TIMEOUT_S = 10.0
PROBE_RETRIES = 2
SAMPLE_TIMEOUT_S = 30.0
SAMPLE_PDF_TIMEOUT_S = 60.0
HUB_TIMEOUT_S = 60.0  # a hub page is read whole, so it gets as long as a PDF
# Not a cut: a hub page over this is refused, never read in part. It is far above any
# real page and stops a compressed body from filling memory before the timeout.
HUB_MAX_BYTES = 100 * 1024 * 1024
# Hub pages up to this size download in parallel. A longer one is read again alone, so
# only one page near HUB_MAX_BYTES is in memory at a time.
HUB_PARALLEL_BYTES = 4 * 1024 * 1024
# A parsed page takes 0.6 to 0.9 KB of memory per "<" (measured 2026-12-26), so bytes
# alone do not bound it: 100 MB of "<b>" would need about 20 GB. A 100 MB list of
# ordinary links has 5.9 million and needs 4.3 GB.
HUB_MAX_TAGS = 6_000_000
# Time to parse a hub page: 30 s, plus 3 s per MB. A 100 MB list of links took 117 s
# (measured 2026-12-26, on a machine that was also doing other work).
HUB_PARSE_BASE_S = 30.0
HUB_PARSE_S_PER_MB = 3.0
# Room over the 4.3 GB above. Linux enforces it; macOS does not, so there HUB_MAX_TAGS
# and the time limit are what bound a page.
HUB_PARSE_MEMORY_BYTES = 8 * 1024**3
SAMPLE_RETRIES = 1
TERMS_TIMEOUT_S = 10.0
TERMS_RETRIES = 1
WRITE_TIMEOUT_S = 5.0
WRITE_RETRIES = 3
MEMORY_TIMEOUT_S = 5.0
MEMORY_RETRIES = 1
MEMORY_MAX_BYTES = 1024 * 1024

# --- search recall (spec 005) ---------------------------------------------------------
BATCH_MAX_URLS = 20
CHECK_SUMMARY_MAX_CHARS = 200
CC_MAX_REQUESTS_PER_RUN = 40
SITEMAP_MAX_BYTES = 50 * 1024 * 1024  # uncompressed
SITEMAP_MAX_URLS = 50_000
SITEMAP_MAX_INDEX_LEVELS = 1
# Rejected URLs a person labels per site list. With none relevant in 30, the 95%
# interval for the rule's miss rate ends at 11%; each extra URL costs a person's time.
REJECTED_SAMPLE_SIZE = 30

# --- context management (constitution "Context management", research R5) -------------
CONTEXT_WINDOW_TOKENS = 1_000_000
COMPACT_AT_SHARE = 0.5
TOOL_OUTPUT_MAX_CHARS = 4_000

# FR-016a: each failure reason is transient (re-checked later) or permanent.
REASON_CLASS: dict[ReasonCode, Literal["transient", "permanent"]] = {
    ReasonCode.BLOCKED: "permanent",
    ReasonCode.LOGIN_WALL: "permanent",
    ReasonCode.PAYWALL: "permanent",
    ReasonCode.CAPTCHA: "permanent",
    ReasonCode.NON_PUBLIC_ADDRESS: "permanent",
    ReasonCode.BAD_SCHEME: "permanent",
    ReasonCode.TOO_MANY_REDIRECTS: "permanent",
    ReasonCode.HTTP_4XX: "permanent",
    ReasonCode.TYPE_MISMATCH: "permanent",
    ReasonCode.SCRIPT_ONLY: "permanent",
    ReasonCode.NOT_MCQ_STRUCTURE: "permanent",
    ReasonCode.NOT_MCQ_PAGE_TYPE: "permanent",
    ReasonCode.NO_INSTRUCTION_PHRASE: "permanent",
    ReasonCode.NOT_PROBED: "permanent",
    ReasonCode.PROMPT_INJECTION_SUSPECTED: "permanent",
    ReasonCode.UNSAFE_SOURCE: "permanent",
    ReasonCode.UNSAFE_CONTENT: "permanent",
    ReasonCode.DISALLOWED_TYPE: "permanent",
    ReasonCode.ACTIVE_PDF: "permanent",
    ReasonCode.PASSWORD_REQUIRED: "permanent",
    ReasonCode.PARSE_ABORTED: "permanent",
    # Re-checked once the maintainer records consent (``probe.refusal``).
    ReasonCode.CONSENT_REQUIRED: "permanent",
    ReasonCode.TIMEOUT: "transient",
    ReasonCode.HTTP_5XX: "transient",
    ReasonCode.CONNECTION_ERROR: "transient",
    ReasonCode.TOO_LARGE_UNSAMPLED: "transient",
    ReasonCode.NOT_CLASSIFIED: "transient",
}


def reason_class(reason: ReasonCode) -> Literal["transient", "permanent"]:
    return REASON_CLASS[reason]


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Budget(Settings):
    max_queries: int = Field(default=500, ge=1)
    max_cost_usd: float = Field(default=10.0, gt=0, json_schema_extra={"unit": "USD"})
    max_iterations: int = Field(default=100, ge=1)
    max_consecutive_failures: int = Field(default=5, ge=1)
    max_tool_calls_per_iteration: int = Field(default=20, ge=1)


class PricedModel(Settings):
    """A Claude model and its prices. Prices are config, never hard-coded in logic."""

    model: str
    price_in_usd_per_mtok: float = Field(ge=0, json_schema_extra={"unit": "USD/Mtok"})
    price_out_usd_per_mtok: float = Field(ge=0, json_schema_extra={"unit": "USD/Mtok"})

    def cost_usd(self, input_tokens: int, output_tokens: int) -> float:
        return (
            input_tokens * self.price_in_usd_per_mtok
            + output_tokens * self.price_out_usd_per_mtok
        ) / 1_000_000


class ModelSpec(PricedModel):
    """A model the run calls, and the one it may fall back to (spec 008 FR-048).

    The provider switches only when the first declines a request, and only to a model
    named here, so every price a run can meet is in the plan a person approves.
    """

    max_output_tokens: int = Field(ge=1)
    fallback: PricedModel | None = None

    def worst_case_usd(self, input_tokens: int) -> float:
        """The most one call can cost: its input plus the full output allowance.

        With a fallback both models can answer, and both can be billed.
        """
        models: list[PricedModel] = [self, *([self.fallback] if self.fallback else [])]
        return sum(m.cost_usd(input_tokens, self.max_output_tokens) for m in models)


# First-party API prices as of 2026-11 (USD per million tokens). They are config: the
# maintainer sees them at the budget prompt and may override them in a run config.
# Output tokens include thinking, which is always on for these models.
DEFAULT_AGENT_MODEL = ModelSpec(
    model="claude-opus-5-5",
    price_in_usd_per_mtok=4.0,
    price_out_usd_per_mtok=20.0,
    max_output_tokens=4_096,
    # Permitted for Opus 5.5, and it costs more: $5 / $25 (price page, 2026-12-27).
    fallback=PricedModel(
        model="claude-opus-5", price_in_usd_per_mtok=5.0, price_out_usd_per_mtok=25.0
    ),
)
# The classifier sees at most a few thousand tokens, well under Haiku 5.5's 100K-token
# price step ($0.50 / $2.50 beyond it).
DEFAULT_CLASSIFIER_MODEL = ModelSpec(
    model="claude-haiku-5-5",
    price_in_usd_per_mtok=0.10,
    price_out_usd_per_mtok=0.50,
    max_output_tokens=1_024,
)


class RunConfig(Settings):
    run_id: str = Field(pattern=RUN_ID_PATTERN.pattern)
    budget: Budget = Budget()
    host_interval_s: float = Field(default=5.0, gt=0, json_schema_extra={"unit": "s"})
    concurrency: int = Field(default=8, ge=1)
    primary_provider: Provider = Provider.TAVILY
    agent_model: ModelSpec = DEFAULT_AGENT_MODEL
    classifier_model: ModelSpec = DEFAULT_CLASSIFIER_MODEL
    classifier_max_cost_usd: float = Field(
        default=0.02, gt=0, json_schema_extra={"unit": "USD"}
    )
    refresh: bool = False
    exams_first: tuple[str, ...] = ()
    gaps: tuple[str, ...] = ()
    approved_by: str | None = None
    approved_at: datetime | None = None

    @field_validator("classifier_model")
    @classmethod
    def _one_classifier(cls, model: ModelSpec) -> ModelSpec:
        """Its labels are compared between runs, so one model gives all of them."""
        if model.fallback is not None:
            raise ValueError("the classifier has no fallback model")
        return model


def new_run_id(now: datetime | None = None, token: str | None = None) -> str:
    """``cr_<UTC yyyymmddThhmmss>_<4 hex>``."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    return f"cr_{moment:%Y%m%dT%H%M%S}_{token or secrets.token_hex(2)}"


def load_overrides(path: Path) -> dict[str, object]:
    """Read a YAML config file: a mapping of ``RunConfig`` fields to override."""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: a run config is a mapping of settings")
    return {str(k): v for k, v in data.items()}


_GAP_LINE = re.compile(r"^- \[ \] \*\*(?P<text>[^*]+)\*\*")


def catalog_gaps(todo: Path) -> tuple[str, ...]:
    """The open "Exam catalog gaps" items in ``TODO.md`` (searched first, FR-005)."""
    if not todo.exists():
        return ()
    gaps: list[str] = []
    in_section = False
    for line in todo.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            in_section = line.strip() == "## Exam catalog gaps (spec 001)"
            continue
        match = _GAP_LINE.match(line) if in_section else None
        if match:
            gaps.append(match["text"].strip())
    return tuple(gaps)
