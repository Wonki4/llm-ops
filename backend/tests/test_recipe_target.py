"""The cluster and namespace a saved recipe is sized on when nobody has chosen one."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.services.recipe_target import DefaultTarget, choose_target
from tests.test_recipe_kv_capacity import GIB, QWEN
from tests.test_serving_recipes import _recipe, _result

WEIGHTS = str(uuid.uuid4())


def cluster(name, *, representative=False, namespace="default"):
    return SimpleNamespace(id=uuid.uuid4(), name=name, namespace=namespace, is_default=representative)


def profile(place, name, *, enabled=True):
    return SimpleNamespace(cluster_id=place.id if place else None, name=name, enabled=enabled)


def binding(place, namespace=None, storage_id=WEIGHTS):
    return SimpleNamespace(
        cluster_id=place.id if place else None, storage_id=uuid.UUID(storage_id), namespace=namespace,
    )


def mounted(**recipe):
    return _recipe(storages=[{"storage_id": WEIGHTS, "mount_path": "/models"}], **recipe)


def chosen(recipe, clusters, profiles=(), bindings=(), *, portal_cluster=True):
    return choose_target(
        recipe, clusters, profiles, bindings, portal_namespace="portal", portal_cluster=portal_cluster,
    )


def test_a_cluster_that_has_the_recipes_gpu_profile_is_chosen_over_the_representative_one():
    main, spare = cluster("main", representative=True), cluster("spare")

    target = chosen(_recipe(gpu_type="A100"), [main, spare], [profile(main, "H100"), profile(spare, "A100")])

    assert target == DefaultTarget(spare.id, None)


def test_a_disabled_profile_does_not_count():
    main, spare = cluster("main", representative=True), cluster("spare")
    profiles = [profile(main, "A100", enabled=False), profile(spare, "A100")]

    assert chosen(_recipe(gpu_type="A100"), [main, spare], profiles).cluster_id == spare.id


def test_every_pool_of_a_pd_recipe_needs_its_own_profile():
    half, both = cluster("a-half"), cluster("b-both")
    recipe = _recipe(serving_mode="pd", pd_config={"prefill": {"gpu_type": "L40"}, "decode": {"gpu_type": "A100"}})
    profiles = [profile(half, "A100"), profile(both, "A100"), profile(both, "L40")]

    assert chosen(recipe, [half, both], profiles).cluster_id == both.id


def test_pool_profiles_of_a_recipe_that_is_not_pd_are_left_out():
    main, spare = cluster("main", representative=True), cluster("spare")
    recipe = _recipe(gpu_type="A100", pd_config={"prefill": {"gpu_type": "L40"}})
    profiles = [profile(main, "A100"), profile(spare, "A100"), profile(spare, "L40")]

    assert chosen(recipe, [main, spare], profiles).cluster_id == main.id


def test_among_clusters_with_the_profile_the_one_that_has_the_storage_wins_with_its_namespace():
    main, spare = cluster("main", representative=True), cluster("spare")
    profiles = [profile(main, "A100"), profile(spare, "A100")]

    target = chosen(mounted(gpu_type="A100"), [main, spare], profiles, [binding(spare, "research")])

    assert target == DefaultTarget(spare.id, "research")


def test_a_storage_bound_for_the_clusters_own_namespace_or_all_of_them_leaves_the_namespace_open():
    own, wide = cluster("own", namespace="serving"), cluster("wide")

    assert chosen(mounted(), [own], bindings=[binding(own, "serving"), binding(own, "research")]).namespace is None
    assert chosen(mounted(), [wide], bindings=[binding(wide)], portal_cluster=False).namespace is None


def test_a_cluster_without_the_profile_is_not_chosen_for_its_storage():
    fits, bound = cluster("fits"), cluster("bound", representative=True)

    target = chosen(mounted(gpu_type="A100"), [fits, bound], [profile(fits, "A100")], [binding(bound)])

    assert target == DefaultTarget(fits.id, None)


def test_equal_clusters_keep_the_order_of_before_representative_then_the_portals_own_then_by_name():
    beta, alpha, main = cluster("beta"), cluster("alpha"), cluster("main", representative=True)
    portal = None
    everywhere = [profile(place, "A100") for place in (beta, alpha, main, portal)]
    recipe = _recipe(gpu_type="A100")

    assert chosen(recipe, [beta, alpha, main], everywhere).cluster_id == main.id
    assert chosen(recipe, [beta, alpha], everywhere).cluster_id is None
    assert chosen(recipe, [beta, alpha], everywhere, portal_cluster=False).cluster_id == alpha.id


def test_a_recipe_that_names_no_gpu_profile_and_no_storage_opens_where_it_did_before():
    main, spare = cluster("main", representative=True), cluster("spare")

    assert chosen(_recipe(), [spare, main]) == DefaultTarget(main.id, None)
    assert chosen(_recipe(), [spare]) == DefaultTarget(None, None)


def test_when_no_cluster_has_the_profile_the_earlier_default_stays_and_names_what_is_missing():
    main, spare = cluster("main", representative=True), cluster("spare")
    recipe = mounted(serving_mode="pd", gpu_type="A100", pd_config={"prefill": {"gpu_type": "L40"}, "decode": {}})

    target = chosen(recipe, [main, spare], [profile(main, "H100"), profile(spare, "L40")], [binding(spare)])

    assert target == DefaultTarget(main.id, None, ("A100", "L40"))


def test_the_portals_own_cluster_is_no_candidate_without_a_kubeconfig_of_its_own():
    only = cluster("only")

    assert chosen(_recipe(), [only], portal_cluster=False) == DefaultTarget(only.id, None)
    assert chosen(_recipe(), [], portal_cluster=False) == DefaultTarget(None, None)


def path(recipe):
    return f"/api/admin/serving-recipes/{recipe.id}/default-target"


async def test_the_recipe_screen_can_ask_for_the_default_target(admin_client, mock_db):
    main, spare = cluster("main", representative=True), cluster("spare")
    recipe = mounted(gpu_type="A100")
    mock_db.execute.side_effect = [
        _result(scalar=recipe),
        _result(all_rows=[main, spare]),
        _result(all_rows=[profile(main, "H100"), profile(spare, "A100")]),
        _result(all_rows=[binding(spare, "research")]),
    ]

    response = await admin_client.get(path(recipe))

    assert response.status_code == 200, response.text
    assert response.json() == {"cluster_id": str(spare.id), "namespace": "research", "missing_gpu_types": []}


async def test_the_default_target_names_the_profiles_no_cluster_has(admin_client, mock_db):
    main = cluster("main", representative=True)
    recipe = _recipe(gpu_type="A100")
    mock_db.execute.side_effect = [
        _result(scalar=recipe), _result(all_rows=[main]), _result(all_rows=[profile(main, "H100")]),
    ]

    response = await admin_client.get(path(recipe))

    assert response.json() == {"cluster_id": str(main.id), "namespace": None, "missing_gpu_types": ["A100"]}


async def test_the_default_target_has_values_where_the_representative_cluster_refuses_the_recipe(admin_client, mock_db):
    main, spare = cluster("main", representative=True), cluster("spare")
    registered = {
        place.id: [SimpleNamespace(
            cluster_id=place.id, name=name, enabled=True, vram_gb=80, label_key=None, label_value=name,
            gpu_resource_key="nvidia.com/gpu", tolerations=None,
        )]
        for place, name in ((main, "H100"), (spare, "A100"))
    }
    recipe = _recipe(model_path="/team/project", gpu_count=2, gpu_type="A100")
    mock_db.execute.side_effect = [
        _result(scalar=recipe), _result(all_rows=[main, spare]), _result(all_rows=sum(registered.values(), [])),
    ]
    target = (await admin_client.get(path(recipe))).json()
    mock_db.execute.side_effect = None
    mock_db.execute.return_value = _result(scalar=recipe)

    async def profiles_of(db, cluster_id, *, enabled_only=False):
        return registered[cluster_id]

    model = AsyncMock(return_value={"config": QWEN, "weight_bytes": 32 * GIB})
    with (
        patch("app.services.gpu_profile_store.list_profiles", profiles_of),
        patch("app.services.gpu_profile_store.cluster_label_key", AsyncMock(return_value="gpu-type")),
        patch("app.api.serving_recipes.default_namespace", AsyncMock(return_value="default")),
        patch("app.services.recipe_capacity.metadata_for", model),
        patch("app.services.recipe_capacity._saved_pool_observation", AsyncMock(return_value=None)),
    ):
        sizing = f"/api/admin/serving-recipes/{recipe.id}/kv-capacity"
        refused = await admin_client.post(sizing, json={"cluster_id": str(main.id)})
        sized = await admin_client.post(sizing, json={k: target[k] for k in ("cluster_id", "namespace")})

    assert refused.status_code == 400 and "unknown gpu_type 'A100'" in refused.json()["detail"]
    assert sized.status_code == 200, sized.text
    pool = sized.json()["pools"][0]
    assert sized.json()["cluster_id"] == str(spare.id) and pool["gpu_vram_gb"] == 80
    assert pool["capacity_range"][1] > 0 and pool["missing"] == []


async def test_the_default_target_is_for_admins_only(user_client, mock_db):
    assert (await user_client.get(path(_recipe()))).status_code == 403
    mock_db.execute.assert_not_awaited()


async def test_a_recipe_that_is_not_saved_has_no_default_target(admin_client, mock_db):
    mock_db.execute.return_value = _result(scalar=None)

    assert (await admin_client.get(path(_recipe()))).status_code == 404
