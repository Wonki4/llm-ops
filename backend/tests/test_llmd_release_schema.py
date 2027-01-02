import importlib.util
from pathlib import Path

from app.db.models.custom_llmd_release import CustomLlmdRelease
from app.db.models.custom_model_deployment import CustomModelDeployment

MIGRATION = Path(__file__).parents[1] / "migrations/versions/073_llmd_releases.py"


def _migration():
    spec = importlib.util.spec_from_file_location("m073", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_columns_exist():
    cols = CustomModelDeployment.__table__.c
    assert {"router", "llmd_release_id", "llmd_image_tags", "router_cutover_pending"} <= set(cols.keys())
    assert "sidecar_args" in CustomLlmdRelease.__table__.c


def test_a_release_has_a_column_for_more_images():
    column = CustomLlmdRelease.__table__.c["extra_images"]
    assert not column.nullable
    path = Path(__file__).parents[1] / "migrations/versions/088_llmd_release_extra_images.py"
    spec = importlib.util.spec_from_file_location("m088", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert (migration.revision, migration.down_revision) == (
        "088_llmd_release_extra_images",
        "087_prometheus_label_names",
    )


def test_seed_rows_defaults():
    rows = {r["name"]: r for r in _migration().seed_rows({})}
    assert set(rows) == {"env-v0.9.0", "v1.0.0", "v1.1.0"}
    assert [r["name"] for r in rows.values() if r["is_default"]] == ["v1.1.0"]
    assert rows["env-v0.9.0"]["feature_set"] == "router-v0.9"
    assert rows["env-v0.9.0"]["sidecar_tag"] == "main"
    assert rows["env-v0.9.0"]["sidecar_args"] == ["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-proxy=false"]
    assert rows["v1.1.0"]["envoy_tag"] == "distroless-v1.40.2" and rows["v1.0.0"]["envoy_tag"] == "distroless-v1.33.2"
    assert rows["v1.1.0"]["sidecar_args"][-1] == "--secure-serving=false"


def test_seed_rows_follow_mirror_env():
    env = {"APP_LLMD_CHART_REPO": "oci://mirror/charts", "APP_LLMD_EPP_IMAGE_REGISTRY": "mirror",
           "APP_LLMD_SIDECAR_IMAGE_REGISTRY": "mirror", "APP_LLMD_CHART_VERSION": "v1.0.0"}
    rows = {r["name"]: r for r in _migration().seed_rows(env)}
    assert rows["env-v1.0.0"]["feature_set"] == "router-v1"
    assert all(r["chart_repo"] == "oci://mirror/charts" and r["epp_registry"] == "mirror" for r in rows.values())
    assert rows["v1.1.0"]["sidecar_repository"].startswith("mirror/")
