"""Read every cluster and LiteLLM once a minute for the model board, so that no screen has to ask them.

Each source has a row of its own. A source that is slow or gone keeps its last data and does not hold up the others.
"""

import asyncio
import logging
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
from kubernetes_asyncio.client.exceptions import ApiException
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.clients.k8s import K8sClient
from app.clients.litellm import LiteLLMClient
from app.config import settings
from app.db.models.custom_board_source import CustomBoardSource as Source
from app.db.models.custom_external_serving import CustomExternalServing
from app.db.models.custom_gpu_profile import CustomGpuProfile
from app.db.models.custom_k8s_cluster import CustomK8sCluster
from app.db.models.custom_llmd_stack import CustomLlmdStack
from app.db.models.custom_model_deployment import CustomModelDeployment
from app.db.session import async_session_factory
from app.services.board_cluster import GpuNaming, read_cluster
from app.services.clusters import NamespaceScope
from app.services.gpu_profiles import DEFAULT_GPU_LABEL_KEY, DEFAULT_GPU_RESOURCE_KEY, profile_label_key
from app.services.model_board import DEFAULT, LITELLM, service_address
from app.services.serving_topology import _cloud_provider, _endpoint

logger = logging.getLogger(__name__)

_PATIENCE = 20  # seconds for one source
_AGAIN = timedelta(seconds=50)  # less than a turn, so that a turn that starts a little early is not skipped
_PAGES = 2  # in memory at once, over all clusters
_FALLBACKS = {"error": "fallbacks", "context": "context_window_fallbacks", "policy": "content_policy_fallbacks"}


@dataclass
class _Cluster:
    source: str
    row: CustomK8sCluster | None
    naming: GpuNaming
    namespaces: set[str] = field(default_factory=set)


def _client_of(row: CustomK8sCluster | None) -> K8sClient:
    return NamespaceScope(row, "").client()


def _model_of(target) -> str | None:
    """A name, or a name with settings of its own."""
    name = target.get("model") if isinstance(target, dict) else target
    return name if isinstance(name, str) else None


def _fallbacks(kind: str, entries) -> list[dict]:
    found = []
    for entry in entries or []:
        for name, targets in (entry if isinstance(entry, dict) else {"*": [entry]}).items():
            names = [n for t in (targets if isinstance(targets, list) else [targets]) if (n := _model_of(t))]
            found.append({"kind": kind, "from": name, "to": names})
    return found


async def read_litellm(client: LiteLLMClient) -> dict:
    """Names, addresses and providers. Keys, passwords and what follows a ``?`` stay behind."""
    models = []
    for row in await client.get_model_info():
        params, info = row.get("litellm_params") or {}, row.get("model_info") or {}
        if row.get("model_name") and info.get("id"):
            url = _endpoint(params.get("api_base"))
            models.append({
                "name": row["model_name"], "id": info["id"], "base": url and url.geturl(),
                "provider": _cloud_provider(params, info, url),
            })
    try:
        names = await client.get_router_names()
    except httpx.HTTPStatusError as exc:  # an old LiteLLM has no such address
        logger.info("LiteLLM does not tell its aliases and fallbacks (HTTP %s)", exc.response.status_code)
        names = {}
    aliases = {alias: _model_of(target) for alias, target in (names.get("model_group_alias") or {}).items()}
    return {
        "models": models,
        "aliases": {alias: name for alias, name in aliases.items() if name},
        "fallbacks": [f for kind, key in _FALLBACKS.items() for f in _fallbacks(kind, names.get(key))],
    }


async def _clusters(db) -> list[_Cluster]:
    """All registered ones and that of the portal's own kubeconfig, with the namespaces to look into."""
    profiles = defaultdict(list)
    for profile in await db.scalars(select(CustomGpuProfile)):
        profiles[profile.cluster_id].append(profile)

    def cluster(row: CustomK8sCluster | None) -> _Cluster:
        key = (row and row.gpu_label_key) or DEFAULT_GPU_LABEL_KEY
        of = profiles[row and row.id]
        return _Cluster(str(row.id) if row else DEFAULT, row, GpuNaming(
            key,
            tuple((profile_label_key(p, key), p.label_value, p.name) for p in of),
            tuple(sorted({DEFAULT_GPU_RESOURCE_KEY, *(p.gpu_resource_key for p in of)})),
        ), {(row and row.namespace) or settings.k8s_default_namespace})

    rows = [*await db.scalars(select(CustomK8sCluster)), *([None] if settings.kubeconfig_path else [])]
    found = {row and row.id: cluster(row) for row in rows}
    for model in (CustomModelDeployment, CustomExternalServing, CustomLlmdStack):
        for cluster_id, namespace in await db.execute(select(model.cluster_id, model.namespace).distinct()):
            if cluster_id in found and namespace:
                found[cluster_id].namespaces.add(namespace)
    # LiteLLM may call a service where the portal has nothing.
    data = await db.scalar(select(Source.data).where(Source.source == LITELLM)) or {}
    called = {at[1] for m in data.get("models", []) if (at := service_address(m["base"]))}
    for one in found.values():
        one.namespaces |= called
    return list(found.values())


def _said(exc: Exception) -> str:
    """What went wrong, without what the other side wrote: that may quote what it was sent."""
    if isinstance(exc, ApiException) and exc.status:
        return f"HTTP {exc.status}"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return "timeout" if isinstance(exc, TimeoutError) else type(exc).__name__


async def _read(source: str, read: Callable[[], Awaitable[dict]]) -> None:
    """Once for all workers: whoever notes the try first reads."""
    claim = insert(Source).values(source=source).on_conflict_do_update(
        index_elements=[Source.source], set_={"tried_at": func.now()}, where=Source.tried_at <= func.now() - _AGAIN
    )
    async with async_session_factory() as db:
        mine = await db.scalar(claim.returning(Source.source))
        await db.commit()
    if not mine:
        return
    try:
        async with asyncio.timeout(_PATIENCE):
            result = {"data": await read(), "seen_at": func.now(), "error": None}
    except Exception as exc:
        result = {"error": _said(exc)}
        logger.warning("The model board could not read %s (%s)", source, result["error"])
    async with async_session_factory() as db:
        # Not an upsert: the row of a cluster that was removed meanwhile stays away.
        await db.execute(update(Source).where(Source.source == source).values(**result))
        await db.commit()


async def read_once() -> None:
    async with async_session_factory() as db:
        clusters = await _clusters(db)
        await db.execute(delete(Source).where(Source.source.not_in([LITELLM, *(c.source for c in clusters)])))
        await db.commit()
    pages = asyncio.Semaphore(_PAGES)

    def reads(cluster: _Cluster):
        async def read() -> dict:
            now = datetime.now(UTC)
            return await read_cluster(_client_of(cluster.row), cluster.namespaces, cluster.naming, now, pages)

        return read

    await asyncio.gather(
        _read(LITELLM, lambda: read_litellm(LiteLLMClient())), *(_read(c.source, reads(c)) for c in clusters)
    )


async def board_loop(interval_seconds: float = 60) -> None:
    while True:
        started = time.monotonic()
        try:
            await read_once()
        except Exception as exc:
            logger.warning("The model board could not be read (%s)", type(exc).__name__)
        await asyncio.sleep(max(1, interval_seconds - (time.monotonic() - started)))
