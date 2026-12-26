"""E0: how accurate is the validator on real files a person already verified?

The gold set is only what the exam pipeline already holds: files from **approved**
sources, with the role a reviewer approved them for (research R17). E0 never downloads,
and never writes to the blob store. Each file is served to the real ``probe_url`` and
``sample_content`` through an in-memory transport, so the whole path a crawl uses runs:
type checks, the PDF worker, structure, language and key status.

Why the classifier is cached: it is the one step that needs a paid model. Offline, E0
replays the predictions of the last ``--online`` run, keyed by the file's hash and the
prompt version. A file with no cached prediction is **not** handed its expected page
type (that would make the eval grade itself): it is counted as
``classifier_missing`` and left out of every rate.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from collections import Counter
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TypeVar, cast

import httpx
import yaml

from crawler.classify import SYSTEM as CLASSIFIER_PROMPT
from crawler.classify import ClassifierError, prompt_for
from crawler.config import RunConfig
from crawler.contracts import (
    CheckResult,
    KeyStatus,
    PageType,
    ProbeResult,
    SampleResult,
    ToolError,
    UrlInput,
    domain_of,
    normalise_url,
)
from crawler.evals.recall.progress import Progress, log, run_log
from crawler.evals.recall.recordings import (
    E0Group,
    E0Metrics,
    E0Miss,
    EvalResult,
    RateInterval,
    RecordingError,
    Role,
    dumps_lock,
    redact_url,
)
from crawler.evals.replay import FixedResolver, VirtualClock, VirtualReserve
from crawler.evals.structure import rate
from crawler.guard import SeenUrls
from crawler.harvest import is_document_url
from crawler.lexicon import load_lexicon
from crawler.netsafe import SafeClient
from crawler.probe import RobotsCache, probe_url
from crawler.runstate import (
    Classification,
    Classifier,
    Database,
    LanguageDetector,
    RunState,
    Services,
)
from crawler.sample import LinguaDetector, sample_content
from crawler.slots import HostSlots
from crawler.tracing import Tracing
from pipeline.manifests import LedgerError, LedgerState, replay_ledger
from pipeline.manifests import read_ledger as events_in

T = TypeVar("T")

ROLES: tuple[Role, ...] = ("paper", "key", "index_page")
RUN_ID = "cr_20260101T000000_e000"
PUBLIC_ADDRESS = "23.10.20.30"
FIXED_TIME = datetime(2026, 1, 1, tzinfo=UTC)
CLASSIFIER_CACHE = "e0-classifier.json"
CLASSIFIER_LOCK_DIR = "e0-classifier-lock"
# A synthetic page stands in for an HTTP origin only in tests; real runs read the blob.
DEFAULT_MEDIA_TYPE = "application/octet-stream"


class BlobStoreMissing(RuntimeError):
    """No local blob store (or ledger) to read the gold files from."""


# --- gold set -------------------------------------------------------------------------


@dataclass(frozen=True)
class GoldFile:
    exam: str
    role: Role
    url: str
    sha256: str
    content_type: str
    expected_language: str | None
    # A key or an index page is often approved for several editions.
    edition_ids: tuple[str, ...] = ()
    edition_papers: tuple[str, ...] = ()


def read_ledger(path: Path) -> LedgerState:
    """The pipeline ledger, folded by the pipeline's own rules.

    Reusing its reader and fold means a torn final line, a later rejection and a
    reopened review mean the same here as in the pipeline.
    """
    if not path.is_file():
        raise BlobStoreMissing(f"no ledger at {path}")
    try:
        return replay_ledger(events_in(path))
    except LedgerError as error:
        raise RecordingError(f"damaged ledger: {error}") from None


def exam_languages(catalog: Path) -> dict[str, str]:
    data = yaml.safe_load(catalog.read_text(encoding="utf-8")) or {}
    return {
        str(exam): str(body["language"])
        for exam, body in (data.get("exams") or {}).items()
        if isinstance(body, dict) and body.get("language")
    }


def exam_domains(catalog: Path) -> dict[str, tuple[str, ...]]:
    """Each catalog exam's official domains (an allowlist the maintainer confirmed)."""
    data = yaml.safe_load(catalog.read_text(encoding="utf-8")) or {}
    return {
        str(exam): tuple(str(d).lower() for d in body.get("domains") or ())
        for exam, body in (data.get("exams") or {}).items()
        if isinstance(body, dict)
    }


_SHA256 = re.compile(r"[0-9a-f]{64}")


def blob_path(blob_root: Path, sha256: str) -> Path:
    """Where a stored file sits; a ledger value that is not a digest names no path."""
    if not _SHA256.fullmatch(sha256):
        raise RecordingError(f"not a SHA-256 digest in the ledger: {sha256[:80]!r}")
    return blob_root / "raw" / sha256


def read_blob(blob_root: Path, sha256: str) -> bytes:
    """The stored bytes, refused when they do not hash to their name.

    The blob store has the same check, but the crawler may not import it (its guard
    keeps every blob writer out of reach), so E0 repeats the read half.
    """
    data = blob_path(blob_root, sha256).read_bytes()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise RecordingError(f"stored bytes do not match their name {sha256}")
    return data


def gold_files(
    ledger: LedgerState,
    blob_root: Path,
    languages: dict[str, str],
) -> tuple[list[GoldFile], list[str]]:
    """Approved paper, key and index-page files that sit in the blob store.

    Only approvals the ledger still holds count: a later rejection or a reopened review
    removes the file. Returns the gold list (sorted, so two runs agree) and the URLs
    whose blob is absent, which are reported, not guessed. Two gold files with one URL
    are refused, because everything after this step looks a file up by its URL.
    """
    found: list[GoldFile] = []
    absent: list[str] = []
    for source in ledger.sources.values():
        editions: dict[tuple[str, Role], list[str]] = {}
        for approval in source.approvals.values():
            if approval.role in ROLES:
                exam = approval.edition_id.split("-")[0]
                editions.setdefault((exam, approval.role), []).append(
                    approval.edition_id
                )
        fetched = [f for f in source.fetches if f.outcome == "fetched"]
        if not editions or not fetched:
            continue
        sha = str(fetched[-1].sha256)
        if not blob_path(blob_root, sha).is_file():
            absent.append(source.url)
            continue
        for (exam, role), edition_ids in editions.items():
            found.append(
                GoldFile(
                    exam=exam,
                    role=role,
                    url=normalise_url(source.url),
                    sha256=sha,
                    content_type=fetched[-1].media_type or DEFAULT_MEDIA_TYPE,
                    expected_language=languages.get(exam),
                    edition_ids=tuple(sorted(edition_ids)),
                )
            )
    repeated = [url for url, n in Counter(f.url for f in found).items() if n > 1]
    if repeated:
        raise RecordingError(
            f"{len(repeated)} URLs have more than one approved gold file, "
            f"first: {redact_url(sorted(repeated)[0])[0]}"
        )
    papers: dict[str, set[str]] = {}
    for file in found:
        if file.role == "paper":
            for edition in file.edition_ids:
                papers.setdefault(edition, set()).add(file.url)
    with_papers = [
        replace(
            file,
            edition_papers=tuple(
                sorted(set().union(*(papers.get(e, set()) for e in file.edition_ids)))
            ),
        )
        if file.role == "index_page"
        else file
        for file in found
    ]
    with_papers.sort(key=lambda f: (f.exam, f.role, f.url, f.sha256))
    return with_papers, sorted(absent)


def gold_version(gold: list[GoldFile]) -> str:
    """The hash of the gold list (URL, hash, role): E0's ``recordings_version``."""
    digest = hashlib.sha256()
    for file in sorted(gold, key=lambda f: (f.url, f.sha256, f.role)):
        digest.update(f"{file.url}\t{file.sha256}\t{file.role}\n".encode())
    return digest.hexdigest()[:16]


# --- classifier prediction cache ------------------------------------------------------


def prompt_version(model: str | None = None) -> str:
    """Everything that shapes a prediction besides the file: model and both prompts.

    The user message is hashed as rendered with fixed placeholders, so a change to its
    template counts as a new version too.
    """
    model = model or RunConfig.model_validate({"run_id": RUN_ID}).classifier_model.model
    user = prompt_for("<title>", "https://page.example/", "<text>")
    parts = json.dumps([model, CLASSIFIER_PROMPT, user])
    return hashlib.sha256(parts.encode()).hexdigest()[:12]


class PredictionCache:
    """Predictions of ``--online`` runs: ``sha256:prompt_version`` -> labels."""

    def __init__(self, path: Path, version: str | None = None) -> None:
        self.path = path
        self.version = version or prompt_version()
        self.entries: dict[str, dict[str, Any]] = {}
        self.load()

    def load(self) -> None:
        if self.path.is_file():
            self.entries = json.loads(self.path.read_text(encoding="utf-8"))

    def _key(self, sha256: str) -> str:
        return f"{sha256}:{self.version}"

    def get(self, sha256: str) -> Classification | None:
        found = self.entries.get(self._key(sha256))
        return Classification(**found) if found else None

    def put(self, sha256: str, labels: Classification) -> None:
        self.entries[self._key(sha256)] = dict(labels.__dict__)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Replaced in one step: an interrupted save must not cost paid predictions.
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(
            json.dumps(self.entries, sort_keys=True, indent=1), encoding="utf-8"
        )
        os.replace(tmp, self.path)


def _empty_labels() -> Classification:
    return Classification(None, 0.0, None, 0.0, None, 0.0, 0, 0)


class CachedClassifier:
    """Replays cached predictions; a file without one is reported, never guessed."""

    def __init__(self, cache: PredictionCache, by_url: dict[str, str]) -> None:
        self.cache = cache
        self.by_url = by_url
        self.missing: set[str] = set()

    async def classify(self, title: str, url: str, text: str) -> Classification:
        sha = self.by_url[normalise_url(url)]
        found = self.cache.get(sha)
        if found is None:
            self.missing.add(sha)
            return _empty_labels()
        return found


def _passing_api_errors() -> tuple[type[Exception], ...]:
    """Provider errors that say nothing about the next file (timeout, 429, 5xx).

    A bad key or an unpaid account is not here: it would fail every file, so it stops
    the run.
    """
    import anthropic

    return (
        anthropic.APIConnectionError,
        anthropic.RateLimitError,
        anthropic.InternalServerError,
    )


class RecordingClassifier:
    """Calls the real classifier and stores each prediction (``--online``).

    Why it saves after every call and tolerates a bad answer: each call is paid, and
    one reply that does not match the schema must not discard the others. A file whose
    reply failed is left out like any file with no prediction (``missing``, reported)
    and is retried by the next ``--online`` run, which reuses every kept prediction.
    """

    def __init__(
        self, real: Classifier, cache: PredictionCache, by_url: dict[str, str]
    ) -> None:
        self.real = real
        self.cache = cache
        self.by_url = by_url
        self.missing: set[str] = set()
        self.reused = 0
        self.failures: dict[str, str] = {}

    async def classify(self, title: str, url: str, text: str) -> Classification:
        sha = self.by_url[normalise_url(url)]
        kept = self.cache.get(sha)
        if kept is not None:
            self.reused += 1
            return kept
        try:
            labels = await self.real.classify(title, url, text)
        except (ClassifierError, *_passing_api_errors()) as error:
            self.missing.add(sha)
            self.failures[sha] = str(error)
            log.warning("no prediction for %s: %s", redact_url(url)[0], error)
            return _empty_labels()
        self.cache.put(sha, labels)
        self.cache.save()
        return labels


class AssumedClassifier:
    """Diagnostic only: hands each file its verified role's page type."""

    def __init__(self, roles: dict[str, Role]) -> None:
        self.roles = roles
        self.missing: set[str] = set()

    async def classify(self, title: str, url: str, text: str) -> Classification:
        role = self.roles[normalise_url(url)]
        page_type = {
            "paper": PageType.PAST_PAPER,
            "key": PageType.ANSWER_KEY,
            "index_page": PageType.ARTICLE,
        }[role]
        return Classification(
            "exam_body", 0.9, page_type.value, 0.9, "other", 0.8, 0, 0
        )


# --- serving files to the real tools --------------------------------------------------


class NoStore(Database):
    """E0 has no database: every read of a URL's earlier status finds nothing."""

    def __init__(self) -> None:
        self._lock = None  # type: ignore[assignment]

    async def call(self, fn: Callable[[Any], T]) -> T:
        return cast("T", None)


def blob_handler(
    gold: list[GoldFile], blob_root: Path
) -> Callable[[httpx.Request], httpx.Response]:
    by_url = {file.url: file for file in gold}

    def handler(request: httpx.Request) -> httpx.Response:
        url = normalise_url(
            f"{request.url.scheme}://{request.headers['host']}{request.url.raw_path.decode('ascii')}"
        )
        file = by_url.get(url)
        if file is None:
            return httpx.Response(404, content=b"not found")
        body = blob_path(blob_root, file.sha256).read_bytes()
        return httpx.Response(
            200, headers={"content-type": file.content_type}, content=body
        )

    return handler


@dataclass
class Verdict:
    passed: bool
    reason: str
    sample: SampleResult | None = None
    found_links: tuple[str, ...] = ()
    is_key: bool = False  # the crawler recognised the file as an answer key


async def judge(
    file: GoldFile,
    transport: httpx.AsyncBaseTransport,
    classifier: Classifier,
    detector: LanguageDetector,
) -> Verdict:
    """One file through the real probe and sample checks, as a fresh run."""
    import io

    config = RunConfig.model_validate({"run_id": RUN_ID, "refresh": True})
    seen = SeenUrls(strict=True)
    seen.add(file.url)
    state = RunState(config=config, now=lambda: FIXED_TIME, seen=seen)
    clock = VirtualClock()
    async with httpx.AsyncClient(transport=transport) as client:
        services = Services(
            safe=SafeClient(
                client,
                FixedResolver({}),
                HostSlots(VirtualReserve(clock), clock, config.host_interval_s, 8),
                monotonic=clock.now,
            ),
            lexicon=load_lexicon(),
            tracing=Tracing(RUN_ID, io.StringIO(), env={}),
            db=NoStore(),
            search_client=client,
            search_keys={},
            classifier=classifier,
            detector=detector,
        )
        robots = RobotsCache(services.safety)
        args = UrlInput(url=file.url)
        probe = await probe_url(args, state, services, robots)
        if isinstance(probe, ToolError):
            return Verdict(False, probe.error.value)
        if probe.reachable is not CheckResult.PASSED:
            return Verdict(False, _probe_reason(probe))
        sample = await sample_content(args, state, services, robots)
        if isinstance(sample, ToolError):
            return Verdict(False, sample.error.value)
    # ``seen`` holds the page's links up to the crawler's per-page cap, and harvest
    # keeps the document links among them: a paper must pass both to count as found.
    links = tuple(
        paper
        for paper in file.edition_papers
        if state.seen.knows(paper) and is_document_url(paper) and paper != file.url
    )
    # The run is fresh, so only this file can have marked its site as holding keys.
    is_key = domain_of(file.url) in state.answer_key_domains
    passed = sample.mcq is CheckResult.PASSED
    reason = (
        "passed" if passed else (sample.reason.value if sample.reason else "mcq_failed")
    )
    return Verdict(passed, reason, sample, links, is_key)


def _probe_reason(probe: ProbeResult) -> str:
    return probe.reason.value if probe.reason else "unreachable"


# --- the run --------------------------------------------------------------------------


@dataclass
class E0Run:
    result: EvalResult
    gold: list[GoldFile]
    absent: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)


async def run_e0(
    gold: list[GoldFile],
    blob_root: Path,
    *,
    classifier: Classifier,
    mode: Literal["cached", "live", "assumed"],
    detector: LanguageDetector | None = None,
    exam: str | None = None,
    now: datetime | None = None,
    absent: list[str] | None = None,
) -> E0Run:
    """Judge every gold file and compute the E0 metrics (FR-004b, FR-004c)."""
    chosen = sorted(
        (f for f in gold if exam is None or f.exam == exam),
        key=lambda f: (f.exam, f.role, f.url, f.sha256),
    )
    transport = httpx.MockTransport(blob_handler(chosen, blob_root))
    language_detector = detector or LinguaDetector()
    verdicts: dict[tuple[str, str], Verdict] = {}
    progress = Progress()
    progress.phase("E0 files", len(chosen))
    async with progress.heartbeat():
        for file in chosen:
            label = f"{file.exam} {file.role} {redact_url(file.url)[0]}"
            with progress.unit(label) as unit:
                # Checked here, not while serving: the fetch code may turn an error
                # into a miss.
                read_blob(blob_root, file.sha256)
                verdict = await judge(file, transport, classifier, language_detector)
                verdicts[(file.url, file.sha256)] = verdict
                unit.outcome = verdict.reason
    missing = set(getattr(classifier, "missing", set()))
    excluded = [f.url for f in chosen if f.sha256 in missing]
    kept = [f for f in chosen if f.sha256 not in missing]
    groups: dict[tuple[str, Role], list[GoldFile]] = {}
    for file in kept:
        groups.setdefault((file.exam, file.role), []).append(file)
    group_rows: list[E0Group] = []
    misses: list[E0Miss] = []
    totals: Counter[Role] = Counter()
    passes: Counter[Role] = Counter()
    paper_language = [0, 0]
    keys_located = [0, 0]
    harvest = [0, 0]
    for (group_exam, role), files in sorted(groups.items()):
        reasons: Counter[str] = Counter()
        matched = 0
        for file in files:
            verdict = verdicts[(file.url, file.sha256)]
            ok = _matches(file, verdict)
            totals[role] += 1
            passes[role] += int(verdict.passed)
            if role == "paper":
                _paper_extras(file, verdict, paper_language, keys_located)
            if role == "index_page":
                harvest[0] += len(file.edition_papers)
                harvest[1] += len(verdict.found_links)
            if ok:
                matched += 1
                continue
            reason = _miss_reason(role, verdict)
            reasons[reason] += 1
            sample = verdict.sample
            misses.append(
                E0Miss(
                    url=redact_url(file.url)[0],
                    role=role,
                    reason=reason,
                    item_count=sample.item_count if sample else None,
                    choice_counts=sample.choice_counts if sample else None,
                )
            )
        group_rows.append(
            E0Group(
                exam=group_exam,
                role=role,
                files=len(files),
                matched=matched,
                misses=len(files) - matched,
                miss_reasons=dict(sorted(reasons.items())),
            )
        )
    misses.sort(key=lambda m: (m.role, m.url))
    measured = {
        "paper_recall": rate(passes["paper"], totals["paper"]),
        "key_false_pass_rate": rate(passes["key"], totals["key"]),
        "index_false_pass_rate": rate(passes["index_page"], totals["index_page"]),
        "language_accuracy": rate(paper_language[1], paper_language[0]),
        "key_located_rate": rate(keys_located[1], keys_located[0]),
        "index_harvest_recall": rate(harvest[1], harvest[0]),
    }
    rates = {name: r for name, r in measured.items() if r is not None}
    metrics = E0Metrics(
        groups=tuple(group_rows),
        misses=tuple(misses),
        **{name: round(r.value, 4) for name, r in rates.items()},
        intervals={
            name: RateInterval(
                part=r.part, whole=r.whole, low=round(r.low, 4), high=round(r.high, 4)
            )
            for name, r in rates.items()
        },
        classifier=mode,
        classifier_missing=len(excluded),
    )
    result = EvalResult(
        eval="e0",
        mode="online" if mode == "live" else "replay",
        recordings_version=gold_version(chosen),
        ran_at=now or datetime.now(UTC),
        metrics=metrics,
    )
    return E0Run(result, chosen, sorted(absent or []), sorted(excluded))


def _was_read(verdict: Verdict) -> bool:
    """The file's content was parsed, so a verdict about it rests on evidence."""
    sample = verdict.sample
    return sample is not None and sample.downloadable is CheckResult.PASSED


def _matches(file: GoldFile, verdict: Verdict) -> bool:
    """The expected verdict per role (research R17).

    Not passing is not enough for a key or an index page: a file the checks never got
    to read also does not pass, and would count as right with no evidence.
    """
    if file.role == "paper":
        return verdict.passed
    if verdict.passed or not _was_read(verdict):
        return False
    if file.role == "key":
        return verdict.is_key
    return len(verdict.found_links) == len(file.edition_papers)


def _miss_reason(role: Role, verdict: Verdict) -> str:
    if role == "paper" or not _was_read(verdict):
        return verdict.reason
    if verdict.passed:
        return "false_pass"
    return "key_not_recognised" if role == "key" else "harvest_incomplete"


def _paper_extras(
    file: GoldFile,
    verdict: Verdict,
    language: list[int],
    keys: list[int],
) -> None:
    keys[0] += 1  # every paper counts, read or not (data-model.md)
    sample = verdict.sample
    if sample is None:
        return
    if file.expected_language is not None:
        language[0] += 1
        language[1] += int(
            sample.language.split("-")[0] == file.expected_language.split("-")[0]
        )
    # ``likely`` only says the site has an answer-key page: nothing was located.
    keys[1] += int(sample.key_status in (KeyStatus.LINKED_FILE, KeyStatus.INLINE))


# --- the command ----------------------------------------------------------------------

BLOB_ROOT_ENV = "PIPELINE_BLOB_ROOT"
LEDGER_ENV = "PIPELINE_LEDGER"
CATALOG_ENV = "PIPELINE_CATALOG"


def _with_interval(metrics: E0Metrics, name: str) -> str:
    """One rate as printed: never a bare number when it was measured."""
    value, found = getattr(metrics, name), metrics.intervals.get(name)
    if value is None:
        return "not measured"
    if found is None:
        return f"{value} (recorded without an interval)"
    return (
        f"{value} (95% CI {found.low:.3f} to {found.high:.3f}, "
        f"{found.part}/{found.whole})"
    )


def table(run: E0Run, *, misses: bool) -> str:
    """The printed report: counts per exam and role, then the overall rates."""
    metrics = cast("E0Metrics", run.result.metrics)
    lines = [
        f"E0 validator accuracy ({metrics.classifier} classifier, "
        f"{len(run.gold)} files, version {run.result.recordings_version})",
        f"{'exam':<14}{'role':<12}{'files':>6}{'matched':>9}{'misses':>8}  reasons",
    ]
    for group in metrics.groups:
        reasons = ", ".join(f"{k}={v}" for k, v in group.miss_reasons.items())
        lines.append(
            f"{group.exam:<14}{group.role:<12}{group.files:>6}{group.matched:>9}"
            f"{group.misses:>8}  {reasons}"
        )
    for name in (
        "paper_recall",
        "key_false_pass_rate",
        "index_false_pass_rate",
        "language_accuracy",
        "key_located_rate",
        "index_harvest_recall",
    ):
        lines.append(f"{name:<24}{_with_interval(metrics, name)}")
    if metrics.classifier_missing:
        lines.append(
            f"classifier_missing: {metrics.classifier_missing} files left out of every "
            "rate (run `crawler eval e0 --online`)"
        )
    if run.absent:
        lines.append(f"blob missing for {len(run.absent)} approved files")
    if misses:
        lines.extend(
            f"MISS {m.role:<10} {m.reason:<24} items={m.item_count} {m.url}"
            for m in metrics.misses
        )
    return "\n".join(lines)


def handle_e0(args: Any, env: Any, now: datetime) -> int:
    """``crawler eval e0``: offline by default, paid and approved with ``--online``."""
    import asyncio

    from crawler.evals.recall.cli import (
        NotApproved,
        Precondition,
        UsageProblem,
        emit,
    )

    if args.online and args.assume_classifier:
        raise UsageProblem("--assume-classifier is the offline diagnostic mode")
    blob_root = Path(env.get(BLOB_ROOT_ENV, "./.pipeline-data"))
    # The pipeline's own files are named by the maintainer, never by crawler code: the
    # crawler package is guarded against naming them, even to read them.
    for name in (LEDGER_ENV, CATALOG_ENV):
        if not env.get(name):
            raise Precondition(f"set {name} to the pipeline file E0 reads as data")
    try:
        ledger = read_ledger(Path(env[LEDGER_ENV]))
    except BlobStoreMissing as error:
        raise Precondition(str(error)) from error
    if not (blob_root / "raw").is_dir():
        raise Precondition(f"no blob store at {blob_root} (set {BLOB_ROOT_ENV})")
    languages = exam_languages(Path(env[CATALOG_ENV]))
    gold, absent = gold_files(ledger, blob_root, languages)
    if not gold:
        raise Precondition("no approved files in the blob store")
    by_url = {f.url: f.sha256 for f in gold}
    clf: Classifier
    mode: Literal["cached", "live", "assumed"]
    cache = PredictionCache(blob_root / CLASSIFIER_CACHE)
    lock: AbstractContextManager[None] = nullcontext()
    if args.assume_classifier:
        clf, mode = AssumedClassifier({f.url: f.role for f in gold}), "assumed"
    elif args.online:
        config = RunConfig.model_validate({"run_id": RUN_ID})
        worst = len(gold) * config.classifier_max_cost_usd
        print(
            f"E0 --online: up to {len(gold)} classifier calls with "
            f"{config.classifier_model.model}, at most ${worst:.2f} "
            "(each call is capped by classifier_max_cost_usd).",
            file=sys.stderr,  # stdout holds the result alone, for ``--json``
        )
        answer = args.ask("Approve this spend? [y/N] ")
        if (answer or "").strip().lower() not in {"y", "yes"}:
            raise NotApproved("E0 --online was not approved")
        key = env.get("ANTHROPIC_API_KEY")
        if not key:
            raise Precondition("ANTHROPIC_API_KEY is not set")
        from crawler.classify import ClaudeClassifier

        # One paid run at a time: a second one would pay for the same files again, and
        # its saves would drop this one's.
        lock = dumps_lock(
            blob_root / CLASSIFIER_LOCK_DIR,
            notify=["waiting for another `crawler eval e0 --online`…"],
        )
        clf = RecordingClassifier(
            ClaudeClassifier(config.classifier_model, key), cache, by_url
        )
        mode = "live"
    else:
        if not cache.path.is_file():
            raise Precondition(
                f"no classifier cache at {cache.path}: run `crawler eval e0 --online`"
            )
        clf, mode = CachedClassifier(cache, by_url), "cached"
    with lock, run_log(None):
        cache.load()  # another run may have saved while this one waited
        run = asyncio.run(
            run_e0(
                gold,
                blob_root,
                classifier=clf,
                mode=mode,
                exam=args.exam,
                now=now,
                absent=absent,
            )
        )
    if isinstance(clf, RecordingClassifier):
        print(
            f"E0 --online: {clf.reused} predictions reused, "
            f"{len(clf.failures)} files without a usable reply "
            "(run --online again to retry only those)",
            file=sys.stderr,
        )
    emit(
        args,
        "e0",
        {
            **run.result.model_dump(mode="json"),
            "excluded": len(run.excluded),
            "blob_missing": len(run.absent),
        },
        table(run, misses=args.misses),
        now,
    )
    return 0
