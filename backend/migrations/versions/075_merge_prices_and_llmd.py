"""Join the two branches that both started at 072. No table changes.

073_deployment_litellm_prices and 073_llmd_releases (followed by 074_llmd_router_backfill) were
added on the same parent, so ``alembic upgrade head`` had two heads to choose from and failed.
A database that already has one of the branches gets the other one on its way here.
"""

revision = "075_merge_prices_and_llmd"
down_revision = ("073_deployment_litellm_prices", "074_llmd_router_backfill")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
