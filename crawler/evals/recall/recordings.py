"""Recording models, URL redaction and the dumps tree (spec 005, FR-021).

Every recording is a replay fixture committed under ``crawler/evals/dumps/``. The models
forbid unknown fields, so a stale or hand-damaged file fails at load instead of being
read as something it is not. Nothing here has room for page text, snippets, question
text or file bytes: only URLs, titles, anchor text, counts, hashes and timestamps.

``redact_url`` here is not ``crawler.contracts.redact_url``. That one masks values for
display and keeps the stored URL intact. This one *drops* secrets, because a recording
is committed and cannot keep them.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import unquote, urlsplit, urlunsplit

import yaml
from pydantic import (
    AfterValidator,
    AwareDatetime,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

from crawler.contracts import (
    CheckResult,
    Contract,
    KeyStatus,
    Kind,
    ReasonCode,
    Title,
)

log = logging.getLogger(__name__)

DUMPS_DIR = Path(__file__).resolve().parents[1] / "dumps"
SIZE_BUDGET_MB = (
    200  # hub pages keep every outbound link: the tree was 17 MB at 727 hubs
)
SIZE_WARN_BYTES = SIZE_BUDGET_MB * 1024 * 1024
# Not part of the manifest: the baseline is derived from it, and the rest are not data.
UNHASHED = frozenset({"baseline.json", "MANIFEST.json", ".lock", "README.md"})

Provider = Literal["tavily", "brave"]
LabelValue = Literal["exam_file", "hub", "irrelevant"]
# Judge provenance (spec 007): classifier "a" is Gemini, "b" is the second provider.
LabelSource = Literal["person", "judge"]
CarryOver = Literal["any", "family", "exact"]
ConfidenceLevel = Literal["high", "low"]
Role = Literal["paper", "key", "index_page"]
Direction = Literal["higher_is_better", "lower_is_better"]
Stage = Literal["gate", "probe", "sampled"]
Verdict = Literal["passed", "failed", "blocked"]
SiteSource = Literal["operator_brave", "operator_tavily", "sitemap", "commoncrawl"]
SearchMethod = Literal[
    "plain_tavily",
    "plain_brave",
    "brave_page2",
    "operator",
    "sitemap",
    "commoncrawl",
]


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


UtcTime = Annotated[AwareDatetime, AfterValidator(_utc)]


class RecordingError(ValueError):
    """A recording is missing, damaged or unsafe. The CLI maps it to exit 7."""


class ManifestMismatch(RecordingError):
    """A recording file's hash differs from ``MANIFEST.json`` (recordings rule 3)."""


# --- redaction and safe names --------------------------------------------------------

_SECRET_PARAM = re.compile(
    r"^((access|auth|id|refresh|api|session)[_-]?token|token|auth|"
    r"(api|access|secret|private)[_-]?key|key|(client[_-]?)?secret|sig|"
    r"signature|password|passwd|session|sessionid|sid|code|credential|jwt|"
    r"expires|policy|key-pair-id|x-amz-.*|x-goog-.*)$",
    re.IGNORECASE,
)
_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def redact_url(url: str) -> tuple[str, bool]:
    """The URL a recording may hold, and whether anything secret was dropped.

    Drops userinfo, the fragment and secret-named query parameters. Scheme, host, path
    and the other parameters stay as they were, so a PDF's path is never altered.
    """
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        raise RecordingError("not a URL") from None
    netloc = parts.netloc.rpartition("@")[2]
    redacted = netloc != parts.netloc
    kept: list[str] = []
    for pair in parts.query.split("&"):
        if not pair:
            continue
        if _SECRET_PARAM.match(unquote(pair.partition("=")[0])):
            redacted = True
        else:
            kept.append(pair)
    clean = urlunsplit((parts.scheme, netloc, parts.path, "&".join(kept), ""))
    return clean, redacted


def has_secret(url: str) -> bool:
    """True when a recorded URL still carries userinfo or a secret parameter."""
    return redact_url(url)[1]


def _no_secret(url: str) -> str:
    if has_secret(url) or "=" in urlsplit(url).fragment:
        raise ValueError("a recorded URL holds a credential: redact it first")
    return url


# Every URL field of a recording. Callers redact before they build a model; the type is
# the backstop, so a caller that forgets fails instead of committing a credential.
RecordedUrl = Annotated[str, AfterValidator(_no_secret)]
Link = tuple[RecordedUrl, Title]


def safe_hostname(domain: str) -> str:
    """The lowercase IDNA hostname, or ``RecordingError`` (recordings rule 7)."""
    if not domain or any(c in domain for c in "/\\%:@?#") or ".." in domain:
        raise RecordingError(f"not a hostname: {domain!r}")
    try:
        host = domain.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise RecordingError(f"not a hostname: {domain!r}") from None
    labels = host.split(".")
    if not 1 <= len(host) <= 253 or not all(_LABEL.match(x) for x in labels):
        raise RecordingError(f"not a hostname: {domain!r}")
    return host


def safe_slug(value: str, what: str = "name") -> str:
    """A catalog id or query id used in a path: letters, digits, ``-`` and ``_``."""
    if not _SLUG.match(value):
        raise RecordingError(f"unsafe {what}: {value!r}")
    return value


def hub_slug(url: str) -> str:
    """Host plus a hash of the path, so no URL path ever becomes a file path."""
    parts = urlsplit(url)
    host = safe_hostname(parts.hostname or "")
    digest = hashlib.sha256(f"{parts.path}?{parts.query}".encode()).hexdigest()[:12]
    return f"{host}-{digest}"


def safe_path(root: Path, *parts: str) -> Path:
    """``root/parts`` resolved, refusing anything that lands outside ``root``."""
    base = root.resolve()
    target = base.joinpath(*parts).resolve()
    if base != target and base not in target.parents:
        raise RecordingError(f"path escapes {base.name}: {'/'.join(parts)}")
    return target


# --- models --------------------------------------------------------------------------


class Query(Contract):
    id: str
    exam: str
    lang: str
    text: str = Field(min_length=2, max_length=200)


class QuerySet(Contract):
    version: int = Field(ge=1)
    queries: tuple[Query, ...]

    @model_validator(mode="after")
    def _unique(self) -> QuerySet:
        ids = [q.id for q in self.queries]
        if len(ids) != len(set(ids)):
            raise ValueError("query ids must be unique")
        return self


class DumpHit(Contract):
    url: RecordedUrl
    title: Title
    rank: int = Field(ge=1)
    redacted: bool = False


class SearchDump(Contract):
    query_id: str
    provider: Provider
    page: Literal[1, 2]
    recorded_at: UtcTime
    more_results_available: bool = False
    hits: tuple[DumpHit, ...] = Field(max_length=20)

    @model_validator(mode="after")
    def _tavily_page_one(self) -> SearchDump:
        if self.provider == "tavily" and self.page != 1:
            raise ValueError("tavily has page 1 only")
        return self


class Pair[T](Contract):
    """One value per classifier (``a`` and ``b``), both required."""

    a: T
    b: T


class JudgeRecord(Contract):
    """What the judge said about one label, and the benchmark that allowed it.

    Why it is stored on the row: a reader of ``labels.yaml`` alone can see which models
    produced a label, how sure each was, and which measurement let it through, so the
    "models changed since the benchmark" risk stays visible (FR-021, FR-023).
    """

    models: Pair[str]
    labels: Pair[LabelValue]
    confidence: Pair[ConfidenceLevel]
    measured_on: Pair[str]
    gate_run_id: str
    run_id: str
    reasons: Pair[str]
    carry_over: CarryOver
    recorded_at: UtcTime


# Written only when set, so a row that predates the judge serialises byte for byte as
# before (SC-003, research R9).
PROVENANCE_FIELDS = (
    "source",
    "judge",
    "overturned",
    "spot_check",
    "unverified",
    "prompted_by_judge",
)


class HitLabel(Contract):
    exam: str
    url: RecordedUrl
    label: LabelValue
    suggested: LabelValue
    confirmed: bool = False
    confirmed_at: UtcTime | None = None
    # Provenance (spec 007). A row without ``source`` is an existing label whose maker
    # was not recorded (mostly Claude in Chrome, the owner deciding doubtful items).
    source: LabelSource | None = None
    judge: JudgeRecord | None = None
    overturned: JudgeRecord | None = None  # the judge's record a person replaced
    spot_check: Literal["confirmed", "overturned"] | None = None
    unverified: Literal[True] | None = None
    prompted_by_judge: str | None = None  # the benchmark run id (FR-029)

    @property
    def counted(self) -> bool:
        """The evals use it: confirmed, and not withdrawn by the stop rule (FR-028)."""
        return self.confirmed and not self.unverified

    @model_validator(mode="after")
    def _confirmed_has_time(self) -> HitLabel:
        if self.confirmed and self.confirmed_at is None:
            raise ValueError("a confirmed label needs confirmed_at")
        return self

    @model_validator(mode="after")
    def _provenance_is_consistent(self) -> HitLabel:
        judged = self.source == "judge"
        if judged != (self.judge is not None):
            raise ValueError("source: judge and a judge record go together")
        if judged and not self.confirmed:
            raise ValueError("a judge label is recorded as confirmed")
        if self.overturned is not None and self.source != "person":
            raise ValueError("an overturned judge label becomes source: person")
        if self.prompted_by_judge is not None and self.source != "person":
            raise ValueError("a decision prompted by the judge is source: person")
        if self.unverified and not judged:
            raise ValueError("only a judge label can be unverified")
        if self.spot_check == "confirmed" and not judged:
            raise ValueError("a confirmed spot-check sits on a judge label")
        if self.spot_check == "overturned" and self.overturned is None:
            raise ValueError("an overturned spot-check keeps the judge's record")
        return self

    @model_serializer(mode="wrap")
    def _omit_unset_provenance(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        for name in PROVENANCE_FIELDS:
            if data.get(name) is None:
                data.pop(name, None)
        return data


class HubRecording(Contract):
    url: RecordedUrl
    exam: str
    source: Literal["anchor", "e1_label"]
    rank: int | None = Field(default=None, ge=1)
    status: int | None = None
    outcome: Literal["ok", "blocked", "unreachable"]
    links: tuple[Link, ...] = ()
    children: tuple[RecordedUrl, ...] = ()
    recorded_at: UtcTime


class ExpectedFile(Contract):
    url: RecordedUrl
    role: Literal["paper", "key"]
    hop: Literal[0, 1] = 0


class RecordedVerdict(Contract):
    url: RecordedUrl
    recorded_at: UtcTime
    stage: Stage
    reachable: CheckResult | None = None
    status: int | None = None
    content_type: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    robots_allowed: bool
    kind: Kind | None = None
    downloadable: CheckResult | None = None
    item_count: int | None = Field(default=None, ge=0)
    choice_counts: tuple[int, ...] | None = None
    instruction_hits: int | None = Field(default=None, ge=0)
    pages_read: int | None = Field(default=None, ge=0)
    # None on a sampled verdict when the classifier was not called: the structure
    # checks failed, or the text looked like a prompt injection.
    page_type: str | None = None
    page_type_confidence: float | None = Field(default=None, ge=0, le=1)
    language: str | None = None
    language_confidence: float | None = Field(default=None, ge=0, le=1)
    key_status: KeyStatus | None = None
    links: tuple[Link, ...] | None = None
    reason: ReasonCode | None = None
    content_hash: str | None = None
    verdict: Verdict

    @model_validator(mode="after")
    def _sample_fields_follow_stage(self) -> RecordedVerdict:
        sampled = (
            self.kind,
            self.downloadable,
            self.item_count,
            self.choice_counts,
            self.instruction_hits,
            self.pages_read,
            self.language,
            self.key_status,
        )
        extra = (
            self.page_type,
            self.page_type_confidence,
            self.language_confidence,
            self.links,
        )
        if self.stage == "sampled":
            if any(v is None for v in sampled):
                raise ValueError("a sampled verdict needs every sample field")
        elif any(v is not None for v in (*sampled, *extra)):
            raise ValueError(f"a {self.stage} verdict has no sample fields")
        return self


class SiteCandidateList(Contract):
    exam: str
    domain: str
    source: SiteSource
    recorded_at: UtcTime
    total_listed: int = Field(ge=0)
    complete: bool
    incomplete_reason: str | None = None
    crawl_id: str | None = None
    candidates: tuple[tuple[RecordedUrl, Title | None], ...] = ()
    # Distinct URLs the relevance rule rejected, and the random sample of them a person
    # labels. ``None``: recorded before the sample existed, so the misses are unknown.
    rejected_listed: int | None = Field(default=None, ge=0)
    rejected_sample: tuple[tuple[RecordedUrl, Title | None], ...] = ()

    @model_validator(mode="after")
    def _checked(self) -> SiteCandidateList:
        safe_hostname(self.domain)
        if not self.complete and not self.incomplete_reason:
            raise ValueError("an incomplete list needs incomplete_reason")
        if len(self.rejected_sample) > (self.rejected_listed or 0):
            raise ValueError("rejected_sample is larger than rejected_listed")
        return self


class RobotsOutcome(Contract):
    host: str
    allowed_paths: tuple[str, ...] = ()
    disallowed_paths: tuple[str, ...] = ()
    recorded_at: UtcTime


class VerifiedIndexEntry(Contract):
    exam: str
    url: RecordedUrl
    role: Role


# --- results -------------------------------------------------------------------------


class E0Group(Contract):
    exam: str
    role: Role
    files: int = Field(ge=0)
    matched: int = Field(ge=0)
    misses: int = Field(ge=0)
    miss_reasons: dict[str, int] = Field(default_factory=dict)


class E0Miss(Contract):
    url: str
    role: Role
    reason: str
    item_count: int | None = None
    choice_counts: tuple[int, ...] | None = None


class RateInterval(Contract):
    """The counts behind one rate and its 95% Wilson interval."""

    part: int = Field(ge=0)
    whole: int = Field(gt=0)
    low: float = Field(ge=0, le=1)
    high: float = Field(ge=0, le=1)


class E0Metrics(Contract):
    groups: tuple[E0Group, ...] = ()
    misses: tuple[E0Miss, ...] = ()
    paper_recall: float | None = None
    key_false_pass_rate: float | None = None
    index_false_pass_rate: float | None = None
    language_accuracy: float | None = None
    key_located_rate: float | None = None
    index_harvest_recall: float | None = None
    # Rate name -> its interval; a rate with nothing to measure has no entry.
    intervals: dict[str, RateInterval] = Field(default_factory=dict)
    classifier: Literal["cached", "live", "assumed"]
    classifier_missing: int = Field(default=0, ge=0)


class E1Count(Contract):
    query_id: str
    provider: Provider
    exam_file: int = Field(ge=0)
    hub: int = Field(ge=0)
    irrelevant: int = Field(ge=0)
    unlabelled: int = Field(ge=0)


class E1Method(Contract):
    exam: str
    domain: str
    method: SearchMethod
    relevant: int = Field(ge=0)
    unique_gain: int = Field(ge=0)
    verified_found: int = Field(ge=0)
    complete: bool = True


class E1FilterMiss(Contract):
    """What the relevance rule threw away on one site list, from the labelled sample.

    ``rejected`` is ``None`` for a list recorded before rejected URLs were sampled. The
    interval is Wilson's 95% interval for ``miss_rate``, the share of rejected URLs that
    are exam files or hubs.
    """

    exam: str
    domain: str
    source: SiteSource
    rejected: int | None = Field(default=None, ge=0)
    labelled: int = Field(default=0, ge=0)
    missed: int = Field(default=0, ge=0)
    miss_rate: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None


class E1Metrics(Contract):
    counts: tuple[E1Count, ...] = ()
    merged_unique_relevant: dict[str, int] = Field(default_factory=dict)
    ceiling: dict[str, bool] = Field(default_factory=dict)
    totals: dict[str, int] = Field(default_factory=dict)
    suggestion_corrections: int = Field(default=0, ge=0)
    suggestion_correction_rate: float | None = None
    methods: tuple[E1Method, ...] = ()
    all_methods: dict[str, float | int | bool | None] = Field(default_factory=dict)
    filter_misses: tuple[E1FilterMiss, ...] = ()
    # Per rate above, by name, such as "sat.verified_share". Empty in older results.
    intervals: dict[str, RateInterval] = Field(default_factory=dict)
    labels_complete: bool = True


class E2Hub(Contract):
    url: str
    expected: int = Field(ge=0)
    harvested: int = Field(ge=0)
    true_positive: int = Field(ge=0)
    recall: float | None = None
    precision: float | None = None
    by_hop: dict[str, int] = Field(default_factory=dict)
    outcome: Literal["ok", "blocked", "unreachable"]
    # Of recall and precision, when measured. Empty in older results.
    intervals: dict[str, RateInterval] = Field(default_factory=dict)


class E2Metrics(Contract):
    hubs: tuple[E2Hub, ...] = ()
    recall: float | None = None
    precision: float | None = None
    intervals: dict[str, RateInterval] = Field(default_factory=dict)
    blocked: tuple[str, ...] = ()


class E3Metrics(Contract):
    found: int = Field(ge=0)
    harvested_files: int = Field(ge=0)
    hubs_queued: int = Field(ge=0)
    checked: int = Field(ge=0)
    fetches: int = Field(ge=0)
    proposals: int = Field(ge=0)
    passed: int = Field(ge=0)
    keys_located: int = Field(ge=0)
    mismatch: int = Field(ge=0)
    unrecorded: int = Field(ge=0)
    turns: int = Field(ge=0)
    queries: int = Field(ge=0)
    cost_usd: float = Field(ge=0)
    wall_s: float = Field(ge=0)
    bytes_per_passed: float | None = None
    cost_usd_per_passed: float | None = None
    wall_s_per_passed: float | None = None


Metrics = E0Metrics | E1Metrics | E2Metrics | E3Metrics
_METRICS_FOR: dict[str, type[Contract]] = {
    "e0": E0Metrics,
    "e1": E1Metrics,
    "e2": E2Metrics,
    "e3": E3Metrics,
}


class EvalResult(Contract):
    eval: Literal["e0", "e1", "e2", "e3"]
    mode: Literal["replay", "live", "online"]
    recordings_version: str
    ran_at: UtcTime
    metrics: Metrics

    @model_validator(mode="after")
    def _metrics_match_eval(self) -> EvalResult:
        if not isinstance(self.metrics, _METRICS_FOR[self.eval]):
            raise ValueError(f"metrics do not match eval {self.eval}")
        return self


class Baseline(Contract):
    """``baseline.json``: the numbers every later change is measured against."""

    tools: Literal["baseline", "check_urls", "site_mode"] = "baseline"
    e0: EvalResult | None = None
    e1: EvalResult
    e2: EvalResult
    e3: EvalResult
    direction: dict[str, Direction]


# --- deterministic writers -----------------------------------------------------------


def dump_json(data: Any) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def dump_yaml(data: Any) -> str:
    return yaml.safe_dump(
        data, sort_keys=True, default_flow_style=False, allow_unicode=True, indent=2
    )


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _plain(model: Contract) -> Any:
    return model.model_dump(mode="json")


# --- the tree ------------------------------------------------------------------------


@dataclass
class Recordings:
    """The whole dumps tree in memory."""

    queries: QuerySet
    searches: dict[str, SearchDump] = field(default_factory=dict)
    sites: dict[str, SiteCandidateList] = field(default_factory=dict)
    labels: list[HitLabel] = field(default_factory=list)
    hubs: dict[str, HubRecording] = field(default_factory=dict)
    expected: dict[str, list[ExpectedFile]] = field(default_factory=dict)
    verdicts: list[RecordedVerdict] = field(default_factory=list)
    robots: dict[str, RobotsOutcome] = field(default_factory=dict)
    verified_index: list[VerifiedIndexEntry] = field(default_factory=list)
    recorded_at: datetime | None = None
    size_bytes: int = 0


def search_name(dump: SearchDump) -> str:
    query = safe_slug(dump.query_id, "query id")
    return f"search/{query}.{dump.provider}.p{dump.page}.json"


def site_name(site: SiteCandidateList) -> str:
    exam = safe_slug(site.exam, "exam")
    return f"sites/{exam}/{safe_hostname(site.domain)}.{site.source}.json"


def hub_name(hub: HubRecording) -> str:
    return f"hubs/{safe_slug(hub.exam, 'exam')}/{hub_slug(hub.url)}.json"


def recording_files(root: Path) -> dict[str, str]:
    """Relative path → sha256 for every recording file (everything but ``UNHASHED``)."""
    found: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if not path.is_file() or rel in UNHASHED or path.name.endswith(".tmp"):
            continue
        found[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def write_manifest(root: Path, recorded_at: datetime, queries_version: int) -> str:
    """Write ``MANIFEST.json`` last; return its hash (the ``recordings_version``)."""
    text = dump_json(
        {
            "files": recording_files(root),
            "queries_version": queries_version,
            "recorded_at": recorded_at.astimezone(UTC)
            .isoformat()
            .replace("+00:00", "Z"),
        }
    )
    _write(root / "MANIFEST.json", text)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def recordings_version(root: Path) -> str:
    try:
        return hashlib.sha256((root / "MANIFEST.json").read_bytes()).hexdigest()
    except OSError:
        raise RecordingError("no MANIFEST.json: run `crawler eval dump`") from None


def _shaped[T](value: object, kind: type[T], name: str) -> T:
    """``value`` if its root has the expected shape; a damaged file exits 7."""
    if not isinstance(value, kind):
        raise RecordingError(f"{name}: expected a {kind.__name__} at the top level")
    return value


def verify_manifest(root: Path) -> dict[str, Any]:
    """Refuse a tree whose files differ from ``MANIFEST.json`` (recordings rule 3)."""
    try:
        raw = json.loads((root / "MANIFEST.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise RecordingError(
            "no readable MANIFEST.json: run `crawler eval dump`"
        ) from None
    manifest: dict[str, Any] = _shaped(raw, dict, "MANIFEST.json")
    expected: dict[str, str] = _shaped(manifest.get("files", {}), dict, "files")
    actual = recording_files(root)
    if missing := expected.keys() - actual.keys():
        raise ManifestMismatch(
            f"{len(missing)} recording(s) in MANIFEST.json are not in this checkout: "
            "run `pipeline data pull` (docs/data-storage.md)"
        )
    changed = sorted(
        name
        for name in expected.keys() | actual.keys()
        if expected.get(name) != actual.get(name)
    )
    if changed:
        raise ManifestMismatch(
            f"recordings differ from MANIFEST.json: {', '.join(changed[:5])}"
        )
    return manifest


def replace_recording(root: Path, name: str, text: str) -> str:
    """Replace one recording file and re-bless ``MANIFEST.json``; return its hash.

    For the files a person edits through a command (``labels.yaml``, ``expected.yaml``),
    where the hash of the file is part of the manifest. The caller holds ``dumps_lock``.
    A tree that already disagrees with its manifest is refused first, so a save never
    blesses damage it did not make.
    """
    manifest = verify_manifest(root)
    _write(safe_path(root, name), text)
    return write_manifest(
        root,
        datetime.fromisoformat(manifest["recorded_at"]),
        int(manifest["queries_version"]),
    )


def _read_yaml(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError:
        return None
    except yaml.YAMLError as error:
        raise RecordingError(f"{path.name}: not valid YAML ({error})") from None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RecordingError(f"{path.name}: unreadable ({error})") from None


def load_tree(root: Path = DUMPS_DIR, *, verify: bool = True) -> Recordings:
    """Load every recording; an unknown field or a hash mismatch is an error."""
    manifest = verify_manifest(root) if verify else {}
    raw_queries = _read_yaml(root / "queries.yaml")
    if raw_queries is None:
        raise RecordingError("no queries.yaml")
    rec = Recordings(queries=QuerySet.model_validate(raw_queries))
    stamp = manifest.get("recorded_at")
    rec.recorded_at = datetime.fromisoformat(stamp) if stamp else None
    for path in sorted((root / "search").glob("*.json")):
        rec.searches[f"search/{path.name}"] = SearchDump.model_validate(
            _read_json(path)
        )
    for path in sorted((root / "sites").glob("*/*.json")):
        rec.sites[path.relative_to(root / "sites").as_posix()] = (
            SiteCandidateList.model_validate(_read_json(path))
        )
    for path in sorted((root / "hubs").glob("*/*.json")):
        hub = HubRecording.model_validate(_read_json(path))
        rec.hubs[hub.url] = hub
    labels = _shaped(_read_yaml(root / "labels.yaml") or [], list, "labels.yaml")
    rec.labels = [HitLabel.model_validate(x) for x in labels]
    hubs = _shaped(_read_yaml(root / "expected.yaml") or {}, dict, "expected.yaml")
    for url, files in hubs.items():
        rec.expected[url] = [
            ExpectedFile.model_validate(f)
            for f in _shaped(files, list, f"expected.yaml, {url}")
        ]
    verdicts = root / "verdicts.jsonl"
    if verdicts.is_file():
        rec.verdicts = [
            RecordedVerdict.model_validate_json(line)
            for line in verdicts.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    robots = _shaped(_read_yaml(root / "robots.yaml") or {}, dict, "robots.yaml")
    for host, value in robots.items():
        outcome = _shaped(value, dict, f"robots.yaml, {host}")
        rec.robots[host] = RobotsOutcome.model_validate({"host": host, **outcome})
    index = _shaped(
        _read_yaml(root / "verified_index.yaml") or [], list, "verified_index.yaml"
    )
    rec.verified_index = [VerifiedIndexEntry.model_validate(x) for x in index]
    rec.size_bytes = sum(
        p.stat().st_size for p in root.rglob("*") if p.is_file() and p.name != ".lock"
    )
    if rec.size_bytes > SIZE_WARN_BYTES:
        log.warning(
            "dumps tree is %.1f MB, above the %d MB budget (recordings rule 5)",
            rec.size_bytes / 1e6,
            SIZE_BUDGET_MB,
        )
    return rec


def write_tree(
    root: Path, rec: Recordings, *, recorded_at: datetime, include_labels: bool = True
) -> str:
    """Write the recordings under ``root`` deterministically; return the manifest hash.

    ``expected.yaml`` is written only when ``rec.expected`` is set, and ``labels.yaml``
    only with ``include_labels``: a refresh stages neither blindly (rule 4).
    """
    root.mkdir(parents=True, exist_ok=True)
    _write(root / "queries.yaml", dump_yaml(_plain(rec.queries)))
    for dump in rec.searches.values():
        _write(safe_path(root, search_name(dump)), dump_json(_plain(dump)))
    for site in rec.sites.values():
        _write(safe_path(root, site_name(site)), dump_json(_plain(site)))
    for hub in rec.hubs.values():
        _write(safe_path(root, hub_name(hub)), dump_json(_plain(hub)))
    if include_labels:
        ordered = sorted(rec.labels, key=lambda x: (x.exam, x.url))
        _write(root / "labels.yaml", dump_yaml([_plain(x) for x in ordered]))
    if rec.expected:
        for hub_url in rec.expected:
            _no_secret(hub_url)  # a mapping key, so no model checks it
        _write(
            root / "expected.yaml",
            dump_yaml({k: [_plain(f) for f in v] for k, v in rec.expected.items()}),
        )
    lines = [v.model_dump_json() for v in sorted(rec.verdicts, key=lambda v: v.url)]
    _write(root / "verdicts.jsonl", "".join(f"{x}\n" for x in lines))
    robots = {}
    for host, outcome in rec.robots.items():
        entry = _plain(outcome)
        entry.pop("host")
        robots[host] = entry
    _write(root / "robots.yaml", dump_yaml(robots))
    index = sorted(rec.verified_index, key=lambda x: (x.exam, x.url))
    _write(root / "verified_index.yaml", dump_yaml([_plain(x) for x in index]))
    return write_manifest(root, recorded_at, rec.queries.version)


def clear_staging(base: Path) -> None:
    """Delete stale ``.dumps-staging-*`` directories beside the tree."""
    for stale in base.glob(".dumps-staging-*"):
        shutil.rmtree(stale, ignore_errors=True)


@contextmanager
def dumps_lock(
    root: Path = DUMPS_DIR, *, notify: Sequence[str] | None = None
) -> Generator[None]:
    """An exclusive ``flock`` on ``dumps/.lock``: one writer at a time (rule 6).

    Waits when another process holds it, printing a message first.
    """
    root.mkdir(parents=True, exist_ok=True)
    with open(root / ".lock", "a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(
                notify[0] if notify else "waiting for another writer of the dumps…",
                flush=True,
            )
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
