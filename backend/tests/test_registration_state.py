import importlib.util
import pathlib
import types
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.litellm_registration import registration_state, remove_entry


@pytest.mark.parametrize(("model_id", "wanted", "state"), [
    ("m-1", True, "registered"), ("m-1", False, "registered"),  # an old worker's entry is still an entry
    (None, True, "requested"), (None, False, "none"), (None, None, "none"),
])
def test_registration_state(model_id, wanted, state):
    assert registration_state(types.SimpleNamespace(litellm_model_id=model_id, litellm_wanted=wanted)) == state


def test_registration_state_of_a_row_without_the_flag():
    assert registration_state(types.SimpleNamespace(litellm_model_id=None)) == "none"


def _litellm(delete=None, rows=()):
    client = MagicMock()
    client.delete_model = AsyncMock(side_effect=delete)
    listing = {"side_effect": rows} if isinstance(rows, Exception) else {"return_value": list(rows)}
    client.get_model_info = AsyncMock(**listing)
    return client


async def test_remove_entry_deleted():
    litellm = _litellm()
    assert await remove_entry(litellm, "m-1") is True
    litellm.get_model_info.assert_not_awaited()


async def test_remove_entry_that_litellm_no_longer_has():  # LiteLLM answers 400 for an unknown id
    assert await remove_entry(_litellm(RuntimeError("400"), [{"model_info": {"id": "other"}}]), "m-1") is True


async def test_remove_entry_that_is_still_listed():
    assert await remove_entry(_litellm(RuntimeError("500"), [{"model_info": {"id": "m-1"}}]), "m-1") is False


async def test_remove_entry_when_litellm_cannot_be_read():
    assert await remove_entry(_litellm(RuntimeError("down"), RuntimeError("down")), "m-1") is False


def test_serialized_deployment_carries_the_state():
    from app.api.model_deployments import _serialize
    from tests.test_storage_recipes_deployments import _dep_row

    asked = _serialize(_dep_row(litellm_wanted=True))
    assert (asked["litellm_wanted"], asked["registration_state"]) == (True, "requested")
    fresh = _serialize(_dep_row())  # an unsaved row has no value yet
    assert (fresh["litellm_wanted"], fresh["registration_state"]) == (False, "none")


def test_migration_072_marks_rows_made_under_automatic_registration():
    path = pathlib.Path(__file__).parents[1] / "migrations/versions/072_deployment_litellm_wanted.py"
    spec = importlib.util.spec_from_file_location("m072", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert (m.revision, m.down_revision) == ("072_deployment_litellm_wanted", "071_deployment_live_changes")
    calls = []
    m.op = types.SimpleNamespace(add_column=lambda t, c: calls.append((t, c)), execute=lambda s: calls.append(str(s)))
    m.upgrade()
    table, column = calls[0]
    assert (table, column.name, column.nullable) == ("custom_model_deployment", "litellm_wanted", False)
    # NOT IN alone skips rows whose validation_state is NULL, which is nearly all of them
    assert "validation_state IS NULL" in calls[1] and "'candidate'" in calls[1] and "'retired'" in calls[1]
