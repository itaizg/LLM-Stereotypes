"""The last line of the ledger after a write that was cut off (spec 008, R6).

Events are not ASCII-escaped, so a tear can fall inside a character: the file is split
as bytes, and only whole lines are decoded.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)


def _is_whole(raw: bytes) -> bool:
    """A cut event is never valid JSON. What parses is kept, for the reader to judge."""
    try:
        json.loads(raw.decode("utf-8"))
    except ValueError:
        return False
    return True


def whole_lines(path: Path) -> list[bytes]:
    """The ledger's lines without a torn last one. A torn line was never committed."""
    *lines, tail = path.read_bytes().split(b"\n")
    return [*lines, tail] if tail and _is_whole(tail) else lines


def repair(path: Path) -> None:
    """Make the file end where its last whole event ends, before an append.

    Called by the writer, which holds the pipeline's write lock.
    """
    if not path.exists():
        return
    data = path.read_bytes()
    if not data or data.endswith(b"\n"):
        return
    keep = data.rfind(b"\n") + 1
    if _is_whole(data[keep:]):
        with path.open("ab") as handle:
            handle.write(b"\n")
        return
    log.warning("%s: dropping a torn last line of %d bytes", path, len(data) - keep)
    os.truncate(path, keep)
