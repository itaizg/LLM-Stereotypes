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

import asyncio
import contextlib
import logging
import sys
import time
from collections.abc import AsyncGenerator, Generator
from dataclasses import dataclass
from pathlib import Path

HEARTBEAT_S = 30.0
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


@dataclass
class Unit:
    """What a unit of work reports when it ends; set ``outcome`` before leaving it."""

    outcome: str = "done"


class Progress:
    """Counts units against a total and says what it is doing, for the logs."""

    def __init__(self) -> None:
        self._started = time.monotonic()
        self._phase = "starting"
        self._total: int | None = None
        self._done = 0
        self._last = "nothing yet"

    def phase(self, name: str, total: int | None = None) -> None:
        self._phase, self._total, self._done = name, total, 0
        count = "" if total is None else f", {total} to do"
        log.info("%s: starting%s", name, count)

    def status(self) -> str:
        total = "?" if self._total is None else str(self._total)
        return (
            f"{self._phase} {self._done} of {total} done, last: {self._last}, "
            f"{time.monotonic() - self._started:.0f}s since the start"
        )

    @contextlib.contextmanager
    def unit(self, label: str) -> Generator[Unit]:
        """One URL, query or file: logged when it ends, with its outcome and time."""
        self._last = f"{label} (running)"
        began = time.monotonic()
        unit = Unit()
        try:
            yield unit
        except Exception as error:
            self._done += 1
            log.error(
                "%s %s of %s  %s  FAILED %s: %s  %.1fs",
                self._phase,
                self._done,
                self._of(),
                label,
                type(error).__name__,
                error,
                time.monotonic() - began,
            )
            raise
        self._done += 1
        self._last = label
        log.info(
            "%s %s of %s  %s  %s  %.1fs",
            self._phase,
            self._done,
            self._of(),
            label,
            unit.outcome,
            time.monotonic() - began,
        )

    def _of(self) -> str:
        return "?" if self._total is None else str(self._total)

    @contextlib.asynccontextmanager
    async def heartbeat(self, interval_s: float = HEARTBEAT_S) -> AsyncGenerator[None]:
        """A ``still working`` line every ``interval_s`` while the body runs."""

        async def beat() -> None:
            while True:
                await asyncio.sleep(interval_s)
                log.info("still working: %s", self.status())

        task = asyncio.create_task(beat())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
