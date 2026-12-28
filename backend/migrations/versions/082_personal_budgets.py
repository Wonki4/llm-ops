"""More budget for one person until a period ends, and the requests of people for more."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "082_personal_budgets"
down_revision = "081_input_rules"
branch_labels = None
depends_on = None

_REQUEST = "custom_personal_budget_request"


def upgrade():
    op.create_table(
        "custom_personal_budget_raise",
        sa.Column("user_id", sa.String(256), primary_key=True),
        sa.Column("model", sa.String(256), primary_key=True),
        sa.Column("nanos", sa.BigInteger(), nullable=False),
        sa.Column("period", sa.String(8), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(256), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_table(
        _REQUEST,
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", sa.String(256), nullable=False),
        sa.Column("nanos", sa.BigInteger(), nullable=False),
        sa.Column("period", sa.String(8), nullable=False),
        sa.Column("once", sa.Boolean(), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("approved_nanos", sa.BigInteger(), nullable=True),
        sa.Column("approved_once", sa.Boolean(), nullable=True),
        sa.Column("reviewed_by", sa.String(256), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
    )
    waiting = sa.text("status = 'pending'")
    op.create_index(f"uq_{_REQUEST}_waiting", _REQUEST, ["user_id"], unique=True, postgresql_where=waiting)
    op.create_index(f"ix_{_REQUEST}_user", _REQUEST, ["user_id", "created_at"])
    op.create_index(f"ix_{_REQUEST}_status", _REQUEST, ["status", "created_at"])


def downgrade():
    op.drop_table(_REQUEST)
    op.drop_table("custom_personal_budget_raise")
