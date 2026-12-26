"""Builders for the judge tests: fake classifiers, a fake web and a small world.

Why fakes: the judge's tests must never reach a model or a website (FR-016). A
``FakeClassifier`` answers from a script by item id; a ``FakeSafeClient`` serves
recorded pages; ``no_outside_network`` fails any test that tries to leave the machine.
"""

from __future__ import annotations

import json
import re
import socket
from collections.abc import AsyncGenerator, Callable, Iterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from crawler_fakes import FakeResolver, ReplayWeb, VirtualClock
from recall_fixtures import label, put, queries, search, write

from crawler.evals.recall.judge.classify import ClassifierName, Reply
from crawler.evals.recall.recordings import LabelValue, Recordings
from crawler.netsafe import SafeClient

# Dummy values: the judge must run on these and never print them.
SECRET_A, SECRET_B = "gemini-secret-0001", "openai-secret-0002"
KEY_ENV = {"GEMINI_API_KEY": SECRET_A, "OPENAI_API_KEY": SECRET_B}
LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})


@pytest.fixture
def no_outside_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Fail the test if anything connects or resolves a name outside this machine.

    Loopback stays allowed: the Postgres tests and the labelling page use it.
    """
    attempts: list[str] = []
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
    real_lookup = socket.getaddrinfo

    def outside(address: object, family: int) -> bool:
        if family == socket.AF_UNIX:
            return False
        host = address[0] if isinstance(address, tuple) else address
        return str(host) not in LOOPBACK

    def connect(self: socket.socket, address: Any) -> None:
        if outside(address, self.family):
            attempts.append(f"connect {address}")
            raise OSError("tests may not connect outside this machine")
        return real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        if outside(address, self.family):
            attempts.append(f"connect_ex {address}")
            return 1
        return real_connect_ex(self, address)

    def lookup(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host is not None and str(host) not in LOOPBACK:
            attempts.append(f"lookup {host}")
            raise OSError("tests may not resolve names")
        return real_lookup(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    yield attempts
    assert not attempts, f"a test left the machine: {attempts}"


# --- errors a classifier can raise ----------------------------------------------------

ENDPOINT = "https://models.example/v1/chat/completions"


def status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", ENDPOINT)
    return httpx.HTTPStatusError(
        f"HTTP {status}",
        request=request,
        response=httpx.Response(status, request=request),
    )


def overloaded() -> httpx.HTTPStatusError:
    return status_error(503)


def rate_limited() -> httpx.HTTPStatusError:
    return status_error(429)


def timed_out() -> httpx.ReadTimeout:
    return httpx.ReadTimeout("slow", request=httpx.Request("POST", ENDPOINT))


# --- a classifier that answers from a script ------------------------------------------

Row = dict[str, Any]
# What one request does: raise an error, return this text, change the rows, or (None)
# answer from the script as it stands.
Step = BaseException | str | Callable[[list[Row]], list[Row]] | None

_BLOCK = re.compile(r"\[(i\d+)\]\nexam: [^\n]*\nfound by: [^\n]*\nurl: (\S+)")


def shuffled(rows: list[Row]) -> list[Row]:
    return rows[::-1]


def dropping(*ids: str) -> Callable[[list[Row]], list[Row]]:
    return lambda rows: [r for r in rows if r["id"] not in ids]


def duplicating(entry_id: str) -> Callable[[list[Row]], list[Row]]:
    return lambda rows: [*rows, *(r for r in rows if r["id"] == entry_id)]


def with_extra(rows: list[Row]) -> list[Row]:
    return [*rows, {"id": "i99", "label": "hub", "confidence": "high", "reason": "x"}]


def setting(entry_id: str, **fields: Any) -> Callable[[list[Row]], list[Row]]:
    """Change fields of one row; a field set to ``...`` is removed."""

    def change(rows: list[Row]) -> list[Row]:
        out = []
        for row in rows:
            if row["id"] == entry_id:
                row = {k: v for k, v in {**row, **fields}.items() if v is not ...}
            out.append(row)
        return out

    return change


@dataclass
class FakeClassifier:
    """Answers each item of a prompt from ``script`` (url -> label, confidence)."""

    name: ClassifierName
    model: str = "fake-model"
    script: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    default: tuple[str, str] = ("irrelevant", "high")
    steps: list[Step] = field(default_factory=list)
    prompts: list[str] = field(default_factory=list)
    probe_steps: list[BaseException] = field(default_factory=list)
    probes: int = 0  # test requests; kept apart from ``prompts`` (item batches)

    async def probe(self) -> Reply:
        self.probes += 1
        if self.probe_steps:
            raise self.probe_steps.pop(0)
        return Reply(text='{"items": []}')

    async def ask(self, prompt: str) -> Reply:
        self.prompts.append(prompt)
        step = self.steps.pop(0) if self.steps else None
        if isinstance(step, BaseException):
            raise step
        if isinstance(step, str):
            return self.reply(step)
        rows: list[Row] = []
        for entry_id, url in _BLOCK.findall(prompt):
            answer, confidence = self.script.get(url, self.default)
            rows.append(
                {
                    "id": entry_id,
                    "label": answer,
                    "confidence": confidence,
                    "reason": f"fake {answer}",
                }
            )
        if step is not None:
            rows = step(rows)
        return self.reply(json.dumps({"items": rows}))

    def reply(self, text: str) -> Reply:
        return Reply(
            text=text,
            status=200,
            seconds=0.01,
            retries=0,
            input_tokens=len(self.prompts[-1]) // 3,
            output_tokens=len(text) // 3,
        )

    @property
    def asked(self) -> int:
        return len(self.prompts)


# --- a fake web for the page reader ---------------------------------------------------


def html(title: str, body: str) -> bytes:
    return (
        f"<html><head><title>{title}</title></head><body>{body}</body></html>".encode()
    )


def prose(words: int = 120) -> str:
    """Enough visible text that a page does not read as script-only."""
    return (
        "<p>" + " ".join(f"practice test question {n}." for n in range(words)) + "</p>"
    )


@asynccontextmanager
async def serving(
    web: ReplayWeb, resolver: FakeResolver | None = None
) -> AsyncGenerator[SafeClient]:
    """The repo's real ``SafeClient`` over an in-memory web: no network."""
    clock = VirtualClock()
    async with web.client() as client:
        yield SafeClient(client, resolver or FakeResolver(), None, monotonic=clock.now)


# --- a small world: recordings, labels and a tree on disk -----------------------------


@dataclass(frozen=True)
class Case:
    """One recorded URL with its reference label and the rule's suggestion."""

    exam: str
    url: str
    reference: LabelValue
    rule: LabelValue
    title: str = ""


DUMP_LIMIT = 20  # a recorded search holds at most this many hits


def world_recordings(cases: list[Case]) -> Recordings:
    """One search dump per 20 hits, so a world can be bigger than one results page."""
    exams = sorted({c.exam for c in cases})
    groups = {e: [c for c in cases if c.exam == e] for e in exams}
    ids = [
        (exam, f"{exam}-{k + 1:02d}")
        for exam, group in groups.items()
        for k in range(-(-len(group) // DUMP_LIMIT))
    ]
    rec = Recordings(queries=queries(*[query for _, query in ids]))
    exam_of = dict(ids_by_query := {query: exam for exam, query in ids})
    rec.queries = rec.queries.model_copy(
        update={
            "queries": tuple(
                q.model_copy(update={"exam": exam_of[q.id]})
                for q in rec.queries.queries
            )
        }
    )
    assert ids_by_query
    for exam, query in ids:
        group = groups[exam]
        k = int(query.rsplit("-", 1)[1]) - 1
        chunk = group[k * DUMP_LIMIT : (k + 1) * DUMP_LIMIT]
        dump = search(query, "tavily", 1, [c.url for c in chunk])
        titled = dump.model_copy(
            update={
                "hits": tuple(
                    hit.model_copy(update={"title": c.title or hit.title})
                    for hit, c in zip(dump.hits, chunk, strict=True)
                )
            }
        )
        put(rec, titled)
    rec.labels = [
        label(c.exam, c.url, c.reference, suggested=c.rule, confirmed=True)
        for c in cases
    ]
    return rec


def world_tree(root: Path, cases: list[Case]) -> Path:
    """Write ``cases`` as a real dumps tree under ``root`` and return ``root``."""
    write(root, world_recordings(cases))
    return root


def cases(
    count: int, *, exam: str = "sat", reference: LabelValue = "hub"
) -> list[Case]:
    return [
        Case(
            exam,
            f"https://site{n % 7}.example/{exam}/page{n:03d}",
            reference,
            "irrelevant",
        )
        for n in range(count)
    ]
