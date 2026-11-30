"""Host spacing for crawler requests: the shared slot reservation (FR-010, research R6).

Every request reserves its host's next slot in ``host_requests`` with one atomic SQL
statement (``pipeline.store.reserve_host_slot``), then sleeps until the slot. Because
the downloader reserves through the same table, requests to one host stay at least
``interval_s`` apart across crawler runs and ``pipeline fetch`` alike. The reserved slot
time is the observation time stored on a proposal (``observed_at``).

Within the process, one request per host waits at a time (so queued requests to a slow
host do not hold the concurrency permits), and at most ``concurrency`` requests are in
flight across hosts.

The table spaces *reservations*. A caller that wakes well after its slot (a busy event
loop, a slow thread hop) could otherwise send close to a later caller's slot, so a
caller more than ``LATE_TOLERANCE_S`` late books again and waits for the new slot, up to
``MAX_REBOOKS`` times. DNS is resolved before the slot is booked; only the connection
and the send happen after it.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import datetime

import psycopg

from pipeline.store import reserve_host_slot
from pipeline.web import Clock

Reserve = Callable[[str, float], tuple[float, datetime]]

LATE_TOLERANCE_S = 1.0
MAX_REBOOKS = 3


def postgres_reserve(conn: psycopg.Connection) -> Reserve:
    """A ``Reserve`` over one connection, timed by the database clock."""

    def reserve(host: str, interval_s: float) -> tuple[float, datetime]:
        return reserve_host_slot(conn, host, interval_s)

    return reserve


class HostSlots:
    def __init__(
        self, reserve: Reserve, clock: Clock, interval_s: float, concurrency: int
    ) -> None:
        self._reserve = reserve
        self._clock = clock
        self._interval_s = interval_s
        self._inflight = asyncio.Semaphore(concurrency)
        self._reserving = asyncio.Lock()
        self._hosts: dict[str, asyncio.Lock] = {}
        self.rebooked = 0  # late wake-ups that booked again (for tests and logs)

    @asynccontextmanager
    async def request(self, host: str) -> AsyncGenerator[datetime]:
        async with self._hosts.setdefault(host, asyncio.Lock()), self._inflight:
            for attempt in range(MAX_REBOOKS + 1):
                # One reservation at a time: the connection is not shared across
                # threads.
                async with self._reserving:
                    wait_s, slot = await asyncio.to_thread(
                        self._reserve, host, self._interval_s
                    )
                due = self._clock.now() + max(wait_s, 0.0)
                if wait_s > 0:
                    await self._clock.sleep(wait_s)
                late = self._clock.now() - due > LATE_TOLERANCE_S
                # Bounded: after MAX_REBOOKS a stalled loop sends on its last slot.
                if not late or attempt == MAX_REBOOKS:
                    break
                self.rebooked += 1
            yield slot
