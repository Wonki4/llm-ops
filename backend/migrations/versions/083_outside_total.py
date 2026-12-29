"""Models outside the total of all models, and the personal keys whose TPM and RPM only the gateway counts."""

import sqlalchemy as sa
from alembic import op

revision = "083_outside_total"
down_revision = "082_personal_budgets"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "custom_model_budget", sa.Column("outside_total", sa.Boolean(), server_default=sa.false(), nullable=False)
    )
    op.create_table(
        "custom_personal_key_rate",
        sa.Column("key_hash", sa.String(64), primary_key=True),
        sa.Column("tpm", sa.BigInteger(), nullable=True),
        sa.Column("rpm", sa.BigInteger(), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade():
    op.drop_table("custom_personal_key_rate")
    op.drop_column("custom_model_budget", "outside_total")
