from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.db.models import Resource
from app.domain.errors import NotFoundError, PermissionDeniedError
from app.domain.users import CurrentUser
from app.repositories.common import Page
from app.repositories.resources import ResourceRepository


class ResourceService:
    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        self._session = session
        self._resources = ResourceRepository(session)
        self._clock = clock

    async def list(self, *, is_active: bool | None, limit: int, offset: int) -> Page[Resource]:
        async with self._session.begin():
            return await self._resources.list(is_active=is_active, limit=limit, offset=offset)

    async def get(self, resource_id: int) -> Resource:
        async with self._session.begin():
            resource = await self._resources.get(resource_id)
        if resource is None:
            raise NotFoundError("Переговорка не найдена")
        return resource

    async def create(
        self, actor: CurrentUser, *, name: str, capacity: int, is_active: bool
    ) -> Resource:
        if not actor.is_admin:
            raise PermissionDeniedError("Создавать переговорки может только администратор")
        async with self._session.begin():
            return await self._resources.add(
                Resource(
                    name=name, capacity=capacity, is_active=is_active, created_at=self._clock()
                )
            )
