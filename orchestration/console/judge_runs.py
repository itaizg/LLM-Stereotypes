"""Judge runs: a benchmark of two models, or a small test of it."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from orchestration.console import kinds
from orchestration.console.paid import (
    DEFAULT_ALLOWANCE_USD,
    RESUMABLE,
    Ask,
    PaidRuns,
    Plan,
    Refused,
    read_plan,
)
from orchestration.console.process import PROJECT_ROOT, Clock
from orchestration.console.store import Approval, Run, Store

RESULTS = Path("results/crawler/evals/judge")  # the judges' own, fixed folder
# A model name becomes an argument of a command: never anything that reads as an option.
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}")


def _flags(options: Mapping[str, object]) -> list[str]:
    models = ["--model-a", str(options["model_a"]), "--model-b"]
    models.append(str(options["model_b"]))
    # The priced models refuse a temperature of their own.
    fixed = ["--temperature-a", "none", "--temperature-b", "none"]
    return [*models, *fixed, *(["--trial"] if options["trial"] else [])]


class JudgeRuns(PaidRuns):
    kind = kinds.JUDGES
    run_folder = re.compile(r"(?:judge|trial)_\d{8}-\d{6}-r\d{1,12}")
    report_file = "report.md"
    report_type = "text/plain; charset=utf-8"

    def __init__(
        self, store: Store, clock: Clock, ask: Ask, project: Path = PROJECT_ROOT
    ) -> None:
        super().__init__(store, clock, ask, project, results=RESULTS)

    def form(self) -> dict[str, object]:
        """The allowance is the same every time (FR-038)."""
        models = self._ask("models")
        return {
            "a": models.get("a", []),
            "b": models.get("b", []),
            "last": self._store.last_options(self.kind),
            "allowance_usd": DEFAULT_ALLOWANCE_USD,
        }

    def checked(self, options: object) -> dict[str, object]:
        names = {"model_a", "model_b", "trial"}
        if not isinstance(options, dict) or set(options) != names:
            raise Refused("a judge run needs model_a, model_b and trial")
        for name in ("model_a", "model_b"):
            model = options[name]
            if not isinstance(model, str) or not _MODEL.fullmatch(model):
                raise Refused(f"{name} is not a model name")
        if not isinstance(options["trial"], bool):
            raise Refused("trial must be true or false")
        return options

    def plan(self, options: Mapping[str, object], external_id: str | None) -> Plan:
        resume = self._resume_flags(external_id)
        found = self._ask("benchmark", *_flags(options), *resume, "--plan-json")
        return read_plan(found)

    def can_resume(self, run: Run) -> str | None:
        """Saved answers are kept, so the judges can always go on."""
        if run.state not in RESUMABLE:
            return None
        return "copy" if self._states(run).get(self.kind) == "succeeded" else self.kind

    def _spend(self, run: Run, approval: Approval) -> list[str]:
        where = self._resume_flags(run.external_id)
        if not where:
            prefix = "trial" if run.options["trial"] else "judge"
            name = f"{prefix}_{self._clock.now():%Y%m%d-%H%M%S}-r{run.id}"
            where = ["--run-id", self._name(run, name)]
        return [
            *kinds.CRAWLER,
            "eval",
            "judge",
            "benchmark",
            *_flags(run.options),
            *where,
        ]

    def _copy_flags(self) -> list[str]:
        return []

    def _resume_flags(self, external_id: str | None) -> Sequence[str]:
        if self._folder(external_id) is None:
            return []
        return ["--resume", str(RESULTS / str(external_id))]
