from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Path, Query, Request, Response
from starlette import status

from app.api.deps import Actor, Availability, Resources
from app.api.routers.pagination import Paging
from app.schemas.common import MAX_BIGINT, Pagination
from app.schemas.resources import (
    AvailabilityResponse,
    AvailabilitySlot,
    CreateResourceRequest,
    ResourceList,
    ResourceResponse,
)

router = APIRouter(prefix="/resources", tags=["resources"])

ResourceId = Annotated[int, Path(ge=1, le=MAX_BIGINT)]


@router.get("", operation_id="listResources", summary="Список переговорок")
async def list_resources(
    _: Actor,
    resources: Resources,
    paging: Paging,
    is_active: Annotated[
        bool | None,
        Query(description="Фильтр по признаку активности. Без параметра возвращаются все."),
    ] = None,
) -> ResourceList:
    page = await resources.list(is_active=is_active, limit=paging.limit, offset=paging.offset)
    return ResourceList(
        data=[ResourceResponse.model_validate(item) for item in page.items],
        pagination=Pagination.build(
            total=page.total, limit=paging.limit, offset=paging.offset, returned=len(page.items)
        ),
    )


@router.post(
    "",
    operation_id="createResource",
    summary="Создать переговорку",
    status_code=status.HTTP_201_CREATED,
)
async def create_resource(
    body: CreateResourceRequest,
    actor: Actor,
    resources: Resources,
    request: Request,
    response: Response,
) -> ResourceResponse:
    resource = await resources.create(
        actor, name=body.name, capacity=body.capacity, is_active=body.is_active
    )
    response.headers["Location"] = request.app.url_path_for(
        "get_resource", resource_id=str(resource.id)
    )
    return ResourceResponse.model_validate(resource)


@router.get("/{resource_id}", operation_id="getResource", summary="Получить переговорку")
async def get_resource(resource_id: ResourceId, _: Actor, resources: Resources) -> ResourceResponse:
    return ResourceResponse.model_validate(await resources.get(resource_id))


@router.get(
    "/{resource_id}/availability",
    operation_id="getResourceAvailability",
    summary="Свободные интервалы переговорки на дату",
)
async def get_resource_availability(
    resource_id: ResourceId,
    day: Annotated[date, Query(alias="date", gt=date.min, lt=date.max, examples=["2026-09-01"])],
    _: Actor,
    availability: Availability,
) -> AvailabilityResponse:
    slots = await availability.free_slots(resource_id, day)
    return AvailabilityResponse(
        resource_id=resource_id,
        date=day,
        slots=[AvailabilitySlot(starts_at=start, ends_at=end) for start, end in slots],
    )
