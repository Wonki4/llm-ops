"""llm-d release table, router columns and seeded releases.

New table custom_llmd_release (chart source, feature set name, EPP/Envoy/sidecar images,
sidecar args, default and archived flags) with three seeded rows:
- env-<chart version>: what the portal settings (APP_LLMD_*) pointed at until now
- v1.0.0 and v1.1.0: the router-v1 releases; v1.1.0 is the default

New nullable columns:
- custom_serving_recipe.router                 jsonb
- custom_model_deployment.router               jsonb
- custom_model_deployment.llmd_release_id      uuid FK RESTRICT
- custom_model_deployment.llmd_image_tags      jsonb
- custom_model_deployment.router_cutover_pending boolean not null default false
- custom_llmd_stack.llmd_release_id            uuid FK RESTRICT
- custom_recipe_validation.llmd_release_id     uuid FK RESTRICT

Migrations never import app code, so the defaults below are copies of app/config.py and of
the sidecar default args of the feature sets in app/services/llmd_features.
"""

import os
import uuid
from collections.abc import Mapping

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "073_llmd_releases"
down_revision = "072_deployment_litellm_wanted"
branch_labels = None
depends_on = None

# Copies of the app/config.py defaults.
_DEFAULTS = {
    "APP_LLMD_CHART_REPO": "oci://ghcr.io/llm-d/charts",
    "APP_LLMD_CHART_NAME": "llm-d-router-standalone",
    "APP_LLMD_CHART_VERSION": "v0.9.0",
    "APP_LLMD_EPP_IMAGE_REGISTRY": "ghcr.io",
    "APP_LLMD_EPP_IMAGE_REPOSITORY": "llm-d/llm-d-router-endpoint-picker",
    "APP_LLMD_EPP_IMAGE_TAG": "v0.9.0",
    "APP_LLMD_SIDECAR_IMAGE_REGISTRY": "ghcr.io",
    "APP_LLMD_SIDECAR_IMAGE_REPOSITORY": "llm-d/llm-d-router-disagg-sidecar",
    "APP_LLMD_SIDECAR_IMAGE_TAG": "main",
}

# pd_serving.SIDECAR_ARGS as it is today; the env release keeps it as is.
_ENV_SIDECAR_ARGS = ["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-proxy=false"]
# Default sidecar args of the router-v1 feature set.
_V1_SIDECAR_ARGS = ["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-serving=false"]

_ENVOY_REPOSITORY = "docker.io/envoyproxy/envoy"


def _setting(env: Mapping[str, str], key: str) -> str:
    value = (env.get(key) or "").strip()
    return value or _DEFAULTS[key]


def _feature_set_for(chart_version: str) -> str:
    """router-v0.9 for chart versions below 1.0, router-v1 otherwise."""
    try:
        major = int(chart_version.lstrip("vV").split(".")[0])
    except ValueError:
        return "router-v1"
    return "router-v0.9" if major < 1 else "router-v1"


def seed_rows(env: Mapping[str, str]) -> list[dict]:
    chart_repo = _setting(env, "APP_LLMD_CHART_REPO")
    chart_name = _setting(env, "APP_LLMD_CHART_NAME")
    chart_version = _setting(env, "APP_LLMD_CHART_VERSION")
    epp_registry = _setting(env, "APP_LLMD_EPP_IMAGE_REGISTRY")
    epp_repository = _setting(env, "APP_LLMD_EPP_IMAGE_REPOSITORY")
    sidecar_repository = (
        f"{_setting(env, 'APP_LLMD_SIDECAR_IMAGE_REGISTRY')}/{_setting(env, 'APP_LLMD_SIDECAR_IMAGE_REPOSITORY')}"
    )

    def row(**kw) -> dict:
        return {
            "chart_repo": chart_repo,
            "chart_name": chart_name,
            "epp_registry": epp_registry,
            "epp_repository": epp_repository,
            "envoy_repository": _ENVOY_REPOSITORY,
            "sidecar_repository": sidecar_repository,
            "archived": False,
            "description": None,
            "created_by": "migration",
            "updated_by": "migration",
            **kw,
        }

    return [
        row(
            name=f"env-{chart_version}",
            chart_version=chart_version,
            feature_set=_feature_set_for(chart_version),
            epp_tag=_setting(env, "APP_LLMD_EPP_IMAGE_TAG"),
            envoy_tag="distroless-v1.33.2",
            sidecar_tag=_setting(env, "APP_LLMD_SIDECAR_IMAGE_TAG"),
            sidecar_args=list(_ENV_SIDECAR_ARGS),
            is_default=False,
            description="Created from the portal's APP_LLMD_* settings at upgrade time",
        ),
        row(
            name="v1.0.0",
            chart_version="v1.0.0",
            feature_set="router-v1",
            epp_tag="v1.0.0",
            envoy_tag="distroless-v1.33.2",
            sidecar_tag="v1.0.0",
            sidecar_args=list(_V1_SIDECAR_ARGS),
            is_default=False,
        ),
        row(
            name="v1.1.0",
            chart_version="v1.1.0",
            feature_set="router-v1",
            epp_tag="v1.1.0",
            envoy_tag="distroless-v1.40.2",
            sidecar_tag="v1.1.0",
            sidecar_args=list(_V1_SIDECAR_ARGS),
            is_default=True,
        ),
    ]


def _release_fk(table: str, index: bool) -> None:
    op.add_column(
        table,
        sa.Column(
            "llmd_release_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("custom_llmd_release.id", ondelete="RESTRICT"),
            nullable=True,
        ),
    )
    if index:
        op.create_index(f"ix_{table}_llmd_release_id", table, ["llmd_release_id"])


def upgrade():
    release = op.create_table(
        "custom_llmd_release",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(128), nullable=False, unique=True),
        sa.Column("chart_repo", sa.String(512), nullable=False),
        sa.Column("chart_name", sa.String(256), nullable=False),
        sa.Column("chart_version", sa.String(128), nullable=False),
        sa.Column("feature_set", sa.String(64), nullable=False),
        sa.Column("epp_registry", sa.String(256), nullable=False),
        sa.Column("epp_repository", sa.String(256), nullable=False),
        sa.Column("epp_tag", sa.String(128), nullable=False),
        sa.Column("envoy_repository", sa.String(512), nullable=True),
        sa.Column("envoy_tag", sa.String(128), nullable=True),
        sa.Column("sidecar_repository", sa.String(512), nullable=False),
        sa.Column("sidecar_tag", sa.String(128), nullable=False),
        sa.Column("sidecar_args", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("archived", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(128), nullable=True),
        sa.Column("updated_by", sa.String(128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "uq_llmd_release_default",
        "custom_llmd_release",
        ["is_default"],
        unique=True,
        postgresql_where=sa.text("is_default"),
    )

    op.bulk_insert(release, [{"id": uuid.uuid4(), **r} for r in seed_rows(os.environ)])

    op.add_column("custom_serving_recipe", sa.Column("router", postgresql.JSONB(), nullable=True))
    op.add_column("custom_model_deployment", sa.Column("router", postgresql.JSONB(), nullable=True))
    _release_fk("custom_model_deployment", index=True)
    op.add_column("custom_model_deployment", sa.Column("llmd_image_tags", postgresql.JSONB(), nullable=True))
    op.add_column(
        "custom_model_deployment",
        sa.Column("router_cutover_pending", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    _release_fk("custom_llmd_stack", index=True)
    _release_fk("custom_recipe_validation", index=False)


def downgrade():
    op.drop_column("custom_recipe_validation", "llmd_release_id")
    op.drop_index("ix_custom_llmd_stack_llmd_release_id", table_name="custom_llmd_stack")
    op.drop_column("custom_llmd_stack", "llmd_release_id")
    op.drop_column("custom_model_deployment", "router_cutover_pending")
    op.drop_column("custom_model_deployment", "llmd_image_tags")
    op.drop_index("ix_custom_model_deployment_llmd_release_id", table_name="custom_model_deployment")
    op.drop_column("custom_model_deployment", "llmd_release_id")
    op.drop_column("custom_model_deployment", "router")
    op.drop_column("custom_serving_recipe", "router")
    op.drop_index("uq_llmd_release_default", table_name="custom_llmd_release")
    op.drop_table("custom_llmd_release")
