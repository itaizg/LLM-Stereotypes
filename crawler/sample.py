"""``sample_content``: checks 2-4 on a bounded sample (FR-011, FR-013-FR-018, R13).

The tool runs only for a URL with a passing probe in this run (FR-012, research R4). It
reads at most 2 MB of a page, or 16 MB of a PDF (read whole, because a PDF cut short
cannot be opened); of a PDF it uses the first 3 pages, and up to 10 when those hold
fewer than 5 items. It returns counts, labels and hashes, never the text (FR-020):

- **Downloadable (check 2):** a PDF starts with the ``%PDF-`` signature and its declared
  content type is PDF, generic or absent; a web page's items are in the served HTML, or
  it links a file with exam or key terms (``linked_file_url``, a candidate of its own).
  A page that renders its content with scripts is ``script_only``.
- **Multiple choice (check 3):** at least 5 items, each a stem with a run of 3-10
  choices (how many may differ between items); a page type among the exam types with
  confidence of at least 0.7; and an instruction phrase when the language has a lexicon.
- **Answer key (check 4):** ``linked_file``, ``inline``, ``likely`` or ``not_found``,
  with evidence. It never fails a candidate.

The classifier is called only when its worst-case cost fits under $0.02 and the run's
budget. Otherwise check 3 is ``not_run`` with the transient reason ``not_classified``,
so
a later run re-checks the URL (FR-016a).
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import unicodedata
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from crawler.classify import SYSTEM, estimate_input_tokens, prompt_for
from crawler.config import (
    MAX_CHOICES,
    MIN_CHOICES,
    MIN_ITEMS,
    MIN_LANGUAGE_CONFIDENCE,
    MIN_PAGE_TYPE_CONFIDENCE,
    SAMPLE_MAX_BYTES,
    SAMPLE_MAX_PDF_BYTES,
    SAMPLE_MAX_PDF_PAGES,
    SAMPLE_MIN_PDF_PAGES,
    SAMPLE_PDF_TIMEOUT_S,
    SAMPLE_RETRIES,
    SAMPLE_TIMEOUT_S,
)
from crawler.contracts import (
    EXAM_PAGE_TYPES,
    TITLE_MAX,
    CheckResult,
    KeyStatus,
    Kind,
    Origin,
    PageType,
    ProbeResult,
    ReasonCode,
    SampleResult,
    SiteType,
    ToolError,
    ToolErrorCode,
    Topic,
    UrlInput,
    WriteProposalInput,
    clip,
    domain_of,
    normalise_url,
)
from crawler.guard import (
    SEVERE,
    UNSAFE_CONFIDENCE,
    detect_type,
    host_only,
    injection_signals,
    parse_pdf_isolated,
    pdf_active_markers,
    refuse_url,
)
from crawler.keyfiles import remember_key_file
from crawler.lexicon import Lexicon, normalise
from crawler.model_call import MOST_ATTEMPTS, pay
from crawler.netsafe import Refused, SafeResponse
from crawler.probe import RobotsCache
from crawler.proposals import write_proposal
from crawler.runstate import Classification, RunState, Sampled, Services
from pipeline.web import decode_html

DESCRIPTION = (
    "Read a bounded sample of a reachable URL and measure whether it looks like a "
    "multiple-choice exam source. Returns counts, labels and hashes — never the text."
)

TRANSIENT = frozenset(
    {ReasonCode.TIMEOUT, ReasonCode.HTTP_5XX, ReasonCode.CONNECTION_ERROR}
)
SCRIPT_TEXT_MIN = 400

# --- structure (R13) ------------------------------------------------------------------

_STEM = re.compile(
    r"^\s*(?:(?:question|questão|quest[aã]o|문항|問題|問|第)\s*)?"
    r"(?:\d{1,3}|[\uff10-\uff19]{1,3})\s*(?:[.)\uff0e、:\uff1a]|번|题|問)?\s+\S"
    r"|^\s*(?:question|questão)\s+\d{1,3}\b",
    re.I,
)
# One choice marker; up to 10 choices count (MAX_CHOICES). Text is NFKC-normalised
# first, so full-width letters read as A-J, and circled numbers are rewritten to "(n)".
# "(cid:N)" is a glyph whose font has no Unicode map: that is how the Common Test's
# circled numbers come out of its PDFs, and its numbers say nothing about order.
_MARKER = re.compile(
    r"\((?P<cid>cid:\d+)\)"
    r"|\((?P<latin_p>[A-Ja-j])\)"
    r"|\(?(?P<latin>[A-Ja-j])[).:]"
    r"|\((?P<num_p>10|[1-9])\)"
    r"|(?P<num>10|[1-9])\)"
    r"|(?P<ko>[ㄱㄴㄷㄹㅁㅂㅅㅇㅈㅊ])[.)]"
    r"|(?P<he>[אבגדהוזחטי])[.)]"
)
# A bare capital and a space ("A mudança de comportamento."), as ENEM prints choices.
# Only at the start of a line and only inside an A, B, C... run, because "A" also starts
# ordinary English sentences.
_BARE_LETTER = re.compile(r"(?P<bare>[A-J])\s+(?=\S)")
_ORDER: dict[str, tuple[str, ...]] = {
    "latin": tuple("abcdefghij"),
    "num": ("1", "2", "3", "4", "5", "6", "7", "8", "9", "10"),
    "ko": tuple("ㄱㄴㄷㄹㅁㅂㅅㅇㅈㅊ"),
    "he": tuple("אבגדהוזחטי"),
}
_FAMILY = {
    "cid": "cid",
    "latin_p": "latin",
    "latin": "latin",
    "bare": "latin",
    "num_p": "num",
    "num": "num",
    "ko": "ko",
    "he": "he",
}
# Lines a choice's text may wrap onto before the next choice, and how far above its
# choices a stem may sit (a reading passage can lie between them).
_MAX_CHOICE_WRAP = 3
_MAX_STEM_DISTANCE = 60
_ANSWER_MARKER = re.compile(
    r"(?:answer|resposta|gabarito|정답|答案|正解|解答|תשובה)\s*[:\uff1a]\s*"
    r"(?:[A-Ja-j①②③④⑤⑥⑦⑧⑨⑩]|10|[1-9])\b",
    re.I,
)
_CHARSET = re.compile(r"charset=\"?([\w.:-]+)", re.I)
_SCRIPT_APP = re.compile(
    rb"__NEXT_DATA__|<div[^>]+id=[\"'](?:root|app|__next)[\"'][^>]*>\s*</div>|"
    rb"ng-app|data-reactroot",
    re.I,
)


_CIRCLED = str.maketrans({c: f"({n})" for n, c in enumerate("①②③④⑤⑥⑦⑧⑨⑩", start=1)})


@dataclass(frozen=True)
class Structure:
    item_count: int
    choice_counts: tuple[int, ...]
    consistent: bool
    question_mark_share: float


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


@dataclass(frozen=True)
class _Mark:
    family: str
    key: str  # the letter, number or cid glyph


def _marks(line: str, *, at_start: bool) -> list[_Mark]:
    """The choice markers in ``line``, in order.

    With ``at_start`` the line must begin with a marker (a bare capital counts there).
    A further marker counts only after whitespace and some text of the previous
    choice, so "(cid:3) (cid:5)x10", a choice whose text begins with an unmapped glyph,
    is one choice, not two.
    """
    found: list[_Mark] = []
    position = 0
    if at_start:
        first = _MARKER.match(line) or _BARE_LETTER.match(line)
        if first is None:
            return []
        found.append(_mark(first))
        position = first.end()
    for match in _MARKER.finditer(line, position):
        before = line[position : match.start()]
        if not before.strip() or not line[match.start() - 1 : match.start()].isspace():
            continue
        found.append(_mark(match))
        position = match.end()
    return found


def _mark(match: re.Match[str]) -> _Mark:
    group = next(name for name, value in match.groupdict().items() if value)
    return _Mark(_FAMILY[group], match.group(group).lower())


def _choice_run(lines: list[str], start: int) -> tuple[int, int]:
    """(choices, index of the run's last marker line) for a run starting at ``start``.

    A run is one family of markers in order (A, B, C... or 1, 2, 3...; distinct glyphs
    for "(cid:N)"), starting at the first, on consecutive lines or on the same line,
    with up to ``_MAX_CHOICE_WRAP`` wrapped lines between choices. (0, start) when the
    line does not start one.
    """
    marks = _marks(lines[start], at_start=True)
    if not marks:
        return 0, start
    family = marks[0].family
    order = _ORDER.get(family)
    if order is not None and marks[0].key != order[0]:
        return 0, start
    taken: list[str] = []

    def extend(new: list[_Mark]) -> bool:
        for mark in new:
            if mark.family != family:
                return False
            if order is None:
                if mark.key in taken:
                    return False
            elif len(taken) >= len(order) or mark.key != order[len(taken)]:
                return False
            taken.append(mark.key)
        return True

    if not extend(marks):
        return 0, start
    end = start
    j = start + 1
    wrapped = 0
    while j < len(lines) and wrapped <= _MAX_CHOICE_WRAP:
        following = _marks(lines[j], at_start=True)
        if following:
            if following[0].family != family or not extend(following):
                break
            end, wrapped = j, 0
        elif _STEM.match(lines[j]):
            break
        else:
            wrapped += 1
        j += 1
    return len(taken), end


def detect_structure(text: str) -> Structure:
    """Count items: a run of 3-10 ordered choices with a stem above it.

    The choice run is found first and the stem looked for above it, not the other way
    round, because real papers put a reading passage, a table or an answer-box number
    between the stem and its choices (ENEM, the Common Test). Each stem counts once.
    """
    # NFKC turns circled numbers into plain digits, which would read as stems.
    lines = _lines(unicodedata.normalize("NFKC", text.translate(_CIRCLED)))
    counts: list[int] = []
    question_marks = 0
    stem: int | None = None  # the latest stem not yet used by an item
    i = 0
    while i < len(lines):
        choices, end = _choice_run(lines, i)
        if MIN_CHOICES <= choices <= MAX_CHOICES:
            if stem is not None and i - stem <= _MAX_STEM_DISTANCE:
                counts.append(choices)
                question_marks += any(
                    mark in line for line in lines[stem:i] for mark in ("?", "\uff1f")
                )
            stem = None
            i = end + 1
            continue
        if _STEM.match(lines[i]):
            inline = _inline_choices(lines[i])
            if MIN_CHOICES <= inline <= MAX_CHOICES:  # "1. Q? (A) a (B) b (C) c"
                counts.append(inline)
                question_marks += "?" in lines[i] or "\uff1f" in lines[i]
                stem = None
            else:
                stem = i
        i += 1
    share = question_marks / len(counts) if counts else 0.0
    return Structure(len(counts), tuple(counts), _consistent(counts), round(share, 3))


def _inline_choices(line: str) -> int:
    """Choices on a stem's own line: a run from its first marker after a space."""
    for match in _MARKER.finditer(line):
        if match.start() and line[match.start() - 1].isspace():
            return _choice_run([line[match.start() :]], 0)[0]
    return 0


def _consistent(counts: list[int]) -> bool:
    """Whether every item has the same number of choices: reported, never a gate.

    Real papers mix counts (the Common Test has 4-, 6- and 9-choice items in one
    subject), so the number of choices says nothing about whether a file is a paper.
    """
    return bool(counts) and len(set(counts)) == 1


# --- language -------------------------------------------------------------------------


class LinguaDetector:
    """Offline language detection with a confidence (``lingua``)."""

    def __init__(self) -> None:
        from lingua import LanguageDetectorBuilder

        self._detector = (
            LanguageDetectorBuilder.from_all_languages()
            .with_preloaded_language_models()
            .build()
        )

    def detect(self, text: str) -> tuple[str, float]:
        values = self._detector.compute_language_confidence_values(text[:5_000])
        if not values:
            return "unknown", 0.0
        top = values[0]
        return top.language.iso_code_639_1.name.lower(), float(top.value)


# --- text and links ------------------------------------------------------------------


@dataclass(frozen=True)
class Page:
    kind: Kind
    text: str
    title: str
    links: tuple[tuple[str, str], ...]  # (absolute url, anchor text)
    pages_read: int
    parsed: bool
    script_only: bool
    aborted: bool = False
    password_required: bool = False
    active: bool = False  # a PDF with active content; its text is not kept


def html_text(response: SafeResponse) -> str:
    """The page as the parser gets it, so a limit can be checked on the same text."""
    declared = _CHARSET.search(response.headers.get("content-type") or "")
    return decode_html(response.body, declared.group(1) if declared else None)


def _html_page(response: SafeResponse) -> Page:
    soup = BeautifulSoup(html_text(response), "html.parser")
    title_tag = soup.find("title")
    title = title_tag.get_text(" ", strip=True) if isinstance(title_tag, Tag) else ""
    links: list[tuple[str, str]] = []
    for anchor in soup.find_all("a", href=True):
        if not isinstance(anchor, Tag):
            continue
        href = anchor.get("href")
        if isinstance(href, str) and href.strip():
            absolute = urljoin(response.final_url, href.strip())
            if urlsplit(absolute).scheme in {"http", "https"}:
                links.append((absolute, anchor.get_text(" ", strip=True)))
    # A <script> written inside <title> is text, not code: html.parser makes it a tag.
    has_scripts = any(
        node.find_parent("title") is None for node in soup.find_all("script")
    )
    for node in soup(["script", "style", "noscript", "template"]):
        node.decompose()
    text = soup.get_text("\n")
    visible = len(" ".join(text.split()))
    script_only = has_scripts and (
        visible < SCRIPT_TEXT_MIN or bool(_SCRIPT_APP.search(response.body))
    )
    return Page(Kind.WEB_PAGE, text, title, tuple(links), 1, True, script_only)


def read_page(response: SafeResponse) -> Page:
    """Parse a page of an allowed type (``detect_type``); PDFs in a limited child."""
    content_type = (response.headers.get("content-type") or "").lower()
    if detect_type(response.body, content_type) == "pdf":
        if pdf_active_markers(response.body):
            return Page(Kind.PDF, "", "", (), 0, False, False, active=True)
        pdf = parse_pdf_isolated(response.body, SAMPLE_MAX_PDF_PAGES)
        used, pages = adaptive_pages(pdf.text.split("\f") if pdf.parsed else [])
        return Page(
            Kind.PDF,
            used,
            "",
            (),
            pages,
            pdf.parsed,
            False,
            pdf.aborted,
            pdf.password_required,
            bool(pdf.active),
        )
    return _html_page(response)


# Types servers send for a file they do not label: the signature decides (FR-013).
GENERIC_TYPES = frozenset(
    {
        "",
        "application/octet-stream",
        "binary/octet-stream",
        "application/binary",
        "application/download",
        "application/force-download",
        "application/x-download",
        "application/unknown",
    }
)


def adaptive_pages(pages: list[str]) -> tuple[str, int]:
    """The sample's pages: the first 3, then one more at a time up to 10, stopping as
    soon as the text holds ``MIN_ITEMS`` items (FR-017). Returns (text, pages used).
    """
    used = min(len(pages), SAMPLE_MIN_PDF_PAGES)
    while used < len(pages) and (
        detect_structure("\n".join(pages[:used])).item_count < MIN_ITEMS
    ):
        used += 1
    return "\n".join(pages[:used]), used


def pdf_types_agree(response: SafeResponse) -> bool:
    """A ``%PDF-`` signature, declared as PDF or not labelled at all.

    A generic or missing ``Content-Type`` does not fail a real PDF; a declared type
    that names something else (HTML, an image) still does.
    """
    if not response.body.startswith(b"%PDF-"):
        return False
    content_type = (response.headers.get("content-type") or "").lower()
    declared = content_type.split(";", 1)[0].strip()
    return "pdf" in declared or declared in GENERIC_TYPES


def content_hash(text: str, body: bytes, size_bytes: int | None = None) -> str:
    """SHA-256 of the normalised sample text (R13), or of the bytes when it has none.

    ``size_bytes``, the whole file's declared size, is folded in for PDFs (FR-023a): a
    sample covers only the first pages, and two papers that share those pages almost
    always differ in size. Mirrors of one file have the same size, so they still group.
    """
    folded = " ".join(unicodedata.normalize("NFKC", text).split())
    data = folded.encode("utf-8") if folded else body
    if size_bytes is not None:
        data += f"\x00size={size_bytes}".encode("ascii")
    return "sha256:" + hashlib.sha256(data).hexdigest()


def declared_size(response: SafeResponse) -> int | None:
    """The file's ``Content-Length`` when it is the file's own size (no encoding)."""
    encoding = (response.headers.get("content-encoding") or "identity").lower()
    length = response.headers.get("content-length") or ""
    if encoding.strip() not in ("", "identity") or not length.isdigit():
        return None
    return int(length)


def _filename(url: str) -> str:
    return unquote(urlsplit(url).path.rsplit("/", 1)[-1])


def key_status(
    page: Page, lexicon: Lexicon, url: str, answer_key_domains: set[str]
) -> tuple[KeyStatus, str | None]:
    """R13 order: linked file, inline markers, same-site answer-key page, none."""
    same_site: str | None = None
    for link, anchor in page.links:
        label = f"{anchor} {_filename(link).replace('_', ' ').replace('-', ' ')}"
        if lexicon.any_language_counts(label)["key"] == 0:
            continue
        if _filename(link).lower().endswith((".pdf", ".doc", ".docx", ".xls", ".xlsx")):
            return KeyStatus.LINKED_FILE, link
        if domain_of(link) == domain_of(url) and same_site is None:
            same_site = link
    if _ANSWER_MARKER.search(unicodedata.normalize("NFKC", page.text)):
        return KeyStatus.INLINE, None
    if same_site is not None:
        return KeyStatus.LIKELY, same_site
    if domain_of(url) in answer_key_domains:
        return KeyStatus.LIKELY, None
    return KeyStatus.NOT_FOUND, None


def linked_exam_file(page: Page, lexicon: Lexicon) -> str | None:
    """The first linked PDF whose anchor or filename has exam or key terms.

    Its URL is recorded on the proposal (``linked_file_url``) so the reviewer and the
    downloader know where the paper is. The file is validated as a candidate of its own
    (probe, robots, sample); the page's proposal never vouches for it (FR-013a).
    """
    for link, anchor in page.links:
        if not _filename(link).lower().endswith(".pdf"):
            continue
        counts = lexicon.any_language_counts(f"{anchor} {_filename(link)}")
        if counts["exam"] or counts["key"]:
            return link
    return None


# --- the tool -------------------------------------------------------------------------


def sample_cap(probe: ProbeResult) -> int:
    """The byte cap for this URL: the PDF cap when it is, or may be, a PDF.

    A server that sends no useful type leaves the question open (a download script such
    as ``abm.php?f=...`` has no ``.pdf`` path either), so that gets the PDF cap too: a
    PDF cut at the page cap cannot be opened. Anything declared as another type gets
    the page cap; a PDF served as HTML is still read and then fails the type check.
    """
    declared = (probe.content_type or "").split(";", 1)[0].strip().lower()
    if "pdf" in declared or declared in GENERIC_TYPES:
        return SAMPLE_MAX_PDF_BYTES
    return SAMPLE_MAX_BYTES


async def _fetch(
    services: Services, url: str, robots: RobotsCache, max_bytes: int
) -> SafeResponse:
    timeout_s = (
        SAMPLE_PDF_TIMEOUT_S if max_bytes > SAMPLE_MAX_BYTES else SAMPLE_TIMEOUT_S
    )
    last: Refused | None = None
    for _attempt in range(SAMPLE_RETRIES + 1):
        try:
            response = await services.safe.get(
                url,
                max_bytes=max_bytes,
                timeout_s=timeout_s,
                allow=robots.checker(services.safe),
            )
        except Refused as refused:
            if refused.reason not in TRANSIENT:
                raise
            last = refused
            continue
        if response.status >= 500:
            last = Refused(ReasonCode.HTTP_5XX, str(response.status))
            continue
        return response
    raise last if last is not None else Refused(ReasonCode.CONNECTION_ERROR)


def structure_passes(structure: Structure) -> bool:
    """The structural half of check 3, shared with the offline structure eval.

    At least ``MIN_ITEMS`` items of 3-10 choices each; the counts may differ between
    items (FR-014, amended 2026-12-06).
    """
    return structure.item_count >= MIN_ITEMS and all(
        MIN_CHOICES <= c <= MAX_CHOICES for c in structure.choice_counts
    )


def _mcq(
    structure: Structure,
    classification: Classification | None,
    instruction_hits: int,
    lexicon_missing: bool,
    suspected: bool = False,
    unsafe: str | None = None,
) -> tuple[CheckResult, ReasonCode | None]:
    if not structure_passes(structure):
        return CheckResult.FAILED, ReasonCode.NOT_MCQ_STRUCTURE
    if suspected:
        return CheckResult.FAILED, ReasonCode.PROMPT_INJECTION_SUSPECTED
    if classification is None:
        return CheckResult.NOT_RUN, ReasonCode.NOT_CLASSIFIED
    if unsafe is not None:
        return CheckResult.FAILED, ReasonCode.UNSAFE_CONTENT
    page_type = classification.page_type
    if (
        page_type is None
        or PageType(page_type) not in EXAM_PAGE_TYPES
        or classification.page_type_confidence < MIN_PAGE_TYPE_CONFIDENCE
    ):
        return CheckResult.FAILED, ReasonCode.NOT_MCQ_PAGE_TYPE
    if not lexicon_missing and instruction_hits < 1:
        return CheckResult.FAILED, ReasonCode.NO_INSTRUCTION_PHRASE
    return CheckResult.PASSED, None


async def _classify(
    state: RunState, services: Services, title: str, url: str, text: str
) -> tuple[Classification | None, float]:
    model = state.config.classifier_model
    worst = model.worst_case_usd(estimate_input_tokens(title, url, text))
    # The cap covers one classification, with every retry charged in full.
    if MOST_ATTEMPTS * worst > state.config.classifier_max_cost_usd:
        return None, 0.0
    if not await state.reserve_cost(worst):
        return None, 0.0
    tracing = services.tracing

    def charge(labels: Classification) -> float:
        # No usage means it is not known, never that it was free.
        used = labels.input_tokens + labels.output_tokens
        return (
            model.cost_usd(labels.input_tokens, labels.output_tokens) if used else worst
        )

    with tracing.span("llm.classify") as span:
        try:
            labels = await pay(
                state,
                worst,
                lambda: services.classifier.classify(title, url, text),
                charge,
                sleep=services.sleep,
            )
        except Exception as error:
            tracing.mark_failed(span, type(error).__name__)
            raise
        cost = charge(labels)
        tracing.generation(
            span,
            model.model,
            labels.input_tokens,
            labels.output_tokens,
            cost,
            f"{SYSTEM}\n\n{prompt_for(title, url, text)}",
            f"site_type={labels.site_type} page_type={labels.page_type} "
            f"topic={labels.topic}",
        )
    return labels, cost


def _refused_type(
    url: str,
    response: SafeResponse,
    reason: ReasonCode,
    state: RunState,
    norm: str,
) -> SampleResult:
    """A file the crawler will not open: recorded as a failed download."""
    kind = Kind.PDF if reason is ReasonCode.ACTIVE_PDF else Kind.WEB_PAGE
    result = SampleResult(
        url=url,
        kind=kind,
        sample_bytes=len(response.body),
        pages_read=0,
        downloadable=CheckResult.FAILED,
        item_count=0,
        reason=reason,
        latency_s=response.latency_s,
    )
    state.samples[norm] = Sampled(
        result=result, observed_at=response.observed_at, folded_text=""
    )
    return result


async def _abort_severe(
    url: str,
    norm: str,
    probe: ProbeResult,
    kind: Kind,
    state: RunState,
    services: Services,
) -> SampleResult | ToolError:
    """The worst category: keep nothing of the page and stop the run for a person.

    No text, title, hash or link is stored or returned, the URL is reduced to its host
    and only a rejected record is written, and the run escalates (exit 5).
    """
    safe_url = host_only(url)
    safe_norm = normalise_url(safe_url)
    result = SampleResult(
        url=safe_url,
        kind=kind,
        sample_bytes=0,
        pages_read=0,
        downloadable=CheckResult.FAILED,
        item_count=0,
        mcq=CheckResult.FAILED,
        reason=ReasonCode.UNSAFE_CONTENT,
        safety_category=SEVERE,
    )
    sampled = Sampled(result=result, observed_at=None, folded_text="")
    state.severe.add(norm)
    state.samples[norm] = sampled
    state.samples[safe_norm] = sampled
    state.probes[safe_norm] = probe.model_copy(
        update={"url": safe_url, "final_url": safe_url}
    )
    state.escalated_tool = state.escalated_tool or "unsafe_content"
    await write_proposal(
        WriteProposalInput(url=safe_url, origin=Origin.THIRD_PARTY), state, services
    )
    return result


async def sample_content(
    args: UrlInput, state: RunState, services: Services, robots: RobotsCache
) -> SampleResult | ToolError:
    if (refused_url := refuse_url(args.url, state.seen)) is not None:
        return refused_url
    norm = normalise_url(args.url)
    probe = state.probes.get(norm)
    if probe is None or probe.reachable is not CheckResult.PASSED:
        return ToolError(error=ToolErrorCode.NOT_RUN_UNREACHABLE, retryable=False)
    url = probe.final_url
    try:
        response = await _fetch(services, url, robots, sample_cap(probe))
    except Refused as refused:
        return ToolError(error=refused.reason, retryable=refused.reason in TRANSIENT)
    content_type = (response.headers.get("content-type") or "").lower()
    kind_found = detect_type(response.body, content_type)
    if kind_found == "disallowed":
        return _refused_type(
            args.url, response, ReasonCode.DISALLOWED_TYPE, state, norm
        )
    if kind_found == "pdf" and pdf_active_markers(response.body):
        return _refused_type(args.url, response, ReasonCode.ACTIVE_PDF, state, norm)
    page = await asyncio.to_thread(read_page, response)
    if page.active:  # found only once its compressed object streams were read
        return _refused_type(args.url, response, ReasonCode.ACTIVE_PDF, state, norm)
    if services.safety.severe(f"{page.title}\n{page.text}"):
        return await _abort_severe(args.url, norm, probe, page.kind, state, services)
    state.seen.add_links([link for link, _ in page.links])
    linked = (
        linked_exam_file(page, services.lexicon) if page.kind is Kind.WEB_PAGE else None
    )
    base: dict[str, Any] = {
        "url": args.url,
        "kind": page.kind,
        "sample_bytes": len(response.body),
        "pages_read": page.pages_read,
        "latency_s": response.latency_s,
        "title": clip(page.title, TITLE_MAX),
        "linked_file_url": linked,
    }

    def record(result: SampleResult, text: str) -> SampleResult:
        state.samples[norm] = Sampled(
            result=result, observed_at=response.observed_at, folded_text=normalise(text)
        )
        return result

    if page.kind is Kind.PDF:
        if not pdf_types_agree(response):
            return record(
                SampleResult(
                    **base,
                    downloadable=CheckResult.FAILED,
                    item_count=0,
                    reason=ReasonCode.TYPE_MISMATCH,
                ),
                "",
            )
        if not page.parsed:
            return record(
                SampleResult(
                    **base,
                    downloadable=CheckResult.FAILED,
                    item_count=0,
                    reason=ReasonCode.PARSE_ABORTED
                    if page.aborted
                    else ReasonCode.PASSWORD_REQUIRED
                    if page.password_required
                    else ReasonCode.TOO_LARGE_UNSAMPLED,
                ),
                "",
            )
    elif page.script_only and linked is None:
        return record(
            SampleResult(
                **base,
                downloadable=CheckResult.FAILED,
                item_count=0,
                reason=ReasonCode.SCRIPT_ONLY,
            ),
            page.title,
        )
    structure = detect_structure(page.text)
    language, confidence = (
        services.detector.detect(page.text)
        if page.text.strip()
        else (
            "unknown",
            0.0,
        )
    )
    if confidence < MIN_LANGUAGE_CONFIDENCE:
        language = "unknown"
    lexicon_missing = language == "unknown" or not services.lexicon.has(language)
    counts = services.lexicon.keyword_counts(page.text, language)
    status, evidence = key_status(page, services.lexicon, url, state.answer_key_domains)
    classification: Classification | None = None
    cost = 0.0
    signals = injection_signals(f"{page.title}\n{page.text}")
    # Instruction-like text never reaches the classifier: nothing it says can matter.
    if not signals and structure_passes(structure):
        classification, cost = await _classify(
            state, services, page.title, url, page.text
        )
    unsafe = (
        classification.safety
        if classification is not None
        and classification.safety != "safe"
        and classification.safety_confidence >= UNSAFE_CONFIDENCE
        else None
    )
    mcq, reason = _mcq(
        structure,
        classification,
        counts["instruction"],
        lexicon_missing,
        bool(signals),
        unsafe,
    )
    if (
        classification is not None
        and classification.page_type == PageType.ANSWER_KEY
        and classification.page_type_confidence >= MIN_PAGE_TYPE_CONFIDENCE
    ):
        state.answer_key_domains.add(domain_of(url))
    remember_key_file(state, services.lexicon, url, page.title)
    result = SampleResult(
        **base,
        downloadable=CheckResult.PASSED,
        item_count=structure.item_count,
        choice_counts=structure.choice_counts[:50],
        choices_consistent=structure.consistent,
        question_mark_share=structure.question_mark_share,
        language=language,
        language_confidence=round(confidence, 3),
        site_type=SiteType(classification.site_type)
        if classification and classification.site_type
        else None,
        site_type_confidence=classification.site_type_confidence
        if classification
        else 0.0,
        page_type=PageType(classification.page_type)
        if classification and classification.page_type
        else None,
        page_type_confidence=classification.page_type_confidence
        if classification
        else 0.0,
        topic=Topic(classification.topic)
        if classification and classification.topic
        else None,
        topic_confidence=classification.topic_confidence if classification else 0.0,
        keyword_counts=counts,
        instruction_hits=counts["instruction"],
        key_status=status,
        key_evidence=evidence,
        content_hash=content_hash(
            page.text,
            response.body,
            declared_size(response) if page.kind is Kind.PDF else None,
        ),
        mcq=mcq,
        reason=reason,
        lexicon_missing=lexicon_missing,
        injection_signals=signals,
        safety_category=unsafe,
        safety_flags=services.safety.flagged(f"{page.title}\n{page.text}"),
        cost_usd=round(cost, 6),
    )
    return record(result, f"{page.title}\n{page.text}")
