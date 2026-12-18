"""Расширение «Оборудование»: справочник оборудования и установка в переговорки.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "equipment",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_equipment"),
        sa.CheckConstraint(
            "kind IN ('projector', 'whiteboard', 'video_conferencing', 'display', 'other')",
            name=op.f("ck_equipment_kind_valid"),
        ),
    )
    # Уникальность названия без учёта регистра гарантирует база, а не только сервис:
    # два одновременных POST /equipment с одним именем не создадут дубликат.
    op.create_index("uq_equipment_name_lower", "equipment", [sa.text("lower(name)")], unique=True)

    op.create_table(
        "resource_equipment",
        sa.Column("resource_id", sa.BigInteger(), nullable=False),
        sa.Column("equipment_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "installed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        # Составной первичный ключ — гарантия «одно оборудование в переговорке один раз».
        sa.PrimaryKeyConstraint("resource_id", "equipment_id", name="pk_resource_equipment"),
        sa.ForeignKeyConstraint(
            ["resource_id"],
            ["resources.id"],
            name="fk_resource_equipment_resource_id_resources",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["equipment_id"],
            ["equipment.id"],
            name="fk_resource_equipment_equipment_id_equipment",
            ondelete="RESTRICT",
        ),
    )
    # Обратный поиск «в каких переговорках есть это оборудование».
    # Прямой поиск по переговорке обслуживает первичный ключ (resource_id, equipment_id).
    op.create_index(
        "ix_resource_equipment_equipment_id_resource_id",
        "resource_equipment",
        ["equipment_id", "resource_id"],
    )


def downgrade() -> None:
    op.drop_table("resource_equipment")
    op.drop_table("equipment")
