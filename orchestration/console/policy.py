"""What a command's exit means for its step, and the steps' states for the run."""

from __future__ import annotations

from collections.abc import Sequence

from orchestration.console import kinds, output

# The agent's exit code when it stopped at one of its limits: its work is kept (FR-045).
AGENT_LIMIT = 6


def step_state(name: str, exit_code: int, summary: str) -> str:
    if name == kinds.AGENT and exit_code == AGENT_LIMIT:
        return "succeeded_with_errors"
    if exit_code != 0:
        return "failed"
    if name == "fetch" and output.count(summary, "errors"):
        return "succeeded_with_errors"
    return "succeeded"


def run_state(
    steps: Sequence[str], *, cancelled: bool = False, interrupted: bool = False
) -> str:
    """FR-010, in order of precedence."""
    # A cancel that came after the last step had ended changed nothing.
    if cancelled and {"cancelled", "not_run"} & set(steps):
        return "cancelled"
    if interrupted:
        return "interrupted"
    if "failed" in steps:
        return "failed"
    if "succeeded_with_errors" in steps:
        return "succeeded_with_errors"
    return "succeeded"
