"""Ingress hosts: the portal applies the API server's rule before anything is created.

Kubernetes answers an invalid host with HTTP 422, and a recipe validation only creates
its Ingress at publication, after every measurement has already run.
"""

import pytest
from pydantic import ValidationError

from app.api.llmd import CreateLlmdStackRequest, UpdateLlmdStackRequest
from app.api.model_deployments import CreateDeploymentRequest, UpdateDeploymentRequest
from app.services.serving_names import ingress_hostname
from app.services.validation_protocol import CurrentValidationConditions, ValidationConditions
from tests.test_storage_recipes_deployments import DEPLOY

# Each of these is refused by `kubectl apply --dry-run=server` on an Ingress rule.
REJECTED = [
    "my_model.example.com",
    "-model.example.com",
    "model.example.com.",
    "model..example.com",
    "a.*.example.com",
    "10.0.0.7",
    "모델.example.com",
    "m" * 254,
]


@pytest.mark.parametrize(
    ("typed", "host"),
    [
        ("model.example.com", "model.example.com"),
        ("Model.Example.com", "model.example.com"),  # DNS names are case-insensitive; Kubernetes wants lowercase
        ("  model.example.com ", "model.example.com"),
        ("*.models.example.com", "*.models.example.com"),
        ("localhost", "localhost"),
        ("a" * 64 + ".example.com", "a" * 64 + ".example.com"),
    ],
)
def test_ingress_hostname_returns_the_host_kubernetes_accepts(typed, host):
    assert ingress_hostname(typed) == host


@pytest.mark.parametrize("bad", REJECTED)
def test_ingress_hostname_rejects_what_kubernetes_rejects(bad):
    with pytest.raises(ValueError, match="DNS name"):
        ingress_hostname(bad)


def test_deployment_requests_check_the_host():
    assert CreateDeploymentRequest(**{**DEPLOY, "ingress_host": "Model.Example.com"}).ingress_host == (
        "model.example.com"
    )
    assert UpdateDeploymentRequest(ingress_host="Model.Example.com").ingress_host == "model.example.com"
    assert UpdateDeploymentRequest().ingress_host is None
    for bad in REJECTED:
        with pytest.raises(ValidationError):
            CreateDeploymentRequest(**{**DEPLOY, "ingress_host": bad})
        with pytest.raises(ValidationError):
            UpdateDeploymentRequest(ingress_host=bad)
    with pytest.raises(ValidationError, match="Enter only the ingress hostname"):
        CreateDeploymentRequest(**{**DEPLOY, "ingress_host": "https://model.example.com/v1"})


def test_a_new_validation_checks_the_host_but_stored_conditions_still_load():
    assert CurrentValidationConditions(ingress_host="Model.Example.com").ingress_host == "model.example.com"
    for bad in ("-model.example.com", "model.example.com.", "10.0.0.7"):
        with pytest.raises(ValidationError):
            CurrentValidationConditions(ingress_host=bad)
        # Jobs created before this rule keep their conditions readable.
        assert ValidationConditions(ingress_host=bad).ingress_host == bad


def test_llmd_stack_host_overrides_are_checked_and_stay_optional():
    base = {"name": "stack", "target_model_name": "glm"}
    made = CreateLlmdStackRequest(**base, ingress_host="Router.Example.com", direct_ingress_host=" ")
    assert made.ingress_host == "router.example.com" and made.direct_ingress_host == " "
    assert UpdateLlmdStackRequest(direct_ingress_host="Direct.Example.com").direct_ingress_host == "direct.example.com"
    assert UpdateLlmdStackRequest().ingress_host is None
    for field in ("ingress_host", "direct_ingress_host"):
        with pytest.raises(ValidationError):
            CreateLlmdStackRequest(**base, **{field: "bad_host.example.com"})
        with pytest.raises(ValidationError):
            UpdateLlmdStackRequest(**{field: "bad_host.example.com"})
