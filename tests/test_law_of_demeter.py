"""No chain reaches through a collaborator into its internals (constitution V).

The rule: at most two attributes in a row after a name (``state.budget.max_queries``).
``state.config.budget.max_queries`` ties its caller to how a run stores its config, so
the caller asks the owner instead. A subscript does not break a chain; a call does.
This is a syntax check, so it cannot see a chain split over two variables: that is for
review.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PACKAGES = ("harness", "pipeline", "crawler", "orchestration")
MAX_ATTRIBUTES = 2

# The shape of a library's own API, which this repo cannot change. Project objects do
# not belong here: give the owner a method or a property.
LIBRARY_CHAINS = {
    "self.path.parent.mkdir",  # pathlib
    "sys.stdin.buffer.read",
    "request.url.params.get",  # httpx
    "request.url.raw_path.decode",
    "span.status.status_code.name",  # OpenTelemetry
    "top.language.iso_code_639_1.name.lower",  # lingua
    "self._client.chat.completions.create",  # OpenAI
    "response.choices[0].message.content",
    "torch.backends.mps.is_available",
    "self._client.exceptions.ClientError",  # boto3
}


def long_chains(source: str) -> list[tuple[int, str]]:
    """Each chain in ``source`` with more than ``MAX_ATTRIBUTES`` attributes."""
    found = []
    inner: set[ast.AST] = set()  # links of a chain already measured from its end
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Attribute) or node in inner:
            continue
        attributes = 0
        link: ast.AST = node
        while isinstance(link, ast.Attribute | ast.Subscript):
            inner.add(link)
            attributes += isinstance(link, ast.Attribute)
            link = link.value
        if attributes > MAX_ATTRIBUTES:
            found.append((node.lineno, ast.unparse(node)))
    return found


def project_chains() -> list[tuple[str, str]]:
    return [
        (f"{path.relative_to(REPO)}:{line}", chain)
        for package in PACKAGES
        for path in sorted((REPO / package).rglob("*.py"))
        for line, chain in long_chains(path.read_text(encoding="utf-8"))
    ]


def test_no_chain_reaches_through_a_collaborator() -> None:
    assert [c for c in project_chains() if c[1] not in LIBRARY_CHAINS] == []


def test_every_library_exception_is_still_used() -> None:
    assert LIBRARY_CHAINS - {chain for _, chain in project_chains()} == set()


@pytest.mark.parametrize(
    "source",
    [
        "state.config.budget.max_queries",
        "self.services.tracing.span('x')",
        "run.config.suite.conditions[0].prompt.text",
        "f'{state.config.budget.max_queries} searches'",
    ],
)
def test_the_check_sees_a_violation(source: str) -> None:
    assert len(long_chains(source)) == 1


@pytest.mark.parametrize(
    "source",
    ["state.budget.max_queries", "self.tracing.span('x')", "a.b().c.d().e.f"],
)
def test_the_check_accepts_short_chains(source: str) -> None:
    assert long_chains(source) == []
