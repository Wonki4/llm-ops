"""Move recipe and deployment router settings to router features and llm-d releases.

Upgrade, in this order:
1. Back up the old ``aggregated_router`` and the full ``pd_config`` of every recipe and
   deployment into custom_llmd_router_backup (table_name, row_id).
2. Recipes: ``router`` from ``convert_router``. Chart and image pins (and a P/D sidecar pin)
   that no release has yet get a ``migrated-<n>`` release; recipes have no release column.
3. Deployments: ``router`` the same way, plus ``llmd_release_id`` and ``llmd_image_tags``
   for every deployment with a router: from its stack's chart and values_snapshot when it has
   one, else from its own pins. A single-pool deployment without a router keeps no release.
4. Stacks: a deployment's stack gets that deployment's release; a standalone stack the
   release with its chart version and EPP tag, or none.
5. ``strip_legacy`` on every ``pd_config``, the legacy default sidecar args dropped where the
   release now gives the same, and the ``aggregated_router`` columns dropped.

Nothing that runs changes: model manifests render the same (a P/D decode sidecar keeps its
image and args through its release, tags and remaining explicit args) and stacks are not
re-rendered. Downgrade restores both old columns from the backup, clears what upgrade filled
and deletes the migrated releases nothing references.

Migrations never import app code, so the defaults below are copies: app/config.py, the router
defaults at b0bfdae (aggregated_router.defaults(), llmd_manifests.default_llmd_values and
PD_EPP_CONFIG_TEMPLATE, pd_serving.SIDECAR_ARGS), llmd_features field defaults and
llmd_render.OWNED_PATHS.
"""

import copy
import json
import logging
import os
import re
import uuid
from collections.abc import Mapping
from typing import NamedTuple

import sqlalchemy as sa
import yaml
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "074_llmd_router_backfill"
down_revision = "073_llmd_releases"
branch_labels = None
depends_on = None

# One warning per row whose old settings do not all carry over (the backup table keeps them).
log = logging.getLogger("alembic.runtime.migration")

_TABLES = ("custom_serving_recipe", "custom_model_deployment")
_BACKUP = "custom_llmd_router_backup"
_BY = "migration"
_MIGRATED = "migrated-"
_DESCRIPTION = "Pins migrated from recipes and deployments"

# Copies of the app/config.py defaults (as in 073).
_DEFAULTS = {
    "APP_LLMD_CHART_REPO": "oci://ghcr.io/llm-d/charts",
    "APP_LLMD_CHART_NAME": "llm-d-router-standalone",
    "APP_LLMD_CHART_VERSION": "v0.9.0",
    "APP_LLMD_EPP_IMAGE_REGISTRY": "ghcr.io",
    "APP_LLMD_EPP_IMAGE_REPOSITORY": "llm-d/llm-d-router-endpoint-picker",
    "APP_LLMD_EPP_IMAGE_TAG": "v0.9.0",
    "APP_LLMD_SIDECAR_IMAGE_REGISTRY": "ghcr.io",
    "APP_LLMD_SIDECAR_IMAGE_REPOSITORY": "llm-d/llm-d-router-disagg-sidecar",
    "APP_LLMD_SIDECAR_IMAGE_TAG": "main",
}

# pd_serving.SIDECAR_ARGS: what every decode sidecar without explicit args ran until now.
_SIDECAR_ARGS = ["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-proxy=false"]

# aggregated_router.DEFAULT_CHART_VERSION and DEFAULT_ENVOY_IMAGE at b0bfdae. The aggregated
# EPP tag defaulted to the chart version.
_AGG_CHART_VERSION = "v1.0.0"
_ENVOY_IMAGE = "docker.io/envoyproxy/envoy:distroless-v1.33.2"

# aggregated_router.defaults() at b0bfdae without its images (EPP image, Envoy preset image).
_AGG_DEFAULT_VALUES = {
    "router": {
        "epp": {
            "replicas": 1,
            "haMode": "all-active",
            "resources": {"requests": {"cpu": "8", "memory": "8Gi"}, "limits": {"memory": "16Gi"}},
        },
        "modelServers": {"matchLabels": {}},
        "inferencePool": {"create": False},
        "proxy": {
            "enabled": True,
            "proxyType": "envoy",
            "mode": "sidecar",
            "presets": {"envoy": {}},
            "resources": {"requests": {"cpu": "4", "memory": "8Gi"}, "limits": {"memory": "16Gi"}},
        },
    },
}

# llmd_manifests.PD_EPP_CONFIG_TEMPLATE at b0bfdae.
_PD_TEMPLATE = """apiVersion: llm-d.ai/v1alpha1
kind: EndpointPickerConfig
plugins:
- type: always-disagg-pd-decider
- type: disagg-profile-handler
  parameters:
    deciders:
      prefill: always-disagg-pd-decider
- type: prefill-filter
- type: decode-filter
- type: approx-prefix-cache-producer
  parameters:
    maxPrefixTokensToMatch: {prefix_tokens_to_match}
- type: inflight-load-producer
- type: prefix-cache-affinity-filter
  parameters:
    peakPrefillThroughput: {peak_prefill_throughput}
- type: token-load-scorer
- type: active-request-scorer
- type: max-score-picker
schedulingProfiles:
- name: prefill
  plugins:
  - pluginRef: prefill-filter
  - pluginRef: prefix-cache-affinity-filter
  - pluginRef: token-load-scorer
  - pluginRef: max-score-picker
- name: decode
  plugins:
  - pluginRef: decode-filter
  - pluginRef: active-request-scorer
  - pluginRef: max-score-picker
"""
_PD_CONFIG_FILE = "pd-config.yaml"
_PEAK = 33821  # pd_serving.DEFAULT_PEAK_PREFILL_THROUGHPUT
_TOKENS = 131072  # pd_serving.DEFAULT_PREFIX_TOKENS_TO_MATCH

# llmd_manifests.default_llmd_values("", serving_mode="pd") at b0bfdae without its EPP image.
_PD_DEFAULT_VALUES = {
    "router": {
        "epp": {
            "replicas": 1,
            "pluginsConfigFile": _PD_CONFIG_FILE,
            "pluginsCustomConfig": {
                _PD_CONFIG_FILE: _PD_TEMPLATE.format(peak_prefill_throughput=_PEAK, prefix_tokens_to_match=_TOKENS)
            },
        },
        "modelServers": {"type": "vllm", "targetPorts": [{"number": 8000}], "matchLabels": {}},
        "inferencePool": {"create": False},
    },
}

# Field defaults of the llmd_features features the mode defaults use (normalize_router form).
_FEATURE_DEFAULTS = {
    "load_balance": {"queue_weight": 2, "kv_cache_weight": 2},
    "prefix_cache": {"weight": 3, "no_hit_lru": False, "no_hit_lru_weight": 2},
    "prefix_affinity": {"peak_prefill_throughput": _PEAK, "max_prefix_tokens_to_match": _TOKENS,
                        "affinity_threshold": 0.8},
    "pd_disagg": {"decider": "always", "non_cached_tokens": 0, "decode_weight": 1},
}

# llmd_render.OWNED_PATHS: keys the portal sets itself, never in extra values.
_OWNED_PATHS = (
    "router.modelServers.matchLabels",
    "router.modelServers.targetPorts",
    "router.modelServers.type",
    "router.inferencePool.create",
    "router.epp.image",
    "router.proxy.image",
    "router.proxy.presets.envoy.image",
    "router.proxy.configMap.name",
    "router.epp.flags.endpoint-selector",
    "router.epp.flags.endpoint-target-ports",
    "router.epp.flags.pool-name",
    "router.epp.flags.pool-namespace",
    "router.epp.pluginsConfigFile",
    "router.epp.pluginsCustomConfig",
)
# Keys taken out of the values before comparing with the defaults: they move to the router's
# epp, proxy and features (the images become pins).
_MOVED_PATHS = (
    "router.epp.replicas",
    "router.epp.resources",
    "router.proxy.resources",
    "router.epp.pluginsConfigFile",
    "router.epp.pluginsCustomConfig",
)

# pd_serving.MODEL_NAME_PLACEHOLDER. Parsing swaps it for a token no default contains, so the
# placeholder survives into extra values and advanced EPP configs as written.
_PLACEHOLDER = re.compile(r"\{\{\s*model_name\s*\}\}")
_TOKEN = "__portal_model_name_placeholder__"
_MISSING = object()


def _setting(env: Mapping[str, str], key: str) -> str:
    value = (env.get(key) or "").strip()
    return value or _DEFAULTS[key]


def _feature_set_for(chart_version: str) -> str:
    """router-v0.9 for chart versions below 1.0, router-v1 otherwise (as in 073)."""
    try:
        major = int(chart_version.lstrip("vV").split(".")[0])
    except ValueError:
        return "router-v1"
    return "router-v0.9" if major < 1 else "router-v1"


def _text(value) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _json(value):
    return json.loads(value) if isinstance(value, str) else value


def _positive_int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 1 else None


def _split_image(ref: str) -> tuple[str, str]:
    """``repo/path:tag`` into (``repo/path``, ``tag``). No tag gives a blank tag, which the
    app renders untagged: ``:latest`` would pull the same image but change the image string."""
    ref = ref.strip()
    colon = ref.rfind(":")
    if colon > ref.rfind("/"):
        return ref[:colon], ref[colon + 1 :]
    return ref, ""


def _env_sidecar(env: Mapping[str, str]) -> str:
    """settings.llmd_sidecar_image."""
    return (
        f"{_setting(env, 'APP_LLMD_SIDECAR_IMAGE_REGISTRY')}/{_setting(env, 'APP_LLMD_SIDECAR_IMAGE_REPOSITORY')}"
        f":{_setting(env, 'APP_LLMD_SIDECAR_IMAGE_TAG')}"
    )


def _mapping(parent, key) -> dict:
    value = parent.get(key) if isinstance(parent, dict) else None
    return value if isinstance(value, dict) else {}


def _lose(losses: list[str] | None, what: str) -> None:
    """Note something of a row's old settings that the new ones cannot hold."""
    if losses is not None:
        losses.append(what)


# ─── router conversion ────────────────────────────────────────────────────────


def _features(mode: str, peak: int = _PEAK, tokens: int = _TOKENS) -> dict:
    """The mode's default features; P/D with its prefix affinity numbers."""
    if mode == "pd":
        affinity = {**_FEATURE_DEFAULTS["prefix_affinity"], "peak_prefill_throughput": peak,
                    "max_prefix_tokens_to_match": tokens}
        return {"pd_disagg": dict(_FEATURE_DEFAULTS["pd_disagg"]), "prefix_affinity": affinity}
    return {"load_balance": dict(_FEATURE_DEFAULTS["load_balance"]),
            "prefix_cache": dict(_FEATURE_DEFAULTS["prefix_cache"])}


def _parse(text: str) -> dict | None:
    try:
        data = yaml.safe_load(_PLACEHOLDER.sub(_TOKEN, text))
    except yaml.YAMLError:
        return None
    if data is None:
        return {}
    return data if isinstance(data, dict) else None


def _restore(value):
    """Put ``{{model_name}}`` back where parsing swapped it out."""
    if isinstance(value, str):
        return value.replace(_TOKEN, "{{model_name}}")
    if isinstance(value, dict):
        return {_restore(k): _restore(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_restore(v) for v in value]
    return value


class _Dumper(yaml.SafeDumper):
    """Multi-line strings as ``|`` blocks; shared values written out rather than aliased."""

    def ignore_aliases(self, data) -> bool:
        return True


def _represent_str(dumper: yaml.SafeDumper, value: str):
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="|" if "\n" in value else None)


_Dumper.add_representer(str, _represent_str)


def _dump(values: dict) -> str:
    return yaml.dump(values, Dumper=_Dumper, sort_keys=False, default_flow_style=False)


def _pop_path(values: dict, path: str):
    *parents, last = path.split(".")
    node = values
    for key in parents:
        node = node.get(key) if isinstance(node, dict) else None
    return node.pop(last, _MISSING) if isinstance(node, dict) else _MISSING


def _diff(values: dict, default) -> dict:
    """The parts of ``values`` that differ from ``default``. Keys only the default has are left
    out: an aggregated router merged its values over the defaults, so they were not removed."""
    out = {}
    for key, value in values.items():
        base = default.get(key, _MISSING) if isinstance(default, dict) else _MISSING
        if isinstance(value, dict) and isinstance(base, dict):
            sub = _diff(value, base)
            if sub:
                out[key] = sub
        elif value != base:
            out[key] = value
    return out


def _prune(value):
    """Drop empty mappings: merged over the rendered values they change nothing."""
    if not isinstance(value, dict):
        return value
    out = {}
    for key, item in value.items():
        item = _prune(item)
        if isinstance(item, dict) and not item:
            continue
        out[key] = item
    return out


def _drop_owned(extra: dict, losses: list[str] | None = None) -> dict:
    """Remove the portal-owned keys, and any non-mapping that would hide one."""
    for path in _OWNED_PATHS:
        parts = path.split(".")
        node = extra
        for depth, key in enumerate(parts):
            if not isinstance(node, dict) or key not in node:
                break
            if depth == len(parts) - 1:
                _lose(losses, f"portal-owned {path} dropped")
                del node[key]
                break
            if not isinstance(node[key], dict):
                where = ".".join(parts[: depth + 1])
                _lose(losses, f"{where} dropped: a non-mapping over portal-owned {path}")
                del node[key]
                break
            node = node[key]
    return _prune(extra)


def _missing_paths(default: dict, values) -> list[str]:
    """The leaf paths of ``default`` that ``values`` leaves out."""
    out = []
    for key, base in default.items():
        present = isinstance(values, dict) and key in values
        if isinstance(base, dict) and base and (not present or isinstance(values[key], dict)):
            out += [f"{key}.{path}" for path in _missing_paths(base, values[key] if present else {})]
        elif not present:
            out.append(key)
    return out


def _epp_image_pins(image) -> dict:
    if isinstance(image, dict):
        return {f"epp_{k}": _text(image.get(k)) for k in ("registry", "repository", "tag") if _text(image.get(k))}
    ref = _text(image)
    if not ref:
        return {}
    path, tag = _split_image(ref)
    registry, _, repository = path.partition("/")
    pins = {"epp_registry": registry, "epp_repository": repository} if repository else {"epp_repository": path}
    return {**pins, "epp_tag": tag} if tag else pins


def _pd_numbers(config: dict) -> tuple[int | None, int | None]:
    peak = tokens = None
    for plugin in config.get("plugins") or []:
        if not isinstance(plugin, dict):
            continue
        params = _mapping(plugin, "parameters")
        if plugin.get("type") == "prefix-cache-affinity-filter":
            peak = _positive_int(params.get("peakPrefillThroughput"))
        elif plugin.get("type") == "approx-prefix-cache-producer":
            tokens = _positive_int(params.get("maxPrefixTokensToMatch"))
    return peak, tokens


def _plugins(mode: str, config_file, custom, losses: list[str] | None = None) -> tuple[dict, str | None]:
    """(features, advanced EPP config or None) from the values' plugin settings.

    No plugin settings (or a file the chart ships, which no field can hold) give the mode's
    default features. A P/D config that is the old template with other peak and token
    numbers gives the features with those numbers. Any other EndpointPickerConfig is advanced.
    """
    text = custom.get(config_file) if isinstance(config_file, str) and isinstance(custom, dict) else None
    if not isinstance(text, str):
        if isinstance(config_file, str):
            _lose(losses, f"pluginsConfigFile {config_file} (a file the chart ships) replaced by default features")
        elif mode == "pd":
            # The P/D values were used as written: without the setting the chart's own config ran.
            _lose(losses, "no pluginsConfigFile (the chart's own config ran) replaced by default features")
        return _features(mode), None
    try:
        config = yaml.safe_load(text)
    except yaml.YAMLError:
        config = None
    if not isinstance(config, dict) or config.get("kind") != "EndpointPickerConfig":
        _lose(losses, f"pluginsCustomConfig {config_file} is not an EndpointPickerConfig; default features used")
        return _features(mode), None
    if mode == "pd":
        peak, tokens = _pd_numbers(config)
        if peak and tokens:
            template = yaml.safe_load(_PD_TEMPLATE.format(peak_prefill_throughput=peak, prefix_tokens_to_match=tokens))
            if config == template:
                return _features("pd", peak, tokens), None
    return _features(mode), _restore(text)


def _from_values(mode: str, values: dict, losses: list[str] | None = None) -> dict:
    """Features, sizing, extra values, advanced config and image pins from a values.yaml."""
    values = copy.deepcopy(values)
    router = _mapping(values, "router")
    epp_values, proxy_values = _mapping(router, "epp"), _mapping(router, "proxy")

    pins = _epp_image_pins(epp_values.pop("image", None))
    envoy = _mapping(_mapping(proxy_values, "presets"), "envoy")
    proxy_image, preset_image = _text(proxy_values.pop("image", None)), _text(envoy.pop("image", None))
    if proxy_image or preset_image:  # the chart prefers router.proxy.image
        pins["envoy_image"] = proxy_image or preset_image

    epp: dict = {"replicas": _positive_int(epp_values.get("replicas")) or 1}
    proxy: dict = {}
    if isinstance(epp_values.get("resources"), dict):
        epp["resources"] = _restore(epp_values["resources"])
    if isinstance(proxy_values.get("resources"), dict):
        proxy["resources"] = _restore(proxy_values["resources"])
    features, advanced = _plugins(
        mode, epp_values.get("pluginsConfigFile"), epp_values.get("pluginsCustomConfig"), losses
    )

    default = copy.deepcopy(_PD_DEFAULT_VALUES if mode == "pd" else _AGG_DEFAULT_VALUES)
    for path in _MOVED_PATHS:
        _pop_path(values, path)
        _pop_path(default, path)
    if mode == "pd":
        # P/D values were used as written, so a default key they left out was not rendered.
        # Single-pool values were merged over the defaults and could not leave one out. The
        # model label was always added.
        left_out = [p for p in _missing_paths(default, values) if p != "router.modelServers.matchLabels"]
        if left_out:
            _lose(losses, f"values.yaml left out {', '.join(left_out)}; the defaults come back")
    extra = _drop_owned(_diff(values, default), losses)
    return {
        "features": features,
        "epp": epp,
        "proxy": proxy,
        "extra_values": _dump(_restore(extra)) if extra else None,
        "advanced": advanced,
        "pins": pins,
    }


def convert_router(
    mode: str,
    aggregated_router: dict | None,
    pd_router: dict | None,
    *,
    env: Mapping[str, str] = os.environ,
    losses: list[str] | None = None,
) -> tuple[dict, dict]:
    """(new ``router``, pins). Pins: chart_repo, chart_name, chart_version, epp_registry,
    epp_repository, epp_tag and envoy_image, each only when the old settings named it.

    ``aggregated_router`` is read for single-pool rows, ``pd_router`` (``pd_config.router``)
    for P/D ones. An unpinned chart version is v1.0.0 for single-pool and the portal setting
    for P/D; it picks the feature set an advanced EPP config is written for. What the new
    router cannot hold is appended to ``losses``, when given.
    """
    pd = mode == "pd"
    source = pd_router if pd else aggregated_router
    source = source if isinstance(source, dict) else {}
    pins = {key: _text(source[key]) for key in ("chart_repo", "chart_name", "chart_version") if _text(source.get(key))}
    chart_version = pins.get("chart_version") or (_setting(env, "APP_LLMD_CHART_VERSION") if pd else _AGG_CHART_VERSION)

    router = {"features": _features(mode), "epp": {"replicas": 1}, "proxy": {}, "extra_values": None, "advanced": None}
    values = _parse(source["values_yaml"]) if _text(source.get("values_yaml")) else None
    if values is not None:
        converted = _from_values(mode, values, losses)
        pins.update(converted.pop("pins"))
        advanced = converted.pop("advanced")
        router.update(converted)
        if advanced is not None:
            router["advanced"] = {"feature_set": _feature_set_for(chart_version), "epp_config": advanced}
    elif pd:
        router["features"] = _features(
            "pd",
            _positive_int(source.get("peak_prefill_throughput")) or _PEAK,
            _positive_int(source.get("prefix_tokens_to_match")) or _TOKENS,
        )
    if pd:
        # The structured EPP pins were the stack's own columns, which won over values.yaml.
        pins.update({key: _text(source[key]) for key in ("epp_registry", "epp_repository", "epp_tag")
                     if _text(source.get(key))})
        # epp_replicas and a values.yaml replica count do not carry over: pd_disagg and
        # prefix_affinity, in every P/D router, need a single EPP (normalize_router refuses more).
        asked = max(_positive_int(source.get("epp_replicas")) or 1, router["epp"]["replicas"])
        if asked > 1:
            _lose(losses, f"EPP replicas {asked} set to 1 (P/D routers run a single EPP)")
        router["epp"]["replicas"] = 1
    return router, pins


# ─── pd_config ────────────────────────────────────────────────────────────────


def sidecar_pin(pd_config: dict | None) -> str | None:
    """The decode sidecar image the row named: ``decode.sidecar.image`` (it won when it ran),
    else ``pd_config.sidecar_image``."""
    sidecar = _mapping(_mapping(pd_config, "decode"), "sidecar")
    top = _text(pd_config.get("sidecar_image")) if isinstance(pd_config, dict) else None
    return _text(sidecar.get("image")) or top


def _blank(value) -> bool:
    return value is None or value == {} or value == [] or value == ""


def _drop_empty_sidecar(cfg: dict) -> None:
    decode = cfg.get("decode")
    if isinstance(decode, dict) and isinstance(decode.get("sidecar"), dict):
        if all(_blank(v) for v in decode["sidecar"].values()):
            del decode["sidecar"]


def strip_legacy(pd_config: dict | None) -> dict | None:
    """A copy without the keys releases now hold: everything under ``router`` but
    ``ingress_class``, ``sidecar_image`` and ``decode.sidecar.image``."""
    if not isinstance(pd_config, dict):
        return pd_config
    out = copy.deepcopy(pd_config)
    out.pop("sidecar_image", None)
    if "router" in out:
        router = out["router"]
        out["router"] = (
            {"ingress_class": router["ingress_class"]} if isinstance(router, dict) and "ingress_class" in router else {}
        )
    sidecar = _mapping(out.get("decode"), "sidecar")
    sidecar.pop("image", None)
    _drop_empty_sidecar(out)
    return out


def _sidecar(cfg: dict) -> dict:
    return _mapping(cfg.get("decode"), "sidecar")


def recipe_pd_config(pd_config: dict | None) -> dict | None:
    """``strip_legacy``, and decode sidecar args equal to the legacy default dropped: the old
    form stored them whether or not anyone chose them, and a release now decides."""
    out = strip_legacy(pd_config)
    if not isinstance(out, dict):
        return out
    sidecar = _sidecar(out)
    if "args" in sidecar and (_blank(sidecar["args"]) or sidecar["args"] == _SIDECAR_ARGS):
        del sidecar["args"]
    _drop_empty_sidecar(out)
    return out


def deployment_pd_config(pd_config: dict | None, release_sidecar_args: list[str] | None) -> dict | None:
    """``strip_legacy`` for a deployment whose release gives ``release_sidecar_args`` (None for
    single-pool rows). The decode sidecar keeps the args it ran: the legacy default ones are
    dropped only when the release gives the same, and set explicitly when it gives others."""
    out = strip_legacy(pd_config)
    if release_sidecar_args is None:
        return out
    if not isinstance(out, dict):
        if list(release_sidecar_args) == _SIDECAR_ARGS:
            return out
        out = {}
    sidecar = _sidecar(out)
    args = sidecar.get("args")
    ran = args if not _blank(args) else _SIDECAR_ARGS  # old sidecar_container: args or SIDECAR_ARGS
    if ran == _SIDECAR_ARGS and list(release_sidecar_args) == _SIDECAR_ARGS:
        sidecar.pop("args", None)
    elif _blank(args):
        decode = out.get("decode")
        if not isinstance(decode, dict):
            decode = out["decode"] = {}
        if not isinstance(decode.get("sidecar"), dict):
            decode["sidecar"] = {}
        decode["sidecar"]["args"] = list(_SIDECAR_ARGS)
    _drop_empty_sidecar(out)
    return out


# ─── releases ─────────────────────────────────────────────────────────────────


class ReleaseKey(NamedTuple):
    """What a release is matched on. The EPP image compares as ``registry/repository``; the
    sidecar is None for single-pool rows, whose releases are matched without it."""

    chart_repo: str
    chart_name: str
    chart_version: str
    epp_registry: str
    epp_repository: str
    epp_tag: str
    envoy_repository: str | None
    envoy_tag: str | None
    sidecar_repository: str | None
    sidecar_tag: str | None


def _compared(key: ReleaseKey, sidecar: bool) -> tuple:
    epp = f"{key.epp_registry.rstrip('/')}/{key.epp_repository.lstrip('/')}"
    out = (key.chart_repo, key.chart_name, key.chart_version, epp, key.epp_tag, key.envoy_repository, key.envoy_tag)
    return out + (key.sidecar_repository, key.sidecar_tag) if sidecar else out


def _matches(key: ReleaseKey, release: dict) -> bool:
    sidecar = key.sidecar_repository is not None
    return _compared(key, sidecar) == _compared(_release_key_of(release), sidecar)


def _release_key_of(release: dict) -> ReleaseKey:
    return ReleaseKey(*(release.get(field) for field in ReleaseKey._fields))


def _pd_sidecar(sidecar: str | None, env: Mapping[str, str]) -> tuple[str, str]:
    return _split_image(sidecar or _env_sidecar(env))


def release_key(pins: dict, sidecar: str | None, env: Mapping[str, str], *, pd: bool = False) -> ReleaseKey:
    """The release a recipe or deployment ran from its own pins, filled with what the old code
    used without them. ``sidecar`` is the P/D sidecar pin (None: the portal setting)."""
    pins = pins or {}
    registry, repository = pins.get("epp_registry"), pins.get("epp_repository")
    env_registry = _setting(env, "APP_LLMD_EPP_IMAGE_REGISTRY")
    env_repository = _setting(env, "APP_LLMD_EPP_IMAGE_REPOSITORY")
    if (registry or repository) and not pd:
        # aggregated_router.defaults() split the EPP setting at its last slash.
        env_registry, env_repository = f"{env_registry}/{env_repository}".rsplit("/", 1)
    envoy = _split_image(pins.get("envoy_image") or _ENVOY_IMAGE)
    side = _pd_sidecar(sidecar, env) if pd else (None, None)
    return ReleaseKey(
        pins.get("chart_repo") or _setting(env, "APP_LLMD_CHART_REPO"),
        pins.get("chart_name") or _setting(env, "APP_LLMD_CHART_NAME"),
        pins.get("chart_version") or (_setting(env, "APP_LLMD_CHART_VERSION") if pd else _AGG_CHART_VERSION),
        registry or env_registry,
        repository or env_repository,
        pins.get("epp_tag") or (_setting(env, "APP_LLMD_EPP_IMAGE_TAG") if pd else _AGG_CHART_VERSION),
        *envoy,
        *side,
    )


def stack_release_key(
    stack_row: dict, dep_pd_config: dict | None, env: Mapping[str, str], *, pd: bool = False
) -> ReleaseKey:
    """The release a router stack runs: its chart columns (blank: the portal settings) and the
    EPP and Envoy images in its values_snapshot, plus the P/D deployment's sidecar."""
    router = _mapping(_json(stack_row.get("values_snapshot")), "router")
    epp = _epp_image_pins(_mapping(router, "epp").get("image"))
    proxy = _mapping(router, "proxy")
    envoy = (
        _text(proxy.get("image"))
        or _text(_mapping(_mapping(proxy, "presets"), "envoy").get("image"))
        or _ENVOY_IMAGE
    )

    def column(name: str, setting: str) -> str:
        return _text(stack_row.get(name)) or _setting(env, setting)

    side = _pd_sidecar(sidecar_pin(dep_pd_config), env) if pd else (None, None)
    return ReleaseKey(
        column("chart_repo", "APP_LLMD_CHART_REPO"),
        column("chart_name", "APP_LLMD_CHART_NAME"),
        column("chart_version", "APP_LLMD_CHART_VERSION"),
        epp.get("epp_registry") or column("epp_registry", "APP_LLMD_EPP_IMAGE_REGISTRY"),
        epp.get("epp_repository") or column("epp_repository", "APP_LLMD_EPP_IMAGE_REPOSITORY"),
        epp.get("epp_tag") or column("epp_tag", "APP_LLMD_EPP_IMAGE_TAG"),
        *_split_image(envoy),
        *side,
    )


def _is_migrated(release: dict) -> bool:
    return release.get("created_by") == _BY and str(release.get("name") or "").startswith(_MIGRATED)


class ReleaseBook:
    """The releases a key can match, in preference order: active before archived, the seeded
    and admin ones before ``migrated-<n>``. ``get`` creates a migrated release for a key that
    matches none, through ``insert``, and reuses it for the same key after that."""

    def __init__(self, rows, env: Mapping[str, str], insert):
        self.rows = sorted(rows, key=lambda r: (bool(r.get("archived")), _is_migrated(r)))
        self.env = env
        self.insert = insert

    def find(self, key: ReleaseKey) -> dict | None:
        return next((row for row in self.rows if _matches(key, row)), None)

    def get(self, key: ReleaseKey) -> dict:
        row = self.find(key)
        if row is None:
            taken = {r.get("name") for r in self.rows}
            n = 1
            while f"{_MIGRATED}{n}" in taken:
                n += 1
            row = self._new(key, f"{_MIGRATED}{n}")
            self.insert(row)
            self.rows.append(row)
        return row

    def standalone(self, stack_row: dict) -> dict | None:
        """A stack no deployment owns: the release with its chart name, chart version and EPP tag.

        The registry is ignored on purpose (air-gapped mirrors use their own); a stack on another chart
        stays unlabelled."""
        key = stack_release_key(stack_row, None, self.env)
        return next(
            (
                r
                for r in self.rows
                if r.get("chart_name") == key.chart_name
                and r.get("chart_version") == key.chart_version
                and r.get("epp_tag") == key.epp_tag
            ),
            None,
        )

    def _new(self, key: ReleaseKey, name: str) -> dict:
        sidecar = (key.sidecar_repository, key.sidecar_tag) if key.sidecar_repository else _pd_sidecar(None, self.env)
        return {
            "id": uuid.uuid4(),
            "name": name,
            "chart_repo": key.chart_repo,
            "chart_name": key.chart_name,
            "chart_version": key.chart_version,
            "feature_set": _feature_set_for(key.chart_version),
            "epp_registry": key.epp_registry,
            "epp_repository": key.epp_repository,
            "epp_tag": key.epp_tag,
            "envoy_repository": key.envoy_repository,
            "envoy_tag": key.envoy_tag,
            "sidecar_repository": sidecar[0],
            "sidecar_tag": sidecar[1],
            # What the decode sidecars these pins came from ran.
            "sidecar_args": list(_SIDECAR_ARGS),
            "is_default": False,
            "archived": False,
            "description": _DESCRIPTION,
            "created_by": _BY,
            "updated_by": _BY,
        }


def image_tags(key: ReleaseKey, release: dict, *, pd: bool) -> dict:
    """The tags that ran: EPP, Envoy where the release has one, the sidecar for P/D."""
    tags = {"epp": key.epp_tag}
    if release.get("envoy_repository"):
        tags["envoy"] = key.envoy_tag
    if pd:
        tags["sidecar"] = key.sidecar_tag
    return tags


# ─── rows ─────────────────────────────────────────────────────────────────────


def _row_router(row: dict, env: Mapping[str, str], table: str) -> tuple[bool, dict | None, dict, dict]:
    """(pd, pd_config, router, pins). Logs one line when the row's old settings lose something."""
    pd = row["serving_mode"] == "pd"
    pd_config = _json(row["pd_config"])
    pd_router = _mapping(pd_config, "router") if pd else None
    losses: list[str] = []
    router, pins = convert_router(
        row["serving_mode"], _json(row["aggregated_router"]), pd_router, env=env, losses=losses
    )
    if losses:
        log.warning("%s %s: %s (old values kept in %s)", table, row.get("id"), "; ".join(losses), _BACKUP)
    return pd, pd_config, router, pins


def recipe_update(row: dict, book: ReleaseBook, env: Mapping[str, str]) -> dict:
    """The recipe's new ``router`` and ``pd_config``; its pins get a release if none has them."""
    pd, pd_config, router, pins = _row_router(row, env, "custom_serving_recipe")
    if pd or _json(row["aggregated_router"]) is not None:
        book.get(release_key(pins, sidecar_pin(pd_config) if pd else None, env, pd=pd))
    return {"router": router, "pd_config": recipe_pd_config(pd_config)}


def deployment_update(row: dict, stack_row: dict | None, book: ReleaseBook, env: Mapping[str, str]) -> dict:
    """The deployment's new ``router``, release row (None without a router), image tags and
    ``pd_config``. A router stack says what runs; without one, the deployment's own pins."""
    pd, pd_config, router, pins = _row_router(row, env, "custom_model_deployment")
    if not pd and _json(row["aggregated_router"]) is None:
        return {"router": router, "release": None, "llmd_image_tags": None, "pd_config": strip_legacy(pd_config)}
    if stack_row is not None:
        key = stack_release_key(stack_row, pd_config, env, pd=pd)
    else:
        key = release_key(pins, sidecar_pin(pd_config) if pd else None, env, pd=pd)
    release = book.get(key)
    return {
        "router": router,
        "release": release,
        "llmd_image_tags": image_tags(key, release, pd=pd),
        "pd_config": deployment_pd_config(pd_config, release["sidecar_args"]) if pd else strip_legacy(pd_config),
    }


# ─── upgrade / downgrade ──────────────────────────────────────────────────────

_RELEASE_COLUMNS = (
    "id", "name", "chart_repo", "chart_name", "chart_version", "feature_set", "epp_registry", "epp_repository",
    "epp_tag", "envoy_repository", "envoy_tag", "sidecar_repository", "sidecar_tag", "sidecar_args", "is_default",
    "archived", "description", "created_by", "updated_by",
)


def _dumps(value) -> str | None:
    return json.dumps(value) if value is not None else None


def upgrade():
    bind = op.get_bind()
    env = os.environ

    # 1. Backup.
    op.create_table(
        _BACKUP,
        sa.Column("table_name", sa.Text(), primary_key=True),
        sa.Column("row_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("aggregated_router", postgresql.JSONB(), nullable=True),
        sa.Column("pd_config", postgresql.JSONB(), nullable=True),
    )
    for table in _TABLES:
        bind.execute(sa.text(
            f"INSERT INTO {_BACKUP} (table_name, row_id, aggregated_router, pd_config) "
            f"SELECT '{table}', id, aggregated_router, pd_config FROM {table}"
        ))

    releases = [
        {**r, "sidecar_args": _json(r["sidecar_args"])}
        for r in bind.execute(sa.text(
            f"SELECT {', '.join(_RELEASE_COLUMNS)} FROM custom_llmd_release ORDER BY created_at, name"
        )).mappings()
    ]
    insert_release = sa.text(
        f"INSERT INTO custom_llmd_release ({', '.join(_RELEASE_COLUMNS)}) VALUES ("
        + ", ".join("CAST(:sidecar_args AS jsonb)" if c == "sidecar_args" else f":{c}" for c in _RELEASE_COLUMNS)
        + ")"
    )
    def insert(row: dict) -> None:
        bind.execute(insert_release, {**row, "sidecar_args": json.dumps(row["sidecar_args"])})

    book = ReleaseBook(releases, env, insert)
    pd_configs: list[tuple[str, object, object, object]] = []

    # 2. Recipes.
    recipes = bind.execute(sa.text(
        "SELECT id, serving_mode, aggregated_router, pd_config FROM custom_serving_recipe ORDER BY created_at, id"
    )).mappings().all()
    for row in recipes:
        update = recipe_update(row, book, env)
        bind.execute(
            sa.text("UPDATE custom_serving_recipe SET router = CAST(:router AS jsonb) WHERE id = :id"),
            {"router": json.dumps(update["router"]), "id": row["id"]},
        )
        pd_configs.append(("custom_serving_recipe", row["id"], _json(row["pd_config"]), update["pd_config"]))

    # 3. Deployments.
    stacks = {
        r["id"]: {**r, "values_snapshot": _json(r["values_snapshot"])}
        for r in bind.execute(sa.text(
            "SELECT id, chart_repo, chart_name, chart_version, epp_registry, epp_repository, epp_tag, values_snapshot "
            "FROM custom_llmd_stack"
        )).mappings()
    }
    deployments = bind.execute(sa.text(
        "SELECT id, serving_mode, aggregated_router, pd_config, router_stack_id, router_stack_created "
        "FROM custom_model_deployment ORDER BY created_at, id"
    )).mappings().all()
    stack_release: dict = {}
    for row in deployments:
        update = deployment_update(row, stacks.get(row["router_stack_id"]), book, env)
        release_id = update["release"]["id"] if update["release"] else None
        bind.execute(
            sa.text(
                "UPDATE custom_model_deployment SET router = CAST(:router AS jsonb), llmd_release_id = :release_id, "
                "llmd_image_tags = CAST(:tags AS jsonb) WHERE id = :id"
            ),
            {"router": json.dumps(update["router"]), "release_id": release_id,
             "tags": _dumps(update["llmd_image_tags"]), "id": row["id"]},
        )
        sid = row["router_stack_id"]
        if release_id is not None and sid in stacks and (row["router_stack_created"] or sid not in stack_release):
            stack_release[sid] = release_id
        pd_configs.append(("custom_model_deployment", row["id"], _json(row["pd_config"]), update["pd_config"]))

    # 4. Stacks.
    for sid, stack in stacks.items():
        release_id = stack_release.get(sid)
        if release_id is None:
            match = book.standalone(stack)
            release_id = match["id"] if match else None
        if release_id is not None:
            bind.execute(
                sa.text("UPDATE custom_llmd_stack SET llmd_release_id = :release_id WHERE id = :id"),
                {"release_id": release_id, "id": sid},
            )

    # 5. Strip pd_config, drop the old columns.
    for table, row_id, old, new in pd_configs:
        if new != old:
            bind.execute(
                sa.text(f"UPDATE {table} SET pd_config = CAST(:pd_config AS jsonb) WHERE id = :id"),
                {"pd_config": _dumps(new), "id": row_id},
            )
    for table in _TABLES:
        op.drop_column(table, "aggregated_router")


def downgrade():
    bind = op.get_bind()
    for table in _TABLES:
        op.add_column(table, sa.Column("aggregated_router", postgresql.JSONB(none_as_null=True), nullable=True))
        bind.execute(sa.text(
            f"UPDATE {table} AS t SET aggregated_router = b.aggregated_router, pd_config = b.pd_config "
            f"FROM {_BACKUP} AS b WHERE b.table_name = '{table}' AND b.row_id = t.id"
        ))
    bind.execute(sa.text("UPDATE custom_serving_recipe SET router = NULL"))
    bind.execute(sa.text(
        "UPDATE custom_model_deployment SET router = NULL, llmd_release_id = NULL, llmd_image_tags = NULL"
    ))
    bind.execute(sa.text("UPDATE custom_llmd_stack SET llmd_release_id = NULL"))
    bind.execute(sa.text(
        f"DELETE FROM custom_llmd_release AS r WHERE r.created_by = '{_BY}' "
        f"AND left(r.name, {len(_MIGRATED)}) = '{_MIGRATED}' "
        "AND NOT EXISTS (SELECT 1 FROM custom_recipe_validation AS v WHERE v.llmd_release_id = r.id) "
        "AND NOT EXISTS (SELECT 1 FROM custom_model_deployment AS d WHERE d.llmd_release_id = r.id) "
        "AND NOT EXISTS (SELECT 1 FROM custom_llmd_stack AS s WHERE s.llmd_release_id = r.id)"
    ))
    op.drop_table(_BACKUP)
