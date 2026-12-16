"""The cluster and namespace a saved recipe is sized on when nobody has chosen one.

A recipe names GPU profiles and storages, and both exist per cluster. Sizing it on a
cluster that lacks them shows no values, so the default is a cluster that has them.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models.custom_gpu_profile import CustomGpuProfile
from app.db.models.custom_k8s_cluster import CustomK8sCluster
from app.db.models.custom_storage import CustomStorageBinding
from app.services.pd_serving import ROLES, is_pd
from app.services.storage_mounts import pick_binding


@dataclass(frozen=True)
class DefaultTarget:
    cluster_id: uuid.UUID | None  # None = the portal's own cluster
    namespace: str | None  # None = the cluster's own namespace
    # GPU profiles the recipe names that this cluster does not have. Empty when it can be sized there.
    missing_gpu_types: tuple[str, ...] = ()


def _pools(recipe) -> list[dict]:
    config = getattr(recipe, "pd_config", None) or {}
    return [config.get(role) or {} for role in ROLES] if is_pd(recipe) else []


def gpu_types(recipe) -> list[str]:
    """Every GPU profile the recipe is placed with: its own and each P/D pool's."""
    named = [getattr(recipe, "gpu_type", None), *(pool.get("gpu_type") for pool in _pools(recipe))]
    return sorted({name for name in named if name})


def storage_ids(recipe) -> list[str]:
    """Every storage the recipe mounts, the lists of its P/D pools included."""
    entries = [*(getattr(recipe, "storages", None) or [])]
    for pool in _pools(recipe):
        entries += pool.get("storages") or []
    return sorted({str(entry["storage_id"]) for entry in entries if entry.get("storage_id")})


def _namespace(cluster_id, own: str, storages: list[str], bindings: list) -> tuple[str | None, int]:
    """The namespace of the cluster that binds most of the storages, and how many it leaves unbound."""
    here = [binding for binding in bindings if binding.cluster_id == cluster_id]
    others = sorted({binding.namespace for binding in here if binding.namespace} - {own})

    def unbound(namespace: str) -> int:
        return sum(pick_binding(here, storage, cluster_id, namespace) is None for storage in storages)

    best = min([own, *others], key=unbound)  # the cluster's own namespace when it is as good as any
    return (None if best == own else best), unbound(best)


def choose_target(recipe, clusters, profiles, bindings, *, portal_namespace: str, portal_cluster: bool):
    """Pick the target from what the portal has registered: clusters, GPU profiles, storage bindings.

    A cluster qualifies when it has every GPU profile the recipe names. Among those the one that
    binds the recipe's storages is preferred, in the namespace that binds them. Clusters that are
    equal keep the order the screens used before: the representative cluster, the portal's own,
    then by name. When none qualifies that order alone decides, and the result names what is missing.
    """
    needed, storages = gpu_types(recipe), storage_ids(recipe)
    registered: dict[uuid.UUID | None, set[str]] = {}
    for profile in profiles:
        if profile.enabled:
            registered.setdefault(profile.cluster_id, set()).add(profile.name)
    places = [(cluster.id, cluster.name, cluster.namespace or portal_namespace, cluster.is_default)
              for cluster in clusters]
    if portal_cluster or not places:  # without a kubeconfig of its own the portal reaches only registered clusters
        places.append((None, "", portal_namespace, False))
    candidates = []  # (target, storages it leaves unbound, its place in the order of before)
    for cluster_id, name, own_namespace, representative in places:
        missing = tuple(gpu for gpu in needed if gpu not in registered.get(cluster_id, ()))
        namespace, unbound = _namespace(cluster_id, own_namespace, storages, list(bindings))
        before = (not representative, cluster_id is not None, name)
        candidates.append((DefaultTarget(cluster_id, namespace, missing), unbound, before))
    qualified = [candidate for candidate in candidates if not candidate[0].missing_gpu_types]
    if qualified:
        return min(qualified, key=lambda candidate: candidate[1:])[0]
    return min(candidates, key=lambda candidate: candidate[2])[0]


async def default_target(db: AsyncSession, recipe) -> DefaultTarget:
    """The target of ``recipe`` from the portal database. It reaches no cluster."""
    needed, storages = gpu_types(recipe), storage_ids(recipe)
    clusters = (await db.execute(select(CustomK8sCluster))).scalars().all()
    profiles = bindings = ()
    if needed:
        profiles = (
            await db.execute(select(CustomGpuProfile).where(CustomGpuProfile.name.in_(needed)))
        ).scalars().all()
    if storages:
        mounted = CustomStorageBinding.storage_id.in_([uuid.UUID(storage) for storage in storages])
        bindings = (await db.execute(select(CustomStorageBinding).where(mounted))).scalars().all()
    return choose_target(
        recipe, clusters, profiles, bindings,
        portal_namespace=settings.k8s_default_namespace, portal_cluster=bool(settings.kubeconfig_path),
    )
