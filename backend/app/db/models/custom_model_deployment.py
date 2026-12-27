import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import CustomBase


class CustomModelDeployment(CustomBase):
    """Admin-managed K8s LLM deployment metadata.

    One row drives one Deployment + Service + Ingress in the configured
    namespace. The worker reconciles K8s state into `status`/`ready_replicas`.
    Registration with LiteLLM is a person's decision (`litellm_wanted`): once
    Ready, the worker registers a requested deployment via /model/new and
    stores the resulting `litellm_model_id`.
    """

    __tablename__ = "custom_model_deployment"
    # The database sets updated_at on every UPDATE. Read it back with the UPDATE: an async session
    # cannot lazy-load it afterwards, and a row changed and then serialized would raise.
    __mapper_args__ = {"eager_defaults": True}

    validation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("custom_recipe_validation.id", ondelete="RESTRICT"), index=True
    )
    validation_attempt_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("custom_validation_attempt.id", ondelete="RESTRICT")
    )
    validation_state: Mapped[str | None] = mapped_column(String(16))  # candidate / retired / published

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    model_name: Mapped[str] = mapped_column(String(256), nullable=False, unique=True, index=True)
    # Name in LiteLLM (/model/new model_name) and the catalog; null = model_name.
    # Not unique: LiteLLM load-balances deployments that share a name.
    litellm_model_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    litellm_api_base: Mapped[str | None] = mapped_column(Text, nullable=True)
    # USD per token LiteLLM bills this deployment at, by the names of its litellm_params
    # (input_cost_per_token, ...), sent with every registration. While there is an entry, the
    # prices of the entry count, and they are read into this before it is replaced or removed.
    # Null: no prices of its own.
    litellm_prices: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # The access groups of the entry that was removed, for the next one. Null while there is an
    # entry: then only LiteLLM knows them.
    litellm_access_groups: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    namespace: Mapped[str] = mapped_column(String(128), nullable=False, default="default", server_default="default")
    # Which registered K8s cluster this deployment runs on. Null = portal default
    # (mounted kubeconfig). RESTRICT: a cluster can't be deleted while in use.
    cluster_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("custom_k8s_cluster.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    # Recipe this deployment was launched from, or that was captured from it.
    # Informational only: manifests render from the columns below. SET NULL so
    # deleting a recipe never blocks or touches a running deployment.
    recipe_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("custom_serving_recipe.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    image: Mapped[str] = mapped_column(String(512), nullable=False)
    replicas: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    gpu_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    gpu_resource_key: Mapped[str] = mapped_column(
        String(128), nullable=False, default="nvidia.com/gpu", server_default="nvidia.com/gpu"
    )
    cpu_request: Mapped[str | None] = mapped_column(String(32), nullable=True)
    cpu_limit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    memory_request: Mapped[str | None] = mapped_column(String(32), nullable=True)
    memory_limit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    node_selector: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    tolerations: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # Deprecated: unread since migration 052 (see storages); dropped in a follow-up release.
    pvc_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    pvc_mount_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # [{"storage_id", "mount_path", "read_only"}]; deployments also carry
    # "volume_name" + "resolved" (the binding snapshot). See services/storage_mounts.
    storages: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default="[]")
    model_path: Mapped[str] = mapped_column(String(512), nullable=False)
    vllm_extra_args: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    engine: Mapped[str] = mapped_column(String(16), nullable=False, default="vllm", server_default="vllm")
    engine_args: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    probes: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    gpu_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    serving_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="aggregated", server_default="aggregated"
    )
    pd_config: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    runtime: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # The portal's common pod label / annotation rules ({key: value template}) as of
    # the last create / re-apply; null = none. See services/common_labels.
    common_labels: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    common_annotations: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # P/D only: {"prefill": {desired, ready, available, status, message}, "decode": {...}}
    pd_status: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # P/D only: the llm-d router stack that fronts both pools; created with the
    # deployment (router_stack_created) or linked to an existing one.
    router_stack_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("custom_llmd_stack.id", ondelete="SET NULL"), nullable=True
    )
    router_apply_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    router_stack_created: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    env: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    ingress_host: Mapped[str] = mapped_column(String(256), nullable=False)
    ingress_path: Mapped[str] = mapped_column(String(256), nullable=False, default="/", server_default="/")
    ingress_class: Mapped[str] = mapped_column(
        String(64), nullable=False, default="nginx", server_default="nginx"
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="Pending", server_default="Pending")
    status_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    ready_replicas: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    service_cluster_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    litellm_model_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # A person asked for this deployment to be registered in LiteLLM. It only matters while
    # litellm_model_id is null: the reconciler registers a Ready deployment that has the request.
    litellm_wanted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    # Router features in effect, the llm-d release used and the image tags actually applied.
    router: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    llmd_release_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("custom_llmd_release.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    llmd_image_tags: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # A router is wanted but not yet applied; an admin's save or button starts the cutover.
    router_cutover_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # True: the K8s objects predate the short -dep/-svc/-ing suffixes and keep
    # their original names. Set by the reconciler when it finds them.
    legacy_names: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    # Engine image and argument changes made in the cluster outside the portal, as the
    # reconciler last found them (services/live_changes.detect plus detected_at); null = none.
    live_changes: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
