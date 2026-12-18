from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.domain.booking_rules import free_intervals, validate_booking_interval

MSK = ZoneInfo("Europe/Moscow")
NOW = datetime(2026, 9, 1, 9, 0, tzinfo=UTC)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 9, day, hour, minute, tzinfo=MSK)


def issues_for(starts: datetime, ends: datetime) -> list[tuple[str, str]]:
    return [(i.field, i.message) for i in validate_booking_interval(starts, ends, now=NOW, tz=MSK)]


def test_valid_interval_has_no_issues():
    assert issues_for(at(2, 10), at(2, 11)) == []


@pytest.mark.parametrize(
    ("minutes", "expected"),
    [(15, True), (14, False), (8 * 60, True), (8 * 60 + 15, False)],
)
def test_duration_bounds_are_inclusive(minutes, expected):
    starts = at(2, 9)
    assert (issues_for(starts, starts + timedelta(minutes=minutes)) == []) is expected


def test_all_violations_are_reported_together():
    starts = at(1, 10, 7) - timedelta(days=1)  # в прошлом и не кратно 15 минутам
    fields = [field for field, _ in issues_for(starts, starts + timedelta(minutes=5))]
    assert sorted(fields) == ["ends_at", "starts_at", "starts_at"]


def test_booking_ending_exactly_at_midnight_is_allowed():
    assert issues_for(at(2, 20), at(3, 0)) == []


def test_booking_crossing_midnight_is_rejected():
    messages = [message for _, message in issues_for(at(2, 22), at(3, 1))]
    assert any("одних суток" in message for message in messages)


def test_free_intervals_skip_busy_ranges_with_half_open_bounds():
    window = (at(2, 0), at(3, 0))
    busy = [(at(2, 10), at(2, 11)), (at(2, 11), at(2, 12)), (at(2, 23), at(3, 2))]
    assert free_intervals(window, busy) == [(at(2, 0), at(2, 10)), (at(2, 12), at(2, 23))]
