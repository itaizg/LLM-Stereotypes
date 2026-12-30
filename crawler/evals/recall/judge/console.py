"""How the run console plans and approves a judge run (spec 008, paid-commands.md).

The console may not import the crawler, so it asks for the plan as JSON, shows it, and
starts the run with the amount a person approved. The limit is kept here, by the
command that spends, and not only by the page that asked.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TypedDict

from crawler.contracts import domain_of
from crawler.evals.recall.cli import NotApproved, Precondition, UsageProblem
from crawler.evals.recall.judge.benchmark import (
    BenchmarkReport,
    select_stability,
    stability_per_label,
)
from crawler.evals.recall.judge.budget import (
    MAX_OUTPUT_TOKENS,
    MICRO,
    Budget,
    Planned,
    Price,
    Tier,
    expected_cost,
    load_prices,
    price_for,
    spent_so_far,
)
from crawler.evals.recall.judge.classify import (
    PROBE_PROMPT,
    Batch,
    ClassifierName,
    RunStore,
    instructions_fingerprint,
    make_batches,
)
from crawler.evals.recall.judge.items import (
    JudgedItem,
    LabelDefinitions,
    PageExcerpt,
    Scored,
    ScoredSet,
)
from crawler.evals.recall.judge.pages import PageCache

BOTH: tuple[ClassifierName, ...] = ("a", "b")
TRIAL_PER_LABEL = 10
TRIAL_NOTE = "a test run of a few items: its score means nothing and is never used"
RUN_ID = re.compile(r"(judge|trial)_\d{8}-\d{6}(-r\d{1,12})?")


@dataclass(frozen=True)
class JudgePlan:
    """What a run would send, at which prices, and what that should cost."""

    models: tuple[tuple[ClassifierName, str, Tier, Price | None], ...]
    expected: int | None  # micro-dollars; None when a price is missing
    limits: Mapping[str, int | float]
    notes: tuple[str, ...]
    fingerprint: str

    @property
    def unknown(self) -> str | None:
        missing = [model for _, model, _, price in self.models if price is None]
        if not missing:
            return None
        return f"no price for {' and '.join(missing)} in prices.yaml"

    def prices(self) -> dict[str, Price]:
        return {name: price for name, _, _, price in self.models if price is not None}

    def as_json(self) -> str:
        expected = None if self.expected is None else self.expected / MICRO
        payload = {
            "command": "crawler eval judge benchmark",
            "expected_usd": expected,
            "unknown_cost_reason": self.unknown,
            "models": _model_rows(self.models),
            "limits": dict(self.limits),
            "notes": list(self.notes),
            "fingerprint": self.fingerprint,
        }
        return json.dumps(payload, indent=2)


def _model_rows(
    models: Sequence[tuple[ClassifierName, str, Tier, Price | None]],
) -> list[dict[str, object]]:
    return [
        {
            "role": f"judge_{name}",
            "model": model,
            "tier": tier,
            "in_usd_per_mtok": price.in_usd_per_mtok if price else None,
            "out_usd_per_mtok": price.out_usd_per_mtok if price else None,
        }
        for name, model, tier, price in models
    ]


def make_plan(
    args: argparse.Namespace,
    batches: Mapping[ClassifierName, Sequence[Batch]],
    settings: Mapping[str, object],
    store: RunStore,
    notes: Sequence[str],
    now: datetime,
) -> JudgePlan:
    """``batches`` holds what is still to send, so a resume counts only that."""
    listed = load_prices()
    chosen: tuple[tuple[ClassifierName, str, Tier], ...] = (
        ("a", args.model_a, args.service_tier_a or "standard"),
        ("b", args.model_b, "standard"),
    )
    models = tuple(
        (name, model, tier, price_for(listed, name, model, tier, now.date()))
        for name, model, tier in chosen
    )
    planned = [
        Planned(name, batch.tokens_est, len(batch.prompt.encode("utf-8")))
        for name in BOTH
        for batch in batches[name]
    ]
    # Each classifier that still has work gets one test request first.
    size = len(PROBE_PROMPT.encode("utf-8"))
    planned += [Planned(name, size, size) for name in BOTH if batches[name]]
    prices: dict[str, Price] = {
        name: price for name, _, _, price in models if price is not None
    }
    expected = expected_cost(planned, prices) if len(prices) == len(models) else None
    limits = {
        "max_output_tokens_per_request": MAX_OUTPUT_TOKENS,
        "batch_items": args.batch_items,
        "batch_tokens": args.batch_tokens,
    }
    settled, open_ = spent_so_far(store.load_spend())
    said = list(notes)
    if settled or open_:
        said.append(
            f"This run has already cost at most ${(settled + open_) / MICRO:.2f}. "
            "That is not part of the amount above."
        )
    covered = {
        "models": _model_rows(models),
        "limits": limits,
        "settings": dict(settings),
        "resume": bool(args.resume),
    }
    digest = hashlib.sha256(json.dumps(covered, sort_keys=True).encode()).hexdigest()
    return JudgePlan(models, expected, limits, tuple(said), digest)


def check_flags(args: argparse.Namespace) -> None:
    """The console's flags only make sense together."""
    needed = {
        "--approved-usd": args.approved_usd,
        "--approved-plan": args.approved_plan,
        "--approved-by": args.approved_by,
    }
    given = [name for name, value in needed.items() if value is not None]
    if args.approval == "console" and len(given) < len(needed):
        missing = ", ".join(name for name in needed if name not in given)
        raise UsageProblem(f"--approval console also needs {missing}")
    if args.approval != "console" and given:
        raise UsageProblem(f"{given[0]} needs --approval console")
    if args.run_id is not None:
        if args.resume:
            raise UsageProblem("--run-id is for a new run; --resume names its own")
        match = RUN_ID.fullmatch(args.run_id)
        if not match or (match[1] == "trial") != args.trial:
            raise UsageProblem("--run-id must look like judge_20261229-130000")


def approved_budget(
    args: argparse.Namespace, plan: JudgePlan, store: RunStore
) -> Budget:
    """The limit a person approved in the console, or a refusal; nothing was sent."""
    if plan.unknown:
        raise Precondition(f"{plan.unknown}; nothing was sent")
    if args.approved_plan != plan.fingerprint:
        raise NotApproved(
            "the models, prices, limits or settings are not the approved ones; "
            "nothing was sent"
        )
    return Budget(
        approved=int(args.approved_usd * MICRO),
        prices=plan.prices(),
        write=store.append_spend,
    )


def with_pages(items: list[JudgedItem], cache: PageCache) -> list[JudgedItem]:
    """Items carrying their cached page, or a full-size placeholder for the estimate."""
    filled = []
    for item in items:
        page = cache.get(item.url)
        if page is None:
            page = PageExcerpt(
                url=item.url,
                fetched_at=datetime(2000, 1, 1, tzinfo=UTC),
                status="read",
                kind="web_page",
                text="x" * cache.excerpt_chars,
            )
        filled.append(item.model_copy(update={"page": page}))
    return filled


class BatchOptions(TypedDict):
    max_tokens: int
    max_items: int
    excerpt_chars: int


def batch_options(args: argparse.Namespace) -> BatchOptions:
    return {
        "max_tokens": args.batch_tokens,
        "max_items": args.batch_items,
        "excerpt_chars": args.excerpt_chars,
    }


def batches_left(
    items: list[JudgedItem],
    definitions: LabelDefinitions,
    cache: PageCache,
    args: argparse.Namespace,
    rows: list[Scored],
    store: RunStore,
) -> dict[ClassifierName, list[Batch]]:
    """What each classifier still has to be sent, both passes, for the cost estimate."""
    chosen = set(select_stability(rows, stability_per_label(args.stability_items)))
    filled = with_pages(items, cache)
    again = [i for i in filled if i.key in chosen]
    names: tuple[ClassifierName, ...] = ("a", "b")
    left: dict[ClassifierName, list[Batch]] = {}
    for name in names:
        done = store.answered(name, 1), store.answered(name, 2)
        left[name] = make_batches(
            [i for i in filled if i.key not in done[0]],
            definitions,
            **batch_options(args),
        ) + make_batches(
            [i for i in again if i.key not in done[1]],
            definitions,
            pass_no=2,
            **batch_options(args),
        )
    return left


def trial_of(scored: ScoredSet) -> ScoredSet:
    """The same few items of each label every time, so two test runs compare."""
    chosen = set(select_stability(scored.rows, TRIAL_PER_LABEL))
    return dataclasses.replace(
        scored, rows=[r for r in scored.rows if r.item.key in chosen]
    )


def result_line(report: BenchmarkReport, *, trial: bool) -> str:
    """The run in one line, for the run console (spec 008, paid-commands.md)."""
    target = "test" if trial else "met" if report.passed else "missed"
    scores = report.per_classifier.values()
    silent = sum(sum(score_.no_verdict.values()) for score_ in scores)
    cost = "" if report.cost_usd is None else f" cost_usd={report.cost_usd:.4f}"
    return (
        f"judges: scored={report.items.total} no_verdict={silent} target={target}{cost}"
    )


def console_plan(
    args: argparse.Namespace,
    scored: ScoredSet,
    definitions: LabelDefinitions,
    cache: PageCache,
    store: RunStore,
    pending: list[str],
    now: datetime,
    settings: Mapping[str, object],
) -> JudgePlan:
    rows = scored.rows
    left = batches_left([r.item for r in rows], definitions, cache, args, rows, store)
    hosts = len({domain_of(u) for u in pending})
    notes = [
        f"{len(rows)} items, {sum(map(len, left.values()))} requests to send.",
        f"Reads {len(pending)} pages from {hosts} sites first.",
    ]
    if args.trial:
        notes.append(TRIAL_NOTE[0].upper() + TRIAL_NOTE[1:] + ".")
    covered = {**settings, "instructions": instructions_fingerprint(definitions)}
    return make_plan(args, left, covered, store, notes, now)
