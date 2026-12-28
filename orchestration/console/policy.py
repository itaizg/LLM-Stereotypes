"""What a command's exit means for its step, and the steps' states for the run."""

from __future__ import annotations

from collections.abc import Sequence

from orchestration.console import output


def step_state(name: str, exit_code: int, summary: str) -> str:
    if exit_code != 0:
        return "failed"
    if name == "fetch" and output.count(summary, "errors"):
        return "succeeded_with_errors"
    return "succeeded"


def run_state(steps: Sequence[str], *, interrupted: bool = False) -> str:
    """FR-010, in order of precedence."""
    if interrupted:
        return "interrupted"
    if "failed" in steps:
        return "failed"
    if "succeeded_with_errors" in steps:
        return "succeeded_with_errors"
    return "succeeded"
