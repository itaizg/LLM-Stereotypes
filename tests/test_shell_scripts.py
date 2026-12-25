"""No shell script runs a settings file or a variable as code (constitution: the code
decides which program runs).

ruff checks how Python starts programs; this covers the shell scripts it cannot read. It
matches lines, so it cannot see a program name built up in a variable: that needs
a reviewer.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
RUNS_DATA = re.compile(
    r"""(?:^|[;&|({]|\b(?:then|do|else|exec)\s)\s*   # where a command starts
        (?:(?:source|\.|eval)\s                    # runs a file or a string
        |"?\$\{?(?!\())                             # the program is a variable
    """,
    re.VERBOSE,
)


def violations(script: str) -> list[str]:
    return [
        line
        for line in script.splitlines()
        if not line.lstrip().startswith("#") and RUNS_DATA.search(line)
    ]


def project_scripts() -> list[Path]:
    """Ours, not the vendored Spec Kit ones under ``.specify/``."""
    return [*REPO.glob("*.sh"), *(REPO / "orchestration").rglob("*.sh")]


def test_no_script_runs_settings_as_code() -> None:
    scripts = project_scripts()
    assert scripts
    found = {p.name: violations(p.read_text(encoding="utf-8")) for p in scripts}
    assert {name: lines for name, lines in found.items() if lines} == {}


@pytest.mark.parametrize(
    "line",
    [
        "set -a; source .env; set +a;",
        ". ./.env",
        'eval "$CMD"',
        "$EDITOR notes",
        '"${PAGER}" x',
    ],
)
def test_the_check_sees_a_violation(line: str) -> None:
    assert violations(line)


@pytest.mark.parametrize(
    "line",
    [
        'cd "$root"',
        "uv run --env-file .env python -m crawler",
        'RUN_ID=$(basename "$x")',
    ],
)
def test_the_check_accepts_ordinary_lines(line: str) -> None:
    assert not violations(line)
