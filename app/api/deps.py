"""
Провайдеры зависимостей.

Здесь и только здесь создаются сессии БД и сервисы. Роутеры получают готовые
сервисы через Depends и не трогают ни сессию, ни внешние клиенты.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.clients.calendar import ProductionCalendarClient
from app.core.clock import Clock
from app.core.config import Settings
from app.domain.users import CurrentUser
from app.services.auth import AuthService, TokenCodec
from app.services.bookings import AvailabilityService, BookingPolicy, BookingService
from app.services.equipment import EquipmentService
from app.services.resources import ResourceService
from app.services.waitlist import WaitlistService


@dataclass(slots=True)
class AppContainer:
    """Долгоживущие объекты приложения: создаются в lifespan, живут до остановки."""

    settings: Settings
    sessionmaker: async_sessionmaker[AsyncSession]
    calendar: ProductionCalendarClient
    tokens: TokenCodec
    policy: BookingPolicy
    clock: Clock


async def get_container(request: Request) -> AppContainer:
    return request.app.state.container


Container = Annotated[AppContainer, Depends(get_container)]


async def get_session(container: Container) -> AsyncIterator[AsyncSession]:
    async with container.sessionmaker() as session:
        yield session


Session = Annotated[AsyncSession, Depends(get_session)]

_bearer = HTTPBearer(auto_error=False, description="Токен, полученный в POST /auth/token")


async def get_current_user(
    container: Container,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> CurrentUser:
    return container.tokens.resolve(credentials.credentials if credentials else None)


async def get_auth_service(container: Container, session: Session) -> AuthService:
    return AuthService(session, container.tokens)


async def get_resource_service(container: Container, session: Session) -> ResourceService:
    return ResourceService(session, container.clock)


async def get_booking_service(container: Container, session: Session) -> BookingService:
    return BookingService(session, container.calendar, container.policy, container.clock)


async def get_availability_service(container: Container, session: Session) -> AvailabilityService:
    return AvailabilityService(session, container.policy, container.clock)


async def get_equipment_service(container: Container, session: Session) -> EquipmentService:
    return EquipmentService(session, container.clock)


async def get_waitlist_service(container: Container, session: Session) -> WaitlistService:
    return WaitlistService(session, container.calendar, container.policy, container.clock)


Actor = Annotated[CurrentUser, Depends(get_current_user)]
Auth = Annotated[AuthService, Depends(get_auth_service)]
Resources = Annotated[ResourceService, Depends(get_resource_service)]
Bookings = Annotated[BookingService, Depends(get_booking_service)]
Availability = Annotated[AvailabilityService, Depends(get_availability_service)]
EquipmentCatalog = Annotated[EquipmentService, Depends(get_equipment_service)]
Waitlist = Annotated[WaitlistService, Depends(get_waitlist_service)]
