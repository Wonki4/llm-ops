"""Rules for the input that count its tokens on the model server."""

import sqlalchemy as sa
from alembic import op

revision = "084_count_input_tokens"
down_revision = "083_outside_total"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "custom_input_rule", sa.Column("count_on_server", sa.Boolean(), server_default=sa.false(), nullable=False)
    )


def downgrade():
    op.drop_column("custom_input_rule", "count_on_server")
