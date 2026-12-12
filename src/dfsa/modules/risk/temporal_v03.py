"""Conservative temporal interpretation for DFSA v0.3."""

from calendar import monthrange
from datetime import date
from enum import Enum

from dfsa.contracts.v03.profiling import TemporalMeaning


class TemporalStatus(str, Enum):
    HISTORICAL = "historical"
    CURRENT = "current"
    FUTURE = "future"
    CONTEMPORANEOUS = "contemporaneous"
    UNKNOWN = "unknown"


def date_bounds(value: str) -> tuple[date, date]:
    """Preserve the uncertainty of partial dates."""

    parts = [int(part) for part in value.split("-")]

    year = parts[0]

    if len(parts) == 1:
        return (
            date(year, 1, 1),
            date(year, 12, 31),
        )

    month = parts[1]

    if len(parts) == 2:
        return (
            date(year, month, 1),
            date(
                year,
                month,
                monthrange(year, month)[1],
            ),
        )

    day = parts[2]
    exact = date(year, month, day)

    return exact, exact


def classify_temporal(
    temporal: TemporalMeaning | None,
    reference_date: date,
) -> TemporalStatus:

    if temporal is None:
        return TemporalStatus.UNKNOWN

    start_lower, start_upper = date_bounds(
        temporal.start
    )

    # All possible start dates are in the future.
    if start_lower > reference_date:
        return TemporalStatus.FUTURE

    # Events and point-in-time statements.
    if temporal.kind in {"event", "as_of"}:

        if start_upper < reference_date:
            return TemporalStatus.HISTORICAL

        return TemporalStatus.CONTEMPORANEOUS

    # A missing end does not establish continuity.
    if temporal.end is None:
        return TemporalStatus.UNKNOWN

    end_lower, end_upper = date_bounds(
        temporal.end
    )

    # All possible end dates are in the past.
    if end_upper < reference_date:
        return TemporalStatus.HISTORICAL

    # The reference date is definitely within the period.
    if start_upper <= reference_date <= end_lower:
        return TemporalStatus.CURRENT

    # Partial date precision leaves uncertainty.
    return TemporalStatus.UNKNOWN
