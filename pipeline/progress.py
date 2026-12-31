"""Progress lines for commands that take a while (constitution, Project Constraints).

One line per unit of work with its outcome, time and ``n of N``, and a ``still working``
line at least every ``HEARTBEAT_S`` seconds, so silence means a hang. The run console
reads these lines (spec 008, contracts/stage-output.md). Labels and outcomes are ids,
counts and names chosen by the caller: never page text or a secret.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Generator
from dataclasses import dataclass
from typing import Protocol

HEARTBEAT_S = 30.0


class Log(Protocol):
    """What the lines go to: a ``logging.Logger``, or the crawler's ``RunLog``."""

    def info(self, message: str, /, *args: object) -> None: ...

    def warning(self, message: str, /, *args: object) -> None: ...

    def error(self, message: str, /, *args: object) -> None: ...


@dataclass
class Unit:
    """What a unit of work reports when it ends; set ``outcome`` before leaving it."""

    outcome: str = "done"


class Progress:
    """Counts units against a total and says what it is doing."""

    def __init__(self, log: Log) -> None:
        self._log = log
        self._started = time.monotonic()
        self._phase = "starting"
        self._total: int | None = None
        self._done = 0
        self._last = "nothing yet"

    def phase(self, name: str, total: int | None = None) -> None:
        self._phase, self._total, self._done = name, total, 0
        count = "" if total is None else f", {total} to do"
        self._log.info("%s: starting%s", name, count)

    def status(self) -> str:
        return (
            f"{self._phase} {self._done} of {self._of()} done, last: {self._last}, "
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
            self._log.error(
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
        self._log.info(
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

    @contextlib.contextmanager
    def beating(self, interval_s: float = HEARTBEAT_S) -> Generator[None]:
        """A ``still working`` line every ``interval_s`` while the body runs.

        From a thread, so it also beats while the body blocks or an event loop is busy.
        """
        ended = threading.Event()

        def beat() -> None:
            while not ended.wait(interval_s):
                self._log.info("still working: %s", self.status())

        thread = threading.Thread(target=beat, name="heartbeat", daemon=True)
        thread.start()
        try:
            yield
        finally:
            ended.set()
            thread.join()
