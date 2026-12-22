"""Per-model RPM and TPM limits for users, team members, keys and teams.

custom_model_rate_limit: one row per model, scope and subject. A row whose subject
columns are all empty strings is the default for its scope. The inference gateway
enforces these limits, LiteLLM does not know them.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "076_model_rate_limits"
down_revision = "075_merge_prices_and_llmd"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "custom_model_rate_limit",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("model", sa.String(256), nullable=False),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("team_id", sa.String(256), nullable=False, server_default=""),
        sa.Column("user_id", sa.String(256), nullable=False, server_default=""),
        sa.Column("key_hash", sa.String(64), nullable=False, server_default=""),
        sa.Column("rpm", sa.BigInteger(), nullable=True),
        sa.Column("tpm", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.String(256), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "model", "scope", "team_id", "user_id", "key_hash", name="uq_custom_model_rate_limit_subject"
        ),
    )


def downgrade():
    op.drop_table("custom_model_rate_limit")
