"""Paid runs: what one may cost, who agreed to it, and the steps around it.

What judge and agent runs share. What only one of them does is in ``judge_runs.py``
and ``agent_runs.py``; the engine and the server know neither.

Three places keep to the approved amount: nothing joins the queue without an approval,
the plan is made again just before the start, and the command itself refuses another
plan and stops before the amount is passed (spec 008, FR-038 to FR-047).
"""

from __future__ import annotations

import logging
import math
import re
import shlex
import sys
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar, Protocol

from orchestration.console import kinds
from orchestration.console.output import MICRO
from orchestration.console.process import PROJECT_ROOT, Clock, stamp
from orchestration.console.store import Approval, Run, Store

log = logging.getLogger(__name__)

DEFAULT_ALLOWANCE_USD = 10
HIGHEST_USD = 9_999
APPROVAL_LASTS = timedelta(days=30)
RESUMABLE = ("failed", "cancelled", "interrupted")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")


class Refused(Exception):
    """A start that must not happen; its message is shown to the maintainer."""


class BadPlan(Exception):
    """The command printed something that is not a plan."""


class Ask(Protocol):
    """Runs one free command of the crawler and returns the JSON it prints."""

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


class PaidRuns(ABC):
    """Starts, resumes and checks one kind of paid run; the engine runs their steps."""

    kind: ClassVar[str]  # also the name of the step that spends
    run_folder: ClassVar[re.Pattern[str]]
    report_file: ClassVar[str]
    report_type: ClassVar[str]

    def __init__(
        self,
        store: Store,
        clock: Clock,
        ask: Ask,
        project: Path = PROJECT_ROOT,
        *,
        results: Path,
    ) -> None:
        self._store = store
        self._clock = clock
        self._ask = ask
        self._project = project
        self._results = results  # as the commands get it: they run in the project
        self._root = project / results

    # --- what each kind decides ---

    @abstractmethod
    def form(self) -> dict[str, object]:
        """What the start form offers."""

    @abstractmethod
    def checked(self, options: object) -> dict[str, object]:
        """The options if they are ones this console offers, else ``Refused``."""

    @abstractmethod
    def plan(self, options: Mapping[str, object], external_id: str | None) -> Plan:
        """A fresh plan of the whole run, or of what is left of a started one."""

    @abstractmethod
    def _spend(self, run: Run, approval: Approval) -> list[str]:
        """The command that costs money, without the approval's own flags."""

    @abstractmethod
    def _copy_flags(self) -> list[str]:
        """What the copy needs to know besides the run's folder."""

    @abstractmethod
    def can_resume(self, run: Run) -> str | None:
        """What resuming would do: the kind's own name, ``copy``, or None."""

    # --- what the page asks for ---

    def _now(self) -> str:
        return stamp(self._clock.now())

    def plan_to_resume(self, run_id: int) -> Plan:
        run, what = self._resumable(run_id)
        if what == "copy":
            raise Refused("only the copy is left; it costs nothing")
        return self.plan(run.options, run.external_id)

    def start(self, options: object, asked: Asked, request_id: str) -> tuple[int, bool]:
        """Queue an approved run; ``(id, False)`` if this request was received before"""
        if found := self._store.find_request(request_id):
            return found, False
        chosen = self.checked(options)
        approval = decide(self.plan(chosen, None), asked, self._now())
        run_id, created = self._store.add_run(
            self.kind,
            (),
            kinds.steps_for(self.kind, ()),
            request_id=request_id,
            at=self._now(),
            options=chosen,
            approval=approval,
        )
        if created:
            self._say(run_id, approval)
        return run_id, created

    def resume(self, run_id: int, asked: Asked | None) -> None:
        """Queue what is left: only the copy, or the paid work with a new approval."""
        run, what = self._resumable(run_id)
        steps, approval = kinds.PAID_STEPS[self.kind], None
        if what == "copy":
            steps = ("copy",)
        elif asked is None:
            raise Refused("resuming paid work needs an approval")
        else:
            plan = self.plan(run.options, run.external_id)
            approval = decide(plan, asked, self._now())
        if not self._store.requeue(run_id, run.state, steps, approval):
            raise Refused("this run has already changed; look again")
        if approval is not None:
            self._say(run_id, approval)

    def report(self, run: Run) -> Path | None:
        """The run's report file, never one outside this kind's own folder."""
        folder = self._folder(run.external_id)
        if folder is None:
            return None
        path = folder / self.report_file
        inside = path.resolve().is_relative_to(self._root.resolve())
        return path if inside and path.is_file() and not path.is_symlink() else None

    def upload_command(self, run: Run) -> str | None:
        """What copies the files of an ended run that this console will not copy."""
        copied = self._states(run).get("copy") == "succeeded"
        if copied or run.state not in RESUMABLE or self.can_resume(run):
            return None
        if self._folder(run.external_id) is None:
            return None
        words = shlex.join(self._copy(run)[1:])
        return f"uv run --env-file .env --extra pipeline python {words}"

    def _resumable(self, run_id: int) -> tuple[Run, str]:
        run = self._store.run(run_id)
        if run is None:
            raise Refused("no such run")
        if run.state not in RESUMABLE:
            raise Refused("only a failed, stopped or interrupted run can be resumed")
        what = self.can_resume(run)
        if what is None:
            raise Refused(f"this {self.kind} run cannot continue; start a new one")
        return run, what

    def _states(self, run: Run) -> dict[str, str]:
        return {step.name: step.state for step in self._store.steps(run.id)}

    def _say(self, run_id: int, approval: Approval) -> None:
        log.info(
            "run %d queued: %s, expected $%s, approved up to $%s (%s)",
            run_id,
            self.kind,
            in_dollars(approval.expected),
            in_dollars(approval.approved),
            approval.method,
        )

    # --- what the engine asks for ---

    def recheck(self, run: Run) -> str:
        """Why an approved run must not start after all, or ``""`` (FR-047)."""
        if self._states(run).get(self.kind) != "waiting":
            return ""  # only the copy is left
        approval = self._store.approval(run.id)
        if approval is None:
            return "this run was never approved"
        given = datetime.fromisoformat(approval.approved_at)
        if self._clock.now() - given > APPROVAL_LASTS:
            return "the approval is more than 30 days old; start or resume it again"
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
        """The command of one step; the run's folder is named on first use."""
        run = self._store.run(run_id)
        assert run is not None
        if step == "bucket_check":
            return [sys.executable, "-m", "pipeline", "data", "check"]
        if step == "copy":
            return self._copy(run)
        approval = self._store.approval(run.id)
        if approval is None:
            raise Refused("this run was never approved")
        return [
            *self._spend(run, approval),
            "--approval",
            "console",
            "--approved-usd",
            in_dollars(approval.approved),
            "--approved-plan",
            approval.fingerprint,
            "--approved-by",
            f"run console ({approval.method})",
        ]

    def _copy(self, run: Run) -> list[str]:
        folder = str(self._results / (run.external_id or "none"))
        command = [sys.executable, "-m", "pipeline", "data", "push", "--run", folder]
        return [*command, *self._copy_flags()]

    def _name(self, run: Run, name: str) -> str:
        """The run's own id, saved before anything is written under it."""
        if run.external_id is not None:
            return run.external_id
        self._store.set_external_id(run.id, name)
        return name

    def has_files(self, run_id: int) -> bool:
        run = self._store.run(run_id)
        return run is not None and self._folder(run.external_id) is not None

    def _folder(self, external_id: str | None) -> Path | None:
        """The run's folder if it exists; the name must be one this console makes."""
        if external_id is None or not self.run_folder.fullmatch(external_id):
            return None
        folder = self._root / external_id
        # A link could lead to another run, shown or copied as if it were this one.
        return folder if folder.is_dir() and not folder.is_symlink() else None
