"""Monthly budgets of the inference gateway, and what was spent.

custom_model_budget: the rules, shaped like custom_model_rate_limit. Model "*" is all models.
custom_model_spend: what every key spent per month, model and answering deployment.
custom_spend_batch: numbers of the batches already added to it, kept for a day.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "077_model_budgets"
down_revision = "076_model_rate_limits"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "custom_model_budget",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("model", sa.String(256), nullable=False),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("team_id", sa.String(256), nullable=False, server_default=""),
        sa.Column("user_id", sa.String(256), nullable=False, server_default=""),
        sa.Column("key_hash", sa.String(64), nullable=False, server_default=""),
        sa.Column("nanos", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.String(256), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("model", "scope", "team_id", "user_id", "key_hash", name="uq_custom_model_budget_subject"),
    )
    op.create_table(
        "custom_model_spend",
        sa.Column("month", sa.String(7), primary_key=True),
        sa.Column("key_hash", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(256), primary_key=True),
        sa.Column("team_id", sa.String(256), primary_key=True),
        sa.Column("model", sa.String(256), primary_key=True),
        sa.Column("deployment_id", sa.String(256), primary_key=True),
        sa.Column("nanos", sa.BigInteger(), nullable=False),
        sa.Column("requests", sa.BigInteger(), nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), nullable=False),
        sa.Column("cache_read_tokens", sa.BigInteger(), nullable=False),
        sa.Column("cache_write_tokens", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_custom_model_spend_user", "custom_model_spend", ["month", "user_id"])
    op.create_index(
        "ix_custom_model_spend_team",
        "custom_model_spend",
        ["month", "team_id", "user_id"],
        postgresql_where=sa.text("team_id <> ''"),
    )
    op.create_table(
        "custom_spend_batch",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_custom_spend_batch_received_at", "custom_spend_batch", ["received_at"])


def downgrade():
    op.drop_table("custom_spend_batch")
    op.drop_table("custom_model_spend")
    op.drop_table("custom_model_budget")
