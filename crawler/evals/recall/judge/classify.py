"""The two classifiers: one client for both providers, the prompt, batching and answers.

Why one client: Gemini is already called through its OpenAI-compatible endpoint, so the
second provider (OpenAI) differs only by endpoint, key variable and model name. Both
classifiers get the same instruction text, built only from ``definitions.yaml``, and
the same batches (SC-013): a difference between them is then the models', not the
prompt's.

The overload handling is the draft judge's, moved here unchanged: a 429 or 5xx is
retried after growing waits (or the server's ``Retry-After``), and a run stops after
``STOP_AFTER`` batches in a row that stay overloaded, because more requests into an
overload only add refusals. Every finished batch is appended to ``verdicts.jsonl``
before the next one is sent, so a paid answer survives a crash and ``--resume`` sends
only what is missing.

Keys come from the environment and are never printed, logged or written: they live in
a field excluded from ``repr`` and no log line is built from a request.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import time
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from crawler.contracts import Contract, clip, redact_url
from crawler.evals.recall.cli import Precondition
from crawler.evals.recall.judge.items import (
    LABEL_VALUES,
    ItemKey,
    JudgedItem,
    LabelDefinitions,
)
from crawler.evals.recall.progress import HEARTBEAT_S, Progress, log
from crawler.evals.recall.recordings import ConfidenceLevel, LabelValue
from crawler.guard import sanitise_for_model

ClassifierName = Literal["a", "b"]

# Status codes worth waiting for. A 503 "high demand" lasted over 15 minutes on two
# models on 2026-12-20, so one 5 s retry cannot ride it out: wait in growing steps.
# The steps are a guess, not a measurement; Retry-After wins when the server sends it.
BUSY = frozenset({429, 500, 502, 503, 504})
BACKOFF_S = (5.0, 30.0, 120.0)
RETRY_AFTER_MAX_S = 300.0
# Only these mean "the service is overloaded" rather than "this request is broken".
OVERLOADED = frozenset({429, 503})
STOP_AFTER = 3  # batches in a row that stay overloaded after every retry
# A request that is wrong in itself (bad key, unknown model, bad parameter) fails the
# same way every time: stop that classifier at once rather than repeat it.
FATAL = frozenset({400, 401, 403, 404})

BATCH_TOKENS = 30_000
BATCH_ITEMS = 40
EXCERPT_CHARS = 2_000
CHARS_PER_TOKEN = 3  # an overestimate for Latin text, which is the safe side of a cap
TITLE_CHARS = 200
REASON_CHARS = 80
READ_TIMEOUT_S = 120.0
CONNECT_TIMEOUT_S = 15.0

# Why an item has no verdict (data-model.md). ``overloaded`` and ``request_failed`` are
# a batch that was tried and failed; ``overloaded_not_tried`` is one never sent.
Cause = Literal[
    "timeout",
    "overloaded",
    "request_failed",
    "malformed",
    "missing_id",
    "duplicate_id",
    "unknown_label",
    "overloaded_not_tried",
]


# --- providers and the client ---------------------------------------------------------


@dataclass(frozen=True)
class Provider:
    name: str
    endpoint: str
    key_env: str
    # JSON mode where the provider documents it for chat completions. Gemini's
    # OpenAI-compatible layer documents structured output through a schema, not this
    # mode, so it is left out there; the answer is validated either way (research R6).
    response_format: Mapping[str, str] | None = None

    @property
    def host(self) -> str:
        return self.endpoint.split("/")[2]


PROVIDERS: dict[ClassifierName, Provider] = {
    "a": Provider(
        "gemini",
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "GEMINI_API_KEY",
    ),
    "b": Provider(
        "openai",
        "https://api.openai.com/v1/chat/completions",
        "OPENAI_API_KEY",
        {"type": "json_object"},
    ),
}


def require_keys(
    env: Mapping[str, str], names: Iterable[ClassifierName] = ("a", "b")
) -> dict[ClassifierName, str]:
    """The key of each classifier, or a refusal that names the variables (exit 7).

    Only names are ever printed. Nothing has been sent when this raises.
    """
    keys: dict[ClassifierName, str] = {}
    missing: list[str] = []
    for name in names:
        value = env.get(PROVIDERS[name].key_env, "")
        if value:
            keys[name] = value
        else:
            missing.append(PROVIDERS[name].key_env)
    if missing:
        raise Precondition(f"set {' and '.join(missing)}; nothing was sent")
    return keys


@dataclass(frozen=True)
class Reply:
    """What one request returned, with what the request log needs."""

    text: str
    status: int = 200
    seconds: float = 0.0
    retries: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None


class Classifier(Protocol):
    """Anything that answers a prompt: the HTTP client, or a fake in a test."""

    @property
    def name(self) -> ClassifierName: ...

    @property
    def model(self) -> str: ...

    async def ask(self, prompt: str) -> Reply:
        """Raise ``httpx.HTTPError`` when no usable reply came."""
        ...


def retry_after(headers: httpx.Headers, default: float) -> float:
    """The server's ``Retry-After`` in seconds, kept within bounds, else ``default``."""
    try:
        value = float(headers.get("retry-after", ""))
    except ValueError:
        return default
    return min(max(value, 0.0), RETRY_AFTER_MAX_S)


def is_overloaded(error: Exception) -> bool:
    return (
        isinstance(error, httpx.HTTPStatusError)
        and error.response.status_code in OVERLOADED
    )


def is_fatal(error: Exception) -> bool:
    return (
        isinstance(error, httpx.HTTPStatusError) and error.response.status_code in FATAL
    )


@dataclass(frozen=True)
class HttpClassifier:
    """One model behind an OpenAI-compatible chat-completions endpoint.

    ``temperature`` is sent when it is a number. Some models ignore it or refuse it
    (Gemini 4 and 3.6+ ignore a custom value, OpenAI reasoning models take only the
    default), so ``None`` leaves it out. A model that refuses a custom value with a 400
    naming ``temperature`` is asked again once without it (a refused request is not
    billed), and ``dropped`` records that, so the report shows what was really sent.
    """

    name: ClassifierName
    model: str
    key: str = field(repr=False)
    client: httpx.AsyncClient
    provider: Provider
    temperature: float | None = 0.0
    backoff: Sequence[float] = BACKOFF_S
    dropped: list[str] = field(default_factory=list, compare=False)

    async def ask(self, prompt: str) -> Reply:
        """One answer for ``prompt``.

        One retry on a timeout. A 429/5xx is retried after each wait in ``backoff`` (or
        the server's ``Retry-After``); after the last wait the status is raised.
        """
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
        }
        if self.temperature is not None:
            body["temperature"] = self.temperature
        if self.provider.response_format is not None:
            body["response_format"] = dict(self.provider.response_format)
        began = time.monotonic()
        timed_out, busy = False, 0
        while True:
            attempt = time.monotonic()
            try:
                reply = await self.client.post(
                    self.provider.endpoint,
                    json=body,
                    headers={"Authorization": f"Bearer {self.key}"},
                )
            except httpx.TimeoutException as error:
                if timed_out:
                    raise
                timed_out = True
                log.warning(
                    "%s %s timed out after %.0fs (%s), retrying once",
                    self.provider.name, self.model, time.monotonic() - attempt,
                    type(error).__name__,
                )  # fmt: skip
                continue
            if reply.status_code in BUSY and busy < len(self.backoff):
                wait = retry_after(reply.headers, self.backoff[busy])
                busy += 1
                log.warning(
                    "%s %s answered %s after %.0fs, retry %d of %d in %.0fs",
                    self.provider.name, self.model, reply.status_code,
                    time.monotonic() - attempt, busy, len(self.backoff), wait,
                )  # fmt: skip
                await asyncio.sleep(wait)
                continue
            if (
                reply.status_code == 400
                and "temperature" in body
                and "temperature" in reply.text.lower()
            ):
                body.pop("temperature")
                self.dropped.append("temperature")
                log.warning(
                    "%s %s refused a custom temperature; asking again without it",
                    self.provider.name, self.model,
                )  # fmt: skip
                continue
            reply.raise_for_status()
            return _reply(reply, time.monotonic() - began, busy + timed_out)


def _reply(response: httpx.Response, seconds: float, retries: int) -> Reply:
    """The text and usage of a 2xx chat-completions answer; empty text when absent."""
    text, usage = "", {}
    try:
        data = response.json()
        content = data["choices"][0]["message"]["content"]
        text = content if isinstance(content, str) else ""
        usage = data.get("usage") or {}
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        pass
    return Reply(
        text=text,
        status=response.status_code,
        seconds=seconds,
        retries=retries,
        input_tokens=_count(usage, "prompt_tokens"),
        output_tokens=_count(usage, "completion_tokens"),
    )


def _count(usage: object, name: str) -> int | None:
    value = usage.get(name) if isinstance(usage, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


# --- the prompt -----------------------------------------------------------------------


def build_instructions(definitions: LabelDefinitions) -> str:
    """The text both classifiers get before the items (``definitions.yaml`` only)."""
    labels = "\n".join(f"- {name}: {definitions.labels[name]}" for name in LABEL_VALUES)
    rules = "\n".join(f"{n}. {rule}" for n, rule in enumerate(definitions.rules, 1))
    examples = "\n".join(
        f"- exam {e.exam}, {redact_url(e.url)} -> {e.label} ({e.why})"
        for e in definitions.examples
    )
    return (
        "You label web pages found while searching for past exam papers.\n"
        "For each item below choose one label.\n\n"
        f"Labels:\n{labels}\n\nRules:\n{rules}\n\n"
        + (f"Worked examples:\n{examples}\n\n" if examples else "")
        + "Reply with JSON only, no other text, in this shape:\n"
        '{"items": [{"id": "i01", "label": "exam_file", "confidence": "high", '
        '"reason": "five words"}]}\n'
        "Give exactly one entry for every id. confidence is high or low: use low "
        "when you are not sure.\n"
    )


def render_item(entry_id: str, item: JudgedItem, text_limit: int) -> str:
    """One item as the models see it. Web text is cleaned again and marked as data."""
    title = clip(sanitise_for_model(item.title), TITLE_CHARS)
    page = item.page
    if page is not None and page.status == "read":
        body = sanitise_for_model(page.text)[: max(text_limit, 0)]
        heading = clip(sanitise_for_model(page.title), TITLE_CHARS)
        shown = f"<page>\n{heading}\n{body}\n</page>"
    else:
        reason = page.not_read_reason if page is not None else "not looked up"
        shown = f"not read ({reason})"
    return (
        f"[{entry_id}]\nexam: {item.exam}\nfound by: {item.detail}\n"
        f"url: {redact_url(item.url)}\ntitle: {title}\npage: {shown}\n"
    )


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


# --- batches --------------------------------------------------------------------------


@dataclass(frozen=True)
class Entry:
    id: str
    item: JudgedItem
    excerpt_cut: bool = False


@dataclass(frozen=True)
class Batch:
    batch_id: str
    exam: str
    pass_no: Literal[1, 2]
    entries: tuple[Entry, ...]
    prompt: str
    tokens_est: int


def _entry_id(position: int) -> str:
    return f"i{position:02d}"


def _batch(
    instructions: str,
    exam: str,
    pass_no: Literal[1, 2],
    members: Sequence[tuple[JudgedItem, int]],
    cut: bool = False,
) -> Batch:
    """``members`` pairs each item with the text limit it is shown with."""
    entries = tuple(
        Entry(_entry_id(n), item, excerpt_cut=cut)
        for n, (item, _) in enumerate(members, 1)
    )
    blocks = [
        render_item(entry.id, entry.item, limit)
        for entry, (_, limit) in zip(entries, members, strict=True)
    ]
    prompt = instructions + "\nItems:\n\n" + "\n".join(blocks)
    digest = hashlib.sha256(
        "\n".join(e.item.url for e in entries).encode("utf-8")
    ).hexdigest()[:8]
    return Batch(
        f"p{pass_no}-{exam}-{digest}",
        exam,
        pass_no,
        entries,
        prompt,
        estimate_tokens(prompt),
    )


def make_batches(
    items: Iterable[JudgedItem],
    definitions: LabelDefinitions,
    *,
    max_tokens: int = BATCH_TOKENS,
    max_items: int = BATCH_ITEMS,
    excerpt_chars: int = EXCERPT_CHARS,
    pass_no: Literal[1, 2] = 1,
) -> list[Batch]:
    """Pack items, one exam at a time, until the next would pass a cap (FR-008).

    The size is estimated in characters ÷ 3 and includes the instructions. An item that
    cannot fit on its own is sent alone with its page text cut, and its verdicts say so
    (``excerpt_cut``). Answers are matched by id, so the order in a batch is only for
    the reader.
    """
    instructions = build_instructions(definitions)
    base = estimate_tokens(instructions)
    by_exam: dict[str, list[JudgedItem]] = defaultdict(list)
    for item in sorted(items, key=lambda i: i.key):
        by_exam[item.exam].append(item)
    batches: list[Batch] = []
    for exam, group in by_exam.items():
        current: list[tuple[JudgedItem, int]] = []
        used = base
        for item in group:
            cost = estimate_tokens(render_item("i00", item, excerpt_chars)) + 1
            if base + cost > max_tokens:  # too big for any batch: alone, text cut
                if current:
                    batches.append(_batch(instructions, exam, pass_no, current))
                    current, used = [], base
                bare = estimate_tokens(render_item("i00", item, 0)) + 1
                # two tokens of margin: each piece of the sum is rounded up on its own
                room = max((max_tokens - base - bare - 2) * CHARS_PER_TOKEN, 0)
                batches.append(
                    _batch(instructions, exam, pass_no, [(item, room)], cut=True)
                )
                continue
            if current and (used + cost > max_tokens or len(current) >= max_items):
                batches.append(_batch(instructions, exam, pass_no, current))
                current, used = [], base
            current.append((item, excerpt_chars))
            used += cost
        if current:
            batches.append(_batch(instructions, exam, pass_no, current))
    return batches


# --- answers --------------------------------------------------------------------------


class Verdict(Contract):
    """One classifier's answer for one item. ``label`` is ``None`` for no verdict."""

    classifier: ClassifierName
    model: str
    exam: str
    url: str
    label: LabelValue | None
    confidence: ConfidenceLevel
    reason: str = Field(max_length=REASON_CHARS)  # about five words, or the cause
    batch_id: str
    excerpt_cut: bool = False
    pass_no: Literal[1, 2] = 1

    @property
    def key(self) -> ItemKey:
        return (self.exam, self.url)


class RawItem(BaseModel):
    """One entry of a model's reply, as lenient as the reply: a bad label is a bad
    verdict for that item, not a lost batch (contracts/model-answer.schema.json)."""

    model_config = ConfigDict(extra="ignore")

    id: str
    label: str | None = None
    confidence: str | None = None
    reason: str | None = None


def _word(value: str | None) -> str:
    return (value or "").strip().lower()


def parse_reply(text: str) -> list[RawItem] | None:
    """The entries of ``{"items": [...]}``; ``None`` when the reply is not that.

    A fenced block is accepted. An entry that is not an object with an id is dropped,
    so its item will read as a missing id.
    """
    body = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        data = json.loads(body)
    except ValueError:
        return None
    rows = data.get("items") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None
    found: list[RawItem] = []
    for row in rows:
        try:
            found.append(RawItem.model_validate(row))
        except ValidationError:
            continue
    return found


def to_verdicts(
    batch: Batch,
    classifier: Classifier,
    raw: Sequence[RawItem] | None,
    cause: Cause | None = None,
) -> list[Verdict]:
    """One verdict per item, matched by id and never by position.

    ``raw`` is ``None`` when no usable reply came: every item then has no verdict, for
    ``cause``. Otherwise a missing, duplicated or unknown-label answer gives that item
    no verdict, and a confidence that is missing, invalid or from a page that was not
    read counts as ``low`` (FR-002).
    """
    by_id: dict[str, list[RawItem]] = defaultdict(list)
    for answer in raw or ():
        by_id[answer.id].append(answer)
    verdicts: list[Verdict] = []
    for entry in batch.entries:
        item = entry.item
        label: LabelValue | None = None
        confidence: ConfidenceLevel = "low"
        reason = cause or "malformed"
        if raw is not None:
            answers = by_id.get(entry.id, [])
            if not answers:
                reason = "missing_id"
            elif len(answers) > 1:
                reason = "duplicate_id"
            elif (word := _word(answers[0].label)) not in LABEL_VALUES:
                reason = "unknown_label"
            else:
                answer = answers[0]
                label = next(v for v in LABEL_VALUES if v == word)
                read = item.page is not None and item.page.status == "read"
                if _word(answer.confidence) == "high" and read:
                    confidence = "high"
                reason = clip(answer.reason or "", REASON_CHARS)
        verdicts.append(
            Verdict(
                classifier=classifier.name,
                model=classifier.model,
                exam=item.exam,
                url=item.url,
                label=label,
                confidence=confidence,
                reason=reason,
                batch_id=batch.batch_id,
                excerpt_cut=entry.excerpt_cut,
                pass_no=batch.pass_no,
            )
        )
    return verdicts


# --- the run's files ------------------------------------------------------------------


class RequestRecord(Contract):
    """One line of the request log: what was asked and how it went (FR-013).

    Units are in the names: ``seconds`` is the whole time to an answer including any
    waits, ``prompt_tokens_est`` is characters ÷ 3, the token counts are the provider's.
    """

    batch_id: str
    classifier: ClassifierName
    model: str
    items: int
    prompt_tokens_est: int
    seconds: float
    status: int | None
    retries: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    outcome: str  # "ok", or the cause the batch failed for


class RunStore:
    """``verdicts.jsonl``, ``requests.jsonl`` and ``plan.json`` of one run directory.

    Appended per finished batch. When an item has several rows (a retry after a resume),
    the last one wins.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.verdicts_path = directory / "verdicts.jsonl"
        self.requests_path = directory / "requests.jsonl"
        self.plan_path = directory / "plan.json"

    def _append(self, path: Path, lines: Iterable[str]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.writelines(f"{line}\n" for line in lines)

    def append_verdicts(self, verdicts: Iterable[Verdict]) -> None:
        self._append(self.verdicts_path, (v.model_dump_json() for v in verdicts))

    def append_request(self, record: RequestRecord) -> None:
        self._append(self.requests_path, [record.model_dump_json()])

    def write_plan(self, plan: Mapping[str, object]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        text = json.dumps(plan, indent=2, sort_keys=True, ensure_ascii=False)
        self.plan_path.write_text(text + "\n", encoding="utf-8")

    def load_verdicts(self) -> list[Verdict]:
        if not self.verdicts_path.is_file():
            return []
        return [
            Verdict.model_validate_json(line)
            for line in self.verdicts_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def load_requests(self) -> list[RequestRecord]:
        if not self.requests_path.is_file():
            return []
        return [
            RequestRecord.model_validate_json(line)
            for line in self.requests_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def latest(self) -> dict[tuple[ClassifierName, int, str, str], Verdict]:
        """The last row for each (classifier, pass, exam, url)."""
        return {(v.classifier, v.pass_no, *v.key): v for v in self.load_verdicts()}

    def answered(self, classifier: ClassifierName, pass_no: int) -> set[ItemKey]:
        """Items this classifier has a label for in this pass: a resume skips them."""
        return {
            (exam, url)
            for (name, number, exam, url), v in self.latest().items()
            if name == classifier and number == pass_no and v.label is not None
        }


# --- running one classifier -----------------------------------------------------------


@dataclass
class ClassifierRun:
    classifier: ClassifierName
    sent: int = 0  # requests that got a reply
    failed: int = 0  # batches that ended without a usable reply
    not_tried: list[Batch] = field(default_factory=list)
    stopped: str | None = None  # why the run ended early, if it did


def _cause(error: Exception) -> Cause:
    if isinstance(error, httpx.TimeoutException):
        return "timeout"
    return "overloaded" if is_overloaded(error) else "request_failed"


async def run_classifier(
    classifier: Classifier,
    batches: Sequence[Batch],
    store: RunStore,
    *,
    stop_after: int = STOP_AFTER,
    heartbeat_s: float = HEARTBEAT_S,
) -> ClassifierRun:
    """Send ``batches`` one at a time, saving each answer before the next request.

    The run ends early after ``stop_after`` overloaded batches in a row, or after one
    fatal error (a bad key or model repeats forever). The batches not tried are saved as
    "no verdict: overloaded_not_tried" so the report counts them; a resume sends them.
    """
    name = f"judge {classifier.name}"
    progress, outcome = Progress(), ClassifierRun(classifier.name)
    overloaded_in_a_row = 0
    progress.phase(name, len(batches))
    async with progress.heartbeat(heartbeat_s):
        for index, batch in enumerate(batches):
            label = f"{batch.batch_id} ({len(batch.entries)} items)"
            error: Exception | None = None
            reply: Reply | None = None
            try:
                with progress.unit(label) as unit:
                    reply = await classifier.ask(batch.prompt)
                    unit.outcome = (
                        f"HTTP {reply.status}, {reply.retries} retries, "
                        f"{reply.input_tokens}/{reply.output_tokens} tokens in/out"
                    )
            except (httpx.HTTPError, ValueError) as caught:
                error = caught  # Progress.unit already logged the failure
            if reply is not None:
                outcome.sent += 1
                raw = parse_reply(reply.text)
                verdicts = to_verdicts(batch, classifier, raw, "malformed")
                result = "ok" if raw is not None else "malformed"
                overloaded_in_a_row = 0
                status: int | None = reply.status
            else:
                assert error is not None
                cause = _cause(error)
                verdicts = to_verdicts(batch, classifier, None, cause)
                result, outcome.failed = cause, outcome.failed + 1
                overloaded_in_a_row = (
                    overloaded_in_a_row + 1 if is_overloaded(error) else 0
                )
                status = (
                    error.response.status_code
                    if isinstance(error, httpx.HTTPStatusError)
                    else None
                )
            store.append_verdicts(verdicts)
            store.append_request(
                RequestRecord(
                    batch_id=batch.batch_id,
                    classifier=classifier.name,
                    model=classifier.model,
                    items=len(batch.entries),
                    prompt_tokens_est=batch.tokens_est,
                    seconds=reply.seconds if reply else 0.0,
                    status=status,
                    retries=reply.retries if reply else 0,
                    input_tokens=reply.input_tokens if reply else None,
                    output_tokens=reply.output_tokens if reply else None,
                    outcome=result,
                )
            )
            stop = None
            if error is not None and is_fatal(error):
                stop = f"{classifier.model} refused the request ({status}); stopping"
            elif overloaded_in_a_row >= stop_after:
                stop = (
                    f"{classifier.model} stayed overloaded for {overloaded_in_a_row} "
                    "batches in a row; stopping. Rerun later with --resume"
                )
            if stop is not None:
                outcome.stopped = stop
                outcome.not_tried = list(batches[index + 1 :])
                log.error(
                    "%s: %s (%d batches not tried)", name, stop, len(outcome.not_tried)
                )
                for batch_left in outcome.not_tried:
                    store.append_verdicts(
                        to_verdicts(
                            batch_left, classifier, None, "overloaded_not_tried"
                        )
                    )
                break
    return outcome


def not_tried_count(runs: Collection[ClassifierRun]) -> int:
    return sum(len(run.not_tried) for run in runs)
