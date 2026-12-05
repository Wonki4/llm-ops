"""Engine changes made in the cluster, found from a live read."""

from app.services import engine_record as er
from app.services import live_changes as lc
from app.services import pd_serving
from app.services.model_deployment_manifests import build_all
from app.services.serving_engines import ACCESS_LOG_FLAGS
from tests.test_deployment_reapply import _row

ACCESS_LOG = "--disable-access-log-for-endpoints=/health,/metrics,/v1/models"


def rendered(dep, pool="main") -> dict:
    """The pool's Deployment as the portal renders it now."""
    name = lc.pool_deployments(dep)[pool]
    return next(m for m in build_all(dep) if m["kind"] == "Deployment" and m["metadata"]["name"] == name)


def rendered_record(dep, pool="main") -> dict:
    return er.parse_record(rendered(dep, pool)["metadata"]["annotations"][er.ANNOTATION])


def live_state(dep, *, pool="main", image=None, args=None, record=None, replicas=None) -> dict:
    """A ``read_deployment`` result for the pool: the current rendering, edited as given.
    ``record`` is what the portal applied last; its hash sits beside it as the portal writes it."""
    manifest = rendered(dep, pool)
    engine = rendered_record(dep, pool)
    if image is not None:
        engine = {**engine, "image": image}
    if args is not None:
        engine = {**engine, "args": list(args)}
    return {
        "resource_version": "41",
        "replicas": manifest["spec"]["replicas"] if replicas is None else replicas,
        "labels": {},
        "applied_engine": er.record_json(record) if record else None,
        "applied_engine_hash": er.record_hash(record) if record else None,
        "engine_records": {engine["container"]: engine},
    }


def pd_row(**kw):
    dep = _row(
        serving_mode="pd",
        pd_config={"prefill": {"replicas": 2}, "decode": {"replicas": 2, "engine_args": {"max-num-seqs": 64}}},
        **kw,
    )
    dep.pd_config = pd_serving.validate_pd_config(dep.pd_config, engine="vllm", base_extra_args=dep.vllm_extra_args)
    return dep


def swap(args, old, new):
    assert old in args
    return [new if a == old else a for a in args]


# ─── deployments the portal never recorded: compared with the current rendering ──


def test_untouched_vllm_deployment_from_before_the_access_log_flag_is_unchanged():
    dep = _row()
    args = rendered_record(dep)["args"]
    assert ACCESS_LOG in args
    state = live_state(dep, args=[a for a in args if a != ACCESS_LOG])
    assert lc.detect(dep, {"main": state}) is None


def test_untouched_sglang_deployment_from_before_enable_metrics_is_unchanged():
    dep = _row(engine="sglang")
    args = rendered_record(dep)["args"]
    assert "--enable-metrics" in args
    old = [a for a in args[: args.index(ACCESS_LOG_FLAGS["sglang"])] if a != "--enable-metrics"]
    assert lc.detect(dep, {"main": live_state(dep, args=old)}) is None


def test_rendered_basis_reports_edits_made_in_the_cluster():
    dep = _row()
    args = [*swap(rendered_record(dep)["args"], "8192", "32768"), "--enforce-eager"]
    found = lc.detect(dep, {"main": live_state(dep, image="vllm:hotfix", args=args)})
    assert found["basis"] == "rendered"
    assert found["pools"] == {
        "main": {
            "image": {"portal": "vllm/vllm-openai:v0.9", "cluster": "vllm:hotfix"},
            "added": {"enforce-eager": [None]},
            "changed": {"max-model-len": {"portal": ["8192"], "cluster": ["32768"]}},
        }
    }


def test_a_row_that_cannot_render_is_compared_only_with_its_record():
    dep = _row(serving_mode="pd", engine="sglang", pd_config={"prefill": {}, "decode": {}})
    record = {"container": "vllm", "image": "vllm:v1", "command": [], "args": ["--model", "/m"]}
    live = {"resource_version": "41", "replicas": 1, "labels": {}, "applied_engine": None}
    live["engine_records"] = {"vllm": {**record, "image": "vllm:hotfix"}}
    assert lc.detect(dep, {"prefill": live, "decode": None}) is None
    found = lc.detect(dep, {"prefill": {**live, "applied_engine": er.record_json(record)}, "decode": None})
    assert found["basis"] == "applied" and set(found["pools"]) == {"prefill"}


# ─── deployments with a record: compared with what was applied ────────────────


def test_applied_basis_ignores_what_a_newer_portal_would_render():
    dep = _row()
    old = [a for a in rendered_record(dep)["args"] if a != ACCESS_LOG]
    record = {**rendered_record(dep), "args": old}
    assert lc.detect(dep, {"main": live_state(dep, args=old, record=record)}) is None
    found = lc.detect(dep, {"main": live_state(dep, args=[*old, "--enforce-eager"], record=record)})
    assert found["basis"] == "applied"
    assert found["pools"] == {"main": {"added": {"enforce-eager": [None]}}}


def test_applied_basis_reports_a_changed_command_and_a_missing_container():
    dep = _row(engine="sglang")
    record = rendered_record(dep)
    state = live_state(dep, record=record)
    state["engine_records"]["sglang"]["command"] = ["python3", "-m", "sglang.launch_server", "--debug"]
    assert set(lc.detect(dep, {"main": state})["pools"]["main"]) == {"command"}
    state["engine_records"] = {"other": state["engine_records"]["sglang"]}
    assert lc.detect(dep, {"main": state})["pools"]["main"]["image"] == {"portal": record["image"], "cluster": None}


def test_pools_without_a_comparable_live_read_are_skipped():
    dep = _row()
    assert lc.detect(dep, {"main": None}) is None
    assert lc.detect(dep, {"main": {"labels": {}}}) is None


def test_pd_reports_only_the_changed_pool():
    dep = pd_row()
    args = swap(rendered_record(dep, "decode")["args"], "64", "128")
    live = {"prefill": live_state(dep, pool="prefill"), "decode": live_state(dep, pool="decode", args=args)}
    found = lc.detect(dep, live)
    assert set(found["pools"]) == {"decode"}
    assert found["pools"]["decode"] == {"changed": {"max-num-seqs": {"portal": ["64"], "cluster": ["128"]}}}


# ─── what an admin and a team user are told ───────────────────────────────────


def test_hash_follows_the_difference():
    dep = _row()

    def found(image):
        return lc.detect(dep, {"main": live_state(dep, image=image)})

    assert found("vllm:hotfix")["live_hash"] == found("vllm:hotfix")["live_hash"]
    assert len(found("vllm:hotfix")["live_hash"]) == 16
    assert found("vllm:hotfix")["live_hash"] != found("vllm:other")["live_hash"]


def test_summary_and_conflict_carry_no_values():
    dep = _row()
    args = [*rendered_record(dep)["args"], "--api-key", "secret"]
    found = lc.detect(dep, {"main": live_state(dep, image="vllm:hotfix", args=args)})
    assert lc.summary(found) == "main: image, --api-key"
    hidden = lc.conflict(found, reveal=False)
    assert hidden.status_code == 409 and hidden.detail["code"] == "live_changes"
    assert hidden.detail["live_hash"] == found["live_hash"]
    assert "pools" not in hidden.detail and "secret" not in str(hidden.detail)
    assert lc.conflict(found, reveal=True).detail["pools"] == found["pools"]


def test_summary_names_pools_in_order_with_every_kind():
    found = {
        "pools": {
            "decode": {"others": {"portal": [], "cluster": ["x"]}, "removed": {"b": [None]}, "added": {"a": ["1"]}},
            "prefill": {"command": {"portal": [], "cluster": ["sh"]}, "image": {"portal": "a", "cluster": "b"}},
        }
    }
    assert lc.summary(found) == "prefill: image, command; decode: --a, --b, other arguments"


async def test_read_live_reads_each_pool():
    from unittest.mock import AsyncMock, MagicMock

    dep = pd_row()
    k8s = MagicMock()
    k8s.read_deployment = AsyncMock(side_effect=lambda ns, name: {"name": name, "ns": ns})
    names = lc.pool_deployments(dep)
    assert list(names) == ["prefill", "decode"]
    assert await lc.read_live(k8s, dep) == {pool: {"name": name, "ns": "ns"} for pool, name in names.items()}
    assert list(lc.pool_deployments(_row())) == [lc.MAIN]


# ─── Deployments rendered before the port followed the row ────────────────────


def _two_ports(dep, user_port):
    """The args the renderer gave until 2026-10-29: its own --port, then the row's among the flags."""
    args = rendered_record(dep)["args"]
    at = args.index("--port")
    return [*args[:at], "--port", "8000", *args[at + 2 :], "--port", user_port]


def test_a_port_the_old_renderer_gave_twice_is_unchanged():
    dep = _row(vllm_extra_args=["--max-model-len", "8192", "--port", "9000"])
    assert lc.detect(dep, {"main": live_state(dep, args=_two_ports(dep, "9000"))}) is None


def test_a_port_edited_on_such_a_deployment_is_still_reported():
    dep = _row(vllm_extra_args=["--max-model-len", "8192", "--port", "9000"])
    found = lc.detect(dep, {"main": live_state(dep, args=_two_ports(dep, "9100"))})
    assert found["pools"] == {"main": {"changed": {"port": {"portal": ["9000"], "cluster": ["9100"]}}}}


# ─── a record taken back with the pod template (kubectl rollout undo) ─────────


def undone(dep, *, pool="main", image=None, args=None) -> dict:
    """The pool after ``kubectl rollout undo``: container and record are an older apply's, and
    the label still names the last one, the current rendering."""
    state = live_state(dep, pool=pool, image=image, args=args)
    [older] = state["engine_records"].values()
    return {
        **state,
        "applied_engine": er.record_json(older),
        "applied_engine_hash": er.record_hash(rendered_record(dep, pool)),
    }


def test_a_rollout_undo_is_reported_against_what_the_portal_applied_last():
    dep = _row()
    older = swap(rendered_record(dep)["args"], "8192", "4096")
    found = lc.detect(dep, {"main": undone(dep, image="vllm:v0.8", args=older)})
    assert found["basis"] == "applied"
    assert found["pools"] == {
        "main": {
            "image": {"portal": "vllm/vllm-openai:v0.9", "cluster": "vllm:v0.8"},
            "changed": {"max-model-len": {"portal": ["8192"], "cluster": ["4096"]}},
        }
    }


def test_an_undone_record_the_hash_cannot_place_is_compared_with_the_rendering():
    """A newer portal renders the row differently: only the image and the row's own flags count."""
    dep = _row()
    older = [a for a in swap(rendered_record(dep)["args"], "8192", "4096") if a != ACCESS_LOG]
    state = {**undone(dep, args=older), "applied_engine_hash": "0" * 16}
    found = lc.detect(dep, {"main": state})
    assert found["basis"] == "rendered"
    assert found["pools"] == {"main": {"changed": {"max-model-len": {"portal": ["8192"], "cluster": ["4096"]}}}}


def test_a_record_without_a_hash_is_the_applied_one():
    dep = _row()
    older = {**rendered_record(dep), "image": "vllm:v0.8"}
    state = {**live_state(dep, record=older), "applied_engine_hash": None}
    found = lc.detect(dep, {"main": state})
    assert found["basis"] == "applied" and found["pools"]["main"]["image"]["portal"] == "vllm:v0.8"


def test_undoing_the_undo_matches_again():
    dep = _row()
    assert lc.detect(dep, {"main": live_state(dep, record=rendered_record(dep))}) is None
