from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ColumnElement, and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Booking
from app.domain.enums import ACTIVE_STATUSES, BookingStatus
from app.domain.errors import SlotTakenError
from app.repositories.common import Page
from app.repositories.waitlist import has_waiters

EXCLUSION_VIOLATION = "23P01"
NO_OVERLAP_CONSTRAINT = "bookings_no_overlap"

SORT_COLUMNS = {
    "starts_at": Booking.starts_at,
    "created_at": Booking.created_at,
}


@dataclass(frozen=True, slots=True)
class BookingFilter:
    user_id: int
    resource_id: int | None = None
    status: BookingStatus | None = None
    starts_from: datetime | None = None
    starts_before: datetime | None = None


def _active() -> ColumnElement[bool]:
    # Совпадает с предикатом частичного ограничения bookings_no_overlap,
    # поэтому планировщик может использовать его GiST-индекс.
    return Booking.status.in_([s.value for s in ACTIVE_STATUSES])


def _not_expired(pending_created_after: datetime) -> ColumnElement[bool]:
    """Подтверждённая бронь или pending, у которого ещё не вышли 15 минут."""
    return or_(
        Booking.status == BookingStatus.CONFIRMED.value,
        Booking.created_at > pending_created_after,
    )


def _busy(*, now: datetime, pending_created_after: datetime) -> ColumnElement[bool]:
    """Активная бронь занимает слот, если она не просрочена или на её время есть очередь."""
    return or_(_not_expired(pending_created_after), has_waiters(now))


def _range(starts_at: object, ends_at: object) -> ColumnElement[object]:
    return func.tstzrange(starts_at, ends_at, "[)")


class BookingRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, booking_id: int, *, for_update: bool = False) -> Booking | None:
        query = select(Booking).where(Booking.id == booking_id)
        if for_update:
            query = query.with_for_update()
        return (await self._session.execute(query)).scalar_one_or_none()

    async def list(
        self, flt: BookingFilter, *, sort_field: str, descending: bool, limit: int, offset: int
    ) -> Page[Booking]:
        conditions: list[ColumnElement[bool]] = [Booking.user_id == flt.user_id]
        if flt.resource_id is not None:
            conditions.append(Booking.resource_id == flt.resource_id)
        if flt.status is not None:
            conditions.append(Booking.status == flt.status.value)
        if flt.starts_from is not None:
            conditions.append(Booking.starts_at >= flt.starts_from)
        if flt.starts_before is not None:
            conditions.append(Booking.starts_at < flt.starts_before)

        column = SORT_COLUMNS[sort_field]
        # Вторичная сортировка по id делает порядок стабильным между страницами.
        order = (column.desc(), Booking.id.desc()) if descending else (column.asc(), Booking.id)

        where = and_(*conditions)
        total = (
            await self._session.execute(select(func.count()).select_from(Booking).where(where))
        ).scalar_one()
        rows = await self._session.execute(
            select(Booking).where(where).order_by(*order).limit(limit).offset(offset)
        )
        return Page(items=list(rows.scalars()), total=total)

    async def count_active_for_user(
        self, user_id: int, *, now: datetime, pending_created_after: datetime
    ) -> int:
        """
        Активные брони для лимита. Просроченный pending не считается, даже если
        его ещё не отменили: подтвердить его уже нельзя (confirm сам его отменит),
        а строку может прямо сейчас держать фоновая отмена.
        """
        query = (
            select(func.count())
            .select_from(Booking)
            .where(
                Booking.user_id == user_id,
                _active(),
                _not_expired(pending_created_after),
                Booking.ends_at > now,
            )
        )
        return (await self._session.execute(query)).scalar_one()

    async def has_overlap(self, resource_id: int, starts_at: datetime, ends_at: datetime) -> bool:
        query = select(
            select(Booking.id)
            .where(
                Booking.resource_id == resource_id,
                _active(),
                _range(Booking.starts_at, Booking.ends_at).op("&&")(_range(starts_at, ends_at)),
            )
            .exists()
        )
        return bool((await self._session.execute(query)).scalar())

    async def busy_user_ids(
        self,
        resource_id: int,
        starts_at: datetime,
        ends_at: datetime,
        *,
        now: datetime,
        pending_created_after: datetime,
    ) -> set[int]:
        """Владельцы броней, из-за которых интервал занят. «Занято» — как в доступности."""
        query = (
            select(Booking.user_id)
            .where(
                Booking.resource_id == resource_id,
                _active(),
                _busy(now=now, pending_created_after=pending_created_after),
                _range(Booking.starts_at, Booking.ends_at).op("&&")(_range(starts_at, ends_at)),
            )
            .distinct()
        )
        return set((await self._session.execute(query)).scalars())

    async def rooms_with_expired_pending(self, *, created_before: datetime) -> list[int]:
        query = (
            select(Booking.resource_id)
            .where(
                Booking.status == BookingStatus.PENDING.value,
                Booking.created_at <= created_before,
            )
            .distinct()
            .order_by(Booking.resource_id)
        )
        return list((await self._session.execute(query)).scalars())

    async def list_active_between(
        self,
        resource_id: int,
        window_start: datetime,
        window_end: datetime,
        *,
        now: datetime,
        pending_created_after: datetime,
    ) -> list[tuple[datetime, datetime]]:
        """
        Занятые интервалы окна. Просроченный pending не занимает слот, если на
        его время нет очереди; если очередь есть — слот уже обещан ей.
        """
        query = (
            select(Booking.starts_at, Booking.ends_at)
            .where(
                Booking.resource_id == resource_id,
                _active(),
                _busy(now=now, pending_created_after=pending_created_after),
                Booking.starts_at < window_end,
                Booking.ends_at > window_start,
            )
            .order_by(Booking.starts_at)
        )
        rows = await self._session.execute(query)
        return [(row.starts_at, row.ends_at) for row in rows]

    async def add(self, booking: Booking) -> Booking:
        """
        Вставляет бронь. Если между проверкой и вставкой слот занял конкурент,
        срабатывает ограничение БД — переводим его в доменную ошибку.
        """
        self._session.add(booking)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            if _is_overlap_violation(exc):
                raise SlotTakenError from exc
            raise
        return booking

    async def expire_pending(
        self,
        *,
        created_before: datetime,
        now: datetime,
        user_id: int | None = None,
        resource_id: int | None = None,
        skip_locked: bool = False,
        keep_queued: bool = False,
    ) -> int:
        """
        Отменяет неподтверждённые брони, созданные не позже created_before.

        skip_locked=True — для ленивой отмены внутри создания брони: строки,
        которые прямо сейчас держит кто-то другой (фоновая задача, подтверждение,
        отмена), пропускаются, а не ожидаются. Создание брони тогда никогда не
        ждёт эти транзакции, и взаимная блокировка с ними невозможна.
        Пропущенную строку другой участник и так переведёт в итоговый статус.

        keep_queued=True — тоже для создания брони: брони, на время которых есть
        очередь, не трогаем. Их отменит фоновая задача и в той же транзакции
        передаст слот первому в очереди; иначе слот забрал бы тот, кто пришёл позже.
        """
        conditions: list[ColumnElement[bool]] = [
            Booking.status == BookingStatus.PENDING.value,
            Booking.created_at <= created_before,
        ]
        scope = []
        if user_id is not None:
            scope.append(Booking.user_id == user_id)
        if resource_id is not None:
            scope.append(Booking.resource_id == resource_id)
        if scope:
            conditions.append(or_(*scope))
        if keep_queued:
            conditions.append(~has_waiters(now))

        statement = update(Booking).where(*conditions)
        if skip_locked:
            free_rows = (
                select(Booking.id).where(*conditions).with_for_update(skip_locked=True)
            ).scalar_subquery()
            statement = statement.where(Booking.id.in_(free_rows))

        result = await self._session.execute(
            statement.values(
                status=BookingStatus.CANCELLED.value, updated_at=now
            ).execution_options(synchronize_session=False)
        )
        return result.rowcount or 0


def _is_overlap_violation(exc: IntegrityError) -> bool:
    orig = exc.orig
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if sqlstate != EXCLUSION_VIOLATION:
        return False
    constraint = getattr(getattr(orig, "__cause__", None), "constraint_name", None)
    return constraint in (None, NO_OVERLAP_CONSTRAINT)
