"""The access groups that a deployment's LiteLLM entry had, while the deployment has no entry."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "080_litellm_access_groups"
down_revision = "079_model_capacity"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("custom_model_deployment", sa.Column("litellm_access_groups", JSONB(), nullable=True))


def downgrade():
    op.drop_column("custom_model_deployment", "litellm_access_groups")
