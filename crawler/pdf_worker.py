"""Child process that parses a PDF under resource limits (spec 003 FR-008b).

Run as a script, never imported: ``python -I pdf_worker.py MAX_PAGES MAX_CHARS``, PDF
bytes on stdin, a JSON object on stdout. Exit code 3 means the file could not be
parsed, 4 that it opens only with a password; an encrypted file that opens with the
empty password (copy and print restrictions) is read like any other. It imports only
the standard library and ``pdfplumber``, so a hostile PDF can reach nothing of the
crawler. The parent enforces
the wall-clock timeout; the limits here cap memory and CPU where the platform allows.
"""

from __future__ import annotations

import io
import json
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pdfplumber.page import Page

MEMORY_BYTES = 512 * 1024 * 1024
CPU_SECONDS = 10
UNPARSABLE = 3
PASSWORD_REQUIRED = 4
# A page is read as two columns when a vertical gutter in its middle band is crossed by
# at most this share of its words and each side holds at least MIN_COLUMN_SHARE of them.
GUTTER_BAND = (0.3, 0.7)
MAX_GUTTER_CROSSING = 0.03
MIN_COLUMN_SHARE = 0.2
# A page is vertical (tategaki) when, read across, nearly all of its words are one
# character: each row then cuts one character from every column. Measured on the
# Common Test: 国語 prose pages have 220-1170 words, 86-97% single; a map page with
# one-character labels (地理A) had 76 words, 68% single, so both limits matter.
VERTICAL_MIN_WORDS = 200
VERTICAL_SINGLE_CHAR_SHARE = 0.8


def _limit() -> None:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
    except (ImportError, ValueError, OSError):
        pass  # not every platform allows a limit; the parent's timeout still applies


def gutter(words: list[tuple[float, float]], width: float) -> float | None:
    """The x of a two-column page's gutter, or None for a one-column page.

    ``words`` are (x0, x1) extents. Two-column papers (ENEM) read line by line across
    the page interleave both columns, so a question's choices come out mixed with its
    neighbour's; reading each column whole keeps them in order. A full-width paragraph
    crosses the middle, so a one-column page never finds a gutter.
    """
    if not words:
        return None
    best: tuple[int, float] | None = None
    for step in range(int(width * GUTTER_BAND[0]), int(width * GUTTER_BAND[1]) + 1):
        x = float(step)
        crossing = sum(1 for x0, x1 in words if x0 < x < x1)
        if best is None or crossing < best[0]:
            best = (crossing, x)
    assert best is not None
    crossing, x = best
    left = sum(1 for _, x1 in words if x1 <= x)
    right = sum(1 for x0, _ in words if x0 >= x)
    total = len(words)
    if crossing > MAX_GUTTER_CROSSING * total:
        return None
    if min(left, right) < MIN_COLUMN_SHARE * total:
        return None
    return x


def is_vertical(words: list[str]) -> bool:
    """Whether a page read across comes out as vertical text cut into single characters.

    Japanese papers (the Common Test's 国語) set prose top to bottom in columns read
    right to left. Read across, each line takes one character from every column, so
    the words are almost all one character long.
    """
    if len(words) < VERTICAL_MIN_WORDS:
        return False
    single = sum(1 for word in words if len(word) == 1)
    return single / len(words) >= VERTICAL_SINGLE_CHAR_SHARE


def page_text(page: Page) -> str:
    # Bold drawn by overprinting doubles each glyph ("AA convergência"); keep one.
    page = page.dedupe_chars()
    words = page.extract_words()
    if is_vertical([w["text"] for w in words]):
        # Characters top to bottom, columns right to left; each column becomes a line.
        return (
            page.extract_text(
                line_dir="rtl",
                char_dir="ttb",
                line_dir_render="ttb",
                char_dir_render="ltr",
            )
            or ""
        )
    x = gutter([(w["x0"], w["x1"]) for w in words], float(page.width))
    if x is None:
        return page.extract_text() or ""
    left = page.crop((0, 0, x, page.height)).extract_text() or ""
    right = page.crop((x, 0, page.width, page.height)).extract_text() or ""
    return f"{left}\n{right}"


def main() -> int:
    _limit()
    max_pages, max_chars = int(sys.argv[1]), int(sys.argv[2])
    data = sys.stdin.buffer.read()
    import pdfplumber
    from pdfminer.pdfdocument import PDFDocument, PDFPasswordIncorrect
    from pdfminer.pdfparser import PDFParser

    try:
        PDFDocument(PDFParser(io.BytesIO(data)), password="")
    except PDFPasswordIncorrect:
        return PASSWORD_REQUIRED

    with pdfplumber.open(io.BytesIO(data)) as pdf:
        pages = pdf.pages[:max_pages]
        # One form feed between pages, so the parent can use as few pages as it needs.
        texts = [page_text(page).replace("\f", " ") for page in pages]
        text = "\f".join(texts)[:max_chars]
        json.dump({"text": text, "pages": len(pages)}, sys.stdout)
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception:  # any other parse failure is "could not parse"
        code = UNPARSABLE
    sys.exit(code)
