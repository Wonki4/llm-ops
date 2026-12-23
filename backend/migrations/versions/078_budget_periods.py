"""Budgets of a day, a week, a number of days or hours, and what was spent per day and per hour.

Budgets that exist stay monthly.
"""

import sqlalchemy as sa
from alembic import op

revision = "078_budget_periods"
down_revision = "077_model_budgets"
branch_labels = None
depends_on = None

_TABLES = ("custom_model_spend_day", "custom_model_spend_hour")


def upgrade():
    op.add_column("custom_model_budget", sa.Column("period", sa.String(8), nullable=False, server_default="1mo"))
    op.add_column("custom_model_budget", sa.Column("since", sa.Date(), nullable=True))
    for name in _TABLES:
        op.create_table(
            name,
            sa.Column("key_hash", sa.String(64), primary_key=True),
            sa.Column("start", sa.DateTime(timezone=True), primary_key=True),
            sa.Column("user_id", sa.String(256), primary_key=True),
            sa.Column("team_id", sa.String(256), primary_key=True),
            sa.Column("model", sa.String(256), primary_key=True),
            sa.Column("nanos", sa.BigInteger(), nullable=False),
        )
        # Room for the next minute's amount beside the last one, without touching the indexes.
        op.execute(f"ALTER TABLE {name} SET (fillfactor = 80)")
        op.create_index(f"ix_{name}_user", name, ["user_id", "start"], postgresql_where=sa.text("team_id = ''"))
        op.create_index(
            f"ix_{name}_team", name, ["team_id", "start", "user_id"], postgresql_where=sa.text("team_id <> ''")
        )
        op.create_index(f"ix_{name}_start", name, ["start"])


def downgrade():
    for name in _TABLES:
        op.drop_table(name)
    op.drop_column("custom_model_budget", "since")
    op.drop_column("custom_model_budget", "period")
