"""Serving recovery operations invoked inside the authenticated MCP database session."""

import asyncio
import hashlib
import json
import uuid
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit

from fastapi import HTTPException
from kubernetes_asyncio.client.exceptions import ApiException
from pydantic import BaseModel
from sqlalchemy import select

from app.api import deployment_registration
from app.api import model_deployments as deployments
from app.api import serving_recipes as recipes
from app.api.recipe_deployment import DeployTarget, deploy_body
from app.clients.litellm import deployment_base_prices, get_litellm_client
from app.db.models.custom_llmd_stack import CustomLlmdStack
from app.db.models.custom_model_deployment import CustomModelDeployment
from app.db.models.custom_serving_recipe import CustomServingRecipe
from app.services import aggregated_router, llmd_stacks, pd_serving, recipe_reapply
from app.services.clusters import k8s_for_cluster
from app.services.deployment_status import classify
from app.services.litellm_registration import (
    _http_base,
    litellm_name,
    registration,
    registration_preview,
    registration_prices,
    registration_state,
)
from app.services.llmd_manifests import llmd_service_name
from app.services.model_deployment_manifests import k8s_resource_names
from app.services.serving_diagnostics import workload_diagnostics

Role = Literal["aggregated", "prefill", "decode", "router"]


async def create_recipe(body, user, db):
    return await recipes.create_recipe(recipes.CreateRecipeBody(**body.model_dump()), user, db)


async def preview_deployment(recipe_id, target: DeployTarget, user, db):
    recipe = await recipes.get_recipe(recipe_id, user, db)
    body = deploy_body(recipe, target)
    return await deployments.preview_deployment_registration(body, user=user, db=db)


async def deploy(recipe_id, target: DeployTarget, user, db):
    recipe = await recipes.get_recipe(recipe_id, user, db)
    return await deployments.create_deployment(deploy_body(recipe, target), user, db)


def merge_patch(current, patch):
    """JSON Merge Patch: nested objects merge, null removes a key, arrays replace."""
    if not isinstance(patch, dict):
        return patch
    result = dict(current) if isinstance(current, dict) else {}
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = merge_patch(result.get(key), value)
    return result


async def update_recipe(recipe_id, patch, user, db):
    unknown = patch.keys() - recipes.RecipeBody.model_fields.keys()
    if unknown:
        raise ValueError(f"Unknown recipe fields: {sorted(unknown)}")
    # Read under a row lock so concurrent patches merge onto the latest saved values.
    recipe = await db.get(CustomServingRecipe, uuid.UUID(recipe_id), with_for_update=True)
    if recipe is None:
        raise HTTPException(404, "Recipe not found")
    source = recipes._serialize(recipe)
    current = {key: source[key] for key in recipes.RecipeBody.model_fields}
    body = recipes.RecipeBody.model_validate(merge_patch(current, patch))
    fields = set(patch)
    if body.serving_mode != current["serving_mode"]:
        # RecipeBody initializes or clears the PD settings when switching modes.
        fields.add("pd_config")
        if "router" not in patch:
            body.router = None  # the old mode's router features do not carry over
    return await recipes.save_recipe_update(recipe, body, user, db, fields=fields)


async def recovery_recipe(deployment_id, patch, user, db, *, preview_id=None):
    """Patch the linked shared recipe and roll only the deployment named in the preview."""
    applying = preview_id is not None
    dep = await deployments._deployment_or_404(db, deployment_id, for_update=applying)
    if not dep.recipe_id:
        raise HTTPException(409, "Deployment has no linked recipe")
    recipe = await db.get(CustomServingRecipe, dep.recipe_id, with_for_update=applying)
    if recipe is None or (recipe.serving_mode or "aggregated") != (dep.serving_mode or "aggregated"):
        raise HTTPException(409, "Linked recipe is missing or its serving mode differs")

    unknown = patch.keys() - set(recipe_reapply.RECIPE_FIELDS)
    if unknown:
        raise ValueError(f"Fields outside the deployment recipe: {sorted(unknown)}")
    source = recipes._serialize(recipe)
    fields = {k: source[k] for k in recipes.RecipeBody.model_fields}
    merged = merge_patch(fields, patch)
    body = recipes.RecipeBody.model_validate(merged)
    old_pd, new_pd = fields["pd_config"] or {}, merged.get("pd_config") or {}
    if new_pd.get("router") != old_pd.get("router"):
        raise ValueError("Router stack settings cannot be changed through deployment recovery")
    for role in pd_serving.ROLES:
        if (new_pd.get(role) or {}).get("replicas", 1) != (old_pd.get(role) or {}).get("replicas", 1):
            raise ValueError("Pool replica counts cannot be changed through deployment recovery")

    # Validate the full recipe, but persist only fields explicitly patched.
    validated = body.model_dump()
    updates = {k: validated[k] for k in patch if merged.get(k) != fields[k] and validated[k] != fields[k]}
    proposed = CustomServingRecipe(id=recipe.id, **(fields | updates))
    diff = await deployments.deployment_recipe_diff(db, dep, proposed)
    identity = [str(dep.id), str(dep.cluster_id), dep.namespace, source, patch, diff]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if not applying:
        return {
            **diff,
            "deployment_id": str(dep.id),
            "live_changes": dep.live_changes,  # applying is refused while this is set
            "preview_id": digest,
            "recipe_changes": {k: {"current": fields[k], "proposed": v} for k, v in updates.items()},
        }
    if preview_id != digest:
        raise HTTPException(409, "Target, shared recipe or deployment settings changed; preview the patch again")
    if diff["rollout"]["blocked"]:
        raise HTTPException(409, diff["rollout"]["blocked"])
    if not any(m["changed"] for m in diff["manifests"]):
        raise HTTPException(409, "No changes to the deployment manifests")
    if updates:
        await recipes._check_known_storages(db, body)
        for key, value in updates.items():
            setattr(recipe, key, value)
        recipe.updated_by = user.user_id
    return await deployments.apply_deployment_recipe(db, dep, recipe, get_litellm_client(), user, convert=True)


async def scale(deployment_id, replicas, role, user, db):
    """Set the replica count of an aggregated deployment, or of one P/D pool, as the portal's scale buttons do."""
    dep = await deployments._deployment_or_404(db, deployment_id, for_update=True)
    body = deployments.ReplicaRequest(replicas=replicas)
    if role is None:
        previous = dep.replicas
        await deployments.scale_deployment_replicas(db, dep, body, user)
    else:
        previous = (pd_serving.pd_config_of(dep).get(role) or {}).get("replicas", 1)
        await deployments.scale_pool_replicas(db, dep, role, body, user)
    return {
        "deployment_id": str(dep.id),
        "role": role or "aggregated",
        "previous_replicas": previous,
        "replicas": replicas,
    }


async def delete(deployment_id, confirm_model_name, user, db):
    """Delete a deployment as the portal's delete button does, once the caller names it."""
    dep = await deployments._deployment_or_404(db, deployment_id, for_update=True)
    if confirm_model_name != dep.model_name:
        raise ValueError("confirm_model_name does not match this deployment's model_name; read it with get_deployment")
    entry = dep.litellm_model_id
    result = await deployments.remove_deployment(db, get_litellm_client(), dep)
    return {**result, "model_name": dep.model_name, "removed_litellm_model_id": entry}


# LiteLLM's price fields and the names the MCP shows them under, in USD per 1M tokens.
PRICE_NAMES = {
    "input_cost_per_token": "input",
    "output_cost_per_token": "output",
    "cache_read_input_token_cost": "cache_read",
}
_MILLION = 1_000_000


def prices_per_million(prices: dict | None) -> dict | None:
    if not prices:
        return None
    return {short: _per_million(prices.get(field)) for field, short in PRICE_NAMES.items()}


def _per_token(per_million: float) -> float:
    # Through Decimal, so 0.2 per 1M is stored as 2e-07 and not 2.0000000000000002e-07.
    return float(Decimal(str(per_million)) / _MILLION)


def _per_million(per_token) -> float | None:
    return None if per_token is None else round(per_token * _MILLION, 9)


def _other_scheme(api_base: str) -> str:
    scheme, rest = api_base.split("://", 1)
    return f"{'http' if scheme.lower() == 'https' else 'https'}://{rest}"


async def _probe(litellm, params: dict) -> dict:
    """Ask LiteLLM to call the serving at ``params['api_base']``; the outcome without the reply."""
    try:
        answer = await litellm.test_connection(params)
    except Exception as exc:
        return {"connection": "error", "error": f"LiteLLM connection test failed: {type(exc).__name__}"}
    if answer.get("status") == "success":
        return {"connection": "ok", "error": None}
    error = str((answer.get("result") or {}).get("error") or "no error message")
    return {"connection": "error", "error": error[:300]}


async def registration_check(deployment_id, model_name, user, db):
    """What a registration would send now. Nothing is called."""
    dep = await deployments._deployment_or_404(db, deployment_id)
    deployments.require_validation_editable(dep)
    status = await deployment_registration.registration_status(db, get_litellm_client(), dep, model_name)
    base = status["api_base"]
    return {
        **status,
        "deployment_id": str(dep.id),
        "api_base_candidates": [base, _other_scheme(base)] if base else [],
        "saved_prices_per_million_tokens": prices_per_million(registration_prices(dep)),
    }


def _host(api_base: str | None) -> str | None:
    if not api_base:
        return None
    return (urlsplit(api_base).hostname or "").lower() or None


async def connection_test(deployment_id, api_base, allow_plain_http, user, db):
    """Have LiteLLM call the serving over https and over http, from LiteLLM's own network.

    The serving's API key goes only to the deployment's own hosts (its ingress, its router, its saved
    address): another host is tried without it. Over plain HTTP the key is sent only with
    ``allow_plain_http``; without it that candidate is not tried.
    """
    dep = await deployments._deployment_or_404(db, deployment_id)
    deployments.require_validation_editable(dep)
    ready, router_base, reason = await deployment_registration.registration_target(db, dep)
    if not ready:
        raise HTTPException(409, reason)
    sent = registration(dep, router_base)
    base = _http_base(api_base) if api_base else sent["api_base"]
    # "EMPTY" is what a serving without auth is registered with: no secret to keep.
    secret = sent.get("api_key") if sent.get("api_key") not in (None, "", "EMPTY") else None
    own_hosts = {h for h in (dep.ingress_host.lower(), _host(router_base), _host(dep.litellm_api_base)) if h}

    async def attempt(candidate: str) -> dict:
        with_key = secret is not None and _host(candidate) in own_hosts
        if with_key and candidate.lower().startswith("http://") and not allow_plain_http:
            return {
                "api_base": candidate,
                "connection": "not_checked",
                "api_key_sent": False,
                "error": "Not tried: it would send the serving's API key over plain HTTP. "
                "Ask the user, then call again with allow_plain_http=true.",
            }
        params = {"model": sent["litellm_model"], "api_base": candidate}
        if with_key:
            params["api_key"] = secret
        elif secret is None and sent.get("api_key"):
            params["api_key"] = sent["api_key"]
        return {"api_base": candidate, **await _probe(get_litellm_client(), params), "api_key_sent": with_key}

    results = await asyncio.gather(*(attempt(c) for c in (base, _other_scheme(base))))
    return {
        "deployment_id": str(dep.id),
        "litellm_model": sent["litellm_model"],
        "serving_requires_key": secret is not None,
        "candidates": list(results),
    }


async def register(deployment_id, prices, model_name, api_base, user, db):
    """Register the deployment in LiteLLM with these prices, or ask for it until it is Ready."""
    dep = await deployments._deployment_or_404(db, deployment_id, for_update=True)
    deployments.require_validation_editable(dep)
    if model_name is not None:
        model_name = deployment_registration.RegistrationRequest(litellm_model_name=model_name).litellm_model_name
    if api_base is not None:
        dep.litellm_api_base = _http_base(api_base)
    dep.litellm_prices = {field: _per_token(prices[short]) for field, short in PRICE_NAMES.items()}
    reason = await deployment_registration.register_deployment(
        db, get_litellm_client(), dep, user, name=model_name, set_name=model_name is not None
    )
    _, router_base, _ = await deployment_registration.registration_target(db, dep)
    return {
        "deployment_id": str(dep.id),
        "state": registration_state(dep),
        "litellm_model_id": dep.litellm_model_id,
        "model_name": litellm_name(dep),
        "api_base": registration_preview(dep, router_base)["api_base"],
        "prices_per_million_tokens": prices_per_million(dep.litellm_prices),
        "waiting_for": reason,
    }


async def unregister(deployment_id, user, db):
    dep = await deployments._deployment_or_404(db, deployment_id, for_update=True)
    entry = dep.litellm_model_id
    await deployment_registration.unregister_deployment(db, get_litellm_client(), dep, user)
    return {"deployment_id": str(dep.id), "state": registration_state(dep), "removed_litellm_model_id": entry}


async def model_prices(user, db):
    """Every LiteLLM entry's base prices, with the portal deployment behind it, to price a similar model."""
    rows = await get_litellm_client().get_model_info()
    ids = [str((row.get("model_info") or {}).get("id")) for row in rows if (row.get("model_info") or {}).get("id")]
    owners = {}
    if ids:
        found = await db.execute(select(CustomModelDeployment).where(CustomModelDeployment.litellm_model_id.in_(ids)))
        owners = {dep.litellm_model_id: dep for dep in found.scalars().all()}
    models = []
    for row in rows:
        model_id = str((row.get("model_info") or {}).get("id") or "") or None
        owner = owners.get(model_id)
        base = deployment_base_prices(row)
        models.append(
            {
                "model_name": row.get("model_name"),
                "provider_model": (row.get("litellm_params") or {}).get("model"),
                "litellm_model_id": model_id,
                "prices": {short: _per_million(base.get(field)) for field, short in PRICE_NAMES.items()},
                "portal_deployment": None
                if owner is None
                else {
                    "deployment_id": str(owner.id),
                    "model_path": owner.model_path,
                    "gpu_type": owner.gpu_type,
                    "gpu_count": owner.gpu_count,
                    "serving_mode": owner.serving_mode,
                },
            }
        )
    return {"unit": "USD per 1M tokens", "models": models}


class Revision(BaseModel):
    uid: str
    generation: int


async def rollout_status(deployment_id, rollout, user, db):
    dep = await deployments._deployment_or_404(db, deployment_id)
    k8s = await k8s_for_cluster(db, dep.cluster_id)
    names = k8s_resource_names(dep)
    pools = {
        k.removesuffix("_deployment") if k != "deployment" else "aggregated": v
        for k, v in names.items()
        if k.endswith("deployment")
    }
    if rollout is not None and set(rollout) != set(pools.values()):
        raise ValueError("rollout must identify every Deployment returned by deploy or reapply")
    results = {}
    for role, name in pools.items():
        try:
            live = await k8s.read_deployment_status(dep.namespace, name)
        except ApiException as exc:
            if exc.status != 404:
                raise
            results[role] = {"name": name, "status": "Missing"}
            continue
        expected = rollout[name] if rollout else None
        generation = live["generation"]
        if expected and (expected.uid != live["uid"] or expected.generation != generation):
            state, message = "Superseded", "This Deployment was replaced or changed after apply"
        elif (live["observed_generation"] or 0) < generation:
            state, message = "Updating", "Controller has not observed this generation"
        else:
            state, message = classify(live, live["desired"])
        results[role] = {**live, "name": name, "status": state, "message": message}
    ready = all(pool["status"] == "Ready" for pool in results.values())
    router = None
    if aggregated_router.routed(dep):
        router = await deployments._router_stack_summary(db, dep)
        ready = bool(
            ready and not getattr(dep, "router_apply_error", None) and router
            and router["sync_status"] == "Synced" and router["health_status"] == "Healthy"
        )
        if getattr(dep, "router_apply_error", None):
            router = {**(router or {}), "status_message": dep.router_apply_error}
    return {"deployment_id": deployment_id, "ready": ready, "pools": results, "router": router}


async def diagnostics(deployment_id, role, tail_lines, user, db):
    dep = await deployments._deployment_or_404(db, deployment_id)
    cluster_id, ns = dep.cluster_id, dep.namespace
    router = role == "router"
    if aggregated_router.routed(dep) and router:
        stack = await db.get(CustomLlmdStack, dep.router_stack_id) if dep.router_stack_id else None
        if not stack:
            return {"role": role, "error": dep.status_message or "No linked router"}
        cluster_id, ns, name = stack.cluster_id, stack.namespace, llmd_service_name(stack)
    else:
        key = "deployment" if role == "aggregated" else f"{role}_deployment"
        name = k8s_resource_names(dep).get(key)
        if not name:
            raise ValueError("Use prefill, decode or router for PD; aggregated for a single pool")
    k8s = await k8s_for_cluster(db, cluster_id)
    result = {"role": role}
    if router:
        result["application"] = await llmd_stacks.live_status(db, stack)
        if getattr(dep, "router_apply_error", None):
            result["router_apply_error"] = dep.router_apply_error
    try:
        result.update(await workload_diagnostics(k8s, ns, name, router=router, tail_lines=tail_lines))
    except ApiException as exc:
        if exc.status != 404:
            raise
        result.update({"name": name, "namespace": ns, "status": "Missing"})
    return result


async def smoke(deployment_id, rollout, user, db):
    live = await rollout_status(deployment_id, rollout, user, db)
    if not live["ready"]:
        return {"ok": False, "reason": "Rollout is not ready", "rollout_status": live}
    dep = await deployments._deployment_or_404(db, deployment_id)
    state = registration_state(dep)
    if state == "none":
        return {"ok": False, "reason": "Not registered in LiteLLM; register the deployment in model management"}
    if state == "requested":
        return {"ok": False, "reason": "Waiting for LiteLLM registration; check deployment events"}
    result = await get_litellm_client().smoke_chat(dep.litellm_model_id)
    if result["ok"] and not (await rollout_status(deployment_id, rollout, user, db))["ready"]:
        return {"ok": False, "reason": "Rollout changed during the request"}
    return result
