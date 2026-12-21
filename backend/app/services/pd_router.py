"""The llm-d router a P/D serving deploys with: its stack name and Helm values.

The values come from ``llmd_render.router_values``: the deployment's llm-d release, the
router features it copied from its recipe and the image tags it chose. The portal owns
``router.modelServers``, so the router picks only this deployment's pods.
"""

from __future__ import annotations

import copy

import yaml

from app.db.models.custom_llmd_release import CustomLlmdRelease
from app.db.models.custom_llmd_stack import CustomLlmdStack
from app.services import llmd_releases, llmd_render
from app.services.litellm_registration import served_model_name
from app.services.pd_serving import SIDECAR_PORT
from app.services.serving_names import fit_name


def stack_name(dep) -> str:
    # The portal stores the display name of a router stack in VARCHAR(128).
    return f"{fit_name(dep.model_name, 121, dep.model_name)}-router"


async def stack_values(db, dep) -> tuple[dict, CustomLlmdRelease]:
    """The Helm values the serving's router stack is created with, and the release they come from.

    Prefill listens on the target port and the decode pods expose the routing sidecar on it.
    ValueError when the deployment's router does not render for its release.
    """
    release = await llmd_releases.resolve(db, dep.llmd_release_id, for_new=False)
    tags = dep.llmd_image_tags or llmd_releases.image_tags(release, None, pd=True)
    values = llmd_render.router_values(
        router=dep.router, mode="pd", release=release, tags=tags, model_name=dep.model_name,
        engine=dep.engine or "vllm", port=SIDECAR_PORT, served_model=served_model_name(dep),
    )
    return values, release


async def rerender(db, dep) -> CustomLlmdStack | None:
    """Replace the values, chart and EPP columns of the router stack this serving created with
    a new render from its release, tags and router; the caller applies it. None when the
    serving has no stack of its own (an existing router it linked is not edited here).
    ValueError when the router does not render for the release."""
    if not dep.router_stack_id or not dep.router_stack_created:
        return None
    stack = await db.get(CustomLlmdStack, dep.router_stack_id)
    if stack is None:
        return None
    values, release = await stack_values(db, dep)
    epp = llmd_releases.images(release, dep.llmd_image_tags or {})["epp"]
    stack.helm_values = values
    stack.values_snapshot = copy.deepcopy(values)
    stack.llmd_release_id = release.id
    stack.chart_repo, stack.chart_name = release.chart_repo, release.chart_name
    stack.chart_version = release.chart_version
    stack.epp_registry, stack.epp_repository, stack.epp_tag = epp["registry"], epp["repository"], epp["tag"]
    stack.updated_by = dep.updated_by
    await db.flush()
    return stack


class _LiteralDumper(yaml.SafeDumper):
    """Multi-line strings (the EPP plugins config) as ``|`` blocks, readable in an editor;
    shared dicts written out rather than aliased."""

    def ignore_aliases(self, data) -> bool:
        return True


def _str(dumper: yaml.SafeDumper, value: str):
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_LiteralDumper.add_representer(str, _str)


def dump_values(values: dict) -> str:
    return yaml.dump(values, Dumper=_LiteralDumper, sort_keys=False, default_flow_style=False)
