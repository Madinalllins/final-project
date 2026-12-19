"""Расширение «Оборудование»."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Query, Request, Response
from starlette import status

from app.api.deps import Actor, EquipmentCatalog
from app.api.routers.pagination import Paging
from app.domain.enums import EquipmentKind
from app.schemas.common import MAX_BIGINT, Pagination
from app.schemas.equipment import (
    CreateEquipmentRequest,
    EquipmentList,
    EquipmentResponse,
    InstalledEquipmentList,
    InstalledEquipmentResponse,
    InstallEquipmentRequest,
)
from app.schemas.resources import ResourceList, ResourceResponse

router = APIRouter(tags=["equipment"])

EquipmentId = Annotated[int, Path(ge=1, le=MAX_BIGINT)]
ResourceId = Annotated[int, Path(ge=1, le=MAX_BIGINT)]


@router.get("/equipment", operation_id="listEquipment", summary="Список оборудования")
async def list_equipment(
    _: Actor,
    equipment: EquipmentCatalog,
    paging: Paging,
    kind: Annotated[
        EquipmentKind | None,
        Query(description="Фильтр по типу оборудования. Без параметра возвращается всё."),
    ] = None,
) -> EquipmentList:
    page = await equipment.list(kind=kind, limit=paging.limit, offset=paging.offset)
    return EquipmentList(
        data=[EquipmentResponse.model_validate(item) for item in page.items],
        pagination=Pagination.build(
            total=page.total, limit=paging.limit, offset=paging.offset, returned=len(page.items)
        ),
    )


@router.post(
    "/equipment",
    operation_id="createEquipment",
    summary="Добавить оборудование",
    status_code=status.HTTP_201_CREATED,
)
async def create_equipment(
    body: CreateEquipmentRequest,
    actor: Actor,
    equipment: EquipmentCatalog,
    request: Request,
    response: Response,
) -> EquipmentResponse:
    created = await equipment.create(actor, name=body.name, kind=body.kind)
    response.headers["Location"] = request.app.url_path_for(
        "get_equipment", equipment_id=str(created.id)
    )
    return EquipmentResponse.model_validate(created)


@router.get(
    "/equipment/{equipment_id}", operation_id="getEquipment", summary="Получить оборудование"
)
async def get_equipment(
    equipment_id: EquipmentId, _: Actor, equipment: EquipmentCatalog
) -> EquipmentResponse:
    return EquipmentResponse.model_validate(await equipment.get(equipment_id))


@router.get(
    "/equipment/{equipment_id}/resources",
    operation_id="listEquipmentResources",
    summary="Переговорки, в которых установлено оборудование",
)
async def list_equipment_resources(
    equipment_id: EquipmentId,
    _: Actor,
    equipment: EquipmentCatalog,
    paging: Paging,
    is_active: Annotated[
        bool | None,
        Query(description="Фильтр по признаку активности. Без параметра возвращаются все."),
    ] = None,
) -> ResourceList:
    page = await equipment.list_resources(
        equipment_id, is_active=is_active, limit=paging.limit, offset=paging.offset
    )
    return ResourceList(
        data=[ResourceResponse.model_validate(item) for item in page.items],
        pagination=Pagination.build(
            total=page.total, limit=paging.limit, offset=paging.offset, returned=len(page.items)
        ),
    )


@router.get(
    "/resources/{resource_id}/equipment",
    operation_id="listResourceEquipment",
    summary="Оборудование переговорки",
)
async def list_resource_equipment(
    resource_id: ResourceId, _: Actor, equipment: EquipmentCatalog, paging: Paging
) -> InstalledEquipmentList:
    page = await equipment.list_installed(resource_id, limit=paging.limit, offset=paging.offset)
    return InstalledEquipmentList(
        data=[InstalledEquipmentResponse.model_validate(item) for item in page.items],
        pagination=Pagination.build(
            total=page.total, limit=paging.limit, offset=paging.offset, returned=len(page.items)
        ),
    )


@router.post(
    "/resources/{resource_id}/equipment",
    operation_id="installEquipment",
    summary="Установить оборудование в переговорку",
    status_code=status.HTTP_201_CREATED,
)
async def install_equipment(
    resource_id: ResourceId,
    body: InstallEquipmentRequest,
    actor: Actor,
    equipment: EquipmentCatalog,
    request: Request,
    response: Response,
) -> InstalledEquipmentResponse:
    installed = await equipment.install(actor, resource_id, body.equipment_id)
    response.headers["Location"] = request.app.url_path_for(
        "get_installed_equipment",
        resource_id=str(resource_id),
        equipment_id=str(body.equipment_id),
    )
    return InstalledEquipmentResponse.model_validate(installed)


@router.get(
    "/resources/{resource_id}/equipment/{equipment_id}",
    operation_id="getInstalledEquipment",
    summary="Получить установленное оборудование",
)
async def get_installed_equipment(
    resource_id: ResourceId, equipment_id: EquipmentId, _: Actor, equipment: EquipmentCatalog
) -> InstalledEquipmentResponse:
    installed = await equipment.get_installed(resource_id, equipment_id)
    return InstalledEquipmentResponse.model_validate(installed)


@router.delete(
    "/resources/{resource_id}/equipment/{equipment_id}",
    operation_id="uninstallEquipment",
    summary="Снять оборудование с переговорки",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def uninstall_equipment(
    resource_id: ResourceId,
    equipment_id: EquipmentId,
    actor: Actor,
    equipment: EquipmentCatalog,
) -> None:
    await equipment.uninstall(actor, resource_id, equipment_id)
