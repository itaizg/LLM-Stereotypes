"""Guardrails for what the crawler fetches, reads and passes to a model (spec 003 R14).

Everything here is deterministic and offline. The layers, from the model outward:

1. **URL provenance** (``SeenUrls``, ``refuse_url``): a tool fetches only a URL this run
   has already seen in a search hit, a sampled page's links, a terms link or a redirect
   target. A URL the model invents, or one a page told it to visit, is refused before
   any request leaves the machine, which also closes the exfiltration channel of
   "fetch https://attacker/?q=<data>".
2. **Model-bound text** (``sanitise_for_model``, ``injection_signals``): hidden
   characters and fake delimiters are removed, and instruction-like text is flagged.

The module grows one layer per guardrail; ``docs/security.md`` is the threat model.
"""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlsplit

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
