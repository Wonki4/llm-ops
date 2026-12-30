"""The highs of the last days, and which GPUs were hardly used in all of them. Somebody may delete what is told here."""

import json
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.services.board_days import add_reading, merge_past, start_of, usage_of
from tests.played_cluster import GPU

H200, A100 = f"H200|{GPU}", f"A100|{GPU}"
SEOUL = ZoneInfo("Asia/Seoul")
NOON = datetime(2026, 12, 30, 12, tzinfo=SEOUL)


def runs(gpus=8, util=0.0, *, engine="vllm", rpm=0.0, busiest=None, pool=H200, util_read=True, **more):
    """A workload at one moment. ``util=None``: nobody tells how busy its GPUs are. ``rpm=None``: nor of requests."""
    known = util is not None
    asked = bool(rpm)
    now = {
        "util": {pool: [util, gpus]} if known else {},
        "busiest": {pool: util if busiest is None else busiest} if known else {},
        "util_read": known and util_read, "engine": engine is not None,
        "engine_read": engine is not None and rpm is not None,
        "kv": None, "running": rpm, "waiting": rpm, "rpm": rpm, "asked": asked, "stuck": 0,
    }
    return now | more, {pool: gpus}


class Worker:
    """Reads what ``at`` says there is, and keeps its rows as the job does."""

    def __init__(self, zone=SEOUL, step=110):
        self.zone, self.step, self.rows = zone, step, {}

    def read(self, moment, there):
        today = moment.astimezone(self.zone).date()
        now = {f"serving/Deployment/{name}" if "/" not in name else name: of for name, of in there.items()}
        held = {key: of[1] for key, of in now.items()}
        if today not in self.rows:
            past = merge_past(self.rows, today, self.zone)
            self.rows = {day: row for day, row in self.rows.items() if today - day <= timedelta(days=7)}
        else:
            past = None
        values = {key: of[0] for key, of in now.items()}
        row = add_reading(self.rows.get(today), past, values, held, moment, self.zone)
        self.rows[today] = json.loads(json.dumps(row))  # as the database gives it back
        return usage_of(row, values, held, moment, self.zone)

    def run(self, at, until=NOON, days=9):
        """``at`` gives what there is at a moment, or None where the worker could not read."""
        moment, found = until - timedelta(days=days), None
        while moment <= until:
            if (there := at(moment)) is not None:
                found = self.read(moment, there)
            moment += timedelta(seconds=self.step)
        return found


def idle(found, name="glm"):
    return found["workloads"][name if "/" in name else f"serving/Deployment/{name}"]["idle"]


def ago(moment, until=NOON):
    return until - moment


# ─── Hardly used ────────────────────────────────────────────


@pytest.mark.parametrize("step", [50, 60, 110])
def test_what_was_hardly_used_for_all_of_a_week_is_told(step):
    """However often the worker comes round."""
    found = Worker(step=step).run(lambda t: {
        "glm": runs(16, 0.02, rpm=0.4), "train": runs(4, 0.0, engine=None), "busy": runs(8, 0.6, rpm=300),
    })
    assert idle(found) == {H200: 16} and idle(found, "train") == {H200: 4} and idle(found, "busy") is None
    assert found["days"] == 7


def test_a_rollout_and_a_missed_reading_now_and_then_change_nothing():
    def at(t):
        if t.minute % 20 == 7:
            return None
        rolls = t.hour == 9 and t.minute < 15  # the new pods are not known yet, and there are more of them
        return {"glm": runs(24 if rolls else 16, 0.01, util_read=not rolls)}

    assert idle(Worker().run(at)) == {H200: 16}


@pytest.mark.parametrize("name, at", [
    ("busy once in the week", lambda t: runs(8, 0.7 if t.day == 24 and t.hour == 3 and t.minute < 10 else 0)),
    ("busy today", lambda t: runs(8, 0.5 if ago(t) < timedelta(minutes=5) else 0)),
    ("one busy GPU of 24", lambda t: runs(24, 0.04, busiest=0.96)),
    ("requests come while the GPUs seem to do nothing", lambda t: runs(8, 0.0, rpm=12)),
    ("only some of its GPUs are known", lambda t: runs(8, 0.0, util_read=False, rpm=3)),
    ("not known on one day", lambda t: runs(8, None if t.day == 27 else 0, engine=None)),
    ("not known since this morning", lambda t: runs(8, None if ago(t) < timedelta(hours=3) else 0, engine=None)),
    ("not known, with a request on one day", lambda t: runs(8, None, rpm=0.2 if ago(t) > timedelta(days=5) else 0)),
    ("an engine that says nothing", lambda t: runs(8, None, rpm=None)),
    ("an engine that says nothing, while the GPUs seem to do nothing", lambda t: runs(8, 0.0, rpm=None)),
    ("a request that never ends", lambda t: runs(8, 0.0, rpm=None, running=1, asked=True, engine_read=True)),
    ("an engine that said nothing on one day", lambda t: runs(8, 0.0, rpm=None if t.day == 27 else 0.1)),
    ("a notebook nobody knows of", lambda t: runs(8, None, engine=None, rpm=None)),
    ("away for the nights", lambda t: runs(8 if 8 < t.hour < 20 else 0, 0.0)),
])
def test_what_is_not_certain_is_not_told(name, at):
    assert idle(Worker().run(lambda t: {"glm": at(t)})) is None


def test_what_is_new_is_not_told():
    """Not even what was there for a part of the first of the seven days."""
    ages = {"old": timedelta(days=8), "week": timedelta(days=7, hours=6), "new": timedelta(days=1)}
    found = Worker().run(lambda t: {name: runs() for name, age in ages.items() if ago(t) < age})
    assert [idle(found, name) for name in ages] == [{H200: 8}, None, None]


@pytest.mark.parametrize("since, hours", [(timedelta(days=3), 4), (timedelta(hours=10), 6)])
def test_a_worker_that_was_away_for_hours_does_not_know(since, hours):
    found = Worker().run(lambda t: None if since - timedelta(hours=hours) < ago(t) < since else {"glm": runs()})
    assert idle(found) is None and found["days"] == 7


def test_requests_alone_are_enough_where_the_engine_told_all_the_time():
    assert idle(Worker().run(lambda t: {"glm": runs(8, None)})) == {H200: 8}


def test_an_engine_that_had_no_request_yet_has_no_rate():
    """As SGLang does: nobody asked, although it told all the time what it was doing."""
    assert idle(Worker().run(lambda t: {"glm": runs(8, 0.0, rpm=None, engine_read=True)})) == {H200: 8}


@pytest.mark.parametrize("kind", ["Pod", "Job", "StatefulSet"])
def test_what_was_not_there_for_a_moment_was_still_busy_before(kind):
    """A pod that was started again under its name, or a namespace that could not be read once."""
    name = f"lab/{kind}/shell"

    def at(t):
        if (t.day, t.hour) == (26, 2) and t.minute < 5:
            return {}
        return {name: runs(8, 0.95 if (t.day, t.hour) in ((26, 0), (26, 1)) else 0.0, engine=None)}

    found = Worker().run(at)
    assert idle(found, name) is None and found["workloads"][name]["high"]["util"] == {H200: 0.95}


def test_only_gpus_that_were_held_all_week_count():
    """One that was scaled up yesterday had 9 of its GPUs for a day only."""
    found = Worker().run(lambda t: {
        "up": runs(10 if ago(t) < timedelta(days=1) else 1), "down": runs(2 if ago(t) < timedelta(days=1) else 10),
        "just": runs(4 if ago(t) < timedelta(minutes=5) else 8),
        "morning": runs(3 if timedelta(hours=4) < ago(t) < timedelta(hours=10) else 8),
        "elsewhere": runs(8, pool=A100 if t.day == 27 else H200),
    })
    assert [idle(found, name) for name in ("up", "down", "just", "morning", "elsewhere")] == [
        {H200: 1}, {H200: 2}, {H200: 4}, {H200: 3}, None,
    ]


def test_all_types_of_a_deployment_have_to_be_idle():
    def two(busy):
        now, held = runs(8, 0.0)
        of = {"util": now["util"] | {A100: [busy, 4]}, "busiest": now["busiest"] | {A100: busy}}
        return now | of, held | {A100: 4}

    found = Worker().run(lambda t: {"both": two(0.01), "one": two(0.5)})
    assert idle(found, "both") == {H200: 8, A100: 4} and idle(found, "one") is None


# ─── Highs ──────────────────────────────────────────────────


def test_a_high_is_the_highest_of_a_week_and_goes_when_it_is_over():
    def at(t):
        high = timedelta(days=8, hours=10) < ago(t) < timedelta(days=8, hours=11)
        since = timedelta(days=6) < ago(t) < timedelta(days=6, hours=1)
        return {"glm": runs(8, 0.9 if high else 0.5 if since else 0.1, rpm=900 if high else 200 if since else 7)}

    worker = Worker()
    glm = worker.run(at)["workloads"]["serving/Deployment/glm"]
    assert glm["high"] == {"util": {H200: 0.5}, "kv": None, "running": 200, "waiting": 200, "rpm": 200}
    assert glm["now"] == {"util": {H200: [0.1, 8]}, "kv": None, "running": 7, "waiting": 7, "rpm": 7, "stuck": 0}
    assert len(worker.rows) == 8


def test_the_days_are_counted_from_the_first_one():
    assert Worker().run(lambda t: {"glm": runs()}, days=0)["days"] == 1
    assert Worker().run(lambda t: {"glm": runs()}, days=2)["days"] == 3


def test_a_deployment_that_comes_back_goes_on_and_a_job_that_is_gone_is_forgotten():
    """Jobs have a new name each time, whatever they are called by those who run them. So there may be many."""
    kinds = ("Deployment", "StatefulSet", "LeaderWorkerSet", "Pod", "Job", "PyTorchJob")

    def at(t):
        return {f"lab/{kind}/x": runs(8, 0.9) for kind in kinds} if ago(t) > timedelta(days=3) else {}

    worker = Worker()
    worker.run(at, days=5)
    today, before = (worker.rows[NOON.date() - timedelta(days=n)]["past"]["workloads"] for n in (0, 2))
    assert {key.split("/")[1] for key in today} == {"Deployment", "StatefulSet", "LeaderWorkerSet"}
    assert {key.split("/")[1] for key in before} == set(kinds)
    assert worker.read(NOON, {"lab/Deployment/x": runs(8, 0.1)})["workloads"]["lab/Deployment/x"]["high"]["util"] == {
        H200: 0.9}


# ─── Days ───────────────────────────────────────────────────


@pytest.mark.parametrize("day, hours", [(date(2026, 3, 29), 23), (date(2026, 10, 25), 25), (date(2026, 6, 1), 24)])
def test_a_day_is_as_long_as_it_is_there(day, hours):
    zone = ZoneInfo("Europe/Berlin")
    assert start_of(day + timedelta(days=1), zone) - start_of(day, zone) == timedelta(hours=hours)
    assert start_of(day, zone).tzinfo is UTC
    noon = datetime(day.year, day.month, day.day, 12, tzinfo=zone).astimezone(UTC) + timedelta(days=1)
    assert idle(Worker(zone).run(lambda t: {"glm": runs()}, until=noon)) == {H200: 8}


def test_a_day_is_that_of_the_portal():
    worker = Worker()
    worker.run(lambda t: {"glm": runs()}, until=datetime(2026, 12, 30, 15, 0, 30, tzinfo=UTC), days=0)
    assert list(worker.rows) == [date(2026, 12, 31)]
    row = worker.rows[date(2026, 12, 31)]["workloads"]["serving/Deployment/glm"]
    assert row["util_read"] == 30 and row["gpus"] == {H200: {"8": 30}}


def test_right_after_midnight_it_is_still_idle():
    until = datetime(2026, 12, 30, 0, 0, 40, tzinfo=SEOUL)
    assert idle(Worker().run(lambda t: {"glm": runs()}, until=until)) == {H200: 8}
