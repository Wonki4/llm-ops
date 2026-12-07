"""Every rendered Deployment records the engine container the portal applied."""

from app.services import engine_record as er
from app.services import pd_serving
from app.services.model_deployment_manifests import build_all
from tests.test_deployment_reapply import _row


def _deployments(dep):
    return [m for m in build_all(dep) if m["kind"] == "Deployment"]


def test_aggregated_deployment_records_its_engine_on_metadata_only():
    [d] = _deployments(_row())
    container = d["spec"]["template"]["spec"]["containers"][0]
    assert er.parse_record(d["metadata"]["annotations"][er.ANNOTATION]) == {
        "container": "vllm", "image": "vllm/vllm-openai:v0.9", "command": [], "args": container["args"],
    }  # fmt: skip
    assert er.ANNOTATION not in (d["spec"]["template"]["metadata"].get("annotations") or {})


def test_every_deployment_carries_the_hash_of_its_record_and_no_pod_does():
    """``kubectl rollout undo`` takes the annotations back and leaves the labels: the hash stays."""
    pd = _row(serving_mode="pd", pd_config={"prefill": {"image": "vllm:prefill"}, "decode": {}})
    pd.pd_config = pd_serving.validate_pd_config(pd.pd_config, engine="vllm", base_extra_args=pd.vllm_extra_args)
    found = [*_deployments(_row()), *_deployments(pd)]
    assert len(found) == 3
    for d in found:
        record = er.parse_record(d["metadata"]["annotations"][er.ANNOTATION])
        assert d["metadata"]["labels"][er.LABEL] == er.record_hash(record)
        assert er.LABEL not in d["spec"]["template"]["metadata"]["labels"]
        assert er.LABEL not in d["spec"]["selector"]["matchLabels"]


def test_sglang_records_its_container_name_and_command():
    [d] = _deployments(_row(engine="sglang"))
    record = er.parse_record(d["metadata"]["annotations"][er.ANNOTATION])
    assert record["container"] == "sglang" and record["command"] == ["python3", "-m", "sglang.launch_server"]


def test_each_pd_pool_records_its_own_engine():
    dep = _row(
        serving_mode="pd",
        pd_config={"prefill": {"image": "vllm:prefill"}, "decode": {"engine_args": {"max-num-seqs": 64}}},
    )
    dep.pd_config = pd_serving.validate_pd_config(dep.pd_config, engine="vllm", base_extra_args=dep.vllm_extra_args)
    prefill, decode = _deployments(dep)
    assert er.parse_record(prefill["metadata"]["annotations"][er.ANNOTATION])["image"] == "vllm:prefill"
    record = er.parse_record(decode["metadata"]["annotations"][er.ANNOTATION])
    vllm = next(c for c in decode["spec"]["template"]["spec"]["containers"] if c["name"] == "vllm")
    assert record["container"] == "vllm" and record["args"] == vllm["args"]
    for d in (prefill, decode):
        assert er.ANNOTATION not in (d["spec"]["template"]["metadata"].get("annotations") or {})
