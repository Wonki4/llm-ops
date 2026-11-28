"""Deployments created before the short object names keep their original ones.

custom_model_deployment:
- legacy_names  boolean not null default false — the K8s objects are named
                ``<model>-deployment`` / ``-service`` / ``-ingress`` (P/D:
                ``<model>-<role>-deployment`` / ``-service``) instead of
                ``-dep`` / ``-svc`` / ``-ing``. The reconciler sets it when it
                finds a deployment only under those names.
"""

import sqlalchemy as sa
from alembic import op

revision = "069_deployment_legacy_names"
down_revision = "068_model_latency_cache"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "custom_model_deployment",
        sa.Column("legacy_names", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade():
    op.drop_column("custom_model_deployment", "legacy_names")
