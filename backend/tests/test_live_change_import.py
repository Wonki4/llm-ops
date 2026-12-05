"""Import engine changes made in the cluster into this deployment, without a rollout."""

from unittest.mock import AsyncMock, patch

import pytest
from kubernetes_asyncio.client.exceptions import ApiException

from app.services import engine_record as er
from app.services import live_change_import as lci
from app.services import live_changes as lc
from app.services import pd_serving
from app.services.recipe_reapply import proposed_row
from app.services.serving_engines import ACCESS_LOG_FLAGS
from tests.test_deployment_reapply import _patches, _row
from tests.test_live_changes import live_state, pd_row, rendered_record, swap, undone
from tests.test_storage_recipes_deployments import _k8s, _result


def _cluster(dep, states: dict):
    """A K8s fake whose live Deployments are ``states`` by pool."""
    names = lc.pool_deployments(dep)
    by_name = {names[pool]: state for pool, state in states.items()}
    k8s = _k8s()
    k8s.read_deployment = AsyncMock(side_effect=lambda ns, name: by_name[name])
    k8s.patch_deployment_metadata = AsyncMock()
    return k8s


async def _import(client_for_user, user, mock_db, k8s, dep, live_hash):
    mock_db.execute = AsyncMock(return_value=_result(dep))
    a, b, c, d = _patches(k8s)
    with a, b, c, d, patch("app.api.model_deployments.reconcile_deployments._record_event", AsyncMock()) as event:
        async with client_for_user(user) as client:
            resp = await client.post(
                f"/api/model-deployments/{dep.id}/live-changes/import", json={"live_hash": live_hash}
            )
    return resp, event


def _hotfix(dep):
    args = [*swap(rendered_record(dep)["args"], "8192", "32768"), "--enforce-eager"]
    return live_state(dep, image="vllm:hotfix", args=args)


# ─── the endpoint ─────────────────────────────────────────────────────────────


async def test_import_moves_image_and_flags_into_the_row_without_a_rollout(client_for_user, super_user, mock_db):
    dep = _row(live_changes={"live_hash": "stored"})
    state = _hotfix(dep)
    found = lc.detect(dep, {"main": state})
    k8s = _cluster(dep, {"main": state})
    resp, event = await _import(client_for_user, super_user, mock_db, k8s, dep, found["live_hash"])
    assert resp.status_code == 200, resp.text
    assert dep.image == "vllm:hotfix"
    assert dep.engine_args == {"max-model-len": 32768, "enforce-eager": True}
    assert "--max-model-len" not in dep.vllm_extra_args
    assert dep.live_changes is None and resp.json()["live_changes"] is None
    # Only the Deployment's own record and its hash are rewritten: the pod template is untouched, no pod restarts.
    k8s.patch_deployment_metadata.assert_awaited_once_with(
        "ns",
        lc.pool_deployments(dep)["main"],
        er.metadata_for(state["engine_records"]["vllm"]),
        resource_version="41",
    )
    k8s.create_or_patch.assert_not_awaited()
    mock_db.commit.assert_awaited_once()
    kind, severity, message = event.await_args.args[2], event.await_args.args[3], event.await_args.args[6]
    assert (kind, severity) == ("LiveChangesImported", "info")
    assert message == f"Imported by {super_user.user_id}: main: image, --enforce-eager, --max-model-len"
    # What the portal now renders for the changed parts is what the cluster runs.
    after = lc.detect(dep, {"main": {**state, "applied_engine": er.record_json(state["engine_records"]["vllm"])}})
    assert after is None and lci.unexpressed(dep, dep, found, {"main": state}) == []


async def test_a_removed_base_flag_is_turned_off_for_that_pool_only(client_for_user, super_user, mock_db):
    dep = _row(serving_mode="pd", engine_args={"max-num-seqs": 64}, pd_config={"prefill": {}, "decode": {}})
    dep.pd_config = pd_serving.validate_pd_config(dep.pd_config, engine="vllm", base_extra_args=dep.vllm_extra_args)
    args = rendered_record(dep, "decode")["args"]
    at = args.index("--max-num-seqs")
    states = {
        "prefill": live_state(dep, pool="prefill"),
        "decode": live_state(dep, pool="decode", args=args[:at] + args[at + 2 :]),
    }
    found = lc.detect(dep, states)
    assert found["pools"] == {"decode": {"removed": {"max-num-seqs": ["64"]}}}
    k8s = _cluster(dep, states)
    resp, _ = await _import(client_for_user, super_user, mock_db, k8s, dep, found["live_hash"])
    assert resp.status_code == 200, resp.text
    assert dep.pd_config["decode"]["engine_args"]["max-num-seqs"] is False
    assert not dep.pd_config["prefill"].get("engine_args") and dep.engine_args == {"max-num-seqs": 64}
    assert "--max-num-seqs" in rendered_record(dep, "prefill")["args"]
    assert "--max-num-seqs" not in rendered_record(dep, "decode")["args"]
    k8s.patch_deployment_metadata.assert_awaited_once()


async def test_a_change_the_rendering_cannot_reproduce_is_refused(client_for_user, super_user, mock_db):
    dep = _row()
    record = rendered_record(dep)
    args = record["args"]
    at = args.index("--port")
    state = live_state(dep, args=args[:at] + args[at + 2 :], record=record)
    found = lc.detect(dep, {"main": state})
    k8s = _cluster(dep, {"main": state})
    resp, _ = await _import(client_for_user, super_user, mock_db, k8s, dep, found["live_hash"])
    assert resp.status_code == 400, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "live_changes_unexpressible" and "main: --port" in detail["items"]
    assert dep.engine_args is None and dep.vllm_extra_args == ["--max-model-len", "8192"]
    k8s.patch_deployment_metadata.assert_not_awaited()
    mock_db.commit.assert_not_awaited()


async def test_a_changed_command_is_refused(client_for_user, super_user, mock_db):
    dep = _row(engine="sglang")
    record = rendered_record(dep)
    state = live_state(dep, record=record)
    state["engine_records"]["sglang"]["command"] = ["python3", "-m", "sglang.launch_server", "--debug"]
    found = lc.detect(dep, {"main": state})
    k8s = _cluster(dep, {"main": state})
    resp, _ = await _import(client_for_user, super_user, mock_db, k8s, dep, found["live_hash"])
    assert resp.status_code == 400 and resp.json()["detail"]["items"] == ["main: command"]
    k8s.patch_deployment_metadata.assert_not_awaited()


async def test_a_change_to_the_registration_is_refused(client_for_user, super_user, mock_db):
    dep = _row()
    state = live_state(dep, args=[*rendered_record(dep)["args"], "--served-model-name", "other"])
    found = lc.detect(dep, {"main": state})
    k8s = _cluster(dep, {"main": state})
    resp, _ = await _import(client_for_user, super_user, mock_db, k8s, dep, found["live_hash"])
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"]["code"] == "live_changes_registration"
    assert dep.engine_args is None
    k8s.patch_deployment_metadata.assert_not_awaited()


async def test_an_added_api_key_is_refused(client_for_user, super_user, mock_db):
    """LiteLLM would go on calling without the key the serving now asks for."""
    dep = _row()
    state = live_state(dep, args=[*rendered_record(dep)["args"], "--api-key", "s3cret"])
    found = lc.detect(dep, {"main": state})
    k8s = _cluster(dep, {"main": state})
    resp, _ = await _import(client_for_user, super_user, mock_db, k8s, dep, found["live_hash"])
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"]["code"] == "live_changes_registration"
    assert dep.engine_args is None
    k8s.patch_deployment_metadata.assert_not_awaited()


async def test_a_hash_the_admin_did_not_see_is_refused(client_for_user, super_user, mock_db):
    dep = _row()
    k8s = _cluster(dep, {"main": _hotfix(dep)})
    resp, _ = await _import(client_for_user, super_user, mock_db, k8s, dep, "another")
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "live_changes_moved"
    unchanged = _cluster(dep, {"main": live_state(dep)})
    resp, _ = await _import(client_for_user, super_user, mock_db, unchanged, dep, "another")
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "live_changes_moved"
    for cluster in (k8s, unchanged):
        cluster.patch_deployment_metadata.assert_not_awaited()
    assert dep.image == "vllm/vllm-openai:v0.9"


async def test_a_failed_second_patch_restores_the_first(client_for_user, super_user, mock_db):
    dep = pd_row()
    names = lc.pool_deployments(dep)
    states = {
        "prefill": live_state(dep, pool="prefill", image="vllm:hotfix"),
        "decode": live_state(dep, pool="decode", image="vllm:hotfix"),
    }
    found = lc.detect(dep, states)
    k8s = _cluster(dep, states)
    k8s.patch_deployment_metadata = AsyncMock(side_effect=[None, ApiException(status=500, reason="boom"), None])
    resp, _ = await _import(client_for_user, super_user, mock_db, k8s, dep, found["live_hash"])
    assert resp.status_code == 502, resp.text
    first, second, restore = k8s.patch_deployment_metadata.await_args_list
    assert first.args[1] == names["prefill"] and second.args[1] == names["decode"]
    # Prefill had no record before: the restore removes the one just written, with no precondition.
    nothing = {"annotations": {er.ANNOTATION: None}, "labels": {er.LABEL: None}}
    assert restore.args == ("ns", names["prefill"], nothing) and restore.kwargs == {}
    k8s.create_or_patch.assert_not_awaited()
    mock_db.commit.assert_not_awaited()


async def test_a_failed_commit_restores_every_record(client_for_user, super_user, mock_db):
    """A record that says the cluster matches a row that was never saved would hide the change."""
    dep = _row()
    state = live_state(dep, image="vllm:hotfix", record=rendered_record(dep))
    found = lc.detect(dep, {"main": state})
    k8s = _cluster(dep, {"main": state})
    mock_db.commit = AsyncMock(side_effect=RuntimeError("database is gone"))
    with pytest.raises(RuntimeError):
        await _import(client_for_user, super_user, mock_db, k8s, dep, found["live_hash"])
    written, restore = k8s.patch_deployment_metadata.await_args_list
    previous = {
        "annotations": {er.ANNOTATION: state["applied_engine"]},
        "labels": {er.LABEL: state["applied_engine_hash"]},
    }
    assert state["applied_engine_hash"] and restore.args == ("ns", lc.pool_deployments(dep)["main"], previous)


# ─── the row updates ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "token, value", [("0.85", 0.85), ("8192", 8192), ("-1", -1), ("1e3", "1e3"), ("007", "007"), (None, True)]
)
def test_a_value_is_a_number_only_when_it_prints_back_the_same(token, value):
    assert lci.token_value(token) == value and type(lci.token_value(token)) is type(value)


def _updates(dep, **edits):
    state = live_state(dep, **edits)
    found = lc.detect(dep, {"main": state})
    updates = lci.import_updates(dep, found)
    return updates, lci.unexpressed(dep, proposed_row(dep, updates), found, {"main": state})


def test_only_what_changes_is_updated():
    updates, missing = _updates(_row(), image="vllm:hotfix")
    assert updates == {"image": "vllm:hotfix"} and missing == []


def test_a_repeated_flag_goes_to_the_free_text_args_in_order():
    dep = _row(engine_args={"lora-modules": "a=/a"})
    args = [*rendered_record(dep)["args"], "--lora-modules", "b=/b"]
    updates, missing = _updates(dep, args=args, record=rendered_record(dep))
    assert updates == {
        "engine_args": {},
        "vllm_extra_args": ["--max-model-len", "8192", "--lora-modules", "a=/a", "--lora-modules", "b=/b"],
    }
    assert missing == []


def test_a_removed_flag_leaves_both_places():
    dep = _row(engine_args={"enforce-eager": True}, vllm_extra_args=["--max-model-len=8192", "--trust-remote-code"])
    args = [a for a in rendered_record(dep)["args"] if a not in ("--enforce-eager", "--max-model-len=8192")]
    updates, missing = _updates(dep, args=args)
    assert updates == {"engine_args": {}, "vllm_extra_args": ["--trust-remote-code"]} and missing == []


def test_other_tokens_follow_the_cluster_without_the_renderers_own():
    dep = _row(engine="sglang", vllm_extra_args=["--max-model-len", "8192", "-tp", "2"])
    record = rendered_record(dep)
    updates, missing = _updates(dep, args=swap(record["args"], "2", "4"), record=record)
    assert updates == {"vllm_extra_args": ["--max-model-len", "8192", "-tp", "4"]} and missing == []


def test_a_pd_flag_from_the_shared_args_cannot_be_imported_for_one_pool():
    dep = pd_row(vllm_extra_args=["--max-model-len", "8192"])
    args = swap(rendered_record(dep, "decode")["args"], "8192", "32768")
    states = {"prefill": live_state(dep, pool="prefill"), "decode": live_state(dep, pool="decode", args=args)}
    found = lc.detect(dep, states)
    updates = lci.import_updates(dep, found)
    assert updates["pd_config"]["decode"]["engine_args"]["max-model-len"] == 32768
    assert lci.unexpressed(dep, proposed_row(dep, updates), found, states) == ["decode: --max-model-len"]


def test_a_container_that_is_gone_cannot_be_imported():
    dep = _row()
    state = live_state(dep, record=rendered_record(dep))
    state["engine_records"] = {"other": state["engine_records"]["vllm"]}
    found = lc.detect(dep, {"main": state})
    with pytest.raises(lci.Unexpressible) as refused:
        lci.import_updates(dep, found)
    assert refused.value.items == ["main: image"]


# ─── flags with more than one value ───────────────────────────────────────────


def test_a_flag_added_with_several_values_is_refused_instead_of_split():
    """The first value would go to the structured args and the rest behind another flag."""
    dep = _row()
    record = rendered_record(dep)
    _, missing = _updates(dep, args=[*record["args"], "--lora-modules", "a=/a", "b=/b"], record=record)
    assert missing == ["main: --lora-modules", "main: other arguments"]


def test_a_changed_first_value_does_not_leave_the_later_ones_behind():
    dep = _row(vllm_extra_args=["--stop-token-ids", "1", "2", "3", "--max-model-len", "8192"])
    record = rendered_record(dep)
    args = record["args"]
    at = args.index("--stop-token-ids")
    _, missing = _updates(dep, args=[*args[: at + 1], "9", *args[at + 2 :]], record=record)
    assert missing == ["main: --stop-token-ids"]


def test_a_later_value_added_to_the_last_free_text_flag_is_imported():
    dep = _row(vllm_extra_args=["--max-model-len", "8192", "--stop-token-ids", "1", "2"])
    record = rendered_record(dep)
    args = record["args"]
    at = args.index("--stop-token-ids")
    updates, missing = _updates(dep, args=[*args[: at + 3], "3", *args[at + 3 :]], record=record)
    assert updates == {"vllm_extra_args": ["--max-model-len", "8192", "--stop-token-ids", "1", "2", "3"]}
    assert missing == []


def test_a_later_value_added_to_a_structured_flag_is_refused():
    """The flag would stay in the structured args and its new value at the end of the free-text ones."""
    dep = _row(engine_args={"stop-token-ids": 1}, vllm_extra_args=[])
    record = rendered_record(dep)
    args = record["args"]
    at = args.index("--stop-token-ids")
    _, missing = _updates(dep, args=[*args[: at + 2], "2", *args[at + 2 :]], record=record)
    assert missing == ["main: other arguments"]


def test_the_renderers_own_later_values_cannot_be_imported():
    dep = _row(engine="sglang")
    record = rendered_record(dep)
    assert record["args"][-4] == ACCESS_LOG_FLAGS["sglang"]
    _, missing = _updates(dep, args=record["args"][:-1], record=record)
    assert missing == ["main: other arguments"]


# ─── after kubectl rollout undo ───────────────────────────────────────────────


def test_an_undone_change_is_imported_against_what_the_portal_applied_last():
    """The record on the Deployment went back with the container, so it cannot say what moved."""
    dep = _row(engine="sglang", vllm_extra_args=["--max-model-len", "8192", "-tp", "4"])
    state = undone(dep, args=swap(rendered_record(dep)["args"], "4", "2"))
    found = lc.detect(dep, {"main": state})
    assert found["basis"] == "applied"
    updates = lci.import_updates(dep, found)
    assert updates == {"vllm_extra_args": ["--max-model-len", "8192", "-tp", "2"]}
    assert lci.unexpressed(dep, proposed_row(dep, updates), found, {"main": state}) == []
