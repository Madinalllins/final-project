"""
Расширение «Оборудование»: справочник оборудования и его установка в переговорки.

Правила:
- создавать оборудование, устанавливать и снимать его может только администратор;
- название уникально без учёта регистра → 409 EQUIPMENT_NAME_TAKEN;
- одно оборудование устанавливается в переговорку один раз → 409 EQUIPMENT_ALREADY_INSTALLED.

Оба конфликта гарантированы ограничениями БД; проверка в сервисе даёт понятный
ответ в обычном случае, ограничение — защиту от гонки.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.db.models import Equipment, Resource, ResourceEquipment
from app.domain.enums import EquipmentKind
from app.domain.errors import (
    EquipmentAlreadyInstalledError,
    EquipmentNameTakenError,
    NotFoundError,
    PermissionDeniedError,
)
from app.domain.users import CurrentUser
from app.repositories.common import Page
from app.repositories.equipment import EquipmentRepository
from app.repositories.resources import ResourceRepository


class EquipmentService:
    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        self._session = session
        self._clock = clock
        self._equipment = EquipmentRepository(session)
        self._resources = ResourceRepository(session)

    async def list(self, *, kind: EquipmentKind | None, limit: int, offset: int) -> Page[Equipment]:
        async with self._session.begin():
            return await self._equipment.list(kind=kind, limit=limit, offset=offset)

    async def get(self, equipment_id: int) -> Equipment:
        async with self._session.begin():
            return await self._require_equipment(equipment_id)

    async def create(self, actor: CurrentUser, *, name: str, kind: EquipmentKind) -> Equipment:
        _require_admin(actor, "Добавлять оборудование может только администратор")
        name = " ".join(name.split())  # « Проектор  Epson » и «Проектор Epson» — одно имя
        async with self._session.begin():
            if await self._equipment.name_exists(name):
                raise EquipmentNameTakenError
            return await self._equipment.add(
                Equipment(name=name, kind=kind.value, created_at=self._clock())
            )

    async def list_installed(
        self, resource_id: int, *, limit: int, offset: int
    ) -> Page[ResourceEquipment]:
        async with self._session.begin():
            await self._require_resource(resource_id)
            return await self._equipment.list_installed(resource_id, limit=limit, offset=offset)

    async def get_installed(self, resource_id: int, equipment_id: int) -> ResourceEquipment:
        async with self._session.begin():
            await self._require_resource(resource_id)
            await self._require_equipment(equipment_id)
            installed = await self._equipment.get_installed(resource_id, equipment_id)
        if installed is None:
            raise NotFoundError("Это оборудование не установлено в переговорке")
        return installed

    async def install(
        self, actor: CurrentUser, resource_id: int, equipment_id: int
    ) -> ResourceEquipment:
        _require_admin(actor, "Устанавливать оборудование может только администратор")
        async with self._session.begin():
            await self._require_resource(resource_id)
            await self._require_equipment(equipment_id)
            if not await self._equipment.install(resource_id, equipment_id, self._clock()):
                raise EquipmentAlreadyInstalledError
            installed = await self._equipment.get_installed(resource_id, equipment_id)
        if installed is None:  # pragma: no cover — строка только что вставлена в этой транзакции
            raise NotFoundError("Установка оборудования не найдена")
        return installed

    async def uninstall(self, actor: CurrentUser, resource_id: int, equipment_id: int) -> None:
        _require_admin(actor, "Снимать оборудование может только администратор")
        async with self._session.begin():
            await self._require_resource(resource_id)
            await self._require_equipment(equipment_id)
            if not await self._equipment.uninstall(resource_id, equipment_id):
                raise NotFoundError("Это оборудование не установлено в переговорке")

    async def list_resources(
        self, equipment_id: int, *, is_active: bool | None, limit: int, offset: int
    ) -> Page[Resource]:
        async with self._session.begin():
            await self._require_equipment(equipment_id)
            return await self._equipment.list_resources_with(
                equipment_id, is_active=is_active, limit=limit, offset=offset
            )

    async def _require_equipment(self, equipment_id: int) -> Equipment:
        equipment = await self._equipment.get(equipment_id)
        if equipment is None:
            raise NotFoundError("Оборудование не найдено")
        return equipment

    async def _require_resource(self, resource_id: int) -> Resource:
        resource = await self._resources.get(resource_id)
        if resource is None:
            raise NotFoundError("Переговорка не найдена")
        return resource


def _require_admin(actor: CurrentUser, message: str) -> None:
    if not actor.is_admin:
        raise PermissionDeniedError(message)
