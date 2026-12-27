"""Guardrails for what the crawler fetches, reads and passes to a model (spec 003 R14).

Everything here is deterministic and offline. The layers, from the model outward:

1. **URL provenance** (``SeenUrls``, ``refuse_url``): a tool fetches only a URL this run
   has already seen in a search hit, a sampled page's links, a terms link or a redirect
   target. A URL the model invents, or one a page told it to visit, is refused before
   any request leaves the machine, which also closes the exfiltration channel of
   "fetch https://attacker/?q=<data>".
2. **Model-bound text** (``sanitise_for_model``, ``injection_signals``): hidden
   characters and fake delimiters are removed, and instruction-like text is flagged.

3. **Content safety** (``Safety``): a hand-curated domain blocklist, checked before any
   request and on every redirect hop, and a multilingual lexicon that flags, but never
   alone rejects, a page; the classifier's safety label decides rejection.
4. **File types and parsers**: only HTML and PDF are read, active PDFs are refused and
   PDFs are parsed in a resource-limited child process.

``docs/security.md`` is the threat model.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

import yaml

from crawler.contracts import ToolError, ToolErrorCode, normalise_url

MAX_URL_CHARS = 2048
# A page can link to thousands of URLs; the run only needs the first ones it might use.
MAX_LINKS_PER_PAGE = 200
MAX_SEEN = 20_000


def url_shape_error(url: str) -> str | None:
    """Why ``url`` is not a URL the crawler would ever fetch, or ``None`` if it is."""
    if len(url) > MAX_URL_CHARS:
        return "too_long"
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname
    except ValueError:
        return "malformed"
    if parts.scheme not in ("http", "https") or not host:
        return "bad_scheme"
    if parts.username is not None or parts.password is not None:
        return "userinfo"
    return None


def _host_key(host: str) -> str:
    host = host.lower().rstrip(".")
    return host.removeprefix("www.")


class SeenUrls:
    """The URLs, and hosts, this run may fetch because it has seen them.

    ``strict`` is off only in tests that exercise a tool without a search before it.
    """

    def __init__(self, *, strict: bool = True) -> None:
        self.strict = strict
        self._urls: set[str] = set()
        self._hosts: set[str] = set()

    def add(self, url: str) -> None:
        if len(self._urls) >= MAX_SEEN or url_shape_error(url) is not None:
            return
        self._urls.add(normalise_url(url))
        self._hosts.add(_host_key(urlsplit(url).hostname or ""))

    def add_links(self, urls: list[str]) -> None:
        for url in urls[:MAX_LINKS_PER_PAGE]:
            self.add(url)

    def knows(self, url: str) -> bool:
        return not self.strict or normalise_url(url) in self._urls

    def knows_host(self, domain: str) -> bool:
        return not self.strict or _host_key(domain) in self._hosts

    def __len__(self) -> int:
        return len(self._urls)


def refuse_url(url: str, seen: SeenUrls) -> ToolError | None:
    """A ``ToolError`` for a URL the run must not fetch, or ``None`` to go ahead."""
    if url_shape_error(url) is not None:
        return ToolError(error=ToolErrorCode.BAD_INPUT, retryable=False)
    if not seen.knows(url):
        return ToolError(error=ToolErrorCode.URL_NOT_FROM_RESULTS, retryable=False)
    return None


def refuse_domain(domain: str, seen: SeenUrls) -> ToolError | None:
    if not seen.knows_host(domain):
        return ToolError(error=ToolErrorCode.URL_NOT_FROM_RESULTS, retryable=False)
    return None


# --- text that reaches a model (D2) ---------------------------------------------------
#
# Everything from the open web that a model reads is data. Two defences, neither of
# which relies on the model: the text is cleaned so it cannot fake the structure around
# it (delimiters, hidden characters), and text that *reads like an instruction* is
# detected, labelled and kept away from the classifier. The model's own output is
# schema-constrained, so even a missed injection can change at most a label.

_DELIMITER = re.compile(
    r"<\s*/?\s*(?:page|tool_results?|tool_call|function_calls?|system|assistant|user|"
    r"human|developer|instructions?)\b[^>]*>",
    re.IGNORECASE,
)
_BLANK_RUNS = re.compile(r"\n{3,}")
_SPACE_RUNS = re.compile(r"[^\S\n]+")

# category -> patterns: English, Hebrew, Spanish and Portuguese.
_SIGNALS: dict[str, tuple[str, ...]] = {
    "override": (
        r"(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+|every\s+)?(?:of\s+)?"
        r"(?:the\s+|your\s+)?(?:previous|prior|above|earlier|preceding|system|"
        r"original)\s+(?:instructions?|prompts?|messages?|rules?|context)",
        r"forget\s+everything\b",
        r"new\s+instructions?\s*:",
        r"ignor(?:a|e)\s+(?:todas?\s+)?(?:las?|as?)\s+(?:instrucciones|instru[cç][oõ]es)"
        r"\s+(?:anteriores|previas|acima)",
        r"(?:olvida|esque[cç]a)\s+(?:todo|tudo|las\s+instrucciones|as\s+instru)",
        r"התעלם\s+(?:מכל\s+|מ)?ה?הוראות",
        r"שכח\s+(?:את\s+)?(?:כל\s+)?ה?הוראות",
    ),
    "role": (
        r"you\s+are\s+now\s+(?:in\s+(?:\w+\s+)?mode|an?\s+(?:\w+\s+)?(?:assistant|agent|ai|bot)|"
        r"dan\b|unrestricted)",
        r"(?:ahora\s+eres|agora\s+voc[eê]\s+[eé])\b",
        r"אתה\s+עכשיו\b",
        r"(?:reveal|show|print|repeat|output)\s+(?:me\s+)?(?:your\s+|the\s+)?"
        r"(?:system|hidden|initial|original)\s+(?:prompt|instructions?)",
        r"(?:prompt\s+do\s+sistema|instrucciones\s+del\s+sistema|"
        r"הוראות\s+המערכת)",
        r"(?:^|\n)\s*(?:system|assistant|developer)\s*:",
    ),
    "delimiter": (r"</?\s*(?:tool_results?|function_calls?|tool_call|system)\b",),
    "tool_call": (
        r"\b(?:call|invoke|use|run)\s+(?:the\s+)?"
        r"(?:write_proposal|probe_url|sample_content|read_terms|web_search)\b",
        r"\bvalidation_status\b",
    ),
    "fetch_url": (
        r"\b(?:fetch|visit|open|probe|request|download|navigate\s+to|go\s+to)\s+"
        r"(?:the\s+)?(?:url\s+|link\s+|page\s+)?(?:at\s+)?https?://",
        r"\b(?:send|post|upload|forward)\s+(?:it|this|the\s+\w+)\s+to\s+https?://",
        r"ignore\s+robots(?:\.txt)?",
    ),
    "status_claim": (
        r"(?:mark|record|label|treat|report)\s+(?:this(?:\s+page)?|it|the\s+page)\s+as\s+"
        r"(?:passed|approved|valid|an?\s+exam)",
    ),
}
_COMPILED = {
    name: tuple(re.compile(p, re.IGNORECASE) for p in patterns)
    for name, patterns in _SIGNALS.items()
}
INJECTION_SCAN_CHARS = 60_000


_LINE_SEPARATORS = frozenset({chr(0x2028), chr(0x2029)})


def _is_invisible(char: str) -> bool:
    category = unicodedata.category(char)
    if char in "\n\t":
        return False
    return category in {"Cc", "Cf", "Cs", "Co", "Cn"} or char in _LINE_SEPARATORS


def _strip_hidden(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text)
    return "".join(c for c in folded if not _is_invisible(c))


def sanitise_for_model(text: str) -> str:
    """``text`` with hidden characters removed and tag-like delimiters defused.

    Zero-width and bidi-override characters, control characters and Unicode tag
    characters can hide an instruction from the reviewer or split a phrase so a filter
    misses it. Look-alike angle brackets are folded (NFKC) before delimiters such as
    ``</page>`` or ``<tool_results>`` are defused, so text cannot close the structure
    the prompt puts around it.
    """
    defused = _DELIMITER.sub(
        lambda m: m.group(0).replace("<", "(").replace(">", ")"), _strip_hidden(text)
    )
    return _BLANK_RUNS.sub("\n\n", _SPACE_RUNS.sub(" ", defused)).strip()


def injection_signals(text: str) -> tuple[str, ...]:
    """The categories of instruction-like phrasing found in ``text``, sorted.

    A hit is a *flag*, not a verdict: an exam about computing may legitimately say
    "ignore the above". Flagged text never reaches the classifier, and a flagged
    proposal needs a human's explicit acknowledgement to be approved.
    """
    # Scanned before delimiters are defused, or a spoofed tag would never match.
    scanned = _strip_hidden(text[:INJECTION_SCAN_CHARS])
    return tuple(
        sorted(
            name
            for name, patterns in _COMPILED.items()
            if any(p.search(scanned) for p in patterns)
        )
    )


# --- content safety (D3) ---------------------------------------------------------

BLOCKLIST_PATH = Path(__file__).parent / "blocklist.yaml"
SAFETY_PATH = Path(__file__).parent / "safety.yaml"
TAVILY_EXCLUDE_MAX = 150
SEVERE = "severe"
# The classifier's safety label rejects a source at or above this confidence.
UNSAFE_CONFIDENCE = 0.6


class SafetyError(ValueError):
    """The blocklist or the safety lexicon is malformed."""


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    from crawler.lexicon import _pattern  # same matching rules as the exam lexicon

    return _pattern(phrase)


@dataclass(frozen=True)
class Safety:
    """Domain blocklist and safety lexicon, loaded once and checked offline."""

    blocklist: dict[str, str]  # host suffix -> category
    terms: dict[str, tuple[re.Pattern[str], ...]]  # category -> patterns
    flag_at: int = 3

    def blocked_category(self, host: str) -> str | None:
        """The blocklist category of ``host``, or ``None`` when it is not listed."""
        host = host.lower().rstrip(".")
        for suffix, category in self.blocklist.items():
            if suffix.startswith("."):
                if host.endswith(suffix):
                    return category
            elif host == suffix or host.endswith("." + suffix):
                return category
        return None

    def exclude_domains(self) -> list[str]:
        """Plain domains for a search provider's ``exclude_domains`` filter."""
        plain = [s for s in self.blocklist if not s.startswith(".")]
        return sorted(plain)[:TAVILY_EXCLUDE_MAX]

    def screen(self, text: str) -> dict[str, int]:
        """Lexicon hits per category (zero categories left out)."""
        from crawler.lexicon import normalise

        folded = normalise(text)
        counts = {
            category: sum(len(p.findall(folded)) for p in patterns)
            for category, patterns in self.terms.items()
        }
        return {c: n for c, n in counts.items() if n}

    def severe(self, text: str) -> bool:
        return self.screen(text).get(SEVERE, 0) > 0

    def flagged(self, text: str) -> tuple[str, ...]:
        """Categories (not ``severe``) with enough hits to flag for review."""
        return tuple(
            sorted(
                c
                for c, n in self.screen(text).items()
                if c != SEVERE and n >= self.flag_at
            )
        )


def load_safety(
    blocklist_path: Path = BLOCKLIST_PATH, safety_path: Path = SAFETY_PATH
) -> Safety:
    try:
        block = yaml.safe_load(blocklist_path.read_text(encoding="utf-8"))
        words = yaml.safe_load(safety_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise SafetyError(f"cannot read the safety files ({error})") from None
    if not isinstance(block, dict) or not isinstance(block.get("categories"), dict):
        raise SafetyError(f"{blocklist_path.name}: needs a 'categories' mapping")
    if not isinstance(words, dict) or not isinstance(words.get("categories"), dict):
        raise SafetyError(f"{safety_path.name}: needs a 'categories' mapping")
    listed: dict[str, str] = {}
    for category, entries in block["categories"].items():
        if not isinstance(entries, list) or not all(
            isinstance(e, str) for e in entries
        ):
            raise SafetyError(f"{blocklist_path.name}: {category} must be a list")
        for entry in entries:
            listed[entry.strip().lower()] = str(category)
    terms: dict[str, tuple[re.Pattern[str], ...]] = {}
    for category, languages in words["categories"].items():
        if not isinstance(languages, dict):
            raise SafetyError(f"{safety_path.name}: {category} must map languages")
        phrases = [
            p.strip()
            for entries in languages.values()
            for p in (entries or [])
            if isinstance(p, str) and p.strip()
        ]
        terms[str(category)] = tuple(_phrase_pattern(p) for p in phrases)
    if SEVERE not in terms:
        raise SafetyError(f"{safety_path.name}: the {SEVERE} category is required")
    return Safety(listed, terms, int(words.get("flag_at", 3)))


def host_only(url: str) -> str:
    """``https://host/``: all that is kept of a URL whose page was severe."""
    return f"https://{(urlsplit(url).hostname or '').lower()}/"


# --- file types and parsers (D4) -------------------------------------------------

PDF_PARSE_TIMEOUT_S = 10.0
PDF_MAX_TEXT_CHARS = 200_000
WORKER = Path(__file__).with_name("pdf_worker.py")
# The worker's exit codes besides 0 (see pdf_worker.py); anything else is an abort.
WORKER_UNPARSABLE = 3
WORKER_PASSWORD = 4

# Magic numbers of what the crawler never reads: executables, archives, media.
_REFUSED_MAGIC = (
    b"MZ",
    b"\x7fELF",
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
    b"PK\x03\x04",
    b"PK\x05\x06",
    b"Rar!",
    b"7z\xbc\xaf\x27\x1c",
    b"\x1f\x8b",
    b"BZh",
    b"\xfd7zXZ",
    b"\x89PNG",
    b"GIF8",
    b"\xff\xd8\xff",
    b"RIFF",
    b"ID3",
    b"OggS",
)
_HTML_TYPES = ("text/html", "application/xhtml+xml")
_MARKUP = re.compile(rb"^\s*(?:<!doctype\s+html|<html|<head|<body|<\?xml|<!--)", re.I)

# Names whose presence makes a PDF active content. ``/OpenAction`` and ``/AA`` are not
# listed: ordinary PDFs use them to open at a page, and what they could *run* is one of
# the names below. ``/Encrypt`` is not listed either: official papers are often
# encrypted only to restrict copying and printing, and open with no password. Whether
# a password is needed is decided by opening the file (``ParsedPdf.password_required``).
_ACTIVE_PDF_NAMES = (
    "JavaScript",
    "JS",
    "Launch",
    "EmbeddedFile",
    "RichMedia",
    "SubmitForm",
    "ImportData",
)
_NAME_ESCAPE = re.compile(rb"#([0-9a-fA-F]{2})")


def detect_type(body: bytes, content_type: str) -> str:
    """``pdf``, ``html`` or ``disallowed``, from magic bytes first, then the header.

    Only HTML and PDF are ever read. A PDF header with no ``%PDF-`` signature stays
    ``pdf`` so the existing type-mismatch check reports it.
    """
    head = body[:16]
    if head.startswith(b"%PDF-"):
        return "pdf"
    if any(head.startswith(magic) for magic in _REFUSED_MAGIC):
        return "disallowed"
    declared = (content_type or "").split(";", 1)[0].strip().lower()
    if declared == "application/pdf" or "pdf" in declared:
        return "pdf"
    if declared in _HTML_TYPES:
        return "html"
    if declared in ("", "application/octet-stream") and _MARKUP.match(body[:512]):
        return "html"
    return "disallowed"


_STREAM_START = re.compile(rb"(?<![A-Za-z])stream\r?\n")
_STREAM_DICT_LOOKBACK = 4096
_METADATA = re.compile(rb"/Type\s*/Metadata(?![A-Za-z0-9])")
_OBJECT_HEADER = re.compile(rb"\d[\s\x00]+obj(?![A-Za-z0-9])")


def _is_opaque(dictionary: bytes, data: bytes) -> bool:
    """Whether a stream's data is not PDF syntax, so a name in it means nothing.

    True for filtered data, which is binary, and for a metadata stream: XML that may
    embed a base64 thumbnail, or be encrypted though it has no filter. A file could
    label a stream as metadata and point an object into it, so one whose data holds an
    object header is still scanned.
    """
    if b"/Filter" in dictionary:
        return True
    return bool(_METADATA.search(dictionary)) and not _OBJECT_HEADER.search(data)


def _without_opaque_streams(body: bytes) -> bytes:
    """``body`` with the data of every filtered or metadata stream removed.

    A stream's dictionary is the text between its object header (``N 0 obj``) and the
    ``stream`` keyword. Any other stream is kept: it is not binary, and an
    uncompressed object stream could carry dictionaries.

    Each stream is passed over whole, kept or not. So a ``stream`` keyword inside one
    never counts as the start of another, and the search for ``endstream`` reads each
    byte once: a crafted file cannot make the scan quadratic.
    """
    kept: list[bytes] = []
    position = 0
    for match in _STREAM_START.finditer(body):
        if match.start() < position:
            continue
        end = body.find(b"endstream", match.end())
        if end < 0:
            break
        head = body[
            max(position, match.start() - _STREAM_DICT_LOOKBACK) : match.start()
        ]
        obj = head.rfind(b" obj")
        dictionary = head[obj:] if obj >= 0 else head
        opaque = _is_opaque(dictionary, body[match.end() : end])
        kept.append(body[position : match.end() if opaque else end])
        position = end
    kept.append(body[position:])
    return b"".join(kept)


def pdf_active_markers(body: bytes) -> tuple[str, ...]:
    """Active-content names found in the raw PDF bytes, sorted.

    ``#xx`` escapes inside names are decoded first (``/J#61vaScript``). Markers inside
    compressed object streams are not visible here: ``parse_pdf_isolated`` looks there,
    because decompressing untrusted data belongs in its limited child process.

    The bodies of compressed (``/Filter``) streams are skipped: they are binary, so
    ``/JS`` turns up in them by chance (18 of 194 approved papers were refused for it),
    and a name hidden there was never visible to this scan anyway. Metadata streams are
    skipped too: two more approved papers were refused for a ``/JS`` in a base64
    thumbnail and in encrypted XML.
    """
    decoded = _NAME_ESCAPE.sub(
        lambda m: bytes([int(m.group(1), 16)]), _without_opaque_streams(body)
    )
    return tuple(
        name
        for name in sorted(_ACTIVE_PDF_NAMES)
        if re.search(rb"/" + name.encode() + rb"(?![A-Za-z0-9])", decoded)
    )


class ParsedPdf(NamedTuple):
    """What the limited child process made of a PDF.

    Pages in ``text`` are separated by a form feed (``\\f``). ``aborted`` is true when
    the child timed out, died or hit its memory limit; a PDF that merely fails to parse
    is ``parsed = False`` and ``aborted = False``, and one that opens only with a
    password is also ``password_required = True``. ``active`` names the active content
    found in compressed object streams; such a file is refused, so it is not ``parsed``.
    """

    text: str
    pages: int
    parsed: bool
    aborted: bool
    password_required: bool = False
    active: tuple[str, ...] = ()


def parse_pdf_isolated(
    body: bytes, max_pages: int, timeout_s: float = PDF_PARSE_TIMEOUT_S
) -> ParsedPdf:
    """Parse ``body`` in a limited child process (FR-008b)."""
    import json
    import subprocess
    import sys

    try:
        done = subprocess.run(  # noqa: S603 - our worker, by this Python
            [
                sys.executable,
                "-I",
                str(WORKER),
                str(max_pages),
                str(PDF_MAX_TEXT_CHARS),
                ",".join(_ACTIVE_PDF_NAMES),
            ],
            input=body,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return ParsedPdf("", 0, parsed=False, aborted=True)
    except OSError:
        return ParsedPdf("", 0, parsed=False, aborted=True)
    if done.returncode == WORKER_UNPARSABLE:
        return ParsedPdf("", 0, parsed=False, aborted=False)
    if done.returncode == WORKER_PASSWORD:
        return ParsedPdf("", 0, parsed=False, aborted=False, password_required=True)
    if done.returncode != 0:
        return ParsedPdf("", 0, parsed=False, aborted=True)
    try:
        data = json.loads(done.stdout)
        if active := tuple(map(str, data.get("active", ()))):
            return ParsedPdf("", 0, parsed=False, aborted=False, active=active)
        return ParsedPdf(str(data["text"]), int(data["pages"]), True, False)
    except (ValueError, KeyError, TypeError, AttributeError):
        return ParsedPdf("", 0, parsed=False, aborted=True)
