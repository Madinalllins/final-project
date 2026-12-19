from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Path, Query, Request, Response
from starlette import status

from app.api.deps import Actor, Bookings
from app.api.routers.pagination import Paging
from app.domain.enums import BookingStatus
from app.domain.errors import InvalidRequestError
from app.schemas.bookings import BookingList, BookingResponse, CreateBookingRequest
from app.schemas.common import MAX_BIGINT, InputDatetime, Pagination
from app.services.bookings import BookingListQuery, NewBooking

router = APIRouter(prefix="/bookings", tags=["bookings"])

BookingId = Annotated[int, Path(ge=1, le=MAX_BIGINT)]


@router.get("", operation_id="listBookings", summary="Список броней")
async def list_bookings(
    actor: Actor,
    bookings: Bookings,
    paging: Paging,
    resource_id: Annotated[int | None, Query(ge=1, le=MAX_BIGINT)] = None,
    status_filter: Annotated[BookingStatus | None, Query(alias="status")] = None,
    starts_from: Annotated[
        InputDatetime | None,
        Query(alias="from", description="Нижняя граница по времени начала, включительно."),
    ] = None,
    starts_before: Annotated[
        InputDatetime | None,
        Query(alias="to", description="Верхняя граница по времени начала, исключительно."),
    ] = None,
    sort: Annotated[
        str,
        Query(
            description="Поле сортировки, минус — по убыванию. Допустимые: starts_at, created_at.",
            examples=["-starts_at"],
        ),
    ] = "starts_at",
) -> BookingList:
    page = await bookings.list(
        actor,
        BookingListQuery(
            resource_id=resource_id,
            status=status_filter,
            starts_from=starts_from,
            starts_before=starts_before,
            sort=sort,
            limit=paging.limit,
            offset=paging.offset,
        ),
    )
    return BookingList(
        data=[BookingResponse.model_validate(item) for item in page.items],
        pagination=Pagination.build(
            total=page.total, limit=paging.limit, offset=paging.offset, returned=len(page.items)
        ),
    )


@router.post(
    "",
    operation_id="createBooking",
    summary="Создать бронь",
    status_code=status.HTTP_201_CREATED,
)
async def create_booking(
    body: CreateBookingRequest,
    actor: Actor,
    bookings: Bookings,
    request: Request,
    response: Response,
    idempotency_key: Annotated[
        uuid.UUID | None,
        Header(
            alias="Idempotency-Key",
            description="Обязательный UUID. Допускается также X-Idempotency-Key.",
        ),
    ] = None,
    legacy_key: Annotated[
        uuid.UUID | None, Header(alias="X-Idempotency-Key", include_in_schema=False)
    ] = None,
) -> BookingResponse:
    # Оба написания из условия и OpenAPI относятся к одному ключу.
    if idempotency_key and legacy_key and idempotency_key != legacy_key:
        raise InvalidRequestError("Заголовки идемпотентности противоречат друг другу")
    key = idempotency_key or legacy_key
    if key is None:
        raise InvalidRequestError("Требуется заголовок Idempotency-Key")
    result = await bookings.create(
        actor,
        NewBooking(
            resource_id=body.resource_id,
            starts_at=body.starts_at,
            ends_at=body.ends_at,
            comment=body.comment,
        ),
        key,
    )
    booking = BookingResponse.model_validate(result)
    response.headers["Location"] = request.app.url_path_for(
        "get_booking", booking_id=str(booking.id)
    )
    return booking


@router.get("/{booking_id}", operation_id="getBooking", summary="Получить бронь")
async def get_booking(booking_id: BookingId, actor: Actor, bookings: Bookings) -> BookingResponse:
    return BookingResponse.model_validate(await bookings.get(actor, booking_id))


@router.post("/{booking_id}/confirm", operation_id="confirmBooking", summary="Подтвердить бронь")
async def confirm_booking(
    booking_id: BookingId, actor: Actor, bookings: Bookings
) -> BookingResponse:
    return BookingResponse.model_validate(await bookings.confirm(actor, booking_id))


@router.post("/{booking_id}/cancel", operation_id="cancelBooking", summary="Отменить бронь")
async def cancel_booking(
    booking_id: BookingId, actor: Actor, bookings: Bookings
) -> BookingResponse:
    return BookingResponse.model_validate(await bookings.cancel(actor, booking_id))
