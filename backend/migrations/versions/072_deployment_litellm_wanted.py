"""Whether a person asked for a deployment's LiteLLM registration.

custom_model_deployment:
- litellm_wanted  boolean not null default false — the request. It only matters while
                  ``litellm_model_id`` is null: the reconciler registers a Ready deployment
                  that has the request and no entry.

Rows made before this column were registered by the worker as soon as they were Ready, so
every row except a validation candidate or a retired recipe run is marked as requested. A
row that is not Ready yet then registers when it gets there, as it would have.
"""

import sqlalchemy as sa
from alembic import op

revision = "072_deployment_litellm_wanted"
down_revision = "071_deployment_live_changes"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "custom_model_deployment",
        sa.Column("litellm_wanted", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    # NOT IN alone skips rows whose validation_state is NULL, which is nearly all of them.
    op.execute(
        "UPDATE custom_model_deployment SET litellm_wanted = true "
        "WHERE validation_state IS NULL OR validation_state NOT IN ('candidate', 'retired')"
    )


def downgrade():
    op.drop_column("custom_model_deployment", "litellm_wanted")
