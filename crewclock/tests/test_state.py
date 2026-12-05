import datetime as dt

from crewclock.config import Rules
from crewclock.state import (
    ARRIVAL,
    BREAK_END,
    BREAK_START,
    RETURN,
    WORK_END,
    WORK_START,
    CameraDay,
    MotionTracker,
    Sample,
    build_segments,
)

TZ = dt.timezone(dt.timedelta(hours=-6))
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


def sample(offset_s, work=0, muster=0, rest=0, motion=0.0):
    return Sample(
        ts=BASE + dt.timedelta(seconds=offset_s),
        zone_counts={},
        work=work,
        muster=muster,
        rest=rest,
        total=work + muster + rest,
        motion_px_s=motion,
        work_occupied=work > 0,
        muster_occupied=muster > 0,
        rest_occupied=rest > 0,
    )


def run(machine, samples):
    events = []
    for s in samples:
        events.extend(machine.update(s))
    return events


def kinds(events):
    return [e.kind for e in events]


def at(events, kind):
    return next(e.ts for e in events if e.kind == kind)


def test_late_start_is_timed_from_first_sustained_sample():
    scheduled = BASE + dt.timedelta(minutes=30)
    m = CameraDay(dt.date(2026, 12, 4), "yard", RULES, scheduled)
    samples = [sample(t, muster=1) for t in range(600, 1800, 10)]
    samples += [sample(t, work=2, motion=9.0) for t in range(3720, 4200, 10)]
    events = run(m, samples)
    assert at(events, ARRIVAL) == BASE + dt.timedelta(seconds=600)
    assert at(events, WORK_START) == BASE + dt.timedelta(seconds=3720)
    start = next(e for e in events if e.kind == WORK_START)
    assert start.meta["late_minutes"] == 32.0


def test_standing_still_in_work_zone_does_not_start_the_clock():
    m = CameraDay(dt.date(2026, 12, 4), "yard", RULES)
    events = run(m, [sample(t, work=1, motion=0.0) for t in range(0, 1200, 10)])
    assert WORK_START not in kinds(events)
    assert ARRIVAL in kinds(events)
    assert m.ready_ts is None


def test_activity_not_required_when_disabled():
    rules = Rules(**{**RULES.__dict__, "require_activity": False})
    m = CameraDay(dt.date(2026, 12, 4), "yard", rules)
    events = run(m, [sample(t, work=1, motion=0.0) for t in range(0, 600, 10)])
    assert WORK_START in kinds(events)


def test_flicker_below_presence_ratio_does_not_start():
    m = CameraDay(dt.date(2026, 12, 4), "yard", RULES)
    samples = []
    for i, t in enumerate(range(0, 1200, 10)):
        samples.append(sample(t, work=1, motion=9.0) if i % 2 == 0 else sample(t))
    events = run(m, samples)
    assert WORK_START not in kinds(events)


def test_break_then_return_then_end():
    m = CameraDay(dt.date(2026, 12, 4), "yard", RULES)
    samples = [sample(t, work=2, motion=9.0) for t in range(0, 600, 10)]
    samples += [sample(t) for t in range(600, 1800, 10)]
    samples += [sample(t, work=2, motion=9.0) for t in range(1800, 2400, 10)]
    samples += [sample(t) for t in range(2400, 4400, 10)]
    events = run(m, samples)
    assert kinds(events)[:2] == [ARRIVAL, WORK_START]
    assert at(events, BREAK_START) == BASE + dt.timedelta(seconds=590)
    assert at(events, BREAK_END) == BASE + dt.timedelta(seconds=1800)
    assert at(events, WORK_END) == BASE + dt.timedelta(seconds=2390)


def test_crew_returning_after_end_emits_return():
    m = CameraDay(dt.date(2026, 12, 4), "yard", RULES)
    samples = [sample(t, work=1, motion=9.0) for t in range(0, 300, 10)]
    samples += [sample(t) for t in range(300, 2400, 10)]
    samples += [sample(t, work=1, motion=9.0) for t in range(2400, 2600, 10)]
    events = run(m, samples)
    assert WORK_END in kinds(events)
    assert RETURN in kinds(events)
    assert not m.ended


def test_finalize_closes_an_open_day():
    m = CameraDay(dt.date(2026, 12, 4), "yard", RULES)
    run(m, [sample(t, work=1, motion=9.0) for t in range(0, 300, 10)])
    events = m.finalize(BASE + dt.timedelta(hours=5))
    assert kinds(events) == [WORK_END]
    assert events[0].ts == BASE + dt.timedelta(seconds=290)
    assert m.finalize(BASE + dt.timedelta(hours=6)) == []


def test_mark_known_prevents_duplicate_events_after_restart():
    m = CameraDay(dt.date(2026, 12, 4), "yard", RULES)
    m.mark_known(ARRIVAL, BASE)
    m.mark_known(WORK_START, BASE + dt.timedelta(minutes=1))
    events = run(m, [sample(t, work=2, motion=9.0) for t in range(0, 600, 10)])
    assert ARRIVAL not in kinds(events)
    assert WORK_START not in kinds(events)


def test_build_segments_splits_on_gap():
    points = [(BASE + dt.timedelta(seconds=t), True) for t in range(0, 300, 10)]
    points += [(BASE + dt.timedelta(seconds=t), False) for t in range(300, 1500, 10)]
    points += [(BASE + dt.timedelta(seconds=t), True) for t in range(1500, 1800, 10)]
    segments = build_segments(points, 600, 10)
    assert len(segments) == 2
    assert segments[0][0] == BASE
    assert (segments[0][1] - segments[0][0]).total_seconds() == 290


def test_single_sample_segment_gets_interval_width():
    segments = build_segments([(BASE, True)], 600, 10)
    assert (segments[0][1] - segments[0][0]).total_seconds() == 10


def test_motion_tracker_normalises_by_person_height():
    mt = MotionTracker()
    assert mt.update(BASE, [(1, 100.0, 100.0, 200.0)]) == 0.0
    assert mt.update(BASE + dt.timedelta(seconds=1), [(1, 110.0, 100.0, 200.0)]) == 10.0
    assert mt.update(BASE + dt.timedelta(seconds=2), [(1, 120.0, 100.0, 100.0)]) == 20.0
    assert mt.update(BASE + dt.timedelta(seconds=3), [(None, 500.0, 100.0, 200.0)]) == 0.0


def test_start_is_not_backdated_into_motionless_presence():
    m = CameraDay(dt.date(2026, 12, 4), "yard", RULES)
    samples = [sample(t, work=1, motion=0.0) for t in range(0, 600, 10)]
    samples += [sample(t, work=1, motion=9.0) for t in range(600, 900, 10)]
    events = run(m, samples)
    assert at(events, WORK_START) == BASE + dt.timedelta(seconds=590)
