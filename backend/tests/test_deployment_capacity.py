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
