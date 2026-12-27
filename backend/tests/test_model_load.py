"""What a model can take, worked out from its minutes."""

import heapq
import math
import random
from datetime import UTC, datetime, timedelta

import pytest

from app.services.model_load import (
    Counted,
    Gap,
    Minute,
    Recorded,
    Shape,
    by_hour,
    can_be_judged,
    is_slow,
    minutes_of,
    recorded,
    shape_of,
    what_if,
)

START = datetime(2026, 12, 1, tzinfo=UTC)


def minute(i, requests, known=None, late=0, unanswered=0, size=100):
    known = requests - unanswered if known is None else known
    tokens = requests * size
    return Minute(START + timedelta(minutes=i), requests, tokens, tokens // 2, known, late, unanswered)


def slow_at(rpm, count, size=100):
    return [minute(2000 + i, rpm, late=rpm, size=size) for i in range(count)]


GOOD = [minute(i, i + 1) for i in range(1000)]  # 1 to 1000 RPM, none slow


# ─── One minute ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("requests", "known", "judged"),
    [(900, 4, False), (900, 5, True), (8, 4, True), (9, 4, False), (1, 0, False), (1, 1, True)],
)
def test_a_minute_is_judged_from_five_calls_or_half_of_them(requests, known, judged):
    assert can_be_judged(minute(0, requests, known=known)) is judged


@pytest.mark.parametrize(
    ("known", "late", "unanswered", "slow"),
    [(2, 2, 0, False), (30, 3, 0, False), (29, 3, 0, True), (0, 0, 3, True), (27, 0, 3, False), (26, 0, 3, True)],
)
def test_a_minute_is_slow_from_three_calls_and_more_than_a_tenth(known, late, unanswered, slow):
    assert is_slow(minute(0, known + unanswered, known=known, late=late, unanswered=unanswered)) is slow


def test_a_minute_that_cannot_be_judged_is_not_slow():
    assert is_slow(minute(0, 900, known=4, late=4)) is False


# ─── Tokens read from the cache ───────────────────────────────


def counted(i, answered, failed=0, cached=0, size=1000):
    """``cached`` of the ``size`` input tokens of each answered call were read from the cache."""
    inputs = (answered + failed) * size
    return Counted(
        START + timedelta(minutes=i), answered + failed, inputs, answered * 30, answered, 0, failed,
        cached_tokens=answered * cached, failed=failed, failed_input_tokens=failed * size,
    )  # fmt: skip


def inputs(*rows):
    return [minute.input_tokens for minute in minutes_of(rows)]


def test_input_without_what_was_cached():
    [found] = minutes_of([counted(0, 10, cached=900)])
    assert found == Minute(START, 10, 1000, 300, 10, 0, 0)
    assert inputs(counted(0, 10)) == [10_000]


def test_the_input_of_failed_calls_is_cached_like_that_of_the_others():
    assert inputs(counted(0, 80, failed=20, cached=900)) == [10_000]


def test_a_minute_of_failures_only_takes_the_share_of_all_minutes():
    assert inputs(counted(0, 80, cached=900), counted(1, 0, failed=10)) == [8000, 1000]
    assert inputs(counted(0, 0, failed=10)) == [10_000]


def test_the_shape_of_the_calls():
    rows = [counted(0, 1, cached=900), counted(1, 3, failed=6, size=2000), counted(2, 0, failed=1)]
    assert shape_of(rows) == Shape(4, 1750, 30, 900 / 7000)
    assert shape_of([counted(0, 0, failed=5)]) is None and shape_of([]) is None


def test_the_shape_of_calls_without_input():
    assert shape_of([counted(0, 2, size=0)]) == Shape(2, 0, 30, 0)


# ─── For one replica ──────────────────────────────────────────


def on(units, *minutes):
    """The same for each replica, on ``units`` of them."""
    return [
        m._replace(units=units, **{name: getattr(m, name) * units for name in COUNTS}) for m in minutes
    ]  # fmt: skip


COUNTS = ("requests", "input_tokens", "output_tokens", "known", "late", "unanswered")


def test_minutes_of_replicas_nobody_knows_are_left_out():
    rows = [counted(0, 10), counted(1, 10), counted(2, 10)]
    found = minutes_of(rows, {rows[0].at: 5, rows[2].at: 4 / 3})
    assert [(m.at, m.units, m.requests) for m in found] == [(rows[0].at, 5, 10), (rows[2].at, 4 / 3, 10)]
    assert minutes_of(rows, {}) == []


def test_minutes_without_a_replica_say_nothing_of_what_one_takes():
    rows = [counted(0, 10), counted(1, 10)]
    assert [m.at for m in minutes_of(rows, {rows[0].at: 0, rows[1].at: 2})] == [rows[1].at]


def test_the_usual_share_of_the_cache_comes_from_all_minutes():
    rows = [counted(0, 80, cached=900), counted(1, 0, failed=10)]
    assert [m.input_tokens for m in minutes_of(rows, {rows[1].at: 2})] == [1000]


def test_an_input_that_is_not_known_is_none_at_all():
    assert [m.input_tokens for m in minutes_of([counted(0, 10), counted(1, 0, failed=4)], input_known=False)] == [0, 0]


def test_a_minute_counts_for_each_replica():
    busy = slow_at(1000, 10)
    assert recorded(on(5, *GOOD, *busy)) == recorded([*GOOD, *busy])
    # What took place on 5 and on 1 is the same for a replica.
    assert recorded([*on(5, *GOOD[::2], *busy[::2]), *GOOD[1::2], *busy[1::2]]) == recorded([*GOOD, *busy])


def test_the_real_calls_tell_whether_a_minute_was_slow():
    few = minute(0, 10, known=5, late=3)._replace(units=5)
    assert few.load == (2, 200, 100) and can_be_judged(few) and is_slow(few)


def test_values_are_cut_to_whole_numbers():
    [hour] = by_hour([minute(0, 10, size=2)._replace(units=3)])
    assert hour[1:4] == (3, 6, 3)
    [hour] = by_hour([minute(0, 1, size=1)._replace(units=3)])
    assert hour[1:4] == (1, 1, 0)
    # 3 x 0.1 is a little less than 0.3 in a computer.
    [hour] = by_hour([minute(0, 3, size=10)._replace(units=0.1 * 3)])
    assert hour[1:4] == (10, 100, 50)
    third = recorded([m._replace(units=3) for m in (*GOOD, *slow_at(2600, 10))])
    assert third.gap == Gap("rpm", 330, 866) and third.rates == (330, 33_000, 16_500)


def test_what_if_compares_what_a_replica_got():
    minutes = [minute(0, 900)._replace(units=3), minute(1, 600)._replace(units=3)]
    assert what_if(minutes, (200, None, None))[:2] == (1500, 300)


@pytest.mark.parametrize("rate", [1, 2])
def test_a_measure_that_is_always_zero_decides_nothing(rate):
    """Every minute has as much of it as the busiest one. That does not make the 20 quiet slow ones busy."""
    nothing = {("input_tokens", "output_tokens")[rate - 1]: 0}
    minutes = [m._replace(**nothing) for m in (*GOOD, *slow_at(5, 20), *slow_at(5000, 10))]
    found = recorded(minutes)
    assert (found.state, found.gap, found.rates[rate]) == ("gap", Gap("rpm", 990, 5000), 0)


# ─── The proposal ─────────────────────────────────────────────


def test_the_99th_percent_point_is_proposed():
    assert recorded(GOOD + slow_at(1000, 10)) == Recorded("proposed", 1000, (990, 99_000, 49_500))


def test_nine_busy_slow_minutes_are_too_few():
    assert recorded(GOOD + slow_at(1000, 9)) == Recorded("never_busy", 1000, (991, 99_100, 49_550))


def test_slow_only_far_above_what_was_held():
    assert recorded(GOOD + slow_at(1485, 10)).state == "proposed"
    assert recorded(GOOD + slow_at(1486, 10)) == Recorded(
        "gap", 1000, (990, 99_000, 49_500), Gap("rpm", 990, 1486)
    )


def test_the_gap_names_a_measure_that_is_far_and_the_calls_first():
    assert recorded(GOOD + slow_at(500, 10, size=1000)).gap == Gap("input_tpm", 99_000, 500_000)
    assert recorded(GOOD + slow_at(1980, 10, size=101)).gap == Gap("rpm", 990, 1980)


def test_slow_while_quiet():
    assert recorded(GOOD + slow_at(5, 10)) == Recorded("other_cause", 1000, (991, 99_100, 49_550))
    assert recorded(GOOD + slow_at(5, 9)).state == "never_busy"


def test_a_load_that_was_mostly_held_is_not_the_cause():
    """951 to 1000 RPM were held in 50 minutes. The server broke down at that load, and not because of it."""
    assert recorded(GOOD + slow_at(951, 49)) == Recorded("other_cause", 1000, (991, 99_100, 49_550))
    assert recorded(GOOD + slow_at(951, 50)) == Recorded("proposed", 1000, (990, 99_000, 49_500))


def test_a_model_that_always_gets_the_same():
    steady = [minute(i, 5) for i in range(1000)]
    assert recorded(steady + slow_at(5, 10)) == Recorded("other_cause", 1000, (5, 500, 250))


def unknown(count):
    return [minute(5000 + i, 5000, known=4, late=4) for i in range(count)]


def test_more_than_half_slow():
    assert recorded(GOOD[:60] + slow_at(100, 61)) == Recorded("mostly_slow", 60)
    assert recorded(GOOD[:60] + slow_at(100, 60)).state != "mostly_slow"


def test_an_hour_that_met_the_target_is_the_least():
    assert recorded(GOOD[:59]) == Recorded("few_records", 59)
    assert recorded(GOOD[:60]).state == "never_busy"
    assert recorded(GOOD[:59] + slow_at(100, 59)) == Recorded("few_records", 59)
    assert recorded(slow_at(100, 59)) == Recorded("few_records", 0)


def test_minutes_that_cannot_be_judged_change_nothing():
    assert recorded(GOOD + slow_at(1000, 10) + unknown(500)) == recorded(GOOD + slow_at(1000, 10))
    assert recorded(unknown(500)) == Recorded("few_records", 0)


def test_a_model_that_can_be_judged_only_when_busy_is_not_called_slow_for_most_of_the_time():
    """With one streamed call in a hundred, only the busiest minutes have the five that it takes."""
    assert recorded(GOOD + slow_at(1000, 1001)).state == "mostly_slow"
    assert recorded(GOOD + slow_at(1000, 1001) + unknown(1)) == Recorded("proposed", 1000, (990, 99_000, 49_500))
    assert recorded(GOOD[:59] + slow_at(1000, 100) + unknown(500)) == Recorded("few_records", 59)


def test_no_minutes():
    assert recorded([]) == Recorded("none", 0)


def test_a_model_that_puts_out_no_tokens():
    without = [m._replace(output_tokens=0) for m in GOOD + slow_at(1000, 10)]
    assert recorded(without) == Recorded("proposed", 1000, (990, 99_000, 0))


# ─── What a value would have done ─────────────────────────────


def test_what_would_have_been_refused():
    busy = [minute(0, 900)]  # 90,000 input tokens
    assert what_if(busy, (600, None, None))[:2] == (900, 300)
    assert what_if(busy, (600, 30_000, None)).refused == 600
    assert what_if(busy, (900, 90_000, 45_000)).refused == 0
    assert what_if(busy, (None, None, None)).refused == 0
    assert what_if([], (1, None, None)) == (0, 0, 0, 0, 0)


def test_slow_minutes_within_three_are_one_spell():
    slow = [minute(i, 10, late=10) for i in (10, 13, 17)]
    assert what_if(slow, (100, None, None))[2:4] == (2, 0)


@pytest.mark.parametrize(("at", "over"), [(4, 0), (5, 1), (9, 1), (11, 0)])
def test_a_spell_counts_when_the_value_was_passed_up_to_five_minutes_before(at, over):
    minutes = sorted([minute(at, 200), minute(10, 10, late=10)])
    assert what_if(minutes, (100, None, None))[2:4] == (1, over)


def test_a_spell_counts_when_the_value_was_passed_in_the_middle_of_it():
    minutes = [minute(10, 10, late=10), minute(12, 200), minute(13, 10, late=10)]
    assert what_if(minutes, (100, None, None))[2:4] == (1, 1)


def test_what_if_says_how_many_minutes_can_be_judged():
    minutes = [minute(0, 900, known=4), minute(1, 900), minute(2, 900, late=900)]
    assert what_if(minutes, (None, None, None)).judged == 2


def test_the_busiest_minute_of_each_hour():
    few_long, many_short = minute(5, 3, size=1000), minute(50, 20)
    next_hour = minute(60, 7, late=7)
    assert by_hour([few_long, many_short, next_hour]) == [
        (START, 20, 3000, 1500, False),
        (START + timedelta(hours=1), 7, 700, 350, True),
    ]


@pytest.mark.parametrize(
    ("known_and_late", "slow"),
    [([(0, 0), (4, 4)], None), ([(0, 0), (9, 0)], False), ([(9, 9), (0, 0), (9, 0)], True)],
)
def test_an_hour_of_which_nothing_is_known_is_neither(known_and_late, slow):
    minutes = [minute(i, 900, known=known, late=late) for i, (known, late) in enumerate(known_and_late)]
    assert [hour.slow for hour in by_hour(minutes)] == [slow]


# ─── A server whose capacity is known ─────────────────────────

PLACES = 64  # calls a replica works on at a time. The others wait in the order they came.


def chat(rnd):
    """Input and output tokens, the seconds until the first token, and those after it."""
    inputs = max(1, int(512 * rnd.lognormvariate(0, 0.5)))
    outputs = max(1, int(256 * rnd.lognormvariate(0, 0.5)))
    return inputs, outputs, inputs * 0.5 / 20_000, outputs * 0.02


def capacity():
    rnd = random.Random(1)
    calls = [chat(rnd) for _ in range(40_000)]
    rpm = PLACES * 60 / (sum(first + rest for _, _, first, rest in calls) / len(calls))
    return rpm, rpm * sum(c[0] for c in calls) / len(calls), rpm * sum(c[1] for c in calls) / len(calls)


def a_day(quiet, noon, replicas=lambda i: 1):
    """The minutes of a day whose load goes from ``quiet`` to ``noon`` times what a replica takes, and back."""
    rnd, rpm = random.Random(7), capacity()[0]
    free = [0.0] * PLACES * replicas(0)
    minutes = []
    for i in range(24 * 60):
        units = replicas(i)
        for _ in range(PLACES * units - len(free)):
            heapq.heappush(free, i * 60)
        for _ in range(len(free) - PLACES * units):
            heapq.heappop(free)
        load = quiet + (noon - quiet) * max(0, math.sin((i / 60 - 6) / 12 * math.pi))
        requests = inputs = outputs = late = 0
        at = i * 60 + rnd.expovariate(rpm * load / 60)
        while at < (i + 1) * 60:
            asked, answered, first, rest = chat(rnd)
            begin = max(at, heapq.heappop(free))
            heapq.heappush(free, begin + first + rest)
            requests, inputs, outputs = requests + 1, inputs + asked, outputs + answered
            late += begin + first - at > 5
            at += rnd.expovariate(rpm * load / 60)
        if requests:
            at = START + timedelta(minutes=i)
            minutes.append(Minute(at, requests, inputs, outputs, requests, late, 0, units))
    return minutes


def test_a_server_that_gets_too_much_at_noon():
    found = recorded(a_day(0.2, 1.3))
    assert found.state == "proposed"
    of_the_capacity = [value / holds for value, holds in zip(found.rates, capacity())]
    assert min(of_the_capacity) > 0.9 and max(of_the_capacity) < 1.1


@pytest.mark.parametrize(("noon", "outage"), [(0.5, 15), (0.5, 45), (0.1, 30)])
def test_a_server_that_breaks_down_in_the_middle_of_the_day(noon, outage):
    """A restart at noon says nothing about what the server can take."""
    began = 12 * 60 - 10
    minutes = [m._replace(late=m.known) if began <= i < began + outage else m for i, m in enumerate(a_day(0.05, noon))]
    assert recorded(minutes).state == "other_cause"


def test_a_server_that_is_never_busy():
    found = recorded(a_day(0.1, 0.5))
    assert found.state == "never_busy"
    assert found.rates[0] < capacity()[0] * 0.75


@pytest.mark.parametrize(("before", "hour", "after", "noon"), [(3, 10, 5, 5.5), (5, 13, 3, 6.5)])
def test_a_server_that_grows_and_shrinks(monkeypatch, before, hour, after, noon):
    monkeypatch.setitem(globals(), "PLACES", 24)
    day = a_day(0.6, noon, lambda i: before if i < hour * 60 else after)
    found = recorded(day)
    assert found.state == "proposed"
    of_one = [value / holds for value, holds in zip(found.rates, capacity())]
    assert min(of_one) > 0.9 and max(of_one) < 1.1
    if after < before:
        together = recorded([m._replace(units=1) for m in day])
        assert min(value / holds for value, holds in zip(together.rates, capacity())) > 1.3 * after
