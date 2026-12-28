"""Which model answers a call to another one, by what its input is."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "081_input_rules"
down_revision = "080_litellm_access_groups"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "custom_input_rule",
        sa.Column("model", sa.String(256), primary_key=True),
        sa.Column("text_steps", JSONB(), nullable=False),
        sa.Column("media_steps", JSONB(), nullable=True),
        sa.Column("updated_by", sa.String(256), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade():
    op.drop_table("custom_input_rule")
