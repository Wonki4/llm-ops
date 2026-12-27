"""Portal MCP tools for the serving catalog and deployment recovery.

Each tool calls the REST route function that serves the same object, so the
agent sees exactly what the portal UI sees (same queries, same serialization).
"""

import functools
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from fastapi import HTTPException
from kubernetes_asyncio.client.exceptions import ApiException
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError
from sqlalchemy.exc import StatementError

from app.api import gpu_profiles, k8s_clusters, model_deployments, recipe_validations, serving_recipes, storages
from app.api import serving_overview as serving_overview_api
from app.clients.k8s import K8sNotConfigured
from app.db.models.custom_user import CustomUser
from app.db.session import async_session_factory
from app.mcp import access, serving
from app.mcp.auth import caller_id, require_mcp_super_user, shown
from app.services.validation_protocol import AttemptAnalysis, CandidateAdd, SearchFinish, ValidationCreate

logger = logging.getLogger(__name__)

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


def _cluster_reason(error: ApiException) -> str:
    """The cluster's reason with the message of its Status body, which the caller is not given."""
    try:
        return f"{error.reason}: {json.loads(error.body)['message']}"
    except (TypeError, ValueError, KeyError):
        return str(error.reason)


def _what_failed(refusal: ToolError) -> tuple[str, str]:
    """The kind of a refused call and what the log says about it, from the error behind the refusal."""
    cause = refusal.__cause__
    if isinstance(cause, HTTPException):
        return f"http_{cause.status_code}", f"reason={shown(cause.detail, 300)}"
    if isinstance(cause, ApiException):
        return f"kubernetes_{cause.status}", f"reason={shown(_cluster_reason(cause), 300)}"
    if isinstance(cause, K8sNotConfigured):
        return "k8s_not_configured", f"reason={shown(str(cause), 300)}"
    if isinstance(cause, ValidationError):
        fields = sorted({".".join(str(part) for part in e["loc"]) for e in cause.errors(include_input=False)})
        return "invalid_argument", f"error=ValidationError fields={shown(fields, 300)}"
    if isinstance(cause, ValueError):
        # Its type only: the message of a ValueError often quotes the value, which is the caller's argument.
        return "invalid_argument", f"error={type(cause).__name__}"
    detail = f"reason={shown(str(refusal), 300)}"
    return "refused", f"{detail} error={type(cause).__name__}" if cause else detail


def _hide_query_parameters(error: BaseException | None) -> None:
    """Keep query parameters (a tool's arguments) out of the traceback of ``error``, which also prints
    the errors that led to it."""
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, StatementError):
            error.hide_parameters = True
        error = error.__cause__ or error.__context__


def _logged(tool: Callable[..., Awaitable[dict]]) -> Callable[..., Awaitable[dict]]:
    """``tool``, leaving one line in the log when a call fails: which tool, who called and why.

    This server writes it because the SDK logs a failed call only from 2.3 on and never says who
    called. The log format is the bare message, so the line names the server too. A tool's
    arguments are never part of it.
    """

    @functools.wraps(tool)
    async def call(*args: Any, **kwargs: Any) -> dict:
        try:
            return await tool(*args, **kwargs)
        except ToolError as e:
            kind, detail = _what_failed(e)
            logger.warning(
                "admin-mcp call failed: tool=%s user=%s kind=%s %s", tool.__name__, caller_id(), kind, detail
            )
            raise
        except Exception as e:
            _hide_query_parameters(e)
            logger.exception(
                "admin-mcp call failed: tool=%s user=%s kind=unexpected error=%s",
                tool.__name__, caller_id(), type(e).__name__,
            )
            raise

    return call


async def _run(route_fn: Callable[..., Awaitable[dict]], **kwargs: Any) -> dict:
    """Run a REST route function as the verified caller, in its own portal DB session."""
    async with async_session_factory() as db:
        user = await require_mcp_super_user(db)
        try:
            result = await route_fn(**kwargs, user=user, db=db)
        except HTTPException as e:
            raise ToolError(f"{e.status_code}: {e.detail}") from e
        except ApiException as e:
            raise ToolError(f"Kubernetes request failed: HTTP {e.status} {e.reason}") from e
        except K8sNotConfigured as e:
            raise ToolError(str(e)) from e
        except ValueError as e:  # e.g. an id that is not a UUID
            raise ToolError(f"invalid argument: {e}") from e
        await db.commit()
        return result


async def _identity(*, user: CustomUser, db: Any) -> dict:
    return {"user_id": user.user_id, "global_role": user.global_role.value}


async def whoami() -> dict:
    return await _run(_identity)


async def list_clusters() -> dict:
    return await _run(k8s_clusters.list_clusters)


async def list_gpu_types() -> dict:
    return await _run(gpu_profiles.list_gpu_types)


async def list_gpu_profiles(cluster_id: str) -> dict:
    return await _run(gpu_profiles.list_gpu_profiles, cluster_id=cluster_id)


async def list_storages() -> dict:
    return await _run(storages.list_storages, kind=None, q=None)


async def get_storage(storage_id: str) -> dict:
    return await _run(storages.get_storage, storage_id=storage_id)


async def list_recipes() -> dict:
    return await _run(serving_recipes.list_recipes)


async def get_recipe(recipe_id: str) -> dict:
    return await _run(serving_recipes.get_recipe, recipe_id=recipe_id)


async def list_deployments() -> dict:
    return await _run(model_deployments.list_deployments)


async def get_deployment(deployment_id: str) -> dict:
    return await _run(model_deployments.get_deployment, deployment_id=deployment_id)


async def get_deployment_events(deployment_id: str, limit: int = 100) -> dict:
    return await _run(model_deployments.list_deployment_events, deployment_id=deployment_id, limit=limit)


async def serving_overview() -> dict:
    return await _run(serving_overview_api.serving_overview)


_DESCRIPTIONS: list[tuple[Callable[..., Awaitable[dict]], str]] = [
    (whoami, "The portal user this MCP session acts as (user id and global role)."),
    (
        list_clusters,
        "Kubernetes clusters the portal deploys to (namespace, API server, default flag; never the "
        "kubeconfig). Each item's `id` is the `cluster_id` `list_gpu_profiles` takes.",
    ),
    (
        list_gpu_types,
        "GPU types (enabled GPU profile names) and, per type, the clusters that offer it with the "
        "resource key, VRAM and node label value. This is the GPU picker of the recipe form.",
    ),
    (
        list_gpu_profiles,
        "All GPU profiles of one cluster: node label key/value, GPU resource key, tolerations, VRAM, "
        "enabled. `cluster_id` comes from `list_clusters`.",
    ),
    (
        list_storages,
        "Named model storages recipes mount, with the clusters/namespaces each is bound on and how many "
        "recipes and deployments use it. Each item's `id` is the `storage_id` `get_storage` takes.",
    ),
    (
        get_storage,
        "One storage with its per-cluster bindings (PVC claim or NFS server/path, sub path) and the "
        "recipes and deployments using it. `storage_id` comes from `list_storages`.",
    ),
    (
        list_recipes,
        "Serving recipes, newest first: model repository (hf_repo_id), runtime model path, image, "
        "engine and its args, GPU "
        "count and resources, env, storages. Each item's `id` is the `recipe_id` `get_recipe` takes.",
    ),
    (get_recipe, "One serving recipe in full. `recipe_id` comes from `list_recipes`."),
    (
        list_deployments,
        "Model deployments, newest first, with their status. Each item's `id` is the `deployment_id` "
        "`get_deployment` and `get_deployment_events` take.",
    ),
    (
        get_deployment,
        "One model deployment in full, plus the LiteLLM model it is registered as, linked llm-d stacks "
        "with live status, and stale storages. `deployment_id` comes from `list_deployments`.",
    ),
    (
        get_deployment_events,
        "Status events the portal recorded for one deployment (status transitions, severity, message), "
        "newest first, at most `limit` (max 500). `deployment_id` comes from `list_deployments`.",
    ),
    (
        serving_overview,
        "One row per self-served model showing where it sits in the recipe → deployment → benchmark → "
        "catalog pipeline, with llm-d stacks and external servings.",
    ),
]


async def preview_recipe(body: serving_recipes.PreviewRecipeBody) -> dict:
    """Validate a draft recipe and render its YAML and warnings without applying it."""
    return await _run(serving_recipes.preview_recipe, body=body)


async def create_recipe(body: serving_recipes.RecipeBody) -> dict:
    """Save a serving recipe, including independent prefill and decode settings for PD."""
    return await _run(serving.create_recipe, body=body)


async def update_recipe(recipe_id: str, patch: dict) -> dict:
    """Edit a saved serving recipe by ID from list_recipes. Only the template is updated.
    Use a JSON Merge Patch of recipe fields: nested objects merge, arrays replace, null removes a key.
    Return the saved recipe and its validation warnings. Existing deployments keep their current settings.
    """
    return await _run(serving.update_recipe, recipe_id=recipe_id, patch=patch)


async def preview_deployment_from_recipe(recipe_id: str, target: serving.DeployTarget) -> dict:
    """Preview the target deployment's LiteLLM registration and aggregated ingress before applying the recipe."""
    return await _run(serving.preview_deployment, recipe_id=recipe_id, target=target)


async def deploy_from_recipe(recipe_id: str, target: serving.DeployTarget) -> dict:
    """Apply the saved recipe. Keep the deployment id and rollout map for subsequent checks."""
    return await _run(serving.deploy, recipe_id=recipe_id, target=target)


async def preview_deployment_recipe_patch(deployment_id: str, patch: dict) -> dict:
    """Preview a JSON Merge Patch to this deployment's linked shared recipe.
    Return shared recipe changes, this deployment's manifest diff and a target-bound preview_id.
    """
    return await _run(serving.recovery_recipe, deployment_id=deployment_id, patch=patch)


async def apply_deployment_recipe_patch(deployment_id: str, patch: dict, preview_id: str) -> dict:
    """Save the previewed shared recipe patch and redeploy only the specified deployment."""
    return await _run(serving.recovery_recipe, deployment_id=deployment_id, patch=patch, preview_id=preview_id)


async def retry_aggregated_router(deployment_id: str) -> dict:
    """Reapply this deployment's dedicated llm-d stack without rolling its model pods."""
    return await _run(model_deployments.retry_aggregated_router, deployment_id=deployment_id)


async def scale_deployment(
    deployment_id: str,
    replicas: Annotated[int, Field(ge=0, le=2**31 - 1)],
    role: Literal["prefill", "decode"] | None = None,
) -> dict:
    """Set how many replicas a deployment runs; for a P/D deployment name the pool (prefill or decode).
    0 stops the pods and keeps the deployment. Only the Kubernetes replica count changes, not the recipe.
    Then call get_rollout_status without a rollout map (scaling moves the generation) until it is ready.
    """
    return await _run(serving.scale, deployment_id=deployment_id, replicas=replicas, role=role)


async def delete_deployment(deployment_id: str, confirm_model_name: str) -> dict:
    """Delete a deployment: its Kubernetes objects, its own llm-d router, its LiteLLM entry and its row.
    This cannot be undone. Only when the user asked to delete this deployment: pass its exact model_name
    from get_deployment as confirm_model_name. A validation job's deployment is refused.
    """
    return await _run(serving.delete, deployment_id=deployment_id, confirm_model_name=confirm_model_name)


async def preview_model_registration(deployment_id: str, model_name: str | None = None) -> dict:
    """What register_model would send: the LiteLLM model name, provider model, api_base, readiness,
    other connections under the same name and the deployment's saved prices (USD per 1M tokens).
    api_base_candidates holds the default address (https unless a base was saved) and the same address
    over the other scheme. Nothing is called; test_model_connection tries the addresses.
    """
    return await _run(serving.registration_check, deployment_id=deployment_id, model_name=model_name)


async def test_model_connection(
    deployment_id: str, api_base: str | None = None, allow_plain_http: bool = False
) -> dict:
    """Have LiteLLM send a short chat request to a Ready deployment over https and over http, from
    LiteLLM's own network, and report ok or the error for each. Registers nothing.
    api_base: try this address (and its other scheme) instead of the default.
    The serving's API key is sent only to the deployment's own hosts. Over plain HTTP it is sent only
    with allow_plain_http=true, which needs the user's agreement; otherwise that candidate is not tried.
    """
    return await _run(
        serving.connection_test, deployment_id=deployment_id, api_base=api_base, allow_plain_http=allow_plain_http
    )


PricePerMillion = Annotated[float, Field(ge=0, allow_inf_nan=False)]


async def register_model(
    deployment_id: str,
    input_cost_per_million_tokens: PricePerMillion,
    output_cost_per_million_tokens: PricePerMillion,
    cache_read_cost_per_million_tokens: PricePerMillion,
    model_name: str | None = None,
    api_base: str | None = None,
) -> dict:
    """Register a portal deployment in LiteLLM so it can be called, billed at the given prices in USD per
    1M tokens (input, output, cached input). Take prices from the user, or propose them from similar models
    in list_model_prices and get the user's agreement first. model_name: the name callers use (default:
    the deployment's). api_base: only to replace the default address, e.g. an http:// one when the user
    accepts plain HTTP inside their network; it is saved with the deployment. Prices and api_base are kept
    for later registrations. A deployment that is not Ready yet is registered when it becomes Ready.
    An existing entry is replaced by a new one, which keeps its access groups.
    """
    prices = {
        "input": input_cost_per_million_tokens,
        "output": output_cost_per_million_tokens,
        "cache_read": cache_read_cost_per_million_tokens,
    }
    return await _run(
        serving.register, deployment_id=deployment_id, prices=prices, model_name=model_name, api_base=api_base
    )


async def unregister_model(deployment_id: str) -> dict:
    """Remove the deployment's LiteLLM entry so it can no longer be called, or cancel a pending request.
    The deployment keeps running and keeps its prices, access groups and address for a later registration.
    """
    return await _run(serving.unregister, deployment_id=deployment_id)


async def list_model_prices() -> dict:
    """Base prices (USD per 1M tokens: input, output, cached input) of every LiteLLM model entry, and the
    portal deployment behind each one (model path, GPU type and count, serving mode), to price a model
    like a similar one. Credentials are not returned.
    """
    return await _run(serving.model_prices)


async def list_model_access_groups() -> dict:
    """Model access groups (the labels in each model's model_info.access_groups), with their models and how
    many users' personal grants name each group; plus every model and whether it can be put in a group
    (only models registered in LiteLLM's DB can; config.yaml models cannot)."""
    return await _run(access.list_model_groups)


async def add_model_to_model_access_group(model_name: str, group: str, create_if_missing: bool = False) -> dict:
    """Put a LiteLLM model (the name callers use) into a model access group, so every team, key or user
    whose models list names the group can call it. create_if_missing: make the group when it does not exist
    (only when the user asked for a new group)."""
    return await _run(
        access.add_to_model_group, model_name=model_name, group=group, create_if_missing=create_if_missing
    )


async def remove_model_from_model_access_group(model_name: str, group: str) -> dict:
    """Take a model out of a model access group. A group keeps at least one model, and config.yaml models
    stay in their groups. Works also for a model that is unregistered now and would go back into the group."""
    return await _run(access.remove_from_model_group, model_name=model_name, group=group)


async def list_unified_access_groups() -> dict:
    """Unified access groups (LiteLLM's AccessGroupTable, attached to teams and keys by id): their models and
    the teams they are attached to."""
    return await _run(access.list_unified)


async def add_model_to_unified_access_group(access_group: str, model_name: str) -> dict:
    """Add a model to a unified access group (id, or a name only one group has). The group's teams can then
    call it even when their own models list does not name it. Its MCP servers, agents, teams and keys are
    left as they are."""
    return await _run(access.add_to_unified, access_group=access_group, model_name=model_name)


async def remove_model_from_unified_access_group(access_group: str, model_name: str) -> dict:
    """Take a model out of a unified access group (id, or a name only one group has)."""
    return await _run(access.remove_from_unified, access_group=access_group, model_name=model_name)


async def grant_model_to_user(user_id: str, model_name: str, allow_pregrant: bool = False) -> dict:
    """Add a model or a model access group to one user's personal grant (LiteLLM user models). LiteLLM checks
    it only for the user's personal keys (keys without a team); team keys follow the team. A user with every
    model is left as is. allow_pregrant: grant a user who has never signed in (check the id with the user
    first)."""
    return await _run(access.grant_to_user, user_id=user_id, model_name=model_name, allow_pregrant=allow_pregrant)


async def revoke_model_from_user(user_id: str, model_name: str) -> dict:
    """Take a model or model access group out of one user's personal grant. Nothing left means no personal
    access (never LiteLLM's empty list, which would mean every model). Existing keys are not deleted."""
    return await _run(access.revoke_from_user, user_id=user_id, model_name=model_name)


async def get_model_access(model_name: str) -> dict:
    """Who can call a model: its model access groups, the users whose personal grant reaches it (and how; the
    first 100 by id, user_count has all of them), the teams whose models list reaches it, and the unified
    access groups that include it."""
    return await _run(access.model_access, model_name=model_name)


async def get_rollout_status(deployment_id: str, rollout: dict[str, serving.Revision] | None = None) -> dict:
    """Check live Deployment generations, pool readiness and linked router sync/health.
    Pass the rollout map returned by deploy/apply to detect superseded writes.
    """
    return await _run(serving.rollout_status, deployment_id=deployment_id, rollout=rollout)


async def get_deployment_diagnostics(
    deployment_id: str, role: serving.Role, tail_lines: Annotated[int, Field(ge=1, le=100)] = 40,
) -> dict:
    """Inspect events, pod conditions and bounded current/previous logs for one pool or linked router."""
    return await _run(serving.diagnostics, deployment_id=deployment_id, role=role, tail_lines=tail_lines)


async def smoke_test_deployment(deployment_id: str, rollout: dict[str, serving.Revision]) -> dict:
    """Run a short chat inference through the exact LiteLLM deployment after the given rollout is ready."""
    return await _run(serving.smoke, deployment_id=deployment_id, rollout=rollout)


async def preview_recipe_validation(body: ValidationCreate) -> dict:
    """Preview frozen recipe candidates and resource bounds without starting GPU work."""
    return await _run(recipe_validations.preview_validation, body=body)


async def start_recipe_validation(body: ValidationCreate) -> dict:
    """Start fixed comparison or MCP recipe search (conditions.search, optional empty candidates).

    Executes bounded GPU trials and publishes the revalidated winner. With conditions.publish=false it
    only measures: every deployment is removed and nothing is published. Reuse request_key on retries.
    For automatic recipe creation/tuning, first read get_recipe_search_guide.
    """
    return await _run(recipe_validations.create_validation, body=body)


async def list_recipe_validations(cluster_id: str | None = None, namespace: str | None = None,
                                  status: str | None = None, q: str | None = None, offset: int = 0) -> dict:
    """List portal/MCP validation jobs, newest first."""
    return await _run(recipe_validations.list_validations, cluster_id=cluster_id, namespace=namespace,
                      status=status, q=q, sort="created_at", direction="desc", offset=max(offset, 0), limit=20)


async def get_recipe_validation(job_id: str) -> dict:
    """Get candidate ranking, saved diagnostics, measurements and publication state."""
    return await _run(recipe_validations.get_validation, job_id=job_id)


async def cancel_recipe_validation(job_id: str) -> dict:
    """Cancel through the parent job; it retains evidence and waits for GPU cleanup."""
    return await _run(recipe_validations.cancel_validation, job_id=job_id)


async def add_recipe_validation_candidate(job_id: str, body: CandidateAdd) -> dict:
    """Submit a draft or source-candidate patch while awaiting input, then measure it.

    Search requires hypothesis and expected_candidate_count. Never edits shared recipes.
    """
    return await _run(recipe_validations.add_candidate, job_id=job_id, body=body)


async def explain_recipe_validation_attempt(job_id: str, attempt_id: str, body: AttemptAnalysis) -> dict:
    """Save an LLM diagnosis and proposed recipe patch as evidence. This does not execute or approve the patch."""
    return await _run(recipe_validations.explain_attempt, job_id=job_id, attempt_id=attempt_id, body=body)


async def get_recipe_search_guide() -> dict:
    """Read the recipe search skill and schemas before autonomously generating and tuning recipes."""
    return await _run(recipe_validations.search_guide)


async def get_recipe_search_context(job_id: str) -> dict:
    """Resume a search: compact history, best measured candidate, remaining limits and next action."""
    return await _run(recipe_validations.search_context, job_id=job_id)


async def preview_recipe_validation_candidate(job_id: str, body: CandidateAdd) -> dict:
    """Validate an unsaved recipe or improvement patch and inspect its diff before submission."""
    return await _run(recipe_validations.preview_candidate, job_id=job_id, body=body)


async def finish_recipe_search(job_id: str, body: SearchFinish) -> dict:
    """Close exploration after cleanup; rank, restore and revalidate the best candidate before publication."""
    return await _run(recipe_validations.finish_search, job_id=job_id, body=body)


def register_tools(server: MCPServer) -> None:
    for fn in (preview_recipe_validation, list_recipe_validations, get_recipe_validation,
               get_recipe_search_guide, get_recipe_search_context, preview_recipe_validation_candidate):
        server.tool(annotations=READ_ONLY)(_logged(fn))
    for fn in (start_recipe_validation, cancel_recipe_validation, add_recipe_validation_candidate,
               explain_recipe_validation_attempt, finish_recipe_search):
        server.tool(annotations=ToolAnnotations(read_only_hint=False, idempotent_hint=True))(_logged(fn))
    for fn, description in _DESCRIPTIONS:
        server.tool(description=description, annotations=READ_ONLY)(_logged(fn))
    for fn in (preview_recipe, preview_deployment_from_recipe, preview_deployment_recipe_patch,
               get_rollout_status, get_deployment_diagnostics, preview_model_registration, list_model_prices,
               list_model_access_groups, list_unified_access_groups, get_model_access):
        server.tool(annotations=READ_ONLY)(_logged(fn))
    for fn in (create_recipe, update_recipe, deploy_from_recipe, apply_deployment_recipe_patch,
               retry_aggregated_router, smoke_test_deployment, scale_deployment, register_model, unregister_model):
        server.tool(annotations=ToolAnnotations(read_only_hint=False))(_logged(fn))
    # Grants: adding an entry that is already there changes nothing, so a retry is safe.
    for fn in (add_model_to_model_access_group, remove_model_from_model_access_group,
               add_model_to_unified_access_group, remove_model_from_unified_access_group,
               grant_model_to_user, revoke_model_from_user):
        server.tool(annotations=ToolAnnotations(read_only_hint=False, idempotent_hint=True))(_logged(fn))
    server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True))(_logged(delete_deployment))
    # Sends requests, with the serving's key, to the cluster: not read only, so clients ask first.
    server.tool(annotations=ToolAnnotations(read_only_hint=False, open_world_hint=True))(_logged(test_model_connection))
