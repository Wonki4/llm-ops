"""Cluster reads carry the engine containers and the record of what the portal applied."""

from unittest.mock import AsyncMock, MagicMock, patch

from kubernetes_asyncio import client

from app.clients.k8s import K8sClient
from app.services import engine_record as er

RECORD_TEXT = er.record_json({"container": "vllm", "image": "vllm:v1", "command": [], "args": ["--model", "/m"]})
RECORDS = {
    "vllm": {"container": "vllm", "image": "vllm:v2", "command": [], "args": ["--model", "/m", "--port", "8000"]},
    "exporter": {"container": "exporter", "image": "exp:v1", "command": ["run"], "args": []},
}


def _deployment():
    pod = client.V1PodSpec(
        containers=[
            client.V1Container(name="vllm", image="vllm:v2", args=["--model", "/m", "--port", "8000"]),
            client.V1Container(name="exporter", image="exp:v1", command=["run"]),
        ],
        init_containers=[client.V1Container(name="routing-sidecar", image="sidecar:v1")],
    )
    return client.V1Deployment(
        metadata=client.V1ObjectMeta(
            name="d",
            namespace="ns",
            uid="u",
            generation=3,
            resource_version="41",
            annotations={er.ANNOTATION: RECORD_TEXT},
            labels={er.LABEL: "0123456789abcdef"},
        ),  # fmt: skip
        spec=client.V1DeploymentSpec(
            replicas=2,
            selector=client.V1LabelSelector(match_labels={"a": "b"}),
            template=client.V1PodTemplateSpec(spec=pod),
        ),
        status=client.V1DeploymentStatus(ready_replicas=2, replicas=2),
    )


async def _call(apps, method, *args, **kw):
    api_client = MagicMock()
    api_client.close = AsyncMock()
    with (
        patch.object(K8sClient, "_api_client", AsyncMock(return_value=api_client)),
        patch("app.clients.k8s.client.AppsV1Api", return_value=apps),
    ):
        return await getattr(K8sClient(), method)(*args, **kw)


async def test_reads_return_engine_records_and_the_record_annotation():
    apps = MagicMock()
    apps.read_namespaced_deployment = AsyncMock(return_value=_deployment())
    apps.read_namespaced_deployment_status = AsyncMock(return_value=_deployment())
    full = await _call(apps, "read_deployment", "ns", "d")
    status = await _call(apps, "read_deployment_status", "ns", "d")
    for read in (full, status):
        assert read["engine_records"] == RECORDS and read["applied_engine"] == RECORD_TEXT
        assert read["applied_engine_hash"] == "0123456789abcdef"
    assert full["resource_version"] == "41" and status["desired"] == 2


async def test_the_read_of_a_status_does_not_wait_for_ever():
    """The reconciler reads every deployment in turn. One cluster that does not answer would stop it for all."""
    apps = MagicMock(read_namespaced_deployment_status=AsyncMock(return_value=_deployment()))
    await _call(apps, "read_deployment_status", "ns", "d")
    assert apps.read_namespaced_deployment_status.await_args.kwargs["_request_timeout"] == 10


async def test_a_deployment_the_portal_never_recorded_reads_as_none():
    deployment = _deployment()
    deployment.metadata.annotations = None
    deployment.metadata.labels = None
    apps = MagicMock()
    apps.read_namespaced_deployment = AsyncMock(return_value=deployment)
    read = await _call(apps, "read_deployment", "ns", "d")
    assert read["applied_engine"] is None and read["applied_engine_hash"] is None


async def test_reads_return_the_pod_template_labels():
    """The llm-d router selects pods by a template label: the convert button and the cutover read it."""
    labelled = _deployment()
    labelled.spec.template.metadata = client.V1ObjectMeta(labels={"llm-d.ai/model": "llama"})
    apps = MagicMock()
    apps.read_namespaced_deployment = AsyncMock(return_value=labelled)
    apps.read_namespaced_deployment_status = AsyncMock(return_value=labelled)
    full = await _call(apps, "read_deployment", "ns", "d")
    status = await _call(apps, "read_deployment_status", "ns", "d")
    assert full["template_labels"] == status["template_labels"] == {"llm-d.ai/model": "llama"}
    assert status["labels"] == {er.LABEL: "0123456789abcdef"}
    apps.read_namespaced_deployment_status = AsyncMock(return_value=_deployment())  # a template without metadata
    assert (await _call(apps, "read_deployment_status", "ns", "d"))["template_labels"] == {}


async def test_metadata_patch_carries_the_resource_version():
    apps = MagicMock()
    apps.patch_namespaced_deployment = AsyncMock()
    metadata = {"annotations": {er.ANNOTATION: "x", "old": None}, "labels": {er.LABEL: "y"}}
    await _call(apps, "patch_deployment_metadata", "ns", "d", metadata, resource_version="7")
    apps.patch_namespaced_deployment.assert_awaited_once_with(
        name="d",
        namespace="ns",
        body={"metadata": {**metadata, "resourceVersion": "7"}},
        _content_type="application/merge-patch+json",
    )
    await _call(apps, "patch_deployment_metadata", "ns", "d", metadata)
    assert apps.patch_namespaced_deployment.await_args.kwargs["body"] == {"metadata": metadata}
    assert "resourceVersion" not in metadata
