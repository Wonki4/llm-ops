"""Admin-registered Kubernetes clusters.

Each row stores one cluster's connection config: a pasted kubeconfig (encrypted
at rest) plus the context to select within it. Other menus (deployments,
benchmarks) target a cluster later by its stable ``id``. The portal never returns
the kubeconfig to the client — only the non-secret ``api_server`` summary.
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import CustomBase


class CustomK8sCluster(CustomBase):
    __tablename__ = "custom_k8s_cluster"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    context: Mapped[str] = mapped_column(String(256), nullable=False)
    namespace: Mapped[str] = mapped_column(
        String(128), nullable=False, default="default", server_default="default"
    )
    argocd_namespace: Mapped[str] = mapped_column(
        String(128), nullable=False, default="argocd", server_default="argocd"
    )
    # llm-d ArgoCD placement: which cluster's ArgoCD manages this one (NULL =
    # itself) and the destination.server URL that ArgoCD knows this cluster by
    # (NULL = the in-cluster default). One-hop resolution; see services/clusters.
    argocd_host_cluster_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("custom_k8s_cluster.id", ondelete="SET NULL"),
        nullable=True,
    )
    argocd_dest_server: Mapped[str | None] = mapped_column(String(512), nullable=True)
    kubeconfig_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    api_server: Mapped[str | None] = mapped_column(String(512), nullable=True)
    prometheus_url: Mapped[str | None] = mapped_column(String(1024))
    prometheus_shared: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    prometheus_cluster_label: Mapped[str | None] = mapped_column(String(128))
    prometheus_cluster_value: Mapped[str | None] = mapped_column(String(256))
    # What the metrics of the engines call the namespace and the pod. NULL: namespace, pod.
    prometheus_namespace_label: Mapped[str | None] = mapped_column(String(128))
    prometheus_pod_label: Mapped[str | None] = mapped_column(String(128))
    prometheus_token_encrypted: Mapped[str | None] = mapped_column(Text)
    # Storage mounted read-only into benchmarks against a raw model_name (tokenizer
    # / weights), resolved for the job's namespace. Replaces default_nfs_* (052).
    bench_storage_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("custom_storage.id", ondelete="SET NULL"), nullable=True
    )
    bench_mount_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # Node label key that marks GPU kinds on this cluster (hand-managed; no GFD).
    gpu_label_key: Mapped[str] = mapped_column(
        String(128), nullable=False, default="gpu-type", server_default="gpu-type"
    )
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
