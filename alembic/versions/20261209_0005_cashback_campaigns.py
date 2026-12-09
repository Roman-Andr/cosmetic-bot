"""Let promotion campaigns set a cashback percentage for a period.

Revision ID: 20261209_0005
Revises: 20261013_0004
Create Date: 2026-12-09
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20261209_0005"
down_revision: str | Sequence[str] | None = "20261013_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The new value is not used as an enum literal in this transaction: the check below
    # compares the text form, which PostgreSQL allows before the ALTER TYPE commits.
    op.execute("ALTER TYPE cashback_source ADD VALUE IF NOT EXISTS 'promotion'")

    op.add_column("promotion_campaigns", sa.Column("cashback_percent", sa.Numeric(5, 2)))
    op.add_column("promotion_campaigns", sa.Column("cashback_valid_until", sa.Date()))
    op.add_column(
        "promotion_campaigns",
        sa.Column("cashback_stopped_at", sa.DateTime(timezone=True)),
    )
    op.create_check_constraint(
        "campaign_cashback_has_validity",
        "promotion_campaigns",
        "(cashback_percent IS NULL) = (cashback_valid_until IS NULL)",
    )
    op.create_check_constraint(
        "campaign_cashback_percent_range",
        "promotion_campaigns",
        "cashback_percent IS NULL OR (cashback_percent > 0 AND cashback_percent <= 100)",
    )

    op.add_column("purchases", sa.Column("campaign_id", postgresql.UUID(as_uuid=True)))
    op.create_foreign_key(
        "purchases_campaign_id_fkey",
        "purchases",
        "promotion_campaigns",
        ["campaign_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "purchase_promotion_has_campaign",
        "purchases",
        "(cashback_source::text = 'promotion') = (campaign_id IS NOT NULL)",
    )


def downgrade() -> None:
    # PostgreSQL cannot drop an enum value; purchases recorded under a campaign keep it.
    op.drop_constraint("purchase_promotion_has_campaign", "purchases", type_="check")
    op.drop_constraint("purchases_campaign_id_fkey", "purchases", type_="foreignkey")
    op.drop_column("purchases", "campaign_id")
    op.drop_constraint("campaign_cashback_percent_range", "promotion_campaigns", type_="check")
    op.drop_constraint("campaign_cashback_has_validity", "promotion_campaigns", type_="check")
    op.drop_column("promotion_campaigns", "cashback_stopped_at")
    op.drop_column("promotion_campaigns", "cashback_valid_until")
    op.drop_column("promotion_campaigns", "cashback_percent")
