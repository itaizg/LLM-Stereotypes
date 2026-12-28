"""The free kinds of run, their steps, and the command of each step.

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
_PER_EXAM = {"acquisition": ("discover", "candidates", "fetch"), "fetch": ("fetch",)}
# An exam id becomes an argument of a command: never anything that reads as an option.
_EXAM_ID = re.compile(r"[a-z][a-z0-9_]{0,63}")
LOOKUP_TIMEOUT_S = 60


class CatalogError(Exception):
    """The exam list cannot be read; only validation runs can start."""


def steps_for(kind: str, exams: Sequence[str]) -> list[tuple[str, str | None]]:
    if kind == "catalog":
        return [("catalog", None)]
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
