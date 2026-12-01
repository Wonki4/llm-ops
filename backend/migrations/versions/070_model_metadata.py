"""Keep model metadata results so the metadata Job does not run on every recipe view.

custom_model_metadata:
- key         digest of what the read depends on (model, revision, cluster,
              namespace, storage, image, hub settings); not where the Job ran
- model       the model path or repository, for whoever reads the table
- payload     the reader's result, or its failure
- fetched_at  when the Job finished; a failure is retried after 30 minutes and
              a hub revision that is not a commit is resolved again after a day
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "070_model_metadata"
down_revision = "069_deployment_legacy_names"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "custom_model_metadata",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade():
    op.drop_table("custom_model_metadata")
