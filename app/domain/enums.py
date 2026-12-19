from __future__ import annotations

from enum import StrEnum


class UserRole(StrEnum):
    USER = "user"
    ADMIN = "admin"


class BookingStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"


# Статусы, в которых бронь занимает слот и учитывается в лимите.
ACTIVE_STATUSES: tuple[BookingStatus, ...] = (BookingStatus.PENDING, BookingStatus.CONFIRMED)


class EquipmentKind(StrEnum):
    PROJECTOR = "projector"
    WHITEBOARD = "whiteboard"
    VIDEO_CONFERENCING = "video_conferencing"
    DISPLAY = "display"
    OTHER = "other"


class WaitlistStatus(StrEnum):
    WAITING = "waiting"  # в очереди
    FULFILLED = "fulfilled"  # слот освободился и передан: создана бронь booking_id
    CANCELLED = "cancelled"  # сотрудник вышел из очереди
    EXPIRED = "expired"  # время начала наступило, а слот так и не освободился
