"""
Единственное место, где ошибки превращаются в HTTP-ответы.

- доменные исключения → код ответа по таблице DOMAIN_STATUS;
- ошибки валидации запроса → 422 VALIDATION_ERROR с заполненным details;
- ошибки маршрутизации Starlette (404, 405) → тот же формат ErrorResponse;
- всё непредвиденное → 500 INTERNAL_ERROR без подробностей (они только в логе).
"""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import request_id_var
from app.domain.errors import (
    AuthenticationError,
    BusinessValidationError,
    ConflictError,
    DomainError,
    FieldIssue,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
)
from app.schemas.common import ErrorBody, ErrorDetail, ErrorResponse

logger = logging.getLogger(__name__)

REQUEST_ID_HEADER = "X-Request-ID"
_INCOMING_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

DOMAIN_STATUS: dict[type[DomainError], int] = {
    InvalidRequestError: 400,
    AuthenticationError: 401,
    PermissionDeniedError: 403,
    NotFoundError: 404,
    ConflictError: 409,
    BusinessValidationError: 422,
}

HTTP_CODES: dict[int, tuple[str, str]] = {
    400: ("INVALID_REQUEST", "Некорректный запрос"),
    401: ("UNAUTHORIZED", "Требуется действительный токен доступа"),
    403: ("FORBIDDEN", "Недостаточно прав для операции"),
    404: ("NOT_FOUND", "Ресурс не найден"),
    405: ("METHOD_NOT_ALLOWED", "Метод не поддерживается для этого адреса"),
}

# Типы ошибок pydantic → машинные коды issue из контракта.
PYDANTIC_ISSUES: dict[str, str] = {
    "missing": "required",
    "greater_than": "minimum",
    "greater_than_equal": "minimum",
    "less_than": "maximum",
    "less_than_equal": "maximum",
    "string_too_short": "minimum",
    "string_too_long": "maximum",
    "too_short": "minimum",
    "too_long": "maximum",
    "enum": "enum",
    "literal_error": "enum",
}


class RequestIdMiddleware:
    """Чистый ASGI-middleware: назначает request_id и добавляет его в заголовок ответа."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = _header(scope, REQUEST_ID_HEADER.lower())
        request_id = incoming if incoming and _INCOMING_REQUEST_ID.match(incoming) else _new_id()
        # Каждый запрос uvicorn обрабатывает в отдельной задаче со своим контекстом,
        # поэтому значение не протекает в соседние запросы.
        request_id_var.set(request_id)

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                if not any(name.lower() == b"x-request-id" for name, _ in headers):
                    headers.append((b"x-request-id", request_id.encode()))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_id)


def _header(scope: Scope, name: str) -> str | None:
    for key, value in scope.get("headers", []):
        if key.decode("latin-1").lower() == name:
            return value.decode("latin-1")
    return None


def _new_id() -> str:
    return f"req_{uuid.uuid4().hex[:16]}"


def current_request_id() -> str:
    value = request_id_var.get()
    return value if value != "-" else _new_id()


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: list[FieldIssue] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    request_id = current_request_id()
    body = ErrorResponse(
        error=ErrorBody(
            code=code,
            message=message,
            details=[
                ErrorDetail(field=d.field, issue=d.issue, message=d.message) for d in details or []
            ],
            request_id=request_id,
        )
    )
    return JSONResponse(
        status_code=status_code,
        content=jsonable_encoder(body),
        headers={REQUEST_ID_HEADER: request_id, **(headers or {})},
    )


def _status_for(exc: DomainError) -> int:
    for cls in type(exc).__mro__:
        if cls in DOMAIN_STATUS:
            return DOMAIN_STATUS[cls]
    return 500


async def handle_domain_error(_: Request, exc: DomainError) -> JSONResponse:
    status_code = _status_for(exc)
    headers = {"WWW-Authenticate": "Bearer"} if status_code == 401 else None
    return error_response(status_code, exc.code, exc.message, exc.details, headers)


async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    errors = exc.errors()
    if any(err.get("type") == "json_invalid" for err in errors):
        return error_response(400, "INVALID_REQUEST", "Тело запроса не является корректным JSON")
    details = [_detail_from_pydantic(err) for err in errors]
    return error_response(422, "VALIDATION_ERROR", "Некорректные данные запроса", details)


def _detail_from_pydantic(err: dict[str, Any]) -> FieldIssue:
    location = list(err.get("loc", ()))
    if location and location[0] in ("body", "query", "path", "header", "cookie"):
        location = location[1:]
    return FieldIssue(
        field=_format_location(location),
        issue=PYDANTIC_ISSUES.get(str(err.get("type")), "format"),
        message=str(err.get("msg", "Некорректное значение")),
    )


def _format_location(parts: list[Any]) -> str:
    path = ""
    for part in parts:
        if isinstance(part, int):
            path += f"[{part}]"
        else:
            path += f".{part}" if path else str(part)
    return path


async def handle_http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
    code, message = HTTP_CODES.get(exc.status_code, ("HTTP_ERROR", "Ошибка запроса"))
    return error_response(exc.status_code, code, message, headers=getattr(exc, "headers", None))


async def handle_unexpected_error(_: Request, exc: Exception) -> JSONResponse:
    logger.exception("Необработанная ошибка", exc_info=exc)
    return error_response(500, "INTERNAL_ERROR", "Внутренняя ошибка сервиса")


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, handle_domain_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(StarletteHTTPException, handle_http_error)
    app.add_exception_handler(Exception, handle_unexpected_error)
