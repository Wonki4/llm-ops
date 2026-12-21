import uuid
from datetime import datetime

from sqlalchemy import DateTime, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import CustomBase


class CustomServingRecipe(CustomBase):
    """A named, reusable vLLM/SGLang serving configuration.

    Captures the reusable subset of a model deployment's serving spec (model
    weights, image, compute, engine flags, env, placement hints) minus the
    per-instance fields (name, namespace, cluster, ingress, replicas). Applied by
    launching a deployment from it via the Deploy dialog.
    """

    __tablename__ = "custom_serving_recipe"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(256), nullable=False, unique=True, index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    hf_repo_id: Mapped[str | None] = mapped_column(String(256))
    model_path: Mapped[str] = mapped_column(String(512), nullable=False)
    image: Mapped[str] = mapped_column(String(512), nullable=False)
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
    vllm_extra_args: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    engine: Mapped[str] = mapped_column(String(16), nullable=False, default="vllm", server_default="vllm")
    engine_args: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # {"readiness": {...}, "liveness": {...}}; None = portal defaults (see serving_probes).
    probes: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # GPU type profile *name*; resolved per cluster at deploy time (see gpu_profiles).
    gpu_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 'aggregated' (one pool) or 'pd' (prefill + decode pools behind an llm-d router).
    serving_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="aggregated", server_default="aggregated"
    )
    aggregated_router: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    pd_config: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # {"shm_size_gi", "host_ipc", "privileged", "extra_resources"} (see pd_serving.Runtime)
    runtime: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    env: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Router features the recipe turns on: {"features": {...}, "advanced": ...}. NULL = not set yet.
    router: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
