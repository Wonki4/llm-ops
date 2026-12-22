"""Match a measured validation deployment against the current serving configuration."""

import hmac
import json
from copy import deepcopy
from types import SimpleNamespace

from app.config import settings
from app.services import crypto, pd_serving, recipe_reapply

# Only fields that can affect compute, workload identity or routing. Publication
# status and LiteLLM IDs change when a verified private deployment is promoted.
_FIELDS = (
    "id",
    "cluster_id",
    "namespace",
    "model_name",
    "model_path",
    "image",
    "engine",
    "engine_args",
    "vllm_extra_args",
    "env",
    "runtime",
    "serving_mode",
    "gpu_type",
    "gpu_count",
    "gpu_resource_key",
    "replicas",
    "cpu_request",
    "cpu_limit",
    "memory_request",
    "memory_limit",
    "node_selector",
    "tolerations",
    "storages",
    "probes",
    "pd_config",
    "router",
    "llmd_release_id",
    "router_stack_id",
    "common_labels",
    "common_annotations",
    "ingress_host",
    "ingress_path",
    "ingress_class",
)


# An air-gapped validation adds these to its candidates; they do not change how fast the server runs.
_OFFLINE_ENV = {"HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE"}


def with_counts_of(fields: dict, other: dict) -> dict:
    """``fields`` of a deployment with the replica counts, per pool for P/D, of ``other``."""
    out = {**fields, "replicas": other.get("replicas")}
    if fields.get("serving_mode") == "pd":
        config = dict(fields.get("pd_config") or {})
        for role in pd_serving.ROLES:
            pool = {key: value for key, value in (config.get(role) or {}).items() if key != "replicas"}
            counted = (other.get("pd_config") or {}).get(role) or {}
            config[role] = {**pool, **({"replicas": counted["replicas"]} if "replicas" in counted else {})}
        out["pd_config"] = config
    return out


def deployment_identity(dep, measured: dict | None = None) -> str:
    """``measured``, a serving snapshot, recomputes the identity as if the deployment ran at its replica counts."""
    fields = {key: getattr(dep, key, None) for key in _FIELDS}
    if measured is not None:
        fields = with_counts_of(fields, measured)
    payload = json.dumps(fields, sort_keys=True, separators=(",", ":"), default=str).encode()
    secret = (settings.encryption_key or settings.session_secret_key).encode()
    # The input can include secret-backed configuration; a published hash must
    # not allow guessing credentials offline. Key rotation invalidates evidence.
    # v2: the router moved from aggregated_router to the router and llmd_release_id fields,
    # and every aggregated deployment became routed. v1 evidence measured a different serving
    # path and cannot be recomputed once migration 074 drops the old column, so it resets.
    return hmac.digest(secret, b"llmops-capacity-deployment-v2\0" + payload, "sha256").hex()


def validated_configurations(candidate, assets: dict | None) -> list[dict]:
    """The deployment fields a validation candidate was measured with, in both ways a deployment can hold
    them: as the recipe gave them, and with the image and revisions the validation pinned, which is
    how a search saves its winner. They can hold credentials: compare them, never return them.
    """
    from app.services.recipe_validations import current_deployment_fields, unpack
    from app.services.validation_runtime import apply_pins

    try:
        fields = current_deployment_fields(unpack(candidate))
    except (ValueError, crypto.InvalidToken):
        # Planned before llm-d releases, which no deployment serves without today, or with an earlier key.
        return []
    if not assets:
        return [fields]
    pinned = SimpleNamespace(**deepcopy(fields))
    apply_pins(pinned, assets)
    return [fields, vars(pinned)]


def _online(fields: dict) -> dict:
    """``fields`` without the offline switches an air-gapped validation adds to the row and to each P/D pool."""

    def strip(env):
        return {key: value for key, value in (env or {}).items() if key not in _OFFLINE_ENV}

    out = {**fields, "env": strip(fields.get("env"))}
    if fields.get("pd_config"):
        out["pd_config"] = {
            key: {**value, "env": strip(value.get("env"))} if key in pd_serving.ROLES else value
            for key, value in fields["pd_config"].items()
        }
    return out


def runs_configuration(dep, measured: dict) -> bool:
    """The deployment serves what ``measured`` (see ``validated_configurations``) did, whatever its replica counts.

    Compared field by field as a re-apply of the recipe is. Left out is what every deployment has of its
    own: names, namespace, address, common labels and annotations, and the llm-d release it was given.
    """
    current = {key: getattr(dep, key, None) for key in (*recipe_reapply.RECIPE_FIELDS, "serving_mode", "replicas")}
    measured = with_counts_of(measured, current)
    return (
        (getattr(dep, "gpu_type", None) or None) == (measured.get("gpu_type") or None)
        and pd_serving.is_pd(dep) == (measured.get("serving_mode") == "pd")
        and not recipe_reapply.changes(SimpleNamespace(**_online(current)), _online(measured))
    )
