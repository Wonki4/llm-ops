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


def _scaled_case(monkeypatch, *, measured, current, router=None, pd=False):
    dep, run, result, rows = _capacity_case(monkeypatch)
    run.serving_snapshot["replicas"] = measured
    dep.replicas = dep.ready_replicas = current
    dep.aggregated_router = router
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
    dep, run, _ = _scaled_case(monkeypatch, measured=1, current=3, router={"enabled": True})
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
