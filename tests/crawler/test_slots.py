"""The crawler's host-slot wrapper (FR-010), on a virtual clock."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from crawler_fakes import EPOCH, FakeReserve, VirtualClock
from probe_store import ProbeStore

from crawler.slots import MAX_REBOOKS, HostSlots, postgres_reserve


def run(slots: HostSlots, hosts: list[str]) -> list[datetime]:
    async def one(host: str) -> datetime:
        async with slots.request(host) as slot:
            return slot

    async def go() -> list[datetime]:
        return list(await asyncio.gather(*(one(h) for h in hosts)))

    return asyncio.run(go())


def test_one_host_is_spaced_and_two_hosts_run_together(clock: VirtualClock) -> None:
    slots = HostSlots(FakeReserve(clock), clock, interval_s=5.0, concurrency=8)
    a1, b1, a2 = run(slots, ["a.test", "b.test", "a.test"])
    assert a1 == b1  # different hosts share a moment
    assert (a2 - a1).total_seconds() == 5.0


def test_concurrency_is_capped(clock: VirtualClock) -> None:
    active = 0
    peak = 0
    slots = HostSlots(FakeReserve(clock), clock, interval_s=5.0, concurrency=2)

    async def go() -> None:
        # Each request holds its permit until two are in flight at once, so the
        # result does not depend on how the event loop interleaves the tasks.
        release = asyncio.Event()

        async def one(host: str) -> None:
            nonlocal active, peak
            async with slots.request(host):
                active += 1
                peak = max(peak, active)
                if active == 2:
                    release.set()
                await asyncio.wait_for(release.wait(), timeout=5)
                active -= 1

        await asyncio.gather(*(one(f"h{n}.test") for n in range(6)))

    asyncio.run(go())
    assert peak == 2


def test_the_postgres_reservation_is_used_as_is(crawler_db: ProbeStore) -> None:
    reserve = postgres_reserve(crawler_db)
    wait, first = reserve("a.test", 5.0)
    wait2, second = reserve("a.test", 5.0)
    assert wait == 0.0
    assert (second - first).total_seconds() == 5.0
    assert 0 < wait2 <= 5.0


class LateClock(VirtualClock):
    """Wakes ``late_s`` after the requested time, ``times`` times."""

    def __init__(self, late_s: float, times: int) -> None:
        super().__init__()
        self.late_s = late_s
        self.times = times

    async def sleep(self, seconds: float) -> None:
        extra = self.late_s if self.times > 0 else 0.0
        self.times -= 1
        await super().sleep(seconds + extra)


def test_a_late_wake_up_books_again_so_sends_stay_spaced() -> None:
    """Spacing holds between sends, not only between reservations (FR-010)."""
    clock = LateClock(late_s=6.0, times=1)
    reserve = FakeReserve(clock)
    reserve.last["a.test"] = 0.0  # another process sent at t=0
    slots = HostSlots(reserve, clock, interval_s=5.0, concurrency=8)
    (slot,) = run(slots, ["a.test"])
    # Booked t=5 but woke at t=11; booked again and sent at its new slot.
    assert slots.rebooked == 1
    assert slot.timestamp() - EPOCH == clock.now() == 11.0
    assert reserve.last["a.test"] == 11.0


def test_a_slight_delay_is_tolerated_and_rebooking_is_bounded() -> None:
    clock = LateClock(late_s=0.5, times=1)
    slots = HostSlots(FakeReserve(clock), clock, interval_s=5.0, concurrency=8)
    run(slots, ["a.test", "a.test"])
    assert slots.rebooked == 0
    # A loop that is always late, behind a host someone else keeps booking.
    stalled = LateClock(late_s=10.0, times=99)

    def busy(host: str, interval_s: float) -> tuple[float, datetime]:
        return interval_s, datetime.fromtimestamp(EPOCH + stalled.now(), UTC)

    slots = HostSlots(busy, stalled, interval_s=5.0, concurrency=8)
    run(slots, ["b.test"])
    assert slots.rebooked == MAX_REBOOKS
