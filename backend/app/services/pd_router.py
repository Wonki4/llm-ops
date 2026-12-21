"""The llm-d router a P/D serving deploys with: its stack name and Helm values.

The values come from ``llmd_render.router_values``: the deployment's llm-d release, the
router features it copied from its recipe and the image tags it chose. The portal owns
``router.modelServers``, so the router picks only this deployment's pods.
"""

from __future__ import annotations

import yaml

from app.db.models.custom_llmd_release import CustomLlmdRelease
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
