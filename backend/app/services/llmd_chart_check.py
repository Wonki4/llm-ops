"""A developer check of a router chart: what the portal sends it against what it makes of that.

The portal renders Helm values for an llm-d router and relies on what the chart turns them
into: the Service its Ingress points at, the images of the release, the pods the EPP selects,
the config the EPP reads. Nothing in the portal's own tests renders the chart, so a chart that
reads a key differently passes them all and fails in the cluster. This renders the chart with
``helm template`` and compares.

It runs on the developer's machine only: no cluster, no Argo CD, no database. From ``backend/``::

    python -m app.services.llmd_chart_check \
        --chart oci://ghcr.io/llm-d/charts/llm-d-router-standalone --chart-version v1.1.0 \
        --feature-set router-v1 \
        --epp-image ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.1.0 \
        --envoy-image docker.io/envoyproxy/envoy:distroless-v1.40.2

The arguments are the fields of an llm-d release. A release that holds more images than the EPP
and Envoy ones names each with ``--image NAME=registry/repository:tag``, NAME being the slot of
the feature set. ``--chart`` is a registry reference (helm
fetches the chart) or a chart file or folder on disk (nothing is fetched). Each router the
release can produce is rendered and compared; then the release's EPP image, when Docker has
it, is started in its config check mode (``--validate-config``, EPP v1.1.0 and later) with the
flags and the config the chart gives it. Docker never fetches the image. The exit code is 0
when every router passes, 1 when one fails, 2 when the check could not start.

The routers, for each serving mode: the default features; each other feature switched on; each
feature with inputs that are not its defaults, so that the plugins and parameters the defaults
leave out reach the EPP; two replicas; and one router with mirrored images and sizes of its
own. The last one is what shows that the chart reads the portal's keys: a chart's own defaults
are the upstream images and sizes, so a router that sends those passes even when the chart
ignores what it was sent. A feature that brings images of its own gets one more such router
with the feature switched on, as its images are in the values only then. The routers are read
from the feature set, so a new feature is covered without a change here.

A feature the release cannot take (its chart is too old, or it lacks an image the feature
needs) gets no router: a deploy of it would be refused. The report names it and says why.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import re
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.db.models.custom_llmd_release import CustomLlmdRelease
from app.db.models.custom_llmd_stack import CustomLlmdStack
from app.db.models.custom_model_deployment import CustomModelDeployment
from app.services import aggregated_router, llmd_features, llmd_releases, llmd_render, pd_router
from app.services.llmd_features.model import Feature, InputField, version_tuple
from app.services.llmd_features.render import EPP_CONFIG_FILE
from app.services.llmd_manifests import LLMD_EPP_HTTP_PORT, argo_app_name_for, llmd_service_name
from app.services.model_deployment_manifests import LABEL_LLMD_MODEL, pod_labels
from app.services.pd_serving import SIDECAR_PORT
from app.services.serving_engines import serving_port

# The model every router of the check serves: a name the portal has to fit into Kubernetes names.
MODEL = "Qwen/Qwen3-Coder-480B-A35B-Instruct-FP8"
NAMESPACE = "llmd-chart-check"

# A value equal to the chart's own default shows nothing: the chart may have ignored the key.
# One router of each mode is sent images and sizes no chart defaults to.
MIRROR = "mirror.example:5000"
OWN_SIZES = {
    "epp": {"requests": {"cpu": "3", "memory": "5Gi"}, "limits": {"memory": "6Gi"}},
    "proxy": {"requests": {"cpu": "1", "memory": "2Gi"}, "limits": {"memory": "3Gi"}},
}

# The port name the router's Ingress sends to (``llmd_manifests.build_llmd_ingress``).
ENTRY_PORT_NAME = "http"

LABELS = {
    "entry_service": "entry Service",
    "images": "images of the release",
    "selector": "pods the EPP selects",
    "target_port": "port the EPP sends to",
    "epp_config": "config the EPP reads",
    "config_maps": "mounted ConfigMaps",
    "own_names": "names of its own",
    "builtin_kinds": "no CRD needed",
    "cluster_wide": "cluster-wide objects",
    "replicas": "router replicas",
    "resources": "router sizes",
    "epp_accepts": "EPP accepts the config",
}

# API groups every cluster has. An object of any other group needs a CRD installed first.
BUILTIN_GROUPS = frozenset({
    "", "apps", "autoscaling", "batch", "coordination.k8s.io", "networking.k8s.io", "policy",
    "rbac.authorization.k8s.io",
})


@dataclass(frozen=True)
class Expected:
    """What the portal relies on in the objects a router chart renders."""

    release: str  # the Helm release name: the Argo CD Application's name
    service: str  # the Service the router's Ingress points at
    epp_image: str
    envoy_image: str
    selector: str  # the label the portal stamps on this model's pods, as ``key=value``
    target_port: int
    config_file: str  # the file under the EPP's config directory
    epp_config: str
    replicas: int
    epp_resources: dict | None  # None: the portal sends no size, the chart's own applies
    proxy_resources: dict | None
    # The release's other images the router must run: those of its switched-on features.
    extra_images: tuple[str, ...] = ()


# Kinds that belong to no namespace. An Argo CD project makes them only where it is told it may.
CLUSTER_WIDE_KINDS = frozenset({
    "APIService", "ClusterRole", "ClusterRoleBinding", "CustomResourceDefinition",
    "MutatingWebhookConfiguration", "Namespace", "PersistentVolume", "PriorityClass", "StorageClass",
    "ValidatingWebhookConfiguration",
})


@dataclass(frozen=True)
class Finding:
    check: str
    ok: bool | None  # None: a fact for the reader, which the portal cannot judge
    detail: str


@dataclass(frozen=True)
class Case:
    """One router the check renders: the values its Application would carry and what to expect."""

    name: str
    namespace: str
    values: dict
    expected: Expected
    skip_epp: str | None = None  # why this router's EPP is not started


def _split_image(image: str) -> tuple[str, str]:
    """(name, tag) of ``name:tag``; a colon before the last ``/`` belongs to a registry port."""
    name, colon, tag = image.rpartition(":")
    if not colon or "/" in tag:
        raise ValueError(f"{image} needs a tag")
    return name, tag


def _three_parts(image: str) -> dict[str, str]:
    """``registry/repository:tag`` in the three parts the chart takes the EPP image in."""
    name, tag = _split_image(image)
    registry, _, repository = name.partition("/")
    if not repository:
        raise ValueError(f"{image} needs a registry before the repository")
    return {"registry": registry, "repository": repository, "tag": tag}


def _reference(image: dict) -> str:
    return "{registry}/{repository}:{tag}".format(**image)


def release_for(
    *, feature_set: str, chart_version: str, epp_image: str, envoy_image: str,
    extra_images: dict[str, str] | None = None,
) -> CustomLlmdRelease:
    """An llm-d release as an admin would register it, from the image names a person types.
    ``extra_images`` are the release's other images, by the slot of the feature set."""
    slots = llmd_features.get(feature_set).images
    epp = _three_parts(epp_image)
    envoy_repository, envoy_tag = _split_image(envoy_image)
    extra = {}
    for slot, image in (extra_images or {}).items():
        if slot not in slots:
            raise ValueError(
                f"feature set {feature_set} has no image '{slot}'; its images are {', '.join(slots) or 'none'}"
            )
        extra[slot] = _three_parts(image)
    return CustomLlmdRelease(
        id=uuid.uuid4(), name=f"chart-check-{chart_version}", chart_repo="", chart_name="",
        chart_version=chart_version, feature_set=feature_set, epp_registry=epp["registry"],
        epp_repository=epp["repository"], epp_tag=epp["tag"], envoy_repository=envoy_repository,
        envoy_tag=envoy_tag,
        # The sidecar runs in the decode pods: the router chart never sees it.
        sidecar_repository="", sidecar_tag="", sidecar_args=[], extra_images=extra,
    )


def unavailable(release: CustomLlmdRelease) -> dict[str, str]:
    """Feature to reason, for the features of the set that ``release`` cannot take: its chart is
    too old, or it lacks an image the feature needs. Such a feature gets no router here, as a
    deploy of it would be refused."""
    held = llmd_releases.extra_images(release)
    reasons = {}
    for feature in llmd_features.get(release.feature_set).features.values():
        oldest = feature.min_chart_version
        if oldest and version_tuple(release.chart_version) < version_tuple(oldest):
            reasons[feature.key] = f"needs chart version {oldest} or newer"
            continue
        missing = next((slot for slot in feature.images if slot not in held), None)
        if missing:
            reasons[feature.key] = f"the release has no image '{missing}'"
    return reasons


def _moved(spec: InputField):
    """A value of ``spec`` other than its default and other than the one its parameter is
    left out at, so that the EPP config carries it; the default when its range has no other."""
    if spec.kind == "bool":
        return not spec.default
    base = spec.default if spec.default is not None else (spec.minimum or 0)
    if spec.kind == "int":
        candidates = [int(base) + step for step in (1, 2, -1, -2)]
    else:
        top = spec.maximum if spec.maximum is not None else base + 2
        candidates = [base / 2, (base + top) / 2]
    for value in candidates:
        allowed = (spec.minimum is None or value >= spec.minimum) and (spec.maximum is None or value <= spec.maximum)
        if allowed and value != spec.default and spec.is_rendered(value):
            return value
    return spec.default


def input_sets(feature: Feature) -> list[tuple[str, dict]]:
    """(label, inputs) that make ``feature`` write what its default inputs leave out of the EPP
    config: every number and switch moved off its default, once for each choice the default
    does not take. Read from the feature's definition, so a new feature needs nothing here."""
    moved = {spec.name: _moved(spec) for spec in feature.fields if spec.kind != "choice"}
    picks = [
        (spec.name, choice)
        for spec in feature.fields if spec.kind == "choice"
        for choice in spec.choices if choice != spec.default
    ]
    if picks:
        return [(f"with {name} {choice}", {**moved, name: choice}) for name, choice in picks]
    return [("with other inputs", moved)] if moved else []


def _with(base: dict, feature: Feature, inputs: dict) -> dict:
    """``base`` with ``feature`` switched on with ``inputs``, in place of what it cannot be combined with."""
    router = copy.deepcopy(base)
    for other in feature.conflicts:
        router["features"].pop(other, None)
    router["features"][feature.key] = inputs
    return router


def _needed(feature: Feature) -> dict:
    """The inputs ``feature`` cannot be switched on without, at their smallest."""
    return {f.name: f.minimum for f in feature.fields if f.required and f.default is None}


def _routers(mode: str, feature_set: str, skip: Collection[str] = ()) -> list[tuple[str, dict]]:
    """(label, router) of every router worth rendering in ``mode``: the defaults, each other
    feature of the set switched on, each feature with inputs that are not its defaults, and
    two replicas where the features allow them. The features in ``skip`` are left out."""
    fs = llmd_features.get(feature_set)
    base = llmd_features.default_router(mode, feature_set)
    offered = [feature for feature in fs.features.values() if mode in feature.modes and feature.key not in skip]
    routers = [("default features", base)]
    for feature in offered:
        if feature.key not in base["features"]:
            routers.append((f"with {feature.key}", _with(base, feature, _needed(feature))))
    for feature in offered:
        for label, inputs in input_sets(feature):
            routers.append((f"{feature.key} {label}", _with(base, feature, inputs)))
    if not any(fs.features[key].single_epp for key in base["features"]):
        routers.append(("two router replicas", {**copy.deepcopy(base), "epp": {"replicas": 2}}))
    return routers


def _mirrored(release: CustomLlmdRelease) -> CustomLlmdRelease:
    """``release`` as an air-gapped site registers it: every image behind a registry of its own."""
    extra = {
        slot: {"registry": MIRROR, "repository": f"{image['registry']}/{image['repository']}", "tag": image["tag"]}
        for slot, image in llmd_releases.extra_images(release).items()
    }
    return CustomLlmdRelease(
        id=release.id, name=release.name, chart_repo=release.chart_repo, chart_name=release.chart_name,
        chart_version=release.chart_version, feature_set=release.feature_set,
        epp_registry=MIRROR, epp_repository=f"{release.epp_registry}/{release.epp_repository}",
        epp_tag=release.epp_tag, envoy_repository=f"{MIRROR}/{release.envoy_repository}",
        envoy_tag=release.envoy_tag, sidecar_repository=release.sidecar_repository,
        sidecar_tag=release.sidecar_tag, sidecar_args=release.sidecar_args, extra_images=extra,
    )


def _not_the_charts_own(mode: str, release: CustomLlmdRelease, feature: Feature | None = None) -> Case:
    """A router whose images and sizes no chart defaults to: if the chart ignored one of the
    keys the portal writes them to, its own default would show. With ``feature`` switched on,
    the same for the images that feature brings: they are in the values only then."""
    base = llmd_features.default_router(mode, release.feature_set)
    label = "mirror images and own sizes"
    if feature is not None:
        base = _with(base, feature, _needed(feature))
        label = f"{label}, with {feature.key}"
    router = {
        **base, "epp": {"replicas": 1, "resources": OWN_SIZES["epp"]}, "proxy": {"resources": OWN_SIZES["proxy"]},
    }
    tags = {"epp": f"{release.epp_tag}-mirror", "envoy": f"{release.envoy_tag}-mirror"}
    tags.update({slot: f"{image['tag']}-mirror" for slot, image in llmd_releases.extra_images(release).items()})
    return _case(mode, label, router, _mirrored(release), tags=tags, skip_epp="a made-up image: nothing to start")


def _case(
    mode: str, label: str, router: dict, release: CustomLlmdRelease, *, tags: dict | None = None,
    skip_epp: str | None = None,
) -> Case:
    pd = mode == "pd"
    tags = llmd_releases.image_tags(release, tags, pd=pd)
    # A deployment holds its recipe's router checked and filled in.
    router = llmd_features.normalize_router(router, mode=mode, engine="vllm", feature_set=release.feature_set)
    dep = CustomModelDeployment(
        model_name=MODEL, model_path=MODEL, engine="vllm", namespace=NAMESPACE, serving_mode=mode,
        router=router, llmd_image_tags=tags,
    )
    if pd:
        # What pd_router.stack_values and llmd_stacks.create_stack do, without their database.
        port = SIDECAR_PORT
        values = llmd_render.router_values(
            router=router, mode="pd", release=release, tags=tags, model_name=MODEL, engine="vllm", port=port,
            served_model=MODEL,
        )
        name = pd_router.stack_name(dep)
        stack = CustomLlmdStack(
            name=name, namespace=NAMESPACE, argo_app_name=argo_app_name_for(name), helm_values=values,
            values_snapshot=copy.deepcopy(values),
        )
    else:
        port = serving_port(dep)
        stack = aggregated_router.stack_for(dep, release)
    images = llmd_releases.images(release, tags)
    sent = stack.values_snapshot["router"]
    file = EPP_CONFIG_FILE[mode]
    # The release's other images that this router's features bring; those of a feature that is
    # off are not in the values and must not run.
    features = llmd_features.get(release.feature_set).features
    slots = dict.fromkeys(slot for key in router["features"] for slot in features[key].images)
    expected = Expected(
        release=stack.argo_app_name,
        service=llmd_service_name(stack),
        epp_image=_reference(images["epp"]),
        envoy_image=images["envoy"],
        extra_images=tuple(_reference(images["extra"][slot]) for slot in slots),
        selector=f"{LABEL_LLMD_MODEL}={pod_labels(dep)[LABEL_LLMD_MODEL]}",
        target_port=port,
        config_file=file,
        epp_config=sent["epp"]["pluginsCustomConfig"][file],
        replicas=sent["epp"]["replicas"],
        epp_resources=sent["epp"].get("resources"),
        proxy_resources=(sent.get("proxy") or {}).get("resources"),
    )
    return Case(
        name=f"{mode}, {label}", namespace=stack.namespace, values=stack.values_snapshot, expected=expected,
        skip_epp=skip_epp,
    )


def cases(release: CustomLlmdRelease) -> list[Case]:
    """The routers to render for ``release``, each built the way a deployment builds its own.
    A feature the release cannot take (``unavailable``) gets none."""
    skip = unavailable(release)
    features = llmd_features.get(release.feature_set).features.values()
    found = []
    for mode in ("aggregated", "pd"):
        found += [_case(mode, label, router, release) for label, router in _routers(mode, release.feature_set, skip)]
        found.append(_not_the_charts_own(mode, release))
        found += [
            _not_the_charts_own(mode, release, feature)
            for feature in features
            if feature.images and mode in feature.modes and feature.key not in skip
        ]
    return found


def _epp_args(epp: tuple[dict, dict, dict] | None) -> list[str]:
    return [str(arg) for arg in (epp[2].get("args") or [])] if epp else []


def compare(docs: list[dict], expected: Expected) -> list[Finding]:
    """One finding per check, in a fixed order, for the objects ``helm template`` rendered."""
    epp = _epp(docs, expected)
    args = _epp_args(epp)
    return [
        _entry_service(docs, expected),
        _images(docs, expected),
        _flag_value("selector", args, "--endpoint-selector", expected.selector),
        _flag_value("target_port", args, "--endpoint-target-ports", str(expected.target_port)),
        _epp_config(docs, epp, args, expected),
        _config_maps(docs),
        _own_names(docs, expected),
        _builtin_kinds(docs),
        _cluster_wide(docs),
        _replicas(epp, expected),
        _resources(docs, epp, expected),
    ]


def _name(doc: dict) -> str:
    return (doc.get("metadata") or {}).get("name") or ""


def _of_kind(docs: list[dict], kind: str) -> list[dict]:
    return [doc for doc in docs if doc.get("kind") == kind]


def _pods(docs: list[dict]) -> list[tuple[dict, dict]]:
    """(workload, pod spec) of every object that runs pods."""
    found = []
    for doc in docs:
        pod = ((doc.get("spec") or {}).get("template") or {}).get("spec")
        if isinstance(pod, dict) and pod.get("containers"):
            found.append((doc, pod))
    return found


def _containers(pod: dict) -> list[dict]:
    return [*(pod.get("initContainers") or []), *(pod.get("containers") or [])]


def _flag(args: list[str], name: str) -> str | None:
    """The value ``args`` give flag ``name``: None when the flag is absent, "" when it has none."""
    for index, arg in enumerate(args):
        if arg.startswith(f"{name}="):
            return arg[len(name) + 1:]
        if arg == name:
            value = args[index + 1] if index + 1 < len(args) else ""
            return "" if value.startswith("--") else value
    return None


def _epp(docs: list[dict], expected: Expected) -> tuple[dict, dict, dict] | None:
    """(workload, pod spec, container) of the EPP: the container that runs the release's EPP
    image, or else the one started with a config file, so a wrong image fails one check only."""
    started_with_config = None
    for workload, pod in _pods(docs):
        for container in _containers(pod):
            if container.get("image") == expected.epp_image:
                return workload, pod, container
            args = [str(arg) for arg in (container.get("args") or [])]
            if started_with_config is None and _flag(args, "--config-file") is not None:
                started_with_config = (workload, pod, container)
    return started_with_config


def _entry_service(docs: list[dict], expected: Expected) -> Finding:
    services = _of_kind(docs, "Service")
    service = next((doc for doc in services if _name(doc) == expected.service), None)
    if service is None:
        made = ", ".join(_name(doc) for doc in services) or "none"
        return Finding("entry_service", False, f"no Service {expected.service}; the chart made {made}")
    ports = [f"{port.get('name')} {port.get('port')}" for port in (service.get("spec") or {}).get("ports") or []]
    ok = f"{ENTRY_PORT_NAME} {LLMD_EPP_HTTP_PORT}" in ports
    return Finding("entry_service", ok, f"{expected.service}: {', '.join(ports) or 'no ports'}")


def _images(docs: list[dict], expected: Expected) -> Finding:
    used = sorted({str(container.get("image")) for _, pod in _pods(docs) for container in _containers(pod)})
    allowed = {expected.epp_image, expected.envoy_image, *expected.extra_images}
    outside = [image for image in used if image not in allowed]
    unused = sorted(allowed - set(used))
    if not outside and not unused:
        return Finding("images", True, ", ".join(used))
    parts = []
    if outside:
        parts.append(f"not in the release: {', '.join(outside)}")
    if unused:
        parts.append(f"not used: {', '.join(unused)}")
    return Finding("images", False, "; ".join(parts))


def _flag_value(check: str, args: list[str], flag: str, want: str) -> Finding:
    value = _flag(args, flag)
    if value is None:
        return Finding(check, False, f"the EPP is not started with {flag}")
    if not value:
        return Finding(check, False, f"{flag} has no value")
    return Finding(check, value == want, value)


def _read_config(
    docs: list[dict], epp: tuple[dict, dict, dict] | None, args: list[str], expected: Expected
) -> tuple[str | None, str]:
    """(text, where) of the file the EPP's ``--config-file`` names, followed through its mount
    to a ConfigMap key; (None, why) where that chain breaks."""
    path = _flag(args, "--config-file")
    if epp is None or not path:
        return None, "the EPP is not started with --config-file"
    _, pod, container = epp
    directory, _, file = path.rpartition("/")
    if file != expected.config_file:
        return None, f"the EPP reads {path}, the portal wrote {expected.config_file}"
    mount = next(
        (m for m in container.get("volumeMounts") or [] if str(m.get("mountPath")).rstrip("/") == directory), None
    )
    if mount is None:
        return None, f"nothing is mounted at {directory}"
    volume = next((v for v in pod.get("volumes") or [] if v.get("name") == mount.get("name")), {})
    config_map = (volume.get("configMap") or {}).get("name")
    rendered = next((doc for doc in _of_kind(docs, "ConfigMap") if _name(doc) == config_map), None)
    if rendered is None:
        return None, f"{directory} is not a ConfigMap the chart makes"
    text = (rendered.get("data") or {}).get(file)
    if text is None:
        return None, f"ConfigMap {config_map} has no {file}"
    return text, f"{config_map}/{file}"


def _epp_config(docs: list[dict], epp: tuple[dict, dict, dict] | None, args: list[str], expected: Expected) -> Finding:
    text, where = _read_config(docs, epp, args, expected)
    if text is None:
        return Finding("epp_config", False, where)
    if yaml.safe_load(text) != yaml.safe_load(expected.epp_config):
        return Finding("epp_config", False, f"{where} differs from the portal's config")
    return Finding("epp_config", True, where)


def _config_maps(docs: list[dict]) -> Finding:
    made = {_name(doc) for doc in _of_kind(docs, "ConfigMap")}
    mounted = {
        (volume.get("configMap") or {}).get("name")
        for _, pod in _pods(docs) for volume in pod.get("volumes") or [] if volume.get("configMap")
    }
    missing = sorted(name for name in mounted if name not in made)
    if missing:
        return Finding("config_maps", False, f"mounted but not made: {', '.join(missing)}")
    return Finding("config_maps", True, ", ".join(sorted(mounted)) or "none mounted")


def _own_names(docs: list[dict], expected: Expected) -> Finding:
    """Routers of several models share a namespace, so every object carries its router's name."""
    shared = [f"{doc.get('kind')} {_name(doc)}" for doc in docs if not _name(doc).startswith(expected.release)]
    if shared:
        return Finding("own_names", False, f"not named after {expected.release}: {', '.join(shared)}")
    return Finding("own_names", True, f"{len(docs)} objects")


def _builtin_kinds(docs: list[dict]) -> Finding:
    needs_crd = sorted({
        f"{doc.get('kind')} ({doc.get('apiVersion')})"
        for doc in docs if str(doc.get("apiVersion")).rpartition("/")[0] not in BUILTIN_GROUPS
    })
    if needs_crd:
        return Finding("builtin_kinds", False, f"needs a CRD: {', '.join(needs_crd)}")
    return Finding("builtin_kinds", True, ", ".join(sorted({str(doc.get("kind")) for doc in docs})))


def _cluster_wide(docs: list[dict]) -> Finding:
    """The router's Application lives in one namespace; whether it may also make objects of the
    whole cluster is a setting of its Argo CD project, which the portal does not hold."""
    found = [f"{doc.get('kind')} {_name(doc)}" for doc in docs if doc.get("kind") in CLUSTER_WIDE_KINDS]
    if found:
        return Finding("cluster_wide", None, f"{', '.join(found)}: the Argo CD project has to allow these kinds")
    return Finding("cluster_wide", True, "none")


def _replicas(epp: tuple[dict, dict, dict] | None, expected: Expected) -> Finding:
    if epp is None:
        return Finding("replicas", False, "no container runs the EPP")
    replicas = (epp[0].get("spec") or {}).get("replicas", 1)
    return Finding("replicas", replicas == expected.replicas, str(replicas))


def _as_text(value):
    """Kubernetes quantities compare as text: a chart may write ``cpu: 8`` for the portal's "8"."""
    if isinstance(value, dict):
        return {key: _as_text(item) for key, item in value.items()}
    return str(value)


def _resources(docs: list[dict], epp: tuple[dict, dict, dict] | None, expected: Expected) -> Finding:
    proxy = next(
        (c for _, pod in _pods(docs) for c in _containers(pod) if c.get("image") == expected.envoy_image), None
    )
    sent = (
        ("the EPP", epp[2] if epp else None, expected.epp_resources),
        (f"the proxy ({expected.envoy_image})", proxy, expected.proxy_resources),
    )
    wrong, right = [], []
    for what, container, want in sent:
        if want is None:
            right.append(f"{what}: the chart's own")
        elif container is None:
            wrong.append(f"no container runs {what}")
        elif _as_text(container.get("resources") or {}) != _as_text(want):
            wrong.append(f"{container.get('name')}: {container.get('resources') or 'no size'}")
        else:
            right.append(f"{container.get('name')}: as sent")
    return Finding("resources", not wrong, "; ".join(wrong or right))


@dataclass(frozen=True)
class Result:
    case: Case
    error: str | None  # helm's refusal of the values: nothing was rendered
    findings: list[Finding]
    note: str | None  # why the EPP was not asked to read its config

    @property
    def ok(self) -> bool:
        return self.error is None and all(finding.ok is not False for finding in self.findings)


class CannotStartError(Exception):
    """The check has nothing to run with."""


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else "no output"


def _verdict(log: str) -> str:
    """The EPP's own sentence on the config, with its reason; its last line when it gave none."""
    for line in log.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        message = str(entry.get("body") or entry.get("msg") or "") if isinstance(entry, dict) else ""
        if message.startswith("Configuration is"):
            return f"{message}: {entry['error']}" if entry.get("error") else message
    return _last_line(log)


def _helm_command(case: Case, chart: str, chart_version: str, values_file: Path, kube_version: str | None) -> list[str]:
    """``helm template`` as Argo CD runs it for the router's Application: the Application's
    name as the release, its namespace, its values, the chart's CRDs included."""
    command = [
        "helm", "template", case.expected.release, chart, "--namespace", case.namespace,
        "--values", str(values_file), "--include-crds",
    ]
    if chart.startswith("oci://"):
        command += ["--version", chart_version]
    if kube_version:
        command += ["--kube-version", kube_version]
    return command


def _epp_accepts(docs: list[dict], expected: Expected, run) -> tuple[Finding | None, str | None]:
    """Start the release's EPP in its config check mode with the chart's flags and the config
    the pod would mount. (finding, None) when it ran, (None, why) when it could not be asked."""
    epp = _epp(docs, expected)
    args = _epp_args(epp)
    config, _ = _read_config(docs, epp, args, expected)
    # Docker starts the image only when it is already here, and the EPP gets no network.
    docker = ["docker", "run", "--rm", "--pull", "never", "--network", "none", expected.epp_image]
    try:
        probe = run([*docker, "--help"], capture_output=True, text=True)
    except FileNotFoundError:
        return None, "docker is not installed"
    output = probe.stdout + probe.stderr
    if probe.returncode >= 125:  # docker's own failure: no such image here, no daemon
        return None, _last_line(output)
    if "--validate-config" not in output:
        return None, "this EPP image has no --validate-config (EPP v1.1.0 and later have it)"
    flags, skip = [], False
    for arg in args:
        if skip or arg.startswith(("--config-file=", "--tracing")):
            skip = False
        elif arg == "--config-file":
            skip = True
        else:
            flags.append(arg)
    checked = run(
        [*docker, *flags, "--tracing=false", f"--config-text={config}", "--validate-config"],
        capture_output=True, text=True,
    )
    return Finding("epp_accepts", checked.returncode == 0, _verdict(checked.stdout + checked.stderr)), None


def run_case(
    case: Case, *, chart: str, chart_version: str, workdir: Path, kube_version: str | None = None,
    epp_check: bool = True, run=subprocess.run,
) -> Result:
    """Render ``case`` with the chart, compare, and ask the EPP to read the config. The values
    sent and the objects rendered stay in a folder of ``workdir`` named after the case."""
    folder = Path(workdir) / re.sub(r"[^a-z0-9]+", "-", case.name.lower()).strip("-")
    folder.mkdir(parents=True, exist_ok=True)
    values_file = folder / "values.yaml"
    values_file.write_text(pd_router.dump_values(case.values))
    try:
        helm = run(
            _helm_command(case, chart, chart_version, values_file, kube_version), capture_output=True, text=True,
        )
    except FileNotFoundError as exc:
        raise CannotStartError("helm is not installed") from exc
    if helm.returncode:
        return Result(case, (helm.stderr or helm.stdout).strip(), [], None)
    (folder / "rendered.yaml").write_text(helm.stdout)
    docs = [doc for doc in yaml.safe_load_all(helm.stdout) if doc]
    findings = compare(docs, case.expected)
    if not epp_check or case.skip_epp:
        return Result(case, None, findings, case.skip_epp if epp_check else "not asked for")
    if not all(finding.ok for finding in findings if finding.check == "epp_config"):
        return Result(case, None, findings, None)  # not the portal's config: nothing to ask about
    accepted, note = _epp_accepts(docs, case.expected, run)
    return Result(case, None, [*findings, *([accepted] if accepted else [])], note)


def report(results: list[Result], not_rendered: dict[str, str] | None = None) -> str:
    """The findings of every router, then the features that got no router (``unavailable``) and why."""
    lines = []
    for result in results:
        lines += ["", f"{result.case.name}  ({result.case.expected.release})"]
        if result.error is not None:
            lines.append(f"  {'FAIL':<5} {'helm template':<24} {' '.join(result.error.split())}")
        for finding in result.findings:
            mark = {True: "ok", False: "FAIL", None: "note"}[finding.ok]
            lines.append(f"  {mark:<5} {LABELS[finding.check]:<24} {finding.detail}")
        if result.note is not None:
            lines.append(f"  {'skip':<5} {LABELS['epp_accepts']:<24} {result.note}")
    failed = sum(1 for result in results if not result.ok)
    lines.append("")
    lines += [f"not rendered: {feature}, {reason}" for feature, reason in (not_rendered or {}).items()]
    lines.append(f"{failed} of {len(results)} routers fail" if failed else f"all {len(results)} routers pass")
    return "\n".join(lines)


def exit_code(results: list[Result]) -> int:
    return 0 if all(result.ok for result in results) else 1


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.services.llmd_chart_check",
        description="Render an llm-d release's router chart with the portal's values and compare.",
    )
    parser.add_argument("--chart", required=True, help="oci:// reference, or a chart file or folder on disk")
    parser.add_argument("--chart-version", required=True, help="the release's chart version, e.g. v1.1.0")
    parser.add_argument("--feature-set", required=True, choices=sorted(llmd_features.FEATURE_SETS))
    parser.add_argument("--epp-image", required=True, help="registry/repository:tag")
    parser.add_argument("--envoy-image", required=True, help="repository:tag")
    parser.add_argument(
        "--image", action="append", default=[], metavar="NAME=IMAGE",
        help="another image of the release, by the slot of its feature set, as registry/repository:tag; repeatable",
    )
    parser.add_argument("--kube-version", help="the cluster's Kubernetes version, when the chart depends on it")
    parser.add_argument("--skip-epp", action="store_true", help="do not start the EPP image")
    parser.add_argument("--keep", metavar="DIR", help="keep the values sent and the objects rendered in DIR")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, *, run=subprocess.run, out=None) -> int:
    out = out or sys.stdout
    options = parse_args(argv)
    try:
        extra_images = {}
        for given in options.image:
            slot, _, image = given.partition("=")
            if not slot or not image:
                raise ValueError(f"--image {given} must be NAME=IMAGE")
            extra_images[slot] = image
        release = release_for(
            feature_set=options.feature_set, chart_version=options.chart_version,
            epp_image=options.epp_image, envoy_image=options.envoy_image, extra_images=extra_images,
        )
        not_rendered = unavailable(release)
        with contextlib.ExitStack() as stack:
            workdir = Path(options.keep or stack.enter_context(tempfile.TemporaryDirectory()))
            results = [
                run_case(
                    case, chart=options.chart, chart_version=options.chart_version, workdir=workdir,
                    kube_version=options.kube_version, epp_check=not options.skip_epp, run=run,
                )
                for case in cases(release)
            ]
    except (CannotStartError, ValueError) as exc:
        print(f"llm-d chart check: {exc}", file=out)
        return 2
    print(
        f"llm-d chart check: {options.chart} (chart version {options.chart_version}, "
        f"feature set {options.feature_set})",
        file=out,
    )
    print(report(results, not_rendered), file=out)
    if options.keep:
        print(f"values and rendered objects: {workdir}", file=out)
    return exit_code(results)


if __name__ == "__main__":
    raise SystemExit(main())
