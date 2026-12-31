"""Agent runs: the crawler looks for exam sources, up to its configuration's limits."""

from __future__ import annotations

import re
from collections.abc import Mapping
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

CONFIGS = Path("configs")
RESULTS_SETTING = "CRAWLER_RESULTS_DIR"
DEFAULT_RESULTS = Path("results/crawler")
# A name becomes part of a path in a command: no folder, no dot, nothing like an option.
_CONFIG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


def results_folder(env: Mapping[str, str]) -> Path:
    """Where the agent writes: the same rule as the crawler's own (research R11)."""
    return Path(env.get(RESULTS_SETTING) or DEFAULT_RESULTS)


class AgentRuns(PaidRuns):
    kind = kinds.AGENT
    run_folder = re.compile(r"cr_\d{8}T\d{6}_[0-9a-f]{4}")
    report_file = "report.html"
    report_type = "text/html; charset=utf-8"

    def __init__(
        self,
        store: Store,
        clock: Clock,
        ask: Ask,
        project: Path = PROJECT_ROOT,
        *,
        results: Path = DEFAULT_RESULTS,
    ) -> None:
        super().__init__(store, clock, ask, project, results=results)

    def form(self) -> dict[str, object]:
        """The allowance is the same every time (FR-038)."""
        return {
            "configs": self._configs(),
            "last": self._store.last_options(self.kind),
            "allowance_usd": DEFAULT_ALLOWANCE_USD,
        }

    def _configs(self) -> list[str]:
        found = (self._project / CONFIGS).glob("*.yaml")
        return sorted(
            path.stem
            for path in found
            if _CONFIG.fullmatch(path.stem) and path.is_file() and not path.is_symlink()
        )

    def checked(self, options: object) -> dict[str, object]:
        if not isinstance(options, dict) or set(options) != {"config"}:
            raise Refused("an agent run needs a config")
        if options["config"] not in self._configs():
            raise Refused("this configuration is not in configs/")
        return options

    def plan(self, options: Mapping[str, object], external_id: str | None) -> Plan:
        return read_plan(self._ask("run", *self._config(options), "--plan-json"))

    def _config(self, options: Mapping[str, object]) -> list[str]:
        # Checked again: a queued run may have waited while the file went away.
        name = self.checked(dict(options))["config"]
        return ["--config", str(CONFIGS / f"{name}.yaml")]

    def can_resume(self, run: Run) -> str | None:
        """A stopped agent cannot go on (FR-018); one that ended leaves only its copy.

        One that never started has spent nothing and has no folder: it can still run.
        """
        if run.state not in RESUMABLE:
            return None
        states = self._states(run)
        if states.get(self.kind) == "not_run" and run.external_id is None:
            return self.kind
        ended = states.get(self.kind) in (
            "succeeded",
            "succeeded_with_errors",
            "failed",
        )
        copy_left = states.get("copy") != "succeeded" and self.has_files(run.id)
        return "copy" if ended and copy_left else None

    def _spend(self, run: Run, approval: Approval) -> list[str]:
        # Four hex digits from the console's own number: the crawler refuses a used id.
        name = f"cr_{self._clock.now():%Y%m%dT%H%M%S}_{run.id % 0x10000:04x}"
        where = ["--run-id", self._name(run, name)]
        return [*kinds.CRAWLER, "run", *self._config(run.options), *where]

    def _copy_flags(self) -> list[str]:
        return ["--results", str(self._results)]
