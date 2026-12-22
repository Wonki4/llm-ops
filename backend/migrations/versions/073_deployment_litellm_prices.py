"""The prices a deployment is registered in LiteLLM with.

custom_model_deployment:
- litellm_prices  jsonb null — USD per token: input_cost_per_token, output_cost_per_token and
                  cache_read_input_token_cost. Every registration of the deployment sends them as
                  model_info, so registering again (after an edit, or from the portal) keeps them.
                  Null for existing rows: they register without prices of their own, as before.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "073_deployment_litellm_prices"
down_revision = "072_deployment_litellm_wanted"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("custom_model_deployment", sa.Column("litellm_prices", postgresql.JSONB(), nullable=True))


def downgrade():
    op.drop_column("custom_model_deployment", "litellm_prices")
