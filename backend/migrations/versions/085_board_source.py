"""What the worker last read of each cluster and of LiteLLM, for the model board."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "085_board_source"
down_revision = "084_count_input_tokens"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "custom_board_source",
        sa.Column("source", sa.String(64), primary_key=True),
        sa.Column("tried_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True)),
        sa.Column("error", sa.String(128)),
        sa.Column("data", JSONB()),
    )


def downgrade():
    op.drop_table("custom_board_source")
