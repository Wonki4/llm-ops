"""How a throughput measured at some replica counts scales to other counts."""

import pytest

from app.services import capacity_scaling as cs
from app.services import llmd_features

RATES = {"rpm": 480, "input_tpm": 1_966_080, "output_tpm": 245_760}


def scale(measured, current, *, affinity=True, discount=20):
    return cs.replica_scaling(measured, current, affinity=affinity, discount_percent=discount)


def pd(prefill, decode):
    return {"prefill": prefill, "decode": decode}


def single(replicas):
    return {"aggregated": replicas}


@pytest.mark.parametrize(
    ("measured", "current", "rpm", "limiting"),
    [
        (single(1), single(4), 1920, None),
        (pd(3, 2), pd(6, 4), 960, None),
        (pd(3, 2), pd(6, 2), 480, "decode"),
        (pd(3, 2), pd(3, 4), 480, "prefill"),
        (pd(3, 2), pd(4, 3), 640, "prefill"),
        (pd(3, 2), pd(3, 2), 480, None),
        (single(4), single(2), 240, None),
        (pd(6, 4), pd(3, 2), 240, None),
        (pd(3, 2), pd(6, 1), 240, "decode"),
    ],
)
def test_capacity_follows_the_pool_that_grew_least(measured, current, rpm, limiting):
    scaling = scale(measured, current)
    assert cs.scaled_rates(RATES, scaling)["rpm"] == rpm
    assert (scaling["measured"], scaling["current"], scaling["limiting"]) == (measured, current, limiting)


def test_every_rate_is_scaled_and_rounded_down():
    scaling = scale(single(3), single(4))
    assert cs.scaled_rates({"rpm": 10.5, "input_tpm": 100, "output_tpm": 0}, scaling) == {
        "rpm": 14, "input_tpm": 133, "output_tpm": 0,
    }


@pytest.mark.parametrize(("measured", "current"), [(single(1), single(3)), (pd(1, 1), pd(3, 3))])
def test_growing_without_prefix_routing_is_discounted(measured, current):
    scaling = scale(measured, current, affinity=False)
    assert (scaling["factor"], scaling["discount_percent"]) == (pytest.approx(2.4), 20)
    assert scale(measured, current)["discount_percent"] == 0
    assert scale(measured, current)["factor"] == pytest.approx(3)


def test_the_discount_never_takes_more_than_was_measured():
    assert scale(single(10), single(11), affinity=False)["factor"] == 1


@pytest.mark.parametrize(
    ("measured", "current"), [(single(4), single(2)), (single(2), single(2)), (pd(3, 2), pd(6, 2))]
)
def test_only_a_larger_capacity_is_discounted(measured, current):
    assert scale(measured, current, affinity=False)["discount_percent"] == 0


@pytest.mark.parametrize(
    ("measured", "current"),
    [
        (single(0), single(1)),
        (single(1), single(0)),
        (single(None), single(3)),
        (pd(3, 2), pd(6, 0)),
        (single(1), pd(1, 1)),
        (pd(1, 1), single(1)),
    ],
)
def test_counts_that_cannot_be_compared_do_not_scale(measured, current):
    assert scale(measured, current) is None


def test_counts_come_from_the_pools_of_a_disaggregated_serving():
    config = {"prefill": {"replicas": 6}, "decode": {"gpu_count": 2}, "nixl_port": 5600}
    # Scaling a pool leaves the row's own count behind, and a pool without a count renders as one.
    assert cs.replica_counts("pd", 9, config) == {"prefill": 6, "decode": 1}
    assert cs.replica_counts("pd", 9, None) == {"prefill": 1, "decode": 1}
    assert cs.replica_counts("aggregated", 4, None) == {"aggregated": 4}
    assert cs.replica_counts(None, 4, config) == {"aggregated": 4}


@pytest.mark.parametrize("feature_set", ["router-v0.9", "router-v1"])
@pytest.mark.parametrize(("mode", "feature"), [("aggregated", "prefix_cache"), ("pd", "prefix_affinity")])
def test_prefix_routing_is_a_feature_of_the_router(feature_set, mode, feature):
    router = llmd_features.default_router(mode, feature_set)
    assert cs.routes_by_prefix(router) is True
    without = {**router, "features": {k: v for k, v in router["features"].items() if k != feature}}
    assert cs.routes_by_prefix(without) is False
    assert cs.routes_by_prefix(None) is True  # an unset router renders the mode's default features


def _advanced(plugins, refs):
    lines = ["apiVersion: llm-d.ai/v1", "kind: EndpointPickerConfig", "# prefix-cache-scorer", "plugins:", *plugins]
    if refs:
        lines += ["schedulingProfiles:", "- name: default", "  plugins:", *(f"  - pluginRef: {ref}" for ref in refs)]
    # The features stay stored next to the advanced config but are not rendered.
    return {
        "features": {"prefix_cache": {}},
        "advanced": {"feature_set": "router-v1", "epp_config": "\n".join(lines)},
    }


@pytest.mark.parametrize(
    ("plugins", "refs", "expected"),
    [
        (["- type: prefix-cache-scorer"], ["prefix-cache-scorer"], True),
        (["- type: precise-prefix-cache-scorer", "  name: kv"], ["kv"], True),
        (["- type: prefix-cache-affinity-filter"], [], True),
        (["- type: prefix-cache-scorer", "- type: queue-scorer"], ["queue-scorer"], False),
        (["- type: queue-scorer"], ["queue-scorer"], False),
        (["- type: queue-scorer", "  parameters:", "    model: {{model_name}}"], [], False),
    ],
)
def test_an_advanced_epp_config_decides_by_the_plugins_it_uses(plugins, refs, expected):
    assert cs.routes_by_prefix(_advanced(plugins, refs)) is expected
