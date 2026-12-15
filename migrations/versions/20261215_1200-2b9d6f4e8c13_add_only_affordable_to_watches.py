"""Add only_affordable to watches

Revision ID: 2b9d6f4e8c13
Revises: 7a3c5e9d1b42
Create Date: 2026-12-15 12:00:00.000000

Whether a watch notifies only what the saved holdings can pay for. True for every watch
that exists, which is how they all behaved until now.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "2b9d6f4e8c13"  # pragma: allowlist secret - an alembic revision id
down_revision: str | Sequence[str] | None = (
    "7a3c5e9d1b42"  # pragma: allowlist secret - an alembic revision id
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "watch_items",
        sa.Column("only_affordable", sa.Boolean(), nullable=False, server_default=sa.true()),
    )


def downgrade() -> None:
    op.drop_column("watch_items", "only_affordable")
