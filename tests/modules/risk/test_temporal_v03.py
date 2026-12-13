"""Tests for conservative temporal interpretation."""

from datetime import date

import pytest

from dfsa.contracts.v03.profiling import TemporalMeaning

from dfsa.modules.risk.temporal_v03 import (
    TemporalStatus,
    date_bounds,
    classify_temporal,
)


REFERENCE = date(2026, 12, 12)


@pytest.mark.parametrize(
    "value,lower,upper",
    [
        ("2024", "2024-01-01", "2024-12-31"),
        ("2024-02", "2024-02-01", "2024-02-29"),
        ("2025-02", "2025-02-01", "2025-02-28"),
        ("2024-06-15", "2024-06-15", "2024-06-15"),
    ],
)
def test_date_bounds(value, lower, upper):
    assert date_bounds(value) == (
        date.fromisoformat(lower),
        date.fromisoformat(upper),
    )


@pytest.mark.parametrize(
    "kind,start,end,expected",
    [
        ("event", "2023", None, "historical"),
        ("event", "2024", None, "historical"),
        ("event", "2027", None, "future"),
        ("event", "2026", None, "contemporaneous"),
        ("event", "2026-12-12", None, "contemporaneous"),

        ("as_of", "2022", None, "historical"),
        ("as_of", "2026-12", None, "contemporaneous"),
        ("as_of", "2027-01", None, "future"),

        ("period", "2021", "2022", "historical"),
        ("period", "2027", "2028", "future"),
        ("period", "2025", "2027", "current"),

        ("period", "2023", None, "unknown"),
        ("period", "2027", None, "future"),

        ("period", "2026", "2027", "unknown"),
        ("period", "2025", "2026", "unknown"),

        (
            "period",
            "2026-12-01",
            "2026-12-31",
            "current",
        ),
        (
            "period",
            "2026-12-12",
            "2026-12-12",
            "current",
        ),
    ],
)
def test_temporal_classification(
    kind,
    start,
    end,
    expected,
):
    temporal = TemporalMeaning(
        kind=kind,
        start=start,
        end=end,
    )

    result = classify_temporal(
        temporal,
        REFERENCE,
    )

    assert result == TemporalStatus(expected)


def test_missing_temporal():
    assert classify_temporal(
        None,
        REFERENCE,
    ) == TemporalStatus.UNKNOWN


def test_input_not_modified():
    temporal = TemporalMeaning(
        kind="period",
        start="2021",
        end="2022",
    )

    before = temporal.model_dump()

    classify_temporal(temporal, REFERENCE)

    assert temporal.model_dump() == before


def test_deterministic_result():
    temporal = TemporalMeaning(
        kind="event",
        start="2024",
    )

    first = classify_temporal(
        temporal,
        REFERENCE,
    )

    second = classify_temporal(
        temporal,
        REFERENCE,
    )

    assert first == second
