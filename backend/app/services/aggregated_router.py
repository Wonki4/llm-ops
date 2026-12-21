"""Render the dedicated llm-d stack for a single-pool deployment.

Every single-pool deployment that records an llm-d release has its own router. Its Helm
values come from ``llmd_render.router_values``: the release's bundle and images, the
router features the deployment copied from its recipe and the image tags it chose.
"""

import copy
import hashlib
import uuid

from fastapi import HTTPException
from sqlalchemy import select

from app.db.models.custom_llmd_stack import CustomLlmdStack
from app.services import llmd_releases, llmd_render, llmd_stacks, pd_serving
from app.services.litellm_registration import served_model_name
from app.services.llmd_manifests import LABEL_LLMD_MODEL, argo_app_name_for, deep_merge
from app.services.serving_engines import serving_port
from app.services.serving_names import model_label, model_stem

# Stack columns a full render sets from the release and the deployment's tags.
_RELEASE_COLUMNS = (
    "chart_repo", "chart_name", "chart_version", "epp_registry", "epp_repository", "epp_tag", "llmd_release_id",
)


def enabled(dep) -> bool:
    """A single-pool deployment that records an llm-d release has its own router."""
    return not pd_serving.is_pd(dep) and getattr(dep, "llmd_release_id", None) is not None


def routed(dep) -> bool:
    return enabled(dep) or pd_serving.is_pd(dep)


def stack_name(dep) -> str:
    # Keep the generated release unique even when different model names sanitise to the same stem.
    digest = hashlib.sha256(dep.model_name.encode()).hexdigest()[:10]
    return f"{model_stem(dep.model_name)[:15]}-{digest}-router"


def _model_servers(dep) -> dict:
    """The portal-owned target of the router: this deployment's pods on its engine port."""
    return {
        "matchLabels": {LABEL_LLMD_MODEL: model_label(dep.model_name)},
        "targetPorts": [{"number": serving_port(dep)}],
        "type": dep.engine or "vllm",
    }


def _scope_envoy_config(proxy: dict, release: str) -> None:
    # The chart otherwise creates and mounts "envoy" for every release in the namespace.
    config_name = f"{release}-envoy"
    config = proxy.setdefault("configMap", {})
    volumes = proxy.setdefault("volumes", [])
    if not isinstance(config, dict) or not isinstance(volumes, list) or not all(isinstance(v, dict) for v in volumes):
        raise ValueError("router.proxy needs a configMap mapping and a list of volumes")
    config["name"] = config_name
    for volume in volumes:
        if volume.get("name") == "config":
            if not isinstance(volume.get("configMap"), dict):
                raise ValueError("The Envoy config volume must mount the deployment's ConfigMap")
            volume["configMap"]["name"] = config_name
            break
    else:
        volumes.append({"name": "config", "configMap": {"name": config_name}})


def _check_targets(router: dict, dep) -> None:
    """The rendered values reach this deployment's pods through a standalone EPP with an Envoy sidecar.

    The target keys are portal-owned, but the recipe's extra values can still turn the proxy
    or the InferencePool into something the deployment's entry cannot use.
    """
    proxy = router.get("proxy")
    pool = router.get("inferencePool")
    if (
        not isinstance(proxy, dict)
        or not isinstance(pool, dict)
        or proxy.get("mode", "sidecar") != "sidecar"
        or proxy.get("proxyType", "envoy") != "envoy"
        or proxy.get("enabled", True) is not True
        or pool.get("create") is not False
    ):
        raise ValueError("Aggregated routing requires standalone EPP with an Envoy sidecar")
    servers = router.get("modelServers") or {}
    want = _model_servers(dep)
    if servers.get("matchLabels") != want["matchLabels"] or servers.get("targetPorts") != want["targetPorts"]:
        raise ValueError(f"router.modelServers must select this deployment on port {serving_port(dep)}")


def stack_for(dep, release, *, validate_targets=True) -> CustomLlmdStack:
    """The router stack ``dep`` gets from ``release``: values from ``llmd_render.router_values``,
    chart and EPP columns from the release and the deployment's tags. ValueError when the
    router does not render for the release, or (``validate_targets``) does not reach ``dep``."""
    tags = dep.llmd_image_tags or llmd_releases.image_tags(release, None, pd=False)
    values = llmd_render.router_values(
        router=dep.router, mode="aggregated", release=release, tags=tags, model_name=dep.model_name,
        engine=dep.engine or "vllm", port=serving_port(dep), served_model=served_model_name(dep),
    )
    router = values["router"]
    if validate_targets:
        _check_targets(router, dep)
    name = stack_name(dep)
    argo_name = argo_app_name_for(name)
    _scope_envoy_config(router.setdefault("proxy", {}), argo_name)
    epp = llmd_releases.images(release, tags)["epp"]
    return CustomLlmdStack(
        chart_repo=release.chart_repo,
        chart_name=release.chart_name,
        chart_version=release.chart_version,
        epp_registry=epp["registry"],
        epp_repository=epp["repository"],
        epp_tag=epp["tag"],
        llmd_release_id=release.id,
        name=name,
        target_model_name=dep.model_name,
        cluster_id=dep.cluster_id,
        namespace=dep.namespace,
        argo_app_name=argo_name,
        helm_values=values,
        values_snapshot=copy.deepcopy(values),
        ingress_host=dep.ingress_host,
        ingress_class=dep.ingress_class,
        ingress_path=dep.ingress_path,
        direct_route_enabled=False,
    )


async def _render(db, dep) -> CustomLlmdStack:
    release = await llmd_releases.resolve(db, dep.llmd_release_id, for_new=False)
    try:
        return stack_for(dep, release)
    except ValueError as exc:
        raise HTTPException(400, f"The llm-d router does not render: {exc}") from exc


async def _owned_stack(db, dep) -> CustomLlmdStack:
    """The router stack ``dep`` records; 409 unless ``dep`` created it and it carries its name."""
    stack = await db.get(CustomLlmdStack, dep.router_stack_id)
    if not stack or not dep.router_stack_created or stack.name != stack_name(dep):
        raise HTTPException(409, "Deployment does not own the requested router")
    return stack


async def _check_name_free(db, desired: CustomLlmdStack) -> None:
    """409 when another stack already has ``desired``'s Argo CD Application name."""
    collision = await db.scalar(
        select(CustomLlmdStack.id).where(CustomLlmdStack.argo_app_name == desired.argo_app_name)
    )
    if collision:
        raise HTTPException(409, f"Router release {desired.argo_app_name} already exists")


async def check_reservable(db, dep, desired: CustomLlmdStack) -> None:
    """Refuse what ``prepare`` would refuse for ``dep``, writing nothing: a recorded stack ``dep``
    does not own, or, for a new one (``desired``, its render), a name another stack holds."""
    if dep.router_stack_id:
        await _owned_stack(db, dep)
    else:
        await _check_name_free(db, desired)


async def prepare(db, dep, *, rerender: bool = False) -> CustomLlmdStack:
    """Reserve before writing Kubernetes resources; retries keep the same stack identity.

    A new stack renders from the deployment's release. An existing one keeps its chart,
    images and values, with only ``router.modelServers`` following the deployment, unless
    ``rerender``: then values, chart, EPP columns and release are replaced by a new render.
    """
    if dep.router_stack_id:
        stack = await _owned_stack(db, dep)
        if rerender:
            desired = await _render(db, dep)
            stack.helm_values = desired.helm_values
            stack.values_snapshot = desired.values_snapshot
            for column in _RELEASE_COLUMNS:
                setattr(stack, column, getattr(desired, column))
        else:
            # Repair and port changes retain the Helm chart, images and resources
            # provisioned for this deployment, including stacks from older versions.
            patch = {"router": {"modelServers": _model_servers(dep)}}
            stack.helm_values = deep_merge(stack.helm_values, patch)
            stack.values_snapshot = deep_merge(stack.values_snapshot, patch)
        stack.ingress_host = dep.ingress_host
        stack.ingress_path = dep.ingress_path
        stack.ingress_class = dep.ingress_class
    else:
        desired = await _render(db, dep)
        await _check_name_free(db, desired)
        stack = desired
        stack.id, stack.created_by = uuid.uuid4(), dep.updated_by
        db.add(stack)
        await db.flush()
        dep.router_stack_id, dep.router_stack_created = stack.id, True
    stack.updated_by = dep.updated_by
    await db.flush()
    return stack


async def sync(db, dep, *, reserved=None, ingress: bool = True):
    """Apply the router stack. ``ingress=False`` applies only its Argo CD Application."""
    stack = reserved if reserved is not None else await prepare(db, dep)
    try:
        await llmd_stacks.apply_stack(db, stack, ingress=ingress)
    except HTTPException as exc:
        dep.router_apply_error = str(exc.detail)
        dep.status_message = dep.router_apply_error
    else:
        dep.router_apply_error = None
        dep.status_message = None
    await db.flush()
    await db.refresh(dep)
