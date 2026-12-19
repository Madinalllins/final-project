"""
Доменные исключения.

Бизнес-логика бросает только их и ничего не знает про HTTP. Перевод в коды ответа
сделан в одном месте — app/api/errors.py.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class FieldIssue:
    """Проблема в конкретном поле запроса: попадает в error.details."""

    field: str
    issue: str
    message: str


class DomainError(Exception):
    code: str = "DOMAIN_ERROR"
    default_message: str = "Операция не может быть выполнена"

    def __init__(self, message: str | None = None, details: list[FieldIssue] | None = None):
        self.message = message or self.default_message
        self.details: list[FieldIssue] = list(details or [])
        super().__init__(self.message)


# --- 401 / 403 / 404 / 400 ------------------------------------------------------


class AuthenticationError(DomainError):
    code = "UNAUTHORIZED"
    default_message = "Требуется действительный токен доступа"


class PermissionDeniedError(DomainError):
    code = "FORBIDDEN"
    default_message = "Недостаточно прав для операции"


class NotFoundError(DomainError):
    code = "NOT_FOUND"
    default_message = "Объект не найден"


class InvalidRequestError(DomainError):
    code = "INVALID_REQUEST"
    default_message = "Недопустимые параметры запроса"


# --- 422 ------------------------------------------------------------------------


class BusinessValidationError(DomainError):
    code = "VALIDATION_ERROR"
    default_message = "Некорректные данные запроса"


class NonWorkingDayError(BusinessValidationError):
    code = "NON_WORKING_DAY"
    default_message = "Бронировать можно только в рабочий день"


# --- 409 ------------------------------------------------------------------------


class ConflictError(DomainError):
    code = "CONFLICT"
    default_message = "Текущее состояние не позволяет выполнить операцию"


class BookingConflictError(ConflictError):
    """Базовый класс конфликтов бронирования."""


class BookingPolicyConflictError(BookingConflictError):
    pass


class SlotTakenError(BookingConflictError):
    code = "SLOT_TAKEN"
    default_message = "Это время уже занято"


class BookingLimitReachedError(BookingConflictError):
    code = "BOOKING_LIMIT_REACHED"
    default_message = "Достигнут лимит активных броней"


class ResourceInactiveError(BookingConflictError):
    code = "RESOURCE_INACTIVE"
    default_message = "Переговорка недоступна для бронирования"


class IdempotencyMismatchError(BookingConflictError):
    code = "IDEMPOTENCY_MISMATCH"
    default_message = "Ключ идемпотентности уже использован с другим телом запроса"


class InvalidStateError(BookingConflictError):
    code = "INVALID_STATE"
    default_message = "Недопустимый переход статуса брони"


# --- расширение «Оборудование» -------------------------------------------------


class EquipmentConflictError(ConflictError):
    """Базовый класс конфликтов оборудования."""


class EquipmentNameTakenError(EquipmentConflictError):
    code = "EQUIPMENT_NAME_TAKEN"
    default_message = "Оборудование с таким названием уже есть"


class EquipmentAlreadyInstalledError(EquipmentConflictError):
    code = "EQUIPMENT_ALREADY_INSTALLED"
    default_message = "Это оборудование уже установлено в переговорке"


# --- расширение «Лист ожидания» ------------------------------------------------


class WaitlistConflictError(ConflictError):
    """Базовый класс конфликтов листа ожидания."""


class WaitlistSlotAvailableError(WaitlistConflictError):
    code = "WAITLIST_SLOT_AVAILABLE"
    default_message = "Это время свободно — забронируйте его напрямую"


class WaitlistDuplicateError(WaitlistConflictError):
    code = "WAITLIST_DUPLICATE"
    default_message = "Вы уже стоите в очереди на это время"
