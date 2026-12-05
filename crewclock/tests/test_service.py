import datetime as dt
import threading

import numpy as np

from crewclock.config import Camera, Config, Rules, Schedule, Storage, Zone
from crewclock.detect import CentroidTracker, Detection
from crewclock.service import CameraWorker, zone_counts
from crewclock.state import ARRIVAL, WORK_START
from crewclock.store import PRESENCE, Store

TZ = dt.timezone(dt.timedelta(hours=-6))
BASE = dt.datetime(2026, 12, 4, 4, 0, tzinfo=TZ)
WORK = Zone("pad", "work", [(0.1, 0.5), (0.9, 0.5), (0.9, 1.0), (0.1, 1.0)])
MUSTER = Zone("lot", "muster", [(0.0, 0.1), (0.4, 0.1), (0.4, 0.45), (0.0, 0.45)], min_people=2)
CAMERA = Camera(name="yard", url="file.mp4", zones=[WORK, MUSTER])


def box(cx, feet_y, h=200, w=70):
    return (cx - w / 2, feet_y - h, cx + w / 2, feet_y)


def test_zone_counts_uses_feet_and_min_people():
    dets = [
        Detection(box(640, 700), 0.9, 1),
        Detection(box(200, 300), 0.9, 2),
        Detection(box(1200, 700), 0.9, 3),
    ]
    counts, work, muster, rest, w_occ, m_occ, r_occ = zone_counts(CAMERA, dets, 1280, 720)
    assert counts == {"pad": 1, "lot": 1}
    assert (work, muster, rest) == (1, 1, 0)
    assert w_occ is True
    assert m_occ is False
    assert r_occ is False


def test_zone_counts_respects_min_people():
    dets = [Detection(box(100, 300), 0.9, 1), Detection(box(300, 300), 0.9, 2)]
    *_, m_occ, _ = zone_counts(CAMERA, dets, 1280, 720)[4:]
    assert m_occ is True


def test_head_outside_zone_still_counts_by_feet():
    counts, work, *_ = zone_counts(CAMERA, [Detection(box(640, 330, h=300), 0.9, 1)], 1280, 720)
    assert work == 0
    counts, work, *_ = zone_counts(CAMERA, [Detection(box(640, 500, h=300), 0.9, 1)], 1280, 720)
    assert work == 1


def test_centroid_tracker_keeps_ids_for_small_moves():
    t = CentroidTracker()
    first = t.assign([Detection(box(640, 700), 0.9), Detection(box(200, 700), 0.9)])
    second = t.assign([Detection(box(680, 700), 0.9), Detection(box(240, 700), 0.9)])
    assert [d.track_id for d in first] == [1, 2]
    assert [d.track_id for d in second] == [1, 2]
    third = t.assign([Detection(box(640, 700), 0.9), Detection(box(50, 300), 0.9)])
    assert third[1].track_id == 3


class ScriptedDetector:
    name = "scripted"

    def __init__(self, script):
        self.script = script
        self.tracker = CentroidTracker()
        self.index = 0

    def detect(self, frame):
        boxes = self.script[min(self.index, len(self.script) - 1)]
        self.index += 1
        return self.tracker.assign([Detection(b, 0.9) for b in boxes])

    def close(self):
        return None


def make_config(tmp_path):
    return Config(
        cameras=[CAMERA],
        rules=Rules(
            sample_interval_s=10,
            start_hold_s=120,
            presence_ratio=0.7,
            require_activity=True,
            activity_px_per_s=4.0,
            activity_ratio=0.25,
            break_gap_s=600,
            end_gap_s=1800,
            arrival_hold_s=10,
        ),
        schedule=Schedule(timezone="America/Chicago", starts={"fri": "04:30"}),
        storage=Storage(snapshots=False, log_samples=True),
        root=tmp_path,
    )


def run_worker(tmp_path, script, start=BASE, step=10):
    cfg = make_config(tmp_path)
    store = Store(tmp_path / "crewclock.db")
    worker = CameraWorker(cfg, CAMERA, store, threading.Event())
    detector = ScriptedDetector(script)
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    for i in range(len(script)):
        worker._process(start + dt.timedelta(seconds=i * step), frame, detector)
    worker._finish(start + dt.timedelta(seconds=len(script) * step))
    store.commit()
    return cfg, store, worker


def test_worker_logs_a_late_start(tmp_path):
    script = [[] for _ in range(6)]
    script += [[box(300, 700)] for _ in range(30)]
    script += [[box(300 + (i % 4) * 60, 700)] for i in range(30)]
    cfg, store, worker = run_worker(tmp_path, script)
    rows = {r["kind"]: r for r in store.events(dt.date(2026, 12, 4), "yard")}
    assert ARRIVAL in rows and WORK_START in rows
    assert dt.datetime.fromisoformat(rows[ARRIVAL]["ts"]) == BASE + dt.timedelta(minutes=1)
    assert dt.datetime.fromisoformat(rows[WORK_START]["ts"]) == BASE + dt.timedelta(minutes=6)
    presence = store.samples(dt.date(2026, 12, 4), "yard", presence_only=True)
    assert len(presence) == 60
    assert worker.machine.peak_people == 1


def test_worker_restart_does_not_duplicate_singletons(tmp_path):
    script = [[box(300 + (i % 4) * 60, 700)] for i in range(40)]
    cfg, store, _ = run_worker(tmp_path, script)
    worker = CameraWorker(cfg, CAMERA, store, threading.Event())
    detector = ScriptedDetector(script)
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    for i in range(len(script)):
        worker._process(BASE + dt.timedelta(seconds=i * 10), frame, detector)
    store.commit()
    kinds = [r["kind"] for r in store.events(dt.date(2026, 12, 4), "yard")]
    assert kinds.count(WORK_START) == 1
    assert kinds.count(ARRIVAL) == 1


def test_day_rollover_starts_a_new_day(tmp_path):
    script = [[box(300 + (i % 4) * 60, 700)] for i in range(20)]
    cfg = make_config(tmp_path)
    store = Store(tmp_path / "crewclock.db")
    worker = CameraWorker(cfg, CAMERA, store, threading.Event())
    detector = ScriptedDetector(script)
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    for i in range(20):
        worker._process(BASE + dt.timedelta(seconds=i * 10), frame, detector)
    for i in range(20):
        worker._process(
            BASE + dt.timedelta(days=1, seconds=i * 10), frame, detector
        )
    store.commit()
    assert worker.day == dt.date(2026, 12, 5)
    assert len(store.events(dt.date(2026, 12, 4), "yard")) >= 2
    assert len(store.events(dt.date(2026, 12, 5), "yard")) >= 1
