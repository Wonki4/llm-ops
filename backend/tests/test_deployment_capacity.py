"""Deployment-level capacity evidence: why a measurement counts, or no longer does."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.api import model_demand as api
from app.services import deployment_capacity as dc
from tests.test_model_demand import _capacity_case


def test_evidence_names_the_first_failed_condition(monkeypatch):
    dep, run, result, rows = _capacity_case(monkeypatch)
    entry, reason = dc.deployment_evidence(run, dep)
    assert reason is None and entry["scaling"] is None
    assert entry["rates"] == entry["measured_rates"] == {"rpm": 6, "input_tpm": 600000, "output_tpm": 6000}

    monkeypatch.setattr(dc, "measurement_matches", lambda run, dep: False)
    assert dc.deployment_evidence(run, dep) == (None, "config_changed")
    monkeypatch.setattr(dc, "measurement_matches", lambda run, dep: True)

    result["confirmed"] = False
    assert dc.deployment_evidence(run, dep) == (None, "unconfirmed")
    result["confirmed"] = True
    result["scope"] = "endpoint"
    assert dc.deployment_evidence(run, dep) == (None, "unconfirmed")
    result["scope"] = "deployment"

    dep.status = "Updating"
    assert dc.deployment_evidence(run, dep) == (None, "not_ready")
    dep.status = "Ready"
    dep.replicas = 2  # ready_replicas stays 1
    assert dc.deployment_evidence(run, dep) == (None, "not_ready")
    dep.replicas = 1

    run.ephemeral = False
    assert dc.deployment_evidence(run, dep) == (None, "superseded")
    run.ephemeral = True

    run.serving_snapshot["image"] = "old"
    assert dc.deployment_evidence(run, dep) == (None, "snapshot_changed")


def test_identity_can_be_recomputed_at_the_measured_replica_count():
    from app.services.capacity_identity import deployment_identity

    two = SimpleNamespace(id="d", model_name="a", replicas=2, image="A")
    three = SimpleNamespace(id="d", model_name="a", replicas=3, image="A")
    assert deployment_identity(three) != deployment_identity(two)
    assert deployment_identity(three, replicas=2) == deployment_identity(two)
    three.image = "B"
    assert deployment_identity(three, replicas=2) != deployment_identity(two)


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


def _scaled_case(monkeypatch, *, measured, current, release_id=None, pd=False):
    dep, run, result, rows = _capacity_case(monkeypatch)
    run.serving_snapshot["replicas"] = measured
    dep.replicas = dep.ready_replicas = current
    dep.llmd_release_id = release_id  # a deployment with a release has its own llm-d router
    monkeypatch.setattr(dc, "measurement_matches", lambda run, dep: False)
    monkeypatch.setattr(dc, "matches_at_replicas", lambda run, dep, replicas: replicas == measured)
    monkeypatch.setattr(dc.pd_serving, "is_pd", lambda dep: pd)
    return dep, run, rows


def test_scaling_up_without_affinity_routing_is_discounted(monkeypatch):
    dep, run, _ = _scaled_case(monkeypatch, measured=1, current=3)
    entry, reason = dc.deployment_evidence(run, dep)
    assert reason is None
    assert entry["measured_rates"] == {"rpm": 6, "input_tpm": 600000, "output_tpm": 6000}
    assert entry["rates"] == {"rpm": 14, "input_tpm": 1440000, "output_tpm": 14400}
    assert entry["scaling"] == {
        "measured_replicas": 1, "replicas": 3, "affinity": False, "discount_percent": 20,
        "factor": pytest.approx(2.4),
    }


def test_the_discount_is_the_callers_setting(monkeypatch):
    dep, run, _ = _scaled_case(monkeypatch, measured=1, current=3)
    entry, _ = dc.deployment_evidence(run, dep, 0)
    assert entry["rates"]["rpm"] == 18 and entry["scaling"]["discount_percent"] == 0
    entry, _ = dc.deployment_evidence(run, dep, 50)
    assert entry["rates"]["rpm"] == 9 and entry["scaling"]["factor"] == pytest.approx(1.5)


def test_scaling_up_behind_the_portal_router_is_proportional(monkeypatch):
    dep, run, _ = _scaled_case(monkeypatch, measured=1, current=3, release_id=uuid4())
    entry, _ = dc.deployment_evidence(run, dep)
    assert entry["rates"]["rpm"] == 18
    assert entry["scaling"]["affinity"] is True and entry["scaling"]["discount_percent"] == 0


def test_scaling_down_is_proportional_without_a_discount(monkeypatch):
    dep, run, _ = _scaled_case(monkeypatch, measured=4, current=2)
    entry, _ = dc.deployment_evidence(run, dep)
    assert entry["rates"] == {"rpm": 3, "input_tpm": 300000, "output_tpm": 3000}
    assert entry["scaling"]["discount_percent"] == 0 and entry["scaling"]["factor"] == pytest.approx(0.5)


def test_scaling_is_refused_when_more_than_replicas_changed_or_serving_is_disaggregated(monkeypatch):
    dep, run, _ = _scaled_case(monkeypatch, measured=1, current=3)
    monkeypatch.setattr(dc, "matches_at_replicas", lambda run, dep, replicas: False)
    assert dc.deployment_evidence(run, dep) == (None, "config_changed")
    dep, run, _ = _scaled_case(monkeypatch, measured=1, current=3, pd=True)
    assert dc.deployment_evidence(run, dep) == (None, "config_changed")
    dep, run, _ = _scaled_case(monkeypatch, measured=None, current=3)
    assert dc.deployment_evidence(run, dep) == (None, "config_changed")


def test_scaled_capacity_still_requires_every_replica_ready(monkeypatch):
    dep, run, _ = _scaled_case(monkeypatch, measured=1, current=3)
    dep.ready_replicas = 2
    assert dc.deployment_evidence(run, dep) == (None, "not_ready")


def test_the_limit_proposal_sees_the_scaled_rates(monkeypatch):
    dep, run, rows = _scaled_case(monkeypatch, measured=1, current=3)
    entry = api.eligible_capacity(run, dep, rows)
    assert entry["rates"]["rpm"] == 14 and entry["scaling"]["measured_replicas"] == 1


def test_summary_uses_the_newest_passing_run(monkeypatch):
    dep, run, result, rows = _capacity_case(monkeypatch)
    newer = SimpleNamespace(**{**vars(run), "id": uuid4(), "serving_snapshot": {"image": "old"}})
    out = dc.deployment_capacity_summary(dep, [newer, run])
    assert (out["status"], out["reason"], out["run_id"]) == ("valid", None, run.id)
    assert out["rates"] == out["measured_rates"] == {"rpm": 6, "input_tpm": 600000, "output_tpm": 6000}
    assert out["scaling"] is None


def test_summary_distinguishes_stale_from_never_measured(monkeypatch):
    dep, run, result, rows = _capacity_case(monkeypatch)
    run.serving_snapshot["image"] = "old"
    stale = dc.deployment_capacity_summary(dep, [run])
    assert (stale["status"], stale["reason"], stale["run_id"]) == ("stale", "snapshot_changed", run.id)
    assert stale["rates"] is None and stale["measured_rates"] is None and stale["scaling"] is None
    assert dc.deployment_capacity_summary(dep, []) == {
        "status": "none", "reason": None, "run_id": None, "measured_at": None,
        "measured_rates": None, "rates": None, "scaling": None,
    }


def test_summary_marks_a_replica_scaled_measurement(monkeypatch):
    dep, run, _ = _scaled_case(monkeypatch, measured=1, current=3)
    out = dc.deployment_capacity_summary(dep, [run])
    assert out["status"] == "scaled" and out["rates"]["rpm"] == 14 and out["measured_rates"]["rpm"] == 6
    assert dc.deployment_capacity_summary(dep, [run], 0)["rates"]["rpm"] == 18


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
def test_adding_a_replica_never_reports_less_than_was_measured(monkeypatch, measured, current):
    dep, run, _ = _scaled_case(monkeypatch, measured=measured, current=current)
    entry, reason = dc.deployment_evidence(run, dep)
    assert reason is None
    assert entry["rates"] == entry["measured_rates"]
    assert entry["scaling"]["factor"] == 1


def test_the_summary_shows_whole_numbers(monkeypatch):
    dep, run, _, _ = _capacity_case(monkeypatch)
    run.result["capacity_search"]["best"]["slo_rates"] = {"rpm": 479.833, "input_tpm": 600000.9, "output_tpm": 6000.2}
    out = dc.deployment_capacity_summary(dep, [run])
    assert out["status"] == "valid"
    assert out["rates"] == {"rpm": 479, "input_tpm": 600000, "output_tpm": 6000}
    assert out["measured_rates"] == out["rates"]
