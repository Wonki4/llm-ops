"""When a budget starts again."""

from datetime import UTC, date, datetime, timedelta

import pytest

from app.services.budget_periods import Window, is_period, known_period, parse, today, window, windows

# Wednesday, 14:30 in Seoul.
NOW = datetime(2026, 12, 23, 5, 30, tzinfo=UTC)


def seoul(text: str) -> datetime:
    return datetime.fromisoformat(f"{text}+09:00")


@pytest.mark.parametrize(
    ("period", "start", "end"),
    [
        ("1mo", "2026-12-01T00:00", "2027-01-01T00:00"),
        ("7d", "2026-12-21T00:00", "2026-12-28T00:00"),
        ("1d", "2026-12-23T00:00", "2026-12-24T00:00"),
        ("1h", "2026-12-23T14:00", "2026-12-23T15:00"),
        ("4h", "2026-12-23T12:00", "2026-12-23T16:00"),
        ("6h", "2026-12-23T12:00", "2026-12-23T18:00"),
        ("12h", "2026-12-23T12:00", "2026-12-24T00:00"),
    ],
)
def test_a_window_starts_and_ends_on_the_clock_of_seoul(period, start, end):
    found = window(period, None, NOW)
    assert (found.period, found.start, found.end) == (period, seoul(start), seoul(end))


@pytest.mark.parametrize(
    ("since", "start"),
    [
        (date(2026, 12, 23), "2026-12-23"),
        (date(2026, 12, 14), "2026-12-14"),
        (date(2026, 12, 13), "2026-12-23"),  # ten days are over
        (date(2026, 11, 28), "2026-12-18"),
        (date(2026, 12, 24), "2026-12-24"),  # set by a server whose clock is ahead
    ],
)
def test_days_are_counted_from_the_day_it_was_set(since, start):
    found = window("10d", since, NOW)
    assert (found.start, found.end) == (seoul(f"{start}T00:00"), seoul(f"{start}T00:00") + timedelta(days=10))


def test_a_window_ends_the_moment_the_next_one_starts():
    first, second, third = windows("6h", None, NOW)
    assert (first.end, second.end) == (second.start, third.start)
    assert window("6h", None, first.end) == second
    assert window("6h", None, first.end - timedelta(seconds=1)) == first
    assert [w.id for w in windows("1mo", None, NOW)] == ["1mo@2026-12-01T00", "1mo@2027-01-01T00", "1mo@2027-02-01T00"]
    since = date(2026, 12, 20)
    assert [w.start.day for w in windows("5d", since, NOW)] == [20, 25, 30]


@pytest.mark.parametrize("period", ["1mo", "7d", "1d", "10d", "1h", "8h"])
def test_an_id_says_which_window_it_is(period):
    found = window(period, date(2026, 12, 20), NOW)
    assert parse(found.id) == found
    assert ":" not in found.id, "it is part of a name in Redis"


@pytest.mark.parametrize("wrong", ["", "2026-12", "1mo", "1mo@", "5h@2026-12-23T10", "1d@tomorrow", "0d@2026-12-23T00"])
def test_other_ids_are_refused(wrong):
    with pytest.raises(ValueError, match="window"):
        parse(wrong)


def test_the_periods_that_can_be_chosen():
    good = ["1d", "7d", "1mo", "2d", "14d", "90d", "1h", "2h", "3h", "4h", "6h", "8h", "12h"]
    assert [p for p in good if not is_period(p)] == []
    bad = ["", "30d", "91d", "0d", "01d", "5h", "24h", "36h", "2mo", "1w", "10", "d", "1D", "10d ", None, 7]
    assert [p for p in bad if is_period(p)] == []


@pytest.mark.parametrize(
    ("duration", "period"),
    [
        *[("30d", "1mo"), ("monthly", "1mo"), ("1mo", "1mo")],
        *[("1w", "7d"), ("weekly", "7d"), ("2w", "14d"), ("24h", "1d"), ("daily", "1d"), ("hourly", "1h")],
        *[("10d", "10d"), ("6h", "6h"), ("36h", None), ("365d", None), ("90m", None), ("", None), (None, None)],
    ],
)
def test_what_litellm_calls_the_same_period(duration, period):
    assert known_period(duration) == period


def test_today_is_the_day_in_seoul():
    assert today(datetime(2026, 12, 22, 14, 59, tzinfo=UTC)) == date(2026, 12, 22)
    assert today(datetime(2026, 12, 22, 15, 0, tzinfo=UTC)) == date(2026, 12, 23)


def test_a_window_says_when_it_starts_and_ends_for_the_screens():
    assert window("10d", date(2026, 12, 20), NOW).shown() == {
        "period": "10d",
        "start": "2026-12-20",
        "end": "2026-12-30",
    }
    assert window("6h", None, NOW).shown() == {
        "period": "6h",
        "start": "2026-12-23T12:00:00+09:00",
        "end": "2026-12-23T18:00:00+09:00",
    }
    assert isinstance(window("1d", None, NOW), Window)


@pytest.mark.parametrize(
    ("name", "count", "last"),
    [
        ("7d@2026-12-21T00", 7, "2026-12-27T00:00:00+09:00"),
        ("10d@2026-12-25T00", 10, "2027-01-03T00:00:00+09:00"),
        ("1h@2026-12-23T14", 1, "2026-12-23T14:00:00+09:00"),
        ("6h@2026-12-23T18", 6, "2026-12-23T23:00:00+09:00"),
    ],
)
def test_the_days_or_hours_a_window_is_made_of(name, count, last):
    starts = parse(name).starts()
    assert (len(starts), starts[0], starts[-1].isoformat()) == (count, parse(name).start, last)
