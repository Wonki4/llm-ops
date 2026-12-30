"""How busy the GPUs of a cluster are, for the model board: the values of now, and the highs of each day."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "086_board_usage"
down_revision = "085_board_source"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("custom_board_source", sa.Column("usage", JSONB()))
    op.add_column("custom_board_source", sa.Column("usage_seen_at", sa.DateTime(timezone=True)))
    op.add_column("custom_board_source", sa.Column("usage_error", sa.String(128)))
    op.create_table(
        "custom_board_usage_day",
        sa.Column("source", sa.String(64), primary_key=True),
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("data", JSONB(), nullable=False),
    )


def downgrade():
    op.drop_table("custom_board_usage_day")
    for name in ("usage_error", "usage_seen_at", "usage"):
        op.drop_column("custom_board_source", name)
