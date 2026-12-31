"""What an agent run may cost, for the run console (spec 008, paid-commands.md).

The console may not import the crawler, so ``run --plan-json`` prints the plan and the
console starts the run with the amount and the plan a person agreed to. Both are
checked again here, by the command that spends.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Mapping

from crawler.approval import pricing_fingerprint
from crawler.config import PricedModel, RunConfig

SEARCH_NOTE = "Search requests are limited by number and are not in the cost."
# What names a run or steers where it looks first, but not what it can spend.
_NOT_COVERED = {"run_id", "exams_first", "gaps", "approved_by", "approved_at"}


class FlagProblem(ValueError):
    """The console's flags only make sense together (exit 2)."""


def fingerprint(config: RunConfig) -> str:
    """Models, prices, limits and settings: any change needs a new approval."""
    covered = {
        "pricing": pricing_fingerprint(config),
        "settings": config.model_dump(mode="json", exclude=_NOT_COVERED),
    }
    return hashlib.sha256(json.dumps(covered, sort_keys=True).encode()).hexdigest()


def _row(role: str, model: PricedModel) -> dict[str, object]:
    return {
        "role": role,
        "model": model.model,
        "tier": None,
        "in_usd_per_mtok": model.price_in_usd_per_mtok,
        "out_usd_per_mtok": model.price_out_usd_per_mtok,
    }


def plan_json(config: RunConfig) -> str:
    """The expected cost is the run's own limit: nobody knows how far it will go."""
    agent, budget = config.agent_model, config.budget
    models = [_row("agent", agent)]
    if agent.fallback is not None:
        models.append(_row("agent_fallback", agent.fallback))
    models.append(_row("classifier", config.classifier_model))
    limits = {
        "max_cost_usd": budget.max_cost_usd,
        "max_queries": budget.max_queries,
        "max_iterations": budget.max_iterations,
    }
    plan = {
        "command": "crawler run",
        "expected_usd": budget.max_cost_usd,
        "unknown_cost_reason": None,
        "models": models,
        "limits": limits,
        "notes": [SEARCH_NOTE],
        "fingerprint": fingerprint(config),
    }
    return json.dumps(plan, indent=2)


def add_flags(run: argparse.ArgumentParser) -> None:
    run.add_argument(
        "--plan-json",
        action="store_true",
        help="print what the run may cost, as JSON, and do nothing else",
    )
    run.add_argument("--approved-usd", type=float, help="with --approval console")
    run.add_argument("--approved-plan", help="with --approval console")
    run.add_argument("--approved-by", help="with --approval console")


def check_flags(args: argparse.Namespace) -> None:
    needed = {
        "--approved-usd": args.approved_usd,
        "--approved-plan": args.approved_plan,
        "--approved-by": args.approved_by,
        "--run-id": args.run_id,
    }
    missing = [name for name, value in needed.items() if value is None]
    if args.approval == "console":
        if missing:
            raise FlagProblem(f"--approval console also needs {', '.join(missing)}")
        return
    if given := [name for name in needed if name not in (*missing, "--run-id")]:
        raise FlagProblem(f"{given[0]} needs --approval console")


def refusal(args: argparse.Namespace, config: RunConfig) -> tuple[str, str] | None:
    """A code and a sentence when the approval does not cover this run (exit 3)."""
    if args.approved_plan != fingerprint(config):
        return (
            "plan_changed",
            "the models, prices, limits or settings are not the approved ones",
        )
    # Written so that a value that is not a number is refused as well.
    if not config.budget.max_cost_usd <= args.approved_usd:
        return "over_approved", "the run's limit is above the approved amount"
    return None


def result_line(summary: Mapping[str, object]) -> str:
    """The run in one line, for the run console (spec 008, paid-commands.md)."""
    said = {
        "status": summary["status"],
        "limit": summary["stop_limit"] or "none",
        "proposals": summary["proposals"],
        "passed": summary["passed"],
        "queries": summary["queries_used"],
        "turns": summary["iterations_used"],
        "fallback_steps": summary["fallback_steps"],
        "cost_usd": f"{summary['cost_usd']:.4f}",
    }
    return "agent: " + " ".join(f"{name}={value}" for name, value in said.items())
