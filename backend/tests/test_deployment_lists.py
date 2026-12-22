"""The deployment lists show what stands in a cluster, not the attempts a validation retired."""

from unittest.mock import AsyncMock

from app.api.serving_overview import build_overview
from tests.test_pd_api import _dep, _result


def deployment(name, **kw):
    fields = dict(serving_mode="aggregated", pd_config=None, pd_status=None,
                  router_stack_id=None, router_stack_created=False, validation_state=None)
    return _dep(model_name=name, **{**fields, **kw})


LIVE = deployment("llama")
SCALED_DOWN = deployment("qwen", status="Stopped", replicas=0, ready_replicas=0)
VANISHED = deployment("mistral", status="Missing", ready_replicas=0)
RUNNING_ATTEMPT = deployment("validation-0a1b2c", validation_state="candidate")
RETIRED_ATTEMPT = deployment("validation-3d4e5f", validation_state="retired", status="Stopped", ready_replicas=0)
ROWS = [LIVE, SCALED_DOWN, VANISHED, RUNNING_ATTEMPT, RETIRED_ATTEMPT]


async def test_the_deployment_list_leaves_out_attempts_whose_objects_a_validation_removed(
    client_for_user, super_user, mock_db,
):
    mock_db.execute = AsyncMock(side_effect=[_result(all_rows=ROWS), _result(all_rows=[])])

    async with client_for_user(super_user) as client:
        response = await client.get("/api/model-deployments")

    assert response.status_code == 200, response.text
    assert [row["model_name"] for row in response.json()["deployments"]] == [
        "llama", "qwen", "mistral", "validation-0a1b2c",
    ]


def test_the_serving_overview_has_no_row_for_a_retired_attempt():
    models = build_overview(ROWS, [], [], [], [])["models"]

    assert [model["model_name"] for model in models] == ["llama", "mistral", "qwen", "validation-0a1b2c"]
    assert all(dep["id"] != str(RETIRED_ATTEMPT.id) for model in models for dep in model["deployments"])
