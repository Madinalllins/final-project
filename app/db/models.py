"""
ORM-модели.

Исключающее ограничение на пересечение броней здесь описано только для
справки (Alembic autogenerate его не создаёт и не сравнивает): настоящая
схема — в migrations/versions/0001_initial_schema.py.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

ACTIVE_STATUS_SQL = "status IN ('pending', 'confirmed')"


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('user', 'admin')", name="role_valid"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), server_default="user")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Resource(Base):
    __tablename__ = "resources"
    __table_args__ = (CheckConstraint("capacity BETWEEN 1 AND 500", name="capacity_range"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    capacity: Mapped[int] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="interval_valid"),
        CheckConstraint("status IN ('pending', 'confirmed', 'cancelled')", name="status_valid"),
        Index("ix_bookings_user_id_starts_at", "user_id", "starts_at"),
        Index("ix_bookings_user_id_created_at", "user_id", "created_at"),
        Index("ix_bookings_resource_id_starts_at", "resource_id", "starts_at"),
        Index(
            "ix_bookings_user_id_ends_at_active",
            "user_id",
            "ends_at",
            postgresql_where=text(ACTIVE_STATUS_SQL),
        ),
        Index(
            "ix_bookings_created_at_pending",
            "created_at",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    resource_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("resources.id", ondelete="RESTRICT")
    )
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="RESTRICT"))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), server_default="pending")
    comment: Mapped[str | None] = mapped_column(String(500))
    calendar_data_stale: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IdempotencyKey(Base):
    """Результат создания брони по ключу идемпотентности, привязанному к пользователю."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (Index("ix_idempotency_keys_created_at", "created_at"),)

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    booking_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("bookings.id", ondelete="CASCADE")
    )
    response_body: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# --- расширение «Оборудование» (миграция 0003) ---------------------------------


class Equipment(Base):
    __tablename__ = "equipment"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('projector', 'whiteboard', 'video_conferencing', 'display', 'other')",
            name="kind_valid",
        ),
        # Названия уникальны без учёта регистра: «Проектор» и «проектор» — одно и то же.
        Index("uq_equipment_name_lower", func.lower(text('name COLLATE "und-x-icu"')), unique=True),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ResourceEquipment(Base):
    """Оборудование, установленное в переговорке."""

    __tablename__ = "resource_equipment"
    __table_args__ = (
        Index("ix_resource_equipment_equipment_id_resource_id", "equipment_id", "resource_id"),
    )

    resource_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("resources.id", ondelete="CASCADE"), primary_key=True
    )
    equipment_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("equipment.id", ondelete="RESTRICT"), primary_key=True
    )
    installed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    # lazy="raise": случайная ленивая загрузка (N+1) падает сразу, а не тормозит молча.
    equipment: Mapped[Equipment] = relationship(lazy="raise")


# --- расширение «Лист ожидания» (миграция 0004) --------------------------------

WAITING_SQL = "status = 'waiting'"


class WaitlistEntry(Base):
    """Заявка сотрудника на занятый слот. Очередь — в порядке id (FIFO)."""

    __tablename__ = "waitlist_entries"
    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="interval_valid"),
        CheckConstraint(
            "status IN ('waiting', 'fulfilled', 'cancelled', 'expired')", name="status_valid"
        ),
        CheckConstraint(
            "status <> 'fulfilled' OR booking_id IS NOT NULL", name="fulfilled_has_booking"
        ),
        # Одна и та же заявка не может стоять в очереди дважды — гарантия базы.
        Index(
            "uq_waitlist_entries_waiting_slot",
            "user_id",
            "resource_id",
            "starts_at",
            "ends_at",
            unique=True,
            postgresql_where=text(WAITING_SQL),
        ),
        # Очередь переговорки по порядку: передача слота и номер в очереди.
        Index(
            "ix_waitlist_entries_resource_id_id_waiting",
            "resource_id",
            "id",
            postgresql_where=text(WAITING_SQL),
        ),
        # Истечение заявок, время которых наступило.
        Index(
            "ix_waitlist_entries_starts_at_waiting",
            "starts_at",
            postgresql_where=text(WAITING_SQL),
        ),
        Index("ix_waitlist_entries_user_id_id", "user_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    resource_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("resources.id", ondelete="RESTRICT")
    )
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="RESTRICT"))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    comment: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(16), server_default="waiting")
    booking_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("bookings.id", ondelete="RESTRICT")
    )
    calendar_data_stale: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
