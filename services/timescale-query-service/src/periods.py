"""Turns stored states and the times of the telemetry into periods without holes. No database access."""
from __future__ import annotations

from datetime import datetime

NO_DATA = "no_data"
FIELDS = ("status", "error_code", "machinery_item_state", "machinery_operation_mode")


def _latest(changes, at: datetime, default: tuple) -> tuple:
    return next((tuple(values) for time, *values in reversed(changes) if time <= at), default)


def build_periods(
    states: list[tuple[datetime, str, str | None]],
    gaps: list[tuple[datetime, datetime]],
    start: datetime,
    end: datetime,
    modes: list[tuple[datetime, str | None, str | None]] = (),
) -> list[dict]:
    """
    Periods from start to end, oldest first. `states` are (time, status, error_code), oldest first; the last one
    before start applies at start. `gaps` are the times without telemetry: they cover the status, which is not
    known then. After a gap the last status applies again, because only changes are stored.
    `modes` are the changes of (time, item state, operation mode), oldest first, with the same rule for the start.
    """
    gaps = [(max(a, start), min(b, end)) for a, b in gaps if a < end and b > start]
    cuts = {start, end, *(t for t, *_ in (*states, *modes) if start < t < end), *(t for gap in gaps for t in gap)}
    cuts = sorted(cuts)

    periods: list[dict] = []
    for a, b in zip(cuts, cuts[1:]):
        if any(g0 <= a and b <= g1 for g0, g1 in gaps):
            values = (NO_DATA, None, None, None)
        else:
            values = (*_latest(states, a, ("unknown", None)), *_latest(modes, a, (None, None)))
        period = dict(zip(FIELDS, values))
        if periods and all(periods[-1][k] == v for k, v in period.items()):
            periods[-1]["to"] = b
        else:
            periods.append({"from": a, "to": b, **period})
    return periods
