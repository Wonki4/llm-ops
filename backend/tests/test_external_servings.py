"""Tests for external vLLM/SGLang serving discovery."""

import asyncio
import types
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from kubernetes_asyncio.client.exceptions import ApiException

from app.clients.k8s import K8sClient, K8sNotConfigured
from app.services.deployment_status import classify
from app.services.external_servings import scan_clusters, to_external_serving

# ─── classify ────────────────────────────────────────────────


def test_classify_ready():
    observed = {"ready": 2, "available": 2, "conditions": []}
    assert classify(observed, 2) == ("Ready", None)


def test_classify_pending_when_no_ready_pods():
    observed = {"ready": 0, "available": 0, "conditions": []}
    status, message = classify(observed, 1)
    assert status == "Pending"


def test_classify_stopped_when_zero_desired():
    observed = {"ready": 0, "available": 0, "conditions": []}
    status, _ = classify(observed, 0)
    assert status == "Stopped"


def test_classify_failed_on_progress_deadline():
    observed = {
        "ready": 0,
        "available": 0,
        "conditions": [
            {"type": "Progressing", "status": "False", "reason": "ProgressDeadlineExceeded", "message": "x"}
        ],
    }
    status, _ = classify(observed, 1)
    assert status == "Failed"


# ─── list_deployments ────────────────────────────────────


def _fake_k8s_deployment(name="ext-vllm", namespace="team-a", image="vllm/vllm-openai:v0.6.0",
                         args=None, labels=None, replicas=2, ready=2, available=2):
    container = types.SimpleNamespace(image=image, args=args or ["--model", "/models/llama"])
    dep = types.SimpleNamespace(
        metadata=types.SimpleNamespace(name=name, namespace=namespace, labels=labels or {},
                                       creation_timestamp=None),
        spec=types.SimpleNamespace(
            replicas=replicas,
            template=types.SimpleNamespace(spec=types.SimpleNamespace(containers=[container])),
        ),
        status=types.SimpleNamespace(ready_replicas=ready, available_replicas=available, conditions=None),
    )
    return dep


async def test_list_deployments_shapes_items_from_one_namespace():
    fake_apps = MagicMock()
    fake_apps.list_namespaced_deployment = AsyncMock(
        return_value=types.SimpleNamespace(items=[_fake_k8s_deployment()])
    )
    fake_api_client = MagicMock()
    fake_api_client.close = AsyncMock()

    k8s = K8sClient()
    with patch.object(K8sClient, "_api_client", AsyncMock(return_value=fake_api_client)), \
         patch("app.clients.k8s.client.AppsV1Api", return_value=fake_apps):
        items = await k8s.list_deployments("team-a")

    fake_apps.list_namespaced_deployment.assert_awaited_once_with(namespace="team-a")
    fake_apps.list_deployment_for_all_namespaces.assert_not_called()
    assert len(items) == 1
    item = items[0]
    assert item["name"] == "ext-vllm"
    assert item["namespace"] == "team-a"
    assert item["containers"] == [{"image": "vllm/vllm-openai:v0.6.0", "args": ["--model", "/models/llama"]}]
    assert item["replicas"] == 2 and item["ready"] == 2 and item["available"] == 2
    assert item["conditions"] == []
    fake_api_client.close.assert_awaited()


# ─── to_external_serving ─────────────────────────────────────


def _raw_dep(name="ext-vllm", namespace="team-a", image="vllm/vllm-openai:v0.6.0",
             args=None, labels=None, replicas=2, ready=2, available=2):
    return {
        "name": name, "namespace": namespace, "labels": labels or {},
        "created_at": "2026-07-01T00:00:00+00:00",
        "containers": [{"image": image, "args": args if args is not None else ["--model", "/models/llama-3-8b"]}],
        "replicas": replicas, "ready": ready, "available": available, "conditions": [],
    }


def test_vllm_image_detected():
    serving = to_external_serving(_raw_dep())
    assert serving["engine"] == "vllm"
    assert serving["deployment_name"] == "ext-vllm"
    assert serving["model_path"] == "/models/llama-3-8b"
    assert serving["status"] == "Ready"


def test_sglang_image_detected():
    serving = to_external_serving(_raw_dep(image="lmsysorg/sglang:latest"))
    assert serving["engine"] == "sglang"


def test_unrelated_image_ignored():
    assert to_external_serving(_raw_dep(image="nginx:1.27")) is None


def test_portal_managed_label_excluded():
    for owner in ("llm-ops-portal", "litellm-portal"):  # current value and the pre-rename one
        dep = _raw_dep(labels={"llm-ops/managed-by": owner})
        assert to_external_serving(dep) is None


def test_model_arg_equals_form():
    serving = to_external_serving(_raw_dep(args=["--model=/models/qwen", "--port", "8000"]))
    assert serving["model_path"] == "/models/qwen"


def test_missing_model_arg_gives_none_path():
    serving = to_external_serving(_raw_dep(args=["--port", "8000"]))
    assert serving["model_path"] is None


# ─── scan_clusters ───────────────────────────────────────────


def _fake_client(deployments=None, error=None):
    fake = MagicMock()
    if error is not None:
        fake.list_deployments = AsyncMock(side_effect=error)
    else:
        fake.list_deployments = AsyncMock(return_value=deployments or [])
    return fake


async def test_scan_clusters_merges_and_tags_cluster():
    prod = _fake_client([_raw_dep(name="prod-vllm", namespace="ml")])
    targets = [
        (None, "default", _fake_client([_raw_dep()]), "team-a"),
        ("cid-1", "prod", prod, "ml"),
    ]
    servings, errors = await scan_clusters(targets)
    prod.list_deployments.assert_awaited_once_with("ml")
    assert errors == []
    names = {(s["cluster_name"], s["deployment_name"]) for s in servings}
    assert names == {("default", "ext-vllm"), ("prod", "prod-vllm")}
    assert [s for s in servings if s["cluster_name"] == "prod"][0]["cluster_id"] == "cid-1"


async def test_scan_clusters_partial_failure_reports_error():
    targets = [
        (None, "default", _fake_client([_raw_dep()]), "team-a"),
        ("cid-1", "prod", _fake_client(error=RuntimeError("connection refused")), "ml"),
    ]
    servings, errors = await scan_clusters(targets)
    assert len(servings) == 1
    assert errors == [{"cluster": "prod", "namespace": "ml", "message": "connection refused"}]


async def test_scan_clusters_not_configured_is_silent():
    targets = [(None, "default", _fake_client(error=K8sNotConfigured("no kubeconfig")), "default")]
    servings, errors = await scan_clusters(targets)
    assert servings == [] and errors == []


async def test_scan_clusters_timeout_reports_error():
    async def _hang():
        await asyncio.sleep(10)

    fake = MagicMock()
    fake.list_deployments = MagicMock(side_effect=lambda ns: _hang())
    servings, errors = await scan_clusters([("cid-1", "slow", fake, "ml")], timeout=0.05)
    assert servings == []
    assert errors[0]["cluster"] == "slow"
    assert "timed out" in errors[0]["message"]


# ─── GET /api/model-deployments/external ─────────────────────


def _exec_result(rows):
    result = MagicMock()
    result.scalars.return_value.all.return_value = rows
    result.scalar_one_or_none.return_value = rows[0] if rows else None
    return result


def _serving(cluster_id=None, cluster_name="default", name="ext-vllm", namespace="team-a"):
    return {
        "cluster_id": cluster_id, "cluster_name": cluster_name,
        "namespace": namespace, "deployment_name": name,
        "engine": "vllm", "image": "vllm/vllm-openai:v0.6.0",
        "replicas": 2, "ready_replicas": 2,
        "status": "Ready", "status_message": None,
        "created_at": "2026-07-01T00:00:00+00:00", "model_path": "/models/llama-3-8b",
        "labels": {}, "args": ["--model", "/models/llama-3-8b"],
    }


async def test_get_external_servings(client_for_user, super_user, mock_db):
    # execute #1: registrations (none) / execute #2: registered clusters (none)
    mock_db.execute = AsyncMock(side_effect=[_exec_result([]), _exec_result([])])
    with patch("app.services.external_servings.scan_clusters", AsyncMock(return_value=([_serving()], []))):
        async with client_for_user(super_user) as client:
            resp = await client.get("/api/model-deployments/external")
    assert resp.status_code == 200
    body = resp.json()
    assert body["errors"] == []
    assert len(body["servings"]) == 1
    assert body["servings"][0]["deployment_name"] == "ext-vllm"
    assert body["servings"][0]["registration"] is None


async def test_get_external_servings_joins_registration(client_for_user, super_user, mock_db):
    reg = MagicMock()
    reg.id = uuid.uuid4()
    reg.cluster_id = None
    reg.namespace = "team-a"
    reg.deployment_name = "ext-vllm"
    reg.model_name = "llama-3-8b"
    reg.api_base = "https://ext.example.com"
    reg.litellm_model_id = "litellm-abc"
    mock_db.execute = AsyncMock(side_effect=[_exec_result([reg]), _exec_result([])])
    with patch("app.services.external_servings.scan_clusters", AsyncMock(return_value=([_serving()], []))):
        async with client_for_user(super_user) as client:
            resp = await client.get("/api/model-deployments/external")
    body = resp.json()
    assert body["servings"][0]["registration"]["model_name"] == "llama-3-8b"
    assert body["servings"][0]["registration"]["litellm_model_id"] == "litellm-abc"


async def test_get_external_servings_reports_cluster_errors(client_for_user, super_user, mock_db):
    mock_db.execute = AsyncMock(side_effect=[_exec_result([]), _exec_result([])])
    with patch(
        "app.services.external_servings.scan_clusters",
        AsyncMock(return_value=([], [{"cluster": "prod", "message": "scan timed out after 5s"}])),
    ):
        async with client_for_user(super_user) as client:
            resp = await client.get("/api/model-deployments/external")
    assert resp.status_code == 200
    assert resp.json()["errors"][0]["cluster"] == "prod"


async def test_get_external_servings_requires_super_user(client_for_user, regular_user):
    async with client_for_user(regular_user) as client:
        resp = await client.get("/api/model-deployments/external")
    assert resp.status_code == 403


async def test_get_external_servings_scans_representative_and_registered_namespaces(
    client_for_user, super_user, mock_db
):
    """Only the representative cluster's namespace plus each registration's namespace is
    scanned (not every namespace of every cluster); a registration keyed by the
    cluster's UUID joins onto that cluster's serving."""
    rep_id, prod_id, other_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    def _row(cid, name, ns, is_default=False):
        return types.SimpleNamespace(id=cid, name=name, namespace=ns, is_default=is_default)

    clusters = [_row(rep_id, "main", "serving", True), _row(prod_id, "prod", "default"), _row(other_id, "idle", "x")]
    reg = MagicMock()
    reg.id = uuid.uuid4()
    reg.cluster_id = prod_id
    reg.namespace = "ml"
    reg.deployment_name = "prod-vllm"
    reg.model_name = "qwen-72b"
    reg.api_base = "https://prod.example.com"
    reg.litellm_model_id = "litellm-prod-1"

    mock_db.execute = AsyncMock(side_effect=[_exec_result([reg]), _exec_result(clusters)])

    captured = {}

    async def _fake_scan(targets, **kwargs):
        captured["targets"] = targets
        serving = _serving(cluster_id=str(prod_id), cluster_name="prod", name="prod-vllm", namespace="ml")
        return [serving], []

    with (
        patch("app.services.clusters._client_for_row", MagicMock(return_value=MagicMock())),
        patch("app.services.external_servings.scan_clusters", AsyncMock(side_effect=_fake_scan)),
    ):
        async with client_for_user(super_user) as client:
            resp = await client.get("/api/model-deployments/external")

    assert resp.status_code == 200
    scopes = [(t[0], t[1], t[3]) for t in captured["targets"]]
    assert scopes == [(str(rep_id), "main", "serving"), (str(prod_id), "prod", "ml")]
    registration = resp.json()["servings"][0]["registration"]
    assert registration["model_name"] == "qwen-72b"
    assert registration["litellm_model_id"] == "litellm-prod-1"


async def test_unregistered_serving_visible_in_both_selected_views(admin_client, mock_db):
    rep = types.SimpleNamespace(id=uuid.uuid4(), name="primary", namespace="ml", is_default=True)
    other = types.SimpleNamespace(id=uuid.uuid4(), name="secondary", namespace="ml", is_default=False)
    # A registration with the same namespace and deployment name on another cluster must not match.
    reg = types.SimpleNamespace(cluster_id=rep.id, namespace="ml", deployment_name="secondary-vllm")
    managed = MagicMock()
    managed.all.return_value = [(other.id, "team-b")]
    discovery = [_exec_result([reg]), managed, _exec_result([rep, other])]
    mock_db.execute.side_effect = [*discovery, *[_exec_result([]) for _ in range(5)], *discovery]
    kube = _fake_client([_raw_dep(name="secondary-vllm", namespace="ml")])
    params = {"cluster": str(other.id), "ns": "ml"}
    with patch("app.services.clusters._client_for_row", return_value=kube) as make_client:
        listed = await admin_client.get("/api/model-deployments/external", params=params)
        home = await admin_client.get("/api/admin/serving/overview", params=params)
    assert listed.status_code == home.status_code == 200
    assert [c.args for c in make_client.call_args_list] == [(other,), (other,)]
    assert [c.args for c in kube.list_deployments.await_args_list] == [("ml",), ("ml",)]
    body = listed.json()
    overview = home.json()
    assert body["errors"] == overview["errors"] == []
    assert [(s["cluster_id"], s["deployment_name"], s["registration"]) for s in body["servings"]] == [
        (str(other.id), "secondary-vllm", None)
    ]
    assert body["scopes"] == overview["scopes"]
    assert {s["namespace"] for s in body["scopes"]} == {"ml", "team-b"}
    row, = overview["models"]
    sv, = row["external_servings"]
    assert row["model_name"] == sv["deployment_name"] == body["servings"][0]["deployment_name"]
    assert (sv["cluster_id"], sv["namespace"]) == (str(other.id), "ml")
    assert not row["litellm_registered"] and row["deployments"] == row["llmd_stacks"] == []


async def test_explicit_all_clusters_scans_known_namespaces_and_keeps_partial_results(admin_client, mock_db):
    rep = types.SimpleNamespace(id=uuid.uuid4(), name="primary", namespace="main", is_default=True)
    other = types.SimpleNamespace(id=uuid.uuid4(), name="secondary", namespace="ml", is_default=False)
    mock_db.execute.side_effect = [_exec_result([]), _exec_result([]), _exec_result([rep, other])]
    primary = _fake_client(error=ApiException(status=403, reason="Forbidden"))
    secondary = _fake_client([_raw_dep(namespace="ml")])
    with (
        patch("app.services.clusters._client_for_row", side_effect=lambda row: primary if row == rep else secondary),
        patch("app.services.clusters.K8sClient", return_value=_fake_client(error=K8sNotConfigured())),
    ):
        resp = await admin_client.get("/api/model-deployments/external?cluster=&ns=")
    assert resp.status_code == 200
    primary.list_deployments.assert_awaited_once_with("main")
    secondary.list_deployments.assert_awaited_once_with("ml")
    assert [s["cluster_id"] for s in resp.json()["servings"]] == [str(other.id)]
    assert resp.json()["errors"] == [
        {"cluster": "primary", "namespace": "main", "message": "list deployments.apps: HTTP 403 Forbidden"}
    ]


async def test_overview_keeps_partial_results_when_cluster_config_is_broken(admin_client, mock_db):
    unavailable = types.SimpleNamespace(id=uuid.uuid4(), name="broken", namespace="ml", is_default=True)
    other = types.SimpleNamespace(id=uuid.uuid4(), name="secondary", namespace="ml", is_default=False)
    mock_db.execute.side_effect = [
        *[_exec_result([]) for _ in range(7)], _exec_result([unavailable, other]),
    ]
    secondary = _fake_client([_raw_dep(namespace="ml")])

    def client_for_row(row):
        if row.id == unavailable.id:
            raise ValueError("invalid kubeconfig")
        return secondary

    with (
        patch("app.services.clusters._client_for_row", side_effect=client_for_row),
        patch("app.services.clusters.K8sClient", return_value=_fake_client(error=K8sNotConfigured())),
    ):
        resp = await admin_client.get("/api/admin/serving/overview?cluster=&ns=")
    assert resp.status_code == 200
    body = resp.json()
    assert body["models"][0]["external_servings"][0]["cluster_id"] == str(other.id)
    assert [(e["cluster"], e["namespace"]) for e in body["errors"]] == [("broken", "ml")]


async def test_explicit_portal_namespace_uses_portal_client_and_reports_missing_config(admin_client, mock_db):
    rep = types.SimpleNamespace(id=uuid.uuid4(), name="primary", namespace="ml", is_default=True)
    mock_db.execute.side_effect = [_exec_result([]), _exec_result([]), _exec_result([rep])]
    portal = _fake_client(error=K8sNotConfigured("no kubeconfig"))
    with (
        patch("app.services.clusters._client_for_row") as make_registered,
        patch("app.services.clusters.K8sClient", return_value=portal),
    ):
        resp = await admin_client.get("/api/model-deployments/external?cluster=default&ns=team-a")
    assert resp.status_code == 200
    make_registered.assert_not_called()
    portal.list_deployments.assert_awaited_once_with("team-a")
    assert resp.json()["errors"] == [{"cluster": "default", "namespace": "team-a", "message": "no kubeconfig"}]


async def test_missing_cluster_does_not_scan_portal(admin_client, mock_db):
    mock_db.execute.side_effect = [_exec_result([]), _exec_result([]), _exec_result([])]
    with patch("app.services.clusters.K8sClient") as make_portal:
        resp = await admin_client.get("/api/model-deployments/external", params={"cluster": str(uuid.uuid4())})
    assert resp.status_code == 404
    make_portal.assert_not_called()


# ─── scan_scopes ─────────────────────────────────────────────


async def test_scan_scopes_without_representative_uses_portal_default_namespace():
    from app.config import settings
    from app.services.clusters import scan_scopes

    db = MagicMock()
    db.execute = AsyncMock(return_value=_exec_result([]))
    scopes = await scan_scopes(db, [(None, "team-a"), (None, settings.k8s_default_namespace), (uuid.uuid4(), "gone")])
    assert [(s[0], s[1], s[3]) for s in scopes] == [
        (None, "default", settings.k8s_default_namespace),
        (None, "default", "team-a"),
    ]  # duplicates and a deleted cluster are dropped


async def test_scan_scopes_representative_false_only_scans_extra():
    from app.services.clusters import scan_scopes

    cid = uuid.uuid4()
    row = types.SimpleNamespace(id=cid, name="prod", namespace="default", is_default=True)
    db = MagicMock()
    db.execute = AsyncMock(return_value=_exec_result([row]))
    with patch("app.services.clusters._client_for_row", MagicMock(return_value=MagicMock())) as mk:
        scopes = await scan_scopes(db, [(cid, "llm"), (str(cid), "llm2")], representative=False)
    assert [(s[0], s[3]) for s in scopes] == [(str(cid), "llm"), (str(cid), "llm2")]
    assert mk.call_count == 1  # one client per cluster


# ─── POST /external/register ─────────────────────────────────


REGISTER_BODY = {
    "cluster_id": None,
    "namespace": "team-a",
    "deployment_name": "ext-vllm",
    "model_name": "llama-3-8b",
    "served_model_name": "/models/llama-3-8b",
    "api_base": "https://ext-vllm.example.com",
}


async def test_register_external_serving(client_for_user, super_user, mock_db, mock_litellm):
    mock_db.execute = AsyncMock(return_value=_exec_result([]))  # duplicate check: none
    mock_litellm.create_model = AsyncMock(return_value={"model_info": {"id": "litellm-new-1"}})
    async with client_for_user(super_user) as client:
        resp = await client.post("/api/model-deployments/external/register", json=REGISTER_BODY)
    assert resp.status_code == 201
    assert resp.json()["registration"]["litellm_model_id"] == "litellm-new-1"
    mock_litellm.create_model.assert_awaited_once_with(
        model_name="llama-3-8b",
        litellm_model="hosted_vllm//models/llama-3-8b",
        api_base="https://ext-vllm.example.com",
        api_key="EMPTY",
    )
    mock_db.add.assert_called_once()


@pytest.mark.parametrize(
    ("base", "append", "expected"),
    [
        ("http://api.api.com", True, "http://api.api.com/v1"),
        ("http://api.api.com/v1/", True, "http://api.api.com/v1"),
        ("https://api.api.com/custom", False, "https://api.api.com/custom"),
        ("http://v1", True, "http://v1/v1"),
    ],
)
async def test_external_preview_matches_registration(
    client_for_user, super_user, mock_db, mock_litellm, base, append, expected
):
    body = {**REGISTER_BODY, "api_base": base, "append_v1": append, "api_key": "secret"}
    mock_db.execute = AsyncMock(return_value=_exec_result([]))
    mock_litellm.create_model = AsyncMock(return_value={"model_info": {"id": "ext"}})
    async with client_for_user(super_user) as client:
        preview = await client.post("/api/model-deployments/external/register-preview", json=body)
        assert preview.status_code == 200, preview.text
        mock_litellm.create_model.assert_not_called()
        created = await client.post("/api/model-deployments/external/register", json=body)
    assert preview.json() == {
        "model_name": body["model_name"],
        "litellm_model": "hosted_vllm/" + body["served_model_name"],
        "api_base": expected,
    }
    assert created.json()["registration"]["api_base"] == expected
    mock_litellm.create_model.assert_awaited_once_with(**preview.json(), api_key="secret")


async def test_register_duplicate_409(client_for_user, super_user, mock_db, mock_litellm):
    mock_db.execute = AsyncMock(return_value=_exec_result([MagicMock()]))  # existing row
    async with client_for_user(super_user) as client:
        resp = await client.post("/api/model-deployments/external/register", json=REGISTER_BODY)
    assert resp.status_code == 409
    mock_litellm.create_model.assert_not_called()


async def test_register_litellm_failure_502(client_for_user, super_user, mock_db, mock_litellm):
    mock_db.execute = AsyncMock(return_value=_exec_result([]))
    mock_litellm.create_model = AsyncMock(side_effect=RuntimeError("litellm down"))
    async with client_for_user(super_user) as client:
        resp = await client.post("/api/model-deployments/external/register", json=REGISTER_BODY)
    assert resp.status_code == 502
    mock_db.add.assert_not_called()


# ─── DELETE /external/register/{id} ──────────────────────────


async def test_unregister_external_serving(client_for_user, super_user, mock_db, mock_litellm):
    reg = MagicMock()
    reg.litellm_model_id = "litellm-abc"
    mock_db.execute = AsyncMock(return_value=_exec_result([reg]))
    mock_litellm.delete_model = AsyncMock(return_value={"deleted": True})
    async with client_for_user(super_user) as client:
        resp = await client.delete(f"/api/model-deployments/external/register/{uuid.uuid4()}")
    assert resp.status_code == 200
    assert resp.json() == {"deleted": True, "litellm_deleted": True}
    mock_db.delete.assert_awaited_once_with(reg)


async def _unregister_after_failed_delete(client_for_user, super_user, mock_db, mock_litellm, model_list):
    reg = MagicMock()
    reg.litellm_model_id = "litellm-abc"
    mock_db.execute = AsyncMock(return_value=_exec_result([reg]))
    mock_litellm.delete_model = AsyncMock(side_effect=RuntimeError("HTTP 400"))
    mock_litellm.get_model_info = model_list
    async with client_for_user(super_user) as client:
        resp = await client.delete(f"/api/model-deployments/external/register/{uuid.uuid4()}")
    return reg, resp


async def test_unregister_counts_an_entry_already_gone_as_removed(client_for_user, super_user, mock_db, mock_litellm):
    reg, resp = await _unregister_after_failed_delete(
        client_for_user, super_user, mock_db, mock_litellm,
        AsyncMock(return_value=[{"model_info": {"id": "someone-else"}}]),
    )
    assert resp.status_code == 200
    assert resp.json() == {"deleted": True, "litellm_deleted": True}
    mock_db.delete.assert_awaited_once_with(reg)


async def test_unregister_keeps_the_record_while_the_entry_is_listed(
    client_for_user, super_user, mock_db, mock_litellm
):
    _, resp = await _unregister_after_failed_delete(
        client_for_user, super_user, mock_db, mock_litellm,
        AsyncMock(return_value=[{"model_info": {"id": "litellm-abc"}}]),
    )
    assert resp.status_code == 502
    assert resp.json()["detail"] == "Could not remove the registration's LiteLLM entry"
    mock_db.delete.assert_not_called()


async def test_unregister_keeps_the_record_when_the_model_list_cannot_be_read(
    client_for_user, super_user, mock_db, mock_litellm
):
    _, resp = await _unregister_after_failed_delete(
        client_for_user, super_user, mock_db, mock_litellm, AsyncMock(side_effect=RuntimeError("litellm down")),
    )
    assert resp.status_code == 502
    assert resp.json()["detail"] == "Could not remove the registration's LiteLLM entry"
    mock_db.delete.assert_not_called()


async def test_unregister_unknown_404(client_for_user, super_user, mock_db):
    mock_db.execute = AsyncMock(return_value=_exec_result([]))
    async with client_for_user(super_user) as client:
        resp = await client.delete(f"/api/model-deployments/external/register/{uuid.uuid4()}")
    assert resp.status_code == 404


async def test_register_requires_super_user(client_for_user, regular_user):
    async with client_for_user(regular_user) as client:
        resp = await client.post("/api/model-deployments/external/register", json=REGISTER_BODY)
    assert resp.status_code == 403


async def test_unregister_requires_super_user(client_for_user, regular_user):
    async with client_for_user(regular_user) as client:
        resp = await client.delete(f"/api/model-deployments/external/register/{uuid.uuid4()}")
    assert resp.status_code == 403


async def test_scan_clusters_names_the_scopes_it_could_not_scan():
    failed = set()
    targets = [
        (None, "default", _fake_client(error=K8sNotConfigured("no kubeconfig")), "llm"),
        ("c1", "prod", _fake_client(error=RuntimeError("boom")), "team-a"),
        ("c2", "dev", _fake_client(deployments=[]), "team-b"),
    ]
    await scan_clusters(targets, failed=failed)
    assert failed == {(None, "llm"), ("c1", "team-a")}


def _reg(name, namespace="team-a"):
    reg = MagicMock()
    reg.id, reg.cluster_id, reg.namespace, reg.deployment_name = uuid.uuid4(), None, namespace, name
    reg.model_name, reg.api_base, reg.litellm_model_id = "llama-3-8b", "https://ext.example.com", f"id-{name}"
    return reg


async def _without_serving(client_for_user, super_user, mock_db, regs, scan, query=""):
    mock_db.execute = AsyncMock(side_effect=[_exec_result(regs), _exec_result([])])
    with patch("app.services.external_servings.scan_clusters", scan):
        async with client_for_user(super_user) as client:
            resp = await client.get(f"/api/model-deployments/external{query}")
    assert resp.status_code == 200, resp.text
    return resp.json()["registrations_without_serving"]


async def test_registration_whose_serving_is_gone_is_listed_as_not_found(client_for_user, super_user, mock_db):
    gone, live = _reg("gone-vllm"), _reg("ext-vllm")
    rows = await _without_serving(
        client_for_user, super_user, mock_db, [gone, live], AsyncMock(return_value=([_serving()], []))
    )
    assert [(r["deployment_name"], r["state"], r["cluster_id"], r["cluster_name"], r["namespace"]) for r in rows] == [
        ("gone-vllm", "not_found", None, "default", "team-a")
    ]
    assert rows[0]["registration"]["litellm_model_id"] == "id-gone-vllm"


async def test_registration_in_a_scope_that_could_not_be_scanned_is_unknown(client_for_user, super_user, mock_db):
    async def scan(targets, **kw):
        kw["failed"].add((None, "team-a"))
        return [], [{"cluster": "default", "namespace": "team-a", "message": "scan timed out after 5s"}]

    rows = await _without_serving(client_for_user, super_user, mock_db, [_reg("gone-vllm")], scan)
    assert [r["state"] for r in rows] == ["unknown"]


async def test_registration_whose_cluster_credentials_do_not_load_is_unknown(client_for_user, super_user, mock_db):
    with patch("app.services.external_servings.scan_targets", lambda scopes, errors=None: []):
        rows = await _without_serving(
            client_for_user, super_user, mock_db, [_reg("gone-vllm")], AsyncMock(return_value=([], []))
        )
    assert [r["state"] for r in rows] == ["unknown"]


async def _state_of_registration_listed_as(client_for_user, super_user, mock_db, raw, name=None):
    """State of registration ``name`` (default: raw's) on a registered cluster whose namespace LIST returns ``raw``."""
    cid = uuid.uuid4()
    cluster = types.SimpleNamespace(id=cid, name="prod", namespace="serving", is_default=True)
    reg = _reg(name or raw["name"], namespace=raw["namespace"])
    reg.cluster_id = cid
    mock_db.execute = AsyncMock(side_effect=[_exec_result([reg]), _exec_result([cluster])])
    kube = MagicMock()
    kube.list_deployments = AsyncMock(side_effect=lambda ns: [raw] if ns == raw["namespace"] else [])
    with patch("app.services.clusters._client_for_row", return_value=kube):
        async with client_for_user(super_user) as client:
            resp = await client.get("/api/model-deployments/external")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["errors"] == [] and body["servings"] == []
    rows = body["registrations_without_serving"]
    assert [(r["deployment_name"], r["cluster_id"]) for r in rows] == [(reg.deployment_name, str(cid))]
    return rows[0]["state"]


async def test_registration_whose_deployment_is_not_listed_is_not_found(client_for_user, super_user, mock_db):
    raw = _raw_dep(name="other-server", namespace="ml", image="registry.local/llm-server:2")
    state = await _state_of_registration_listed_as(client_for_user, super_user, mock_db, raw, name="ext-vllm")
    assert state == "not_found"


async def test_registration_whose_deployment_runs_another_image_is_unknown(client_for_user, super_user, mock_db):
    raw = _raw_dep(name="ext-vllm", namespace="ml", image="registry.local/llm-server:2")
    assert await _state_of_registration_listed_as(client_for_user, super_user, mock_db, raw) == "unknown"


async def test_registration_whose_deployment_carries_the_portal_label_is_unknown(
    client_for_user, super_user, mock_db
):
    raw = _raw_dep(name="ext-vllm", namespace="ml", labels={"llm-ops/managed-by": "llm-ops-portal"})
    assert await _state_of_registration_listed_as(client_for_user, super_user, mock_db, raw) == "unknown"


async def test_registration_outside_the_selected_scope_is_left_out(admin_client, mock_db):
    rep = types.SimpleNamespace(id=uuid.uuid4(), name="primary", namespace="ml", is_default=True)
    mock_db.execute.side_effect = [_exec_result([_reg("gone-vllm")]), _exec_result([]), _exec_result([rep])]
    with patch("app.services.external_servings.scan_clusters", AsyncMock(return_value=([], []))):
        resp = await admin_client.get("/api/model-deployments/external?cluster=default&ns=other")
    assert resp.status_code == 200, resp.text
    assert resp.json()["registrations_without_serving"] == []
