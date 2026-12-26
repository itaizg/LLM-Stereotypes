"""The tests that the security page and the Constitution Checks name do exist.

The constitution asks each "Pass" to name its proof. A renamed test would leave that
claim standing with nothing behind it. This checks the names, not what a test proves.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
# Plans written before the rule (specs 001 to 004) name few tests and are left alone.
DOCUMENTS = (
    "docs/security.md",
    "specs/005-crawler-search-recall/plan.md",
    "specs/006-e0-validator-recall/plan.md",
    "specs/007-llm-judge-search-recall/plan.md",
)
NAMED = re.compile(r"`(?:[\w./]*/)?(test_\w+(?:\.py)?)`")


def existing() -> set[str]:
    names: set[str] = set()
    for path in (REPO / "tests").rglob("test_*.py"):
        names.add(path.name)
        names.update(re.findall(r"def (test_\w+)", path.read_text(encoding="utf-8")))
    return names


@pytest.mark.parametrize("document", DOCUMENTS)
def test_every_named_test_exists(document: str) -> None:
    named = set(NAMED.findall((REPO / document).read_text(encoding="utf-8")))
    assert named
    assert named - existing() == set()
