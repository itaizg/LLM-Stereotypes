"""Progress logs for the eval commands (constitution, Project Constraints).

Why this exists: a live dump ran 16 minutes with no output, so nobody could tell a slow
run from a stuck one. Every command that fetches or records writes these lines to
stderr and to a log file, so a person watching sees work, and silence means a hang:

* the plan at the start, one line per unit of work with its outcome and time, ``n of N``
  against the total, every retry, skip and failure with its reason, and a summary;
* a heartbeat line at least every ``HEARTBEAT_S`` seconds while a unit still runs.

Only URLs that have passed ``redact_url`` and ids go into a line: never a key, never
page text.
"""

from __future__ import annotations

import contextlib
import logging
import sys
from collections.abc import AsyncGenerator, Generator
from pathlib import Path

from pipeline import progress
from pipeline.progress import HEARTBEAT_S, Unit

__all__ = ["HEARTBEAT_S", "Progress", "Unit", "run_log"]

LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

log = logging.getLogger("crawler.evals")


@contextlib.contextmanager
def run_log(path: Path | None) -> Generator[None]:
    """Send the ``crawler.evals`` logs to stderr and, when given, to ``path``.

    Handlers are added and removed here, not at import, so a test or a second command
    in one process never sees a stale handler. The logger still propagates, so a test
    can read it with ``caplog``.
    """
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(path, encoding="utf-8"))
    formatter = logging.Formatter(LOG_FORMAT, LOG_DATE_FORMAT)
    old_level = log.level
    for handler in handlers:
        handler.setFormatter(formatter)
        log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        yield
    finally:
        log.setLevel(old_level)
        for handler in handlers:
            log.removeHandler(handler)
            handler.close()


class Progress(progress.Progress):
    """The shared counter, writing to the eval commands' log."""

    def __init__(self) -> None:
        super().__init__(log)

    @contextlib.asynccontextmanager
    async def heartbeat(self, interval_s: float = HEARTBEAT_S) -> AsyncGenerator[None]:
        """``beating`` for the commands that run on an event loop."""
        with self.beating(interval_s):
            yield
