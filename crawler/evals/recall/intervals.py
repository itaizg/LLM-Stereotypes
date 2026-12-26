"""Confidence intervals as E0, E1 and E2 store and print them.

One place for all three, so a rate can't be reported with its interval in one eval and
as a bare number in another.
"""

from __future__ import annotations

from collections.abc import Mapping

from crawler.evals.recall.recordings import RateInterval
from crawler.evals.structure import Rate


def intervals(measured: Mapping[str, Rate | None]) -> dict[str, RateInterval]:
    """The intervals of the rates that were measured; the others get no entry."""
    return {
        name: RateInterval(
            part=r.part, whole=r.whole, low=round(r.low, 4), high=round(r.high, 4)
        )
        for name, r in measured.items()
        if r is not None
    }


def shown(value: float | None, found: RateInterval | None) -> str:
    """One rate as printed: never a bare number when it was measured."""
    if value is None:
        return "not measured"
    if found is None:
        return f"{round(value, 4)} (recorded without an interval)"
    return (
        f"{round(value, 4)} (95% CI {found.low:.3f} to {found.high:.3f}, "
        f"{found.part}/{found.whole})"
    )
