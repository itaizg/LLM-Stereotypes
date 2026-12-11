"""Link relevance for discovery (spec 005, research R6).

One rule, used in one place, so the label suggestion, the site-discovery filter and the
hop filter disagree only where a person corrects the rule, and E1 reports how often that
happens. The host alone never makes a URL relevant: an official domain's sitemap also
lists news, admissions and programme pages, and accepting the whole host would flood a
run's worklist and spend its budget on them.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, unquote, urlsplit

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
