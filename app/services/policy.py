"""Параметры правил бронирования, общие для броней и листа ожидания."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from app.clients.calendar import WorkdayInfo
from app.domain.booking_rules import MAX_ACTIVE_BOOKINGS_PER_USER


class WorkdayProvider(Protocol):
    async def is_working_day(self, day: date) -> WorkdayInfo: ...


@dataclass(frozen=True, slots=True)
class BookingPolicy:
    tz: ZoneInfo
    pending_ttl: timedelta
    idempotency_ttl: timedelta
    max_active_per_user: int = MAX_ACTIVE_BOOKINGS_PER_USER
