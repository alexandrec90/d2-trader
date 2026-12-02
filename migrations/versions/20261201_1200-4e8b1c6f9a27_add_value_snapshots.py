"""Add value snapshots

Revision ID: 4e8b1c6f9a27
Revises: 9c4d2e7f1a58
Create Date: 2026-12-01 12:00:00.000000

Each market's fitted rune and goods values, stored by the rates job so the Market page
reads them instead of fitting thousands of trades on every load.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "4e8b1c6f9a27"  # pragma: allowlist secret - an alembic revision id
down_revision: str | Sequence[str] | None = (
    "9c4d2e7f1a58"  # pragma: allowlist secret - an alembic revision id
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "value_snapshots",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("market_id", sa.Integer(), nullable=False),
        sa.Column("floor", sa.Date(), nullable=False),
        sa.Column("breaks", sa.JSON(), nullable=False),
        sa.Column("runes", sa.JSON(), nullable=False),
        sa.Column("goods", sa.JSON(), nullable=False),
        sa.Column("fitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["market_id"], ["markets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("market_id"),
    )


def downgrade() -> None:
    op.drop_table("value_snapshots")
