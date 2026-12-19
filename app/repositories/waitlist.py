from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ColumnElement, and_, case, func, literal, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import Booking, WaitlistEntry
from app.domain.enums import ACTIVE_STATUSES, BookingStatus, WaitlistStatus
from app.domain.errors import WaitlistDuplicateError
from app.repositories.common import Page

UNIQUE_VIOLATION = "23505"
DUPLICATE_INDEX = "uq_waitlist_entries_waiting_slot"
# Пространство ключей advisory-блокировок листа ожидания (произвольная константа).
ROOM_QUEUE_LOCK_NAMESPACE = 4180


@dataclass(frozen=True, slots=True)
class WaitlistFilter:
    user_id: int
    status: WaitlistStatus | None = None
    resource_id: int | None = None


def _range(starts_at: object, ends_at: object) -> ColumnElement[object]:
    return func.tstzrange(starts_at, ends_at, "[)")


def _waiting() -> ColumnElement[bool]:
    return WaitlistEntry.status == WaitlistStatus.WAITING.value


def position_column() -> ColumnElement[int | None]:
    """
    Номер в очереди: сколько ожидающих заявок на пересекающееся время в той же
    переговорке поступило не позже этой (включая её саму). Для заявок не в
    ожидании — NULL.
    """
    other = aliased(WaitlistEntry)
    ahead = (
        select(func.count())
        .select_from(other)
        .where(
            other.resource_id == WaitlistEntry.resource_id,
            other.status == WaitlistStatus.WAITING.value,
            other.id <= WaitlistEntry.id,
            _range(other.starts_at, other.ends_at).op("&&")(
                _range(WaitlistEntry.starts_at, WaitlistEntry.ends_at)
            ),
        )
        .correlate(WaitlistEntry)
        .scalar_subquery()
    )
    return case((_waiting(), ahead), else_=literal(None))


class WaitlistRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock_room_queue(self, resource_id: int) -> None:
        """
        Сериализует работу с очередью одной переговорки до конца транзакции:
        передачу слота и постановку в очередь. Advisory-блокировка, а не строка
        переговорки: создание брони держит строку под FOR SHARE, и повышение до
        эксклюзивной блокировки давало бы взаимные блокировки с ним.
        hashint8 сводит bigint к int4; совпадение хешей двух переговорок лишь
        изредка сериализует их очереди между собой — это безопасно.
        """
        await self._session.execute(
            select(
                func.pg_advisory_xact_lock(ROOM_QUEUE_LOCK_NAMESPACE, func.hashint8(resource_id))
            )
        )

    async def add(self, entry: WaitlistEntry) -> WaitlistEntry:
        self._session.add(entry)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            if _is_duplicate(exc):
                raise WaitlistDuplicateError from exc
            raise
        return entry

    async def get(self, entry_id: int, *, for_update: bool = False) -> WaitlistEntry | None:
        query = select(WaitlistEntry).where(WaitlistEntry.id == entry_id)
        if for_update:
            query = query.with_for_update()
        return (await self._session.execute(query)).scalar_one_or_none()

    async def position(self, entry_id: int) -> int | None:
        query = select(position_column()).where(WaitlistEntry.id == entry_id)
        return (await self._session.execute(query)).scalar_one()

    async def list(
        self, flt: WaitlistFilter, *, limit: int, offset: int
    ) -> Page[tuple[WaitlistEntry, int | None]]:
        conditions: list[ColumnElement[bool]] = [WaitlistEntry.user_id == flt.user_id]
        if flt.status is not None:
            conditions.append(WaitlistEntry.status == flt.status.value)
        if flt.resource_id is not None:
            conditions.append(WaitlistEntry.resource_id == flt.resource_id)
        where = and_(*conditions)

        total = (
            await self._session.execute(
                select(func.count()).select_from(WaitlistEntry).where(where)
            )
        ).scalar_one()
        rows = await self._session.execute(
            select(WaitlistEntry, position_column())
            .where(where)
            .order_by(WaitlistEntry.id)
            .limit(limit)
            .offset(offset)
        )
        return Page(items=[(entry, position) for entry, position in rows], total=total)

    async def reserved_intervals(
        self,
        resource_id: int,
        start: datetime,
        end: datetime,
        *,
        now: datetime,
        pending_after: datetime,
        max_active: int,
    ) -> list[tuple[datetime, datetime]]:
        """Приоритет до следующей сверки, если передача пропустила занятого пользователя.

        Заявка на частично занятый интервал или от сотрудника на лимите
        не должна блокировать остальное свободное время.
        """
        active = Booking.status.in_([s.value for s in ACTIVE_STATUSES])
        busy = (
            select(Booking.id)
            .where(
                Booking.resource_id == resource_id,
                active,
                Booking.starts_at < WaitlistEntry.ends_at,
                Booking.ends_at > WaitlistEntry.starts_at,
            )
            .correlate(WaitlistEntry)
            .exists()
        )
        count = (
            select(func.count())
            .select_from(Booking)
            .where(
                Booking.user_id == WaitlistEntry.user_id,
                active,
                Booking.ends_at > now,
                or_(
                    Booking.status == BookingStatus.CONFIRMED.value,
                    Booking.created_at > pending_after,
                ),
            )
            .correlate(WaitlistEntry)
            .scalar_subquery()
        )
        query = select(WaitlistEntry.starts_at, WaitlistEntry.ends_at).where(
            WaitlistEntry.resource_id == resource_id,
            _waiting(),
            WaitlistEntry.starts_at > now,
            WaitlistEntry.starts_at < end,
            WaitlistEntry.ends_at > start,
            ~busy,
            count < max_active,
        )
        return [(a, b) for a, b in await self._session.execute(query)]

    async def lock_candidates(
        self,
        resource_id: int,
        *,
        now: datetime,
        window: tuple[datetime, datetime] | None,
    ) -> list[WaitlistEntry]:
        """
        Ожидающие заявки переговорки в порядке очереди, под FOR UPDATE.
        SKIP LOCKED: заявку, из которой сотрудник прямо сейчас выходит, пропускаем.
        window — освободившийся интервал: претендовать на него могут только
        пересекающиеся с ним заявки.
        """
        conditions: list[ColumnElement[bool]] = [
            WaitlistEntry.resource_id == resource_id,
            _waiting(),
            WaitlistEntry.starts_at > now,
        ]
        if window is not None:
            conditions.append(
                _range(WaitlistEntry.starts_at, WaitlistEntry.ends_at).op("&&")(_range(*window))
            )
        query = (
            select(WaitlistEntry)
            .where(*conditions)
            .order_by(WaitlistEntry.id)
            .with_for_update(skip_locked=True)
        )
        return list((await self._session.execute(query)).scalars())

    async def expire_started(self, now: datetime) -> int:
        """Заявки, время начала которых наступило, больше не ждут."""
        result = await self._session.execute(
            update(WaitlistEntry)
            .where(_waiting(), WaitlistEntry.starts_at <= now)
            .values(status=WaitlistStatus.EXPIRED.value, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        return result.rowcount or 0

    async def rooms_with_free_slots(self, now: datetime) -> list[int]:
        """
        Переговорки, где есть ожидающая заявка на полностью свободное время.
        Сюда попадает то, что не удалось передать сразу: сотрудник был на
        лимите или занят своим запросом, переговорку снова сделали активной.
        """
        busy = (
            select(Booking.id)
            .where(
                Booking.resource_id == WaitlistEntry.resource_id,
                Booking.status.in_([s.value for s in ACTIVE_STATUSES]),
                _range(Booking.starts_at, Booking.ends_at).op("&&")(
                    _range(WaitlistEntry.starts_at, WaitlistEntry.ends_at)
                ),
            )
            .exists()
        )
        query = (
            select(WaitlistEntry.resource_id)
            .where(_waiting(), WaitlistEntry.starts_at > now, ~busy)
            .distinct()
            .order_by(WaitlistEntry.resource_id)
        )
        return list((await self._session.execute(query)).scalars())


def has_waiters(now: datetime) -> ColumnElement[bool]:
    """
    На время этой брони есть действующая очередь. Используется в запросах
    к bookings: такой слот при освобождении достаётся очереди, а не тому,
    кто первым пришёл бронировать напрямую.
    """
    return (
        select(WaitlistEntry.id)
        .where(
            WaitlistEntry.resource_id == Booking.resource_id,
            _waiting(),
            WaitlistEntry.starts_at > now,
            _range(WaitlistEntry.starts_at, WaitlistEntry.ends_at).op("&&")(
                _range(Booking.starts_at, Booking.ends_at)
            ),
        )
        .exists()
    )


def _is_duplicate(exc: IntegrityError) -> bool:
    orig = exc.orig
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if sqlstate != UNIQUE_VIOLATION:
        return False
    constraint = getattr(getattr(orig, "__cause__", None), "constraint_name", None)
    return constraint in (None, DUPLICATE_INDEX)
