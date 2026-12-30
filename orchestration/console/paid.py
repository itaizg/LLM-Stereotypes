"""Judge runs: what one may cost, who agreed to it, and the commands it runs.

Three places keep to the approved amount: nothing joins the queue without an approval,
the plan is made again just before the start, and the command itself refuses another
plan and stops before the amount is passed (spec 008, FR-038 to FR-047).
"""

from __future__ import annotations

import logging
import math
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from orchestration.console import kinds
from orchestration.console.output import MICRO
from orchestration.console.process import PROJECT_ROOT, Clock, stamp
from orchestration.console.store import Approval, Run, Store

log = logging.getLogger(__name__)

RESULTS = Path("results/crawler/evals/judge")  # the judges' own, fixed folder
DEFAULT_ALLOWANCE_USD = 10
HIGHEST_USD = 9_999
APPROVAL_LASTS = timedelta(days=30)
RESUMABLE = ("failed", "cancelled", "interrupted")
# A model name becomes an argument of a command: never anything that reads as an option.
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_RUN_FOLDER = re.compile(r"(?:judge|trial)_\d{8}-\d{6}-r\d{1,12}")


class Refused(Exception):
    """A start that must not happen; its message is shown to the maintainer."""


class BadPlan(Exception):
    """The command printed something that is not a plan."""


class Ask(Protocol):
    """Runs one free ``crawler eval judge`` command and returns its JSON."""

    def __call__(self, name: str, *flags: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class Plan:
    expected: int | None  # micro-dollars, rounded up; None when a price is missing
    fingerprint: str
    shown: Mapping[str, object]


@dataclass(frozen=True)
class Asked:
    """What the page sent with a start: the plan it showed, and the answer."""

    allowance: int
    fingerprint: str
    expected: int | None
    approve: bool


class NeedsApproval(Exception):
    """Nothing was saved or started; the page must show ``plan`` and ask."""

    def __init__(self, message: str, plan: Plan) -> None:
        super().__init__(message)
        self.plan = plan


def to_micro(value: object, what: str = "the allowance") -> int:
    """An amount in dollars as micro-dollars; anything else is refused (FR-038)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise Refused(f"{what} must be an amount in dollars")
    if not math.isfinite(value) or not 0 <= value <= HIGHEST_USD:
        raise Refused(f"{what} must be from $0 to ${HIGHEST_USD:,}")
    return math.ceil(round(value * MICRO, 3))


def in_dollars(micro: int) -> str:
    return f"{micro // MICRO}.{micro % MICRO:06d}"


def read_plan(payload: Mapping[str, Any]) -> Plan:
    """Only the known parts of the plan, each of the kind it must be."""
    expected, fingerprint = payload.get("expected_usd"), payload.get("fingerprint")
    models, limits = payload.get("models"), payload.get("limits")
    notes = payload.get("notes")
    reason = payload.get("unknown_cost_reason")
    if not isinstance(fingerprint, str) or not _FINGERPRINT.fullmatch(fingerprint):
        raise BadPlan("the plan has no fingerprint")
    if not isinstance(models, list) or not all(isinstance(m, dict) for m in models):
        raise BadPlan("the plan has no models")
    if not isinstance(limits, dict) or not isinstance(notes, list):
        raise BadPlan("the plan has no limits or notes")
    try:
        micro = None if expected is None else to_micro(expected, "the expected cost")
    except Refused as error:
        raise BadPlan(str(error)) from None
    shown = {
        "expected_usd": None if micro is None else micro / MICRO,
        "unknown_cost_reason": None if reason is None else str(reason),
        "models": models,
        "limits": limits,
        "notes": [str(note) for note in notes],
        "fingerprint": fingerprint,
    }
    return Plan(micro, fingerprint, shown)


def decide(plan: Plan, asked: Asked, at: str) -> Approval:
    """The approval this start gives, or ``NeedsApproval`` with the plan to show."""
    if plan.expected is None:
        raise NeedsApproval("the cost is not known, so this run cannot start", plan)
    if asked.fingerprint != plan.fingerprint:
        raise NeedsApproval("the plan is not the one you saw; check it again", plan)
    if asked.expected is None or plan.expected > asked.expected:
        raise NeedsApproval("the expected cost has gone up; check it again", plan)
    if plan.expected < asked.allowance:
        method, approved = "allowance", asked.allowance
    elif asked.approve:
        method, approved = "by_hand", plan.expected
    else:
        raise NeedsApproval("this run is not below its allowance; approve it", plan)
    return Approval(
        allowance=asked.allowance,
        expected=plan.expected,
        approved=approved,
        method=method,
        fingerprint=plan.fingerprint,
        plan=plan.shown,
        approved_at=at,
    )


def checked_options(options: object) -> dict[str, object]:
    if not isinstance(options, dict) or set(options) != {"model_a", "model_b", "trial"}:
        raise Refused("a judge run needs model_a, model_b and trial")
    for name in ("model_a", "model_b"):
        model = options[name]
        if not isinstance(model, str) or not _MODEL.fullmatch(model):
            raise Refused(f"{name} is not a model name")
    if not isinstance(options["trial"], bool):
        raise Refused("trial must be true or false")
    return options


def _flags(options: Mapping[str, object]) -> list[str]:
    models = ["--model-a", str(options["model_a"]), "--model-b"]
    models.append(str(options["model_b"]))
    # The priced models refuse a temperature of their own.
    fixed = ["--temperature-a", "none", "--temperature-b", "none"]
    return [*models, *fixed, *(["--trial"] if options["trial"] else [])]


class JudgeRuns:
    """Starts, resumes and checks judge runs; the engine only runs their steps."""

    def __init__(
        self, store: Store, clock: Clock, ask: Ask, project: Path = PROJECT_ROOT
    ) -> None:
        self._store = store
        self._clock = clock
        self._ask = ask
        self._root = project / RESULTS

    def _now(self) -> str:
        return stamp(self._clock.now())

    # --- what the page asks for ---

    def form(self) -> dict[str, object]:
        """What the start form offers. The allowance is the same every time (FR-038)."""
        models = self._ask("models")
        return {
            "a": models.get("a", []),
            "b": models.get("b", []),
            "last": self._store.last_options(kinds.JUDGES),
            "allowance_usd": DEFAULT_ALLOWANCE_USD,
        }

    def plan(self, options: Mapping[str, object], external_id: str | None) -> Plan:
        """A fresh plan of the whole run, or of what is left of a started one."""
        resume = self._resume_flags(external_id)
        found = self._ask("benchmark", *_flags(options), *resume, "--plan-json")
        return read_plan(found)

    def plan_to_resume(self, run_id: int) -> Plan:
        run = self._resumable(run_id)
        if self._only_copy(run):
            raise Refused("only the copy is left; it costs nothing")
        return self.plan(run.options, run.external_id)

    def start(self, options: object, asked: Asked, request_id: str) -> tuple[int, bool]:
        """Queue an approved run; ``(id, False)`` if this request was received before"""
        if found := self._store.find_request(request_id):
            return found, False
        chosen = checked_options(options)
        approval = decide(self.plan(chosen, None), asked, self._now())
        run_id, created = self._store.add_run(
            kinds.JUDGES,
            (),
            kinds.steps_for(kinds.JUDGES, ()),
            request_id=request_id,
            at=self._now(),
            options=chosen,
            approval=approval,
        )
        if created:
            self._say(run_id, approval)
        return run_id, created

    def resume(self, run_id: int, asked: Asked | None) -> None:
        """Queue what is left: only the copy, or the judges with a new approval."""
        run = self._resumable(run_id)
        steps, approval = kinds.JUDGE_STEPS, None
        if self._only_copy(run):
            steps = ("copy",)
        elif asked is None:
            raise Refused("resuming the judges needs an approval")
        else:
            plan = self.plan(run.options, run.external_id)
            approval = decide(plan, asked, self._now())
        if not self._store.requeue(run_id, run.state, steps, approval):
            raise Refused("this run has already changed; look again")
        if approval is not None:
            self._say(run_id, approval)

    def can_resume(self, run: Run) -> str | None:
        """What resuming would do: ``judges``, ``copy``, or None."""
        if run.kind != kinds.JUDGES or run.state not in RESUMABLE:
            return None
        return "copy" if self._only_copy(run) else kinds.JUDGES

    def report(self, run: Run) -> Path | None:
        """The run's report file, never one outside the judges' own folder."""
        folder = self._folder(run.external_id)
        if folder is None:
            return None
        path = folder / "report.md"
        inside = path.resolve().is_relative_to(self._root.resolve())
        return path if inside and path.is_file() and not path.is_symlink() else None

    def _resumable(self, run_id: int) -> Run:
        run = self._store.run(run_id)
        if run is None:
            raise Refused("no such run")
        if run.kind != kinds.JUDGES:
            raise Refused("only a judge run can be resumed")
        if run.state not in RESUMABLE:
            raise Refused("only a failed, stopped or interrupted run can be resumed")
        return run

    def _only_copy(self, run: Run) -> bool:
        states = {step.name: step.state for step in self._store.steps(run.id)}
        return states.get(kinds.JUDGES) == "succeeded"

    def _say(self, run_id: int, approval: Approval) -> None:
        log.info(
            "run %d queued: judges, expected $%s, approved up to $%s (%s)",
            run_id,
            in_dollars(approval.expected),
            in_dollars(approval.approved),
            approval.method,
        )

    # --- what the engine asks for ---

    def recheck(self, run: Run) -> str:
        """Why an approved run must not start after all, or ``""`` (FR-047)."""
        if self._only_copy(run):
            return ""
        approval = self._store.approval(run.id)
        if approval is None:
            return "this run was never approved"
        given = datetime.fromisoformat(approval.approved_at)
        if self._clock.now() - given > APPROVAL_LASTS:
            return "the approval is more than 30 days old; resume the run to approve it"
        plan = self.plan(run.options, run.external_id)
        if plan.expected is None or plan.fingerprint != approval.fingerprint:
            return "the models, prices, limits or settings changed since the approval"
        risen = plan.expected > approval.approved
        if approval.method == "allowance":
            risen = plan.expected >= approval.approved
        if risen:
            return "the expected cost has gone up since the approval"
        return ""

    def command(self, run_id: int, step: str) -> list[str]:
        """The command of one step; the judges' run folder is named on first use."""
        run = self._store.run(run_id)
        assert run is not None
        if step == "bucket_check":
            return [sys.executable, "-m", "pipeline", "data", "check"]
        if step == "copy":
            folder = str(RESULTS / (run.external_id or "none"))
            return [sys.executable, "-m", "pipeline", "data", "push", "--run", folder]
        return self._judges(run)

    def _judges(self, run: Run) -> list[str]:
        approval = self._store.approval(run.id)
        if approval is None:
            raise Refused("this run was never approved")
        where = self._resume_flags(run.external_id)
        if not where:
            if run.external_id is None:
                prefix = "trial" if run.options["trial"] else "judge"
                name = f"{prefix}_{self._clock.now():%Y%m%d-%H%M%S}-r{run.id}"
                self._store.set_external_id(run.id, name)
            else:
                name = run.external_id
            where = ["--run-id", name]
        agreed = [
            "--approval",
            "console",
            "--approved-usd",
            in_dollars(approval.approved),
            "--approved-plan",
            approval.fingerprint,
            "--approved-by",
            f"run console ({approval.method})",
        ]
        command = [sys.executable, "-m", "crawler", "eval", "judge", "benchmark"]
        return [*command, *_flags(run.options), *where, *agreed]

    def has_files(self, run_id: int) -> bool:
        run = self._store.run(run_id)
        return run is not None and self._folder(run.external_id) is not None

    def _folder(self, external_id: str | None) -> Path | None:
        """The run's folder if it exists; the name must be one this console makes."""
        if external_id is None or not _RUN_FOLDER.fullmatch(external_id):
            return None
        folder = self._root / external_id
        # A link could lead to another run, shown or copied as if it were this one.
        return folder if folder.is_dir() and not folder.is_symlink() else None

    def _resume_flags(self, external_id: str | None) -> Sequence[str]:
        if self._folder(external_id) is None:
            return []
        return ["--resume", str(RESULTS / str(external_id))]
