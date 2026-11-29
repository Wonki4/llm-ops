"""The replica-scaling discount is a portal setting admins change without a redeploy."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.api import portal_settings as ps


def _db(value):
    return SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: value)))


async def test_discount_defaults_to_20_and_reads_the_stored_value():
    assert await ps.no_affinity_discount(_db(None)) == 20.0
    assert await ps.no_affinity_discount(_db("35")) == 35.0
    assert await ps.no_affinity_discount(_db("not a number")) == 20.0
    assert await ps.no_affinity_discount(_db("150")) == 20.0


@pytest.mark.parametrize("value", [-1, 90.5, 100])
def test_discount_outside_0_to_90_is_rejected(value):
    with pytest.raises(ValidationError):
        ps.UpdateSettingsRequest(capacity_no_affinity_discount_percent=value)


def test_discount_inside_the_range_is_accepted():
    assert ps.UpdateSettingsRequest(capacity_no_affinity_discount_percent=0).capacity_no_affinity_discount_percent == 0
