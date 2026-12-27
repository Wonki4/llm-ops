"""Deployment-level capacity evidence: why a measurement counts, or no longer does."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.api import model_demand as api
from app.services import deployment_capacity as dc
from tests.test_model_demand import _capacity_case


def test_evidence_names_the_first_failed_condition():
    dep, measurement, result, _ = _capacity_case()
    run = measurement.run
    entry, reason = dc.deployment_evidence(measurement, dep)
    assert reason is None and entry["scaling"] is None and entry["source"] == "deployment"
    assert entry["rates"] == entry["measured_rates"] == {"rpm": 6, "input_tpm": 600000, "output_tpm": 6000}

    dep.image = "B"
    assert dc.deployment_evidence(measurement, dep) == (None, "config_changed")
    dep.image = "A"

    result["confirmed"] = False
    assert dc.deployment_evidence(measurement, dep) == (None, "unconfirmed")
    result["confirmed"] = True
    result["scope"] = "endpoint"
    assert dc.deployment_evidence(measurement, dep) == (None, "unconfirmed")
    result["scope"] = "deployment"

    dep.status = "Updating"
    assert dc.deployment_evidence(measurement, dep) == (None, "not_ready")
    dep.status = "Ready"
    dep.replicas = 2  # ready_replicas stays 1
    assert dc.deployment_evidence(measurement, dep) == (None, "not_ready")
    dep.replicas = 1

    run.ephemeral = False
    assert dc.deployment_evidence(measurement, dep) == (None, "superseded")
    run.ephemeral = True

    run.serving_snapshot["image"] = "old"
    assert dc.deployment_evidence(measurement, dep) == (None, "snapshot_changed")


def test_identity_can_be_recomputed_at_the_measured_replica_counts():
    from app.services.capacity_identity import deployment_identity

    two = SimpleNamespace(id="d", model_name="a", replicas=2, image="A")
    three = SimpleNamespace(id="d", model_name="a", replicas=3, image="A")
    assert deployment_identity(three) != deployment_identity(two)
    assert deployment_identity(three, {"replicas": 2}) == deployment_identity(two)
    three.image = "B"
    assert deployment_identity(three, {"replicas": 2}) != deployment_identity(two)

    def pd(**pools):
        return SimpleNamespace(id="d", model_name="a", replicas=1, serving_mode="pd", pd_config=pools)

    # A pool without a count was stored without one: it renders as one replica.
    small, big = pd(prefill={"gpu_count": 2}, decode={"replicas": 2}), pd(
        prefill={"gpu_count": 2, "replicas": 6}, decode={"replicas": 4}
    )
    assert deployment_identity(big) != deployment_identity(small)
    assert deployment_identity(big, vars(small)) == deployment_identity(small)
    assert deployment_identity(small, vars(big)) == deployment_identity(big)
    big.pd_config["prefill"]["gpu_count"] = 4
    assert deployment_identity(big, vars(small)) != deployment_identity(small)


def test_identity_is_keyed_v2_and_covers_the_router_fields():
    """v1 evidence was measured with the router in aggregated_router (and unrouted aggregated
    serving); it resets: the identity is keyed v2 over router and llmd_release_id."""
    import hmac
    import json

    from app.config import settings
    from app.services.capacity_identity import _FIELDS, deployment_identity

    assert {"router", "llmd_release_id"} <= set(_FIELDS) and "aggregated_router" not in _FIELDS
    dep = SimpleNamespace(id="d", model_name="a", replicas=1, router={"features": {}}, llmd_release_id="r")
    payload = json.dumps(
        {key: getattr(dep, key, None) for key in _FIELDS}, sort_keys=True, separators=(",", ":"), default=str
    ).encode()
    secret = (settings.encryption_key or settings.session_secret_key).encode()
    expected = hmac.digest(secret, b"llmops-capacity-deployment-v2\0" + payload, "sha256").hex()
    assert deployment_identity(dep) == expected


def _routed(**fields):
    """With an llm-d release and the router of its own that comes with it."""
    return {"llmd_release_id": uuid4(), "router_stack_id": uuid4(), "router_stack_created": True, **fields}


def _scaled_case(*, measured, current, **fields):
    dep, measurement, _, rows = _capacity_case(replicas=measured, **fields)
    dep.replicas = dep.ready_replicas = current
    return dep, measurement, rows


def test_scaling_up_without_affinity_routing_is_discounted():
    dep, measurement, _ = _scaled_case(measured=1, current=3)
    entry, reason = dc.deployment_evidence(measurement, dep)
    assert reason is None
    assert entry["measured_rates"] == {"rpm": 6, "input_tpm": 600000, "output_tpm": 6000}
    assert entry["rates"] == {"rpm": 14, "input_tpm": 1440000, "output_tpm": 14400}
    assert entry["scaling"] == {
        "measured": {"aggregated": 1}, "current": {"aggregated": 3}, "limiting": None,
        "affinity": False, "discount_percent": 20, "factor": pytest.approx(2.4),
    }


def test_the_discount_is_the_callers_setting():
    dep, measurement, _ = _scaled_case(measured=1, current=3)
    entry, _ = dc.deployment_evidence(measurement, dep, 0)
    assert entry["rates"]["rpm"] == 18 and entry["scaling"]["discount_percent"] == 0
    entry, _ = dc.deployment_evidence(measurement, dep, 50)
    assert entry["rates"]["rpm"] == 9 and entry["scaling"]["factor"] == pytest.approx(1.5)


def test_scaling_up_behind_the_portal_router_is_proportional():
    # A router without settings of its own routes by prefix.
    dep, measurement, _ = _scaled_case(measured=1, current=3, **_routed())
    entry, _ = dc.deployment_evidence(measurement, dep)
    assert entry["rates"]["rpm"] == 18
    assert entry["scaling"]["affinity"] is True and entry["scaling"]["discount_percent"] == 0


def test_a_router_without_prefix_routing_does_not_avoid_the_discount():
    router = {"features": {"load_balance": {}}}
    dep, measurement, _ = _scaled_case(measured=1, current=3, **_routed(router=router))
    entry, _ = dc.deployment_evidence(measurement, dep)
    assert entry["rates"]["rpm"] == 14 and entry["scaling"]["affinity"] is False


def test_scaling_down_is_proportional_without_a_discount():
    dep, measurement, _ = _scaled_case(measured=4, current=2)
    entry, _ = dc.deployment_evidence(measurement, dep)
    assert entry["rates"] == {"rpm": 3, "input_tpm": 300000, "output_tpm": 3000}
    assert entry["scaling"]["discount_percent"] == 0 and entry["scaling"]["factor"] == pytest.approx(0.5)


def test_scaling_is_refused_when_more_than_replicas_changed():
    dep, measurement, _ = _scaled_case(measured=1, current=3)
    dep.image = "B"
    assert dc.deployment_evidence(measurement, dep) == (None, "config_changed")
    dep, measurement, _ = _scaled_case(measured=1, current=3)
    measurement.run.serving_snapshot["replicas"] = None
    assert dc.deployment_evidence(measurement, dep) == (None, "config_changed")


def test_scaled_capacity_still_requires_every_replica_ready():
    dep, measurement, _ = _scaled_case(measured=1, current=3)
    dep.ready_replicas = 2
    assert dc.deployment_evidence(measurement, dep) == (None, "not_ready")


def test_the_limit_proposal_sees_the_scaled_rates():
    dep, measurement, rows = _scaled_case(measured=1, current=3)
    entry, _ = api.capacity_evidence(measurement, dep, rows)
    assert entry["rates"]["rpm"] == 14 and entry["scaling"]["measured"] == {"aggregated": 1}


def test_summary_uses_the_newest_passing_run():
    dep, measurement, _, _ = _capacity_case()
    newer = dc.Measurement(SimpleNamespace(**{**vars(measurement.run), "id": uuid4(), "params": {}}))
    out = dc.deployment_capacity_summary(dep, [newer, measurement])
    assert (out["status"], out["reason"], out["run_id"]) == ("valid", None, measurement.run.id)
    assert out["rates"] == out["measured_rates"] == {"rpm": 6, "input_tpm": 600000, "output_tpm": 6000}
    assert out["scaling"] is None


def test_summary_distinguishes_stale_from_never_measured():
    dep, measurement, _, _ = _capacity_case()
    measurement.run.serving_snapshot["image"] = "old"
    stale = dc.deployment_capacity_summary(dep, [measurement])
    assert (stale["status"], stale["reason"], stale["run_id"]) == ("stale", "snapshot_changed", measurement.run.id)
    assert stale["rates"] is None and stale["measured_rates"] is None and stale["scaling"] is None
    assert dc.deployment_capacity_summary(dep, []) == {
        "status": "none", "reason": None, "run_id": None, "measured_at": None,
        "measured_rates": None, "rates": None, "scaling": None,
        "source": None, "workload": None, "llmd_release": None,
    }


def test_summary_marks_a_replica_scaled_measurement():
    dep, measurement, _ = _scaled_case(measured=1, current=3)
    out = dc.deployment_capacity_summary(dep, [measurement])
    assert out["status"] == "scaled" and out["rates"]["rpm"] == 14 and out["measured_rates"]["rpm"] == 6
    assert dc.deployment_capacity_summary(dep, [measurement], 0)["rates"]["rpm"] == 18


def test_capacity_route_is_declared_before_the_id_routes():
    from app.api.model_deployments import router

    paths = [r.path for r in router.routes]
    assert paths.index("/api/model-deployments/capacity") < paths.index("/api/model-deployments/{deployment_id}")
    assert "/api/model-deployments/{deployment_id}/capacity" in paths


def test_estimate_is_multiplied_by_replicas_for_ordinary_serving():
    t = {"status": "estimated", "reason": None, "scope": "replica",
         "rpm": [60.5, 220], "input_tpm": [6050000, 22000000], "output_tpm": [60500, 220000]}
    out = dc.deployment_estimate_summary(t, 2, recipe_id="r1")
    assert out["rpm"] == [121, 440] and out["input_tpm"] == [12100000, 44000000]
    assert out["output_tpm"] == [121000, 440000]
    assert (out["status"], out["scope"], out["replicas"], out["recipe_id"]) == ("estimated", "replica", 2, "r1")
    assert out["scenario"] == {"input_tokens": 100000, "output_tokens": 1000, "concurrency": 8,
                               "shared_prefix_percent": 90}


def test_disaggregated_estimate_is_shown_per_pair():
    t = {"status": "estimated", "reason": None, "scope": "pd_pair",
         "rpm": [60, 220], "input_tpm": [6000000, 22000000], "output_tpm": [60000, 220000]}
    assert dc.deployment_estimate_summary(t, 3)["rpm"] == [60, 220]


def test_unavailable_estimate_has_no_numbers():
    t = {"status": "unavailable", "reason": "model_unknown", "scope": "replica",
         "rpm": None, "input_tpm": None, "output_tpm": None}
    out = dc.deployment_estimate_summary(t, 2)
    assert (out["status"], out["reason"]) == ("unavailable", "model_unknown")
    assert out["rpm"] is None and out["input_tpm"] is None and out["output_tpm"] is None


async def _estimate_through_the_endpoint(monkeypatch, estimator):
    from app.api import model_deployments as md

    dep = SimpleNamespace(id=uuid4(), replicas=2, recipe_id=None)
    monkeypatch.setattr(md, "_deployment_or_404", AsyncMock(return_value=dep))
    monkeypatch.setattr(md, "deployment_estimate", estimator)
    return await md.deployment_capacity_estimate(deployment_id=dep.id, user=None, db=None)


async def test_estimate_endpoint_never_starts_a_metadata_job(monkeypatch):
    seen = {}

    async def fake(db, dep, **kw):
        seen.update(kw)
        return {"throughput": {"status": "unavailable", "reason": "model_unknown", "scope": "replica",
                               "rpm": None, "input_tpm": None, "output_tpm": None}}

    out = await _estimate_through_the_endpoint(monkeypatch, fake)
    assert seen["start_metadata"] is False and seen["throughput_scenario"] == dc.ESTIMATE_SCENARIO
    assert (out["status"], out["reason"], out["recipe_id"]) == ("unavailable", "model_unknown", None)


async def test_a_failing_estimator_is_reported_not_raised(monkeypatch):
    async def broken(db, dep, **kw):
        raise RuntimeError("no manifests")

    out = await _estimate_through_the_endpoint(monkeypatch, broken)
    assert (out["status"], out["reason"], out["rpm"]) == ("unavailable", "estimate_failed", None)


@pytest.mark.parametrize(("measured", "current"), [(4, 5), (5, 6), (10, 11)])
def test_adding_a_replica_never_reports_less_than_was_measured(measured, current):
    dep, measurement, _ = _scaled_case(measured=measured, current=current)
    entry, reason = dc.deployment_evidence(measurement, dep)
    assert reason is None
    assert entry["rates"] == entry["measured_rates"]
    assert entry["scaling"]["factor"] == 1


def test_the_summary_shows_whole_numbers():
    dep, measurement, result, _ = _capacity_case()
    result["best"]["slo_rates"] = {"rpm": 479.833, "input_tpm": 600000.9, "output_tpm": 6000.2}
    out = dc.deployment_capacity_summary(dep, [measurement])
    assert out["status"] == "valid"
    assert out["rates"] == {"rpm": 479, "input_tpm": 600000, "output_tpm": 6000}
    assert out["measured_rates"] == out["rates"]
