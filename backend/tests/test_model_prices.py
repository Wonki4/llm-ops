"""What a deployment costs right now. The rules are those LiteLLM bills by."""

from datetime import datetime

import pytest

from app.services.model_prices import current_prices

NIGHT = {"input_cost_per_token": 1e-6}


def at(text):
    return datetime.fromisoformat(text + "+00:00")


def priced(off_peak=None, params=None, **info):
    return {
        "litellm_params": {"input_cost_per_token": 2e-6} | (params or {}),
        "model_info": info | {"off_peak_pricing": off_peak},
    }


@pytest.mark.parametrize(
    ("now", "price"),
    [
        ("2026-12-22T00:59:00", 2e-6),  # the 22nd is a Tuesday
        ("2026-12-22T01:00:00", 1e-6),
        ("2026-12-22T08:59:59", 1e-6),
        ("2026-12-22T09:00:00", 2e-6),
        ("2026-12-23T01:00:00", 2e-6),
    ],
)
def test_the_price_of_the_hour(now, price):
    tuesdays = {"windows": [{"weekdays": [2], "hours_utc": "01:00-09:00"}]}
    deployment = priced(NIGHT | tuesdays, output_cost_per_token=5e-6)
    assert current_prices(deployment, at(now)) == [price, 5e-6, 0.0, 0.0]


@pytest.mark.parametrize(
    ("hours", "now", "low"),
    [
        ("22:00-02:00", "2026-12-22T23:00:00", True),
        ("22:00-02:00", "2026-12-22T01:59:00", True),
        ("22:00-02:00", "2026-12-22T02:00:00", False),
        ("05:00-05:00", "2026-12-22T17:00:00", True),
        (["16:30-18:00", " 04:00 - 06:00 "], "2026-12-22T05:00:00", True),
        (["16:30-18:00", "04:00-06:00"], "2026-12-22T12:00:00", False),
        (["25:00-26:00", None, "04:00", "04:00-06:00"], "2026-12-22T05:00:00", True),
        (None, "2026-12-22T05:00:00", False),
        (7, "2026-12-22T05:00:00", False),
    ],
)
def test_windows_of_every_day(hours, now, low):
    assert current_prices(priced(NIGHT | {"hours_utc": hours}), at(now))[0] == (1e-6 if low else 2e-6)


@pytest.mark.parametrize(
    ("weekdays", "timezone", "low"),
    [
        (None, None, True),
        (["tuesday"], None, True),
        ([" Tue ", 6], None, True),
        (["wed"], None, False),
        ([3], "Asia/Seoul", True),  # 17:00 UTC on Tuesday is Wednesday there
        ([2], "Asia/Seoul", False),
        ([2], "Nowhere/Atall", True),
        ([], None, False),
        ("tuesday", None, False),
        ([True, 0, 9, "someday"], None, False),
    ],
)
def test_windows_of_some_weekdays(weekdays, timezone, low):
    rule = {"hours_utc": "16:00-20:00"} | ({} if weekdays is None else {"weekdays": weekdays})
    deployment = priced(NIGHT | {"windows": ["odd", rule], "weekday_timezone": timezone})
    assert current_prices(deployment, at("2026-12-22T17:00:00"))[0] == (1e-6 if low else 2e-6)


def test_all_four_prices_and_numbers_written_as_text():
    deployment = priced(
        {
            "hours_utc": "00:00-00:00",
            "output_cost_per_token": "4e-6",
            "cache_read_input_token_cost": 0,
            "cache_creation_input_token_cost": "free",
        },
        params={"cache_read_input_token_cost": 5e-7, "cache_creation_input_token_cost": "3e-6"},
        input_cost_per_token=9e-6,
        output_cost_per_token=8e-6,
    )
    assert current_prices(deployment, at("2026-12-22T00:00:00")) == [2e-6, 4e-6, 0.0, 3e-6]


@pytest.mark.parametrize(
    "deployment",
    [
        {},
        {"litellm_params": None, "model_info": None},
        {"model_info": {"input_cost_per_token": None, "off_peak_pricing": "odd"}},
        {"litellm_params": {"input_cost_per_token": -1, "output_cost_per_token": float("nan")}},
        {"litellm_params": {"input_cost_per_token": float("inf"), "output_cost_per_token": True}},
    ],
)
def test_no_price_costs_nothing(deployment):
    assert current_prices(deployment, at("2026-12-22T00:00:00")) == [0.0, 0.0, 0.0, 0.0]
