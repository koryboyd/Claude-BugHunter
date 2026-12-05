import datetime as dt

from crewclock.config import Rules, Schedule
from crewclock.report import (
    render_csv,
    render_html,
    render_json,
    render_range_text,
    render_text,
    summarize_day,
    summarize_range,
)
from crewclock.store import HEARTBEAT, PRESENCE, Store

TZ = dt.timezone(dt.timedelta(hours=-6))
DAY = dt.date(2026, 12, 4)
BASE = dt.datetime(2026, 12, 4, 4, 0, tzinfo=TZ)
RULES = Rules(
    sample_interval_s=10,
    start_hold_s=120,
    presence_ratio=0.7,
    require_activity=True,
    activity_px_per_s=4.0,
    activity_ratio=0.25,
    break_gap_s=600,
    end_gap_s=1800,
    arrival_hold_s=10,
)
SCHEDULE = Schedule(timezone="America/Chicago", starts={"fri": "04:30"})


def seed(store, camera="yard"):
    last_hb = None
    for t in range(0, 12000, 10):
        ts = BASE + dt.timedelta(seconds=t)
        if 600 <= t < 3600:
            people = (0, 1, 0.0)
        elif 3720 <= t < 7200 or 8400 <= t < 10800:
            people = (2, 0, 9.0)
        else:
            people = (0, 0, 0.0)
        work, muster, motion = people
        if work or muster:
            store.add_sample(DAY, camera, ts, PRESENCE, work, muster, 0, work + muster, motion)
            last_hb = ts
        elif last_hb is None or (ts - last_hb).total_seconds() >= 60:
            store.add_sample(DAY, camera, ts, HEARTBEAT, 0, 0, 0, 0, 0.0)
            last_hb = ts
    store.commit()


def test_summarize_day_recovers_start_break_and_end(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    seed(store)
    (s,) = summarize_day(store, DAY, RULES, SCHEDULE)
    assert s.arrival == BASE + dt.timedelta(seconds=600)
    assert s.work_start == BASE + dt.timedelta(seconds=3720)
    assert s.late_minutes == 32.0
    assert s.end == BASE + dt.timedelta(seconds=10790)
    assert s.peak_people == 2
    assert len(s.breaks) == 1
    assert round(s.break_minutes) == 20
    assert round(s.worked_minutes) == 150
    assert round(s.onsite_minutes) == 170


def test_gap_filling_stops_a_start_spanning_an_absence(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    for t in list(range(0, 70, 10)) + list(range(1200, 1500, 10)):
        ts = BASE + dt.timedelta(seconds=t)
        store.add_sample(DAY, "yard", ts, PRESENCE, 1, 0, 0, 1, 9.0)
    store.commit()
    (s,) = summarize_day(store, DAY, RULES, SCHEDULE)
    assert s.work_start == BASE + dt.timedelta(seconds=1200)
    assert len(s.segments) == 2


def test_missing_camera_day_is_empty(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    (s,) = summarize_day(store, DAY, RULES, SCHEDULE, cameras=["yard"])
    assert s.samples == 0 and s.work_start is None and s.worked_minutes == 0.0


def test_offline_minutes_counted_when_no_rows_at_all(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    store.add_sample(DAY, "yard", BASE, PRESENCE, 1, 0, 0, 1, 9.0)
    store.add_sample(DAY, "yard", BASE + dt.timedelta(hours=2), PRESENCE, 1, 0, 0, 1, 9.0)
    store.commit()
    (s,) = summarize_day(store, DAY, RULES, SCHEDULE)
    assert round(s.offline_minutes) == 120


def test_renderers(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    seed(store)
    summaries = summarize_day(store, DAY, RULES, SCHEDULE)
    text = render_text(summaries, grace=5)
    assert "LATE +32m" in text and "yard" in text
    csv_out = render_csv(summaries)
    assert csv_out.splitlines()[1].startswith("2026-12-04,yard,04:30:00,04:10:00,05:02:00,32.0")
    data = render_json(summaries)
    assert '"late_minutes": 32.0' in data
    html = render_html(summaries, grace=5)
    assert "<td class='late'>05:02:00</td>" in html and "no identification" in html


def test_on_time_start_is_not_flagged(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    start = dt.datetime(2026, 12, 4, 4, 28, tzinfo=TZ)
    for t in range(0, 600, 10):
        store.add_sample(
            DAY, "yard", start + dt.timedelta(seconds=t), PRESENCE, 2, 0, 0, 2, 9.0
        )
    store.commit()
    summaries = summarize_day(store, DAY, RULES, SCHEDULE)
    assert summaries[0].late_minutes == -2.0
    assert "LATE" not in render_text(summaries, grace=5)


def test_range_summary(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    seed(store)
    days, rows = summarize_range(store, DAY - dt.timedelta(days=2), DAY, RULES, SCHEDULE, 5)
    assert len(days) == 1
    assert rows["yard"].days_late == 1
    assert rows["yard"].avg_late == 32.0
    text = render_range_text(DAY - dt.timedelta(days=2), DAY, rows, days, 5)
    assert "late" in text and "+32m" in text
