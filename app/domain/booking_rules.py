"""
Правила времени брони. Чистые функции без ввода-вывода: легко тестировать.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.domain.errors import FieldIssue

MIN_DURATION = timedelta(minutes=15)
MAX_DURATION = timedelta(hours=8)
START_STEP_MINUTES = 15
MAX_ACTIVE_BOOKINGS_PER_USER = 5

BUSINESS_RULE = "business_rule"


def validate_booking_interval(
    starts_at: datetime, ends_at: datetime, *, now: datetime, tz: ZoneInfo
) -> list[FieldIssue]:
    """Возвращает все нарушения сразу, чтобы клиент подсветил каждое поле."""
    issues: list[FieldIssue] = []
    duration = ends_at - starts_at

    if duration <= timedelta(0):
        issues.append(
            FieldIssue("ends_at", BUSINESS_RULE, "Окончание брони должно быть позже начала")
        )
    elif duration < MIN_DURATION:
        issues.append(
            FieldIssue("ends_at", BUSINESS_RULE, "Длительность брони не может быть меньше 15 минут")
        )
    elif duration > MAX_DURATION:
        issues.append(
            FieldIssue("ends_at", BUSINESS_RULE, "Длительность брони не может превышать 8 часов")
        )

    if not is_aligned_to_step(starts_at):
        issues.append(
            FieldIssue("starts_at", BUSINESS_RULE, "Начало брони должно быть кратно 15 минутам")
        )

    if starts_at <= now:
        issues.append(
            FieldIssue("starts_at", BUSINESS_RULE, "Бронировать можно только будущее время")
        )

    if duration > timedelta(0) and crosses_midnight(starts_at, ends_at, tz):
        issues.append(
            FieldIssue(
                "ends_at",
                BUSINESS_RULE,
                "Бронь должна начинаться и заканчиваться в пределах одних суток",
            )
        )

    return issues


def is_aligned_to_step(moment: datetime) -> bool:
    # Все реальные смещения часовых поясов кратны 15 минутам, поэтому
    # проверка в UTC эквивалентна проверке в поясе клиента.
    return (
        moment.minute % START_STEP_MINUTES == 0 and moment.second == 0 and moment.microsecond == 0
    )


def booking_day(starts_at: datetime, tz: ZoneInfo) -> date:
    """День брони — календарная дата начала в часовом поясе сервиса."""
    return starts_at.astimezone(tz).date()


def crosses_midnight(starts_at: datetime, ends_at: datetime, tz: ZoneInfo) -> bool:
    # Конец интервала не входит в бронь, поэтому окончание ровно в 00:00
    # следующего дня полуночь не пересекает.
    last_moment = ends_at - timedelta(microseconds=1)
    return booking_day(starts_at, tz) != last_moment.astimezone(tz).date()


def day_bounds(day: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """Полуоткрытые границы суток [00:00, 00:00 следующего дня) в поясе сервиса."""
    start = datetime.combine(day, datetime.min.time(), tzinfo=tz)
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=tz)
    return start, end


def free_intervals(
    window: tuple[datetime, datetime], busy: list[tuple[datetime, datetime]]
) -> list[tuple[datetime, datetime]]:
    """Свободные промежутки окна между занятыми интервалами (интервалы полуоткрытые)."""
    window_start, window_end = window
    cursor = window_start
    result: list[tuple[datetime, datetime]] = []
    for busy_start, busy_end in sorted(busy):
        start = max(busy_start, window_start)
        end = min(busy_end, window_end)
        if end <= cursor:
            continue
        if start > cursor:
            result.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < window_end:
        result.append((cursor, window_end))
    return result
