"""Turns stored states and the times of the telemetry into periods without holes. No database access."""
from __future__ import annotations

from datetime import datetime

NO_DATA = "no_data"


def build_periods(
    states: list[tuple[datetime, str, str | None]],
    gaps: list[tuple[datetime, datetime]],
    start: datetime,
    end: datetime,
) -> list[dict]:
    """
    Periods from start to end, oldest first. `states` are (time, status, error_code), oldest first; the last one
    before start applies at start. `gaps` are the times without telemetry: they cover the status, which is not
    known then. After a gap the last status applies again, because only changes are stored.
    """
    gaps = [(max(a, start), min(b, end)) for a, b in gaps if a < end and b > start]
    cuts = {start, end, *(t for t, _, _ in states if start < t < end), *(t for gap in gaps for t in gap)}
    cuts = sorted(cuts)

    periods: list[dict] = []
    for a, b in zip(cuts, cuts[1:]):
        if any(g0 <= a and b <= g1 for g0, g1 in gaps):
            status, error_code = NO_DATA, None
        else:
            status, error_code = next(((s, e) for t, s, e in reversed(states) if t <= a), ("unknown", None))
        if periods and (periods[-1]["status"], periods[-1]["error_code"]) == (status, error_code):
            periods[-1]["to"] = b
        else:
            periods.append({"from": a, "to": b, "status": status, "error_code": error_code})
    return periods
