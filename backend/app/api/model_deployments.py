"""Admin endpoints for managing K8s-backed LLM deployments.

PR-A scope: create, list, get, delete. Status only reflects whatever the
worker has last synced — the worker is added in PR-B.
"""

import dataclasses
import json
import logging
import types
import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from kubernetes_asyncio.client.exceptions import ApiException
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import require_super_user
from app.clients.k8s import K8sClient, K8sNotConfigured, get_k8s_client  # noqa: F401
from app.clients.litellm import LiteLLMClient, get_litellm_client
from app.db.models.custom_external_serving import CustomExternalServing
from app.db.models.custom_llmd_release import CustomLlmdRelease
from app.db.models.custom_llmd_stack import CustomLlmdStack
from app.db.models.custom_model_deployment import CustomModelDeployment
from app.db.models.custom_serving_recipe import CustomServingRecipe
from app.db.models.custom_user import CustomUser, GlobalRole
from app.db.session import get_db
from app.jobs import reconcile_deployments
from app.services import (
    aggregated_router,
    engine_record,
    live_change_import,
    live_changes,
    llmd_features,
    llmd_releases,
    llmd_stacks,
    manifest_diff,
    pd_router,
    pd_serving,
    recipe_reapply,
    serving_rollout,
)
from app.services.clusters import (
    argocd_placement_for,
    default_namespace,
    k8s_for_cluster,
    validate_namespace,
)
from app.services.common_labels import load_deployment_copy
from app.services.deployment_capacity import (
    ESTIMATE_SCENARIO,
    deployment_capacity_summary,
    deployment_estimate_summary,
    live_deployments,
    load_measurements,
)
from app.services.deployment_status import in_cluster
from app.services.external_servings import discover_servings, serialize_registration
from app.services.gpu_profile_store import UnknownGpuTypeError, cluster_label_key, list_profiles, resolve_gpu_type
from app.services.gpu_profiles import apply_profile, match_profile, resolve_placement, validate_profile_name
from app.services.kv_observations import deployment_observations
from app.services.litellm_registration import (
    ApiBase,
    PricesPerMillion,
    keep_entry_values,
    registration,
    registration_fields,
    registration_preview,
    registration_state,
    remove_entry,
    with_v1,
)
from app.services.llmd_links import portal_server, stacks_for_server
from app.services.llmd_manifests import llmd_ingress_name, stack_selector
from app.services.model_deployment_manifests import (
    LABEL_LLMD_MODEL,
    build_all,
    k8s_resource_names,
    owner_of,
)
from app.services.recipe_capacity import deployment_estimate
from app.services.recipe_import import attach_storages, build_recipe_draft
from app.services.serving_engines import (
    DEFAULT_IMAGES,
    ServingEngine,
    default_image,
    validate_engine_args,
    validate_port_flag,
)
from app.services.serving_names import ingress_hostname, model_label
from app.services.serving_probes import validate_probes
from app.services.serving_rollout import check_rollout
from app.services.storage_fields import pvc_access_warnings, recipe_warnings, reject_legacy_pvc
from app.services.storage_mounts import all_entries, validate_entries
from app.services.storage_store import (
    match_claims,
    pvc_index,
    resolve_entries,
    resolve_pool_storages,
    stale_storage_ids,
)
from app.services.workload_pods import workload_pods

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/model-deployments", tags=["model-deployments"])


DEFAULT_VLLM_IMAGE = DEFAULT_IMAGES["vllm"]  # kept for existing references

# Why converting to llm-d refuses a recipe whose router changes the serving (vLLM args, ports).
SERVING_CHANGE_GUIDANCE = (
    "This recipe's router needs serving changes; reapply the recipe to move this deployment to llm-d"
)
# Why the convert button refuses pods without the label the llm-d router selects by (it does not roll them).
PODS_PREDATE_LLMD_LABELS = (
    "This deployment's pods predate llm-d labels; save an edit or reapply the recipe to convert it"
)
# The warning of an edit or re-apply that was saved without the conversion it would have made.
NOT_CONVERTED = "Saved without moving to llm-d: "
# The warning of an edit that changes what LiteLLM is told, when its entry could not be read.
ENTRY_NOT_REPLACED = (
    "entry_not_replaced:LiteLLM still has the previous entry, because its prices and access groups could not be "
    "read. Register the deployment again"
)


def _litellm_name(v: str | None) -> str | None:
    """Blank = use model_name. Any text LiteLLM accepts (slashes, capitals) is fine."""
    v = (v or "").strip()
    if len(v) > 256:
        raise ValueError("litellm_model_name must be at most 256 characters")
    return v or None


class CreateDeploymentRequest(BaseModel):
    model_name: str = Field(min_length=1, max_length=256)
    litellm_api_base: ApiBase | None = None
    litellm_model_name: str | None = None  # name in LiteLLM; None = model_name; may be shared
    cluster_id: str | None = None  # registered K8s cluster; None = portal default
    namespace: str | None = None  # None/blank = the cluster's default namespace
    image: str | None = None  # None → default_image(engine)
    replicas: int = Field(1, ge=0)
    gpu_count: int = Field(1, ge=0)
    gpu_resource_key: str = "nvidia.com/gpu"
    cpu_request: str | None = None
    cpu_limit: str | None = None
    memory_request: str | None = None
    memory_limit: str | None = None
    node_selector: dict | None = None
    tolerations: list | None = None
    storages: list[dict] = Field(default_factory=list)
    model_path: str
    vllm_extra_args: list[str] | None = None
    env: dict | None = None
    engine: ServingEngine = "vllm"
    engine_args: dict[str, str | int | float | bool] | None = None
    probes: dict | None = None
    gpu_type: str | None = None
    ingress_host: str  # P/D: the router's host (the pools get no Ingress of their own)
    ingress_path: str = "/"
    ingress_class: str = "nginx"
    recipe_id: str | None = None  # recipe this deployment is launched from; its router wins over ``router``
    serving_mode: pd_serving.ServingMode = "aggregated"
    # llm-d router features ({"features": ..., "epp": ...}); None = the mode's defaults. Ignored with a recipe.
    router: dict | None = None
    llmd_release_id: str | None = None  # None = the default llm-d release
    llmd_image_tags: dict[str, str] | None = None  # per-image tag overrides; blank = the release's tag
    pd_config: dict | None = None
    runtime: dict | None = None
    router_stack_id: str | None = None  # P/D: link this llm-d stack instead of auto-creating one

    @field_validator("ingress_host")
    @classmethod
    def _host_only(cls, value: str) -> str:
        value = value.strip()
        if not value or any(c.isspace() or c in "/:?#@" for c in value):
            raise ValueError("Enter only the ingress hostname. Set the full URL in LiteLLM API base.")
        return ingress_hostname(value)

    @field_validator("ingress_path")
    @classmethod
    def _absolute_path(cls, value: str) -> str:
        if not value.startswith("/") or any(c in value for c in "?#"):
            raise ValueError("Ingress path must start with / and contain only a path")
        return value

    @field_validator("vllm_extra_args")
    @classmethod
    def _check_port_flag(cls, v: list[str] | None) -> list[str] | None:
        return validate_port_flag(v)

    @field_validator("engine_args")
    @classmethod
    def _check_engine_args(cls, v: dict | None) -> dict | None:
        return validate_engine_args(v)

    @field_validator("probes")
    @classmethod
    def _check_probes(cls, v: dict | None) -> dict | None:
        return validate_probes(v)

    @field_validator("gpu_type")
    @classmethod
    def _check_gpu_type(cls, v: str | None) -> str | None:
        return validate_profile_name(v) if v and v.strip() else None

    @field_validator("runtime")
    @classmethod
    def _check_runtime(cls, v: dict | None) -> dict | None:
        return pd_serving.validate_runtime(v)

    @model_validator(mode="before")
    @classmethod
    def _no_legacy_pvc(cls, data):
        return reject_legacy_pvc(data)

    @field_validator("litellm_model_name")
    @classmethod
    def _check_litellm_name(cls, v: str | None) -> str | None:
        return _litellm_name(v)

    @field_validator("namespace")
    @classmethod
    def _check_namespace(cls, v: str | None) -> str | None:
        return validate_namespace(v)

    @field_validator("storages")
    @classmethod
    def _check_storages(cls, v):
        return validate_entries(v)

    @model_validator(mode="after")
    def _check_pd(self):
        if self.serving_mode == "pd":
            self.pd_config = pd_serving.validate_pd_config(
                self.pd_config, engine=self.engine, base_extra_args=self.vllm_extra_args
            )
        else:
            if self.router_stack_id:
                raise ValueError("Aggregated deployments create their own dedicated router")
            self.pd_config = None
        return self

    @model_validator(mode="after")
    def _check_kv_events(self):
        pd_serving.check_kv_events(self)
        return self


class UpdateDeploymentRequest(BaseModel):
    litellm_api_base: ApiBase | None = None
    litellm_model_name: str | None = None  # null/blank = back to model_name
    image: str | None = None
    replicas: int | None = Field(None, ge=0)
    gpu_count: int | None = Field(None, ge=0)
    cpu_request: str | None = None
    cpu_limit: str | None = None
    memory_request: str | None = None
    memory_limit: str | None = None
    node_selector: dict | None = None
    tolerations: list | None = None
    storages: list[dict] | None = None
    model_path: str | None = None
    vllm_extra_args: list[str] | None = None
    env: dict | None = None
    engine: ServingEngine | None = None
    engine_args: dict[str, str | int | float | bool] | None = None
    probes: dict | None = None
    gpu_type: str | None = None
    ingress_host: str | None = None
    ingress_path: str | None = None
    ingress_class: str | None = None
    pd_config: dict | None = None  # validated against the row's engine/extra args in the handler
    runtime: dict | None = None
    # The llm-d release and image tags of the router. The router's features are the recipe's:
    # they change by re-applying the recipe, not here. Null keeps the current value.
    llmd_release_id: str | None = None
    llmd_image_tags: dict[str, str] | None = None
    # Replace engine values that were changed in the cluster. Not a field of the row.
    discard_live_changes: bool = False

    @model_validator(mode="before")
    @classmethod
    def _no_legacy_pvc(cls, data):
        return reject_legacy_pvc(data)

    @field_validator("ingress_host")
    @classmethod
    def _check_ingress_host(cls, v: str | None) -> str | None:
        return ingress_hostname(v) if v and v.strip() else v

    @field_validator("litellm_model_name")
    @classmethod
    def _check_litellm_name(cls, v: str | None) -> str | None:
        return _litellm_name(v)

    @field_validator("storages")
    @classmethod
    def _check_storages(cls, v):
        return None if v is None else validate_entries(v)

    @field_validator("vllm_extra_args")
    @classmethod
    def _check_port_flag(cls, v: list[str] | None) -> list[str] | None:
        return validate_port_flag(v)

    @field_validator("engine_args")
    @classmethod
    def _check_engine_args(cls, v: dict | None) -> dict | None:
        return validate_engine_args(v)

    @field_validator("probes")
    @classmethod
    def _check_probes(cls, v: dict | None) -> dict | None:
        return validate_probes(v)

    @field_validator("gpu_type")
    @classmethod
    def _check_gpu_type(cls, v: str | None) -> str | None:
        return validate_profile_name(v) if v and v.strip() else None

    @field_validator("runtime")
    @classmethod
    def _check_runtime(cls, v: dict | None) -> dict | None:
        return pd_serving.validate_runtime(v)


class RegisterExternalServingRequest(BaseModel):
    cluster_id: str | None = None
    namespace: str
    deployment_name: str
    model_name: str
    served_model_name: str
    api_base: ApiBase
    append_v1: bool = False
    api_key: str | None = None
    prices_per_million_tokens: PricesPerMillion | None = None

    def preview(self) -> dict:
        base = with_v1(self.api_base) if self.append_v1 else self.api_base
        return registration_fields(self.model_name, self.served_model_name, base)


def _serialize(d: CustomModelDeployment, recipe_names: dict[uuid.UUID, str] | None = None) -> dict:
    recipe_id = getattr(d, "recipe_id", None)
    return {
        "id": str(d.id),
        "validation_id": str(d.validation_id) if getattr(d, "validation_id", None) else None,
        "validation_state": getattr(d, "validation_state", None),
        "model_name": d.model_name,
        "k8s_names": k8s_resource_names(d),
        "litellm_api_base": getattr(d, "litellm_api_base", None),
        "litellm_model_name": getattr(d, "litellm_model_name", None),
        "cluster_id": str(d.cluster_id) if d.cluster_id else None,
        "recipe_id": str(recipe_id) if recipe_id else None,
        "recipe_name": (recipe_names or {}).get(recipe_id) if recipe_id else None,
        "namespace": d.namespace,
        "image": d.image,
        "replicas": d.replicas,
        "gpu_count": d.gpu_count,
        "gpu_resource_key": d.gpu_resource_key,
        "cpu_request": d.cpu_request,
        "cpu_limit": d.cpu_limit,
        "memory_request": d.memory_request,
        "memory_limit": d.memory_limit,
        "node_selector": d.node_selector,
        "tolerations": d.tolerations,
        "storages": list(d.storages or []),
        "model_path": d.model_path,
        "vllm_extra_args": d.vllm_extra_args,
        "env": d.env,
        "engine": d.engine or "vllm",
        "engine_args": d.engine_args,
        "probes": getattr(d, "probes", None),
        "gpu_type": getattr(d, "gpu_type", None),
        "serving_mode": getattr(d, "serving_mode", None) or "aggregated",
        # The release name is not read here: the screen finds it in the llm-d release list.
        "router": getattr(d, "router", None),
        "llmd_release_id": str(d.llmd_release_id) if getattr(d, "llmd_release_id", None) else None,
        "llmd_image_tags": getattr(d, "llmd_image_tags", None),
        "router_cutover_pending": bool(getattr(d, "router_cutover_pending", False)),
        "router_apply_error": getattr(d, "router_apply_error", None),
        "pd_config": getattr(d, "pd_config", None),
        "runtime": getattr(d, "runtime", None),
        "pd_status": getattr(d, "pd_status", None),
        "pd_summary": pd_serving.pd_status_summary(getattr(d, "pd_status", None)),
        "router_stack_id": str(d.router_stack_id) if getattr(d, "router_stack_id", None) else None,
        "router_stack_created": bool(getattr(d, "router_stack_created", False)),
        "ingress_host": d.ingress_host,
        "ingress_path": d.ingress_path,
        "ingress_class": d.ingress_class,
        "status": d.status,
        "status_message": d.status_message,
        "ready_replicas": d.ready_replicas,
        "service_cluster_ip": d.service_cluster_ip,
        "litellm_model_id": d.litellm_model_id,
        "litellm_wanted": bool(getattr(d, "litellm_wanted", False)),
        "registration_state": registration_state(d),
        "live_changes": getattr(d, "live_changes", None),
        "last_synced_at": d.last_synced_at.isoformat() if d.last_synced_at else None,
        "created_by": d.created_by,
        "updated_by": d.updated_by,
        "created_at": d.created_at.isoformat() if d.created_at else None,
        "updated_at": d.updated_at.isoformat() if d.updated_at else None,
    }


async def _recipe_names(db: AsyncSession, deployments: list[CustomModelDeployment]) -> dict[uuid.UUID, str]:
    """id → name for the recipes referenced by ``deployments`` (one query, or none)."""
    ids = {d.recipe_id for d in deployments if getattr(d, "recipe_id", None)}
    if not ids:
        return {}
    rows = (
        await db.execute(
            select(CustomServingRecipe.id, CustomServingRecipe.name).where(CustomServingRecipe.id.in_(ids))
        )
    ).all()
    return {rid: name for rid, name in rows}


@router.get("")
async def list_deployments(
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    result = await db.execute(select(CustomModelDeployment).order_by(CustomModelDeployment.created_at.desc()))
    # A retired validation attempt has no objects left; its validation's page still opens it by id.
    deployments = [d for d in result.scalars().all() if in_cluster(d)]
    stacks = list((await db.execute(select(CustomLlmdStack))).scalars().all())
    names = await _recipe_names(db, deployments)
    out = []
    for d in deployments:
        linked = stacks_for_server(portal_server(d), stacks)
        out.append({**_serialize(d, names), "llmd_stack_count": len(linked)})
    return {"deployments": out}


async def _capacity_summaries(db: AsyncSession, deployments: list[CustomModelDeployment]) -> dict[str, dict]:
    """Measured capacity per deployment id, judged against the deployment as it is now."""
    from app.api.portal_settings import no_affinity_discount

    if not deployments:
        return {}
    measurements = await load_measurements(db, deployments=deployments)
    discount = await no_affinity_discount(db)
    summaries = {}
    for dep in deployments:
        concerning = [m for m in measurements if m.concerns(dep)]
        summaries[str(dep.id)] = deployment_capacity_summary(dep, concerning, discount)
    names: dict[str, str] = {}
    if any(summary["llmd_release"] for summary in summaries.values()):
        rows = await db.execute(select(CustomLlmdRelease.id, CustomLlmdRelease.name))
        names = {str(id_): name for id_, name in rows}
    return {
        id_: {
            **summary,
            "run_id": str(summary["run_id"]) if summary["run_id"] else None,
            "measured_at": summary["measured_at"].isoformat() if summary["measured_at"] else None,
            "llmd_release": summary["llmd_release"]
            and {when: names.get(release) for when, release in summary["llmd_release"].items()},
        }
        for id_, summary in summaries.items()
    }


@router.get("/capacity")
async def list_deployment_capacity(
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Measured capacity of every live deployment, for the deployment list."""
    return {"items": await _capacity_summaries(db, await live_deployments(db))}


@router.get("/external")
async def list_external_servings(
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    cluster: str | None = None,
    ns: str = "",
) -> dict:
    """Live-scan for vLLM/SGLang deployments not managed by the portal.

    The deployments page sends its selection (empty cluster = all, "default" = portal).
    Callers without a selection use the representative and registered servings.
    """
    return await discover_servings(db, cluster, ns)


@router.get("/external/pods")
async def external_serving_pods(
    namespace: str,
    deployment_name: str,
    cluster_id: str | None = None,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Pods behind a discovered (non-portal) Deployment."""
    k8s = await k8s_for_cluster(db, cluster_id)
    return {"pods": await _pods_or_503(k8s, namespace, [deployment_name])}


async def _pods_or_503(k8s: K8sClient, namespace: str, deployments: list[str]) -> list[dict]:
    try:
        return await workload_pods(k8s, namespace, deployments)
    except K8sNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ApiException as exc:
        raise HTTPException(status_code=503, detail=f"Kubernetes pod lookup failed (HTTP {exc.status})") from exc


@router.get("/external/recipe-draft")
async def external_recipe_draft(
    namespace: str,
    deployment_name: str,
    cluster_id: str | None = None,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Reverse-engineer a recipe draft from a live (non-portal) Deployment.

    Reads the Deployment spec and parses its launch command, resources, env and
    volumes into recipe fields. Nothing is saved: the response is a pre-filled
    form plus warnings for every guess or dropped setting, and the operator
    reviews it before creating the recipe.
    """
    k8s = await k8s_for_cluster(db, cluster_id)
    try:
        spec = await k8s.read_deployment(namespace, deployment_name)
    except K8sNotConfigured as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception:
        logger.exception("read_deployment failed for %s/%s", namespace, deployment_name)
        raise HTTPException(status_code=502, detail="Failed to read the Deployment from the cluster; check logs")
    if spec is None:
        raise HTTPException(status_code=404, detail="Deployment not found in the cluster")
    out = build_recipe_draft(spec)
    cid = uuid.UUID(cluster_id) if cluster_id else None
    claims = [m["claim_name"] for m in out["draft"].get("pvc_mounts") or []]
    attach_storages(out["draft"], out["warnings"], await match_claims(db, cid, namespace, claims))
    label_key = await cluster_label_key(db, cid)
    profiles = await list_profiles(db, cid, enabled_only=True)
    profile = match_profile(profiles, label_key, out["draft"].get("node_selector"))
    if profile is not None:
        selector = dict(out["draft"].get("node_selector") or {})
        selector.pop(profile.label_key or label_key, None)
        out["draft"]["node_selector"] = selector or None
        out["draft"]["gpu_type"] = profile.name
        out["draft"]["gpu_resource_key"] = profile.gpu_resource_key
    else:
        out["draft"]["gpu_type"] = None
    return out


@router.post("/external/register-preview")
async def preview_external_registration(
    body: RegisterExternalServingRequest, user: CustomUser = Depends(require_super_user)
) -> dict:
    return body.preview()


@router.post("/external/register", status_code=status.HTTP_201_CREATED)
async def register_external_serving(
    body: RegisterExternalServingRequest,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    """Register a discovered external serving with LiteLLM (/model/new)."""
    cid = uuid.UUID(body.cluster_id) if body.cluster_id else None
    existing = await db.execute(
        select(CustomExternalServing).where(
            CustomExternalServing.cluster_id == cid,
            CustomExternalServing.namespace == body.namespace,
            CustomExternalServing.deployment_name == body.deployment_name,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="This serving is already registered")

    fields = body.preview()
    given = body.prices_per_million_tokens
    prices = {"extra_params": given.per_token()} if given else {}
    try:
        result = await litellm.create_model(**fields, api_key=body.api_key or "EMPTY", **prices)
    except Exception:
        logger.exception("LiteLLM /model/new failed for external serving %s", body.deployment_name)
        raise HTTPException(status_code=502, detail="LiteLLM registration failed; check logs")
    info = result.get("model_info") or {}
    model_id = info.get("id") or result.get("id")

    reg = CustomExternalServing(
        id=uuid.uuid4(),
        cluster_id=cid,
        namespace=body.namespace,
        deployment_name=body.deployment_name,
        model_name=body.model_name,
        api_base=fields["api_base"],
        litellm_model_id=str(model_id),
        registered_by=user.user_id,
    )
    db.add(reg)
    await db.flush()
    return {"registration": serialize_registration(reg)}


@router.delete("/external/register/{registration_id}")
async def unregister_external_serving(
    registration_id: str,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    """Remove an external-serving registration (LiteLLM /model/delete + row).

    The row is removed only once LiteLLM no longer has the entry (``remove_entry``); while the
    entry is still listed, or the model list cannot be read, the answer is 502 and the row stays,
    so a retry can finish. Unregister stays idempotent: an entry that is already gone counts as removed.
    """
    result = await db.execute(
        select(CustomExternalServing).where(CustomExternalServing.id == uuid.UUID(registration_id))
    )
    reg = result.scalar_one_or_none()
    if not reg:
        raise HTTPException(status_code=404, detail="Registration not found")

    if not await remove_entry(litellm, reg.litellm_model_id):
        raise HTTPException(status_code=502, detail="Could not remove the registration's LiteLLM entry")

    await db.delete(reg)
    await db.flush()
    return {"deleted": True, "litellm_deleted": True}


@router.get("/{deployment_id}/capacity")
async def deployment_capacity(
    deployment_id: uuid.UUID,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """The deployment's measured capacity, or why its measurement no longer counts."""
    dep = await _deployment_or_404(db, str(deployment_id))
    return (await _capacity_summaries(db, [dep]))[str(dep.id)]


@router.get("/{deployment_id}/capacity-estimate")
async def deployment_capacity_estimate(
    deployment_id: uuid.UUID,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
):
    """The recipe estimate for a deployment with no usable measurement. Reference only."""
    dep = await _deployment_or_404(db, str(deployment_id))
    recipe_id = str(dep.recipe_id) if dep.recipe_id else None
    try:
        # start_metadata=False: opening a screen must not launch a metadata job.
        result = await deployment_estimate(db, dep, throughput_scenario=ESTIMATE_SCENARIO, start_metadata=False)
        throughput = result["throughput"]
    except Exception:
        logger.exception("capacity estimate failed for deployment %s", deployment_id)
        throughput = {"status": "unavailable", "reason": "estimate_failed"}
    return deployment_estimate_summary(throughput, dep.replicas, recipe_id=recipe_id)


@router.get("/{deployment_id}/pods")
async def deployment_pods(
    deployment_id: uuid.UUID,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Pods behind the deployment's Kubernetes Deployment(s); P/D has one per pool."""
    dep = await _deployment_or_404(db, str(deployment_id))
    k8s = await k8s_for_cluster(db, dep.cluster_id)
    names = [name for key, name in k8s_resource_names(dep).items() if key.endswith("deployment")]
    return {"pods": await _pods_or_503(k8s, dep.namespace, names)}


@router.get("/{deployment_id}/manifests")
async def deployment_manifests(
    deployment_id: uuid.UUID,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    dep = await _deployment_or_404(db, str(deployment_id))
    k8s = await k8s_for_cluster(db, dep.cluster_id)
    application = None
    try:
        resources = await k8s.read_manifests(dep.namespace, k8s_resource_names(dep))
        if aggregated_router.routed(dep) and dep.router_stack_id:
            stack = await db.get(CustomLlmdStack, dep.router_stack_id)
            if stack is not None:
                if aggregated_router.enabled(dep):
                    control, argo_ns, _ = await argocd_placement_for(db, stack.cluster_id)
                    application = await control.get_application(argo_ns, stack.argo_app_name)
                    if application is None:
                        resources.append(("Application", stack.argo_app_name, None))
                names = {"ingress": llmd_ingress_name(stack)}
                if stack.direct_route_enabled:
                    names["direct_ingress"] = llmd_ingress_name(stack, direct=True)
                router_k8s = await k8s_for_cluster(db, stack.cluster_id)
                resources.extend(await router_k8s.read_manifests(stack.namespace, names))
    except K8sNotConfigured as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except ApiException as e:
        raise HTTPException(status_code=502, detail=f"Could not read Kubernetes resources ({e.status})") from e
    except (OSError, TimeoutError) as e:
        raise HTTPException(status_code=502, detail="Could not reach the Kubernetes API") from e

    if application is not None:
        resources.append(("Application", application["metadata"]["name"], application))
    manifests = []
    missing = []
    for kind, name, obj in resources:
        if obj is None:
            missing.append(f"{kind}/{name}")
            continue
        metadata = dict(obj["metadata"])
        for key in ("managedFields", "resourceVersion", "uid", "creationTimestamp", "generation"):
            metadata.pop(key, None)
        annotations = metadata.get("annotations") or {}
        if "kubectl.kubernetes.io/last-applied-configuration" in annotations:
            metadata["annotations"] = {
                k: v for k, v in annotations.items() if k != "kubectl.kubernetes.io/last-applied-configuration"
            }
            if not metadata["annotations"]:
                del metadata["annotations"]
        config = {"apiVersion": obj["apiVersion"], "kind": kind, "metadata": metadata, "spec": obj["spec"]}
        manifests.append({"kind": kind, "name": name, "yaml": manifest_diff.dump(config)})
    return {"manifests": manifests, "missing": missing}


@router.get("/{deployment_id}")
async def get_deployment(
    deployment_id: str,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    result = await db.execute(select(CustomModelDeployment).where(CustomModelDeployment.id == uuid.UUID(deployment_id)))
    dep = result.scalar_one_or_none()
    if not dep:
        raise HTTPException(status_code=404, detail="Deployment not found")
    stacks = list((await db.execute(select(CustomLlmdStack))).scalars().all())

    linked = []
    for st in stacks_for_server(portal_server(dep), stacks):
        linked.append(
            {
                "id": str(st.id),
                "name": st.name,
                "namespace": st.namespace,
                "selector": stack_selector(st.values_snapshot or {}),
                **(await llmd_stacks.live_status(db, st)),
            }
        )
    try:
        litellm_model = registration(dep)["litellm_model"]
    except Exception:
        litellm_model = None  # a row that no longer renders; the UI just omits the line
    return {
        **_serialize(dep, await _recipe_names(db, [dep])),
        "litellm_model": litellm_model,  # provider-prefixed routing identifier
        "llmd_stacks": linked,
        "kv_observations": await deployment_observations(db, dep.id),
        "router_stack": await _router_stack_summary(db, dep),
        "storage_stale": await stale_storage_ids(db, dep),
    }


async def _apply_pool_profiles(db: AsyncSession, dep: CustomModelDeployment, *, default_gpu_type: str | None) -> None:
    """Fold each pool's GPU profile (its own gpu_type, else the deploy-time one)
    into the pool's placement, the way ``apply_profile`` does for the row.
    Call it before ``apply_profile`` so a pool without its own placement starts
    from the recipe's, not from the row's already-profiled one."""
    cfg = dict(dep.pd_config or {})
    for role in pd_serving.ROLES:
        pool = dict(cfg.get(role) or {})
        gpu_type = pool.get("gpu_type") or default_gpu_type
        try:
            profile, label_key = await resolve_gpu_type(db, dep.cluster_id, gpu_type)
        except UnknownGpuTypeError as e:
            raise HTTPException(status_code=400, detail=f"{role}: {e}")
        placement = resolve_placement(
            profile,
            label_key,
            node_selector=pool.get("node_selector") if pool.get("node_selector") is not None else dep.node_selector,
            tolerations=pool.get("tolerations") if pool.get("tolerations") is not None else dep.tolerations,
            gpu_resource_key=pool.get("gpu_resource_key") or dep.gpu_resource_key,
        )
        pool["node_selector"] = placement.node_selector
        pool["tolerations"] = placement.tolerations
        pool["gpu_resource_key"] = placement.gpu_resource_key
        cfg[role] = pool
    dep.pd_config = cfg


async def _resolve_storages(
    db: AsyncSession, dep: CustomModelDeployment, entries: list, *, previous: list | None, previous_pd: dict | None
) -> None:
    """Snapshot the binding of every storage (base + P/D pools) for the row's cluster/namespace."""
    try:
        dep.storages = await resolve_entries(db, entries, dep.cluster_id, dep.namespace, previous=previous)
        if pd_serving.is_pd(dep):
            dep.pd_config = await resolve_pool_storages(
                db, dep.pd_config, dep.cluster_id, dep.namespace, previous=previous_pd
            )
    except ValueError as e:  # unresolved / unknown storage, reserved or duplicate volume name
        raise HTTPException(status_code=400, detail=str(e))


async def _deploy_warnings(db: AsyncSession, dep: CustomModelDeployment) -> list[str]:
    """model_path outside every storage, then the live PVC checks (``pvc_warnings``)."""
    return recipe_warnings(dep.model_path, dep.storages or [], dep.pd_config) + await pvc_warnings(db, dep)


async def pvc_warnings(db: AsyncSession, dep: CustomModelDeployment) -> list[str]:
    """PVCs that are missing / not Bound, or whose access modes don't fit how they are mounted.
    Bounded, best-effort lookup; placeholder claims of unbound storages (preview) are skipped."""
    resolved = [e.get("resolved") or {} for e in all_entries(dep)]
    claims = sorted(
        {r["claim_name"] for r in resolved if r.get("type") == "pvc" and not r["claim_name"].startswith("<")}
    )
    if not claims:
        return []
    pvcs = await pvc_index(db, dep.cluster_id, dep.namespace)
    if pvcs is None:  # cluster unreadable: no PVC warnings
        return []
    out = []
    for claim in claims:
        if claim not in pvcs:
            out.append(f"pvc_missing:{claim}")
        elif (pvcs[claim].get("phase") or "Pending") != "Bound":
            out.append(f"pvc_pending:{claim}")
    return out + pvc_access_warnings(dep, pvcs)


async def _router_stack_summary(db: AsyncSession, dep: CustomModelDeployment) -> dict | None:
    """The P/D serving's router stack (id/name/host + live ArgoCD state), None when unlinked."""
    stack_id = getattr(dep, "router_stack_id", None)
    if not stack_id:
        return None
    stack = await db.get(CustomLlmdStack, stack_id)
    if stack is None:
        return None
    return {
        "id": str(stack.id),
        "name": stack.name,
        "namespace": stack.namespace,
        "ingress_host": llmd_stacks.ingress_host(stack),
        "created_by_deployment": bool(getattr(dep, "router_stack_created", False)),
        **(await llmd_stacks.live_status(db, stack)),
    }


async def _existing_router(db: AsyncSession, name: str, stack_id: str | None) -> CustomLlmdStack | None:
    if stack_id:
        stack = await db.get(CustomLlmdStack, uuid.UUID(stack_id))
        if stack is None:
            raise HTTPException(status_code=400, detail="router_stack_id does not match an llm-d stack")
    else:
        stack = (await db.execute(select(CustomLlmdStack).where(CustomLlmdStack.name == name))).scalar_one_or_none()
    if stack is not None:
        await llmd_stacks.require_independent(db, stack)
    return stack


async def _attach_router(db: AsyncSession, dep: CustomModelDeployment, body: CreateDeploymentRequest, user_id,
                         *, reuse_existing: bool = True) -> None:
    """Link the P/D serving to an llm-d router: the given stack, an existing
    ``<model>-router``, or a freshly created one (its failure is reported in
    status_message rather than failing the deploy — the pools are already up)."""
    name = pd_router.stack_name(dep)
    existing = await _existing_router(db, name, body.router_stack_id) if reuse_existing else None
    if existing is not None:
        dep.router_stack_id = existing.id
        dep.router_stack_created = False
        return
    ingress_class = ((dep.pd_config or {}).get("router") or {}).get("ingress_class")
    try:
        values, release = await pd_router.stack_values(db, dep)
        epp = llmd_releases.images(release, dep.llmd_image_tags or {})["epp"]
        stack = await llmd_stacks.create_stack(
            db,
            name=name,
            target_model_name=dep.model_name,
            cluster_id=dep.cluster_id,
            namespace=dep.namespace,
            values=values,
            user_id=user_id,
            chart_repo=release.chart_repo,
            chart_name=release.chart_name,
            chart_version=release.chart_version,
            epp_registry=epp["registry"],
            epp_repository=epp["repository"],
            epp_tag=epp["tag"],
            ingress_host=dep.ingress_host,
            ingress_class=ingress_class or dep.ingress_class,
            llmd_release_id=release.id,
        )
    except (HTTPException, ValueError) as e:
        detail = e.detail if isinstance(e, HTTPException) else str(e)
        logger.warning("Router stack %s was not created for %s: %s", name, dep.model_name, detail)
        dep.status_message = f"Router stack '{name}' was not created: {detail}"
        return
    dep.router_stack_id = stack.id
    dep.router_stack_created = True


def _live_changes_moved() -> HTTPException:
    """The cluster no longer has the change an admin reviewed: nothing is applied on a stale review."""
    return HTTPException(
        status_code=409,
        detail={
            "code": "live_changes_moved",
            "message": "The cluster changed again; reload the deployment and review its changes",
        },
    )


def _apply_error(e: Exception, dep: CustomModelDeployment) -> HTTPException:
    """The HTTP error for a failed K8s apply: the namespace cases get their own message."""
    if isinstance(e, ApiException):
        try:
            answer = json.loads(e.body or "{}") or {}
        except (TypeError, ValueError):
            answer = {}
        details = answer.get("details") or {}
        if e.status in (400, 422):
            # The API server names the field and the rule, and retrying the same input cannot succeed.
            reason = str(answer.get("message") or e.reason or "invalid resource")[:1000]
            logger.warning("K8s rejected the resources for %s: %s", dep.model_name, reason)
            return HTTPException(status_code=400, detail=f"Kubernetes rejected the resources: {reason}")
        if e.status == 409:
            return HTTPException(status_code=409, detail=f"Kubernetes resource conflict: {e.reason}")
        if e.status == 404 and details.get("kind") == "namespaces":
            return HTTPException(
                status_code=400,
                detail=f"Namespace '{dep.namespace}' does not exist on this cluster; create it first",
            )
        if e.status == 403:
            return HTTPException(
                status_code=502,
                detail=f"The portal is not allowed to create resources in namespace '{dep.namespace}' (403 Forbidden); "
                "check its RBAC on that namespace",
            )
    logger.exception("K8s apply failed for %s", dep.model_name)
    return HTTPException(status_code=502, detail="Failed to apply K8s resources; check logs")


async def _resolve_router(
    db, body: CreateDeploymentRequest, *, recipe_draft: bool = False, existing_release: bool = False
) -> tuple[dict, CustomLlmdRelease, dict]:
    """``(router, release, tags)`` a new deployment records.

    The router is the recipe's when the request names one (``body.router`` is then ignored),
    else ``body.router``, else the mode's default features. The release is the requested one,
    else the default (503 when there is none); archived releases are refused. 400 when the
    router or the tags do not fit the release.

    ``recipe_draft`` is internal (validation snapshots, never a request field): ``body`` is
    built from a recipe draft, so ``body.router`` is that recipe's router and wins over the
    saved recipe's. ``existing_release`` is internal too: the release already belongs to a validation, so an
    archived one still resolves.
    """
    router = body.router
    if body.recipe_id and not recipe_draft:
        try:
            recipe = await db.get(CustomServingRecipe, uuid.UUID(body.recipe_id))
        except ValueError as exc:
            raise HTTPException(422, "Invalid recipe_id") from exc
        if recipe is None:
            raise HTTPException(404, "Serving recipe not found")
        router = recipe.router
    release = await llmd_releases.resolve(db, body.llmd_release_id, for_new=not existing_release)
    mode, feature_set = body.serving_mode, release.feature_set
    try:
        if router is None:
            router = llmd_features.default_router(mode, feature_set)
        tags = llmd_releases.image_tags(release, body.llmd_image_tags, pd=mode == "pd")
        router = llmd_features.normalize_router(router, mode=mode, engine=body.engine, feature_set=feature_set)
        llmd_features.check_release(
            router, mode=mode, feature_set=feature_set, chart_version=release.chart_version,
            release_images=llmd_releases.extra_images(release),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return router, release, tags


@router.post("/registration-preview")
async def preview_deployment_registration(
    body: CreateDeploymentRequest,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Resolve the registration from the draft launch arguments without deploying it."""
    router_config, release, tags = await _resolve_router(db, body)
    body = body.model_copy(
        update={"router": router_config, "llmd_release_id": str(release.id), "llmd_image_tags": tags}
    )
    router_base = None
    if pd_serving.is_pd(body):
        stack = await _existing_router(db, pd_router.stack_name(body), body.router_stack_id)
        host = llmd_stacks.ingress_host(stack) if stack else body.ingress_host
        router_base = f"https://{host}"
    preview = registration_preview(body, router_base)
    if aggregated_router.enabled(body):
        try:
            stack = aggregated_router.stack_for(body, release)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        preview["ingress"] = llmd_stacks.ingress_for(stack)
        servers = stack.helm_values["router"]["modelServers"]
        preview["routing"] = {
            "mode": "llm-d", "selector": servers["matchLabels"], "target_port": servers["targetPorts"][0]["number"],
        }
    if "ingress" in preview and not body.namespace:
        cluster_id = uuid.UUID(body.cluster_id) if body.cluster_id else None
        preview["ingress"]["metadata"]["namespace"] = await default_namespace(db, cluster_id)
    return preview


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_deployment(
    body: CreateDeploymentRequest,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    dep = await prepare_deployment(db, body, user)
    k8s = await k8s_for_cluster(db, dep.cluster_id)

    reserved = None
    if aggregated_router.enabled(dep):
        reserved = await aggregated_router.prepare(db, dep)
    elif pd_serving.is_pd(dep) and user.global_role != GlobalRole.SUPER_USER:
        release = llmd_stacks.require_valid_name(pd_router.stack_name(dep))
        if await db.scalar(select(CustomLlmdStack.id).where(CustomLlmdStack.argo_app_name == release)):
            raise HTTPException(409, "The router name for this deployment is already in use")

    # Apply to K8s (no model Ingress: the router is the entry; P/D: prefill + decode pools)
    sidecar_image, sidecar_args = await llmd_releases.sidecar_for(db, dep)
    try:
        rollout = await k8s.create_or_patch(
            dep.namespace, build_all(dep, sidecar_image=sidecar_image, sidecar_args=sidecar_args)
        )
    except K8sNotConfigured as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        raise _apply_error(e, dep)

    if reserved is not None:
        await aggregated_router.sync(db, dep, reserved=reserved)
    elif pd_serving.is_pd(dep):
        await _attach_router(db, dep, body, user.user_id, reuse_existing=user.global_role == GlobalRole.SUPER_USER)

    return {**_serialize(dep), "rollout": rollout, "warnings": await _deploy_warnings(db, dep)}


async def prepare_deployment(db, body, user, *, deployment_id=None, persist=True, recipe_draft=False, existing_release=False):
    """Resolve and persist the serving spec before applying resources (no Kubernetes writes).

    ``recipe_draft``: see ``_resolve_router`` (the validation snapshot of a recipe draft)."""
    router_config, release, tags = await _resolve_router(db, body, recipe_draft=recipe_draft, existing_release=existing_release)
    # Uniqueness on model_name
    existing = await db.execute(
        select(CustomModelDeployment).where(CustomModelDeployment.model_name == body.model_name)
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail=f"Deployment for '{body.model_name}' already exists")

    cluster_uuid = uuid.UUID(body.cluster_id) if body.cluster_id else None
    namespace = body.namespace or await default_namespace(db, cluster_uuid)
    try:
        gpu_profile, gpu_label_key = await resolve_gpu_type(db, cluster_uuid, body.gpu_type)
    except UnknownGpuTypeError as e:
        raise HTTPException(status_code=400, detail=str(e))

    dep = CustomModelDeployment(
        id=deployment_id or uuid.uuid4(),
        model_name=body.model_name,
        litellm_model_name=body.litellm_model_name,
        litellm_api_base=body.litellm_api_base,
        cluster_id=uuid.UUID(body.cluster_id) if body.cluster_id else None,
        namespace=namespace,
        image=body.image or default_image(body.engine),
        replicas=body.replicas,
        gpu_count=body.gpu_count,
        gpu_resource_key=body.gpu_resource_key,
        cpu_request=body.cpu_request,
        cpu_limit=body.cpu_limit,
        memory_request=body.memory_request,
        memory_limit=body.memory_limit,
        node_selector=body.node_selector,
        tolerations=body.tolerations,
        model_path=body.model_path,
        vllm_extra_args=body.vllm_extra_args,
        env=body.env,
        engine=body.engine,
        engine_args=body.engine_args,
        probes=body.probes,
        gpu_type=body.gpu_type,
        ingress_host=body.ingress_host,
        ingress_path=body.ingress_path,
        ingress_class=body.ingress_class,
        recipe_id=uuid.UUID(body.recipe_id) if body.recipe_id else None,
        serving_mode=body.serving_mode,
        pd_config=body.pd_config,
        router=router_config,
        llmd_release_id=release.id,
        llmd_image_tags=tags,
        runtime=body.runtime,
        **await load_deployment_copy(db),
        status="Pending",
        created_by=user.user_id,
        updated_by=user.user_id,
    )
    await _resolve_storages(db, dep, body.storages, previous=None, previous_pd=None)
    if pd_serving.is_pd(dep):
        await _apply_pool_profiles(db, dep, default_gpu_type=body.gpu_type)
    apply_profile(dep, gpu_profile, gpu_label_key)
    try:
        check_rollout(dep)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not persist:
        return dep
    db.add(dep)
    try:
        await db.flush()
    except IntegrityError as exc:
        if getattr(exc.orig, "sqlstate", None) == "23505":
            raise HTTPException(409, f"Deployment for '{body.model_name}' already exists") from exc
        raise
    await db.refresh(dep)

    return dep


def _registration_key(dep: CustomModelDeployment) -> dict | None:
    """What /model/new would get, minus the P/D router URL (an update never changes it)."""
    try:
        build_all(dep)  # Keep the existing entry if its previous manifests cannot be rendered.
        return registration(dep, api_base="<router>" if pd_serving.is_pd(dep) else None)
    except Exception:
        return None


async def _unregister(litellm: LiteLLMClient, dep: CustomModelDeployment) -> bool:
    """Drop the deployment's LiteLLM entry (best-effort) and forget its id. Its prices and access groups
    are saved for the next entry first; when they cannot be read the entry stays, and the answer is False."""
    try:
        await keep_entry_values(dep)
    except Exception:
        logger.warning("LiteLLM entry of %s (%s) could not be read", dep.model_name, dep.litellm_model_id)
        return False
    try:
        await litellm.delete_model(dep.litellm_model_id)
    except Exception:
        logger.warning("LiteLLM /model/delete failed for %s (%s)", dep.model_name, dep.litellm_model_id)
    dep.litellm_model_id = None
    return True


class ReplicaRequest(BaseModel):
    replicas: int = Field(ge=0, le=2**31 - 1, strict=True)


@router.put("/{deployment_id}/replicas")
async def scale_aggregated(
    deployment_id: uuid.UUID,
    body: ReplicaRequest,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    dep = await _deployment_or_404(db, str(deployment_id), for_update=True)
    return await scale_deployment_replicas(db, dep, body, user)


async def scale_deployment_replicas(db, dep, body: ReplicaRequest, user):
    require_validation_editable(dep)
    if pd_serving.is_pd(dep):
        raise HTTPException(status_code=409, detail="Select the prefill or decode pool to scale a P/D deployment")
    dep.replicas = body.replicas
    await _apply_replica_count(db, dep, k8s_resource_names(dep)["deployment"], body.replicas, user)
    return {"replicas": body.replicas}


@router.put("/{deployment_id}/pools/{role}/replicas")
async def scale_pool(
    deployment_id: uuid.UUID,
    role: pd_serving.Role,
    body: ReplicaRequest,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    dep = await _deployment_or_404(db, str(deployment_id), for_update=True)
    return await scale_pool_replicas(db, dep, role, body, user)


async def scale_pool_replicas(db, dep, role: pd_serving.Role, body: ReplicaRequest, user):
    require_validation_editable(dep)
    if not pd_serving.is_pd(dep):
        raise HTTPException(status_code=409, detail="Pool scaling requires a P/D deployment")
    cfg = pd_serving.pd_config_of(dep)
    dep.pd_config = {**cfg, role: {**(cfg.get(role) or {}), "replicas": body.replicas}}
    name = k8s_resource_names(dep)[f"{role}_deployment"]
    await _apply_replica_count(db, dep, name, body.replicas, user)
    return {"role": role, "replicas": body.replicas}


async def _apply_replica_count(
    db: AsyncSession, dep: CustomModelDeployment, name: str, replicas: int, user: CustomUser,
) -> None:
    try:
        check_rollout(dep)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    k8s = await k8s_for_cluster(db, dep.cluster_id)
    dep.updated_by = user.user_id
    await db.flush()
    try:
        await k8s.scale_deployment(dep.namespace, name, replicas)
    except K8sNotConfigured as e:
        raise HTTPException(status_code=503, detail=str(e))
    except ApiException as e:
        raise HTTPException(
            status_code=502, detail=f"Could not scale {name} in {dep.namespace} ({e.status} {e.reason})"
        )
    except Exception:
        logger.exception("K8s scaling failed for %s", name)
        raise HTTPException(status_code=502, detail=f"Could not scale {name} in {dep.namespace}")


@router.put("/{deployment_id}")
async def update_deployment(
    deployment_id: str,
    body: UpdateDeploymentRequest,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    """Update mutable fields and reapply K8s manifests (rolls Deployment).

    Update covers both upgrade (image / args) and scale (replicas, gpu_count).
    When what LiteLLM is told changes (its name, the served name, the key or
    the URL), the old LiteLLM entry is removed after the apply succeeds and
    the deployment stays requested and the reconciler registers the new one
    once it is Ready.
    """
    _check_tag_keys(body.llmd_image_tags)
    dep = await _deployment_or_404(db, deployment_id, for_update=True)
    k8s = await k8s_for_cluster(db, dep.cluster_id)
    updates = body.model_dump(exclude_unset=True)
    discard = bool(updates.pop("discard_live_changes", False))
    return await _apply_update(
        db, k8s, litellm, dep, updates, user,
        discard_live_changes=discard, keep_live_replicas=not _sets_replicas(updates), convert="edit",
    )  # fmt: skip


def _checked_router(router: dict | None, *, mode: str, engine: str | None, release: CustomLlmdRelease) -> dict:
    """``router`` normalised for ``release``'s feature set and checked against its chart.
    ValueError when it does not fit."""
    router = llmd_features.normalize_router(
        router, mode=mode, engine=engine or "vllm", feature_set=release.feature_set
    )
    llmd_features.check_release(
        router, mode=mode, feature_set=release.feature_set, chart_version=release.chart_version,
        release_images=llmd_releases.extra_images(release),
    )
    return router


async def _resolve_router_updates(db: AsyncSession, dep: CustomModelDeployment, updates: dict) -> None:
    """Settle what an update says about the router, in place: 400 when it does not fit.

    - ``llmd_release_id`` resolves only when it differs from the stored one, so an archived
      release stays usable by the deployments already on it;
    - tags merge over the stored ones, or over the new release's when the release changes
      (the stored overrides were the old release's);
    - the router (a re-apply copies the recipe's) is normalised and checked against the release
      the deployment will have.
    A deployment without a release has no router stack and keeps today's behaviour.
    """
    for key in ("llmd_release_id", "llmd_image_tags"):
        if key in updates and updates[key] is None:
            del updates[key]
    sets_release = "llmd_release_id" in updates or "llmd_image_tags" in updates
    if dep.llmd_release_id is None:
        if sets_release:
            raise HTTPException(400, "This deployment has no llm-d release")
        return
    if not sets_release and "router" not in updates:
        return
    changed = "llmd_release_id" in updates and str(updates["llmd_release_id"]) != str(dep.llmd_release_id)
    if changed and pd_serving.is_pd(dep) and dep.router_stack_id and not dep.router_stack_created:
        # The linked router is shared and not rendered here: it would keep running the old EPP.
        raise HTTPException(
            409, f"This deployment uses router stack {dep.router_stack_id}, which it does not own; change the release there"
        )
    release = await llmd_releases.resolve(
        db, updates["llmd_release_id"] if changed else dep.llmd_release_id, for_new=changed
    )
    updates.pop("llmd_release_id", None)
    if changed:
        updates["llmd_release_id"] = release.id
    pd = pd_serving.is_pd(dep)
    body_tags = updates.pop("llmd_image_tags", None)
    try:
        if body_tags is not None or changed:
            merged = {**({} if changed else dep.llmd_image_tags or {}), **(body_tags or {})}
            updates["llmd_image_tags"] = llmd_releases.image_tags(release, merged, pd=pd)
        if "router" in updates or changed:
            updates["router"] = _checked_router(
                updates.get("router", dep.router),
                mode="pd" if pd else "aggregated",
                engine=updates.get("engine") or dep.engine,
                release=release,
            )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _router_needs_rerender(dep, updates: dict) -> bool:
    """True when ``updates`` change what the router stack is rendered from: the release,
    the image tags or the router features."""
    if "llmd_release_id" in updates and str(updates["llmd_release_id"]) != str(dep.llmd_release_id):
        return True
    if "llmd_image_tags" in updates and updates["llmd_image_tags"] != dep.llmd_image_tags:
        return True
    return "router" in updates and updates["router"] != dep.router


def _sets_replicas(updates: dict) -> bool:
    """True when the caller chose a replica count: theirs then wins over the cluster's."""
    if updates.get("replicas") is not None:
        return True
    pools = updates.get("pd_config") or {}
    return any(isinstance(pools.get(r), dict) and pools[r].get("replicas") is not None for r in pd_serving.ROLES)


def _follow_live_replicas(dep: CustomModelDeployment, live: dict[str, dict | None]) -> None:
    """Give the row the replica counts the cluster has (a ``kubectl scale``, an autoscaler):
    a replace that sent the row's older count would silently undo them."""
    for pool, state in live.items():
        if not state or state.get("replicas") is None:
            continue
        if pool == live_changes.MAIN:
            dep.replicas = state["replicas"]
        else:
            config = dict(dep.pd_config or {})
            config[pool] = {**(config.get(pool) or {}), "replicas": state["replicas"]}
            dep.pd_config = config


async def _apply_update(
    db: AsyncSession,
    k8s: K8sClient,
    litellm: LiteLLMClient,
    dep: CustomModelDeployment,
    updates: dict,
    user: CustomUser,
    *,
    discard_live_changes: bool = False,
    seen_live_hash: str | None = None,
    keep_live_replicas: bool = True,
    reveal_live_changes: bool = True,
    convert: Literal["edit", "reapply"] | None = None,
) -> dict:
    """Set ``updates`` on the row, validate, reapply the manifests; shared by PUT and re-apply.

    The live Deployments are read once, before the row changes, and that one read decides
    what the replace must not get wrong:
    - engine values changed in the cluster are never overwritten: the apply is refused
      unless ``discard_live_changes``, and then only for the change the admin saw
      (``seen_live_hash``). ``reveal_live_changes`` puts the values in the refusal;
    - the cluster's replica counts are kept unless the caller set them (``keep_live_replicas``);
    - the replace carries that read's resourceVersion, so an edit made after it fails the
      replace instead of being lost.

    ``convert`` (internal, never a request field) says which save this is; None (a team
    operator's re-apply, a live-change discard) converts nothing. Either one moves a
    single-pool deployment without a router onto llm-d after the manifests are applied
    (``_convert_core``), with the release and tags ``updates`` name. An ``"edit"`` leaves a
    router whose features change the serving alone and warns; a ``"reapply"`` converts it and
    rolls the serving changes out with these manifests. A conversion that is refused stops the
    save only when ``updates`` name a release or tags; otherwise the save goes on without it and
    the refusal is in ``warnings``.
    """
    require_validation_editable(dep)
    registered_as = _registration_key(dep)
    live = await _read_live(k8s, dep)
    found = live_changes.detect(dep, live)
    if found and not discard_live_changes:
        raise live_changes.conflict(found, reveal=reveal_live_changes)
    if discard_live_changes and seen_live_hash is not None and seen_live_hash != (found or {}).get("live_hash"):
        raise _live_changes_moved()
    converting = convert is not None and _convertible(dep)
    if converting:  # a deployment without a router takes the release and tags for its conversion
        convert_release, convert_tags = updates.pop("llmd_release_id", None), updates.pop("llmd_image_tags", None)
    await _resolve_router_updates(db, dep, updates)
    rerender = _router_needs_rerender(dep, updates)
    previous = list(dep.storages or [])
    previous_pd = dict(dep.pd_config or {}) if dep.pd_config else None
    for field, value in updates.items():
        setattr(dep, field, value)
    conversion, warnings = None, []
    if converting:
        # Every refusal of the conversion comes here, before anything is written to the cluster.
        conversion, serving, warnings = await _save_conversion(
            db, dep, convert_release, convert_tags,
            router=updates.get("router", _RECIPE_ROUTER), serving=convert == "reapply",
        )  # fmt: skip
        for field, value in serving.items():
            setattr(dep, field, value)
    if keep_live_replicas:
        _follow_live_replicas(dep, live)  # before the rollout guard, which judges the count applied
    if pd_serving.is_pd(dep):
        try:
            dep.pd_config = pd_serving.validate_pd_config(
                dep.pd_config, engine=dep.engine, base_extra_args=dep.vllm_extra_args
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    else:
        dep.pd_config = None
    try:
        check_rollout(dep)
        pd_serving.check_kv_events(dep)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    entries = updates["storages"] if updates.get("storages") is not None else previous
    await _resolve_storages(db, dep, entries, previous=previous, previous_pd=previous_pd)
    if pd_serving.is_pd(dep) and ("gpu_type" in updates or "pd_config" in updates):
        await _apply_pool_profiles(db, dep, default_gpu_type=dep.gpu_type)
    if updates.get("gpu_type"):
        try:
            gpu_profile, gpu_label_key = await resolve_gpu_type(db, dep.cluster_id, updates["gpu_type"])
        except UnknownGpuTypeError as e:
            raise HTTPException(status_code=400, detail=str(e))
        apply_profile(dep, gpu_profile, gpu_label_key)
    dep.updated_by = user.user_id
    dep.status = "Updating"
    dep.last_synced_at = datetime.utcnow()
    await db.flush()
    await db.refresh(dep)

    # Render the router before the pods roll: a router that does not render stops the update.
    router_stack = pd_stack = None
    if rerender and aggregated_router.enabled(dep):
        router_stack = await aggregated_router.prepare(db, dep, rerender=True)
    elif rerender and pd_serving.is_pd(dep) and dep.llmd_release_id is not None:
        try:
            pd_stack = await pd_router.rerender(db, dep)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    pools = live_changes.pool_deployments(dep)
    owner = owner_of(live.get(next(iter(pools))))  # keep the selector the live Deployment was created with
    versions = {
        name: live[pool]["resource_version"]
        for pool, name in pools.items()
        if (live.get(pool) or {}).get("resource_version")
    }
    sidecar_image, sidecar_args = await llmd_releases.sidecar_for(db, dep)
    try:
        rollout = await k8s.create_or_patch(
            dep.namespace,
            build_all(dep, sidecar_image=sidecar_image, sidecar_args=sidecar_args, owner=owner),
            resource_versions=versions,
        )
    except K8sNotConfigured as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        raise _apply_error(e, dep)
    dep.live_changes = None  # the cluster now runs what the portal applied
    if found:  # only reached when discarding: say whose decision replaced the cluster's values
        await reconcile_deployments._record_event(
            db, dep, "LiveChangesDiscarded", "info", None, None,
            f"Discarded by {user.user_id}: {live_changes.summary(found)}",
        )  # fmt: skip

    if conversion is not None:
        serving_changes: ServingChanges = "apply" if convert == "reapply" else "warn"
        warnings += await _convert_core(db, dep, None, None, user, plan=conversion, serving_changes=serving_changes)
    elif aggregated_router.enabled(dep):
        # During a cutover the model's Ingress serves: the router's Ingress waits for the reconciler.
        ingress = not dep.router_cutover_pending
        if router_stack is not None:
            await aggregated_router.sync(db, dep, reserved=router_stack, ingress=ingress)
        else:
            await aggregated_router.sync(db, dep, ingress=ingress)
    elif pd_stack is not None:
        await _apply_pd_stack(db, dep, pd_stack)

    if dep.litellm_model_id and registered_as is not None and _registration_key(dep) != registered_as:
        if await _unregister(litellm, dep):
            dep.litellm_wanted = True  # the edit dropped the entry; register the new values once Ready
        else:
            warnings.append(ENTRY_NOT_REPLACED)

    return {**_serialize(dep), "rollout": rollout, "warnings": warnings + await _deploy_warnings(db, dep)}


async def _apply_pd_stack(db: AsyncSession, dep: CustomModelDeployment, stack: CustomLlmdStack) -> None:
    """Apply a re-rendered P/D router stack; its failure is reported on the row, as the aggregated router's is."""
    try:
        await llmd_stacks.apply_stack(db, stack)
    except HTTPException as exc:
        dep.router_apply_error = str(exc.detail)
        dep.status_message = dep.router_apply_error
    else:
        dep.router_apply_error = None
    await db.flush()


@router.post("/{deployment_id}/router/retry")
async def retry_aggregated_router(
    deployment_id: str,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Apply the router stack again. Success clears ``router_apply_error``; during a cutover
    that lets the reconciler try the Ingress swap again, and the stack goes without its Ingress
    because the model's Ingress still serves."""
    dep = await _deployment_or_404(db, deployment_id, for_update=True)
    if not aggregated_router.enabled(dep):
        raise HTTPException(409, "This deployment has no dedicated aggregated router")
    dep.updated_by = user.user_id
    await aggregated_router.sync(db, dep, ingress=not dep.router_cutover_pending)
    return _serialize(dep)


# ─── Convert a deployment without a router to llm-d ─────────────


class ConvertRouterRequest(BaseModel):
    llmd_release_id: str | None = None  # None = the default llm-d release
    llmd_image_tags: dict[str, str] | None = None  # per-image tag overrides; blank = the release's tag


ServingChanges = Literal["refuse", "warn", "apply"]

_RECIPE_ROUTER: Any = object()  # ``_plan_conversion``: the router of the deployment's recipe as it is now

IMAGE_TAG_KEYS = ("epp", "envoy", "sidecar")


def _check_tag_keys(tags: dict | None) -> None:
    """400 for an image tag override of an image no llm-d release can have: the three every release
    has and the slots the feature sets declare. Whether this release holds the image is checked
    once the release is read (``llmd_releases.image_tags``)."""
    slots = sorted({key for fs in llmd_features.FEATURE_SETS.values() for key in fs.images})
    keys = (*IMAGE_TAG_KEYS, *slots)
    unknown = sorted(set(tags or {}) - set(keys))
    if unknown:
        raise HTTPException(
            400, f"Unknown llm-d image tag key(s): {', '.join(unknown)}; the keys are {', '.join(keys)}"
        )


@dataclasses.dataclass(frozen=True)
class _Conversion:
    """What converting a deployment to llm-d records: the router, its release and the image tags."""

    router: dict
    release: CustomLlmdRelease
    tags: dict

    @property
    def serving_change(self) -> bool:
        """A feature that changes the serving (vLLM args, ports): the pods must roll with it."""
        features = llmd_features.get(self.release.feature_set).features
        return any(features[key].serving_change for key in self.router.get("features") or {})


def _convertible(dep) -> bool:
    """A single-pool deployment without an llm-d router: no release recorded, no cutover under way."""
    return (
        not pd_serving.is_pd(dep)
        and getattr(dep, "llmd_release_id", None) is None
        and not getattr(dep, "router_cutover_pending", False)
    )


async def _plan_conversion(db, dep, release_id, tags, *, router: Any = _RECIPE_ROUTER) -> _Conversion:
    """The router, release and tags converting ``dep`` would record. Nothing is written.

    The router is ``router``, else the current one of the deployment's recipe, else (no recipe,
    or a deleted one) the single-pool default features. It is resolved the way a deploy is
    (``_resolve_router``): the release is ``release_id``, else the default, archived ones are
    refused, and the router and the tags must fit it. The router stack is rendered once too, and
    checked the way ``aggregated_router.prepare`` will reserve it (a stack the deployment does not
    own, a name another stack holds: 409), so every refusal comes before a caller writes to the
    cluster.
    """
    if router is _RECIPE_ROUTER:
        recipe = await db.get(CustomServingRecipe, dep.recipe_id) if getattr(dep, "recipe_id", None) else None
        router = recipe.router if recipe is not None else None
    draft = types.SimpleNamespace(
        router=router, recipe_id=None, llmd_release_id=release_id, llmd_image_tags=tags,
        serving_mode="aggregated", engine=dep.engine or "vllm",
    )
    router, release, tags = await _resolve_router(db, draft)
    row = recipe_reapply.proposed_row(dep, {"router": router, "llmd_release_id": release.id, "llmd_image_tags": tags})
    try:
        stack = aggregated_router.stack_for(row, release)
    except ValueError as exc:
        raise HTTPException(400, f"The llm-d router does not render: {exc}") from exc
    await aggregated_router.check_reservable(db, row, stack)
    return _Conversion(router, release, tags)


async def _conversion_for(
    db, row, release_id, tags, *, router: Any = _RECIPE_ROUTER, serving: bool = False
) -> tuple[_Conversion, dict]:
    """``(plan, serving_fields)``: ``_plan_conversion``, and with ``serving`` the fields
    (``engine_args``, ``runtime``) a router whose features change the serving adds, worked out
    and checked on a copy of ``row``. Every refusal is an HTTPException; ``row`` is not changed."""
    plan = await _plan_conversion(db, row, release_id, tags, router=router)
    if not (serving and plan.serving_change):
        return plan, {}
    draft = recipe_reapply.proposed_row(row, {})
    try:
        llmd_features.apply_serving_requirements(draft, plan.router)
        draft.runtime = pd_serving.validate_runtime(draft.runtime)
        pd_serving.check_kv_events(draft)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return plan, {"engine_args": draft.engine_args, "runtime": draft.runtime}


async def _save_conversion(
    db, row, release_id, tags, *, router: Any, serving: bool
) -> tuple[_Conversion | None, dict, list[str]]:
    """``(plan, serving_fields, warnings)`` for an edit save or a re-apply that converts ``row``.

    A save that names a release or tags asked for this conversion, so its refusal is raised. Any
    other save goes on without the conversion: the plan is None and the refusal is the warning.
    """
    try:
        plan, fields = await _conversion_for(db, row, release_id, tags, router=router, serving=serving)
    except HTTPException as exc:
        if release_id is not None or tags:
            raise
        return None, {}, [f"{NOT_CONVERTED}{exc.detail}"]
    return plan, fields, []


async def _check_pod_labels(db: AsyncSession, dep: CustomModelDeployment) -> None:
    """400 unless the live model Deployment's pod template carries the ``llm-d.ai/model`` label the
    router selects by. The convert button never rolls the pods; an edit save or a re-apply does,
    and relabels them on the way."""
    k8s = await k8s_for_cluster(db, dep.cluster_id)
    live = (await _read_live(k8s, dep)).get(live_changes.MAIN)
    if live is None:
        raise HTTPException(400, "The deployment's Kubernetes Deployment is not in the cluster")
    if (live.get("template_labels") or {}).get(LABEL_LLMD_MODEL) != model_label(dep.model_name):
        raise HTTPException(400, PODS_PREDATE_LLMD_LABELS)


async def _convert_core(
    db: AsyncSession, dep: CustomModelDeployment, release_id: str | None, tags: dict | None, user: CustomUser,
    *, plan: _Conversion | None = None, serving_changes: ServingChanges = "refuse",
) -> list[str]:
    """Move ``dep``, a single-pool deployment without a router, onto llm-d: the first of two steps.

    Records the router, the release and the tags (``plan``, else ``_plan_conversion``), marks the
    cutover pending and applies the router stack without its Ingress. The model's Ingress keeps
    the traffic until the reconciler swaps the two (``reconcile_deployments._cutover_router``).

    A router whose features change the serving is converted only with ``serving_changes="apply"``
    (a recipe re-apply, which rolls those changes out with its own manifests). ``"refuse"`` is a
    400 with the guidance to re-apply; ``"warn"`` converts nothing and returns the guidance.
    Returns the warnings.
    """
    plan = plan or await _plan_conversion(db, dep, release_id, tags)
    if plan.serving_change and serving_changes != "apply":
        if serving_changes == "refuse":
            raise HTTPException(400, SERVING_CHANGE_GUIDANCE)
        return [SERVING_CHANGE_GUIDANCE]
    dep.router, dep.llmd_release_id, dep.llmd_image_tags = plan.router, plan.release.id, plan.tags
    dep.router_cutover_pending = True
    dep.updated_by = user.user_id
    await db.flush()
    stack = await aggregated_router.prepare(db, dep, rerender=True)
    await reconcile_deployments._record_event(
        db, dep, "RouterConversionStarted", "info", None, None,
        f"{user.user_id} moved the deployment to llm-d release '{plan.release.name}'; "
        "the model's Ingress serves until the router is Synced and Healthy",
    )  # fmt: skip
    await aggregated_router.sync(db, dep, reserved=stack, ingress=False)
    return []


@router.post("/{deployment_id}/router/convert")
async def convert_router(
    deployment_id: str,
    body: ConvertRouterRequest,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Give a running single-pool deployment without a router its llm-d router.

    The router stack is created and applied; the model's Ingress is left as it is and the
    reconciler swaps it for the router's once the router is Synced and Healthy. A router stack
    that Argo CD refuses is reported in ``router_apply_error`` (``/router/retry`` applies it again).
    The pods are not touched, so they must already carry the label the router selects by.
    """
    _check_tag_keys(body.llmd_image_tags)
    dep = await _deployment_or_404(db, deployment_id, for_update=True)
    if pd_serving.is_pd(dep):
        raise HTTPException(400, "A prefill/decode deployment has its llm-d router from the start")
    if dep.llmd_release_id is not None or dep.router_cutover_pending:
        raise HTTPException(409, "This deployment already has an llm-d router")
    plan = await _plan_conversion(db, dep, body.llmd_release_id, body.llmd_image_tags)
    await _check_pod_labels(db, dep)
    await _convert_core(db, dep, None, None, user, plan=plan)
    return _serialize(dep)


# ─── Re-apply a recipe ──────────────────────────────────────────


class ReapplyRequest(BaseModel):
    recipe_id: str | None = None  # None = the deployment's own recipe


async def _deployment_or_404(
    db: AsyncSession, deployment_id: str, *, for_update: bool = False
) -> CustomModelDeployment:
    query = select(CustomModelDeployment).where(CustomModelDeployment.id == uuid.UUID(deployment_id))
    if for_update:
        query = query.with_for_update()
    result = await db.execute(query)
    dep = result.scalar_one_or_none()
    if not dep:
        raise HTTPException(status_code=404, detail="Deployment not found")
    if for_update:
        require_validation_editable(dep)
    return dep


def require_validation_editable(dep):
    if getattr(dep, "validation_state", None) in ("candidate", "retired"):
        raise HTTPException(409, "Manage this validation deployment from its recipe validation job")


async def _recipe_for(db: AsyncSession, dep: CustomModelDeployment, recipe_id: str | None) -> CustomServingRecipe:
    """The recipe to apply: the given one, else the deployment's; it must share the serving mode."""
    rid = recipe_id or (str(dep.recipe_id) if dep.recipe_id else None)
    if not rid:
        raise HTTPException(status_code=404, detail="Deployment is not linked to a recipe; pick one")
    try:
        key = uuid.UUID(rid)
    except ValueError:
        raise HTTPException(status_code=404, detail="Recipe not found")
    recipe = await db.get(CustomServingRecipe, key)
    if recipe is None:
        raise HTTPException(status_code=404, detail="Recipe not found")
    recipe_mode = getattr(recipe, "serving_mode", None) or "aggregated"
    dep_mode = dep.serving_mode or "aggregated"
    if recipe_mode != dep_mode:
        raise HTTPException(
            status_code=409,
            detail=f"Recipe serving mode '{recipe_mode}' differs from the deployment's '{dep_mode}'; redeploy instead",
        )
    return recipe


async def _proposed(db: AsyncSession, dep: CustomModelDeployment, recipe: CustomServingRecipe) -> tuple[dict, Any]:
    """``(values, proposed_row)``: the recipe's values with the deployment's GPU profile
    folded into the placement (base and P/D pools) exactly as ``_apply_update`` will,
    so the diff compares what would be stored, not the recipe's bare selector."""
    values = recipe_reapply.recipe_values(recipe, dep)
    proposed = recipe_reapply.proposed_row(dep, values)
    if pd_serving.is_pd(proposed):
        await _apply_pool_profiles(db, proposed, default_gpu_type=dep.gpu_type)
    if dep.gpu_type:
        try:
            gpu_profile, gpu_label_key = await resolve_gpu_type(db, dep.cluster_id, dep.gpu_type)
        except UnknownGpuTypeError as e:
            raise HTTPException(status_code=400, detail=str(e))
        apply_profile(proposed, gpu_profile, gpu_label_key)
    for field in ("node_selector", "tolerations", "gpu_resource_key", "pd_config"):
        values[field] = getattr(proposed, field)
    return values, proposed


async def _proposed_manifests(db: AsyncSession, dep: CustomModelDeployment, values: dict, proposed: Any) -> list[dict]:
    """What the re-apply would send to K8s: ``proposed`` with the P/D settings normalised,
    the recipe's storages resolved against the deployment's, as ``_apply_update`` does, and
    the common pod label / annotation rules in settings now.
    ValueError when the re-apply would be refused (an unbound storage, a portal-managed flag)."""
    row = types.SimpleNamespace(**{**vars(proposed), **await load_deployment_copy(db)})
    if pd_serving.is_pd(row):
        row.pd_config = pd_serving.validate_pd_config(
            row.pd_config, engine=row.engine, base_extra_args=row.vllm_extra_args
        )
    row.storages = await resolve_entries(
        db, values["storages"], dep.cluster_id, dep.namespace, previous=list(dep.storages or [])
    )
    if pd_serving.is_pd(row):
        row.pd_config = await resolve_pool_storages(
            db, row.pd_config, dep.cluster_id, dep.namespace, previous=dict(dep.pd_config) if dep.pd_config else None
        )
    sidecar_image, sidecar_args = await llmd_releases.sidecar_for(db, dep)  # a re-apply keeps the release
    return build_all(row, sidecar_image=sidecar_image, sidecar_args=sidecar_args)


@router.get("/{deployment_id}/recipe-diff")
async def recipe_diff(
    deployment_id: str,
    recipe_id: str | None = None,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """What re-applying the recipe would change, and what the rollout needs.

    ``manifests`` compares the K8s manifests line by line, both sides rendered from
    the portal's rows (with the same owner label), so only the apply's changes show.
    """
    dep = await _deployment_or_404(db, deployment_id)
    recipe = await _recipe_for(db, dep, recipe_id)
    return await deployment_recipe_diff(db, dep, recipe)


async def _reapply_conversion(db: AsyncSession, values: dict, proposed: Any) -> tuple[_Conversion | None, list[str]]:
    """``(plan, warnings)``: the conversion an admin's re-apply gives a deployment without a router,
    folded into ``values`` and ``proposed`` as ``_apply_update`` will: the recipe's router normalised
    for the default release, its serving changes, and a pending cutover (the model's Ingress stays).
    A refused conversion leaves both alone: the re-apply goes on without it and says why."""
    plan, serving, warnings = await _save_conversion(
        db, proposed, None, None, router=values.get("router"), serving=True
    )
    if plan is None:
        return None, warnings
    for field, value in serving.items():
        setattr(proposed, field, value)
        values[field] = value
    values["router"] = proposed.router = plan.router
    proposed.llmd_release_id, proposed.llmd_image_tags = plan.release.id, plan.tags
    proposed.router_cutover_pending = True
    return plan, warnings


async def deployment_recipe_diff(db: AsyncSession, dep: CustomModelDeployment, recipe: CustomServingRecipe) -> dict:
    """What an admin's re-apply of ``recipe`` would change (the recipe-diff endpoint, the MCP preview).
    ``warnings`` says why a deployment without a router would not move onto llm-d with it."""
    values, proposed = await _proposed(db, dep, recipe)
    try:
        check_rollout(proposed)
        blocked = None
    except ValueError as e:
        blocked = str(e)
    warnings: list[str] = []
    try:
        # A deployment without a router moves onto llm-d with the re-apply: its new router shows.
        conversion = None
        if _convertible(dep):
            conversion, warnings = await _reapply_conversion(db, values, proposed)
        after_manifests = await _proposed_manifests(db, dep, values, proposed)
        sidecar_image, sidecar_args = await llmd_releases.sidecar_for(db, dep)
        current_manifests = build_all(dep, sidecar_image=sidecar_image, sidecar_args=sidecar_args)
        if aggregated_router.enabled(dep):
            try:
                release = await llmd_releases.resolve(db, dep.llmd_release_id, for_new=False)
            except HTTPException as e:  # the recorded release is gone: show why instead of failing
                raise ValueError(f"The deployment's llm-d release does not resolve: {e.detail}") from e
            # Before is what is deployed (the stored stack keeps older values until a re-render);
            # after is a fresh render with the recipe's router.
            stored = await db.get(CustomLlmdStack, dep.router_stack_id) if dep.router_stack_id else None
            proposed.router = _checked_router(
                proposed.router, mode="aggregated", engine=proposed.engine, release=release
            )
            current = stored or aggregated_router.stack_for(dep, release, validate_targets=False)
            after = aggregated_router.stack_for(proposed, release, validate_targets=False)
            for stack, manifests in ((current, current_manifests), (after, after_manifests)):
                manifests.append(llmd_stacks.ingress_for(stack))
                manifests.append({"kind": "values.yaml", "metadata": {"name": stack.name}, **stack.values_snapshot})
        elif conversion is not None:
            # Only the new router's values: its Ingress waits for the reconciler's cutover.
            after = aggregated_router.stack_for(proposed, conversion.release, validate_targets=False)
            after_manifests.append({"kind": "values.yaml", "metadata": {"name": after.name}, **after.values_snapshot})
        # The applied-engine record repeats the container, which the diff already shows.
        manifests = manifest_diff.manifest_diffs(
            engine_record.without_record(current_manifests), engine_record.without_record(after_manifests)
        )
    except ValueError as e:
        blocked = blocked or str(e)
        manifests = []
    before, after = _registration_key(dep), _registration_key(proposed)
    return {
        "recipe": {"id": str(recipe.id), "name": recipe.name},
        "changes": recipe_reapply.changes(dep, values),
        "manifests": manifests,
        "rollout": {
            "mode": serving_rollout.mode(proposed.runtime),
            "extra_gpus": serving_rollout.surge_gpus(proposed),
            "gpu_resource_key": proposed.gpu_resource_key,
            "blocked": blocked,
        },
        "reregister": before is not None and after is not None and before != after,
        "warnings": warnings,
    }


@router.post("/{deployment_id}/reapply")
async def reapply_recipe(
    deployment_id: str,
    body: ReapplyRequest,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    """Overlay the recipe's serving fields on the deployment and roll it (same path as PUT).

    Instance fields (names, cluster, namespace, replicas, ingress, GPU type) stay;
    the GPU type's profile is applied again over the recipe's placement.
    """
    dep = await _deployment_or_404(db, deployment_id, for_update=True)
    recipe = await _recipe_for(db, dep, body.recipe_id)
    return await apply_deployment_recipe(db, dep, recipe, litellm, user, convert=True)


async def apply_deployment_recipe(
    db: AsyncSession, dep: CustomModelDeployment, recipe: CustomServingRecipe, litellm: LiteLLMClient, user: CustomUser,
    *, reveal_live_changes: bool = True, convert: bool = False,
) -> dict:  # fmt: skip
    """Apply to the caller's row-locked deployment and link the recipe in the same transaction.

    ``reveal_live_changes`` is False for team operators: a refusal for engine values changed
    in the cluster then says so without the values. ``convert`` is True only for an admin (the
    re-apply endpoint, the admin MCP): a deployment without a router then moves onto llm-d with
    the re-apply. An admin decides when a running deployment changes how it is routed.
    """
    require_validation_editable(dep)
    k8s = await k8s_for_cluster(db, dep.cluster_id)
    resolved, _ = await _proposed(db, dep, recipe)
    changed = [c["field"] for c in recipe_reapply.changes(dep, resolved)]
    values = recipe_reapply.recipe_values(recipe, dep)  # _apply_update folds the profile in itself
    if dep.gpu_type:
        values["gpu_type"] = dep.gpu_type
    # The common pod labels / annotations as set now (create and re-apply take them;
    # a plain update keeps the copy).
    copy = await load_deployment_copy(db)
    values.update(copy)
    changed += [field for field, rules in copy.items() if rules != (getattr(dep, field) or None)]
    dep.recipe_id = recipe.id
    out = await _apply_update(
        db, k8s, litellm, dep, values, user,
        reveal_live_changes=reveal_live_changes, convert="reapply" if convert else None,
    )  # fmt: skip
    await reconcile_deployments._record_event(
        db,
        dep,
        "RecipeApplied",
        "info",
        None,
        None,
        f"Re-applied recipe '{recipe.name}': {', '.join(changed) or 'no field changes'}",
    )
    await db.flush()
    return out


class LiveChangesRequest(BaseModel):
    """The change an admin reviewed (``live_changes.live_hash``): nothing is done for another one."""

    live_hash: str = Field(min_length=1, max_length=64)


async def _read_live(k8s: K8sClient, dep: CustomModelDeployment) -> dict[str, dict | None]:
    try:
        return await live_changes.read_live(k8s, dep)
    except K8sNotConfigured as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        raise _apply_error(e, dep)


async def _restore_records(
    k8s: K8sClient, dep: CustomModelDeployment, written: list[tuple[str, str | None, str | None]]
) -> None:
    """Put back the applied-engine records (and their hashes) an import that did not finish has rewritten.

    A record that already says "the cluster has this" next to a row that never took the
    values would hide the change, and the next apply would overwrite it unseen.
    """
    for name, previous, previous_hash in written:
        try:
            await k8s.patch_deployment_metadata(
                dep.namespace,
                name,
                {
                    "annotations": {engine_record.ANNOTATION: previous},
                    "labels": {engine_record.LABEL: previous_hash},
                },
            )
        except Exception:
            logger.exception(
                "Could not restore the applied-engine record of %s/%s; its live changes may read as imported",
                dep.namespace,
                name,
            )


@router.post("/{deployment_id}/live-changes/import")
async def import_live_changes(
    deployment_id: str,
    body: LiveChangesRequest,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Take the engine values that were changed in the cluster into this deployment.

    The row gets the values and each changed Deployment's record is rewritten to what the
    cluster runs. The pod template is not touched, so no pod restarts. The recipe is not
    changed: a later recipe re-apply shows the imported values as differences from it.

    Refused when the row could not render a changed value again, and when the change
    would alter how LiteLLM reaches the model (that needs the registration to follow).
    """
    dep = await _deployment_or_404(db, deployment_id, for_update=True)
    k8s = await k8s_for_cluster(db, dep.cluster_id)
    live = await _read_live(k8s, dep)
    found = live_changes.detect(dep, live)
    if not found or found["live_hash"] != body.live_hash:
        raise _live_changes_moved()
    try:
        updates = live_change_import.import_updates(dep, found)
        row = recipe_reapply.proposed_row(dep, updates)
        validate_engine_args(row.engine_args)
        validate_port_flag(row.vllm_extra_args)
        if pd_serving.is_pd(row):
            row.pd_config = pd_serving.validate_pd_config(
                row.pd_config, engine=row.engine, base_extra_args=row.vllm_extra_args
            )
            if "pd_config" in updates:
                updates["pd_config"] = row.pd_config
        items = live_change_import.unexpressed(dep, row, found, live)
    except live_change_import.Unexpressible as e:
        items = e.items
    except ValueError as e:
        items = [str(e)]
    if items:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "live_changes_unexpressible",
                "message": "The deployment cannot express these changes; discard them or change the deployment instead",
                "items": items,
            },
        )
    if _registration_key(row) != _registration_key(dep):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "live_changes_registration",
                "message": "These changes would change how LiteLLM reaches the model; "
                "discard them or change the deployment instead",
            },
        )
    records = live_change_import.live_records(row, found, live)
    for field, value in updates.items():
        setattr(dep, field, value)
    dep.live_changes = None
    dep.updated_by = user.user_id
    await reconcile_deployments._record_event(
        db, dep, "LiveChangesImported", "info", None, None,
        f"Imported by {user.user_id}: {live_changes.summary(found)}",
    )  # fmt: skip
    await db.flush()

    pools = live_changes.pool_deployments(dep)
    written: list[tuple[str, str | None, str | None]] = []
    try:
        for pool in found["pools"]:
            state = live[pool]
            await k8s.patch_deployment_metadata(
                dep.namespace,
                pools[pool],
                engine_record.metadata_for(records[pool]),
                resource_version=state["resource_version"],  # an edit made after the read fails the import
            )
            written.append((pools[pool], state.get("applied_engine"), state.get("applied_engine_hash")))
    except Exception as e:
        await _restore_records(k8s, dep, written)
        if isinstance(e, K8sNotConfigured):
            raise HTTPException(status_code=503, detail=str(e))
        raise _apply_error(e, dep)
    try:
        await db.commit()  # the records already say "imported": the row must be saved or they go back
    except Exception:
        await _restore_records(k8s, dep, written)
        raise
    return _serialize(dep)


@router.post("/{deployment_id}/live-changes/discard")
async def discard_live_changes(
    deployment_id: str,
    body: LiveChangesRequest,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    """Replace the engine values that were changed in the cluster with the portal's.

    An apply of the deployment as it is, allowed to overwrite: the pods roll back to the
    portal's values. Only for the change the admin reviewed; the cluster's replica counts stay.
    """
    dep = await _deployment_or_404(db, deployment_id, for_update=True)
    k8s = await k8s_for_cluster(db, dep.cluster_id)
    return await _apply_update(
        db, k8s, litellm, dep, {}, user, discard_live_changes=True, seen_live_hash=body.live_hash
    )


@router.delete("/{deployment_id}")
async def delete_deployment(
    deployment_id: str,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
    litellm: LiteLLMClient = Depends(get_litellm_client),
) -> dict:
    dep = await _deployment_or_404(db, deployment_id, for_update=True)
    return await remove_deployment(db, litellm, dep)


async def remove_deployment(
    db: AsyncSession, litellm: LiteLLMClient, dep: CustomModelDeployment, *, strict_cleanup: bool = False
) -> dict:
    require_validation_editable(dep)
    k8s = await k8s_for_cluster(db, dep.cluster_id)
    try:
        await k8s.delete(dep.namespace, k8s_resource_names(dep))
    except K8sNotConfigured as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as exc:
        if strict_cleanup or aggregated_router.enabled(dep):
            raise _apply_error(exc, dep) from exc
        logger.exception("K8s delete failed for %s", dep.model_name)
        # Continue to delete the row — orphan K8s resources are easier to clean than orphan DB rows.

    if getattr(dep, "router_stack_created", False) and getattr(dep, "router_stack_id", None):
        # The portal created this router for the serving; take it down with it.
        stack = await db.get(CustomLlmdStack, dep.router_stack_id)
        if stack is not None:
            try:
                if strict_cleanup or aggregated_router.enabled(dep):
                    await llmd_stacks.delete_stack(db, stack, require_ingress_cleanup=True)
                else:
                    await llmd_stacks.delete_stack(db, stack)
            except HTTPException as e:
                if strict_cleanup or aggregated_router.enabled(dep):
                    raise
                logger.warning("Router stack %s delete failed: %s", stack.name, e.detail)

    await db.delete(dep)
    if dep.litellm_model_id and not await remove_entry(litellm, dep.litellm_model_id):
        # Raising rolls the row deletion back, so the entry never outlives its deployment.
        raise HTTPException(
            status_code=502,
            detail="Could not remove the deployment's LiteLLM registration. Its cluster objects may already be "
            "gone and LiteLLM may still route to it. Delete the deployment again to finish.",
        )
    return {"deleted": True, "id": str(dep.id)}


# ─── Deployment events (status transitions + alerts) ────────────


def _serialize_event(e) -> dict:
    return {
        "id": str(e.id),
        "deployment_id": str(e.deployment_id),
        "event_type": e.event_type,
        "severity": e.severity,
        "from_status": e.from_status,
        "to_status": e.to_status,
        "message": e.message,
        "seen": e.seen,
        "alert_sent": e.alert_sent,
        "created_at": e.created_at.isoformat() if e.created_at else None,
    }


@router.get("/{deployment_id}/events")
async def list_deployment_events(
    deployment_id: str,
    limit: int = 100,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Most-recent-first list of status events for one deployment."""
    from app.db.models.custom_model_deployment_event import CustomModelDeploymentEvent

    result = await db.execute(
        select(CustomModelDeploymentEvent)
        .where(CustomModelDeploymentEvent.deployment_id == uuid.UUID(deployment_id))
        .order_by(CustomModelDeploymentEvent.created_at.desc())
        .limit(min(limit, 500))
    )
    return {"events": [_serialize_event(e) for e in result.scalars().all()]}


@router.post("/{deployment_id}/events/{event_id}/ack")
async def ack_deployment_event(
    deployment_id: str,
    event_id: str,
    user: CustomUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Mark a single event as seen so the UI can hide it from unread badges."""
    from app.db.models.custom_model_deployment_event import CustomModelDeploymentEvent

    result = await db.execute(
        select(CustomModelDeploymentEvent).where(CustomModelDeploymentEvent.id == uuid.UUID(event_id))
    )
    event = result.scalar_one_or_none()
    if not event or str(event.deployment_id) != deployment_id:
        raise HTTPException(status_code=404, detail="Event not found")
    event.seen = True
    await db.flush()
    return _serialize_event(event)
