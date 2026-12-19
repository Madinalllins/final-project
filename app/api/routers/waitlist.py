"""Расширение «Лист ожидания»."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Query, Request, Response
from starlette import status

from app.api.deps import Actor, Waitlist
from app.api.routers.pagination import Paging
from app.domain.enums import WaitlistStatus
from app.schemas.common import MAX_BIGINT, Pagination
from app.schemas.waitlist import JoinWaitlistRequest, WaitlistEntryList, WaitlistEntryResponse
from app.services.waitlist import NewWaitlistEntry, WaitlistView

router = APIRouter(prefix="/waitlist", tags=["waitlist"])

EntryId = Annotated[int, Path(ge=1, le=MAX_BIGINT)]


def _response(view: WaitlistView) -> WaitlistEntryResponse:
    return WaitlistEntryResponse.model_validate(view.entry).model_copy(
        update={"position": view.position}
    )


@router.get("", operation_id="listWaitlistEntries", summary="Мои заявки в листе ожидания")
async def list_waitlist_entries(
    actor: Actor,
    waitlist: Waitlist,
    paging: Paging,
    resource_id: Annotated[int | None, Query(ge=1, le=MAX_BIGINT)] = None,
    status_filter: Annotated[WaitlistStatus | None, Query(alias="status")] = None,
) -> WaitlistEntryList:
    page = await waitlist.list(
        actor,
        status=status_filter,
        resource_id=resource_id,
        limit=paging.limit,
        offset=paging.offset,
    )
    return WaitlistEntryList(
        data=[_response(view) for view in page.items],
        pagination=Pagination.build(
            total=page.total, limit=paging.limit, offset=paging.offset, returned=len(page.items)
        ),
    )


@router.post(
    "",
    operation_id="joinWaitlist",
    summary="Встать в очередь на занятый слот",
    status_code=status.HTTP_201_CREATED,
)
async def join_waitlist(
    body: JoinWaitlistRequest,
    actor: Actor,
    waitlist: Waitlist,
    request: Request,
    response: Response,
) -> WaitlistEntryResponse:
    view = await waitlist.join(
        actor,
        NewWaitlistEntry(
            resource_id=body.resource_id,
            starts_at=body.starts_at,
            ends_at=body.ends_at,
            comment=body.comment,
        ),
    )
    response.headers["Location"] = request.app.url_path_for(
        "get_waitlist_entry", entry_id=str(view.entry.id)
    )
    return _response(view)


@router.get(
    "/{entry_id}", operation_id="getWaitlistEntry", summary="Получить заявку в листе ожидания"
)
async def get_waitlist_entry(
    entry_id: EntryId, actor: Actor, waitlist: Waitlist
) -> WaitlistEntryResponse:
    return _response(await waitlist.get(actor, entry_id))


@router.post("/{entry_id}/cancel", operation_id="leaveWaitlist", summary="Выйти из листа ожидания")
async def leave_waitlist(
    entry_id: EntryId, actor: Actor, waitlist: Waitlist
) -> WaitlistEntryResponse:
    return _response(await waitlist.leave(actor, entry_id))
