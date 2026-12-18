"""
Сценарии работы с бронями.

Каждый публичный метод — один сценарий со своими границами транзакций.
Репозитории commit() не вызывают. HTTP-вызов календаря делается вне
транзакции, чтобы не держать соединение с БД, пока ждём чужой сервис.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.calendar import WorkdayInfo
from app.core.clock import Clock
from app.db.models import Booking, IdempotencyKey
from app.domain.booking_rules import (
    BUSINESS_RULE,
    MAX_ACTIVE_BOOKINGS_PER_USER,
    booking_day,
    day_bounds,
    free_intervals,
    validate_booking_interval,
)
from app.domain.enums import BookingStatus
from app.domain.errors import (
    BookingLimitReachedError,
    BusinessValidationError,
    ConflictError,
    FieldIssue,
    IdempotencyMismatchError,
    InvalidRequestError,
    InvalidStateError,
    NonWorkingDayError,
    NotFoundError,
    PermissionDeniedError,
    ResourceInactiveError,
    SlotTakenError,
)
from app.domain.users import CurrentUser
from app.repositories.bookings import SORT_COLUMNS, BookingFilter, BookingRepository
from app.repositories.common import Page
from app.repositories.idempotency import IdempotencyRepository
from app.repositories.resources import ResourceRepository
from app.repositories.users import UserRepository


class WorkdayProvider(Protocol):
    async def is_working_day(self, day: date) -> WorkdayInfo: ...


@dataclass(frozen=True, slots=True)
class BookingPolicy:
    tz: ZoneInfo
    pending_ttl: timedelta
    idempotency_ttl: timedelta
    max_active_per_user: int = MAX_ACTIVE_BOOKINGS_PER_USER


@dataclass(frozen=True, slots=True)
class NewBooking:
    resource_id: int
    starts_at: datetime
    ends_at: datetime
    comment: str | None


@dataclass(frozen=True, slots=True)
class BookingListQuery:
    resource_id: int | None
    status: BookingStatus | None
    starts_from: datetime | None
    starts_before: datetime | None
    sort: str
    limit: int
    offset: int


def parse_sort(sort: str) -> tuple[str, bool]:
    descending = sort.startswith("-")
    field = sort[1:] if descending else sort
    if field not in SORT_COLUMNS:
        allowed = ", ".join(SORT_COLUMNS)
        raise InvalidRequestError(
            f"Недопустимое значение параметра sort. Допустимые поля: {allowed}",
            details=[FieldIssue("sort", "enum", f"Допустимые поля: {allowed}")],
        )
    return field, descending


def request_fingerprint(user_id: int, data: NewBooking) -> str:
    """Хеш смысла запроса: одно и то же время в разных поясах даёт один хеш."""
    payload = {
        "user_id": user_id,
        "resource_id": data.resource_id,
        "starts_at": data.starts_at.astimezone(UTC).isoformat(),
        "ends_at": data.ends_at.astimezone(UTC).isoformat(),
        "comment": data.comment,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()


def booking_snapshot(booking: Booking) -> dict[str, Any]:
    """Представление брони, которое сохраняется как «исходный результат» запроса."""
    return {
        "id": booking.id,
        "resource_id": booking.resource_id,
        "user_id": booking.user_id,
        "starts_at": booking.starts_at.astimezone(UTC).isoformat(),
        "ends_at": booking.ends_at.astimezone(UTC).isoformat(),
        "status": booking.status,
        "comment": booking.comment,
        "created_at": booking.created_at.astimezone(UTC).isoformat(),
        "calendar_data_stale": booking.calendar_data_stale,
    }


class BookingService:
    def __init__(
        self,
        session: AsyncSession,
        calendar: WorkdayProvider,
        policy: BookingPolicy,
        clock: Clock,
    ) -> None:
        self._session = session
        self._calendar = calendar
        self._policy = policy
        self._clock = clock
        self._bookings = BookingRepository(session)
        self._resources = ResourceRepository(session)
        self._users = UserRepository(session)
        self._idempotency = IdempotencyRepository(session)

    # --- создание --------------------------------------------------------------

    async def create(
        self, actor: CurrentUser, data: NewBooking, idempotency_key: uuid.UUID
    ) -> dict[str, Any]:
        now = self._clock()
        fingerprint = request_fingerprint(actor.id, data)
        starts_at = data.starts_at.astimezone(UTC)
        ends_at = data.ends_at.astimezone(UTC)

        # 1. Повтор запроса отвечает сохранённым результатом раньше любых проверок:
        #    иначе повтор через час получил бы «время в прошлом» вместо своей брони.
        async with self._session.begin():
            stored = await self._idempotency.get(actor.id, idempotency_key)
            if stored is not None and stored.created_at <= now - self._policy.idempotency_ttl:
                await self._session.delete(stored)
                stored = None
        if stored is not None:
            return self._replay(stored, fingerprint)

        # 2. Правила времени — без обращений к БД и внешним сервисам.
        issues = validate_booking_interval(starts_at, ends_at, now=now, tz=self._policy.tz)
        if issues:
            raise BusinessValidationError(details=issues)

        # 3. Переговорка существует и активна — до похода в календарь.
        async with self._session.begin():
            await self._ensure_bookable(data.resource_id)

        # 4. Рабочий день. Вне транзакции: чужой сервис может отвечать секунды.
        workday = await self._calendar.is_working_day(booking_day(starts_at, self._policy.tz))
        if not workday.is_working:
            raise NonWorkingDayError(
                details=[FieldIssue("starts_at", BUSINESS_RULE, "Дата брони — нерабочий день")]
            )

        # 5. Основная транзакция: блокировка пользователя, ключ, лимит, пересечение.
        async with self._session.begin():
            # Создания броней одного пользователя идут строго по очереди:
            # так лимит активных броней не обойти параллельными запросами.
            await self._users.lock(actor.id)

            if not await self._idempotency.try_reserve(actor.id, idempotency_key, fingerprint, now):
                stored = await self._idempotency.get(actor.id, idempotency_key)
                if stored is None:  # конкурент откатился между INSERT и SELECT
                    raise ConflictError("Повторите запрос")
                return self._replay(stored, fingerprint)

            await self._ensure_bookable(data.resource_id)
            # Просроченные pending, которые фоновая задача ещё не успела отменить,
            # не должны занимать слот и место в лимите.
            await self._bookings.expire_pending(
                created_before=now - self._policy.pending_ttl,
                now=now,
                user_id=actor.id,
                resource_id=data.resource_id,
            )

            active = await self._bookings.count_active_for_user(actor.id, now=now)
            if active >= self._policy.max_active_per_user:
                raise BookingLimitReachedError(
                    f"У сотрудника не может быть больше "
                    f"{self._policy.max_active_per_user} активных броней"
                )

            # Понятный ответ в обычном случае. От гонки защищает ограничение БД,
            # его нарушение репозиторий тоже превращает в SlotTakenError.
            if await self._bookings.has_overlap(data.resource_id, starts_at, ends_at):
                raise SlotTakenError

            booking = await self._bookings.add(
                Booking(
                    resource_id=data.resource_id,
                    user_id=actor.id,
                    starts_at=starts_at,
                    ends_at=ends_at,
                    status=BookingStatus.PENDING.value,
                    comment=data.comment,
                    calendar_data_stale=workday.stale,
                    created_at=now,
                    updated_at=now,
                )
            )
            snapshot = booking_snapshot(booking)
            await self._idempotency.complete(
                actor.id, idempotency_key, booking_id=booking.id, response_body=snapshot
            )
        return snapshot

    def _replay(self, stored: IdempotencyKey, fingerprint: str) -> dict[str, Any]:
        if stored.request_hash != fingerprint:
            raise IdempotencyMismatchError
        if stored.response_body is None:
            raise ConflictError("Запрос с этим ключом ещё выполняется")
        return stored.response_body

    async def _ensure_bookable(self, resource_id: int) -> None:
        resource = await self._resources.get(resource_id)
        if resource is None:
            raise NotFoundError("Переговорка не найдена")
        if not resource.is_active:
            raise ResourceInactiveError

    # --- чтение ----------------------------------------------------------------

    async def list(self, actor: CurrentUser, query: BookingListQuery) -> Page[Booking]:
        sort_field, descending = parse_sort(query.sort)
        flt = BookingFilter(
            user_id=actor.id,
            resource_id=query.resource_id,
            status=query.status,
            starts_from=query.starts_from,
            starts_before=query.starts_before,
        )
        async with self._session.begin():
            return await self._bookings.list(
                flt,
                sort_field=sort_field,
                descending=descending,
                limit=query.limit,
                offset=query.offset,
            )

    async def get(self, actor: CurrentUser, booking_id: int) -> Booking:
        async with self._session.begin():
            return await self._load_owned(actor, booking_id)

    # --- переходы статусов -----------------------------------------------------

    async def confirm(self, actor: CurrentUser, booking_id: int) -> Booking:
        now = self._clock()
        expired = False
        async with self._session.begin():
            booking = await self._load_owned(actor, booking_id, for_update=True)
            if booking.status != BookingStatus.PENDING:
                raise InvalidStateError(
                    f"Подтвердить можно только бронь в статусе pending, сейчас: {booking.status}"
                )
            if booking.created_at <= now - self._policy.pending_ttl:
                # Фоновая задача не успела: отменяем сами и сохраняем это.
                booking.status = BookingStatus.CANCELLED.value
                expired = True
            else:
                booking.status = BookingStatus.CONFIRMED.value
            booking.updated_at = now
        if expired:
            raise InvalidStateError("Бронь не подтверждена вовремя и отменена автоматически")
        return booking

    async def cancel(self, actor: CurrentUser, booking_id: int) -> Booking:
        now = self._clock()
        async with self._session.begin():
            booking = await self._load_owned(actor, booking_id, for_update=True)
            if booking.status == BookingStatus.CANCELLED:
                raise InvalidStateError("Бронь уже отменена")
            if booking.ends_at <= now:
                raise InvalidStateError("Завершившуюся бронь отменить нельзя")
            booking.status = BookingStatus.CANCELLED.value
            booking.updated_at = now
        return booking

    async def _load_owned(
        self, actor: CurrentUser, booking_id: int, *, for_update: bool = False
    ) -> Booking:
        booking = await self._bookings.get(booking_id, for_update=for_update)
        if booking is None:
            raise NotFoundError("Бронь не найдена")
        if booking.user_id != actor.id:
            raise PermissionDeniedError("Операция доступна только владельцу брони")
        return booking


class AvailabilityService:
    def __init__(self, session: AsyncSession, policy: BookingPolicy, clock: Clock) -> None:
        self._session = session
        self._policy = policy
        self._clock = clock
        self._bookings = BookingRepository(session)
        self._resources = ResourceRepository(session)

    async def free_slots(self, resource_id: int, day: date) -> list[tuple[datetime, datetime]]:
        window = day_bounds(day, self._policy.tz)
        pending_cutoff = self._clock() - self._policy.pending_ttl
        async with self._session.begin():
            if await self._resources.get(resource_id) is None:
                raise NotFoundError("Переговорка не найдена")
            busy = await self._bookings.list_active_between(
                resource_id, *window, pending_created_after=pending_cutoff
            )
        return [
            (start.astimezone(UTC), end.astimezone(UTC))
            for start, end in free_intervals(window, busy)
        ]


@dataclass(frozen=True, slots=True)
class ExpiryResult:
    cancelled_bookings: int
    purged_idempotency_keys: int


class ExpiryService:
    """Автоотмена неподтверждённых броней и очистка устаревших ключей идемпотентности."""

    def __init__(self, session: AsyncSession, policy: BookingPolicy, clock: Clock) -> None:
        self._session = session
        self._policy = policy
        self._clock = clock
        self._bookings = BookingRepository(session)
        self._idempotency = IdempotencyRepository(session)

    async def run(self) -> ExpiryResult:
        now = self._clock()
        async with self._session.begin():
            cancelled = await self._bookings.expire_pending(
                created_before=now - self._policy.pending_ttl, now=now
            )
            purged = await self._idempotency.delete_created_before(
                now - self._policy.idempotency_ttl
            )
        return ExpiryResult(cancelled_bookings=cancelled, purged_idempotency_keys=purged)
