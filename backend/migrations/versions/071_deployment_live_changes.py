"""Engine changes made to a Deployment in the cluster, outside the portal.

custom_model_deployment:
- live_changes  jsonb null — what the reconciler last found: ``{basis, live_hash,
                detected_at, pools: {pool: difference}}``. ``basis`` says whether the
                live container was compared with the record of what the portal applied
                or, for a Deployment from before that record, with the current rendering.
                Null when the cluster matches the portal.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "071_deployment_live_changes"
down_revision = "070_model_metadata"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("custom_model_deployment", sa.Column("live_changes", postgresql.JSONB(), nullable=True))


def downgrade():
    op.drop_column("custom_model_deployment", "live_changes")
