"""What the metrics of a cluster's engines call the namespace and the pod, where it is not namespace and pod."""

import sqlalchemy as sa
from alembic import op

revision = "087_prometheus_label_names"
down_revision = "086_board_usage"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("custom_k8s_cluster", sa.Column("prometheus_namespace_label", sa.String(128)))
    op.add_column("custom_k8s_cluster", sa.Column("prometheus_pod_label", sa.String(128)))


def downgrade():
    op.drop_column("custom_k8s_cluster", "prometheus_pod_label")
    op.drop_column("custom_k8s_cluster", "prometheus_namespace_label")
