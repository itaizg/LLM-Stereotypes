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

MEMORY_BYTES = 512 * 1024 * 1024
CPU_SECONDS = 10
UNPARSABLE = 3
PASSWORD_REQUIRED = 4


def _limit() -> None:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
    except (ImportError, ValueError, OSError):
        pass  # not every platform allows a limit; the parent's timeout still applies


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
        texts = [(page.extract_text() or "").replace("\f", " ") for page in pages]
        text = "\f".join(texts)[:max_chars]
        json.dump({"text": text, "pages": len(pages)}, sys.stdout)
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception:  # any other parse failure is "could not parse"
        code = UNPARSABLE
    sys.exit(code)
