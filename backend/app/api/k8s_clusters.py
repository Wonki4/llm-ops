"""Admin endpoints for registering Kubernetes clusters (multi-cluster settings).

Stores cluster connection configs (kubeconfig + context). The kubeconfig is
encrypted at rest and never returned to the client — list/get responses are
masked and expose only a non-secret summary (parsed api_server). Targeting (which
cluster a deployment/benchmark runs on) is handled later in each menu via the
cluster ``id``.
"""

import asyncio
import base64
import logging
import ssl
import uuid
from contextlib import asynccontextmanager

import yaml
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, model_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import require_super_user
from app.clients.k8s import probe_cluster
from app.config import settings
from app.db.models.custom_k8s_cluster import CustomK8sCluster
from app.db.models.custom_user import CustomUser
from app.db.session import get_db
from app.services import crypto
from app.services.cluster_prometheus import (
    PrometheusConfigError,
    PrometheusFields,
    apply_prometheus_fields,
    invalidate_latency_routes,
    lock_prometheus_settings,
    proposed_connection,
)
from app.services.clusters import k8s_for_cluster
from app.services.oidc_kubeconfig import OidcKubeconfigError, oidc_provider_config
from app.services.serving_labels import probe_prometheus
from app.services.storage_store import load_storages

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin/k8s-clusters", tags=["k8s-clusters"])


_CLUSTER_WRITE_TIMEOUT_SECONDS = 10
_SAVED_PROBE_TIMEOUT_SECONDS = 40

_LEGACY_NFS = ("default_nfs_server", "default_nfs_path", "default_nfs_mount_path")


class CreateClusterRequest(PrometheusFields):
    name: str
    context: str
    namespace: str = "default"
    argocd_namespace: str = "argocd"
    kubeconfig: str
    oidc_ca_pem: str | None = None
    description: str | None = None
    is_default: bool = False
    bench_storage_id: str | None = None
    bench_mount_path: str | None = None
    argocd_host_cluster_id: str | None = None
    argocd_dest_server: str | None = None
    gpu_label_key: str | None = None  # None → 'gpu-type'

    @model_validator(mode="before")
    @classmethod
    def _no_legacy_nfs(cls, data):
        if isinstance(data, dict) and any(data.get(k) is not None for k in _LEGACY_NFS):
            raise ValueError("default_nfs_* were replaced by bench_storage_id + bench_mount_path")
        return data


class UpdateClusterRequest(PrometheusFields):
    name: str | None = None
    context: str | None = None
    namespace: str | None = None
    argocd_namespace: str | None = None
    kubeconfig: str | None = None  # omitted/empty = keep existing
    oidc_ca_pem: str | None = None
    description: str | None = None
    is_default: bool | None = None
    bench_storage_id: str | None = None
    bench_mount_path: str | None = None
    argocd_host_cluster_id: str | None = None
    argocd_dest_server: str | None = None
    gpu_label_key: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _no_legacy_nfs(cls, data):
        if isinstance(data, dict) and any(data.get(k) is not None for k in _LEGACY_NFS):
            raise ValueError("default_nfs_* were replaced by bench_storage_id + bench_mount_path")
        return data


class PrometheusTestRequest(PrometheusFields):
    cluster_id: uuid.UUID | None = None


class TestClusterRequest(BaseModel):
    kubeconfig: str
    context: str
    oidc_ca_pem: str | None = None


def _parse_kubeconfig(raw: str, context: str, oidc_ca_pem: str | None = None) -> tuple[dict, str | None]:
    """Validate a pasted kubeconfig and resolve the api server for `context`.

    Returns (parsed_dict, api_server). Raises HTTPException(400) on invalid YAML
    or a context that isn't present in the file.
    """
    try:
        parsed = yaml.safe_load(raw)
    except yaml.YAMLError as e:
        raise HTTPException(status_code=400, detail=f"Invalid kubeconfig YAML: {e}")
    if not isinstance(parsed, dict) or "contexts" not in parsed:
        raise HTTPException(status_code=400, detail="Not a valid kubeconfig (no contexts)")

    ctx_entry = next(
        (c for c in parsed.get("contexts", []) if c.get("name") == context), None
    )
    if ctx_entry is None:
        available = ", ".join(c.get("name", "?") for c in parsed.get("contexts", []))
        raise HTTPException(
            status_code=400,
            detail=f"Context '{context}' not found in kubeconfig. Available: {available or 'none'}",
        )
    cluster_name = (ctx_entry.get("context") or {}).get("cluster")
    cluster_entry = next(
        (c for c in parsed.get("clusters", []) if c.get("name") == cluster_name), None
    )
    api_server = (cluster_entry or {}).get("cluster", {}).get("server")
    try:
        fields = oidc_provider_config(parsed, context)
    except OidcKubeconfigError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if oidc_ca_pem:
        if fields is None:
            raise HTTPException(status_code=400, detail="OIDC CA certificate requires an OIDC kubeconfig user")
        try:
            ssl.create_default_context(cadata=oidc_ca_pem)
        except (ValueError, ssl.SSLError) as e:
            raise HTTPException(status_code=400, detail="Invalid OIDC CA certificate PEM") from e
        fields["idp-certificate-authority-data"] = base64.b64encode(oidc_ca_pem.encode()).decode("ascii")
        fields.pop("idp-certificate-authority", None)
    return parsed, api_server


async def _validate_argocd_host(
    db: AsyncSession, host_raw: str | None, own_id: uuid.UUID | None
) -> uuid.UUID | None:
    """Resolve/validate an argocd_host_cluster_id form value ('' clears)."""
    if not host_raw:
        return None
    try:
        host_id = uuid.UUID(host_raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="argocd_host_cluster_id must be a cluster id")
    if own_id and host_id == own_id:
        raise HTTPException(
            status_code=400,
            detail="argocd_host_cluster_id cannot be the cluster itself — leave it empty for self-managed",
        )
    row = (
        await db.execute(select(CustomK8sCluster).where(CustomK8sCluster.id == host_id))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=400, detail="argocd_host_cluster_id does not match a registered cluster")
    return host_id


def _bench_storage_uuid(raw: str | None) -> uuid.UUID | None:
    """Form value → storage id; '' / None = none. Malformed ids are a 400, not a 500."""
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"unknown storage: {raw}")


async def _check_bench_storage(db: AsyncSession, storage_id: uuid.UUID | None, mount_path: str | None) -> None:
    if bool(storage_id) != bool(mount_path):
        raise HTTPException(status_code=400, detail="bench_storage_id and bench_mount_path must be set together")
    if storage_id is None:
        return
    if not mount_path.startswith("/"):
        raise HTTPException(status_code=400, detail="bench_mount_path must be an absolute path")
    if not await load_storages(db, [str(storage_id)]):
        raise HTTPException(status_code=400, detail=f"unknown storage: {storage_id}")


def _serialize(c: CustomK8sCluster) -> dict:
    """Masked representation — never includes the kubeconfig."""
    return {
        "id": str(c.id),
        "name": c.name,
        "context": c.context,
        "namespace": c.namespace,
        "argocd_namespace": c.argocd_namespace,
        "argocd_host_cluster_id": (
            str(c.argocd_host_cluster_id) if c.argocd_host_cluster_id else None
        ),
        "argocd_dest_server": c.argocd_dest_server,
        "api_server": c.api_server,
        "is_default": c.is_default,
        "description": c.description,
        "bench_storage_id": str(c.bench_storage_id) if c.bench_storage_id else None,
        "bench_mount_path": c.bench_mount_path,
        "gpu_label_key": getattr(c, "gpu_label_key", None) or "gpu-type",
        "prometheus_url": getattr(c, "prometheus_url", None),
        "prometheus_shared": bool(getattr(c, "prometheus_shared", False)),
        "prometheus_cluster_label": getattr(c, "prometheus_cluster_label", None),
        "prometheus_cluster_value": getattr(c, "prometheus_cluster_value", None),
        "prometheus_namespace_label": getattr(c, "prometheus_namespace_label", None),
        "prometheus_pod_label": getattr(c, "prometheus_pod_label", None),
        "prometheus_has_token": bool(getattr(c, "prometheus_token_encrypted", None)),
        "has_kubeconfig": bool(c.kubeconfig_encrypted),
        "created_by": c.created_by,
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "updated_at": c.updated_at.isoformat() if c.updated_at else None,
    }


async def _unset_other_defaults(db: AsyncSession, keep_id: uuid.UUID | None) -> None:
    stmt = update(CustomK8sCluster).values(is_default=False)
    if keep_id is not None:
        stmt = stmt.where(CustomK8sCluster.id != keep_id)
    await db.execute(stmt)


@router.get("")
async def list_clusters(
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    result = await db.execute(
        select(CustomK8sCluster).order_by(
            CustomK8sCluster.is_default.desc(), CustomK8sCluster.created_at.desc()
        )
    )
    return {
        "clusters": [_serialize(c) for c in result.scalars().all()],
        # Deploys to the portal's own cluster (no cluster_id) that name no namespace land here.
        "default_namespace": settings.k8s_default_namespace,
    }


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_cluster(
    body: CreateClusterRequest,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    existing = await db.execute(
        select(CustomK8sCluster).where(CustomK8sCluster.name == body.name)
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail=f"Cluster '{body.name}' already exists")

    bench_storage_id = _bench_storage_uuid(body.bench_storage_id)
    bench_mount_path = body.bench_mount_path or None
    await _check_bench_storage(db, bench_storage_id, bench_mount_path)

    parsed, api_server = _parse_kubeconfig(body.kubeconfig, body.context, body.oidc_ca_pem)

    argocd_host = await _validate_argocd_host(db, body.argocd_host_cluster_id, None)

    cluster = CustomK8sCluster(
        id=uuid.uuid4(),
        name=body.name,
        context=body.context,
        namespace=body.namespace,
        argocd_namespace=body.argocd_namespace or "argocd",
        kubeconfig_encrypted=crypto.encrypt(
            yaml.safe_dump(parsed, sort_keys=False) if body.oidc_ca_pem else body.kubeconfig
        ),
        api_server=api_server,
        is_default=body.is_default,
        description=body.description,
        bench_storage_id=bench_storage_id,
        bench_mount_path=bench_mount_path,
        argocd_host_cluster_id=argocd_host,
        argocd_dest_server=(body.argocd_dest_server or "").strip() or None,
        gpu_label_key=(body.gpu_label_key or "").strip() or "gpu-type",
        created_by=user.user_id,
        updated_by=user.user_id,
    )
    async with _cluster_write(db):
        if body.has_prometheus_changes:
            await lock_prometheus_settings(db)
            await apply_prometheus_fields(db, body, cluster)
        db.add(cluster)
        await db.flush()
        if body.is_default:
            await _unset_other_defaults(db, keep_id=cluster.id)
        await invalidate_latency_routes(db)
        await db.commit()
    await db.refresh(cluster)
    return _serialize(cluster)


@asynccontextmanager
async def _cluster_write(db: AsyncSession):
    """Bound lock waits, including the DELETE/UPDATE flush at commit."""
    try:
        async with asyncio.timeout(_CLUSTER_WRITE_TIMEOUT_SECONDS):
            yield
    except PrometheusConfigError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except TimeoutError as e:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Cluster update/delete timed out waiting for the database. "
            "Another credential refresh or edit may be in progress; retry shortly",
        ) from e


@router.put("/{cluster_id}")
async def update_cluster(
    cluster_id: str,
    body: UpdateClusterRequest,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    async with _cluster_write(db):
        if body.has_prometheus_changes:
            await lock_prometheus_settings(db)
        result = await db.execute(
            select(CustomK8sCluster).where(CustomK8sCluster.id == uuid.UUID(cluster_id)).with_for_update()
        )
        cluster = result.scalar_one_or_none()
        if not cluster:
            raise HTTPException(status_code=404, detail="Cluster not found")

        if body.name is not None:
            cluster.name = body.name
        if body.namespace is not None:
            cluster.namespace = body.namespace
        if body.argocd_namespace is not None:
            cluster.argocd_namespace = body.argocd_namespace
        if body.description is not None:
            cluster.description = body.description
        if body.context is not None:
            cluster.context = body.context
        if body.gpu_label_key is not None:
            cluster.gpu_label_key = body.gpu_label_key.strip() or "gpu-type"
        bench_storage_id = (
            cluster.bench_storage_id if body.bench_storage_id is None else _bench_storage_uuid(body.bench_storage_id)
        )
        bench_mount_path = (
            cluster.bench_mount_path if body.bench_mount_path is None else (body.bench_mount_path or None)
        )
        await _check_bench_storage(db, bench_storage_id, bench_mount_path)
        cluster.bench_storage_id = bench_storage_id
        cluster.bench_mount_path = bench_mount_path

        # Re-validate + re-parse api_server when kubeconfig or context changes.
        new_kubeconfig = body.kubeconfig if (body.kubeconfig or "").strip() else None
        if new_kubeconfig is not None or body.context is not None or body.oidc_ca_pem:
            raw = new_kubeconfig if new_kubeconfig is not None else crypto.decrypt(
                cluster.kubeconfig_encrypted
            )
            parsed, api_server = _parse_kubeconfig(raw, cluster.context, body.oidc_ca_pem)
            cluster.api_server = api_server
            if new_kubeconfig is not None or body.oidc_ca_pem:
                cluster.kubeconfig_encrypted = crypto.encrypt(
                    yaml.safe_dump(parsed, sort_keys=False) if body.oidc_ca_pem else new_kubeconfig
                )

        if body.is_default is not None:
            cluster.is_default = body.is_default

        if body.argocd_host_cluster_id is not None:
            cluster.argocd_host_cluster_id = await _validate_argocd_host(
                db, body.argocd_host_cluster_id, cluster.id
            )
        if body.argocd_dest_server is not None:
            cluster.argocd_dest_server = body.argocd_dest_server.strip() or None

        if body.has_prometheus_changes:
            await apply_prometheus_fields(db, body, cluster)
        cluster.updated_by = user.user_id
        await db.flush()
        if body.is_default:
            await _unset_other_defaults(db, keep_id=cluster.id)
        await invalidate_latency_routes(db)
        await db.commit()
        await db.refresh(cluster)
        return _serialize(cluster)


@router.delete("/{cluster_id}")
async def delete_cluster(
    cluster_id: str,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    async with _cluster_write(db):
        result = await db.execute(
            select(CustomK8sCluster).where(CustomK8sCluster.id == uuid.UUID(cluster_id)).with_for_update()
        )
        cluster = result.scalar_one_or_none()
        if not cluster:
            raise HTTPException(status_code=404, detail="Cluster not found")
        await db.delete(cluster)
        try:
            await invalidate_latency_routes(db)
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise HTTPException(
                status_code=409,
                detail="Cluster is in use by a deployment or benchmark and cannot be deleted",
            )
        return {"ok": True}


@router.post("/test")
async def test_unsaved_cluster(
    body: TestClusterRequest,
    user: CustomUser = Depends(require_super_user),
) -> dict:
    """Test a kubeconfig+context before saving."""
    parsed, _ = _parse_kubeconfig(body.kubeconfig, body.context, body.oidc_ca_pem)
    return await _run_probe(parsed, body.context)


@router.post("/prometheus/test")
async def test_cluster_prometheus(
    body: PrometheusTestRequest,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    cluster = await db.get(CustomK8sCluster, body.cluster_id) if body.cluster_id else None
    if body.cluster_id and cluster is None:
        raise HTTPException(status_code=404, detail="Cluster not found")
    try:
        conn = await proposed_connection(db, body, cluster)
    except PrometheusConfigError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not conn:
        raise HTTPException(status_code=400, detail="Set the Prometheus query URL")
    return await probe_prometheus(conn)


@router.post("/{cluster_id}/test")
async def test_saved_cluster(
    cluster_id: str,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Test a stored cluster's connection."""
    stage = "reading the saved cluster from the database"
    try:
        async with asyncio.timeout(_SAVED_PROBE_TIMEOUT_SECONDS):
            result = await db.execute(
                select(CustomK8sCluster).where(CustomK8sCluster.id == uuid.UUID(cluster_id))
            )
            cluster = result.scalar_one_or_none()
            if not cluster:
                raise HTTPException(status_code=404, detail="Cluster not found")
            client = await k8s_for_cluster(db, cluster.id)
            stage = "probing the saved cluster"
            version = await client.probe()
            return {"ok": True, "server_version": version, "message": "Connected"}
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 — surface any connection error to the admin
        # A cancelled database statement leaves the request transaction unusable.
        await db.rollback()
        message = str(e) or (
            f"Cluster connection test timed out while {stage}"
            if isinstance(e, TimeoutError) else f"Cluster connection test failed ({type(e).__name__})"
        )
        logger.info("Cluster connection test failed: %s", message)
        return {"ok": False, "server_version": None, "message": message}


async def _run_probe(parsed: dict, context: str) -> dict:
    try:
        version = await probe_cluster(parsed, context)
        return {"ok": True, "server_version": version, "message": "Connected"}
    except Exception as e:  # noqa: BLE001 — surface any connection error to the admin
        logger.info("Cluster connection test failed: %s", e)
        return {"ok": False, "server_version": None, "message": str(e)}
