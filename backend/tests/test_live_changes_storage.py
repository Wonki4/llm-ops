"""Where a deployment's live changes are stored and who gets to read them."""

from app.api import model_deployments as md
from app.api import serving_access
from tests.test_deployment_reapply import _row

LC = {
    "basis": "applied",
    "live_hash": "abcd",
    "detected_at": "2026-12-05T00:00:00+00:00",
    "pools": {"main": {"image": {"portal": "a", "cluster": "b"}}},
}


def test_admin_rows_carry_live_changes():
    assert md._serialize(_row(live_changes=LC))["live_changes"] == LC
    assert md._serialize(_row())["live_changes"] is None


def test_team_rows_expose_only_the_detection_time():
    keys = [c.key for c in serving_access._DEPLOYMENT_COLUMNS]
    assert "live_changed_at" in keys and "live_changes" not in keys
