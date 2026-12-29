"""The Judge review page's data, from ``crawler eval judge review``.

The rules about labels are the crawler's. The console may not import it, so it runs one
fixed command and passes the JSON on (spec 007, contracts/review-page.md). What a person
sends is checked here first, and again by the command.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Callable
from http import HTTPStatus
from typing import Any

from orchestration.console import output
from orchestration.console.kinds import PROJECT_ROOT

COMMAND = (sys.executable, "-m", "crawler", "eval", "judge", "review")
LIMIT_S = 120
VIEWS = ("queue", "recorded", "spot_check", "check_reference")
LABELS = ("exam_file", "hub", "irrelevant")
MAX_ANSWERS = 100
_VERSION = re.compile(r"[0-9a-f]{64}")
# The command's exit codes for "not a save" and "refused, nothing was written".
_REFUSALS = {2: HTTPStatus.UNPROCESSABLE_ENTITY, 7: HTTPStatus.CONFLICT}

ReviewJudge = Callable[[dict[str, Any] | None], dict[str, Any]]


class ReviewError(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


def _is_answer(answer: object) -> bool:
    if not isinstance(answer, dict) or set(answer) != {"exam", "url", "label"}:
        return False
    return (
        isinstance(answer["exam"], str)
        and isinstance(answer["url"], str)
        and answer["label"] in LABELS
    )


def _checked(save: dict[str, Any]) -> str:
    """The save as the command's input, or a refusal before anything is started."""
    version, answers = save.get("labels_version"), save.get("answers")
    problem = ""
    if set(save) != {"view", "labels_version", "run_id", "answers"}:
        problem = "a save is a view, a labels_version, a run_id and answers"
    elif not isinstance(save["run_id"], str | None):
        problem = "bad run_id: reload the page"
    elif save["view"] not in VIEWS:
        problem = "unknown view"
    elif not isinstance(version, str) or not _VERSION.fullmatch(version):
        problem = "bad labels_version: reload the page"
    elif not isinstance(answers, list) or not 1 <= len(answers) <= MAX_ANSWERS:
        problem = f"send 1 to {MAX_ANSWERS} answers"
    elif not all(map(_is_answer, answers)):
        problem = "an answer is an exam, a url and a known label"
    if problem:
        raise ReviewError(HTTPStatus.UNPROCESSABLE_ENTITY, problem)
    return json.dumps(save)


def review(masker: output.Masker, save: dict[str, Any] | None) -> dict[str, Any]:
    """The state of the review, after ``save`` if there is one."""
    command = [*COMMAND] if save is None else [*COMMAND, "--save"]
    text = "" if save is None else _checked(save)
    try:
        # A fixed argument list, no shell; what the page sent goes in as input only.
        # nosemgrep: dangerous-subprocess-use-audit
        done = subprocess.run(  # noqa: S603 - this interpreter, fixed arguments
            command,
            cwd=PROJECT_ROOT,
            input=text,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=LIMIT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ReviewError(
            HTTPStatus.BAD_GATEWAY,
            f"the review command took longer than {LIMIT_S} seconds and was stopped; "
            "reload the page to see what was saved",
        ) from None
    except OSError as error:
        raise ReviewError(
            HTTPStatus.BAD_GATEWAY, f"the review command did not start: {error}"
        ) from None
    if done.returncode != 0:
        reason = output.headline(masker.mask(done.stderr).splitlines())
        reason = reason.removeprefix("crawler eval judge: ")
        raise ReviewError(
            _REFUSALS.get(done.returncode, HTTPStatus.BAD_GATEWAY),
            reason or f"the review command failed (exit code {done.returncode})",
        )
    try:
        state = json.loads(done.stdout)
    except ValueError:
        state = None
    if not isinstance(state, dict):
        raise ReviewError(
            HTTPStatus.BAD_GATEWAY, "the review command did not print its JSON"
        )
    return state
