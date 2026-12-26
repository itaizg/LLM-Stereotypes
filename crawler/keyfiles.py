"""Answer-key files found by name, and the paper each one keys.

Check 4 (key status, R13) reads a page's links and text. A PDF has neither links nor,
in its first sampled pages, an answer grid, and a key file never reaches the classifier
(it holds answers, not 5+ items), so in run cr_20261207T150702_2059 both passed papers
were ``not_found`` while the Korean paper's key had been sampled in the same run.

This module closes that gap with filenames: a sampled file named as a key marks its
site, and a paper whose name is the key's name minus the key words points at it.
"""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote, urlsplit

from crawler.contracts import domain_of
from crawler.lexicon import Lexicon
from crawler.runstate import RunState

# Singular English words that name a key in a filename ("..._answer.pdf"). The lexicon
# holds "answers" but not "answer", which page text uses for "choose the best answer";
# a filename token has no such reading.
_KEY_FILENAME_WORDS = frozenset({"answer", "solution", "solutions"})
_NAME_SPLIT = re.compile(r"[\s_\-.()+\[\],]+")


def name_tokens(url: str) -> tuple[str, ...]:
    """Lower-cased tokens of the URL's filename, extension dropped."""
    name = unicodedata.normalize("NFKC", unquote(urlsplit(url).path.rsplit("/", 1)[-1]))
    name = name.lower()
    stem = name.rsplit(".", 1)[0] if "." in name else name
    return tuple(t for t in _NAME_SPLIT.split(stem) if t)


def _is_key_word(token: str, lexicon: Lexicon) -> bool:
    return token in _KEY_FILENAME_WORDS or lexicon.any_language_counts(token)["key"] > 0


def remember_key_file(state: RunState, lexicon: Lexicon, url: str, title: str) -> None:
    """Record a sampled file whose filename or title says it is an answer key.

    The site joins ``answer_key_domains`` (so later papers there are ``likely``), and a
    key named in its filename is kept for ``sibling_key``.
    """
    tokens = name_tokens(url)
    stripped = tuple(t for t in tokens if not _is_key_word(t, lexicon))
    in_name = len(stripped) < len(tokens)
    if not in_name and lexicon.any_language_counts(title)["key"] == 0:
        return
    state.answer_key_domains.add(domain_of(url))
    if in_name and stripped:
        state.answer_key_files[url] = stripped


def sibling_key(url: str, key_files: dict[str, tuple[str, ...]]) -> str | None:
    """A same-site key file whose name is this file's name plus key words.

    ``2027-suneung-korean.pdf`` matches ``2027-suneung-korean_answer.pdf``. The match
    is exact, not fuzzy: a wrong pairing would send the reviewer to the wrong key,
    while a missed one only leaves the status at ``likely``. When several keys share the
    name, the one in the paper's own folder is taken, and otherwise none.
    """
    tokens = name_tokens(url)
    if not tokens:
        return None
    site = domain_of(url)
    matches = [
        key_url
        for key_url, stripped in key_files.items()
        if stripped == tokens and key_url != url and domain_of(key_url) == site
    ]
    if len(matches) > 1:  # the same name in several folders: only our own folder's key
        folder = _folder(url)
        matches = [m for m in matches if _folder(m) == folder]
    return matches[0] if len(matches) == 1 else None


def _folder(url: str) -> str:
    return urlsplit(url).path.rpartition("/")[0]
