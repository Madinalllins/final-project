"""Единое сравнение названий даже при локали C. PostgreSQL 16 с ICU."""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # При дубликатах миграция откатится целиком, не удаляя оборудование.
    op.drop_index("uq_equipment_name_lower", table_name="equipment")
    op.execute(
        'CREATE UNIQUE INDEX uq_equipment_name_lower ON equipment (lower(name COLLATE "und-x-icu"))'
    )


def downgrade() -> None:
    op.drop_index("uq_equipment_name_lower", table_name="equipment")
    op.execute("CREATE UNIQUE INDEX uq_equipment_name_lower ON equipment (lower(name))")
