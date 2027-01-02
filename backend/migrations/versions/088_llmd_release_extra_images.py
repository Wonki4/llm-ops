"""Images an llm-d release holds besides the EPP, Envoy and sidecar ones, by the slot its feature set declares."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "088_llmd_release_extra_images"
down_revision = "087_prometheus_label_names"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "custom_llmd_release",
        sa.Column("extra_images", postgresql.JSONB(), nullable=False, server_default="{}"),
    )


def downgrade():
    op.drop_column("custom_llmd_release", "extra_images")
