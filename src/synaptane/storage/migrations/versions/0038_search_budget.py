"""Monthly limit of semantic search

`org_embedding_settings` gets an optional monthly limit and the price of its model.
`embedding_reservations` holds what the calls in progress may cost, never the text sent.
`spaces.embedding_retry_after` is when a paused indexing tries again. No existing value changes.

Revision ID: 0038
Revises: 0037
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("spaces", sa.Column("embedding_retry_after", sa.DateTime(timezone=True)))
    op.add_column("org_embedding_settings", sa.Column("monthly_budget", sa.Numeric(10, 2)))
    op.add_column("org_embedding_settings", sa.Column("price_per_million", sa.Numeric(12, 6)))
    op.create_table(
        "embedding_reservations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "org_id",
            sa.Uuid(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("amount", sa.Numeric(20, 12), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("embedding_reservations")
    op.drop_column("org_embedding_settings", "price_per_million")
    op.drop_column("org_embedding_settings", "monthly_budget")
    op.drop_column("spaces", "embedding_retry_after")
