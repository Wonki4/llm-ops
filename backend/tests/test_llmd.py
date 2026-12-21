"""llm-d stack API — ArgoCD CRD provisioning."""

import types
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from kubernetes_asyncio.client.exceptions import ApiException

from app.api.llmd import _serialize
from app.services import llmd_stacks


def test_argo_status_explains_a_router_blocked_before_sync():
    message = "application repo ghcr.io/llm-d/charts is not permitted in project 'llm-d'"
    obj = {"status": {"conditions": [{"type": "InvalidSpecError", "message": message}]}}
    assert llmd_stacks.argo_status(obj) == {
        "health_status": "Unknown", "sync_status": "Unknown", "status_message": message,
    }


def test_dump_values_yaml_preserves_literal_blocks():
    # A multi-line string value (e.g. an embedded envoy.yaml config) must render
    # as a YAML `|` literal block, not a quoted string with escaped \n — the
    # editor readback was mangled by plain safe_dump.
    import yaml

    data = {"router": {"proxy": {"cfg": "admin:\n  port: 19000\nlisteners: []\n"}}}
    out = llmd_stacks.dump_values_yaml(data)
    assert "cfg: |" in out  # literal block style
    assert "\\n" not in out  # no escaped newlines
    assert yaml.safe_load(out) == data  # lossless round-trip


def test_argo_status_from_cr_object():
    obj = {"status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy", "message": "ok"}}}
    assert llmd_stacks.argo_status(obj) == {"sync_status": "Synced", "health_status": "Healthy", "status_message": "ok"}


def test_argo_status_unknown_when_absent():
    assert llmd_stacks.argo_status(None)["sync_status"] == "Unknown"


def test_k8s_error_message_403_hint():
    msg = llmd_stacks.k8s_error_message(ApiException(status=403, reason="Forbidden"))
    assert "RBAC" in msg or "permission" in msg.lower()


async def test_create_stack_applies_application(client_for_user, super_user, mock_db):
    mock_db.execute = AsyncMock(return_value=_none_result())
    fake_k8s = MagicMock()
    fake_k8s.apply_application = AsyncMock()
    fake_k8s.get_application = AsyncMock(return_value=None)
    fake_target = MagicMock()
    fake_target.create_or_patch = AsyncMock()
    with (
        patch(
            "app.services.llmd_stacks.argocd_placement_for",
            AsyncMock(return_value=(fake_k8s, "argocd", "https://kubernetes.default.svc")),
        ),
        patch("app.services.llmd_stacks.k8s_for_cluster", AsyncMock(return_value=fake_target)),
    ):
        async with client_for_user(super_user) as client:
            resp = await client.post(
                "/api/admin/llmd-stacks",
                json={
                    "name": "demo",
                    "target_model_name": "qwen",
                    "cluster_id": None,
                    "namespace": "team-a",
                    "values_yaml": "",
                },
            )
    assert resp.status_code == 201
    fake_k8s.apply_application.assert_awaited_once()
    ns, manifest = fake_k8s.apply_application.await_args.args
    assert ns == "argocd"
    assert manifest["metadata"]["namespace"] == "argocd"
    assert manifest["metadata"]["name"] == "llmd-demo"
    # The Ingress is upserted to the target cluster in the stack's namespace.
    fake_target.create_or_patch.assert_awaited_once()
    ing_ns, manifests = fake_target.create_or_patch.await_args.args
    assert ing_ns == "team-a"
    ing = manifests[0]
    assert ing["kind"] == "Ingress"
    assert ing["metadata"]["name"] == "llmd-demo-ing"
    assert ing["spec"]["rules"][0]["host"] == "llmd-demo.llm-d.local"
    assert ing["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]["name"] == "llmd-demo-epp"


async def test_create_stack_argocd_rbac_denied_502(client_for_user, super_user, mock_db):
    mock_db.execute = AsyncMock(return_value=_none_result())
    fake_k8s = MagicMock()
    fake_k8s.apply_application = AsyncMock(side_effect=ApiException(status=403, reason="Forbidden"))
    with (
        patch(
            "app.services.llmd_stacks.argocd_placement_for",
            AsyncMock(return_value=(fake_k8s, "argocd", "https://kubernetes.default.svc")),
        ),
        patch("app.services.llmd_stacks.k8s_for_cluster", AsyncMock(return_value=MagicMock())),
    ):
        async with client_for_user(super_user) as client:
            resp = await client.post(
                "/api/admin/llmd-stacks",
                json={
                    "name": "demo",
                    "target_model_name": "qwen",
                    "namespace": "team-a",
                    "values_yaml": "",
                },
            )
    assert resp.status_code == 502


async def test_create_stack_destination_server_from_placement(client_for_user, super_user, mock_db):
    mock_db.execute = AsyncMock(return_value=_none_result())
    fake_k8s = MagicMock()
    fake_k8s.apply_application = AsyncMock()
    fake_k8s.get_application = AsyncMock(return_value=None)
    fake_target = MagicMock()
    fake_target.create_or_patch = AsyncMock()
    with (
        patch(
            "app.services.llmd_stacks.argocd_placement_for",
            AsyncMock(return_value=(fake_k8s, "argo-central", "https://gpu-cluster:6443")),
        ),
        patch("app.services.llmd_stacks.k8s_for_cluster", AsyncMock(return_value=fake_target)),
    ):
        async with client_for_user(super_user) as client:
            resp = await client.post(
                "/api/admin/llmd-stacks",
                json={
                    "name": "demo",
                    "target_model_name": "qwen",
                    "cluster_id": None,
                    "namespace": "team-a",
                    "values_yaml": "",
                },
            )
    assert resp.status_code == 201
    ns, manifest = fake_k8s.apply_application.await_args.args
    assert ns == "argo-central"
    assert manifest["metadata"]["namespace"] == "argo-central"
    assert manifest["spec"]["destination"]["server"] == "https://gpu-cluster:6443"


def _none_result():
    r = MagicMock()
    r.scalar_one_or_none.return_value = None
    r.scalars.return_value.all.return_value = []
    return r


def _stack(**kw):
    base = dict(
        id=uuid.uuid4(),
        name="s",
        target_model_name="qwen",
        cluster_id=None,
        namespace="team-a",
        argo_app_name="llmd-s",
        helm_values={},
        values_snapshot={},
        chart_repo=None,
        chart_name=None,
        chart_version=None,
        epp_registry=None,
        epp_repository=None,
        epp_tag=None,
        ingress_host=None,
        ingress_class=None,
        direct_route_enabled=False,
        direct_ingress_host=None,
        llmd_release_id=None,
        created_by=None,
        created_at=None,
        updated_at=None,
    )
    base.update(kw)
    return types.SimpleNamespace(**base)


def test_application_uses_stack_chart_override_when_set():
    stack = _stack(chart_repo="oci://mirror.internal/charts", chart_name="llmd", chart_version="1.2.3")
    app = llmd_stacks.application_for(stack, "argocd", "https://kubernetes.default.svc")
    src = app["spec"]["source"]
    assert src["repoURL"] == "mirror.internal/charts"  # oci:// stripped for ArgoCD 3.x
    assert src["chart"] == "llmd"
    assert src["targetRevision"] == "1.2.3"


def test_application_falls_back_to_settings_when_override_null():
    from app.config import settings

    app = llmd_stacks.application_for(_stack(), "argocd", "https://kubernetes.default.svc")
    src = app["spec"]["source"]
    assert src["repoURL"] == settings.llmd_chart_repo.removeprefix("oci://")
    assert src["chart"] == settings.llmd_chart_name
    assert src["targetRevision"] == settings.llmd_chart_version


def test_values_use_stack_epp_override_when_set():
    stack = _stack(epp_registry="mirror.internal", epp_repository="llm-d/epp", epp_tag="v9")
    img = llmd_stacks.values_for(stack)["router"]["epp"]["image"]
    assert img == {"registry": "mirror.internal", "repository": "llm-d/epp", "tag": "v9"}


def test_values_fall_back_to_settings_epp_when_null():
    from app.config import settings

    img = llmd_stacks.values_for(_stack())["router"]["epp"]["image"]
    assert img["registry"] == settings.llmd_epp_image_registry
    assert img["repository"] == settings.llmd_epp_image_repository
    assert img["tag"] == settings.llmd_epp_image_tag


def test_serialize_reports_effective_and_overrides():
    from app.config import settings

    over = _serialize(_stack(chart_repo="oci://mirror/x"), {"sync_status": "Synced"})
    assert over["chart_repo"] == "oci://mirror/x"  # effective = override
    assert over["chart_overrides"]["chart_repo"] == "oci://mirror/x"
    assert over["chart_overrides"]["chart_name"] is None
    base = _serialize(_stack(), {"sync_status": "Synced"})
    assert base["chart_repo"] == settings.llmd_chart_repo  # effective = default
    assert base["chart_overrides"]["chart_repo"] is None
    assert base["epp_image"] == (
        f"{settings.llmd_epp_image_registry}/{settings.llmd_epp_image_repository}:{settings.llmd_epp_image_tag}"
    )


async def test_chart_defaults_endpoint(client_for_user, super_user, mock_db):
    from app.config import settings

    async with client_for_user(super_user) as client:
        resp = await client.get("/api/admin/llmd-stacks/chart-defaults")
    assert resp.status_code == 200
    body = resp.json()
    assert body["chart_repo"] == settings.llmd_chart_repo
    assert body["epp_registry"] == settings.llmd_epp_image_registry
    assert body["epp_tag"] == settings.llmd_epp_image_tag


def _result_with(stack):
    r = MagicMock()
    r.scalar_one_or_none.return_value = stack
    return r


async def test_delete_stack_removes_ingress(client_for_user, super_user, mock_db):
    stack = _stack(name="demo", namespace="team-a", argo_app_name="llmd-demo", cluster_id=None)
    mock_db.execute = AsyncMock(return_value=_result_with(stack))
    fake_k8s = MagicMock()
    fake_k8s.delete_application = AsyncMock()
    fake_target = MagicMock()
    fake_target.delete = AsyncMock()
    with (
        patch(
            "app.services.llmd_stacks.argocd_placement_for",
            AsyncMock(return_value=(fake_k8s, "argocd", "https://kubernetes.default.svc")),
        ),
        patch("app.services.llmd_stacks.k8s_for_cluster", AsyncMock(return_value=fake_target)),
    ):
        async with client_for_user(super_user) as client:
            resp = await client.delete(f"/api/admin/llmd-stacks/{stack.id}")
    assert resp.status_code == 200
    fake_k8s.delete_application.assert_awaited_once()
    fake_target.delete.assert_awaited_once_with("team-a", {"ingress": "llmd-demo-ing"})


def test_serialize_reports_ingress_host():
    over = _serialize(_stack(argo_app_name="llmd-demo"), {"sync_status": "Synced"})
    # No per-stack override -> effective host is {app}.{global domain}, class is
    # the global default, and the raw overrides are null.
    assert over["ingress_host"] == "llmd-demo.llm-d.local"
    assert over["ingress_overrides"] == {"ingress_host": None, "ingress_class": None}


def test_serialize_reports_ingress_overrides_when_set():
    over = _serialize(
        _stack(argo_app_name="llmd-demo", ingress_host="my.corp.internal", ingress_class="nginx"),
        {"sync_status": "Synced"},
    )
    assert over["ingress_host"] == "my.corp.internal"  # override wins over {app}.{domain}
    assert over["ingress_class"] == "nginx"
    assert over["ingress_overrides"] == {"ingress_host": "my.corp.internal", "ingress_class": "nginx"}


def test_values_ingress_resolvers_prefer_override():
    from app.config import settings

    over = _stack(argo_app_name="llmd-demo", ingress_host="host.x", ingress_class="cls")
    assert llmd_stacks.ingress_host(over) == "host.x"
    assert llmd_stacks.ingress_class(over) == "cls"
    # NULL override -> computed host + global class default
    base = _stack(argo_app_name="llmd-demo")
    assert llmd_stacks.ingress_host(base) == "llmd-demo.llm-d.local"
    assert llmd_stacks.ingress_class(base) == settings.llmd_ingress_class


async def test_create_stack_with_direct_upserts_service_and_ingress(client_for_user, super_user, mock_db):
    mock_db.execute = AsyncMock(return_value=_none_result())
    fake_k8s = MagicMock()
    fake_k8s.apply_application = AsyncMock()
    fake_k8s.get_application = AsyncMock(return_value=None)
    fake_target = MagicMock()
    fake_target.create_or_patch = AsyncMock()
    with (
        patch(
            "app.services.llmd_stacks.argocd_placement_for",
            AsyncMock(return_value=(fake_k8s, "argocd", "https://kubernetes.default.svc")),
        ),
        patch("app.services.llmd_stacks.k8s_for_cluster", AsyncMock(return_value=fake_target)),
    ):
        async with client_for_user(super_user) as client:
            resp = await client.post(
                "/api/admin/llmd-stacks",
                json={
                    "name": "demo",
                    "target_model_name": "qwen",
                    "cluster_id": None,
                    "namespace": "team-a",
                    "values_yaml": "",
                    "direct_route_enabled": True,
                },
            )
    assert resp.status_code == 201
    # Two create_or_patch calls: EPP ingress first, then the direct pair.
    assert fake_target.create_or_patch.await_count == 2
    _ns, direct = fake_target.create_or_patch.await_args_list[1].args
    by_kind = {m["kind"]: m for m in direct}
    assert "sessionAffinity" not in by_kind["Service"]["spec"]
    assert by_kind["Service"]["spec"]["selector"] == {"llm-d.ai/model": "qwen"}
    assert by_kind["Service"]["metadata"]["name"] == "llmd-demo-direct"
    assert by_kind["Ingress"]["metadata"]["name"] == "llmd-demo-direct-ing"
    assert by_kind["Ingress"]["spec"]["rules"][0]["host"] == "llmd-demo-direct.llm-d.local"
    ing_svc = by_kind["Ingress"]["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]
    assert ing_svc["name"] == "llmd-demo-direct"


async def test_create_stack_direct_without_labels_400(client_for_user, super_user, mock_db):
    mock_db.execute = AsyncMock(return_value=_none_result())
    fake_target = MagicMock()
    fake_target.create_or_patch = AsyncMock()
    with (
        patch(
            "app.services.llmd_stacks.argocd_placement_for",
            AsyncMock(return_value=(MagicMock(), "argocd", "https://kubernetes.default.svc")),
        ),
        patch("app.services.llmd_stacks.k8s_for_cluster", AsyncMock(return_value=fake_target)),
    ):
        async with client_for_user(super_user) as client:
            resp = await client.post(
                "/api/admin/llmd-stacks",
                json={
                    "name": "demo",
                    "target_model_name": "",
                    "cluster_id": None,
                    "namespace": "team-a",
                    "values_yaml": "",
                    "direct_route_enabled": True,
                },
            )
    assert resp.status_code == 400
    assert "matchLabels" in resp.json()["detail"]
    fake_target.create_or_patch.assert_not_awaited()


async def test_update_toggle_off_deletes_direct(client_for_user, super_user, mock_db):
    stack = _stack(name="demo", namespace="team-a", argo_app_name="llmd-demo", direct_route_enabled=True)
    mock_db.execute = AsyncMock(return_value=_result_with(stack))
    fake_k8s = MagicMock()
    fake_k8s.apply_application = AsyncMock()
    fake_k8s.get_application = AsyncMock(return_value=None)
    fake_target = MagicMock()
    fake_target.create_or_patch = AsyncMock()
    fake_target.delete = AsyncMock()
    with (
        patch(
            "app.api.llmd.argocd_placement_for",
            AsyncMock(return_value=(fake_k8s, "argocd", "https://kubernetes.default.svc")),
        ),
        patch("app.api.llmd.k8s_for_cluster", AsyncMock(return_value=fake_target)),
    ):
        async with client_for_user(super_user) as client:
            resp = await client.put(f"/api/admin/llmd-stacks/{stack.id}", json={"direct_route_enabled": False})
    assert resp.status_code == 200
    fake_target.delete.assert_awaited_once_with(
        "team-a", {"service": "llmd-demo-direct", "ingress": "llmd-demo-direct-ing"}
    )


async def test_delete_stack_enabled_removes_direct(client_for_user, super_user, mock_db):
    stack = _stack(name="demo", namespace="team-a", argo_app_name="llmd-demo", direct_route_enabled=True)
    mock_db.execute = AsyncMock(return_value=_result_with(stack))
    fake_k8s = MagicMock()
    fake_k8s.delete_application = AsyncMock()
    fake_target = MagicMock()
    fake_target.delete = AsyncMock()
    with (
        patch(
            "app.services.llmd_stacks.argocd_placement_for",
            AsyncMock(return_value=(fake_k8s, "argocd", "https://kubernetes.default.svc")),
        ),
        patch("app.services.llmd_stacks.k8s_for_cluster", AsyncMock(return_value=fake_target)),
    ):
        async with client_for_user(super_user) as client:
            resp = await client.delete(f"/api/admin/llmd-stacks/{stack.id}")
    assert resp.status_code == 200
    assert fake_target.delete.await_count == 2
    fake_target.delete.assert_any_await(
        "team-a", {"service": "llmd-demo-direct", "ingress": "llmd-demo-direct-ing"}
    )


def test_serialize_reports_direct_fields():
    base = _serialize(_stack(argo_app_name="llmd-demo"), {"sync_status": "Synced"})
    assert base["direct_route_enabled"] is False
    assert base["direct_ingress_host"] == "llmd-demo-direct.llm-d.local"
    assert base["direct_service"] == "llmd-demo-direct"
    assert base["direct_overrides"] == {"ingress_host": None}
    over = _serialize(
        _stack(argo_app_name="llmd-demo", direct_route_enabled=True, direct_ingress_host="sticky.corp"),
        {"sync_status": "Synced"},
    )
    assert over["direct_route_enabled"] is True
    assert over["direct_ingress_host"] == "sticky.corp"
    assert over["direct_overrides"] == {"ingress_host": "sticky.corp"}


# ─── release selection for standalone stacks ───────────────────────────────

import contextlib  # noqa: E402

import pytest  # noqa: E402

from app.db.models.custom_llmd_release import CustomLlmdRelease  # noqa: E402

STACK = {"name": "demo", "target_model_name": "qwen", "namespace": "team-a", "values_yaml": ""}


@contextlib.contextmanager
def _argo_ok():
    fake_k8s = MagicMock()
    fake_k8s.apply_application = AsyncMock()
    fake_k8s.get_application = AsyncMock(return_value=None)
    fake_target = MagicMock()
    fake_target.create_or_patch = AsyncMock()
    fake_target.delete = AsyncMock()
    placement = AsyncMock(return_value=(fake_k8s, "argocd", "https://kubernetes.default.svc"))
    with (
        patch("app.services.llmd_stacks.argocd_placement_for", placement),
        patch("app.api.llmd.argocd_placement_for", placement),
        patch("app.services.llmd_stacks.k8s_for_cluster", AsyncMock(return_value=fake_target)),
        patch("app.api.llmd.k8s_for_cluster", AsyncMock(return_value=fake_target)),
    ):
        yield fake_k8s


@pytest.fixture
def release_v11(default_release_v11):
    return default_release_v11


@pytest.fixture
def archived_release(db_rows):
    rel = CustomLlmdRelease(
        id=uuid.uuid4(), name="old", chart_repo="oci://mirror/charts", chart_name="llm-d-router",
        chart_version="v0.9.0", feature_set="router-v0.9", epp_registry="mirror", epp_repository="epp",
        epp_tag="v0.9.0", envoy_repository=None, envoy_tag=None, sidecar_repository="mirror/sidecar",
        sidecar_tag="v0.9.0", sidecar_args=[], is_default=False, archived=True,
    )
    db_rows[(CustomLlmdRelease, rel.id)] = rel
    return rel


async def test_standalone_stack_takes_chart_from_release(admin_client, mock_db, release_v11):
    mock_db.execute = AsyncMock(return_value=_none_result())
    with _argo_ok():
        r = await admin_client.post("/api/admin/llmd-stacks", json={**STACK, "llmd_release_id": str(release_v11.id)})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["chart_version"] == "v1.1.0" and body["llmd_release_id"] == str(release_v11.id)
    assert body["chart_name"] == "llm-d-router-standalone"
    assert body["epp_image"] == "ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.1.0"
    assert body["features"] == []


async def test_standalone_stack_refuses_archived_release(admin_client, mock_db, archived_release):
    mock_db.execute = AsyncMock(return_value=_none_result())
    with _argo_ok():
        r = await admin_client.post("/api/admin/llmd-stacks", json={**STACK, "llmd_release_id": str(archived_release.id)})
    assert r.status_code == 400
    assert "archived" in r.json()["detail"]


async def test_chart_field_that_differs_from_release_is_400(admin_client, mock_db, release_v11):
    mock_db.execute = AsyncMock(return_value=_none_result())
    with _argo_ok():
        bad = await admin_client.post(
            "/api/admin/llmd-stacks", json={**STACK, "llmd_release_id": str(release_v11.id), "epp_tag": "v9"}
        )
        same = await admin_client.post(
            "/api/admin/llmd-stacks",
            json={**STACK, "llmd_release_id": str(release_v11.id), "chart_version": "v1.1.0", "epp_tag": "v1.1.0"},
        )
    assert bad.status_code == 400
    assert same.status_code == 201


async def test_stack_without_release_keeps_free_fields(admin_client, mock_db):
    mock_db.execute = AsyncMock(return_value=_none_result())
    with _argo_ok():
        r = await admin_client.post("/api/admin/llmd-stacks", json={**STACK, "chart_version": "9.9.9"})
    assert r.status_code == 201
    assert r.json()["chart_version"] == "9.9.9" and r.json()["llmd_release_id"] is None


async def test_update_keeps_stored_archived_release_but_refuses_switching_to_one(
    admin_client, mock_db, archived_release, release_v11
):
    stack = _stack(name="demo", llmd_release_id=archived_release.id)
    mock_db.execute = AsyncMock(return_value=_result_with(stack))
    mock_db.scalar = AsyncMock(return_value=None)
    with _argo_ok():
        same = await admin_client.put(
            f"/api/admin/llmd-stacks/{stack.id}", json={"llmd_release_id": str(archived_release.id)}
        )
        other = await admin_client.put(f"/api/admin/llmd-stacks/{stack.id}", json={"llmd_release_id": str(release_v11.id)})
    assert same.status_code == 200, same.text
    assert same.json()["chart_version"] == "v0.9.0"
    assert other.status_code == 200, other.text
    assert other.json()["llmd_release_id"] == str(release_v11.id) and other.json()["chart_version"] == "v1.1.0"


async def test_update_onto_archived_release_is_400(admin_client, mock_db, archived_release, release_v11):
    stack = _stack(name="demo", llmd_release_id=release_v11.id)
    mock_db.execute = AsyncMock(return_value=_result_with(stack))
    mock_db.scalar = AsyncMock(return_value=None)
    with _argo_ok():
        r = await admin_client.put(f"/api/admin/llmd-stacks/{stack.id}", json={"llmd_release_id": str(archived_release.id)})
    assert r.status_code == 400


async def test_update_release_with_different_chart_field_is_400(admin_client, mock_db, release_v11):
    stack = _stack(name="demo")
    mock_db.execute = AsyncMock(return_value=_result_with(stack))
    mock_db.scalar = AsyncMock(return_value=None)
    with _argo_ok():
        r = await admin_client.put(
            f"/api/admin/llmd-stacks/{stack.id}", json={"llmd_release_id": str(release_v11.id), "chart_repo": "oci://x"}
        )
    assert r.status_code == 400


async def test_list_features_come_from_one_deployment_query(admin_client, mock_db):
    linked = _stack(name="a", argo_app_name="llmd-a")
    standalone = _stack(name="b", argo_app_name="llmd-b")
    orphan = _stack(name="c", argo_app_name="llmd-c")
    queries: list[str] = []

    def _execute(stmt, *a, **k):
        text = str(stmt)
        queries.append(text)
        res = MagicMock()
        if "custom_model_deployment" in text:
            res.all.return_value = [(linked.id, {"features": {"prefix_cache": {}, "load_balance": {}}})]
        else:
            res.scalars.return_value.all.return_value = [linked, standalone, orphan]
        return res

    mock_db.execute = AsyncMock(side_effect=_execute)
    with patch("app.services.llmd_stacks.argocd_placement_for", AsyncMock(side_effect=RuntimeError("no cluster"))):
        r = await admin_client.get("/api/admin/llmd-stacks")
    assert r.status_code == 200
    by_name = {s["name"]: s for s in r.json()["stacks"]}
    assert by_name["a"]["features"] == ["load_balance", "prefix_cache"]
    assert by_name["b"]["features"] == [] and by_name["c"]["features"] == []
    assert sum("custom_model_deployment" in q for q in queries) == 1


async def test_update_refuses_release_change_on_a_deployments_stack(admin_client, mock_db, release_v11, archived_release):
    stack = _stack(name="demo", llmd_release_id=archived_release.id)
    mock_db.execute = AsyncMock(return_value=_result_with(stack))
    mock_db.scalar = AsyncMock(return_value=uuid.uuid4())
    with _argo_ok():
        changed = await admin_client.put(f"/api/admin/llmd-stacks/{stack.id}", json={"llmd_release_id": str(release_v11.id)})
        unchanged = await admin_client.put(
            f"/api/admin/llmd-stacks/{stack.id}", json={"llmd_release_id": str(archived_release.id)}
        )
    assert changed.status_code == 409
    assert unchanged.status_code == 200
