"""The kinds of run, their steps, and the command of each free step.

The console holds no stage logic (FR-004): a step is exactly what a maintainer types.
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Sequence

from orchestration.console import output
from orchestration.console.process import PROJECT_ROOT

EXAM_KINDS = ("acquisition", "fetch")
KINDS = ("catalog", *EXAM_KINDS)
JUDGES = "judges"
AGENT = "agent"
# The step that spends has its kind's own name.
PAID_STEPS = {kind: ("bucket_check", kind, "copy") for kind in (AGENT, JUDGES)}
CRAWLER = (sys.executable, "-m", "crawler")
_PER_EXAM = {"acquisition": ("discover", "candidates", "fetch"), "fetch": ("fetch",)}
# An exam id becomes an argument of a command: never anything that reads as an option.
_EXAM_ID = re.compile(r"[a-z][a-z0-9_]{0,63}")
LOOKUP_TIMEOUT_S = 60
# After this a step is stopped, so that nothing blocks the queue for ever (FR-016).
_LIMITS_S = {"bucket_check": 120.0, "copy": 1800.0, AGENT: 3 * 3600.0}
LONGEST_S = 6 * 3600.0
# The start of a command's summary line, where it is not the step's own name.
_SUMMARIES = {"bucket_check": "data check", "copy": "run results"}


class CatalogError(Exception):
    """The exam list cannot be read; only validation runs can start."""


def limit_s(step: str) -> float:
    return _LIMITS_S.get(step, LONGEST_S)


def summary_prefix(step: str) -> str:
    return _SUMMARIES.get(step, step)


def steps_for(kind: str, exams: Sequence[str]) -> list[tuple[str, str | None]]:
    if kind == "catalog":
        return [("catalog", None)]
    if kind in PAID_STEPS:
        return [(name, None) for name in PAID_STEPS[kind]]
    return [(name, exam) for exam in exams for name in _PER_EXAM[kind]]


def command(name: str, exam: str | None) -> list[str]:
    argv = [sys.executable, "-m", "pipeline", name]
    return argv if exam is None else [*argv, "--exam", exam]


def parse_exams(stdout: str) -> tuple[str, ...]:
    ids = output.listed_ids(stdout.splitlines(), "exams")
    if bad := [exam for exam in ids if not _EXAM_ID.fullmatch(exam)]:
        raise CatalogError(f"the catalog lists an invalid exam id: {bad[0][:64]!r}")
    return tuple(ids)


def read_exams(masker: output.Masker) -> tuple[str, ...]:
    """Ask the pipeline for its exams. Read-only and unlocked, so it is not a step."""
    try:
        # A fixed argument list: this interpreter and the pipeline, no shell.
        # nosemgrep: dangerous-subprocess-use-audit
        done = subprocess.run(
            [sys.executable, "-m", "pipeline", "exams"],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=LOOKUP_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CatalogError(f"the exam list could not be read: {error}") from None
    if done.returncode != 0:
        reason = output.headline(masker.mask(done.stderr).splitlines())
        raise CatalogError(reason or "unreadable")
    return parse_exams(masker.mask(done.stdout))
