"""Reconciler for K8s-backed model deployments.

Every interval:
1. Pull every custom_model_deployment row.
2. Read the matching K8s Deployment + Service status via the K8s API.
3. Compute a coarse-grained status (Pending / Updating / Ready / Unhealthy /
   Failed) from ready_replicas + spec.replicas + pod conditions.
4. Write the new status back to the row and, on transitions, append a row to
   custom_model_deployment_event.
5. Register a deployment with LiteLLM via /model/new (using ingress_host as
   api_base since LiteLLM proxy may live in a different cluster) only while a
   person's request stands (``litellm_wanted``), the deployment is Ready and it
   has no LiteLLM id. That holds on any pass, not only the one where it turned
   Ready, and the request is re-read under a row lock before the call. A
   registration also auto-creates a CustomModelCatalog row keyed by
   the LiteLLM name (``litellm_model_name``, else model_name).
   default_*_cost_per_token are left null — admins fill those in later
   through the existing catalog UI.
6. Severity warning/error events fan out to Slack once.
7. Replica counts follow the cluster: the row takes ``spec.replicas`` as read, so
   a ``kubectl scale`` or an autoscaler is the count, not a rollout in progress.
   The ready counts are written down over time (``replica_history``).
8. Engine image and argument changes made in the cluster are stored on the row
   (``live_changes``) and alerted once per distinct change.

The reconciler only reads the cluster, with one exception: the Ingress swap that finishes
moving a deployment onto llm-d (``_cutover_router``). An admin started that move by a save or
a button; the reconciler completes it once the router is up.

Prefill/decode servings (``serving_mode == "pd"``) are observed per role:
both K8s Deployments are read, ``pd_status`` stores the per-role view, the
overall status comes from ``pd_serving.derive_pd_status`` and registration is
gated on the linked llm-d router stack being Healthy — the router's ingress
host is what LiteLLM gets as api_base, never a pool Service.
"""

import asyncio
import json
import logging
import uuid
from datetime import UTC, datetime

from kubernetes_asyncio.client.exceptions import ApiException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.k8s import K8sNotConfigured
from app.clients.litellm import LiteLLMClient
from app.clients.slack import send_deployment_event_notification
from app.db.models.custom_llmd_stack import CustomLlmdStack
from app.db.models.custom_model_catalog import CustomModelCatalog, ModelStatus
from app.db.models.custom_model_deployment import CustomModelDeployment
from app.db.models.custom_model_deployment_event import CustomModelDeploymentEvent
from app.db.session import async_session_factory
from app.services import aggregated_router, live_changes, llmd_stacks, pd_serving
from app.services.clusters import k8s_for_cluster
from app.services.deployment_status import classify
from app.services.litellm_registration import litellm_name, registration
from app.services.model_deployment_manifests import (
    LABEL_LLMD_MODEL,
    LABEL_MODEL,
    LABEL_OWNER,
    PORTAL_OWNERS,
    build_ingress,
    k8s_resource_names,
    owner_of,
)
from app.services.replica_history import Seen, note_replicas, ready_counts
from app.services.serving_names import model_label

logger = logging.getLogger(__name__)


def _severity_for(transition: tuple[str, str]) -> str:
    _, new = transition
    if new in ("Failed", "Unhealthy"):
        return "error" if new == "Failed" else "warning"
    if new == "Ready":
        return "info"
    return "info"


async def _ensure_catalog(db: AsyncSession, model_name: str, user_id: str) -> None:
    """Create a catalog row if none exists for this model_name."""
    existing = await db.execute(select(CustomModelCatalog).where(CustomModelCatalog.model_name == model_name))
    if existing.scalar_one_or_none():
        return
    db.add(
        CustomModelCatalog(
            id=uuid.uuid4(),
            model_name=model_name,
            display_name=model_name,
            status=ModelStatus.TESTING,
            visible=True,
            created_by=user_id,
            updated_by=user_id,
        )
    )


def _registration_id(dep: CustomModelDeployment, payload: dict) -> str:
    """The LiteLLM id for this deployment registered with exactly these (non-secret) values.

    Deterministic, so repeating a registration finds the entry it already made;
    a change in what LiteLLM must be told gives a new id, never a stale entry.
    Access groups are not part of it: LiteLLM changes those on the entry itself.
    """
    fields = {k: payload.get(k) for k in ("model_name", "litellm_model", "api_base")}
    if payload.get("extra_params"):  # only rows with prices, so other rows keep the ids they have
        fields["prices"] = payload["extra_params"]
    return str(uuid.uuid5(dep.id, json.dumps(fields, sort_keys=True)))


async def _register_with_litellm(
    litellm: LiteLLMClient, dep: CustomModelDeployment, *, api_base: str | None = None, idempotent: bool = False
) -> str | None:
    """Call LiteLLM /model/new using the deployment's ingress URL as api_base.

    ``api_base`` overrides the ingress-derived URL (P/D: the router's host).
    Returns the LiteLLM-assigned deployment id, or None if the call failed.

    ``idempotent`` (the reconciler's automatic attempts) registers under a
    deterministic id and adopts an entry that already has it. An earlier attempt
    can have reached LiteLLM without the row learning of it (a lost reply, or a
    rolled-back pass); repeating it must not add a second deployment that
    LiteLLM would load-balance and nothing would ever delete.
    """
    try:
        payload = registration(dep, api_base)
        model_id = _registration_id(dep, payload) if idempotent else None
        made = idempotent and any(
            (m.get("model_info") or {}).get("id") == model_id for m in await litellm.get_model_info()
        )
        if not made:
            result = await litellm.create_model(**payload, **({"model_id": model_id} if idempotent else {}))
            model_id = (result.get("model_info") or {}).get("id") or result.get("id") or model_id
    except Exception:
        logger.exception("LiteLLM /model/new failed for %s", dep.model_name)
        return None
    if model_id:
        dep.litellm_access_groups = None  # the entry has them now, and people change them there
    return model_id


def _live_count(observed: dict, fallback: int) -> int:
    """The replica count the cluster has; ``fallback`` for a read that does not carry it."""
    desired = observed.get("desired")
    return fallback if desired is None else int(desired)


async def _observe_pd(k8s, dep: CustomModelDeployment) -> tuple[str, str | None, dict, dict]:
    """Read both role Deployments → ``(status, message, pd_status, observed)``.

    ``pd_status`` = ``{"prefill": {ready, desired, status, message}, "decode": {...}}``;
    ``desired`` is the cluster's count, and a missing role reads as ``status "Missing"``
    with the row's count. ``observed`` maps each role to its read, None when missing.
    Raises ``ApiException`` for anything but 404 so the caller logs and skips the row.
    """
    names = k8s_resource_names(dep)
    per_role: dict = {}
    results: dict = {}
    observed: dict = {}
    for role in pd_serving.ROLES:
        spec = pd_serving.role_view(dep, role)
        try:
            obs = await k8s.read_deployment_status(dep.namespace, names[f"{role}_deployment"])
        except ApiException as e:
            if e.status != 404:
                raise
            results[role] = observed[role] = None
            per_role[role] = {
                "ready": 0,
                "desired": spec.replicas,
                "status": "Missing",
                "message": "K8s Deployment not found",
            }
            continue
        desired = _live_count(obs, spec.replicas)
        st, msg = classify(obs, desired)
        results[role] = (st, msg)
        observed[role] = obs
        per_role[role] = {"ready": obs.get("ready", 0), "desired": desired, "status": st, "message": msg}
    if all(r is None for r in results.values()):
        return "Missing", "K8s Deployments not found", per_role, observed
    status, message = pd_serving.derive_pd_status(results["prefill"], results["decode"])
    return status, message, per_role, observed


async def _router_target(db: AsyncSession, dep: CustomModelDeployment) -> tuple[str | None, str | None]:
    """``(api_base, reason)``: the router's URL when its stack is Healthy, else why not."""
    if getattr(dep, "router_apply_error", None):
        return None, dep.router_apply_error
    if not dep.router_stack_id:
        return None, "no llm-d router stack is linked to this deployment"
    stack = await db.get(CustomLlmdStack, dep.router_stack_id)
    if stack is None:
        return None, "the linked llm-d router stack no longer exists"
    live = await llmd_stacks.live_status(db, stack)
    health = live.get("health_status") or "Unknown"
    sync = live.get("sync_status") or "Unknown"
    # A freshly applied Application reports Healthy before it has compared or
    # created anything, so Healthy alone is not "the router is up".
    if health != "Healthy" or sync != "Synced":
        reason = live.get("status_message")
        return None, f"router '{stack.name}' is {sync}/{health}" + (f": {reason}" if reason else "")
    return llmd_stacks.router_base(dep, stack), None


def _router_reaches_pods(dep: CustomModelDeployment, pods_status: str, observed: dict) -> bool:
    """True when the llm-d router would find every model pod.

    The pass classified the pods Ready; the rollout is complete (the controller has seen the
    latest spec, the updated replicas equal the desired count and no old pod remains); and the
    pod template carries the ``llm-d.ai/model`` label the router selects by. A deployment whose
    pods predate that label, or whose relabelling rollout is still going, is not cut over.
    """
    if pods_status != "Ready":
        return False
    generation, seen = observed.get("generation"), observed.get("observed_generation")
    if generation is None or seen is None or seen < generation:
        return False
    updated, total = observed.get("updated"), observed.get("total")
    if updated is None or updated != observed.get("desired") or total != updated:
        return False
    return (observed.get("template_labels") or {}).get(LABEL_LLMD_MODEL) == model_label(dep.model_name)


async def _cutover_router(db: AsyncSession, dep: CustomModelDeployment, pods_status: str, observed: dict) -> None:
    """Move a converted deployment's traffic from its model Ingress to its llm-d router's.

    ``pods_status`` and ``observed`` are this pass's classification and read of the model
    Deployment. Acts only while the cutover is pending, no router error is on the row, the router
    reaches every model pod (``_router_reaches_pods``) and the router's Application is Synced and
    Healthy; the router is read only for such a deployment. The model Ingress is deleted first (an
    ingress controller may refuse a second Ingress for the same host and path), then the router's
    Ingress, which has the same host and path, is created. When that fails the model Ingress is put
    back and the error stays on the row: the cutover waits until ``/router/retry`` clears it.

    The pass calls this last, so no later step of the pass can roll a swap back.
    """
    if not getattr(dep, "router_cutover_pending", False) or getattr(dep, "router_apply_error", None):
        return
    if not _router_reaches_pods(dep, pods_status, observed):
        return
    stack = await db.get(CustomLlmdStack, dep.router_stack_id) if dep.router_stack_id else None
    if stack is None:
        return
    live = await llmd_stacks.live_status(db, stack)
    if live.get("sync_status") != "Synced" or live.get("health_status") != "Healthy":
        return
    # Hold the row while the Ingresses change: an edit, a retry or a delete waits for this pass,
    # so none of them applies the model's Ingress again or misses the router's. The row and its
    # stack are read again under the lock (the pass's own changes are written first).
    await db.flush()
    await db.refresh(dep, with_for_update=True)
    if not dep.router_cutover_pending or dep.router_apply_error or not aggregated_router.enabled(dep):
        return
    stack = (
        await db.get(CustomLlmdStack, dep.router_stack_id, populate_existing=True) if dep.router_stack_id else None
    )
    if stack is None:
        return
    model_ingress = build_ingress(dep, owner_of(observed))  # the owner label the live objects were created with
    k8s = await k8s_for_cluster(db, dep.cluster_id)
    try:
        await k8s.delete(dep.namespace, {"ingress": model_ingress["metadata"]["name"]})
        await k8s.create_or_patch(stack.namespace, [llmd_stacks.ingress_for(stack)])
    except Exception as exc:  # noqa: BLE001 — recorded on the row, retried after /router/retry
        logger.exception("Router Ingress cutover failed for %s", dep.model_name)
        error = f"Router Ingress cutover failed: {llmd_stacks.k8s_error_message(exc)}"
        try:
            await k8s.create_or_patch(dep.namespace, [model_ingress])
        except Exception as restore_exc:  # noqa: BLE001
            logger.exception("Restoring the model Ingress of %s failed", dep.model_name)
            error += f"; restoring the model Ingress also failed: {llmd_stacks.k8s_error_message(restore_exc)}"
        dep.router_apply_error = error
        event = await _record_event(db, dep, "RouterCutoverFailed", "error", None, None, error)
        await _maybe_alert(db, event, dep)
        return
    dep.router_cutover_pending = False
    await _record_event(
        db, dep, "RouterCutover", "info", None, None, f"Traffic moved to the llm-d router '{stack.name}'"
    )


async def _record_event(
    db: AsyncSession,
    deployment: CustomModelDeployment,
    event_type: str,
    severity: str,
    from_status: str | None,
    to_status: str | None,
    message: str | None,
) -> CustomModelDeploymentEvent:
    event = CustomModelDeploymentEvent(
        id=uuid.uuid4(),
        deployment_id=deployment.id,
        event_type=event_type,
        severity=severity,
        from_status=from_status,
        to_status=to_status,
        message=message,
    )
    db.add(event)
    await db.flush()
    return event


def _pool_counts(pd_config: dict | None, counts: dict[str, int]) -> dict | None:
    """``pd_config`` with each pool's replica count as the cluster has it. The stored value
    itself when nothing differs, else a new dict: the ORM does not see a change made inside it."""
    config = pd_config
    for role, desired in counts.items():
        pool = (config or {}).get(role) or {}
        if desired != (1 if pool.get("replicas") is None else int(pool["replicas"])):  # unset renders as 1
            config = {**(config or {}), role: {**pool, "replicas": desired}}
    return config


async def _sync_live_changes(db: AsyncSession, dep: CustomModelDeployment, live: dict[str, dict | None]) -> None:
    """Store what ``live_changes.detect`` finds in the reads of this pass, and say so once.

    ``live`` maps each pool to its Deployment read. A new or different change is a warning
    (Slack); the same change on a later pass is silent; a change that is gone is an info.
    """
    if any(not (live.get(pool) or {}).get("engine_records") for pool in live_changes.pool_deployments(dep)):
        return  # a pool that was not read says nothing: neither cleared nor reported again
    found = live_changes.detect(dep, live)
    stored = getattr(dep, "live_changes", None)
    if found is None:
        if stored:
            dep.live_changes = None
            await _record_event(
                db, dep, "LiveChangesCleared", "info", None, None, "The cluster matches the portal again"
            )
        return
    if stored and stored.get("live_hash") == found["live_hash"]:
        return
    dep.live_changes = {**found, "detected_at": datetime.now(UTC).isoformat()}
    message = "Changed in the cluster outside the portal: " + live_changes.summary(found)
    event = await _record_event(db, dep, "LiveChanged", "warning", None, None, message)
    await _maybe_alert(db, event, dep)


async def _adopt_legacy_names(db: AsyncSession, k8s, dep: CustomModelDeployment) -> bool:
    """Switch the row to its pre-rename object names when those are what exists.

    Called only after the current names were not found. A deployment created
    before the short ``-dep`` / ``-svc`` suffixes still runs under the old ones;
    without this it reads as Missing and a delete leaves its objects behind.

    A matching name is not enough: once adopted, the portal patches and deletes
    the object. It must carry the portal's managed-by label and this model's
    label, so neither someone else's Deployment nor another portal model whose
    old name collides (``a_b`` / ``a-b``) is ever taken over.
    """
    if getattr(dep, "legacy_names", False):
        return False
    for key, name in k8s_resource_names(dep, legacy=True).items():
        if not key.endswith("deployment"):
            continue
        live = await k8s.read_deployment(dep.namespace, name)
        if live is None:
            continue
        labels = live.get("labels") or {}
        if labels.get(LABEL_OWNER) not in PORTAL_OWNERS or labels.get(LABEL_MODEL) != model_label(dep.model_name):
            logger.warning(
                "Deployment %s/%s has the original name of %s but not its portal labels; leaving it alone",
                dep.namespace,
                name,
                dep.model_name,
            )
            continue
        dep.legacy_names = True
        await _record_event(
            db, dep, "LegacyNamesAdopted", "info", None, None,
            f"Found the deployment under its original object names ({name}); keeping them",
        )
        return True
    return False


async def _still_wanted(db: AsyncSession, dep: CustomModelDeployment) -> bool:
    """Re-read the request and the id under a row lock: True when it still stands and there is no id.

    The pass read the row before its cluster reads; a person may have cancelled the
    request, or the API may have registered the deployment, since. The lock holds
    those writers off until this pass commits, so one entry is made at most. The name, the
    address, the prices and the groups come with the request, so they are read again too.
    """
    asked = ["litellm_model_name", "litellm_api_base", "litellm_prices", "litellm_access_groups"]
    await db.refresh(dep, attribute_names=["litellm_wanted", "litellm_model_id", *asked], with_for_update=True)
    return bool(dep.litellm_wanted) and not dep.litellm_model_id


async def _registration_failed(db: AsyncSession, dep: CustomModelDeployment) -> bool:
    """True while the deployment's last registration outcome is a failure.

    Read after an attempt failed, to give an outage one event and one alert, not one
    per pass. A registration, a failure and an unregistration are the outcomes, so a
    failure after an unregistration is a new outage.
    """
    last = await db.scalar(
        select(CustomModelDeploymentEvent.event_type)
        .where(
            CustomModelDeploymentEvent.deployment_id == dep.id,
            CustomModelDeploymentEvent.event_type.in_(
                ("LitellmRegistered", "LitellmRegisterFailed", "LitellmUnregistered")
            ),
        )
        .order_by(CustomModelDeploymentEvent.created_at.desc())
        .limit(1)
    )
    return last == "LitellmRegisterFailed"


async def reconcile_once() -> dict:
    """Single pass: poll K8s, sync status, emit events, and register a Ready deployment in LiteLLM
    only when its registration was requested.

    Each deployment runs in its own savepoint: an unexpected error undoes that
    deployment's changes only and the pass continues with the next one.
    """
    polled = 0
    transitions = 0
    registered = 0
    seen: list[Seen] = []

    litellm = LiteLLMClient()
    try:
        async with async_session_factory() as db:
            result = await db.execute(select(CustomModelDeployment))
            deployments = result.scalars().all()
            for dep in deployments:
                if getattr(dep, "validation_state", None) in ("candidate", "retired"):
                    continue
                polled += 1
                name = dep.model_name  # read before a rollback can expire the row
                try:
                    async with db.begin_nested():
                        k8s = await k8s_for_cluster(db, dep.cluster_id)
                        one_pass = _reconcile_pd if pd_serving.is_pd(dep) else _reconcile_aggregated
                        t, r = await one_pass(db, litellm, k8s, dep)
                        noted = Seen(dep.id, datetime.now(UTC), ready_counts(dep))
                except K8sNotConfigured:
                    logger.warning("K8s not configured; skipping reconciler pass")
                    return {"polled": 0, "transitions": 0, "registered": 0, "skipped": True}
                except ApiException:
                    logger.exception("K8s status read failed for %s", name)
                    continue
                except Exception:
                    logger.exception("Reconciling %s failed; continuing with the other deployments", name)
                    continue
                seen.append(noted)
                transitions += t
                registered += r

            await db.commit()
            # Apart from the pass, which may wait long for a cluster: until it ended, no deployment whose
            # history it had written could be deleted.
            await note_replicas(db, seen)
            await db.commit()
    except Exception:
        logger.exception("Reconciler pass failed")

    return {"polled": polled, "transitions": transitions, "registered": registered}


async def _reconcile_aggregated(
    db: AsyncSession, litellm: LiteLLMClient, k8s, dep: CustomModelDeployment
) -> tuple[int, int]:
    """One pass for a single-pool serving → ``(transitions, registered)``."""
    names = k8s_resource_names(dep)
    try:
        observed = await k8s.read_deployment_status(dep.namespace, names["deployment"])
    except ApiException as e:
        if e.status != 404:
            raise
        observed = None
    if observed is None and await _adopt_legacy_names(db, k8s, dep):
        names = k8s_resource_names(dep)
        observed = await k8s.read_deployment_status(dep.namespace, names["deployment"])
    if observed is None:
        # Deployment vanished from cluster; mark as missing but keep DB row
        if dep.status == "Missing":
            return 0, 0
        ev = await _record_event(
            db, dep, "MissingFromCluster", "warning", dep.status, "Missing", "K8s Deployment not found"
        )
        dep.status = "Missing"
        dep.status_message = "K8s Deployment not found"
        dep.last_synced_at = datetime.now(UTC)
        await db.flush()
        await _maybe_alert(db, ev, dep)
        return 1, 0

    transitions = 0
    registered = 0
    desired = _live_count(observed, dep.replicas)
    new_status, message = classify(observed, desired)
    pods_status = new_status
    router_base = None
    # While a cutover is pending the model's Ingress serves: status and registration follow its pods.
    if aggregated_router.enabled(dep) and not getattr(dep, "router_cutover_pending", False) and new_status == "Ready":
        router_base, reason = await _router_target(db, dep)
        if reason:
            new_status, message = "Updating", reason
    cluster_ip = await k8s.read_service_cluster_ip(dep.namespace, names["service"])

    # Build a small set of updates so we only flush when something changed
    changed = False
    if cluster_ip and cluster_ip != dep.service_cluster_ip:
        dep.service_cluster_ip = cluster_ip
        changed = True
    if desired != dep.replicas:
        dep.replicas = desired
        changed = True
    if observed["ready"] != dep.ready_replicas:
        dep.ready_replicas = observed["ready"]
        changed = True
    if message != dep.status_message:
        dep.status_message = message
        changed = True

    transitioned = new_status != dep.status
    if transitioned:
        transition = (dep.status, new_status)
        severity = _severity_for(transition)
        ev = await _record_event(db, dep, "StatusChanged", severity, dep.status, new_status, message)
        transitions += 1
        dep.status = new_status
        dep.last_synced_at = datetime.now(UTC)
        changed = True
        # Slack fan-out for warning/error
        await _maybe_alert(db, ev, dep)

    # Register while someone's request stands, the deployment is Ready and it has no
    # LiteLLM id: on any pass, so a failed attempt is retried and a request made later
    # is served. The request is re-read under a row lock first.
    wants_registration = (
        new_status == "Ready"
        and getattr(dep, "litellm_wanted", False)
        and not dep.litellm_model_id
        and getattr(dep, "validation_state", None) not in ("candidate", "retired")
    )
    if wants_registration and await _still_wanted(db, dep):
        model_id = await _register_with_litellm(litellm, dep, api_base=router_base, idempotent=True)
        if model_id:
            dep.litellm_model_id = model_id
            await _ensure_catalog(db, litellm_name(dep), dep.updated_by or "system")
            await _record_event(
                db, dep, "LitellmRegistered", "info", None, None, f"Registered as LiteLLM model id={model_id}"
            )
            registered += 1
        elif not await _registration_failed(db, dep):  # one event and one alert per outage, not one per pass
            ev2 = await _record_event(
                db, dep, "LitellmRegisterFailed", "error", None, None, "LiteLLM /model/new failed; retrying each pass"
            )
            await _maybe_alert(db, ev2, dep)

    await _sync_live_changes(db, dep, {live_changes.MAIN: observed})
    if changed:
        dep.last_synced_at = datetime.now(UTC)
    # Last: nothing after an Ingress swap can fail this deployment's savepoint and undo its record.
    # The router gate above applies from the next pass.
    if aggregated_router.enabled(dep):
        await _cutover_router(db, dep, pods_status, observed)
    return transitions, registered


async def _reconcile_pd(db: AsyncSession, litellm: LiteLLMClient, k8s, dep: CustomModelDeployment) -> tuple[int, int]:
    """One pass for a prefill/decode serving → ``(transitions, registered)``.

    Status/ready_replicas mirror the role view (ready = decode's ready pods);
    registration needs a standing request (``litellm_wanted``) and waits for the
    router stack: the router is read only for a Ready serving that someone asked
    to register. While it is not Healthy the row stays Ready with a "waiting for
    router" message and the check repeats every pass; once it is Healthy the
    registration is attempted on every pass until the row has an id, and a
    failed attempt is retried on later passes.
    """
    transitions = 0
    registered = 0
    new_status, message, per_role, observed = await _observe_pd(k8s, dep)
    if new_status == "Missing" and await _adopt_legacy_names(db, k8s, dep):
        new_status, message, per_role, observed = await _observe_pd(k8s, dep)
    names = k8s_resource_names(dep)
    prev = dict(dep.pd_status or {})
    router_state: dict = dict(prev.get("router") or {})

    wants_registration = (
        new_status == "Ready"
        and getattr(dep, "litellm_wanted", False)
        and not dep.litellm_model_id
        and getattr(dep, "validation_state", None) not in ("candidate", "retired")
    )
    api_base = None
    if wants_registration:
        api_base, reason = await _router_target(db, dep)
        router_state = {"ready": api_base is not None, "reason": reason, "api_base": api_base}
        if api_base is None:
            message = f"Serving ready; waiting for the router: {reason}"
    elif router_state.get("ready") is False:
        router_state = {}  # a wait nobody is registering for is stale; the router is not read here

    cluster_ip = await k8s.read_service_cluster_ip(dep.namespace, names["decode_service"])
    changed = False
    if cluster_ip and cluster_ip != dep.service_cluster_ip:
        dep.service_cluster_ip = cluster_ip
        changed = True
    counts = {role: per_role[role]["desired"] for role in pd_serving.ROLES if observed[role] is not None}
    if _pool_counts(dep.pd_config, counts) != dep.pd_config:
        # The counts share a column with the pools' settings, and this pass read the row before
        # its cluster reads. Settings saved since (an edit, an import) must not be written back
        # as they were: read the column again, locked, and put the counts into that.
        await db.refresh(dep, attribute_names=["pd_config"], with_for_update=True)
        config = _pool_counts(dep.pd_config, counts)
        if config != dep.pd_config:
            dep.pd_config = config
            changed = True
    ready = int(per_role["decode"]["ready"])
    if ready != dep.ready_replicas:
        dep.ready_replicas = ready
        changed = True
    if message != dep.status_message:
        dep.status_message = message
        changed = True
    pd_status = {**per_role, "router": router_state}
    if pd_status != prev:
        dep.pd_status = pd_status
        changed = True

    transitioned = new_status != dep.status
    if transitioned:
        event_type = "MissingFromCluster" if new_status == "Missing" else "StatusChanged"
        severity = "warning" if new_status == "Missing" else _severity_for((dep.status, new_status))
        ev = await _record_event(db, dep, event_type, severity, dep.status, new_status, message)
        transitions += 1
        dep.status = new_status
        changed = True
        await _maybe_alert(db, ev, dep)

    # Register while someone's request stands, the serving is Ready and the router is
    # up, on any pass; the request is re-read under a row lock first.
    if wants_registration and api_base and await _still_wanted(db, dep):
        model_id = await _register_with_litellm(litellm, dep, api_base=api_base, idempotent=True)
        if model_id:
            dep.litellm_model_id = model_id
            await _ensure_catalog(db, litellm_name(dep), dep.updated_by or "system")
            await _record_event(
                db,
                dep,
                "LitellmRegistered",
                "info",
                None,
                None,
                f"Registered as LiteLLM model id={model_id} via router {api_base}",
            )
            registered += 1
        elif not await _registration_failed(db, dep):  # one event and one alert per outage, not one per pass
            ev2 = await _record_event(
                db, dep, "LitellmRegisterFailed", "error", None, None, "LiteLLM /model/new failed; retrying each pass"
            )
            await _maybe_alert(db, ev2, dep)
        changed = True

    await _sync_live_changes(db, dep, observed)
    if changed:
        dep.last_synced_at = datetime.now(UTC)
        await db.flush()
    return transitions, registered


async def _maybe_alert(
    db: AsyncSession,
    event: CustomModelDeploymentEvent,
    dep: CustomModelDeployment,
) -> None:
    """Send Slack notification for warning/error events. Marks alert_sent=True after."""
    if event.severity not in ("warning", "error"):
        return
    sent = await send_deployment_event_notification(
        model_name=dep.model_name,
        namespace=dep.namespace,
        event_type=event.event_type,
        severity=event.severity,
        message=event.message,
    )
    if sent:
        event.alert_sent = True
        await db.flush()


async def reconcile_loop(interval_seconds: int = 60) -> None:
    logger.info("Starting model deployment reconciler (interval=%ds)", interval_seconds)
    while True:
        try:
            r = await reconcile_once()
            if r.get("transitions", 0) or r.get("registered", 0):
                logger.info(
                    "Reconciler: polled=%d transitions=%d registered=%d",
                    r.get("polled", 0),
                    r["transitions"],
                    r["registered"],
                )
        except Exception:
            logger.exception("Reconciler loop error")
        await asyncio.sleep(interval_seconds)
