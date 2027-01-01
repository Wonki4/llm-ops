"""The chart values of today's routers, pinned to the byte.

A deployed router that gets other values is restarted by Argo CD, so a change to the feature
structure must leave every one of these texts as it is. The data files were written once from
the code before the structure was widened; they change only when a router is meant to change.
"""

from pathlib import Path

import pytest
import yaml

from app.services import llmd_chart_check as check
from app.services.pd_router import dump_values

DATA = Path(__file__).parent / "data" / "llmd_router_values"
RELEASES = {
    "router-v1": {
        "chart_version": "v1.1.0",
        "epp_image": "ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.1.0",
        "envoy_image": "docker.io/envoyproxy/envoy:distroless-v1.40.2",
    },
    "router-v0.9": {
        "chart_version": "v0.9.0",
        "epp_image": "ghcr.io/llm-d/llm-d-router-endpoint-picker:v0.9.0",
        "envoy_image": "docker.io/envoyproxy/envoy:distroless-v1.33.2",
    },
}
COUNTS = {"router-v1": 17, "router-v0.9": 15}


@pytest.mark.parametrize("feature_set", sorted(RELEASES))
def test_the_values_of_todays_routers_are_the_pinned_ones(feature_set):
    pinned = yaml.safe_load((DATA / f"{feature_set}.yaml").read_text())
    cases = check.cases(check.release_for(feature_set=feature_set, **RELEASES[feature_set]))
    assert [case.name for case in cases] == list(pinned)
    assert len(pinned) == COUNTS[feature_set]
    for case in cases:
        assert dump_values(case.values) == pinned[case.name], case.name
