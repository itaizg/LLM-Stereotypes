"""Link relevance for discovery (spec 005, research R6).

One rule, used in one place, so the label suggestion, the site-discovery filter and the
hop filter disagree only where a person corrects the rule, and E1 reports how often that
happens. The host alone never makes a URL relevant: an official domain's sitemap also
lists news, admissions and programme pages, and accepting the whole host would flood a
run's worklist and spend its budget on them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

from crawler.contracts import normalise_url
from crawler.lexicon import Lexicon

DOCUMENT_EXTENSIONS = frozenset(
    {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip"}
)
_SEPARATORS = re.compile(r"[-_+./\\]+")


def _extension(name: str) -> str:
    dot = name.rfind(".")
    return name[dot:].lower() if dot >= 0 else ""


def _file_names(url: str) -> list[str]:
    """The path's last segment and every query value, as file names to look at.

    Some official sites serve a file as ``abm.php?...&n=2024_or_19_sugaku1A.pdf``, so
    the document extension is in a query value, not in the path.
    """
    parts = urlsplit(url)
    names = [unquote(parts.path.rsplit("/", 1)[-1])]
    names.extend(unquote(value) for _, value in parse_qsl(parts.query))
    return [n for n in names if n]


def is_document_url(url: str) -> bool:
    """True when the path or a query value ends in a document extension."""
    return any(_extension(name) in DOCUMENT_EXTENSIONS for name in _file_names(url))


def _words(text: str) -> str:
    """Separators become spaces, so ``practice-test-4`` matches ``practice test``."""
    return _SEPARATORS.sub(" ", text)


def _term_hits(text: str, lexicon: Lexicon) -> tuple[int, int]:
    counts = lexicon.any_language_counts(_words(text))
    return counts["exam"], counts["key"]


def looks_relevant(url: str, title: str, lexicon: Lexicon) -> bool:
    """Whether a URL and title look like an exam file or a page about exam files.

    - A document: its file name or title carries exam or key terms.
    - Anything else: its title or path carries exam terms.
    """
    if is_document_url(url):
        names = " ".join(_file_names(url))
        exam, key = _term_hits(f"{names} {title}", lexicon)
        return exam + key > 0
    path = unquote(urlsplit(url).path)
    exam, _ = _term_hits(f"{path} {title}", lexicon)
    return exam > 0


# --- harvesting (FR-014, research R4/R7) ---------------------------------------------


@dataclass(frozen=True)
class HarvestedFile:
    """A document link on a page. ``role`` is provisional; the validator settles it."""

    url: str
    anchor: str
    role: Literal["paper", "key"]


@dataclass(frozen=True)
class Harvest:
    files: tuple[HarvestedFile, ...]
    hubs: tuple[str, ...]


def _site(host: str) -> str:
    """Hosts compare case-insensitively, with a leading ``www.`` ignored (R7)."""
    host = host.lower()
    return host[4:] if host.startswith("www.") else host


def harvest(
    links: Iterable[tuple[str, str]], lexicon: Lexicon, *, base_url: str
) -> Harvest:
    """Every exam file and hop candidate among a page's ``(url, anchor)`` links.

    - ``files``: every document link, with or without terms. A link on an already
      relevant page carries that page's context, and many official anchors just read
      "Download". Key terms in the anchor or file name make it a ``key``.
    - ``hubs``: same-site HTML links that pass ``looks_relevant`` with the anchor as
      title, the same rule E1's suggestions use.

    No per-page limit: a cap could only drop real files, and the run budget already
    bounds the work. E2 calls this on recorded links, so it measures the crawler's code.
    """
    base = normalise_url(base_url)
    site = _site(urlsplit(base).hostname or "")
    seen = {base}
    files: list[HarvestedFile] = []
    hubs: list[str] = []
    for raw, anchor in links:
        absolute = urljoin(base_url, raw.strip())
        if urlsplit(absolute).scheme.lower() not in ("http", "https"):
            continue
        url = normalise_url(absolute)
        if url in seen:
            continue
        seen.add(url)
        anchor = " ".join(anchor.split())
        if is_document_url(url):
            names = " ".join(_file_names(url))
            _, key = _term_hits(f"{names} {anchor}", lexicon)
            files.append(HarvestedFile(url, anchor, "key" if key else "paper"))
        elif _site(urlsplit(url).hostname or "") == site and looks_relevant(
            url, anchor, lexicon
        ):
            hubs.append(url)
    return Harvest(files=tuple(files), hubs=tuple(hubs))
