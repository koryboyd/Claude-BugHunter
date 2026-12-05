import datetime as dt

from crewclock.state import ARRIVAL, BREAK_START, WORK_START, Event
from crewclock.store import HEARTBEAT, PRESENCE, Store

TZ = dt.timezone(dt.timedelta(hours=-6))
DAY = dt.date(2026, 12, 4)
TS = dt.datetime(2026, 12, 4, 4, 41, tzinfo=TZ)


def make(tmp_path):
    return Store(tmp_path / "db" / "crewclock.db")


def test_singleton_events_are_idempotent(tmp_path):
    s = make(tmp_path)
    assert s.add_event(DAY, Event(WORK_START, TS, "yard"))
    assert not s.add_event(DAY, Event(WORK_START, TS + dt.timedelta(minutes=5), "yard"))
    assert s.add_event(DAY, Event(WORK_START, TS, "shop"))
    assert len(s.events(DAY)) == 2
    assert len(s.events(DAY, "yard")) == 1


def test_repeatable_events_are_not_deduplicated(tmp_path):
    s = make(tmp_path)
    assert s.add_event(DAY, Event(BREAK_START, TS, "yard"))
    assert s.add_event(DAY, Event(BREAK_START, TS + dt.timedelta(hours=1), "yard"))
    assert len(s.events(DAY)) == 2


def test_samples_round_trip_and_ordering(tmp_path):
    s = make(tmp_path)
    for i in (2, 0, 1):
        s.add_sample(DAY, "yard", TS + dt.timedelta(seconds=i), PRESENCE, 1, 0, 0, 1, 5.0)
    s.add_sample(DAY, "yard", TS + dt.timedelta(seconds=9), HEARTBEAT, 0, 0, 0, 0, 0.0)
    s.commit()
    rows = s.samples(DAY, "yard")
    assert [r["kind"] for r in rows] == [PRESENCE, PRESENCE, PRESENCE, HEARTBEAT]
    assert [r["ts"] for r in rows] == sorted(r["ts"] for r in rows)
    assert len(s.samples(DAY, "yard", presence_only=True)) == 3


def test_prune_removes_old_days_only(tmp_path):
    s = make(tmp_path)
    old = DAY - dt.timedelta(days=90)
    s.add_sample(old, "yard", TS - dt.timedelta(days=90), PRESENCE, 1, 0, 0, 1, 0.0)
    s.add_event(old, Event(ARRIVAL, TS - dt.timedelta(days=90), "yard"))
    s.add_sample(DAY, "yard", TS, PRESENCE, 1, 0, 0, 1, 0.0)
    s.commit()
    counts = s.prune(DAY - dt.timedelta(days=60))
    assert counts["samples"] == 1 and counts["events"] == 1
    assert len(s.samples(DAY)) == 1
    assert s.days() == [DAY]


def test_cameras_for_day_merges_events_and_samples(tmp_path):
    s = make(tmp_path)
    s.add_sample(DAY, "yard", TS, PRESENCE, 1, 0, 0, 1, 0.0)
    s.add_event(DAY, Event(ARRIVAL, TS, "shop"))
    s.commit()
    assert s.cameras_for_day(DAY) == ["shop", "yard"]


def test_health_rows(tmp_path):
    s = make(tmp_path)
    s.add_health(DAY, "yard", TS, "offline", "connection refused")
    rows = s.health(DAY)
    assert rows[0]["status"] == "offline" and rows[0]["detail"] == "connection refused"
