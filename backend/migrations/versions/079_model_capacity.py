"""What each model got per minute, on how many replicas, and what a super admin says it can take.

The tables start empty. Nothing refuses a call because of them.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID

revision = "079_model_capacity"
down_revision = "078_budget_periods"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "custom_model_minute",
        sa.Column("model", sa.String(256), primary_key=True),
        sa.Column("minute", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("requests", sa.BigInteger(), nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), nullable=False),
        sa.Column("cached_tokens", sa.BigInteger(), nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), nullable=False),
        sa.Column("known", sa.Integer(), nullable=False),
        sa.Column("unanswered", sa.Integer(), nullable=False),
        sa.Column("failed", sa.Integer(), nullable=False),
        sa.Column("failed_input_tokens", sa.BigInteger(), nullable=False),
        sa.Column("late", ARRAY(sa.Integer()), nullable=False),
    )
    op.create_index("ix_custom_model_minute_minute", "custom_model_minute", ["minute"])
    op.create_table(
        "custom_deployment_replicas",
        sa.Column(
            "deployment_id",
            UUID(as_uuid=True),
            sa.ForeignKey("custom_model_deployment.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ready", JSONB(), nullable=False),
    )
    op.create_table(
        "custom_model_capacity",
        sa.Column("model", sa.String(256), primary_key=True),
        sa.Column("rpm", sa.BigInteger(), nullable=True),
        sa.Column("input_tpm", sa.BigInteger(), nullable=True),
        sa.Column("output_tpm", sa.BigInteger(), nullable=True),
        sa.Column("first_token", sa.Integer(), nullable=False),
        sa.Column("basis", JSONB(), nullable=True),
        sa.Column("deployment_id", UUID(as_uuid=True), nullable=True),
        sa.Column("updated_by", sa.String(256), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade():
    op.drop_table("custom_model_capacity")
    op.drop_table("custom_deployment_replicas")
    op.drop_table("custom_model_minute")
