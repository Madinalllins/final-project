from __future__ import annotations

from dataclasses import dataclass

from app.domain.enums import UserRole


@dataclass(frozen=True, slots=True)
class CurrentUser:
    """Аутентифицированный пользователь, от имени которого выполняется сценарий."""

    id: int
    role: str

    @property
    def is_admin(self) -> bool:
        return self.role == UserRole.ADMIN
