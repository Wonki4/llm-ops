"""Kubernetes client wrapper for model deployment management.

Same code path for local docker-compose (kubeconfig mounted via volume) and
in-cluster (Secret-mounted kubeconfig). When kubeconfig_path is empty the
client raises ApiException("not configured") so callers can surface a clean
error to the admin instead of crashing the request.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from kubernetes_asyncio import client, config
from kubernetes_asyncio.client.exceptions import ApiException

from app.config import settings
from app.services import engine_record
from app.services.model_deployment_manifests import LABEL_MODEL, LABEL_OWNER, PORTAL_OWNERS
from app.services.oidc_kubeconfig import prepare_oidc_kubeconfig

logger = logging.getLogger(__name__)

_PROBE_TIMEOUT_SECONDS = 35
_PROBE_API_TIMEOUT_SECONDS = 10

# Pods bound to a node and still holding resources (LIST pods field selector).
_ACTIVE_SCHEDULED_PODS = "spec.nodeName!=,status.phase!=Succeeded,status.phase!=Failed"


class K8sNotConfigured(RuntimeError):
    """Raised when the portal has no kubeconfig wired up."""


def _quantity_int(value) -> int:
    """Kubernetes quantity → int for whole-unit extended resources ("8", "2k")."""
    if value is None:
        return 0
    text = str(value).strip()
    try:
        return int(text)
    except ValueError:
        pass
    mult = {"k": 10**3, "M": 10**6, "G": 10**9, "Ki": 1024, "Mi": 1024**2, "Gi": 1024**3}
    for suffix, m in sorted(mult.items(), key=lambda kv: -len(kv[0])):
        if text.endswith(suffix):
            try:
                return int(float(text[: -len(suffix)]) * m)
            except ValueError:
                return 0
    try:
        return int(float(text))
    except ValueError:
        return 0


def _engine_records(deployment) -> dict[str, dict]:
    """``engine_record`` of each regular container, by name. Init containers (the P/D routing
    sidecar) are not engines."""
    containers = deployment.spec.template.spec.containers or []
    return {
        c.name: engine_record.engine_record({"name": c.name, "image": c.image, "command": c.command, "args": c.args})
        for c in containers
    }


def _applied_engine(deployment) -> dict:
    """The record of what the portal applied and the hash label beside it, each None when absent."""
    metadata = deployment.metadata
    return {
        "applied_engine": (metadata.annotations or {}).get(engine_record.ANNOTATION),
        "applied_engine_hash": (metadata.labels or {}).get(engine_record.LABEL),
    }


def _template_labels(deployment) -> dict[str, str]:
    """The labels of the pod template: what the Deployment's next pods carry."""
    template_meta = deployment.spec.template.metadata
    return dict((template_meta.labels if template_meta is not None else None) or {})


class K8sClient:
    """Thin wrapper that opens a fresh ApiClient per call.

    By default it loads the portal's mounted kubeconfig (``APP_KUBECONFIG_PATH``).
    Pass an in-memory kubeconfig dict + context to target a specific registered
    cluster instead — see ``app.services.clusters.k8s_for_cluster``.

    kubernetes-asyncio shares a session per ApiClient; reusing across requests
    is fragile inside FastAPI's event loop, so we open and close on each
    operation. Throughput is fine for the deployment-management cadence
    (rare admin actions + ~60s reconciler).
    """

    def __init__(
        self,
        kubeconfig: dict | None = None,
        context: str | None = None,
        kubeconfig_loader: Callable[[], Awaitable[tuple[dict, str]]] | None = None,
    ) -> None:
        self._kubeconfig = kubeconfig
        self._context = context
        self._kubeconfig_loader = kubeconfig_loader

    async def _api_client(self) -> client.ApiClient:
        if self._kubeconfig_loader is not None:
            kubeconfig, context = await self._kubeconfig_loader()
        elif self._kubeconfig is not None:
            if self._context is None:
                raise K8sNotConfigured("A context is required for an in-memory kubeconfig")
            kubeconfig, _ = await prepare_oidc_kubeconfig(
                self._kubeconfig, self._context, allow_refresh=False
            )
            context = self._context
        else:
            kubeconfig = None
            context = None
        if kubeconfig is not None:
            cfg = client.Configuration()
            await config.load_kube_config_from_dict(
                config_dict=kubeconfig, context=context, client_configuration=cfg
            )
            return client.ApiClient(configuration=cfg)
        if not settings.kubeconfig_path:
            raise K8sNotConfigured("APP_KUBECONFIG_PATH is empty; K8s features disabled")
        await config.load_kube_config(config_file=settings.kubeconfig_path)
        return client.ApiClient()

    async def probe(self) -> str:
        """Return the API version, with a deadline covering credentials and HTTP."""
        stage = "loading cluster credentials"
        api_client = None
        try:
            async with asyncio.timeout(_PROBE_TIMEOUT_SECONDS):
                api_client = await self._api_client()
                stage = "contacting the Kubernetes API (/version)"
                info = await client.VersionApi(api_client).get_code(_request_timeout=_PROBE_API_TIMEOUT_SECONDS)
                return info.git_version or "unknown"
        except TimeoutError as e:
            raise TimeoutError(f"Cluster connection test timed out while {stage}") from e
        finally:
            if api_client is not None:
                await api_client.close()

    async def scale_deployment(self, namespace: str, name: str, replicas: int) -> None:
        api_client = await self._api_client()
        try:
            await client.AppsV1Api(api_client).patch_namespaced_deployment(
                name=name,
                namespace=namespace,
                body={"spec": {"replicas": replicas}},
                _content_type="application/merge-patch+json",
            )
        finally:
            await api_client.close()

    async def create_or_patch(
        self, namespace: str, manifests: list[dict], *, resource_versions: dict[str, str] | None = None
    ) -> dict[str, dict]:
        """Apply a list of K8s manifests: create what is missing, update what exists.

        Deployments are *replaced*, so a field the portal no longer renders (an env
        var, a node-selector key, the preStop hook) really goes away; a merge patch
        would leave it in place. Services and Ingresses keep the merge patch: a
        Service's clusterIP is immutable and a replace would have to carry it.

        ``resource_versions`` maps a Deployment name to the version the caller decided on.
        The replace then fails with 409 when the Deployment changed after that read, instead
        of overwriting an edit the caller never saw.
        """
        api_client = await self._api_client()
        try:
            apps = client.AppsV1Api(api_client)
            core = client.CoreV1Api(api_client)
            net = client.NetworkingV1Api(api_client)
            rollout = {}
            for manifest in manifests:
                kind = manifest["kind"]
                name = manifest["metadata"]["name"]
                ns = manifest["metadata"].get("namespace", namespace)
                if kind == "Deployment":
                    applied = await self._upsert(
                        apps.read_namespaced_deployment,
                        apps.create_namespaced_deployment,
                        apps.replace_namespaced_deployment,
                        name,
                        ns,
                        manifest,
                        resource_version=(resource_versions or {}).get(name),
                    )
                    await self._record_stored_engine(apps, name, ns, manifest, applied)
                    rollout[name] = {"uid": applied.metadata.uid, "generation": applied.metadata.generation}
                elif kind == "Service":
                    await self._upsert(core.read_namespaced_service, core.create_namespaced_service, core.patch_namespaced_service, name, ns, manifest)
                elif kind == "Ingress":
                    await self._upsert(net.read_namespaced_ingress, net.create_namespaced_ingress, net.patch_namespaced_ingress, name, ns, manifest)
                else:
                    raise ValueError(f"Unsupported kind: {kind}")
            return rollout
        finally:
            await api_client.close()

    @staticmethod
    async def _record_stored_engine(apps, name: str, namespace: str, manifest: dict, applied) -> None:
        """Make the applied-engine record say what the API server stored.

        An admission webhook may rewrite the container (an image mirror, say). The record is
        what later reads compare with, so a record of the value we sent would report that
        rewrite as an edit made in the cluster.
        """
        sent = engine_record.parse_record((manifest["metadata"].get("annotations") or {}).get(engine_record.ANNOTATION))
        if sent is None:
            return
        stored = _engine_records(applied).get(sent["container"])
        if stored is None or stored == sent:
            return
        try:
            await apps.patch_namespaced_deployment(
                name=name,
                namespace=namespace,
                body={"metadata": engine_record.metadata_for(stored)},
                _content_type="application/merge-patch+json",
            )
        except ApiException as e:
            # The Deployment itself is applied. Failing here would undo the caller's row for a
            # record the reconciler will show as a difference an admin can import.
            logger.warning("could not record the stored engine of %s/%s: %s", namespace, name, e.reason)

    @staticmethod
    async def _upsert(
        read_fn, create_fn, update_fn, name: str, namespace: str, manifest: dict, *, resource_version: str | None = None
    ):
        """``update_fn`` is the replace or patch call for an object that already exists.
        ``resource_version`` replaces the one just read as the update's precondition."""
        try:
            live = await read_fn(name=name, namespace=namespace)
        except ApiException as e:
            if e.status != 404:
                raise
            return await create_fn(namespace=namespace, body=manifest)

        metadata = manifest["metadata"]
        model = metadata.get("labels", {}).get(LABEL_MODEL)
        if model is not None:
            labels = live.metadata.labels or {}
            if labels.get(LABEL_MODEL) != model or labels.get(LABEL_OWNER) not in PORTAL_OWNERS:
                raise ApiException(status=409, reason=f"{manifest['kind']} {namespace}/{name} belongs to another workload")
            resource_version = resource_version or live.metadata.resource_version
        if resource_version:
            manifest = {**manifest, "metadata": {**metadata, "resourceVersion": resource_version}}
        return await update_fn(name=name, namespace=namespace, body=manifest)

    async def patch_deployment_metadata(
        self, namespace: str, name: str, metadata: dict[str, dict], *, resource_version: str | None = None
    ) -> None:
        """Merge-patch only the Deployment's own ``annotations`` and ``labels`` (``None`` removes
        a key): no pod restarts. With ``resource_version`` the patch fails with 409 when the
        Deployment changed since that read."""
        metadata = {field: metadata[field] for field in ("annotations", "labels") if field in metadata}
        if resource_version:
            metadata["resourceVersion"] = resource_version
        api_client = await self._api_client()
        try:
            await client.AppsV1Api(api_client).patch_namespaced_deployment(
                name=name,
                namespace=namespace,
                body={"metadata": metadata},
                _content_type="application/merge-patch+json",
            )
        finally:
            await api_client.close()

    async def delete(self, namespace: str, names: dict[str, str]) -> None:
        """Delete a deployment's resources. ``names`` maps ``<prefix>deployment`` /
        ``<prefix>service`` / ``<prefix>ingress`` keys to object names (the
        aggregated trio or the P/D ``prefill_*``/``decode_*`` quartet).
        Ingresses go first, Deployments last; 404s are ignored."""
        api_client = await self._api_client()
        try:
            apps = client.AppsV1Api(api_client)
            core = client.CoreV1Api(api_client)
            net = client.NetworkingV1Api(api_client)
            ordered: list[tuple[str, str]] = []
            for kind, suffix in (("Ingress", "ingress"), ("Service", "service"), ("Deployment", "deployment")):
                ordered += [(kind, n) for key, n in names.items() if key.endswith(suffix) and n]
            for kind, n in ordered:
                try:
                    if kind == "Deployment":
                        await apps.delete_namespaced_deployment(name=n, namespace=namespace)
                    elif kind == "Service":
                        await core.delete_namespaced_service(name=n, namespace=namespace)
                    elif kind == "Ingress":
                        await net.delete_namespaced_ingress(name=n, namespace=namespace)
                except ApiException as e:
                    if e.status != 404:
                        raise
        finally:
            await api_client.close()

    async def read_manifests(self, namespace: str, names: dict[str, str]) -> list[tuple[str, str, dict | None]]:
        """Read this serving's objects as JSON, preserving fields unknown to the client SDK."""
        async with await self._api_client() as api_client:
            readers = {
                "deployment": client.AppsV1Api(api_client).read_namespaced_deployment,
                "service": client.CoreV1Api(api_client).read_namespaced_service,
                "ingress": client.NetworkingV1Api(api_client).read_namespaced_ingress,
            }
            resources = []
            for key, name in names.items():
                kind = key.rsplit("_", 1)[-1]
                response = await readers[kind](name, namespace, _preload_content=False, _request_timeout=10)
                async with response:
                    if response.status == 404:
                        obj = None
                    elif response.status == 200:
                        obj = await response.json()
                    else:
                        raise ApiException(status=response.status, reason=response.reason)
                resources.append((kind.capitalize(), name, obj))
            return resources

    async def read_deployment_status(self, namespace: str, name: str) -> dict[str, Any]:
        """Return {'ready', 'desired', 'available', 'updated', 'total', 'generation',
        'observed_generation', 'conditions'} — the rollout fields let ``classify``
        report Updating until every pod runs the current template — plus the engine
        containers and the applied-engine record, for the live-change check, and the
        Deployment's ``labels`` and its pod template's (``template_labels``), for the
        llm-d router cutover.

        Raises ApiException(404) when the deployment doesn't exist.
        """
        api_client = await self._api_client()
        try:
            apps = client.AppsV1Api(api_client)
            dep = await apps.read_namespaced_deployment_status(name=name, namespace=namespace, _request_timeout=10)
            return {
                "ready": int(dep.status.ready_replicas or 0),
                "desired": int(dep.spec.replicas or 0),
                "available": int(dep.status.available_replicas or 0),
                "updated": int(dep.status.updated_replicas or 0),
                "total": int(dep.status.replicas or 0),
                "uid": dep.metadata.uid,
                "generation": dep.metadata.generation,
                "observed_generation": dep.status.observed_generation,
                "conditions": [{"type": c.type, "status": c.status, "reason": c.reason, "message": c.message} for c in (dep.status.conditions or [])],
                **_applied_engine(dep),
                "engine_records": _engine_records(dep),
                "labels": dict(dep.metadata.labels or {}),
                "template_labels": _template_labels(dep),
            }
        finally:
            await api_client.close()

    async def read_service_cluster_ip(self, namespace: str, name: str) -> str | None:
        api_client = await self._api_client()
        try:
            core = client.CoreV1Api(api_client)
            try:
                svc = await core.read_namespaced_service(name=name, namespace=namespace)
                return svc.spec.cluster_ip
            except ApiException as e:
                if e.status == 404:
                    return None
                raise
        finally:
            await api_client.close()

    async def read_deployment(self, namespace: str, name: str) -> dict | None:
        """Live Deployment spec, sanitized for the external clone-bench builder.

        First container only (vLLM/SGLang servers are single-container); None on 404.
        """
        api_client = await self._api_client()
        try:
            apps = client.AppsV1Api(api_client)
            try:
                dep = await apps.read_namespaced_deployment(name=name, namespace=namespace)
            except ApiException as e:
                if e.status == 404:
                    return None
                raise
            pod = dep.spec.template.spec
            c = pod.containers[0]
            sanitize = api_client.sanitize_for_serialization
            return {
                "name": dep.metadata.name,
                "namespace": dep.metadata.namespace,
                "labels": dict(dep.metadata.labels or {}),
                "template_labels": _template_labels(dep),  # the llm-d router selects pods by one
                "replicas": int(dep.spec.replicas or 0),
                # For the live-change check: every regular container, the record of what the
                # portal applied, and the version an apply decided on this read must carry.
                "resource_version": dep.metadata.resource_version,
                **_applied_engine(dep),
                "engine_records": _engine_records(dep),
                "container": {
                    "name": c.name,
                    "image": c.image,
                    "command": list(c.command or []),
                    "args": list(c.args or []),
                    "env": [
                        {"name": e.name, "value": e.value} for e in (c.env or [])
                    ],
                    "env_raw": sanitize(c.env) or [],
                    "env_from": sanitize(c.env_from) or [],
                    "resources": sanitize(c.resources) or {},
                    "ports": sanitize(c.ports) or [],
                    "volume_mounts": sanitize(c.volume_mounts) or [],
                    "readiness_probe": sanitize(c.readiness_probe) or None,
                    "liveness_probe": sanitize(c.liveness_probe) or None,
                    "startup_probe": sanitize(c.startup_probe) or None,
                },
                "volumes": sanitize(pod.volumes) or [],
                "node_selector": dict(pod.node_selector or {}) or None,
                "tolerations": sanitize(pod.tolerations) or None,
                # Facts the recipe importer can only warn about (not clonable).
                "containers_count": len(pod.containers or []),
                "init_containers": [ic.name for ic in (pod.init_containers or [])],
                "affinity": sanitize(pod.affinity) or None,
            }
        finally:
            await api_client.close()

    async def list_gpu_nodes(self, label_key: str, resource_keys: list[str]) -> list[dict]:
        """Nodes that expose any of ``resource_keys``, with the GPU-type label value,
        allocatable counts and the sum of requests from non-terminal pods.

        Read-only (one LIST nodes + one LIST pods). Used by the GPU profile
        discovery endpoint; a node without the label reports ``label_value``
        None so the admin can see what is still unlabelled.

        The pod LIST is filtered server-side to scheduled, non-terminal pods, so
        finished Job pods (benchmarks etc.) don't bloat the response; the same
        conditions are re-checked below.
        """
        api_client = await self._api_client()
        try:
            core = client.CoreV1Api(api_client)
            nodes = (await core.list_node()).items
            pods = (await core.list_pod_for_all_namespaces(field_selector=_ACTIVE_SCHEDULED_PODS)).items
            requested: dict[str, dict[str, int]] = {}
            for pod in pods:
                node_name = pod.spec.node_name
                if not node_name or (pod.status.phase or "") in ("Succeeded", "Failed"):
                    continue
                bucket = requested.setdefault(node_name, {k: 0 for k in resource_keys})
                for c in pod.spec.containers or []:
                    reqs = (c.resources.requests if c.resources else None) or {}
                    for key in resource_keys:
                        bucket[key] += _quantity_int(reqs.get(key))
            out: list[dict] = []
            for n in nodes:
                allocatable = dict(n.status.allocatable or {})
                if not any(key in allocatable for key in resource_keys):
                    continue
                labels = dict(n.metadata.labels or {})
                out.append(
                    {
                        "name": n.metadata.name,
                        "label_value": labels.get(label_key),
                        "schedulable": not bool(n.spec.unschedulable),
                        "allocatable": {key: _quantity_int(allocatable.get(key)) for key in resource_keys},
                        "requested": requested.get(n.metadata.name, {k: 0 for k in resource_keys}),
                    }
                )
            return out
        finally:
            await api_client.close()

    async def list_pvcs(self, namespace: str) -> list[dict]:
        """PVCs in ``namespace`` with phase / capacity, for storage bindings."""
        api_client = await self._api_client()
        try:
            core = client.CoreV1Api(api_client)
            res = await core.list_namespaced_persistent_volume_claim(namespace=namespace)
            out = []
            for p in res.items:
                status = p.status
                spec = p.spec
                out.append(
                    {
                        "name": p.metadata.name,
                        "phase": status.phase if status else None,
                        "capacity": (status.capacity or {}).get("storage") if status else None,
                        "storage_class": spec.storage_class_name if spec else None,
                        "access_modes": list(spec.access_modes or []) if spec else [],
                    }
                )
            return sorted(out, key=lambda x: x["name"])
        finally:
            await api_client.close()

    # ─── ArgoCD Applications (custom resource) ──────────────────────

    _ARGO = dict(group="argoproj.io", version="v1alpha1", plural="applications")

    async def apply_application(self, namespace: str, manifest: dict) -> None:
        """Create-or-patch an argoproj.io Application in ``namespace``.

        Read then create (absent) or merge-patch (present) — mirrors
        create_or_patch for built-in kinds. ArgoCD's controller reconciles it.
        """
        api_client = await self._api_client()
        try:
            co = client.CustomObjectsApi(api_client)
            name = manifest["metadata"]["name"]
            try:
                await co.get_namespaced_custom_object(**self._ARGO, namespace=namespace, name=name)
                exists = True
            except ApiException as e:
                if e.status == 404:
                    exists = False
                else:
                    raise
            if exists:
                await co.patch_namespaced_custom_object(
                    **self._ARGO, namespace=namespace, name=name, body=manifest,
                    _content_type="application/merge-patch+json",
                )
            else:
                await co.create_namespaced_custom_object(**self._ARGO, namespace=namespace, body=manifest)
        finally:
            await api_client.close()

    async def get_application(self, namespace: str, name: str) -> dict | None:
        """Read an Application CR; None if it does not exist."""
        api_client = await self._api_client()
        try:
            co = client.CustomObjectsApi(api_client)
            try:
                return await co.get_namespaced_custom_object(**self._ARGO, namespace=namespace, name=name)
            except ApiException as e:
                if e.status == 404:
                    return None
                raise
        finally:
            await api_client.close()

    async def delete_application(self, namespace: str, name: str) -> None:
        """Delete an Application (cascades to its workloads); 404 swallowed."""
        api_client = await self._api_client()
        try:
            co = client.CustomObjectsApi(api_client)
            try:
                await co.delete_namespaced_custom_object(
                    **self._ARGO, namespace=namespace, name=name, propagation_policy="Foreground"
                )
            except ApiException as e:
                if e.status != 404:
                    raise
        finally:
            await api_client.close()

    async def list_deployments(self, namespace: str | None = None) -> list[dict]:
        """List the Deployments in ``namespace`` (None = every namespace), shaped for discovery.

        One LIST call. Used by the external-serving discovery scan, which asks for
        one namespace at a time; the RBAC ClusterRole already grants deployments list.
        """
        api_client = await self._api_client()
        try:
            apps = client.AppsV1Api(api_client)
            if namespace:
                result = await apps.list_namespaced_deployment(namespace=namespace)
            else:
                result = await apps.list_deployment_for_all_namespaces()
            items: list[dict] = []
            for dep in result.items:
                containers = dep.spec.template.spec.containers or []
                created = dep.metadata.creation_timestamp
                items.append(
                    {
                        "name": dep.metadata.name,
                        "namespace": dep.metadata.namespace,
                        "labels": dict(dep.metadata.labels or {}),
                        "created_at": created.isoformat() if created else None,
                        "containers": [{"image": c.image, "args": list(c.args or [])} for c in containers],
                        "replicas": int(dep.spec.replicas or 0),
                        "ready": int(dep.status.ready_replicas or 0),
                        "available": int(dep.status.available_replicas or 0),
                        "conditions": [
                            {"type": c.type, "status": c.status, "reason": c.reason, "message": c.message}
                            for c in (dep.status.conditions or [])
                        ],
                    }
                )
            return items
        finally:
            await api_client.close()

    # ─── Batch v1 (Jobs) — used by benchmark runner ─────────────────

    @staticmethod
    async def _create_owned_secret(api_client, namespace, secret, kind, name, uid, *, retry=False):
        # Create only after the owner exists. Kubernetes collects the Secret even
        # when the portal is down during Job TTL or temporary Deployment cleanup.
        owner = {"apiVersion": "batch/v1" if kind == "Job" else "apps/v1",
                 "kind": kind, "name": name, "uid": uid}
        body = {**secret, "metadata": {**secret["metadata"], "ownerReferences": [owner]}}
        try:
            await client.CoreV1Api(api_client).create_namespaced_secret(namespace, body)
        except ApiException as exc:
            if retry and exc.status == 409:
                return
            # Admission errors can echo the rejected Secret body.
            raise RuntimeError(f"Benchmark credential creation failed (Kubernetes HTTP {exc.status})") from None

    async def create_job(self, namespace: str, manifest: dict, *, secret: dict | None = None) -> None:
        api_client = await self._api_client()
        try:
            batch = client.BatchV1Api(api_client)
            job = await batch.create_namespaced_job(namespace=namespace, body=manifest)
            if secret:
                try:
                    await self._create_owned_secret(api_client, namespace, secret, "Job",
                                                    job.metadata.name, job.metadata.uid)
                except Exception:
                    await batch.delete_namespaced_job(
                        job.metadata.name, namespace, propagation_policy="Background",
                        body={"preconditions": {"uid": job.metadata.uid}},
                    )
                    raise
        finally:
            await api_client.close()

    async def ensure_benchmark_job_secret(self, namespace, manifest, secret):
        name = manifest["metadata"]["name"]
        async with await self._api_client() as api_client:
            job = await client.BatchV1Api(api_client).read_namespaced_job(name, namespace)
            if (job.metadata.labels or {}).get("bench-run") != manifest["metadata"]["labels"]["bench-run"]:
                raise RuntimeError("Benchmark Job owner changed during credential handoff")
            await self._create_owned_secret(api_client, namespace, secret, "Job", name, job.metadata.uid, retry=True)

    async def create_benchmark_serving(self, namespace, deployment, service, secret):
        name = deployment["metadata"]["name"]
        # Only attach credentials to a freshly created clone, never adopt an existing workload.
        api_client = await self._api_client()
        try:
            apps = client.AppsV1Api(api_client)
            owner = await apps.create_namespaced_deployment(namespace, deployment)
            try:
                await self._create_owned_secret(api_client, namespace, secret, "Deployment", name, owner.metadata.uid)
                await client.CoreV1Api(api_client).create_namespaced_service(namespace, service)
            except Exception:
                await apps.delete_namespaced_deployment(
                    name, namespace, body={"preconditions": {"uid": owner.metadata.uid}},
                )
                raise
        finally:
            await api_client.close()

    async def read_job_status(self, namespace: str, name: str) -> dict[str, Any]:
        """Return {'active': int, 'succeeded': int, 'failed': int, 'conditions': [...]}.

        Raises ApiException(404) when the Job is gone.
        """
        api_client = await self._api_client()
        try:
            batch = client.BatchV1Api(api_client)
            job = await batch.read_namespaced_job_status(name=name, namespace=namespace)
            return {
                "run_id": (job.metadata.labels or {}).get("bench-run"),
                "active": int(job.status.active or 0),
                "succeeded": int(job.status.succeeded or 0),
                "failed": int(job.status.failed or 0),
                "conditions": [
                    {"type": c.type, "status": c.status, "reason": c.reason, "message": c.message}
                    for c in (job.status.conditions or [])
                ],
            }
        finally:
            await api_client.close()

    async def read_job_pod_logs(self, namespace: str, job_name: str, tail_lines: int = 2000) -> str:
        """Concatenate logs from all pods owned by the Job.

        Used to harvest the runner's stdout JSON result. Returns empty string
        when no pods are found (e.g. Job spawned but pod not yet scheduled).
        """
        api_client = await self._api_client()
        try:
            core = client.CoreV1Api(api_client)
            pods = await core.list_namespaced_pod(
                namespace=namespace, label_selector=f"job-name={job_name}"
            )
            buf: list[str] = []
            for pod in pods.items:
                try:
                    log = await core.read_namespaced_pod_log(
                        name=pod.metadata.name,
                        namespace=namespace,
                        tail_lines=tail_lines,
                    )
                    buf.append(log or "")
                except ApiException:
                    continue
            return "\n".join(buf)
        finally:
            await api_client.close()

    async def delete_job(self, namespace: str, name: str) -> None:
        """Delete the Job and its pods. 404 swallowed (idempotent)."""
        api_client = await self._api_client()
        try:
            batch = client.BatchV1Api(api_client)
            try:
                await batch.delete_namespaced_job(
                    name=name,
                    namespace=namespace,
                    propagation_policy="Background",
                )
            except ApiException as e:
                if e.status != 404:
                    raise
        finally:
            await api_client.close()


def get_k8s_client() -> K8sClient:
    return K8sClient()


async def probe_cluster(kubeconfig: dict, context: str) -> str:
    """Connect to a cluster using an in-memory kubeconfig dict + context.

    Returns the cluster's server version string (e.g. "v1.29.4"). Raises on
    connection / auth failure. Used by the clusters settings "test connection"
    action; does not touch the portal's own mounted kubeconfig.
    """
    return await K8sClient(kubeconfig=kubeconfig, context=context).probe()
