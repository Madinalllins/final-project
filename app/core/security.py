"""Хеширование паролей и JWT."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import bcrypt
import jwt

# Хеш случайной строки: сверяем с ним пароль, когда пользователь не найден,
# чтобы время ответа не выдавало, существует ли логин.
_DUMMY_HASH = bcrypt.hashpw(b"timing-equalizer", bcrypt.gensalt()).decode()


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str | None) -> bool:
    """Синхронная и CPU-тяжёлая операция: вызывать через пул потоков."""
    candidate = (password_hash or _DUMMY_HASH).encode()
    # bcrypt ограничивает пароль байтами UTF-8. Обрезка создала бы совпадающие пароли.
    encoded = password.encode()
    if len(encoded) > 72:
        return False
    matched = bcrypt.checkpw(encoded, candidate)
    return matched and password_hash is not None


@dataclass(frozen=True, slots=True)
class TokenClaims:
    user_id: int
    role: str


class InvalidTokenError(Exception):
    """Токен не прошёл проверку подписи, срока или формата."""


def create_access_token(
    *, user_id: int, role: str, secret: str, algorithm: str, ttl: timedelta, now: datetime
) -> str:
    payload = {
        "sub": str(user_id),
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int((now + ttl).timestamp()),
    }
    return jwt.encode(payload, secret, algorithm=algorithm)


def decode_access_token(token: str, *, secret: str, algorithm: str) -> TokenClaims:
    try:
        payload = jwt.decode(
            token, secret, algorithms=[algorithm], options={"require": ["sub", "exp", "role"]}
        )
        return TokenClaims(user_id=int(payload["sub"]), role=str(payload["role"]))
    except (jwt.PyJWTError, ValueError, TypeError) as exc:
        raise InvalidTokenError from exc
