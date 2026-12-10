"""Add terror zone watches

Revision ID: 7a3c5e9d1b42
Revises: 4e8b1c6f9a27
Create Date: 2026-12-10 12:00:00.000000

The terror zones the operator picks on the Terror zones page, replacing the
`TERROR_ZONE_WATCH` setting. Seeded with that setting's default, so the zones watched
until now stay watched.
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "7a3c5e9d1b42"  # pragma: allowlist secret - an alembic revision id
down_revision: str | Sequence[str] | None = (
    "4e8b1c6f9a27"  # pragma: allowlist secret - an alembic revision id
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Written out rather than imported: a migration must not change when the app's code does.
SEED = ("chaos-sanctuary", "worldstone-keep", "travincal", "durance-of-hate", "cathedral")


def upgrade() -> None:
    table = op.create_table(
        "terror_zone_watches",
        sa.Column("zone", sa.String(length=40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("zone"),
    )
    now = datetime.now(UTC)
    op.bulk_insert(table, [{"zone": zone, "created_at": now} for zone in SEED])


def downgrade() -> None:
    op.drop_table("terror_zone_watches")
