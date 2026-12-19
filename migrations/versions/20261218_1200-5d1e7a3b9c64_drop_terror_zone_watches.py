"""Drop terror zone watches

Revision ID: 5d1e7a3b9c64
Revises: 2b9d6f4e8c13
Create Date: 2026-12-18 12:00:00.000000

The terror zone watch is retired: d2runewizard.com's tracker, its only source, stopped
naming zones in December 2026 (README, "Data sources"). A downgrade restores the table
empty; the zones picked before are not kept.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "5d1e7a3b9c64"  # pragma: allowlist secret - an alembic revision id
down_revision: str | Sequence[str] | None = (
    "2b9d6f4e8c13"  # pragma: allowlist secret - an alembic revision id
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("terror_zone_watches")


def downgrade() -> None:
    op.create_table(
        "terror_zone_watches",
        sa.Column("zone", sa.String(length=40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("zone"),
    )
