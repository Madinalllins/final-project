"""
Расширение «Лист ожидания»: очередь на занятый слот и передача слота при отмене.

Правила:
- встать в очередь можно только на занятое время → иначе 409 WAITLIST_SLOT_AVAILABLE;
- на то же время в той же переговорке — один раз → 409 WAITLIST_DUPLICATE
  (гарантирует частичный уникальный индекс; сюда же — «это время и так ваше»);
- к заявке применяются те же правила, что к брони: время, активность
  переговорки, рабочий день;
- освободившийся слот получает первая в очереди (FIFO) заявка, которой он
  подходит целиком и чей владелец не упёрся в лимит 5 активных броней.
  Заявка превращается в бронь pending: у сотрудника снова 15 минут на
  подтверждение, иначе автоотмена передаст слот следующему.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.db.models import Booking, WaitlistEntry
from app.domain.booking_rules import BUSINESS_RULE, booking_day, validate_booking_interval
from app.domain.enums import BookingStatus, WaitlistStatus
from app.domain.errors import (
    BusinessValidationError,
    FieldIssue,
    InvalidStateError,
    NonWorkingDayError,
    NotFoundError,
    PermissionDeniedError,
    ResourceInactiveError,
    SlotTakenError,
    WaitlistDuplicateError,
    WaitlistSlotAvailableError,
)
from app.domain.users import CurrentUser
from app.repositories.bookings import BookingRepository
from app.repositories.common import Page
from app.repositories.resources import ResourceRepository
from app.repositories.users import UserRepository
from app.repositories.waitlist import WaitlistFilter, WaitlistRepository
from app.services.policy import BookingPolicy, WorkdayProvider


@dataclass(frozen=True, slots=True)
class NewWaitlistEntry:
    resource_id: int
    starts_at: datetime
    ends_at: datetime
    comment: str | None


@dataclass(frozen=True, slots=True)
class WaitlistView:
    entry: WaitlistEntry
    position: int | None


class WaitlistDispatcher:
    """
    Передача освободившегося слота очереди. Работает внутри транзакции того,
    кто слот освободил (отмена, просрочка), — атомарно с освобождением.

    Блокировки и почему не бывает взаимных блокировок:
    - очередь переговорки сериализуется advisory-блокировкой: две передачи
      в одной переговорке не вставляют брони наперегонки;
    - заявки берутся FOR UPDATE SKIP LOCKED, строка пользователя — без ожидания
      (try_lock): передача не ждёт запросов сотрудников, а значит, не может
      замкнуть с ними цикл. Сотрудник, занятый своим запросом, пропускается,
      заявку подберёт фоновая сверка;
    - каждая вставка — в точке сохранения: если слот в последний момент занял
      конкурент (23P01), откатывается только эта попытка, а не вся отмена.
    """

    def __init__(self, session: AsyncSession, policy: BookingPolicy, clock: Clock) -> None:
        self._clock = clock
        self._session = session
        self._policy = policy
        self._bookings = BookingRepository(session)
        self._resources = ResourceRepository(session)
        self._users = UserRepository(session)
        self._waitlist = WaitlistRepository(session)

    async def lock_room(self, resource_id: int) -> None:
        await self._waitlist.lock_room_queue(resource_id)

    async def dispatch(
        self,
        resource_id: int,
        *,
        window: tuple[datetime, datetime] | None = None,
    ) -> int:
        """Передаёт свободное время заявкам по очереди. Возвращает число созданных броней."""
        await self.lock_room(resource_id)
        # Освобождение должно быть видно запросам ниже (autoflush выключен).
        await self._session.flush()

        resource = await self._resources.get_for_share(resource_id)
        if resource is None or not resource.is_active:
            return 0  # в неактивную переговорку слот не передаём, заявки ждут дальше

        now = self._clock()
        handed_off = 0
        for entry in await self._waitlist.lock_candidates(resource_id, now=now, window=window):
            if await self._hand_off(entry):
                handed_off += 1
        return handed_off

    async def _hand_off(self, entry: WaitlistEntry) -> bool:
        if await self._bookings.has_overlap(entry.resource_id, entry.starts_at, entry.ends_at):
            return False  # освободилась только часть нужного времени
        if not await self._users.try_lock(entry.user_id):
            return False  # сотрудник прямо сейчас создаёт бронь — не ждём его
        now = self._clock()
        active = await self._bookings.count_active_for_user(
            entry.user_id, now=now, pending_created_after=now - self._policy.pending_ttl
        )
        if active >= self._policy.max_active_per_user:
            return False  # на лимите: заявка остаётся в очереди, слот — следующему

        now = self._clock()
        if entry.starts_at <= now:
            return False
        try:
            async with self._session.begin_nested():
                booking = await self._bookings.add(
                    Booking(
                        resource_id=entry.resource_id,
                        user_id=entry.user_id,
                        starts_at=entry.starts_at,
                        ends_at=entry.ends_at,
                        status=BookingStatus.PENDING.value,
                        comment=entry.comment,
                        calendar_data_stale=entry.calendar_data_stale,
                        created_at=now,
                        updated_at=now,
                    )
                )
                entry.status = WaitlistStatus.FULFILLED.value
                entry.booking_id = booking.id
                entry.updated_at = now
                await self._session.flush()
        except SlotTakenError:
            return False
        return True


class WaitlistService:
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
        self._waitlist = WaitlistRepository(session)
        self._dispatcher = WaitlistDispatcher(session, policy, clock)

    async def join(self, actor: CurrentUser, data: NewWaitlistEntry) -> WaitlistView:
        starts_at = data.starts_at.astimezone(UTC)
        ends_at = data.ends_at.astimezone(UTC)

        # Предварительные проверки — как у брони: быстрый ответ без основной транзакции.
        self._validate_interval(starts_at, ends_at, self._clock())
        async with self._session.begin():
            await self._ensure_bookable(data.resource_id, lock=False)

        # Рабочий день — вне транзакции: календарь может отвечать секунды.
        workday = await self._calendar.is_working_day(booking_day(starts_at, self._policy.tz))
        if not workday.is_working:
            raise NonWorkingDayError(
                details=[FieldIssue("starts_at", BUSINESS_RULE, "Дата брони — нерабочий день")]
            )

        async with self._session.begin():
            # Та же блокировка очереди, что у передачи слота: «занято ли время»
            # не может измениться между проверкой и постановкой в очередь.
            await self._dispatcher.lock_room(data.resource_id)
            await self._ensure_bookable(data.resource_id, lock=True)
            now = self._clock()
            self._validate_interval(starts_at, ends_at, now)

            owners = await self._bookings.busy_user_ids(
                data.resource_id,
                starts_at,
                ends_at,
                now=now,
                pending_created_after=now - self._policy.pending_ttl,
            )
            if not owners and not await self._waitlist.reserved_intervals(
                data.resource_id,
                starts_at,
                ends_at,
                now=now,
                pending_after=now - self._policy.pending_ttl,
                max_active=self._policy.max_active_per_user,
            ):
                raise WaitlistSlotAvailableError
            if owners == {actor.id}:
                raise WaitlistDuplicateError("Это время уже забронировано вами")

            now = self._clock()
            self._validate_interval(starts_at, ends_at, now)
            entry = await self._waitlist.add(
                WaitlistEntry(
                    resource_id=data.resource_id,
                    user_id=actor.id,
                    starts_at=starts_at,
                    ends_at=ends_at,
                    comment=data.comment,
                    status=WaitlistStatus.WAITING.value,
                    calendar_data_stale=workday.stale,
                    created_at=now,
                    updated_at=now,
                )
            )
            position = await self._waitlist.position(entry.id)
        return WaitlistView(entry=entry, position=position)

    async def list(
        self,
        actor: CurrentUser,
        *,
        status: WaitlistStatus | None,
        resource_id: int | None,
        limit: int,
        offset: int,
    ) -> Page[WaitlistView]:
        flt = WaitlistFilter(user_id=actor.id, status=status, resource_id=resource_id)
        async with self._session.begin():
            page = await self._waitlist.list(flt, limit=limit, offset=offset)
        return Page(
            items=[WaitlistView(entry=entry, position=pos) for entry, pos in page.items],
            total=page.total,
        )

    async def get(self, actor: CurrentUser, entry_id: int) -> WaitlistView:
        async with self._session.begin():
            entry = await self._load_owned(actor, entry_id)
            position = await self._waitlist.position(entry.id)
        return WaitlistView(entry=entry, position=position)

    async def leave(self, actor: CurrentUser, entry_id: int) -> WaitlistView:
        async with self._session.begin():
            entry = await self._load_owned(actor, entry_id, for_update=True)
            if entry.status != WaitlistStatus.WAITING:
                raise InvalidStateError(
                    f"Выйти можно только из ожидания, сейчас заявка в статусе {entry.status}"
                )
            entry.status = WaitlistStatus.CANCELLED.value
            entry.updated_at = self._clock()
        return WaitlistView(entry=entry, position=None)

    def _validate_interval(self, starts_at: datetime, ends_at: datetime, now: datetime) -> None:
        issues = validate_booking_interval(starts_at, ends_at, now=now, tz=self._policy.tz)
        if issues:
            raise BusinessValidationError(details=issues)

    async def _ensure_bookable(self, resource_id: int, *, lock: bool) -> None:
        if lock:
            resource = await self._resources.get_for_share(resource_id)
        else:
            resource = await self._resources.get(resource_id)
        if resource is None:
            raise NotFoundError("Переговорка не найдена")
        if not resource.is_active:
            raise ResourceInactiveError

    async def _load_owned(
        self, actor: CurrentUser, entry_id: int, *, for_update: bool = False
    ) -> WaitlistEntry:
        entry = await self._waitlist.get(entry_id, for_update=for_update)
        if entry is None:
            raise NotFoundError("Заявка в листе ожидания не найдена")
        if entry.user_id != actor.id:
            raise PermissionDeniedError("Операция доступна только владельцу заявки")
        return entry
